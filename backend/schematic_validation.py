"""Domain-agnostic validation for editable schematic projections.

This layer validates the integrity of a schematic after an architecture graph is
converted into symbols and traces.  It deliberately does not re-implement the
architecture electrical rules; it checks lossless mapping, endpoint integrity,
net consistency, and graph completeness.
"""

from __future__ import annotations

import os
import re
import time
from collections import defaultdict, deque
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple

from schematic_support import infer_support_requirements, support_value_review_issues

SCHEMA_VERSION = 3


def _text(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _trace_points(trace: Any) -> List[Mapping[str, Any]]:
    if isinstance(trace, list):
        return [point for point in trace if isinstance(point, Mapping)]
    if isinstance(trace, Mapping):
        return [point for point in _list(trace.get("points")) if isinstance(point, Mapping)]
    return []


def _trace_meta(trace: Any) -> Mapping[str, Any]:
    return trace if isinstance(trace, Mapping) else {}


def _severity(value: Any) -> str:
    normalized = _text(value).lower()
    if normalized in {"structural_blocker", "structural_blockers", "blocking", "blocker"}:
        return "structural_blockers"
    if normalized in {"advisory", "warning"}:
        return "advisory"
    if normalized in {"information", "info"}:
        return "information"
    return "verification"


def _issue(
    code: str,
    severity: str,
    message: str,
    *,
    subject_id: str = "schematic",
    subject_type: str = "schematic",
    subject_label: str = "Schematic",
    evidence: Any = None,
    focus: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    normalized_severity = _severity(severity)
    if focus is None:
        if subject_type == "component":
            focus = {"kind": "component", "partId": subject_id, "architectureNodeId": subject_id}
        elif subject_type == "pin":
            focus = {"kind": "pin", "pinId": subject_id}
        elif subject_type in {"connection", "edge", "wire"}:
            focus = {"kind": "trace", "sourceArchitectureEdgeId": subject_id.split(":", 1)[0]}
        elif subject_type == "net":
            focus = {"kind": "net", "netId": subject_id}
        else:
            focus = {"kind": "schematic"}
    return {
        "id": f"{code}:{subject_id}",
        "code": code,
        "rule_id": code,
        "severity": normalized_severity,
        "category": "schematic_conversion",
        "subjectId": subject_id,
        "subject_id": subject_id,
        "subjectType": subject_type,
        "subject_type": subject_type,
        "subjectLabel": subject_label,
        "message": message,
        "blocking": normalized_severity == "structural_blockers",
        "dedupeKey": f"{code}:{subject_id}:{message}",
        "evidence": evidence if evidence is not None else [],
        "focus": dict(focus or {}),
    }


def _part_pin_ids(parts: Sequence[Mapping[str, Any]]) -> Tuple[set[str], Dict[str, str]]:
    pin_ids: set[str] = set()
    pin_to_part: Dict[str, str] = {}
    for part in parts:
        part_id = _text(part.get("id"))
        if not part_id:
            continue
        for index, pin in enumerate(_list(part.get("pins"))):
            if isinstance(pin, Mapping):
                number = _text(pin.get("number")) or str(index + 1)
            else:
                number = str(index + 1)
            pin_id = f"{part_id}-pin-{number}"
            pin_ids.add(pin_id)
            pin_to_part[pin_id] = part_id
    return pin_ids, pin_to_part


def _source_edge_key(edge: Mapping[str, Any]) -> Tuple[str, int]:
    return (_text(edge.get("id")), int(edge.get("conductorIndex") or 0))


def _trace_source_key(trace: Any) -> Tuple[str, int]:
    meta = _trace_meta(trace)
    return (
        _text(meta.get("sourceArchitectureEdgeId")),
        int(meta.get("sourceConductorIndex") or 0),
    )


def _connected_component_sets(nodes: Iterable[str], adjacency: Mapping[str, set[str]]) -> List[set[str]]:
    remaining = set(nodes)
    groups: List[set[str]] = []
    while remaining:
        start = next(iter(remaining))
        queue = deque([start])
        remaining.remove(start)
        group = {start}
        while queue:
            current = queue.popleft()
            for neighbor in adjacency.get(current, set()):
                if neighbor in remaining:
                    remaining.remove(neighbor)
                    group.add(neighbor)
                    queue.append(neighbor)
        groups.append(group)
    return groups


def _connected_components(nodes: Iterable[str], adjacency: Mapping[str, set[str]]) -> int:
    return len(_connected_component_sets(nodes, adjacency))




def _pin_semantic_kind(pin: Mapping[str, Any]) -> str:
    explicit = _text(pin.get("electrical_type") or pin.get("electricalType")).lower()
    text = " ".join(
        _text(pin.get(key))
        for key in ("label", "name", "function", "number")
        if _text(pin.get(key))
    ).lower()
    compact = re.sub(r"\s+", "", text).upper()
    field_tokens = {
        re.sub(r"\s+", "", _text(pin.get(key))).upper()
        for key in ("number", "label", "name", "function", "source_pin_label")
        if _text(pin.get(key))
    }
    if explicit in {"ground", "return", "power_return", "negative_supply"}:
        return "return"
    if explicit in {"power_in", "power_input", "supply", "positive_supply"}:
        return "positive_input"
    if explicit in {"power_out", "power_output", "source_output"}:
        return "positive_output"
    if explicit == "power":
        return "positive"
    negative_tokens = {
        "-", "GND", "0V", "B-", "BAT-", "BATT-", "VBAT-", "BT-", "BT2.0-", "BT2-",
        "VIN-", "VOUT-", "IN-", "OUT-", "INPUT-", "OUTPUT-", "DC-", "PWR-", "POWER-",
        "SUPPLY-", "RET",
    }
    positive_tokens = {
        "+", "B+", "BAT+", "BATT+", "VBAT+", "BT+", "BT2.0+", "BT2+",
        "VIN+", "VOUT+", "IN+", "OUT+", "INPUT+", "OUTPUT+", "DC+", "PWR+", "POWER+",
        "SUPPLY+",
    }
    # COM/COMMON on relays, contactors, and switches is a passive contact
    # terminal, not an electrical return.  Classifying it as ground makes a
    # perfectly valid fused-positive E-stop/contact chain look like a polarity
    # short.  Only explicit return metadata or an actual return token may make
    # a common contact a return.
    if compact in {"COM", "COMMON"} or field_tokens.intersection({"COM", "COMMON"}):
        return "signal"
    if compact in negative_tokens or field_tokens.intersection(negative_tokens):
        return "return"
    if compact in positive_tokens or field_tokens.intersection(positive_tokens):
        return "positive"
    if re.search(r"\b(gnd|ground|return|0v|vss|negative|batt-|battery negative)\b", text):
        return "return"
    if re.search(r"\b(vcc|vdd|vbat|vbus|vin|supply|power|positive|batt\+|[0-9](?:\.[0-9]+)?v)\b", text):
        return "positive"
    return "signal"


def _physical_terminal_groups(pin_details: Mapping[str, Mapping[str, Any]], pin_to_part: Mapping[str, str]) -> Dict[str, set[str]]:
    """Return explicitly evidenced physical-terminal aliases without name-only guessing."""
    groups: MutableMapping[str, set[str]] = defaultdict(set)
    for pin_id, pin in pin_details.items():
        part_id = pin_to_part.get(pin_id, "")
        identity = _text(pin.get("physical_terminal_id") or pin.get("physicalTerminalId") or pin.get("canonical_pin_id") or pin.get("canonicalPinId"))
        if not identity:
            source = _text(pin.get("source_architecture_pin_id") or pin.get("sourceArchitecturePinId") or pin.get("source_pin_id"))
            interface = _text(pin.get("canonical_interface_id") or pin.get("canonicalInterfaceId") or pin.get("interface_group_id"))
            contact = _text(pin.get("connector_contact_id") or pin.get("connectorContactId"))
            identity = source or interface or contact
        if identity:
            groups[f"{part_id}:{identity}"].add(pin_id)
        for equivalent in _list(pin.get("equivalent_pin_ids") or pin.get("equivalentPinIds")):
            equivalent_id = _text(equivalent)
            if equivalent_id in pin_details and pin_to_part.get(equivalent_id) == part_id:
                key = f"{part_id}:explicit:{min(pin_id, equivalent_id)}:{max(pin_id, equivalent_id)}"
                groups[key].update((pin_id, equivalent_id))
    merged: Dict[str, set[str]] = {pin_id: {pin_id} for pin_id in pin_details}
    changed = True
    while changed:
        changed = False
        for members in groups.values():
            union = set().union(*(merged[item] for item in members))
            for item in union:
                if merged[item] != union:
                    merged[item] = set(union)
                    changed = True
    return merged


def _pin_rail_identity(pin: Mapping[str, Any]) -> str:
    label = " ".join(_text(pin.get(key)) for key in ("label", "name", "function", "source_pin_label")).upper()
    compact = re.sub(r"[^A-Z0-9+.-]", "", label)
    if any(token in compact for token in ("GND", "GROUND", "RETURN", "VSS", "BAT-", "VBAT-", "XT60-")):
        return "RETURN"
    if "VBAT" in compact or "BAT+" in compact or "XT60+" in compact:
        return "VBAT"
    if "12V" in compact:
        return "12V"
    if "9V" in compact:
        return "9V"
    if "5V" in compact:
        return "5V"
    if "3V3" in compact or "3.3V" in compact:
        return "3V3"
    if any(token in compact for token in ("VIN", "VCC", "VDD", "POWER", "+")):
        return "POSITIVE"
    return compact or "POSITIVE"


def _part_requires_expanded_instances(part: Mapping[str, Any]) -> bool:
    if part.get("requireExpandedInstances") is True:
        return True
    category = " ".join(_text(part.get(key)) for key in ("architectureType", "type", "category", "layer", "role")).lower()
    # Inventory quantities for removable batteries, external gear, spares, tools,
    # mechanical items, and support materials do not imply simultaneous symbols.
    if re.search(r"\b(power source|battery|cell|external|tool|support|spare|mechanical|frame|propeller|strap|charger)\b", category):
        return False
    return bool(re.search(r"\b(actuator|motor|sensor|driver|controller|communication|display)\b", category))


def _part_is_source_or_passive(part: Mapping[str, Any]) -> bool:
    part_type = _text(part.get("type")).lower()
    text = " ".join(
        _text(part.get(key))
        for key in ("type", "label", "name", "architectureType", "architectureLayer")
        if _text(part.get(key))
    ).lower()
    if part_type in {"resistor", "capacitor", "inductor", "vcc", "gnd", "connector", "blank_connector"}:
        return True
    return bool(
        re.search(
            r"\b(power source|battery|cell|wall supply|bench supply|generator|"
            r"resistor|capacitor|inductor|fuse|switch|connector|antenna|mechanical|tool)\b",
            text,
        )
    )


def _part_is_reversible_motor(part: Mapping[str, Any], pin_ids: Sequence[str], pin_details: Mapping[str, Mapping[str, Any]]) -> bool:
    text = " ".join(
        _text(part.get(key))
        for key in ("type", "label", "name", "architectureType", "architectureLayer", "role", "value")
        if _text(part.get(key))
    ).lower()
    if not re.search(r"\b(?:motor|gearmotor|actuator)\b", text):
        return False
    labels = {
        re.sub(r"\s+", "", _text(pin_details.get(pin_id, {}).get(key))).upper()
        for pin_id in pin_ids
        for key in ("number", "label", "name", "function")
        if _text(pin_details.get(pin_id, {}).get(key))
    }
    has_dc_pair = any(token in labels for token in {"M+", "MOTOR+", "A"}) and any(
        token in labels for token in {"M-", "MOTOR-", "B"}
    )
    has_phase_set = {"A", "B", "C"}.issubset(labels)
    return has_dc_pair or has_phase_set


def _part_selection_is_unresolved(part: Mapping[str, Any]) -> bool:
    text = " ".join(
        _text(part.get(key))
        for key in ("label", "name", "value", "description", "role", "source_component_label")
        if _text(part.get(key))
    ).lower()
    return bool(re.search(r"\b(?:tbd|to be selected|select after|exact .* pending|unresolved|unspecified)\b", text))


def _combined_power_pair(text: str) -> bool:
    normalized = _text(text).lower()
    return bool(
        re.search(
            r"(?:positive|\bpos\b|\+)\s*(?:and|&|/)\s*(?:negative|\bneg\b|-)|"
            r"(?:negative|\bneg\b|-)\s*(?:and|&|/)\s*(?:positive|\bpos\b|\+)",
            normalized,
        )
    )


def _is_power_net_class(value: Any) -> bool:
    return bool(re.match(r"^(?:POWER|VBAT|VBUS|VCC|VDD|VIN|VOUT|3V3|1V8|\d+V)$", _text(value).upper()))

def validate_schematic_state(
    schematic_state: Mapping[str, Any] | None,
    source_graph: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    state: Mapping[str, Any] = schematic_state if isinstance(schematic_state, Mapping) else {}
    graph: Mapping[str, Any] = source_graph if isinstance(source_graph, Mapping) else {}
    if not graph and isinstance(state.get("sourceGraph"), Mapping):
        graph = state.get("sourceGraph")  # type: ignore[assignment]

    all_parts = [
        part for part in _list(state.get("schematicParts"))
        if isinstance(part, Mapping)
    ]
    parts = [part for part in all_parts if not part.get("visualOnly")]
    visual_power_parts = [
        part for part in all_parts
        if part.get("visualOnly") and _text(part.get("type")).lower() in {"gnd", "vcc"}
    ]
    all_traces = [trace for trace in _list(state.get("traces")) if isinstance(trace, Mapping)]
    relationship_traces = [
        trace for trace in all_traces
        if not trace.get("visualOnly")
        and (trace.get("nonConductiveRelationship") or trace.get("nonConductive"))
    ]
    traces = [
        trace for trace in all_traces
        if not trace.get("visualOnly")
        and not trace.get("nonConductiveRelationship")
        and not trace.get("nonConductive")
    ]
    relationship_source_keys = {
        _trace_source_key(trace) for trace in relationship_traces if _trace_source_key(trace)[0]
    }
    relationship_source_edge_ids = {key[0] for key in relationship_source_keys}
    source_nodes = [node for node in _list(graph.get("nodes")) if isinstance(node, Mapping)]
    source_edges = [edge for edge in _list(graph.get("edges")) if isinstance(edge, Mapping)]
    issues: List[Dict[str, Any]] = []

    for raw in _list(state.get("conversionIssues")):
        if not isinstance(raw, Mapping):
            continue
        issues.append(_issue(
            _text(raw.get("code")) or "SCHEMATIC.CONVERSION_REVIEW",
            _text(raw.get("severity")) or "verification",
            _text(raw.get("message")) or "The conversion reported an item requiring review.",
            subject_id=_text(raw.get("subjectId") or raw.get("subject_id")) or "conversion",
            subject_type=_text(raw.get("subjectType") or raw.get("subject_type")) or "connection",
            subject_label="Converted connection",
            focus=raw.get("focus") if isinstance(raw.get("focus"), Mapping) else None,
        ))

    for raw in _list(state.get("renderedRouteIssues")):
        if not isinstance(raw, Mapping):
            continue
        route_severity = _text(raw.get("severity")) or "structural_blockers"
        critical_route = (
            raw.get("criticalRoute") is True
            or raw.get("requiredRenderedRoute") is True
            or _text(raw.get("renderState")) == "critical_reroute_required"
        )
        if not critical_route and (raw.get("logicalConnectivityIntact") is True or raw.get("renderOnly") is True):
            route_severity = "verification"
        issues.append(_issue(
            _text(raw.get("code")) or "SCHEMATIC.RENDERED_ROUTE_INVALID",
            route_severity,
            _text(raw.get("message")) or "A logical connection could not be rendered as a valid endpoint-to-endpoint route.",
            subject_id=_text(raw.get("subjectId") or raw.get("subject_id")) or "rendered_route",
            subject_type=_text(raw.get("subjectType") or raw.get("subject_type")) or "net",
            subject_label=_text(raw.get("subjectLabel")) or "Rendered route",
            evidence=raw.get("evidence") if raw.get("evidence") is not None else [],
            focus=raw.get("focus") if isinstance(raw.get("focus"), Mapping) else None,
        ))

    # The frontend compiler compares the rendered editable state against the
    # canonical semantic plan before commit. Preserve those findings as
    # authoritative blockers in every later audit/review cycle instead of
    # allowing a logically different picture to be approved downstream.
    for raw in _list(state.get("renderedSemanticIssues")):
        if not isinstance(raw, Mapping):
            continue
        issues.append(_issue(
            _text(raw.get("code") or raw.get("rule_id")) or "SCHEMATIC.SEMANTIC_RENDER_MISMATCH",
            _text(raw.get("severity")) or "structural_blockers",
            _text(raw.get("message")) or "The rendered schematic does not match the canonical semantic netlist.",
            subject_id=_text(raw.get("subjectId") or raw.get("subject_id")) or "semantic_render",
            subject_type=_text(raw.get("subjectType") or raw.get("subject_type")) or "net",
            subject_label=_text(raw.get("subjectLabel")) or "Semantic render equivalence",
            evidence=raw.get("evidence") if raw.get("evidence") is not None else [],
            focus=raw.get("focus") if isinstance(raw.get("focus"), Mapping) else None,
        ))

    if not parts:
        issues.append(_issue(
            "SCHEMATIC.EMPTY",
            "structural_blockers",
            "The schematic contains no electrical symbols.",
        ))

    part_ids = [_text(part.get("id")) for part in parts]
    missing_part_ids = [index for index, part_id in enumerate(part_ids) if not part_id]
    if missing_part_ids:
        issues.append(_issue(
            "SCHEMATIC.PART_ID_MISSING",
            "structural_blockers",
            "One or more schematic symbols do not have stable IDs.",
            evidence={"indexes": missing_part_ids},
        ))
    duplicate_parts = sorted({part_id for part_id in part_ids if part_id and part_ids.count(part_id) > 1})
    for part_id in duplicate_parts:
        issues.append(_issue(
            "SCHEMATIC.PART_ID_DUPLICATE",
            "structural_blockers",
            f"Schematic symbol ID {part_id} is duplicated.",
            subject_id=part_id,
            subject_type="component",
            subject_label=part_id,
        ))

    pin_ids, pin_to_part = _part_pin_ids(parts)
    part_by_id = {_text(part.get("id")): part for part in parts if _text(part.get("id"))}
    pin_details: Dict[str, Mapping[str, Any]] = {}
    pins_by_part: MutableMapping[str, List[str]] = defaultdict(list)
    for part in parts:
        part_id = _text(part.get("id"))
        for index, raw_pin in enumerate(_list(part.get("pins"))):
            pin = raw_pin if isinstance(raw_pin, Mapping) else {"number": index + 1, "label": raw_pin}
            number = _text(pin.get("number")) or str(index + 1)
            pin_id = f"{part_id}-pin-{number}"
            pin_details[pin_id] = pin
            pins_by_part[part_id].append(pin_id)

    # Power symbols are electrical net anchors, not decoration. Every visual
    # GND/VCC symbol must be bound to a stable net and to an explicit local stub.
    all_trace_pin_ids: MutableMapping[str, List[Mapping[str, Any]]] = defaultdict(list)
    for trace in all_traces:
        for point in _trace_points(trace):
            pin_id = _text(point.get("pinId"))
            if pin_id:
                all_trace_pin_ids[pin_id].append(trace)
    for symbol in visual_power_parts:
        symbol_id = _text(symbol.get("id"))
        symbol_pin_id = f"{symbol_id}-pin-1" if symbol_id else ""
        net_id = _text(symbol.get("netId"))
        net_class = _text(symbol.get("netClass")).upper()
        symbol_type = _text(symbol.get("type")).lower()
        if not symbol_id or not net_id:
            issues.append(_issue(
                "SCHEMATIC.POWER_SYMBOL_NET_MISSING",
                "structural_blockers",
                "A rendered power symbol has no stable symbol ID or net assignment.",
                subject_id=symbol_id or "power_symbol",
                subject_type="component",
                subject_label=_text(symbol.get("label")) or symbol_type.upper(),
                focus={"kind": "component", "partId": symbol_id},
            ))
            continue
        if symbol_type == "gnd" and net_class != "GND":
            issues.append(_issue(
                "SCHEMATIC.GROUND_SYMBOL_CLASS_MISMATCH",
                "structural_blockers",
                f"Ground symbol {symbol_id} is assigned to {net_class or 'an unknown class'} instead of GND.",
                subject_id=symbol_id,
                subject_type="component",
                subject_label=_text(symbol.get("label")) or "GND",
                focus={"kind": "component", "partId": symbol_id, "netId": net_id},
            ))
        attached = [
            trace for trace in all_trace_pin_ids.get(symbol_pin_id, [])
            if _text(_trace_meta(trace).get("netId")) == net_id
            and (_trace_meta(trace).get("directNetLabelStub") or _trace_meta(trace).get("netLabelTrace"))
        ]
        if not attached:
            issues.append(_issue(
                "SCHEMATIC.POWER_SYMBOL_FLOATING",
                "structural_blockers",
                f"Power symbol {_text(symbol.get('label')) or symbol_id} is not connected to its assigned net {net_id} by a valid local stub.",
                subject_id=symbol_id,
                subject_type="component",
                subject_label=_text(symbol.get("label")) or symbol_type.upper(),
                focus={"kind": "component", "partId": symbol_id, "netId": net_id},
            ))

    architecture_node_to_parts: MutableMapping[str, set[str]] = defaultdict(set)
    for part in parts:
        part_id = _text(part.get("id"))
        architecture_node_ids = [
            _text(value)
            for value in _list(part.get("architectureNodeIds"))
            if _text(value)
        ]
        primary_node_id = _text(part.get("architectureNodeId"))
        if primary_node_id and primary_node_id not in architecture_node_ids:
            architecture_node_ids.append(primary_node_id)
        for architecture_node_id in architecture_node_ids:
            if architecture_node_id and part_id:
                architecture_node_to_parts[architecture_node_id].add(part_id)

    trace_endpoint_parts: Dict[int, Tuple[str, str]] = {}
    connected_pin_ids: set[str] = set()
    pin_nets: MutableMapping[str, set[str]] = defaultdict(set)
    net_trace_indexes: MutableMapping[str, List[int]] = defaultdict(list)
    mapped_source_edges: MutableMapping[Tuple[str, int], List[int]] = defaultdict(list)
    for key in relationship_source_keys:
        mapped_source_edges[key].append(-1)

    for index, trace in enumerate(traces):
        points = _trace_points(trace)
        meta = _trace_meta(trace)
        subject_id = _text(meta.get("sourceArchitectureEdgeId")) or f"trace_{index + 1}"
        pin_points = [point for point in points if _text(point.get("pinId"))]
        if len(pin_points) < 2:
            issues.append(_issue(
                "SCHEMATIC.TRACE_DANGLING",
                "structural_blockers",
                "A schematic trace does not terminate at two component pins.",
                subject_id=subject_id,
                subject_type="connection",
                subject_label=subject_id,
                focus={"kind": "trace", "traceIndex": index, "sourceArchitectureEdgeId": subject_id},
            ))
            continue

        start_pin = _text(pin_points[0].get("pinId"))
        end_pin = _text(pin_points[-1].get("pinId"))
        if start_pin == end_pin:
            issues.append(_issue(
                "SCHEMATIC.TRACE_SELF_LOOP",
                "structural_blockers",
                "A schematic trace begins and ends on the same pin.",
                subject_id=subject_id,
                subject_type="connection",
                subject_label=subject_id,
                focus={"kind": "trace", "traceIndex": index, "sourceArchitectureEdgeId": subject_id, "pinIds": [start_pin, end_pin]},
            ))
        missing = [pin_id for pin_id in (start_pin, end_pin) if pin_id not in pin_ids]
        if missing:
            issues.append(_issue(
                "SCHEMATIC.TRACE_ENDPOINT_MISSING",
                "structural_blockers",
                f"A schematic trace references missing pin endpoint(s): {', '.join(missing)}.",
                subject_id=subject_id,
                subject_type="connection",
                subject_label=subject_id,
                evidence={"missing_pin_ids": missing},
                focus={"kind": "trace", "traceIndex": index, "sourceArchitectureEdgeId": subject_id, "pinIds": [start_pin, end_pin]},
            ))
            continue

        start_part = pin_to_part[start_pin]
        end_part = pin_to_part[end_pin]
        connected_pin_ids.update((start_pin, end_pin))
        trace_endpoint_parts[index] = (start_part, end_part)
        net_id = _text(meta.get("netId"))
        if net_id:
            pin_nets[start_pin].add(net_id)
            pin_nets[end_pin].add(net_id)
            net_trace_indexes[net_id].append(index)
        elif state.get("generatedFromArchitecture"):
            issues.append(_issue(
                "SCHEMATIC.NET_ID_MISSING",
                "verification",
                "An automatically generated trace has no stable net identity, so later edits cannot be checked for accidental net merging.",
                subject_id=subject_id,
                subject_type="connection",
                subject_label=subject_id,
                focus={"kind": "trace", "traceIndex": index, "sourceArchitectureEdgeId": subject_id, "partIds": [start_part, end_part], "pinIds": [start_pin, end_pin], "netId": net_id},
            ))

        source_key = _trace_source_key(trace)
        if source_key[0]:
            mapped_source_edges[source_key].append(index)

        from_node = _text(meta.get("fromArchitectureNodeId"))
        to_node = _text(meta.get("toArchitectureNodeId"))
        if from_node and not (architecture_node_to_parts.get(from_node, set()) & {start_part, end_part}):
            issues.append(_issue(
                "SCHEMATIC.SOURCE_ENDPOINT_MISMATCH",
                "structural_blockers",
                "A converted trace no longer terminates on its source architecture component.",
                subject_id=subject_id,
                subject_type="connection",
                subject_label=subject_id,
                focus={"kind": "trace", "traceIndex": index, "sourceArchitectureEdgeId": subject_id, "partIds": [start_part, end_part], "pinIds": [start_pin, end_pin], "netId": net_id},
            ))
        if to_node and not (architecture_node_to_parts.get(to_node, set()) & {start_part, end_part}):
            issues.append(_issue(
                "SCHEMATIC.DESTINATION_ENDPOINT_MISMATCH",
                "structural_blockers",
                "A converted trace no longer terminates on its destination architecture component.",
                subject_id=subject_id,
                subject_type="connection",
                subject_label=subject_id,
                focus={"kind": "trace", "traceIndex": index, "sourceArchitectureEdgeId": subject_id, "partIds": [start_part, end_part], "pinIds": [start_pin, end_pin], "netId": net_id},
            ))

    terminal_groups = _physical_terminal_groups(pin_details, pin_to_part)
    directly_connected = set(connected_pin_ids)
    for pin_id, equivalents in terminal_groups.items():
        inherited_nets = set().union(*(pin_nets.get(alias, set()) for alias in equivalents))
        if equivalents & directly_connected:
            connected_pin_ids.add(pin_id)
        if inherited_nets:
            pin_nets[pin_id].update(inherited_nets)

    for pin_id, net_ids in pin_nets.items():
        if len(net_ids) > 1:
            issues.append(_issue(
                "SCHEMATIC.PIN_NET_CONFLICT",
                "structural_blockers",
                f"Pin {pin_id} is assigned to multiple distinct nets: {', '.join(sorted(net_ids))}.",
                subject_id=pin_id,
                subject_type="pin",
                subject_label=pin_id,
                focus={"kind": "pin", "pinId": pin_id, "partId": pin_to_part.get(pin_id), "netIds": sorted(net_ids)},
            ))

    labeled_pin_ids_by_net: MutableMapping[str, set[str]] = defaultdict(set)
    for trace in all_traces:
        meta = _trace_meta(trace)
        if not (meta.get("netLabelTrace") or meta.get("directNetLabelStub")):
            continue
        net_id = _text(meta.get("netId"))
        if not net_id:
            continue
        for point in _trace_points(trace):
            pin_id = _text(point.get("pinId"))
            # The visual label symbol itself is not a canonical endpoint. The
            # other endpoint is the real component terminal bound to the named
            # global net.
            if pin_id in pin_ids:
                labeled_pin_ids_by_net[net_id].add(pin_id)

    for net_id, indexes in net_trace_indexes.items():
        adjacency: MutableMapping[str, set[str]] = defaultdict(set)
        net_pins: set[str] = set()
        net_parts: set[str] = set()
        for index in indexes:
            trace = traces[index]
            pin_points = [_text(point.get("pinId")) for point in _trace_points(trace) if _text(point.get("pinId"))]
            if len(pin_points) < 2:
                continue
            a_pin, b_pin = pin_points[0], pin_points[-1]
            net_pins.update((a_pin, b_pin))
            net_parts.update((pin_to_part.get(a_pin, ""), pin_to_part.get(b_pin, "")))
            adjacency[a_pin].add(b_pin)
            adjacency[b_pin].add(a_pin)
        component_groups = _connected_component_sets(net_pins, adjacency) if len(net_pins) > 1 else []
        disconnected = len(component_groups) > 1
        labeled_pins = labeled_pin_ids_by_net.get(net_id, set())
        # A named global net legitimately appears as separate local wire groups.
        # It is electrically continuous when every disconnected group contains
        # at least one real pin attached to that same global label. Requiring
        # every pin in the group to be directly label-stubbed falsely reports
        # local decoupling and pull-up branches as disconnected.
        globally_labeled_groups = disconnected and all(group & labeled_pins for group in component_groups)
        if disconnected and not globally_labeled_groups:
            issues.append(_issue(
                "SCHEMATIC.NET_DISCONNECTED",
                "structural_blockers",
                f"Net {net_id} is represented by electrically disconnected pin groups.",
                subject_id=net_id,
                subject_type="net",
                subject_label=net_id,
                focus={"kind": "net", "netId": net_id, "traceIndexes": indexes, "partIds": sorted(part for part in net_parts if part)},
            ))

    if graph:
        expected_keys = {_source_edge_key(edge) for edge in source_edges if _text(edge.get("id"))}
        for key in sorted(expected_keys):
            matches = mapped_source_edges.get(key, [])
            if not matches:
                issues.append(_issue(
                    "SCHEMATIC.SOURCE_CONNECTION_MISSING",
                    "structural_blockers",
                    f"Architecture connection {key[0]} conductor {key[1] + 1} is not represented in the schematic.",
                    subject_id=f"{key[0]}:{key[1]}",
                    subject_type="connection",
                    subject_label=key[0],
                    focus={"kind": "trace", "sourceArchitectureEdgeId": key[0], "sourceConductorIndex": key[1]},
                ))
            elif len(matches) > 1:
                issues.append(_issue(
                    "SCHEMATIC.SOURCE_CONNECTION_DUPLICATED",
                    "verification",
                    f"Architecture connection {key[0]} conductor {key[1] + 1} maps to multiple schematic traces.",
                    subject_id=f"{key[0]}:{key[1]}",
                    subject_type="connection",
                    subject_label=key[0],
                    focus={"kind": "trace", "sourceArchitectureEdgeId": key[0], "sourceConductorIndex": key[1]},
                ))

        expected_node_ids = {_text(node.get("id")) for node in source_nodes if _text(node.get("id"))}
        for node_id in sorted(expected_node_ids):
            if not architecture_node_to_parts.get(node_id):
                issues.append(_issue(
                    "SCHEMATIC.SOURCE_COMPONENT_MISSING",
                    "structural_blockers",
                    f"Architecture component {node_id} is missing from the schematic.",
                    subject_id=node_id,
                    subject_type="component",
                    subject_label=node_id,
                    focus={"kind": "component", "architectureNodeId": node_id},
                ))

        incident = defaultdict(int)
        for edge in source_edges:
            if _text(edge.get("id")) in relationship_source_edge_ids:
                continue
            incident[_text(edge.get("from"))] += 1
            incident[_text(edge.get("to"))] += 1
        connected_parts = {part_id for endpoints in trace_endpoint_parts.values() for part_id in endpoints}
        for node_id, count in incident.items():
            part_ids_for_node = architecture_node_to_parts.get(node_id, set())
            if count and part_ids_for_node and not (part_ids_for_node & connected_parts):
                part_id = sorted(part_ids_for_node)[0]
                part = part_by_id.get(part_id, {})
                issues.append(_issue(
                    "SCHEMATIC.COMPONENT_ISOLATED",
                    "structural_blockers",
                    f"Converted component {_text(part.get('label') or node_id)} is electrically isolated even though the source architecture connects it.",
                    subject_id=part_id,
                    subject_type="component",
                    subject_label=_text(part.get("label") or node_id),
                    focus={"kind": "component", "partId": part_id, "architectureNodeId": node_id},
                ))

    # A source positive conductor without its return is never build-ready.
    # This catches battery-negative omissions even though batteries/passives are
    # otherwise excluded from load-side power-input checks.
    for part in parts:
        part_id = _text(part.get("id"))
        if not part_id or not _part_is_source_or_passive(part):
            continue
        part_text = " ".join(_text(part.get(key)) for key in ("type", "label", "name", "architectureType")).lower()
        if not re.search(r"\b(power source|battery|cell|supply|generator)\b", part_text):
            continue
        source_pins = pins_by_part.get(part_id, [])
        positive_pins = [pin_id for pin_id in source_pins if _pin_semantic_kind(pin_details.get(pin_id, {})) in {"positive", "positive_output", "positive_input"}]
        return_pins = [pin_id for pin_id in source_pins if _pin_semantic_kind(pin_details.get(pin_id, {})) == "return"]
        if any(pin_id in connected_pin_ids for pin_id in positive_pins) and return_pins and not any(pin_id in connected_pin_ids for pin_id in return_pins):
            issues.append(_issue(
                "SCHEMATIC.SOURCE_RETURN_UNCONNECTED",
                "structural_blockers",
                f"{_text(part.get('label') or part.get('name') or part_id)} supplies power but its negative/return terminal is not connected to a valid return path.",
                subject_id=part_id,
                subject_type="component",
                subject_label=_text(part.get("label") or part.get("name") or part_id),
                focus={"kind": "component", "partId": part_id, "pinIds": return_pins},
            ))

    # Electrical completeness and polarity checks are evaluated on explicit
    # schematic pins, independent of any product or project category.
    for part in parts:
        part_id = _text(part.get("id"))
        if not part_id or _part_is_source_or_passive(part):
            continue
        part_label = _text(part.get("label") or part.get("name") or part_id)
        part_pins = pins_by_part.get(part_id, [])
        positive_inputs = [
            pin_id for pin_id in part_pins
            if _pin_semantic_kind(pin_details.get(pin_id, {})) in {"positive_input", "positive"}
        ]
        returns = [
            pin_id for pin_id in part_pins
            if _pin_semantic_kind(pin_details.get(pin_id, {})) == "return"
        ]
        if part.get("generatedFromArchitecture"):
            positive_groups: MutableMapping[str, List[str]] = defaultdict(list)
            for pin_id in positive_inputs:
                positive_groups[_pin_rail_identity(pin_details.get(pin_id, {}))].append(pin_id)
            for rail, pin_group in positive_groups.items():
                if not any(pin_id in connected_pin_ids for pin_id in pin_group):
                    issues.append(_issue(
                        "SCHEMATIC.POWER_INPUT_UNCONNECTED",
                        "structural_blockers",
                        f"{part_label} has no connected {rail.lower()} supply endpoint.",
                        subject_id=pin_group[0],
                        subject_type="pin",
                        subject_label=part_label,
                        evidence={"equivalent_pin_ids": pin_group, "rail": rail},
                        focus={"kind": "pin", "pinId": pin_group[0], "pinIds": pin_group, "partId": part_id},
                    ))
            if returns and not any(pin_id in connected_pin_ids for pin_id in returns):
                if _part_is_reversible_motor(part, part_pins, pin_details) and _part_selection_is_unresolved(part):
                    issues.append(_issue(
                        "SCHEMATIC.MOTOR_ENCODER_RETURN_UNRESOLVED",
                        "verification",
                        f"{part_label} has a valid reversible motor-output pair, but its encoder supply/return cannot be finalized until the exact motor pinout is selected.",
                        subject_id=part_id,
                        subject_type="component",
                        subject_label=part_label,
                        evidence={
                            "unconnected_return_pin_ids": returns,
                            "reason": "exact_motor_selection_pending",
                        },
                        focus={"kind": "component", "partId": part_id, "pinIds": returns},
                    ))
                else:
                    issues.append(_issue(
                        "SCHEMATIC.RETURN_UNCONNECTED",
                        "structural_blockers",
                        f"{part_label} has no connected ground/return endpoint.",
                        subject_id=returns[0],
                        subject_type="pin",
                        subject_label=part_label,
                        evidence={"equivalent_pin_ids": returns},
                        focus={"kind": "pin", "pinId": returns[0], "pinIds": returns, "partId": part_id},
                    ))
        else:
            for pin_id in positive_inputs:
                if pin_id not in connected_pin_ids:
                    issues.append(_issue(
                        "SCHEMATIC.POWER_INPUT_UNCONNECTED",
                        "structural_blockers",
                        f"{part_label} has an explicit positive supply pin that is not connected.",
                        subject_id=pin_id,
                        subject_type="pin",
                        subject_label=part_label,
                        focus={"kind": "pin", "pinId": pin_id, "partId": part_id},
                    ))
            for pin_id in returns:
                if pin_id not in connected_pin_ids:
                    issues.append(_issue(
                        "SCHEMATIC.RETURN_UNCONNECTED",
                        "structural_blockers",
                        f"{part_label} has an explicit ground/return pin that is not connected.",
                        subject_id=pin_id,
                        subject_type="pin",
                        subject_label=part_label,
                        focus={"kind": "pin", "pinId": pin_id, "partId": part_id},
                    ))

    for pin_id, pin in pin_details.items():
        label = " ".join(
            _text(pin.get(key))
            for key in ("label", "name", "function")
            if _text(pin.get(key))
        )
        if _combined_power_pair(label):
            part_id = pin_to_part.get(pin_id, "")
            part = part_by_id.get(part_id, {})
            issues.append(_issue(
                "SCHEMATIC.COMBINED_POWER_RETURN_PIN",
                "structural_blockers",
                f"{_text(part.get('label') or part_id)} combines positive supply and return into one schematic pin. Split it into separate conductors.",
                subject_id=pin_id,
                subject_type="pin",
                subject_label=_text(part.get("label") or part_id),
                focus={"kind": "pin", "pinId": pin_id, "partId": part_id},
            ))

    for index, trace in enumerate(traces):
        meta = _trace_meta(trace)
        net_class = _text(meta.get("netClass")).upper()
        if (meta.get("wirelessLink") or meta.get("nonConductiveRelationship")) and net_class == "GND":
            issues.append(_issue(
                "SCHEMATIC.WIRELESS_CLASSIFIED_AS_GROUND",
                "structural_blockers",
                "A wireless relationship is classified as electrical ground. It must be a nonconductive RF relationship.",
                subject_id=_text(meta.get("netId")) or f"trace_{index + 1}",
                subject_type="net",
                subject_label=_text(meta.get("label")) or "Wireless relationship",
                focus={"kind": "net", "netId": _text(meta.get("netId")), "traceIndex": index},
            ))
        pin_points = [_text(point.get("pinId")) for point in _trace_points(trace) if _text(point.get("pinId"))]
        for pin_id in pin_points[:1] + pin_points[-1:]:
            kind = _pin_semantic_kind(pin_details.get(pin_id, {}))
            conflict = (
                (net_class == "GND" and kind in {"positive", "positive_input", "positive_output"})
                or (_is_power_net_class(net_class) and kind == "return")
            )
            if conflict:
                issues.append(_issue(
                    "SCHEMATIC.POWER_RETURN_POLARITY_CONFLICT",
                    "structural_blockers",
                    f"Net {net_class or _text(meta.get('netId'))} is connected to a pin with incompatible power/return semantics.",
                    subject_id=_text(meta.get("sourceArchitectureEdgeId")) or f"trace_{index + 1}",
                    subject_type="connection",
                    subject_label=_text(meta.get("label")) or net_class or "Power connection",
                    focus={"kind": "trace", "traceIndex": index, "netId": _text(meta.get("netId")), "pinIds": pin_points},
                ))

    expected_instances: MutableMapping[str, int] = defaultdict(lambda: 1)
    for part in parts:
        architecture_node_ids = [
            _text(value)
            for value in _list(part.get("architectureNodeIds"))
            if _text(value)
        ]
        primary_node_id = _text(part.get("architectureNodeId"))
        if primary_node_id and primary_node_id not in architecture_node_ids:
            architecture_node_ids.append(primary_node_id)
        if not _part_requires_expanded_instances(part):
            continue
        for architecture_node_id in architecture_node_ids:
            expected_instances[architecture_node_id] = max(
                expected_instances[architecture_node_id],
                int(part.get("architectureQuantity") or 1),
            )
    for architecture_node_id, quantity in expected_instances.items():
        if quantity <= 1:
            continue
        actual = len(architecture_node_to_parts.get(architecture_node_id, set()))
        if actual < quantity:
            issues.append(_issue(
                "SCHEMATIC.REPEATED_COMPONENT_NOT_EXPANDED",
                "structural_blockers",
                f"Architecture component {architecture_node_id} represents {quantity} physical instances but only {actual} schematic symbol(s) exist.",
                subject_id=architecture_node_id,
                subject_type="component",
                subject_label=architecture_node_id,
                evidence={"expected_instances": quantity, "actual_instances": actual},
                focus={"kind": "component", "architectureNodeId": architecture_node_id},
            ))

    support_analysis = infer_support_requirements(state)
    support_requirements = [
        requirement
        for requirement in _list(support_analysis.get("requirements"))
        if isinstance(requirement, Mapping)
    ]
    for requirement in support_requirements:
        requirement_id = _text(requirement.get("id")) or "SCHEMATIC.SUPPORT_REQUIRED"
        target_part_id = _text(requirement.get("targetPartId"))
        target_label = _text(requirement.get("targetPartLabel")) or target_part_id or "Schematic component"
        kind = _text(requirement.get("kind")) or "support component"
        issues.append(_issue(
            "SCHEMATIC.SUPPORT_REQUIRED",
            "verification",
            f"Add the inferred {kind} network for {target_label}. { _text(requirement.get('reason')) }",
            subject_id=requirement_id,
            subject_type="component",
            subject_label=target_label,
            evidence=requirement,
            focus={
                "kind": "component",
                "partId": target_part_id,
                "supportRequirementId": requirement_id,
            },
        ))

    support_decisions = [
        decision
        for decision in _list(support_analysis.get("decisions"))
        if isinstance(decision, Mapping)
    ]
    for decision in support_decisions:
        status_value = _text(decision.get("status"))
        severity = "verification" if status_value == "unresolved_missing_evidence" else "information"
        issues.append(_issue(
            "SCHEMATIC.SUPPORT_DECISION",
            severity,
            _text(decision.get("reason")) or "The support-network decision is recorded for this schematic.",
            subject_id=f"support_decision:{_text(decision.get('kind'))}:{status_value}",
            subject_type="support_decision",
            subject_label=f"{_text(decision.get('kind')).title()} support: {status_value.replace('_', ' ')}",
            evidence=decision,
        ))

    for raw in support_value_review_issues(state):
        issues.append(_issue(
            _text(raw.get("code")) or "SCHEMATIC.SUPPORT_VALUE_VERIFY",
            _text(raw.get("severity")) or "verification",
            _text(raw.get("message")) or "Confirm the generated support-network value.",
            subject_id=_text(raw.get("subject_id")) or "generated_support",
            subject_type=_text(raw.get("subject_type")) or "component",
            subject_label=_text(raw.get("subject_label")) or "Generated support",
            focus=raw.get("focus") if isinstance(raw.get("focus"), Mapping) else None,
        ))

    # Stable deduplication keeps architecture and schematic UI predictable.
    deduped: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in issues:
        key = _text(item.get("dedupeKey"))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)

    counts = {
        "structural_blockers": sum(1 for item in deduped if item["severity"] == "structural_blockers"),
        "verification": sum(1 for item in deduped if item["severity"] == "verification"),
        "advisory": sum(1 for item in deduped if item["severity"] == "advisory"),
        "information": sum(1 for item in deduped if item["severity"] == "information"),
    }
    if counts["structural_blockers"]:
        status = "needs_structural_fix"
        description = "The schematic conversion lost or conflicted with required electrical topology."
    elif counts["verification"]:
        status = "needs_verification"
        description = "The schematic topology is complete, with conversion details that still need review."
    else:
        status = "structurally_complete"
        description = "The schematic preserves the converted component, connection, endpoint, and net topology."

    return {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "description": description,
        "counts": counts,
        "issues": deduped,
        "support_requirements": support_requirements,
        "support_decisions": support_decisions,
        "support_counts": support_analysis.get("counts") or {},
        "stats": {
            "component_count": len(parts),
            "trace_count": len(traces),
            "net_count": len(net_trace_indexes),
            "source_component_count": len(source_nodes),
            "source_connection_count": len(source_edges),
            "mapped_source_connection_count": len(mapped_source_edges),
        },
    }


def log_schematic_wiring(
    schematic_state: Mapping[str, Any] | None,
    result: Mapping[str, Any] | None,
    *,
    request_id: str = "",
) -> None:
    """Print a deterministic, troubleshooting-friendly wiring snapshot."""
    enabled = os.getenv("SCHEMATIC_LOG_WIRING", "0").strip().lower() not in {"0", "false", "no", "off"}
    if not enabled:
        return
    state = schematic_state if isinstance(schematic_state, Mapping) else {}
    parts = [
        part for part in _list(state.get("schematicParts"))
        if isinstance(part, Mapping) and not part.get("visualOnly")
    ]
    traces = [
        trace for trace in _list(state.get("traces"))
        if not (
            isinstance(trace, Mapping)
            and (
                trace.get("visualOnly")
                or trace.get("nonConductiveRelationship")
                or trace.get("nonConductive")
            )
        )
    ]
    part_labels = {_text(part.get("id")): _text(part.get("label") or part.get("name") or part.get("id")) for part in parts}
    pin_labels: Dict[str, str] = {}
    pin_parts: Dict[str, str] = {}
    for part in parts:
        part_id = _text(part.get("id"))
        for index, raw_pin in enumerate(_list(part.get("pins"))):
            pin = raw_pin if isinstance(raw_pin, Mapping) else {"number": index + 1, "label": raw_pin}
            number = _text(pin.get("number")) or str(index + 1)
            pin_id = f"{part_id}-pin-{number}"
            pin_labels[pin_id] = _text(pin.get("label") or pin.get("name") or pin.get("function") or number)
            pin_parts[pin_id] = part_id

    rid = request_id or f"schematic_{int(time.time() * 1000)}"
    counts = (result or {}).get("counts") if isinstance(result, Mapping) else {}
    support_requirements = (result or {}).get("support_requirements") if isinstance(result, Mapping) else []
    print(
        f"[maverick schematic {rid}] parts={len(parts)} traces={len(traces)} "
        f"nets={len({_text(_trace_meta(trace).get('netId')) for trace in traces if _text(_trace_meta(trace).get('netId'))})} "
        f"blockers={int((counts or {}).get('structural_blockers') or 0)} "
        f"verification={int((counts or {}).get('verification') or 0)} "
        f"support_pending={len(_list(support_requirements))}",
        flush=True,
    )
    for index, trace in enumerate(traces):
        start_pin, end_pin = "", ""
        pin_points = [_text(point.get("pinId")) for point in _trace_points(trace) if _text(point.get("pinId"))]
        if pin_points:
            start_pin = pin_points[0]
            end_pin = pin_points[-1]
        meta = _trace_meta(trace)
        start_part = pin_parts.get(start_pin, "?")
        end_part = pin_parts.get(end_pin, "?")
        start_label = f"{part_labels.get(start_part, start_part)}:{pin_labels.get(start_pin, start_pin or '?')}"
        end_label = f"{part_labels.get(end_part, end_part)}:{pin_labels.get(end_pin, end_pin or '?')}"
        print(
            f"[maverick schematic {rid}] wire {index + 1:03d} "
            f"net={_text(meta.get('netId')) or '-'} class={_text(meta.get('netClass')) or '-'} "
            f"{start_label} -> {end_label} "
            f"label={_text(meta.get('label')) or '-'} "
            f"source={_text(meta.get('sourceArchitectureEdgeId')) or _text(meta.get('supportRequirementId')) or 'manual'}",
            flush=True,
        )
    for requirement in _list(support_requirements):
        if not isinstance(requirement, Mapping):
            continue
        print(
            f"[maverick schematic {rid}] support pending "
            f"kind={_text(requirement.get('kind'))} id={_text(requirement.get('id'))} "
            f"target={_text(requirement.get('targetPartLabel') or requirement.get('targetPartId'))} "
            f"value={_text(requirement.get('label'))}",
            flush=True,
        )
    for issue in _list((result or {}).get("issues") if isinstance(result, Mapping) else []):
        if not isinstance(issue, Mapping):
            continue
        print(
            f"[maverick schematic {rid}] issue severity={_text(issue.get('severity'))} "
            f"code={_text(issue.get('code'))} subject={_text(issue.get('subjectLabel') or issue.get('subject_id'))} "
            f"message={_text(issue.get('message'))}",
            flush=True,
        )
