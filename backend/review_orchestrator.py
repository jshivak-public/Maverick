"""Closed-loop independent review orchestration for Maverick artifacts.

The architecture generator and the reviewer never share a conversation.  Each
review cycle creates a fresh model request containing only authoritative user
requirements, the current canonical artifact revision, deterministic validator
results, and bounded operation contracts.  Safe operations are transactionally
applied and re-reviewed.  Fundamental redesigns stop at an explicit user
approval boundary.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
import threading
import time
import uuid
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple

from flask import Blueprint, jsonify, request

import auditor as architecture_auditor
import schematic_auditor
from schematic_review import (
    build_recovery_plan,
    compact_electrical_review_payload,
    final_review_release_allowed,
    review_payload_diagnostics,
)
from error_handling import frontend_safe_error, log_backend_exception
from llm import call_llm_json, parse_json_from_llm
from security import demo_scoped_key


review_orchestrator_bp = Blueprint("review_orchestrator", __name__)

MAX_REVIEW_CYCLES = 5
MAX_REPAIR_ATTEMPTS_PER_ISSUE = 2
SCHEMATIC_REVIEW_SAFE_OPERATION_TYPES = {
    "reroute_net",
    "trim_route_segment",
    "remove_orphan_segment",
    "snap_route_endpoint",
    "bind_power_symbol_to_net",
    "remove_unused_power_symbol",
    "connect_schematic_pins",
    "disconnect_schematic_net",
    "update_net_class",
    "update_net_label",
}
_RUNS: MutableMapping[str, Dict[str, Any]] = {}
_RUNS_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _revision(value: Any, default: int = 1) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _stable_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _compact(value: Any, limit: int = 12000) -> str:
    text = _text(value)
    return text[:limit]


def _compact_typed_interface(interface: Mapping[str, Any]) -> Dict[str, Any]:
    """Keep only reviewer-relevant endpoint semantics.

    Full typed-interface records may contain derived evidence, repair history,
    compatibility projections, and duplicated aliases. Sending every field to
    the independent reviewer caused otherwise modest architectures to exceed
    60k prompt tokens and delayed first output by several minutes.
    """
    compact = {
        key: deepcopy(interface.get(key))
        for key in (
            "id", "name", "pin", "pins", "interface_kind", "interface_role",
            "direction", "protocol", "voltage_domain", "signal_roles",
            "link_mode", "required", "physical",
        )
        if key in interface
    }
    if isinstance(compact.get("pins"), list):
        compact["pins"] = compact["pins"][:8]
    if isinstance(compact.get("signal_roles"), list):
        compact["signal_roles"] = compact["signal_roles"][:8]
    return compact


def _compact_architecture(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "title": _text(architecture.get("title")),
        "summary": _text(architecture.get("summary")),
        "architecture_revision": _revision(architecture.get("architecture_revision"), 1),
        "assumptions": deepcopy(_list(architecture.get("assumptions"))[:30]),
        "materials": [
            {
                key: deepcopy(item.get(key))
                for key in ("id", "name", "category", "quantity", "required", "exact_part", "why", "notes")
                if key in item
            }
            for item in _list(architecture.get("materials"))[:100]
            if isinstance(item, Mapping)
        ],
        "components": [
            {
                **{
                    key: deepcopy(item.get(key))
                    for key in (
                        "id", "label", "type", "layer", "role", "part_id", "voltage",
                        "interfaces", "pins", "quantity", "description", "verification_status",
                    )
                    if key in item
                },
                **(
                    {"typed_interfaces": [
                        _compact_typed_interface(interface)
                        for interface in _list(item.get("typed_interfaces"))[:32]
                        if isinstance(interface, Mapping)
                    ]}
                    if _list(item.get("typed_interfaces"))
                    else {}
                ),
                **(
                    {"constraints": deepcopy(_list(item.get("constraints"))[:8])}
                    if _list(item.get("constraints")) else {}
                ),
                **(
                    {"uncertainty": deepcopy(_list(item.get("uncertainty"))[:8])}
                    if _list(item.get("uncertainty")) else {}
                ),
            }
            for item in _list(architecture.get("components"))[:100]
            if isinstance(item, Mapping)
        ],
        "connections": [
            {
                key: deepcopy(item.get(key))
                for key in (
                    "id", "from", "to", "label", "interface", "wire_kind", "from_pin", "to_pin", "wire",
                    "kind", "direction", "compatibility_status", "reason", "confidence",
                )
                if key in item
            }
            for item in _list(architecture.get("connections"))[:180]
            if isinstance(item, Mapping)
        ],
        "validation_requirements": deepcopy(_list(architecture.get("validation_requirements"))[:50]),
        "safety_notes": deepcopy(_list(architecture.get("safety_notes"))[:30]),
    }


def _compact_schematic(state: Mapping[str, Any]) -> Dict[str, Any]:
    source_graph = _dict(state.get("canonicalArchitectureSource")) or _dict(state.get("sourceGraph"))
    return {
        "schematic_revision": _revision(state.get("schematicRevision"), 1),
        "architecture_source": _compact_architecture(source_graph) if source_graph else {},
        "architecture_source_revision": _revision(state.get("architectureSourceRevision"), 0),
        "parts": [
            {
                "id": _text(item.get("id")),
                "name": _text(item.get("name") or item.get("label")),
                "source_component_ids": deepcopy(_list(item.get("sourceComponentIds") or item.get("source_component_ids"))),
                "pins": deepcopy(_list(item.get("pins"))[:40]),
                "visual_only": bool(item.get("visualOnly")),
            }
            for item in _list(state.get("schematicParts"))[:120]
            if isinstance(item, Mapping)
        ],
        "traces": [
            {
                "id": _text(item.get("id") or item.get("routeId")),
                "net_id": _text(item.get("netId")),
                "net_class": _text(item.get("netClass")),
                "label": _text(item.get("label")),
                "source_architecture_edge_id": _text(item.get("sourceArchitectureEdgeId")),
                "points": deepcopy(_list(item.get("points"))[:24]),
            }
            for item in _list(state.get("traces"))[:220]
            if isinstance(item, Mapping)
        ],
    }


def _issue_public(issue: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "issue_id": _text(issue.get("issue_id") or issue.get("id")),
        "rule_id": _text(issue.get("rule_id") or issue.get("code")),
        "severity": _text(issue.get("severity")),
        "category": _text(issue.get("category")),
        "subject_id": _text(issue.get("subject_id") or issue.get("subjectId")),
        "message": _text(issue.get("message")),
        "reasoning_summary": _text(issue.get("reasoning_summary")),
        "required_fields": deepcopy(_list(issue.get("required_fields"))),
        "proposed_operation_ids": deepcopy(_list(issue.get("proposed_operation_ids"))),
    }


def _reviewer_blocker_is_verification_only(issue: Mapping[str, Any]) -> bool:
    """Return whether a reviewer claim is evidence work, not missing topology.

    The independent reviewer is allowed to leave datasheet, cost, runtime,
    current, thermal, and physical-test obligations after a ``pass`` verdict.
    Some model responses still put those items in ``blocking_issues``.  When the
    authoritative deterministic architecture validator has zero structural
    blockers, keep true missing-path claims blocking but downgrade evidence-only
    claims to advisories so they cannot trigger five expensive review cycles.
    """
    text = _text(" ".join(str(issue.get(key) or "") for key in (
        "issue_id", "rule_id", "code", "subject_id", "message", "reason",
    ))).lower()
    topology_markers = (
        "missing path", "no path", "no connection", "unconnected", "omitted",
        "absent", "does not exist", "not implemented", "missing component",
        "missing transceiver", "missing driver", "missing sensor", "missing watchdog",
        "contactor coil chain", "fail-safe path", "fail safe path",
    )
    if any(marker in text for marker in topology_markers):
        return False
    evidence_markers = (
        "budget", "cost", "price", "quote", "procurement", "datasheet",
        "data sheet", "evidence", "energy worksheet", "runtime test",
        "mission energy", "thermal", "current sizing", "current rating",
        "stopping distance", "acceptance test", "physical test", "supplier",
        "exact part", "verification", "validate", "unverified",
    )
    return any(marker in text for marker in evidence_markers)


def _review_issue_key(issue: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        _text(issue.get("issue_id") or issue.get("id")),
        _text(issue.get("rule_id") or issue.get("code")).upper(),
        _text(issue.get("subject_id") or issue.get("subjectId")),
    )


def _reviewer_blocker_matches_deterministic_issue(
    issue: Mapping[str, Any],
    deterministic_issues: Sequence[Mapping[str, Any]],
) -> bool:
    issue_id, rule_id, subject_id = _review_issue_key(issue)
    for candidate in deterministic_issues:
        if not isinstance(candidate, Mapping):
            continue
        severity = _text(candidate.get("severity")).lower()
        if not bool(candidate.get("blocking")) and severity not in {
            "structural_blocker", "structural_blockers", "blocker",
        }:
            continue
        candidate_id, candidate_rule, candidate_subject = _review_issue_key(candidate)
        if issue_id and candidate_id and issue_id == candidate_id:
            return True
        if rule_id and candidate_rule and rule_id == candidate_rule:
            if not subject_id or not candidate_subject or subject_id == candidate_subject:
                return True
    return False


def _reviewer_blocker_is_obviously_corroborated(
    issue: Mapping[str, Any],
    artifact: Mapping[str, Any] | None,
) -> bool:
    """Keep only reviewer-only topology claims that the artifact proves directly.

    The independent model is useful for challenging a design, but it must not
    turn every unverified rating or procurement obligation into a structural
    blocker.  When the deterministic validator is clear, a new blocker survives
    only if it names an existing isolated entity or an explicitly absent entity;
    all other claims remain visible as nonblocking reviewer advisories.
    """
    artifact = artifact or {}
    components = {
        _text(item.get("id")): item
        for item in _list(artifact.get("components"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    subject_id = _text(issue.get("subject_id") or issue.get("subjectId"))
    text = _text(" ".join(str(issue.get(key) or "") for key in (
        "issue_id", "rule_id", "code", "subject_id", "message", "reason",
    ))).lower()
    topology_claim = any(marker in text for marker in (
        "missing path", "no path", "no connection", "unconnected", "isolated",
        "missing component", "component absent", "omitted component",
    ))
    if not topology_claim or not subject_id or subject_id in {"architecture", "system", "design"}:
        return False

    if subject_id in components:
        incident = [
            edge for edge in _list(artifact.get("connections"))
            if isinstance(edge, Mapping)
            and subject_id in {
                _text(edge.get("from") or edge.get("source_component_id")),
                _text(edge.get("to") or edge.get("target_component_id")),
            }
        ]
        return not incident and any(marker in text for marker in ("unconnected", "isolated", "no connection", "no path"))

    return any(marker in text for marker in ("missing component", "component absent", "omitted component"))


def _downgrade_uncorroborated_architecture_review_blockers(
    reviewer: MutableMapping[str, Any],
    *,
    deterministic_structural_blockers: int,
    deterministic_issues: Sequence[Mapping[str, Any]] = (),
    artifact: Mapping[str, Any] | None = None,
) -> None:
    blockers = [dict(item) for item in _list(reviewer.get("blocking_issues")) if isinstance(item, Mapping)]
    if not blockers:
        return
    kept: List[Dict[str, Any]] = []
    advisories = [dict(item) for item in _list(reviewer.get("remaining_advisories")) if isinstance(item, Mapping)]
    for item in blockers:
        deterministic_match = _reviewer_blocker_matches_deterministic_issue(item, deterministic_issues)
        reviewer_only_corroborated = (
            deterministic_structural_blockers == 0
            and _reviewer_blocker_is_obviously_corroborated(item, artifact)
        )
        should_downgrade = (
            _reviewer_blocker_is_verification_only(item)
            or (
                deterministic_structural_blockers > 0
                and not deterministic_match
            )
            or (
                deterministic_structural_blockers == 0
                and not reviewer_only_corroborated
            )
        )
        if should_downgrade:
            advisories.append({
                "code": _text(item.get("rule_id") or item.get("issue_id") or "REVIEW.VERIFICATION_ONLY"),
                "message": _text(item.get("message")),
                "subject_id": _text(item.get("subject_id")),
                "source": "independent_reviewer_verification_only",
                "blocking": False,
            })
        else:
            kept.append(item)
    reviewer["blocking_issues"] = kept
    reviewer["remaining_advisories"] = advisories
    if not kept and deterministic_structural_blockers == 0 and _normalize_verdict(reviewer.get("verdict")) != "pass":
        reviewer["verdict"] = "pass"


def _operation_public(operation: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        key: deepcopy(operation.get(key))
        for key in (
            "operation_id", "operation", "reason", "rule_ids", "expected_design_revision",
            "expected_schematic_revision", "architecture_source_revision", "confidence",
            "approval_required", "expected_result", "issue_id", "issue_category",
        )
        if key in operation
    }


def _review_system_prompt(artifact_type: str) -> str:
    common = """
You are Maverick's independent engineering reviewer. You are a fresh subagent with zero conversational memory.
You did not generate the artifact. Do not assume the generator was correct and do not repeat its reasoning.
Review only the authoritative user requirements, current canonical artifact, deterministic validator results,
and the bounded operations supplied in this request.

The deterministic severity buckets are authoritative for release accounting.
Never promote verification_items, build_time_tests, advisories, missing supplier
evidence, provisional part selections, budget worksheets, runtime tests, thermal
tests, stopping-distance tests, or current-rating checks into structural blockers.
When deterministic structural blockers exist, blocking_issues must reference
those same rule/subject pairs. When deterministic structural blockers are zero,
raise a new blocker only for a concrete artifact contradiction you can identify
by existing artifact IDs; otherwise record the concern in remaining_advisories.

Return JSON only. Your verdict must be exactly one of:
- pass: no unresolved design blocker remains. Physical tests, datasheet checks, and advisories may remain.
- safe_patch: a bounded repair preserves the approved requirements, topology intent, budget boundary, and major part choices.
- architecture_change_required: the fix changes a requirement, major component, voltage domain, budget, topology, system behavior, or other fundamental design decision.

For safe_patch, prefer operation_ids from AVAILABLE SAFE OPERATIONS. You may instead provide raw_operations only when they use the supplied operation contract and reference existing IDs. Never invent pins, measurements, ratings, evidence, or exact parts. Never hide a blocker by weakening validation or deleting a requirement.
For architecture_change_required, explain the blocker and propose a bounded redesign with impact on cost, behavior, requirements, and downstream artifacts. Do not apply it.
Do not include hidden chain-of-thought. Provide concise engineering summaries and evidence references only.
""".strip()
    if artifact_type == "schematic":
        return """
You are Maverick's independent electrical circuit reviewer. You are a fresh subagent with zero conversational memory.
You did not generate the circuit. Review only the compact canonical Electrical Realization payload supplied in the request.
The payload intentionally excludes architecture prose, rendered XY geometry, polylines, materials arrays, and unrelated requirements.

Authority is fixed:
- SelectedPart owns implementation identity.
- PhysicalTerminal facts own pin/pad identity.
- CircuitBlock/support components own local implementation topology.
- SemanticNet owns physical connectivity.
- deterministic findings/calculations/gates are non-overridable.
- renderer geometry is reviewed separately and deterministically.

You may discover an additional concrete issue, explain it, or propose one of the PERMITTED REPAIR OPERATIONS.
You may NOT suppress a deterministic blocker, mark a failed/verification-required deterministic gate as pass, invent evidence, invent pins, invent part ratings, or create connectivity absent from SemanticNet.
A schematic implementation defect is not an architecture redesign. Prefer local circuit recovery. Architecture redesign is allowed only when the supplied semantic/electrical evidence demonstrates the logical architecture itself is infeasible. Genuine ambiguity may require a user decision.

Return JSON only with verdict exactly one of pass, safe_patch, architecture_change_required. Keep findings concise and reference existing stable IDs. Do not include hidden chain-of-thought.
""".strip()
    return common + "\nThe architecture reviewer may propose transactional architecture operations, but fundamental redesign requires explicit user approval."


def _fresh_review_call(
    *,
    artifact_type: str,
    requirements: str,
    artifact: Mapping[str, Any],
    audit: Mapping[str, Any],
    cycle: int,
    reviewer_context_id: str,
    electrical_design: Mapping[str, Any] | None = None,
    repair_count: int = 0,
) -> Dict[str, Any]:
    issues = [_issue_public(item) for item in _list(audit.get("issues")) if isinstance(item, Mapping)][:40]
    operations = [
        _operation_public(item)
        for item in _list(audit.get("operations"))
        if isinstance(item, Mapping)
        and _text(item.get("issue_category")) == "automatically_repairable"
        and not bool(item.get("approval_required"))
    ][:40]
    if artifact_type == "schematic":
        design = _dict(electrical_design)
        design_findings = [dict(item) for item in _list(design.get("findings")) if isinstance(item, Mapping)]
        recovery_operations = [
            {
                "operation_id": f"recovery:{row['recovery_tier']}:{row['issue_id'] or row['rule_id']}",
                "operation": row["recovery_tier"],
                "issue_id": row["issue_id"],
                "rule_id": row["rule_id"],
                "subject_id": row["subject_id"],
                "circuit_block_id": row["circuit_block_id"],
            }
            for row in build_recovery_plan(design_findings)
            if row.get("active") is True and row["recovery_tier"] not in {"architecture_redesign", "user_decision"}
        ]
        payload = compact_electrical_review_payload(
            design,
            deterministic_findings=design_findings,
            permitted_repair_operations=recovery_operations,
        )
    else:
        payload = {
            "reviewer_context_id": reviewer_context_id,
            "review_cycle": cycle,
            "authoritative_user_requirements": _compact(requirements, 24000),
            "artifact_type": artifact_type,
            "artifact": _compact_architecture(artifact),
            "deterministic_validation": {"counts": deepcopy(_dict(audit.get("validation_counts"))), "issues": issues},
            "available_safe_operations": operations,
            "review_priority": ["review the current architecture against authoritative requirements"],
            "required_response": {
                "verdict": "pass | safe_patch | architecture_change_required",
                "summary": "concise engineering conclusion",
                "blocking_issues": [{"issue_id": "existing or reviewer id", "rule_id": "code", "subject_id": "id", "message": "problem"}],
                "operation_ids": ["existing safe operation id"],
                "raw_operations": [{"operation": "bounded operation"}],
                "remaining_advisories": [{"code": "code", "message": "nonblocking item"}],
                "proposal": {"title": "redesign title", "summary": "why it is needed", "requirement_effects": {}, "cost_effect": "text", "affected_artifacts": ["architecture", "schematic", "software_workspace", "virtual_prototype"]},
            },
        }
    system_prompt = _review_system_prompt(artifact_type)
    user_prompt = json.dumps(payload, ensure_ascii=False, default=str)
    started = time.perf_counter()
    raw = call_llm_json(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=0,
        max_tokens=int(os.getenv("REVIEW_ORCHESTRATOR_MAX_TOKENS", "6500")),
        purpose=f"{artifact_type}_independent_review",
        reasoning_effort=os.getenv("REVIEW_ORCHESTRATOR_REASONING_EFFORT", "high"),
    )
    duration_ms = (time.perf_counter() - started) * 1000.0
    parsed = parse_json_from_llm(raw)
    result = deepcopy(dict(parsed)) if isinstance(parsed, Mapping) else {}
    diagnostics = review_payload_diagnostics(payload, duration_ms=duration_ms, repair_count=repair_count)
    prompt_chars = len(system_prompt) + len(user_prompt)
    diagnostics["prompt_size"] = {
        "characters": prompt_chars,
        "bytes": len(system_prompt.encode("utf-8")) + len(user_prompt.encode("utf-8")),
        "estimated_tokens": int((prompt_chars + 3) // 4),
        "system_characters": len(system_prompt),
        "payload_characters": len(user_prompt),
    }
    result["_review_diagnostics"] = diagnostics
    return result


def _normalize_verdict(value: Any) -> str:
    token = _text(value).lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "approved": "pass",
        "approve": "pass",
        "safe_fix": "safe_patch",
        "repair": "safe_patch",
        "redesign": "architecture_change_required",
        "user_decision": "architecture_change_required",
    }
    token = aliases.get(token, token)
    return token if token in {"pass", "safe_patch", "architecture_change_required"} else "architecture_change_required"


def _architecture_counts(audit: Mapping[str, Any]) -> Dict[str, int]:
    counts = _dict(audit.get("validation_counts"))
    return {
        "structural_blockers": int(counts.get("structural_blockers") or 0),
        "verification_items": int(counts.get("verification_items") or 0),
        "build_time_tests": int(counts.get("build_time_tests") or 0),
        "advisories": int(counts.get("advisories") or 0),
    }


def _schematic_counts(audit: Mapping[str, Any]) -> Dict[str, int]:
    counts = _dict(audit.get("validation_counts"))
    return {
        "structural_blockers": int(counts.get("structural_blockers") or 0),
        "verification_items": int(counts.get("verification_items") or 0),
        "advisories": int(counts.get("advisories") or 0),
    }


def _total_open(counts: Mapping[str, int]) -> int:
    return sum(int(value or 0) for value in counts.values())


def _select_issue(audit: Mapping[str, Any], reviewer: Mapping[str, Any]) -> Dict[str, Any] | None:
    issues = [dict(item) for item in _list(audit.get("issues")) if isinstance(item, Mapping)]
    findings = [dict(item) for item in _list(reviewer.get("blocking_issues")) if isinstance(item, Mapping)]
    for finding in findings:
        issue_id = _text(finding.get("issue_id"))
        rule_id = _text(finding.get("rule_id") or finding.get("code"))
        subject_id = _text(finding.get("subject_id"))
        match = next((
            item for item in issues
            if (issue_id and _text(item.get("issue_id")) == issue_id)
            or (
                rule_id
                and _text(item.get("rule_id") or item.get("code")) == rule_id
                and (not subject_id or _text(item.get("subject_id") or item.get("subjectId")) == subject_id)
            )
        ), None)
        if match:
            return match
    blockers = [item for item in issues if _text(item.get("severity")) in {"structural_blockers", "structural_blocker"}]
    return blockers[0] if blockers else (issues[0] if issues else None)


def _normalize_schematic_raw_operation(
    raw_operation: Mapping[str, Any],
    *,
    reviewer: Mapping[str, Any],
    index: int,
    revision: int,
    architecture_revision: int,
) -> Tuple[Dict[str, Any] | None, List[str]]:
    """Convert a reviewer-authored schematic edit into the restricted transaction contract.

    The reviewer never receives arbitrary code execution.  It may only request a
    small set of deterministic schematic mutations that still pass the existing
    operation validator and rollback-on-regression executor.
    """
    issue = _reviewer_issue(reviewer, index)
    operation = deepcopy(dict(raw_operation))
    kind = _text(operation.get("operation"))
    if kind not in SCHEMATIC_REVIEW_SAFE_OPERATION_TYPES:
        return None, ["The requested schematic operation is outside the automatic-review safe set."]
    operation.update({
        "operation_id": _text(operation.get("operation_id")) or f"review_{kind}_{_stable_hash(operation)[:12]}",
        "reason": _text(operation.get("reason")) or _text(issue.get("message")),
        "rule_ids": deepcopy(_list(operation.get("rule_ids"))) or [_text(issue.get("rule_id"))],
        "evidence_ids": deepcopy(_list(operation.get("evidence_ids"))),
        "expected_schematic_revision": revision,
        "architecture_source_revision": architecture_revision,
        "confidence": float(operation.get("confidence") or 0.8),
        "approval_required": False,
        "expected_result": deepcopy(_dict(operation.get("expected_result"))),
        "issue_id": _text(operation.get("issue_id")) or _text(issue.get("issue_id")),
        "issue_category": "automatically_repairable",
        "proposal_source": "review_orchestrator",
    })
    errors = schematic_auditor._validate_operation(operation)
    return (operation if not errors else None), errors


def _reviewer_issue(reviewer: Mapping[str, Any], index: int = 0) -> Dict[str, Any]:
    findings = [dict(item) for item in _list(reviewer.get("blocking_issues")) if isinstance(item, Mapping)]
    finding = findings[index] if index < len(findings) else {}
    rule_id = _text(finding.get("rule_id") or finding.get("code")) or f"REVIEWER.FINDING_{index + 1}"
    subject_id = _text(finding.get("subject_id")) or "architecture"
    return {
        "issue_id": _text(finding.get("issue_id")) or f"{rule_id}:{subject_id}",
        "rule_id": rule_id,
        "severity": "structural_blockers",
        "category": "automatically_repairable",
        "subject_id": subject_id,
        "subject_ids": [subject_id],
        "message": _text(finding.get("message")) or _text(reviewer.get("summary")) or "Independent reviewer finding.",
        "required_fields": [],
        "evidence_ids": [],
    }


def _reviewer_blocker_issues(reviewer: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Expose zero-memory reviewer blockers through the normal issue contract.

    The schematic validator and independent reviewer intentionally have
    different scopes.  Previously, reviewer-only architecture dependencies were
    stored only in a pending-decision payload, so the assistant said blockers
    existed while the Blockers panel remained empty.  This adapter keeps those
    findings visible without pretending that the layout auditor discovered
    them or that a safe automatic operation exists.
    """
    output: List[Dict[str, Any]] = []
    for index, finding in enumerate(_list(reviewer.get("blocking_issues"))):
        if not isinstance(finding, Mapping):
            continue
        issue = _reviewer_issue({"blocking_issues": [finding], "summary": reviewer.get("summary")}, 0)
        issue.update({
            "severity": "structural_blockers",
            "category": "architecture_dependency",
            "blocking": True,
            "repairability": "requires_architecture_review",
            "issue_category": "requires_user_decision",
            "source": "independent_reviewer",
            "reviewer_only": True,
            "proposed_operations": [],
            "proposed_operation_ids": [],
            "affected_ids": [_text(issue.get("subject_id"))] if _text(issue.get("subject_id")) else [],
            "raw_issue": deepcopy(dict(finding)),
            "display_title": _text(finding.get("title")) or _text(finding.get("subject_label")) or _text(issue.get("subject_id")) or f"Architecture dependency {index + 1}",
        })
        output.append(issue)
    return output


def _dedupe_public_issues(issues: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    output: List[Dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in issues:
        if not isinstance(raw, Mapping):
            continue
        item = deepcopy(dict(raw))
        key = (
            _text(item.get("issue_id") or item.get("id") or item.get("rule_id") or item.get("code")),
            _text(item.get("subject_id") or item.get("subjectId")),
            _text(item.get("message")),
        )
        if key in seen:
            continue
        seen.add(key)
        output.append(item)
    return output


def _counts_for_schematic_issues(issues: Sequence[Mapping[str, Any]], base: Mapping[str, Any] | None = None) -> Dict[str, int]:
    counts = {
        "structural_blockers": 0,
        "verification_items": 0,
        "advisories": 0,
    }
    for issue in issues:
        severity = _text(issue.get("severity")).lower()
        if bool(issue.get("blocking")) or severity in {"structural_blocker", "structural_blockers", "blocker"}:
            counts["structural_blockers"] += 1
        elif severity in {"verification", "verification_item", "verification_items"}:
            counts["verification_items"] += 1
        else:
            counts["advisories"] += 1
    # Preserve any explicit count dimensions from the deterministic auditor,
    # but never allow them to hide reviewer-only issues.
    for key, value in _dict(base).items():
        if key not in counts:
            counts[key] = int(value or 0)
    return counts


def _attach_review_metadata(
    architecture: Mapping[str, Any],
    *,
    run_id: str,
    status: str,
    verdict: str,
    requirements: str,
    cycles: Sequence[Mapping[str, Any]],
    pending_decision: Mapping[str, Any] | None,
    reviewer_summary: str,
) -> Dict[str, Any]:
    updated = deepcopy(dict(architecture))
    updated["review_requirements"] = _compact(requirements, 24000)
    updated["review_release_status"] = status
    updated["review_orchestrator"] = {
        "review_run_id": run_id,
        "status": status,
        "verdict": verdict,
        "zero_memory_reviewer": True,
        "fresh_context_per_cycle": True,
        "cycles": [deepcopy(dict(item)) for item in cycles[-12:]],
        "pending_decision": deepcopy(dict(pending_decision)) if isinstance(pending_decision, Mapping) else None,
        "reviewer_summary": reviewer_summary,
        "updated_at": _now(),
    }
    return updated


def _decision_from_reviewer(
    architecture: Mapping[str, Any],
    audit: Mapping[str, Any],
    reviewer: Mapping[str, Any],
    *,
    revision: int,
    run_id: str,
    requirements: str,
    existing_evidence: Iterable[Any] | None,
) -> Dict[str, Any]:
    selected_issue = _select_issue(audit, reviewer)
    redesign: Dict[str, Any] = {}
    if selected_issue:
        try:
            redesign = architecture_auditor.propose_architecture_redesign_options(
                architecture,
                selected_issue,
                design_revision=revision,
                existing_evidence=existing_evidence or [],
            )
        except Exception as error:
            log_backend_exception("Review orchestrator redesign planner", error)
    proposal = _dict(reviewer.get("proposal"))
    options: List[Dict[str, Any]] = []
    for index, item in enumerate(_list(redesign.get("options"))[:3]):
        if not isinstance(item, Mapping) or not isinstance(item.get("operation"), Mapping):
            continue
        operation = deepcopy(dict(item.get("operation")))
        operation.update({
            "approval_required": True,
            "issue_category": "requires_user_decision",
            "proposal_source": "review_orchestrator",
            "review_run_id": run_id,
            "review_requirements": _compact(requirements, 24000),
        })
        options.append({
            **deepcopy(dict(item)),
            "id": _text(item.get("id")) or f"review_redesign_{index + 1}",
            "operation": operation,
            "recommended": bool(item.get("recommended")) or index == 0,
        })
    blockers = [
        {
            "rule_id": _text(item.get("rule_id") or item.get("code")) or "REVIEWER.BLOCKER",
            "subject_id": _text(item.get("subject_id")) or "architecture",
            "explanation": _text(item.get("message")) or _text(reviewer.get("summary")),
        }
        for item in _list(reviewer.get("blocking_issues"))
        if isinstance(item, Mapping)
    ]
    if not blockers and selected_issue:
        blockers = [{
            "rule_id": _text(selected_issue.get("rule_id")),
            "subject_id": _text(selected_issue.get("subject_id")),
            "explanation": _text(selected_issue.get("message")),
        }]
    return {
        "review_run_id": run_id,
        "issue_id": _text(selected_issue.get("issue_id")) if selected_issue else _text(blockers[0].get("rule_id")) if blockers else "review_redesign",
        "base_revision": revision,
        "title": _text(proposal.get("title")) or "Architecture redesign required",
        "summary": _text(proposal.get("summary")) or _text(reviewer.get("summary")) or _text(redesign.get("message")) or "The independent reviewer found a blocker that cannot be repaired without changing the architecture.",
        "blockers": blockers,
        "options": options,
        "recommended_option_id": _text(options[0].get("id")) if options else "",
        "requirement_effects": deepcopy(_dict(proposal.get("requirement_effects"))),
        "cost_effect": _text(proposal.get("cost_effect")),
        "affected_artifacts": deepcopy(_list(proposal.get("affected_artifacts"))) or ["architecture", "schematic", "software_workspace", "virtual_prototype"],
        "unresolved_questions": deepcopy(_list(redesign.get("unresolved_questions"))),
        "requires_user_approval": True,
    }


def _record_run(run: Mapping[str, Any]) -> None:
    run_id = _text(run.get("review_run_id"))
    if not run_id:
        return
    with _RUNS_LOCK:
        _RUNS[demo_scoped_key(run_id)] = deepcopy(dict(run))


def orchestrate_architecture_review(
    architecture: Mapping[str, Any],
    *,
    user_requirements: str,
    design_revision: int | None = None,
    existing_evidence: Iterable[Any] | None = None,
    max_cycles: int = MAX_REVIEW_CYCLES,
    review_run_id: str | None = None,
    parent_review_run_id: str | None = None,
) -> Dict[str, Any]:
    run_id = review_run_id or f"review_arch_{uuid.uuid4().hex[:12]}"
    started = _now()
    current = deepcopy(dict(architecture))
    revision = _revision(design_revision or current.get("architecture_revision"), 1)
    current["architecture_revision"] = revision
    cycles: List[Dict[str, Any]] = []
    seen_fingerprints: set[str] = set()
    issue_attempts: Dict[str, int] = {}
    operation_signatures: set[str] = set()
    status = "blocked"
    final_verdict = "architecture_change_required"
    pending_decision: Dict[str, Any] | None = None
    reviewer_summary = ""
    final_audit: Dict[str, Any] = {}
    last_reviewer: Dict[str, Any] = {}

    for cycle in range(1, min(max(1, int(max_cycles or MAX_REVIEW_CYCLES)), MAX_REVIEW_CYCLES) + 1):
        audit = architecture_auditor.audit_architecture(
            current,
            design_revision=revision,
            existing_evidence=existing_evidence or [],
            dismissals=current.get("auditor_dismissals") or [],
            previous_build_tests=current.get("build_time_tests") or [],
        )
        current = deepcopy(dict(audit.get("architecture") or current))
        current["architecture_revision"] = revision
        final_audit = audit
        fingerprint = _text(audit.get("design_fingerprint")) or _stable_hash(_compact_architecture(current))
        counts_before = _architecture_counts(audit)
        reviewer_context_id = f"fresh_arch_{uuid.uuid4().hex[:12]}"
        reviewer = _fresh_review_call(
            artifact_type="architecture",
            requirements=user_requirements,
            artifact=current,
            audit=audit,
            cycle=cycle,
            reviewer_context_id=reviewer_context_id,
        )
        last_reviewer = reviewer
        _downgrade_uncorroborated_architecture_review_blockers(
            reviewer,
            deterministic_structural_blockers=counts_before["structural_blockers"],
            deterministic_issues=[
                item for item in _list(audit.get("issues"))
                if isinstance(item, Mapping)
            ],
            artifact=current,
        )
        verdict = _normalize_verdict(reviewer.get("verdict"))
        reviewer_summary = _text(reviewer.get("summary"))

        # Deterministic structural blockers are authoritative. A reviewer cannot
        # release them by simply returning pass.
        safe_operations = [
            dict(item) for item in _list(audit.get("operations"))
            if isinstance(item, Mapping)
            and _text(item.get("issue_category")) == "automatically_repairable"
            and not bool(item.get("approval_required"))
        ]
        safe_by_id = {_text(item.get("operation_id")): item for item in safe_operations}
        if counts_before["structural_blockers"] and (
            verdict == "pass" or not _list(reviewer.get("blocking_issues"))
        ):
            verdict = "safe_patch" if safe_operations else "architecture_change_required"
        elif (
            counts_before["structural_blockers"]
            and verdict == "architecture_change_required"
            and safe_operations
            and not _list(reviewer.get("blocking_issues"))
        ):
            # Reviewer-only objections may have been downgraded to verification,
            # while the deterministic validator still exposes bounded repairs.
            # Prefer those authoritative repairs over an unsupported redesign.
            verdict = "safe_patch"

        cycle_record: Dict[str, Any] = {
            "cycle": cycle,
            "reviewer_context_id": reviewer_context_id,
            "fresh_context": True,
            "artifact_revision_before": revision,
            "artifact_fingerprint_before": fingerprint,
            "validation_counts_before": counts_before,
            "verdict": verdict,
            "summary": reviewer_summary,
            "blocking_issues": deepcopy(_list(reviewer.get("blocking_issues"))[:20]),
            "remaining_advisories": deepcopy(_list(reviewer.get("remaining_advisories"))[:30]),
            "operations": [],
            "started_at": _now(),
        }

        if verdict == "pass" and counts_before["structural_blockers"] == 0:
            cycle_record["completed_at"] = _now()
            cycle_record["artifact_revision_after"] = revision
            cycles.append(cycle_record)
            status = "approved"
            final_verdict = "pass"
            break

        if verdict == "safe_patch":
            requested_ids = [_text(value) for value in _list(reviewer.get("operation_ids")) if _text(value)]
            operations = [safe_by_id[value] for value in requested_ids if value in safe_by_id]
            if not operations and safe_operations:
                operations = safe_operations

            # A reviewer may propose a novel bounded operation. It is sanitized
            # through the same architecture patch contract and transaction engine.
            raw_operations = [dict(item) for item in _list(reviewer.get("raw_operations")) if isinstance(item, Mapping)]
            for index, raw_operation in enumerate(raw_operations[:8]):
                issue = _reviewer_issue(reviewer, index)
                operation, errors = architecture_auditor._sanitize_llm_operation(
                    raw_operation,
                    issue=issue,
                    architecture=current,
                    revision=revision,
                    evidence_records=architecture_auditor.collect_evidence_records(current, existing_evidence or []),
                )
                if operation and not errors:
                    operation = deepcopy(dict(operation))
                    operation["approval_required"] = False
                    operation["issue_category"] = "automatically_repairable"
                    operation["proposal_source"] = "review_orchestrator"
                    operations.append(operation)
                else:
                    cycle_record.setdefault("rejected_operations", []).append({"index": index, "errors": errors})

            unique_operations: List[Dict[str, Any]] = []
            for operation in operations:
                signature = _stable_hash({key: operation.get(key) for key in operation if key not in {"expected_design_revision", "operation_id"}})
                if signature in operation_signatures:
                    continue
                operation_signatures.add(signature)
                unique_operations.append(operation)

            if not unique_operations:
                verdict = "architecture_change_required"
                cycle_record["verdict"] = verdict
                cycle_record["stopping_reason"] = "reviewer_requested_safe_patch_without_a_valid_bounded_operation"
            else:
                before_fingerprint = fingerprint
                committed = 0
                current_cycle_issue_ids: List[str] = []
                for operation in unique_operations:
                    operation = deepcopy(dict(operation))
                    operation["expected_design_revision"] = revision
                    issue_id = _text(operation.get("issue_id"))
                    if issue_id:
                        current_cycle_issue_ids.append(issue_id)
                        issue_attempts[issue_id] = issue_attempts.get(issue_id, 0) + 1
                    result = architecture_auditor.execute_operation(
                        current,
                        operation,
                        design_revision=revision,
                        issue_category=_text(operation.get("issue_category")) or "automatically_repairable",
                        available_evidence=existing_evidence or [],
                        user_approved=True,
                        target_issue=None,
                        require_issue_resolution=False,
                    )
                    cycle_record["operations"].append({
                        "operation": deepcopy(operation),
                        "committed": bool(result.get("committed")),
                        "reason": _text(result.get("reason")),
                        "design_revision_before": result.get("design_revision_before"),
                        "design_revision_after": result.get("design_revision_after"),
                        "comparison": deepcopy(_dict(result.get("comparison"))),
                        "diff": deepcopy(_list(result.get("diff"))[:80]),
                    })
                    if result.get("committed"):
                        committed += 1
                        current = deepcopy(dict(result.get("architecture") or current))
                        revision = _revision(result.get("design_revision_after"), revision + 1)
                        current["architecture_revision"] = revision

                if committed:
                    after_audit = architecture_auditor.audit_architecture(
                        current,
                        design_revision=revision,
                        existing_evidence=existing_evidence or [],
                        dismissals=current.get("auditor_dismissals") or [],
                        previous_build_tests=current.get("build_time_tests") or [],
                    )
                    current = deepcopy(dict(after_audit.get("architecture") or current))
                    current["architecture_revision"] = revision
                    final_audit = after_audit
                    counts_after = _architecture_counts(after_audit)
                    after_fingerprint = _text(after_audit.get("design_fingerprint")) or _stable_hash(_compact_architecture(current))
                    cycle_record.update({
                        "validation_counts_after": counts_after,
                        "artifact_fingerprint_after": after_fingerprint,
                        "artifact_revision_after": revision,
                    })
                    # The generation UI intentionally allows a single review
                    # cycle. If the reviewer-selected bounded patch clears the
                    # authoritative structural bucket, the repaired revision is
                    # released immediately; a second model call is unnecessary.
                    if counts_after["structural_blockers"] == 0:
                        cycle_record["verdict"] = "pass"
                        cycle_record["stopping_reason"] = "authoritative_validation_clear_after_safe_patch"
                        cycle_record["completed_at"] = _now()
                        cycles.append(cycle_record)
                        status = "approved"
                        final_verdict = "pass"
                        break
                    improved = (
                        counts_after["structural_blockers"] < counts_before["structural_blockers"]
                        or _total_open(counts_after) < _total_open(counts_before)
                    )
                    if after_fingerprint == before_fingerprint or not improved:
                        verdict = "architecture_change_required"
                        cycle_record["verdict"] = verdict
                        cycle_record["stopping_reason"] = "safe_patch_did_not_improve_the_authoritative_validation_state"
                    elif any(issue_attempts.get(issue_id, 0) >= MAX_REPAIR_ATTEMPTS_PER_ISSUE for issue_id in current_cycle_issue_ids):
                        still_open = {_text(item.get("issue_id")) for item in _list(after_audit.get("issues")) if isinstance(item, Mapping)}
                        repeated = [issue_id for issue_id in current_cycle_issue_ids if issue_id in still_open and issue_attempts.get(issue_id, 0) >= MAX_REPAIR_ATTEMPTS_PER_ISSUE]
                        if repeated:
                            verdict = "architecture_change_required"
                            cycle_record["verdict"] = verdict
                            cycle_record["stopping_reason"] = "same_blocker_survived_two_repair_attempts"
                    if verdict == "safe_patch":
                        cycle_record["completed_at"] = _now()
                        cycles.append(cycle_record)
                        seen_fingerprints.add(after_fingerprint)
                        continue
                else:
                    verdict = "architecture_change_required"
                    cycle_record["verdict"] = verdict
                    cycle_record["stopping_reason"] = "all_safe_patch_operations_were_rejected"

        if verdict == "architecture_change_required":
            pending_decision = _decision_from_reviewer(
                current,
                final_audit or audit,
                reviewer,
                revision=revision,
                run_id=run_id,
                requirements=user_requirements,
                existing_evidence=existing_evidence,
            )
            status = "awaiting_user_approval" if pending_decision.get("options") else "blocked"
            final_verdict = "architecture_change_required"
            cycle_record["pending_decision"] = deepcopy(pending_decision)
            cycle_record["completed_at"] = _now()
            cycle_record["artifact_revision_after"] = revision
            cycles.append(cycle_record)
            break

        cycle_record["completed_at"] = _now()
        cycles.append(cycle_record)
        if fingerprint in seen_fingerprints:
            status = "blocked"
            final_verdict = "architecture_change_required"
            pending_decision = _decision_from_reviewer(
                current,
                final_audit or audit,
                reviewer,
                revision=revision,
                run_id=run_id,
                requirements=user_requirements,
                existing_evidence=existing_evidence,
            )
            break
        seen_fingerprints.add(fingerprint)
    else:
        final_verdict = "architecture_change_required"
        escalation = {
            **last_reviewer,
            "verdict": "architecture_change_required",
            "summary": reviewer_summary or "The automatic repair limit was reached before independent review could release the architecture.",
        }
        pending_decision = _decision_from_reviewer(
            current,
            final_audit,
            escalation,
            revision=revision,
            run_id=run_id,
            requirements=user_requirements,
            existing_evidence=existing_evidence,
        )
        status = "awaiting_user_approval" if pending_decision.get("options") else "max_cycles_reached"

    current = _attach_review_metadata(
        current,
        run_id=run_id,
        status=status,
        verdict=final_verdict,
        requirements=user_requirements,
        cycles=cycles,
        pending_decision=pending_decision,
        reviewer_summary=reviewer_summary,
    )
    final_audit = architecture_auditor.audit_architecture(
        current,
        design_revision=revision,
        existing_evidence=existing_evidence or [],
        dismissals=current.get("auditor_dismissals") or [],
        previous_build_tests=current.get("build_time_tests") or [],
    )
    current = deepcopy(dict(final_audit.get("architecture") or current))
    current["architecture_revision"] = revision
    current = _attach_review_metadata(
        current,
        run_id=run_id,
        status=status,
        verdict=final_verdict,
        requirements=user_requirements,
        cycles=cycles,
        pending_decision=pending_decision,
        reviewer_summary=reviewer_summary,
    )
    result = {
        "review_run_id": run_id,
        "parent_review_run_id": _text(parent_review_run_id),
        "artifact_type": "architecture",
        "status": status,
        "verdict": final_verdict,
        "approved": status == "approved",
        "started_at": started,
        "completed_at": _now(),
        "design_revision": revision,
        "architecture": current,
        "cycles": cycles,
        "pending_decision": pending_decision,
        "reviewer_summary": reviewer_summary,
        "remaining_issues": deepcopy(_list(final_audit.get("issues"))),
        "validation_counts": _architecture_counts(final_audit),
        "audit": final_audit,
        "zero_memory_reviewer": True,
        "fresh_context_per_cycle": True,
    }
    _record_run(result)
    return result


def orchestrate_schematic_review(
    schematic_state: Mapping[str, Any],
    *,
    architecture: Mapping[str, Any],
    user_requirements: str,
    max_cycles: int = MAX_REVIEW_CYCLES,
    review_run_id: str | None = None,
    parent_review_run_id: str | None = None,
) -> Dict[str, Any]:
    """Run deterministic render recovery, then compact semantic/electrical review.

    Geometry never enters the model payload.  Render defects are repaired or
    blocked deterministically.  Circuit-review findings route through the local
    Electrical Realization recovery ladder before architecture redesign.
    """
    run_id = review_run_id or f"review_schematic_{uuid.uuid4().hex[:12]}"
    started = _now()
    current = deepcopy(dict(schematic_state))
    current["canonicalArchitectureSource"] = deepcopy(dict(architecture))
    revision = _revision(current.get("schematicRevision"), 1)
    architecture_revision = _revision(current.get("architectureSourceRevision") or architecture.get("architecture_revision"), 0)
    source_graph = _dict(current.get("sourceGraph")) or deepcopy(dict(architecture))
    electrical_design = _dict(architecture.get("electrical_design") or _dict(architecture.get("system_model")).get("electrical_design"))
    cycles: List[Dict[str, Any]] = []
    status = "blocked"
    final_verdict = "safe_patch"
    reviewer_summary = ""
    pending_decision: Dict[str, Any] | None = None
    final_audit: Dict[str, Any] = {}
    recovery_plan: List[Dict[str, Any]] = []
    last_reviewer: Dict[str, Any] = {}
    diagnostics_history: List[Dict[str, Any]] = []
    repair_count = 0
    max_cycle_count = min(max(1, int(max_cycles or MAX_REVIEW_CYCLES)), MAX_REVIEW_CYCLES)

    for cycle in range(1, max_cycle_count + 1):
        # Phase 1: deterministic render review. The LLM never sees routes/XY.
        audit = schematic_auditor._audit(current, revision, architecture_revision, source_graph)
        final_audit = audit
        counts_before = _schematic_counts(audit)
        render_issues = [dict(item) for item in _list(audit.get("issues")) if isinstance(item, Mapping)]
        safe_operations = [
            dict(item) for item in _list(audit.get("operations"))
            if isinstance(item, Mapping)
            and _text(item.get("issue_category")) == "automatically_repairable"
            and not bool(item.get("approval_required"))
        ]
        if counts_before["structural_blockers"] > 0:
            record = {
                "cycle": cycle,
                "phase": "deterministic_render_review",
                "fresh_context": False,
                "zero_memory": True,
                "artifact_revision_before": revision,
                "validation_counts_before": counts_before,
                "operations": [],
                "started_at": _now(),
            }
            committed = 0
            for operation in safe_operations:
                operation = deepcopy(operation)
                operation["expected_schematic_revision"] = revision
                result = schematic_auditor._execute_operation(
                    current, operation, revision, architecture_revision, source_graph, user_approved=True,
                )
                record["operations"].append({
                    "operation": _operation_public(operation),
                    "committed": bool(result.get("committed")),
                    "reason": _text(result.get("reason")),
                    "schematic_revision_before": result.get("schematic_revision_before"),
                    "schematic_revision_after": result.get("schematic_revision_after"),
                    "diff": deepcopy(_list(result.get("diff"))[:40]),
                })
                if result.get("committed"):
                    committed += 1
                    repair_count += 1
                    current = deepcopy(dict(result.get("schematic_state") or current))
                    revision = _revision(result.get("schematic_revision_after"), revision + 1)
            if committed:
                after = schematic_auditor._audit(current, revision, architecture_revision, source_graph)
                final_audit = after
                counts_after = _schematic_counts(after)
                record["validation_counts_after"] = counts_after
                record["artifact_revision_after"] = revision
                record["completed_at"] = _now()
                cycles.append(record)
                if counts_after["structural_blockers"] == 0:
                    continue
                if counts_after["structural_blockers"] < counts_before["structural_blockers"]:
                    continue
                render_issues = [dict(item) for item in _list(after.get("issues")) if isinstance(item, Mapping)]
            else:
                record["artifact_revision_after"] = revision
                record["completed_at"] = _now()
                cycles.append(record)
            recovery_plan = build_recovery_plan(render_issues)
            status = "render_blocked"
            final_verdict = "safe_patch"
            reviewer_summary = "Deterministic render review found connectivity/representation blockers that could not be safely repaired. The electrical circuit and source architecture were not redesigned."
            break

        # Phase 2: deterministic electrical gates are immutable and reviewed
        # before any independent model is asked for additional concerns.
        deterministic_ready = final_review_release_allowed(
            electrical_design,
            render_issues=(),
            reviewer_status="approved",
        )
        if not deterministic_ready:
            electrical_issues = [dict(item) for item in _list(electrical_design.get("findings")) if isinstance(item, Mapping)]
            recovery_plan = build_recovery_plan(electrical_issues)
            status = "awaiting_electrical_realization"
            final_verdict = "safe_patch"
            reviewer_summary = "Deterministic Electrical Realization gates are not all passing. Independent review cannot override them; recovery stays local to the affected circuit/part/realization scope."
            break

        reviewer_context_id = f"fresh_schematic_{uuid.uuid4().hex[:12]}"
        reviewer = _fresh_review_call(
            artifact_type="schematic",
            requirements=user_requirements,
            artifact=current,
            audit=audit,
            cycle=cycle,
            reviewer_context_id=reviewer_context_id,
            electrical_design=electrical_design,
            repair_count=repair_count,
        )
        last_reviewer = reviewer
        diag = deepcopy(_dict(reviewer.get("_review_diagnostics")))
        diag["repair_count"] = repair_count
        diagnostics_history.append(diag)
        verdict = _normalize_verdict(reviewer.get("verdict"))
        reviewer_summary = _text(reviewer.get("summary"))
        reviewer_issues = [dict(item) for item in _list(reviewer.get("blocking_issues")) if isinstance(item, Mapping)]

        # A reviewer can add an issue but cannot alter deterministic truth. It
        # must reference existing IDs; invented pins/evidence are not executable.
        payload = compact_electrical_review_payload(electrical_design)
        valid_ids: set[str] = set()
        grounded_fields = (
            "id", "component_id", "part_id", "physical_terminal_id", "circuit_block_id",
            "calculation_id", "subject_id",
        )
        for section in (
            "selected_parts", "physical_pin_facts", "semantic_nets", "support_components",
            "calculation_results", "deterministic_findings", "evidence_summaries",
        ):
            for record in _list(payload.get(section)):
                if not isinstance(record, Mapping):
                    continue
                for key in grounded_fields:
                    if _text(record.get(key)):
                        valid_ids.add(_text(record.get(key)))
                valid_ids.update(_unique(_list(record.get("evidence_ids"))))
        sanitized_issues: List[Dict[str, Any]] = []
        advisories = [dict(item) for item in _list(reviewer.get("remaining_advisories")) if isinstance(item, Mapping)]
        for item in reviewer_issues:
            subject_id = _text(item.get("subject_id"))
            evidence_ids = _unique(_list(item.get("evidence_ids")))
            invented_reference = bool(subject_id and subject_id not in valid_ids)
            if invented_reference or any(eid.startswith("invented:") for eid in evidence_ids):
                advisories.append({
                    "code": _text(item.get("rule_id") or item.get("code") or "REVIEWER.UNGROUNDED_REFERENCE"),
                    "message": _text(item.get("message")),
                    "subject_id": subject_id,
                    "source": "independent_reviewer_ungrounded",
                    "blocking": False,
                })
                continue
            sanitized_issues.append(item)
        reviewer["blocking_issues"] = sanitized_issues
        reviewer["remaining_advisories"] = advisories
        if verdict == "pass" and not sanitized_issues:
            status = "approved"
            final_verdict = "pass"
            cycles.append({
                "cycle": cycle, "phase": "compact_circuit_review", "reviewer_context_id": reviewer_context_id,
                "fresh_context": True, "zero_memory": True, "verdict": "pass", "summary": reviewer_summary,
                "blocking_issues": [], "remaining_advisories": deepcopy(advisories[:30]),
                "review_diagnostics": diag, "repair_count": repair_count, "completed_at": _now(),
            })
            break

        recovery_plan = build_recovery_plan(sanitized_issues)
        active_recovery_rows = [row for row in recovery_plan if row.get("active") is True]
        active_recovery_tier = _text(active_recovery_rows[0].get("recovery_tier")) if active_recovery_rows else ""
        architecture_rows = [row for row in active_recovery_rows if row.get("recovery_tier") == "architecture_redesign"]
        cycles.append({
            "cycle": cycle, "phase": "compact_circuit_review", "reviewer_context_id": reviewer_context_id,
            "fresh_context": True, "zero_memory": True, "verdict": verdict, "summary": reviewer_summary,
            "blocking_issues": deepcopy(sanitized_issues[:20]), "remaining_advisories": deepcopy(advisories[:30]),
            "recovery_plan": deepcopy(recovery_plan), "active_recovery_tier": active_recovery_tier, "review_diagnostics": diag, "repair_count": repair_count,
            "completed_at": _now(),
        })
        user_decision_rows = [row for row in active_recovery_rows if row.get("recovery_tier") == "user_decision"]
        if architecture_rows:
            status = "awaiting_user_approval"
            final_verdict = "architecture_change_required"
            pending_decision = {
                "artifact_scope": "architecture",
                "title": "Architecture redesign required by evidenced circuit infeasibility",
                "summary": reviewer_summary or "The compact electrical review found a genuinely architecture-scoped infeasibility.",
                "recovery_plan": deepcopy(architecture_rows),
                "options": [{"id": "review_architecture_redesign", "title": "Review bounded redesign", "summary": "Review the smallest architecture change; do not apply it automatically."}],
            }
        elif user_decision_rows:
            status = "awaiting_user_approval"
            final_verdict = "safe_patch"
            pending_decision = {
                "artifact_scope": "electrical_realization",
                "title": "Electrical implementation decision required",
                "summary": reviewer_summary or "A genuine implementation ambiguity remains after deterministic and bounded recovery options were exhausted.",
                "recovery_plan": deepcopy(user_decision_rows),
                "options": [{"id": "review_electrical_decision", "title": "Review implementation choice", "summary": "Choose among the grounded electrical implementation options; architecture remains unchanged."}],
            }
        else:
            status = "awaiting_electrical_realization" if sanitized_issues else "review_required"
            final_verdict = "safe_patch"
        break
    else:
        status = "max_cycles_reached"

    final_audit = schematic_auditor._audit(current, revision, architecture_revision, source_graph)
    deterministic_final_issues = [dict(item) for item in _list(final_audit.get("issues")) if isinstance(item, Mapping)]
    merged_issues = _dedupe_public_issues(deterministic_final_issues)
    merged_counts = _counts_for_schematic_issues(merged_issues, _dict(final_audit.get("validation_counts")))
    reviewer_blockers = [] if status == "approved" else _reviewer_blocker_issues(last_reviewer)
    aggregate_diag = {
        "prompt_size": diagnostics_history[-1].get("prompt_size", {"characters": 0, "bytes": 0, "estimated_tokens": 0}) if diagnostics_history else {"characters": 0, "bytes": 0, "estimated_tokens": 0},
        "net_count": diagnostics_history[-1].get("net_count", len(_list(electrical_design.get("semantic_nets")))) if diagnostics_history else len(_list(electrical_design.get("semantic_nets"))),
        "part_count": diagnostics_history[-1].get("part_count", len(_list(electrical_design.get("selected_parts")))) if diagnostics_history else len(_list(electrical_design.get("selected_parts"))),
        "evidence_count": diagnostics_history[-1].get("evidence_count", len(_list(electrical_design.get("datasheet_facts")))) if diagnostics_history else len(_list(electrical_design.get("datasheet_facts"))),
        "review_duration_ms": round(sum(float(item.get("review_duration_ms") or 0.0) for item in diagnostics_history), 3),
        "repair_count": repair_count,
    }
    current["reviewOrchestrator"] = {
        "review_run_id": run_id, "status": status, "verdict": final_verdict, "zero_memory_reviewer": True,
        "fresh_context_per_cycle": True, "cycles": deepcopy(cycles[-12:]), "pending_decision": deepcopy(pending_decision),
        "reviewer_summary": reviewer_summary, "recovery_plan": deepcopy(recovery_plan), "review_diagnostics": deepcopy(aggregate_diag),
        "updated_at": _now(),
    }
    result = {
        "review_run_id": run_id, "parent_review_run_id": _text(parent_review_run_id), "artifact_type": "schematic",
        "status": status, "verdict": final_verdict, "approved": status == "approved", "started_at": started, "completed_at": _now(),
        "schematic_revision": revision, "architecture_source_revision": architecture_revision, "schematic_state": current,
        "cycles": cycles, "pending_decision": pending_decision, "reviewer_summary": reviewer_summary,
        "remaining_issues": deepcopy(merged_issues), "validation_counts": deepcopy(merged_counts),
        "reviewer_blockers": deepcopy(reviewer_blockers), "audit": {**final_audit, "issues": deepcopy(merged_issues), "remaining_issues": deepcopy(merged_issues), "validation_counts": deepcopy(merged_counts)},
        "recovery_plan": deepcopy(recovery_plan), "review_diagnostics": aggregate_diag,
        "zero_memory_reviewer": True, "fresh_context_per_cycle": True,
    }
    _record_run(result)
    return result


@review_orchestrator_bp.route("/review/orchestrate", methods=["POST", "OPTIONS"])
def review_orchestrate_endpoint():
    if request.method == "OPTIONS":
        return ("", 204)
    try:
        payload = request.get_json(silent=True) or {}
        artifact_type = _text(payload.get("artifact_type") or "architecture").lower()
        requirements = _text(payload.get("user_requirements"))
        if artifact_type == "architecture":
            architecture = payload.get("architecture")
            if not isinstance(architecture, Mapping):
                return jsonify({"ok": False, **frontend_safe_error("A current architecture is required.", "review_architecture_required")}), 400
            result = orchestrate_architecture_review(
                architecture,
                user_requirements=requirements,
                design_revision=payload.get("design_revision") or architecture.get("architecture_revision") or 1,
                existing_evidence=payload.get("existing_evidence") or [],
                max_cycles=payload.get("max_cycles") or MAX_REVIEW_CYCLES,
                review_run_id=_text(payload.get("review_run_id")) or None,
                parent_review_run_id=_text(payload.get("parent_review_run_id")) or None,
            )
        elif artifact_type == "schematic":
            architecture = payload.get("architecture")
            state = payload.get("schematic_state")
            if not isinstance(architecture, Mapping) or not isinstance(state, Mapping):
                return jsonify({"ok": False, **frontend_safe_error("Architecture and schematic state are required.", "review_schematic_required")}), 400
            result = orchestrate_schematic_review(
                state,
                architecture=architecture,
                user_requirements=requirements,
                max_cycles=payload.get("max_cycles") or MAX_REVIEW_CYCLES,
                review_run_id=_text(payload.get("review_run_id")) or None,
                parent_review_run_id=_text(payload.get("parent_review_run_id")) or None,
            )
        else:
            return jsonify({"ok": False, **frontend_safe_error("Unsupported review artifact type.", "review_artifact_unsupported")}), 400
        return jsonify({"ok": True, **result})
    except Exception as error:
        log_backend_exception("Independent review orchestration", error)
        return jsonify({"ok": False, **frontend_safe_error("The independent review loop could not be completed.", "review_orchestration_failed")}), 500


@review_orchestrator_bp.get("/review/runs/<safeid:review_run_id>")
def review_run_endpoint(review_run_id: str):
    with _RUNS_LOCK:
        result = deepcopy(_RUNS.get(demo_scoped_key(review_run_id)))
    if not result:
        return jsonify({"ok": False, **frontend_safe_error("Review run was not found.", "review_run_not_found")}), 404
    return jsonify({"ok": True, **result})


__all__ = [
    "MAX_REVIEW_CYCLES",
    "orchestrate_architecture_review",
    "orchestrate_schematic_review",
    "review_orchestrator_bp",
]
