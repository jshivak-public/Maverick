"""Canonical, content-addressed design-intent authority.

This module deliberately sits in front of architecture generation.  It turns
user-authored requirements and their necessary engineering consequences into
one JSON-safe immutable revision, validates coverage, and resolves generation
requests only when their revision id, content hash, and schema version agree.

The in-memory registry is intentionally small and process-local.  It provides
the authority semantics needed by the generation pipeline while allowing a
durable store to wrap the same public API later.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import re
from threading import RLock
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Optional, Sequence


DESIGN_INTENT_SCHEMA_VERSION = "1.0"


_TYPED_REQUIREMENT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "id", "requirement_kind", "statement", "subject", "operator", "value",
        "unit", "tolerance", "category", "priority", "source", "status",
        "required", "minimum_quantity", "verification_method",
        "acceptance_criteria", "source_message_ids",
    ],
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "requirement_kind": {"const": "explicit"},
        "statement": {"type": "string", "minLength": 1},
        "subject": {"type": "string", "minLength": 1},
        "operator": {"type": "string", "minLength": 1},
        "value": {},
        "unit": {"type": "string"},
        "tolerance": {},
        "category": {"type": "string"},
        "priority": {"enum": ["required", "preferred", "optional"]},
        "source": {"const": "user"},
        "status": {"enum": ["accepted", "requires_confirmation"]},
        "required": {"type": "boolean"},
        "minimum_quantity": {"type": "integer", "minimum": 1},
        "verification_method": {"type": "string"},
        "acceptance_criteria": {"type": "object"},
        "source_message_ids": {"type": "array", "items": {"type": "string"}},
        "provenance": {"type": "string"},
        "evidence": {"type": "array"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "verification_status": {"type": "string"},
    },
}


_DERIVED_OBLIGATION_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "id", "requirement_kind", "statement", "subject", "operator", "value",
        "unit", "category", "derived_from_requirement_ids", "reason", "confidence",
        "status", "required", "minimum_quantity", "decision_slot_id",
        "verification_required",
    ],
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "requirement_kind": {"const": "derived_obligation"},
        "statement": {"type": "string", "minLength": 1},
        "subject": {"type": "string", "minLength": 1},
        "operator": {"type": "string", "minLength": 1},
        "value": {},
        "unit": {"type": "string"},
        "category": {"type": "string"},
        "derived_from_requirement_ids": {"type": "array", "minItems": 1, "items": {"type": "string"}},
        "reason": {"type": "string", "minLength": 1},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "status": {"enum": ["accepted", "assumed", "requires_confirmation"]},
        "required": {"type": "boolean"},
        "minimum_quantity": {"type": "integer", "minimum": 1},
        "decision_slot_id": {"type": "string"},
        "verification_required": {"type": "boolean"},
        "provenance": {"type": "string"},
        "evidence": {"type": "array"},
        "verification_status": {"type": "string"},
    },
}


DESIGN_INTENT_REVISION_SCHEMA: Dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "https://maverick.local/schemas/design-intent-revision-1.0.json",
    "title": "DesignIntentRevision",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "revision_id", "project_id", "source_message_ids", "explicit_requirements",
        "derived_obligations", "constraints", "prohibitions", "preferences",
        "assumptions", "unresolved_decisions", "architecture_decision_slots",
        "selected_decisions", "verification_obligations", "required_domain_roles",
        "source_traceability", "schema_version", "content_hash", "coverage_report",
    ],
    "properties": {
        "revision_id": {"type": "string", "minLength": 1},
        "project_id": {"type": "string", "minLength": 1},
        "source_message_ids": {"type": "array", "items": {"type": "string"}},
        "explicit_requirements": {"type": "array", "items": _TYPED_REQUIREMENT_SCHEMA},
        "derived_obligations": {"type": "array", "items": _DERIVED_OBLIGATION_SCHEMA},
        "constraints": {"type": "array", "items": {"$ref": "#/$defs/intentRecord"}},
        "prohibitions": {"type": "array", "items": {"$ref": "#/$defs/intentRecord"}},
        "preferences": {"type": "array", "items": {"$ref": "#/$defs/intentRecord"}},
        "assumptions": {"type": "array", "items": {"$ref": "#/$defs/assumption"}},
        "unresolved_decisions": {"type": "array", "items": {"$ref": "#/$defs/unresolvedDecision"}},
        "architecture_decision_slots": {"type": "array", "items": {"$ref": "#/$defs/decisionSlot"}},
        "selected_decisions": {"type": "array", "items": {"$ref": "#/$defs/selectedDecision"}},
        "verification_obligations": {"type": "array", "items": {"$ref": "#/$defs/verificationObligation"}},
        "required_domain_roles": {"type": "array", "items": {"$ref": "#/$defs/domainRole"}},
        "source_traceability": {"type": "array", "items": {"$ref": "#/$defs/sourceTrace"}},
        "schema_version": {"const": DESIGN_INTENT_SCHEMA_VERSION},
        "content_hash": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "coverage_report": {"type": "object"},
    },
    "$defs": {
        "intentRecord": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "statement", "source_requirement_ids", "status"],
            "properties": {
                "id": {"type": "string"},
                "statement": {"type": "string"},
                "source_requirement_ids": {"type": "array", "items": {"type": "string"}},
                "status": {"enum": ["accepted", "assumed", "requires_confirmation"]},
                "provenance": {"type": "string"},
                "evidence": {"type": "array"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "verification_status": {"type": "string"},
            },
        },
        "assumption": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "statement", "reason", "confidence", "status", "source_requirement_ids"],
            "properties": {
                "id": {"type": "string"},
                "statement": {"type": "string"},
                "reason": {"type": "string"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "status": {"enum": ["accepted", "assumed", "requires_confirmation"]},
                "source_requirement_ids": {"type": "array", "items": {"type": "string"}},
                "provenance": {"type": "string"},
                "evidence": {"type": "array"},
                "verification_status": {"type": "string"},
            },
        },
        "unresolvedDecision": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "question", "reason", "options", "blocking", "source_requirement_ids"],
            "properties": {
                "id": {"type": "string"},
                "question": {"type": "string"},
                "reason": {"type": "string"},
                "options": {"type": "array"},
                "blocking": {"type": "boolean"},
                "source_requirement_ids": {"type": "array", "items": {"type": "string"}},
            },
        },
        "decisionSlot": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "id", "capability_id", "required", "allowed_options", "selection_constraints",
                "requires_user_confirmation", "source_requirement_ids", "source_obligation_ids",
            ],
            "properties": {
                "id": {"type": "string"},
                "capability_id": {"type": "string"},
                "required": {"type": "boolean"},
                "allowed_options": {"type": "array", "items": {"type": "string"}},
                "selection_constraints": {"type": "array"},
                "requires_user_confirmation": {"type": "boolean"},
                "source_requirement_ids": {"type": "array", "items": {"type": "string"}},
                "source_obligation_ids": {"type": "array", "items": {"type": "string"}},
            },
        },
        "selectedDecision": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "id", "decision_type", "decision_slot_id", "selected_option", "origin",
                "rationale", "satisfies_requirement_ids", "satisfies_obligation_ids",
                "evidence", "confidence",
            ],
            "properties": {
                "id": {"type": "string"},
                "decision_type": {"type": "string"},
                "decision_slot_id": {"type": "string"},
                "selected_option": {"type": "string"},
                "origin": {"type": "string"},
                "rationale": {"type": "string"},
                "satisfies_requirement_ids": {"type": "array", "items": {"type": "string"}},
                "satisfies_obligation_ids": {"type": "array", "items": {"type": "string"}},
                "evidence": {"type": "array"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            },
        },
        "verificationObligation": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "id", "statement", "method", "acceptance_criteria", "requirement_ids",
                "obligation_ids", "status",
            ],
            "properties": {
                "id": {"type": "string"},
                "statement": {"type": "string"},
                "method": {"type": "string"},
                "acceptance_criteria": {"type": "object"},
                "requirement_ids": {"type": "array", "items": {"type": "string"}},
                "obligation_ids": {"type": "array", "items": {"type": "string"}},
                "status": {"enum": ["required", "planned", "verified"]},
                "provenance": {"type": "string"},
                "evidence": {"type": "array"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "verification_status": {"type": "string"},
            },
        },
        "domainRole": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "role", "reason", "requirement_ids", "obligation_ids"],
            "properties": {
                "id": {"type": "string"},
                "role": {"type": "string"},
                "reason": {"type": "string"},
                "requirement_ids": {"type": "array", "items": {"type": "string"}},
                "obligation_ids": {"type": "array", "items": {"type": "string"}},
            },
        },
        "sourceTrace": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "source_type", "source_id", "target_type", "target_id", "relation"],
            "properties": {
                "id": {"type": "string"},
                "source_type": {"type": "string"},
                "source_id": {"type": "string"},
                "target_type": {"type": "string"},
                "target_id": {"type": "string"},
                "relation": {"type": "string"},
            },
        },
    },
}


class DesignIntentError(ValueError):
    """Base error for invalid or incomplete design intent."""


class DesignIntentReferenceError(DesignIntentError):
    """Raised when an architecture request names an invalid revision reference."""


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _clean_id(value: Any, fallback: str) -> str:
    token = re.sub(r"[^a-zA-Z0-9_-]+", "_", _text(value)).strip("_-").lower()
    return token or fallback


def _unique_strings(value: Any) -> List[str]:
    return sorted({_text(item) for item in _as_list(value) if _text(item)})


def _unique_ids(value: Any) -> List[str]:
    """Normalize every foreign-key reference exactly like its target ID."""
    return sorted({
        _clean_id(item, "") for item in _as_list(value)
        if _clean_id(item, "")
    })


def _confidence(value: Any, default: float = 0.8) -> float:
    labels = {"high": 0.9, "medium": 0.7, "low": 0.4}
    if isinstance(value, str) and value.strip().lower() in labels:
        return labels[value.strip().lower()]
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if not math.isfinite(number):
        number = default
    return round(max(0.0, min(1.0, number)), 6)


def _positive_int(value: Any, default: int = 1) -> int:
    if isinstance(value, bool):
        return default
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def _json_safe(value: Any, path: str = "revision") -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise DesignIntentError(f"{path} contains a non-finite number.")
        return value
    if isinstance(value, Mapping):
        output: Dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise DesignIntentError(f"{path} contains a non-string object key.")
            output[key] = _json_safe(item, f"{path}.{key}")
        return output
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item, f"{path}[]") for item in value]
    raise DesignIntentError(f"{path} contains non-JSON-safe value {type(value).__name__}.")


def _record_id(prefix: str, seed: Any) -> str:
    body = json.dumps(_json_safe(seed), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return f"{prefix}_{hashlib.sha256(body.encode('utf-8')).hexdigest()[:12]}"


def _statement(raw: Any) -> str:
    if isinstance(raw, str):
        return _text(raw)
    if not isinstance(raw, Mapping):
        return ""
    return _text(
        raw.get("statement") or raw.get("description") or raw.get("requirement")
        or raw.get("title") or raw.get("label") or raw.get("value")
    )


def _criteria(value: Any) -> Dict[str, Any]:
    if isinstance(value, Mapping):
        return _json_safe(value)
    text = _text(value)
    return {"description": text} if text else {}


def _copy_optional_authority_metadata(
    record: Dict[str, Any], source: Mapping[str, Any], *, include_confidence: bool = False,
) -> Dict[str, Any]:
    """Preserve explicit authority metadata without changing older revision hashes."""
    if "provenance" in source:
        record["provenance"] = _clean_id(source.get("provenance"), "unknown")
    if "evidence" in source:
        record["evidence"] = _json_safe(_as_list(source.get("evidence")))
    if include_confidence and "confidence" in source:
        record["confidence"] = _confidence(source.get("confidence"), 0.0)
    if "verification_status" in source:
        record["verification_status"] = _clean_id(source.get("verification_status"), "unverified")
    return record


def _normalize_explicit_requirement(raw: Any, source_message_ids: Sequence[str]) -> Dict[str, Any]:
    source = dict(raw) if isinstance(raw, Mapping) else {"statement": _text(raw)}
    statement = _statement(source)
    subject = _clean_id(source.get("subject"), "functional_capability")
    value = _json_safe(source.get("value")) if "value" in source else statement
    if value in (None, "") and subject == "functional_capability":
        value = statement
    requirement_id = _clean_id(source.get("id"), _record_id("req", {"statement": statement, "subject": subject, "value": value}))
    priority = _clean_id(source.get("priority"), "required")
    if priority not in {"required", "preferred", "optional"}:
        priority = "required"
    status = _clean_id(source.get("status"), "accepted")
    if status not in {"accepted", "requires_confirmation"}:
        status = "accepted"
    messages = _unique_strings(source.get("source_message_ids") or source_message_ids)
    record = {
        "id": requirement_id,
        "requirement_kind": "explicit",
        "statement": statement,
        "subject": subject,
        "operator": _text(source.get("operator") or ("supports" if subject == "functional_capability" else "=")),
        "value": value,
        "unit": _text(source.get("unit") or "none"),
        "tolerance": _json_safe(source.get("tolerance")),
        "category": _clean_id(source.get("category"), "functional" if subject == "functional_capability" else "constraint"),
        "priority": priority,
        "source": "user",
        "status": status,
        "required": source.get("required") is not False and priority != "optional",
        "minimum_quantity": _positive_int(source.get("minimum_quantity"), 1),
        "verification_method": _clean_id(source.get("verification_method"), "functional_test"),
        "acceptance_criteria": _criteria(source.get("acceptance_criteria") or source.get("acceptance_evidence")),
        "source_message_ids": messages,
    }
    return _copy_optional_authority_metadata(record, source, include_confidence=True)


def _normalize_derived_obligation(raw: Any) -> Dict[str, Any]:
    source = dict(raw) if isinstance(raw, Mapping) else {"statement": _text(raw)}
    statement = _statement(source)
    parents = _unique_ids(source.get("derived_from_requirement_ids") or source.get("parent_requirement_ids"))
    subject = _clean_id(source.get("subject"), "functional_capability")
    value = _json_safe(source.get("value")) if "value" in source else statement
    status = _clean_id(source.get("status"), "accepted")
    if status not in {"accepted", "assumed", "requires_confirmation"}:
        status = "accepted"
    record = {
        "id": _clean_id(source.get("id"), _record_id("obl", {"statement": statement, "parents": parents})),
        "requirement_kind": "derived_obligation",
        "statement": statement,
        "subject": subject,
        "operator": _text(source.get("operator") or "supports"),
        "value": value,
        "unit": _text(source.get("unit") or "none"),
        "category": _clean_id(source.get("category"), "functional"),
        "derived_from_requirement_ids": parents,
        "reason": _text(source.get("reason") or "Necessary to satisfy the parent requirement."),
        "confidence": _confidence(source.get("confidence"), 0.9),
        "status": status,
        "required": source.get("required") is not False,
        "minimum_quantity": _positive_int(source.get("minimum_quantity"), 1),
        "decision_slot_id": _clean_id(source.get("decision_slot_id"), "") if source.get("decision_slot_id") else "",
        "verification_required": bool(source.get("verification_required")),
    }
    return _copy_optional_authority_metadata(record, source)


def _normalize_intent_record(raw: Any, prefix: str) -> Dict[str, Any]:
    source = dict(raw) if isinstance(raw, Mapping) else {"statement": _text(raw)}
    statement = _statement(source)
    status = _clean_id(source.get("status"), "accepted")
    if status not in {"accepted", "assumed", "requires_confirmation"}:
        status = "accepted"
    record = {
        "id": _clean_id(source.get("id"), _record_id(prefix, statement)),
        "statement": statement,
        "source_requirement_ids": _unique_ids(source.get("source_requirement_ids") or source.get("requirement_ids")),
        "status": status,
    }
    return _copy_optional_authority_metadata(record, source, include_confidence=True)


def _normalize_assumption(raw: Any) -> Dict[str, Any]:
    source = dict(raw) if isinstance(raw, Mapping) else {"statement": _text(raw)}
    statement = _statement(source)
    status = _clean_id(source.get("status"), "assumed")
    if status not in {"accepted", "assumed", "requires_confirmation"}:
        status = "assumed"
    record = {
        "id": _clean_id(source.get("id"), _record_id("asm", statement)),
        "statement": statement,
        "reason": _text(source.get("reason") or "A safe engineering default was selected."),
        "confidence": _confidence(source.get("confidence"), 0.75),
        "status": status,
        "source_requirement_ids": _unique_ids(source.get("source_requirement_ids") or source.get("requirement_ids")),
    }
    return _copy_optional_authority_metadata(record, source)


def _normalize_unresolved_decision(raw: Any) -> Dict[str, Any]:
    source = dict(raw) if isinstance(raw, Mapping) else {"question": _text(raw)}
    question = _text(source.get("question") or source.get("statement") or source.get("description"))
    record = {
        "id": _clean_id(source.get("id"), _record_id("unresolved", question)),
        "question": question,
        "reason": _text(source.get("reason") or "The available evidence does not determine this choice."),
        "options": _json_safe(_as_list(source.get("options"))),
        "blocking": bool(source.get("blocking") or source.get("requires_user_confirmation")),
        "source_requirement_ids": _unique_ids(source.get("source_requirement_ids") or source.get("requirement_ids")),
    }
    return record


def _normalize_decision_slot(raw: Any) -> Dict[str, Any]:
    source = dict(raw) if isinstance(raw, Mapping) else {}
    slot_id = _clean_id(source.get("id"), _record_id("slot", source))
    return {
        "id": slot_id,
        "capability_id": _clean_id(source.get("capability_id"), slot_id.removeprefix("slot_")),
        "required": source.get("required") is not False,
        "allowed_options": _unique_strings(source.get("allowed_options")),
        "selection_constraints": _json_safe(_as_list(source.get("selection_constraints"))),
        "requires_user_confirmation": bool(source.get("requires_user_confirmation")),
        "source_requirement_ids": _unique_ids(source.get("source_requirement_ids") or source.get("requirement_ids")),
        "source_obligation_ids": _unique_ids(source.get("source_obligation_ids") or source.get("obligation_ids")),
    }


def _normalize_selected_decision(raw: Any) -> Dict[str, Any]:
    source = dict(raw) if isinstance(raw, Mapping) else {}
    slot_id = _clean_id(source.get("decision_slot_id"), "")
    option = _clean_id(source.get("selected_option"), "")
    return {
        "id": _clean_id(source.get("id"), _record_id("decision", {"slot": slot_id, "option": option})),
        "decision_type": _clean_id(source.get("decision_type"), "derived_design_decision"),
        "decision_slot_id": slot_id,
        "selected_option": option,
        "origin": _clean_id(source.get("origin"), "architecture_pattern_selection"),
        "rationale": _text(source.get("rationale") or "Selected as the simplest compatible option."),
        "satisfies_requirement_ids": _unique_ids(source.get("satisfies_requirement_ids") or source.get("requirement_ids")),
        "satisfies_obligation_ids": _unique_ids(source.get("satisfies_obligation_ids") or source.get("obligation_ids")),
        "evidence": _json_safe(_as_list(source.get("evidence"))),
        "confidence": _confidence(source.get("confidence"), 0.85),
    }


def _normalize_verification(raw: Any) -> Dict[str, Any]:
    source = dict(raw) if isinstance(raw, Mapping) else {"statement": _text(raw)}
    statement = _statement(source)
    requirement_ids = _unique_ids(source.get("requirement_ids") or source.get("source_requirement_ids"))
    obligation_ids = _unique_ids(source.get("obligation_ids") or source.get("derived_obligation_ids"))
    status = _clean_id(source.get("status"), "required")
    if status not in {"required", "planned", "verified"}:
        status = "required"
    record = {
        "id": _clean_id(source.get("id"), _record_id("verify", {"statement": statement, "requirements": requirement_ids, "obligations": obligation_ids})),
        "statement": statement,
        "method": _clean_id(source.get("method") or source.get("verification_method"), "test"),
        "acceptance_criteria": _criteria(source.get("acceptance_criteria")),
        "requirement_ids": requirement_ids,
        "obligation_ids": obligation_ids,
        "status": status,
    }
    return _copy_optional_authority_metadata(record, source, include_confidence=True)


def _normalize_role(raw: Any) -> Dict[str, Any]:
    source = dict(raw) if isinstance(raw, Mapping) else {"role": _text(raw)}
    role = _clean_id(source.get("role") or source.get("name"), "")
    return {
        "id": _clean_id(source.get("id"), f"role_{role}" if role else _record_id("role", source)),
        "role": role,
        "reason": _text(source.get("reason") or "Required by the committed design intent."),
        "requirement_ids": _unique_ids(source.get("requirement_ids")),
        "obligation_ids": _unique_ids(source.get("obligation_ids")),
    }


def _normalize_source_trace(raw: Any) -> Dict[str, Any]:
    source = dict(raw) if isinstance(raw, Mapping) else {}
    source_type = _clean_id(source.get("source_type"), "message")
    source_id = _text(source.get("source_id") or source.get("source_message_id") or source.get("source_requirement_id"))
    target_type = _clean_id(source.get("target_type"), "explicit_requirement")
    target_id = _text(source.get("target_id") or source.get("requirement_id"))
    relation = _clean_id(source.get("relation"), "stated_in")
    return {
        "id": _clean_id(source.get("id"), _record_id("trace", {"source": source_id, "target": target_id, "relation": relation})),
        "source_type": source_type,
        "source_id": source_id,
        "target_type": target_type,
        "target_id": target_id,
        "relation": relation,
    }


def _merge_by_id(records: Iterable[Mapping[str, Any]], *, union_fields: Sequence[str] = ()) -> List[Dict[str, Any]]:
    merged: Dict[str, Dict[str, Any]] = {}
    for raw in records:
        record = deepcopy(dict(raw))
        record_id = _text(record.get("id"))
        if not record_id:
            continue
        if record_id not in merged:
            merged[record_id] = record
            continue
        current = merged[record_id]
        for key in union_fields:
            current[key] = _unique_strings([*(_as_list(current.get(key))), *(_as_list(record.get(key)))])
        for key, value in record.items():
            if current.get(key) in (None, "", [], {}):
                current[key] = deepcopy(value)
    return [merged[key] for key in sorted(merged)]


_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12,
}


def _independent_channel_count(text: str) -> Optional[int]:
    number = r"(?P<count>\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|twelve)"
    patterns = (
        rf"\b{number}\b(?:\s+[a-z0-9-]+){{0,5}}\s+independently\s+(?:controlled|driven|actuated)(?:\s+[a-z0-9-]+){{0,4}}\s+(?:motors?|actuators?|loads?|axes|channels?)\b",
        rf"\b{number}\b(?:\s+[a-z0-9-]+){{0,3}}\s+(?:motors?|actuators?|loads?|axes)\b[^.;]{{0,60}}\bindependent(?:ly)?\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            raw = match.group("count").lower()
            return max(1, int(_NUMBER_WORDS.get(raw, raw)))
    return None


def _transport_option(text: str) -> str:
    choices = (
        (r"\bcan[- ]?fd\b", "can_fd"),
        (r"\bcontroller area network\b|\bcan\s+(?:bus|interface|transport|link)\b", "can"),
        (r"\busb\s*(?:cdc|serial|device)?\b", "usb_cdc"),
        (r"\buart\b|\bserial\s+(?:link|transport|interface)\b", "uart"),
        (r"\bethernet\b", "ethernet"),
        (r"\bspi\b", "spi"),
    )
    for pattern, option in choices:
        if re.search(pattern, text, flags=re.IGNORECASE):
            return option
    return ""


def _derive_engineering_intent(explicit: Sequence[Mapping[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    derived: List[Dict[str, Any]] = []
    slots: List[Dict[str, Any]] = []
    decisions: List[Dict[str, Any]] = []
    verification: List[Dict[str, Any]] = []
    roles: List[Dict[str, Any]] = []

    def add_obligation(
        identifier: str,
        statement: str,
        parents: Sequence[str],
        reason: str,
        *,
        category: str = "functional",
        minimum_quantity: int = 1,
        decision_slot_id: str = "",
        verification_required: bool = False,
    ) -> None:
        derived.append(_normalize_derived_obligation({
            "id": identifier,
            "statement": statement,
            "derived_from_requirement_ids": parents,
            "reason": reason,
            "confidence": 0.95,
            "status": "accepted",
            "category": category,
            "minimum_quantity": minimum_quantity,
            "decision_slot_id": decision_slot_id,
            "verification_required": verification_required,
        }))

    for requirement in explicit:
        # Pending or migrated statements are not yet engineering authority.
        # Deriving accepted obligations from them would silently strengthen an
        # unconfirmed claim during normalization.
        if _clean_id(requirement.get("status"), "accepted") != "accepted":
            continue
        requirement_id = str(requirement["id"])
        text = _text(requirement.get("statement")).lower()
        category = _clean_id(requirement.get("category"), "")
        subject = _clean_id(requirement.get("subject"), "")

        safety = category == "safety" or subject == "safety_behavior" or bool(re.search(
            r"\b(?:safety|safe state|fail[- ]?safe|emergency stop|e-stop|hazard|injury|shutdown)\b", text,
        ))
        performance = category == "performance" or subject in {
            "payload_capacity", "operating_runtime", "travel_speed", "power_consumption",
            "sensing_range", "accuracy", "mass", "size",
        }
        if safety or performance:
            default_method = "safety_fault_injection" if safety else "performance_test"
            verification.append(_normalize_verification({
                "id": f"verify_{requirement_id}",
                "statement": f"Verify: {requirement.get('statement')}",
                "method": requirement.get("verification_method") or default_method,
                "acceptance_criteria": requirement.get("acceptance_criteria") or {"requirement": requirement.get("statement")},
                "requirement_ids": [requirement_id],
                "status": "required",
            }))

        resilient_control = bool(
            re.search(r"\b(?:real[- ]?time|feedback|motor|actuator|motion|control loop|stable control)\b", text)
            and re.search(r"\b(?:linux|host|sbc|processor|application|compute)\b", text)
            and re.search(
                r"\b(?:crash(?:es|ed|ing)?|fail(?:s|ed|ing|ure|ures)?|hang(?:s|ing)?|"
                r"reboot(?:s|ed|ing)?|unavailable|communication loss|disconnect(?:s|ed|ion)?)\b",
                text,
            )
        )
        if resilient_control:
            reason = "Resilient closed-loop control cannot depend on the availability or scheduling of the supervisory processor."
            for identifier, statement, category_name, verify in (
                ("obl_real_time_controller_authority", "A real-time controller owns time-critical control authority.", "control", False),
                ("obl_local_feedback_control", "Feedback control executes locally on the real-time controller.", "control", True),
                ("obl_command_heartbeat", "The real-time controller monitors a supervisory command heartbeat.", "communication", True),
                ("obl_command_freshness", "Commands carry freshness information and stale commands are rejected.", "communication", True),
                ("obl_command_timeout_behavior", "Loss or staleness of commands triggers deterministic timeout behavior.", "safety", True),
                ("obl_deterministic_safe_state", "Controller or communication failure enters a deterministic safe state.", "safety", True),
                ("obl_startup_disabled", "Energy-delivering outputs remain disabled until valid startup conditions are met.", "safety", True),
            ):
                add_obligation(identifier, statement, [requirement_id], reason, category=category_name, verification_required=verify)
            roles.append(_normalize_role({
                "role": "controller", "reason": reason, "requirement_ids": [requirement_id],
                "obligation_ids": ["obl_real_time_controller_authority", "obl_local_feedback_control"],
            }))

        interprocessor = bool(
            re.search(r"\b(?:communicat|link|transport|command|status|data exchange|interface)\w*\b", text)
            and re.search(r"\b(?:linux|host|sbc|application processor|compute processor|processor)\b", text)
            and re.search(r"\b(?:mcu|microcontroller|real[- ]?time controller|secondary processor|controller)\b", text)
        )
        if interprocessor:
            reason = "Communication between independently executing processors requires transport, integrity, freshness, and defined failure semantics."
            slot_id = "slot_interprocessor_transport"
            add_obligation("obl_interprocessor_communication", "Provide an interprocessor communication capability.", [requirement_id], reason, category="communication", decision_slot_id=slot_id)
            add_obligation("obl_bidirectional_command_status", "Transport commands in one direction and status or faults in the other.", [requirement_id], reason, category="communication", verification_required=True)
            add_obligation("obl_transport_integrity", "Detect corrupted interprocessor messages.", [requirement_id], reason, category="communication", verification_required=True)
            add_obligation("obl_transport_sequence_freshness", "Detect stale, duplicated, or out-of-order interprocessor messages.", [requirement_id], reason, category="communication", verification_required=True)
            add_obligation("obl_transport_failure_behavior", "Define behavior for transport loss and endpoint reboot.", [requirement_id], reason, category="safety", verification_required=True)
            slots.append(_normalize_decision_slot({
                "id": slot_id,
                "capability_id": "interprocessor_communication",
                "required": True,
                "allowed_options": ["usb_cdc", "uart", "can", "can_fd", "ethernet", "spi"],
                "selection_constraints": [],
                "requires_user_confirmation": False,
                "source_requirement_ids": [requirement_id],
                "source_obligation_ids": ["obl_interprocessor_communication"],
            }))
            option = _transport_option(text)
            if option:
                decisions.append(_normalize_selected_decision({
                    "id": "decision_interprocessor_transport",
                    "decision_slot_id": slot_id,
                    "selected_option": option,
                    "origin": "explicit_user_requirement",
                    "rationale": f"The user explicitly named {option.replace('_', ' ')} as the interprocessor transport.",
                    "satisfies_requirement_ids": [requirement_id],
                    "satisfies_obligation_ids": ["obl_interprocessor_communication"],
                    "confidence": 1.0,
                }))

        count = _independent_channel_count(text)
        if count:
            reason = "Independent physical actuators require independently represented command and rated drive channels."
            add_obligation(
                "obl_independent_control_channels",
                f"Provide {count} independent actuator control channels.",
                [requirement_id], reason, category="control", minimum_quantity=count,
            )
            add_obligation(
                "obl_independent_driver_channels",
                f"Provide {count} independently rated actuator driver channels or an equivalent rated multi-channel implementation.",
                [requirement_id], reason, category="actuation", minimum_quantity=count,
            )
            if re.search(r"\b(?:closed[- ]?loop|feedback|stable|encoder|position|velocity|speed control)\b", text):
                add_obligation(
                    "obl_independent_feedback_channels",
                    f"Provide {count} independently attributable feedback channels.",
                    [requirement_id], "Independent closed-loop channels require independently attributable feedback.",
                    category="sensing", minimum_quantity=count, verification_required=True,
                )
            for role in ("controller", "motor_driver", "actuator"):
                roles.append(_normalize_role({
                    "role": role, "reason": reason, "requirement_ids": [requirement_id],
                    "obligation_ids": ["obl_independent_control_channels", "obl_independent_driver_channels"],
                }))

    for obligation in derived:
        if not obligation.get("verification_required"):
            continue
        verification.append(_normalize_verification({
            "id": f"verify_{obligation['id']}",
            "statement": f"Verify derived obligation: {obligation['statement']}",
            "method": "fault_injection_test" if obligation.get("category") == "safety" else "integration_test",
            "acceptance_criteria": {"obligation": obligation["statement"]},
            "obligation_ids": [obligation["id"]],
            "requirement_ids": obligation["derived_from_requirement_ids"],
            "status": "required",
        }))

    return {
        "derived_obligations": derived,
        "architecture_decision_slots": slots,
        "selected_decisions": decisions,
        "verification_obligations": verification,
        "required_domain_roles": roles,
    }


def _normalize_revision_content(candidate: Mapping[str, Any], *, derive_obligations: bool = True) -> Dict[str, Any]:
    source = _json_safe(candidate)
    schema = _text(source.get("schema_version"))
    if schema and schema != DESIGN_INTENT_SCHEMA_VERSION:
        raise DesignIntentError(
            f"Unsupported DesignIntentRevision schema {schema!r}; expected {DESIGN_INTENT_SCHEMA_VERSION!r}."
        )
    project_id = _clean_id(source.get("project_id"), "")
    if not project_id:
        raise DesignIntentError("DesignIntentRevision requires project_id.")
    source_message_ids = _unique_strings(source.get("source_message_ids"))
    explicit = _merge_by_id(
        (_normalize_explicit_requirement(item, source_message_ids) for item in _as_list(source.get("explicit_requirements"))),
        union_fields=("source_message_ids",),
    )
    derived = [_normalize_derived_obligation(item) for item in _as_list(source.get("derived_obligations"))]
    slots = [_normalize_decision_slot(item) for item in _as_list(source.get("architecture_decision_slots"))]
    decisions = [_normalize_selected_decision(item) for item in _as_list(source.get("selected_decisions"))]
    verification = [_normalize_verification(item) for item in _as_list(source.get("verification_obligations"))]
    roles = [_normalize_role(item) for item in _as_list(source.get("required_domain_roles"))]

    if derive_obligations:
        inferred = _derive_engineering_intent(explicit)
        derived.extend(inferred["derived_obligations"])
        slots.extend(inferred["architecture_decision_slots"])
        decisions.extend(inferred["selected_decisions"])
        verification.extend(inferred["verification_obligations"])
        roles.extend(inferred["required_domain_roles"])

    derived = _merge_by_id(derived, union_fields=("derived_from_requirement_ids",))
    slots = _merge_by_id(slots, union_fields=("allowed_options", "source_requirement_ids", "source_obligation_ids"))
    decisions = _merge_by_id(decisions, union_fields=("satisfies_requirement_ids", "satisfies_obligation_ids"))
    verification = _merge_by_id(verification, union_fields=("requirement_ids", "obligation_ids"))
    roles = _merge_by_id(roles, union_fields=("requirement_ids", "obligation_ids"))

    traces = [_normalize_source_trace(item) for item in _as_list(source.get("source_traceability"))]
    for requirement in explicit:
        for message_id in requirement.get("source_message_ids", []):
            traces.append(_normalize_source_trace({
                "source_type": "message",
                "source_id": message_id,
                "target_type": "explicit_requirement",
                "target_id": requirement["id"],
                "relation": "stated_in",
            }))
    for obligation in derived:
        for requirement_id in obligation.get("derived_from_requirement_ids", []):
            traces.append(_normalize_source_trace({
                "source_type": "explicit_requirement",
                "source_id": requirement_id,
                "target_type": "derived_obligation",
                "target_id": obligation["id"],
                "relation": "derives",
            }))

    return {
        "project_id": project_id,
        "source_message_ids": source_message_ids,
        "explicit_requirements": explicit,
        "derived_obligations": derived,
        "constraints": _merge_by_id((_normalize_intent_record(item, "constraint") for item in _as_list(source.get("constraints"))), union_fields=("source_requirement_ids",)),
        "prohibitions": _merge_by_id((_normalize_intent_record(item, "prohibition") for item in _as_list(source.get("prohibitions"))), union_fields=("source_requirement_ids",)),
        "preferences": _merge_by_id((_normalize_intent_record(item, "preference") for item in _as_list(source.get("preferences"))), union_fields=("source_requirement_ids",)),
        "assumptions": _merge_by_id((_normalize_assumption(item) for item in _as_list(source.get("assumptions"))), union_fields=("source_requirement_ids",)),
        "unresolved_decisions": _merge_by_id((_normalize_unresolved_decision(item) for item in _as_list(source.get("unresolved_decisions"))), union_fields=("source_requirement_ids",)),
        "architecture_decision_slots": slots,
        "selected_decisions": decisions,
        "verification_obligations": verification,
        "required_domain_roles": roles,
        "source_traceability": _merge_by_id(traces),
        "schema_version": DESIGN_INTENT_SCHEMA_VERSION,
    }


def _canonical_content(revision: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        key: deepcopy(revision[key])
        for key in (
            "project_id", "source_message_ids", "explicit_requirements", "derived_obligations",
            "constraints", "prohibitions", "preferences", "assumptions", "unresolved_decisions",
            "architecture_decision_slots", "selected_decisions", "verification_obligations",
            "required_domain_roles", "source_traceability", "schema_version",
        )
    }


def _content_hash(revision: Mapping[str, Any]) -> str:
    body = json.dumps(_canonical_content(revision), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _coverage_for_normalized(revision: Mapping[str, Any]) -> Dict[str, Any]:
    explicit = [item for item in revision.get("explicit_requirements", []) if isinstance(item, Mapping)]
    derived = [item for item in revision.get("derived_obligations", []) if isinstance(item, Mapping)]
    slots = [item for item in revision.get("architecture_decision_slots", []) if isinstance(item, Mapping)]
    decisions = [item for item in revision.get("selected_decisions", []) if isinstance(item, Mapping)]
    verification = [item for item in revision.get("verification_obligations", []) if isinstance(item, Mapping)]
    explicit_ids = {str(item.get("id")) for item in explicit if item.get("id")}
    derived_ids = {str(item.get("id")) for item in derived if item.get("id")}
    slot_by_id = {str(item.get("id")): item for item in slots if item.get("id")}
    decision_by_slot = {str(item.get("decision_slot_id")): item for item in decisions if item.get("decision_slot_id")}
    errors: List[str] = []

    typed_explicit = []
    for item in explicit:
        typed = bool(
            item.get("id") and item.get("statement") and item.get("subject") and item.get("operator")
            and item.get("value") is not None and isinstance(item.get("unit"), str)
        )
        typed_explicit.append(typed)
        if not typed:
            errors.append(f"Explicit requirement {item.get('id') or '<unknown>'} is not fully typed.")
    if not explicit:
        errors.append("At least one explicit requirement is required.")

    valid_derived = []
    for item in derived:
        parents = set(_unique_strings(item.get("derived_from_requirement_ids")))
        valid = bool(parents) and parents <= explicit_ids and bool(item.get("reason"))
        valid_derived.append(valid)
        if not valid:
            errors.append(
                f"Derived obligation {item.get('id') or '<unknown>'} must reference existing explicit parent requirements and include a reason."
            )

    required_decision_obligations = [item for item in derived if item.get("decision_slot_id")]
    covered_decisions = []
    for obligation in required_decision_obligations:
        slot_id = str(obligation.get("decision_slot_id"))
        slot = slot_by_id.get(slot_id)
        selected = decision_by_slot.get(slot_id)
        covered = bool(slot or selected)
        covered_decisions.append(covered)
        if not covered:
            errors.append(f"Derived obligation {obligation.get('id')} has no decision, decision slot, or justified unresolved decision.")

    for decision in decisions:
        slot_id = str(decision.get("decision_slot_id") or "")
        slot = slot_by_id.get(slot_id)
        if not slot:
            errors.append(f"Selected decision {decision.get('id')} references unknown decision slot {slot_id!r}.")
            continue
        allowed = set(_unique_strings(slot.get("allowed_options")))
        if allowed and decision.get("selected_option") not in allowed:
            errors.append(f"Selected decision {decision.get('id')} uses an option not allowed by {slot_id}.")
    for slot in slots:
        if slot.get("required") and not slot.get("allowed_options"):
            errors.append(f"Required decision slot {slot.get('id')} has no allowed options.")

    verification_required_requirements = {
        str(item.get("id"))
        for item in explicit
        if item.get("required") and (
            item.get("category") in {"safety", "performance"}
            or item.get("subject") in {
                "safety_behavior", "payload_capacity", "operating_runtime", "travel_speed",
                "power_consumption", "sensing_range", "accuracy", "mass", "size",
            }
        )
    }
    verification_required_obligations = {
        str(item.get("id")) for item in derived if item.get("verification_required")
    }
    verified_req_ids = {value for item in verification for value in _unique_strings(item.get("requirement_ids"))}
    verified_obl_ids = {value for item in verification for value in _unique_strings(item.get("obligation_ids"))}
    missing_verification = sorted(
        (verification_required_requirements - verified_req_ids)
        | (verification_required_obligations - verified_obl_ids)
    )
    if missing_verification:
        errors.append("Missing verification obligations for: " + ", ".join(missing_verification) + ".")

    for kind in ("constraints", "prohibitions", "preferences", "assumptions"):
        for item in revision.get(kind, []):
            if not isinstance(item, Mapping) or not _statement(item):
                errors.append(f"{kind} contains an untyped or empty record.")

    traces = [item for item in revision.get("source_traceability", []) if isinstance(item, Mapping)]
    traced_explicit = {
        str(item.get("target_id")) for item in traces
        if item.get("target_type") == "explicit_requirement" and item.get("source_type") == "message"
    }
    expected_traces = {str(item.get("id")) for item in explicit if item.get("source_message_ids")}
    source_traceability_coverage = (
        len(expected_traces & traced_explicit) / len(expected_traces) if expected_traces else 1.0
    )
    if source_traceability_coverage < 1.0:
        errors.append("One or more explicit requirements lack source-message traceability.")

    unresolved_blocking = [
        str(item.get("id")) for item in revision.get("unresolved_decisions", [])
        if isinstance(item, Mapping) and item.get("blocking")
    ]
    if unresolved_blocking:
        errors.append("Materially consequential decisions remain unresolved.")

    explicit_coverage = sum(typed_explicit) / len(explicit) if explicit else 0.0
    derived_coverage = sum(valid_derived) / len(derived) if derived else 1.0
    decision_coverage = sum(covered_decisions) / len(required_decision_obligations) if required_decision_obligations else 1.0
    verification_total = len(verification_required_requirements) + len(verification_required_obligations)
    verification_covered = (
        len(verification_required_requirements & verified_req_ids)
        + len(verification_required_obligations & verified_obl_ids)
    )
    verification_coverage = verification_covered / verification_total if verification_total else 1.0
    unique_errors = list(dict.fromkeys(errors))
    return {
        "explicit_requirement_coverage": round(explicit_coverage, 6),
        "derived_obligation_coverage": round(derived_coverage, 6),
        "decision_slot_coverage": round(decision_coverage, 6),
        "verification_coverage": round(verification_coverage, 6),
        "source_traceability_coverage": round(source_traceability_coverage, 6),
        "unresolved_blocking_decisions": unresolved_blocking,
        "missing_verification_ids": missing_verification,
        "errors": unique_errors,
        "valid": not unique_errors,
    }


def normalize_design_intent_revision(
    candidate: Mapping[str, Any], *, derive_obligations: bool = True,
) -> Dict[str, Any]:
    """Normalize a candidate and deterministically stamp its immutable identity."""
    if not isinstance(candidate, Mapping):
        raise DesignIntentError("DesignIntentRevision candidate must be an object.")
    normalized = _normalize_revision_content(candidate, derive_obligations=derive_obligations)
    content_hash = _content_hash(normalized)
    revision_id = f"{normalized['project_id']}:design_intent:{content_hash[:16]}"
    supplied_hash = _text(candidate.get("content_hash"))
    supplied_revision_id = _text(candidate.get("revision_id"))
    if supplied_hash and supplied_hash != content_hash:
        raise DesignIntentReferenceError("Supplied DesignIntentRevision content_hash does not match its canonical content.")
    if supplied_revision_id and supplied_revision_id != revision_id:
        raise DesignIntentReferenceError("Supplied DesignIntentRevision revision_id does not match its canonical content.")
    normalized["revision_id"] = revision_id
    normalized["content_hash"] = content_hash
    normalized["coverage_report"] = _coverage_for_normalized(normalized)
    # Reorder identity fields for stable, human-readable serialized artifacts.
    ordered = {
        "revision_id": normalized["revision_id"],
        "project_id": normalized["project_id"],
        "source_message_ids": normalized["source_message_ids"],
        "explicit_requirements": normalized["explicit_requirements"],
        "derived_obligations": normalized["derived_obligations"],
        "constraints": normalized["constraints"],
        "prohibitions": normalized["prohibitions"],
        "preferences": normalized["preferences"],
        "assumptions": normalized["assumptions"],
        "unresolved_decisions": normalized["unresolved_decisions"],
        "architecture_decision_slots": normalized["architecture_decision_slots"],
        "selected_decisions": normalized["selected_decisions"],
        "verification_obligations": normalized["verification_obligations"],
        "required_domain_roles": normalized["required_domain_roles"],
        "source_traceability": normalized["source_traceability"],
        "schema_version": normalized["schema_version"],
        "content_hash": normalized["content_hash"],
        "coverage_report": normalized["coverage_report"],
    }
    # A final serialization is both an assertion and a defensive deep copy.
    return json.loads(json.dumps(ordered, sort_keys=False, ensure_ascii=False, allow_nan=False))


def create_design_intent_revision(
    project_id: Any,
    source_message_ids: Optional[Sequence[str]] = None,
    explicit_requirements: Optional[Sequence[Any]] = None,
    *,
    derived_obligations: Optional[Sequence[Any]] = None,
    constraints: Optional[Sequence[Any]] = None,
    prohibitions: Optional[Sequence[Any]] = None,
    preferences: Optional[Sequence[Any]] = None,
    assumptions: Optional[Sequence[Any]] = None,
    unresolved_decisions: Optional[Sequence[Any]] = None,
    architecture_decision_slots: Optional[Sequence[Any]] = None,
    selected_decisions: Optional[Sequence[Any]] = None,
    verification_obligations: Optional[Sequence[Any]] = None,
    required_domain_roles: Optional[Sequence[Any]] = None,
    source_traceability: Optional[Sequence[Any]] = None,
    derive_obligations: bool = True,
) -> Dict[str, Any]:
    """Create a normalized, content-addressed DesignIntentRevision candidate.

    ``project_id`` may also be a complete candidate mapping.  Supporting both
    forms keeps route code concise while preserving the explicit keyword API
    used by extraction and migration callers.
    """
    if isinstance(project_id, Mapping):
        if any(value is not None for value in (
            source_message_ids, explicit_requirements, derived_obligations,
            constraints, prohibitions, preferences, assumptions,
            unresolved_decisions, architecture_decision_slots,
            selected_decisions, verification_obligations,
            required_domain_roles, source_traceability,
        )):
            raise DesignIntentError("Pass either a complete candidate mapping or explicit creation fields, not both.")
        return normalize_design_intent_revision(project_id, derive_obligations=derive_obligations)
    return normalize_design_intent_revision({
        "project_id": project_id,
        "source_message_ids": list(source_message_ids or []),
        "explicit_requirements": list(explicit_requirements or []),
        "derived_obligations": list(derived_obligations or []),
        "constraints": list(constraints or []),
        "prohibitions": list(prohibitions or []),
        "preferences": list(preferences or []),
        "assumptions": list(assumptions or []),
        "unresolved_decisions": list(unresolved_decisions or []),
        "architecture_decision_slots": list(architecture_decision_slots or []),
        "selected_decisions": list(selected_decisions or []),
        "verification_obligations": list(verification_obligations or []),
        "required_domain_roles": list(required_domain_roles or []),
        "source_traceability": list(source_traceability or []),
        "schema_version": DESIGN_INTENT_SCHEMA_VERSION,
    }, derive_obligations=derive_obligations)


def validate_design_intent_coverage(revision: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the deterministic pre-compilation coverage gate report."""
    try:
        normalized = normalize_design_intent_revision(revision)
    except DesignIntentError as error:
        return {
            "explicit_requirement_coverage": 0.0,
            "derived_obligation_coverage": 0.0,
            "decision_slot_coverage": 0.0,
            "verification_coverage": 0.0,
            "source_traceability_coverage": 0.0,
            "unresolved_blocking_decisions": [],
            "missing_verification_ids": [],
            "errors": [str(error)],
            "valid": False,
        }
    return deepcopy(normalized["coverage_report"])


class DesignIntentRevisionRegistry:
    """Thread-safe append-only registry storing immutable canonical JSON bytes."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._records: Dict[str, str] = {}

    def commit(self, candidate: Mapping[str, Any]) -> Dict[str, Any]:
        revision = normalize_design_intent_revision(candidate)
        report = revision["coverage_report"]
        if not report.get("valid"):
            raise DesignIntentError("Design intent coverage gate failed: " + " | ".join(report.get("errors") or []))
        revision_id = revision["revision_id"]
        encoded = json.dumps(revision, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        with self._lock:
            existing = self._records.get(revision_id)
            if existing is not None and existing != encoded:
                raise DesignIntentError(f"Immutable revision collision for {revision_id}.")
            self._records.setdefault(revision_id, encoded)
            return json.loads(self._records[revision_id])

    def get(self, revision_id: str) -> Dict[str, Any]:
        with self._lock:
            encoded = self._records.get(_text(revision_id))
            if encoded is None:
                raise DesignIntentReferenceError(f"Unknown DesignIntentRevision {revision_id!r}.")
            return json.loads(encoded)

    def contains(self, revision_id: str) -> bool:
        with self._lock:
            return _text(revision_id) in self._records


_DESIGN_INTENT_REGISTRY = DesignIntentRevisionRegistry()


def commit_design_intent_revision(candidate: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate and append one immutable revision to the process registry."""
    return _DESIGN_INTENT_REGISTRY.commit(candidate)


def get_design_intent_revision(revision_id: str) -> Dict[str, Any]:
    """Return a defensive copy of a committed revision."""
    return _DESIGN_INTENT_REGISTRY.get(revision_id)


def resolve_design_intent_reference(payload: Mapping[str, Any]) -> Dict[str, Any]:
    """Strictly resolve the three-field generation reference and optional inline revision.

    Required request fields are ``design_intent_revision_id``,
    ``design_intent_content_hash``, and ``design_intent_schema_version``.  An
    inline ``design_intent_revision`` is accepted only when its canonical
    identity exactly matches all three fields; it is then committed atomically.
    """
    if not isinstance(payload, Mapping):
        raise DesignIntentReferenceError("Architecture request must be an object containing a design-intent reference.")
    revision_id = _text(payload.get("design_intent_revision_id"))
    content_hash = _text(payload.get("design_intent_content_hash"))
    schema_version = _text(payload.get("design_intent_schema_version"))
    missing = [
        key for key, value in (
            ("design_intent_revision_id", revision_id),
            ("design_intent_content_hash", content_hash),
            ("design_intent_schema_version", schema_version),
        ) if not value
    ]
    if missing:
        raise DesignIntentReferenceError("Missing required design-intent reference fields: " + ", ".join(missing) + ".")
    if schema_version != DESIGN_INTENT_SCHEMA_VERSION:
        raise DesignIntentReferenceError(
            f"Design-intent schema mismatch: request={schema_version!r}, supported={DESIGN_INTENT_SCHEMA_VERSION!r}."
        )

    inline = payload.get("design_intent_revision")
    if inline is not None:
        if not isinstance(inline, Mapping):
            raise DesignIntentReferenceError("design_intent_revision must be an object when supplied inline.")
        inline_revision_id = _text(inline.get("revision_id") or inline.get("design_intent_revision_id"))
        inline_content_hash = _text(inline.get("content_hash") or inline.get("design_intent_content_hash"))
        inline_schema_version = _text(inline.get("schema_version") or inline.get("design_intent_schema_version"))
        if inline_revision_id and inline_revision_id != revision_id:
            raise DesignIntentReferenceError("Inline DesignIntentRevision does not match design_intent_revision_id.")
        if inline_content_hash and inline_content_hash != content_hash:
            raise DesignIntentReferenceError("Inline DesignIntentRevision does not match design_intent_content_hash.")
        if inline_schema_version and inline_schema_version != schema_version:
            raise DesignIntentReferenceError("Inline DesignIntentRevision does not match design_intent_schema_version.")

        # Prefer the already committed server authority when it exists. The UI
        # may retain presentation-only fields on its local projection; those
        # must never be allowed to manufacture a new canonical revision or
        # cause a false 409 immediately after this process committed the exact
        # referenced revision.
        try:
            committed = get_design_intent_revision(revision_id)
        except DesignIntentReferenceError:
            committed = None
        if committed is not None:
            if committed["content_hash"] != content_hash:
                raise DesignIntentReferenceError(
                    "Committed DesignIntentRevision content hash mismatch; the request is stale or corrupted."
                )
            if committed["schema_version"] != schema_version:
                raise DesignIntentReferenceError("Committed DesignIntentRevision schema mismatch.")
            revision = committed
        else:
            try:
                candidate = normalize_design_intent_revision(inline)
            except DesignIntentError as error:
                raise DesignIntentReferenceError(f"Invalid inline DesignIntentRevision: {error}") from error
            if candidate["revision_id"] != revision_id:
                raise DesignIntentReferenceError("Inline DesignIntentRevision does not match design_intent_revision_id.")
            if candidate["content_hash"] != content_hash:
                raise DesignIntentReferenceError("Inline DesignIntentRevision does not match design_intent_content_hash.")
            if candidate["schema_version"] != schema_version:
                raise DesignIntentReferenceError("Inline DesignIntentRevision does not match design_intent_schema_version.")
            revision = commit_design_intent_revision(candidate)
    else:
        revision = get_design_intent_revision(revision_id)

    if revision["revision_id"] != revision_id:
        raise DesignIntentReferenceError("Committed DesignIntentRevision id mismatch.")
    if revision["content_hash"] != content_hash:
        raise DesignIntentReferenceError("Committed DesignIntentRevision content hash mismatch; the request is stale or corrupted.")
    if revision["schema_version"] != schema_version:
        raise DesignIntentReferenceError("Committed DesignIntentRevision schema mismatch.")
    if not revision.get("coverage_report", {}).get("valid"):
        raise DesignIntentReferenceError("Committed DesignIntentRevision no longer passes the coverage gate.")
    return deepcopy(revision)


def _model_contract_requirement(item: Mapping[str, Any], *, source: str) -> Dict[str, Any]:
    statement = _text(item.get("statement") or item.get("description"))
    subject = _clean_id(item.get("subject"), "functional_capability")
    value = _json_safe(item.get("value")) if "value" in item else statement
    return {
        "id": _clean_id(item.get("id"), _record_id("req", statement)),
        "category": _clean_id(item.get("category"), "functional"),
        "subject": subject,
        "operator": _text(item.get("operator") or ("supports" if subject == "functional_capability" else "=")),
        "value": value,
        "unit": _text(item.get("unit") or "none"),
        "tolerance": _json_safe(item.get("tolerance")),
        "priority": _clean_id(item.get("priority"), "required"),
        "source": source,
        "description": statement,
        "verification_method": _clean_id(item.get("verification_method"), "functional_test"),
        "acceptance_criteria": _criteria(item.get("acceptance_criteria")),
        "required": item.get("required") is not False,
        "minimum_quantity": _positive_int(item.get("minimum_quantity"), 1),
        "acceptance_evidence": _text(item.get("acceptance_evidence") or "Verify the typed acceptance criteria."),
    }


def design_intent_to_model_contract(revision: Mapping[str, Any]) -> Dict[str, Any]:
    """Project a committed intent into the legacy planning-contract shape."""
    normalized = normalize_design_intent_revision(revision)
    requirements: List[Dict[str, Any]] = []
    for item in normalized["explicit_requirements"]:
        requirements.append(_model_contract_requirement(item, source="user"))
    for item in normalized["derived_obligations"]:
        projected = _model_contract_requirement(item, source="derived")
        projected["parent_requirement_ids"] = list(item["derived_from_requirement_ids"])
        requirements.append(projected)

    relationships = []
    for item in normalized["derived_obligations"]:
        parents = list(item["derived_from_requirement_ids"])
        relationships.append({
            "id": f"rel_{item['id']}",
            "description": item["reason"],
            "required": item.get("required") is not False,
            "from_requirement_ids": parents,
            "to_requirement_ids": [item["id"]],
            "minimum_count": _positive_int(item.get("minimum_quantity"), 1),
            "directional": True,
            "allow_colocated": True,
            "acceptance_evidence": f"Trace {item['id']} to {', '.join(parents)}.",
        })
    return {
        "contract_id": normalized["revision_id"],
        "scope_summary": "Committed design intent for " + normalized["project_id"],
        "assumptions": [item["statement"] for item in normalized["assumptions"]],
        "assumption_records": deepcopy(normalized["assumptions"]),
        "requirements": requirements,
        "explicit_requirements": deepcopy(normalized["explicit_requirements"]),
        "derived_obligations": deepcopy(normalized["derived_obligations"]),
        "relationships": relationships,
        "constraints": [
            {"id": item["id"], "description": item["statement"], "required": item.get("status") != "requires_confirmation"}
            for item in [*normalized["constraints"], *normalized["prohibitions"]]
        ],
        "prohibitions": deepcopy(normalized["prohibitions"]),
        "preferences": deepcopy(normalized["preferences"]),
        "architecture_decision_slots": deepcopy(normalized["architecture_decision_slots"]),
        "selected_decisions": deepcopy(normalized["selected_decisions"]),
        "verification_obligations": deepcopy(normalized["verification_obligations"]),
        "required_domain_roles": deepcopy(normalized["required_domain_roles"]),
        "source_traceability": deepcopy(normalized["source_traceability"]),
        "verification_targets": [item["statement"] for item in normalized["verification_obligations"]],
        "open_questions": [item["question"] for item in normalized["unresolved_decisions"]],
        "design_intent_revision_id": normalized["revision_id"],
        "design_intent_content_hash": normalized["content_hash"],
        "design_intent_schema_version": normalized["schema_version"],
    }


def model_contract_to_design_intent_revision(
    contract: Mapping[str, Any],
    *,
    project_id: str = "legacy_project",
    source_message_ids: Optional[Sequence[str]] = None,
    commit: bool = False,
) -> Dict[str, Any]:
    """Migrate a legacy model-authored contract as unverified candidate intent.

    A legacy planning contract can preserve useful content, but it cannot prove
    that a claim was user-authored or previously verified.  Migration therefore
    keeps every imported authority-bearing record pending confirmation, records
    legacy provenance and evidence explicitly, and adds a blocking review
    decision.  The caller must review and create a new current revision before
    this candidate can become generation authority.
    """
    if not isinstance(contract, Mapping):
        raise DesignIntentError("Legacy model contract must be an object.")
    migration_provenance = "legacy_model_contract_migration"
    legacy_contract_id = _clean_id(contract.get("contract_id"), "legacy_model_contract")

    def evidence_for(raw: Any) -> List[Any]:
        source = dict(raw) if isinstance(raw, Mapping) else {}
        return _json_safe(_as_list(source.get("evidence") or source.get("evidence_ids")))

    def confidence_for(raw: Any) -> float:
        source = dict(raw) if isinstance(raw, Mapping) else {}
        evidence = evidence_for(source)
        default = 0.25 if evidence else 0.0
        # Legacy confidence is a migration hint, not verification authority.
        return min(_confidence(source.get("confidence"), default), 0.5)

    def migrated_record(raw: Any, *, kind: str) -> Dict[str, Any]:
        source = dict(raw) if isinstance(raw, Mapping) else {"statement": _text(raw)}
        evidence = evidence_for(source)
        migrated = {
            **source,
            "status": "requires_confirmation",
            "provenance": migration_provenance,
            "evidence": evidence,
            "confidence": confidence_for(source),
            "verification_status": "unverified",
        }
        if kind == "explicit":
            criteria = _criteria(source.get("acceptance_criteria") or source.get("acceptance_evidence"))
            criteria["migration"] = {
                "source_contract_id": legacy_contract_id,
                "provenance": migration_provenance,
                "verification_status": "unverified",
            }
            migrated["acceptance_criteria"] = criteria
        elif kind == "derived":
            original_reason = _text(source.get("reason") or source.get("inference_reason"))
            migrated["reason"] = (
                "Migrated from a legacy derived requirement without canonical verification."
                + (f" Legacy rationale: {original_reason}" if original_reason else "")
            )
            migrated["verification_required"] = True
        elif kind == "assumption":
            original_reason = _text(source.get("reason"))
            migrated["reason"] = (
                "Migrated legacy assumption; its evidence and applicability require review."
                + (f" Legacy rationale: {original_reason}" if original_reason else "")
            )
        return migrated

    raw_requirements = [dict(item) for item in _as_list(contract.get("requirements")) if isinstance(item, Mapping)]
    raw_explicit: List[Dict[str, Any]] = []
    raw_derived: List[Dict[str, Any]] = []
    for item in raw_requirements:
        source = _clean_id(item.get("source"), "user")
        parents = _unique_ids(item.get("parent_requirement_ids") or item.get("derived_from_requirement_ids"))
        if source == "derived" or parents:
            raw_derived.append({
                **item,
                "statement": _statement(item),
                "derived_from_requirement_ids": parents,
            })
        else:
            raw_explicit.append({**item, "statement": _statement(item)})

    # Parentless legacy "derived" records have lost the evidence needed to
    # reconstruct derivation.  Keep their text as pending requirements instead
    # of manufacturing parent links.
    parented_derived: List[Dict[str, Any]] = []
    for item in raw_derived:
        if item.get("derived_from_requirement_ids"):
            parented_derived.append(item)
        else:
            raw_explicit.append({**item, "source": "user"})

    explicit = [migrated_record(item, kind="explicit") for item in raw_explicit]
    pending_derived = [migrated_record(item, kind="derived") for item in parented_derived]
    explicit_ids = [_clean_id(item.get("id"), "") for item in explicit if _clean_id(item.get("id"), "")]
    derived_ids = [_clean_id(item.get("id"), "") for item in pending_derived if _clean_id(item.get("id"), "")]

    constraints = [migrated_record(item, kind="intent") for item in _as_list(contract.get("constraints"))]
    prohibitions = [migrated_record(item, kind="intent") for item in _as_list(contract.get("prohibitions"))]
    preferences = [migrated_record(item, kind="intent") for item in _as_list(contract.get("preferences"))]
    assumptions = [migrated_record(item, kind="assumption") for item in _as_list(contract.get("assumptions"))]

    verification: List[Dict[str, Any]] = []
    for item in _as_list(contract.get("verification_obligations")):
        source = dict(item) if isinstance(item, Mapping) else {"statement": _text(item)}
        verification.append({
            **source,
            "status": "required",
            "provenance": migration_provenance,
            "evidence": evidence_for(source),
            "confidence": confidence_for(source),
            "verification_status": "unverified",
        })
    for value in _as_list(contract.get("verification_targets")):
        if not _text(value):
            continue
        verification.append({
            "statement": value,
            "method": "legacy_evidence_review",
            "status": "required",
            "provenance": migration_provenance,
            "evidence": [],
            "confidence": 0.0,
            "verification_status": "unverified",
        })
    for requirement_id in explicit_ids:
        verification.append({
            "id": f"verify_migrated_{requirement_id}",
            "statement": f"Review migrated requirement {requirement_id} against its original source and current acceptance evidence.",
            "method": "legacy_evidence_review",
            "requirement_ids": [requirement_id],
            "status": "required",
            "provenance": migration_provenance,
            "evidence": [],
            "confidence": 0.0,
            "verification_status": "unverified",
        })
    for obligation_id in derived_ids:
        verification.append({
            "id": f"verify_migrated_{obligation_id}",
            "statement": f"Review migrated derived obligation {obligation_id} and verify its derivation and acceptance evidence.",
            "method": "legacy_evidence_review",
            "obligation_ids": [obligation_id],
            "status": "required",
            "provenance": migration_provenance,
            "evidence": [],
            "confidence": 0.0,
            "verification_status": "unverified",
        })

    migration_traces = [
        {
            "source_type": "legacy_model_contract",
            "source_id": legacy_contract_id,
            "target_type": "explicit_requirement" if target_id in explicit_ids else "derived_obligation",
            "target_id": target_id,
            "relation": "migrated_from",
        }
        for target_id in [*explicit_ids, *derived_ids]
    ]

    migrated = create_design_intent_revision(
        project_id=project_id,
        source_message_ids=source_message_ids or [],
        explicit_requirements=explicit,
        derived_obligations=pending_derived,
        constraints=constraints,
        prohibitions=prohibitions,
        preferences=preferences,
        assumptions=assumptions,
        unresolved_decisions=[
            {"question": value, "reason": "Migrated from legacy open_questions.", "blocking": False}
            for value in _as_list(contract.get("open_questions")) if _text(value)
        ] + [{
            "id": "confirm_legacy_contract_authority",
            "question": "Have the migrated legacy requirements, assumptions, decisions, and evidence been reviewed against their original sources?",
            "reason": "Legacy model contracts do not carry sufficient canonical provenance to become newly verified authority automatically.",
            "options": ["confirm_after_source_review", "revise_migrated_intent"],
            "blocking": True,
            "source_requirement_ids": explicit_ids,
        }],
        architecture_decision_slots=contract.get("architecture_decision_slots") or [],
        selected_decisions=[
            {
                **dict(item),
                "origin": "legacy_model_contract_migration",
                "confidence": confidence_for(item),
                "evidence": evidence_for(item),
            }
            for item in _as_list(contract.get("selected_decisions")) if isinstance(item, Mapping)
        ],
        verification_obligations=verification,
        required_domain_roles=contract.get("required_domain_roles") or [],
        source_traceability=[
            *[item for item in _as_list(contract.get("source_traceability")) if isinstance(item, Mapping)],
            *migration_traces,
        ],
    )
    if commit:
        raise DesignIntentError(
            "Migrated legacy model contracts remain unverified and require explicit source review before a new DesignIntentRevision can be committed."
        )
    return migrated


__all__ = [
    "DESIGN_INTENT_SCHEMA_VERSION",
    "DESIGN_INTENT_REVISION_SCHEMA",
    "DesignIntentError",
    "DesignIntentReferenceError",
    "DesignIntentRevisionRegistry",
    "create_design_intent_revision",
    "normalize_design_intent_revision",
    "commit_design_intent_revision",
    "validate_design_intent_coverage",
    "resolve_design_intent_reference",
    "design_intent_to_model_contract",
    "model_contract_to_design_intent_revision",
    "get_design_intent_revision",
]
