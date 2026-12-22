"""Authoritative transactional patch executor for Maverick schematics.

The Schematic Agent and Schematic Auditor share this module.  The model may
propose a versioned patch program, but only this deterministic executor may
mutate a schematic.  It protects revisions, stable IDs, unrelated manual
routes, evidence, and architecture synchronization state.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple

from schematic_validation import validate_schematic_state
from electrical_design.terminal_cache import NormalizedPhysicalTerminalCache

PATCH_SCHEMA_VERSION = "1.0"
PATCH_COMMAND_TYPES = {
    "patch",
    "undo_last_change",
    "explain_last_change",
    "clarification_required",
    "no_change_required",
}
PATCH_OPERATION_TYPES = {
    "add_part",
    "replace_part",
    "remove_part",
    "move_part",
    "update_part_property",
    "connect_net",
    "disconnect_net",
    "add_support_network",
    "update_net_property",
    "set_render_policy",
    "reroute_net",
    "attach_evidence",
    "mark_requires_build_test",
}
_INTERNAL_OPERATION_TYPES = {"_restore_fragment"}
_TOPOLOGY_OPERATIONS = {
    "add_part",
    "replace_part",
    "remove_part",
    "connect_net",
    "disconnect_net",
    "add_support_network",
}

# Retained only as a compatibility symbol for legacy imports. The patch
# executor must not carry its own physical-pin catalog: exact terminals are
# supplied by Electrical Realization, a user-verified component library, or
# the normalized provider-backed terminal cache.
COMPONENT_LIBRARY: Dict[str, Dict[str, Any]] = {}

_VERIFIED_TERMINAL_STATES = {
    "document_supported",
    "deterministically_verified",
    "user_verified",
}
_TRUSTED_TERMINAL_SOURCES = {
    "manufacturer",
    "manufacturer_datasheet",
    "normalized_datasheet_evidence",
    "part_evidence_cache",
    "connector_specification",
    "user_verified",
}



def _utc_now() -> str:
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


def stable_hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _safe_id(value: Any) -> str:
    return re.sub(r"[^a-zA-Z0-9_.:-]+", "_", _text(value)).strip("_")


def _operation_name(operation: Mapping[str, Any]) -> str:
    return _text(operation.get("op") or operation.get("operation"))


def _trace_points(trace: Mapping[str, Any]) -> List[Dict[str, Any]]:
    raw = trace.get("points")
    if not isinstance(raw, list) and isinstance(trace, list):
        raw = trace
    return [dict(point) for point in _list(raw) if isinstance(point, Mapping)]


def _trace_id(trace: Mapping[str, Any], index: int = 0) -> str:
    return _text(trace.get("id") or trace.get("routeId")) or f"trace_{stable_hash(trace)[:12]}_{index}"


def _part_index(state: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {
        _text(part.get("id")): dict(part)
        for part in _list(state.get("schematicParts"))
        if isinstance(part, Mapping) and _text(part.get("id"))
    }


def _pin_id(part_id: str, pin: Mapping[str, Any], index: int) -> str:
    number = _text(pin.get("number")) or str(index + 1)
    return f"{part_id}-pin-{number}"


def _pin_index(state: Mapping[str, Any]) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    result: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for part in _list(state.get("schematicParts")):
        if not isinstance(part, Mapping):
            continue
        part_id = _text(part.get("id"))
        for index, raw_pin in enumerate(_list(part.get("pins"))):
            pin = dict(raw_pin) if isinstance(raw_pin, Mapping) else {"number": index + 1, "label": raw_pin}
            result[_pin_id(part_id, pin, index)] = (part_id, pin)
    return result


def _pin_aliases(pin: Mapping[str, Any]) -> set[str]:
    values = [_text(pin.get("label")), _text(pin.get("name")), _text(pin.get("number"))]
    values.extend(_text(value) for value in _list(pin.get("aliases")))
    aliases = set()
    for value in values:
        normalized = re.sub(r"[^A-Z0-9+_-]+", "", value.upper())
        if normalized:
            aliases.add(normalized)
    return aliases


def resolve_pin_id(state: Mapping[str, Any], endpoint: Mapping[str, Any]) -> str:
    explicit = _text(endpoint.get("pin_id") or endpoint.get("pinId"))
    pins = _pin_index(state)
    if explicit:
        if explicit not in pins:
            raise ValueError(f"Pin {explicit} does not exist")
        return explicit
    part_id = _text(endpoint.get("part_id") or endpoint.get("partId"))
    if not part_id or part_id not in _part_index(state):
        raise ValueError(f"Part {part_id or '(missing)'} does not exist")
    requested = _text(endpoint.get("pin_name") or endpoint.get("pinName") or endpoint.get("label"))
    normalized = re.sub(r"[^A-Z0-9+_-]+", "", requested.upper())
    matches = [pin_id for pin_id, (owner, pin) in pins.items() if owner == part_id and normalized in _pin_aliases(pin)]
    if len(matches) != 1:
        raise ValueError(
            f"Pin {requested or '(missing)'} on {part_id} could not be resolved uniquely"
        )
    return matches[0]


def _voltage_domains_compatible(left: str, right: str) -> bool:
    if not left or not right or left == right:
        return True
    flexible = {"ANY", "VARIABLE", "SENSE_HIGH", "RAW", "POWER"}
    if left in flexible or right in flexible:
        return True
    accepted = {
        "3V3_5V": {"3V3", "5V", "3.3V", "5.0V"},
        "3V3_OR_5V": {"3V3", "5V", "3.3V", "5.0V"},
    }
    if right in accepted.get(left, set()) or left in accepted.get(right, set()):
        return True
    return False


def _pin_compatible(left: Mapping[str, Any], right: Mapping[str, Any], net_class: str = "") -> bool:
    left_type = _text(left.get("electricalType") or left.get("electrical_type")).lower()
    right_type = _text(right.get("electricalType") or right.get("electrical_type")).lower()
    left_protocol = _text(left.get("protocol")).upper()
    right_protocol = _text(right.get("protocol")).upper()
    requested_class = _text(net_class).upper()
    if left_protocol and right_protocol and left_protocol != right_protocol:
        return False
    if requested_class in {"I2C", "SPI", "UART"}:
        protocols = {value for value in (left_protocol, right_protocol) if value}
        if protocols and requested_class not in protocols:
            return False
    if left_type in {"output", "power_output", "source"} and right_type in {"output", "power_output", "source"}:
        return False
    if left_type == "ground" or right_type == "ground":
        return left_type == right_type or requested_class == "GND"
    left_voltage = _text(left.get("voltageDomain") or left.get("voltage_domain")).upper()
    right_voltage = _text(right.get("voltageDomain") or right.get("voltage_domain")).upper()
    if not _voltage_domains_compatible(left_voltage, right_voltage):
        return False
    return True


def _validation_counts(validation: Mapping[str, Any]) -> Dict[str, int]:
    counts = _dict(validation.get("counts"))
    return {
        "structural_blockers": int(counts.get("structural_blockers") or 0),
        "verification_items": int(counts.get("verification") or counts.get("verification_items") or 0),
        "advisories": int(counts.get("advisory") or counts.get("advisories") or 0),
    }


def _issue_keys(validation: Mapping[str, Any]) -> set[str]:
    result = set()
    for issue in _list(validation.get("issues")):
        if not isinstance(issue, Mapping):
            continue
        result.add(
            _text(issue.get("issue_id") or issue.get("id"))
            or ":".join((_text(issue.get("code")), _text(issue.get("subjectId") or issue.get("subject_id")), _text(issue.get("message"))))
        )
    return result


def _part_fingerprint(part: Mapping[str, Any]) -> str:
    ignored = {"selected", "highlighted", "hovered"}
    return stable_hash({key: value for key, value in part.items() if key not in ignored})


def _trace_fingerprint(trace: Mapping[str, Any]) -> str:
    ignored = {"selected", "highlighted", "cachedRoute", "renderedPoints"}
    return stable_hash({key: value for key, value in trace.items() if key not in ignored})



def _pin_source_kind(pin: Mapping[str, Any]) -> str:
    source = pin.get("source")
    if isinstance(source, Mapping):
        return _text(source.get("kind") or source.get("source_kind")).lower()
    return _text(source).lower()


def _authoritative_library_pin(pin: Mapping[str, Any]) -> bool:
    """Return True only for a server/user/provider-backed physical terminal."""
    terminal_id = _text(pin.get("physical_terminal_id") or pin.get("terminal_id") or pin.get("id"))
    status = _text(pin.get("physical_terminal_status") or pin.get("verification_status") or pin.get("status")).lower()
    source_kind = _pin_source_kind(pin)
    explicit_authority = pin.get("physical_terminal_authority") is True
    return bool(
        terminal_id
        and status in _VERIFIED_TERMINAL_STATES
        and (explicit_authority or source_kind in _TRUSTED_TERMINAL_SOURCES)
    )


def _authoritative_library_definition(definition: Mapping[str, Any]) -> bool:
    pins = _list(definition.get("pins"))
    return bool(pins) and all(isinstance(pin, Mapping) and _authoritative_library_pin(pin) for pin in pins)


def _verified_component_library(state: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Expose only already-normalized authoritative definitions to the agent."""
    output: Dict[str, Dict[str, Any]] = {}
    for key, raw in _dict(state.get("componentLibrary")).items():
        if isinstance(raw, Mapping) and _authoritative_library_definition(raw):
            output[_text(key)] = deepcopy(dict(raw))
    return output


def _selected_parts_from_state(state: Mapping[str, Any]) -> List[Dict[str, Any]]:
    electrical = _dict(state.get("electricalDesign") or state.get("electrical_design") or state.get("electricalRealization"))
    raw_parts = electrical.get("selected_parts") if electrical else state.get("selectedParts")
    return [dict(item) for item in _list(raw_parts) if isinstance(item, Mapping)]


def _selected_part_for_operation(state: Mapping[str, Any], raw: Mapping[str, Any]) -> Dict[str, Any]:
    requested_id = _text(raw.get("selected_part_id") or raw.get("selectedPartId"))
    component_id = _text(raw.get("component_id") or raw.get("componentId") or raw.get("architecture_component_id"))
    manufacturer = _text(raw.get("manufacturer"))
    mpn = _text(raw.get("mpn") or raw.get("partNumber") or raw.get("part_number"))
    matches: List[Dict[str, Any]] = []
    for item in _selected_parts_from_state(state):
        if requested_id and _text(item.get("id")) != requested_id:
            continue
        if component_id and _text(item.get("component_id")) != component_id:
            continue
        if manufacturer and _text(item.get("manufacturer")).casefold() != manufacturer.casefold():
            continue
        if mpn and _text(item.get("mpn")).casefold() != mpn.casefold():
            continue
        selection_status = _text(item.get("selection_status") or item.get("physical_terminal_status") or item.get("status")).lower()
        if selection_status not in _VERIFIED_TERMINAL_STATES:
            continue
        if item.get("hard_constraint_pass") is False:
            continue
        if not (_text(item.get("manufacturer")) and _text(item.get("mpn"))):
            continue
        if not (_list(item.get("evidence_ids")) or _text(item.get("datasheet_url") or item.get("datasheet_source") or item.get("evidence_revision"))):
            continue
        matches.append(item)
    return matches[0] if len(matches) == 1 else {}


def _definition_from_selected_part_cache(state: Mapping[str, Any], raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Materialize an already-selected exact part from the normalized pin cache."""
    selected = _selected_part_for_operation(state, raw)
    if not selected:
        return {}
    manufacturer = _text(selected.get("manufacturer"))
    mpn = _text(selected.get("mpn"))
    revision = _text(selected.get("evidence_revision") or selected.get("datasheet_revision"))
    cache = NormalizedPhysicalTerminalCache()
    catalog = cache.get_catalog(manufacturer, mpn, revision) if revision else cache.get_latest_catalog(manufacturer, mpn)
    if not isinstance(catalog, Mapping):
        return {}
    pins: List[Dict[str, Any]] = []
    for terminal in _list(catalog.get("terminals")):
        if not isinstance(terminal, Mapping) or terminal.get("exposed") is False:
            continue
        status = _text(terminal.get("status")).lower()
        if status not in _VERIFIED_TERMINAL_STATES:
            continue
        terminal_id = _text(terminal.get("id"))
        if not terminal_id:
            continue
        pins.append({
            "number": _text(terminal.get("physical_pin_number") or terminal.get("pad_number") or terminal.get("terminal")),
            "label": _text(terminal.get("pin_name") or terminal.get("terminal")),
            "aliases": list(dict.fromkeys(
                [_text(value) for value in [terminal.get("pin_name"), terminal.get("terminal"), *_list(terminal.get("alternate_functions"))] if _text(value)]
            )),
            "electricalType": _text(terminal.get("electrical_type")),
            "voltageDomain": _text(terminal.get("logic_domain") or terminal.get("power_domain")),
            "physical_terminal_id": terminal_id,
            "physical_terminal_status": status,
            "physical_terminal_authority": True,
            "source": deepcopy(terminal.get("source") or {}),
            "evidence_ids": deepcopy(_list(terminal.get("evidence_ids"))),
            "nc": bool(terminal.get("nc")),
            "required": bool(terminal.get("required")),
        })
    if not pins:
        return {}
    return {
        "library_key": _text(raw.get("library_key") or raw.get("libraryKey") or selected.get("id")),
        "type": _text(raw.get("type") or selected.get("implementation_level") or selected.get("part_type")),
        "name": _text(raw.get("name") or selected.get("mpn")),
        "label": _text(raw.get("label") or selected.get("mpn")),
        "manufacturer": manufacturer,
        "partNumber": mpn,
        "selected_part_id": _text(selected.get("id")),
        "pins": pins,
    }


def _part_definition_from_operation(state: Mapping[str, Any], raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Resolve a patch part only from existing physical-terminal authority.

    Inline model-authored ``definition`` / ``pins`` payloads are deliberately
    ignored: the planner is not a datasheet authority.  A part must already be
    present in the server/user verified component library or be an exact
    SelectedPart whose provider-backed terminal catalog is cached.
    """
    library_key = _text(raw.get("library_key") or raw.get("libraryKey") or raw.get("replacement_library_key"))
    verified_library = _verified_component_library(state)
    if library_key and library_key in verified_library:
        definition = deepcopy(verified_library[library_key])
    else:
        definition = _definition_from_selected_part_cache(state, raw)
    if not definition:
        raise ValueError(
            f"Part library entry {library_key or '(missing)'} has no verified physical-terminal authority; "
            "resolve an exact SelectedPart and its provider/user/connector-backed terminal catalog first"
        )
    if not _authoritative_library_definition(definition):
        raise ValueError("A part definition must contain only verified physical terminals")
    definition["library_key"] = library_key or _text(definition.get("library_key"))
    return definition


def _semantic_placement(state: Mapping[str, Any], operation: Mapping[str, Any], definition: Mapping[str, Any]) -> Tuple[float, float]:
    hint = _dict(operation.get("placement_hint"))
    near_id = _text(hint.get("near_part_id"))
    near = _part_index(state).get(near_id)
    if near:
        relationship = _text(hint.get("relationship")).lower()
        offsets = {
            "upstream": (-176, 0),
            "downstream": (176, 0),
            "left": (-144, 0),
            "right": (144, 0),
            "above": (0, -160),
            "below": (0, 160),
            "adjacent": (-144, 64),
        }
        dx, dy = offsets.get(relationship, (176, 80))
        return float(near.get("x") or 0) + dx, float(near.get("y") or 0) + dy
    parts = [part for part in _list(state.get("schematicParts")) if isinstance(part, Mapping) and not part.get("visualOnly")]
    if not parts:
        return 0.0, 0.0
    max_x = max(float(part.get("x") or 0) for part in parts)
    avg_y = sum(float(part.get("y") or 0) for part in parts) / max(len(parts), 1)
    return max_x + 192, avg_y


def _normalize_operation(operation: Mapping[str, Any], revision: int, architecture_revision: int) -> Dict[str, Any]:
    normalized = deepcopy(dict(operation))
    name = _operation_name(normalized)
    normalized["op"] = name
    normalized.setdefault("operation_id", f"op_{stable_hash(normalized)[:12]}")
    normalized.setdefault("atomic_group_id", normalized["operation_id"])
    normalized.setdefault("reason", "Apply the requested schematic change.")
    normalized.setdefault("expected_schematic_revision", revision)
    normalized.setdefault("architecture_source_revision", architecture_revision)
    normalized.setdefault("evidence_ids", [])
    normalized.setdefault("approval_required", True)
    normalized.setdefault("preconditions", [])
    normalized.setdefault("expected_result", {})
    return normalized


def validate_patch_program(
    program: Mapping[str, Any],
    state: Mapping[str, Any],
    revision: int,
    architecture_revision: int,
    *,
    allow_internal: bool = False,
) -> List[str]:
    errors: List[str] = []
    if not isinstance(program, Mapping):
        return ["Patch program must be an object"]
    forbidden = {"schematic_state", "schematicParts", "traces", "architecture"}
    if any(key in program for key in forbidden):
        errors.append("A patch program cannot contain a replacement schematic or architecture payload")
    if _text(program.get("schema_version")) != PATCH_SCHEMA_VERSION:
        errors.append(f"schema_version must be {PATCH_SCHEMA_VERSION}")
    command = _text(program.get("command_type"))
    if command not in PATCH_COMMAND_TYPES:
        errors.append("Unsupported patch command type")
    if command != "patch":
        return errors
    if _revision(program.get("base_schematic_revision"), -1) != revision:
        errors.append("Stale schematic revision")
    if _revision(program.get("base_architecture_revision"), -1) != architecture_revision:
        errors.append("Architecture source revision mismatch")
    operations = _list(program.get("operations"))
    if not operations:
        errors.append("Patch command requires at least one operation")
    seen = set()
    supported = PATCH_OPERATION_TYPES | (_INTERNAL_OPERATION_TYPES if allow_internal else set())
    for index, raw in enumerate(operations):
        if not isinstance(raw, Mapping):
            errors.append(f"Operation {index + 1} must be an object")
            continue
        operation = _normalize_operation(raw, revision, architecture_revision)
        name = _operation_name(operation)
        if name not in supported:
            errors.append(f"Unsupported patch operation: {name or '(missing)'}")
        operation_id = _text(operation.get("operation_id"))
        if not operation_id or operation_id in seen:
            errors.append(f"Operation {index + 1} has a missing or duplicate operation_id")
        seen.add(operation_id)
        if _revision(operation.get("expected_schematic_revision"), -1) != revision:
            errors.append(f"Operation {operation_id} targets a stale schematic revision")
        if _revision(operation.get("architecture_source_revision"), -1) != architecture_revision:
            errors.append(f"Operation {operation_id} targets a different architecture revision")
        if not _text(operation.get("reason")):
            errors.append(f"Operation {operation_id} requires a reason")
        if not isinstance(operation.get("evidence_ids"), list):
            errors.append(f"Operation {operation_id} evidence_ids must be a list")
        if not isinstance(operation.get("preconditions"), list):
            errors.append(f"Operation {operation_id} preconditions must be a list")
        if not isinstance(operation.get("expected_result"), Mapping):
            errors.append(f"Operation {operation_id} expected_result must be an object")
        if name == "add_support_network":
            support_type = _text(operation.get("support_type")).lower()
            if support_type not in {"deterministic_rule", "user_selected"} and not _list(operation.get("evidence_ids")):
                errors.append(f"Operation {operation_id} requires evidence_ids for evidence-dependent support circuitry")
    return errors


def _check_preconditions(state: Mapping[str, Any], operation: Mapping[str, Any]) -> None:
    parts = _part_index(state)
    pins = _pin_index(state)
    for precondition in _list(operation.get("preconditions")):
        if not isinstance(precondition, Mapping):
            continue
        kind = _text(precondition.get("type"))
        if kind == "part_exists":
            part_id = _text(precondition.get("part_id"))
            if part_id not in parts:
                raise ValueError(f"Precondition failed: part {part_id} does not exist")
        elif kind == "part_fingerprint_matches":
            part_id = _text(precondition.get("part_id"))
            expected = _text(precondition.get("fingerprint"))
            if part_id not in parts or (expected and _part_fingerprint(parts[part_id]) != expected):
                raise ValueError(f"Precondition failed: part {part_id} changed")
        elif kind == "pin_exists":
            pin_id = _text(precondition.get("pin_id"))
            if pin_id not in pins:
                raise ValueError(f"Precondition failed: pin {pin_id} does not exist")
        elif kind == "net_exists":
            net_id = _text(precondition.get("net_id"))
            if not any(isinstance(trace, Mapping) and _text(trace.get("netId")) == net_id for trace in _list(state.get("traces"))):
                raise ValueError(f"Precondition failed: net {net_id} does not exist")


def _append_review_issue(state: MutableMapping[str, Any], code: str, message: str, subject_id: str) -> None:
    issues = [dict(item) for item in _list(state.get("conversionIssues")) if isinstance(item, Mapping)]
    issues.append({
        "code": code,
        "severity": "verification",
        "message": message,
        "subjectId": subject_id,
        "subjectType": "component",
        "focus": {"kind": "component", "partId": subject_id},
    })
    state["conversionIssues"] = issues


def _trace_endpoint_ids(trace: Mapping[str, Any]) -> List[str]:
    return [_text(point.get("pinId")) for point in _trace_points(trace) if _text(point.get("pinId"))]


def _new_trace(operation: Mapping[str, Any], pin_ids: Sequence[str], net: Mapping[str, Any]) -> Dict[str, Any]:
    net_id = _text(net.get("id") or net.get("net_id"))
    trace_id = _safe_id(_text(operation.get("trace_id"))) or f"trace_{stable_hash([operation.get('operation_id'), pin_ids, net_id])[:14]}"
    return {
        "id": trace_id,
        "routeId": f"route_{trace_id}",
        "points": [{"pinId": pin_ids[0]}, {"pinId": pin_ids[-1]}],
        "endpointAnchorIds": [pin_ids[0], pin_ids[-1]],
        "netId": net_id or f"net_{stable_hash(pin_ids)[:12]}",
        "netClass": _text(net.get("net_class") or net.get("netClass")) or "SIGNAL",
        "label": _text(net.get("label")) or net_id or "Connection",
        "autoGenerated": True,
        "schematicAgentOperationId": _text(operation.get("operation_id")),
        "sourceArchitectureEdgeId": _text(operation.get("source_architecture_edge_id")),
        "sourceConductorIndex": int(operation.get("source_conductor_index") or 0),
        "fromArchitectureNodeId": _text(operation.get("from_architecture_node_id")),
        "toArchitectureNodeId": _text(operation.get("to_architecture_node_id")),
        "routeRevision": 1,
    }


def _apply_operation(state: MutableMapping[str, Any], operation: Mapping[str, Any], affected: MutableMapping[str, set[str]]) -> None:
    name = _operation_name(operation)
    _check_preconditions(state, operation)
    parts = [deepcopy(dict(part)) for part in _list(state.get("schematicParts")) if isinstance(part, Mapping)]
    traces = [deepcopy(dict(trace)) for trace in _list(state.get("traces")) if isinstance(trace, Mapping)]
    part_map = {_text(part.get("id")): part for part in parts if _text(part.get("id"))}

    if name == "add_part":
        raw_part = _dict(operation.get("part"))
        part_id = _text(raw_part.get("id"))
        if not part_id:
            raise ValueError("add_part requires part.id")
        if part_id in part_map:
            raise ValueError(f"Part ID {part_id} already exists")
        definition = _part_definition_from_operation(state, raw_part)
        x, y = _semantic_placement(state, operation, definition)
        part = {
            **definition,
            **{key: value for key, value in raw_part.items() if key not in {"definition", "pins"}},
            "id": part_id,
            "reference": _text(raw_part.get("reference")) or _text(definition.get("reference")),
            "x": x,
            "y": y,
            "rotation": 0,
            "pins": deepcopy(_list(definition.get("pins"))),
            "schematicAgentAdded": True,
        }
        parts.append(part)
        affected["parts"].add(part_id)

    elif name == "replace_part":
        part_id = _text(operation.get("part_id"))
        current = part_map.get(part_id)
        if current is None:
            raise ValueError(f"Part {part_id} does not exist")
        replacement_raw = _dict(operation.get("replacement"))
        definition = _part_definition_from_operation(state, replacement_raw)
        preserve = {"instance_id": True, "position": True, "rotation": True, "reference": True, "user_label": True, "unrelated_metadata": True}
        preserve.update(_dict(operation.get("preserve")))
        old_pins = {pin_id: pin for pin_id, (owner, pin) in _pin_index(state).items() if owner == part_id}
        new_part = deepcopy(current) if preserve.get("unrelated_metadata") else {}
        new_part.update(definition)
        new_part["id"] = part_id
        new_part["pins"] = deepcopy(_list(definition.get("pins")))
        if preserve.get("position"):
            new_part["x"], new_part["y"] = current.get("x"), current.get("y")
        if preserve.get("rotation"):
            new_part["rotation"] = current.get("rotation", 0)
        if preserve.get("reference"):
            new_part["reference"] = current.get("reference")
        if preserve.get("user_label") and current.get("userLabel"):
            new_part["userLabel"] = current.get("userLabel")
        new_part["schematicAgentReplacementId"] = _text(operation.get("operation_id")) or "replacement"
        parts = [new_part if _text(part.get("id")) == part_id else part for part in parts]
        # Resolve explicit old-pin to new-pin mappings before touching traces.
        temporary = {**dict(state), "schematicParts": parts}
        new_pins = _pin_index(temporary)
        mapping: Dict[str, str] = {}
        for item in _list(operation.get("pin_map")):
            if not isinstance(item, Mapping):
                continue
            old_pin_id = _text(item.get("old_pin_id"))
            if old_pin_id not in old_pins:
                raise ValueError(f"Replacement mapping references nonexistent old pin {old_pin_id}")
            new_pin_id = resolve_pin_id(temporary, {"part_id": part_id, "pin_name": item.get("new_pin_name"), "pin_id": item.get("new_pin_id")})
            mapping[old_pin_id] = new_pin_id
        retained_traces: List[Dict[str, Any]] = []
        for trace in traces:
            endpoint_ids = _trace_endpoint_ids(trace)
            if not any(pin_id in old_pins for pin_id in endpoint_ids):
                retained_traces.append(trace)
                continue
            next_points = []
            unresolved = False
            for point in _trace_points(trace):
                pin_id = _text(point.get("pinId"))
                if pin_id in old_pins:
                    replacement_pin = mapping.get(pin_id)
                    if not replacement_pin:
                        unresolved = True
                        break
                    point = {**point, "pinId": replacement_pin}
                next_points.append(point)
            if unresolved:
                _append_review_issue(
                    state,
                    "SCHEMATIC.AGENT_REPLACEMENT_PIN_UNMAPPED",
                    f"A connection on {part_id} was left open because its old pin could not be mapped safely.",
                    part_id,
                )
                continue
            trace["points"] = next_points
            trace["endpointAnchorIds"] = _trace_endpoint_ids(trace)
            trace["routeRevision"] = int(trace.get("routeRevision") or 0) + 1
            trace.pop("cachedRoute", None)
            trace.pop("renderedPoints", None)
            retained_traces.append(trace)
            affected["nets"].add(_text(trace.get("netId")))
        traces = retained_traces
        evidence = [deepcopy(dict(item)) for item in _list(state.get("schematicEvidenceRecords")) if isinstance(item, Mapping)]
        for record in evidence:
            if _text(record.get("part_id") or record.get("owner_id")) == part_id:
                record["historical"] = True
                record["superseded_by_replacement"] = True
        state["schematicEvidenceRecords"] = evidence
        affected["parts"].add(part_id)

    elif name == "remove_part":
        part_id = _text(operation.get("part_id"))
        if part_id not in part_map:
            raise ValueError(f"Part {part_id} does not exist")
        dependent = [trace for trace in traces if any(pin_id.startswith(f"{part_id}-pin-") for pin_id in _trace_endpoint_ids(trace))]
        if dependent and not operation.get("remove_dependent_traces", True):
            raise ValueError("The part has dependent traces and remove_dependent_traces is false")
        parts = [part for part in parts if _text(part.get("id")) != part_id]
        traces = [trace for trace in traces if trace not in dependent]
        for trace in dependent:
            affected["nets"].add(_text(trace.get("netId")))
        affected["parts"].add(part_id)

    elif name == "move_part":
        part_id = _text(operation.get("part_id"))
        part = part_map.get(part_id)
        if part is None:
            raise ValueError(f"Part {part_id} does not exist")
        x, y = _semantic_placement(
            {**dict(state), "schematicParts": parts, "traces": traces},
            operation,
            part,
        )
        part["x"], part["y"] = x, y
        part["manualPlacement"] = bool(operation.get("manual_placement", False))
        part["placementReason"] = _text(operation.get("reason"))
        for trace in traces:
            if any(pin_id.startswith(f"{part_id}-pin-") for pin_id in _trace_endpoint_ids(trace)):
                trace["routeRevision"] = int(trace.get("routeRevision") or 0) + 1
                trace.pop("cachedRoute", None)
                trace.pop("renderedPoints", None)
                affected["nets"].add(_text(trace.get("netId")))
        affected["parts"].add(part_id)

    elif name == "update_part_property":
        part_id = _text(operation.get("part_id"))
        part = part_map.get(part_id)
        if part is None:
            raise ValueError(f"Part {part_id} does not exist")
        property_name = _text(operation.get("property"))
        if property_name in {"id", "pins", "x", "y"}:
            raise ValueError(f"Property {property_name} cannot be changed through update_part_property")
        if not property_name:
            raise ValueError("update_part_property requires property")
        part[property_name] = deepcopy(operation.get("value"))
        affected["parts"].add(part_id)

    elif name == "connect_net":
        endpoints = [item for item in _list(operation.get("endpoints")) if isinstance(item, Mapping)]
        if len(endpoints) < 2:
            raise ValueError("connect_net requires at least two exact endpoints")
        current_state = {**dict(state), "schematicParts": parts, "traces": traces}
        pin_ids = [resolve_pin_id(current_state, endpoint) for endpoint in endpoints]
        if len(set(pin_ids)) != len(pin_ids):
            raise ValueError("connect_net endpoints must be distinct")
        pins = _pin_index(current_state)
        net = _dict(operation.get("net"))
        for left, right in zip(pin_ids, pin_ids[1:]):
            if not _pin_compatible(pins[left][1], pins[right][1], _text(net.get("net_class") or net.get("netClass"))):
                raise ValueError(f"Pins {left} and {right} are electrically or protocol incompatible")
        net_id = _text(net.get("id") or net.get("net_id"))
        existing_net_ids = {_text(trace.get("netId")) for trace in traces}
        if not net_id:
            net_id = f"net_{stable_hash(pin_ids)[:12]}"
            net["id"] = net_id
        if net_id in existing_net_ids:
            existing_pins = {
                pin_id
                for trace in traces
                if _text(trace.get("netId")) == net_id
                for pin_id in _trace_endpoint_ids(trace)
            }
            if existing_pins and operation.get("allow_net_merge") is not True:
                foreign = set(pin_ids) - existing_pins
                if foreign and not operation.get("extend_existing_net", True):
                    raise ValueError("The requested connection would merge into an existing net without explicit approval")
        # A multi-endpoint net is represented as deterministic branches from the first endpoint.
        for target in pin_ids[1:]:
            if any(set((pin_ids[0], target)).issubset(set(_trace_endpoint_ids(trace))) for trace in traces):
                continue
            trace = _new_trace(operation, [pin_ids[0], target], net)
            # Ensure branch trace IDs remain unique.
            trace["id"] = f"{trace['id']}_{len(traces)}"
            trace["routeId"] = f"route_{trace['id']}"
            traces.append(trace)
        affected["nets"].add(net_id)
        affected["parts"].update(pins[pin_id][0] for pin_id in pin_ids)

    elif name == "disconnect_net":
        net_id = _text(operation.get("net_id") or _dict(operation.get("net")).get("id"))
        endpoint_specs = [item for item in _list(operation.get("endpoints")) if isinstance(item, Mapping)]
        current_state = {**dict(state), "schematicParts": parts, "traces": traces}
        endpoint_ids = {resolve_pin_id(current_state, item) for item in endpoint_specs} if endpoint_specs else set()
        kept = []
        removed = []
        for trace in traces:
            matches_net = not net_id or _text(trace.get("netId")) == net_id
            trace_pins = set(_trace_endpoint_ids(trace))
            matches_endpoints = (
                not endpoint_ids
                or (endpoint_ids.issubset(trace_pins) if len(endpoint_ids) >= 2 else bool(endpoint_ids & trace_pins))
            )
            if matches_net and matches_endpoints:
                removed.append(trace)
            else:
                kept.append(trace)
        if not removed:
            raise ValueError("No matching net connection exists")
        traces = kept
        affected["nets"].update(_text(trace.get("netId")) for trace in removed)
        affected["parts"].update(
            pin_id.split("-pin-")[0] for trace in removed for pin_id in _trace_endpoint_ids(trace)
        )

    elif name == "add_support_network":
        for raw_part in _list(operation.get("parts")):
            if not isinstance(raw_part, Mapping):
                continue
            nested = {
                **operation,
                "op": "add_part",
                "operation_id": f"{_text(operation.get('operation_id'))}_{_text(raw_part.get('id'))}",
                "part": dict(raw_part),
                "placement_hint": raw_part.get("placement_hint") or operation.get("placement_hint") or {"near_part_id": operation.get("for_part_id"), "relationship": "below"},
            }
            state["schematicParts"], state["traces"] = parts, traces
            _apply_operation(state, nested, affected)
            parts = [deepcopy(dict(part)) for part in _list(state.get("schematicParts")) if isinstance(part, Mapping)]
            traces = [deepcopy(dict(trace)) for trace in _list(state.get("traces")) if isinstance(trace, Mapping)]
        for index, connection in enumerate(_list(operation.get("connections"))):
            if not isinstance(connection, Mapping):
                continue
            nested = {
                **operation,
                "op": "connect_net",
                "operation_id": f"{_text(operation.get('operation_id'))}_connection_{index}",
                **dict(connection),
            }
            state["schematicParts"], state["traces"] = parts, traces
            _apply_operation(state, nested, affected)
            parts = [deepcopy(dict(part)) for part in _list(state.get("schematicParts")) if isinstance(part, Mapping)]
            traces = [deepcopy(dict(trace)) for trace in _list(state.get("traces")) if isinstance(trace, Mapping)]

    elif name == "update_net_property":
        net_id = _text(operation.get("net_id"))
        property_name = _text(operation.get("property"))
        property_map = {
            "net_class": "netClass",
            "label": "label",
            "line_style": "lineStyle",
            "display_color": "displayColor",
            "render_policy": "renderPolicy",
            "topology_role": "topologyRole",
            "required_rendered_route": "requiredRenderedRoute",
        }
        target_property = property_map.get(property_name, property_name)
        if target_property not in {
            "netClass", "label", "lineStyle", "displayColor", "hidden",
            "minimumWireGauge", "designCurrentA", "architectureRevision",
            "renderPolicy", "topologyRole", "requiredRenderedRoute",
        }:
            raise ValueError("Unsupported net property")
        matched = False
        for trace in traces:
            if _text(trace.get("netId")) == net_id:
                trace[target_property] = deepcopy(operation.get("value"))
                matched = True
        if not matched:
            raise ValueError(f"Net {net_id} does not exist")
        affected["nets"].add(net_id)

    elif name == "set_render_policy":
        policy = _text(operation.get("render_policy") or operation.get("policy")).lower()
        if policy not in {"explicit_wire", "auto_label", "label_allowed"}:
            raise ValueError("set_render_policy requires explicit_wire, auto_label, or label_allowed")
        part_id = _text(operation.get("part_id"))
        net_id = _text(operation.get("net_id"))
        if not part_id and not net_id:
            raise ValueError("set_render_policy requires part_id or net_id")
        matched = False
        if part_id:
            part = part_map.get(part_id)
            if part is None:
                raise ValueError(f"Part {part_id} does not exist")
            part["renderPolicy"] = policy
            if _text(operation.get("topology_role")):
                part["topologyRole"] = _text(operation.get("topology_role"))
            affected["parts"].add(part_id)
            matched = True
        for trace in traces:
            trace_matches_part = part_id and any(
                pin_id.startswith(f"{part_id}-pin-") for pin_id in _trace_endpoint_ids(trace)
            )
            trace_matches_net = net_id and _text(trace.get("netId")) == net_id
            if not (trace_matches_part or trace_matches_net):
                continue
            trace["renderPolicy"] = policy
            if _text(operation.get("topology_role")):
                trace["topologyRole"] = _text(operation.get("topology_role"))
            if policy == "explicit_wire":
                trace["renderAsNetLabel"] = False
                trace["requiredRenderedRoute"] = True
            else:
                trace["requiredRenderedRoute"] = False
            trace["routeRevision"] = int(trace.get("routeRevision") or 0) + 1
            trace.pop("cachedRoute", None)
            trace.pop("renderedPoints", None)
            affected["nets"].add(_text(trace.get("netId")))
            matched = True
        if not matched:
            raise ValueError("No matching part or net was found for set_render_policy")

    elif name == "reroute_net":
        net_id = _text(operation.get("net_id"))
        matched = False
        for trace in traces:
            if _text(trace.get("netId")) != net_id:
                continue
            trace["routeRevision"] = int(trace.get("routeRevision") or 0) + 1
            trace.pop("cachedRoute", None)
            trace.pop("renderedPoints", None)
            if not trace.get("manual") or operation.get("allow_manual_reroute"):
                trace["manual"] = False
            matched = True
        if not matched:
            raise ValueError(f"Net {net_id} does not exist")
        affected["nets"].add(net_id)

    elif name == "attach_evidence":
        record = _dict(operation.get("evidence"))
        evidence_id = _text(record.get("evidence_id") or record.get("id"))
        if not evidence_id:
            raise ValueError("attach_evidence requires a stable evidence ID")
        records = [deepcopy(dict(item)) for item in _list(state.get("schematicEvidenceRecords")) if isinstance(item, Mapping)]
        records = [item for item in records if _text(item.get("evidence_id") or item.get("id")) != evidence_id]
        records.append(record)
        state["schematicEvidenceRecords"] = records
        affected["evidence"].add(evidence_id)
        owner = _text(record.get("part_id") or record.get("owner_id"))
        if owner:
            affected["parts"].add(owner)

    elif name == "mark_requires_build_test":
        test = _dict(operation.get("test"))
        test_id = _text(test.get("id"))
        if not test_id:
            raise ValueError("mark_requires_build_test requires test.id")
        tests = [deepcopy(dict(item)) for item in _list(state.get("schematicBuildTests")) if isinstance(item, Mapping)]
        tests = [item for item in tests if _text(item.get("id")) != test_id]
        tests.append(test)
        state["schematicBuildTests"] = tests

    elif name == "_restore_fragment":
        fragment = _dict(operation.get("fragment"))
        expected_after = _text(operation.get("expected_after_fingerprint"))
        current_fragment = _capture_fragment(state, set(_list(fragment.get("part_ids"))), set(_list(fragment.get("net_ids"))), set(_list(fragment.get("trace_ids"))))
        if expected_after and stable_hash(current_fragment) != expected_after:
            raise ValueError("Undo conflicts with later edits to the same parts or nets")
        restore_parts = { _text(item.get("id")): deepcopy(dict(item)) for item in _list(fragment.get("parts")) if isinstance(item, Mapping) }
        part_ids = set(_list(fragment.get("part_ids")))
        parts = [part for part in parts if _text(part.get("id")) not in part_ids]
        parts.extend(restore_parts.values())
        net_ids = set(_list(fragment.get("net_ids")))
        trace_ids = set(_list(fragment.get("trace_ids")))
        traces = [trace for index, trace in enumerate(traces) if _text(trace.get("netId")) not in net_ids and _trace_id(trace, index) not in trace_ids]
        traces.extend(deepcopy(_list(fragment.get("traces"))))
        for field, value in _dict(fragment.get("state_fields")).items():
            state[field] = deepcopy(value)
        affected["parts"].update(part_ids)
        affected["nets"].update(net_ids)

    else:
        raise ValueError(f"Unsupported patch operation {name}")

    state["schematicParts"] = parts
    state["traces"] = traces


def _capture_fragment(state: Mapping[str, Any], part_ids: set[str], net_ids: set[str], trace_ids: set[str]) -> Dict[str, Any]:
    parts = [deepcopy(dict(part)) for part in _list(state.get("schematicParts")) if isinstance(part, Mapping) and _text(part.get("id")) in part_ids]
    traces = [
        deepcopy(dict(trace))
        for index, trace in enumerate(_list(state.get("traces")))
        if isinstance(trace, Mapping)
        and (_text(trace.get("netId")) in net_ids or _trace_id(trace, index) in trace_ids or any(pin_id.split("-pin-")[0] in part_ids for pin_id in _trace_endpoint_ids(trace)))
    ]
    fields = {
        key: deepcopy(state.get(key))
        for key in ("schematicEvidenceRecords", "schematicBuildTests", "conversionIssues", "pendingArchitectureEffects", "schematicSyncStatus")
        if key in state
    }
    return {
        "part_ids": sorted(part_ids),
        "net_ids": sorted(net_ids),
        "trace_ids": sorted(trace_ids),
        "parts": parts,
        "traces": traces,
        "state_fields": fields,
    }


def _derive_declared_affected(program: Mapping[str, Any], state: Mapping[str, Any]) -> Dict[str, set[str]]:
    parts = set(_text(value) for value in _list(program.get("affected_part_ids")) if _text(value))
    nets = set(_text(value) for value in _list(program.get("affected_net_ids")) if _text(value))
    traces: set[str] = set()
    evidence: set[str] = set()
    for operation in _list(program.get("operations")):
        if not isinstance(operation, Mapping):
            continue
        part_id = _text(operation.get("part_id") or _dict(operation.get("part")).get("id") or operation.get("for_part_id"))
        if part_id:
            parts.add(part_id)
        net_id = _text(operation.get("net_id") or _dict(operation.get("net")).get("id"))
        if net_id:
            nets.add(net_id)
        for endpoint in _list(operation.get("endpoints")):
            if isinstance(endpoint, Mapping) and _text(endpoint.get("part_id") or endpoint.get("partId")):
                parts.add(_text(endpoint.get("part_id") or endpoint.get("partId")))
        traces.update(_text(value) for value in _list(operation.get("trace_ids")) if _text(value))
        evidence.update(_text(value) for value in _list(operation.get("evidence_ids")) if _text(value))
    return {"parts": parts, "nets": nets, "traces": traces, "evidence": evidence}


def _object_maps(state: Mapping[str, Any]) -> Tuple[Dict[str, str], Dict[str, str]]:
    parts = {
        _text(part.get("id")): _part_fingerprint(part)
        for part in _list(state.get("schematicParts"))
        if isinstance(part, Mapping) and _text(part.get("id"))
    }
    traces = {
        _trace_id(trace, index): _trace_fingerprint(trace)
        for index, trace in enumerate(_list(state.get("traces")))
        if isinstance(trace, Mapping)
    }
    return parts, traces


def _diff(before: Mapping[str, Any], after: Mapping[str, Any], affected: Mapping[str, set[str]], before_validation: Mapping[str, Any], after_validation: Mapping[str, Any]) -> Dict[str, Any]:
    before_parts = {_text(item.get("id")): item for item in _list(before.get("schematicParts")) if isinstance(item, Mapping)}
    after_parts = {_text(item.get("id")): item for item in _list(after.get("schematicParts")) if isinstance(item, Mapping)}
    before_traces = {_trace_id(item, index): item for index, item in enumerate(_list(before.get("traces"))) if isinstance(item, Mapping)}
    after_traces = {_trace_id(item, index): item for index, item in enumerate(_list(after.get("traces"))) if isinstance(item, Mapping)}
    added_parts = sorted(set(after_parts) - set(before_parts))
    removed_parts = sorted(set(before_parts) - set(after_parts))
    common_parts = set(before_parts) & set(after_parts)
    replaced_parts = sorted(part_id for part_id in common_parts if _part_fingerprint(before_parts[part_id]) != _part_fingerprint(after_parts[part_id]) and part_id in affected["parts"])
    moved_parts = sorted(
        part_id for part_id in common_parts
        if (before_parts[part_id].get("x"), before_parts[part_id].get("y")) != (after_parts[part_id].get("x"), after_parts[part_id].get("y"))
    )
    before_nets = {_text(trace.get("netId")) for trace in before_traces.values() if _text(trace.get("netId"))}
    after_nets = {_text(trace.get("netId")) for trace in after_traces.values() if _text(trace.get("netId"))}
    changed_manual = sorted(
        trace_id for trace_id in set(before_traces) & set(after_traces)
        if before_traces[trace_id].get("manual") and _trace_fingerprint(before_traces[trace_id]) != _trace_fingerprint(after_traces[trace_id])
    )
    before_issues = _issue_keys(before_validation)
    after_issues = _issue_keys(after_validation)
    return {
        "before_hash": stable_hash(before),
        "after_hash": stable_hash(after),
        "parts_added": added_parts,
        "parts_removed": removed_parts,
        "parts_replaced": replaced_parts,
        "parts_moved": moved_parts,
        "part_ids_preserved": sorted(common_parts),
        "nets_added": sorted(after_nets - before_nets),
        "nets_removed": sorted(before_nets - after_nets),
        "nets_rerouted": sorted(net_id for net_id in affected["nets"] if net_id),
        "manual_traces_changed": changed_manual,
        "evidence_records_changed": sorted(affected["evidence"]),
        "validation_issues_added": sorted(after_issues - before_issues),
        "validation_issues_resolved": sorted(before_issues - after_issues),
        "validation_issues_unchanged": len(before_issues & after_issues),
        "untouched_parts": len(common_parts - affected["parts"]),
        "untouched_nets": len((before_nets & after_nets) - affected["nets"]),
        "untouched_manual_traces": sum(
            1 for trace_id, trace in before_traces.items()
            if trace.get("manual") and trace_id in after_traces and trace_id not in changed_manual
        ),
    }


def _assert_unaffected_preserved(before: Mapping[str, Any], after: Mapping[str, Any], affected: Mapping[str, set[str]]) -> None:
    before_parts, before_traces = _object_maps(before)
    after_parts, after_traces = _object_maps(after)
    for part_id, fingerprint in before_parts.items():
        if part_id in affected["parts"]:
            continue
        if after_parts.get(part_id) != fingerprint:
            raise ValueError(f"Patch changed unrelated part {part_id}")
    before_trace_records = {
        _trace_id(trace, index): trace for index, trace in enumerate(_list(before.get("traces"))) if isinstance(trace, Mapping)
    }
    for trace_id, fingerprint in before_traces.items():
        trace = before_trace_records[trace_id]
        net_id = _text(trace.get("netId"))
        if trace_id in affected["traces"] or net_id in affected["nets"] or any(pin_id.split("-pin-")[0] in affected["parts"] for pin_id in _trace_endpoint_ids(trace)):
            continue
        if after_traces.get(trace_id) != fingerprint:
            raise ValueError(f"Patch changed unrelated trace {trace_id}")


def canonical_schematic_for_planner(
    state: Mapping[str, Any],
    *,
    validation: Mapping[str, Any] | None = None,
    evidence: Sequence[Mapping[str, Any]] | None = None,
    recent_history: Sequence[Mapping[str, Any]] | None = None,
) -> Dict[str, Any]:
    parts = []
    for part in _list(state.get("schematicParts")):
        if not isinstance(part, Mapping) or part.get("visualOnly"):
            continue
        part_id = _text(part.get("id"))
        pins = []
        for index, raw_pin in enumerate(_list(part.get("pins"))):
            pin = dict(raw_pin) if isinstance(raw_pin, Mapping) else {"number": index + 1, "label": raw_pin}
            pins.append({
                "id": _pin_id(part_id, pin, index),
                "number": _text(pin.get("number")) or str(index + 1),
                "name": _text(pin.get("label") or pin.get("name")),
                "aliases": _list(pin.get("aliases")),
                "electrical_type": _text(pin.get("electricalType") or pin.get("electrical_type")),
                "voltage_domain": _text(pin.get("voltageDomain") or pin.get("voltage_domain")),
                "protocol": _text(pin.get("protocol")),
            })
        parts.append({
            "id": part_id,
            "library_key": _text(part.get("library_key") or part.get("libraryKey")),
            "reference": _text(part.get("reference")),
            "name": _text(part.get("name") or part.get("label")),
            "part_number": _text(part.get("partNumber") or part.get("part_number")),
            "fingerprint": _part_fingerprint(part),
            "position": {"x": part.get("x"), "y": part.get("y")},
            "rotation": part.get("rotation", 0),
            "locked": bool(part.get("locked")),
            "custom": bool(part.get("customPart") or part.get("uploadedComponent")),
            "pins": pins,
        })
    nets: Dict[str, Dict[str, Any]] = {}
    for index, trace in enumerate(_list(state.get("traces"))):
        if not isinstance(trace, Mapping) or trace.get("visualOnly"):
            continue
        net_id = _text(trace.get("netId")) or f"unnamed_{index}"
        record = nets.setdefault(net_id, {
            "id": net_id,
            "label": _text(trace.get("label")),
            "net_class": _text(trace.get("netClass")),
            "endpoint_ids": [],
            "trace_ids": [],
            "manual_route": False,
        })
        record["endpoint_ids"] = sorted(set(record["endpoint_ids"]) | set(_trace_endpoint_ids(trace)))
        record["trace_ids"].append(_trace_id(trace, index))
        record["manual_route"] = bool(record["manual_route"] or trace.get("manual"))
    return {
        "schematic_revision": _revision(state.get("schematicRevision")),
        "architecture_source_revision": _revision(state.get("architectureSourceRevision"), 0),
        "sync_status": _text(state.get("schematicSyncStatus")) or "unknown",
        "parts": parts,
        "nets": list(nets.values()),
        "validation_issues": [
            {
                "id": _text(issue.get("issue_id") or issue.get("id")),
                "code": _text(issue.get("code")),
                "severity": _text(issue.get("severity")),
                "subject_id": _text(issue.get("subjectId") or issue.get("subject_id")),
                "message": _text(issue.get("message")),
            }
            for issue in _list(_dict(validation).get("issues"))
            if isinstance(issue, Mapping)
        ],
        "auditor_issues": [
            {
                "id": _text(issue.get("issue_id") or issue.get("id")),
                "code": _text(issue.get("code") or issue.get("rule_id")),
                "category": _text(issue.get("category")),
                "message": _text(issue.get("message")),
                "proposed_operations": _list(issue.get("proposed_operations")),
            }
            for issue in _list(_dict(state.get("schematicAuditor")).get("issues"))
            if isinstance(issue, Mapping)
        ],
        "evidence": [
            {
                "id": _text(item.get("evidence_id") or item.get("id")),
                "title": _text(item.get("title")),
                "source_type": _text(item.get("source_type")),
                "summary": _text(item.get("summary"))[:900],
                "part_id": _text(item.get("part_id") or item.get("owner_id")),
            }
            for item in (evidence or [])
            if isinstance(item, Mapping)
        ],
        "recent_patch_history": [
            {
                "patch_id": _text(item.get("patch_id")),
                "intent_summary": _text(item.get("intent_summary")),
                "base_revision": item.get("base_revision"),
                "committed_revision": item.get("committed_revision"),
                "diff": item.get("diff"),
            }
            for item in list(recent_history or [])[-5:]
            if isinstance(item, Mapping)
        ],
        "available_library_keys": sorted(_verified_component_library(state)),
        "available_component_library": [
            {
                "library_key": key,
                "name": _text(definition.get("name") or definition.get("label")),
                "part_number": _text(definition.get("partNumber") or definition.get("part_number")),
                "type": _text(definition.get("type")),
                "pins": [
                    {
                        "id": _text(pin.get("physical_terminal_id") or pin.get("terminal_id") or pin.get("id")),
                        "number": _text(pin.get("number")) or str(index + 1),
                        "name": _text(pin.get("label") or pin.get("name")),
                        "aliases": _list(pin.get("aliases")),
                        "electrical_type": _text(pin.get("electricalType") or pin.get("electrical_type")),
                        "voltage_domain": _text(pin.get("voltageDomain") or pin.get("voltage_domain")),
                        "protocol": _text(pin.get("protocol")),
                        "physical_terminal_status": _text(pin.get("physical_terminal_status") or pin.get("verification_status") or pin.get("status")),
                    }
                    for index, raw_pin in enumerate(_list(definition.get("pins")))
                    for pin in [dict(raw_pin) if isinstance(raw_pin, Mapping) else {}]
                    if pin
                ],
            }
            for key, definition in sorted(_verified_component_library(state).items())
        ],
    }


def _validate_affected_trace_integrity(state: Mapping[str, Any], affected: Mapping[str, set[str]]) -> None:
    pins = _pin_index(state)
    for index, trace in enumerate(_list(state.get("traces"))):
        if not isinstance(trace, Mapping):
            continue
        net_id = _text(trace.get("netId"))
        trace_id = _trace_id(trace, index)
        endpoints = _trace_endpoint_ids(trace)
        touches_part = any(pin_id.split("-pin-")[0] in affected["parts"] for pin_id in endpoints)
        if net_id not in affected["nets"] and trace_id not in affected["traces"] and not touches_part:
            continue
        if len(endpoints) < 2:
            raise ValueError(f"Affected trace {trace_id} does not terminate at two electrical pins")
        missing = [pin_id for pin_id in (endpoints[0], endpoints[-1]) if pin_id not in pins]
        if missing:
            raise ValueError(f"Affected trace {trace_id} references nonexistent endpoint(s): {', '.join(missing)}")
        if endpoints[0] == endpoints[-1]:
            raise ValueError(f"Affected trace {trace_id} connects a pin to itself")


def preview_patch(
    state: Mapping[str, Any],
    program: Mapping[str, Any],
    revision: int,
    architecture_revision: int,
    source_graph: Mapping[str, Any] | None = None,
    *,
    allow_internal: bool = False,
) -> Dict[str, Any]:
    errors = validate_patch_program(program, state, revision, architecture_revision, allow_internal=allow_internal)
    if errors:
        stale = any("Stale schematic revision" in error for error in errors)
        return {
            "ok": False,
            "status": "stale_revision" if stale else "rejected",
            "errors": errors,
            "expected_revision": _revision(program.get("base_schematic_revision"), -1),
            "current_revision": revision,
            "requires_replan": stale,
        }
    if _text(program.get("command_type")) != "patch":
        return {"ok": True, "status": _text(program.get("command_type")), "patch_program": dict(program)}
    before = deepcopy(dict(state))
    candidate = deepcopy(dict(state))
    affected = _derive_declared_affected(program, state)
    before_validation = validate_schematic_state(before, source_graph)
    normalized_operations = []
    try:
        for raw in _list(program.get("operations")):
            operation = _normalize_operation(raw, revision, architecture_revision)
            normalized_operations.append(operation)
            _apply_operation(candidate, operation, affected)
        _validate_affected_trace_integrity(candidate, affected)
        _assert_unaffected_preserved(before, candidate, affected)
    except Exception as error:
        return {
            "ok": False,
            "status": "rejected",
            "errors": [str(error)],
            "validation_before": before_validation,
        }
    # Topology edits make the schematic honestly ahead of architecture.
    topology_changed = any(_operation_name(operation) in _TOPOLOGY_OPERATIONS for operation in normalized_operations)
    if topology_changed:
        candidate["schematicSyncStatus"] = "schematic_ahead_of_architecture"
        effects = [deepcopy(dict(item)) for item in _list(candidate.get("pendingArchitectureEffects")) if isinstance(item, Mapping)]
        effects.append({
            "patch_id": _text(program.get("request_id")) or f"patch_{stable_hash(program)[:12]}",
            "intent_summary": _text(program.get("intent_summary")),
            "operation_types": [_operation_name(operation) for operation in normalized_operations],
            "created_at": _text(program.get("created_at")),
        })
        candidate["pendingArchitectureEffects"] = effects[-20:]
    candidate["architectureSourceRevision"] = architecture_revision
    candidate["schematicRevision"] = revision  # preview never advances the real revision
    after_validation = validate_schematic_state(candidate, source_graph)
    before_counts = _validation_counts(before_validation)
    after_counts = _validation_counts(after_validation)
    unsafe = after_counts["structural_blockers"] > before_counts["structural_blockers"]
    diff = _diff(before, candidate, affected, before_validation, after_validation)
    before_fragment = _capture_fragment(before, affected["parts"], affected["nets"], affected["traces"])
    after_fragment = _capture_fragment(candidate, affected["parts"], affected["nets"], affected["traces"])
    preview_fingerprint = stable_hash({
        "base": stable_hash(before),
        "program": program,
        "candidate": stable_hash(candidate),
        "revision": revision,
    })
    inverse_patch = {
        "schema_version": PATCH_SCHEMA_VERSION,
        "command_type": "patch",
        "request_id": f"undo_{_text(program.get('request_id')) or stable_hash(program)[:12]}",
        "base_schematic_revision": revision + 1,
        "base_architecture_revision": architecture_revision,
        "intent_summary": f"Undo: {_text(program.get('intent_summary')) or 'schematic change'}",
        "affected_part_ids": sorted(affected["parts"]),
        "affected_net_ids": sorted(affected["nets"]),
        "operations": [{
            "operation_id": f"undo_restore_{stable_hash(before_fragment)[:12]}",
            "op": "_restore_fragment",
            "atomic_group_id": "undo_restore",
            "reason": "Restore the exact affected fragment from before the committed patch.",
            "expected_schematic_revision": revision + 1,
            "architecture_source_revision": architecture_revision,
            "evidence_ids": [],
            "approval_required": True,
            "preconditions": [],
            "expected_result": {"restored": True},
            "fragment": before_fragment,
            "expected_after_fingerprint": stable_hash(after_fragment),
        }],
        "validation_expectations": {"must_not_increase_structural_blockers": True},
    }
    return {
        "ok": not unsafe,
        "status": "preview_ready" if not unsafe else "unsafe_preview",
        "safe_to_apply": not unsafe,
        "patch_program": {**dict(program), "operations": normalized_operations},
        "preview_state": candidate,
        "preview_fingerprint": preview_fingerprint,
        "validation_before": before_validation,
        "validation_after": after_validation,
        "validation_counts_before": before_counts,
        "validation_counts_after": after_counts,
        "diff": diff,
        "affected_part_ids": sorted(affected["parts"]),
        "affected_net_ids": sorted(affected["nets"]),
        "inverse_patch": inverse_patch,
        "reason": "Patch preserves or improves structural validation." if not unsafe else "Patch would increase structural blockers.",
    }


def apply_patch(
    state: Mapping[str, Any],
    program: Mapping[str, Any],
    revision: int,
    architecture_revision: int,
    source_graph: Mapping[str, Any] | None = None,
    *,
    preview_fingerprint: str = "",
    user_approved: bool = False,
    allow_internal: bool = False,
    allow_unsafe: bool = False,
    user_request: str = "",
) -> Dict[str, Any]:
    if not user_approved:
        return {"ok": False, "status": "awaiting_approval", "error": "User approval is required."}
    preview = preview_patch(state, program, revision, architecture_revision, source_graph, allow_internal=allow_internal)
    preview_status = _text(preview.get("status"))
    preview_is_valid = bool(preview.get("ok")) or preview_status == "unsafe_preview"
    if not preview_is_valid:
        return preview
    if not preview.get("safe_to_apply", True) and not allow_unsafe:
        return {
            **preview,
            "ok": False,
            "status": "unsafe_requires_user_override",
            "requires_unsafe_override": True,
            "error": "This patch increases structural blockers. Explicit user override is required.",
        }
    if preview_fingerprint and preview_fingerprint != preview.get("preview_fingerprint"):
        return {
            "ok": False,
            "status": "stale_preview",
            "requires_replan": True,
            "error": "The approved preview no longer matches the active schematic.",
        }
    candidate = deepcopy(_dict(preview.get("preview_state")))
    candidate["schematicRevision"] = revision + 1
    candidate["architectureSourceRevision"] = architecture_revision
    final_validation = validate_schematic_state(candidate, source_graph)
    before_counts = _validation_counts(_dict(preview.get("validation_before")))
    final_counts = _validation_counts(final_validation)
    blocker_delta = final_counts["structural_blockers"] - before_counts["structural_blockers"]
    if blocker_delta > 0 and not allow_unsafe:
        return {
            "ok": False,
            "status": "rolled_back",
            "requires_unsafe_override": True,
            "error": "Final validation introduced additional structural blockers.",
            "validation_before": preview.get("validation_before"),
            "validation_after": final_validation,
        }
    if blocker_delta > 0:
        overrides = [
            deepcopy(dict(item))
            for item in _list(candidate.get("userValidationOverrides"))
            if isinstance(item, Mapping)
        ]
        overrides.append({
            "patch_id": _text(program.get("request_id")) or f"patch_{stable_hash(program)[:14]}",
            "approved_at": _utc_now(),
            "structural_blocker_delta": blocker_delta,
            "reason": "The user explicitly approved applying a patch that increases structural blockers.",
        })
        candidate["userValidationOverrides"] = overrides[-20:]
    patch_id = _text(program.get("request_id")) or f"patch_{stable_hash(program)[:14]}"
    record = {
        "patch_id": patch_id,
        "user_request": user_request,
        "intent_summary": _text(program.get("intent_summary")),
        "base_revision": revision,
        "committed_revision": revision + 1,
        "architecture_source_revision": architecture_revision,
        "timestamp": _utc_now(),
        "operations": deepcopy(_list(preview.get("patch_program", {}).get("operations"))),
        "inverse_patch": deepcopy(preview.get("inverse_patch")),
        "diff": deepcopy(preview.get("diff")),
        "validation_before": {
            "status": _text(_dict(preview.get("validation_before")).get("status")),
            "counts": before_counts,
        },
        "validation_after": {
            "status": _text(final_validation.get("status")),
            "counts": final_counts,
        },
        "affected_part_ids": deepcopy(preview.get("affected_part_ids")),
        "affected_net_ids": deepcopy(preview.get("affected_net_ids")),
        "evidence_ids": sorted({
            _text(evidence_id)
            for operation in _list(program.get("operations"))
            if isinstance(operation, Mapping)
            for evidence_id in _list(operation.get("evidence_ids"))
            if _text(evidence_id)
        }),
        "is_undo": bool(_text(program.get("request_id")).startswith("undo_")),
        "user_override": bool(allow_unsafe and blocker_delta > 0),
        "structural_blocker_delta": blocker_delta,
    }
    return {
        "ok": True,
        "status": "committed_with_user_override" if allow_unsafe and blocker_delta > 0 else "committed",
        "schematic_state": candidate,
        "schematic_revision_before": revision,
        "schematic_revision_after": revision + 1,
        "validation_before": preview.get("validation_before"),
        "validation_after": final_validation,
        "diff": preview.get("diff"),
        "history_record": record,
        "inverse_patch": preview.get("inverse_patch"),
        "user_override": bool(allow_unsafe and blocker_delta > 0),
        "structural_blocker_delta": blocker_delta,
        "explanation": explain_history_record(record),
    }


def explain_history_record(record: Mapping[str, Any]) -> str:
    if not isinstance(record, Mapping) or not _text(record.get("patch_id")):
        return "There is no committed Schematic Agent change to explain yet."
    diff = _dict(record.get("diff"))
    before_counts = _dict(_dict(record.get("validation_before")).get("counts"))
    after_counts = _dict(_dict(record.get("validation_after")).get("counts"))
    lines = [
        _text(record.get("intent_summary")) or "Applied a bounded schematic patch.",
        f"Revision {record.get('base_revision')} → {record.get('committed_revision')}.",
    ]
    changes = []
    for label, key in (
        ("Added parts", "parts_added"),
        ("Removed parts", "parts_removed"),
        ("Replaced parts", "parts_replaced"),
        ("Added nets", "nets_added"),
        ("Removed nets", "nets_removed"),
        ("Rerouted nets", "nets_rerouted"),
    ):
        values = _list(diff.get(key))
        if values:
            changes.append(f"{label}: {', '.join(str(value) for value in values)}")
    if changes:
        lines.extend(changes)
    lines.append(
        "Structural blockers: "
        f"{int(before_counts.get('structural_blockers') or 0)} → {int(after_counts.get('structural_blockers') or 0)}; "
        "verification items: "
        f"{int(before_counts.get('verification_items') or 0)} → {int(after_counts.get('verification_items') or 0)}."
    )
    lines.append(
        f"Preserved {int(diff.get('untouched_parts') or 0)} unrelated parts, "
        f"{int(diff.get('untouched_nets') or 0)} unrelated nets, and "
        f"{int(diff.get('untouched_manual_traces') or 0)} unrelated manual traces."
    )
    if _list(record.get("evidence_ids")):
        lines.append(f"Evidence used: {', '.join(_list(record.get('evidence_ids')))}.")
    return "\n".join(lines)


def compact_history_record(record: Mapping[str, Any]) -> Dict[str, Any]:
    """Keep patch history useful but bounded for browser persistence."""
    result = deepcopy(dict(record))
    inverse = _dict(result.get("inverse_patch"))
    # The inverse fragment is intentionally scoped to affected objects. Cap
    # verbose evidence fields without discarding the exact affected objects.
    for operation in _list(inverse.get("operations")):
        if not isinstance(operation, MutableMapping):
            continue
        fragment = _dict(operation.get("fragment"))
        fields = _dict(fragment.get("state_fields"))
        if isinstance(fields.get("schematicEvidenceRecords"), list):
            fields["schematicEvidenceRecords"] = [
                {key: value for key, value in dict(item).items() if key not in {"text", "raw_text", "pages"}}
                for item in fields["schematicEvidenceRecords"]
                if isinstance(item, Mapping)
            ]
        fragment["state_fields"] = fields
        operation["fragment"] = fragment
    result["inverse_patch"] = inverse
    return result


def patch_program_from_auditor_operation(
    state: Mapping[str, Any],
    operation: Mapping[str, Any],
    revision: int,
    architecture_revision: int,
) -> Dict[str, Any] | None:
    """Translate compatible Schematic Auditor operations into the public patch contract.

    Geometry-specific power-symbol and junction operations remain in the auditor's
    renderer-aware executor.  Electrical/net/evidence operations use this shared
    transactional path so the auditor and agent cannot disagree about revisions,
    preservation, validation, or rollback.
    """
    kind = _text(operation.get("operation"))
    mapped: Dict[str, Any] | None = None
    if kind == "connect_schematic_pins":
        mapped = {
            "op": "connect_net",
            "net": {
                "id": _text(operation.get("net_id")),
                "label": _text(operation.get("label")),
                "net_class": _text(operation.get("net_class")) or "SIGNAL",
            },
            "endpoints": [
                {"pin_id": _text(operation.get("from_pin_id"))},
                {"pin_id": _text(operation.get("to_pin_id"))},
            ],
            "extend_existing_net": True,
            "source_architecture_edge_id": _text(operation.get("source_architecture_edge_id")),
            "source_conductor_index": int(operation.get("source_conductor_index") or 0),
            "from_architecture_node_id": _text(operation.get("from_architecture_node_id")),
            "to_architecture_node_id": _text(operation.get("to_architecture_node_id")),
        }
    elif kind == "disconnect_schematic_net":
        mapped = {"op": "disconnect_net", "net_id": _text(operation.get("net_id"))}
    elif kind == "update_net_class" and not operation.get("nonconductive"):
        mapped = {
            "op": "update_net_property",
            "net_id": _text(operation.get("net_id")),
            "property": "net_class",
            "value": _text(operation.get("net_class")),
        }
    elif kind == "update_net_label":
        mapped = {
            "op": "update_net_property",
            "net_id": _text(operation.get("net_id")),
            "property": "label",
            "value": _text(operation.get("label")),
        }
    elif kind == "attach_evidence":
        mapped = {"op": "attach_evidence", "evidence": deepcopy(_dict(operation.get("evidence")))}
    elif kind == "mark_requires_build_test":
        mapped = {"op": "mark_requires_build_test", "test": deepcopy(_dict(operation.get("test")))}

    if mapped is None:
        return None
    operation_id = _text(operation.get("operation_id")) or f"auditor_{stable_hash(operation)[:12]}"
    patch_operation = {
        **mapped,
        "operation_id": operation_id,
        "atomic_group_id": _text(operation.get("atomic_group_id")) or operation_id,
        "reason": _text(operation.get("reason")) or "Apply a bounded Schematic Auditor repair.",
        "expected_schematic_revision": revision,
        "architecture_source_revision": architecture_revision,
        "evidence_ids": deepcopy(_list(operation.get("evidence_ids"))),
        "approval_required": bool(operation.get("approval_required")),
        "preconditions": deepcopy(_list(operation.get("preconditions"))),
        "expected_result": deepcopy(_dict(operation.get("expected_result"))),
    }
    affected_parts = {
        _text(value)
        for value in (
            operation.get("part_id"),
            operation.get("from_part_id"),
            operation.get("to_part_id"),
        )
        if _text(value)
    }
    for pin_key in ("from_pin_id", "to_pin_id"):
        pin_id = _text(operation.get(pin_key))
        if "-pin-" in pin_id:
            affected_parts.add(pin_id.split("-pin-")[0])
    affected_nets = {_text(mapped.get("net_id") or _dict(mapped.get("net")).get("id"))}
    affected_nets.discard("")
    return {
        "schema_version": PATCH_SCHEMA_VERSION,
        "command_type": "patch",
        "request_id": f"auditor_patch_{operation_id}",
        "base_schematic_revision": revision,
        "base_architecture_revision": architecture_revision,
        "intent_summary": _text(operation.get("reason")) or "Apply a Schematic Auditor repair.",
        "assumptions": [],
        "affected_part_ids": sorted(affected_parts),
        "affected_net_ids": sorted(affected_nets),
        "operations": [patch_operation],
        "validation_expectations": {
            "must_not_increase_structural_blockers": True,
            "must_preserve_unaffected_parts": True,
            "must_preserve_unaffected_manual_routes": True,
        },
    }
