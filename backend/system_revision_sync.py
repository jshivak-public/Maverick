"""Atomic synchronization of derived Maverick artifacts after a system patch.

The canonical system model supplies an electrical-architecture projection to the
existing schematic, Virtual Prototype/CAD, and Software Workspace synchronizers.
This module preserves user edits while advancing only artifacts that were
actually regenerated or deterministically synchronized. Every other artifact
keeps its exact source revision and becomes visibly stale.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import re
from typing import Any, Dict, Mapping, MutableMapping, Sequence

from architecture.cad_model import normalize_cad_model, validate_cad_model
from software_workspace import build_bindings, derive_requirements, validate_project


def _list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else list(value) if isinstance(value, (tuple, set)) else [value]


def _dict(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _positive_int(value: Any, default: int = 0) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _artifact_source_revision(architecture: Mapping[str, Any], artifact_type: str, *status_aliases: str) -> int:
    model = _dict(architecture.get("system_model"))
    manifest = _dict(_dict(model.get("artifact_manifests")).get(artifact_type))
    for key in (
        "source_revision", "synchronized_revision", "system_revision",
        "architecture_source_revision", "source_architecture_revision",
    ):
        candidate = _positive_int(manifest.get(key))
        if candidate:
            return candidate
    statuses = _dict(architecture.get("artifact_statuses"))
    for alias in (artifact_type, *status_aliases):
        status = _dict(statuses.get(alias))
        for key in ("source_revision", "synchronized_revision", "system_revision", "architecture_revision"):
            candidate = _positive_int(status.get(key))
            if candidate:
                return candidate
    return 0


def _component_index(architecture: Mapping[str, Any]) -> dict[str, dict]:
    return {
        _text(item.get("id")): dict(item)
        for item in _list(architecture.get("components"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }


def _operation_component_ids(patch: Mapping[str, Any]) -> set[str]:
    ids: set[str] = set()
    for operation in _list(patch.get("operations")):
        if not isinstance(operation, Mapping):
            continue
        component_id = _text(operation.get("component_id"))
        if component_id:
            ids.add(component_id)
        component = _dict(operation.get("component"))
        if _text(component.get("id")):
            ids.add(_text(component.get("id")))
    return ids


def _patch_operation_names(patch: Mapping[str, Any]) -> set[str]:
    return {
        _text(operation.get("op"))
        for operation in _list(patch.get("operations"))
        if isinstance(operation, Mapping) and _text(operation.get("op"))
    }


def _patch_requires_schematic_regeneration(patch: Mapping[str, Any]) -> bool:
    topology_operations = {
        "set_requirement",
        "update_requirement",
        "replace_component",
        "upsert_component",
        "upsert_connection",
        "remove_connection",
        "add_system_relationship",
        "apply_nested_patch",
        "regenerate_derived_artifact",
    }
    return bool(_patch_operation_names(patch) & topology_operations)


PROPAGATION_TERMINAL_RESOLUTIONS = {
    "applied",
    "recalculated",
    "regenerated",
    "accepted_unchanged",
    "unresolved",
}

PROPAGATION_ARTIFACT_ALIASES = {
    "requirements": "requirements",
    "system_map": "system_map",
    "architecture": "electrical_architecture",
    "electrical_architecture": "electrical_architecture",
    "power_budget": "power_budget",
    "bom": "bom",
    "cost_estimate": "cost_estimate",
    "schematic": "schematic",
    "firmware": "firmware_workspace",
    "firmware_configuration": "firmware_workspace",
    "firmware_workspace": "firmware_workspace",
    "software_workspace": "firmware_workspace",
    "mechanical_specification": "virtual_prototype",
    "mechanical_model": "virtual_prototype",
    "physical_integration": "virtual_prototype",
    "cad": "virtual_prototype",
    "virtual_prototype": "virtual_prototype",
    "mass_estimate": "mass_estimate",
    "flight_time_test": "flight_time_test",
    "verification": "test_plan",
    "test_plan": "test_plan",
    "build_instructions": "build_plan",
    "build_plan": "build_plan",
}


def _normalize_propagation_artifact(value: Any) -> str:
    token = re.sub(r"[^a-z0-9]+", "_", _text(value).lower()).strip("_")
    return PROPAGATION_ARTIFACT_ALIASES.get(token, token)


def _patch_search_text(patch: Mapping[str, Any], impact_analysis: Mapping[str, Any] | None = None) -> str:
    return json.dumps({
        "patch": patch,
        "impact_analysis": _dict(impact_analysis),
    }, sort_keys=True, default=str).lower()


def _search_has_any(text_blob: str, terms: Sequence[str]) -> bool:
    """Match engineering terms as bounded tokens, not JSON-key substrings.

    In particular, the token ``esc`` must not match the key ``description``.
    This keeps propagation impact inference explicit and prevents unrelated
    artifacts from entering the graph because of serialization vocabulary.
    """
    for term in terms:
        normalized = _text(term).lower()
        if not normalized:
            continue
        pattern = re.escape(normalized).replace(r"\ ", r"\s+")
        if re.search(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", text_blob):
            return True
    return False


def _change_root_nodes(patch: Mapping[str, Any]) -> list[dict]:
    roots: list[dict] = []
    seen: set[str] = set()
    for index, operation in enumerate(_list(patch.get("operations"))):
        if not isinstance(operation, Mapping):
            continue
        operation_name = _text(operation.get("op")) or "change"
        subject_id = _text(
            operation.get("requirement_id")
            or operation.get("component_id")
            or operation.get("connection_id")
            or operation.get("module_id")
            or operation.get("node_id")
            or _dict(operation.get("component")).get("id")
            or _dict(operation.get("connection")).get("id")
        )
        root_id = f"change:{subject_id or operation_name}:{index + 1}"
        if root_id in seen:
            continue
        seen.add(root_id)
        label = _text(
            operation.get("description")
            or operation.get("reason")
            or operation.get("intent_summary")
            or operation.get("subject")
            or subject_id
            or operation_name.replace("_", " ")
        )
        roots.append({
            "id": root_id,
            "node_type": "change",
            "label": label[:180] or "Approved system change",
            "operation": operation_name,
            "subject_id": subject_id,
            "status": "changed",
            "resolution": "applied",
            "affected": True,
            "terminal": True,
        })
    if roots:
        return roots
    return [{
        "id": "change:approved_command",
        "node_type": "change",
        "label": _text(patch.get("intent_summary")) or "Approved system change",
        "operation": "change",
        "subject_id": "",
        "status": "changed",
        "resolution": "applied",
        "affected": True,
        "terminal": True,
    }]


def _status_record(statuses: Mapping[str, Any], *keys: str) -> dict:
    for key in keys:
        value = statuses.get(key)
        if isinstance(value, Mapping):
            return dict(value)
    return {}


def _propagation_outcome(artifact_id: str, status: Mapping[str, Any], *, affected: bool) -> tuple[str, str, bool]:
    token = _text(status.get("status")).lower() or "not_generated"
    if not affected:
        return "unaffected", "not_applicable", True
    if token in {"current", "updated", "synchronized", "synced", "complete", "verified"}:
        resolution = "recalculated" if artifact_id in {"power_budget", "mass_estimate"} else "applied"
        return token, resolution, True
    if token in {"accepted_unchanged"}:
        return token, "accepted_unchanged", True
    if token in {"unresolved"}:
        return token, "unresolved", True
    if token in {"unchanged_requires_acceptance", "unaffected_requires_acceptance", "still_valid_requires_acceptance"}:
        return token, "pending_acceptance", False
    if token in {"stale", "out_of_date", "requires_regeneration", "stale_requires_ai_regeneration", "not_generated"}:
        return token, "pending_regeneration", False
    if token in {"invalidated"}:
        return token, "pending_regeneration", False
    if token in {"substitution_required"}:
        return token, "pending_regeneration", False
    if token in {"blocked", "failed", "requires_review"}:
        return token, "pending", False
    return token, "pending", False


def _impact_artifact_ids(impact_analysis: Mapping[str, Any] | None, patch: Mapping[str, Any]) -> set[str]:
    ids: set[str] = {"electrical_architecture", "system_map", "requirements"}
    impact = _dict(impact_analysis)
    for item in _list(impact.get("affected_artifacts")) + _list(impact.get("artifacts")):
        if isinstance(item, Mapping):
            candidate = item.get("artifact") or item.get("id") or item.get("artifact_id")
        else:
            candidate = item
        normalized = _normalize_propagation_artifact(candidate)
        if normalized:
            ids.add(normalized)
    for change in _list(impact.get("changes")):
        if not isinstance(change, Mapping):
            continue
        for candidate in _list(change.get("artifact_impacts")):
            normalized = _normalize_propagation_artifact(candidate)
            if normalized:
                ids.add(normalized)
    text_blob = _patch_search_text(patch, impact_analysis)
    if _search_has_any(text_blob, ("battery", "voltage", "current", "power", "motor", "esc", "runtime", "endurance")):
        ids.add("power_budget")
    if _search_has_any(text_blob, ("mass", "weight", "payload", "battery", "center of gravity", "centre of gravity", "cg")):
        ids.add("mass_estimate")
    if _search_has_any(text_blob, ("flight time", "flight-time", "endurance", "runtime", "range test")):
        ids.add("flight_time_test")
    return ids


def _metric_statuses(staged_architecture: Mapping[str, Any], patch: Mapping[str, Any], impact_analysis: Mapping[str, Any] | None) -> dict[str, dict]:
    search_text = _patch_search_text(patch, impact_analysis)
    power_affected = _search_has_any(search_text, ("battery", "voltage", "current", "power", "motor", "esc", "runtime", "endurance"))
    mass_affected = _search_has_any(search_text, ("mass", "weight", "payload", "battery", "center of gravity", "centre of gravity", "cg"))
    flight_affected = _search_has_any(search_text, ("flight time", "flight-time", "endurance", "runtime"))
    return {
        "power_budget": {
            "status": "recalculated" if power_affected and isinstance(staged_architecture.get("power_budget"), Mapping) else "requires_review" if power_affected else "unaffected",
            "reason": (
                "The canonical power budget was recalculated from the approved revision."
                if power_affected and isinstance(staged_architecture.get("power_budget"), Mapping)
                else "The change affects power assumptions, but no deterministic budget snapshot was available."
                if power_affected
                else "The approved change does not affect the power budget."
            ),
        },
        "mass_estimate": {
            "status": "recalculated" if mass_affected and bool(_dict(staged_architecture.get("system_revision_metrics"))) else "requires_review" if mass_affected else "unaffected",
            "reason": (
                "The canonical mass inputs were recalculated; physical placement still requires its own artifact update."
                if mass_affected and bool(_dict(staged_architecture.get("system_revision_metrics")))
                else "Mass is affected, but a complete deterministic mass estimate is not available."
                if mass_affected
                else "The approved change does not affect the mass estimate."
            ),
        },
        "flight_time_test": {
            "status": "invalidated" if flight_affected else "unaffected",
            "reason": (
                "The prior endurance or runtime result no longer proves the revised system and must be rerun."
                if flight_affected
                else "The approved change does not invalidate endurance verification."
            ),
        },
    }


def _propagation_summary(nodes: Sequence[Mapping[str, Any]]) -> dict:
    affected = [dict(node) for node in nodes if node.get("affected") and node.get("node_type") != "change"]
    pending = [node for node in affected if not node.get("terminal")]
    unresolved = [node for node in affected if node.get("resolution") == "unresolved"]
    complete = not pending
    state = "resolved_with_unresolved" if complete and unresolved else "resolved" if complete else "pending"
    return {
        "state": state,
        "complete": complete,
        "all_current": complete and not unresolved and all(node.get("resolution") in {"applied", "recalculated", "regenerated", "accepted_unchanged"} for node in affected),
        "affected_count": len(affected),
        "resolved_count": len(affected) - len(pending),
        "pending_count": len(pending),
        "unresolved_count": len(unresolved),
        "pending_node_ids": [node.get("id") for node in pending],
        "unresolved_node_ids": [node.get("id") for node in unresolved],
    }


def build_change_propagation_graph(
    staged_architecture: Mapping[str, Any],
    patch: Mapping[str, Any],
    statuses: Mapping[str, Any],
    *,
    new_revision: int,
    impact_analysis: Mapping[str, Any] | None = None,
) -> dict:
    model = _dict(staged_architecture.get("system_model"))
    roots = _change_root_nodes(patch)
    affected_ids = _impact_artifact_ids(impact_analysis, patch)
    metric_statuses = _metric_statuses(staged_architecture, patch, impact_analysis)
    artifact_specs = [
        ("requirements", "Requirements", ("requirements",)),
        ("system_map", "Architecture", ("system_map",)),
        ("electrical_architecture", "Electrical architecture", ("electrical_architecture", "architecture")),
        ("power_budget", "Power budget", ("power_budget",)),
        ("bom", "BOM", ("bom",)),
        ("schematic", "Schematic", ("schematic",)),
        ("firmware_workspace", "Firmware", ("firmware_workspace", "firmware_configuration", "software_workspace")),
        ("virtual_prototype", "Mechanical model", ("virtual_prototype", "mechanical_specification", "cad")),
        ("mass_estimate", "Mass estimate", ("mass_estimate",)),
        ("test_plan", "Test plan", ("test_plan", "verification")),
        ("flight_time_test", "Flight-time test", ("flight_time_test",)),
        ("build_plan", "Build plan", ("build_plan", "build_instructions")),
        ("cost_estimate", "Cost estimate", ("cost_estimate",)),
    ]
    nodes: list[dict] = [deepcopy(node) for node in roots]
    edges: list[dict] = []
    root_ids = [node["id"] for node in roots]
    for artifact_id, label, aliases in artifact_specs:
        status = metric_statuses.get(artifact_id) or _status_record(statuses, *aliases)
        status_token = _text(status.get("status")).lower()
        affected = artifact_id in affected_ids or status_token in {
            "unchanged_requires_acceptance",
            "unaffected_requires_acceptance",
            "still_valid_requires_acceptance",
        }
        token, resolution, terminal = _propagation_outcome(artifact_id, status, affected=affected)
        node_id = f"artifact:{artifact_id}"
        node = {
            "id": node_id,
            "node_type": "metric" if artifact_id in {"power_budget", "mass_estimate", "flight_time_test"} else "artifact",
            "artifact_type": artifact_id,
            "label": label,
            "status": token,
            "resolution": resolution,
            "affected": affected,
            "terminal": terminal,
            "reason": _text(status.get("reason") or status.get("summary")),
            "source_revision": status.get("source_revision"),
            "target_revision": new_revision,
            "artifact_revision_id": _text(status.get("artifact_revision_id")),
            "system_revision_id": _text(status.get("system_revision_id")),
            "allowed_resolutions": (
                ["regenerated", "unresolved"]
                if resolution == "pending_regeneration"
                else ["accepted_unchanged", "unresolved"]
                if resolution == "pending_acceptance"
                else ["unresolved"]
                if not terminal
                else []
            ),
        }
        nodes.append(node)
        for root_id in root_ids:
            edges.append({
                "id": f"propagation:{root_id}:{node_id}",
                "from": root_id,
                "to": node_id,
                "type": "invalidates_or_updates" if affected else "evaluated_unaffected",
            })
    summary = _propagation_summary(nodes)
    return {
        "project_id": _text(model.get("project_id") or staged_architecture.get("project_id")),
        "system_revision_id": _text(model.get("system_revision_id") or staged_architecture.get("system_revision_id")),
        "revision": new_revision,
        "change_id": _text(patch.get("id")) or f"system_change_{new_revision}",
        "nodes": nodes,
        "edges": edges,
        "summary": summary,
        "created_at": _now(),
        "updated_at": _now(),
    }


def _payload_upgrade_profile(architecture: Mapping[str, Any]) -> dict:
    return _dict(_dict(architecture.get("system_revision_metrics")).get("payload_upgrade"))


def _part_lineage(part: Mapping[str, Any]) -> set[str]:
    values = [
        part.get("id"), part.get("architectureComponentId"), part.get("source_component_id"),
        part.get("sourceComponentId"), part.get("component_id"),
        *_list(part.get("source_component_ids")), *_list(part.get("sourceComponentIds")),
    ]
    return {_text(value) for value in values if _text(value)}


def _find_schematic_parts(state: Mapping[str, Any], component_id: str, component: Mapping[str, Any]) -> list[dict]:
    parts = [item for item in _list(state.get("schematicParts")) if isinstance(item, Mapping)]
    exact = [dict(part) for part in parts if component_id in _part_lineage(part)]
    if exact:
        return exact
    terms = [
        _text(component_id).lower(),
        _text(component.get("label") or component.get("name")).lower(),
        _text(component.get("part_id")).lower(),
    ]
    terms = [term for term in terms if len(term) >= 4]
    matches = []
    for part in parts:
        haystack = " ".join(_text(part.get(key)) for key in ("id", "label", "name", "partNumber", "exactPart")).lower()
        if any(term in haystack or haystack in term for term in terms if haystack):
            matches.append(dict(part))
    return matches


def _trace_touches_part(trace: Mapping[str, Any], part_ids: set[str]) -> bool:
    for point in _list(trace.get("points")):
        if not isinstance(point, Mapping):
            continue
        pin_id = _text(point.get("pinId") or point.get("pin_id"))
        if any(pin_id.startswith(f"{part_id}-pin-") for part_id in part_ids):
            return True
    return False


def build_focused_schematic_patch(
    state: Mapping[str, Any],
    architecture: Mapping[str, Any],
    patch: Mapping[str, Any],
    *,
    new_revision: int,
) -> Dict[str, Any] | None:
    if not isinstance(state, Mapping) or not _list(state.get("schematicParts")):
        return None
    components = _component_index(architecture)
    affected_component_ids = _operation_component_ids(patch)
    part_ids: set[str] = set()
    operations: list[dict] = []
    operation_index = 0

    def add_part_property(part_id: str, prop: str, value: Any, reason: str) -> None:
        nonlocal operation_index
        operation_index += 1
        operations.append({
            "operation_id": f"system_sync_part_{operation_index}",
            "op": "update_part_property",
            "atomic_group_id": "system_revision_sync",
            "reason": reason,
            "expected_schematic_revision": int(state.get("schematicRevision") or 1),
            "architecture_source_revision": new_revision,
            "evidence_ids": [],
            "approval_required": True,
            "preconditions": [],
            "expected_result": {"property": prop, "value": value},
            "part_id": part_id,
            "property": prop,
            "value": deepcopy(value),
        })

    for component_id in sorted(affected_component_ids):
        component = components.get(component_id)
        if not component:
            continue
        matched = _find_schematic_parts(state, component_id, component)
        if not matched:
            continue
        exact_part = _text(component.get("exact_part") or component.get("selected_part") or component.get("label"))
        ratings = deepcopy(_dict(component.get("design_ratings")) or _dict(component.get("selection_constraints")))
        for part in matched:
            part_id = _text(part.get("id"))
            if not part_id:
                continue
            part_ids.add(part_id)
            if exact_part:
                add_part_property(part_id, "label", exact_part, "Synchronize the selected architecture component without moving the editable symbol.")
                add_part_property(part_id, "exactPart", exact_part, "Keep the schematic part selection aligned with the approved architecture revision.")
            if ratings:
                add_part_property(part_id, "designRatings", ratings, "Attach the approved current, voltage, torque, and payload design envelope.")
            add_part_property(part_id, "architectureRevision", new_revision, "Record the synchronized architecture source revision.")

    payload_profile = _payload_upgrade_profile(architecture)
    if payload_profile:
        traces = [item for item in _list(state.get("traces")) if isinstance(item, Mapping)]
        motor_current = int(payload_profile.get("motor_design_current_a") or 21)
        battery_current = int(payload_profile.get("battery_design_current_a") or 60)
        motor_gauge = _text(payload_profile.get("motor_wire_gauge")) or "12 AWG"
        battery_gauge = _text(payload_profile.get("battery_wire_gauge")) or "8 AWG"
        for trace in traces:
            if not _trace_touches_part(trace, part_ids):
                continue
            net_id = _text(trace.get("netId") or trace.get("net_id"))
            if not net_id:
                continue
            net_class = _text(trace.get("netClass") or trace.get("net_class")).lower()
            label = _text(trace.get("label") or net_id).lower()
            if any(term in f"{net_class} {label}" for term in ("motor", "hbridge", "driver_output")):
                gauge, design_current = motor_gauge, motor_current
            elif any(term in f"{net_class} {label}" for term in ("vbat", "battery", "power", "24v")):
                gauge, design_current = battery_gauge, battery_current
            else:
                continue
            operation_index += 1
            operations.append({
                "operation_id": f"system_sync_net_{operation_index}",
                "op": "update_net_property",
                "atomic_group_id": "system_revision_sync",
                "reason": "Synchronize conductor requirements with the approved architecture power budget.",
                "expected_schematic_revision": int(state.get("schematicRevision") or 1),
                "architecture_source_revision": new_revision,
                "evidence_ids": [],
                "approval_required": True,
                "preconditions": [],
                "expected_result": {"minimumWireGauge": gauge, "designCurrentA": design_current},
                "net_id": net_id,
                "property": "minimumWireGauge",
                "value": gauge,
            })
            operation_index += 1
            operations.append({
                "operation_id": f"system_sync_net_current_{operation_index}",
                "op": "update_net_property",
                "atomic_group_id": "system_revision_sync",
                "reason": "Record the approved design-current envelope on the affected conductor.",
                "expected_schematic_revision": int(state.get("schematicRevision") or 1),
                "architecture_source_revision": new_revision,
                "evidence_ids": [],
                "approval_required": True,
                "preconditions": [],
                "expected_result": {"designCurrentA": design_current},
                "net_id": net_id,
                "property": "designCurrentA",
                "value": design_current,
            })

    if not operations:
        return None
    return {
        "schema_version": "1.0",
        "command_type": "patch",
        "request_id": f"system_revision_schematic_{new_revision}",
        "base_schematic_revision": int(state.get("schematicRevision") or 1),
        "base_architecture_revision": new_revision,
        "intent_summary": "Synchronize architecture-linked component metadata and validated implementation constraints for the approved system revision.",
        "affected_part_ids": sorted(part_ids),
        "affected_net_ids": sorted({
            _text(operation.get("net_id")) for operation in operations if _text(operation.get("net_id"))
        }),
        "operations": operations,
        "validation_expectations": {"must_not_increase_structural_blockers": True},
    }


def synchronize_schematic(
    state: Mapping[str, Any] | None,
    architecture: Mapping[str, Any],
    patch: Mapping[str, Any],
    *,
    new_revision: int,
) -> Dict[str, Any]:
    if not isinstance(state, Mapping) or not _list(state.get("schematicParts")):
        return {"status": "not_present", "artifact": None, "patch": None, "validation": None}
    program = build_focused_schematic_patch(state, architecture, patch, new_revision=new_revision)
    if not program:
        candidate = deepcopy(dict(state))
        if _patch_requires_schematic_regeneration(patch):
            source_revision = int(candidate.get("architectureSourceRevision") or max(0, new_revision - 1))
            candidate["schematicSyncStatus"] = "out_of_date"
            candidate["staleAgainstArchitectureRevision"] = new_revision
            candidate["lastValidArchitectureRevision"] = source_revision
            return {
                "status": "requires_regeneration",
                "artifact": candidate,
                "patch": None,
                "validation": None,
                "reason": "The approved change alters requirements, component topology, or interfaces beyond a safe metadata-only schematic patch.",
            }
        source_revision = int(candidate.get("architectureSourceRevision") or max(0, new_revision - 1))
        candidate["architectureSourceRevision"] = source_revision
        candidate["schematicSyncStatus"] = "unchanged_requires_acceptance"
        candidate["staleAgainstArchitectureRevision"] = new_revision
        candidate["lastValidArchitectureRevision"] = source_revision
        return {
            "status": "unchanged_requires_acceptance",
            "artifact": candidate,
            "patch": None,
            "validation": None,
            "reason": "The schematic topology appears unaffected, but the existing artifact must be explicitly accepted as unchanged before propagation can close.",
        }
    # Import lazily to avoid the module cycle:
    # schematic_patch -> system_revision_sync -> schematic_patch.
    # Synchronization is invoked only after both modules have finished loading.
    from schematic_patch import apply_patch as apply_schematic_patch

    result = apply_schematic_patch(
        state,
        program,
        int(state.get("schematicRevision") or 1),
        new_revision,
        architecture,
        user_approved=True,
        user_request="Approved synchronized system revision",
    )
    if not result.get("ok"):
        raise ValueError(result.get("error") or (result.get("errors") or ["Focused schematic patch failed"])[0])
    candidate = deepcopy(_dict(result.get("schematic_state")))
    candidate["schematicSyncStatus"] = "synced"
    candidate["architectureSourceRevision"] = new_revision
    history = [dict(item) for item in _list(candidate.get("systemPatchHistory")) if isinstance(item, Mapping)]
    history.append(deepcopy(_dict(result.get("history_record"))))
    candidate["systemPatchHistory"] = history[-20:]
    return {
        "status": "synchronized",
        "artifact": candidate,
        "patch": program,
        "diff": deepcopy(result.get("diff")),
        "validation": deepcopy(result.get("validation_after")),
    }


def _replace_exact_line(content: str, before: str, after: str) -> str:
    index = content.find(before)
    if index < 0:
        return content
    return f"{content[:index]}{after}{content[index + len(before):]}"


def _binding_line(files: Mapping[str, str], binding: Mapping[str, Any]) -> str:
    content = str(files.get(_text(binding.get("path"))) or "")
    variable = re.escape(_text(binding.get("variable")))
    match = re.search(rf"^.*\b{variable}\b.*$", content, flags=re.MULTILINE)
    return match.group(0) if match else ""


def synchronize_software(
    existing: Mapping[str, Any] | None,
    architecture: Mapping[str, Any],
    patch: Mapping[str, Any] | None = None,
    impact_analysis: Mapping[str, Any] | None = None,
    *,
    new_revision: int,
) -> Dict[str, Any]:
    """Synchronize linked values without regenerating the canonical firmware artifact.

    Initial firmware generation is AI-assisted from the canonical system model. A system
    revision may update only declared bindings and manifest lineage; it must not invoke the
    generator or overwrite unrelated source files during preview/apply.
    """
    if not isinstance(existing, Mapping) or not _dict(existing.get("files")):
        return {
            "status": "not_present_requires_generation",
            "artifact": None,
            "edits": [],
            "validation": None,
        }

    current = deepcopy(dict(existing))
    files = {str(path): str(content) for path, content in _dict(current.get("files")).items()}
    current_bindings = [dict(item) for item in _list(current.get("bindings")) if isinstance(item, Mapping)]
    inferred_bindings = {
        _text(item.get("variable")): dict(item)
        for item in build_bindings(derive_requirements(dict(architecture)))
        if isinstance(item, Mapping) and _text(item.get("variable"))
    }
    explicit_constants = _dict(_dict(architecture.get("software_configuration")).get("constants"))
    desired_values: dict[str, Any] = {
        variable: binding.get("value")
        for variable, binding in inferred_bindings.items()
    }
    desired_values.update({str(key): value for key, value in explicit_constants.items()})

    edits: list[dict] = []
    next_bindings: list[dict] = []
    for binding in current_bindings:
        variable = _text(binding.get("variable"))
        path = _text(binding.get("path"))
        desired_value = desired_values.get(variable, binding.get("value"))
        next_binding = deepcopy(binding)
        next_binding["value"] = desired_value
        next_bindings.append(next_binding)
        if variable not in desired_values or path not in files:
            continue
        before_line = _binding_line(files, binding)
        if not before_line:
            continue
        # Replace only the numeric literal on the declared binding line. This handles
        # C/C++ constexpr values, Python assignments, and simple key=value configs.
        match = re.search(
            rf"(?P<prefix>\b{re.escape(variable)}\b\s*(?:=|:)\s*)(?P<value>-?\d+(?:\.\d+)?)(?P<suffix>f?)",
            before_line,
        )
        if not match:
            continue
        try:
            numeric = float(desired_value)
        except (TypeError, ValueError):
            continue
        suffix = match.group("suffix")
        floating_literal = suffix == "f" or ("constexpr" in before_line and re.search(r"\b(?:float|double)\b", before_line))
        if floating_literal:
            rendered = f"{numeric:.1f}" if abs(numeric - round(numeric)) < 1e-9 else str(round(numeric, 6)).rstrip("0").rstrip(".")
            rendered += "f"
        else:
            rendered = str(int(numeric)) if abs(numeric - round(numeric)) < 1e-9 else str(round(numeric, 6)).rstrip("0").rstrip(".")
        after_line = f"{before_line[:match.start('value')]}{rendered}{before_line[match.end('suffix'):] if suffix else before_line[match.end('value'):]}"
        if after_line == before_line:
            continue
        files[path] = _replace_exact_line(files[path], before_line, after_line)
        edits.append({
            "path": path,
            "variable": variable,
            "before": before_line,
            "after": after_line,
            "reason": binding.get("requirement") or "Canonical system-model binding synchronized.",
            "source_ids": deepcopy(_list(binding.get("source_ids"))),
        })

    firmware_affected = "firmware_workspace" in _impact_artifact_ids(impact_analysis, _dict(patch))
    if not firmware_affected or not edits:
        source_revision = _positive_int(
            current.get("source_system_revision")
            or current.get("architecture_revision")
            or _dict(current.get("artifact_manifest")).get("source_revision")
        ) or max(1, new_revision - 1)
        current["canonical_status"] = "unchanged_requires_acceptance"
        current["stale_against_system_revision"] = new_revision
        current["source_system_revision"] = source_revision
        return {
            "status": "unchanged_requires_acceptance" if firmware_affected else "unaffected_requires_acceptance",
            "artifact": current,
            "edits": [],
            "validation": deepcopy(current.get("validation")) or validate_project(files),
            "reason": (
                "No declared firmware binding changed. Explicitly accept the existing firmware artifact as unchanged or mark the impact unresolved."
                if firmware_affected
                else "The impact graph found no firmware dependency, but the existing artifact must be explicitly accepted as unchanged before propagation can close."
            ),
        }

    manifest_payload: dict = {}
    try:
        manifest_payload = json.loads(files.get("maverick-system.json") or "{}")
        if not isinstance(manifest_payload, dict):
            manifest_payload = {}
    except json.JSONDecodeError:
        manifest_payload = {}
    project_id = _text(_dict(architecture.get("system_model")).get("project_id") or architecture.get("project_id") or current.get("project_id") or "project")
    manifest_payload.update({
        "schema_version": 1,
        "artifact_id": _text(current.get("artifact_id")) or f"firmware_{re.sub(r'[^a-z0-9]+', '_', project_id.lower()).strip('_') or 'project'}",
        "artifact_type": "canonical_firmware_model",
        "generator": "Maverick Canonical Firmware Agent",
        "generation_mode": _text(current.get("generation_mode")) or "canonical_ai",
        "project_id": project_id,
        "project_name": current.get("project_name"),
        "project_type": current.get("project_type") or manifest_payload.get("project_type") or "configuration_bundle",
        "source_system_revision": new_revision,
        "required_files": sorted({
            path
            for path in (
                [str(item) for item in _list(manifest_payload.get("required_files"))]
                or list(_dict(manifest_payload.get("file_traceability")).keys())
            )
            if path in files and path != "maverick-system.json"
        }),
        "bindings": next_bindings,
    })
    files["maverick-system.json"] = json.dumps(manifest_payload, indent=2) + "\n"

    history = [dict(item) for item in _list(current.get("patch_history")) if isinstance(item, Mapping)]
    history.append({
        "patch_id": f"system_revision_software_{new_revision}",
        "request": "Synchronize canonical firmware with approved system revision",
        "summary": f"Updated {len(edits)} declared firmware binding{'s' if len(edits) != 1 else ''} without regenerating unrelated files.",
        "edits": edits,
        "applied_at": _now(),
        "system_revision": new_revision,
    })
    current.update({
        "artifact_type": "canonical_firmware_model",
        "generation_mode": current.get("generation_mode") or "canonical_ai",
        "canonical_status": "current",
        "project_id": project_id,
        "source_system_revision": new_revision,
        "architecture_revision": new_revision,
        "files": files,
        "bindings": next_bindings,
        "pending_patch": None,
        "patch_history": history[-30:],
        "validation": validate_project(files),
    })
    return {"status": "synchronized", "artifact": current, "edits": edits, "validation": current["validation"]}

def _sync_cad_parameters(prototype: MutableMapping[str, Any], affected_part_ids: set[str], new_revision: int) -> None:
    prototype["cad_model"] = normalize_cad_model(prototype.get("cad_model"), prototype)
    model = _dict(prototype.get("cad_model"))
    part_map = {
        _text(part.get("id")): part for part in _list(prototype.get("parts"))
        if isinstance(part, Mapping) and _text(part.get("id"))
    }
    for parameter in _list(model.get("parameters")):
        if not isinstance(parameter, MutableMapping):
            continue
        target = _dict(parameter.get("target"))
        part_id = _text(target.get("part_id"))
        axis = _text(target.get("axis"))
        if part_id not in affected_part_ids or axis not in {"x", "y", "z"}:
            continue
        dimensions = _dict(part_map.get(part_id, {}).get("dimensions"))
        try:
            value = float(dimensions.get(axis))
        except (TypeError, ValueError):
            continue
        if value > 0:
            parameter["value"] = value
            parameter["expression"] = ""
    model["revision"] = max(int(model.get("revision") or 1) + 1, new_revision)
    history = [dict(item) for item in _list(model.get("history")) if isinstance(item, Mapping)]
    history.append({
        "revision": model["revision"],
        "intent_summary": "Synchronize payload, drive, battery, and chassis geometry with the approved system revision.",
        "changed_part_ids": sorted(affected_part_ids),
        "timestamp": _now(),
    })
    model["history"] = history[-40:]
    prototype["cad_model"] = model


def _preserve_prototype_manual_work(existing: Mapping[str, Any], prototype: MutableMapping[str, Any]) -> None:
    old_parts = {
        _text(item.get("id")): item
        for item in _list(existing.get("parts"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    old_by_component: dict[str, Mapping[str, Any]] = {}
    for item in _list(existing.get("parts")):
        if not isinstance(item, Mapping):
            continue
        for component_id in _list(item.get("source_component_ids")):
            if _text(component_id):
                old_by_component.setdefault(_text(component_id), item)
    manual_keys = (
        "manual_metadata", "userNotes", "custom_metadata", "positionLocked",
        "position_locked", "locked", "pinned", "ui", "manual_note",
        "user_overrides", "display_overrides",
    )
    for part in _list(prototype.get("parts")):
        if not isinstance(part, MutableMapping):
            continue
        old = old_parts.get(_text(part.get("id")))
        if old is None:
            for component_id in _list(part.get("source_component_ids")):
                old = old_by_component.get(_text(component_id))
                if old is not None:
                    break
        if old is None:
            continue
        # Keep user placement while accepting the newly derived dimensions and mass.
        if isinstance(old.get("transform"), Mapping):
            part["transform"] = deepcopy(old.get("transform"))
        for key in manual_keys:
            if key in old:
                part[key] = deepcopy(old.get(key))


def synchronize_prototype(existing: Mapping[str, Any] | None, architecture: Mapping[str, Any], patch: Mapping[str, Any], *, new_revision: int) -> Dict[str, Any]:
    """Preserve an existing AI-authored prototype and mark it stale.

    Physical geometry is no longer regenerated by a deterministic backend when
    the canonical architecture changes. The prior artifact remains available
    for inspection, but a new AI generation/patch request must author the next
    physical revision.
    """
    if not isinstance(existing, Mapping) or not _list(existing.get("parts")):
        return {
            "status": "not_generated",
            "artifact": None,
            "diagnostics": {
                "ai_regeneration_required": True,
                "backend_geometry_generation": False,
                "reason": "No prior Virtual Prototype exists for this architecture revision.",
            },
            "validation": {"valid": True, "errors": [], "warnings": [], "advisories": []},
            "cad_validation": {"valid": True, "errors": [], "warnings": [], "advisories": []},
            "changed_part_ids": [],
        }

    prototype = deepcopy(dict(existing))
    previous_revision = int(
        prototype.get("architecture_revision")
        or prototype.get("source_architecture_revision")
        or max(0, new_revision - 1)
    )
    prototype["stale_against_architecture_revision"] = new_revision
    prototype["ai_regeneration_required"] = True
    prototype["last_valid_architecture_revision"] = previous_revision
    prototype["architecture_revision"] = previous_revision
    prototype["stale_reason"] = "Canonical architecture changed; physical geometry must be regenerated or patched by the Virtual Prototype Agent."

    validation = {
        "valid": True,
        "status": "stale_validation_deferred",
        "errors": [],
        "warnings": [],
        "advisories": [{
            "code": "PROTOTYPE.STALE_REVALIDATION_DEFERRED",
            "message": "Physical validation is deferred until the AI Virtual Prototype Agent authors the next architecture-linked revision.",
        }],
        "counts": {"errors": 0, "warnings": 0, "advisories": 1},
    }
    cad_validation = validate_cad_model(prototype.get("cad_model"), prototype)
    return {
        "status": "stale_requires_ai_regeneration",
        "artifact": prototype,
        "diagnostics": {
            "ai_regeneration_required": True,
            "backend_geometry_generation": False,
            "source_architecture_revision": previous_revision,
            "target_architecture_revision": new_revision,
            "affected_component_ids": sorted(_operation_component_ids(patch)),
        },
        "validation": validation,
        "cad_validation": cad_validation,
        "changed_part_ids": [],
    }


def synchronize_all_artifacts(
    before_architecture: Mapping[str, Any],
    staged_architecture: MutableMapping[str, Any],
    patch: Mapping[str, Any],
    artifacts: Mapping[str, Any] | None,
    *,
    new_revision: int,
    impact_analysis: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    source = _dict(artifacts)
    affected_ids = _impact_artifact_ids(impact_analysis, patch)
    schematic = synchronize_schematic(_dict(source.get("schematic")) or None, staged_architecture, patch, new_revision=new_revision)
    prototype_source = _dict(source.get("virtual_prototype")) or _dict(before_architecture.get("virtual_prototype")) or None
    prototype = synchronize_prototype(prototype_source, staged_architecture, patch, new_revision=new_revision)
    software = synchronize_software(
        _dict(source.get("software_workspace")) or None,
        staged_architecture,
        patch,
        impact_analysis,
        new_revision=new_revision,
    )
    bundle = {
        "schematic": schematic,
        "virtual_prototype": prototype,
        "software_workspace": software,
        "revision": new_revision,
        "status": "propagation_pending",
    }
    if prototype.get("artifact") is not None:
        staged_architecture["virtual_prototype"] = deepcopy(prototype.get("artifact"))
    staged_architecture["virtual_prototype_diagnostics"] = deepcopy(prototype.get("diagnostics"))
    staged_architecture["virtual_prototype_validation"] = deepcopy(prototype.get("validation"))
    statuses = staged_architecture.setdefault("artifact_statuses", {})

    # Canonical projections are the only outputs guaranteed to advance with the
    # immutable system revision. Generated artifacts must prove their own outcome.
    for artifact in ("requirements", "system_map", "electrical_architecture"):
        statuses[artifact] = {
            "status": "current",
            "reason": f"Reprojected from canonical system revision {new_revision}.",
            "source_revision": new_revision,
            "synchronized_revision": new_revision,
            "updated_at": _now(),
        }

    deferred_artifacts = (
        ("bom", "bom", ()),
        ("test_plan", "test_plan", ("verification",)),
        ("build_plan", "build_plan", ("build_instructions",)),
        ("mechanical_specification", "virtual_prototype", ("cad", "physical_integration")),
        ("cost_estimate", "bom", ()),
    )
    for status_key, manifest_type, aliases in deferred_artifacts:
        canonical_id = _normalize_propagation_artifact(status_key)
        source_revision = _artifact_source_revision(before_architecture, manifest_type, *aliases)
        affected = canonical_id in affected_ids
        if not affected:
            record = {
                "status": "unaffected" if source_revision else "not_generated",
                "reason": (
                    f"Dependency analysis found no impact; the existing artifact remains generated from system revision {source_revision}."
                    if source_revision
                    else "This artifact is not present and is not required by the approved change."
                ),
                "source_revision": source_revision or None,
                "target_revision": new_revision,
                "updated_at": _now(),
            }
        else:
            if canonical_id == "bom":
                next_status = "substitution_required"
                reason = "The approved change alters component selection, ratings, quantity, or cost inputs. Regenerate the BOM from the new revision."
            elif canonical_id == "test_plan":
                next_status = "invalidated"
                reason = "Prior verification coverage no longer proves every changed requirement and must be regenerated or explicitly resolved."
            elif canonical_id == "build_plan":
                next_status = "blocked"
                reason = "Build instructions are blocked until their exact BOM, schematic, firmware, mechanical, and test-plan dependencies are resolved."
            elif status_key == "mechanical_specification":
                next_status = "requires_regeneration"
                reason = "The physical and mechanical artifact must be regenerated from the approved revision."
            else:
                next_status = "requires_regeneration"
                reason = "The derived estimate must be recalculated from the approved revision and its exact dependencies."
            record = {
                "status": next_status,
                "reason": reason,
                "source_revision": source_revision or None,
                "target_revision": new_revision,
                "updated_at": _now(),
            }
        statuses[status_key] = record
        for alias in aliases:
            statuses[alias] = deepcopy(record)

    schematic_status = _text(schematic.get("status"))
    schematic_source_revision = _artifact_source_revision(before_architecture, "schematic")
    if schematic_status == "synchronized":
        schematic_record = {
            "status": "current",
            "reason": f"A bounded, validated schematic patch produced an artifact for system revision {new_revision}.",
            "source_revision": new_revision,
            "synchronized_revision": new_revision,
            "target_revision": new_revision,
            "updated_at": _now(),
        }
    elif schematic_status == "unchanged_requires_acceptance":
        schematic_record = {
            "status": "unchanged_requires_acceptance",
            "reason": _text(schematic.get("reason")),
            "source_revision": schematic_source_revision or None,
            "target_revision": new_revision,
            "updated_at": _now(),
        }
    elif schematic_status == "requires_regeneration":
        schematic_record = {
            "status": "requires_regeneration",
            "reason": _text(schematic.get("reason")) or "Regenerate the schematic from the approved canonical revision.",
            "source_revision": schematic_source_revision or None,
            "target_revision": new_revision,
            "updated_at": _now(),
        }
    else:
        schematic_record = {
            "status": "not_generated",
            "reason": "Generate a schematic from the approved canonical revision.",
            "source_revision": None,
            "target_revision": new_revision,
            "updated_at": _now(),
        }
    statuses["schematic"] = schematic_record

    prototype_status = _text(prototype.get("status"))
    prototype_source_revision = _positive_int(_dict(prototype.get("diagnostics")).get("source_architecture_revision"))
    statuses["virtual_prototype"] = {
        "status": "requires_regeneration" if prototype_status == "stale_requires_ai_regeneration" else "not_generated",
        "reason": "Regenerate or patch the physical design with the AI Virtual Prototype Agent; no backend geometry is synthesized automatically.",
        "source_revision": prototype_source_revision or None,
        "target_revision": new_revision,
        "updated_at": _now(),
    }

    software_status = _text(software.get("status"))
    prior_firmware_revision = _artifact_source_revision(before_architecture, "firmware_workspace", "software_workspace", "firmware_configuration")
    if software_status == "synchronized":
        firmware_status_record = {
            "status": "current",
            "reason": f"Exact declared firmware bindings produced an updated artifact for system revision {new_revision}.",
            "source_revision": new_revision,
            "synchronized_revision": new_revision,
            "target_revision": new_revision,
            "updated_at": _now(),
        }
    elif software_status in {"unchanged_requires_acceptance", "unaffected_requires_acceptance"}:
        firmware_status_record = {
            "status": software_status,
            "reason": _text(software.get("reason")),
            "source_revision": prior_firmware_revision or None,
            "target_revision": new_revision,
            "updated_at": _now(),
        }
    else:
        firmware_status_record = {
            "status": "not_generated" if software_status.startswith("not_present") else "requires_regeneration",
            "reason": "Generate or regenerate firmware from the approved canonical revision.",
            "source_revision": prior_firmware_revision or None,
            "target_revision": new_revision,
            "updated_at": _now(),
        }
    statuses["firmware_configuration"] = firmware_status_record
    statuses["firmware_workspace"] = deepcopy(firmware_status_record)

    metric_statuses = _metric_statuses(staged_architecture, patch, impact_analysis)
    for metric_id, record in metric_statuses.items():
        statuses[metric_id] = {**deepcopy(record), "target_revision": new_revision, "updated_at": _now()}

    propagation_graph = build_change_propagation_graph(
        staged_architecture,
        patch,
        statuses,
        new_revision=new_revision,
        impact_analysis=impact_analysis,
    )
    graph_summary = _dict(propagation_graph.get("summary"))
    pending_artifacts = [
        _text(node.get("artifact_type"))
        for node in _list(propagation_graph.get("nodes"))
        if isinstance(node, Mapping) and node.get("node_type") == "artifact" and node.get("affected") and not node.get("terminal")
    ]
    compatibility_status = (
        "propagation_complete_with_unresolved"
        if graph_summary.get("state") == "resolved_with_unresolved"
        else "propagation_complete"
        if graph_summary.get("complete")
        else "propagation_pending"
    )
    staged_architecture["change_propagation_graph"] = deepcopy(propagation_graph)
    staged_architecture["synchronization_state"] = {
        "status": compatibility_status,
        "revision": new_revision,
        "complete": bool(graph_summary.get("complete")),
        "all_current": bool(graph_summary.get("all_current")),
        "pending_artifacts": pending_artifacts,
        "propagation_summary": deepcopy(graph_summary),
        "updated_at": _now(),
    }
    bundle["status"] = compatibility_status
    bundle["pending_artifacts"] = pending_artifacts
    bundle["artifact_statuses"] = deepcopy(statuses)
    bundle["change_propagation_graph"] = deepcopy(propagation_graph)
    bundle["propagation_summary"] = deepcopy(graph_summary)
    return bundle


def resolve_change_propagation(
    architecture: MutableMapping[str, Any],
    *,
    node_id: str,
    resolution: str,
    reason: str = "",
    actor: str = "human",
) -> Dict[str, Any]:
    """Record a post-commit human disposition without rewriting artifact lineage."""
    normalized_resolution = _text(resolution).lower()
    if normalized_resolution not in {"accepted_unchanged", "unresolved"}:
        raise ValueError("Resolution must be accepted_unchanged or unresolved")
    model = _dict(architecture.get("system_model"))
    graph = deepcopy(
        _dict(architecture.get("change_propagation_graph"))
        or _dict(model.get("change_propagation_graph"))
    )
    nodes = [deepcopy(dict(node)) for node in _list(graph.get("nodes")) if isinstance(node, Mapping)]
    target = next((node for node in nodes if _text(node.get("id")) == _text(node_id)), None)
    if target is None:
        raise ValueError(f"Propagation node {node_id} does not exist")
    if target.get("node_type") not in {"artifact", "metric"}:
        raise ValueError("Only artifact or metric propagation nodes can receive a disposition")
    allowed = {_text(value) for value in _list(target.get("allowed_resolutions"))}
    if allowed and normalized_resolution not in allowed:
        raise ValueError(f"Resolution {normalized_resolution} is not allowed for {node_id}")

    artifact_type = _text(target.get("artifact_type"))
    now = _now()
    target["status"] = normalized_resolution
    target["resolution"] = normalized_resolution
    target["terminal"] = True
    target["allowed_resolutions"] = []
    target["resolved_at"] = now
    target["resolved_by"] = _text(actor) or "human"
    target["reason"] = _text(reason) or (
        "A human reviewer accepted the existing artifact as unchanged for this system revision."
        if normalized_resolution == "accepted_unchanged"
        else "The impact was explicitly marked unresolved and remains visible in the revision record."
    )
    for index, node in enumerate(nodes):
        if _text(node.get("id")) == _text(node_id):
            nodes[index] = target
            break
    graph["nodes"] = nodes
    graph["summary"] = _propagation_summary(nodes)
    graph["updated_at"] = now

    disposition = {
        "disposition_id": f"{_text(graph.get('change_id'))}:{artifact_type}:{normalized_resolution}:{len(_list(model.get('artifact_dispositions'))) + 1}",
        "project_id": _text(model.get("project_id") or architecture.get("project_id")),
        "system_revision_id": _text(model.get("system_revision_id") or graph.get("system_revision_id")),
        "revision": int(model.get("revision") or graph.get("revision") or 1),
        "propagation_node_id": _text(node_id),
        "artifact_type": artifact_type,
        "artifact_revision_id": _text(target.get("artifact_revision_id")),
        "source_revision": target.get("source_revision"),
        "resolution": normalized_resolution,
        "reason": target["reason"],
        "actor": _text(actor) or "human",
        "created_at": now,
    }
    dispositions = [deepcopy(dict(item)) for item in _list(model.get("artifact_dispositions")) if isinstance(item, Mapping)]
    dispositions.append(disposition)

    statuses = architecture.setdefault("artifact_statuses", {})
    if artifact_type:
        prior = _dict(statuses.get(artifact_type))
        statuses[artifact_type] = {
            **prior,
            "status": normalized_resolution,
            "reason": target["reason"],
            "accepted_for_revision": int(model.get("revision") or graph.get("revision") or 1),
            "accepted_for_system_revision_id": _text(model.get("system_revision_id") or graph.get("system_revision_id")),
            "human_approval_status": "approved" if normalized_resolution == "accepted_unchanged" else "unresolved",
            "updated_at": now,
        }

    manifests = deepcopy(_dict(model.get("artifact_manifests")))
    if artifact_type and isinstance(manifests.get(artifact_type), Mapping):
        manifest = deepcopy(dict(manifests[artifact_type]))
        manifest["status"] = normalized_resolution
        manifest["reason"] = target["reason"]
        manifest["is_current"] = False
        manifest["is_valid_for_current_revision"] = normalized_resolution == "accepted_unchanged"
        manifest["accepted_for_system_revision_id"] = disposition["system_revision_id"]
        manifest["human_approval_status"] = "approved" if normalized_resolution == "accepted_unchanged" else "unresolved"
        manifests[artifact_type] = manifest

    dependency_graph = deepcopy(_dict(model.get("artifact_dependency_graph")))
    dependency_nodes = [deepcopy(dict(node)) for node in _list(dependency_graph.get("nodes")) if isinstance(node, Mapping)]
    for node in dependency_nodes:
        if _text(node.get("artifact_type")) == artifact_type:
            node["status"] = normalized_resolution
            node["resolution"] = normalized_resolution
    dependency_graph["nodes"] = dependency_nodes
    dependency_graph["jobs"] = [
        deepcopy(dict(job))
        for job in _list(dependency_graph.get("jobs"))
        if isinstance(job, Mapping) and _text(job.get("artifact_type")) != artifact_type
    ]

    graph_summary = _dict(graph.get("summary"))
    state = (
        "propagation_complete_with_unresolved"
        if graph_summary.get("state") == "resolved_with_unresolved"
        else "propagation_complete"
        if graph_summary.get("complete")
        else "propagation_pending"
    )
    sync_state = {
        **_dict(architecture.get("synchronization_state")),
        "status": state,
        "revision": int(model.get("revision") or graph.get("revision") or 1),
        "complete": bool(graph_summary.get("complete")),
        "all_current": bool(graph_summary.get("all_current")),
        "pending_artifacts": [
            _text(node.get("artifact_type"))
            for node in nodes
            if node.get("node_type") == "artifact" and node.get("affected") and not node.get("terminal")
        ],
        "propagation_summary": deepcopy(graph_summary),
        "updated_at": now,
    }

    next_model = {
        **model,
        "artifact_manifests": manifests,
        "artifact_dispositions": dispositions[-250:],
        "artifact_dependency_graph": dependency_graph,
        "artifact_jobs": deepcopy(_list(dependency_graph.get("jobs"))),
        "change_propagation_graph": deepcopy(graph),
        "updated_at": now,
    }
    architecture["system_model"] = next_model
    architecture["artifact_dispositions"] = dispositions[-250:]
    architecture["change_propagation_graph"] = deepcopy(graph)
    architecture["synchronization_state"] = sync_state
    return {
        "ok": True,
        "architecture": deepcopy(dict(architecture)),
        "change_propagation_graph": deepcopy(graph),
        "propagation_summary": deepcopy(graph_summary),
        "disposition": disposition,
        "synchronization_status": state,
    }


def synchronization_preview_summary(
    staged_architecture: Mapping[str, Any],
    patch: Mapping[str, Any],
    artifacts: Mapping[str, Any] | None,
    *,
    new_revision: int,
    impact_analysis: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Return the explicit cross-domain propagation plan for an approved change."""
    bundle = synchronize_all_artifacts(
        {},
        deepcopy(dict(staged_architecture)),
        patch,
        deepcopy(_dict(artifacts)),
        new_revision=new_revision,
        impact_analysis=impact_analysis,
    )
    profile = _payload_upgrade_profile(staged_architecture)
    graph = _dict(bundle.get("change_propagation_graph"))
    graph_nodes = [dict(node) for node in _list(graph.get("nodes")) if isinstance(node, Mapping)]
    return {
        "revision": new_revision,
        "status": "ready_for_explicit_propagation",
        "revision_label": f"Revision {new_revision} — proposed canonical revision with explicit change propagation",
        "proposed_values": deepcopy(profile),
        "canonical_commit": {
            "artifact": "system_model",
            "status": "will_update",
            "summary": "Requirements, decisions, components, interfaces, and verification commit first as one immutable system revision.",
        },
        "propagation_graph": deepcopy(graph),
        "artifacts": [
            {
                "artifact": _text(node.get("artifact_type")),
                "status": _text(node.get("status")),
                "resolution": _text(node.get("resolution")),
                "summary": _text(node.get("reason")),
            }
            for node in graph_nodes
            if node.get("node_type") in {"artifact", "metric"}
        ],
        "artifact_preview": bundle,
    }
