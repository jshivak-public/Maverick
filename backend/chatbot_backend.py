import hashlib
import json
import os
import re
import time
from copy import deepcopy
from queue import Empty, Queue
from threading import Thread

from flask import Blueprint, Response, jsonify, request, stream_with_context

from architecture import service as architecture_service
from architecture.canonical_access import canonical_projection
from architecture.design_intent import (
    DesignIntentError,
    DesignIntentReferenceError,
    commit_design_intent_revision,
    create_design_intent_revision,
    resolve_design_intent_reference,
)
from architecture.service import *  # noqa: F401,F403 - legacy test/import compatibility
from architecture.streaming_fallback import (
    snapshot_has_usable_architecture,
    working_architecture_fallback,
)
from error_handling import frontend_safe_error, log_backend_exception
from llm import call_llm_json, call_llm_text
from domain.requirements import normalize_requirement
from document_upload import attachment_context


chatbot_bp = Blueprint("chatbot", __name__)


def _bounded_env_int(name, default, minimum=1, maximum=32768):
    try:
        value = int(os.getenv(name, default))
    except (TypeError, ValueError):
        value = int(default)
    return max(int(minimum), min(int(maximum), value))


# Design-intent extraction is the authority boundary for every architecture
# request.  A too-small first attempt caused avoidable 7k -> 14k retries on
# detailed prompts.  Keep its budget independent from generic JSON calls so a
# larger intent contract does not inflate every other workflow.
CHAT_DESIGN_INTENT_MAX_TOKENS = _bounded_env_int(
    "CHAT_DESIGN_INTENT_MAX_TOKENS",
    10000,
    minimum=4000,
)


def _attach_timing(result, request_id, progress):
    if not isinstance(result, dict):
        return result

    timing = {
        "request_id": request_id,
        "total_elapsed_ms": int((time.perf_counter() - progress.started_at) * 1000),
        "events": progress.events,
    }
    result["architecture_generation_timing"] = timing

    if isinstance(result.get("architecture"), dict):
        result["architecture"]["generation_timing"] = timing

    return result


def _failure_payload(request_id, progress):
    public_issue = {
        "id": "architecture_generation_failed",
        "severity": "retryable_generation_failure",
        "category": "generation",
        "subject_type": "generation_request",
        "subject_id": request_id,
        "message": "Architecture generation did not complete. Retry the request.",
        "required_fields": [],
        "evidence": [],
        "blocking": False,
        "retryable": True,
    }
    return {
        "error": "Architecture generation failed. Please retry the request.",
        "error_code": "architecture_generation_failed",
        "failure_type": "retryable_generation_failure",
        "design_status": "generation_error",
        "retryable": True,
        "buildable": False,
        "render_mode": "blocked",
        "blocked": True,
        "status_label": "Generation failed",
        "structural_blockers": [],
        "verification_items": [],
        "build_time_tests": [],
        "advisories": [],
        "informational": [],
        "informational_items": [],
        "retryable_generation_failures": [public_issue],
        "schema_failures": [],
        "internally_repairable_issues": [],
        "architecture_generation_timing": {
            "request_id": request_id,
            "total_elapsed_ms": int((time.perf_counter() - progress.started_at) * 1000),
            "events": progress.events,
        },
        "mode": "architecture",
        "message": "I had trouble generating a complete architecture. Try again with a shorter request.",
        "questions": [],
        "architecture": {
            "title": "Architecture Generation Failed",
            "summary": "The backend could not complete this architecture request.",
            "difficulty": "Beginner",
            "estimated_build_time": "N/A",
            "assumptions": [],
            "materials": [],
            "components": [],
            "connections": [],
            "workflow_steps": [],
            "safety_notes": [
                "Architecture generation hit an exception; retry if the build details look incomplete."
            ],
            "next_steps": [
                "Retry the request.",
                "Use a smaller starter project description.",
                "Increase the configured architecture JSON output budget if this keeps happening.",
            ],
            "validation_warnings": [],
            "compatibility_warnings": [],
            "failure_type": "retryable_generation_failure",
            "design_status": "generation_error",
            "status_label": "Generation failed",
            "readiness_level": "Generation failed",
            "retryable": True,
            "buildable": False,
            "structural_blockers": [],
            "verification_items": [],
            "build_time_tests": [],
            "advisories": [],
            "informational": [],
            "informational_items": [],
            "retryable_generation_failures": [public_issue],
            "schema_failures": [],
            "internally_repairable_issues": [],
            "render_mode": "blocked",
            "blocked": True,
            "blocked_title": "Architecture generation failed",
            "blockers": [],
            "can_autofix": True,
        },
    }


IDEA_CHAT_SYSTEM_PROMPT = """You are Maverick Ideas, a conversational hardware ideation assistant.

Your job is to help the user think through a hardware product or project before a formal architecture is generated. Discuss possible approaches, useful features, tradeoffs, constraints, likely subsystems, practical risks, and questions that would materially change the design.

Rules:
- Be conversational and useful, like a strong hardware engineer brainstorming with the user.
- Do not output a formal architecture JSON, bill of materials, wiring table, or validation report.
- Do not pretend exact parts, ratings, pinouts, laws, or datasheet facts are verified.
- Ask at most three focused questions only when their answers would materially change architecture, safety, cost, or feasibility.
- Put every unresolved question together at the very bottom under the exact heading `### Questions before architecture`. Do not choose a default or imply that an unanswered value is authoritative.
- Never promise that an unspecified value will be recorded later. A requirement or assumption is authoritative only after it exists in a committed DesignIntentRevision.
- When the request is broad, describe what is present and what remains absent without silently selecting a baseline.
- Keep answers readable and concrete. Avoid excessive headings or long checklists.
- The interface provides a separate Convert into architecture button, so do not tell the user to press it unless it is naturally helpful.
"""


def _ensure_idea_chat_readiness_footer(reply):
    """Legacy formatter that never promotes an uncommitted assumption."""
    content = str(reply or "").strip()
    if not content:
        return content
    content = re.split(
        r"(?im)^### (?:Questions before architecture|Ready for architecture)\s*$",
        content,
        maxsplit=1,
    )[0].rstrip()

    question_lines = []
    for raw_line in content.splitlines():
        line = re.sub(r"^\s*(?:[-*]|\d+[.)])\s*", "", raw_line).strip()
        if line.endswith("?") and len(line) >= 12:
            question_lines.append(line)
    question_lines = list(dict.fromkeys(question_lines))[-3:]
    if question_lines:
        formatted = []
        for question in question_lines:
            formatted.append(
                f"- {question} No default answer is authoritative until it is persisted in a committed DesignIntentRevision."
            )
        return content + "\n\n### Questions before architecture\n" + "\n".join(formatted)

    return content + (
        "\n\n### Design intent not yet committed\n"
        "No unspecified sizing, mounting, interface, or operating value is authoritative until it is persisted in a committed DesignIntentRevision."
    )


DESIGN_INTENT_EXTRACTION_SYSTEM_PROMPT = """You extract a typed design-intent delta from the latest user message in a hardware-project conversation.

Return only JSON. The latest USER message is authoritative for new changes. Existing records are supplied with stable ids so the user can revise, supersede, confirm, or remove them. Do not turn assistant suggestions, optional examples, questions, or speculative implementation details into user requirements. Do not invent exact numeric targets.

Classify the user statement instead of flattening everything into requirements:
- requirements: explicit requirements and genuinely entailed engineering obligations. Implied items must be necessary, marked implied, include a reason, and use confidence below 0.9.
- constraints: mandatory bounds or conditions that are not best represented as an atomic measurable requirement.
- prohibitions: approaches, technologies, or outcomes the user explicitly excludes.
- preferences: non-mandatory user choices.
- assumptions: defaults the user explicitly authorizes or states as true. Never invent an assumption here.
- unresolved_decisions: materially consequential choices the user intentionally leaves unresolved or asks Maverick to surface.
- architecture_decision_slots / selected_decisions: only when the user explicitly defines a decision space or makes a concrete selection and the slot can be represented completely.
- verification_obligations: explicit pass/fail tests requested by the user.
- required_domain_roles: explicit required engineering roles such as controller, sensor, actuator, motor_driver, compute, or safety_device.
- operations: changes to existing records. Use stable target ids from the supplied committed revision. Use remove or reject only when the user explicitly retracts something. Use supersede or update when the user replaces an earlier value. Do not silently delete records because they were omitted from the latest message.

Questions that do not request a project change should normally return empty arrays. Every newly extracted requirement is proposed, never verified. Use one of these subjects when applicable: payload_capacity, operating_runtime, travel_speed, project_cost, input_voltage, power_consumption, size, mass, operating_environment, sensing_range, accuracy, safety_behavior, communication, functional_capability.

Return exactly this object shape:
{
  "requirements": [
    {
      "id": "optional stable id",
      "title": "short name",
      "statement": "atomic requirement statement",
      "description": "clear engineering meaning",
      "subject": "bounded subject",
      "operator": ">= | <= | = | > | < | includes | supports | prohibits",
      "value": null,
      "unit": "none",
      "tolerance": null,
      "priority": "required | preferred | optional",
      "verification_method": "method or empty string",
      "acceptance_criteria": {"description": "pass/fail condition"},
      "inference_kind": "explicit | implied",
      "inference_reason": "why this follows from the user's words",
      "parent_requirement_ids": [],
      "confidence": 0.0
    }
  ],
  "constraints": [{"id": "optional", "statement": "...", "source_requirement_ids": [], "status": "accepted"}],
  "prohibitions": [{"id": "optional", "statement": "...", "source_requirement_ids": [], "status": "accepted"}],
  "preferences": [{"id": "optional", "statement": "...", "source_requirement_ids": [], "status": "accepted"}],
  "assumptions": [{"id": "optional", "statement": "...", "reason": "user-authorized basis", "confidence": 1.0, "status": "accepted", "source_requirement_ids": []}],
  "unresolved_decisions": [{"id": "optional", "question": "...", "reason": "...", "options": [], "blocking": false, "source_requirement_ids": []}],
  "architecture_decision_slots": [{"id": "...", "capability_id": "...", "required": true, "allowed_options": [], "selection_constraints": [], "requires_user_confirmation": false, "source_requirement_ids": [], "source_obligation_ids": []}],
  "selected_decisions": [{"id": "...", "decision_type": "explicit_user_decision", "decision_slot_id": "...", "selected_option": "...", "origin": "explicit_user_requirement", "rationale": "...", "satisfies_requirement_ids": [], "satisfies_obligation_ids": [], "evidence": [], "confidence": 1.0}],
  "verification_obligations": [{"id": "optional", "statement": "...", "method": "test", "acceptance_criteria": {"description": "..."}, "requirement_ids": [], "obligation_ids": [], "status": "required"}],
  "required_domain_roles": [{"id": "optional", "role": "...", "reason": "...", "requirement_ids": [], "obligation_ids": []}],
  "operations": [{"operation": "remove | reject | supersede | update | confirm", "target_type": "explicit_requirement | derived_obligation | constraint | prohibition | preference | assumption | unresolved_decision | architecture_decision_slot | selected_decision | verification_obligation | required_domain_role", "target_id": "existing stable id", "reason": "explicit user change", "replacement": null}]
}
"""

# Backward-compatible name used by older tests and integrations.
REQUIREMENT_EXTRACTION_SYSTEM_PROMPT = DESIGN_INTENT_EXTRACTION_SYSTEM_PROMPT


def _requirement_identity(requirement):
    condition = requirement.get("condition") or {}
    subject = str(requirement.get("subject") or condition.get("subject") or "functional_capability").strip().lower()
    operator = str(requirement.get("operator") or condition.get("operator") or "supports").strip().lower()
    value = requirement.get("value", condition.get("value"))
    unit = str(requirement.get("unit") or condition.get("unit") or "none").strip().lower()
    if value not in (None, "") and not isinstance(value, (dict, list)):
        return f"{subject}|{operator}|{str(value).lower()}|{unit}"
    statement = str(requirement.get("statement") or requirement.get("description") or requirement.get("title") or "").lower()
    statement = re.sub(r"[^a-z0-9]+", "_", statement).strip("_")[:140]
    return f"{subject}|{statement}"


def _normalize_extracted_requirements(items, existing_requirements=None):
    existing = {_requirement_identity(item) for item in (existing_requirements or []) if isinstance(item, dict)}
    output = []
    seen = set(existing)
    for index, raw in enumerate(items or []):
        if not isinstance(raw, dict):
            continue
        statement = str(raw.get("statement") or raw.get("description") or raw.get("title") or "").strip()
        if not statement:
            continue
        inferred = str(raw.get("inference_kind") or "implied").strip().lower() != "explicit"
        digest = hashlib.sha1(_requirement_identity(raw).encode("utf-8")).hexdigest()[:9]
        candidate = normalize_requirement({
            **raw,
            "id": raw.get("id") or f"req_user_{digest}",
            "statement": statement,
            "description": raw.get("description") or statement,
            "label": raw.get("title") or statement,
            "source": "user",
            "provenance": "user_derived",
            "source_state": "inferred_from_user" if inferred else "user_specified",
            "status": "proposed",
            "confidence": min(0.89 if inferred else 1.0, max(0.05, float(raw.get("confidence") or (0.72 if inferred else 0.98)))),
            "inferred": inferred,
            "inference_kind": "implied" if inferred else "explicit",
            "inference_reason": str(raw.get("inference_reason") or ("Implied by the user's stated use case." if inferred else "Explicitly stated by the user.")),
            "revision_introduced": raw.get("revision_introduced"),
        }, index)
        identity = _requirement_identity(candidate)
        if identity in seen:
            continue
        seen.add(identity)
        output.append(candidate)
    return output


def _compact_existing_requirements_for_extraction(existing_requirements):
    """Keep deduplication context useful without resending the full project document."""
    requirements = [item for item in (existing_requirements or []) if isinstance(item, dict)]
    if len(requirements) > 80:
        requirements = requirements[:40] + requirements[-40:]

    compact = []
    for item in requirements:
        record = {}
        for key in ("id", "statement", "subject", "operator", "value", "unit", "priority"):
            value = item.get(key)
            if value not in (None, "", [], {}):
                record[key] = str(value)[:320] if isinstance(value, str) else value
        if record:
            compact.append(record)
    return compact


def _compact_design_intent_for_extraction(revision):
    if not isinstance(revision, dict):
        return {}
    compact = {
        "revision_id": revision.get("revision_id"),
        "content_hash": revision.get("content_hash"),
    }
    fields = (
        "explicit_requirements", "derived_obligations", "constraints", "prohibitions",
        "preferences", "assumptions", "unresolved_decisions",
        "architecture_decision_slots", "selected_decisions", "verification_obligations",
        "required_domain_roles",
    )
    for field in fields:
        records = []
        for item in revision.get(field) or []:
            if not isinstance(item, dict):
                continue
            record = {}
            for key in (
                "id", "statement", "question", "subject", "operator", "value", "unit",
                "status", "capability_id", "decision_slot_id", "selected_option", "role",
                "blocking", "source_requirement_ids", "derived_from_requirement_ids",
                "satisfies_requirement_ids", "requirement_ids", "obligation_ids",
            ):
                value = item.get(key)
                if value not in (None, "", [], {}):
                    record[key] = str(value)[:360] if isinstance(value, str) else value
            if record:
                records.append(record)
        if records:
            compact[field] = records[:120]
    return compact


def _intent_record_id(prefix, raw):
    if isinstance(raw, dict) and raw.get("id"):
        return _canonical_requirement_id(raw.get("id"))
    if isinstance(raw, dict):
        text = raw.get("statement") or raw.get("question") or raw.get("role") or raw.get("selected_option") or raw
    else:
        text = raw
    digest = hashlib.sha1(json.dumps(text, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}_user_{digest}"


def _normalize_extracted_record_list(items, prefix):
    output = []
    seen = set()
    for raw in items or []:
        if isinstance(raw, str):
            raw = {"statement": raw}
        if not isinstance(raw, dict):
            continue
        record = deepcopy(raw)
        record["id"] = _intent_record_id(prefix, record)
        if record["id"] in seen:
            continue
        statement = str(record.get("statement") or record.get("question") or record.get("role") or "").strip()
        if not statement and prefix not in {"slot", "decision"}:
            continue
        if prefix in {"constraint", "prohibition", "preference"}:
            record.setdefault("statement", statement)
            record.setdefault("status", "accepted")
            record.setdefault("source_requirement_ids", [])
            record.setdefault("provenance", "user_specified")
            record.setdefault("confidence", 1.0)
        elif prefix == "assumption":
            record.setdefault("statement", statement)
            record.setdefault("reason", "Explicitly stated or authorized by the user.")
            record.setdefault("confidence", 1.0)
            record.setdefault("status", "accepted")
            record.setdefault("source_requirement_ids", [])
            record.setdefault("provenance", "user_authorized_assumption")
        elif prefix == "unresolved":
            record.setdefault("question", statement)
            record.setdefault("reason", "The user intentionally left this architecture choice unresolved.")
            record.setdefault("options", [])
            record.setdefault("blocking", False)
            record.setdefault("source_requirement_ids", [])
        elif prefix == "slot":
            record.setdefault("required", True)
            record.setdefault("allowed_options", [])
            record.setdefault("selection_constraints", [])
            record.setdefault("requires_user_confirmation", False)
            record.setdefault("source_requirement_ids", [])
            record.setdefault("source_obligation_ids", [])
        elif prefix == "decision":
            record.setdefault("decision_type", "explicit_user_decision")
            record.setdefault("origin", "explicit_user_requirement")
            record.setdefault("rationale", "Explicitly selected by the user.")
            record.setdefault("satisfies_requirement_ids", [])
            record.setdefault("satisfies_obligation_ids", [])
            record.setdefault("evidence", [])
            record.setdefault("confidence", 1.0)
        elif prefix == "verification":
            record.setdefault("statement", statement)
            record.setdefault("method", "test")
            record.setdefault("acceptance_criteria", {})
            record.setdefault("requirement_ids", [])
            record.setdefault("obligation_ids", [])
            record.setdefault("status", "required")
        elif prefix == "role":
            record.setdefault("reason", "Explicitly required by the user.")
            record.setdefault("requirement_ids", [])
            record.setdefault("obligation_ids", [])
        seen.add(record["id"])
        output.append(record)
    return output


_OPERATION_TYPES = {"remove", "reject", "supersede", "update", "confirm"}
_OPERATION_TARGETS = {
    "explicit_requirement", "derived_obligation", "constraint", "prohibition",
    "preference", "assumption", "unresolved_decision", "architecture_decision_slot",
    "selected_decision", "verification_obligation", "required_domain_role",
}


def _normalize_design_intent_operations(items):
    output = []
    seen = set()
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        operation = str(raw.get("operation") or "").strip().lower()
        target_type = str(raw.get("target_type") or "").strip().lower()
        target_id = _canonical_requirement_id(raw.get("target_id"))
        if operation not in _OPERATION_TYPES or target_type not in _OPERATION_TARGETS or not target_id:
            continue
        identity = (operation, target_type, target_id)
        if identity in seen:
            continue
        seen.add(identity)
        output.append({
            "operation": operation,
            "target_type": target_type,
            "target_id": target_id,
            "reason": str(raw.get("reason") or "Explicitly requested by the user.").strip(),
            "replacement": deepcopy(raw.get("replacement")) if isinstance(raw.get("replacement"), dict) else None,
        })
    return output


def _normalize_extracted_design_intent(parsed, existing_requirements=None):
    source = parsed if isinstance(parsed, dict) else {}
    return {
        "requirements": _normalize_extracted_requirements(source.get("requirements"), existing_requirements),
        "constraints": _normalize_extracted_record_list(source.get("constraints"), "constraint"),
        "prohibitions": _normalize_extracted_record_list(source.get("prohibitions"), "prohibition"),
        "preferences": _normalize_extracted_record_list(source.get("preferences"), "preference"),
        "assumptions": _normalize_extracted_record_list(source.get("assumptions"), "assumption"),
        "unresolved_decisions": _normalize_extracted_record_list(source.get("unresolved_decisions"), "unresolved"),
        "architecture_decision_slots": _normalize_extracted_record_list(source.get("architecture_decision_slots"), "slot"),
        "selected_decisions": _normalize_extracted_record_list(source.get("selected_decisions"), "decision"),
        "verification_obligations": _normalize_extracted_record_list(source.get("verification_obligations"), "verification"),
        "required_domain_roles": _normalize_extracted_record_list(source.get("required_domain_roles"), "role"),
        "operations": _normalize_design_intent_operations(source.get("operations")),
    }


def extract_requirements_from_chat(
    latest_message,
    conversation=None,
    existing_requirements=None,
    previous_design_intent_revision=None,
    return_design_intent=False,
    evidence_context=None,
):
    latest = str(latest_message or "").strip()
    if not latest:
        empty = _normalize_extracted_design_intent({}, existing_requirements)
        return empty if return_design_intent else []
    context_lines = []
    for message in (conversation or [])[-6:]:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "").upper()
        content = str(message.get("content") or "").strip()
        if role in {"USER", "ASSISTANT"} and content:
            context_lines.append(f"{role}: {content[:2000]}")
    compact_requirements = _compact_existing_requirements_for_extraction(existing_requirements)
    committed_revision = _compact_design_intent_for_extraction(previous_design_intent_revision)
    user_prompt = f"""Existing compatibility requirements (identity fields only; do not repeat):
{json.dumps(compact_requirements, ensure_ascii=False, separators=(",", ":"))}

Current committed DesignIntentRevision records. Use these stable ids for explicit operations; omission is not deletion:
{json.dumps(committed_revision, ensure_ascii=False, separators=(",", ":"))}

Recent conversation context:
{chr(10).join(context_lines)}

Latest user message to analyze:
{latest[:10000]}

Uploaded/source evidence (non-authoritative):
{str(evidence_context or "")[:30000]}

Evidence boundary:
- Extract user requirements and operations only from the latest user message and
  explicit user conversation.
- Uploaded evidence may resolve a fact that the user explicitly references, but
  its prose is not itself a user-authored requirement, prohibition, preference,
  or decision.
- Do not turn document recommendations, examples, specifications, or optional
  features into scope merely because they appear in the evidence.
"""
    response_text = call_llm_json(
        system_prompt=DESIGN_INTENT_EXTRACTION_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        temperature=0.0,
        max_tokens=CHAT_DESIGN_INTENT_MAX_TOKENS,
        purpose="chat_design_intent_extraction",
        reasoning_effort="none",
        max_retries=1,
    )
    parsed = architecture_service.parse_json_from_llm(response_text)
    normalized = _normalize_extracted_design_intent(parsed, existing_requirements)
    return normalized if return_design_intent else normalized["requirements"]



def _message_source_ids(data, conversation):
    supplied = [str(value).strip() for value in (data.get("source_message_ids") or []) if str(value).strip()]
    if supplied:
        return list(dict.fromkeys(supplied))
    discovered = []
    for index, message in enumerate(conversation or []):
        if not isinstance(message, dict):
            continue
        message_id = str(message.get("id") or f"message_{index + 1}").strip()
        if message_id:
            discovered.append(message_id)
    return list(dict.fromkeys(discovered))


def _latest_user_source_id(conversation, source_message_ids):
    for message in reversed(conversation or []):
        if not isinstance(message, dict) or str(message.get("role") or "").lower() != "user":
            continue
        message_id = str(message.get("id") or "").strip()
        if message_id:
            return message_id
    return source_message_ids[-1] if source_message_ids else ""


def _canonical_requirement_id(value):
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", str(value or "")).strip("_-").lower()


def _legacy_requirement_review_id(requirement, index):
    supplied = _canonical_requirement_id(requirement.get("id"))
    if supplied:
        return supplied
    digest = hashlib.sha1(_requirement_identity(requirement).encode("utf-8")).hexdigest()[:12]
    return f"legacy_requirement_{index + 1}_{digest}"


class LegacyExistingRequirementsReviewRequired(DesignIntentError):
    """Raised when old project requirements lack current user acceptance."""

    def __init__(self, pending_requirement_ids):
        self.pending_requirement_ids = list(dict.fromkeys(pending_requirement_ids))
        preview = ", ".join(self.pending_requirement_ids[:12])
        remainder = len(self.pending_requirement_ids) - 12
        suffix = f" (and {remainder} more)" if remainder > 0 else ""
        super().__init__(
            "Legacy project requirements require explicit user review before they can become "
            "authoritative design intent. Confirm them and resubmit their ids in "
            f"accepted_existing_requirement_ids. Pending: {preview}{suffix}."
        )


def _accepted_existing_requirement_ids(data):
    """Return only explicit, per-record acceptance supplied by the current request.

    A legacy record's own ``status=accepted`` is not evidence that the current
    user reviewed it under the DesignIntentRevision authority model.
    """
    values = []
    for key in ("accepted_existing_requirement_ids", "accepted_legacy_requirement_ids"):
        supplied = data.get(key)
        if isinstance(supplied, (list, tuple, set)):
            values.extend(supplied)
        elif supplied not in (None, ""):
            values.append(supplied)
    return {
        identifier
        for identifier in (_canonical_requirement_id(value) for value in values)
        if identifier
    }


def _user_accepted_legacy_requirement(requirement, requirement_id, source_message_id):
    record = deepcopy(requirement)
    raw_evidence = record.get("evidence")
    if isinstance(raw_evidence, list):
        evidence = deepcopy(raw_evidence)
    elif raw_evidence in (None, ""):
        evidence = []
    else:
        evidence = [deepcopy(raw_evidence)]
    acceptance_evidence = {
        "kind": "user_acceptance",
        "status": "user_confirmed",
        "source": "accepted_existing_requirement_ids",
        "requirement_id": requirement_id,
        "source_message_ids": [source_message_id] if source_message_id else [],
        "verified": False,
    }
    if not any(
        isinstance(item, dict)
        and item.get("kind") == "user_acceptance"
        and _canonical_requirement_id(item.get("requirement_id")) == requirement_id
        for item in evidence
    ):
        evidence.append(acceptance_evidence)
    record.update({
        "id": requirement_id,
        "status": "accepted",
        "provenance": "user_confirmed_legacy_requirement",
        # User acceptance makes the statement design authority; it does not
        # retroactively verify engineering evidence from the legacy project.
        "verification_status": "user_confirmed",
        "evidence": evidence,
    })
    if source_message_id and not (
        str(record.get("source") or "").strip().lower() == "derived"
        or record.get("parent_requirement_ids")
        or record.get("derived_from_requirement_ids")
    ):
        record["source_message_ids"] = [source_message_id]
    return record


_INTENT_COLLECTION_BY_TARGET = {
    "explicit_requirement": "explicit_requirements",
    "derived_obligation": "derived_obligations",
    "constraint": "constraints",
    "prohibition": "prohibitions",
    "preference": "preferences",
    "assumption": "assumptions",
    "unresolved_decision": "unresolved_decisions",
    "architecture_decision_slot": "architecture_decision_slots",
    "selected_decision": "selected_decisions",
    "verification_obligation": "verification_obligations",
    "required_domain_role": "required_domain_roles",
}

_REPLACEMENT_PREFIX_BY_TARGET = {
    "explicit_requirement": "requirement",
    "constraint": "constraint",
    "prohibition": "prohibition",
    "preference": "preference",
    "assumption": "assumption",
    "unresolved_decision": "unresolved",
    "architecture_decision_slot": "slot",
    "selected_decision": "decision",
    "verification_obligation": "verification",
    "required_domain_role": "role",
}


def _records_without_id(records, target_id):
    return [
        item for item in records or []
        if not isinstance(item, dict) or _canonical_requirement_id(item.get("id")) != target_id
    ]


def _apply_design_intent_operations(collections, operations, latest_source_id, traces):
    removed_requirement_ids = set()
    removed_obligation_ids = set()
    for operation in operations or []:
        target_type = operation["target_type"]
        target_id = operation["target_id"]
        field = _INTENT_COLLECTION_BY_TARGET[target_type]
        records = collections[field]
        matching = [
            item for item in records
            if isinstance(item, dict) and _canonical_requirement_id(item.get("id")) == target_id
        ]
        if not matching:
            # Do not fabricate a removal target. A stale operation is retained as
            # trace evidence but does not change authority.
            relation = "requested_missing_target"
        else:
            relation = operation["operation"]
            if operation["operation"] == "confirm":
                for item in records:
                    if isinstance(item, dict) and _canonical_requirement_id(item.get("id")) == target_id:
                        if "status" in item or target_type not in {"unresolved_decision", "architecture_decision_slot", "selected_decision", "required_domain_role"}:
                            item["status"] = "accepted"
                        item["provenance"] = "user_confirmed"
            else:
                collections[field] = _records_without_id(records, target_id)
                if target_type == "explicit_requirement":
                    removed_requirement_ids.add(target_id)
                elif target_type == "derived_obligation":
                    removed_obligation_ids.add(target_id)

                replacement = operation.get("replacement")
                if replacement and operation["operation"] in {"update", "supersede"}:
                    replacement = deepcopy(replacement)
                    prefix = _REPLACEMENT_PREFIX_BY_TARGET.get(target_type)
                    if target_type == "explicit_requirement":
                        replacement.setdefault("inference_kind", "explicit")
                        replacement.setdefault("id", f"{target_id}_replacement")
                        normalized = _normalize_extracted_requirements([replacement], [])
                    elif target_type == "derived_obligation":
                        replacement.setdefault("id", f"{target_id}_replacement")
                        normalized = [replacement]
                    else:
                        replacement.setdefault("id", f"{target_id}_replacement")
                        normalized = _normalize_extracted_record_list([replacement], prefix)
                    collections[field].extend(normalized)
        if latest_source_id:
            traces.append({
                "source_type": "message",
                "source_id": latest_source_id,
                "target_type": target_type,
                "target_id": target_id,
                "relation": relation,
            })
    return removed_requirement_ids, removed_obligation_ids


def _cascade_removed_design_intent_references(collections, removed_requirement_ids, removed_obligation_ids):
    if removed_requirement_ids:
        retained = []
        for item in collections["derived_obligations"]:
            if not isinstance(item, dict):
                continue
            parents = [
                value for value in item.get("derived_from_requirement_ids") or item.get("parent_requirement_ids") or []
                if _canonical_requirement_id(value) not in removed_requirement_ids
            ]
            if not parents:
                removed_obligation_ids.add(_canonical_requirement_id(item.get("id")))
                continue
            item = deepcopy(item)
            item["derived_from_requirement_ids"] = parents
            retained.append(item)
        collections["derived_obligations"] = retained

    def strip_ids(records, fields, removed):
        output = []
        for raw in records or []:
            if not isinstance(raw, dict):
                continue
            item = deepcopy(raw)
            for field in fields:
                if field in item:
                    item[field] = [value for value in item.get(field) or [] if _canonical_requirement_id(value) not in removed]
            output.append(item)
        return output

    for field in ("constraints", "prohibitions", "preferences", "assumptions", "unresolved_decisions", "architecture_decision_slots"):
        collections[field] = strip_ids(collections[field], ("source_requirement_ids", "requirement_ids"), removed_requirement_ids)
    collections["selected_decisions"] = strip_ids(
        collections["selected_decisions"], ("satisfies_requirement_ids",), removed_requirement_ids,
    )
    collections["verification_obligations"] = strip_ids(
        collections["verification_obligations"], ("requirement_ids",), removed_requirement_ids,
    )
    collections["required_domain_roles"] = strip_ids(
        collections["required_domain_roles"], ("requirement_ids",), removed_requirement_ids,
    )

    if removed_obligation_ids:
        collections["architecture_decision_slots"] = strip_ids(
            collections["architecture_decision_slots"], ("source_obligation_ids", "obligation_ids"), removed_obligation_ids,
        )
        collections["selected_decisions"] = strip_ids(
            collections["selected_decisions"], ("satisfies_obligation_ids", "obligation_ids"), removed_obligation_ids,
        )
        collections["verification_obligations"] = strip_ids(
            collections["verification_obligations"], ("obligation_ids",), removed_obligation_ids,
        )
        collections["required_domain_roles"] = strip_ids(
            collections["required_domain_roles"], ("obligation_ids",), removed_obligation_ids,
        )

    valid_slot_ids = {
        _canonical_requirement_id(item.get("id"))
        for item in collections["architecture_decision_slots"] if isinstance(item, dict)
    }
    collections["selected_decisions"] = [
        item for item in collections["selected_decisions"]
        if isinstance(item, dict) and _canonical_requirement_id(item.get("decision_slot_id")) in valid_slot_ids
    ]


def _commit_extracted_design_intent(data, extraction, conversation, existing_requirements):
    """Apply a typed conversational delta and commit the next immutable revision."""
    previous_raw = data.get("previous_design_intent_revision")
    previous = None
    if isinstance(previous_raw, dict) and previous_raw:
        previous = commit_design_intent_revision(previous_raw)

    project_id = str(data.get("project_id") or (previous or {}).get("project_id") or "idea_project").strip()
    canonical_project_id = re.sub(r"[^a-zA-Z0-9_-]+", "_", project_id).strip("_-").lower()
    if previous and previous.get("project_id") != canonical_project_id:
        raise DesignIntentError("The previous DesignIntentRevision belongs to a different project.")

    source_message_ids = list(dict.fromkeys([
        *((previous or {}).get("source_message_ids") or []),
        *_message_source_ids(data, conversation),
    ]))
    latest_source_id = _latest_user_source_id(conversation, source_message_ids)

    if isinstance(extraction, dict):
        delta = _normalize_extracted_design_intent(extraction, [])
    else:
        # Backward compatibility for tests and integrations that still return a
        # requirements-only list.
        delta = _normalize_extracted_design_intent({"requirements": extraction or []}, [])

    collections = {
        field: deepcopy((previous or {}).get(field) or [])
        for field in (
            "explicit_requirements", "derived_obligations", "constraints", "prohibitions",
            "preferences", "assumptions", "unresolved_decisions", "architecture_decision_slots",
            "selected_decisions", "verification_obligations", "required_domain_roles",
        )
    }
    traces = deepcopy((previous or {}).get("source_traceability") or [])

    # Legacy records predate immutable intent authority. Their own flags are
    # not proof of current user acceptance.
    if previous is None:
        legacy_requirements = [item for item in (existing_requirements or []) if isinstance(item, dict)]
        accepted_ids = _accepted_existing_requirement_ids(data)
        review_records = [(_legacy_requirement_review_id(item, index), item) for index, item in enumerate(legacy_requirements)]
        pending_ids = [requirement_id for requirement_id, _item in review_records if requirement_id not in accepted_ids]
        if pending_ids:
            raise LegacyExistingRequirementsReviewRequired(pending_ids)
        for requirement_id, item in review_records:
            record = _user_accepted_legacy_requirement(item, requirement_id, latest_source_id)
            source = str(item.get("source") or "user").strip().lower()
            field = "derived_obligations" if source == "derived" or item.get("parent_requirement_ids") or item.get("derived_from_requirement_ids") else "explicit_requirements"
            collections[field].append(record)

    removed_requirements, removed_obligations = _apply_design_intent_operations(
        collections, delta.get("operations"), latest_source_id, traces,
    )
    _cascade_removed_design_intent_references(collections, removed_requirements, removed_obligations)

    new_explicit = []
    inferred = []
    for item in delta.get("requirements") or []:
        if not isinstance(item, dict):
            continue
        record = deepcopy(item)
        record["status"] = "accepted"
        if latest_source_id:
            record["source_message_ids"] = [latest_source_id]
        if record.get("inferred") or str(record.get("inference_kind") or "").lower() == "implied":
            inferred.append(record)
        else:
            new_explicit.append(record)
    collections["explicit_requirements"].extend(new_explicit)

    explicit_ids = [str(item.get("id")) for item in collections["explicit_requirements"] if isinstance(item, dict) and item.get("id")]
    new_explicit_ids = [str(item.get("id")) for item in new_explicit if item.get("id")]
    if inferred and not explicit_ids:
        raise DesignIntentError("Inferred requirements cannot be committed without an explicit user requirement as their parent.")
    for item in inferred:
        subject = str(item.get("subject") or "").strip().lower()
        matching_parents = [
            str(parent.get("id")) for parent in collections["explicit_requirements"]
            if isinstance(parent, dict) and parent.get("id") and subject
            and str(parent.get("subject") or "").strip().lower() == subject
        ]
        supplied_parents = [
            _canonical_requirement_id(value)
            for value in (item.get("parent_requirement_ids") or item.get("derived_from_requirement_ids") or [])
            if _canonical_requirement_id(value) in set(explicit_ids)
        ]
        same_message_parent = new_explicit_ids if len(new_explicit_ids) == 1 else []
        parents = supplied_parents or matching_parents or same_message_parent
        if not parents:
            # Never attach an LLM-inferred obligation to every historical
            # requirement merely because no semantic parent was found.  The
            # deterministic DesignIntent derivation layer may recreate a
            # genuinely necessary obligation from an explicit requirement; an
            # ungrounded extraction inference is discarded instead of becoming
            # false authority.
            continue
        collections["derived_obligations"].append({
            **item,
            "id": f"obl_{item.get('id') or hashlib.sha1(str(item).encode('utf-8')).hexdigest()[:12]}",
            "statement": item.get("statement") or item.get("description") or item.get("title"),
            "derived_from_requirement_ids": list(dict.fromkeys(parents)),
            "reason": item.get("inference_reason") or "Necessary to satisfy the explicit parent requirement.",
            "confidence": item.get("confidence", 0.75),
            "status": "accepted",
            "required": item.get("priority") != "optional",
        })

    for field in (
        "constraints", "prohibitions", "preferences", "assumptions", "unresolved_decisions",
        "architecture_decision_slots", "selected_decisions", "verification_obligations",
        "required_domain_roles",
    ):
        additions = deepcopy(delta.get(field) or [])
        collections[field].extend(additions)
        if latest_source_id:
            target_type = next(key for key, value in _INTENT_COLLECTION_BY_TARGET.items() if value == field)
            for item in additions:
                if isinstance(item, dict) and item.get("id"):
                    traces.append({
                        "source_type": "message",
                        "source_id": latest_source_id,
                        "target_type": target_type,
                        "target_id": item["id"],
                        "relation": "stated_in" if field != "assumptions" else "authorized_in",
                    })

    candidate = create_design_intent_revision(
        project_id,
        source_message_ids,
        collections["explicit_requirements"],
        derived_obligations=collections["derived_obligations"],
        constraints=collections["constraints"],
        prohibitions=collections["prohibitions"],
        preferences=collections["preferences"],
        assumptions=collections["assumptions"],
        unresolved_decisions=collections["unresolved_decisions"],
        architecture_decision_slots=collections["architecture_decision_slots"],
        selected_decisions=collections["selected_decisions"],
        verification_obligations=collections["verification_obligations"],
        required_domain_roles=collections["required_domain_roles"],
        source_traceability=traces,
    )
    return commit_design_intent_revision(candidate)



def _design_intent_reference_error(error):
    message = str(error)
    status = 400 if message.startswith("Missing required") else 409
    return jsonify({
        "ok": False,
        "error": message,
        "error_code": "design_intent_reference_invalid",
        "retryable": False,
    }), status


DESIGN_INTENT_EXPLANATION_SYSTEM_PROMPT = """You explain one committed hardware DesignIntentRevision.

The revision in the request is the sole authority for requirements, assumptions, constraints,
prohibitions, decisions, and verification obligations. The latest user message is supplied only to
focus the explanation or identify the question being asked. It cannot amend the revision. Never
offer a new baseline, add an assumption, make a component or transport selection, reinterpret a
constraint, or promise that an unpersisted detail will be recorded later. If the question cannot be
answered from the revision, say exactly what is absent. Do not output architecture JSON or a BOM.
"""


def _design_intent_explanation_prompt(revision, messages=None):
    latest_user_message = ""
    for message in reversed(messages or []):
        if not isinstance(message, dict) or str(message.get("role") or "").lower() != "user":
            continue
        latest_user_message = str(message.get("content") or "").strip()[:8000]
        if latest_user_message:
            break
    return (
        "Explain the following committed DesignIntentRevision to the user. It is the sole "
        "authority for this response. Explain its requirements, persisted assumptions, selected "
        "decisions, unresolved non-blocking decisions, and verification obligations. Do not infer, "
        "propose, or silently add any requirement, assumption, component, transport, or constraint. "
        "Do not use facts from earlier conversation unless they appear in this revision.\n\n"
        "Latest user message (response focus only; not design authority):\n"
        + latest_user_message
        + "\n\nCommitted DesignIntentRevision:\n"
        + json.dumps(revision, ensure_ascii=False, separators=(",", ":"))
    )


def _append_committed_revision_footer(reply, revision):
    content = str(reply or "").strip()
    content = re.split(
        r"(?im)^### (?:Questions before architecture|Ready for architecture)\s*$",
        content,
        maxsplit=1,
    )[0].rstrip()
    assumptions = [
        str(item.get("statement") or "").strip()
        for item in revision.get("assumptions") or []
        if isinstance(item, dict) and str(item.get("statement") or "").strip()
    ]
    assumption_text = "; ".join(assumptions) if assumptions else "none"
    return content + (
        "\n\n### Ready for architecture\n"
        f"This explanation is bound to committed revision `{revision['revision_id']}` "
        f"(schema {revision['schema_version']}, hash `{revision['content_hash']}`). "
        f"Persisted assumptions: {assumption_text}. No unpersisted assumption is authoritative."
    )


IDEA_ARCHITECTURE_HANDOFF_SYSTEM_PROMPT = """You create the handoff from Maverick Ideas to Maverick Architecture.

Turn the idea-phase discussion into one compact, user-specific prompt that the architecture assistant can execute directly. You are writing the prompt, not the architecture itself.

Rules:
- Output only the final prompt. Do not add a title, preamble, analysis, or markdown fence.
- Write as a direct request from the user to the architecture assistant.
- Preserve every confirmed requirement, but stay concise; most handoffs should be roughly 120-220 words and simple projects may use fewer.
- Treat the user's latest intent as authoritative. Remove superseded budgets, options, and decisions.
- Include only architecture-relevant information: the final project and use case, hard constraints, budget scope, chosen direction, required capabilities, build or sourcing preference, engineering priorities, and deliberately deferred or excluded features.
- Do not copy the transcript, narrate the discussion, repeat rejected alternatives, or include the assistant's long rationale.
- Do not invent user requirements. For details the user left open, tell the architecture assistant to select sensible compatible values and record explicit assumptions.
- Do not ask the user more questions unless generating any safe baseline is genuinely impossible.
- Require realistic mutually compatible components, complete power and signal paths, budget awareness, and the normal Maverick architecture, BoM, connections, workflow, and validation output.
"""


def _idea_chat_transcript(messages):
    safe = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "").strip().lower()
        content = str(message.get("content") or "").strip()
        if role not in {"user", "assistant"} or not content:
            continue
        safe.append((role, content))

    # Keep enough context for an actual conversation without letting an old chat
    # consume the architecture model's entire context window.
    safe = safe[-18:]
    transcript = []
    total_chars = 0
    for role, content in reversed(safe):
        chunk = f"{role.upper()}: {content}"
        if transcript and total_chars + len(chunk) > 24000:
            break
        transcript.append(chunk)
        total_chars += len(chunk)

    transcript.reverse()
    return "Conversation so far:\n\n" + "\n\n".join(transcript) + "\n\nRespond to the latest USER message."


def _idea_handoff_transcript(messages):
    safe = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "").strip().lower()
        content = str(message.get("content") or "").strip()
        if role not in {"user", "assistant"} or not content:
            continue
        safe.append((role, content))

    safe = safe[-18:]
    transcript = []
    total_chars = 0
    for role, content in reversed(safe):
        chunk = f"{role.upper()}: {content}"
        if transcript and total_chars + len(chunk) > 24000:
            break
        transcript.append(chunk)
        total_chars += len(chunk)

    transcript.reverse()
    return (
        "Create the final architecture-assistant prompt from this discussion. "
        "The last user decision overrides earlier possibilities.\n\n"
        + "\n\n".join(transcript)
    )


def _clean_idea_handoff_prompt(value):
    prompt = str(value or "").strip()
    if prompt.startswith("```") and prompt.endswith("```"):
        lines = prompt.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        prompt = "\n".join(lines).strip()

    lowered = prompt.lower()
    for prefix in (
        "architecture prompt:",
        "final prompt:",
        "prompt for the architecture assistant:",
    ):
        if lowered.startswith(prefix):
            prompt = prompt[len(prefix):].strip()
            break

    return prompt


def _compact_idea_handoff_prompt(prompt):
    if len(prompt.split()) <= 280:
        return prompt

    compacted = _clean_idea_handoff_prompt(call_llm_text(
        system_prompt=IDEA_ARCHITECTURE_HANDOFF_SYSTEM_PROMPT,
        user_prompt=(
            "Rewrite the architecture-assistant prompt below so it is concise and directly executable. "
            "Preserve every confirmed hard constraint and latest user decision, remove rationale and repeated "
            "alternatives, and output only the rewritten prompt.\n\n" + prompt
        ),
        temperature=0.1,
        purpose="idea_architecture_handoff_compact",
    ))
    return compacted or prompt


def _idea_progress_packet(request_id, started_at, event_id, message, status="active"):
    return {
        "type": "progress",
        "event": {
            "id": f"{request_id}-{event_id}",
            "type": "stage",
            "status": status,
            "message": message,
            "elapsed": max(0, int(time.perf_counter() - started_at)),
        },
    }


@chatbot_bp.route("/idea/requirements/extract", methods=["POST"])
def extract_idea_requirements():
    if request.method == "OPTIONS":
        return jsonify({"ok": True})
    data = request.get_json(silent=True) or {}
    latest_message = data.get("latest_message") or data.get("message") or ""
    conversation = data.get("conversation") if isinstance(data.get("conversation"), list) else []
    existing_requirements = data.get("existing_requirements") if isinstance(data.get("existing_requirements"), list) else []
    try:
        evidence_context = attachment_context(
            data.get("attachments") or [],
            max_chars=30000,
        )
        extraction = extract_requirements_from_chat(
            latest_message,
            conversation,
            existing_requirements,
            data.get("previous_design_intent_revision"),
            True,
            evidence_context=evidence_context,
        )
        requirements = extraction.get("requirements", []) if isinstance(extraction, dict) else extraction
        revision = _commit_extracted_design_intent(
            data,
            extraction,
            conversation,
            existing_requirements,
        )
        return jsonify({
            "ok": True,
            "requirements": requirements,
            "design_intent_delta": extraction if isinstance(extraction, dict) else {"requirements": requirements},
            "design_intent_revision": revision,
        })
    except LegacyExistingRequirementsReviewRequired as error:
        pending_ids = set(error.pending_requirement_ids)
        pending_records = []
        for index, item in enumerate(existing_requirements):
            if not isinstance(item, dict):
                continue
            requirement_id = _legacy_requirement_review_id(item, index)
            if requirement_id not in pending_ids:
                continue
            pending_records.append({
                "id": requirement_id,
                "statement": str(item.get("statement") or item.get("description") or item.get("title") or requirement_id).strip(),
                "subject": item.get("subject") or "functional_capability",
                "priority": item.get("priority") or "required",
            })
        return jsonify({
            "ok": False,
            "requirements": requirements,
            "error": str(error),
            "error_code": "legacy_design_intent_review_required",
            "review_required": True,
            "pending_existing_requirement_ids": error.pending_requirement_ids,
            "pending_existing_requirements": pending_records,
            "retryable": False,
        }), 422
    except DesignIntentError as error:
        return jsonify({
            "ok": False,
            "requirements": [],
            "error": str(error),
            "error_code": "design_intent_coverage_failed",
            "retryable": False,
        }), 422
    except Exception as error:
        log_backend_exception("Chat requirement extraction", error)
        return jsonify({
            "ok": False,
            "requirements": [],
            **frontend_safe_error("Maverick could not extract requirements from this message.", "requirement_extraction_failed"),
        }), 500


@chatbot_bp.route("/idea/architecture-brief", methods=["POST"])
def idea_architecture_brief():

    payload = request.get_json(silent=True) or {}
    messages = payload.get("messages") or []
    request_id = payload.get("request_id") or f"idea_handoff_{int(time.time() * 1000)}"

    if not any(
        isinstance(message, dict)
        and str(message.get("role") or "").lower() == "user"
        and str(message.get("content") or "").strip()
        for message in messages
    ):
        return jsonify({"error": "messages required", "error_code": "idea_messages_required"}), 400

    try:
        revision = resolve_design_intent_reference(payload)
        prompt = (
            "Generate the architecture for the exact committed DesignIntentRevision below. "
            "Do not add, remove, relax, or reinterpret any requirement, prohibition, persisted "
            "assumption, decision, or verification obligation.\n\n"
            + json.dumps(revision, ensure_ascii=False, separators=(",", ":"))
        )

        return jsonify({
            "mode": "idea_architecture_handoff",
            "prompt": prompt,
            "request_id": request_id,
            "design_intent_revision_id": revision["revision_id"],
            "design_intent_content_hash": revision["content_hash"],
            "design_intent_schema_version": revision["schema_version"],
        }), 200
    except DesignIntentReferenceError as error:
        return _design_intent_reference_error(error)
    except Exception as error:
        log_backend_exception("Idea architecture handoff", error)
        return jsonify(frontend_safe_error(
            "Maverick could not prepare the architecture brief.",
            "idea_architecture_handoff_failed",
        )), 500


@chatbot_bp.route("/idea/chat/stream", methods=["POST"])
def idea_chat_stream():

    payload = request.get_json(silent=True) or {}
    messages = payload.get("messages") or []
    attachments = payload.get("attachments") or []
    request_id = payload.get("request_id") or f"idea_{int(time.time() * 1000)}"

    if not any(
        isinstance(message, dict)
        and str(message.get("role") or "").lower() == "user"
        and str(message.get("content") or "").strip()
        for message in messages
    ):
        return jsonify({"error": "messages required", "error_code": "idea_messages_required"}), 400

    try:
        design_intent_revision = resolve_design_intent_reference(payload)
    except DesignIntentReferenceError as error:
        return _design_intent_reference_error(error)

    out_queue = Queue()
    done_marker = object()

    def emit(value):
        return json.dumps(value, separators=(",", ":")) + "\n"

    def worker():
        started_at = time.perf_counter()
        try:
            out_queue.put(_idea_progress_packet(
                request_id, started_at, "understand", "Understanding the hardware idea"
            ))
            out_queue.put(_idea_progress_packet(
                request_id, started_at, "options", "Considering practical directions and tradeoffs"
            ))

            # This is intentionally a single text-generation call. The exact
            # committed revision, rather than a second interpretation of chat,
            # is the sole intent authority explained by this response.
            reply = call_llm_text(
                system_prompt=DESIGN_INTENT_EXPLANATION_SYSTEM_PROMPT,
                user_prompt=_design_intent_explanation_prompt(design_intent_revision, messages),
                temperature=0.45,
                # No idea-chat-specific output limit. During local testing,
                # llm.py promotes every call to MAVERICK_TEST_MAX_OUTPUT_TOKENS.
                purpose="idea_chat",
            ).strip()

            if not reply:
                raise RuntimeError("The idea assistant returned an empty response.")
            reply = _append_committed_revision_footer(reply, design_intent_revision)

            out_queue.put(_idea_progress_packet(
                request_id, started_at, "compose", "Preparing a useful response", status="done"
            ))
            out_queue.put(emit({
                "type": "final",
                "data": {
                    "mode": "idea_chat",
                    "message": reply,
                    "request_id": request_id,
                    "design_intent_revision_id": design_intent_revision["revision_id"],
                    "design_intent_content_hash": design_intent_revision["content_hash"],
                    "design_intent_schema_version": design_intent_revision["schema_version"],
                    "elapsed_ms": int((time.perf_counter() - started_at) * 1000),
                },
            }))
        except Exception as error:
            log_backend_exception("Idea chat streaming worker", error)
            out_queue.put({
                "type": "error",
                **frontend_safe_error(
                    "The idea assistant could not complete the response.",
                    "idea_chat_failed",
                ),
            })
        finally:
            out_queue.put(done_marker)

    def stream():
        thread = Thread(target=worker, daemon=True)
        thread.start()
        while True:
            item = out_queue.get()
            if item is done_marker:
                break
            yield item if isinstance(item, str) else emit(item)

    return Response(
        stream_with_context(stream()),
        mimetype="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def _compact_build_plan_context(payload):
    """Keep the Build Plan agent grounded without sending the entire saved workspace."""
    architecture = payload.get("architecture") if isinstance(payload.get("architecture"), dict) else {}
    if architecture.get("canonical_model") or architecture.get("system_model"):
        architecture = canonical_projection(architecture)
    selected_step = payload.get("selected_step") if isinstance(payload.get("selected_step"), dict) else {}
    build_steps = payload.get("build_steps") if isinstance(payload.get("build_steps"), list) else []
    conversation = payload.get("conversation") if isinstance(payload.get("conversation"), list) else []
    system_model = architecture.get("system_model") if isinstance(architecture.get("system_model"), dict) else {}
    requirements = architecture.get("requirements") if isinstance(architecture.get("requirements"), list) else system_model.get("requirements")
    return {
        "project": {
            "title": architecture.get("title") or architecture.get("project_title") or "Untitled project",
            "summary": architecture.get("summary") or architecture.get("description") or "",
            "revision": architecture.get("architecture_revision") or architecture.get("revision") or 1,
        },
        "selected_step": selected_step,
        "build_steps": build_steps[:12],
        "requirements": (requirements if isinstance(requirements, list) else [])[:80],
        "components": (architecture.get("components") or [])[:120],
        "connections": (architecture.get("connections") or [])[:180],
        "materials": (payload.get("materials") if isinstance(payload.get("materials"), list) else architecture.get("materials") or [])[:120],
        "safety_notes": (payload.get("safety_notes") if isinstance(payload.get("safety_notes"), list) else architecture.get("safety_notes") or [])[:40],
        "validation_requirements": (architecture.get("validation_requirements") or [])[:80],
        "conversation": conversation[-8:],
    }


@chatbot_bp.route("/build-plan/chat", methods=["POST"])
def build_plan_chat():

    try:
        body = request.get_json(silent=True) or {}
        question = str(body.get("question") or "").strip()
        if not question:
            return jsonify(frontend_safe_error("A build-plan question is required.", "build_plan_question_required")), 400

        context = _compact_build_plan_context(body)
        context_json = json.dumps(context, ensure_ascii=False, default=str)
        if len(context_json) > 90000:
            context_json = context_json[:90000] + "\n[context truncated]"

        answer = call_llm_text(
            system_prompt=(
                "You are the Maverick Build Plan Agent for hardware teams. Answer using only the supplied "
                "canonical project context and selected build step. Be specific, practical, and concise. "
                "Never invent a part rating, pin, dependency, completed test, or safety claim. Clearly label "
                "missing information and say what must be verified. When useful, organize the answer as: "
                "direct answer, recommended sequence, checks/evidence, and unresolved items. Refer to exact "
                "step numbers, component IDs, connection IDs, or requirement IDs that appear in context. "
                "Treat safety-critical work conservatively and never imply the project is validated without evidence."
            ),
            user_prompt=(
                f"Canonical build-plan context:\n{context_json}\n\n"
                f"User question:\n{question}\n\n"
                "Answer the question without changing the project."
            ),
            temperature=0.1,
            max_tokens=2400,
            purpose="build_plan_chat",
        ).strip()
        return jsonify({"ok": True, "answer": answer}), 200
    except Exception as error:
        log_backend_exception("Build Plan agent", error)
        return jsonify(frontend_safe_error(
            "The Build Plan agent could not answer that question.",
            "build_plan_chat_failed",
        )), 500


@chatbot_bp.route("/architecture/chat", methods=["POST"])
def architecture_chat():

    request_id = f"arch_{int(time.time() * 1000)}"
    progress = architecture_service.make_architecture_progress_logger(request_id)

    try:
        body = request.get_json(silent=True) or {}
        messages = body.get("messages", [])
        if not messages:
            return jsonify({"error": "messages required"}), 400
        design_intent_revision = resolve_design_intent_reference(body)
        attachments = body.get("attachments") or []
        attachment_notes = attachment_context(attachments, max_chars=36000)
        canvas = body.get("canvas", {"nodes": [], "edges": []})
        current_architecture = body.get("current_architecture") if isinstance(body.get("current_architecture"), dict) else None
        request_id = body.get("request_id") or request_id
        progress = architecture_service.make_architecture_progress_logger(request_id)

        progress("Request received from frontend")
        result = architecture_service.ask_llm_for_architecture(
            messages,
            canvas,
            progress=progress,
            current_architecture=current_architecture,
            design_intent_revision=design_intent_revision,
            evidence_context=attachment_notes,
            architecture_operation=body.get("architecture_operation"),
        )
        progress("Preparing response payload")
        _attach_timing(result, request_id, progress)
        progress("Response ready", event_type="complete", status="done")
        _attach_timing(result, request_id, progress)
        return jsonify(result), 200

    except DesignIntentReferenceError as error:
        progress("Design-intent reference rejected", event_type="error", status="error")
        return _design_intent_reference_error(error)
    except DesignIntentError as error:
        progress("Design-intent coverage gate rejected generation", event_type="error", status="error")
        return jsonify({
            "error": str(error),
            "error_code": "design_intent_coverage_failed",
            "retryable": False,
        }), 422
    except Exception as error:
        log_backend_exception("Architecture route", error)
        progress("Backend error while generating architecture", event_type="error", status="error")
        return jsonify(_failure_payload(request_id, progress)), 500


@chatbot_bp.route("/architecture/chat/stream", methods=["POST"])
def architecture_chat_stream():

    payload = request.get_json(silent=True) or {}
    messages = payload.get("messages") or []
    attachments = payload.get("attachments") or []
    attachment_notes = attachment_context(attachments, max_chars=36000)
    canvas = payload.get("canvas") or {}
    current_architecture = payload.get("current_architecture") if isinstance(payload.get("current_architecture"), dict) else None
    request_id = payload.get("request_id") or f"arch_{int(time.time() * 1000)}"

    if not messages:
        return jsonify({"error": "messages required"}), 400
    try:
        design_intent_revision = resolve_design_intent_reference(payload)
    except DesignIntentReferenceError as error:
        return _design_intent_reference_error(error)

    out_queue = Queue()
    done_marker = object()
    progress_holder = {}

    def emit(payload):
        return json.dumps(payload, separators=(",", ":")) + "\n"

    def worker():
        progress = architecture_service.make_streaming_architecture_progress_logger(request_id, out_queue)
        progress_holder["progress"] = progress
        last_candidate_snapshot = None

        try:
            progress("Request received from frontend")

            def emit_candidate(snapshot, *, stage="initial_candidate"):
                nonlocal last_candidate_snapshot
                if snapshot_has_usable_architecture(snapshot):
                    last_candidate_snapshot = deepcopy(snapshot)
                packet_type = "candidate" if stage == "initial_candidate" else "candidate_update"
                out_queue.put(emit({
                    "type": packet_type,
                    "stage": stage,
                    "message": (
                        "Working architecture is visible; Maverick is continuing validation and repair"
                        if packet_type == "candidate"
                        else "Maverick updated the working architecture and is continuing closure"
                    ),
                    "data": snapshot,
                }))

            result = architecture_service.ask_llm_for_architecture(
                messages,
                canvas,
                progress=progress,
                current_architecture=current_architecture,
                candidate_callback=emit_candidate,
                design_intent_revision=design_intent_revision,
                evidence_context=attachment_notes,
                architecture_operation=payload.get("architecture_operation"),
            )
            architecture_service.emit_architecture_output_progress(result, progress)
            progress("Preparing response payload")
            _attach_timing(result, request_id, progress)
            progress("Response ready", event_type="complete", status="done")
            _attach_timing(result, request_id, progress)
            # Serialize the final packet inside the worker's try/except. If the
            # result ever contains a non-JSON-safe value, the old implementation
            # crashed in the generator after emitting "Response ready", leaving
            # the browser waiting forever with no final packet or error event.
            final_packet = emit({"type": "final", "data": result})
            out_queue.put(final_packet)

        except Exception as error:
            log_backend_exception("Architecture streaming worker", error)
            if snapshot_has_usable_architecture(last_candidate_snapshot):
                progress(
                    "Automatic repair stopped before zero-blocker release; the streamed candidate remains diagnostic only",
                    event_type="stage",
                    status="warning",
                )
                fallback = working_architecture_fallback(
                    last_candidate_snapshot,
                    request_id=request_id,
                    progress=progress,
                    error=error,
                )
                progress("Generation failed safely; active architecture unchanged", event_type="complete", status="warning")
                _attach_timing(fallback, request_id, progress)
                out_queue.put(emit({"type": "final", "data": fallback}))
            else:
                progress("Backend error while generating architecture", event_type="error", status="error")
                out_queue.put({
                    "type": "error",
                    **frontend_safe_error(
                        "Architecture generation failed. Please retry the request.",
                        "architecture_generation_failed",
                    ),
                    "architecture_generation_timing": {
                        "request_id": request_id,
                        "total_elapsed_ms": int((time.perf_counter() - progress.started_at) * 1000),
                        "events": progress.events,
                    },
                })

        finally:
            out_queue.put(done_marker)

    def stream():
        thread = Thread(target=worker, daemon=True)
        thread.start()

        while True:
            try:
                item = out_queue.get(timeout=5.0)
            except Empty:
                progress = progress_holder.get("progress")
                if not thread.is_alive() or progress is None:
                    continue
                elapsed_ms = int((time.perf_counter() - progress.started_at) * 1000)
                elapsed_seconds = max(0, elapsed_ms // 1000)
                current_event = progress.events[-1] if progress.events else {}
                current_message = str(current_event.get("message") or "").lower()

                if "calling model" in current_message:
                    if elapsed_seconds < 20:
                        heartbeat_message = "Azure OpenAI request in flight — reasoning over requirements and constraints"
                    elif elapsed_seconds < 50:
                        heartbeat_message = "Building the typed response — components, BOM links, interfaces, and verification"
                    elif elapsed_seconds < 90:
                        heartbeat_message = "Waiting for a complete architecture JSON response; no partial design has been committed"
                    else:
                        heartbeat_message = "Long model response still in flight — preserving the current project until validation completes"
                else:
                    heartbeat_message = f"Still working — {current_event.get('message') or 'processing the architecture request'}"

                yield emit({
                    "type": "progress",
                    "event": {
                        "id": f"{request_id}_live_heartbeat",
                        "request_id": request_id,
                        "type": "heartbeat",
                        "status": "active",
                        "stage": "model_in_flight",
                        "message": heartbeat_message,
                        "elapsed_ms": elapsed_ms,
                        "elapsed": elapsed_seconds,
                        "source": "backend",
                        "estimated": True,
                    },
                })
                continue

            if item is done_marker:
                break
            yield item if isinstance(item, str) else emit(item)

    return Response(
        stream_with_context(stream()),
        mimetype="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
