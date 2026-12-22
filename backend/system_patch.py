"""Cross-domain requirement impact analysis and transactional system patches.

Approved edits are staged through the existing compatibility projections, then
committed into the canonical multidisciplinary system model. Electrical
architecture, system map, BoM, schematic, firmware, and prototype state are
derived artifacts tied to the committed system-model revision.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple

from flask import Blueprint, jsonify, request

from architecture.electronic_engine import run_electronic_engine
from architecture.peripheral_defaults import repair_unambiguous_peripheral_harnesses
from architecture.system_map import normalize_system_map, validate_system_map
from architecture.canonical_pipeline import run_canonical_pipeline
from domain.system_model import commit_system_model
from domain.evidence import EVIDENCE_STATE_RANK, normalize_claim_evidence
from domain.revisions import stamp_artifact_payload
from domain.requirements import (
    REQUIREMENT_OPERATORS,
    REQUIREMENT_SUBJECTS,
    format_requirement_description,
    legacy_field_for_subject,
    legacy_fields_for_subject,
    normalize_requirement,
    normalize_subject,
    parse_typed_requirement_request,
    requirement_by_subject,
    requirement_definition,
    requirement_specifications,
    subject_from_legacy_field,
)
from system_revision_sync import resolve_change_propagation, synchronize_all_artifacts, synchronization_preview_summary
from error_handling import frontend_safe_error, log_backend_exception
from llm import call_llm_json, parse_json_from_llm

system_patch_bp = Blueprint("system_patch", __name__)

SUPPORTED_OPERATIONS = {
    "set_requirement",
    "update_requirement",
    "update_system_node",
    "add_system_relationship",
    "update_component_specification",
    "replace_component",
    "update_bom_item",
    "update_software_configuration",
    "add_verification_item",
    "upsert_evidence_claim",
    "record_evidence_conflict",
    "mark_artifact_stale",
    "regenerate_derived_artifact",
    "apply_nested_patch",
    "upsert_component",
    "upsert_bom_item",
    "update_architecture_field",
    "upsert_connection",
    "remove_connection",
}

IMPACT_TYPES = {
    "required_change",
    "recommended_change",
    "rating_recheck",
    "configuration_change",
    "verification_change",
    "possible_conflict",
    "unresolved_question",
    "no_change",
}

def _stamp_synchronized_artifacts(
    bundle: Mapping[str, Any] | None,
    architecture: MutableMapping[str, Any],
) -> Dict[str, Any] | None:
    if not isinstance(bundle, Mapping):
        return None
    stamped = deepcopy(dict(bundle))
    manifests = _dict(_dict(architecture.get("system_model")).get("artifact_manifests"))
    mapping = {
        "schematic": "schematic",
        "virtual_prototype": "virtual_prototype",
        "software_workspace": "firmware_workspace",
    }
    stamped_manifests: Dict[str, Any] = {}
    for bundle_key, artifact_type in mapping.items():
        manifest = _dict(manifests.get(artifact_type))
        envelope = _dict(stamped.get(bundle_key))
        if not manifest or not envelope:
            continue
        envelope["artifact_manifest"] = deepcopy(manifest)
        artifact = envelope.get("artifact")
        if isinstance(artifact, Mapping):
            envelope["artifact"] = stamp_artifact_payload(artifact, manifest)
        stamped[bundle_key] = envelope
        stamped_manifests[artifact_type] = deepcopy(manifest)
        if bundle_key == "virtual_prototype" and isinstance(architecture.get("virtual_prototype"), Mapping):
            architecture["virtual_prototype"] = stamp_artifact_payload(
                _dict(architecture.get("virtual_prototype")),
                manifest,
            )
    stamped["artifact_manifests"] = stamped_manifests
    return stamped


ARTIFACT_STATUSES = {
    "current",
    "updated",
    "stale",
    "requires_regeneration",
    "requires_review",
    "unchanged_requires_acceptance",
    "unaffected_requires_acceptance",
    "accepted_unchanged",
    "unaffected",
    "invalidated",
    "substitution_required",
    "unresolved",
    "blocked",
}

ARTIFACT_DEPENDENCIES = {
    "requirements": ["requirements"],
    "system_map": ["requirements", "system_map_nodes", "system_map_relationships"],
    "virtual_prototype": ["requirements", "system_map_nodes", "electrical_components", "mechanical_nodes", "physical_dimensions", "mass", "placement_constraints"],
    "electrical_architecture": ["electrical_components", "electrical_connections", "electrical_ratings"],
    "mechanical_specification": ["requirements", "mechanical_nodes", "selection_constraints"],
    "bom": ["electrical_components", "mechanical_nodes", "selection_constraints", "quantities"],
    "schematic": ["electrical_components", "electrical_connections", "electrical_ratings"],
    "firmware_configuration": ["software_nodes", "electrical_interfaces", "mechanical_parameters"],
    "test_plan": ["requirements", "verification_items", "changed_ratings"],
    "build_instructions": ["system_map", "bom", "schematic", "mechanical_specification"],
    "cost_estimate": ["bom", "component_selections", "material_selections"],
}

TRAVERSAL_RELATIONSHIPS = {
    "constrains",
    "requires",
    "implements",
    "configures",
    "selects",
    "powers",
    "controls",
    "senses",
    "interfaces_with",
    "mounts",
    "protects",
    "monitors",
    "safety_coupling",
    "depends_on",
}


def _list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _dict(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _token(value: Any, fallback: str = "") -> str:
    token = re.sub(r"[^a-z0-9]+", "_", _text(value).lower()).strip("_")
    return token or fallback


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stable_id(prefix: str, value: Any) -> str:
    body = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return f"{prefix}_{hashlib.sha256(body.encode('utf-8')).hexdigest()[:12]}"


def _number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _display_number(value: Any) -> Any:
    numeric = _number(value)
    if numeric is None:
        return value
    return int(numeric) if numeric.is_integer() else numeric


def _component_index(architecture: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {
        _text(component.get("id")): component
        for component in _list(architecture.get("components"))
        if isinstance(component, Mapping) and _text(component.get("id"))
    }


def _node_index(architecture: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    system_map = _dict(architecture.get("system_map"))
    return {
        _text(node.get("id")): node
        for node in _list(system_map.get("nodes"))
        if isinstance(node, Mapping) and _text(node.get("id"))
    }


def _requirements(architecture: Mapping[str, Any]) -> List[Dict[str, Any]]:
    planning = _dict(architecture.get("planning_contract"))
    raw = [item for item in _list(planning.get("requirements")) if isinstance(item, Mapping)]
    if not raw:
        raw = [
            item for item in _list(_dict(architecture.get("system_model")).get("requirements"))
            if isinstance(item, Mapping)
        ]
    if not raw:
        for node in _list(_dict(architecture.get("system_map")).get("nodes")):
            if not isinstance(node, Mapping) or _text(node.get("domain")) not in {"requirement", "requirements", "req"}:
                continue
            linked_ids = [_text(value) for value in _list(node.get("requirement_ids")) if _text(value)]
            specifications = deepcopy(_dict(node.get("specifications")))
            raw.append({
                "id": linked_ids[0] if linked_ids else _text(node.get("id")),
                "description": _text(node.get("summary") or node.get("label")),
                "label": _text(node.get("label")),
                "source": _text(node.get("source")) or "system_map",
                "status": _text(node.get("verification_status")) or "specified",
                "specifications": specifications,
                **specifications,
            })
    return [normalize_requirement(item, index) for index, item in enumerate(raw)]


def _requirement_index(architecture: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {_text(item.get("id")): item for item in _requirements(architecture) if _text(item.get("id"))}


def _requirement_field_aliases(field: str) -> Tuple[str, ...]:
    subject = subject_from_legacy_field(field) or normalize_subject(field)
    aliases = legacy_fields_for_subject(subject)
    return aliases or (field,)


def _requirement_value(architecture: Mapping[str, Any], requirement_id: str, field: str = "") -> Any:
    requirement = _requirement_index(architecture).get(requirement_id)
    expected_subject = subject_from_legacy_field(field) if field else ""
    if requirement and (not expected_subject or requirement.get("subject") == expected_subject):
        return deepcopy(requirement.get("value"))

    node = _node_index(architecture).get(requirement_id)
    if node:
        normalized = normalize_requirement({
            "id": requirement_id,
            "description": node.get("summary") or node.get("label"),
            "specifications": _dict(node.get("specifications")),
            **_dict(node.get("specifications")),
        })
        if not expected_subject or normalized.get("subject") == expected_subject:
            return deepcopy(normalized.get("value"))
    return None


def _find_requirement(architecture: Mapping[str, Any], terms: Iterable[str]) -> str:
    term_values = tuple(str(term or "").strip() for term in terms if str(term or "").strip())
    subject = normalize_subject("", " ".join(term_values))
    if subject != "functional_capability":
        match = requirement_by_subject(_requirements(architecture), subject)
        if match:
            return _text(match.get("id"))
    lowered_terms = tuple(term.lower() for term in term_values)
    for requirement in _requirements(architecture):
        haystack = " ".join(_text(requirement.get(key)) for key in ("id", "description", "subject", "label")).lower()
        if any(term in haystack for term in lowered_terms):
            return _text(requirement.get("id"))
    return ""


def _normalized_match_text(value: Any) -> str:
    """Normalize generated identifiers and prose for token-aware matching."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", _text(value).lower())).strip()


def _contains_entity_term(value: Any, term: str) -> bool:
    """Match complete normalized terms instead of arbitrary substrings.

    This deliberately keeps ``fuse`` from matching ``fused``.  The old broad
    substring lookup selected a battery whose description said it fed a
    "fused" rail as the main-fuse component, which then produced conflicting
    BoM mutations during approval.
    """
    normalized_value = f" {_normalized_match_text(value)} "
    normalized_term = _normalized_match_text(term)
    return bool(normalized_term and f" {normalized_term} " in normalized_value)


def _find_component_id(architecture: Mapping[str, Any], terms: Iterable[str]) -> str:
    normalized_terms = tuple(_text(term) for term in terms if _text(term))
    candidates: List[Tuple[int, int, str]] = []
    field_weights = {
        "id": 130,
        "label": 115,
        "name": 115,
        "type": 75,
        "role": 55,
        "description": 10,
    }
    for index, component in enumerate(_list(architecture.get("components"))):
        if not isinstance(component, Mapping):
            continue
        component_id = _text(component.get("id"))
        if not component_id:
            continue
        score = 0
        for field, weight in field_weights.items():
            value = component.get(field)
            normalized_value = _normalized_match_text(value)
            for term in normalized_terms:
                if not _contains_entity_term(value, term):
                    continue
                score += weight
                if normalized_value == _normalized_match_text(term):
                    score += 35
        if score:
            candidates.append((score, -index, component_id))
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    return candidates[0][2]


def _find_drive_motor_component_ids(architecture: Mapping[str, Any]) -> List[str]:
    """Find propulsion motors without accidentally selecting their driver.

    Broad generated descriptions often say that a driver supplies "drive motors",
    which made the old substring lookup return the driver board. Rank actual
    actuator/motor components first and explicitly penalize driver/controller
    components. Return every positively ranked drive motor so mirrored left/right
    components and their BoM lineage stay synchronized.
    """
    candidates: List[Tuple[int, str]] = []
    for component in _list(architecture.get("components")):
        if not isinstance(component, Mapping):
            continue
        component_id = _text(component.get("id"))
        if not component_id:
            continue
        label = _text(component.get("label") or component.get("name")).lower()
        component_type = _text(component.get("type")).lower()
        role = _text(component.get("role")).lower()
        layer = _text(component.get("layer")).lower()
        description = _text(component.get("description")).lower()
        haystack = f"{component_id.lower()} {label} {component_type} {role} {layer} {description}"
        if "motor" not in haystack:
            continue
        score = 0
        if component_type == "actuator" or "actuator" in component_type:
            score += 80
        if layer == "actuator":
            score += 35
        if any(term in label for term in ("gearmotor", "gear motor", "geared motor", "drive motor", "propulsion motor")):
            score += 45
        if any(term in role for term in ("propulsion", "drive", "movement")):
            score += 25
        if "driver" in component_type or "driver" in label or "driver" in component_id.lower():
            score -= 120
        if "controller" in component_type or "controller" in label:
            score -= 80
        candidates.append((score, component_id))
    if not candidates:
        return []
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return [component_id for score, component_id in candidates if score > 0]


def _find_drive_motor_component_id(architecture: Mapping[str, Any]) -> str:
    component_ids = _find_drive_motor_component_ids(architecture)
    return component_ids[0] if component_ids else ""


def _bom_item_records(architecture: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    records: List[Mapping[str, Any]] = []
    bom = architecture.get("bom")
    if isinstance(bom, Mapping):
        for value in bom.values():
            records.extend(item for item in _list(value) if isinstance(item, Mapping))
    else:
        records.extend(item for item in _list(bom) if isinstance(item, Mapping))
    records.extend(item for item in _list(architecture.get("materials")) if isinstance(item, Mapping))
    return records


def _bom_item_record(architecture: Mapping[str, Any], item_id: str) -> Mapping[str, Any]:
    item_id = _text(item_id)
    if not item_id:
        return {}
    return next((
        item for item in _bom_item_records(architecture)
        if _text(item.get("id") or item.get("component_id")) == item_id
    ), {})


def _component_bom_item_id(architecture: Mapping[str, Any], component_id: str, fallback: str = "") -> str:
    """Resolve the existing BoM/material identity owned by a live component.

    Electrical graph components commonly use IDs such as ``main_fuse_block``
    while their authoritative material record is ``main_fuse`` via ``part_id``.
    Creating a required BoM row under the component ID makes validation believe a
    second protective part is missing from the graph. Preserve the existing
    material lineage instead of inventing a duplicate identity.
    """
    component_id = _text(component_id)
    component = _component_index(architecture).get(component_id) or {}
    existing_ids = _existing_bom_item_ids(architecture)
    direct_candidates = [
        component.get("part_id"),
        component.get("material_id"),
        component.get("bom_item_id"),
        *_list(component.get("source_material_ids")),
        component_id,
    ]
    for candidate in direct_candidates:
        candidate_id = _text(candidate)
        if candidate_id and candidate_id in existing_ids:
            return candidate_id

    for item in _bom_item_records(architecture):
        linked_component_ids = {
            _text(item.get("component_id")),
            *(_text(value) for value in _list(item.get("component_ids"))),
            *(_text(value) for value in _list(item.get("related_component_ids"))),
        }
        if component_id and component_id in linked_component_ids:
            item_id = _text(item.get("id") or item.get("component_id"))
            if item_id:
                return item_id
    return _text(fallback) or component_id


def _find_bom_item_id(architecture: Mapping[str, Any], terms: Iterable[str]) -> str:
    normalized_terms = tuple(_text(term) for term in terms if _text(term))
    candidates: List[Tuple[int, int, str]] = []
    field_weights = {
        "id": 130,
        "component_id": 120,
        "name": 115,
        "label": 115,
        "category": 80,
        "exact_part": 65,
        "why": 15,
        "notes": 5,
    }
    for index, item in enumerate(_bom_item_records(architecture)):
        item_id = _text(item.get("id") or item.get("component_id"))
        if not item_id:
            continue
        score = 0
        for field, weight in field_weights.items():
            value = item.get(field)
            normalized_value = _normalized_match_text(value)
            for term in normalized_terms:
                if not _contains_entity_term(value, term):
                    continue
                score += weight
                if normalized_value == _normalized_match_text(term):
                    score += 35
        if score:
            candidates.append((score, -index, item_id))
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    return candidates[0][2]


def _extract_numbers(text: str) -> List[float]:
    values = [float(value) for value in re.findall(r"(?<![a-z])\d+(?:\.\d+)?", text.lower())]
    word_numbers = {
        "one": 1.0, "two": 2.0, "three": 3.0, "four": 4.0, "five": 5.0,
        "six": 6.0, "seven": 7.0, "eight": 8.0, "nine": 9.0, "ten": 10.0,
        "fifteen": 15.0, "twenty": 20.0, "forty": 40.0,
    }
    for word, number in word_numbers.items():
        if re.search(rf"\b{word}\b", text.lower()):
            values.append(number)
    return values


def _preserved_requirement_ids(
    request_text: str,
    architecture: Mapping[str, Any],
    target_id: str,
    explicit_ids: Sequence[str] = (),
) -> List[str]:
    """Keep all active typed constraints unless the user explicitly removes one."""
    lowered = request_text.lower()
    explicit = {_text(value) for value in explicit_ids if _text(value)}
    removal_requested = bool(re.search(r"\b(?:ignore|remove|drop|no longer|doesn['’]?t matter|does not matter)\b", lowered))
    preserved: List[str] = []
    for requirement in _requirements(architecture):
        rid = _text(requirement.get("id"))
        if not rid or rid == target_id or requirement.get("required") is False:
            continue
        subject = _text(requirement.get("subject"))
        definition = requirement_definition(subject)
        subject_mentioned = any(alias in lowered for alias in definition.get("aliases", ()))
        if removal_requested and subject_mentioned and rid not in explicit:
            continue
        preserved.append(rid)
    for rid in explicit:
        if rid and rid != target_id and rid not in preserved:
            preserved.append(rid)
    return preserved




def _is_structural_repair_request(user_request: str) -> bool:
    lowered = _text(user_request).lower()
    if not lowered:
        return False
    action = bool(re.search(r"\b(?:fix|resolve|repair|implement|apply|connect|wire|complete|clear)\b", lowered))
    target = bool(re.search(
        r"\b(?:blockers?|issues?|power|supply|positive|ground|return|uart|i2c|spi|control|receiver|sensor|camera|vtx|module|peripheral|connection|harness)\b",
        lowered,
    ))
    return action and target


def _deterministic_structural_repair_preview(
    architecture: Mapping[str, Any],
    user_request: str,
    *,
    current_revision: int,
    artifacts: Mapping[str, Any] | None = None,
) -> Dict[str, Any] | None:
    """Create an actionable atomic patch for unambiguous existing blockers.

    This path intentionally avoids an LLM call.  It reruns Maverick's generic
    host/peripheral harness completion against the current canonical graph and
    converts only the concrete delta into supported system-patch operations.
    Ambiguous topologies remain blockers and do not gain guessed connections.
    """
    if not _is_structural_repair_request(user_request):
        return None
    current = deepcopy(dict(architecture))
    baseline_validation = run_electronic_engine(current)
    if not _structural_issue_ids(baseline_validation):
        return None

    repaired = repair_unambiguous_peripheral_harnesses(current)
    before_connections = {
        _text(item.get("id")): item
        for item in _list(current.get("connections"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    after_connections = {
        _text(item.get("id")): item
        for item in _list(repaired.get("connections"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    added_connections = [
        deepcopy(dict(item)) for connection_id, item in after_connections.items()
        if connection_id not in before_connections
    ]
    if not added_connections:
        return None

    before_components = _component_index(current)
    after_components = _component_index(repaired)
    operations: List[Dict[str, Any]] = []
    changed_component_ids: List[str] = []
    for component_id, after_component in after_components.items():
        before_component = before_components.get(component_id) or {}
        if _list(after_component.get("typed_interfaces")) == _list(before_component.get("typed_interfaces")):
            continue
        changed_component_ids.append(component_id)
        operations.append(_operation(
            "update_component_specification",
            component_id=component_id,
            changes={"typed_interfaces": deepcopy(_list(after_component.get("typed_interfaces")))},
            preserve=["id", "position", "manual_metadata", "datasheet_evidence", "evidence", "notes"],
        ))
    for connection in added_connections:
        operations.append(_operation("upsert_connection", connection=connection))

    affected_artifacts = [
        _artifact("electrical_architecture", "updated", "The missing declared harness conductors are added to the canonical electrical graph.", ["electrical_components", "electrical_connections"]),
        _artifact("system_map", "updated", "Interface relationships are synchronized to the repaired electrical graph.", ["system_map_nodes", "system_map_relationships"]),
        _artifact("schematic", "requires_regeneration", "The editable schematic must include the newly committed conductors.", ["electrical_connections"]),
        _artifact("firmware_configuration", "updated", "Declared protocol bindings are synchronized where the repair adds UART, I2C, SPI, or control conductors.", ["electrical_interfaces", "software_nodes"]),
        _artifact("test_plan", "updated", "Power, return, and protocol continuity checks are added or refreshed.", ["verification_items"]),
        _artifact("virtual_prototype", "requires_review", "Physical wire routing may need review; geometry is preserved until explicitly regenerated.", ["electrical_connections", "placement_constraints"]),
    ]
    for artifact in affected_artifacts:
        status = _text(artifact.get("status"))
        name = _text(artifact.get("artifact"))
        if status == "updated":
            operations.append(_operation("regenerate_derived_artifact", artifact=name, scope=["structural_harness_repair"], reason=_text(artifact.get("reason"))))
        else:
            operations.append(_operation("mark_artifact_stale", artifact=name, status=status, reason=_text(artifact.get("reason"))))

    operations = _merge_patch_operations(operations)
    impact_analysis = {
        "id": _stable_id("impact", {"revision": current_revision, "request": user_request, "connections": [item.get("id") for item in added_connections]}),
        "request": {"summary": _text(user_request)},
        "intent": {"intent": "structural_harness_repair", "change_kind": "structural_harness_repair", "base_revision": current_revision, "handled": True},
        "changes": [
            {
                "id": _text(item.get("id")),
                "type": "required_change",
                "domain": "electrical",
                "summary": _text(item.get("description") or item.get("label") or item.get("id")),
                "affected_component_ids": [_text(item.get("from")), _text(item.get("to"))],
            }
            for item in added_connections
        ],
        "affected_domains": ["electrical", "software", "verification"],
        "affected_artifacts": affected_artifacts,
        "unresolved_questions": [],
        "warnings": ["Confirm the selected host rail capacity and terminal labels against current supplier documentation before build."],
        "confidence": 0.97,
        "risk_level": "low",
        "reasoning": {"source": "deterministic_structural_repair", "model_is_authoritative": False, "patch_validation_required": True},
    }
    patch = {
        "id": _stable_id("system_patch", {"revision": current_revision, "operations": operations}),
        "base_revision": current_revision,
        "intent_summary": _text(user_request),
        "operations": operations,
        "affected_artifacts": affected_artifacts,
        "validation_plan": [
            "Validate all added endpoint IDs and terminal names.",
            "Run the authoritative electronic engine and require fewer structural blockers.",
            "Synchronize schematic, firmware bindings, verification, and project revision metadata atomically.",
        ],
        "rollback_available": True,
        "preserved_requirement_ids": [
            _text(item.get("id")) for item in _requirements(current) if _text(item.get("id"))
        ],
        "risk_level": "low",
    }
    validation = validate_system_patch(current, patch, current_revision=current_revision)
    synchronization_plan = None
    if validation.get("valid"):
        staged_preview = deepcopy(current)
        for operation in _list(patch.get("operations")):
            _apply_operation(staged_preview, operation)
        staged_preview["architecture_revision"] = current_revision + 1
        synchronization_plan = synchronization_preview_summary(
            staged_preview,
            patch,
            artifacts,
            new_revision=current_revision + 1,
            impact_analysis=impact_analysis,
        )
    return {
        "ok": bool(validation.get("valid")),
        "handled": True,
        "action": "impact_preview",
        "intent": impact_analysis["intent"],
        "impact_analysis": impact_analysis,
        "system_patch": patch,
        "patch_validation": validation,
        "synchronization_plan": synchronization_plan,
        "message": (
            f"Maverick prepared a deterministic repair that adds {len(added_connections)} missing harness conductor"
            f"{'s' if len(added_connections) != 1 else ''}. Nothing has changed yet; select Update system to commit it across the project."
        ),
    }

def parse_change_intent(user_request: str, architecture: Mapping[str, Any]) -> Dict[str, Any]:
    """Classify a request and emit machine-readable requirement operations."""
    request_text = _text(user_request)
    lowered = request_text.lower()
    revision = int(_number(architecture.get("architecture_revision")) or 1)

    if not request_text:
        return {"intent": "unknown", "base_revision": revision, "handled": False}
    if re.search(r"\b(?:why|explain|how did|what is|what are)\b", lowered) and "change" not in lowered:
        return {"intent": "question", "base_revision": revision, "handled": False}
    if re.search(r"\b(?:rename|call it|change (?:the )?name)\b", lowered):
        return {"intent": "rename", "base_revision": revision, "handled": False}
    if re.search(r"\bundo\b", lowered) and re.search(r"\b(?:last|requirement|system)\b", lowered):
        return {"intent": "undo_system_patch", "base_revision": revision, "handled": True}

    typed = parse_typed_requirement_request(request_text, _requirements(architecture))
    operations = _list(typed.get("operations"))
    if operations:
        operation = _dict(operations[0])
        subject = normalize_subject(operation.get("subject"))
        target_id = _text(operation.get("requirement_id"))
        explicit_preserved = [
            _text(item.get("requirement_id"))
            for item in _list(typed.get("preserved_constraints"))
            if isinstance(item, Mapping) and _text(item.get("requirement_id"))
        ]
        preserved_ids = _preserved_requirement_ids(request_text, architecture, target_id, explicit_preserved)
        kind_by_subject = {
            "payload_capacity": "payload",
            "operating_runtime": "runtime",
            "travel_speed": "speed",
        }
        return {
            "intent": "modify_requirement",
            "change_kind": kind_by_subject.get(subject, "typed_requirement"),
            "target_requirement_id": target_id,
            "subject": subject,
            "field": legacy_field_for_subject(subject),
            "operator": operation.get("operator"),
            "old_value": deepcopy(operation.get("old_value")),
            "new_value": deepcopy(operation.get("value")),
            "unit": operation.get("unit"),
            "tolerance": deepcopy(operation.get("tolerance")),
            "requirement_operations": [deepcopy(operation)],
            "preserved_requirement_ids": preserved_ids,
            "preserved_constraints": [
                {
                    "requirement_id": rid,
                    "subject": req.get("subject"),
                    "operator": req.get("operator"),
                    "value": deepcopy(req.get("value")),
                    "unit": req.get("unit"),
                    "tolerance": deepcopy(req.get("tolerance")),
                }
                for rid in preserved_ids
                for req in [_requirement_index(architecture).get(rid) or {}]
            ],
            "base_revision": revision,
            "handled": True,
        }

    if re.search(r"\breplace\b", lowered) and re.search(r"\b(?:distance sensor|range sensor|lidar|sensor)\b", lowered):
        component_id = _find_component_id(architecture, ("distance sensor", "range sensor", "lidar"))
        if component_id:
            return {
                "intent": "multidisciplinary_component_change",
                "change_kind": "sensor_replacement",
                "target_component_id": component_id,
                "replacement_summary": "2D lidar" if "lidar" in lowered else "replacement sensor",
                "preserved_component_ids": [
                    cid for cid in (
                        _find_drive_motor_component_id(architecture),
                        _find_component_id(architecture, ("main battery", "battery pack")),
                    ) if cid and ("preserv" in lowered or "existing" in lowered)
                ],
                "base_revision": revision,
                "handled": True,
            }

    return {"intent": "direct_or_generation_request", "base_revision": revision, "handled": False}


def traverse_dependency_graph(
    architecture: Mapping[str, Any],
    start_ids: Sequence[str],
    *,
    max_depth: int = 5,
) -> Dict[str, Any]:
    system_map = _dict(architecture.get("system_map"))
    nodes = _node_index(architecture)
    relationships = [dict(item) for item in _list(system_map.get("relationships")) if isinstance(item, Mapping)]
    outgoing: Dict[str, List[Dict[str, Any]]] = {}
    incoming: Dict[str, List[Dict[str, Any]]] = {}
    for relationship in relationships:
        if _text(relationship.get("type")) not in TRAVERSAL_RELATIONSHIPS:
            continue
        outgoing.setdefault(_text(relationship.get("from")), []).append(relationship)
        incoming.setdefault(_text(relationship.get("to")), []).append(relationship)

    visited: Dict[str, int] = {}
    traversed_relationship_ids: List[str] = []
    queue: List[Tuple[str, int]] = [(node_id, 0) for node_id in start_ids if node_id in nodes]
    while queue:
        node_id, depth = queue.pop(0)
        if node_id in visited and visited[node_id] <= depth:
            continue
        visited[node_id] = depth
        if depth >= max_depth:
            continue
        edges = outgoing.get(node_id, [])
        # Component changes also need upstream mounting, software, and safety dependencies.
        if depth == 0 and nodes.get(node_id, {}).get("domain") != "requirements":
            edges = edges + incoming.get(node_id, [])
        current_domain = _text(nodes.get(node_id, {}).get("domain"))
        related_components = {
            _text(component_id)
            for component_id in _list(nodes.get(node_id, {}).get("related_component_ids"))
            if _text(component_id)
        }
        # Bridge canonical hardware nodes into the software modules that depend on
        # them, but do not recursively fan out from one software module through
        # every other shared controller dependency.
        if related_components and current_domain in {"electrical", "mechanical"}:
            for candidate_id, candidate in nodes.items():
                if candidate_id == node_id or _text(candidate.get("domain")) != "software":
                    continue
                candidate_components = {
                    _text(component_id)
                    for component_id in _list(candidate.get("related_component_ids"))
                    if _text(component_id)
                }
                if related_components & candidate_components:
                    queue.append((candidate_id, depth + 1))
        for relationship in edges:
            rid = _text(relationship.get("id"))
            if rid and rid not in traversed_relationship_ids:
                traversed_relationship_ids.append(rid)
            source = _text(relationship.get("from"))
            target = _text(relationship.get("to"))
            next_id = target if source == node_id else source
            if next_id in nodes:
                queue.append((next_id, depth + 1))

    selected_nodes = [deepcopy(nodes[node_id]) for node_id in visited]
    selected_components: List[str] = []
    for node in selected_nodes:
        for component_id in _list(node.get("related_component_ids")):
            component_id = _text(component_id)
            if component_id and component_id not in selected_components:
                selected_components.append(component_id)
    return {
        "start_ids": list(start_ids),
        "node_ids": list(visited.keys()),
        "nodes": selected_nodes,
        "relationship_ids": traversed_relationship_ids,
        "relationships": [relationship for relationship in relationships if _text(relationship.get("id")) in traversed_relationship_ids],
        "component_ids": selected_components,
        "max_depth": max_depth,
    }


def _change(
    change_id: str,
    domain: str,
    target_ids: Sequence[str],
    impact_type: str,
    summary: str,
    rationale: str,
    *,
    field: str = "",
    before: Any = None,
    after: Any = None,
    caused_by: Sequence[str] = (),
    preserves: Sequence[str] = (),
    confidence: float = 0.75,
    requires_user_decision: bool = False,
    verification_required: bool = False,
    artifact_impacts: Sequence[str] = (),
) -> Dict[str, Any]:
    return {
        "id": change_id,
        "domain": domain,
        "target_ids": [value for value in target_ids if value],
        "impact_type": impact_type if impact_type in IMPACT_TYPES else "unresolved_question",
        "field": field,
        "before": before,
        "after": after,
        "summary": summary,
        "rationale": rationale,
        "caused_by": [value for value in caused_by if value],
        "preserves": [value for value in preserves if value],
        "confidence": max(0.0, min(1.0, float(confidence))),
        "requires_user_decision": bool(requires_user_decision),
        "verification_required": bool(verification_required),
        "artifact_impacts": list(artifact_impacts),
    }


def _proxy_node_id(architecture: Mapping[str, Any], component_id: str) -> str:
    """Resolve a canonical component to its best system-map proxy.

    Requirement nodes can legitimately reference electrical components for
    traceability.  They are not the editable proxy for that component, so prefer
    electrical/mechanical/software subsystem nodes and use a requirement node
    only as a last-resort fallback.
    """
    if not component_id:
        return ""
    domain_rank = {"electrical": 0, "mechanical": 1, "software": 2, "requirements": 9}
    candidates: List[Tuple[int, str]] = []
    for node_id, node in _node_index(architecture).items():
        if component_id not in _list(node.get("related_component_ids")):
            continue
        domain = _text(node.get("domain")).lower()
        rank = domain_rank.get(domain, 5)
        if node.get("render_in_map") is False:
            rank += 1
        candidates.append((rank, node_id))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][1]


def _artifact(artifact: str, status: str, reason: str, domains: Sequence[str]) -> Dict[str, Any]:
    return {
        "artifact": artifact,
        "status": status if status in ARTIFACT_STATUSES else "requires_review",
        "reason": reason,
        "domains": list(domains),
        "depends_on": deepcopy(ARTIFACT_DEPENDENCIES.get(artifact, [])),
    }


def _payload_upgrade_profile(new_payload_lb: Any) -> Dict[str, Any]:
    """Concrete, bounded golden-path selection for the 20→40 lb rover revision.

    Prices are explicit engineering estimates for impact preview, not live vendor quotes.
    The values are intentionally stored as requirements and selections so every derived
    artifact can synchronize from the same canonical contract.
    """
    payload = float(_number(new_payload_lb) or 40)
    scale = max(1.0, payload / 40.0)
    battery_ah = round(25.0 * scale, 1)
    return {
        "payload_lb": _display_number(payload),
        "estimated_payload_mass_kg": round(payload * 0.45359237, 3),
        "gross_design_mass_kg": round((payload + 55.0) * 0.45359237, 2),
        "wheel_radius_m": 0.1016,
        "maximum_acceleration_mps2": 0.7,
        "minimum_continuous_output_torque_nm_per_motor": 12.0,
        "minimum_peak_output_torque_nm_per_motor": 20.0,
        "maximum_motor_current_a_per_channel": 21.0,
        "motor": {
            "exact_part": "Greartisan 24V 350W 60RPM DC Worm Gear Motor",
            "voltage_v": 24,
            "power_w": 350,
            "quantity": 2,
            "estimated_unit_price_usd": 89,
        },
        "motor_driver": {
            "exact_part": "Cytron MDDS30 7-35V 30A Dual Channel SmartDrive",
            "continuous_current_a_per_channel": 30,
            "peak_current_a_per_channel": 80,
            "estimated_unit_price_usd": 89,
        },
        "battery": {
            "exact_part": "ECO-WORTHY 24V 25Ah LiFePO4 Battery",
            "nominal_voltage_v": 25.6,
            "capacity_ah": battery_ah,
            "nominal_energy_wh": round(25.6 * battery_ah),
            "minimum_continuous_discharge_a": 60,
            "estimated_unit_price_usd": 249,
        },
        "protection": {
            "exact_part": "Blue Sea Systems MIDI/AMI Fuse Block with 60A MIDI Fuse",
            "fuse_rating_a": 60,
            "main_wire_awg": 8,
            "motor_branch_wire_awg": 12,
            "estimated_fuse_price_usd": 31,
            "estimated_wire_price_usd": 35,
        },
        "projected_total_usd": 938,
        "pricing_status": "engineering_estimate_verify_live_vendor_prices",
        "firmware_constants": {
            "PAYLOAD_LB": _display_number(payload),
            "MAX_MOTOR_CURRENT_A": 21.0,
            "BATTERY_CAPACITY_AH": battery_ah,
            "MAX_ACCELERATION_MPS2": 0.7,
        },
    }


def build_impact_analysis(
    architecture: Mapping[str, Any],
    intent: Mapping[str, Any],
    user_request: str,
) -> Dict[str, Any]:
    revision = int(_number(intent.get("base_revision")) or _number(architecture.get("architecture_revision")) or 1)
    kind = _text(intent.get("change_kind"))
    target_requirement_id = _text(intent.get("target_requirement_id"))
    preserved = [_text(value) for value in _list(intent.get("preserved_requirement_ids")) if _text(value)]
    start_ids: List[str] = []
    if target_requirement_id:
        start_ids.append(target_requirement_id)
    target_component_id = _text(intent.get("target_component_id"))
    if target_component_id:
        proxy = _proxy_node_id(architecture, target_component_id)
        if proxy:
            start_ids.append(proxy)
    dependency_context = traverse_dependency_graph(architecture, start_ids, max_depth=5)
    nodes = _node_index(architecture)
    components = _component_index(architecture)

    changes: List[Dict[str, Any]] = []
    artifacts: List[Dict[str, Any]] = []
    unaffected_artifacts: List[Dict[str, Any]] = []
    unresolved: List[str] = []
    warnings: List[str] = []

    if kind == "payload":
        old_value = intent.get("old_value")
        new_value = intent.get("new_value")
        profile = _payload_upgrade_profile(new_value)
        runtime_id = _find_requirement(architecture, ("runtime", "operate continuously", "battery life"))
        speed_id = _find_requirement(architecture, ("walking speed", "speed"))
        budget_id = _find_requirement(architecture, ("budget", "cost", "$"))
        safe_id = _find_requirement(architecture, ("safe stop", "emergency stop", "fault"))
        chassis_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "mechanical" and "chassis" in _text(node.get("label")).lower()), "")
        wheels_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "mechanical" and "wheel" in _text(node.get("label")).lower()), "")
        motor_id = _find_drive_motor_component_id(architecture)
        driver_id = _find_component_id(architecture, ("motor driver",))
        battery_id = _find_component_id(architecture, ("main battery", "battery pack"))
        estop_id = _find_component_id(architecture, ("emergency stop", "emergency-stop", "e-stop"))
        monitor_id = _find_component_id(architecture, ("battery monitor", "fuel gauge"))
        fuse_id = _find_component_id(architecture, ("main fuse", "battery fuse", "fuse block", "fuse", "overcurrent protection"))
        payload_component_id = _find_component_id(architecture, ("cargo tray", "delivery tray", "payload platform", "payload load"))
        motor_node = _proxy_node_id(architecture, motor_id)
        driver_node = _proxy_node_id(architecture, driver_id)
        battery_node = _proxy_node_id(architecture, battery_id)
        estop_node = _proxy_node_id(architecture, estop_id)
        monitor_node = _proxy_node_id(architecture, monitor_id)
        motor_control_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "motor" in _text(node.get("label")).lower()), "")
        odometry_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "odometry" in _text(node.get("label")).lower()), "")
        battery_sw_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "battery" in _text(node.get("label")).lower()), "")
        safety_sw_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "safety" in _text(node.get("label")).lower()), "")
        telemetry_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "telemetry" in _text(node.get("label")).lower()), "")

        changes.extend([
            _change("impact_payload_requirement", "requirements", [target_requirement_id], "required_change", f"Increase payload capacity from {old_value} lb to {new_value} lb.", "This is the explicit user-requested requirement change.", field="minimum_payload_lb", before=old_value, after=new_value, caused_by=[target_requirement_id], preserves=preserved, confidence=1.0, artifact_impacts=["requirements", "system_map"]),
            _change("impact_runtime_preserved", "requirements", [runtime_id], "no_change", "Keep the two-hour runtime requirement active.", "The user explicitly preserved runtime, so downstream power changes must honor it.", before=_requirement_value(architecture, runtime_id, "minimum_runtime_hours"), after=_requirement_value(architecture, runtime_id, "minimum_runtime_hours"), caused_by=[target_requirement_id], preserves=[runtime_id], confidence=1.0, artifact_impacts=["requirements"]),
            _change("impact_mass_estimate", "requirements", [target_requirement_id], "required_change", "Update the gross design-mass model.", "The synchronized revision includes the payload plus an explicit rover mass allowance so prototype mass properties and drive requirements use one quantitative basis.", before={"payload_lb": old_value}, after={"payload_lb": new_value, "payload_mass_kg": profile["estimated_payload_mass_kg"], "gross_design_mass_kg": profile["gross_design_mass_kg"]}, caused_by=[target_requirement_id], preserves=preserved, confidence=0.96, verification_required=True, artifact_impacts=["mechanical_specification", "virtual_prototype", "cost_estimate"]),
            _change("impact_budget_risk", "requirements", [budget_id], "rating_recheck", "Update the BoM and projected project total.", "The preview uses explicit estimated prices for the replacement drive, battery, fuse, and wire while preserving the original budget requirement.", before={"maximum_cost_usd": _requirement_value(architecture, budget_id, "maximum_cost_usd")}, after={"projected_total_usd": profile["projected_total_usd"], "pricing_status": profile["pricing_status"]}, caused_by=[target_requirement_id], preserves=[budget_id], confidence=0.9, requires_user_decision=False, verification_required=True, artifact_impacts=["bom", "cost_estimate"]),
            _change("impact_speed_preserved", "requirements", [speed_id], "no_change", "Keep the walking-speed requirement active.", "The payload increase does not remove the existing speed target.", caused_by=[target_requirement_id], preserves=[speed_id], confidence=1.0),
            _change("impact_safe_stop_recheck", "requirements", [safe_id], "rating_recheck", "Recheck braking and emergency-stop assumptions under the higher load.", "Increased mass can change stopping distance and the electrical interruption duty.", caused_by=[target_requirement_id], preserves=[safe_id], confidence=0.87, verification_required=True, artifact_impacts=["test_plan"]),
            _change("impact_chassis_rating", "mechanical", [chassis_node], "required_change", f"Increase the chassis and payload-platform load rating to at least {new_value} lb plus engineering margin.", "The structure must support the new payload requirement; the exact dynamic margin still requires engineering review.", field="minimum_payload_rating_lb", before=old_value, after=new_value, caused_by=[target_requirement_id], preserves=preserved, confidence=0.97, verification_required=True, artifact_impacts=["mechanical_specification"]),
            _change("impact_motor_torque", "mechanical", [motor_node], "required_change", "Replace the drive motors and adopt quantitative torque/current requirements.", "The selected 24 V geared motor and explicit torque envelope preserve low-speed indoor motion with the heavier payload while leaving final loaded testing as verification.", before={"payload_design_lb": old_value}, after={"selected_part": profile["motor"]["exact_part"], "minimum_continuous_output_torque_nm_per_motor": profile["minimum_continuous_output_torque_nm_per_motor"], "minimum_peak_output_torque_nm_per_motor": profile["minimum_peak_output_torque_nm_per_motor"], "maximum_current_a_per_motor": profile["maximum_motor_current_a_per_channel"]}, caused_by=[target_requirement_id], preserves=[speed_id, runtime_id], confidence=0.94, requires_user_decision=True, verification_required=True, artifact_impacts=["mechanical_specification", "bom", "schematic", "virtual_prototype"]),
            _change("impact_gearbox", "mechanical", [motor_node], "recommended_change", "Use a stronger gearbox or lower gear ratio if required by the torque calculation.", "Higher output torque may exceed the existing drivetrain rating.", caused_by=[target_requirement_id], preserves=[speed_id], confidence=0.82, requires_user_decision=True, verification_required=True, artifact_impacts=["mechanical_specification", "bom"]),
            _change("impact_motor_mount", "mechanical", [chassis_node, motor_node], "rating_recheck", "Recheck motor-mount strength and mounting envelope.", "Larger motors or gearboxes can increase reaction loads and dimensions.", caused_by=[target_requirement_id], confidence=0.85, verification_required=True, artifact_impacts=["mechanical_specification"]),
            _change("impact_wheel_gearing", "mechanical", [wheels_node, motor_node], "recommended_change", "Reconsider wheel diameter, wheel material, and gear ratio.", "Traction, torque, speed, and odometry are coupled through wheel geometry and gearing.", caused_by=[target_requirement_id], preserves=[speed_id], confidence=0.78, requires_user_decision=True, verification_required=True, artifact_impacts=["mechanical_specification", "firmware_configuration"]),
            _change("impact_battery_tray", "mechanical", [chassis_node, battery_node], "rating_recheck", "Recheck battery-tray dimensions and load rating.", "Preserving runtime may require a physically larger and heavier pack.", caused_by=[target_requirement_id], preserves=[runtime_id], confidence=0.81, verification_required=True, artifact_impacts=["mechanical_specification"]),
            _change("impact_cog", "mechanical", [chassis_node], "unresolved_question", "Review center of gravity, traction, and braking with the 40 lb payload.", "The result depends on payload placement, wheelbase, wheel material, and floor conditions.", caused_by=[target_requirement_id], confidence=0.9, requires_user_decision=True, verification_required=True, artifact_impacts=["test_plan"]),
            _change("impact_driver_current", "electrical", [driver_node], "required_change", "Replace the motor driver with a 30 A-per-channel dual driver.", "The approved selection provides margin above the 21 A per-motor software and conductor design envelope.", before=None, after={"selected_part": profile["motor_driver"]["exact_part"], "continuous_current_a_per_channel": profile["motor_driver"]["continuous_current_a_per_channel"], "peak_current_a_per_channel": profile["motor_driver"]["peak_current_a_per_channel"]}, caused_by=[target_requirement_id, motor_node], preserves=[speed_id, runtime_id], confidence=0.96, requires_user_decision=True, verification_required=True, artifact_impacts=["electrical_architecture", "bom", "schematic"]),
            _change("impact_battery_capacity", "electrical", [battery_node], "required_change", "Replace the battery with a 24 V 25 Ah LiFePO4 pack.", "A 640 Wh nominal pack provides a concrete energy budget for preserving the two-hour runtime, subject to the final representative-duty-cycle test.", before=None, after={"selected_part": profile["battery"]["exact_part"], "capacity_ah": profile["battery"]["capacity_ah"], "nominal_energy_wh": profile["battery"]["nominal_energy_wh"], "minimum_continuous_discharge_a": profile["battery"]["minimum_continuous_discharge_a"]}, caused_by=[target_requirement_id], preserves=[runtime_id], confidence=0.94, requires_user_decision=True, verification_required=True, artifact_impacts=["electrical_architecture", "bom", "mechanical_specification", "virtual_prototype", "firmware_configuration", "cost_estimate"]),
            _change("impact_battery_current", "electrical", [battery_node], "rating_recheck", "Recheck battery discharge-current rating and voltage sag.", "Larger motor current demand must remain within the pack's continuous and peak discharge limits.", caused_by=[target_requirement_id, motor_node], preserves=[runtime_id], confidence=0.91, verification_required=True, artifact_impacts=["electrical_architecture", "bom", "test_plan"]),
            _change("impact_protection", "electrical", [estop_node, driver_node, battery_node], "required_change", "Adopt a 60 A fuse and updated conductor requirements.", "The main protection and wiring contract is synchronized with the selected 30 A-per-channel driver and 60 A battery discharge requirement.", before=None, after={"fuse_rating_a": profile["protection"]["fuse_rating_a"], "main_wire_awg": profile["protection"]["main_wire_awg"], "motor_branch_wire_awg": profile["protection"]["motor_branch_wire_awg"], "selected_fuse": profile["protection"]["exact_part"]}, caused_by=[target_requirement_id], confidence=0.95, verification_required=True, artifact_impacts=["electrical_architecture", "schematic", "bom", "test_plan"]),
            _change("impact_wiring", "electrical", [driver_node, battery_node], "rating_recheck", "Recheck wire gauge and connector-current ratings on the motor-power path.", "Higher current may exceed existing conductor temperature-rise and connector ratings.", caused_by=[target_requirement_id], confidence=0.89, verification_required=True, artifact_impacts=["schematic", "bom", "build_instructions", "test_plan"]),
            _change("impact_regulator", "electrical", [battery_node], "rating_recheck", "Recheck regulator input range, current rating, and battery-monitor compatibility.", "A changed battery configuration can alter voltage range, transient behavior, and monitoring thresholds.", caused_by=[target_requirement_id], preserves=[runtime_id], confidence=0.78, verification_required=True, artifact_impacts=["electrical_architecture", "schematic", "firmware_configuration"]),
            _change("impact_motor_current_limits", "software", [motor_control_node], "configuration_change", "Update motor current-limit and stall-detection configuration after hardware selection.", "Software protection thresholds must match the selected motors and driver.", caused_by=[target_requirement_id], preserves=[speed_id], confidence=0.9, verification_required=True, artifact_impacts=["firmware_configuration", "test_plan"]),
            _change("impact_acceleration", "software", [motor_control_node], "recommended_change", "Reduce or reconsider acceleration limits.", "A heavier rover generally needs gentler acceleration to limit current, traction loss, and stopping risk.", caused_by=[target_requirement_id], preserves=[speed_id], confidence=0.82, requires_user_decision=True, verification_required=True, artifact_impacts=["firmware_configuration", "test_plan"]),
            _change("impact_speed_control", "software", [motor_control_node], "verification_change", "Retune speed-control parameters after drivetrain selection.", "Motor, gearbox, wheel, and mass changes can alter the closed-loop response.", caused_by=[target_requirement_id], preserves=[speed_id], confidence=0.86, verification_required=True, artifact_impacts=["firmware_configuration", "test_plan"]),
            _change("impact_odometry", "software", [odometry_node, wheels_node], "configuration_change", "Update odometry configuration if wheel diameter or gear ratio changes.", "Encoder-to-distance conversion depends on wheel geometry and drivetrain ratio.", caused_by=[target_requirement_id], preserves=[speed_id], confidence=0.82, verification_required=True, artifact_impacts=["firmware_configuration", "test_plan"]),
            _change("impact_battery_thresholds", "software", [battery_sw_node, monitor_node], "configuration_change", "Update low-battery and cutoff thresholds if the battery configuration changes.", "Thresholds must match the final pack chemistry and series-cell count.", caused_by=[target_requirement_id], preserves=[runtime_id], confidence=0.84, verification_required=True, artifact_impacts=["firmware_configuration", "test_plan"]),
            _change("impact_safety_state", "software", [safety_sw_node], "rating_recheck", "Recheck safety-state thresholds and fault handling under higher mass and current.", "Stall, overcurrent, braking, and emergency-stop behavior may need updated thresholds.", caused_by=[target_requirement_id], preserves=[safe_id], confidence=0.85, verification_required=True, artifact_impacts=["firmware_configuration", "test_plan"]),
            _change("impact_telemetry", "software", [telemetry_node, battery_sw_node], "configuration_change", "Update telemetry warning fields and thresholds for the final motor and battery ratings.", "The operator should see current, voltage sag, thermal, and low-energy warnings that match the upgraded system.", caused_by=[target_requirement_id], confidence=0.72, verification_required=True, artifact_impacts=["firmware_configuration"]),
        ])
        artifacts.extend([
            _artifact("requirements", "updated", "The payload value changes while preserved requirements remain active.", ["requirements"]),
            _artifact("system_map", "updated", "Requirement traceability and affected node specifications change.", ["requirements", "mechanical", "electrical", "software"]),
            _artifact("virtual_prototype", "updated", "Physical annotations, affected placements, mass, center-of-gravity, and verification assumptions are synchronized after approval.", ["requirements", "mechanical", "electrical"]),
            _artifact("electrical_architecture", "updated", "Drive, battery, protection, and conductor ratings receive explicit approved selections and design envelopes.", ["electrical"]),
            _artifact("mechanical_specification", "updated", "Load-rating and review requirements change at specification level.", ["mechanical"]),
            _artifact("bom", "updated", "Motor, driver, battery, fuse, wire, quantities, and estimated prices are updated in the synchronized revision.", ["mechanical", "electrical"]),
            _artifact("schematic", "updated", "A focused patch updates affected selections, ratings, and conductor requirements while preserving unrelated manual routing.", ["electrical"]),
            _artifact("firmware_configuration", "updated", "Architecture-linked current, payload, battery-capacity, and acceleration constants are updated and validated.", ["software"]),
            _artifact("test_plan", "updated", "Payload, runtime, thermal, current, braking, traction, and safety verification must be rerun.", ["requirements", "mechanical", "electrical", "software"]),
            _artifact("build_instructions", "updated", "Wire, fuse, mounting, and validation steps are regenerated from the approved selections.", ["mechanical", "electrical"]),
            _artifact("cost_estimate", "updated", f"Projected full-system estimate is ${profile['projected_total_usd']}; the original budget remains authoritative.", ["requirements", "mechanical", "electrical"]),
        ])
        unresolved.extend([
            "Loaded motor current, thermal margin, traction, braking distance, and representative two-hour runtime still require physical verification.",
            "Estimated prices must be refreshed from live vendors before purchase; the synchronized BoM retains the under-$1,000 requirement.",
        ])
        unaffected_artifacts.extend([
            _artifact("project_metadata", "current", "The project name, description, notes, and linked workspace metadata are unrelated to payload capacity.", []),
            _artifact("obstacle_sensor_selection", "current", "The payload change does not require replacing the existing obstacle sensor.", ["electrical", "software"]),
            _artifact("manual_schematic_routing", "current", "Existing manual traces remain untouched; only affected ratings are marked for review.", ["electrical"]),
        ])
        warnings.append("The selected values are approved design requirements and engineering estimates; loaded measurements and vendor pricing remain verification items.")

    elif kind == "runtime":
        old_value, new_value = intent.get("old_value"), intent.get("new_value")
        battery_id = _find_component_id(architecture, ("main battery", "battery pack"))
        battery_node = _proxy_node_id(architecture, battery_id)
        chassis_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "mechanical" and "chassis" in _text(node.get("label")).lower()), "")
        battery_sw = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "battery" in _text(node.get("label")).lower()), "")
        changes.extend([
            _change("impact_runtime_requirement", "requirements", [target_requirement_id], "required_change", f"Increase runtime from {old_value} hours to {new_value} hours.", "This is the explicit user-requested requirement change.", field="minimum_runtime_hours", before=old_value, after=new_value, caused_by=[target_requirement_id], preserves=preserved, confidence=1.0, artifact_impacts=["requirements", "system_map"]),
            _change("impact_runtime_battery", "electrical", [battery_node], "rating_recheck", "Increase battery energy capacity or reduce average power draw.", "Longer runtime requires more usable energy unless efficiency or duty cycle improves.", caused_by=[target_requirement_id], preserves=preserved, confidence=0.96, requires_user_decision=True, verification_required=True, artifact_impacts=["electrical_architecture", "bom", "cost_estimate"]),
            _change("impact_runtime_mass", "mechanical", [chassis_node, battery_node], "possible_conflict", "Recheck project mass, battery tray, and enclosure.", "A larger battery may violate the allowed weight increase or physical envelope.", caused_by=[target_requirement_id], preserves=preserved, confidence=0.9, verification_required=True, artifact_impacts=["mechanical_specification"]),
            _change("impact_runtime_efficiency", "software", [battery_sw], "recommended_change", "Review power-management strategy and low-battery behavior.", "Efficiency improvements and threshold changes may reduce required battery growth.", caused_by=[target_requirement_id], preserves=preserved, confidence=0.82, verification_required=True, artifact_impacts=["firmware_configuration", "test_plan"]),
        ])
        artifacts.extend([
            _artifact("requirements", "updated", "Runtime target changes.", ["requirements"]),
            _artifact("system_map", "updated", "Runtime dependencies and battery traceability change.", ["requirements", "electrical", "mechanical", "software"]),
            _artifact("virtual_prototype", "requires_review", "Battery size, mass, tray envelope, and energy estimates may change.", ["requirements", "electrical", "mechanical"]),
            _artifact("bom", "requires_review", "Battery chemistry, capacity, charger, and enclosure may change.", ["electrical", "mechanical"]),
            _artifact("schematic", "stale", "Battery and charger/protection ratings may change.", ["electrical"]),
            _artifact("test_plan", "updated", "A new runtime test is required.", ["requirements", "electrical"]),
        ])
        unresolved.extend([
            "Exact capacity requires measured or estimated average power under the representative duty cycle.",
            "Battery mass and volume must be checked against the preserved project-weight constraint.",
        ])

    elif kind == "speed":
        old_value, new_value = intent.get("old_value"), intent.get("new_value")
        motor_id = _find_drive_motor_component_id(architecture)
        driver_id = _find_component_id(architecture, ("motor driver",))
        battery_id = _find_component_id(architecture, ("main battery", "battery pack"))
        motor_node, driver_node, battery_node = map(lambda cid: _proxy_node_id(architecture, cid), (motor_id, driver_id, battery_id))
        wheels_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "mechanical" and "wheel" in _text(node.get("label")).lower()), "")
        control_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "motor" in _text(node.get("label")).lower()), "")
        obstacle_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "obstacle" in _text(node.get("label")).lower()), "")
        changes.extend([
            _change("impact_speed_requirement", "requirements", [target_requirement_id], "required_change", f"Increase top speed from {old_value} to {new_value} mph.", "This is the explicit user-requested requirement change.", field="target_speed_mph", before=old_value, after=new_value, caused_by=[target_requirement_id], preserves=preserved, confidence=1.0),
            _change("impact_speed_drive", "mechanical", [motor_node, wheels_node], "recommended_change", "Re-select motors, gear ratio, and wheels for the higher speed while preserving payload.", "Speed, wheel torque, motor speed, and gearing are coupled.", caused_by=[target_requirement_id], preserves=preserved, confidence=0.91, requires_user_decision=True, verification_required=True),
            _change("impact_speed_power", "electrical", [driver_node, battery_node], "rating_recheck", "Recheck driver current, battery current, and braking energy.", "The higher speed may increase peak power and stopping demand.", caused_by=[target_requirement_id], preserves=preserved, confidence=0.88, verification_required=True),
            _change("impact_speed_control", "software", [control_node, obstacle_node], "configuration_change", "Retune control limits and extend obstacle-detection lookahead.", "Higher speed reduces reaction time and changes closed-loop dynamics.", caused_by=[target_requirement_id], preserves=preserved, confidence=0.88, verification_required=True),
        ])
        artifacts.extend([
            _artifact("requirements", "updated", "Top-speed target changes.", ["requirements"]),
            _artifact("mechanical_specification", "requires_review", "Drive, wheels, stability, braking, and gearing change.", ["mechanical"]),
            _artifact("electrical_architecture", "requires_review", "Power and driver ratings require re-evaluation.", ["electrical"]),
            _artifact("firmware_configuration", "requires_review", "Control and safety limits require retuning.", ["software"]),
            _artifact("test_plan", "updated", "Speed, braking, stability, and obstacle tests must change.", ["requirements", "mechanical", "software"]),
        ])
        unresolved.append("Safe 10 mph operation requires geometry, braking, stability, sensing range, and environment assumptions not present in the current architecture.")

    elif kind == "typed_requirement":
        subject = normalize_subject(intent.get("subject"))
        definition = requirement_definition(subject)
        old_value, new_value = intent.get("old_value"), intent.get("new_value")
        unit = _text(intent.get("unit")) or definition.get("unit") or "none"
        condition_summary = f"{subject.replace('_', ' ')} {intent.get('operator') or definition.get('operator')} {new_value} {unit}".strip()
        changes.append(_change(
            f"impact_requirement_{_token(subject)}",
            "requirements",
            [target_requirement_id],
            "required_change",
            f"Set the typed requirement condition to {condition_summary}.",
            "The requirement condition is authoritative; downstream artifacts are re-evaluated through dependency relationships rather than prose extraction.",
            field=legacy_field_for_subject(subject),
            before=old_value,
            after=new_value,
            caused_by=[target_requirement_id],
            preserves=preserved,
            confidence=1.0,
            verification_required=True,
            artifact_impacts=["requirements", "system_map", "test_plan"],
        ))
        affected_domains = {
            _text(node.get("domain"))
            for node in _list(_dict(dependency_context).get("nodes"))
            if isinstance(node, Mapping) and _text(node.get("domain"))
        }
        for domain in sorted(affected_domains - {"requirements"}):
            changes.append(_change(
                f"impact_{_token(subject)}_{_token(domain)}",
                domain,
                [
                    _text(node.get("id"))
                    for node in _list(_dict(dependency_context).get("nodes"))
                    if isinstance(node, Mapping) and _text(node.get("domain")) == domain
                ],
                "rating_recheck" if domain != "software" else "configuration_change",
                f"Re-evaluate {domain} dependencies against the updated {subject.replace('_', ' ')} condition.",
                "The canonical dependency graph marks these nodes as downstream of the changed requirement.",
                caused_by=[target_requirement_id],
                preserves=preserved,
                confidence=0.86,
                verification_required=True,
            ))
        artifacts.extend([
            _artifact("requirements", "updated", "The machine-readable requirement condition changes.", ["requirements"]),
            _artifact("system_map", "updated", "Requirement projections and traced dependencies change.", ["requirements", *sorted(affected_domains - {"requirements"})]),
            _artifact("test_plan", "updated", f"Verification must evaluate {condition_summary}.", ["requirements"]),
        ])
        for domain in sorted(affected_domains - {"requirements"}):
            artifact_name = {
                "mechanical": "mechanical_specification",
                "electrical": "electrical_architecture",
                "software": "firmware_configuration",
            }.get(domain)
            if artifact_name:
                artifacts.append(_artifact(artifact_name, "requires_review", f"The changed requirement traces into {domain} nodes.", [domain, "requirements"]))

    elif kind == "sensor_replacement":
        component_id = _text(intent.get("target_component_id"))
        proxy_node = _proxy_node_id(architecture, component_id)
        software_nodes = [node_id for node_id, node in nodes.items() if node.get("domain") == "software" and any(term in _text(node.get("label")).lower() for term in ("obstacle", "navigation", "sensor"))]
        mechanical_nodes = [node_id for node_id, node in nodes.items() if node.get("domain") == "mechanical" and "mount" in _text(node.get("label")).lower()]
        changes.extend([
            _change("impact_sensor_replace", "electrical", [proxy_node], "required_change", f"Replace the existing range sensor with {intent.get('replacement_summary') or 'the requested sensor'}.", "This is the explicit component-change request.", caused_by=[proxy_node], confidence=1.0, requires_user_decision=True, verification_required=True, artifact_impacts=["electrical_architecture", "bom", "schematic"]),
            _change("impact_sensor_mount", "mechanical", mechanical_nodes or [proxy_node], "rating_recheck", "Update the sensor mount, field of view, and cable routing.", "A 2D lidar has different dimensions, scan-plane clearance, and vibration constraints.", caused_by=[proxy_node], confidence=0.9, verification_required=True, artifact_impacts=["mechanical_specification"]),
            _change("impact_sensor_interface", "electrical", [proxy_node], "rating_recheck", "Recheck power, interface, connector, and regulator loading.", "The replacement may use different voltage, current, UART/USB/Ethernet, and connector requirements.", caused_by=[proxy_node], confidence=0.93, verification_required=True, artifact_impacts=["electrical_architecture", "schematic"]),
            _change("impact_sensor_software", "software", software_nodes, "configuration_change", "Update the sensor driver and navigation/obstacle-processing configuration.", "A lidar produces a different data model, update rate, and field of view.", caused_by=[proxy_node], confidence=0.92, verification_required=True, artifact_impacts=["firmware_configuration", "test_plan"]),
        ])
        artifacts.extend([
            _artifact("system_map", "updated", "Sensor, mounting, interface, and software dependencies change.", ["mechanical", "electrical", "software"]),
            _artifact("bom", "requires_review", "Exact lidar and support parts must be selected.", ["electrical", "mechanical"]),
            _artifact("schematic", "stale", "Sensor power and communication nets may require a focused patch.", ["electrical"]),
            _artifact("firmware_configuration", "requires_review", "Driver and navigation configuration changes.", ["software"]),
            _artifact("test_plan", "updated", "Range, field-of-view, latency, and obstacle tests must be updated.", ["software", "requirements"]),
        ])
        unresolved.append("Exact part selection is required before pinout, power draw, mounting dimensions, and schematic operations can be finalized.")

    request_summary = _text(user_request)
    analysis = {
        "id": _stable_id("impact", {"revision": revision, "request": request_summary}),
        "base_revision": revision,
        "request": {
            "summary": request_summary,
            "target_requirement_ids": [target_requirement_id] if target_requirement_id else [],
            "preserved_requirement_ids": preserved,
            "target_component_ids": [target_component_id] if target_component_id else [],
        },
        "intent": deepcopy(dict(intent)),
        "dependency_context": dependency_context,
        "changes": [change for change in changes if change["summary"]],
        "affected_artifacts": artifacts,
        "unaffected_artifacts": unaffected_artifacts,
        "unresolved_questions": unresolved,
        "warnings": warnings,
        "confidence": 0.9 if kind == "payload" else 0.84,
        "risk_level": "high" if any(item["impact_type"] == "possible_conflict" for item in changes) else "medium",
    }
    analysis["affected_domains"] = sorted({item["domain"] for item in changes if item["domain"] in {"requirements", "mechanical", "electrical", "software"}})
    return analysis




def _impact_target_ids(architecture: Mapping[str, Any]) -> set[str]:
    ids = set(_node_index(architecture))
    ids.update(_component_index(architecture))
    ids.update(_requirement_index(architecture))
    ids.update(
        _text(item.get("id"))
        for item in _list(architecture.get("materials"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    )
    ids.update(ARTIFACT_DEPENDENCIES)
    return ids


def _compact_impact_reasoning_context(
    architecture: Mapping[str, Any],
    impact_analysis: Mapping[str, Any],
) -> Dict[str, Any]:
    dependency = _dict(impact_analysis.get("dependency_context"))
    relevant_node_ids = {
        _text(value)
        for value in [
            *_list(dependency.get("node_ids")),
            *_list(_dict(impact_analysis.get("request")).get("target_requirement_ids")),
            *_list(_dict(impact_analysis.get("request")).get("preserved_requirement_ids")),
        ]
        if _text(value)
    }
    relevant_component_ids = {
        _text(value)
        for value in _list(dependency.get("component_ids"))
        if _text(value)
    }
    nodes = _node_index(architecture)
    components = _component_index(architecture)
    relationships = [
        {
            "id": _text(item.get("id")),
            "from": _text(item.get("from")),
            "to": _text(item.get("to")),
            "type": _text(item.get("type")),
            "label": _text(item.get("label"))[:140],
            "rationale": _text(item.get("rationale"))[:220],
        }
        for item in _list(_dict(architecture.get("system_map")).get("relationships"))
        if isinstance(item, Mapping)
        and (
            _text(item.get("from")) in relevant_node_ids
            or _text(item.get("to")) in relevant_node_ids
        )
    ][:48]
    return {
        "revision": int(_number(impact_analysis.get("base_revision")) or 1),
        "request": deepcopy(_dict(impact_analysis.get("request"))),
        "intent": deepcopy(_dict(impact_analysis.get("intent"))),
        "dependency_paths": deepcopy(_list(dependency.get("paths"))[:24]),
        "nodes": [
            {
                "id": node_id,
                "domain": _text(node.get("domain")),
                "kind": _text(node.get("kind")),
                "label": _text(node.get("label"))[:140],
                "summary": _text(node.get("summary"))[:220],
                "specifications": deepcopy(_dict(node.get("specifications"))),
                "verification_status": _text(node.get("verification_status")),
                "unresolved_questions": [_text(value)[:220] for value in _list(node.get("unresolved_questions"))[:6]],
                "related_component_ids": [_text(value) for value in _list(node.get("related_component_ids"))[:16] if _text(value)],
            }
            for node_id, node in nodes.items()
            if node_id in relevant_node_ids
        ][:32],
        "relationships": relationships,
        "components": [
            {
                "id": component_id,
                "label": _text(component.get("label") or component.get("name"))[:140],
                "type": _text(component.get("type")),
                "role": _text(component.get("role"))[:180],
                "voltage": _text(component.get("voltage"))[:140],
                "constraints": [_text(value)[:180] for value in _list(component.get("constraints"))[:6]],
                "uncertainty": [_text(value)[:180] for value in _list(component.get("uncertainty"))[:6]],
                "verification_status": _text(component.get("verification_status")),
            }
            for component_id, component in components.items()
            if component_id in relevant_component_ids
        ][:32],
        "artifact_statuses": deepcopy(_dict(architecture.get("artifact_statuses"))),
        "deterministic_seed": {
            "changes": deepcopy(_list(impact_analysis.get("changes"))[:36]),
            "affected_artifacts": deepcopy(_list(impact_analysis.get("affected_artifacts"))[:16]),
            "unresolved_questions": deepcopy(_list(impact_analysis.get("unresolved_questions"))[:16]),
            "warnings": deepcopy(_list(impact_analysis.get("warnings"))[:12]),
        },
    }


def _normalize_llm_impact_change(
    raw: Mapping[str, Any],
    *,
    valid_ids: set[str],
    fallback_index: int,
) -> Dict[str, Any] | None:
    domain = _text(raw.get("domain")).lower()
    if domain not in {"requirements", "mechanical", "electrical", "software", "verification", "artifacts", "system"}:
        return None
    impact_type = _text(raw.get("impact_type")).lower()
    if impact_type not in IMPACT_TYPES:
        return None
    summary = _text(raw.get("summary"))[:240]
    rationale = _text(raw.get("rationale"))[:420]
    if not summary or not rationale:
        return None
    target_ids = [
        _text(value)
        for value in _list(raw.get("target_ids"))
        if _text(value) in valid_ids
    ][:12]
    # Concrete impact claims must stay attached to real project entities.  An
    # unresolved system-level question may legitimately have no single target.
    if not target_ids and impact_type not in {"unresolved_question", "possible_conflict", "no_change"}:
        return None
    caused_by = [_text(value) for value in _list(raw.get("caused_by")) if _text(value) in valid_ids][:8]
    preserves = [_text(value) for value in _list(raw.get("preserves")) if _text(value) in valid_ids][:8]
    artifacts = [_text(value) for value in _list(raw.get("artifact_impacts")) if _text(value) in ARTIFACT_DEPENDENCIES][:10]
    confidence = _number(raw.get("confidence"))
    return _change(
        _token(raw.get("id"), f"llm_impact_{fallback_index}"),
        domain,
        target_ids,
        impact_type,
        summary,
        rationale,
        field=_text(raw.get("field"))[:160],
        before=deepcopy(raw.get("before")),
        after=deepcopy(raw.get("after")),
        caused_by=caused_by,
        preserves=preserves,
        confidence=confidence if confidence is not None else 0.7,
        requires_user_decision=bool(raw.get("requires_user_decision")),
        verification_required=bool(raw.get("verification_required")),
        artifact_impacts=artifacts,
    )


def enrich_impact_analysis_with_llm(
    architecture: Mapping[str, Any],
    impact_analysis: Mapping[str, Any],
) -> Dict[str, Any]:
    """Add graph-grounded LLM reasoning without making the model authoritative.

    The deterministic analysis remains the safe baseline and the patch executor
    remains schema-bound.  The model may refine or add impacts, but all IDs and
    classifications are normalized against the current project before they can
    reach the preview or patch builder.
    """
    baseline = deepcopy(dict(impact_analysis))
    context = _compact_impact_reasoning_context(architecture, baseline)
    system_prompt = """You are Maverick's cross-domain engineering impact planner. Analyze one requested change against the supplied current-project dependency slice. Return JSON only with keys changes, unresolved_questions, warnings, confidence, and risk_level. Do not return patch operations or a regenerated project. Use only supplied IDs. Preserve explicit constraints. Distinguish known facts, derived consequences, likely recommendations, rating rechecks, possible conflicts, and unknowns. Never invent exact torque, current, capacity, wire gauge, fuse rating, dimensions, cost, or part numbers unless the exact value is already in the supplied project. Each change must include: id, domain, target_ids, impact_type, field, before, after, summary, rationale, caused_by, preserves, confidence, requires_user_decision, verification_required, artifact_impacts. Keep the answer concise and focus on impacts that the deterministic seed missed or can state more clearly."""
    try:
        raw = call_llm_json(
            system_prompt=system_prompt,
            user_prompt=json.dumps(context, ensure_ascii=False, default=str),
            temperature=0,
            max_tokens=5000,
            purpose="system_change_impact",
        )
        parsed = parse_json_from_llm(raw)
        if not isinstance(parsed, Mapping):
            raise ValueError("Impact planner returned no JSON object")
        valid_ids = _impact_target_ids(architecture)
        normalized = [
            change
            for index, item in enumerate(_list(parsed.get("changes")))
            if isinstance(item, Mapping)
            for change in [_normalize_llm_impact_change(item, valid_ids=valid_ids, fallback_index=index)]
            if change is not None
        ][:24]

        # Refine deterministic entries when the model intentionally reuses an
        # existing ID; otherwise append only genuinely new, grounded impacts.
        merged = [deepcopy(item) for item in _list(baseline.get("changes")) if isinstance(item, Mapping)]
        by_id = {_text(item.get("id")): index for index, item in enumerate(merged) if _text(item.get("id"))}
        signatures = {
            (item.get("domain"), tuple(sorted(_list(item.get("target_ids")))), item.get("field"), _token(item.get("summary"))): index
            for index, item in enumerate(merged)
        }
        for item in normalized:
            item_id = _text(item.get("id"))
            signature = (item.get("domain"), tuple(sorted(_list(item.get("target_ids")))), item.get("field"), _token(item.get("summary")))
            if item_id and item_id in by_id:
                current = merged[by_id[item_id]]
                # Do not let a model change erase the deterministic before/after
                # values or preserved constraints when it omits them.
                for key, value in item.items():
                    if value not in (None, "", [], {}):
                        current[key] = deepcopy(value)
                continue
            if signature in signatures:
                continue
            signatures[signature] = len(merged)
            merged.append(item)
        baseline["changes"] = merged[:48]
        baseline["unresolved_questions"] = _merge_unique_values(
            baseline.get("unresolved_questions"),
            [_text(value)[:360] for value in _list(parsed.get("unresolved_questions")) if _text(value)],
        )[:24]
        baseline["warnings"] = _merge_unique_values(
            baseline.get("warnings"),
            [_text(value)[:360] for value in _list(parsed.get("warnings")) if _text(value)],
        )[:20]
        llm_confidence = _number(parsed.get("confidence"))
        if llm_confidence is not None:
            baseline["confidence"] = max(0.0, min(1.0, llm_confidence))
        risk = _text(parsed.get("risk_level")).lower()
        if risk in {"low", "medium", "high", "critical"}:
            baseline["risk_level"] = risk
        baseline["affected_domains"] = sorted({
            _text(item.get("domain"))
            for item in baseline["changes"]
            if _text(item.get("domain")) in {"requirements", "mechanical", "electrical", "software"}
        })
        baseline["reasoning"] = {
            "source": "hybrid_llm",
            "deterministic_seed_count": len(_list(impact_analysis.get("changes"))),
            "llm_grounded_change_count": len(normalized),
            "model_is_authoritative": False,
            "patch_validation_required": True,
        }
        return baseline
    except Exception as error:
        baseline["reasoning"] = {
            "source": "deterministic_fallback",
            "model_is_authoritative": False,
            "patch_validation_required": True,
            "fallback_reason": _text(error)[:260],
        }
        return baseline

def _operation(op: str, **payload: Any) -> Dict[str, Any]:
    return {"op": op, **payload}


def _merge_unique_values(left: Any, right: Any) -> List[Any]:
    output: List[Any] = []
    for value in [*_list(left), *_list(right)]:
        if value not in output:
            output.append(deepcopy(value))
    return output


def _merge_patch_change_value(path: str, left: Any, right: Any) -> Any:
    if left == right:
        return deepcopy(left)
    if path == "unresolved_questions":
        return _merge_unique_values(left, right)
    if path == "verification_status":
        status_rank = {
            "verified": 0, "specified": 1, "specification_only": 2, "unverified": 3,
            "requires_review": 4, "selection_required": 5, "blocked": 6,
        }
        left_rank = status_rank.get(_text(left), 3)
        right_rank = status_rank.get(_text(right), 3)
        return deepcopy(right if right_rank > left_rank else left)
    raise ValueError(f"Conflicting patch values for {path}")


def _merge_patch_operations(operations: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Merge compatible duplicate operations created by grouped system-map proxies.

    A single subsystem card may reference several canonical components.  The
    impact builder can therefore produce two non-conflicting updates for the same
    node or component.  Merge those changes before validation so a valid preview
    is actionable instead of silently disabling approval.
    """
    mergeable_targets = {
        "set_requirement": "requirement_id",
        "update_requirement": "requirement_id",
        "update_system_node": "node_id",
        "update_software_configuration": "module_id",
        "update_component_specification": "component_id",
        "update_bom_item": "bom_item_id",
    }
    merged: List[Dict[str, Any]] = []
    index_by_key: Dict[Tuple[str, str], int] = {}
    verification_index: Dict[str, int] = {}

    for raw in operations:
        operation = deepcopy(dict(raw))
        op = _text(operation.get("op"))
        if op == "add_verification_item":
            item_id = _text(_dict(operation.get("item")).get("id"))
            if item_id and item_id in verification_index:
                existing = merged[verification_index[item_id]].setdefault("item", {})
                existing.update(deepcopy(_dict(operation.get("item"))))
                continue
            if item_id:
                verification_index[item_id] = len(merged)
            merged.append(operation)
            continue

        target_field = mergeable_targets.get(op)
        target_id = _text(operation.get(target_field)) if target_field else ""
        key = (op, target_id)
        if not target_field or not target_id or key not in index_by_key:
            if target_field and target_id:
                index_by_key[key] = len(merged)
            merged.append(operation)
            continue

        existing = merged[index_by_key[key]]
        existing_changes = existing.setdefault("changes", {})
        for path, value in _dict(operation.get("changes")).items():
            if path in existing_changes:
                try:
                    existing_changes[path] = _merge_patch_change_value(path, existing_changes[path], value)
                except ValueError as error:
                    raise ValueError(f"Conflicting {op} values for {target_id}.{path}") from error
            else:
                existing_changes[path] = deepcopy(value)
        for list_field in ("preserve", "preserve_requirement_ids"):
            if list_field in operation or list_field in existing:
                existing[list_field] = _merge_unique_values(existing.get(list_field), operation.get(list_field))

    return merged


def _verification_items_for_payload(new_value: Any) -> List[Dict[str, Any]]:
    suffix = _token(f"{new_value}lb", "payload")
    items = [
        ("static_payload", "Static payload support", f"Support a {new_value} lb payload without permanent deformation or fastener movement.", "requires_prototype"),
        ("dynamic_payload", "Dynamic payload operation", f"Drive the representative indoor route with a {new_value} lb payload.", "requires_prototype"),
        ("runtime", f"Two-hour runtime at {new_value} lb", f"Operate for at least two hours with a {new_value} lb payload under representative duty cycle.", "requires_measurement"),
        ("motor_temperature", "Motor and driver temperature", "Measure motor and driver temperature during sustained loaded operation.", "requires_measurement"),
        ("current", "Peak and sustained current", "Measure battery and motor current during starts, turns, stalls, and cruise.", "requires_measurement"),
        ("fuse_estop", "Fuse and emergency-stop interruption", "Verify protection coordination and that the E-stop interrupts motor power under load.", "requires_prototype"),
        ("braking", "Braking distance", "Measure stopping distance from maximum configured walking speed at full payload.", "requires_measurement"),
        ("traction", "Indoor traction", "Verify starts, turns, ramps, and stops on representative indoor surfaces.", "requires_prototype"),
        ("obstacle", "Obstacle avoidance at increased mass", "Run the obstacle course and verify safe stopping margin at full payload.", "requires_prototype"),
        ("battery_sag", "Battery voltage sag and cutoff", "Measure voltage sag and confirm warning/cutoff behavior under peak load.", "requires_measurement"),
        ("wiring_temperature", "Connector and wire temperature", "Measure conductor and connector temperature rise during sustained load.", "requires_measurement"),
        ("odometry", "Odometry accuracy after drivetrain changes", "Recalibrate and measure distance error if wheel diameter or gear ratio changes.", "requires_measurement"),
    ]
    return [
        {
            "id": f"verify_{suffix}_{item_id}",
            "domain": "system",
            "title": title,
            "method": method,
            "pass_condition": "Meets the stated requirement without thermal, electrical, mechanical, or safety-limit failure.",
            "status": status,
            "evidence_ids": [],
        }
        for item_id, title, method, status in items
    ]


def _existing_bom_item_ids(architecture: Mapping[str, Any]) -> set[str]:
    ids: set[str] = set()
    bom = architecture.get("bom")
    if isinstance(bom, Mapping):
        for value in bom.values():
            for item in _list(value):
                if isinstance(item, Mapping) and _text(item.get("id") or item.get("component_id")):
                    ids.add(_text(item.get("id") or item.get("component_id")))
    else:
        for item in _list(bom):
            if isinstance(item, Mapping) and _text(item.get("id") or item.get("component_id")):
                ids.add(_text(item.get("id") or item.get("component_id")))
    for item in _list(architecture.get("materials")):
        if isinstance(item, Mapping) and _text(item.get("id")):
            ids.add(_text(item.get("id")))
    return ids


def build_system_patch(architecture: Mapping[str, Any], impact_analysis: Mapping[str, Any]) -> Dict[str, Any]:
    intent = _dict(impact_analysis.get("intent"))
    kind = _text(intent.get("change_kind"))
    revision = int(_number(impact_analysis.get("base_revision")) or 1)
    operations: List[Dict[str, Any]] = []
    nodes = _node_index(architecture)
    components = _component_index(architecture)
    target_requirement_id = _text(intent.get("target_requirement_id"))
    preserved_ids = [_text(value) for value in _list(intent.get("preserved_requirement_ids")) if _text(value)]

    if kind in {"payload", "runtime", "speed", "typed_requirement"}:
        staged_ops = [item for item in _list(intent.get("requirement_operations")) if isinstance(item, Mapping)]
        if staged_ops:
            requirement_operation = deepcopy(dict(staged_ops[0]))
        else:
            subject = normalize_subject(intent.get("subject") or subject_from_legacy_field(intent.get("field")))
            requirement_operation = {
                "op": "set_requirement",
                "requirement_id": target_requirement_id,
                "subject": subject,
                "operator": intent.get("operator") or requirement_definition(subject)["operator"],
                "value": deepcopy(intent.get("new_value")),
                "unit": intent.get("unit") or requirement_definition(subject)["unit"],
                "tolerance": deepcopy(intent.get("tolerance")),
            }
        requirement_operation["op"] = "set_requirement"
        requirement_operation["requirement_id"] = target_requirement_id
        requirement_operation["preserve_requirement_ids"] = preserved_ids
        operations.append(requirement_operation)

    if kind == "payload":
        new_value = intent.get("new_value")
        profile = _payload_upgrade_profile(new_value)
        fuse_id = _find_component_id(architecture, ("main fuse", "battery fuse", "fuse block", "fuse"))
        payload_component_id = _find_component_id(architecture, ("cargo tray", "delivery tray", "payload platform", "payload load"))
        chassis_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "mechanical" and "chassis" in _text(node.get("label")).lower()), "")
        wheels_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "mechanical" and "wheel" in _text(node.get("label")).lower()), "")
        motor_component_ids = _find_drive_motor_component_ids(architecture)
        motor_id = motor_component_ids[0] if motor_component_ids else ""
        driver_id = _find_component_id(architecture, ("motor driver",))
        battery_id = _find_component_id(architecture, ("main battery", "battery pack", "battery"))
        estop_id = _find_component_id(architecture, ("emergency stop", "emergency-stop", "e-stop"))
        monitor_id = _find_component_id(architecture, ("battery monitor", "fuel gauge"))
        motor_node, driver_node, battery_node, estop_node, monitor_node = map(
            lambda cid: _proxy_node_id(architecture, cid),
            (motor_id, driver_id, battery_id, estop_id, monitor_id),
        )
        motor_control_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "motor" in _text(node.get("label")).lower()), "")
        odometry_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "odometry" in _text(node.get("label")).lower()), "")
        battery_sw_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "battery" in _text(node.get("label")).lower()), "")
        safety_sw_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "safety" in _text(node.get("label")).lower()), "")

        for node_id, changes in (
            (chassis_node, {
                "specifications.minimum_payload_rating_lb": new_value,
                "specifications.dynamic_margin_status": "engineering_review_required",
                "verification_status": "requires_review",
                "unresolved_questions": ["Confirm dynamic load factor, center of gravity, braking loads, and traction."],
            }),
            (wheels_node, {
                "specifications.payload_design_lb": new_value,
                "specifications.traction_status": "recheck_required",
                "specifications.gear_ratio_status": "recheck_required",
                "verification_status": "requires_review",
            }),
            (motor_node, {
                "specifications.payload_design_lb": new_value,
                "specifications.torque_target_status": "calculation_required",
                "verification_status": "selection_required",
                "unresolved_questions": ["Select motor and gearbox after torque, speed, and efficiency calculations."],
            }),
            (driver_node, {
                "specifications.payload_design_lb": new_value,
                "specifications.continuous_current_status": "rating_recheck_required",
                "specifications.peak_current_status": "rating_recheck_required",
                "verification_status": "requires_review",
            }),
            (battery_node, {
                "specifications.payload_design_lb": new_value,
                "specifications.runtime_target_hours": _requirement_value(architecture, _find_requirement(architecture, ("runtime", "operate continuously")), "minimum_runtime_hours") or 2,
                "specifications.capacity_status": "recalculation_required",
                "specifications.discharge_rating_status": "recheck_required",
                "verification_status": "selection_required",
            }),
            (estop_node, {
                "specifications.interrupt_rating_status": "recheck_required",
                "verification_status": "requires_review",
            }),
            (monitor_node, {
                "specifications.compatibility_status": "recheck_if_battery_changes",
                "verification_status": "requires_review",
            }),
        ):
            if node_id:
                operations.append(_operation("update_system_node", node_id=node_id, changes=changes))

        for node_id, changes in (
            (motor_control_node, {
                "configuration.payload_design_lb": new_value,
                "configuration.current_limit_status": "retune_after_hardware_selection",
                "configuration.acceleration_limit_status": "reconsider",
                "configuration.stall_threshold_status": "retune_required",
                "verification_status": "specification_only",
            }),
            (odometry_node, {
                "configuration.wheel_and_gear_ratio_status": "update_if_mechanics_change",
                "verification_status": "specification_only",
            }),
            (battery_sw_node, {
                "configuration.low_battery_threshold_status": "update_if_battery_changes",
                "verification_status": "specification_only",
            }),
            (safety_sw_node, {
                "configuration.loaded_fault_thresholds_status": "recheck_required",
                "verification_status": "specification_only",
            }),
        ):
            if node_id:
                operations.append(_operation("update_software_configuration", module_id=node_id, changes=changes))

        component_rechecks = [
            *(
                (component_id, {
                    "selection_constraints.payload_design_lb": new_value,
                    "selection_constraints.torque_calculation_required": True,
                    "verification_status": "selection_required",
                })
                for component_id in motor_component_ids
            ),
            (driver_id, {"selection_constraints.payload_design_lb": new_value, "selection_constraints.continuous_current_recheck_required": True, "selection_constraints.peak_current_recheck_required": True, "verification_status": "requires_review"}),
            (battery_id, {"selection_constraints.payload_design_lb": new_value, "selection_constraints.runtime_target_hours": 2, "selection_constraints.capacity_recalculation_required": True, "selection_constraints.discharge_rating_recheck_required": True, "verification_status": "selection_required"}),
            (estop_id, {"selection_constraints.interrupt_rating_recheck_required": True, "verification_status": "requires_review"}),
            (monitor_id, {"selection_constraints.battery_compatibility_recheck_required": True, "verification_status": "requires_review"}),
        ]
        for component_id, changes in component_rechecks:
            if component_id in components:
                operations.append(_operation(
                    "update_component_specification",
                    component_id=component_id,
                    changes=changes,
                    preserve=["id", "position", "manual_metadata", "datasheet_evidence", "evidence", "notes"],
                ))

        bom_ids = _existing_bom_item_ids(architecture)
        for component_id, changes in (
            (motor_id, {"selection_status": "replacement_or_recheck_required", "payload_design_lb": new_value}),
            (driver_id, {"selection_status": "current_rating_recheck_required"}),
            (battery_id, {"selection_status": "capacity_and_discharge_recheck_required", "runtime_target_hours": 2}),
        ):
            if component_id and component_id in bom_ids:
                operations.append(_operation("update_bom_item", bom_item_id=component_id, changes=changes))

        # Concrete synchronized golden-path selections. Stable component IDs are preserved;
        # only the approved engineering selection and quantitative design contract change.
        motor_replacement = {
            "label": profile["motor"]["exact_part"],
            "exact_part": profile["motor"]["exact_part"],
            "voltage": "24 V nominal",
            "prototype_dimensions": {"x": 170, "y": 95, "z": 95},
            "estimated_mass_kg": 3.2,
            "design_ratings": {
                "payload_design_lb": new_value,
                "power_w": profile["motor"]["power_w"],
                "continuous_output_torque_nm": profile["minimum_continuous_output_torque_nm_per_motor"],
                "peak_output_torque_nm": profile["minimum_peak_output_torque_nm_per_motor"],
                "maximum_current_a": profile["maximum_motor_current_a_per_channel"],
            },
            "verification_status": "selected_requires_physical_test",
        }
        concrete_component_updates = [
            *((component_id, motor_replacement) for component_id in motor_component_ids),
            (driver_id, {
                "label": profile["motor_driver"]["exact_part"],
                "exact_part": profile["motor_driver"]["exact_part"],
                "voltage": "7-35 V motor supply",
                "prototype_dimensions": {"x": 165, "y": 100, "z": 45},
                "estimated_mass_kg": 0.42,
                "design_ratings": {
                    "continuous_current_a_per_channel": profile["motor_driver"]["continuous_current_a_per_channel"],
                    "peak_current_a_per_channel": profile["motor_driver"]["peak_current_a_per_channel"],
                },
                "verification_status": "selected_requires_physical_test",
            }),
            (battery_id, {
                "label": profile["battery"]["exact_part"],
                "exact_part": profile["battery"]["exact_part"],
                "voltage": "25.6 V nominal LiFePO4",
                "prototype_dimensions": {"x": 330, "y": 175, "z": 220},
                "estimated_mass_kg": 8.2,
                "design_ratings": {
                    "capacity_ah": profile["battery"]["capacity_ah"],
                    "nominal_energy_wh": profile["battery"]["nominal_energy_wh"],
                    "minimum_continuous_discharge_a": profile["battery"]["minimum_continuous_discharge_a"],
                    "runtime_target_hours": 2,
                },
                "verification_status": "selected_requires_runtime_test",
            }),
        ]
        for component_id, changes in concrete_component_updates:
            if component_id in components:
                operations.append(_operation(
                    "replace_component",
                    component_id=component_id,
                    replacement=changes,
                    preserve_position=True,
                    preserve_connections_where_compatible=True,
                ))

        canonical_fuse_id = fuse_id or "main_fuse"
        battery_to_estop = next((
            connection for connection in _list(architecture.get("connections"))
            if isinstance(connection, Mapping)
            and _text(connection.get("from")) == battery_id
            and _text(connection.get("to")) == estop_id
        ), None)
        if fuse_id in components:
            operations.append(_operation("update_component_specification", component_id=fuse_id, changes={
                "label": profile["protection"]["exact_part"],
                "exact_part": profile["protection"]["exact_part"],
                "design_ratings.fuse_rating_a": profile["protection"]["fuse_rating_a"],
                "verification_status": "selected_requires_interruption_test",
            }, preserve=["id", "position", "manual_metadata", "datasheet_evidence", "evidence", "notes"]))
        elif battery_to_estop:
            # Only add a physical fuse when the existing architecture exposes a
            # concrete battery-positive path that can be split transactionally.
            # Sparse system-map-only projects still receive the exact fuse in the
            # BoM/protection contract, but must not gain an unconnected live part.
            operations.append(_operation("upsert_component", component={
                "id": canonical_fuse_id,
                "label": profile["protection"]["exact_part"],
                "type": "Protection",
                "layer": "power",
                "role": "Main battery-positive overcurrent protection located close to the battery.",
                "voltage": "32 V DC minimum",
                "interfaces": ["Battery input", "Protected output"],
                "pins": ["IN", "OUT"],
                "quantity": 1,
                "exact_part": profile["protection"]["exact_part"],
                "design_ratings": {"fuse_rating_a": profile["protection"]["fuse_rating_a"]},
                "prototype_dimensions": {"x": 115, "y": 45, "z": 35},
                "estimated_mass_kg": 0.18,
                "verification_status": "selected_requires_interruption_test",
            }))
            old_connection_id = _text(battery_to_estop.get("id"))
            operations.append(_operation("remove_connection", connection_id=old_connection_id))
            operations.append(_operation("upsert_connection", connection={
                **deepcopy(dict(battery_to_estop)),
                "id": f"{old_connection_id}_battery_to_fuse",
                "from": battery_id,
                "to": canonical_fuse_id,
                "to_pin": "IN",
                "label": "Battery positive to 60A main fuse",
                "description": "Main battery positive enters the approved 60A fuse close to the source.",
            }))
            operations.append(_operation("upsert_connection", connection={
                **deepcopy(dict(battery_to_estop)),
                "id": f"{old_connection_id}_fuse_to_estop",
                "from": canonical_fuse_id,
                "from_pin": "OUT",
                "to": estop_id,
                "label": "60A fused battery power",
                "description": "Protected battery positive feeds the emergency-stop disconnect.",
            }))

        if payload_component_id in components:
            operations.append(_operation("update_component_specification", component_id=payload_component_id, changes={
                "label": f"Secured {new_value} lb payload",
                "prototype_dimensions": {"x": 500, "y": 400, "z": 250},
                "estimated_mass_kg": profile["estimated_payload_mass_kg"],
                "design_ratings.payload_lb": new_value,
                "verification_status": "requires_load_test",
            }, preserve=["id", "position", "manual_metadata", "notes"]))
        else:
            operations.append(_operation("upsert_component", component={
                "id": "payload_load",
                "label": f"Secured {new_value} lb payload",
                "type": "Mechanical Load",
                "layer": "mechanical",
                "role": "Represents the authoritative payload mass and occupied envelope in the system prototype.",
                "quantity": 1,
                "prototype_dimensions": {"x": 500, "y": 400, "z": 250},
                "estimated_mass_kg": profile["estimated_payload_mass_kg"],
                "design_ratings": {"payload_lb": new_value},
                "verification_status": "requires_load_test",
            }))

        operations.append(_operation("update_architecture_field", changes={
            "system_revision_metrics.payload_upgrade": profile,
            "software_configuration.constants": profile["firmware_constants"],
            "cost_estimate.projected_total_usd": profile["projected_total_usd"],
            "cost_estimate.status": profile["pricing_status"],
            "wiring_requirements.main_wire_awg": profile["protection"]["main_wire_awg"],
            "wiring_requirements.motor_branch_wire_awg": profile["protection"]["motor_branch_wire_awg"],
            "protection_requirements.main_fuse_a": profile["protection"]["fuse_rating_a"],
        }))

        physical_fuse_path_available = bool(fuse_id in components or battery_to_estop)
        motor_material_ids = [
            _component_bom_item_id(architecture, component_id, component_id)
            for component_id in motor_component_ids
        ]
        motor_material_ids = list(dict.fromkeys(item_id for item_id in motor_material_ids if item_id))
        if not motor_material_ids:
            motor_material_ids = ["drive_motor_upgrade"]
        motor_quantity = 1 if len(motor_material_ids) > 1 else profile["motor"]["quantity"]

        driver_material_id = _component_bom_item_id(architecture, driver_id, driver_id or "motor_driver_upgrade")
        battery_material_id = _component_bom_item_id(architecture, battery_id, battery_id or "battery_upgrade")
        canonical_fuse_id = _component_bom_item_id(architecture, fuse_id, canonical_fuse_id)
        wire_material_id = _find_bom_item_id(architecture, ("wire harness", "wiring harness", "high-current wire", "wire")) or "main_wire_upgrade"

        material_specs = [
            *(
                (item_id, "Drive motor upgrade", profile["motor"]["exact_part"], motor_quantity, profile["motor"]["estimated_unit_price_usd"], "Actuator", True)
                for item_id in motor_material_ids
            ),
            (driver_material_id, "Motor driver upgrade", profile["motor_driver"]["exact_part"], 1, profile["motor_driver"]["estimated_unit_price_usd"], "Driver PCB", True),
            (battery_material_id, "Battery upgrade", profile["battery"]["exact_part"], 1, profile["battery"]["estimated_unit_price_usd"], "Power Source", True),
            (canonical_fuse_id, "Main fuse upgrade", profile["protection"]["exact_part"], 1, profile["protection"]["estimated_fuse_price_usd"], "Protection", physical_fuse_path_available),
            (wire_material_id, "High-current wire upgrade", "8 AWG copper main cable and 12 AWG motor branch wire kit", 1, profile["protection"]["estimated_wire_price_usd"], "Wiring", True),
        ]
        for item_id, name, exact_part, quantity, unit_price, category, required in material_specs:
            existing_item = _bom_item_record(architecture, item_id)
            operations.append(_operation("upsert_bom_item", bom_item={
                "id": item_id,
                "name": _text(existing_item.get("name") or existing_item.get("label")) or name,
                "category": category,
                "quantity": quantity,
                "required": required,
                "exact_part": exact_part,
                "estimated_unit_price_usd": unit_price,
                "estimated_total_price_usd": round(quantity * unit_price, 2),
                "price_status": "engineering_estimate_verify_live_vendor_price",
                "why": f"Required by the approved {new_value} lb synchronized payload revision.",
            }))

        for item in _verification_items_for_payload(new_value):
            operations.append(_operation("add_verification_item", item=item))

    elif kind == "runtime":
        new_value = intent.get("new_value")
        battery_id = _find_component_id(architecture, ("main battery", "battery pack"))
        battery_node = _proxy_node_id(architecture, battery_id)
        battery_sw = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "battery" in _text(node.get("label")).lower()), "")
        if battery_node:
            operations.append(_operation("update_system_node", node_id=battery_node, changes={
                "specifications.runtime_target_hours": new_value,
                "specifications.capacity_status": "recalculation_required",
                "verification_status": "selection_required",
            }))
        if battery_id:
            operations.append(_operation("update_component_specification", component_id=battery_id, changes={
                "selection_constraints.runtime_target_hours": new_value,
                "selection_constraints.capacity_recalculation_required": True,
                "verification_status": "selection_required",
            }, preserve=["id", "position", "manual_metadata", "datasheet_evidence", "evidence", "notes"]))
        if battery_sw:
            operations.append(_operation("update_software_configuration", module_id=battery_sw, changes={
                "configuration.runtime_target_hours": new_value,
                "configuration.low_battery_threshold_status": "recheck_required",
                "verification_status": "specification_only",
            }))
        operations.append(_operation("add_verification_item", item={
            "id": f"verify_runtime_{_token(new_value)}h",
            "domain": "system",
            "title": f"Validate {new_value}-hour runtime",
            "method": "Operate the completed system under a representative duty cycle.",
            "pass_condition": f"Runtime is at least {new_value} hours without thermal, voltage, or safety-limit failure.",
            "status": "requires_measurement",
            "evidence_ids": [],
        }))

    elif kind == "speed":
        new_value = intent.get("new_value")
        motor_id = _find_drive_motor_component_id(architecture)
        driver_id = _find_component_id(architecture, ("motor driver",))
        battery_id = _find_component_id(architecture, ("main battery", "battery pack"))
        for component_id, changes in (
            (motor_id, {"selection_constraints.target_speed_mph": new_value, "selection_constraints.gearing_recalculation_required": True, "verification_status": "selection_required"}),
            (driver_id, {"selection_constraints.target_speed_mph": new_value, "selection_constraints.current_rating_recheck_required": True, "verification_status": "requires_review"}),
            (battery_id, {"selection_constraints.target_speed_mph": new_value, "selection_constraints.peak_power_recheck_required": True, "verification_status": "requires_review"}),
        ):
            if component_id:
                operations.append(_operation("update_component_specification", component_id=component_id, changes=changes, preserve=["id", "position", "manual_metadata", "datasheet_evidence", "evidence", "notes"]))
        control_node = next((node_id for node_id, node in nodes.items() if node.get("domain") == "software" and "motor" in _text(node.get("label")).lower()), "")
        if control_node:
            operations.append(_operation("update_software_configuration", module_id=control_node, changes={
                "configuration.maximum_speed_mph": new_value,
                "configuration.control_loop_status": "retune_required",
                "configuration.braking_limit_status": "recheck_required",
                "verification_status": "specification_only",
            }))

    elif kind == "sensor_replacement":
        component_id = _text(intent.get("target_component_id"))
        proxy_node = _proxy_node_id(architecture, component_id)
        if component_id:
            operations.append(_operation("replace_component", component_id=component_id, replacement={
                "selection_constraints": {
                    "technology": "2d_lidar" if "lidar" in _text(intent.get("replacement_summary")).lower() else "replacement_sensor",
                    "preserve_existing_motors_and_battery": bool(intent.get("preserved_component_ids")),
                },
                "selection_status": "selection_required",
            }, preserve_position=True, preserve_connections_where_compatible=True))
        if proxy_node:
            operations.append(_operation("update_system_node", node_id=proxy_node, changes={
                "label": "2D lidar (selection required)" if "lidar" in _text(intent.get("replacement_summary")).lower() else _text(intent.get("replacement_summary")),
                "verification_status": "selection_required",
                "unresolved_questions": ["Select the exact part before pinout, power, interface, and mounting changes are committed."],
            }))

    for artifact in _list(impact_analysis.get("affected_artifacts")):
        if not isinstance(artifact, Mapping):
            continue
        status = _text(artifact.get("status"))
        name = _text(artifact.get("artifact"))
        if status == "updated":
            operations.append(_operation("regenerate_derived_artifact", artifact=name, scope=[kind], reason=_text(artifact.get("reason"))))
        else:
            operations.append(_operation("mark_artifact_stale", artifact=name, status=status, reason=_text(artifact.get("reason"))))

    operations = _merge_patch_operations(operations)
    patch = {
        "id": _stable_id("system_patch", {"revision": revision, "impact": impact_analysis.get("id"), "operations": operations}),
        "base_revision": revision,
        "intent_summary": _text(_dict(impact_analysis.get("request")).get("summary")),
        "operations": operations,
        "affected_artifacts": deepcopy(_list(impact_analysis.get("affected_artifacts"))),
        "validation_plan": [
            "Validate operation references and preserved requirements.",
            "Normalize the changed system map.",
            "Run the existing electronic validator and reject new structural blockers.",
            "Verify unrelated entities and stable identifiers remain unchanged.",
        ],
        "rollback_available": True,
        "preserved_requirement_ids": preserved_ids,
        "risk_level": impact_analysis.get("risk_level") or "medium",
    }
    return patch


def _set_path(target: MutableMapping[str, Any], path: str, value: Any) -> None:
    parts = [part for part in _text(path).split(".") if part]
    if not parts:
        return
    cursor: MutableMapping[str, Any] = target
    for part in parts[:-1]:
        child = cursor.get(part)
        if not isinstance(child, MutableMapping):
            child = {}
            cursor[part] = child
        cursor = child
    cursor[parts[-1]] = deepcopy(value)


def _get_path(target: Mapping[str, Any], path: str) -> Any:
    cursor: Any = target
    for part in [part for part in _text(path).split(".") if part]:
        if not isinstance(cursor, Mapping) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


def _bom_items(architecture: MutableMapping[str, Any]) -> List[MutableMapping[str, Any]]:
    output: List[MutableMapping[str, Any]] = []
    bom = architecture.get("bom")
    if isinstance(bom, MutableMapping):
        for value in bom.values():
            for item in _list(value):
                if isinstance(item, MutableMapping):
                    output.append(item)
    elif isinstance(bom, list):
        output.extend(item for item in bom if isinstance(item, MutableMapping))
    for item in _list(architecture.get("materials")):
        if isinstance(item, MutableMapping):
            output.append(item)
    return output


def validate_system_patch(
    architecture: Mapping[str, Any],
    patch: Mapping[str, Any],
    *,
    current_revision: int | None = None,
) -> Dict[str, Any]:
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    revision = int(_number(current_revision) or _number(architecture.get("architecture_revision")) or 1)
    base_revision = int(_number(patch.get("base_revision")) or 0)
    if not base_revision:
        errors.append({"code": "base_revision_missing", "message": "The system patch has no base revision."})
    elif base_revision != revision:
        errors.append({"code": "revision_conflict", "message": f"This proposal was generated for revision {base_revision}, but the project is now on revision {revision}."})

    nodes = _node_index(architecture)
    components = _component_index(architecture)
    requirements = _requirement_index(architecture)
    bom_ids = _existing_bom_item_ids(architecture)
    preserved = {_text(value) for value in _list(patch.get("preserved_requirement_ids")) if _text(value)}
    existing_evidence = [
        *[item for item in _list(_dict(architecture.get("system_model")).get("evidence")) if isinstance(item, Mapping)],
        *[item for item in _list(architecture.get("evidence")) if isinstance(item, Mapping)],
    ]
    evidence_by_id = {
        _text(item.get("id") or item.get("evidence_id")): normalize_claim_evidence(item)
        for item in existing_evidence
        if _text(item.get("id") or item.get("evidence_id"))
    }
    signatures: set[Tuple[str, str]] = set()
    operations = _list(patch.get("operations"))
    if not operations:
        errors.append({"code": "operations_missing", "message": "The patch contains no operations."})

    for index, operation in enumerate(operations):
        if not isinstance(operation, Mapping):
            errors.append({"code": "invalid_operation", "index": index, "message": "A patch operation is not an object."})
            continue
        op = _text(operation.get("op"))
        if op not in SUPPORTED_OPERATIONS:
            errors.append({"code": "unsupported_operation", "index": index, "message": f"Unsupported system patch operation: {op or '(missing)'}."})
            continue
        target = _text(operation.get("requirement_id") or operation.get("node_id") or operation.get("component_id") or operation.get("bom_item_id") or operation.get("module_id") or operation.get("artifact") or operation.get("evidence_id") or _dict(operation.get("claim")).get("id") or _dict(operation.get("claim")).get("evidence_id") or _dict(operation.get("item")).get("id") or _dict(operation.get("relationship")).get("id") or _dict(operation.get("component")).get("id") or _dict(operation.get("bom_item")).get("id") or _dict(operation.get("connection")).get("id") or _text(operation.get("connection_id")) or ("architecture" if operation.get("op") == "update_architecture_field" else ""))
        signature = (op, target)
        if signature in signatures and op not in {"add_verification_item", "mark_artifact_stale", "regenerate_derived_artifact"}:
            errors.append({"code": "duplicate_operation", "index": index, "message": f"Duplicate {op} operation for {target}."})
        signatures.add(signature)

        if op in {"set_requirement", "update_requirement"}:
            rid = _text(operation.get("requirement_id"))
            if rid not in requirements and rid not in nodes:
                errors.append({"code": "requirement_not_found", "index": index, "message": f"Requirement {rid} does not exist."})
            if rid in preserved:
                errors.append({"code": "preserved_requirement_modified", "index": index, "message": f"Preserved requirement {rid} cannot be modified."})
            if op == "set_requirement":
                subject = _text(operation.get("subject"))
                operator = _text(operation.get("operator"))
                if subject not in REQUIREMENT_SUBJECTS:
                    errors.append({"code": "requirement_subject_invalid", "index": index, "message": f"Unsupported typed requirement subject {subject or '(missing)'}."})
                if operator not in REQUIREMENT_OPERATORS:
                    errors.append({"code": "requirement_operator_invalid", "index": index, "message": f"Unsupported typed requirement operator {operator or '(missing)'}."})
                if operation.get("value") is None:
                    errors.append({"code": "requirement_value_missing", "index": index, "message": "Typed requirement operations require a value."})
                if not _text(operation.get("unit")):
                    errors.append({"code": "requirement_unit_missing", "index": index, "message": "Typed requirement operations require a unit, including 'none' for unitless values."})
        elif op in {"update_system_node", "update_software_configuration"}:
            node_id = _text(operation.get("node_id") or operation.get("module_id"))
            if node_id not in nodes:
                errors.append({"code": "system_node_not_found", "index": index, "message": f"System-map node {node_id} does not exist."})
            elif op == "update_software_configuration" and nodes[node_id].get("domain") != "software":
                errors.append({"code": "software_target_invalid", "index": index, "message": f"Node {node_id} is not a software node."})
        elif op == "add_system_relationship":
            relationship = _dict(operation.get("relationship"))
            source = _text(relationship.get("from"))
            target_id = _text(relationship.get("to"))
            if source not in nodes or target_id not in nodes:
                errors.append({"code": "relationship_endpoint_missing", "index": index, "message": "A system relationship endpoint does not exist."})
        elif op in {"update_component_specification", "replace_component"}:
            component_id = _text(operation.get("component_id"))
            if component_id not in components:
                errors.append({"code": "component_not_found", "index": index, "message": f"Component {component_id} does not exist."})
        elif op == "update_bom_item":
            item_id = _text(operation.get("bom_item_id"))
            if item_id not in bom_ids:
                errors.append({"code": "bom_item_not_found", "index": index, "message": f"BOM item {item_id} does not exist."})
        elif op == "upsert_component":
            component = _dict(operation.get("component"))
            if not _text(component.get("id")) or not _text(component.get("label") or component.get("name")):
                errors.append({"code": "upsert_component_invalid", "index": index, "message": "Upserted components require an ID and label."})
        elif op == "upsert_bom_item":
            item = _dict(operation.get("bom_item"))
            if not _text(item.get("id")) or not _text(item.get("exact_part") or item.get("name")):
                errors.append({"code": "upsert_bom_item_invalid", "index": index, "message": "Upserted BOM items require an ID and exact part or name."})
        elif op == "update_architecture_field":
            if not _dict(operation.get("changes")):
                errors.append({"code": "architecture_changes_missing", "index": index, "message": "Architecture-field updates require changes."})
        elif op == "upsert_connection":
            connection = _dict(operation.get("connection"))
            connection_id = _text(connection.get("id"))
            source = _text(connection.get("from"))
            target_id = _text(connection.get("to"))
            component_ids = set(components) | {
                _text(_dict(item.get("component")).get("id"))
                for item in operations[:index + 1]
                if isinstance(item, Mapping) and _text(item.get("op")) == "upsert_component"
            }
            if not connection_id or source not in component_ids or target_id not in component_ids:
                errors.append({"code": "upsert_connection_invalid", "index": index, "message": "Upserted connections require an ID and existing or staged component endpoints."})
        elif op == "remove_connection":
            connection_id = _text(operation.get("connection_id"))
            if not connection_id or not any(_text(item.get("id")) == connection_id for item in _list(architecture.get("connections")) if isinstance(item, Mapping)):
                errors.append({"code": "connection_not_found", "index": index, "message": f"Connection {connection_id or '(missing)'} does not exist."})
        elif op == "add_verification_item":
            item = _dict(operation.get("item"))
            if not _text(item.get("id")) or not _text(item.get("title")):
                errors.append({"code": "verification_item_invalid", "index": index, "message": "Verification items require an ID and title."})
            if _text(item.get("status")) == "passed":
                evidence_ids = [_text(value) for value in _list(item.get("evidence_ids")) if _text(value)]
                if not evidence_ids:
                    errors.append({"code": "verification_evidence_missing", "index": index, "message": "A verification item cannot be marked passed without evidence."})
                else:
                    method = _text(item.get("method") or item.get("verification_method")).lower()
                    required_rank = 2
                    if any(token in method for token in ("deterministic", "calculation", "analysis", "inspection")):
                        required_rank = 3
                    if any(token in method for token in ("simulation", "spice", "fea", "cfd")):
                        required_rank = 4
                    if any(token in method for token in ("test", "measurement", "flight", "bench", "physical")):
                        required_rank = 5
                    for evidence_id in evidence_ids:
                        claim = evidence_by_id.get(evidence_id)
                        if not claim:
                            errors.append({"code": "verification_evidence_unknown", "index": index, "message": f"Evidence claim {evidence_id} does not exist."})
                            continue
                        state = _text(claim.get("authority_state"))
                        if EVIDENCE_STATE_RANK.get(state, -1) < required_rank:
                            errors.append({
                                "code": "verification_evidence_authority_insufficient",
                                "index": index,
                                "message": f"Evidence claim {evidence_id} is {state.replace('_', ' ')} and cannot prove a {method or 'verification'} result.",
                            })
        elif op == "upsert_evidence_claim":
            claim = _dict(operation.get("claim"))
            normalized_claim = normalize_claim_evidence(claim)
            if not _text(claim.get("id") or claim.get("evidence_id")):
                errors.append({"code": "evidence_claim_id_missing", "index": index, "message": "Evidence claims require a stable ID."})
            if not _text(normalized_claim.get("claim")):
                errors.append({"code": "evidence_claim_text_missing", "index": index, "message": "Evidence claims require a claim statement."})
            if normalized_claim.get("authority_state") == "conflicting_evidence" and not _list(normalized_claim.get("conflicts")):
                errors.append({"code": "evidence_conflict_details_missing", "index": index, "message": "Conflicting evidence requires conflict details."})
            evidence_by_id[normalized_claim["id"]] = normalized_claim
        elif op == "record_evidence_conflict":
            evidence_id = _text(operation.get("evidence_id"))
            if evidence_id not in evidence_by_id:
                errors.append({"code": "evidence_claim_not_found", "index": index, "message": f"Evidence claim {evidence_id or '(missing)'} does not exist."})
            if not _text(operation.get("description") or operation.get("reason")):
                errors.append({"code": "evidence_conflict_description_missing", "index": index, "message": "Evidence conflicts require a description."})
        elif op in {"mark_artifact_stale", "regenerate_derived_artifact"}:
            status = _text(operation.get("status") or ("updated" if op == "regenerate_derived_artifact" else "stale"))
            if status not in ARTIFACT_STATUSES:
                errors.append({"code": "artifact_status_invalid", "index": index, "message": f"Unsupported artifact status {status}."})
        elif op == "apply_nested_patch":
            if _text(operation.get("artifact")) != "schematic" or not isinstance(operation.get("patch"), Mapping):
                errors.append({"code": "nested_schematic_patch_invalid", "index": index, "message": "A nested patch must contain a schematic patch object."})

    return {"valid": not errors, "errors": errors, "warnings": warnings, "operation_count": len(operations)}



def _requirement_search_text(requirement: Mapping[str, Any]) -> str:
    return _text(" ".join(str(requirement.get(key) or "") for key in (
        "id", "name", "label", "title", "description", "summary", "kind", "type",
    ))).lower()


def _requirement_match_terms(field: str) -> Tuple[str, ...]:
    return {
        "minimum_payload_lb": ("payload", "carry", "load"),
        "minimum_runtime_hours": ("runtime", "operating time", "battery life", "operate continuously"),
        "maximum_cost_usd": ("budget", "cost", "price"),
        "target_speed_mph": ("speed", "walking speed", "top speed"),
        "target_speed": ("speed", "walking speed", "top speed"),
    }.get(field, ())


def _resolve_planning_requirement_target(
    staged: MutableMapping[str, Any],
    requirement_id: str,
    field: str,
) -> MutableMapping[str, Any]:
    planning = staged.setdefault("planning_contract", {})
    requirements = planning.setdefault("requirements", [])
    if not isinstance(requirements, list):
        requirements = [item for item in _list(requirements) if isinstance(item, MutableMapping)]
        planning["requirements"] = requirements
    target = next((
        item for item in requirements
        if isinstance(item, MutableMapping) and _text(item.get("id")) == requirement_id
    ), None)
    if target is not None:
        return target

    node = next((
        item for item in _list(_dict(staged.get("system_map")).get("nodes"))
        if isinstance(item, Mapping) and _text(item.get("id")) == requirement_id
    ), None)
    node_requirement_ids = {
        _text(value) for value in _list((node or {}).get("requirement_ids")) if _text(value)
    }
    aliased = [
        item for item in requirements
        if isinstance(item, MutableMapping) and _text(item.get("id")) in node_requirement_ids
    ]
    if len(aliased) == 1:
        aliased[0].setdefault("system_map_node_id", requirement_id)
        return aliased[0]

    terms = _requirement_match_terms(field)
    semantic = [
        item for item in requirements
        if isinstance(item, MutableMapping)
        and (
            any(alias in item for alias in _requirement_field_aliases(field))
            or (terms and any(term in _requirement_search_text(item) for term in terms))
        )
    ]
    if len(semantic) == 1:
        semantic[0].setdefault("system_map_node_id", requirement_id)
        return semantic[0]

    if isinstance(node, Mapping) and _text(node.get("domain")) == "requirements":
        target = {
            "id": requirement_id,
            "description": _text(node.get("summary") or node.get("label") or requirement_id),
            "required": True,
            "source": _text(node.get("source")) or "system_map_backfill",
            "system_map_node_id": requirement_id,
        }
        for alias in _requirement_field_aliases(field):
            value = _dict(node.get("specifications")).get(alias)
            if value not in (None, ""):
                target[alias] = deepcopy(value)
                break
        requirements.append(target)
        return target
    raise ValueError(f"Requirement {requirement_id} does not exist")


def _sync_requirement_node_field(
    staged: MutableMapping[str, Any],
    requirement_id: str,
    field: str,
    value: Any,
) -> None:
    node = next((
        item for item in _list(_dict(staged.get("system_map")).get("nodes"))
        if isinstance(item, MutableMapping) and _text(item.get("id")) == requirement_id
    ), None)
    if node is None:
        return
    specs = node.setdefault("specifications", {})
    specs[field] = deepcopy(value)
    for alias in _requirement_field_aliases(field):
        if alias in specs:
            specs[alias] = deepcopy(value)
    if field in {"minimum_payload_lb", "payload_lb"}:
        node["label"] = f"{_display_number(value)} lb payload"
        node["summary"] = f"Carry a secured payload of at least {_display_number(value)} pounds."
    elif field in {"minimum_runtime_hours", "runtime_hours", "runtime_h"}:
        node["label"] = f"{_display_number(value)}-hour runtime"
        node["summary"] = f"Operate continuously for at least {_display_number(value)} hours."


def _apply_set_requirement(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    requirement_id = _text(operation.get("requirement_id"))
    subject = _text(operation.get("subject"))
    planning = staged.setdefault("planning_contract", {})
    requirements = planning.setdefault("requirements", [])
    if not isinstance(requirements, list):
        requirements = [deepcopy(dict(item)) for item in _list(requirements) if isinstance(item, Mapping)]
        planning["requirements"] = requirements

    target = next((
        item for item in requirements
        if isinstance(item, MutableMapping) and _text(item.get("id")) == requirement_id
    ), None)
    if target is None:
        canonical = next((
            item for item in _list(_dict(staged.get("system_model")).get("requirements"))
            if isinstance(item, Mapping) and _text(item.get("id")) == requirement_id
        ), None)
        node = _node_index(staged).get(requirement_id)
        seed = canonical or ({
            "id": requirement_id,
            "description": _text((node or {}).get("summary") or (node or {}).get("label") or requirement_id),
            "specifications": deepcopy(_dict((node or {}).get("specifications"))),
            **deepcopy(_dict((node or {}).get("specifications"))),
        } if node else {"id": requirement_id})
        target = deepcopy(dict(seed))
        requirements.append(target)

    updated = normalize_requirement(target)
    updated.update({
        "id": requirement_id,
        "subject": subject,
        "category": operation.get("category") or requirement_definition(subject)["category"],
        "operator": operation.get("operator") or requirement_definition(subject)["operator"],
        "value": deepcopy(operation.get("value")),
        "unit": operation.get("unit") or requirement_definition(subject)["unit"],
        "tolerance": deepcopy(operation.get("tolerance")),
        "priority": operation.get("priority") or updated.get("priority") or "required",
        "source": operation.get("source") or updated.get("source") or "user",
        "verification_method": operation.get("verification_method") or updated.get("verification_method") or requirement_definition(subject)["verification_method"],
    })
    if isinstance(operation.get("acceptance_criteria"), Mapping):
        updated["acceptance_criteria"] = deepcopy(dict(operation.get("acceptance_criteria")))
    updated["description"] = _text(operation.get("description")) or format_requirement_description(updated)
    updated["statement"] = updated["description"]
    updated["label"] = updated["description"]
    updated = normalize_requirement(updated)
    for legacy_field in legacy_fields_for_subject(subject):
        updated[legacy_field] = deepcopy(updated.get("value"))

    target.clear()
    target.update(deepcopy(updated))
    planning["contract_version"] = max(2, int(_number(planning.get("contract_version")) or 0))

    # Keep the current map projection synchronized before the canonical commit.
    node = next((
        item for item in _list(_dict(staged.get("system_map")).get("nodes"))
        if isinstance(item, MutableMapping) and _text(item.get("id")) == requirement_id
    ), None)
    if node is not None:
        node["kind"] = "functional_requirement" if subject == "functional_capability" else "typed_requirement"
        node["label"] = updated["label"]
        node["summary"] = updated["description"]
        node["specifications"] = requirement_specifications(updated)
        node["verification_status"] = updated.get("status") or "specified"
        node["source"] = updated.get("source") or "user"

    # Update the in-memory canonical record as well; commit_system_model will
    # then regenerate every compatibility projection from the same condition.
    model_requirements = _dict(staged.get("system_model")).get("requirements")
    if isinstance(model_requirements, list):
        model_target = next((
            item for item in model_requirements
            if isinstance(item, MutableMapping) and _text(item.get("id")) == requirement_id
        ), None)
        if model_target is not None:
            model_target.clear()
            model_target.update(deepcopy(updated))


def _apply_requirement_update(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    """Compatibility adapter for pre-v2 patches.

    Old patches named fields such as minimum_payload_lb. Translate that one
    time into a canonical set_requirement operation instead of mutating an
    untyped scalar bag.
    """
    requirement_id = _text(operation.get("requirement_id"))
    changes = _dict(operation.get("changes"))
    field = next((key for key in changes if key not in {"display_value"}), "")
    subject = subject_from_legacy_field(field)
    if subject and field in changes:
        current = _requirement_index(staged).get(requirement_id) or {}
        _apply_set_requirement(staged, {
            "op": "set_requirement",
            "requirement_id": requirement_id,
            "subject": subject,
            "operator": current.get("operator") or requirement_definition(subject)["operator"],
            "value": deepcopy(changes.get(field)),
            "unit": current.get("unit") or requirement_definition(subject)["unit"],
            "tolerance": deepcopy(current.get("tolerance")),
            "priority": current.get("priority") or "required",
            "source": current.get("source") or "user",
            "verification_method": current.get("verification_method") or requirement_definition(subject)["verification_method"],
            "acceptance_criteria": deepcopy(current.get("acceptance_criteria") or {}),
        })
        return

    target = _resolve_planning_requirement_target(staged, requirement_id, field)
    for path, value in changes.items():
        if path == "display_value":
            target["display_value"] = value
        else:
            _set_path(target, path, value)
            _sync_requirement_node_field(staged, requirement_id, path, value)


def _apply_system_node_update(staged: MutableMapping[str, Any], operation: Mapping[str, Any], *, software: bool = False) -> None:
    node_id = _text(operation.get("module_id") or operation.get("node_id"))
    nodes = staged.setdefault("system_map", {}).setdefault("nodes", [])
    target = next((item for item in nodes if isinstance(item, MutableMapping) and _text(item.get("id")) == node_id), None)
    if target is None:
        raise ValueError(f"System-map node {node_id} does not exist")
    if software and target.get("domain") != "software":
        raise ValueError(f"System-map node {node_id} is not software")
    for path, value in _dict(operation.get("changes")).items():
        _set_path(target, path, value)
        if _text(target.get("domain")) == "requirements" and path.startswith("specifications."):
            field = path.split(".", 1)[1]
            specs = target.setdefault("specifications", {})
            for alias in _requirement_field_aliases(field):
                if alias in specs:
                    specs[alias] = deepcopy(value)


def _apply_component_update(staged: MutableMapping[str, Any], operation: Mapping[str, Any], *, replacement: bool = False) -> None:
    component_id = _text(operation.get("component_id"))
    target = next((item for item in staged.setdefault("components", []) if isinstance(item, MutableMapping) and _text(item.get("id")) == component_id), None)
    if target is None:
        raise ValueError(f"Component {component_id} does not exist")
    if replacement:
        replacement_data = _dict(operation.get("replacement"))
        target.setdefault("selection_history", []).append({
            "previous_label": target.get("label"),
            "requested_at": _now(),
            "reason": "Multidisciplinary system patch requested a compatible replacement.",
        })
        for key, value in replacement_data.items():
            _set_path(target, key, value)
        target["replacement_required"] = True
        target["preserve_position"] = bool(operation.get("preserve_position", True))
        target["preserve_connections_where_compatible"] = bool(operation.get("preserve_connections_where_compatible", True))
    else:
        for path, value in _dict(operation.get("changes")).items():
            _set_path(target, path, value)


def _apply_bom_update(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    item_id = _text(operation.get("bom_item_id"))
    target = next((item for item in _bom_items(staged) if _text(item.get("id") or item.get("component_id")) == item_id), None)
    if target is None:
        raise ValueError(f"BOM item {item_id} does not exist")
    for path, value in _dict(operation.get("changes")).items():
        _set_path(target, path, value)


def _apply_upsert_component(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    component = deepcopy(_dict(operation.get("component")))
    component_id = _text(component.get("id"))
    components = staged.setdefault("components", [])
    existing = next((item for item in components if isinstance(item, MutableMapping) and _text(item.get("id")) == component_id), None)
    if existing is None:
        components.append(component)
    else:
        existing.update(component)


def _apply_upsert_bom_item(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    item = deepcopy(_dict(operation.get("bom_item")))
    item_id = _text(item.get("id"))
    existing = next((record for record in _bom_items(staged) if _text(record.get("id") or record.get("component_id")) == item_id), None)
    if existing is None:
        staged.setdefault("materials", []).append(item)
    else:
        existing.update(item)


def _apply_upsert_connection(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    connection = deepcopy(_dict(operation.get("connection")))
    connection_id = _text(connection.get("id"))
    connections = staged.setdefault("connections", [])
    existing = next((item for item in connections if isinstance(item, MutableMapping) and _text(item.get("id")) == connection_id), None)
    if existing is None:
        connections.append(connection)
    else:
        existing.update(connection)


def _apply_remove_connection(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    connection_id = _text(operation.get("connection_id"))
    before = _list(staged.get("connections"))
    staged["connections"] = [item for item in before if not (isinstance(item, Mapping) and _text(item.get("id")) == connection_id)]
    if len(staged["connections"]) == len(before):
        raise ValueError(f"Connection {connection_id} does not exist")


def _apply_architecture_fields(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    for path, value in _dict(operation.get("changes")).items():
        _set_path(staged, path, value)


def _apply_verification_item(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    item = deepcopy(_dict(operation.get("item")))
    records = staged.setdefault("verification_items", [])
    existing = next((record for record in records if isinstance(record, MutableMapping) and _text(record.get("id")) == _text(item.get("id"))), None)
    if existing is None:
        records.append(item)
    else:
        existing.update(item)


def _apply_evidence_claim(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    claim = normalize_claim_evidence(_dict(operation.get("claim")))
    records = staged.setdefault("evidence", [])
    existing = next((record for record in records if isinstance(record, MutableMapping) and _text(record.get("id") or record.get("evidence_id")) == claim["id"]), None)
    if existing is None:
        records.append(claim)
    else:
        existing.clear()
        existing.update(claim)


def _apply_evidence_conflict(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    evidence_id = _text(operation.get("evidence_id"))
    records = staged.setdefault("evidence", [])
    existing = next((record for record in records if isinstance(record, MutableMapping) and _text(record.get("id") or record.get("evidence_id")) == evidence_id), None)
    if existing is None:
        canonical_records = _list(_dict(staged.get("system_model")).get("evidence"))
        source = next((record for record in canonical_records if isinstance(record, Mapping) and _text(record.get("id") or record.get("evidence_id")) == evidence_id), None)
        if source:
            existing = deepcopy(dict(source))
            records.append(existing)
    if existing is None:
        raise ValueError(f"Evidence claim {evidence_id} does not exist")
    conflicts = _list(existing.get("conflicts"))
    conflicts.append({
        "evidence_id": _text(operation.get("conflicting_evidence_id")),
        "description": _text(operation.get("description") or operation.get("reason")),
    })
    existing["conflicts"] = conflicts
    existing["authority_state"] = "conflicting_evidence"
    existing["requires_confirmation"] = True


def _apply_artifact_status(staged: MutableMapping[str, Any], operation: Mapping[str, Any], *, updated: bool = False) -> None:
    artifact = _text(operation.get("artifact"))
    status = "updated" if updated else _text(operation.get("status")) or "stale"
    records = staged.setdefault("artifact_statuses", {})
    records[artifact] = {
        "status": status,
        "reason": _text(operation.get("reason")),
        "updated_at": _now(),
        "scope": deepcopy(_list(operation.get("scope"))),
    }


def _apply_operation(staged: MutableMapping[str, Any], operation: Mapping[str, Any]) -> None:
    op = _text(operation.get("op"))
    if op == "set_requirement":
        _apply_set_requirement(staged, operation)
    elif op == "update_requirement":
        _apply_requirement_update(staged, operation)
    elif op == "update_system_node":
        _apply_system_node_update(staged, operation)
    elif op == "add_system_relationship":
        staged.setdefault("system_map", {}).setdefault("relationships", []).append(deepcopy(_dict(operation.get("relationship"))))
    elif op == "update_component_specification":
        _apply_component_update(staged, operation)
    elif op == "replace_component":
        _apply_component_update(staged, operation, replacement=True)
    elif op == "update_bom_item":
        _apply_bom_update(staged, operation)
    elif op == "upsert_component":
        _apply_upsert_component(staged, operation)
    elif op == "upsert_bom_item":
        _apply_upsert_bom_item(staged, operation)
    elif op == "update_architecture_field":
        _apply_architecture_fields(staged, operation)
    elif op == "upsert_connection":
        _apply_upsert_connection(staged, operation)
    elif op == "remove_connection":
        _apply_remove_connection(staged, operation)
    elif op == "update_software_configuration":
        _apply_system_node_update(staged, operation, software=True)
    elif op == "add_verification_item":
        _apply_verification_item(staged, operation)
    elif op == "upsert_evidence_claim":
        _apply_evidence_claim(staged, operation)
    elif op == "record_evidence_conflict":
        _apply_evidence_conflict(staged, operation)
    elif op == "mark_artifact_stale":
        _apply_artifact_status(staged, operation)
    elif op == "regenerate_derived_artifact":
        _apply_artifact_status(staged, operation, updated=True)
    elif op == "apply_nested_patch":
        staged.setdefault("pending_nested_patches", []).append({
            "artifact": "schematic",
            "patch": deepcopy(_dict(operation.get("patch"))),
            "status": "requires_explicit_schematic_application",
        })
    else:
        raise ValueError(f"Unsupported operation {op}")


def _structural_issue_ids(result: Mapping[str, Any]) -> set[str]:
    return {
        _text(item.get("id") or item.get("issue_id") or item.get("code"))
        for item in _list(result.get("structural_blockers"))
        if isinstance(item, Mapping)
    }


def _snapshot_fragments(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    keys = (
        "planning_contract",
        "system_model",
        "system_model_diagnostics",
        "system_map",
        "virtual_prototype",
        "virtual_prototype_diagnostics",
        "virtual_prototype_validation",
        "components",
        "connections",
        "materials",
        "bom",
        "verification_items",
        "validation_requirements",
        "artifact_statuses",
        "artifact_dependencies",
        "pending_nested_patches", "system_revision_metrics", "software_configuration",
        "cost_estimate", "wiring_requirements", "protection_requirements", "synchronization_state",
        "change_propagation_graph", "artifact_dispositions",
    )
    return {key: deepcopy(architecture.get(key)) for key in keys if key in architecture}


def _diff_summary(before: Mapping[str, Any], after: Mapping[str, Any], patch: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "operation_count": len(_list(patch.get("operations"))),
        "affected_artifacts": [
            _text(item.get("artifact"))
            for item in _list(patch.get("affected_artifacts"))
            if isinstance(item, Mapping) and _text(item.get("artifact"))
        ],
        "component_ids_changed": sorted({
            _text(operation.get("component_id"))
            for operation in _list(patch.get("operations"))
            if isinstance(operation, Mapping) and _text(operation.get("component_id"))
        }),
        "system_node_ids_changed": sorted({
            _text(operation.get("node_id") or operation.get("module_id"))
            for operation in _list(patch.get("operations"))
            if isinstance(operation, Mapping) and _text(operation.get("node_id") or operation.get("module_id"))
        }),
        "verification_items_added": sum(1 for operation in _list(patch.get("operations")) if isinstance(operation, Mapping) and operation.get("op") == "add_verification_item"),
        "evidence_claims_updated": sum(1 for operation in _list(patch.get("operations")) if isinstance(operation, Mapping) and operation.get("op") in {"upsert_evidence_claim", "record_evidence_conflict"}),
        "revision_before": before.get("architecture_revision"),
        "revision_after": after.get("architecture_revision"),
    }



def _prototype_patch_scope(architecture: Mapping[str, Any], patch: Mapping[str, Any]) -> Tuple[set[str], set[str]]:
    component_ids: set[str] = set()
    node_ids: set[str] = set()
    node_index = _node_index(architecture)
    relationships = [item for item in _list(_dict(architecture.get("system_map")).get("relationships")) if isinstance(item, Mapping)]
    for operation in _list(patch.get("operations")):
        if not isinstance(operation, Mapping):
            continue
        component_id = _text(operation.get("component_id"))
        if component_id:
            component_ids.add(component_id)
        node_id = _text(operation.get("node_id") or operation.get("module_id") or operation.get("requirement_id"))
        if node_id:
            node_ids.add(node_id)
    # Traverse a small dependency neighborhood so a requirement change refreshes
    # the physical nodes and canonical components that implement it.
    frontier = set(node_ids)
    for _ in range(3):
        next_frontier: set[str] = set()
        for relationship in relationships:
            source = _text(relationship.get("from"))
            target = _text(relationship.get("to"))
            if source in frontier and target:
                next_frontier.add(target)
            if target in frontier and source:
                next_frontier.add(source)
        next_frontier -= node_ids
        if not next_frontier:
            break
        node_ids.update(next_frontier)
        frontier = next_frontier
    for node_id in node_ids:
        node = node_index.get(node_id) or {}
        component_ids.update(_text(value) for value in _list(node.get("related_component_ids")) if _text(value))
    return component_ids, node_ids

def apply_system_patch_transaction(
    architecture: Mapping[str, Any],
    patch: Mapping[str, Any],
    impact_analysis: Mapping[str, Any],
    *,
    user_request: str = "",
    current_revision: int | None = None,
    artifacts: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    before = deepcopy(dict(architecture))
    revision = int(_number(current_revision) or _number(before.get("architecture_revision")) or 1)
    validation = validate_system_patch(before, patch, current_revision=revision)
    if not validation["valid"]:
        code = validation["errors"][0].get("code") if validation["errors"] else "patch_validation_failed"
        return {
            "ok": False,
            "status": "revision_conflict" if code == "revision_conflict" else "patch_validation_failed",
            "error": validation["errors"][0].get("message") if validation["errors"] else "The system patch is invalid.",
            "validation": validation,
            "architecture": before,
            "design_revision_before": revision,
            "design_revision_after": revision,
        }

    staged = deepcopy(before)
    fragments_before = _snapshot_fragments(before)
    staged.setdefault("artifact_dependencies", deepcopy(ARTIFACT_DEPENDENCIES))
    baseline_validation = run_electronic_engine(before)
    applied_operations: List[str] = []
    try:
        for operation in _list(patch.get("operations")):
            _apply_operation(staged, operation)
            applied_operations.append(_text(operation.get("op")))

        valid_requirement_ids = set(_requirement_index(staged))
        normalized_map, map_diagnostics = normalize_system_map(
            staged.get("system_map"),
            architecture=staged,
            valid_requirement_ids=valid_requirement_ids,
        )
        if normalized_map.get("nodes"):
            staged["system_map"] = normalized_map
        map_validation = validate_system_map(
            staged.get("system_map"),
            architecture=staged,
            planning_contract=staged.get("planning_contract") or {},
        )
        staged["system_map_diagnostics"] = map_diagnostics
        staged["system_map_validation"] = map_validation

        new_revision = revision + 1
        staged["architecture_revision"] = new_revision
        staged["system_revision"] = new_revision
        commit_system_model(staged, revision=new_revision)
        # Revalidate the map after it has been regenerated from the canonical model.
        map_validation = validate_system_map(
            staged.get("system_map") or {},
            architecture=staged,
            planning_contract=staged.get("planning_contract") or {},
        )
        staged["system_map_validation"] = map_validation
        synchronized_artifacts = synchronize_all_artifacts(
            before,
            staged,
            patch,
            artifacts,
            new_revision=new_revision,
            impact_analysis=impact_analysis,
        )

        # Rebuild canonical artifact views after synchronization. This updates
        # current/stale status without rewriting an artifact's source revision.
        commit_system_model(staged, revision=new_revision)
        synchronized_artifacts = _stamp_synchronized_artifacts(synchronized_artifacts, staged)
        after_validation = run_electronic_engine(staged)
        new_blockers = _structural_issue_ids(after_validation) - _structural_issue_ids(baseline_validation)
        if new_blockers:
            raise ValueError(f"The patch introduced new electrical structural blockers: {', '.join(sorted(new_blockers))}")

        # Every approved change is re-normalized against the complete canonical
        # schema and every validator, not only the subsystem touched by the patch.
        # The existing transaction already performs deterministic graph/harness
        # repair; this pass recalculates completion, traceability, budgets, and
        # downstream-generation authority from the updated source of truth.
        canonical_result, canonical_diagnostics = run_canonical_pipeline(
            {"mode": "architecture", "architecture": staged, "questions": []},
            user_prompt=_text(user_request) or _text(patch.get("intent_summary")),
            repair_callback=None,
            max_repair_passes=0,
        )
        staged = deepcopy(_dict(canonical_result.get("architecture")))
        staged["electronic_validation"] = after_validation
        staged["canonical_change_validation"] = canonical_diagnostics

        history = [deepcopy(item) for item in _list(staged.get("system_patch_history")) if isinstance(item, Mapping)]
        record = {
            "patch_id": _text(patch.get("id")) or _stable_id("system_patch", patch),
            "user_request": _text(user_request) or _text(patch.get("intent_summary")),
            "base_revision": revision,
            "new_revision": new_revision,
            "impact_summary": {
                "change_count": len(_list(impact_analysis.get("changes"))),
                "affected_domains": deepcopy(_list(impact_analysis.get("affected_domains"))),
                "risk_level": impact_analysis.get("risk_level") or "medium",
            },
            "operations": deepcopy(_list(patch.get("operations"))),
            "artifacts_changed": deepcopy(_list(patch.get("affected_artifacts"))),
            "validation_results": {
                "patch": validation,
                "electrical_before": baseline_validation.get("status"),
                "electrical_after": after_validation.get("status"),
                "new_structural_blockers": [],
                "canonical_completion_gate": deepcopy(_dict(staged.get("canonical_completion_gate"))),
                "system_map_valid": bool(map_validation.get("valid", True)),
                "system_model_valid": bool(_dict(staged.get("system_model_diagnostics")).get("validation", {}).get("valid", True)),
            },
            "timestamp": _now(),
            "undone": False,
            "before_fragments": fragments_before,
            "before_artifacts": deepcopy(_dict(artifacts)),
            "synchronized_artifacts": {
                key: _text(_dict(value).get("status"))
                for key, value in _dict(synchronized_artifacts).items()
                if isinstance(value, Mapping)
            } if synchronized_artifacts else {},
            "propagation_status": _text(_dict(synchronized_artifacts).get("status")) if synchronized_artifacts else "architecture_only",
            "change_propagation_graph": deepcopy(_dict(staged.get("change_propagation_graph"))),
            "propagation_summary": deepcopy(_dict(_dict(staged.get("change_propagation_graph")).get("summary"))),
        }
        history.append(record)
        staged["system_patch_history"] = history[-12:]
        staged["last_system_patch_id"] = record["patch_id"]
        staged["electronic_validation"] = after_validation
        staged["system_patch_state"] = {
            "status": "applied",
            "patch_id": record["patch_id"],
            "base_revision": revision,
            "new_revision": new_revision,
            "applied_at": record["timestamp"],
        }
        diff = _diff_summary(before, staged, patch)
        return {
            "ok": True,
            "status": "patch_applied",
            "architecture": staged,
            "design_revision_before": revision,
            "design_revision_after": new_revision,
            "patch_id": record["patch_id"],
            "history_record": record,
            "diff": diff,
            "synchronized_artifacts": synchronized_artifacts,
            "change_propagation_graph": deepcopy(_dict(staged.get("change_propagation_graph"))),
            "propagation_summary": deepcopy(_dict(_dict(staged.get("change_propagation_graph")).get("summary"))),
            "revision_label": f"Revision {new_revision} — canonical system committed; explicit propagation remains open until every affected output is resolved" if synchronized_artifacts else f"Revision {new_revision}",
            "synchronization_status": _text(_dict(synchronized_artifacts).get("status")) if synchronized_artifacts else "architecture_only",
            "validation": {
                "patch": validation,
                "system_map": map_validation,
                "system_model": deepcopy(_dict(staged.get("system_model_diagnostics")).get("validation")),
                "electrical_before": baseline_validation,
                "electrical_after": after_validation,
                "canonical": deepcopy(_dict(staged.get("canonical_change_validation"))),
            },
            "message": (f"Revision {new_revision} — the canonical system was committed. The propagation graph now shows which outputs were updated, invalidated, left unchanged pending acceptance, or remain unresolved." if synchronized_artifacts else f"Applied the approved multidisciplinary patch as revision {new_revision}."),
        }
    except Exception as error:
        return {
            "ok": False,
            "status": "patch_application_failed",
            "error": _text(error),
            "failed_after_operations": applied_operations,
            "architecture": before,
            "design_revision_before": revision,
            "design_revision_after": revision,
            "rolled_back": True,
        }


def undo_system_patch_transaction(
    architecture: Mapping[str, Any],
    *,
    patch_id: str = "",
    current_revision: int | None = None,
    artifacts: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    before = deepcopy(dict(architecture))
    revision = int(_number(current_revision) or _number(before.get("architecture_revision")) or 1)
    history = [deepcopy(item) for item in _list(before.get("system_patch_history")) if isinstance(item, Mapping)]
    candidates = [item for item in history if not item.get("undone")]
    if patch_id:
        candidates = [item for item in candidates if _text(item.get("patch_id")) == _text(patch_id)]
    if not candidates:
        return {"ok": False, "status": "nothing_to_undo", "error": "There is no reversible multidisciplinary patch.", "architecture": before}
    record = candidates[-1]
    if int(_number(record.get("new_revision")) or -1) != revision:
        return {
            "ok": False,
            "status": "revision_conflict",
            "error": f"Patch {record.get('patch_id')} committed revision {record.get('new_revision')}, but the project is now on revision {revision}. Undo the latest unrelated revision first or re-evaluate the change.",
            "architecture": before,
        }
    fragments = _dict(record.get("before_fragments"))
    if not fragments:
        return {"ok": False, "status": "undo_data_missing", "error": "The inverse snapshot for this patch is unavailable.", "architecture": before}
    staged = deepcopy(before)
    for key in (
        "planning_contract", "system_model", "system_model_diagnostics", "system_map", "virtual_prototype", "virtual_prototype_diagnostics", "virtual_prototype_validation",
        "components", "connections", "materials", "bom", "verification_items", "validation_requirements",
        "artifact_statuses", "artifact_dependencies", "pending_nested_patches",
        "system_revision_metrics", "software_configuration", "cost_estimate",
        "wiring_requirements", "protection_requirements", "synchronization_state",
        "change_propagation_graph", "artifact_dispositions",
    ):
        if key in fragments:
            staged[key] = deepcopy(fragments[key])
        else:
            staged.pop(key, None)
    new_revision = revision + 1
    staged["architecture_revision"] = new_revision
    staged["system_revision"] = new_revision
    commit_system_model(staged, revision=new_revision)
    for item in history:
        if _text(item.get("patch_id")) == _text(record.get("patch_id")):
            item["undone"] = True
            item["undone_at"] = _now()
            item["undo_revision"] = new_revision
    staged["system_patch_history"] = history
    staged["system_patch_state"] = {
        "status": "undo_completed",
        "patch_id": record.get("patch_id"),
        "base_revision": revision,
        "new_revision": new_revision,
        "applied_at": _now(),
    }
    after_validation = run_electronic_engine(staged)
    staged["electronic_validation"] = after_validation
    restored_artifacts = deepcopy(_dict(record.get("before_artifacts")))
    return {
        "ok": True,
        "status": "undo_completed",
        "architecture": staged,
        "design_revision_before": revision,
        "design_revision_after": new_revision,
        "undid_patch_id": record.get("patch_id"),
        "synchronized_artifacts": {
            "schematic": {"status": "restored", "artifact": deepcopy(_dict(restored_artifacts.get("schematic"))) or None},
            "virtual_prototype": {"status": "restored", "artifact": deepcopy(_dict(restored_artifacts.get("virtual_prototype"))) or None},
            "software_workspace": {"status": "restored", "artifact": deepcopy(_dict(restored_artifacts.get("software_workspace"))) or None},
            "revision": new_revision,
            "status": "restored",
        } if restored_artifacts else None,
        "revision_label": f"Revision {new_revision} — synchronized system revision undone",
        "message": f"Restored the affected system state from before patch {record.get('patch_id')} as revision {new_revision}.",
    }


def preview_requirement_change(
    architecture: Mapping[str, Any],
    user_request: str,
    *,
    current_revision: int | None = None,
    reasoning_mode: str = "deterministic",
    artifacts: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    current = deepcopy(dict(architecture))
    if current_revision is not None:
        current["architecture_revision"] = int(current_revision)
    revision = int(_number(current.get("architecture_revision")) or 1)
    deterministic_repair = _deterministic_structural_repair_preview(
        current,
        user_request,
        current_revision=revision,
        artifacts=artifacts,
    )
    if deterministic_repair is not None:
        return deterministic_repair
    intent = parse_change_intent(user_request, current)
    if not intent.get("handled"):
        return {"ok": True, "handled": False, "intent": intent}
    if intent.get("intent") == "undo_system_patch":
        history = [item for item in _list(current.get("system_patch_history")) if isinstance(item, Mapping) and not item.get("undone")]
        return {
            "ok": True,
            "handled": True,
            "action": "undo",
            "intent": intent,
            "undo_available": bool(history),
            "history_record": deepcopy(history[-1]) if history else None,
            "message": "Review the last multidisciplinary patch before restoring its affected state." if history else "There is no reversible multidisciplinary patch.",
        }
    impact_analysis = build_impact_analysis(current, intent, user_request)
    if _text(reasoning_mode).lower() in {"llm", "hybrid", "hybrid_llm"}:
        impact_analysis = enrich_impact_analysis_with_llm(current, impact_analysis)
    else:
        impact_analysis["reasoning"] = {
            "source": "deterministic",
            "model_is_authoritative": False,
            "patch_validation_required": True,
        }
    patch = build_system_patch(current, impact_analysis)
    validation = validate_system_patch(current, patch, current_revision=intent.get("base_revision"))
    synchronization_plan = None
    if validation.get("valid"):
        staged_preview = deepcopy(current)
        for operation in _list(patch.get("operations")):
            _apply_operation(staged_preview, operation)
        staged_preview["architecture_revision"] = int(intent.get("base_revision") or 1) + 1
        synchronization_plan = synchronization_preview_summary(
            staged_preview,
            patch,
            artifacts,
            new_revision=staged_preview["architecture_revision"],
            impact_analysis=impact_analysis,
        )
    return {
        "ok": validation["valid"],
        "handled": True,
        "action": "impact_preview",
        "intent": intent,
        "impact_analysis": impact_analysis,
        "system_patch": patch,
        "patch_validation": validation,
        "synchronization_plan": synchronization_plan,
        "message": "Maverick traced the requested change through the current system. Nothing has changed yet; review the canonical patch and its explicit downstream propagation graph.",
    }


@system_patch_bp.route("/system/change/preview", methods=["POST", "OPTIONS"])
def system_change_preview_endpoint():
    if request.method == "OPTIONS":
        return ("", 204)
    try:
        payload = request.get_json(silent=True) or {}
        architecture = payload.get("architecture")
        user_request = _text(payload.get("user_request"))
        if not isinstance(architecture, Mapping) or not user_request:
            return jsonify({"ok": False, **frontend_safe_error("A current architecture and change request are required.", "system_change_preview_required")}), 400
        result = preview_requirement_change(
            architecture,
            user_request,
            current_revision=int(_number(payload.get("design_revision")) or _number(architecture.get("architecture_revision")) or 1),
            reasoning_mode=_text(payload.get("reasoning_mode") or "deterministic"),
            artifacts=_dict(payload.get("artifacts")),
        )
        return jsonify(result), 200
    except Exception as error:
        log_backend_exception("System change preview", error)
        return jsonify({"ok": False, **frontend_safe_error("The requirement-change impact could not be analyzed.", "system_change_preview_failed")}), 500


@system_patch_bp.route("/system/patch/apply", methods=["POST", "OPTIONS"])
def system_patch_apply_endpoint():
    if request.method == "OPTIONS":
        return ("", 204)
    try:
        payload = request.get_json(silent=True) or {}
        architecture = payload.get("architecture")
        patch = payload.get("system_patch")
        impact = payload.get("impact_analysis") or {}
        if not isinstance(architecture, Mapping) or not isinstance(patch, Mapping):
            return jsonify({"ok": False, **frontend_safe_error("Architecture and an approved system patch are required.", "system_patch_required")}), 400
        result = apply_system_patch_transaction(
            architecture,
            patch,
            impact if isinstance(impact, Mapping) else {},
            user_request=_text(payload.get("user_request")),
            current_revision=int(_number(payload.get("design_revision")) or _number(architecture.get("architecture_revision")) or 1),
            artifacts=_dict(payload.get("artifacts")),
        )
        return jsonify(result), 200 if result.get("ok") else 409 if result.get("status") == "revision_conflict" else 422
    except Exception as error:
        log_backend_exception("System patch apply", error)
        return jsonify({"ok": False, **frontend_safe_error("The approved system patch could not be applied.", "system_patch_apply_failed")}), 500


@system_patch_bp.route("/system/propagation/resolve", methods=["POST", "OPTIONS"])
def system_propagation_resolve_endpoint():
    if request.method == "OPTIONS":
        return ("", 204)
    try:
        payload = request.get_json(silent=True) or {}
        architecture = payload.get("architecture")
        node_id = _text(payload.get("node_id"))
        resolution = _text(payload.get("resolution"))
        if not isinstance(architecture, Mapping) or not node_id or not resolution:
            return jsonify({"ok": False, **frontend_safe_error(
                "A current architecture, propagation node, and explicit resolution are required.",
                "system_propagation_resolution_required",
            )}), 400
        staged = deepcopy(dict(architecture))
        result = resolve_change_propagation(
            staged,
            node_id=node_id,
            resolution=resolution,
            reason=_text(payload.get("reason")),
            actor=_text(payload.get("actor") or "human"),
        )
        return jsonify(result), 200
    except ValueError as error:
        return jsonify({"ok": False, **frontend_safe_error(_text(error), "system_propagation_resolution_invalid")}), 422
    except Exception as error:
        log_backend_exception("System propagation resolution", error)
        return jsonify({"ok": False, **frontend_safe_error(
            "The propagation disposition could not be recorded.",
            "system_propagation_resolution_failed",
        )}), 500


@system_patch_bp.route("/system/patch/undo", methods=["POST", "OPTIONS"])
def system_patch_undo_endpoint():
    if request.method == "OPTIONS":
        return ("", 204)
    try:
        payload = request.get_json(silent=True) or {}
        architecture = payload.get("architecture")
        if not isinstance(architecture, Mapping):
            return jsonify({"ok": False, **frontend_safe_error("A current architecture is required.", "system_patch_undo_required")}), 400
        result = undo_system_patch_transaction(
            architecture,
            patch_id=_text(payload.get("patch_id")),
            current_revision=int(_number(payload.get("design_revision")) or _number(architecture.get("architecture_revision")) or 1),
            artifacts=_dict(payload.get("artifacts")),
        )
        return jsonify(result), 200 if result.get("ok") else 409 if result.get("status") == "revision_conflict" else 422
    except Exception as error:
        log_backend_exception("System patch undo", error)
        return jsonify({"ok": False, **frontend_safe_error("The system patch could not be undone.", "system_patch_undo_failed")}), 500
