"""Transactional architecture auditor for Maverick.

The auditor orchestrates the existing typed electronic engine. It does not own a
second validator. Normal mutations are bounded operations; when every bounded
repair path fails, the auditor may also offer an approval-gated recovery snapshot
that is generated from locked requirements and accepted only after the same full
transactional validation used for ordinary repairs.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
import queue
import re
import threading
import time
import uuid
from typing import Any, Callable, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple

from flask import Blueprint, Response, jsonify, request, stream_with_context

from domain.evidence import EVIDENCE_STATE_RANK, infer_authority_state
from architecture.electronic_engine import run_electronic_engine
from architecture.first_pass_defaults import apply_first_pass_engineering_defaults
from architecture.electronic_model import normalize_electronic_architecture
from architecture.release_contract import apply_candidate_release_contract, mark_architecture_committed
from architecture.prompt_contracts import (
    AUDITOR_ARCHITECTURE_REDESIGN_CONTRACT,
    AUDITOR_OPERATION_PROPOSAL_CONTRACT,
)
from architecture.system_map import normalize_or_derive_system_map, validate_system_map
from llm import call_llm_json, parse_json_from_llm
from error_handling import frontend_safe_error, log_backend_exception
from security import demo_scoped_key
from document_upload import attachment_context, attachment_evidence_records
from domain.system_model import commit_system_model


auditor_bp = Blueprint("auditor", __name__)

ISSUE_CATEGORIES = {
    "automatically_repairable",
    "repairable_after_lookup",
    "requires_user_decision",
    "requires_physical_test",
    "not_applicable_or_false_positive",
}

OPERATION_TYPES = {
    "add_component",
    "replace_component",
    "update_component_property",
    "connect_pins",
    "connect_pins_batch",
    "disconnect_net",
    "add_support_network",
    "set_component_value",
    "attach_evidence",
    "mark_requires_build_test",
    "dismiss_issue",
    "architecture_patch",
    "replace_architecture_snapshot",
}

PATCH_SUBOPERATION_TYPES = {
    "add_component",
    "replace_component",
    "update_component_property",
    "connect_pins",
    "connect_pins_batch",
    "disconnect_net",
    "add_support_network",
    "set_component_value",
}

MAX_ARCHITECTURE_PATCH_OPERATIONS = 16

REQUIRED_OPERATION_FIELDS = {
    "operation_id",
    "operation",
    "reason",
    "rule_ids",
    "evidence_ids",
    "expected_design_revision",
    "confidence",
    "approval_required",
    "expected_result",
}

SAFE_COMPONENT_PROPERTY_ROOTS = {
    "label",
    "name",
    "type",
    "category",
    "normalized_category",
    "voltage",
    "voltage_domain",
    "logic_level",
    "verification_status",
    "description",
    "role",
    "constraints",
    "assumptions",
    "uncertainty",
    "typed_interfaces",
    "quantity",
    "part_id",
    "value",
    "exact_value",
    "capabilities",
    "electrical_capabilities",
    "electrical_role",
    "normalized_category",
    "interfaces",
    "pins",
    "protocol",
    "protocols",
    "uart_mode",
    "link_mode",
    "duplex",
    "communication_mode",
}

# Material edits are intentionally much narrower than component edits.  They
# exist so the auditor can resolve BOM-normalization blockers without inventing
# a replacement part or rewriting unrelated procurement data.
SAFE_MATERIAL_PROPERTY_ROOTS = {
    "exact_part",
    "selected_status",
    "alternatives",
    "selection_options",
    "uncertainty",
    "verification_status",
    "selection_basis",
    "notes",
    "provisional_selection",
    "generic_topology_valid",
    "safe_generic_graph",
}

AUTO_RULES = {
    "I2C.MISSING_SDA",
    "I2C.MISSING_SCL",
    "SPI.MISSING_SCK",
    "SPI.MISSING_MOSI",
    "SPI.MISSING_MISO",
    "SPI.MISSING_CS",
    "CAN.MISSING_CANH",
    "CAN.MISSING_CANL",
    "USB.MISSING_DPLUS",
    "USB.MISSING_DMINUS",
    "GRAPH.DUPLICATE_CONNECTION",
    "GRAPH.DUPLICATE_EDGE",
    "RF.CONDUCTIVE_WIRELESS_LINK",
    "SUPPORT.NON_LIVE_IN_OPERATING_GRAPH",
}

LOOKUP_TOKENS = {
    "datasheet",
    "pinout",
    "rating",
    "range",
    "maximum current",
    "logic level",
    "connector",
    "decoupling",
    "absolute maximum",
    "voltage domain",
    "compatibility evidence",
}

DECISION_TOKENS = {
    "choose",
    "choice",
    "select",
    "chemistry",
    "runtime",
    "cost",
    "performance tradeoff",
    "connector family",
    "optional subsystem",
    "desired",
    "preference",
}

PHYSICAL_TOKENS = {
    "measure",
    "measurement",
    "thermal",
    "temperature rise",
    "actual current",
    "stall current",
    "rf range",
    "runtime test",
    "mechanical load",
    "bench test",
    "build-time",
    "physical test",
}

ROLE_BY_RULE = {
    "I2C.MISSING_SDA": "SDA",
    "I2C.MISSING_SCL": "SCL",
    "SPI.MISSING_SCK": "SCK",
    "SPI.MISSING_MOSI": "MOSI",
    "SPI.MISSING_MISO": "MISO",
    "SPI.MISSING_CS": "CS",
    "CAN.MISSING_CANH": "CANH",
    "CAN.MISSING_CANL": "CANL",
    "USB.MISSING_DPLUS": "D+",
    "USB.MISSING_DMINUS": "D-",
    "USB.MISSING_VBUS": "VBUS",
}

_RUNS: MutableMapping[str, Dict[str, Any]] = {}
_RUNS_LOCK = threading.Lock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _token(value: Any) -> str:
    return str(value or "").strip()


def _slug(value: Any, fallback: str = "item") -> str:
    text = re.sub(r"[^a-z0-9]+", "_", _token(value).lower()).strip("_")
    return text or fallback


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _revision(value: Any, default: int = 1) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _stable_json_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _operation_id(prefix: str, *parts: Any) -> str:
    basis = ":".join(_token(part) for part in parts if _token(part))
    digest = hashlib.sha1(basis.encode("utf-8")).hexdigest()[:10]
    return f"{_slug(prefix, 'operation')}_{digest}"


def _issue_id(issue: Mapping[str, Any]) -> str:
    rule = _token(issue.get("rule_id") or issue.get("code") or issue.get("id") or "AUDITOR.ISSUE")
    subject = _token(issue.get("subject_id") or issue.get("subjectId") or "architecture")
    return f"{rule}:{subject}"


def _public_severity(value: Any) -> str:
    token = _token(value).lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "structural_blocker": "structural_blockers",
        "structural_blockers": "structural_blockers",
        "blocker": "structural_blockers",
        "blocking": "structural_blockers",
        "verification": "verification_items",
        "verification_item": "verification_items",
        "verification_items": "verification_items",
        "build_time_test": "build_time_tests",
        "build_time_tests": "build_time_tests",
        "advisory": "advisories",
        "advisories": "advisories",
        "information": "informational",
        "informational": "informational",
    }
    return aliases.get(token, token or "verification_items")


def _component_map(architecture: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {
        _token(component.get("id")): component
        for component in _list(architecture.get("components"))
        if isinstance(component, dict) and _token(component.get("id"))
    }


def _material_map(architecture: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {
        _token(material.get("id")): material
        for material in _list(architecture.get("materials"))
        if isinstance(material, dict) and _token(material.get("id"))
    }


def _bom_choice_material_id(issue: Mapping[str, Any], architecture: Mapping[str, Any]) -> str:
    """Resolve legacy service-level BOM issue text to a stable material ID."""
    materials = _material_map(architecture)
    subject_id = _token(issue.get("subject_id") or issue.get("subjectId"))
    if subject_id in materials:
        return subject_id

    message = _token(issue.get("message") or issue.get("problem") or issue.get("reason"))
    patterns = (
        r"(?:unresolved\s+bom\s+choice|bom\s+selection\s+verification)\s*:\s*([A-Za-z0-9_.-]+)",
        r"resolve\s+the\s+required\s+bom\s+choice\s+for\s+([^;,.]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, message, flags=re.IGNORECASE)
        if not match:
            continue
        candidate = _token(match.group(1))
        if candidate in materials:
            return candidate
        lowered = candidate.lower()
        for material_id, material in materials.items():
            if lowered in {
                material_id.lower(),
                _token(material.get("name")).lower(),
            }:
                return material_id
    return ""


def _bom_choice_state(material: Mapping[str, Any]) -> Dict[str, Any]:
    exact_part = _token(material.get("exact_part") or material.get("name"))
    status = _token(material.get("selected_status")).lower().replace("-", "_").replace(" ", "_")
    alternatives = [_token(value) for value in _list(material.get("alternatives")) if _token(value)]
    intentionally_unselected = bool(re.search(
        r"\b(?:tbd|to be determined|unselected|selection pending|pending selection|select after|specified after|procure after)\b",
        exact_part,
        flags=re.IGNORECASE,
    ))
    choice_text = bool(re.search(
        r"\b(?:choose|choice|either|alternative|option)\b|\s+or\s+",
        exact_part,
        flags=re.IGNORECASE,
    ))
    concrete = bool(exact_part) and not intentionally_unselected and not choice_text
    selected = status in {"selected", "required", "chosen"}
    unresolved = intentionally_unselected or choice_text or not exact_part or (
        bool(alternatives) and not selected
    ) or status in {"uncertain", "unresolved", "alternative", "needs_selection"}
    return {
        "exact_part": exact_part,
        "status": status,
        "alternatives": alternatives,
        "concrete": concrete,
        "selected": selected,
        "unresolved": unresolved,
    }


def _connection_map(architecture: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {
        _token(connection.get("id")): connection
        for connection in _list(architecture.get("connections"))
        if isinstance(connection, dict) and _token(connection.get("id"))
    }


def _interface_records(architecture: Mapping[str, Any]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    interfaces: Dict[str, Dict[str, Any]] = {}
    owners: Dict[str, str] = {}
    for component in _list(architecture.get("components")):
        if not isinstance(component, Mapping):
            continue
        component_id = _token(component.get("id"))
        for interface in _list(component.get("typed_interfaces")):
            if not isinstance(interface, dict):
                continue
            interface_id = _token(interface.get("id"))
            if not interface_id:
                continue
            interfaces[interface_id] = interface
            owners[interface_id] = component_id
    return interfaces, owners


def _connected_interface_ids(architecture: Mapping[str, Any]) -> set[str]:
    values: set[str] = set()
    for connection in _list(architecture.get("connections")):
        if not isinstance(connection, Mapping):
            continue
        for key in ("source_interface_id", "target_interface_id", "from_interface_id", "to_interface_id"):
            value = _token(connection.get(key))
            if value:
                values.add(value)
    return values


def _interface_roles(interface: Mapping[str, Any]) -> set[str]:
    roles = {_token(role).upper() for role in _list(interface.get("signal_roles")) if _token(role)}
    name = _token(interface.get("name")).upper()
    for role in ("SDA", "SCL", "SCK", "MOSI", "MISO", "CS", "TX", "RX", "CANH", "CANL", "D+", "D-", "PWM", "ANALOG", "AUDIO"):
        if role in name:
            roles.add(role)
    if _token(interface.get("interface_kind")).lower() == "ground":
        roles.add("GROUND")
    if _token(interface.get("interface_kind")).lower() == "power_input":
        roles.add("POSITIVE_INPUT")
    if _token(interface.get("interface_kind")).lower() == "power_source":
        roles.add("POSITIVE_OUTPUT")
    return roles


def _interface_direction_compatible(source: Mapping[str, Any], target: Mapping[str, Any], role: str) -> bool:
    source_direction = _token(source.get("direction")).lower()
    target_direction = _token(target.get("direction")).lower()
    if role in {"SDA", "SCL", "SCK", "MOSI", "MISO", "CS", "CANH", "CANL", "D+", "D-"}:
        return source_direction != "input" or target_direction != "output"
    if role == "TX":
        return source_direction in {"output", "bidirectional", ""} and target_direction in {"input", "bidirectional", ""}
    return True


def _existing_connection_between(
    architecture: Mapping[str, Any],
    source_interface_id: str,
    target_interface_id: str,
) -> bool:
    endpoints = {source_interface_id, target_interface_id}
    for connection in _list(architecture.get("connections")):
        if not isinstance(connection, Mapping):
            continue
        current = {
            _token(connection.get("source_interface_id") or connection.get("from_interface_id")),
            _token(connection.get("target_interface_id") or connection.get("to_interface_id")),
        }
        if current == endpoints:
            return True
    return False


def _evidence_source_type(value: Any) -> str:
    token = _token(value).lower()
    if "manufacturer" in token or "datasheet" in token:
        return "manufacturer_datasheet"
    if "user" in token or "upload" in token:
        return "user_supplied_document"
    if "digikey" in token or "mouser" in token or "distributor" in token:
        return "distributor_procurement"
    if "measurement" in token or "physical" in token:
        return "physical_measurement"
    if "model" in token or "inference" in token:
        return "model_inference"
    return "existing_design_evidence"


def collect_evidence_records(
    architecture: Mapping[str, Any],
    existing_evidence: Iterable[Any] | None = None,
) -> List[Dict[str, Any]]:
    """Collect stable evidence metadata without treating model inference as proof."""
    records: List[Dict[str, Any]] = []
    seen: set[str] = set()

    def add(record: Mapping[str, Any], *, owner_type: str = "architecture", owner_id: str = "architecture") -> None:
        item = deepcopy(dict(record))
        effective_owner_type = _token(item.get("owner_type")) or owner_type
        effective_owner_id = _token(item.get("owner_id")) or owner_id
        url = _token(item.get("url") or item.get("datasheet_url"))
        title = _token(item.get("title") or item.get("document") or item.get("name") or item.get("statement") or "Evidence")
        source_type = _token(item.get("source_type") or item.get("type")) or _evidence_source_type(
            item.get("source") or item.get("provider") or title
        )
        identity = _token(item.get("evidence_id") or item.get("id"))
        if not identity:
            identity_source = f"{effective_owner_type}:{effective_owner_id}:{title}:{url}:{item.get('page')}"
            identity = f"evidence_{hashlib.sha1(identity_source.encode()).hexdigest()[:12]}"
        if identity in seen:
            return
        seen.add(identity)
        item.update({
            "evidence_id": identity,
            "source_type": source_type,
            "owner_type": effective_owner_type,
            "owner_id": effective_owner_id,
            "title": title,
            "url": url,
            "page": item.get("page"),
            "section": _token(item.get("section")),
            "supports": _list(item.get("supports")),
            "verified": source_type not in {"model_inference"},
            "authority_state": infer_authority_state({
                **item,
                "source": {
                    "source_type": source_type,
                    "title": title,
                    "url": url,
                    "page": item.get("page"),
                    "section": item.get("section"),
                    "document_hash": item.get("document_hash"),
                    "attachment_id": item.get("attachment_id"),
                },
            }),
        })
        records.append(item)

    for item in existing_evidence or []:
        if isinstance(item, Mapping):
            add(item)

    for collection_name, owner_type in (("materials", "material"), ("components", "component")):
        for owner in _list(architecture.get(collection_name)):
            if not isinstance(owner, Mapping):
                continue
            owner_id = _token(owner.get("id")) or owner_type
            evidence = owner.get("evidence") if isinstance(owner.get("evidence"), Mapping) else {}
            for record in _list(owner.get("attached_evidence")):
                if isinstance(record, Mapping):
                    add(record, owner_type=owner_type, owner_id=owner_id)
            for record in _list(evidence.get("source_references")):
                if isinstance(record, Mapping):
                    add(record, owner_type=owner_type, owner_id=owner_id)
            for key in ("pinout", "supply_ranges", "logic_levels", "interfaces", "required_support", "absolute_maximums"):
                for index, record in enumerate(_list(evidence.get(key))):
                    if isinstance(record, Mapping):
                        add({
                            **record,
                            "supports": [key],
                            "authority_state": "deterministically_checked" if _token(evidence.get("extraction_method")).startswith("deterministic") else "document_supported",
                            "verification": {
                                "method": "table_parse",
                                "status": "passed",
                                "normalized_value": record,
                            } if _token(evidence.get("extraction_method")).startswith("deterministic") else {"method": "not_checked", "status": "not_checked"},
                        }, owner_type=owner_type, owner_id=owner_id)
                    elif _token(record):
                        add({"title": f"{key.replace('_', ' ').title()} {index + 1}", "statement": _token(record), "supports": [key]}, owner_type=owner_type, owner_id=owner_id)
            documentation = owner.get("documentation") if isinstance(owner.get("documentation"), Mapping) else {}
            for record in _list(documentation.get("documents")):
                if isinstance(record, Mapping):
                    add({**record, "source_type": "manufacturer_datasheet"}, owner_type=owner_type, owner_id=owner_id)
            if _token(documentation.get("datasheet_url")):
                add({
                    "title": "Manufacturer datasheet",
                    "url": documentation.get("datasheet_url"),
                    "source_type": "manufacturer_datasheet",
                }, owner_type=owner_type, owner_id=owner_id)
            for link in _list((owner.get("procurement") or {}).get("distributor_links") if isinstance(owner.get("procurement"), Mapping) else []):
                if isinstance(link, Mapping):
                    add({**link, "source_type": "distributor_procurement"}, owner_type=owner_type, owner_id=owner_id)
    return records


def _bind_uploaded_evidence_to_issue(
    records: Iterable[Mapping[str, Any]],
    issue: Mapping[str, Any] | None,
) -> List[Dict[str, Any]]:
    """Bind documents uploaded from an issue-focused auditor composer.

    The shared upload service intentionally stores PDFs independently of a
    component.  When a user attaches a datasheet while resolving a selected
    blocker, however, that document must be visible to the focused planner as
    evidence for the selected component.  Previously uploaded records kept the
    generic ``architecture`` owner, so the evidence slicer discarded them and
    the planner incorrectly claimed that the just-uploaded datasheet was
    absent.

    Binding does not assert that the document proves every requested field. It
    only makes the document available in the selected issue's evidence slice;
    the planner and dry-run validator still decide what the text supports.
    """
    subject_id = _token((issue or {}).get("subject_id") or (issue or {}).get("subjectId"))
    issue_id = _token((issue or {}).get("issue_id") or (issue or {}).get("id"))
    required_fields = [
        _token(value)
        for value in _list((issue or {}).get("required_fields"))
        if _token(value)
    ]
    bound: List[Dict[str, Any]] = []
    for record in records or []:
        if not isinstance(record, Mapping):
            continue
        item = deepcopy(dict(record))
        if subject_id:
            item["owner_type"] = "component"
            item["owner_id"] = subject_id
            item["linked_subject_ids"] = list(dict.fromkeys([
                subject_id,
                *(_token(value) for value in _list(item.get("linked_subject_ids")) if _token(value)),
            ]))
        if issue_id:
            item["linked_issue_id"] = issue_id
        if required_fields:
            item["supports"] = list(dict.fromkeys([
                *(_token(value) for value in _list(item.get("supports")) if _token(value)),
                *required_fields,
            ]))
        bound.append(item)
    return bound


def _issue_evidence_ids(issue: Mapping[str, Any], evidence_records: Sequence[Mapping[str, Any]], architecture: Mapping[str, Any]) -> List[str]:
    affected = {
        _token(issue.get("subject_id")),
        *(_token(value) for value in _list(issue.get("affected_ids"))),
    }
    affected.discard("")
    component_by_id = _component_map(architecture)
    part_ids = {
        _token(component_by_id[value].get("part_id"))
        for value in affected
        if value in component_by_id and _token(component_by_id[value].get("part_id"))
    }
    matches: List[str] = []
    for record in evidence_records:
        owner_id = _token(record.get("owner_id"))
        if owner_id in affected or owner_id in part_ids:
            if record.get("verified") is not False and _token(record.get("authority_state")) not in {"proposed", "requires_confirmation", "conflicting_evidence"}:
                matches.append(_token(record.get("evidence_id")))
    return list(dict.fromkeys(value for value in matches if value))


def _classification_reason(issue: Mapping[str, Any], category: str, has_operation: bool, evidence_ids: Sequence[str]) -> str:
    if category == "automatically_repairable":
        return "The affected entities and exact operation targets are already present and the repair can be validated transactionally." if has_operation else "The validator marks this as deterministic, but no unique operation target was found yet."
    if category == "repairable_after_lookup":
        return "Relevant non-inference evidence is attached and can authorize a bounded update." if evidence_ids else "A rating, pin, range, or support requirement must be proven by component documentation before mutation."
    if category == "requires_user_decision":
        return "Multiple valid design choices remain and no existing user constraint selects one."
    if category == "requires_physical_test":
        return "The result depends on a real measurement or build observation rather than graph structure."
    return "The issue may be dismissed only for this revision with stored rule-specific evidence and an explanation."


def classify_issue(issue: Mapping[str, Any], *, has_operation: bool = False, evidence_ids: Sequence[str] = ()) -> str:
    repairability = _token(issue.get("repairability")).lower()
    rule_id = _token(issue.get("rule_id") or issue.get("code") or issue.get("id")).upper()
    severity = _public_severity(issue.get("severity"))
    text = " ".join(
        _token(issue.get(key)).lower()
        for key in ("message", "category", "suggested_resolution")
    )
    required = " ".join(_token(value).lower() for value in _list(issue.get("required_fields")))
    combined = f"{text} {required}"

    if severity == "build_time_tests" or repairability == "needs_build_test" or any(token in combined for token in PHYSICAL_TOKENS):
        return "requires_physical_test"
    if any(token in combined for token in DECISION_TOKENS):
        return "requires_user_decision"
    if has_operation and (repairability in {"deterministic", "constrained_llm"} or rule_id in AUTO_RULES):
        return "automatically_repairable"
    if repairability == "deterministic" or rule_id in AUTO_RULES:
        return "automatically_repairable"
    if repairability == "needs_lookup" or any(token in combined for token in LOOKUP_TOKENS):
        return "repairable_after_lookup"
    if repairability == "not_repairable" and severity == "structural_blockers":
        return "requires_user_decision"
    if severity == "verification_items":
        return "repairable_after_lookup" if _list(issue.get("required_fields")) else "requires_user_decision"
    if severity == "structural_blockers":
        return "repairable_after_lookup"
    return "requires_user_decision"


def _base_operation(
    *,
    operation: str,
    issue: Mapping[str, Any],
    revision: int,
    reason: str,
    expected_result: Mapping[str, Any],
    evidence_ids: Sequence[str] = (),
    confidence: float = 0.98,
    approval_required: bool = False,
    identity_parts: Sequence[Any] = (),
) -> Dict[str, Any]:
    rule_id = _token(issue.get("rule_id") or issue.get("code") or issue.get("id") or "AUDITOR.ISSUE")
    return {
        "operation_id": _operation_id(operation, rule_id, _issue_id(issue), *identity_parts),
        "operation": operation,
        "reason": reason,
        "rule_ids": [rule_id],
        "evidence_ids": list(dict.fromkeys(_token(value) for value in evidence_ids if _token(value))),
        "expected_design_revision": revision,
        "confidence": min(max(float(confidence), 0.0), 1.0),
        "approval_required": bool(approval_required),
        "expected_result": deepcopy(dict(expected_result)),
        "issue_id": _issue_id(issue),
    }


def _signal_role_for_issue(issue: Mapping[str, Any]) -> str:
    rule_id = _token(issue.get("rule_id") or issue.get("code") or issue.get("id")).upper()
    if rule_id in ROLE_BY_RULE:
        return ROLE_BY_RULE[rule_id]
    joined = " ".join([rule_id, *(_token(value).upper() for value in _list(issue.get("required_fields")))])
    for role in ("SDA", "SCL", "SCK", "MOSI", "MISO", "CS", "CANH", "CANL", "D+", "D-", "VBUS", "PWM", "ANALOG", "AUDIO"):
        if role.replace("+", "PLUS").replace("-", "MINUS") in joined.replace("+", "PLUS").replace("-", "MINUS"):
            return role
    return ""


def _propose_signal_connection(
    issue: Mapping[str, Any], architecture: Mapping[str, Any], revision: int
) -> Dict[str, Any] | None:
    role = _signal_role_for_issue(issue)
    if not role:
        return None
    interfaces, owners = _interface_records(architecture)
    affected = [_token(value) for value in _list(issue.get("affected_ids")) if _token(value)]
    subject_id = _token(issue.get("subject_id"))
    if subject_id and subject_id not in affected:
        affected.insert(0, subject_id)
    candidate_ids = [
        interface_id
        for interface_id, interface in interfaces.items()
        if role in _interface_roles(interface) and (not affected or owners.get(interface_id) in affected)
    ]
    if len(candidate_ids) < 2:
        candidate_ids = [
            interface_id
            for interface_id, interface in interfaces.items()
            if role in _interface_roles(interface)
        ]
    protocol_hint = ""
    for interface_id in candidate_ids:
        protocol_hint = _token(interfaces.get(interface_id, {}).get("protocol")).lower()
        if protocol_hint:
            break
    protocol_peers = set()
    if subject_id and protocol_hint:
        for connection in _list(architecture.get("connections")):
            if not isinstance(connection, Mapping) or _token(connection.get("protocol")).lower() != protocol_hint:
                continue
            source = _token(connection.get("from") or connection.get("source_component_id"))
            target = _token(connection.get("to") or connection.get("target_component_id"))
            if source == subject_id and target:
                protocol_peers.add(target)
            elif target == subject_id and source:
                protocol_peers.add(source)

    candidates: List[Tuple[str, str]] = []
    for index, source_id in enumerate(candidate_ids):
        for target_id in candidate_ids[index + 1:]:
            if owners.get(source_id) == owners.get(target_id):
                continue
            if _existing_connection_between(architecture, source_id, target_id):
                continue
            if not _interface_direction_compatible(interfaces[source_id], interfaces[target_id], role):
                if not _interface_direction_compatible(interfaces[target_id], interfaces[source_id], role):
                    continue
                source_id, target_id = target_id, source_id
            # Prefer the issue subject as one endpoint and affected host IDs as the other.
            owner_pair = {owners.get(source_id), owners.get(target_id)}
            if subject_id and subject_id not in owner_pair:
                continue
            other_owners = owner_pair - {subject_id}
            if protocol_peers and not other_owners.issubset(protocol_peers):
                continue
            # Some validator issues list only the subject even though the
            # already-connected sibling conductors identify a unique peer (USB
            # D+/D-, CANH/CANL). In that case, same-protocol topology is better
            # evidence than an incomplete affected_ids list. Preserve the
            # stricter affected-set constraint when it actually names peers.
            if len(set(affected)) > 1 and not owner_pair.issubset(set(affected)):
                continue
            candidates.append((source_id, target_id))
    if len(candidates) != 1:
        return None
    source_interface_id, target_interface_id = candidates[0]
    source_component_id = owners[source_interface_id]
    target_component_id = owners[target_interface_id]
    protocol = _token(interfaces[source_interface_id].get("protocol") or interfaces[target_interface_id].get("protocol")).lower()
    net_id = _token(interfaces[source_interface_id].get("net_id") or interfaces[target_interface_id].get("net_id")) or f"{_slug(protocol or 'signal')}_{_slug(role)}"
    operation = _base_operation(
        operation="connect_pins",
        issue=issue,
        revision=revision,
        reason=f"Connect the unique compatible {role} endpoints already exposed by the affected components.",
        expected_result={"rule_removed": _token(issue.get("rule_id") or issue.get("id")), "connection_role": role},
        identity_parts=(source_interface_id, target_interface_id, net_id),
    )
    operation.update({
        "from_component_id": source_component_id,
        "from_pin_id": source_interface_id,
        "to_component_id": target_component_id,
        "to_pin_id": target_interface_id,
        "net_id": net_id,
        "protocol": protocol,
        "signal_role": role,
    })
    return operation


def _propose_uart_crossed_links(
    issue: Mapping[str, Any], architecture: Mapping[str, Any], revision: int
) -> Dict[str, Any] | None:
    rule_id = _token(issue.get("rule_id") or issue.get("code") or issue.get("id")).upper()
    if rule_id != "UART.MISSING_TX_RX":
        return None

    interfaces, owners = _interface_records(architecture)
    components = _component_map(architecture)
    subject_id = _token(issue.get("subject_id"))
    if not subject_id or subject_id not in components:
        return None

    affected = {
        subject_id,
        *(_token(value) for value in _list(issue.get("affected_ids")) if _token(value)),
    }
    existing_uart = [
        connection for connection in _list(architecture.get("connections"))
        if isinstance(connection, Mapping)
        and _token(connection.get("protocol")).lower() == "uart"
        and subject_id in {
            _token(connection.get("from") or connection.get("source_component_id")),
            _token(connection.get("to") or connection.get("target_component_id")),
        }
    ]
    peer_ids = {
        _token(connection.get("to") or connection.get("target_component_id"))
        if _token(connection.get("from") or connection.get("source_component_id")) == subject_id
        else _token(connection.get("from") or connection.get("source_component_id"))
        for connection in existing_uart
    }
    peer_ids.discard("")
    if not peer_ids:
        peer_ids = {
            component_id for component_id, component in components.items()
            if component_id != subject_id
            and (not affected or component_id in affected)
            and (
                "protocol_host" in set(component.get("capabilities") or [])
                or any(
                    isinstance(interface, Mapping)
                    and _token(interface.get("protocol")).lower() == "uart"
                    for interface in _list(component.get("typed_interfaces"))
                )
            )
        }
    if len(peer_ids) != 1:
        return None
    peer_id = next(iter(peer_ids))

    def role_interfaces(component_id: str, role: str) -> List[str]:
        return [
            interface_id
            for interface_id, interface in interfaces.items()
            if owners.get(interface_id) == component_id
            and _token(interface.get("protocol")).lower() == "uart"
            and role in _interface_roles(interface)
        ]

    subject_tx = role_interfaces(subject_id, "TX")
    subject_rx = role_interfaces(subject_id, "RX")
    peer_tx = role_interfaces(peer_id, "TX")
    peer_rx = role_interfaces(peer_id, "RX")
    if not all(len(items) == 1 for items in (subject_tx, subject_rx, peer_tx, peer_rx)):
        return None

    connected_roles = set()
    for connection in existing_uart:
        source_side = _token(connection.get("from") or connection.get("source_component_id")) == subject_id
        pin_id = _token(connection.get("from_interface_id") or connection.get("source_interface_id")) if source_side else _token(connection.get("to_interface_id") or connection.get("target_interface_id"))
        interface = interfaces.get(pin_id, {})
        connected_roles.update(_interface_roles(interface))

    requested_connections: List[Dict[str, Any]] = []
    if "RX" not in connected_roles and not _existing_connection_between(architecture, peer_tx[0], subject_rx[0]):
        requested_connections.append({
            "from_component_id": peer_id,
            "from_pin_id": peer_tx[0],
            "to_component_id": subject_id,
            "to_pin_id": subject_rx[0],
            "net_id": f"uart_{_slug(peer_id)}_tx_to_{_slug(subject_id)}_rx",
            "protocol": "uart",
            "signal_role": "TX",
            "label": f"{components[peer_id].get('label') or peer_id} TX to {components[subject_id].get('label') or subject_id} RX",
        })
    if "TX" not in connected_roles and not _existing_connection_between(architecture, subject_tx[0], peer_rx[0]):
        requested_connections.append({
            "from_component_id": subject_id,
            "from_pin_id": subject_tx[0],
            "to_component_id": peer_id,
            "to_pin_id": peer_rx[0],
            "net_id": f"uart_{_slug(subject_id)}_tx_to_{_slug(peer_id)}_rx",
            "protocol": "uart",
            "signal_role": "TX",
            "label": f"{components[subject_id].get('label') or subject_id} TX to {components[peer_id].get('label') or peer_id} RX",
        })
    if not requested_connections:
        return None

    operation = _base_operation(
        operation="connect_pins_batch",
        issue=issue,
        revision=revision,
        reason="Complete the UART link by adding the missing crossed TX-to-RX conductor(s) using the existing typed interfaces.",
        expected_result={"rule_removed": "UART.MISSING_TX_RX", "connections_added": len(requested_connections)},
        identity_parts=(subject_id, peer_id, *(item["net_id"] for item in requested_connections)),
    )
    operation["connections"] = requested_connections
    return operation


def _propose_power_or_ground_connection(
    issue: Mapping[str, Any], architecture: Mapping[str, Any], revision: int
) -> Dict[str, Any] | None:
    rule_id = _token(issue.get("rule_id") or issue.get("id")).upper()
    message = _token(issue.get("message")).lower()
    wants_ground = any(token in f"{rule_id} {message}" for token in ("GROUND", "RETURN", "GND"))
    wants_positive = any(token in f"{rule_id} {message}" for token in ("POWER", "POSITIVE", "SUPPLY", "VCC", "VDD", "VBAT"))
    if not (wants_ground or wants_positive):
        return None
    subject_id = _token(issue.get("subject_id"))
    components = _component_map(architecture)
    target_component = components.get(subject_id)
    if not target_component:
        return None
    connected = _connected_interface_ids(architecture)
    target_kind = "ground" if wants_ground else "power_input"
    target_interfaces = [
        interface for interface in _list(target_component.get("typed_interfaces"))
        if isinstance(interface, Mapping)
        and _token(interface.get("interface_kind")).lower() == target_kind
        and _token(interface.get("id")) not in connected
    ]
    if len(target_interfaces) != 1:
        return None
    target = target_interfaces[0]
    source_kind = "ground" if wants_ground else "power_source"
    affected = set(_token(value) for value in _list(issue.get("affected_ids")) if _token(value))
    source_candidates: List[Tuple[str, Mapping[str, Any]]] = []
    for component_id, component in components.items():
        if component_id == subject_id:
            continue
        if affected and component_id not in affected:
            continue
        for interface in _list(component.get("typed_interfaces")):
            if isinstance(interface, Mapping) and _token(interface.get("interface_kind")).lower() == source_kind:
                source_candidates.append((component_id, interface))
    if len(source_candidates) != 1:
        return None
    source_component_id, source = source_candidates[0]
    role = "GROUND" if wants_ground else "POSITIVE"
    net_id = _token(source.get("net_id") or target.get("net_id")) or ("common_return" if wants_ground else "power_rail")
    operation = _base_operation(
        operation="connect_pins",
        issue=issue,
        revision=revision,
        reason=f"Connect the only unambiguous {target_kind.replace('_', ' ')} endpoint to the compatible existing source endpoint.",
        expected_result={"rule_removed": _token(issue.get("rule_id") or issue.get("id")), "connection_role": role},
        identity_parts=(source.get("id"), target.get("id"), net_id),
    )
    operation.update({
        "from_component_id": source_component_id,
        "from_pin_id": _token(source.get("id")),
        "to_component_id": subject_id,
        "to_pin_id": _token(target.get("id")),
        "net_id": net_id,
        "protocol": "",
        "signal_role": role,
    })
    return operation


def _propose_duplicate_removal(issue: Mapping[str, Any], architecture: Mapping[str, Any], revision: int) -> Dict[str, Any] | None:
    rule_id = _token(issue.get("rule_id") or issue.get("id")).upper()
    if "DUPLICATE" not in rule_id and "duplicate" not in _token(issue.get("message")).lower():
        return None
    ids = [_token(value) for value in _list(issue.get("connection_ids")) if _token(value)]
    if len(ids) < 2:
        evidence = _list(issue.get("evidence"))
        for entry in evidence:
            if isinstance(entry, Mapping):
                ids.extend(_token(value) for value in _list(entry.get("connection_ids")) if _token(value))
    ids = list(dict.fromkeys(ids))
    if len(ids) < 2:
        return None
    remove_id = sorted(ids)[-1]
    operation = _base_operation(
        operation="disconnect_net",
        issue=issue,
        revision=revision,
        reason="Remove the redundant duplicate connection while preserving the first canonical edge.",
        expected_result={"removed_connection_id": remove_id, "rule_removed": rule_id},
        identity_parts=(remove_id,),
    )
    operation["connection_id"] = remove_id
    return operation


def _propose_mechanical_reclassification(issue: Mapping[str, Any], architecture: Mapping[str, Any], revision: int) -> Dict[str, Any] | None:
    rule_id = _token(issue.get("rule_id") or issue.get("id")).upper()
    if rule_id != "MECHANICAL.ELECTRICAL_MISMATCH":
        return None
    connection_ids = [_token(value) for value in _list(issue.get("connection_ids")) if _token(value)]
    if len(connection_ids) != 1:
        return None
    candidate = _connection_map(architecture).get(connection_ids[0])
    if not candidate:
        return None
    operation = _base_operation(
        operation="disconnect_net",
        issue=issue,
        revision=revision,
        reason="Reclassify the existing shaft/link as a nonconductive mechanical relationship instead of an electrical wire.",
        expected_result={"connection_id": candidate.get("id"), "relationship_classification": "mechanical"},
        identity_parts=(candidate.get("id"), "mechanical"),
    )
    operation.update({
        "connection_id": _token(candidate.get("id")),
        "preserve_relationship": True,
        "relationship_classification": "mechanical",
    })
    return operation


def _propose_wireless_reclassification(issue: Mapping[str, Any], architecture: Mapping[str, Any], revision: int) -> Dict[str, Any] | None:
    rule_id = _token(issue.get("rule_id") or issue.get("id")).upper()
    text = f"{rule_id} {_token(issue.get('message')).upper()}"
    if not ("RF" in text and ("CONDUCTIVE" in text or "WIRELESS" in text)):
        return None
    connection_ids = [_token(value) for value in _list(issue.get("connection_ids")) if _token(value)]
    net_ids = [_token(value) for value in _list(issue.get("net_ids")) if _token(value)]
    connections = _connection_map(architecture)
    candidate = None
    if len(connection_ids) == 1:
        candidate = connections.get(connection_ids[0])
    if candidate is None and len(net_ids) == 1:
        matches = [connection for connection in connections.values() if _token(connection.get("net_id")) == net_ids[0]]
        if len(matches) == 1:
            candidate = matches[0]
    if candidate is None:
        matches = [
            connection for connection in connections.values()
            if re.search(r"\b(?:wireless|air link|over the air)\b", " ".join(_token(connection.get(key)).lower() for key in ("label", "interface", "description", "wire")))
        ]
        if len(matches) == 1:
            candidate = matches[0]
    if not candidate:
        return None
    operation = _base_operation(
        operation="disconnect_net",
        issue=issue,
        revision=revision,
        reason="Preserve the communication relationship but remove it from the conductive electrical netlist.",
        expected_result={"connection_id": candidate.get("id"), "nonconductive_relationship": True},
        identity_parts=(candidate.get("id"), "nonconductive"),
    )
    operation.update({
        "connection_id": _token(candidate.get("id")),
        "preserve_relationship": True,
        "relationship_classification": "rf",
    })
    return operation


def _usb_typed_interface(component_id: str, suffix: str, name: str, kind: str, role: str, direction: str, protocol: str = "usb") -> Dict[str, Any]:
    return {
        "id": f"{component_id}_{suffix}",
        "name": name,
        "interface_kind": kind,
        "protocol": protocol,
        "signal_roles": [role] if role else [],
        "direction": direction,
        "required": True,
        "required_for_operation": True,
        "verification_status": "unverified",
        "source": "auditor_redesign",
    }


def _merge_typed_interfaces(component: Mapping[str, Any], additions: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    current = [deepcopy(dict(item)) for item in _list(component.get("typed_interfaces")) if isinstance(item, Mapping)]
    by_id = {_token(item.get("id")): index for index, item in enumerate(current) if _token(item.get("id"))}
    for addition in additions:
        item = deepcopy(dict(addition))
        interface_id = _token(item.get("id"))
        if interface_id in by_id:
            current[by_id[interface_id]].update(item)
        else:
            by_id[interface_id] = len(current)
            current.append(item)
    return current


def _find_interface_for_role(component: Mapping[str, Any], role: str, protocol: str = "") -> str:
    wanted = role.upper()
    for interface in _list(component.get("typed_interfaces")):
        if not isinstance(interface, Mapping):
            continue
        if protocol and _token(interface.get("protocol")).lower() != protocol.lower():
            continue
        roles = _interface_roles(interface)
        if wanted in roles:
            return _token(interface.get("id"))
    return ""


def _propose_usb_uart_bridge_redesign(
    issue: Mapping[str, Any], architecture: Mapping[str, Any], revision: int
) -> Dict[str, Any] | None:
    """Replace a malformed direct UART-to-USB edge with an explicit bridge.

    This is a local, approval-gated architecture redesign.  Exact adapter identity
    and pin mapping remain unverified, but the USB power/data quartet and UART
    topology are represented without inventing a verified procurement claim.
    """
    rule_id = _token(issue.get("rule_id") or issue.get("code") or issue.get("id")).upper()
    if rule_id not in {"USB.MISSING_DPLUS", "USB.MISSING_DMINUS", "USB.MISSING_VBUS", "USB.MISSING_GND"}:
        return None
    components = _component_map(architecture)
    subject_id = _token(issue.get("subject_id") or issue.get("subjectId"))
    host = components.get(subject_id)
    if not host:
        return None
    incident = [
        connection for connection in _list(architecture.get("connections"))
        if isinstance(connection, Mapping)
        and subject_id in {
            _token(connection.get("from") or connection.get("source_component_id")),
            _token(connection.get("to") or connection.get("target_component_id")),
        }
    ]
    malformed = next((connection for connection in incident if (
        _token(connection.get("protocol")).lower() == "uart"
        or "uart" in " ".join(_token(connection.get(key)).lower() for key in ("label", "interface", "description"))
    )), None)
    peer_id = ""
    if malformed:
        source = _token(malformed.get("from") or malformed.get("source_component_id"))
        target = _token(malformed.get("to") or malformed.get("target_component_id"))
        peer_id = target if source == subject_id else source
    if not peer_id:
        peer_id = next((component_id for component_id, component in components.items() if component_id != subject_id and re.search(
            r"\b(?:lidar|rplidar|ydlidar|scanner)\b",
            " ".join(_token(component.get(key)).lower() for key in ("label", "name", "type", "role", "description")),
        )), "")
    device = components.get(peer_id)
    if not device:
        return None

    adapter_base = f"{_slug(peer_id, 'device')}_usb_uart_adapter"
    adapter_id = adapter_base
    suffix = 2
    while adapter_id in components:
        adapter_id = f"{adapter_base}_{suffix}"
        suffix += 1
    host_ifaces = [
        _usb_typed_interface(subject_id, "usb_vbus", "USB-A VBUS", "power_source", "VBUS", "output"),
        _usb_typed_interface(subject_id, "usb_gnd", "USB-A GND", "ground", "GROUND", "bidirectional"),
        _usb_typed_interface(subject_id, "usb_dplus", "USB-A D+", "data", "D+", "bidirectional"),
        _usb_typed_interface(subject_id, "usb_dminus", "USB-A D-", "data", "D-", "bidirectional"),
    ]
    adapter_ifaces = [
        _usb_typed_interface(adapter_id, "usb_vbus", "USB VBUS", "power_input", "VBUS", "input"),
        _usb_typed_interface(adapter_id, "usb_gnd", "USB GND", "ground", "GROUND", "bidirectional"),
        _usb_typed_interface(adapter_id, "usb_dplus", "USB D+", "data", "D+", "bidirectional"),
        _usb_typed_interface(adapter_id, "usb_dminus", "USB D-", "data", "D-", "bidirectional"),
        _usb_typed_interface(adapter_id, "uart_rx", "UART RX", "data", "RX", "input", "uart"),
        _usb_typed_interface(adapter_id, "device_5v", "Device 5 V", "power_source", "POSITIVE", "output", ""),
        _usb_typed_interface(adapter_id, "device_gnd", "Device GND", "ground", "GROUND", "bidirectional", ""),
    ]
    device_tx = _find_interface_for_role(device, "TX", "uart")
    device_5v = _find_interface_for_role(device, "POSITIVE_INPUT") or _find_interface_for_role(device, "VBUS", "usb")
    device_gnd = _find_interface_for_role(device, "GROUND")
    device_additions: List[Dict[str, Any]] = []
    if not device_tx:
        tx = _usb_typed_interface(peer_id, "uart_tx", "UART TX", "data", "TX", "output", "uart")
        device_additions.append(tx); device_tx = tx["id"]
    if not device_5v:
        power = _usb_typed_interface(peer_id, "power_5v", "5 V input", "power_input", "POSITIVE_INPUT", "input", "")
        device_additions.append(power); device_5v = power["id"]
    if not device_gnd:
        ground = _usb_typed_interface(peer_id, "ground", "Ground", "ground", "GROUND", "bidirectional", "")
        device_additions.append(ground); device_gnd = ground["id"]

    operations: List[Dict[str, Any]] = [
        {"operation": "update_component_property", "component_id": subject_id, "property": "typed_interfaces", "value": _merge_typed_interfaces(host, host_ifaces), "reason": "Expose the USB host quartet as distinct typed endpoints."},
        {"operation": "add_component", "component": {
            "id": adapter_id,
            "label": "USB-to-UART adapter",
            "name": "Generic USB-to-UART adapter",
            "type": "Interface Adapter",
            "category": "interface_adapter",
            "layer": "interface",
            "role": "Converts the Raspberry Pi USB host link to the sensor UART link.",
            "typed_interfaces": adapter_ifaces,
            "pins": [item["name"] for item in adapter_ifaces],
            "protocols": ["usb", "uart"],
            "uart_mode": "simplex_rx",
            "usb_role": "device",
            "verification_status": "unverified",
            "assumptions": ["Represents the adapter supplied with or selected for the sensor; exact adapter identity and pinout require verification."],
            "uncertainty": ["USB-UART bridge identity, logic level, and connector mapping are not yet backed by an authoritative datasheet."],
        }, "reason": "Insert the missing physical protocol-conversion boundary."},
    ]
    if device_additions:
        operations.append({"operation": "update_component_property", "component_id": peer_id, "property": "typed_interfaces", "value": _merge_typed_interfaces(device, device_additions), "reason": "Expose the existing sensor power, return, and UART transmit endpoints needed by the adapter topology."})
    if malformed and _token(malformed.get("id")):
        operations.append({"operation": "disconnect_net", "connection_id": _token(malformed.get("id")), "reason": "Remove the invalid direct UART-to-USB connection."})

    def connect(source_component: str, source_pin: str, target_component: str, target_pin: str, net: str, role: str, protocol: str = "") -> Dict[str, Any]:
        return {
            "operation": "connect_pins",
            "from_component_id": source_component,
            "from_pin_id": source_pin,
            "to_component_id": target_component,
            "to_pin_id": target_pin,
            "net_id": net,
            "label": net,
            "signal_role": role,
            "protocol": protocol,
            "reason": "Approval-gated local USB-to-UART redesign.",
        }

    operations.extend([
        connect(subject_id, f"{subject_id}_usb_vbus", adapter_id, f"{adapter_id}_usb_vbus", "USB_VBUS", "VBUS", "usb"),
        connect(subject_id, f"{subject_id}_usb_gnd", adapter_id, f"{adapter_id}_usb_gnd", "USB_GND", "GROUND", "usb"),
        connect(subject_id, f"{subject_id}_usb_dplus", adapter_id, f"{adapter_id}_usb_dplus", "USB_DPLUS", "D+", "usb"),
        connect(subject_id, f"{subject_id}_usb_dminus", adapter_id, f"{adapter_id}_usb_dminus", "USB_DMINUS", "D-", "usb"),
        connect(peer_id, device_tx, adapter_id, f"{adapter_id}_uart_rx", "SENSOR_UART_TX", "TX", "uart"),
        connect(adapter_id, f"{adapter_id}_device_5v", peer_id, device_5v, "SENSOR_5V", "POSITIVE", ""),
        connect(adapter_id, f"{adapter_id}_device_gnd", peer_id, device_gnd, "SENSOR_GND", "GROUND", ""),
    ])
    operation = _base_operation(
        operation="architecture_patch",
        issue=issue,
        revision=revision,
        reason="Replace the malformed direct UART-to-USB edge with an explicit, unverified USB-to-UART adapter and separate VBUS, GND, D+, and D- conductors.",
        expected_result={"remove_issue": _issue_id(issue), "usb_quartet_complete": True, "adapter_verification_required": True},
        confidence=0.78,
        approval_required=True,
        identity_parts=(subject_id, peer_id, "usb_uart_bridge"),
    )
    operation.update({
        "operations": operations,
        "decision_summary": "Add an unverified USB-to-UART adapter and correct only the local Raspberry Pi-to-sensor topology.",
        "affected_component_ids": [subject_id, peer_id, adapter_id],
        "correlated_rule_ids": ["USB.MISSING_DPLUS", "USB.MISSING_DMINUS", "USB.MISSING_VBUS", "USB.MISSING_GND"],
    })
    return operation



def _propose_first_pass_support_default(
    issue: Mapping[str, Any], architecture: Mapping[str, Any], revision: int
) -> Dict[str, Any] | None:
    """Materialize a required passive using the deterministic first-pass rule.

    This is the repair path for saved projects created before first-pass passive
    materialization was added.  The helper is run on a copy, then only the
    selected material and its newly-created local support network are emitted as
    a bounded transaction.
    """
    rule = _token(issue.get("rule_id") or issue.get("code") or issue.get("id")).upper()
    if rule not in {
        "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING",
        "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED",
        "I2C.MISSING_PULLUPS",
        "I2C.PULLUPS_UNKNOWN",
    }:
        return None

    materials = _material_map(architecture)
    material_id = _token(issue.get("subject_id") or issue.get("subjectId"))
    if material_id not in materials:
        material_id = next((
            _token(value)
            for value in _list(issue.get("affected_ids") or issue.get("subject_ids"))
            if _token(value) in materials
        ), "")
    if not material_id:
        message = _token(issue.get("message")).lower()
        material_id = next((
            candidate_id for candidate_id, material in materials.items()
            if _token(material.get("name")).lower() in message
            or candidate_id.lower() in message
        ), "")
    if not material_id:
        return None

    repaired = apply_first_pass_engineering_defaults(architecture)
    repaired_material = _material_map(repaired).get(material_id)
    if not repaired_material:
        return None

    old_component_ids = set(_component_map(architecture))
    new_components = [
        deepcopy(dict(component))
        for component in _list(repaired.get("components"))
        if isinstance(component, Mapping)
        and _token(component.get("id")) not in old_component_ids
        and material_id in {
            _token(component.get("part_id")),
            _token(component.get("bom_part_id")),
            _token(component.get("source_material_id")),
            _token(component.get("_source_material_id")),
        }
    ]
    new_ids = {_token(component.get("id")) for component in new_components}
    if not new_ids:
        return None
    old_connection_ids = set(_connection_map(architecture))
    new_connections = [
        deepcopy(dict(connection))
        for connection in _list(repaired.get("connections"))
        if isinstance(connection, Mapping)
        and _token(connection.get("id")) not in old_connection_ids
        and {
            _token(connection.get("from") or connection.get("source_component_id")),
            _token(connection.get("to") or connection.get("target_component_id")),
        } & new_ids
    ]
    if not new_connections:
        return None

    material_updates = []
    for prop in (
        "exact_part",
        "selected_status",
        "alternatives",
        "selection_options",
        "uncertainty",
        "verification_status",
        "selection_basis",
        "notes",
        "provisional_selection",
        "generic_topology_valid",
        "safe_generic_graph",
    ):
        if repaired_material.get(prop) == materials[material_id].get(prop):
            continue
        material_updates.append({
            "operation": "update_component_property",
            "target_type": "material",
            "material_id": material_id,
            "property": prop,
            "value": deepcopy(repaired_material.get(prop)),
            "reason": "Apply the requirement-derived first-pass support-part baseline while keeping it explicitly unverified.",
        })

    support_operation = {
        "operation": "add_support_network",
        "components": new_components,
        "connections": new_connections,
        "reason": "Materialize the required passive in the live graph and connect it to the already established nets.",
    }
    operation = _base_operation(
        operation="architecture_patch",
        issue=issue,
        revision=revision,
        reason=(
            f"Materialize {material_id} from the existing topology using Maverick's conservative first-pass engineering default. "
            "The value is provisional rather than falsely marked as datasheet-verified."
        ),
        expected_result={
            "remove_issue": _issue_id(issue),
            "material_id": material_id,
            "added_component_ids": sorted(new_ids),
        },
        confidence=0.96,
        approval_required=True,
        identity_parts=(material_id, "first_pass_support_default"),
    )
    operation["operations"] = [*material_updates, support_operation]
    operation["affected_material_ids"] = [material_id]
    operation["affected_component_ids"] = sorted(new_ids)
    return operation

def _propose_bom_selection_normalization(
    issue: Mapping[str, Any], architecture: Mapping[str, Any], revision: int
) -> Dict[str, Any] | None:
    rule = _token(issue.get("rule_id") or issue.get("code") or issue.get("id")).upper()
    message = _token(issue.get("message")).lower()
    if rule != "BOM.UNRESOLVED_CHOICE" and "unresolved bom choice" not in message and "bom selection verification" not in message:
        return None

    material_id = _bom_choice_material_id(issue, architecture)
    material = _material_map(architecture).get(material_id)
    if not material:
        return None
    state = _bom_choice_state(material)

    # Never choose between actual alternatives or manufacture a missing exact
    # part.  This deterministic repair is only for a concrete BOM line whose
    # status metadata drifted to ``uncertain`` during normalization.
    if not state["concrete"]:
        return None

    uncertainty = []
    for value in _list(material.get("uncertainty")):
        text = _token(value.get("issue") if isinstance(value, Mapping) else value).lower()
        if "selected material is unresolved" in text or "mutually exclusive or non-exact alternatives" in text:
            continue
        uncertainty.append(deepcopy(value))

    suboperations: List[Dict[str, Any]] = [
        {
            "operation": "update_component_property",
            "target_type": "material",
            "material_id": material_id,
            "property": "selected_status",
            "value": "selected",
            "reason": "Mark the already concrete BOM specification as the selected item instead of an unresolved alternative.",
        },
    ]
    if uncertainty != _list(material.get("uncertainty")):
        suboperations.append({
            "operation": "update_component_property",
            "target_type": "material",
            "material_id": material_id,
            "property": "uncertainty",
            "value": uncertainty,
            "reason": "Remove only auto-generated unresolved-choice uncertainty that is contradicted by the concrete selected specification.",
        })
    if _token(material.get("verification_status")).lower() == "uncertain":
        suboperations.append({
            "operation": "update_component_property",
            "target_type": "material",
            "material_id": material_id,
            "property": "verification_status",
            "value": "unverified",
            "reason": "Keep the item honest as unverified without misclassifying it as an unresolved selection.",
        })

    operation = _base_operation(
        operation="architecture_patch",
        issue=issue,
        revision=revision,
        reason=(
            f"Normalize {material_id} as the selected specification already present in exact_part; "
            "no part number, rating, or hardware fact is invented."
        ),
        expected_result={"remove_issue": _issue_id(issue), "material_id": material_id, "selected_status": "selected"},
        confidence=0.98,
        approval_required=True,
        identity_parts=(material_id, "normalize_bom_selection"),
    )
    operation["operations"] = suboperations
    operation["affected_material_ids"] = [material_id]
    return operation


def propose_operation(
    issue: Mapping[str, Any], architecture: Mapping[str, Any], revision: int
) -> Dict[str, Any] | None:
    # Normalized auditor issues already carry the deterministic operation that
    # was derived from the raw validator issue. Reuse it instead of attempting
    # to rediscover targets from the normalized public shape (which intentionally
    # omits some raw-engine fields such as affected_ids). This is the fastest and
    # most reliable path from "Resolve issue" to an approval proposal.
    embedded = next(
        (deepcopy(dict(item)) for item in _list(issue.get("proposed_operations")) if isinstance(item, Mapping)),
        None,
    )
    if embedded:
        embedded["expected_design_revision"] = _revision(revision, 1)
        embedded["issue_id"] = _token(issue.get("issue_id")) or _issue_id(issue)
        embedded["issue_category"] = _token(issue.get("category")) or _token(embedded.get("issue_category")) or "automatically_repairable"
        if not validate_operation(embedded):
            return embedded

    raw_issue = issue.get("raw_issue") if isinstance(issue.get("raw_issue"), Mapping) else None
    proposal_issue = raw_issue or issue
    for proposer in (
        _propose_first_pass_support_default,
        _propose_bom_selection_normalization,
        _propose_usb_uart_bridge_redesign,
        _propose_uart_crossed_links,
        _propose_signal_connection,
        _propose_power_or_ground_connection,
        _propose_duplicate_removal,
        _propose_mechanical_reclassification,
        _propose_wireless_reclassification,
    ):
        operation = proposer(proposal_issue, architecture, revision)
        if operation:
            operation["issue_id"] = _token(issue.get("issue_id")) or _token(operation.get("issue_id"))
            operation["issue_category"] = _token(issue.get("category")) or _token(operation.get("issue_category")) or "automatically_repairable"
            return operation
    return None



def _canonical_solution_blueprint(issue: Mapping[str, Any], category: str) -> Dict[str, Any]:
    """Give every finding a concrete engineering resolution path.

    A validator may be unable to *commit* a change without evidence, a physical
    measurement, or user approval.  It must still explain the canonical design
    transaction that would close the finding.  This prevents dead-end blocker
    cards that merely restate the problem.
    """
    rule_id = _token(issue.get("rule_id") or issue.get("code") or issue.get("id")).upper()
    required = [_token(value) for value in _list(issue.get("required_fields")) if _token(value)]
    suggested = _token(issue.get("suggested_resolution"))

    def option(option_id: str, label: str, summary: str, *, recommended: bool = False) -> Dict[str, Any]:
        return {
            "id": option_id,
            "label": label,
            "summary": summary,
            "recommended": recommended,
        }

    if rule_id == "ACTUATOR.DRIVER_PROTOCOL_MISMATCH":
        options = [
            option(
                "match_actuator_to_driver",
                "Select a compatible actuator",
                "Keep the present driver family and replace the physical load with an unverified generic actuator whose operating interface matches the driver output; regenerate load, power, encoder, BOM, and verification links atomically.",
                recommended=True,
            ),
            option(
                "match_driver_to_actuator",
                "Select a compatible driver stage",
                "Keep the present actuator family and replace the driver/interface stage with the required bus, transceiver, controller, power stage, and fault/enable topology as one transaction.",
            ),
            option(
                "correct_control_link_classification",
                "Correct a misclassified control link",
                "When the affected endpoint is a controller rather than a physical load, classify the edge as controller-to-driver control/enable and validate the actual driver-to-actuator output separately.",
            ),
        ]
        recommended = "Atomically align the physical actuator family and driver-output family; do not relabel an incompatible edge."
    elif rule_id == "INTERFACE.INCOMPATIBLE_ENDPOINTS" or "COMPAT" in rule_id:
        options = [
            option("replace_endpoint", "Replace one endpoint", "Select an endpoint with a matching kind, direction, voltage/logic domain, and protocol, then regenerate the connection.", recommended=True),
            option("insert_adapter", "Insert a conversion stage", "Add the required transceiver, level shifter, bridge, isolator, or driver stage with explicit power, return, and verification obligations."),
            option("correct_interface_contract", "Correct interface semantics", "When evidence shows the hardware is compatible, repair the typed interface and connection classification without changing the physical component."),
        ]
        recommended = suggested or "Replace or adapt one endpoint so both typed interface contracts agree."
    elif rule_id == "POWER.NO_SOURCE":
        options = [
            option("add_operating_source", "Add the operating energy source", "Promote or add one canonical operating source, then regenerate protection, switching, distribution, positive rails, and the source-reference return tree.", recommended=True),
            option("promote_bom_source", "Promote the existing BOM source", "If the battery or supply already exists only in the BOM, bind it to one live canonical component and preserve its stable part relationship."),
        ]
        recommended = "Create one recognized operating source and rebuild the complete protected power and return tree from it."
    elif rule_id in {"POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN", "GRAPH.ISOLATED_LIVE_COMPONENT"}:
        options = [
            option("complete_component_bundle", "Complete the integration bundle", "Connect the component's operating/data interface, positive supply, and return/reference together using the unique compatible host and rail.", recommended=True),
            option("add_local_conversion", "Add a local supply/interface stage", "Insert an unverified generic regulator, transceiver, or powered hub when no existing rail or host can satisfy the component contract."),
        ]
        recommended = "Complete the component as one bundle: functional interface plus positive supply plus return/reference."
    elif rule_id.startswith(("I2C.", "SPI.", "UART.", "CAN.", "RS485.", "USB.")):
        family = rule_id.split(".", 1)[0]
        options = [
            option("complete_selected_bus", f"Complete the {family} bus", "Use the already selected operating transport and add every mandatory conductor, companion, address/select assignment, and termination/support obligation.", recommended=True),
            option("select_alternate_transport", "Select one alternate transport", "Disable the incomplete transport, select one supported alternative, and regenerate only that complete operating bus."),
        ]
        recommended = f"Close one selected {family} transport completely; never leave multiple half-connected alternatives active."
    elif rule_id.startswith("DRIVER.MISSING_"):
        options = [
            option("complete_driver_chain", "Complete the driver chain", "Add operating power, return, control/enable, load output, and fault/feedback relationships to the same driver stage.", recommended=True),
            option("replace_self_contained_driver", "Use a self-contained driver", "Replace the incomplete stage with an unverified generic self-contained driver whose topology satisfies the load and controller interfaces."),
        ]
        recommended = "Complete or replace the driver as one power-control-output transaction."
    elif category == "requires_physical_test":
        fields = ", ".join(required) or "the requested physical result"
        options = [option("run_verification_test", "Run the verification test", f"Create a pending test with acceptance criteria, measure {fields}, attach the result, and rerun the validator.", recommended=True)]
        recommended = "Create and execute the required build-time test; never mark it passed from model inference."
    elif category == "repairable_after_lookup":
        fields = ", ".join(required) or "the exact component/interface evidence"
        options = [
            option("use_provisional_topology", "Use a provisional generic topology", "Continue with an explicitly unverified generic component or interface family while keeping exact ratings and selection as verification obligations.", recommended=True),
            option("attach_authoritative_evidence", "Attach authoritative evidence", f"Provide {fields}, bind it to the affected IDs, and rerun the same bounded repair."),
        ]
        recommended = suggested or "Use a bounded provisional topology now and preserve the missing exact facts as explicit verification work."
    else:
        options = [
            option("bounded_local_redesign", "Apply a bounded local redesign", "Preserve unrelated architecture, alter only the affected components/interfaces, and dry-run the complete transaction against the authoritative validator.", recommended=True),
            option("record_design_decision", "Record the governing design choice", "Choose the intended topology or behavior, store the decision and consequences, then generate an approval-gated patch."),
        ]
        recommended = suggested or "Prepare the smallest local architecture transaction that removes the blocker without hiding uncertainty."

    return {
        "status": (
            "automatic_or_approval_gated"
            if category in {"automatically_repairable", "requires_user_decision"}
            else "evidence_or_test_gated"
        ),
        "recommended": recommended,
        "options": options,
        "required_inputs": required,
        "can_proceed_provisionally": category != "requires_physical_test",
    }


def normalize_auditor_issue(
    issue: Mapping[str, Any],
    architecture: Mapping[str, Any],
    revision: int,
    evidence_records: Sequence[Mapping[str, Any]],
    dismissals: Sequence[Mapping[str, Any]] | None = None,
) -> Dict[str, Any]:
    issue_id = _issue_id(issue)
    dismissal = next(
        (
            item for item in dismissals or []
            if isinstance(item, Mapping)
            and _token(item.get("issue_id")) == issue_id
            and _revision(item.get("design_revision"), -1) == revision
        ),
        None,
    )
    operation = propose_operation(issue, architecture, revision)
    evidence_ids = _issue_evidence_ids(issue, evidence_records, architecture)
    category = "not_applicable_or_false_positive" if dismissal else classify_issue(
        issue, has_operation=bool(operation), evidence_ids=evidence_ids
    )
    if operation:
        # Operations are executed against the public auditor category, not the
        # validator's internal taxonomy (for example ``protocol_i2c``). Keeping
        # the raw category here made otherwise-valid first-turn proposals fail
        # with "Unknown issue category" when previewed or applied from the UI.
        operation["issue_category"] = category
        if category == "repairable_after_lookup":
            operation["evidence_ids"] = evidence_ids
            operation["approval_required"] = not bool(evidence_ids)
    affected = list(dict.fromkeys(
        [_token(issue.get("subject_id"))]
        + [_token(value) for value in _list(issue.get("affected_ids"))]
        + [_token(value) for value in _list(issue.get("net_ids"))]
        + [_token(value) for value in _list(issue.get("connection_ids"))]
    ))
    affected = [value for value in affected if value]
    normalized = {
        "issue_id": issue_id,
        "rule_id": _token(issue.get("rule_id") or issue.get("code") or issue.get("id") or "AUDITOR.ISSUE"),
        "severity": _public_severity(issue.get("severity")),
        "category": category,
        "subject_ids": affected or ["architecture"],
        "subject_type": _token(issue.get("subject_type")) or "architecture",
        "subject_id": _token(issue.get("subject_id")) or "architecture",
        "message": _token(issue.get("message")) or "Review this design issue.",
        "resolution_state": "dismissed" if dismissal else "open",
        "reasoning_summary": _classification_reason(issue, category, bool(operation), evidence_ids),
        "evidence_ids": evidence_ids,
        "evidence_state": "available" if evidence_ids else ("required" if category == "repairable_after_lookup" else "not_required"),
        "proposed_operation_ids": [operation["operation_id"]] if operation else [],
        "proposed_operations": [operation] if operation else [],
        "required_fields": deepcopy(_list(issue.get("required_fields"))),
        "design_revision": revision,
        "raw_issue": deepcopy(dict(issue)),
        "dismissal": deepcopy(dismissal) if dismissal else None,
        "solution": _canonical_solution_blueprint(issue, category),
    }
    if category == "requires_user_decision":
        normalized["decision_request"] = {
            "prompt": normalized["message"],
            "options": deepcopy(_list(issue.get("options"))) or deepcopy(normalized["solution"]["options"]),
            "consequences": deepcopy(_list(issue.get("consequences"))),
        }
    if category == "requires_physical_test":
        normalized["physical_test"] = {
            "title": normalized["message"],
            "acceptance_evidence": deepcopy(_list(issue.get("required_fields"))) or ["recorded_measurement_or_result"],
            "subject_ids": normalized["subject_ids"],
        }
    return normalized


def _annotate_issue_repair_groups(
    issues: Sequence[MutableMapping[str, Any]],
    architecture: Mapping[str, Any],
) -> None:
    """Group validator symptoms that must be repaired as one root cause.

    The validator intentionally emits precise findings (isolated, missing
    positive, missing return, incomplete protocol, and so on).  Presenting and
    repairing each symptom independently caused bulk repair to commit a single
    edge while leaving the component fundamentally incomplete.  A repair group
    is therefore the transaction boundary for both the UI and the model planner.
    """
    component_labels = {
        _token(component.get("id")): _token(component.get("label") or component.get("name") or component.get("id"))
        for component in _list(architecture.get("components"))
        if isinstance(component, Mapping) and _token(component.get("id"))
    }
    groups: Dict[Tuple[str, str], List[MutableMapping[str, Any]]] = {}

    # A generated power tree can omit the one parallel common-return network
    # while preserving every positive branch.  The validator correctly emits
    # one precise finding per load, but asking the planner to repair eleven GND
    # symptoms independently is both wasteful and unsafe.  Group a shared
    # return-domain omission into one transaction so the compiler/planner must
    # rebuild the complete source-reference tree and revalidate every member.
    return_domains: Dict[Tuple[str, ...], List[MutableMapping[str, Any]]] = {}
    component_by_id = {
        _token(component.get("id")): component
        for component in _list(architecture.get("components"))
        if isinstance(component, Mapping) and _token(component.get("id"))
    }

    def charging_only_source(component_id: str) -> bool:
        component = component_by_id.get(component_id) or {}
        identity = " ".join(_token(component.get(key)).lower() for key in (
            "id", "label", "name", "role", "description", "type", "category",
        ))
        return bool(re.search(
            r"\b(?:charger|charging dock|dock connector|dock contacts?|charge connector|charge port)\b",
            identity,
        ))

    for issue in issues:
        if not isinstance(issue, MutableMapping):
            continue
        if _public_severity(issue.get("severity")) != "structural_blockers":
            continue
        if _token(issue.get("rule_id")).upper() != "POWER.MISSING_RETURN":
            continue
        raw = issue.get("raw_issue") if isinstance(issue.get("raw_issue"), Mapping) else issue
        source_ids: List[str] = []
        for evidence in _list(raw.get("evidence")):
            if not isinstance(evidence, Mapping):
                continue
            source_ids.extend(
                _token(value) for value in _list(evidence.get("available_source_ids"))
                if _token(value)
            )
        operating_sources = tuple(sorted({
            value for value in source_ids if not charging_only_source(value)
        }))
        # An all-charging source list is itself evidence that the operating
        # source classifier is wrong; keep those symptoms in one domain repair.
        domain_key = operating_sources or ("operating_source_reference",)
        return_domains.setdefault(domain_key, []).append(issue)

    for domain_key, members in return_domains.items():
        if len(members) < 2:
            continue
        source_label = ", ".join(
            _token((component_by_id.get(value) or {}).get("label") or value)
            for value in domain_key
            if value != "operating_source_reference"
        ) or "the onboard operating source"
        group_id = f"repair_group_shared_return_{_slug('_'.join(domain_key))}"
        issue_ids = [_token(item.get("issue_id")) for item in members if _token(item.get("issue_id"))]
        rule_ids = ["POWER.MISSING_RETURN"]
        for item in members:
            item["repair_group_id"] = group_id
            item["repair_group_family"] = "shared_return_domain"
            item["repair_group_title"] = "Common operating return tree"
            item["repair_group_summary"] = (
                f"{len(members)} powered branches share one omitted return network. "
                f"Reconnect them to {source_label} as one atomic topology repair; "
                "do not treat the charging dock as the live mission reference."
            )
            item["related_issue_ids"] = issue_ids
            item["related_rule_ids"] = rule_ids
            item["related_issue_count"] = len(members)

    protocol_prefixes = ("I2C.", "UART.", "SPI.", "CAN.", "RS485.", "USB.")
    integration_rules = {
        "GRAPH.ISOLATED_LIVE_COMPONENT",
        "POWER.MISSING_POSITIVE",
        "POWER.MISSING_RETURN",
        "DRIVER.MISSING_POWER",
        "DRIVER.MISSING_CONTROL",
        "DRIVER.MISSING_OUTPUT",
    }

    for issue in issues:
        if not isinstance(issue, MutableMapping):
            continue
        if _public_severity(issue.get("severity")) != "structural_blockers":
            continue
        if _token(issue.get("repair_group_id")):
            continue
        rule_id = _token(issue.get("rule_id")).upper()
        subject_id = _token(issue.get("subject_id"))
        if not subject_id:
            continue
        if rule_id.startswith(protocol_prefixes):
            family = "protocol"
        elif rule_id in integration_rules:
            family = "component_integration"
        else:
            family = ""
        if family:
            groups.setdefault((subject_id, family), []).append(issue)

    for (subject_id, family), members in groups.items():
        if len(members) < 2:
            continue
        rule_ids = list(dict.fromkeys(_token(item.get("rule_id")) for item in members if _token(item.get("rule_id"))))
        protocols = list(dict.fromkeys(rule.split(".", 1)[0] for rule in rule_ids if "." in rule))
        label = component_labels.get(subject_id) or subject_id.replace("_", " ").strip().title()
        group_id = f"repair_group_{_slug(subject_id)}_{family}"
        if family == "protocol" and {value.upper() for value in protocols} >= {"I2C", "UART"}:
            title = f"{label} operating interface"
            summary = (
                f"The design is treating {label} as both I2C and UART. Select one operating "
                "transport and complete only that bus as one bounded repair."
            )
        elif family == "protocol":
            title = f"{label} interface completeness"
            summary = f"Resolve {len(members)} coupled protocol findings for {label} as one coherent repair."
        else:
            title = f"{label} integration"
            summary = (
                f"{label} is not completely integrated. Add the required operating connection, "
                "positive supply, and return/reference as one transaction so the component cannot "
                "be reported as partially fixed."
            )
        issue_ids = [_token(item.get("issue_id")) for item in members if _token(item.get("issue_id"))]
        for item in members:
            item["repair_group_id"] = group_id
            item["repair_group_family"] = family
            item["repair_group_title"] = title
            item["repair_group_summary"] = summary
            item["related_issue_ids"] = issue_ids
            item["related_rule_ids"] = rule_ids
            item["related_issue_count"] = len(members)


def _related_issue_cluster(
    selected_issue: Mapping[str, Any],
    issues: Sequence[Mapping[str, Any]],
) -> List[Mapping[str, Any]]:
    group_id = _token(selected_issue.get("repair_group_id"))
    selected_id = _token(selected_issue.get("issue_id"))
    if group_id:
        grouped = [item for item in issues if isinstance(item, Mapping) and _token(item.get("repair_group_id")) == group_id]
        if grouped:
            return grouped
    return [item for item in issues if isinstance(item, Mapping) and _token(item.get("issue_id")) == selected_id] or [selected_issue]


def _issue_cluster_key(issue: Mapping[str, Any]) -> str:
    return (
        _token(issue.get("repair_group_id"))
        or _token(issue.get("issue_id"))
        or f"{_token(issue.get('rule_id'))}:{_token(issue.get('subject_id'))}"
    )


def _group_structural_issues(issues: Sequence[Mapping[str, Any]]) -> List[List[Mapping[str, Any]]]:
    grouped: Dict[str, List[Mapping[str, Any]]] = {}
    order: List[str] = []
    for issue in issues:
        if not isinstance(issue, Mapping):
            continue
        if not (bool(issue.get("blocking")) or _public_severity(issue.get("severity")) == "structural_blockers"):
            continue
        key = _issue_cluster_key(issue)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(issue)
    return [grouped[key] for key in order]


def _compact_planner_issue(issue: Mapping[str, Any]) -> Dict[str, Any]:
    raw = issue.get("raw_issue") if isinstance(issue.get("raw_issue"), Mapping) else {}
    return {
        "issue_id": _token(issue.get("issue_id") or issue.get("id")),
        "rule_id": _token(issue.get("rule_id") or issue.get("code")),
        "severity": _public_severity(issue.get("severity")),
        "category": _token(issue.get("category")),
        "subject_type": _token(issue.get("subject_type")),
        "subject_id": _token(issue.get("subject_id")),
        "subject_ids": [_token(value) for value in _list(issue.get("subject_ids")) if _token(value)],
        "message": _token(issue.get("message")),
        "required_fields": deepcopy(_list(issue.get("required_fields"))),
        "repair_group_id": _token(issue.get("repair_group_id")),
        "repair_group_title": _token(issue.get("repair_group_title")),
        "related_rule_ids": deepcopy(_list(issue.get("related_rule_ids"))),
        "affected_ids": deepcopy(_list(raw.get("affected_ids"))),
        "connection_ids": deepcopy(_list(raw.get("connection_ids"))),
        "net_ids": deepcopy(_list(raw.get("net_ids"))),
        "evidence": deepcopy(_list(raw.get("evidence"))[:6]),
    }


def _cluster_planner_issue(cluster: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    members = [_compact_planner_issue(item) for item in cluster if isinstance(item, Mapping)]
    primary = deepcopy(members[0] if members else {})
    primary["repair_cluster"] = members
    primary["repair_group_id"] = _token(primary.get("repair_group_id")) or _issue_cluster_key(cluster[0] if cluster else {})
    primary["repair_group_title"] = _token(primary.get("repair_group_title")) or "Coupled architecture repair"
    primary["message"] = _token(primary.get("repair_group_title")) or _token(primary.get("message"))
    primary["related_issue_count"] = len(members)
    primary["related_rule_ids"] = list(dict.fromkeys(
        _token(member.get("rule_id")) for member in members if _token(member.get("rule_id"))
    ))
    primary["subject_ids"] = list(dict.fromkeys(
        value
        for member in members
        for value in [
            _token(member.get("subject_id")),
            *[_token(item) for item in _list(member.get("subject_ids"))],
            *[_token(item) for item in _list(member.get("affected_ids"))],
        ]
        if value
    ))
    return primary


def _validation_counts(engine: Mapping[str, Any]) -> Dict[str, int]:
    counts = _dict(engine.get("issue_counts"))
    return {
        "structural_blockers": int(counts.get("structural_blockers") or len(_list(engine.get("structural_blockers")))),
        "verification_items": int(counts.get("verification_items") or len(_list(engine.get("verification_items")))),
        "build_time_tests": int(counts.get("build_time_tests") or len(_list(engine.get("build_time_tests")))),
        "advisories": int(counts.get("advisories") or len(_list(engine.get("advisories")))),
        "informational": int(counts.get("informational") or len(_list(engine.get("informational")))),
    }



def _refresh_multidisciplinary_map(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    """Refresh the optional display map without affecting electronic validation."""
    refreshed = deepcopy(dict(architecture))
    system_map, diagnostics = normalize_or_derive_system_map(
        refreshed,
        raw_map=refreshed.get("system_map"),
        planning_contract=refreshed.get("planning_contract"),
    )
    refreshed["system_map"] = system_map
    refreshed["system_map_diagnostics"] = diagnostics
    refreshed["system_map_validation"] = validate_system_map(
        system_map,
        architecture=refreshed,
        planning_contract=refreshed.get("planning_contract"),
    )
    return refreshed

def audit_architecture(
    architecture: Mapping[str, Any],
    *,
    design_revision: int = 1,
    existing_evidence: Iterable[Any] | None = None,
    dismissals: Sequence[Mapping[str, Any]] | None = None,
    previous_build_tests: Sequence[Mapping[str, Any]] | None = None,
    auditor_run_id: str | None = None,
) -> Dict[str, Any]:
    revision = _revision(design_revision, 1)
    # Import lazily to avoid a module-import cycle: architecture.service uses
    # auditor helpers only inside recovery code.  The important invariant is
    # that generation, automatic recovery, manual recovery, and the Auditor all
    # run the exact same deterministic preprocessing contract.
    from architecture import service as architecture_service

    prepared = architecture_service.apply_authoritative_deterministic_architecture_repairs(architecture)
    if isinstance(prepared.get("system_model"), Mapping):
        commit_system_model(
            prepared,
            revision=int(prepared["system_model"].get("revision") or revision),
        )
    engine = run_electronic_engine(prepared)
    canonical = _refresh_multidisciplinary_map(engine["architecture"])
    evidence_records = collect_evidence_records(canonical, existing_evidence)
    saved_dismissals = list(dismissals or canonical.get("auditor_dismissals") or [])
    issues = [
        normalize_auditor_issue(issue, canonical, revision, evidence_records, saved_dismissals)
        for issue in _list(engine.get("issues"))
        if isinstance(issue, Mapping)
    ]
    _annotate_issue_repair_groups(issues, canonical)
    operations = [
        operation
        for issue in issues
        for operation in _list(issue.get("proposed_operations"))
        if isinstance(operation, Mapping)
    ]
    lookup_requests = [
        {
            "issue_id": issue["issue_id"],
            "subject_ids": issue["subject_ids"],
            "required_fields": issue["required_fields"],
            "message": f"Provide or resolve manufacturer documentation for: {', '.join(issue['required_fields']) or issue['message']}",
        }
        for issue in issues
        if issue["category"] == "repairable_after_lookup" and not issue["evidence_ids"]
    ]
    user_decisions = [issue for issue in issues if issue["category"] == "requires_user_decision"]
    physical_tests = [issue["physical_test"] | {"issue_id": issue["issue_id"]} for issue in issues if issue.get("physical_test")]
    for test in previous_build_tests or []:
        if isinstance(test, Mapping):
            physical_tests.append(deepcopy(dict(test)))
    run_id = auditor_run_id or f"audit_{uuid.uuid4().hex[:12]}"
    result = {
        "auditor_run_id": run_id,
        "status": "audit_complete",
        "started_at": _utc_now(),
        "completed_at": _utc_now(),
        "design_revision_before": revision,
        "design_revision_after": revision,
        "architecture": canonical,
        "validation": engine,
        "validation_counts": _validation_counts(engine),
        "issues": issues,
        "operations": operations,
        "lookup_requests": lookup_requests,
        "user_decisions": user_decisions,
        "physical_test_requirements": physical_tests,
        "evidence_records": evidence_records,
        "selected_safe_operation_ids": [
            operation["operation_id"]
            for issue in issues
            if issue["category"] == "automatically_repairable"
            for operation in issue["proposed_operations"]
            if not operation.get("approval_required")
        ],
        "design_fingerprint": engine.get("graph_fingerprint"),
    }
    with _RUNS_LOCK:
        _RUNS[demo_scoped_key(run_id)] = deepcopy(result)
    return result


def _validate_patch_suboperation(operation: Mapping[str, Any], index: int) -> List[str]:
    prefix = f"operations_{index}"
    if not isinstance(operation, Mapping):
        return [f"{prefix}_not_object"]
    kind = _token(operation.get("operation") or operation.get("op"))
    errors: List[str] = []
    if kind not in PATCH_SUBOPERATION_TYPES:
        return [f"{prefix}_unsupported_operation"]
    if kind == "connect_pins":
        for field in ("from_component_id", "from_pin_id", "to_component_id", "to_pin_id", "net_id"):
            if not _token(operation.get(field)):
                errors.append(f"{prefix}_{field}_required")
    elif kind == "connect_pins_batch":
        connections = [item for item in _list(operation.get("connections")) if isinstance(item, Mapping)]
        if not connections:
            errors.append(f"{prefix}_connections_required")
        for connection_index, connection in enumerate(connections):
            for field in ("from_component_id", "from_pin_id", "to_component_id", "to_pin_id", "net_id"):
                if not _token(connection.get(field)):
                    errors.append(f"{prefix}_connections_{connection_index}_{field}_required")
    elif kind == "disconnect_net":
        connection_ids = [_token(value) for value in _list(operation.get("connection_ids")) if _token(value)]
        if not _token(operation.get("connection_id") or operation.get("net_id")) and not connection_ids:
            errors.append(f"{prefix}_connection_id_connection_ids_or_net_id_required")
    elif kind == "add_component":
        if not isinstance(operation.get("component"), Mapping):
            errors.append(f"{prefix}_component_required")
    elif kind == "replace_component":
        if not _token(operation.get("component_id")) or not isinstance(operation.get("replacement"), Mapping):
            errors.append(f"{prefix}_component_id_and_replacement_required")
    elif kind == "update_component_property":
        target_type = _token(operation.get("target_type")).lower() or "component"
        target_id = _token(operation.get("material_id")) if target_type == "material" else _token(operation.get("component_id"))
        if not target_id or not _token(operation.get("property")):
            errors.append(f"{prefix}_{target_type}_id_and_property_required")
        if "value" not in operation:
            errors.append(f"{prefix}_value_required")
    elif kind == "add_support_network":
        if not _list(operation.get("components")) or not _list(operation.get("connections")):
            errors.append(f"{prefix}_structured_components_and_connections_required")
    elif kind == "set_component_value":
        if not _token(operation.get("component_id")) or "value" not in operation:
            errors.append(f"{prefix}_component_id_and_value_required")
    return errors


def validate_operation(operation: Mapping[str, Any]) -> List[str]:
    if not isinstance(operation, Mapping):
        return ["operation_not_object"]
    errors: List[str] = []
    missing = sorted(field for field in REQUIRED_OPERATION_FIELDS if field not in operation)
    if missing:
        errors.append("missing_fields:" + ",".join(missing))
    kind = _token(operation.get("operation"))
    if kind not in OPERATION_TYPES:
        errors.append("unsupported_operation")
    if not _token(operation.get("operation_id")):
        errors.append("operation_id_required")
    if not isinstance(operation.get("rule_ids"), list) or not operation.get("rule_ids"):
        errors.append("rule_ids_required")
    if not isinstance(operation.get("evidence_ids"), list):
        errors.append("evidence_ids_must_be_list")
    if not isinstance(operation.get("expected_result"), Mapping):
        errors.append("expected_result_must_be_object")
    try:
        confidence = float(operation.get("confidence"))
        if not 0.0 <= confidence <= 1.0:
            errors.append("confidence_out_of_range")
    except (TypeError, ValueError):
        errors.append("confidence_invalid")
    if kind == "connect_pins":
        for field in ("from_component_id", "from_pin_id", "to_component_id", "to_pin_id", "net_id"):
            if not _token(operation.get(field)):
                errors.append(f"{field}_required")
    elif kind == "connect_pins_batch":
        connections = [item for item in _list(operation.get("connections")) if isinstance(item, Mapping)]
        if not connections:
            errors.append("connections_required")
        for index, connection in enumerate(connections):
            for field in ("from_component_id", "from_pin_id", "to_component_id", "to_pin_id", "net_id"):
                if not _token(connection.get(field)):
                    errors.append(f"connections_{index}_{field}_required")
    elif kind == "disconnect_net":
        connection_ids = [_token(value) for value in _list(operation.get("connection_ids")) if _token(value)]
        if operation.get("connection_ids") is not None and not connection_ids:
            errors.append("connection_ids_must_be_nonempty")
        if not _token(operation.get("connection_id") or operation.get("net_id")) and not connection_ids:
            errors.append("connection_id_connection_ids_or_net_id_required")
    elif kind == "add_component":
        if not isinstance(operation.get("component"), Mapping):
            errors.append("component_required")
    elif kind == "replace_component":
        if not _token(operation.get("component_id")) or not isinstance(operation.get("replacement"), Mapping):
            errors.append("component_id_and_replacement_required")
    elif kind == "update_component_property":
        target_type = _token(operation.get("target_type")).lower() or "component"
        target_id = _token(operation.get("material_id")) if target_type == "material" else _token(operation.get("component_id"))
        if not target_id or not _token(operation.get("property")):
            errors.append(f"{target_type}_id_and_property_required")
        if "value" not in operation:
            errors.append("value_required")
    elif kind == "add_support_network":
        if not _list(operation.get("components")) or not _list(operation.get("connections")):
            errors.append("structured_components_and_connections_required")
    elif kind == "set_component_value":
        if not _token(operation.get("component_id")) or "value" not in operation:
            errors.append("component_id_and_value_required")
    elif kind == "attach_evidence":
        if not _token(operation.get("target_id")) or not isinstance(operation.get("evidence"), Mapping):
            errors.append("target_id_and_evidence_required")
    elif kind == "mark_requires_build_test":
        if not isinstance(operation.get("test"), Mapping):
            errors.append("test_required")
    elif kind == "dismiss_issue":
        if not _token(operation.get("issue_id")) or not _token(operation.get("explanation")):
            errors.append("issue_id_and_explanation_required")
    elif kind == "architecture_patch":
        suboperations = [item for item in _list(operation.get("operations")) if isinstance(item, Mapping)]
        if not suboperations:
            errors.append("operations_required")
        if len(suboperations) > MAX_ARCHITECTURE_PATCH_OPERATIONS:
            errors.append("too_many_patch_operations")
        for index, suboperation in enumerate(suboperations):
            errors.extend(_validate_patch_suboperation(suboperation, index))
    elif kind == "replace_architecture_snapshot":
        if not isinstance(operation.get("candidate_architecture"), Mapping):
            errors.append("candidate_architecture_required")
        if not _token(operation.get("candidate_digest")):
            errors.append("candidate_digest_required")
        if not _token(operation.get("base_fingerprint")):
            errors.append("base_fingerprint_required")
        if _token(operation.get("proposal_source")) != "architecture_recovery":
            errors.append("architecture_recovery_source_required")
        if operation.get("approval_required") is not True:
            errors.append("architecture_recovery_approval_required")
        if _token(operation.get("issue_category")) != "requires_user_decision":
            errors.append("architecture_recovery_user_decision_required")
    return errors



def _compact_repair_component(component: Mapping[str, Any]) -> Dict[str, Any]:
    keep = {
        "id", "label", "name", "type", "category", "role", "layer",
        "capabilities", "selected_protocol", "operating_protocol", "protocol",
        "input_voltage_v", "output_voltage_v", "voltage_v", "current_a",
        "power_w", "electrical", "power", "interfaces", "typed_interfaces",
        "verification_status", "assumptions", "notes",
    }
    compact = {key: deepcopy(value) for key, value in component.items() if key in keep}
    if isinstance(compact.get("typed_interfaces"), list):
        compact["typed_interfaces"] = compact["typed_interfaces"][:24]
    if isinstance(compact.get("interfaces"), list):
        compact["interfaces"] = compact["interfaces"][:24]
    if isinstance(compact.get("assumptions"), list):
        compact["assumptions"] = compact["assumptions"][:8]
    return compact


def _compact_repair_connection(connection: Mapping[str, Any]) -> Dict[str, Any]:
    keep = {
        "id", "from", "to", "source_component_id", "target_component_id",
        "from_interface_id", "to_interface_id", "source_interface_id", "target_interface_id",
        "from_pin_id", "to_pin_id", "net_id", "bus_id", "protocol", "kind",
        "classification", "signal_role", "power_conductors", "voltage_v", "current_a",
        "notes", "verification_status",
    }
    return {key: deepcopy(value) for key, value in connection.items() if key in keep}


def _relevant_graph_slice(
    issue: Mapping[str, Any],
    architecture: Mapping[str, Any],
    related_issues: Sequence[Mapping[str, Any]] | None = None,
) -> Dict[str, Any]:
    """Return a bounded local graph, never a transitive copy of the project.

    The old implementation mutated the selected component set while scanning
    connections.  In a connected design that became an accidental graph flood
    fill and sent 100k-token auditor prompts.  The planner only needs explicit
    targets plus one-hop neighbors and exact referenced nets/connections.
    """
    cluster = [issue, *[item for item in (related_issues or []) if isinstance(item, Mapping)]]
    subject_ids: set[str] = set()
    connection_ids: set[str] = set()
    net_ids: set[str] = set()
    for member in cluster:
        raw = member.get("raw_issue") if isinstance(member.get("raw_issue"), Mapping) else member
        subject_ids.update({
            _token(member.get("subject_id")),
            *(_token(value) for value in _list(member.get("subject_ids"))),
            *(_token(value) for value in _list(member.get("affected_ids"))),
            *(_token(value) for value in _list(raw.get("affected_ids"))),
        })
        connection_ids.update(_token(value) for value in _list(member.get("connection_ids")) if _token(value))
        connection_ids.update(_token(value) for value in _list(raw.get("connection_ids")) if _token(value))
        net_ids.update(_token(value) for value in _list(member.get("net_ids")) if _token(value))
        net_ids.update(_token(value) for value in _list(raw.get("net_ids")) if _token(value))
    subject_ids.discard("")

    all_connections = [item for item in _list(architecture.get("connections")) if isinstance(item, Mapping)]
    incident: List[Mapping[str, Any]] = []
    neighbor_ids: set[str] = set(subject_ids)
    for connection in all_connections:
        source = _token(connection.get("from") or connection.get("source_component_id"))
        target = _token(connection.get("to") or connection.get("target_component_id"))
        explicit = (
            _token(connection.get("id")) in connection_ids
            or _token(connection.get("net_id") or connection.get("bus_id")) in net_ids
        )
        if explicit or source in subject_ids or target in subject_ids:
            incident.append(connection)
            if source:
                neighbor_ids.add(source)
            if target:
                neighbor_ids.add(target)

    # Keep a small amount of local context between already-selected neighbors,
    # without growing the set again during iteration.
    local_connections = list(incident)
    incident_ids = {_token(item.get("id")) for item in incident if _token(item.get("id"))}
    for connection in all_connections:
        if len(local_connections) >= 48:
            break
        connection_id = _token(connection.get("id"))
        if connection_id and connection_id in incident_ids:
            continue
        source = _token(connection.get("from") or connection.get("source_component_id"))
        target = _token(connection.get("to") or connection.get("target_component_id"))
        if source in neighbor_ids and target in neighbor_ids:
            local_connections.append(connection)

    by_id = _component_map(architecture)
    ordered_component_ids = [value for value in subject_ids if value in by_id]
    ordered_component_ids.extend(
        value for value in neighbor_ids
        if value in by_id and value not in ordered_component_ids
    )
    ordered_component_ids = ordered_component_ids[:16]
    allowed_component_ids = set(ordered_component_ids)
    local_connections = [
        item for item in local_connections
        if _token(item.get("from") or item.get("source_component_id")) in allowed_component_ids
        and _token(item.get("to") or item.get("target_component_id")) in allowed_component_ids
    ][:48]

    return {
        "components": [_compact_repair_component(by_id[value]) for value in ordered_component_ids],
        "connections": [_compact_repair_connection(item) for item in local_connections],
        "nets": [
            deepcopy(net) for net in _list(architecture.get("nets"))
            if isinstance(net, Mapping) and _token(net.get("id")) in net_ids
        ][:16],
        "slice_limits": {
            "components": len(ordered_component_ids),
            "connections": len(local_connections),
            "scope": "explicit targets plus one-hop neighbors",
        },
    }


def _apply_typed_interface_update_alias(
    interfaces: Sequence[Mapping[str, Any]],
    update: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """Expand the redesign planner's compact typed-interface edit syntax.

    Older planner responses used ``update={replace_interface_id, interface}``
    or ``update={add_interface}`` while the transaction executor accepts only a
    full ``value`` for ``update_component_property``.  Normalize that compact
    form here so a valid, approval-gated redesign can actually be previewed and
    applied instead of silently turning ``typed_interfaces`` into ``null``.
    """
    output = [deepcopy(dict(item)) for item in interfaces if isinstance(item, Mapping)]
    replace_id = _token(update.get("replace_interface_id"))
    replacement = update.get("interface") if isinstance(update.get("interface"), Mapping) else None
    if replace_id and replacement:
        replaced = False
        for index, item in enumerate(output):
            if _token(item.get("id")) == replace_id:
                output[index] = deepcopy(dict(replacement))
                replaced = True
                break
        if not replaced:
            output.append(deepcopy(dict(replacement)))
    add_interface = update.get("add_interface") if isinstance(update.get("add_interface"), Mapping) else None
    if add_interface:
        add_id = _token(add_interface.get("id"))
        if add_id:
            output = [item for item in output if _token(item.get("id")) != add_id]
        output.append(deepcopy(dict(add_interface)))
    remove_id = _token(update.get("remove_interface_id"))
    if remove_id:
        output = [item for item in output if _token(item.get("id")) != remove_id]
    return output


def _apply_typed_interface_patch_alias(
    interfaces: Sequence[Mapping[str, Any]],
    patch: Mapping[str, Any],
    *,
    targeted_interface_id: str = "",
) -> List[Dict[str, Any]]:
    """Merge planner ``patch`` syntax into a complete interface list.

    Redesign responses have historically used three related public forms:

    * ``property=typed_interfaces, patch={interface_id: {...}}``
    * ``property=typed_interfaces.<interface_id>, patch={...}``
    * ``property=typed_interfaces, patch={add: {...}}``

    The transaction executor stores ``typed_interfaces`` as a list and only
    accepts a complete replacement value.  Treating an omitted ``value`` as
    ``None`` can temporarily erase interface semantics, make a dry run appear
    successful, and then allow the blocker to return after canonical
    reprojection.  This adapter converts every supported compact patch into a
    full, stable list while preserving unrelated interfaces.
    """
    output = [deepcopy(dict(item)) for item in interfaces if isinstance(item, Mapping)]
    by_id = {_token(item.get("id")): index for index, item in enumerate(output) if _token(item.get("id"))}

    def merge_one(interface_id: str, delta: Mapping[str, Any]) -> None:
        interface_id = _token(interface_id or delta.get("id"))
        if not interface_id:
            return
        replacement = deepcopy(dict(delta))
        replacement.setdefault("id", interface_id)
        if interface_id in by_id:
            index = by_id[interface_id]
            merged = deepcopy(output[index])
            merged.update(replacement)
            output[index] = merged
        else:
            by_id[interface_id] = len(output)
            output.append(replacement)

    if targeted_interface_id:
        merge_one(targeted_interface_id, patch)
        return output

    # Compact add/remove/replace aliases used by some redesign planners.
    add_value = patch.get("add") or patch.get("add_interface")
    if isinstance(add_value, Mapping):
        add_items = [add_value]
    else:
        add_items = [item for item in _list(add_value) if isinstance(item, Mapping)]
    for item in add_items:
        merge_one(_token(item.get("id")), item)

    remove_value = patch.get("remove") or patch.get("remove_interface_id")
    remove_ids = {
        _token(value.get("id") if isinstance(value, Mapping) else value)
        for value in _list(remove_value)
    }
    if isinstance(remove_value, str):
        remove_ids.add(_token(remove_value))
    remove_ids.discard("")
    if remove_ids:
        output = [item for item in output if _token(item.get("id")) not in remove_ids]
        by_id = {_token(item.get("id")): index for index, item in enumerate(output) if _token(item.get("id"))}

    replace_id = _token(patch.get("replace_interface_id"))
    replacement = patch.get("interface") if isinstance(patch.get("interface"), Mapping) else None
    if replace_id and replacement:
        merge_one(replace_id, replacement)

    reserved = {
        "add", "add_interface", "remove", "remove_interface_id",
        "replace_interface_id", "interface",
    }
    for interface_id, delta in patch.items():
        if interface_id in reserved or not isinstance(delta, Mapping):
            continue
        merge_one(interface_id, delta)
    return output


def _coerce_patch_suboperation_aliases(
    operation: Mapping[str, Any],
    *,
    working_interfaces: MutableMapping[str, List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """Accept stable public aliases emitted by the bounded redesign planner."""
    item = deepcopy(dict(operation))
    kind = _token(item.get("operation") or item.get("op"))
    item["operation"] = kind
    item.pop("op", None)
    if kind == "connect_pins":
        item.setdefault("from_pin_id", _token(
            item.get("from_interface_id") or item.get("source_interface_id") or item.get("source_pin_id")
        ))
        item.setdefault("to_pin_id", _token(
            item.get("to_interface_id") or item.get("target_interface_id") or item.get("target_pin_id")
        ))
        if not _token(item.get("net_id")):
            # Redesign planners frequently describe the exact endpoints and
            # omit only the bookkeeping net name.  Derive a stable local name
            # rather than rejecting an otherwise bounded operation.
            item["net_id"] = f"{_slug(item.get('from_pin_id'), 'source')}_to_{_slug(item.get('to_pin_id'), 'target')}"
        if not _token(item.get("signal_role")):
            explicit = _token(item.get("classification") or item.get("kind")).upper()
            if explicit in {"CONTROL", "GROUND", "POSITIVE"}:
                item["signal_role"] = explicit
    elif kind == "connect_pins_batch":
        item["connections"] = [
            _coerce_patch_suboperation_aliases(
                {**dict(connection), "operation": "connect_pins"},
                working_interfaces=working_interfaces,
            )
            for connection in _list(item.get("connections"))
            if isinstance(connection, Mapping)
        ]
    elif kind == "update_component_property":
        component_id = _token(item.get("component_id"))
        path = _token(item.get("property"))
        patch = item.get("patch") if isinstance(item.get("patch"), Mapping) else None
        if path.startswith("typed_interfaces.") and patch is not None:
            target_interface_id = _token(path.split(".", 1)[1])
            next_interfaces = _apply_typed_interface_patch_alias(
                working_interfaces.get(component_id, []),
                patch,
                targeted_interface_id=target_interface_id,
            )
            item["property"] = "typed_interfaces"
            item["value"] = next_interfaces
            working_interfaces[component_id] = deepcopy(next_interfaces)
        elif path == "typed_interfaces" and "value" not in item and patch is not None:
            next_interfaces = _apply_typed_interface_patch_alias(
                working_interfaces.get(component_id, []),
                patch,
            )
            item["value"] = next_interfaces
            working_interfaces[component_id] = deepcopy(next_interfaces)
        if path == "typed_interfaces" and "value" not in item and isinstance(item.get("update"), Mapping):
            next_interfaces = _apply_typed_interface_update_alias(
                working_interfaces.get(component_id, []),
                item["update"],
            )
            item["value"] = next_interfaces
            working_interfaces[component_id] = deepcopy(next_interfaces)
        item.pop("update", None)
        item.pop("patch", None)
    return item


def _sanitize_architecture_patch_operations(
    raw_operations: Any,
    *,
    architecture: Mapping[str, Any],
    evidence_ids: Sequence[str],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    operations = [deepcopy(dict(item)) for item in _list(raw_operations) if isinstance(item, Mapping)]
    if not operations:
        return [], ["operations_required"]
    if len(operations) > MAX_ARCHITECTURE_PATCH_OPERATIONS:
        return [], ["too_many_patch_operations"]

    components = _component_map(architecture)
    materials = _material_map(architecture)
    connections = _connection_map(architecture)
    interface_by_id, owners = _interface_records(architecture)
    known_component_ids = set(components)
    known_connection_ids = set(connections)
    known_interfaces = dict(interface_by_id)
    known_interface_owners = dict(owners)
    working_interfaces: Dict[str, List[Dict[str, Any]]] = {
        component_id: [deepcopy(dict(item)) for item in _list(component.get("typed_interfaces")) if isinstance(item, Mapping)]
        for component_id, component in components.items()
    }
    sanitized: List[Dict[str, Any]] = []
    errors: List[str] = []

    def register_component(component: Mapping[str, Any]) -> None:
        component_id = _token(component.get("id"))
        if not component_id:
            return
        known_component_ids.add(component_id)
        for interface in _list(component.get("typed_interfaces")):
            if not isinstance(interface, Mapping):
                continue
            interface_id = _token(interface.get("id"))
            if interface_id:
                known_interfaces[interface_id] = dict(interface)
                known_interface_owners[interface_id] = component_id

    for index, raw in enumerate(operations):
        item = _coerce_patch_suboperation_aliases(raw, working_interfaces=working_interfaces)
        kind = _token(item.get("operation"))
        item.setdefault("reason", "Architecture redesign suboperation.")
        if kind not in PATCH_SUBOPERATION_TYPES:
            errors.append(f"operations_{index}_unsupported_operation")
            continue

        if kind == "add_component":
            component = deepcopy(dict(item.get("component") or {}))
            component_id = _token(component.get("id"))
            if not component_id or component_id in known_component_ids:
                errors.append(f"operations_{index}_new_component_id_invalid")
                continue
            # A redesign may introduce a generic block, but it may not make an
            # unsupported procurement or verification claim.
            if not evidence_ids:
                component.pop("exact_part", None)
                component.pop("manufacturer_part_number", None)
                component.pop("part_number", None)
            component["id"] = component_id
            component["verification_status"] = "unverified"
            component.setdefault("source", "model")
            assumptions = [_token(value) for value in _list(component.get("assumptions")) if _token(value)]
            if not assumptions:
                assumptions = ["Conceptual architecture redesign; exact device, ratings, and pinout require verification."]
            component["assumptions"] = assumptions
            uncertainty = [_token(value) for value in _list(component.get("uncertainty")) if _token(value)]
            if not uncertainty:
                uncertainty = ["Selection and interface details are not yet backed by authoritative component evidence."]
            component["uncertainty"] = uncertainty
            item["component"] = component
            register_component(component)

        elif kind in {"replace_component", "update_component_property", "set_component_value"}:
            if kind == "update_component_property" and _token(item.get("target_type")).lower() == "material":
                material_id = _token(item.get("material_id"))
                if material_id not in materials:
                    errors.append(f"operations_{index}_material_not_existing")
                    continue
                path = _token(item.get("property"))
                if not path or path.split(".", 1)[0] not in SAFE_MATERIAL_PROPERTY_ROOTS:
                    errors.append(f"operations_{index}_material_property_not_allowed")
                    continue
                if path == "verification_status" and _token(item.get("value")) in {"verified", "passed"} and not evidence_ids:
                    errors.append(f"operations_{index}_cannot_assert_verified_status")
                    continue
                sanitized.append(item)
                continue
            component_id = _token(item.get("component_id"))
            if component_id not in known_component_ids:
                errors.append(f"operations_{index}_component_not_existing")
                continue
            if kind == "replace_component":
                replacement = deepcopy(dict(item.get("replacement") or {}))
                if not evidence_ids:
                    replacement.pop("exact_part", None)
                    replacement.pop("manufacturer_part_number", None)
                    replacement.pop("part_number", None)
                replacement["id"] = component_id
                replacement["verification_status"] = "unverified"
                replacement.setdefault("source", "model")
                replacement.setdefault("assumptions", ["Replacement topology requires user approval and component verification."])
                item["replacement"] = replacement
                register_component(replacement)
            elif kind == "update_component_property":
                path = _token(item.get("property"))
                if not path or path.split(".", 1)[0] not in SAFE_COMPONENT_PROPERTY_ROOTS:
                    errors.append(f"operations_{index}_component_property_not_allowed")
                    continue
                if path == "verification_status" and _token(item.get("value")) in {"verified", "passed"} and not evidence_ids:
                    errors.append(f"operations_{index}_cannot_assert_verified_status")
                    continue
                if path == "typed_interfaces" and isinstance(item.get("value"), list):
                    working_interfaces[component_id] = deepcopy(item.get("value"))
                    register_component({"id": component_id, "typed_interfaces": item.get("value")})

        elif kind == "connect_pins":
            source_component_id = _token(item.get("from_component_id"))
            target_component_id = _token(item.get("to_component_id"))
            source_pin_id = _token(item.get("from_pin_id"))
            target_pin_id = _token(item.get("to_pin_id"))
            if source_component_id not in known_component_ids or target_component_id not in known_component_ids:
                errors.append(f"operations_{index}_connection_component_not_existing")
                continue
            if source_pin_id not in known_interfaces or known_interface_owners.get(source_pin_id) != source_component_id:
                errors.append(f"operations_{index}_source_pin_not_existing_on_component")
                continue
            if target_pin_id not in known_interfaces or known_interface_owners.get(target_pin_id) != target_component_id:
                errors.append(f"operations_{index}_target_pin_not_existing_on_component")
                continue

        elif kind == "connect_pins_batch":
            nested_connections = [deepcopy(dict(value)) for value in _list(item.get("connections")) if isinstance(value, Mapping)]
            if not nested_connections:
                errors.append(f"operations_{index}_connections_required")
                continue
            valid_nested = []
            for nested_index, connection in enumerate(nested_connections):
                source_component_id = _token(connection.get("from_component_id"))
                target_component_id = _token(connection.get("to_component_id"))
                source_pin_id = _token(connection.get("from_pin_id"))
                target_pin_id = _token(connection.get("to_pin_id"))
                if source_component_id not in known_component_ids or target_component_id not in known_component_ids:
                    errors.append(f"operations_{index}_connections_{nested_index}_component_not_existing")
                    continue
                if source_pin_id not in known_interfaces or known_interface_owners.get(source_pin_id) != source_component_id:
                    errors.append(f"operations_{index}_connections_{nested_index}_source_pin_invalid")
                    continue
                if target_pin_id not in known_interfaces or known_interface_owners.get(target_pin_id) != target_component_id:
                    errors.append(f"operations_{index}_connections_{nested_index}_target_pin_invalid")
                    continue
                valid_nested.append(connection)
            item["connections"] = valid_nested
            if not valid_nested:
                continue

        elif kind == "disconnect_net":
            ids = list(dict.fromkeys([
                _token(item.get("connection_id")),
                *(_token(value) for value in _list(item.get("connection_ids"))),
            ]))
            ids = [value for value in ids if value]
            unknown = [value for value in ids if value not in known_connection_ids]
            if unknown:
                errors.append(f"operations_{index}_connections_not_existing:" + ",".join(unknown))
                continue
            net_id = _token(item.get("net_id"))
            if net_id and not any(_token(value.get("net_id") or value.get("bus_id")) == net_id for value in connections.values()):
                errors.append(f"operations_{index}_net_not_existing")
                continue

        elif kind == "add_support_network":
            support_components = [deepcopy(dict(value)) for value in _list(item.get("components")) if isinstance(value, Mapping)]
            support_connections = [deepcopy(dict(value)) for value in _list(item.get("connections")) if isinstance(value, Mapping)]
            new_ids = {_token(value.get("id")) for value in support_components}
            if not new_ids or "" in new_ids or new_ids & known_component_ids:
                errors.append(f"operations_{index}_support_component_ids_invalid")
                continue
            for component in support_components:
                component["verification_status"] = "unverified"
                component.setdefault("source", "model")
                component.setdefault("assumptions", ["Support network selection and values require verification."])
                if not evidence_ids:
                    component.pop("exact_part", None)
                    component.pop("part_number", None)
                register_component(component)
            if any(_token(value.get("from")) not in known_component_ids or _token(value.get("to")) not in known_component_ids for value in support_connections):
                errors.append(f"operations_{index}_support_connection_endpoint_invalid")
                continue
            item["components"] = support_components
            item["connections"] = support_connections

        sanitized.append(item)

    return sanitized, errors


def _sanitize_llm_operation(
    raw_operation: Any,
    *,
    issue: Mapping[str, Any],
    architecture: Mapping[str, Any],
    revision: int,
    evidence_records: Sequence[Mapping[str, Any]],
) -> Tuple[Dict[str, Any] | None, List[str]]:
    if not isinstance(raw_operation, Mapping):
        return None, ["operation_not_object"]
    operation = deepcopy(dict(raw_operation))
    kind = _token(operation.get("operation") or operation.get("op"))
    issue_id = _token(issue.get("issue_id") or _issue_id(issue))
    rule_id = _token(issue.get("rule_id") or issue.get("code") or "AUDITOR.ISSUE")
    supplied_evidence = {_token(record.get("evidence_id")) for record in evidence_records}
    evidence_ids = [_token(value) for value in _list(operation.get("evidence_ids")) if _token(value)]
    if any(value not in supplied_evidence for value in evidence_ids):
        return None, ["unknown_evidence_id"]
    issue_category = _token(issue.get("category")) or "requires_user_decision"
    patch_errors: List[str] = []
    if kind == "architecture_patch":
        patch_operations, patch_errors = _sanitize_architecture_patch_operations(
            operation.get("operations"),
            architecture=architecture,
            evidence_ids=evidence_ids,
        )
        operation["operations"] = patch_operations
        operation["decision_summary"] = _token(operation.get("decision_summary") or operation.get("summary"))
    # Exact topology cleanup does not need datasheet evidence merely because the
    # original validator issue was classified as lookup-dependent. The model is
    # only selecting existing connection IDs to remove; explicit user approval
    # is the authority for that bounded design decision.
    exact_disconnect_ids = [
        _token(value)
        for value in _list(operation.get("connection_ids"))
        if _token(value)
    ]
    if (
        kind == "disconnect_net"
        and not evidence_ids
        and (_token(operation.get("connection_id")) or exact_disconnect_ids)
        and issue_category == "repairable_after_lookup"
    ):
        issue_category = "requires_user_decision"

    operation.update({
        "operation_id": _token(operation.get("operation_id")) or _operation_id("llm", issue_id, kind, revision),
        "operation": kind,
        "reason": _token(operation.get("reason")) or "Bounded model proposal for the normalized auditor issue.",
        "rule_ids": list(dict.fromkeys([rule_id, *(_token(value) for value in _list(operation.get("rule_ids")) if _token(value))])),
        "evidence_ids": evidence_ids,
        "expected_design_revision": revision,
        "confidence": min(max(float(operation.get("confidence") or 0.5), 0.0), 1.0),
        "approval_required": True,
        "expected_result": deepcopy(dict(operation.get("expected_result") or {"issue_id": issue_id, "revalidate": True})),
        "issue_id": issue_id,
        "issue_category": issue_category,
        "proposal_source": "bounded_llm",
    })
    errors = [*patch_errors, *validate_operation(operation)]
    if errors:
        return None, errors

    components = _component_map(architecture)
    connections = _connection_map(architecture)
    interfaces, owners = _interface_records(architecture)
    if kind in {"replace_component", "update_component_property", "set_component_value"}:
        if kind == "update_component_property" and _token(operation.get("target_type")).lower() == "material":
            if _token(operation.get("material_id")) not in _material_map(architecture):
                errors.append("material_not_existing")
        elif _token(operation.get("component_id")) not in components:
            errors.append("component_not_existing")
    if kind == "connect_pins":
        source_component = _token(operation.get("from_component_id"))
        target_component = _token(operation.get("to_component_id"))
        source_pin = _token(operation.get("from_pin_id"))
        target_pin = _token(operation.get("to_pin_id"))
        if source_component not in components or target_component not in components:
            errors.append("connection_component_not_existing")
        if source_pin not in interfaces or owners.get(source_pin) != source_component:
            errors.append("source_pin_not_existing_on_component")
        if target_pin not in interfaces or owners.get(target_pin) != target_component:
            errors.append("target_pin_not_existing_on_component")
    if kind == "disconnect_net":
        connection_id = _token(operation.get("connection_id"))
        connection_ids = list(dict.fromkeys(
            _token(value) for value in _list(operation.get("connection_ids")) if _token(value)
        ))
        net_id = _token(operation.get("net_id"))
        if connection_id and connection_id not in connections:
            errors.append("connection_not_existing")
        unknown_connection_ids = [value for value in connection_ids if value not in connections]
        if unknown_connection_ids:
            errors.append("connections_not_existing:" + ",".join(unknown_connection_ids))
        if net_id and not any(_token(item.get("net_id") or item.get("bus_id")) == net_id for item in connections.values()):
            errors.append("net_not_existing")
    if kind == "attach_evidence":
        target_id = _token(operation.get("target_id"))
        if target_id not in components and target_id not in connections and not any(_token(item.get("id")) == target_id for item in _list(architecture.get("materials")) if isinstance(item, Mapping)):
            errors.append("evidence_target_not_existing")
    if kind == "add_component":
        component = operation.get("component") if isinstance(operation.get("component"), Mapping) else {}
        if _token(component.get("id")) in components:
            errors.append("new_component_id_already_exists")
        if not evidence_ids:
            errors.append("llm_add_component_requires_evidence")
    if kind == "add_support_network":
        new_ids = {_token(item.get("id")) for item in _list(operation.get("components")) if isinstance(item, Mapping)}
        if "" in new_ids or new_ids & set(components):
            errors.append("support_component_ids_invalid")
        allowed_ids = set(components) | new_ids
        for connection in _list(operation.get("connections")):
            if not isinstance(connection, Mapping) or _token(connection.get("from")) not in allowed_ids or _token(connection.get("to")) not in allowed_ids:
                errors.append("support_connection_endpoint_invalid")
                break
        if _token(issue.get("category")) == "repairable_after_lookup" and not evidence_ids:
            errors.append("evidence_required_for_support_network")
    return (operation if not errors else None), errors


def propose_bounded_llm_operation(
    architecture: Mapping[str, Any],
    issue: Mapping[str, Any],
    *,
    design_revision: int,
    existing_evidence: Iterable[Any] | None = None,
    repair_context: str = "",
    related_issues: Sequence[Mapping[str, Any]] | None = None,
) -> Dict[str, Any]:
    revision = _revision(design_revision, 1)
    canonical = run_electronic_engine(architecture)["architecture"]
    evidence_records = collect_evidence_records(canonical, existing_evidence)
    cluster = [issue, *[item for item in (related_issues or []) if isinstance(item, Mapping) and item is not issue]]
    planner_issue = _cluster_planner_issue(cluster)
    graph_slice = _relevant_graph_slice(issue, canonical, related_issues=cluster[1:])
    evidence_ids = {
        _token(value)
        for member in cluster
        for value in _list(member.get("evidence_ids"))
        if _token(value)
    }
    owner_ids = set(planner_issue.get("subject_ids") or [])
    evidence_slice = [
        record for record in evidence_records
        if _token(record.get("evidence_id")) in evidence_ids
        or _token(record.get("owner_id")) in owner_ids
    ][:24]
    prompt = "\n\n".join([
        AUDITOR_OPERATION_PROPOSAL_CONTRACT.strip(),
        "ROOT-CAUSE REPAIR CLUSTER:\n" + json.dumps(planner_issue, sort_keys=True, default=str),
        "RELEVANT LOCAL GRAPH SLICE:\n" + json.dumps(graph_slice, sort_keys=True, default=str),
        "AVAILABLE EVIDENCE:\n" + json.dumps(evidence_slice, sort_keys=True, default=str),
        "REPAIR REQUEST AND PRIOR ANALYSIS:\n" + (_token(repair_context)[:8000] or "No additional context supplied."),
        "TRANSACTION REQUIREMENT:\nThe returned patch must resolve every finding in the repair cluster as one atomic transaction. A partial repair will be rolled back.",
        f"CURRENT DESIGN REVISION: {revision}",
    ])
    raw_text = call_llm_json(
        prompt,
        temperature=0,
        max_tokens=int(os.getenv("AUDITOR_PROPOSAL_MAX_TOKENS", "7000")),
        purpose="auditor_operation_proposal",
    )
    parsed = parse_json_from_llm(raw_text)
    raw_operation = parsed.get("operation") if isinstance(parsed, Mapping) else None
    operation, errors = _sanitize_llm_operation(
        raw_operation,
        issue=issue,
        architecture=canonical,
        revision=revision,
        evidence_records=evidence_records,
    )
    return {
        "operation": operation,
        "reason": _token(parsed.get("reason")) if isinstance(parsed, Mapping) else "",
        "rejected_reasons": errors,
        "graph_slice": graph_slice,
        "evidence_ids": [_token(item.get("evidence_id")) for item in evidence_slice],
    }


def _path_set(
    target: MutableMapping[str, Any],
    path: str,
    value: Any,
    *,
    allowed_roots: set[str] | None = None,
) -> None:
    parts = [part for part in path.split(".") if part]
    roots = allowed_roots or SAFE_COMPONENT_PROPERTY_ROOTS
    if not parts or parts[0] not in roots:
        raise ValueError("property is not allowed")
    current: MutableMapping[str, Any] = target
    for part in parts[:-1]:
        nested = current.get(part)
        if not isinstance(nested, MutableMapping):
            nested = {}
            current[part] = nested
        current = nested
    current[parts[-1]] = deepcopy(value)


def _new_connection_id(architecture: Mapping[str, Any], basis: str) -> str:
    used = set(_connection_map(architecture))
    base = _slug(basis, "auditor_connection")
    candidate = base
    index = 2
    while candidate in used:
        candidate = f"{base}_{index}"
        index += 1
    return candidate


def _merge_recovery_records(
    current: Sequence[Any],
    candidate: Sequence[Any],
    *,
    id_fields: Sequence[str],
) -> List[Any]:
    """Merge durable user-owned records without duplicating stable IDs."""
    merged: List[Any] = []
    positions: Dict[str, int] = {}
    for raw in [*current, *candidate]:
        if not isinstance(raw, Mapping):
            if raw not in merged:
                merged.append(deepcopy(raw))
            continue
        item = deepcopy(dict(raw))
        identity = next((_token(item.get(field)) for field in id_fields if _token(item.get(field))), "")
        if identity and identity in positions:
            merged[positions[identity]].update(item)
            continue
        if identity:
            positions[identity] = len(merged)
        merged.append(item)
    return merged


def _preserve_recovery_state(
    current: Mapping[str, Any],
    candidate: MutableMapping[str, Any],
    *,
    operation: Mapping[str, Any],
) -> MutableMapping[str, Any]:
    """Carry forward requirements, evidence, and audit history into a recovery candidate.

    The replacement graph may intentionally retire components, but it must not
    erase user decisions, uploaded evidence, test history, or the requirements
    contract that caused the recovery to be generated.
    """
    for key in (
        "planning_contract",
        "project_id",
        "workspace_id",
        "project_key",
        "requirements",
        "requirement_traceability",
        "traceability",
        "user_decisions",
        "auditor_dismissals",
        "build_time_tests",
        "test_results",
        "attachments",
        "uploaded_documents",
        "system_patch_history",
        "change_history",
    ):
        if key in current and key not in candidate:
            candidate[key] = deepcopy(current[key])

    merge_specs = {
        "auditor_operation_history": ("operation_id", "id"),
        "auditor_run_history": ("auditor_run_id", "id"),
        "evidence_records": ("evidence_id", "id"),
        "attachments": ("attachment_id", "id", "sha256"),
        "uploaded_documents": ("attachment_id", "id", "sha256"),
        "build_time_tests": ("test_id", "id"),
        "test_results": ("test_id", "id"),
        "user_decisions": ("decision_id", "id"),
    }
    for key, id_fields in merge_specs.items():
        old_values = _list(current.get(key))
        new_values = _list(candidate.get(key))
        if old_values or new_values:
            candidate[key] = _merge_recovery_records(old_values, new_values, id_fields=id_fields)

    current_components = _component_map(current)
    candidate_components = _component_map(candidate)
    evidence_keys = (
        "evidence",
        "attached_evidence",
        "documentation",
        "procurement",
        "source_references",
    )
    for component_id, new_component in candidate_components.items():
        old_component = current_components.get(component_id)
        if not old_component:
            continue
        for key in evidence_keys:
            if key in old_component and key not in new_component:
                new_component[key] = deepcopy(old_component[key])

    archive = [item for item in _list(candidate.get("recovery_evidence_archive")) if isinstance(item, Mapping)]
    archived_ids = {_token(item.get("component_id")) for item in archive}
    for component_id, old_component in current_components.items():
        if component_id in candidate_components or component_id in archived_ids:
            continue
        retained = {key: deepcopy(old_component[key]) for key in evidence_keys if key in old_component}
        if retained:
            archive.append({
                "component_id": component_id,
                "component_label": _token(old_component.get("label") or old_component.get("name")),
                "retired_by_operation_id": _token(operation.get("operation_id")),
                "retired_at": _utc_now(),
                **retained,
            })
    if archive:
        candidate["recovery_evidence_archive"] = archive[-200:]

    candidate["architecture_recovery"] = {
        "operation_id": _token(operation.get("operation_id")),
        "base_fingerprint": _token(operation.get("base_fingerprint")),
        "candidate_digest": _token(operation.get("candidate_digest")),
        "reason": _token(operation.get("reason")),
        "recovered_at": _utc_now(),
        "approval_required": True,
    }
    return candidate


def _apply_operation_mutation(
    architecture: MutableMapping[str, Any], operation: Mapping[str, Any]
) -> Tuple[MutableMapping[str, Any], str]:
    kind = _token(operation.get("operation"))
    components = architecture.setdefault("components", [])
    connections = architecture.setdefault("connections", [])
    component_by_id = _component_map(architecture)
    interface_by_id, owners = _interface_records(architecture)

    if kind == "replace_architecture_snapshot":
        candidate_raw = operation.get("candidate_architecture")
        if not isinstance(candidate_raw, Mapping):
            raise ValueError("recovery candidate architecture is missing")
        candidate_digest = _token(operation.get("candidate_digest"))
        if not candidate_digest or _stable_json_hash(candidate_raw) != candidate_digest:
            raise ValueError("recovery candidate digest does not match the approved snapshot")
        current_fingerprint = _token(run_electronic_engine(architecture).get("graph_fingerprint"))
        if current_fingerprint != _token(operation.get("base_fingerprint")):
            raise ValueError("architecture changed after recovery planning; generate a new recovery candidate")

        candidate = deepcopy(dict(candidate_raw))
        _preserve_recovery_state(architecture, candidate, operation=operation)
        current_revision = _revision(architecture.get("architecture_revision"), 1)
        candidate["architecture_revision"] = current_revision
        if isinstance(candidate.get("system_model"), MutableMapping):
            candidate["system_model"]["revision"] = current_revision
        architecture.clear()
        architecture.update(candidate)
        return architecture, "Replaced the invalid architecture with the approved validator-proven recovery snapshot."

    if kind == "architecture_patch":
        requested = [item for item in _list(operation.get("operations")) if isinstance(item, Mapping)]
        if not requested:
            raise ValueError("architecture patch operation list is empty")
        explanations: List[str] = []
        for index, item in enumerate(requested):
            nested = deepcopy(dict(item))
            nested["operation"] = _token(nested.get("operation") or nested.get("op"))
            nested["operation_id"] = f"{_token(operation.get('operation_id'))}_{index + 1}"
            nested.setdefault("reason", _token(operation.get("reason")))
            architecture, explanation = _apply_operation_mutation(architecture, nested)
            explanations.append(explanation)
        return architecture, " ".join(explanations)

    if kind == "add_component":
        component = deepcopy(dict(operation["component"]))
        component_id = _token(component.get("id"))
        if not component_id or component_id in component_by_id:
            raise ValueError("component id is missing or already exists")
        components.append(component)
        if isinstance(operation.get("material"), Mapping):
            materials = architecture.setdefault("materials", [])
            material = deepcopy(dict(operation["material"]))
            if _token(material.get("id")) and all(_token(item.get("id")) != _token(material.get("id")) for item in materials if isinstance(item, Mapping)):
                materials.append(material)
        return architecture, f"Added component {component_id}."

    if kind == "replace_component":
        component_id = _token(operation.get("component_id"))
        existing = component_by_id.get(component_id)
        if not existing:
            raise ValueError("component does not exist")
        replacement_patch = deepcopy(dict(operation["replacement"]))
        replacement = deepcopy(dict(existing))
        replacement.update(replacement_patch)
        replacement["id"] = component_id
        index = components.index(existing)
        components[index] = replacement
        return architecture, f"Replaced component {component_id} while preserving its stable ID and unrelated metadata."

    if kind == "update_component_property":
        if _token(operation.get("target_type")).lower() == "material":
            material_id = _token(operation.get("material_id"))
            material = _material_map(architecture).get(material_id)
            if not material:
                raise ValueError("material does not exist")
            path = _token(operation.get("property"))
            if path.split(".", 1)[0] not in SAFE_MATERIAL_PROPERTY_ROOTS:
                raise ValueError("material property is not allowed")
            _path_set(
                material,
                path,
                operation.get("value"),
                allowed_roots=SAFE_MATERIAL_PROPERTY_ROOTS,
            )
            return architecture, f"Updated material {material_id}.{path}."
        component_id = _token(operation.get("component_id"))
        component = component_by_id.get(component_id)
        if not component:
            raise ValueError("component does not exist")
        path = _token(operation.get("property"))
        _path_set(component, path, operation.get("value"))
        return architecture, f"Updated {component_id}.{path}."

    if kind == "connect_pins":
        source_component_id = _token(operation.get("from_component_id"))
        target_component_id = _token(operation.get("to_component_id"))
        source_pin_id = _token(operation.get("from_pin_id"))
        target_pin_id = _token(operation.get("to_pin_id"))
        if source_component_id not in component_by_id or target_component_id not in component_by_id:
            raise ValueError("connection component does not exist")
        if source_pin_id not in interface_by_id or owners.get(source_pin_id) != source_component_id:
            raise ValueError("source pin does not belong to source component")
        if target_pin_id not in interface_by_id or owners.get(target_pin_id) != target_component_id:
            raise ValueError("target pin does not belong to target component")
        if _existing_connection_between(architecture, source_pin_id, target_pin_id):
            return architecture, "Connection already exists; no duplicate was added."
        role = _token(operation.get("signal_role")).upper()
        source_interface = interface_by_id[source_pin_id]
        target_interface = interface_by_id[target_pin_id]
        source_kind = _token(source_interface.get("interface_kind")).lower()
        target_kind = _token(target_interface.get("interface_kind")).lower()
        explicit_classification = _token(operation.get("classification") or operation.get("kind")).lower()
        if role == "GROUND" or source_kind == target_kind == "ground" or explicit_classification == "ground":
            classification = "ground"
            wire_kind = "power"
            edge_kind = "resource"
            direction = "output"
        elif role == "POSITIVE" or {source_kind, target_kind} <= {"power_source", "power_input"} or explicit_classification in {"positive", "positive_power", "power"}:
            classification = "positive_power"
            wire_kind = "power"
            edge_kind = "resource"
            direction = "output"
        elif role in {"CONTROL", "SAFETY_ENABLE"} or "control" in {source_kind, target_kind} or explicit_classification == "control":
            classification = "control"
            wire_kind = "signal"
            edge_kind = "control"
            direction = "output"
        elif explicit_classification == "signal":
            classification = "signal"
            wire_kind = "signal"
            edge_kind = "signal"
            direction = "output"
        else:
            classification = "data"
            wire_kind = "data"
            edge_kind = "data"
            direction = "bidirectional"
        connection_id = _token(operation.get("connection_id")) or _new_connection_id(
            architecture, f"auditor_{source_component_id}_{target_component_id}_{role or operation.get('net_id')}"
        )
        connection = {
            "id": connection_id,
            "from": source_component_id,
            "to": target_component_id,
            "source_component_id": source_component_id,
            "target_component_id": target_component_id,
            "from_interface_id": source_pin_id,
            "to_interface_id": target_pin_id,
            "source_interface_id": source_pin_id,
            "target_interface_id": target_pin_id,
            "from_pin": _token(operation.get("from_pin")) or _token(source_interface.get("pin") or source_interface.get("name")) or source_pin_id,
            "to_pin": _token(operation.get("to_pin")) or _token(target_interface.get("pin") or target_interface.get("name")) or target_pin_id,
            "net_id": _token(operation.get("net_id")),
            "bus_id": _token(operation.get("net_id")),
            "label": _token(operation.get("label")) or (role or _token(operation.get("net_id"))),
            "interface": _token(operation.get("protocol")) or role,
            "protocol": _token(operation.get("protocol")),
            "signal_roles": [role] if role else [],
            "signal_role": role,
            "classification": classification,
            "connection_kind": classification,
            "kind": edge_kind,
            "primary_kind": edge_kind,
            "wire_kind": wire_kind,
            "direction": direction,
            "compatibility_status": "unverified",
            "reason": _token(operation.get("reason")),
            "auditor_operation_id": _token(operation.get("operation_id")),
        }
        connections.append(connection)
        return architecture, f"Connected {source_component_id}:{source_pin_id} to {target_component_id}:{target_pin_id}."

    if kind == "connect_pins_batch":
        requested = [item for item in _list(operation.get("connections")) if isinstance(item, Mapping)]
        if not requested:
            raise ValueError("batch connection list is empty")
        explanations: List[str] = []
        for index, item in enumerate(requested):
            nested = {
                **deepcopy(dict(operation)),
                **deepcopy(dict(item)),
                "operation": "connect_pins",
                "operation_id": f"{_token(operation.get('operation_id'))}_{index + 1}",
            }
            nested.pop("connections", None)
            architecture, explanation = _apply_operation_mutation(architecture, nested)
            explanations.append(explanation)
        return architecture, " ".join(explanations)

    if kind == "disconnect_net":
        connection_id = _token(operation.get("connection_id"))
        connection_ids = list(dict.fromkeys([
            connection_id,
            *(_token(value) for value in _list(operation.get("connection_ids"))),
        ]))
        connection_ids = [value for value in connection_ids if value]
        net_id = _token(operation.get("net_id"))
        matches = [
            connection for connection in connections
            if isinstance(connection, Mapping)
            and (
                (_token(connection.get("id")) in connection_ids)
                or (net_id and _token(connection.get("net_id")) == net_id)
            )
        ]
        if not matches:
            raise ValueError("connection or net does not exist")
        if operation.get("preserve_relationship"):
            relationship_classification = _token(operation.get("relationship_classification") or "rf").lower()
            if relationship_classification not in {"rf", "mechanical"}:
                raise ValueError("unsupported preserved relationship classification")
            for connection in matches:
                if relationship_classification == "mechanical":
                    connection.update({
                        "nonconductive_relationship": True,
                        "classification": "mechanical",
                        "connection_kind": "mechanical",
                        "kind": "mechanical",
                        "primary_kind": "mechanical",
                        "wire_kind": "mechanical",
                        "wire_class": "mechanical",
                        "protocol": "",
                        "conductive": False,
                        "power_conductors": [],
                        "net_id": "",
                        "bus_id": "",
                        "compatibility_status": "compatible",
                        "reason": "Reclassified from an electrical wire to a mechanical relationship.",
                    })
                else:
                    connection.update({
                        "nonconductive_relationship": True,
                        "classification": "rf",
                        "connection_kind": "rf",
                        "kind": "data",
                        "primary_kind": "data",
                        "wire_kind": "data",
                        "protocol": "rf",
                        "conductive": False,
                        "net_id": "",
                        "bus_id": "",
                        "compatibility_status": "unverified",
                    })
            return architecture, f"Converted {len(matches)} conductive edge(s) into nonconductive {relationship_classification} relationships."
        architecture["connections"] = [connection for connection in connections if connection not in matches]
        return architecture, f"Removed {len(matches)} connection(s)."

    if kind == "add_support_network":
        new_components = [deepcopy(dict(item)) for item in _list(operation.get("components")) if isinstance(item, Mapping)]
        new_connections = [deepcopy(dict(item)) for item in _list(operation.get("connections")) if isinstance(item, Mapping)]
        existing_ids = set(component_by_id)
        for component in new_components:
            component_id = _token(component.get("id"))
            if not component_id or component_id in existing_ids:
                raise ValueError("support component id is missing or already exists")
            existing_ids.add(component_id)
            component["support_component"] = True
            component["auditor_operation_id"] = _token(operation.get("operation_id"))
            components.append(component)
        # Normalize once to establish interface ownership before validating support connections.
        preview = normalize_electronic_architecture(architecture)
        preview_components = _component_map(preview)
        preview_interfaces, preview_owners = _interface_records(preview)
        for connection in new_connections:
            source = _token(connection.get("from") or connection.get("source_component_id"))
            target = _token(connection.get("to") or connection.get("target_component_id"))
            if source not in preview_components or target not in preview_components:
                raise ValueError("support connection endpoint does not exist")
            source_interface = _token(connection.get("from_interface_id") or connection.get("source_interface_id"))
            target_interface = _token(connection.get("to_interface_id") or connection.get("target_interface_id"))
            if source_interface and preview_owners.get(source_interface) != source:
                raise ValueError("support source interface does not belong to endpoint")
            if target_interface and preview_owners.get(target_interface) != target:
                raise ValueError("support target interface does not belong to endpoint")
            connection.setdefault("id", _new_connection_id(architecture, f"support_{source}_{target}"))
            connection["auditor_operation_id"] = _token(operation.get("operation_id"))
            connections.append(connection)
        return architecture, f"Added a structured support network with {len(new_components)} component(s) and {len(new_connections)} connection(s)."

    if kind == "set_component_value":
        component_id = _token(operation.get("component_id"))
        component = component_by_id.get(component_id)
        if not component:
            raise ValueError("component does not exist")
        component["value"] = deepcopy(operation.get("value"))
        component["exact_value"] = deepcopy(operation.get("value"))
        component["value_status"] = _token(operation.get("value_status")) or "verified"
        return architecture, f"Set {component_id} value to {operation.get('value')}."

    if kind == "attach_evidence":
        target_id = _token(operation.get("target_id"))
        target_type = _token(operation.get("target_type")).lower() or "component"
        target = None
        if target_type == "component":
            target = component_by_id.get(target_id)
        elif target_type == "material":
            target = next((item for item in _list(architecture.get("materials")) if isinstance(item, MutableMapping) and _token(item.get("id")) == target_id), None)
        elif target_type == "connection":
            target = _connection_map(architecture).get(target_id)
        if target is None:
            raise ValueError("evidence target does not exist")
        evidence = deepcopy(dict(operation.get("evidence") or {}))
        evidence_id = _token(evidence.get("evidence_id") or evidence.get("id")) or _operation_id("evidence", target_id, operation.get("operation_id"))
        evidence["evidence_id"] = evidence_id
        attached = target.setdefault("attached_evidence", [])
        if not any(_token(item.get("evidence_id")) == evidence_id for item in attached if isinstance(item, Mapping)):
            attached.append(evidence)
        return architecture, f"Attached evidence {evidence_id} to {target_type} {target_id}."

    if kind == "mark_requires_build_test":
        test = deepcopy(dict(operation.get("test") or {}))
        test_id = _token(test.get("id")) or _operation_id("build_test", operation.get("issue_id"), operation.get("operation_id"))
        test.update({
            "id": test_id,
            "status": _token(test.get("status")) or "pending",
            "source": "maverick_auditor",
            "issue_id": _token(operation.get("issue_id")),
            "auditor_operation_id": _token(operation.get("operation_id")),
        })
        tests = architecture.setdefault("build_time_tests", [])
        if not any(_token(item.get("id")) == test_id for item in tests if isinstance(item, Mapping)):
            tests.append(test)
        return architecture, f"Added build-time verification requirement {test_id}."

    if kind == "dismiss_issue":
        dismissal = {
            "issue_id": _token(operation.get("issue_id")),
            "rule_ids": deepcopy(_list(operation.get("rule_ids"))),
            "explanation": _token(operation.get("explanation")),
            "evidence_ids": deepcopy(_list(operation.get("evidence_ids"))),
            "design_revision": _revision(operation.get("expected_design_revision")),
            "dismissed_at": _utc_now(),
            "auditor_operation_id": _token(operation.get("operation_id")),
        }
        dismissals = architecture.setdefault("auditor_dismissals", [])
        dismissals[:] = [item for item in dismissals if not (isinstance(item, Mapping) and _token(item.get("issue_id")) == dismissal["issue_id"] and _revision(item.get("design_revision"), -1) == dismissal["design_revision"])]
        dismissals.append(dismissal)
        return architecture, f"Dismissed {dismissal['issue_id']} for revision {dismissal['design_revision']} only."

    raise ValueError("unsupported operation")


def _engine_issues(engine: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    return [item for item in _list(engine.get("issues")) if isinstance(item, Mapping)]


def _issue_matches_target(candidate: Mapping[str, Any], target: Mapping[str, Any]) -> bool:
    target_rule = _token(target.get("rule_id") or target.get("code") or target.get("id")).upper()
    candidate_rule = _token(candidate.get("rule_id") or candidate.get("code") or candidate.get("id")).upper()
    if target_rule and candidate_rule != target_rule:
        return False
    target_subject = _token(target.get("subject_id") or target.get("subjectId"))
    candidate_subject = _token(candidate.get("subject_id") or candidate.get("subjectId"))
    if target_subject and candidate_subject and target_subject != candidate_subject:
        return False
    return bool(target_rule or target_subject)


def _target_issue_remains(engine: Mapping[str, Any], target: Mapping[str, Any] | None) -> bool:
    if not isinstance(target, Mapping):
        return False
    if any(_issue_matches_target(candidate, target) for candidate in _engine_issues(engine)):
        return True
    rule = _token(target.get("rule_id") or target.get("code") or target.get("id")).upper()
    if rule == "BOM.UNRESOLVED_CHOICE" or "unresolved bom choice" in _token(target.get("message")).lower():
        architecture = engine.get("architecture") if isinstance(engine.get("architecture"), Mapping) else {}
        material_id = _bom_choice_material_id(target, architecture)
        material = _material_map(architecture).get(material_id)
        return bool(material and _bom_choice_state(material)["unresolved"])
    return False




def _target_issue_list(
    target_issue: Mapping[str, Any] | None,
    target_issues: Sequence[Mapping[str, Any]] | None,
) -> List[Mapping[str, Any]]:
    targets = [item for item in (target_issues or []) if isinstance(item, Mapping)]
    if not targets and isinstance(target_issue, Mapping):
        targets = [target_issue]
    unique: List[Mapping[str, Any]] = []
    seen: set[Tuple[str, str]] = set()
    for item in targets:
        key = (
            _token(item.get("rule_id") or item.get("code") or item.get("id")).upper(),
            _token(item.get("subject_id") or item.get("subjectId")),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _remaining_target_issues(
    engine: Mapping[str, Any],
    target_issue: Mapping[str, Any] | None,
    target_issues: Sequence[Mapping[str, Any]] | None,
) -> List[Mapping[str, Any]]:
    return [
        item for item in _target_issue_list(target_issue, target_issues)
        if _target_issue_remains(engine, item)
    ]

def _compact_preview_diff_value(value: Any) -> Any:
    if isinstance(value, list):
        identities = []
        for item in value[:16]:
            if isinstance(item, Mapping):
                identities.append(_token(item.get("id") or item.get("operation_id") or item.get("issue_id")) or "object")
            else:
                identities.append(_token(item)[:80])
        return {"kind": "list", "count": len(value), "sample_ids": identities}
    if isinstance(value, Mapping):
        serialized = json.dumps(value, ensure_ascii=False, default=str)
        if len(serialized) > 1600:
            return {"kind": "object", "keys": list(value.keys())[:30]}
        return deepcopy(dict(value))
    if isinstance(value, str) and len(value) > 800:
        return value[:797] + "..."
    return deepcopy(value)


def _compact_preview_diff(changes: Iterable[Any]) -> List[Dict[str, Any]]:
    output: List[Dict[str, Any]] = []
    for item in list(changes)[:60]:
        if not isinstance(item, Mapping):
            continue
        output.append({
            "path": _token(item.get("path")),
            "change": _token(item.get("change")),
            "before": _compact_preview_diff_value(item.get("before")),
            "after": _compact_preview_diff_value(item.get("after")),
        })
    return output


def _operation_effectiveness_preview(
    architecture: Mapping[str, Any],
    operation: Mapping[str, Any],
    issue: Mapping[str, Any],
    *,
    revision: int,
    evidence_records: Iterable[Any] | None = None,
    target_issues: Sequence[Mapping[str, Any]] | None = None,
) -> Dict[str, Any]:
    """Dry-run one proposal and require it to remove the selected issue.

    The preview executes against a deep copy through the same transactional
    executor used for application. Nothing is persisted. An operation is never
    offered as a repair when the target rule/subject is still present afterward.
    """
    category = _token(operation.get("issue_category") or issue.get("category")) or "automatically_repairable"
    result = execute_operation(
        architecture,
        operation,
        design_revision=revision,
        issue_category=category,
        available_evidence=evidence_records or [],
        user_approved=True,
        target_issue=issue,
        target_issues=target_issues,
        require_issue_resolution=True,
    )
    before_counts = _validation_counts(result.get("validation_before") or {})
    after_counts = _validation_counts(result.get("validation_after") or {})
    return {
        "effective": bool(result.get("committed")) and not _remaining_target_issues(
            result.get("validation_after") or {}, issue, target_issues
        ),
        "target_issue_count": len(_target_issue_list(issue, target_issues)),
        "reason": _token(result.get("reason")),
        "rejected": bool(result.get("rejected")),
        "before_counts": before_counts,
        "after_counts": after_counts,
        "comparison": deepcopy(dict(result.get("comparison") or {})),
        "diff": _compact_preview_diff(_list(result.get("diff"))),
    }



def propose_architecture_redesign_options(
    architecture: Mapping[str, Any],
    issue: Mapping[str, Any],
    *,
    design_revision: int,
    existing_evidence: Iterable[Any] | None = None,
    repair_failures: Sequence[str] | None = None,
    user_request: str = "",
    document_context: str = "",
) -> Dict[str, Any]:
    """Ask the model for bounded redesign choices and prove each one in a dry-run.

    This is deliberately downstream of deterministic and focused single-edit
    repair. The LLM reasons about local architecture changes, while the
    transaction executor and validator remain authoritative. Options that do
    not remove the exact selected issue are discarded before reaching the UI.
    """
    revision = _revision(design_revision, 1)
    canonical = run_electronic_engine(architecture)["architecture"]
    evidence_records = collect_evidence_records(canonical, existing_evidence)
    graph_slice = _relevant_graph_slice(issue, canonical)
    issue_subjects = {
        _token(issue.get("subject_id")),
        *(_token(value) for value in _list(issue.get("subject_ids"))),
    }
    evidence_slice = [
        {
            "evidence_id": _token(record.get("evidence_id")),
            "source_type": _token(record.get("source_type")),
            "title": _token(record.get("title")),
            "owner_id": _token(record.get("owner_id")),
            "verified": bool(record.get("verified")),
            "summary": _token(record.get("summary"))[:1800],
        }
        for record in evidence_records
        if _token(record.get("owner_id")) in issue_subjects
        or _token(record.get("evidence_id")) in {
            _token(value) for value in _list(issue.get("evidence_ids")) if _token(value)
        }
    ]
    prompt_payload = {
        "user_request": _token(user_request)[:5000],
        "current_design_revision": revision,
        "normalized_blocker": deepcopy(dict(issue)),
        "relevant_graph_slice": graph_slice,
        "available_evidence": evidence_slice,
        "uploaded_document_text": _token(document_context)[:18000],
        "failed_bounded_attempts": [
            _token(value)[:1200]
            for value in list(repair_failures or [])[-8:]
            if _token(value)
        ],
        "instruction": (
            "Do not merely say the blocker is impossible. Redesign the local architecture when needed. "
            "Each option must be a small architecture_patch that preserves unrelated work. "
            "Use generic unverified components or corrected classifications when exact procurement evidence is unavailable."
        ),
    }
    try:
        raw_text = call_llm_json(
            system_prompt=AUDITOR_ARCHITECTURE_REDESIGN_CONTRACT,
            user_prompt=json.dumps(prompt_payload, ensure_ascii=False, default=str),
            temperature=0,
            max_tokens=int(os.getenv("AUDITOR_REDESIGN_MAX_TOKENS", "6500")),
            purpose="auditor_architecture_redesign",
        )
        parsed = parse_json_from_llm(raw_text)
    except Exception as error:
        # Model availability must never turn a repair request into a 500 or a
        # misleading instant refusal. Preserve the current architecture and
        # return a concrete evidence/decision path; callers can still surface
        # the deterministic blocker details and retry the redesign planner.
        return {
            "message": (
                "The local redesign planner could not complete this attempt. "
                "The current architecture is unchanged, and the selected blocker still requires "
                "either verified interface evidence or a user-approved local redesign."
            ),
            "blockers": [{
                "rule_id": _token(issue.get("rule_id") or issue.get("code")),
                "subject_id": _token(issue.get("subject_id")),
                "explanation": _token(issue.get("message")),
            }],
            "options": [],
            "unresolved_questions": [
                "Retry the architecture redesign planner or provide the missing component/interface evidence."
            ],
            "rejected_reasons": ["redesign_planner_unavailable"],
            "graph_slice": graph_slice,
        }
    raw_options = [item for item in _list(parsed.get("options")) if isinstance(item, Mapping)] if isinstance(parsed, Mapping) else []
    options: List[Dict[str, Any]] = []
    rejected: List[str] = []
    for index, raw_option in enumerate(raw_options[:3]):
        raw_operation = raw_option.get("operation")
        if isinstance(raw_operation, Mapping) and _token(raw_operation.get("operation") or raw_operation.get("op")) != "architecture_patch":
            raw_operation = {
                "operation": "architecture_patch",
                "reason": _token(raw_option.get("rationale") or raw_option.get("summary")) or "Local architecture redesign.",
                "decision_summary": _token(raw_option.get("summary")),
                "operations": [deepcopy(dict(raw_operation))],
                "confidence": raw_operation.get("confidence") or raw_option.get("confidence") or 0.55,
                "expected_result": {"rule_removed": _token(issue.get("rule_id") or issue.get("code"))},
            }
        operation, errors = _sanitize_llm_operation(
            raw_operation,
            issue=issue,
            architecture=canonical,
            revision=revision,
            evidence_records=evidence_records,
        )
        option_id = _token(raw_option.get("id")) or f"redesign_option_{index + 1}"
        if errors or not operation:
            rejected.extend(f"{option_id}:{error}" for error in errors or ["operation_rejected"])
            continue
        operation = deepcopy(dict(operation))
        operation["issue_category"] = "requires_user_decision"
        operation["proposal_source"] = "architecture_redesign"
        operation["decision_summary"] = _token(
            operation.get("decision_summary")
            or raw_option.get("summary")
            or raw_option.get("label")
        )
        preview = _operation_effectiveness_preview(
            canonical,
            operation,
            issue,
            revision=revision,
            evidence_records=evidence_records,
        )
        if not preview.get("effective"):
            rejected.append(f"{option_id}:{preview.get('reason') or 'dry_run_did_not_resolve_issue'}")
            continue
        options.append({
            "id": option_id,
            "label": _token(raw_option.get("label")) or f"Architecture option {index + 1}",
            "summary": _token(raw_option.get("summary")) or operation.get("decision_summary") or operation.get("reason"),
            "rationale": _token(raw_option.get("rationale")) or operation.get("reason"),
            "tradeoffs": [_token(value) for value in _list(raw_option.get("tradeoffs")) if _token(value)][:8],
            "recommended": bool(raw_option.get("recommended")) or (index == 0 and not any(bool(item.get("recommended")) for item in raw_options)),
            "operation": operation,
            "preview": preview,
        })

    return {
        "message": _token(parsed.get("message")) if isinstance(parsed, Mapping) else "",
        "blockers": [deepcopy(dict(item)) for item in _list(parsed.get("blockers")) if isinstance(item, Mapping)] if isinstance(parsed, Mapping) else [],
        "options": options,
        "unresolved_questions": [_token(value) for value in _list(parsed.get("unresolved_questions")) if _token(value)] if isinstance(parsed, Mapping) else [],
        "rejected_reasons": rejected,
        "graph_slice": graph_slice,
    }


def propose_architecture_recovery_option(
    architecture: Mapping[str, Any],
    issue: Mapping[str, Any],
    *,
    related_issues: Sequence[Mapping[str, Any]] | None = None,
    design_revision: int,
    existing_evidence: Iterable[Any] | None = None,
    repair_failures: Sequence[str] | None = None,
    user_request: str = "",
    document_context: str = "",
) -> Dict[str, Any]:
    """Generate one full recovery candidate after all bounded repairs fail.

    This is intentionally the last repair tier. The current project is never
    overwritten during planning: a complete candidate is generated from the
    locked requirements, wrapped in a digest/fingerprint-bound operation, and
    dry-run through the authoritative transaction executor. Only a candidate
    that removes every structural blocker is returned to the UI for explicit
    approval. Verification obligations may remain; build-breaking topology may not.
    """
    revision = _revision(design_revision, 1)
    current_engine = run_electronic_engine(architecture)
    canonical = current_engine["architecture"]
    cluster = [deepcopy(dict(item)) for item in (related_issues or [issue]) if isinstance(item, Mapping)]
    if not cluster:
        cluster = [deepcopy(dict(issue))]
    evidence_records = collect_evidence_records(canonical, existing_evidence)
    current_blockers = [
        deepcopy(dict(item))
        for item in _list(current_engine.get("issues"))
        if isinstance(item, Mapping)
        and (
            bool(item.get("blocking"))
            or _public_severity(item.get("severity")) == "structural_blockers"
        )
    ]
    if not current_blockers:
        current_blockers = cluster

    locked_contract = canonical.get("planning_contract") if isinstance(canonical.get("planning_contract"), Mapping) else {}
    explicit_requirements = canonical.get("requirements") if isinstance(canonical.get("requirements"), (list, dict)) else []
    failure_summary = [
        _token(value)[:1200]
        for value in list(repair_failures or [])[-12:]
        if _token(value)
    ]
    recovery_request = f"""
Recover this Maverick hardware architecture after deterministic repair, focused
repair, and bounded local redesign all failed.

ORIGINAL USER INTENT:
{_token(user_request)[:7000] or _token(canonical.get('summary'))[:7000]}

LOCKED PLANNING CONTRACT (must be preserved exactly as the source of truth):
{json.dumps(locked_contract, ensure_ascii=False, default=str)[:24000]}

EXPLICIT REQUIREMENTS (must not be relaxed or silently deleted):
{json.dumps(explicit_requirements, ensure_ascii=False, default=str)[:18000]}

ROOT-CAUSE BLOCKER GROUP THAT MUST BE REMOVED:
{json.dumps(cluster, ensure_ascii=False, default=str)[:18000]}

FAILED REPAIR ATTEMPTS:
{json.dumps(failure_summary, ensure_ascii=False, default=str)[:12000]}

UPLOADED EVIDENCE CONTEXT:
{_token(document_context)[:18000]}

Generate a complete replacement architecture, not another tiny patch. Preserve
every explicit user requirement, verified fact, and unrelated valid subsystem.
You may replace incompatible components, buses, power topology, or subsystem
boundaries when that is necessary to make the architecture internally valid.
Do not ask questions. Choose conservative generic or explicitly unverified
defaults where evidence is missing. Never fabricate ratings, pinouts, or proof.
The selected blocker group must be gone and the total structural blocker count
must be exactly zero after authoritative validation. Verification obligations may
remain, but no build-breaking topology defect may survive recovery.
""".strip()

    try:
        # Lazy import avoids coupling the architecture generation service into
        # the auditor's normal startup path and prevents an import cycle.
        from architecture import service as architecture_service

        repaired = architecture_service.recover_architecture_from_locked_contract(
            canonical,
            current_blockers,
            user_request=_token(user_request) or _token(canonical.get("original_user_request")) or _token(canonical.get("summary")),
            failed_attempts=failure_summary,
        )
        candidate_raw = repaired.get("architecture") if isinstance(repaired, Mapping) else None
        if not isinstance(candidate_raw, Mapping):
            raise ValueError("recovery generator returned no architecture")
        if not bool(candidate_raw.get("commit_allowed")):
            ledger = [
                deepcopy(dict(item)) for item in _list(candidate_raw.get("resolution_ledger"))
                if isinstance(item, Mapping)
            ]
            return {
                "message": (
                    "Full recovery completed, but the replacement candidate still contains build-breaking contracts. "
                    "The active project is unchanged; the exact failed repair tiers and next actions are attached."
                ),
                "options": [],
                "rejected_reasons": [
                    f"{_token(item.get('rule_id')) or 'architecture_blocker'}:{_token(item.get('message'))[:240]}"
                    for item in ledger[:8]
                ] or ["recovery_candidate_still_blocked"],
                "resolution_ledger": ledger,
                "candidate_state": candidate_raw.get("candidate_state") or "blocked_candidate",
            }
        candidate = deepcopy(dict(candidate_raw))
    except Exception as error:
        # Keep the implementation exception in server logs.  The client only
        # receives a stable engineering failure category and actionable next
        # steps; raw exception classes (for example ``RuntimeError``) are not
        # useful architecture guidance and must never leak into the blocker UI.
        log_backend_exception("Auditor architecture recovery generation", error)
        return {
            "message": (
                "Architecture recovery did not produce a validator-proven candidate. "
                "The active project is unchanged and no downstream artifact was regenerated."
            ),
            "options": [],
            "rejected_reasons": ["recovery_generation_failed"],
            "failure_stage": "full_architecture_generation",
            "next_actions": [
                "Retry full recovery with the same locked requirements and current candidate.",
                "Review the blocker ledger and choose a ranked engineering option when one is available.",
            ],
        }

    if isinstance(locked_contract, Mapping) and locked_contract:
        candidate["planning_contract"] = deepcopy(dict(locked_contract))
    if explicit_requirements:
        candidate["requirements"] = deepcopy(explicit_requirements)
    for key in ("project_id", "workspace_id", "project_key"):
        if key in canonical:
            candidate[key] = deepcopy(canonical[key])

    before_components = set(_component_map(canonical))
    candidate_components = set(_component_map(candidate))
    candidate_digest = _stable_json_hash(candidate)
    base_fingerprint = _token(current_engine.get("graph_fingerprint"))
    operation = {
        "operation_id": _operation_id(
            "architecture_recovery",
            _token(issue.get("issue_id") or issue.get("rule_id")),
            revision,
            candidate_digest[:12],
        ),
        "operation": "replace_architecture_snapshot",
        "reason": (
            "Replace the invalid topology with a complete architecture regenerated from the locked requirements after all bounded repair tiers failed."
        ),
        "decision_summary": (
            "Regenerate the affected architecture from locked requirements and replace incompatible topology only after a full validator dry-run."
        ),
        "rule_ids": list(dict.fromkeys(
            _token(item.get("rule_id") or item.get("code"))
            for item in cluster
            if _token(item.get("rule_id") or item.get("code"))
        )) or [_token(issue.get("rule_id") or issue.get("code") or "ARCHITECTURE.RECOVERY")],
        "evidence_ids": list(dict.fromkeys(
            _token(value)
            for item in cluster
            for value in _list(item.get("evidence_ids"))
            if _token(value)
        )),
        "expected_design_revision": revision,
        "expected_result": {
            "selected_root_cause_removed": True,
            "structural_blockers_zero": True,
            "locked_requirements_preserved": True,
        },
        "confidence": 0.62,
        "approval_required": True,
        "issue_category": "requires_user_decision",
        "proposal_source": "architecture_recovery",
        "candidate_architecture": candidate,
        "candidate_digest": candidate_digest,
        "base_fingerprint": base_fingerprint,
        "root_cause_group_id": _issue_cluster_key(issue),
        "recovery_scope": "full_architecture",
    }
    contract_errors = validate_operation(operation)
    if contract_errors:
        return {
            "message": "The recovery candidate failed the transaction contract. The current project is unchanged.",
            "options": [],
            "rejected_reasons": [f"recovery_contract:{value}" for value in contract_errors],
        }

    preview = _operation_effectiveness_preview(
        canonical,
        operation,
        issue,
        revision=revision,
        evidence_records=evidence_records,
        target_issues=cluster,
    )
    before_blockers = int((preview.get("before_counts") or {}).get("structural_blockers") or 0)
    after_blockers = int((preview.get("after_counts") or {}).get("structural_blockers") or 0)
    if not preview.get("effective") or after_blockers >= before_blockers:
        return {
            "message": "A recovery candidate was generated, but it was rejected because it did not remove the root cause and reduce the total structural blocker count.",
            "options": [],
            "rejected_reasons": [_token(preview.get("reason")) or "recovery_dry_run_not_effective"],
            "preview": preview,
        }

    removed_components = sorted(before_components - candidate_components)
    added_components = sorted(candidate_components - before_components)
    summary = (
        f"Validator-proven recovery reduces structural blockers from {before_blockers} to {after_blockers}. "
        f"It adds {len(added_components)} component(s), retires {len(removed_components)} component(s), "
        "and preserves the locked requirements and user-owned evidence/history."
    )
    return {
        "message": summary,
        "options": [{
            "id": "architecture_recovery",
            "label": "Recover architecture",
            "summary": summary,
            "rationale": (
                "All bounded repair tiers failed, so the selected topology must be re-synthesized rather than patched again."
            ),
            "tradeoffs": [
                "May replace incompatible components or subsystem boundaries.",
                "Requires explicit approval before the current project is overwritten.",
                "The approved snapshot is rejected if the architecture changes before application.",
            ],
            "recommended": True,
            "operation": operation,
            "preview": preview,
            "candidate_summary": {
                "before_structural_blockers": before_blockers,
                "after_structural_blockers": after_blockers,
                "added_component_ids": added_components[:40],
                "retired_component_ids": removed_components[:40],
            },
        }],
        "rejected_reasons": [],
    }


def _recommended_redesign_operation(
    architecture: Mapping[str, Any],
    issue: Mapping[str, Any],
    cluster: Sequence[Mapping[str, Any]],
    *,
    design_revision: int,
    existing_evidence: Iterable[Any] | None = None,
    repair_failures: Sequence[str] | None = None,
    user_request: str = "",
) -> Tuple[Dict[str, Any] | None, Dict[str, Any]]:
    """Return the best dry-run-proven local redesign, if one exists."""
    planner_issue = _cluster_planner_issue(cluster or [issue])
    redesign = propose_architecture_redesign_options(
        architecture,
        planner_issue,
        design_revision=design_revision,
        existing_evidence=existing_evidence,
        repair_failures=repair_failures,
        user_request=user_request or "Produce the smallest complete local redesign that removes this root-cause group.",
    )
    options = [item for item in _list(redesign.get("options")) if isinstance(item, Mapping)]
    if not options:
        return None, redesign
    selected = next((item for item in options if item.get("recommended")), options[0])
    operation = selected.get("operation") if isinstance(selected.get("operation"), Mapping) else None
    return (deepcopy(dict(operation)) if operation else None), redesign


def _friendly_repair_failure_summary(failures: Sequence[str] | None) -> Tuple[str, List[str]]:
    """Convert planner/executor diagnostics into a concise user-safe summary.

    Raw operation indices, candidate IDs, and internal exception payloads remain in
    server logs. The product response exposes only actionable categories.
    """
    categories: List[str] = []
    for raw in failures or []:
        text = _token(raw).lower()
        if not text:
            continue
        if "revision" in text:
            categories.append("revision_conflict")
        elif "component" in text and ("does not exist" in text or "not_existing" in text):
            categories.append("missing_transaction_target")
        elif "pin" in text or "interface" in text or "endpoint" in text:
            categories.append("missing_interface_mapping")
        elif "evidence" in text or "datasheet" in text:
            categories.append("missing_verification_evidence")
        elif "planner" in text or "operation_not_object" in text:
            categories.append("planner_candidate_invalid")
        elif "issue remains" in text or "did not resolve" in text or "dry_run" in text:
            categories.append("dry_run_not_effective")
        else:
            categories.append("candidate_rejected")
    categories = list(dict.fromkeys(categories))[:6]
    if not categories:
        return "No candidate removed the selected blocker without creating a new inconsistency.", []
    labels = {
        "revision_conflict": "the project revision changed",
        "missing_transaction_target": "the proposed topology referenced an unavailable component",
        "missing_interface_mapping": "the graph does not yet expose the required typed endpoints",
        "missing_verification_evidence": "a hardware mapping still requires verification",
        "planner_candidate_invalid": "a generated candidate did not satisfy the patch contract",
        "dry_run_not_effective": "a candidate did not remove the blocker in validation",
        "candidate_rejected": "a candidate failed a safety or schema check",
    }
    return "The attempted repairs were rejected because " + "; ".join(labels[item] for item in categories) + ".", categories


def _flatten_evidence_quality(architecture: Mapping[str, Any]) -> Tuple[int, int]:
    records = collect_evidence_records(architecture)
    verified = sum(1 for record in records if EVIDENCE_STATE_RANK.get(_token(record.get("authority_state")), -1) >= EVIDENCE_STATE_RANK["document_supported"])
    inference = sum(1 for record in records if _token(record.get("authority_state")) == "proposed" or record.get("source_type") == "model_inference")
    return verified, inference


def _safety_issue_ids(engine: Mapping[str, Any]) -> set[str]:
    output = set()
    for issue in _list(engine.get("issues")):
        if not isinstance(issue, Mapping):
            continue
        text = " ".join(_token(issue.get(key)).lower() for key in ("rule_id", "category", "message"))
        if any(token in text for token in ("safety", "overcurrent", "short circuit", "mains", "thermal runaway", "polarity")) and _public_severity(issue.get("severity")) == "structural_blockers":
            output.add(_issue_id(issue))
    return output


def _json_diff(before: Any, after: Any, path: str = "", limit: int = 240) -> List[Dict[str, Any]]:
    changes: List[Dict[str, Any]] = []

    def walk(left: Any, right: Any, current_path: str) -> None:
        if len(changes) >= limit:
            return
        if type(left) is not type(right):
            changes.append({"path": current_path or "$", "before": deepcopy(left), "after": deepcopy(right), "change": "replace"})
            return
        if isinstance(left, Mapping):
            keys = sorted(set(left) | set(right))
            for key in keys:
                next_path = f"{current_path}.{key}" if current_path else str(key)
                if key not in left:
                    changes.append({"path": next_path, "before": None, "after": deepcopy(right[key]), "change": "add"})
                elif key not in right:
                    changes.append({"path": next_path, "before": deepcopy(left[key]), "after": None, "change": "remove"})
                else:
                    walk(left[key], right[key], next_path)
                if len(changes) >= limit:
                    break
            return
        if isinstance(left, list):
            if left != right:
                changes.append({"path": current_path or "$", "before": deepcopy(left), "after": deepcopy(right), "change": "replace"})
            return
        if left != right:
            changes.append({"path": current_path or "$", "before": deepcopy(left), "after": deepcopy(right), "change": "replace"})

    walk(before, after, path)
    return changes


def _operation_already_applied(architecture: Mapping[str, Any], operation_id: str) -> Mapping[str, Any] | None:
    return next(
        (
            item for item in _list(architecture.get("auditor_operation_history"))
            if isinstance(item, Mapping) and _token(item.get("operation_id")) == operation_id and item.get("committed") is True
        ),
        None,
    )


def _is_exact_user_approved_topology_cleanup(
    operation: Mapping[str, Any],
    *,
    user_approved: bool,
) -> bool:
    if not user_approved or _token(operation.get("operation")) != "disconnect_net":
        return False
    if _list(operation.get("evidence_ids")):
        return False
    exact_ids = [
        _token(operation.get("connection_id")),
        *(_token(value) for value in _list(operation.get("connection_ids"))),
    ]
    exact_ids = [value for value in exact_ids if value]
    # A free-form net deletion remains evidence/decision constrained. This
    # override only covers the exact existing edges shown in the proposal.
    return bool(exact_ids) and not _token(operation.get("net_id"))


def execute_operation(
    architecture: Mapping[str, Any],
    operation: Mapping[str, Any],
    *,
    design_revision: int,
    issue_category: str | None = None,
    available_evidence: Iterable[Any] | None = None,
    user_approved: bool = False,
    target_issue: Mapping[str, Any] | None = None,
    target_issues: Sequence[Mapping[str, Any]] | None = None,
    require_issue_resolution: bool = False,
) -> Dict[str, Any]:
    revision = _revision(design_revision, 1)
    operation_kind = _token(operation.get("operation"))
    snapshot_recovery = operation_kind == "replace_architecture_snapshot"
    resolution_targets = _target_issue_list(target_issue, target_issues)
    errors = validate_operation(operation)
    if errors:
        return {
            "committed": False,
            "rejected": True,
            "reason": "Invalid operation: " + "; ".join(errors),
            "operation": deepcopy(dict(operation)),
            "design_revision_before": revision,
            "design_revision_after": revision,
        }
    expected_revision = _revision(operation.get("expected_design_revision"), -1)
    if expected_revision != revision:
        return {
            "committed": False,
            "rejected": True,
            "reason": f"Revision mismatch: operation expected {expected_revision}, current revision is {revision}.",
            "operation": deepcopy(dict(operation)),
            "design_revision_before": revision,
            "design_revision_after": revision,
        }
    operation_id = _token(operation.get("operation_id"))
    already = _operation_already_applied(architecture, operation_id)
    if already:
        current_engine = run_electronic_engine(architecture)
        remaining_targets = (
            _remaining_target_issues(current_engine, target_issue, resolution_targets)
            if require_issue_resolution
            else []
        )
        target_still_present = bool(remaining_targets)
        return {
            "committed": not target_still_present,
            "rejected": bool(target_still_present),
            "idempotent": True,
            "reason": (
                "Operation was already committed, but the selected issue is still present; replan a different bounded repair."
                if target_still_present
                else "Operation was already committed; no duplicate mutation was applied."
            ),
            "operation": deepcopy(dict(operation)),
            "architecture": deepcopy(dict(architecture)),
            "design_revision_before": revision,
            "design_revision_after": revision,
            "diff": [],
            "validation_before": current_engine,
            "validation_after": current_engine,
        }
    category = issue_category or _token(operation.get("issue_category")) or "automatically_repairable"
    exact_approved_cleanup = _is_exact_user_approved_topology_cleanup(
        operation,
        user_approved=user_approved,
    )
    # Older pending proposals may have been persisted with the issue's generic
    # lookup classification. Exact edge removal is a user-approved topology
    # decision and must not be blocked solely because no datasheet is attached.
    if exact_approved_cleanup and category == "repairable_after_lookup":
        category = "requires_user_decision"
    if category not in ISSUE_CATEGORIES:
        return {"committed": False, "rejected": True, "reason": "Unknown issue category.", "operation": deepcopy(dict(operation)), "design_revision_before": revision, "design_revision_after": revision}
    if operation.get("approval_required") and not user_approved:
        return {"committed": False, "rejected": True, "reason": "User approval is required before this operation can be applied.", "operation": deepcopy(dict(operation)), "design_revision_before": revision, "design_revision_after": revision}
    if category == "repairable_after_lookup":
        evidence_records = collect_evidence_records(architecture, available_evidence)
        evidence_by_id = {_token(item.get("evidence_id")): item for item in evidence_records}
        provided_ids = [_token(value) for value in _list(operation.get("evidence_ids")) if _token(value)]
        verified = [
            evidence_by_id[value]
            for value in provided_ids
            if value in evidence_by_id
            and evidence_by_id[value].get("verified") is not False
            and evidence_by_id[value].get("source_type") != "model_inference"
            and EVIDENCE_STATE_RANK.get(_token(evidence_by_id[value].get("authority_state")), -1) >= EVIDENCE_STATE_RANK["document_supported"]
        ]
        if not verified:
            return {"committed": False, "rejected": True, "reason": "Evidence-required repair was rejected because no qualifying non-inference evidence was supplied.", "operation": deepcopy(dict(operation)), "design_revision_before": revision, "design_revision_after": revision}
    if category == "requires_user_decision" and not user_approved:
        return {"committed": False, "rejected": True, "reason": "This operation represents a user decision and requires explicit approval.", "operation": deepcopy(dict(operation)), "design_revision_before": revision, "design_revision_after": revision}
    if category == "requires_physical_test" and _token(operation.get("operation")) != "mark_requires_build_test":
        return {"committed": False, "rejected": True, "reason": "Physical-test issues may only create build-test requirements.", "operation": deepcopy(dict(operation)), "design_revision_before": revision, "design_revision_after": revision}
    if category == "not_applicable_or_false_positive" and _token(operation.get("operation")) != "dismiss_issue":
        return {"committed": False, "rejected": True, "reason": "False-positive issues may only be dismissed with revision-scoped evidence and explanation.", "operation": deepcopy(dict(operation)), "design_revision_before": revision, "design_revision_after": revision}

    before_engine = run_electronic_engine(architecture)
    before_architecture = before_engine["architecture"]
    before_components = set(_component_map(before_architecture))
    before_safety = _safety_issue_ids(before_engine)
    before_evidence_quality = _flatten_evidence_quality(before_architecture)
    candidate = deepcopy(before_architecture)
    try:
        candidate, explanation = _apply_operation_mutation(candidate, operation)
        # When a canonical system model is present, bounded auditor edits must
        # be committed before the electronic engine reprojects legacy views.
        # Otherwise a valid dry-run mutation is silently overwritten by the
        # previous canonical revision and the auditor falsely reports that the
        # target issue remains unresolved.
        if isinstance(candidate.get("system_model"), Mapping):
            commit_system_model(
                candidate,
                revision=int(candidate["system_model"].get("revision") or revision),
            )
        after_engine = run_electronic_engine(candidate)
    except Exception as error:
        return {
            "committed": False,
            "rejected": True,
            "reason": f"Operation could not be applied safely: {error}",
            "operation": deepcopy(dict(operation)),
            "design_revision_before": revision,
            "design_revision_after": revision,
            "validation_before": before_engine,
        }

    after_architecture = after_engine["architecture"]
    before_counts = _validation_counts(before_engine)
    after_counts = _validation_counts(after_engine)
    after_safety = _safety_issue_ids(after_engine)
    after_components = set(_component_map(after_architecture))
    after_evidence_quality = _flatten_evidence_quality(after_architecture)
    reasons: List[str] = []
    blocker_count_increased = after_counts["structural_blockers"] > before_counts["structural_blockers"]
    if blocker_count_increased:
        reasons.append("structural blocker count increased")
    if snapshot_recovery and after_counts["structural_blockers"] != 0:
        reasons.append(
            f"architecture recovery still contains {after_counts['structural_blockers']} structural blocker(s); recovery snapshots require zero"
        )
    remaining_targets_after = (
        _remaining_target_issues(after_engine, target_issue, resolution_targets)
        if require_issue_resolution
        else []
    )
    if remaining_targets_after:
        reasons.append(
            f"{len(remaining_targets_after)} targeted root-cause finding(s) remain unresolved after the proposed operation"
        )
    if after_safety - before_safety:
        reasons.append("a new safety-critical blocker appeared")
    allowed_removed = (
        set(before_components)
        if snapshot_recovery
        else {_token(operation.get("component_id"))} if operation_kind == "replace_component" else set()
    )
    if before_components - after_components - allowed_removed:
        reasons.append("an unrelated required component was removed")
    if not snapshot_recovery and (
        after_evidence_quality[0] < before_evidence_quality[0]
        or after_evidence_quality[1] > before_evidence_quality[1]
    ):
        reasons.append("evidence quality decreased")
    if not isinstance(after_architecture, Mapping) or not _list(after_architecture.get("components")):
        reasons.append("the resulting architecture schema is invalid")

    comparison = {
        bucket: (
            "improved" if after_counts[bucket] < before_counts[bucket]
            else "worsened" if after_counts[bucket] > before_counts[bucket]
            else "preserved"
        )
        for bucket in before_counts
    }
    diff = _json_diff(before_architecture, after_architecture)
    warning_reasons: List[str] = []
    # The auditor must never silently ignore an approved proposal. For an exact
    # edge-removal proposal, explicit approval may accept a non-safety validator
    # regression. The resulting blockers remain visible and auditable. Schema,
    # revision, evidence-quality, component-preservation, and safety failures are
    # still hard rejections.
    if exact_approved_cleanup and reasons == ["structural blocker count increased"]:
        warning_reasons = reasons
        reasons = []
    if reasons:
        rejection = {
            "operation_id": operation_id,
            "committed": False,
            "rejected_at": _utc_now(),
            "reason": "; ".join(reasons),
            "comparison": comparison,
            "diff": diff,
        }
        rolled_back = deepcopy(before_architecture)
        rollback_history = rolled_back.setdefault("auditor_operation_history", [])
        rollback_history.append(rejection)
        del rollback_history[:-80]
        return {
            "committed": False,
            "rejected": True,
            "reason": "Operation rolled back because " + "; ".join(reasons) + ".",
            "operation": deepcopy(dict(operation)),
            "architecture": rolled_back,
            "design_revision_before": revision,
            "design_revision_after": revision,
            "validation_before": before_engine,
            "validation_after": after_engine,
            "comparison": comparison,
            "diff": diff,
        }

    next_revision = revision + 1
    history_entry = {
        "operation_id": operation_id,
        "operation": _token(operation.get("operation")),
        "committed": True,
        "committed_with_warnings": bool(warning_reasons),
        "warning_reasons": deepcopy(warning_reasons),
        "committed_at": _utc_now(),
        "design_revision_before": revision,
        "design_revision_after": next_revision,
        "reason": _token(operation.get("reason")),
        "explanation": explanation,
        "rule_ids": deepcopy(_list(operation.get("rule_ids"))),
        "evidence_ids": deepcopy(_list(operation.get("evidence_ids"))),
        "comparison": comparison,
        "diff": diff,
    }
    operation_history = after_architecture.setdefault("auditor_operation_history", [])
    operation_history.append(history_entry)
    del operation_history[:-80]
    after_architecture["architecture_revision"] = next_revision
    after_engine = run_electronic_engine(after_architecture)
    post_commit_engine = after_engine
    after_architecture = _refresh_multidisciplinary_map(after_engine["architecture"])
    after_architecture["architecture_revision"] = next_revision

    # Commit decisions are based on the exact architecture that will be sent
    # back to the browser, not on an intermediate transaction copy.  A prior
    # implementation validated before revision metadata, system-model
    # reprojection, and map refresh.  Certain malformed interface patches could
    # therefore make the selected issue disappear for one pass and reappear on
    # the very next audit even though the endpoint reported "committed".
    # Round-trip through JSON to emulate persistence and validate one final,
    # canonical, stable snapshot before claiming success.
    try:
        if isinstance(after_architecture.get("system_model"), Mapping):
            commit_system_model(
                after_architecture,
                revision=int(after_architecture["system_model"].get("revision") or next_revision),
            )
        stable_snapshot = json.loads(json.dumps(after_architecture, ensure_ascii=False, default=str))
        stable_engine = run_electronic_engine(stable_snapshot)
        stable_architecture = _refresh_multidisciplinary_map(stable_engine["architecture"])
        stable_architecture["architecture_revision"] = next_revision
    except Exception as error:
        stable_engine = None
        stable_architecture = None
        stable_error = f"final persisted-state validation failed: {error}"
    else:
        stable_error = ""

    stable_reasons: List[str] = []
    remaining_targets_post_commit = (
        _remaining_target_issues(post_commit_engine, target_issue, resolution_targets)
        if require_issue_resolution
        else []
    )
    if remaining_targets_post_commit:
        stable_reasons.append(
            f"{len(remaining_targets_post_commit)} targeted root-cause finding(s) returned during post-commit validation"
        )
    if stable_error:
        stable_reasons.append(stable_error)
    elif isinstance(stable_engine, Mapping) and isinstance(stable_architecture, Mapping):
        stable_counts = _validation_counts(stable_engine)
        stable_safety = _safety_issue_ids(stable_engine)
        stable_components = set(_component_map(stable_architecture))
        stable_evidence_quality = _flatten_evidence_quality(stable_architecture)
        if stable_counts["structural_blockers"] > before_counts["structural_blockers"]:
            stable_reasons.append("structural blocker count increased after persisted-state validation")
        if snapshot_recovery and stable_counts["structural_blockers"] != 0:
            stable_reasons.append(
                f"persisted recovery snapshot contains {stable_counts['structural_blockers']} structural blocker(s); zero are allowed"
            )
        remaining_targets_stable = (
            _remaining_target_issues(stable_engine, target_issue, resolution_targets)
            if require_issue_resolution
            else []
        )
        if remaining_targets_stable:
            stable_reasons.append(
                f"{len(remaining_targets_stable)} targeted root-cause finding(s) returned after persisted-state validation"
            )
        if stable_safety - before_safety:
            stable_reasons.append("a new safety-critical blocker appeared after persisted-state validation")
        if before_components - stable_components - allowed_removed:
            stable_reasons.append("an unrelated required component was removed after persisted-state validation")
        if not snapshot_recovery and (
            stable_evidence_quality[0] < before_evidence_quality[0]
            or stable_evidence_quality[1] > before_evidence_quality[1]
        ):
            stable_reasons.append("evidence quality decreased after persisted-state validation")
        if not _list(stable_architecture.get("components")):
            stable_reasons.append("the persisted architecture schema is invalid")

    if stable_reasons:
        rejection = {
            "operation_id": operation_id,
            "committed": False,
            "rejected_at": _utc_now(),
            "reason": "; ".join(stable_reasons),
            "comparison": comparison,
            "diff": diff,
        }
        rolled_back = deepcopy(before_architecture)
        rollback_history = rolled_back.setdefault("auditor_operation_history", [])
        rollback_history.append(rejection)
        del rollback_history[:-80]
        return {
            "committed": False,
            "rejected": True,
            "reason": "Operation rolled back because " + "; ".join(stable_reasons) + ".",
            "operation": deepcopy(dict(operation)),
            "architecture": rolled_back,
            "design_revision_before": revision,
            "design_revision_after": revision,
            "validation_before": before_engine,
            "validation_after": stable_engine or after_engine,
            "comparison": comparison,
            "diff": diff,
            "target_issue_resolved": False,
        }

    after_engine = stable_engine
    after_architecture = stable_architecture
    if snapshot_recovery:
        # Reassert the shared candidate/commit contract on the exact persisted
        # graph. This is defense in depth against stale/tampered proposals and
        # guarantees downstream artifacts can only consume a zero-blocker
        # recovery revision.
        contracted = apply_candidate_release_contract({"architecture": after_architecture}, base_revision=revision)
        after_architecture = contracted["architecture"]
        if not contracted.get("commit_allowed"):
            return {
                "committed": False,
                "rejected": True,
                "reason": "Operation rolled back because the persisted recovery snapshot did not satisfy the zero-structural-blocker commit contract.",
                "operation": deepcopy(dict(operation)),
                "architecture": deepcopy(before_architecture),
                "design_revision_before": revision,
                "design_revision_after": revision,
                "validation_before": before_engine,
                "validation_after": after_engine,
                "comparison": comparison,
                "diff": diff,
                "target_issue_resolved": False,
            }
        after_architecture = mark_architecture_committed(
            after_architecture,
            revision=next_revision,
            committed_at=history_entry["committed_at"],
        )
    remaining_issue_count = len(_engine_issues(after_engine))
    return {
        "committed": True,
        "rejected": False,
        "committed_with_warnings": bool(warning_reasons),
        "warning_reasons": warning_reasons,
        "reason": explanation,
        "operation": deepcopy(dict(operation)),
        "architecture": after_architecture,
        "design_revision_before": revision,
        "design_revision_after": next_revision,
        "validation_before": before_engine,
        "validation_after": after_engine,
        "comparison": comparison,
        "diff": diff,
        "history_entry": history_entry,
        "target_issue_resolved": not (
            require_issue_resolution
            and _remaining_target_issues(after_engine, target_issue, resolution_targets)
        ),
        "target_issue_count": len(resolution_targets),
        "remaining_issue_count": remaining_issue_count,
    }


def _compact_validation_for_history(value: Any) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    counts = _validation_counts(value)
    return {
        "status": _token(value.get("status")),
        "issue_counts": counts,
        "issues": [
            {
                "id": _token(issue.get("id") or issue.get("issue_id")),
                "rule_id": _token(issue.get("rule_id") or issue.get("code")),
                "severity": _token(issue.get("severity")),
                "blocking": bool(issue.get("blocking")),
                "subject_id": _token(issue.get("subject_id") or issue.get("subjectId")),
                "message": _token(issue.get("message")),
            }
            for issue in _list(value.get("issues"))[:80]
            if isinstance(issue, Mapping)
        ],
    }


def _compact_operation_result_for_history(result: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "committed": bool(result.get("committed")),
        "rejected": bool(result.get("rejected")),
        "idempotent": bool(result.get("idempotent")),
        "reason": _token(result.get("reason")),
        "operation": deepcopy(dict(result.get("operation") or {})),
        "design_revision_before": result.get("design_revision_before"),
        "design_revision_after": result.get("design_revision_after"),
        "comparison": deepcopy(dict(result.get("comparison") or {})),
        "diff": deepcopy(_list(result.get("diff"))[:160]),
        "validation_before": _compact_validation_for_history(result.get("validation_before")),
        "validation_after": _compact_validation_for_history(result.get("validation_after")),
    }


def _run_summary(
    run_id: str,
    *,
    before_revision: int,
    after_revision: int,
    before_counts: Mapping[str, int],
    after_counts: Mapping[str, int],
    results: Sequence[Mapping[str, Any]],
    remaining_issues: Sequence[Mapping[str, Any]],
    started_at: str,
) -> Dict[str, Any]:
    committed = [result for result in results if result.get("committed") and not result.get("idempotent")]
    rejected = [result for result in results if result.get("rejected")]
    evidence_resolved = sum(1 for result in committed if _list((result.get("operation") or {}).get("evidence_ids")))
    automatic = len(committed) - evidence_resolved
    decision_count = sum(1 for issue in remaining_issues if issue.get("category") == "requires_user_decision")
    physical_count = sum(1 for issue in remaining_issues if issue.get("category") == "requires_physical_test")
    status = "completed" if not remaining_issues else "completed_with_remaining_items"
    return {
        "auditor_run_id": run_id,
        "design_revision_before": before_revision,
        "design_revision_after": after_revision,
        "status": status,
        "started_at": started_at,
        "completed_at": _utc_now(),
        "issue_counts_before": deepcopy(dict(before_counts)),
        "issue_counts_after": deepcopy(dict(after_counts)),
        "automatically_resolved": automatic,
        "evidence_resolved": evidence_resolved,
        "requires_user_decision": decision_count,
        "requires_physical_test": physical_count,
        "rejected_operations": len(rejected),
        "operations": [_compact_operation_result_for_history(result) for result in results],
    }


def _emit_auditor_progress(
    callback: Callable[[Mapping[str, Any]], None] | None,
    *,
    event_id: str,
    message: str,
    status: str = "active",
    phase: str = "audit",
    completed: int | None = None,
    total: int | None = None,
    blocker_count: int | None = None,
    resolved_count: int | None = None,
    detail: str = "",
) -> None:
    if callback is None:
        return
    event: Dict[str, Any] = {
        "id": event_id,
        "type": "stage",
        "phase": phase,
        "status": status,
        "message": message,
        "detail": detail,
        "timestamp": _utc_now(),
    }
    if completed is not None:
        event["completed"] = int(completed)
    if total is not None:
        event["total"] = int(total)
    if blocker_count is not None:
        event["blocker_count"] = int(blocker_count)
    if resolved_count is not None:
        event["resolved_count"] = int(resolved_count)
    callback(event)


def resolve_safe_issues(
    architecture: Mapping[str, Any],
    *,
    design_revision: int,
    open_issues: Sequence[Mapping[str, Any]] | None = None,
    existing_evidence: Iterable[Any] | None = None,
    selected_operation_ids: Sequence[str] | None = None,
    auditor_run_id: str | None = None,
    progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
    allow_model_assist: bool = True,
) -> Dict[str, Any]:
    base_run_id = auditor_run_id or f"audit_{uuid.uuid4().hex[:12]}"
    # A completed bulk run is a historical record, not a permanent cache key.
    # Reusing the architecture-audit run id previously made every subsequent
    # "Resolve all provable" click return the first no-op result forever.
    with _RUNS_LOCK:
        existing_run = _RUNS.get(demo_scoped_key(base_run_id))
    run_id = (
        f"{base_run_id}_resolve_{uuid.uuid4().hex[:8]}"
        if existing_run and existing_run.get("status") in {
            "completed", "completed_with_remaining_items", "no_provable_repairs"
        }
        else base_run_id
    )

    started_at = _utc_now()
    revision = _revision(design_revision, 1)
    supplied_issues = [item for item in (open_issues or []) if isinstance(item, Mapping)]
    supplied_blockers = sum(
        1 for issue in supplied_issues
        if bool(issue.get("blocking"))
        or _public_severity(issue.get("severity")) == "structural_blockers"
    )
    _emit_auditor_progress(
        progress_callback,
        event_id="audit-snapshot",
        message="Snapshotting the authoritative architecture",
        status="done",
        phase="prepare",
        blocker_count=supplied_blockers or None,
        detail=f"Revision {revision} is locked for this repair run.",
    )
    _emit_auditor_progress(
        progress_callback,
        event_id="audit-compile",
        message="Running deterministic architecture compilation",
        phase="deterministic",
        detail="Normalizing capabilities, power rails, returns, passive contacts, and lifecycle-only branches.",
    )

    initial_audit = audit_architecture(
        architecture,
        design_revision=revision,
        existing_evidence=existing_evidence,
        auditor_run_id=run_id,
    )
    audit = initial_audit
    current_architecture = deepcopy(initial_audit["architecture"])
    current_revision = revision
    compiler_rebuild_result = None

    # Compiler-owned architectures are repaired by recompiling their locked
    # design contract before any model-authored patch is considered.  This is
    # the deterministic equivalent of rebuilding compiler output after a
    # compiler upgrade: stale rail semantics, protocol classification, or bus
    # topology must not trigger eight expensive LLM repair attempts.
    compiler_contract = architecture.get("compiler_contract") if isinstance(architecture, Mapping) else None
    if bool(architecture.get("compiler_owned_topology")) and isinstance(compiler_contract, Mapping):
        source_prompt = _token(architecture.get("compiler_source_prompt"))
        if not source_prompt:
            # Older compiled revisions did not persist the source prompt.  The
            # locked contract is still authoritative enough to reconstruct its
            # selected blocks, quantities, parts, voltages, and protocols.
            source_prompt = json.dumps(compiler_contract, sort_keys=True)
        try:
            # Historical compiler-owned revisions remain migratable, but the
            # pattern compiler is not imported into the normal model-authored
            # architecture path.
            from architecture import pattern_compiler as legacy_pattern_compiler
            rebuilt_result = legacy_pattern_compiler.compile_pattern_architecture(
                source_prompt,
                compiler_contract,
                planning_contract=architecture.get("planning_contract") if isinstance(architecture.get("planning_contract"), Mapping) else None,
            )
            rebuilt_architecture = deepcopy(rebuilt_result.get("architecture") or {})
            for metadata_key in (
                "project_id", "architecture_id", "auditor_dismissals",
                "build_time_tests", "evidence_records", "auditor_runs",
            ):
                if metadata_key in architecture:
                    rebuilt_architecture[metadata_key] = deepcopy(architecture.get(metadata_key))
            rebuilt_architecture["compiler_source_prompt"] = source_prompt
            rebuilt_architecture["compiler_version"] = legacy_pattern_compiler.PATTERN_COMPILER_VERSION
            rebuilt_architecture["compiler_owned_topology"] = True
            rebuilt_audit = audit_architecture(
                rebuilt_architecture,
                design_revision=revision + 1,
                existing_evidence=existing_evidence,
                auditor_run_id=run_id,
            )
            original_count = _validation_counts(initial_audit["validation"])["structural_blockers"]
            rebuilt_count = _validation_counts(rebuilt_audit["validation"])["structural_blockers"]
            if rebuilt_count < original_count:
                audit = rebuilt_audit
                current_architecture = deepcopy(rebuilt_audit["architecture"])
                current_revision = revision + 1
                compiler_rebuild_result = {
                    "operation_id": "recompile_locked_architecture_contract",
                    "operation": {
                        "operation_id": "recompile_locked_architecture_contract",
                        "operation": "replace_architecture_snapshot",
                        "reason": "Recompile the locked compiler contract with the current deterministic architecture compiler.",
                        "rule_ids": [],
                        "evidence_ids": [],
                        "expected_design_revision": revision,
                        "confidence": 1.0,
                        "approval_required": False,
                        "expected_result": {"structural_blockers": rebuilt_count},
                    },
                    "committed": True,
                    "idempotent": False,
                    "reason": (
                        f"Recompiled the locked architecture contract with {legacy_pattern_compiler.PATTERN_COMPILER_VERSION}; "
                        f"structural blockers fell from {original_count} to {rebuilt_count}."
                    ),
                    "architecture": deepcopy(current_architecture),
                    "design_revision_before": revision,
                    "design_revision_after": current_revision,
                    "validation_before": initial_audit["validation"],
                    "validation_after": rebuilt_audit["validation"],
                }
        except Exception as compiler_rebuild_error:
            print("COMPILER-OWNED ARCHITECTURE REBUILD FAILED:", repr(compiler_rebuild_error))

    compiler_counts = _validation_counts(audit["validation"])
    before_counts = _validation_counts(initial_audit["validation"])
    if supplied_blockers > before_counts["structural_blockers"]:
        before_counts["structural_blockers"] = supplied_blockers
    initial_blockers = before_counts["structural_blockers"]
    initial_repair_group_count = len(_group_structural_issues(initial_audit["issues"]))
    compiler_resolved = max(0, initial_blockers - compiler_counts["structural_blockers"])
    _emit_auditor_progress(
        progress_callback,
        event_id="audit-compile",
        message="Deterministic architecture compilation complete",
        status="done",
        phase="deterministic",
        blocker_count=compiler_counts["structural_blockers"],
        resolved_count=compiler_resolved,
        detail=(
            f"Compiler cleared {compiler_resolved} blocker(s)."
            if compiler_resolved
            else "No blocker was silently removed; remaining findings require bounded operations or verification."
        ),
    )

    issue_by_operation: Dict[str, Mapping[str, Any]] = {}
    for issue in audit["issues"]:
        if not isinstance(issue, Mapping):
            continue
        for operation in _list(issue.get("proposed_operations")):
            if isinstance(operation, Mapping):
                issue_by_operation[_token(operation.get("operation_id"))] = issue

    selected = {_token(value) for value in selected_operation_ids or [] if _token(value)}
    available_operations = [
        deepcopy(dict(operation))
        for operation in audit["operations"]
        if not selected or _token(operation.get("operation_id")) in selected
    ]
    # Persisted operation selections can be stale after a new deterministic
    # compilation. If none survive, run the fresh safe set rather than doing
    # nothing while returning HTTP 200.
    if selected and not available_operations:
        available_operations = [deepcopy(dict(operation)) for operation in audit["operations"]]

    safe_operations: List[Tuple[Dict[str, Any], Mapping[str, Any], str, List[Mapping[str, Any]]]] = []
    for operation in available_operations:
        issue = issue_by_operation.get(_token(operation.get("operation_id"))) or {}
        category = _token(issue.get("category")) or "automatically_repairable"
        if category not in {"automatically_repairable", "repairable_after_lookup"}:
            continue
        if operation.get("approval_required"):
            continue
        target_cluster = _related_issue_cluster(issue, audit["issues"]) if issue else []
        if len(target_cluster) > 1:
            preview = _operation_effectiveness_preview(
                current_architecture,
                operation,
                issue,
                revision=current_revision,
                evidence_records=existing_evidence or audit["evidence_records"],
                target_issues=target_cluster,
            )
            if not preview.get("effective"):
                # Never auto-commit one symptom of a coupled root cause. The
                # grouped planner below will prepare one complete transaction.
                continue
        safe_operations.append((operation, issue, category, target_cluster))

    results: List[Dict[str, Any]] = [compiler_rebuild_result] if isinstance(compiler_rebuild_result, dict) else []
    total_safe = len(safe_operations)
    if total_safe:
        _emit_auditor_progress(
            progress_callback,
            event_id="audit-safe-operations",
            message=f"Applying {total_safe} proven bounded operation{'s' if total_safe != 1 else ''}",
            phase="bounded_repair",
            completed=0,
            total=total_safe,
            blocker_count=compiler_counts["structural_blockers"],
        )
    for index, (operation, issue, category, target_cluster) in enumerate(safe_operations, start=1):
        operation["expected_design_revision"] = current_revision
        _emit_auditor_progress(
            progress_callback,
            event_id=f"audit-operation-{index}",
            message=f"Dry-running repair {index} of {total_safe}",
            phase="bounded_repair",
            completed=index - 1,
            total=total_safe,
            detail=_token(operation.get("reason"))[:260],
        )
        result = execute_operation(
            current_architecture,
            operation,
            design_revision=current_revision,
            issue_category=category,
            available_evidence=existing_evidence or audit["evidence_records"],
            target_issue=issue,
            target_issues=target_cluster,
            require_issue_resolution=bool(issue),
        )
        results.append(result)
        if result.get("committed"):
            current_architecture = result["architecture"]
            current_revision = _revision(result.get("design_revision_after"), current_revision)
        running_engine = result.get("validation_after") or run_electronic_engine(current_architecture)
        running_count = _validation_counts(running_engine)["structural_blockers"]
        _emit_auditor_progress(
            progress_callback,
            event_id=f"audit-operation-{index}",
            message=("Repair committed and revalidated" if result.get("committed") else "Repair rejected without changing the project"),
            status="done" if result.get("committed") else "warning",
            phase="bounded_repair",
            completed=index,
            total=total_safe,
            blocker_count=running_count,
            resolved_count=max(0, initial_blockers - running_count),
            detail=_token(result.get("reason"))[:300],
        )

    _emit_auditor_progress(
        progress_callback,
        event_id="audit-revalidate",
        message="Revalidating the complete architecture",
        phase="revalidate",
    )
    remaining_audit = audit_architecture(
        current_architecture,
        design_revision=current_revision,
        existing_evidence=existing_evidence or audit["evidence_records"],
        dismissals=current_architecture.get("auditor_dismissals") or [],
        previous_build_tests=current_architecture.get("build_time_tests") or [],
        auditor_run_id=run_id,
    )

    # Model assistance operates on root-cause repair groups, not individual
    # validator symptoms.  A candidate must clear the entire group in one
    # transaction; partial positive/return/isolation fixes are rolled back.
    max_model_repairs = max(0, min(int(os.getenv("AUDITOR_BULK_MODEL_REPAIRS", "6")), 8))
    model_attempts = 0
    attempted_groups: set[str] = set()
    if allow_model_assist and max_model_repairs:
        while model_attempts < max_model_repairs:
            blocker_issues = [
                item for item in remaining_audit["issues"]
                if isinstance(item, Mapping)
                and (
                    bool(item.get("blocking"))
                    or _public_severity(item.get("severity")) == "structural_blockers"
                )
            ]
            if not blocker_issues:
                break
            issue_groups = _group_structural_issues(blocker_issues)
            related_cluster = next(
                (group for group in issue_groups if group and _issue_cluster_key(group[0]) not in attempted_groups),
                None,
            )
            if not related_cluster:
                break
            issue = related_cluster[0]
            group_key = _issue_cluster_key(issue)
            attempted_groups.add(group_key)
            before_model_count = remaining_audit["validation_counts"]["structural_blockers"]
            model_attempts += 1
            group_title = _token(issue.get("repair_group_title")) or _token(issue.get("message")) or group_key
            rule_summary = ", ".join(
                list(dict.fromkeys(_token(item.get("rule_id")) for item in related_cluster if _token(item.get("rule_id"))))
            )
            _emit_auditor_progress(
                progress_callback,
                event_id=f"audit-model-{model_attempts}",
                message=f"Planning root-cause repair {model_attempts} of {min(max_model_repairs, len(issue_groups))}",
                phase="model_repair",
                blocker_count=before_model_count,
                detail=f"{group_title} · {len(related_cluster)} coupled finding(s): {rule_summary}",
            )
            related_context = " ".join(
                f"{_token(item.get('rule_id'))}: {_token(item.get('message'))}"
                for item in related_cluster
            )
            try:
                proposal_result = propose_bounded_llm_operation(
                    current_architecture,
                    issue,
                    design_revision=current_revision,
                    existing_evidence=existing_evidence or remaining_audit["evidence_records"],
                    related_issues=related_cluster,
                    repair_context=(
                        "The user requested bulk resolution of every provable architecture blocker. "
                        "Treat the coupled findings as one root cause and return one atomic typed patch. "
                        "For component integration, include the operating/data connection plus positive supply "
                        "and return/reference in the same patch. For a shared_return_domain group, create one "
                        "complete common-return network from the actual onboard operating source reference to "
                        "every affected powered branch; never use charging-dock contacts as the live mission "
                        "ground. Prefer an existing compatible host, rail, and interface. Generic, explicitly "
                        "unverified topology is allowed; do not invent verified supplier facts. Coupled findings: "
                        + related_context
                    ),
                )
                operation = proposal_result.get("operation")
            except Exception as error:
                operation = None
                proposal_result = {"reason": f"Planner unavailable: {type(error).__name__}"}
            if not isinstance(operation, Mapping):
                _emit_auditor_progress(
                    progress_callback,
                    event_id=f"audit-model-{model_attempts}-redesign",
                    message="Focused patch was insufficient; planning a bounded local redesign",
                    phase="model_repair",
                    blocker_count=before_model_count,
                    detail=_token(proposal_result.get("reason"))[:260] or "Trying a larger but still local transaction.",
                )
                try:
                    operation, redesign_result = _recommended_redesign_operation(
                        current_architecture,
                        issue,
                        related_cluster,
                        design_revision=current_revision,
                        existing_evidence=existing_evidence or remaining_audit["evidence_records"],
                        repair_failures=[
                            _token(proposal_result.get("reason")),
                            *(_token(value) for value in _list(proposal_result.get("rejected_reasons")) if _token(value)),
                        ],
                        user_request=(
                            "The focused repair did not pass. Produce one dry-run-provable local redesign that "
                            "clears the complete root-cause group. Generic unverified component families are allowed; "
                            "preserve exact unknowns as verification obligations rather than refusing to propose a solution."
                        ),
                    )
                    proposal_result = {
                        **dict(proposal_result),
                        "reason": _token(redesign_result.get("message")) or _token(proposal_result.get("reason")),
                        "proposal_source": "architecture_redesign",
                        "redesign": redesign_result,
                    }
                except Exception as error:
                    operation = None
                    proposal_result = {
                        **dict(proposal_result),
                        "reason": f"Focused planner and redesign planner unavailable: {type(error).__name__}",
                    }
            if not isinstance(operation, Mapping):
                _emit_auditor_progress(
                    progress_callback,
                    event_id=f"audit-model-{model_attempts}",
                    message="No validator-proven architecture transaction was available",
                    status="warning",
                    phase="model_repair",
                    blocker_count=before_model_count,
                    detail=(
                        _token(proposal_result.get("reason"))[:300]
                        or _token((issue.get("solution") or {}).get("recommended"))[:300]
                        or "The blocker remains visible with a concrete solution blueprint."
                    ),
                )
                continue

            operation = deepcopy(dict(operation))
            operation["expected_design_revision"] = current_revision
            operation["root_cause_group_id"] = group_key
            operation["target_issue_ids"] = [
                _token(item.get("issue_id")) for item in related_cluster if _token(item.get("issue_id"))
            ]
            category = _token(issue.get("category")) or "automatically_repairable"
            applied = execute_operation(
                current_architecture,
                operation,
                design_revision=current_revision,
                issue_category=category,
                available_evidence=existing_evidence or remaining_audit["evidence_records"],
                user_approved=True,
                target_issue=issue,
                target_issues=related_cluster,
                require_issue_resolution=True,
            )
            after_model_count = _validation_counts(applied.get("validation_after") or {})["structural_blockers"]
            effective = bool(applied.get("committed")) and after_model_count < before_model_count

            # A syntactically valid focused patch can still fail the
            # authoritative validator. Escalate once to a bounded local
            # redesign instead of ending with an unhelpful no-op.
            if not effective and _token(proposal_result.get("proposal_source")) != "architecture_redesign":
                try:
                    redesign_operation, redesign_result = _recommended_redesign_operation(
                        current_architecture,
                        issue,
                        related_cluster,
                        design_revision=current_revision,
                        existing_evidence=existing_evidence or remaining_audit["evidence_records"],
                        repair_failures=[
                            _token(applied.get("reason")),
                            *(_token(value) for value in _list(applied.get("rejected_reasons")) if _token(value)),
                        ],
                        user_request=(
                            "The focused operation rolled back. Redesign the smallest affected local subsystem and "
                            "return a complete atomic patch that removes every finding in this root-cause group."
                        ),
                    )
                except Exception:
                    redesign_operation, redesign_result = None, {}
                if isinstance(redesign_operation, Mapping):
                    redesign_operation = deepcopy(dict(redesign_operation))
                    redesign_operation["expected_design_revision"] = current_revision
                    redesign_operation["root_cause_group_id"] = group_key
                    redesign_operation["target_issue_ids"] = [
                        _token(item.get("issue_id")) for item in related_cluster if _token(item.get("issue_id"))
                    ]
                    redesigned = execute_operation(
                        current_architecture,
                        redesign_operation,
                        design_revision=current_revision,
                        issue_category=category,
                        available_evidence=existing_evidence or remaining_audit["evidence_records"],
                        user_approved=True,
                        target_issue=issue,
                        target_issues=related_cluster,
                        require_issue_resolution=True,
                    )
                    redesigned_count = _validation_counts(redesigned.get("validation_after") or {})["structural_blockers"]
                    if bool(redesigned.get("committed")) and redesigned_count < before_model_count:
                        applied = redesigned
                        operation = redesign_operation
                        proposal_result = {
                            **dict(proposal_result),
                            "proposal_source": "architecture_redesign",
                            "reason": _token(redesign_result.get("message")) or _token(redesigned.get("reason")),
                        }
                        after_model_count = redesigned_count
                        effective = True
            if effective:
                results.append(applied)
                current_architecture = applied["architecture"]
                current_revision = _revision(applied.get("design_revision_after"), current_revision)
                remaining_audit = audit_architecture(
                    current_architecture,
                    design_revision=current_revision,
                    existing_evidence=existing_evidence or remaining_audit["evidence_records"],
                    dismissals=current_architecture.get("auditor_dismissals") or [],
                    previous_build_tests=current_architecture.get("build_time_tests") or [],
                    auditor_run_id=run_id,
                )
                after_model_count = remaining_audit["validation_counts"]["structural_blockers"]
            _emit_auditor_progress(
                progress_callback,
                event_id=f"audit-model-{model_attempts}",
                message=("Root-cause repair committed and verified" if effective else "Atomic repair rolled back by the validator"),
                status="done" if effective else "warning",
                phase="model_repair",
                blocker_count=after_model_count if effective else before_model_count,
                resolved_count=max(0, initial_blockers - (after_model_count if effective else before_model_count)),
                detail=(
                    f"Cleared all {len(related_cluster)} finding(s) in {group_title}."
                    if effective
                    else _token(applied.get("reason") or proposal_result.get("reason"))[:320]
                ),
            )

    after_counts = remaining_audit["validation_counts"]
    _emit_auditor_progress(
        progress_callback,
        event_id="audit-revalidate",
        message="Authoritative revalidation complete",
        status="done",
        phase="revalidate",
        blocker_count=after_counts["structural_blockers"],
        resolved_count=max(0, initial_blockers - after_counts["structural_blockers"]),
        detail=(
            "No structural blockers remain."
            if after_counts["structural_blockers"] == 0
            else f"{after_counts['structural_blockers']} blocker(s) remain visible because no bounded repair passed validation."
        ),
    )

    summary = _run_summary(
        run_id,
        before_revision=revision,
        after_revision=current_revision,
        before_counts=before_counts,
        after_counts=after_counts,
        results=results,
        remaining_issues=remaining_audit["issues"],
        started_at=started_at,
    )
    resolved_count = max(0, initial_blockers - after_counts["structural_blockers"])
    final_repair_group_count = len(_group_structural_issues(remaining_audit["issues"]))
    resolved_group_count = max(0, initial_repair_group_count - final_repair_group_count)
    changed = bool(resolved_count or any(result.get("committed") and not result.get("idempotent") for result in results))
    if not changed and after_counts["structural_blockers"]:
        summary["status"] = "no_provable_repairs"
    summary.update({
        "initial_blocker_count": initial_blockers,
        "final_blocker_count": after_counts["structural_blockers"],
        "resolved_blocker_count": resolved_count,
        "initial_repair_group_count": initial_repair_group_count,
        "final_repair_group_count": final_repair_group_count,
        "resolved_repair_group_count": resolved_group_count,
        "changed": changed,
        "model_repair_attempts": model_attempts,
        "no_change_reason": (
            "No validator-proven transaction was committed in this run. Each remaining blocker still includes a canonical recommended solution and bounded redesign path; review the issue to prepare that solution."
            if not changed and after_counts["structural_blockers"]
            else ""
        ),
    })
    current_architecture = deepcopy(remaining_audit["architecture"])
    current_architecture["architecture_revision"] = current_revision
    history = current_architecture.setdefault("auditor_runs", [])
    history[:] = [item for item in history if not (isinstance(item, Mapping) and _token(item.get("auditor_run_id")) == run_id)]
    history.append(deepcopy(summary))
    del history[:-20]
    response = {
        **summary,
        "architecture": current_architecture,
        "updated_revision": current_revision,
        "operation_results": results,
        "before_validation": initial_audit["validation"],
        "after_validation": remaining_audit["validation"],
        "validation": remaining_audit["validation"],
        "validation_counts": remaining_audit["validation_counts"],
        "remaining_issues": remaining_audit["issues"],
        "issues": remaining_audit["issues"],
        "operations": remaining_audit["operations"],
        "lookup_requests": remaining_audit["lookup_requests"],
        "user_decisions": remaining_audit["user_decisions"],
        "physical_test_requirements": remaining_audit["physical_test_requirements"],
        "evidence_records": remaining_audit["evidence_records"],
    }
    with _RUNS_LOCK:
        _RUNS[demo_scoped_key(run_id)] = deepcopy(response)
    _emit_auditor_progress(
        progress_callback,
        event_id="audit-finish",
        message=(
            f"Repair run complete: {resolved_count} finding(s) across {resolved_group_count} root-cause group(s) resolved"
            if changed
            else "Repair run complete: no provable change was committed"
        ),
        status="done" if changed or after_counts["structural_blockers"] == 0 else "warning",
        phase="complete",
        blocker_count=after_counts["structural_blockers"],
        resolved_count=resolved_count,
    )
    return response

def _cors_preflight():
    return ("", 204)


@auditor_bp.route("/auditor/run", methods=["POST"])
def auditor_run_endpoint():
    if request.method == "OPTIONS":
        return _cors_preflight()
    try:
        payload = request.get_json(silent=True) or {}
        architecture = payload.get("architecture")
        if not isinstance(architecture, Mapping):
            return jsonify({"ok": False, **frontend_safe_error("A current architecture is required.", "auditor_architecture_required")}), 400
        result = audit_architecture(
            architecture,
            design_revision=payload.get("design_revision") or architecture.get("architecture_revision") or 1,
            existing_evidence=payload.get("existing_evidence") or [],
            dismissals=payload.get("dismissals") or [],
            previous_build_tests=payload.get("build_test_requirements") or [],
            auditor_run_id=_token(payload.get("auditor_run_id")) or None,
        )
        return jsonify({"ok": True, **result})
    except Exception as error:
        log_backend_exception("Auditor run", error)
        return jsonify({"ok": False, **frontend_safe_error("The architecture audit could not be completed.", "auditor_run_failed")}), 500


@auditor_bp.route("/auditor/resolve-safe", methods=["POST"])
def auditor_resolve_safe_endpoint():
    if request.method == "OPTIONS":
        return _cors_preflight()
    try:
        payload = request.get_json(silent=True) or {}
        architecture = payload.get("architecture")
        if not isinstance(architecture, Mapping):
            return jsonify({"ok": False, **frontend_safe_error("A current architecture is required.", "auditor_architecture_required")}), 400

        wants_stream = bool(payload.get("stream")) or "application/x-ndjson" in str(request.headers.get("Accept") or "")
        kwargs = {
            "design_revision": payload.get("design_revision") or architecture.get("architecture_revision") or 1,
            "open_issues": payload.get("open_issues") or None,
            "existing_evidence": payload.get("existing_evidence") or [],
            "selected_operation_ids": payload.get("selected_operation_ids") or [],
            "auditor_run_id": _token(payload.get("auditor_run_id")) or None,
            "allow_model_assist": payload.get("allow_model_assist") is not False,
        }
        if not wants_stream:
            result = resolve_safe_issues(architecture, **kwargs)
            return jsonify({"ok": True, **result})

        event_queue: queue.Queue[Tuple[str, Any]] = queue.Queue()
        started = time.monotonic()

        def push_progress(event: Mapping[str, Any]) -> None:
            event_queue.put(("progress", deepcopy(dict(event))))

        def worker() -> None:
            try:
                result = resolve_safe_issues(
                    architecture,
                    progress_callback=push_progress,
                    **kwargs,
                )
                event_queue.put(("final", {"ok": True, **result}))
            except Exception as error:  # pragma: no cover - exercised through endpoint tests
                log_backend_exception("Auditor resolve safe stream", error)
                event_queue.put(("error", frontend_safe_error(
                    "Safe issue resolution could not be completed.",
                    "auditor_resolve_failed",
                )))

        threading.Thread(target=worker, daemon=True).start()

        @stream_with_context
        def generate():
            heartbeat_index = 0
            while True:
                try:
                    packet_type, data = event_queue.get(timeout=4.0)
                except queue.Empty:
                    heartbeat_index += 1
                    heartbeat = {
                        "id": "audit-heartbeat",
                        "type": "heartbeat",
                        "phase": "working",
                        "status": "active",
                        "message": "Auditor is still working",
                        "detail": "The current repair or validator pass has not finished yet.",
                        "elapsed": round(time.monotonic() - started, 1),
                        "heartbeat_index": heartbeat_index,
                        "timestamp": _utc_now(),
                    }
                    yield json.dumps({"type": "progress", "event": heartbeat}, ensure_ascii=False) + "\n"
                    continue
                if packet_type == "progress":
                    yield json.dumps({"type": "progress", "event": data}, ensure_ascii=False, default=str) + "\n"
                    continue
                if packet_type == "error":
                    yield json.dumps({"type": "error", "data": data, "error": data.get("reason") or data.get("message")}, ensure_ascii=False, default=str) + "\n"
                    break
                yield json.dumps({"type": "final", "data": data}, ensure_ascii=False, default=str) + "\n"
                break

        return Response(
            generate(),
            mimetype="application/x-ndjson",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )
    except Exception as error:
        log_backend_exception("Auditor resolve safe", error)
        return jsonify({"ok": False, **frontend_safe_error("Safe issue resolution could not be completed.", "auditor_resolve_failed")}), 500


@auditor_bp.route("/auditor/propose-operation", methods=["POST"])
def auditor_propose_operation_endpoint():
    if request.method == "OPTIONS":
        return _cors_preflight()
    try:
        payload = request.get_json(silent=True) or {}
        architecture = payload.get("architecture")
        supplied_issue = payload.get("issue")
        if not isinstance(architecture, Mapping) or not isinstance(supplied_issue, Mapping):
            return jsonify({"ok": False, **frontend_safe_error("Architecture and a normalized issue are required.", "auditor_proposal_required")}), 400

        revision = _revision(payload.get("design_revision") or architecture.get("architecture_revision") or 1)
        uploaded_evidence = _bind_uploaded_evidence_to_issue(
            attachment_evidence_records(payload.get("attachments")),
            supplied_issue,
        )
        evidence_records = collect_evidence_records(
            architecture,
            [*(payload.get("existing_evidence") or []), *uploaded_evidence],
        )
        document_context = attachment_context(payload.get("attachments"), max_chars=16000)
        fresh = audit_architecture(
            architecture,
            design_revision=revision,
            existing_evidence=evidence_records,
            dismissals=architecture.get("auditor_dismissals") or [],
            previous_build_tests=architecture.get("build_time_tests") or [],
        )
        canonical = fresh["architecture"]
        issue_id = _token(supplied_issue.get("issue_id"))
        rule_id = _token(supplied_issue.get("rule_id") or supplied_issue.get("code"))
        subject_id = _token(supplied_issue.get("subject_id") or supplied_issue.get("subjectId"))
        issue = next(
            (
                item for item in fresh["issues"]
                if (issue_id and _token(item.get("issue_id")) == issue_id)
                or (
                    rule_id
                    and _token(item.get("rule_id") or item.get("code")) == rule_id
                    and (not subject_id or _token(item.get("subject_id")) == subject_id)
                )
            ),
            None,
        )
        if issue is None:
            material_id = _bom_choice_material_id(supplied_issue, canonical)
            material = _material_map(canonical).get(material_id)
            if material:
                state = _bom_choice_state(material)
                if state["unresolved"]:
                    raw_bom_issue = {
                        "rule_id": "BOM.UNRESOLVED_CHOICE",
                        "severity": "structural_blocker" if bool(supplied_issue.get("blocking")) else "verification",
                        "category": "bom_selection",
                        "subject_type": "material",
                        "subject_id": material_id,
                        "message": _token(supplied_issue.get("message")) or f"Resolve the required BOM choice for {material_id}.",
                        "required_fields": ["exact_part"],
                        "repairability": "deterministic" if state["concrete"] else "needs_lookup",
                        "affected_ids": [material_id],
                        "evidence": [{
                            "exact_part": state["exact_part"],
                            "selected_status": state["status"],
                            "alternatives": state["alternatives"],
                        }],
                    }
                    issue = normalize_auditor_issue(
                        raw_bom_issue,
                        canonical,
                        revision,
                        evidence_records,
                        canonical.get("auditor_dismissals") or [],
                    )
                else:
                    options_count = len(_list(material.get("selection_options")))
                    return jsonify({
                        "ok": True,
                        "issue_resolved": True,
                        "operation": None,
                        "reason": (
                            f"Selected {state['exact_part']} as the provisional first-pass baseline for {material_id}. "
                            + (f"The other {options_count} candidate option(s) remain available for later comparison. " if options_count else "")
                            + "The refreshed audit confirms the BOM now contains one buildable selected item without claiming supplier verification."
                        ),
                        "resolution_kind": "first_pass_bom_default",
                        "audit_refresh": fresh,
                    })

        if issue is None:
            defaulted_rules = {
                "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING",
                "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED",
                "I2C.MISSING_PULLUPS",
                "I2C.PULLUPS_UNKNOWN",
                "POWER.CAPACITY_UNKNOWN",
                "BOM.UNRESOLVED_CHOICE",
            }
            used_first_pass_default = rule_id.upper() in defaulted_rules
            deterministic_repair_rules = {
                "REPAIR.UNIQUE_COMPATIBLE_POWER_SUPPLY",
                "REPAIR.UNIQUE_COMPATIBLE_POWER_RETURN",
                "REPAIR.MISSING_OPERATING_RETURN",
                "REPAIR.STANDARD_USB_HOST_POWER",
                "REPAIR.DECLARED_SIGNAL_INTERFACE_KIND",
            }
            repair_log = [
                item for item in _list(canonical.get("repair_log"))
                if isinstance(item, Mapping)
            ]
            used_deterministic_repair = any(
                _token(item.get("rule")) in deterministic_repair_rules
                for item in repair_log
            ) and rule_id.upper() in {
                "POWER.MISSING_POSITIVE",
                "POWER.MISSING_RETURN",
                "GRAPH.ISOLATED_LIVE_COMPONENT",
            }
            if used_first_pass_default:
                reason = (
                    "Applied the conservative first-pass engineering default, updated the live architecture, and reran the authoritative audit. "
                    "The selected blocker is resolved; the inferred value remains explicitly provisional and its alternatives are retained where applicable."
                )
                resolution_kind = "first_pass_engineering_default"
            elif used_deterministic_repair:
                reason = (
                    "The authoritative architecture compiler completed the unique compatible supply/return or host-powered harness path, "
                    "updated the live graph, and reran validation. The selected structural blocker is resolved. Exact current capacity, "
                    "connector details, and supplier ratings remain visible verification items rather than hidden assumptions."
                )
                resolution_kind = "deterministic_architecture_repair"
            else:
                reason = "The refreshed audit verified that this saved blocker is obsolete and removed its stale card. No design mutation is needed."
                resolution_kind = "verified_stale_issue"
            return jsonify({
                "ok": True,
                "issue_resolved": True,
                "operation": None,
                "reason": reason,
                "resolution_kind": resolution_kind,
                "audit_refresh": fresh,
            })

        related_cluster = _related_issue_cluster(issue, fresh["issues"])
        rejected: List[str] = []
        deterministic = propose_operation(issue, canonical, revision)
        if deterministic:
            deterministic = deepcopy(dict(deterministic))
            deterministic["approval_required"] = True
            deterministic["issue_category"] = _token(issue.get("category")) or "automatically_repairable"
            preview = _operation_effectiveness_preview(
                canonical,
                deterministic,
                issue,
                revision=revision,
                evidence_records=evidence_records,
                target_issues=related_cluster,
            )
            if preview["effective"]:
                return jsonify({
                    "ok": True,
                    "operation": deterministic,
                    "reason": (
                        f"Deterministic repair dry-run removed all {len(related_cluster)} finding(s) in the root-cause group."
                        if len(related_cluster) > 1
                        else "Deterministic repair dry-run removed the selected issue."
                    ),
                    "repair_group_id": _issue_cluster_key(issue),
                    "target_issue_ids": [_token(item.get("issue_id")) for item in related_cluster if _token(item.get("issue_id"))],
                    "proposal_source": "deterministic",
                    "proposal_preview": preview,
                    "rejected_reasons": [],
                })
            rejected.append(preview["reason"] or "deterministic proposal did not resolve the selected issue")

        try:
            result = propose_bounded_llm_operation(
                canonical,
                issue,
                design_revision=revision,
                existing_evidence=evidence_records,
                related_issues=related_cluster,
                repair_context="\n".join([
                    (
                        f"Propose one atomic bounded repair that removes all {len(related_cluster)} coupled findings in this root-cause group."
                        if len(related_cluster) > 1
                        else "Propose a bounded repair that removes this exact selected issue."
                    ),
                    (
                        "USER-UPLOADED DOCUMENT TEXT FOR THIS SELECTED ISSUE:\n"
                        + document_context
                        if document_context
                        else "No user-uploaded document text was attached to this proposal request."
                    ),
                    *(f"PRIOR FAILED PREVIEW: {reason}" for reason in rejected[-3:]),
                ]),
            )
        except Exception as error:
            # The direct blocker resolver must remain usable when the focused
            # planner is temporarily unavailable.  Continue into the bounded
            # redesign / concrete-input path instead of turning the button into
            # a generic 500 error.
            result = {"operation": None, "rejected_reasons": [f"focused_planner_error:{type(error).__name__}"]}
        operation = result.get("operation")
        if operation:
            operation = deepcopy(dict(operation))
            operation["approval_required"] = True
            preview = _operation_effectiveness_preview(
                canonical,
                operation,
                issue,
                revision=revision,
                evidence_records=evidence_records,
                target_issues=related_cluster,
            )
            if preview["effective"]:
                return jsonify({
                    "ok": True,
                    **result,
                    "operation": operation,
                    "repair_group_id": _issue_cluster_key(issue),
                    "target_issue_ids": [_token(item.get("issue_id")) for item in related_cluster if _token(item.get("issue_id"))],
                    "proposal_source": "focused_planner",
                    "proposal_preview": preview,
                    "rejected_reasons": [],
                })
            rejected.append(preview["reason"] or "focused proposal did not resolve the selected issue")
        rejected.extend(_token(value) for value in _list(result.get("rejected_reasons")) if _token(value))

        resolution_path = _issue_resolution_path(issue)
        redesign_issue = _cluster_planner_issue(related_cluster)
        redesign = propose_architecture_redesign_options(
            canonical,
            redesign_issue,
            design_revision=revision,
            existing_evidence=evidence_records,
            repair_failures=rejected,
            user_request=(
                f"Resolve all {len(related_cluster)} coupled findings as one smallest trustworthy local architecture redesign."
                if len(related_cluster) > 1
                else "Resolve the selected blocker with the smallest trustworthy local architecture redesign."
            ),
            document_context=document_context,
        )
        rejected.extend(_token(value) for value in _list(redesign.get("rejected_reasons")) if _token(value))
        redesign_options = [item for item in _list(redesign.get("options")) if isinstance(item, Mapping)]
        if redesign_options:
            recommended = next((item for item in redesign_options if item.get("recommended")), redesign_options[0])
            summary = _token(redesign.get("message")) or (
                "A one-line repair could not be proven, so Maverick prepared local architecture alternatives and dry-ran each one against the selected blocker."
            )
            return jsonify({
                "ok": True,
                "operation": None,
                "reason": summary,
                "message": summary,
                "proposal_source": "architecture_redesign",
                "decision_request": {
                    "id": _operation_id("decision", _token(issue.get("issue_id")), "redesign", revision),
                    "issue_id": _token(issue.get("issue_id")),
                    "title": f"Resolve {issue.get('rule_id') or issue.get('issue_id')}",
                    "summary": summary,
                    "blockers": redesign.get("blockers") or [{
                        "rule_id": _token(issue.get("rule_id")),
                        "subject_id": _token(issue.get("subject_id")),
                        "explanation": _token(issue.get("message")),
                    }],
                    "options": redesign_options,
                    "unresolved_questions": redesign.get("unresolved_questions") or [],
                    "recommended_option_id": _token(recommended.get("id")),
                    "base_revision": revision,
                },
                "resolution_path": resolution_path,
                "rejected_reasons": [],
            })

        recovery = propose_architecture_recovery_option(
            canonical,
            issue,
            related_issues=related_cluster,
            design_revision=revision,
            existing_evidence=evidence_records,
            repair_failures=rejected,
            user_request=(
                f"Recover the architecture while preserving the original project intent and resolve all {len(related_cluster)} coupled findings."
                if len(related_cluster) > 1
                else "Recover the architecture while preserving the original project intent and resolve the selected blocker."
            ),
            document_context=document_context,
        )
        rejected.extend(_token(value) for value in _list(recovery.get("rejected_reasons")) if _token(value))
        recovery_options = [item for item in _list(recovery.get("options")) if isinstance(item, Mapping)]
        if recovery_options:
            recommended = recovery_options[0]
            summary = _token(recovery.get("message")) or (
                "All bounded repairs failed, so Maverick generated a complete recovery candidate from the locked requirements and proved it in a full dry-run."
            )
            return jsonify({
                "ok": True,
                "operation": None,
                "reason": summary,
                "message": summary,
                "proposal_source": "architecture_recovery",
                "decision_request": {
                    "id": _operation_id("decision", _token(issue.get("issue_id")), "recovery", revision),
                    "issue_id": _token(issue.get("issue_id")),
                    "title": "Architecture recovery required",
                    "summary": summary,
                    "blockers": [{
                        "rule_id": _token(item.get("rule_id") or item.get("code")),
                        "subject_id": _token(item.get("subject_id")),
                        "explanation": _token(item.get("message")),
                    } for item in related_cluster],
                    "options": recovery_options,
                    "unresolved_questions": [],
                    "recommended_option_id": _token(recommended.get("id")),
                    "base_revision": revision,
                },
                "resolution_path": resolution_path,
                "rejected_reasons": [],
                "recovery_planner_invoked": True,
            })

        friendly_failure, safe_failure_codes = _friendly_repair_failure_summary(rejected)
        unresolved_questions = [
            _token(value) for value in _list(redesign.get("unresolved_questions")) if _token(value)
        ]
        next_action = _token(resolution_path.get("next_action"))
        message = (
            f"No automatic edit was proven for {issue.get('rule_id') or issue.get('issue_id')}. "
            f"{friendly_failure} The project was not changed. Next step: {next_action}"
        )
        return jsonify({
            "ok": True,
            "operation": None,
            "reason": message,
            "message": message,
            "decision_request": None,
            "resolution_path": resolution_path,
            "unresolved_questions": unresolved_questions,
            "rejected_reasons": safe_failure_codes,
        })
    except Exception as error:
        log_backend_exception("Auditor propose operation", error)
        return jsonify({"ok": False, **frontend_safe_error("A bounded repair operation could not be proposed.", "auditor_proposal_failed")}), 500



def _compact_architecture_chat_context(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "title": _token(architecture.get("title")),
        "summary": _token(architecture.get("summary")),
        "components": [
            {
                "id": _token(item.get("id")),
                "label": _token(item.get("label") or item.get("name")),
                "type": _token(item.get("type")),
                "role": _token(item.get("role")),
                "voltage": _token(item.get("voltage")),
                "pins": _list(item.get("pins"))[:24],
                "interfaces": _list(item.get("interfaces"))[:16],
                "verification_status": _token(item.get("verification_status")),
            }
            for item in _list(architecture.get("components"))[:60]
            if isinstance(item, Mapping)
        ],
        "connections": [
            {
                "id": _token(item.get("id")),
                "from": _token(item.get("from") or item.get("source_component_id")),
                "to": _token(item.get("to") or item.get("target_component_id")),
                "from_pin": _token(item.get("from_pin")),
                "to_pin": _token(item.get("to_pin")),
                "label": _token(item.get("label")),
                "kind": _token(item.get("kind") or item.get("wire_kind")),
                "compatibility_status": _token(item.get("compatibility_status")),
            }
            for item in _list(architecture.get("connections"))[:120]
            if isinstance(item, Mapping)
        ],
    }


def _auditor_repair_intent(value: Any) -> bool:
    text = _token(value).lower()
    if not text:
        return False
    # Do not treat every occurrence of "do not" as a refusal. Issue-panel
    # prompts intentionally say "do not offer it unless the dry-run passes",
    # which is a repair request with a safety constraint. Only explicit
    # prohibitions on changing the design suppress repair mode.
    negative = bool(
        re.search(r"\b(?:not yet|explain only|just explain|why only|diagnose only)\b", text)
        or re.search(
            r"\b(?:do not|don't|dont)\s+(?:change|modify|apply|fix|repair|resolve|edit|mutate|touch)\b",
            text,
        )
    )
    positive = re.search(
        r"\b(?:fix|repair|resolve|solve|solution|address|clear|apply|approve|approved|approval|proceed|go ahead|make the change|make this change|make the fix|do it|what should i do|how should|help me)\b",
        text,
    )
    return bool(positive and not negative)


def _auditor_explain_only_intent(value: Any) -> bool:
    text = _token(value).lower()
    return bool(re.search(
        r"\b(?:why|explain|explain only|just explain|what does this mean|diagnose only|do not change|don't change|dont change)\b",
        text,
    ))


def _humanize_required_field(value: Any) -> str:
    tokenized = _token(value).lower()
    labels = {
        "return_connection": "the return/ground connection",
        "positive_connection": "the positive supply connection",
        "power_connection": "the power connection",
        "sda_connection": "the SDA connection",
        "scl_connection": "the SCL connection",
        "sck_connection": "the SCK connection",
        "miso_connection": "the MISO connection",
        "mosi_connection": "the MOSI connection",
        "cs_connection": "the chip-select connection",
        "unique_chip_select": "a unique chip-select assignment",
        "tx_connection": "the UART TX connection",
        "rx_connection": "the UART RX connection",
        "d_connection": "the missing USB data conductor",
        "canh_connection": "the CANH connection",
        "canl_connection": "the CANL connection",
        "mechanical_connection_classification": "the mechanical relationship classification",
    }
    return labels.get(tokenized, tokenized.replace("_", " ") or "the requested evidence")


def _issue_resolution_path(issue: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the concrete next step when no safe mutation can run yet."""
    category = _token(issue.get("category"))
    required_fields = [
        _token(value) for value in _list(issue.get("required_fields")) if _token(value)
    ]
    if category == "repairable_after_lookup":
        detail = ", ".join(_humanize_required_field(value) for value in required_fields) if required_fields else "the exact component ratings, pins, or topology evidence named by the validator"
        return {
            "status": "needs_evidence",
            "required_fields": required_fields,
            "next_action": f"Provide or verify {detail}. Then rerun this issue so I can dry-run a bounded edit without inventing hardware facts.",
        }
    if category == "requires_user_decision":
        detail = ", ".join(_humanize_required_field(value) for value in required_fields) if required_fields else "the intended topology or component behavior"
        return {
            "status": "needs_decision",
            "required_fields": required_fields,
            "next_action": f"Choose {detail}. State the choice in the next message and I will translate it into a bounded, approval-gated edit.",
        }
    if category == "requires_physical_test":
        detail = ", ".join(_humanize_required_field(value) for value in required_fields) if required_fields else "the measurement requested by the validator"
        return {
            "status": "needs_build_test",
            "required_fields": required_fields,
            "next_action": f"Run and record {detail}. Attach the result so I can update the evidence state without pretending the test was performed.",
        }
    return {
        "status": "needs_input",
        "required_fields": required_fields,
        "next_action": (
            "Provide or verify " + ", ".join(_humanize_required_field(value) for value in required_fields) + "."
            if required_fields
            else "Confirm the exact endpoint IDs or attach the relevant datasheet so the repair can be bounded without inventing hardware facts."
        ),
    }


def _select_chat_issue(
    issues: Sequence[Mapping[str, Any]],
    selected_id: str,
    request_text: str,
    messages: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    if selected_id:
        selected = next((item for item in issues if _token(item.get("issue_id")) == selected_id), None)
        if selected:
            return selected
    searchable = " ".join([
        _token(request_text),
        *(_token(item.get("content")) for item in messages[-6:] if isinstance(item, Mapping)),
    ]).lower()
    explicit = [
        issue for issue in issues
        if _token(issue.get("issue_id")) and _token(issue.get("issue_id")).lower() in searchable
    ]
    if len(explicit) == 1:
        return explicit[0]
    by_rule = [
        issue for issue in issues
        if _token(issue.get("rule_id")) and _token(issue.get("rule_id")).lower() in searchable
    ]
    return by_rule[0] if len(by_rule) == 1 else None



def _architecture_design_digest(architecture: Mapping[str, Any] | None) -> str:
    """Hash design-bearing fields while ignoring transient validation/UI metadata."""
    source = architecture if isinstance(architecture, Mapping) else {}
    payload = {
        "components": deepcopy(_list(source.get("components"))),
        "connections": deepcopy(_list(source.get("connections"))),
        "materials": deepcopy(_list(source.get("materials"))),
        "workflow_steps": deepcopy(_list(source.get("workflow_steps"))),
        "safety_notes": deepcopy(_list(source.get("safety_notes"))),
        "assumptions": deepcopy(_list(source.get("assumptions"))),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _release_zero_blocker_recovery_architecture(
    architecture: Mapping[str, Any],
    *,
    revision: int,
) -> tuple[dict | None, list]:
    """Run the same generation release authority after deterministic recovery.

    A manual retry must never return a graph as "clear" unless that exact graph
    also satisfies the production gate and canonical release contract.
    """
    from architecture import service as architecture_service

    candidate = {
        "mode": "architecture",
        "message": "Deterministic architecture recovery completed.",
        "architecture": deepcopy(dict(architecture)),
    }
    gated, blockers = architecture_service.validate_and_gate_architecture(
        candidate,
        messages=[],
    )
    if blockers:
        return None, deepcopy(blockers)
    finalized = architecture_service.finalize_generated_architecture_canonical_authority(
        gated,
        messages=[],
    )
    released = apply_candidate_release_contract(
        finalized,
        base_revision=revision,
        generation_attempts=[{
            "tier": "manual_recovery_revalidation",
            "status": "zero_blockers",
        }],
    )
    released_architecture = released.get("architecture") or {}
    release_blockers = _list(released_architecture.get("structural_blockers"))
    if not released_architecture.get("commit_allowed") or release_blockers:
        return None, deepcopy(release_blockers)
    return deepcopy(released_architecture), []


@auditor_bp.route("/auditor/recover-architecture", methods=["POST"])
def auditor_recover_architecture_endpoint():
    """Generate an approval-gated full recovery snapshot on explicit user request.

    This is intentionally separate from resolve-safe. It gives the user a manual
    escape hatch when deterministic, focused, or local redesign paths cannot
    commit a validator-proven transaction. The current architecture is never
    mutated by this endpoint.
    """
    if request.method == "OPTIONS":
        return _cors_preflight()
    try:
        payload = request.get_json(silent=True) or {}
        architecture = payload.get("architecture")
        if not isinstance(architecture, Mapping):
            return jsonify({"ok": False, **frontend_safe_error(
                "A current architecture is required.",
                "auditor_architecture_required",
            )}), 400

        revision = _revision(payload.get("design_revision") or architecture.get("architecture_revision") or 1)
        uploaded_evidence = attachment_evidence_records(payload.get("attachments"))
        evidence_records = collect_evidence_records(
            architecture,
            [*(payload.get("existing_evidence") or []), *uploaded_evidence],
        )
        fresh = audit_architecture(
            architecture,
            design_revision=revision,
            existing_evidence=evidence_records,
            dismissals=architecture.get("auditor_dismissals") or [],
            previous_build_tests=architecture.get("build_time_tests") or [],
        )
        canonical = fresh["architecture"]
        issues = [
            issue for issue in _list(fresh.get("issues"))
            if isinstance(issue, Mapping)
            and (
                bool(issue.get("blocking"))
                or "structural" in _token(issue.get("severity"))
            )
        ]
        if not issues:
            released_architecture, release_blockers = _release_zero_blocker_recovery_architecture(
                canonical,
                revision=revision,
            )
            if released_architecture is None:
                # Fail closed if the canonical release authority disagrees. This
                # should be unreachable now that both paths share preprocessing,
                # but surfacing the disagreement is safer than telling the UI
                # the candidate is clear.
                return jsonify({
                    "ok": True,
                    "status": "recovery_not_proven",
                    "message": "Deterministic revalidation cleared the Auditor findings, but canonical release still reported a structural blocker. The working architecture remains unchanged.",
                    "audit_refresh": fresh,
                    "remaining_blockers": release_blockers,
                    "design_revision": revision,
                })

            source_had_blockers = bool(_list(architecture.get("structural_blockers")))
            design_changed = _architecture_design_digest(architecture) != _architecture_design_digest(released_architecture)
            recovered = bool(source_had_blockers or design_changed)
            status = "recovered_zero_blockers" if recovered else "already_clear"
            message = (
                "Maverick applied the shared deterministic architecture repair pass, revalidated the repaired graph at zero structural blockers, and finalized canonical release."
                if recovered
                else "The current architecture already satisfies the canonical zero-blocker release contract; no recovery is required."
            )
            return jsonify({
                "ok": True,
                "status": status,
                "message": message,
                "architecture": released_architecture,
                "audit_refresh": fresh,
                "design_revision": int(released_architecture.get("architecture_revision") or revision),
                "deterministic_repair_completed": recovered,
                "canonical_ready": True,
            })

        supplied_issue = payload.get("issue") if isinstance(payload.get("issue"), Mapping) else {}
        supplied_issue_id = _token(supplied_issue.get("issue_id") or supplied_issue.get("id"))
        supplied_rule_id = _token(supplied_issue.get("rule_id") or supplied_issue.get("code"))
        supplied_subject_id = _token(supplied_issue.get("subject_id") or supplied_issue.get("subjectId"))
        selected_issue = next((
            issue for issue in issues
            if (supplied_issue_id and _token(issue.get("issue_id") or issue.get("id")) == supplied_issue_id)
            or (
                supplied_rule_id
                and _token(issue.get("rule_id") or issue.get("code")) == supplied_rule_id
                and (not supplied_subject_id or _token(issue.get("subject_id")) == supplied_subject_id)
            )
        ), None)
        if selected_issue is None:
            selected_issue = next((issue for issue in issues if issue.get("is_root_cause_representative") is not False), issues[0])

        related_issues = _related_issue_cluster(selected_issue, issues)
        document_context = attachment_context(payload.get("attachments"), max_chars=16000)
        recovery = propose_architecture_recovery_option(
            canonical,
            selected_issue,
            related_issues=related_issues,
            design_revision=revision,
            existing_evidence=evidence_records,
            repair_failures=["manual_architecture_recovery_requested"],
            user_request=_token(payload.get("request")) or (
                "Generate a complete recovery architecture from the locked requirements. "
                "Preserve user evidence and history, remove the current root-cause blockers, "
                "and require explicit approval before replacement."
            ),
            document_context=document_context,
        )
        recovery_options = [item for item in _list(recovery.get("options")) if isinstance(item, Mapping)]
        if not recovery_options:
            rejected = [_token(value) for value in _list(recovery.get("rejected_reasons")) if _token(value)]
            return jsonify({
                "ok": True,
                "status": "recovery_not_proven",
                "message": _token(recovery.get("message")) or (
                    "Maverick generated a recovery candidate but could not prove that it reduced the structural blocker set. "
                    "The current project is unchanged."
                ),
                "rejected_reasons": rejected,
                "audit_refresh": fresh,
                "issue_id": _token(selected_issue.get("issue_id")),
                "design_revision": revision,
                "recovery_planner_invoked": True,
            })

        recommended = next((item for item in recovery_options if item.get("recommended")), recovery_options[0])
        recovery_text = _token(recovery.get("message")) or (
            "Maverick generated a complete recovery architecture from the locked requirements and proved it against the authoritative validator."
        )
        return jsonify({
            "ok": True,
            "status": "awaiting_user_approval",
            "message": recovery_text + " Review and explicitly approve the recovery snapshot before it replaces the current architecture.",
            "issue_id": _token(selected_issue.get("issue_id")),
            "proposal_source": "architecture_recovery",
            "decision_request": {
                "id": _operation_id("decision", _token(selected_issue.get("issue_id")), "manual_recovery", revision),
                "issue_id": _token(selected_issue.get("issue_id")),
                "title": "Architecture recovery required",
                "summary": recovery_text,
                "blockers": [{
                    "rule_id": _token(item.get("rule_id") or item.get("code")),
                    "subject_id": _token(item.get("subject_id")),
                    "explanation": _token(item.get("message")),
                } for item in related_issues],
                "options": recovery_options,
                "unresolved_questions": [],
                "recommended_option_id": _token(recommended.get("id")),
                "base_revision": revision,
            },
            "evidence_records": evidence_records,
            "design_revision": revision,
            "recovery_planner_invoked": True,
            "manual_recovery": True,
        })
    except Exception as error:
        log_backend_exception("Auditor manual architecture recovery", error)
        return jsonify({"ok": False, **frontend_safe_error(
            "Architecture recovery could not be prepared. The current project is unchanged.",
            "auditor_recovery_failed",
        )}), 500


@auditor_bp.route("/auditor/chat", methods=["POST"])
def auditor_chat_endpoint():
    if request.method == "OPTIONS":
        return _cors_preflight()
    try:
        payload = request.get_json(silent=True) or {}
        architecture = payload.get("architecture")
        if not isinstance(architecture, Mapping):
            return jsonify({"ok": False, **frontend_safe_error("A current architecture is required.", "auditor_architecture_required")}), 400

        revision = _revision(payload.get("design_revision") or architecture.get("architecture_revision") or 1)
        selected_issue_raw = payload.get("selected_issue")
        selected_issue_id_hint = _token(payload.get("selected_issue_id"))
        evidence_issue = selected_issue_raw if isinstance(selected_issue_raw, Mapping) else next((
            item for item in _list(payload.get("issues"))
            if isinstance(item, Mapping)
            and selected_issue_id_hint
            and _token(item.get("issue_id") or item.get("id")) == selected_issue_id_hint
        ), None)
        existing_evidence = [item for item in _list(payload.get("existing_evidence")) if isinstance(item, Mapping)]
        uploaded_evidence = _bind_uploaded_evidence_to_issue(
            attachment_evidence_records(payload.get("attachments")),
            evidence_issue,
        )
        evidence_records = collect_evidence_records(architecture, [*existing_evidence, *uploaded_evidence])
        document_context = attachment_context(payload.get("attachments"), max_chars=16000)

        # Always re-run the authoritative engine before answering. The sidebar
        # may contain an issue from an older revision or an older validator
        # build; the agent must never plan against a stale blocker.
        fresh_audit = audit_architecture(
            architecture,
            design_revision=revision,
            existing_evidence=evidence_records,
            dismissals=architecture.get("auditor_dismissals") or [],
            previous_build_tests=architecture.get("build_time_tests") or [],
        )
        canonical = fresh_audit["architecture"]
        issues = fresh_audit["issues"]

        messages = [
            {"role": _token(item.get("role")), "content": _token(item.get("content"))[:5000]}
            for item in _list(payload.get("messages"))[-12:]
            if isinstance(item, Mapping) and _token(item.get("content"))
        ]
        selected_id = _token(selected_issue_raw.get("issue_id")) if isinstance(selected_issue_raw, Mapping) else _token(payload.get("selected_issue_id"))
        if isinstance(selected_issue_raw, Mapping) and not selected_id:
            selected_id = _issue_id(selected_issue_raw)
        request_text = _token(payload.get("message"))
        selected_issue = _select_chat_issue(issues, selected_id, request_text, messages)

        # A selected issue that disappeared during the fresh validation pass is
        # already resolved. Return the refreshed audit so the frontend removes
        # the stale card immediately instead of asking a large model to invent a
        # repair for a validator false positive. Match by rule/subject as well as
        # the public issue ID because older sidebar payloads did not always carry
        # ``issue_id``.
        if selected_issue is None and (selected_id or isinstance(selected_issue_raw, Mapping)):
            supplied = [item for item in _list(payload.get("issues")) if isinstance(item, Mapping)]
            stale = next((item for item in supplied if _token(item.get("issue_id")) == selected_id), None)
            stale = stale or (selected_issue_raw if isinstance(selected_issue_raw, Mapping) else None)
            stale_rule = _token((stale or {}).get("rule_id") or (stale or {}).get("code") or (stale or {}).get("id"))
            stale_subject = _token((stale or {}).get("subject_id") or (stale or {}).get("subjectId"))
            still_present = any(
                _token(item.get("rule_id") or item.get("code") or item.get("id")) == stale_rule
                and _token(item.get("subject_id") or item.get("subjectId")) == stale_subject
                for item in issues
            ) if stale_rule and stale_subject else False
            if stale and not still_present:
                # Legacy service-level BOM diagnostics used a generated
                # ``service_validation_*`` ID and the generic Architecture
                # subject.  The typed auditor therefore could not find the
                # selected card and incorrectly answered "no longer reports".
                # Rebind that card to the actual material and either prepare a
                # bounded status repair or prove why the card is stale.
                material_id = _bom_choice_material_id(stale, canonical)
                material = _material_map(canonical).get(material_id)
                if material:
                    state = _bom_choice_state(material)
                    if state["unresolved"]:
                        raw_bom_issue = {
                            "rule_id": "BOM.UNRESOLVED_CHOICE",
                            "severity": "structural_blocker" if bool(stale.get("blocking")) else "verification",
                            "category": "bom_selection",
                            "subject_type": "material",
                            "subject_id": material_id,
                            "message": _token(stale.get("message")) or f"Resolve the required BOM choice for {material_id}.",
                            "required_fields": ["exact_part"],
                            "repairability": "deterministic" if state["concrete"] else "needs_lookup",
                            "affected_ids": [material_id],
                            "evidence": [{
                                "exact_part": state["exact_part"],
                                "selected_status": state["status"],
                                "alternatives": state["alternatives"],
                            }],
                        }
                        selected_issue = normalize_auditor_issue(
                            raw_bom_issue,
                            canonical,
                            revision,
                            evidence_records,
                            canonical.get("auditor_dismissals") or [],
                        )
                        selected_id = _token(selected_issue.get("issue_id"))
                    else:
                        resolved_id = selected_id or _issue_id(stale)
                        options_count = len(_list(material.get("selection_options")))
                        detail = (
                            f"Selected {state['exact_part']} as the provisional first-pass baseline for {material_id}. "
                            + (f"The other {options_count} candidate option(s) remain available for later comparison. " if options_count else "")
                            + "The refreshed audit confirms the BOM now contains one buildable selected item, so the blocker is cleared without claiming supplier verification."
                        )
                        return jsonify({
                            "ok": True,
                            "message": detail,
                            "issue_id": resolved_id,
                            "issue_resolved": True,
                            "resolution_kind": "verified_stale_bom_blocker",
                            "operation": None,
                            "rejected_reasons": [],
                            "evidence_records": evidence_records,
                            "design_revision": revision,
                            "audit_refresh": fresh_audit,
                        })

            if stale and not still_present and selected_issue is None:
                defaulted_rules = {
                    "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING",
                    "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED",
                    "I2C.MISSING_PULLUPS",
                    "I2C.PULLUPS_UNKNOWN",
                    "POWER.CAPACITY_UNKNOWN",
                    "BOM.UNRESOLVED_CHOICE",
                }
                if stale_rule.upper() in defaulted_rules or _token((stale or {}).get("message")).lower().find("unresolved bom choice") >= 0:
                    detail = (
                        "Applied the conservative first-pass engineering default, updated the live architecture, and reran the authoritative audit. "
                        "The selected blocker is now resolved; the inferred value remains explicitly provisional and its alternatives are retained where applicable."
                    )
                else:
                    detail = (
                        "The refreshed audit verified that this saved blocker is obsolete and removed the stale card. "
                        "No architecture mutation is required for this revision."
                    )
                if stale_rule == "POWER.MISSING_RETURN":
                    component_connections = [
                        item for item in _list(canonical.get("connections"))
                        if isinstance(item, Mapping)
                        and stale_subject in {
                            _token(item.get("from") or item.get("source_component_id")),
                            _token(item.get("to") or item.get("target_component_id")),
                        }
                        and _token(item.get("protocol")).lower() == "usb"
                        and {"positive", "return"}.issubset(set(item.get("power_conductors") or []))
                    ]
                    if component_connections:
                        connection_id = _token(component_connections[0].get("id")) or "the USB connection"
                        detail = (
                            f"The authoritative validator now recognizes {connection_id} as a composite USB host/device cable carrying VBUS, GND, D+, and D-. "
                            "That provides the sensor return through the host's existing ground path, so no new wire or datasheet-only fiction is needed."
                        )
                resolved_id = selected_id or _issue_id(stale)
                return jsonify({
                    "ok": True,
                    "message": detail,
                    "issue_id": resolved_id,
                    "issue_resolved": True,
                    "resolution_kind": "deterministic_revalidation",
                    "operation": None,
                    "rejected_reasons": [],
                    "evidence_records": evidence_records,
                    "design_revision": revision,
                    "audit_refresh": fresh_audit,
                })

        # A message sent from an issue-focused auditor panel is presumed to ask
        # for a resolution unless the user explicitly asks for explanation only.
        # This makes the first prompt useful instead of forcing a second "fix it"
        # turn after the issue is already selected.
        repair_requested = _auditor_repair_intent(request_text) or (
            selected_issue is not None and not _auditor_explain_only_intent(request_text)
        )
        if repair_requested and selected_issue is None:
            structural = [
                item for item in issues
                if _public_severity(item.get("severity")) == "structural_blockers"
                or item.get("blocking") is True
            ]
            if len(structural) == 1:
                selected_issue = structural[0]
            elif len(structural) > 1:
                ranked = structural[:4]
                choices = "; ".join(
                    f"{item.get('rule_id') or item.get('issue_id')}: {item.get('message')}"
                    for item in ranked
                )
                return jsonify({
                    "ok": True,
                    "message": f"There are multiple open structural blockers, so a single safe transaction needs one target. Recommended order: {choices}. Select the first issue and I will immediately dry-run its bounded repair.",
                    "issue_id": "",
                    "operation": None,
                    "rejected_reasons": ["multiple_structural_blockers_require_issue_selection"],
                    "suggested_issue_id": _token(ranked[0].get("issue_id")) if ranked else "",
                    "evidence_records": evidence_records,
                    "design_revision": revision,
                })
        repair_failures: List[str] = []

        # Repair requests use the shortest, most reliable path: deterministic
        # proposal first, then one focused bounded planner. Every candidate is
        # dry-run through the real executor and must remove the selected issue
        # before it is shown to the user.
        if repair_requested and selected_issue is not None:
            candidates: List[Tuple[Mapping[str, Any], str]] = []
            deterministic = propose_operation(selected_issue, canonical, revision)
            if deterministic:
                deterministic = deepcopy(dict(deterministic))
                deterministic["approval_required"] = True
                deterministic["issue_category"] = _token(selected_issue.get("category")) or "automatically_repairable"
                candidates.append((deterministic, "deterministic"))

            for operation, source in candidates:
                preview = _operation_effectiveness_preview(
                    canonical,
                    operation,
                    selected_issue,
                    revision=revision,
                    evidence_records=evidence_records,
                )
                if preview["effective"]:
                    return jsonify({
                        "ok": True,
                        "message": f"I prepared a bounded repair for {selected_issue.get('rule_id') or selected_issue.get('issue_id')}: {_token(operation.get('reason')).rstrip('.')}. I dry-ran it against revision {revision} and confirmed that the selected issue is removed. Review the proposed change before applying it.",
                        "issue_id": _token(selected_issue.get("issue_id")),
                        "operation": operation,
                        "proposal_source": source,
                        "proposal_preview": preview,
                        "rejected_reasons": [],
                        "evidence_records": evidence_records,
                        "design_revision": revision,
                    })
                repair_failures.append(preview["reason"] or "deterministic proposal did not resolve the selected issue")

            resolution_path = _issue_resolution_path(selected_issue)
            category = _token(selected_issue.get("category"))
            has_issue_evidence = bool(_list(selected_issue.get("evidence_ids")))

            related_cluster = _related_issue_cluster(selected_issue, issues)
            related_context = " | ".join(
                f"{_token(item.get('rule_id'))}: {_token(item.get('message'))}"
                for item in related_cluster
            )
            focused_context = "\n".join([
                f"USER REQUEST: {request_text}",
                f"COUPLED FINDINGS FOR THIS REPAIR: {related_context}",
                "When several findings describe alternate protocols on one component, select one operating transport and resolve the cluster atomically instead of wiring every supported interface.",
                "The operation must remove the selected rule/subject in a transactional dry-run.",
                "Use graph evidence first. If the issue is a normalization/classification false positive, propose the smallest bounded metadata/topology correction supported by existing IDs. If a real hardware fact or user choice is missing, return operation=null and identify the exact missing input.",
                f"CURRENT ISSUE CATEGORY: {category or 'unknown'}",
                f"ISSUE HAS ATTACHED EVIDENCE: {has_issue_evidence}",
                (
                    "USER-UPLOADED DOCUMENT TEXT FOR THIS SELECTED ISSUE:\n" + document_context
                    if document_context
                    else "No user-uploaded document text was attached to this request."
                ),
                f"FALLBACK NEXT ACTION: {resolution_path['next_action']}",
                *(f"PRIOR FAILED PREVIEW: {reason}" for reason in repair_failures[-3:]),
            ])
            for attempt in range(2):
                try:
                    focused = propose_bounded_llm_operation(
                        canonical,
                        selected_issue,
                        design_revision=revision,
                        existing_evidence=evidence_records,
                        repair_context=focused_context,
                    )
                except Exception as error:
                    # A focused planner outage is a failed candidate, not an
                    # auditor failure. Continue into the local redesign phase
                    # and ultimately return an actionable next step.
                    repair_failures.append(
                        f"focused_planner_error:{type(error).__name__}:{_token(error)}"
                    )
                    focused_context += (
                        f"\nFAILED ATTEMPT {attempt + 1}: the focused planner could not complete ({_token(error)})."
                    )
                    continue
                operation = focused.get("operation")
                focused_reason = _token(focused.get("reason"))
                if operation:
                    operation = deepcopy(dict(operation))
                    operation["approval_required"] = True
                    preview = _operation_effectiveness_preview(
                        canonical,
                        operation,
                        selected_issue,
                        revision=revision,
                        evidence_records=evidence_records,
                    )
                    if preview["effective"]:
                        return jsonify({
                            "ok": True,
                            "message": f"I prepared a bounded repair for {selected_issue.get('rule_id') or selected_issue.get('issue_id')}: {_token(operation.get('reason')).rstrip('.')}. I dry-ran it against revision {revision} and confirmed that the selected issue is removed. Review the proposed change before applying it.",
                            "issue_id": _token(selected_issue.get("issue_id")),
                            "operation": operation,
                            "proposal_source": "focused_planner",
                            "proposal_preview": preview,
                            "rejected_reasons": [],
                            "evidence_records": evidence_records,
                            "design_revision": revision,
                        })
                    repair_failures.append(preview["reason"] or "focused proposal did not resolve the selected issue")
                else:
                    if focused_reason:
                        repair_failures.append(focused_reason)
                    repair_failures.extend(_token(value) for value in _list(focused.get("rejected_reasons")) if _token(value))
                focused_context += "\n" + "\n".join(f"FAILED ATTEMPT {attempt + 1}: {reason}" for reason in repair_failures[-3:])

            redesign = propose_architecture_redesign_options(
                canonical,
                selected_issue,
                design_revision=revision,
                existing_evidence=evidence_records,
                repair_failures=repair_failures,
                user_request=request_text,
                document_context=document_context,
            )
            repair_failures.extend(_token(value) for value in _list(redesign.get("rejected_reasons")) if _token(value))
            redesign_options = [item for item in _list(redesign.get("options")) if isinstance(item, Mapping)]
            if redesign_options:
                recommended = next((item for item in redesign_options if item.get("recommended")), redesign_options[0])
                blocker_text = _token(redesign.get("message")) or (
                    f"The selected {selected_issue.get('rule_id') or selected_issue.get('issue_id')} blocker cannot be resolved by a trustworthy one-line edit. "
                    "It requires a local architecture redesign, so I generated bounded alternatives and dry-ran each one against the authoritative validator."
                )
                return jsonify({
                    "ok": True,
                    "message": blocker_text + f" Recommended: {_token(recommended.get('label'))}. Choose an option to review its exact transactional patch before applying it.",
                    "issue_id": _token(selected_issue.get("issue_id")),
                    "operation": None,
                    "decision_request": {
                        "id": _operation_id("decision", _token(selected_issue.get("issue_id")), "redesign", revision),
                        "issue_id": _token(selected_issue.get("issue_id")),
                        "title": f"Redesign options for {selected_issue.get('rule_id') or selected_issue.get('issue_id')}",
                        "summary": blocker_text,
                        "blockers": redesign.get("blockers") or [{
                            "rule_id": _token(selected_issue.get("rule_id")),
                            "subject_id": _token(selected_issue.get("subject_id")),
                            "explanation": _token(selected_issue.get("message")),
                        }],
                        "options": redesign_options,
                        "unresolved_questions": redesign.get("unresolved_questions") or [],
                        "recommended_option_id": _token(recommended.get("id")),
                        "base_revision": revision,
                    },
                    "rejected_reasons": [],
                    "resolution_path": resolution_path,
                    "evidence_records": evidence_records,
                    "design_revision": revision,
                    "planner_invoked": True,
                    "redesign_planner_invoked": True,
                })

            selected_cluster = _related_issue_cluster(selected_issue, issues)
            recovery = propose_architecture_recovery_option(
                canonical,
                selected_issue,
                related_issues=selected_cluster,
                design_revision=revision,
                existing_evidence=evidence_records,
                repair_failures=repair_failures,
                user_request=request_text,
                document_context=document_context,
            )
            repair_failures.extend(_token(value) for value in _list(recovery.get("rejected_reasons")) if _token(value))
            recovery_options = [item for item in _list(recovery.get("options")) if isinstance(item, Mapping)]
            if recovery_options:
                recommended = recovery_options[0]
                recovery_text = _token(recovery.get("message")) or (
                    "Every bounded repair tier failed, so I generated a complete recovery architecture from the locked requirements and proved it against the authoritative validator."
                )
                return jsonify({
                    "ok": True,
                    "message": recovery_text + " Review and explicitly approve the recovery snapshot before it replaces the current architecture.",
                    "issue_id": _token(selected_issue.get("issue_id")),
                    "operation": None,
                    "proposal_source": "architecture_recovery",
                    "decision_request": {
                        "id": _operation_id("decision", _token(selected_issue.get("issue_id")), "recovery", revision),
                        "issue_id": _token(selected_issue.get("issue_id")),
                        "title": "Architecture recovery required",
                        "summary": recovery_text,
                        "blockers": [{
                            "rule_id": _token(item.get("rule_id") or item.get("code")),
                            "subject_id": _token(item.get("subject_id")),
                            "explanation": _token(item.get("message")),
                        } for item in selected_cluster],
                        "options": recovery_options,
                        "unresolved_questions": [],
                        "recommended_option_id": _token(recommended.get("id")),
                        "base_revision": revision,
                    },
                    "rejected_reasons": [],
                    "resolution_path": resolution_path,
                    "evidence_records": evidence_records,
                    "design_revision": revision,
                    "planner_invoked": True,
                    "redesign_planner_invoked": True,
                    "recovery_planner_invoked": True,
                })

            friendly_failure, safe_failure_codes = _friendly_repair_failure_summary(repair_failures)
            missing_fields = ", ".join(_token(value) for value in _list(selected_issue.get("required_fields")) if _token(value))
            next_step = resolution_path["next_action"]
            if category == "requires_physical_test":
                next_step = f"Capture the required measurement or prototype test, then rerun the auditor. {next_step}"
            elif category == "repairable_after_lookup" and not has_issue_evidence:
                next_step = f"Attach the exact component datasheet or choose a generic replacement architecture that exposes the required interface. {next_step}"
            blocker_explanation = _token(redesign.get("message")) or _token(selected_issue.get("message"))
            return jsonify({
                "ok": True,
                "message": (
                    f"I could not prove a safe automatic patch for {selected_issue.get('rule_id') or selected_issue.get('issue_id')}. "
                    f"Blocker: {blocker_explanation.rstrip('.')}. "
                    + (f"The architecture is missing: {missing_fields}. " if missing_fields else "")
                    + f"I attempted a focused repair, a local redesign, and a full architecture recovery. {friendly_failure} "
                    f"The current project remains unchanged. Next step: {next_step}"
                ),
                "issue_id": _token(selected_issue.get("issue_id")),
                "operation": None,
                "decision_request": None,
                "blockers": redesign.get("blockers") or [],
                "unresolved_questions": redesign.get("unresolved_questions") or [],
                "rejected_reasons": safe_failure_codes,
                "resolution_path": resolution_path,
                "evidence_records": evidence_records,
                "design_revision": revision,
                "planner_invoked": True,
                "redesign_planner_invoked": True,
                "recovery_planner_invoked": True,
            })

        prompt_payload = {
            "request": request_text,
            "design_revision": revision,
            "architecture": _compact_architecture_chat_context(canonical),
            "open_issues": issues[:40],
            "selected_issue": selected_issue,
            "conversation": messages,
            "available_evidence": [
                {
                    "evidence_id": _token(item.get("evidence_id")),
                    "source_type": _token(item.get("source_type")),
                    "title": _token(item.get("title")),
                    "owner_id": _token(item.get("owner_id")),
                    "verified": bool(item.get("verified")),
                    "summary": _token(item.get("summary"))[:1800],
                }
                for item in evidence_records[:60]
            ],
            "uploaded_document_text": document_context,
        }
        system_prompt = """You are Maverick Auditor chat. Explain the current typed hardware architecture, validator findings, evidence, and bounded repairs. Return JSON only with keys message, issue_id, and operation. Never return a replacement architecture. Never invent pins, ratings, measurements, part numbers, or evidence. Use only IDs present in the supplied architecture and evidence. Uploaded PDFs are user-supplied evidence, but distinguish what they actually prove. Any operation is only a proposal requiring user approval."""
        raw = call_llm_json(
            system_prompt=system_prompt,
            user_prompt=json.dumps(prompt_payload, ensure_ascii=False, default=str),
            temperature=0,
            max_tokens=int(os.getenv("AUDITOR_CHAT_MAX_TOKENS", "5000")),
            purpose="auditor_chat",
        )
        parsed = parse_json_from_llm(raw)
        operation = None
        rejected_reasons: List[str] = []
        operation_issue = selected_issue
        response_issue_id = _token(parsed.get("issue_id")) if isinstance(parsed, Mapping) else ""
        if not operation_issue and response_issue_id:
            operation_issue = next((item for item in issues if _token(item.get("issue_id")) == response_issue_id), None)
        raw_operation = parsed.get("operation") if isinstance(parsed, Mapping) else None
        if raw_operation is not None:
            if operation_issue is None:
                rejected_reasons = ["operation_issue_not_identified"]
            else:
                operation, rejected_reasons = _sanitize_llm_operation(
                    raw_operation,
                    issue=operation_issue,
                    architecture=canonical,
                    revision=revision,
                    evidence_records=evidence_records,
                )
                if operation:
                    preview = _operation_effectiveness_preview(
                        canonical,
                        operation,
                        operation_issue,
                        revision=revision,
                        evidence_records=evidence_records,
                    )
                    if not preview["effective"]:
                        rejected_reasons.append(preview["reason"] or "operation_did_not_resolve_selected_issue")
                        operation = None
        return jsonify({
            "ok": True,
            "message": _token(parsed.get("message")) if isinstance(parsed, Mapping) else "",
            "issue_id": _token(operation_issue.get("issue_id")) if operation_issue else response_issue_id,
            "operation": operation,
            "rejected_reasons": rejected_reasons,
            "evidence_records": evidence_records,
            "design_revision": revision,
        })
    except Exception as error:
        log_backend_exception("Auditor chat", error)
        return jsonify({"ok": False, **frontend_safe_error("The auditor could not answer that question.", "auditor_chat_failed")}), 500


@auditor_bp.route("/auditor/apply-operation", methods=["POST"])
def auditor_apply_operation_endpoint():
    if request.method == "OPTIONS":
        return _cors_preflight()
    try:
        payload = request.get_json(silent=True) or {}
        architecture = payload.get("architecture")
        operation = payload.get("operation")
        if not isinstance(architecture, Mapping) or not isinstance(operation, Mapping):
            return jsonify({"ok": False, **frontend_safe_error("Architecture and operation are required.", "auditor_operation_required")}), 400
        target_issue = payload.get("target_issue") if isinstance(payload.get("target_issue"), Mapping) else None
        target_issues = [
            item for item in _list(payload.get("target_issues")) if isinstance(item, Mapping)
        ]
        result = execute_operation(
            architecture,
            operation,
            design_revision=payload.get("design_revision") or architecture.get("architecture_revision") or 1,
            issue_category=payload.get("issue_category"),
            available_evidence=payload.get("existing_evidence") or [],
            user_approved=bool(payload.get("user_approved")),
            target_issue=target_issue,
            target_issues=target_issues,
            # A selected blocker may never be reported as successfully fixed
            # unless the authoritative post-commit validator confirms it is
            # absent.  Do not rely on an optional frontend flag for this safety
            # contract.
            require_issue_resolution=bool(target_issue or target_issues) or bool(payload.get("require_issue_resolution")),
        )
        status = 200 if result.get("committed") else 409
        operation_id = _token(operation.get("operation_id")) or "unknown_operation"
        if result.get("committed"):
            warning_text = "; ".join(_list(result.get("warning_reasons")))
            if warning_text:
                print(f"[maverick auditor] committed {operation_id} with warnings: {warning_text}")
            else:
                print(f"[maverick auditor] committed {operation_id} at revision {result.get('design_revision_after')}")
        else:
            print(f"[maverick auditor] rejected {operation_id}: {result.get('reason') or 'unknown reason'}")
        return jsonify({"ok": bool(result.get("committed")), **result}), status
    except Exception as error:
        log_backend_exception("Auditor apply operation", error)
        return jsonify({"ok": False, **frontend_safe_error("The selected auditor operation could not be applied.", "auditor_operation_failed")}), 500


@auditor_bp.route("/auditor/respond-to-decision", methods=["POST"])
def auditor_respond_decision_endpoint():
    if request.method == "OPTIONS":
        return _cors_preflight()
    try:
        payload = request.get_json(silent=True) or {}
        architecture = payload.get("architecture")
        if not isinstance(architecture, Mapping):
            return jsonify({"ok": False, **frontend_safe_error("A current architecture is required.", "auditor_architecture_required")}), 400
        revision = _revision(payload.get("design_revision") or architecture.get("architecture_revision") or 1)
        operation = payload.get("operation")
        if isinstance(operation, Mapping):
            result = execute_operation(
                architecture,
                operation,
                design_revision=revision,
                issue_category="requires_user_decision",
                available_evidence=payload.get("existing_evidence") or [],
                user_approved=True,
            )
            status = 200 if result.get("committed") else 409
            return jsonify({"ok": bool(result.get("committed")), **result}), status
        decision = payload.get("decision") if isinstance(payload.get("decision"), Mapping) else {}
        if not _token(decision.get("issue_id")) or "selected_option" not in decision:
            return jsonify({"ok": False, **frontend_safe_error("A selected decision option is required.", "auditor_decision_required")}), 400
        updated = deepcopy(dict(architecture))
        records = updated.setdefault("auditor_user_decisions", [])
        record = {
            "issue_id": _token(decision.get("issue_id")),
            "selected_option": deepcopy(decision.get("selected_option")),
            "consequences_acknowledged": deepcopy(_list(decision.get("consequences_acknowledged"))),
            "design_revision": revision + 1,
            "recorded_at": _utc_now(),
        }
        records.append(record)
        updated["architecture_revision"] = revision + 1
        validation = run_electronic_engine(updated)
        return jsonify({
            "ok": True,
            "committed": True,
            "architecture": validation["architecture"],
            "design_revision_before": revision,
            "design_revision_after": revision + 1,
            "decision": record,
            "validation_after": validation,
        })
    except Exception as error:
        log_backend_exception("Auditor decision", error)
        return jsonify({"ok": False, **frontend_safe_error("The design decision could not be recorded.", "auditor_decision_failed")}), 500


@auditor_bp.route("/auditor/runs/<safeid:auditor_run_id>", methods=["GET"])
def auditor_read_run_endpoint(auditor_run_id: str):
    if request.method == "OPTIONS":
        return _cors_preflight()
    with _RUNS_LOCK:
        result = deepcopy(_RUNS.get(demo_scoped_key(auditor_run_id)))
    if not result:
        return jsonify({"ok": False, **frontend_safe_error("Auditor run was not found.", "auditor_run_not_found")}), 404
    return jsonify({"ok": True, **result})


__all__ = [
    "ISSUE_CATEGORIES",
    "OPERATION_TYPES",
    "audit_architecture",
    "auditor_bp",
    "auditor_chat_endpoint",
    "classify_issue",
    "collect_evidence_records",
    "execute_operation",
    "normalize_auditor_issue",
    "propose_bounded_llm_operation",
    "propose_architecture_recovery_option",
    "propose_architecture_redesign_options",
    "propose_operation",
    "resolve_safe_issues",
    "validate_operation",
]
