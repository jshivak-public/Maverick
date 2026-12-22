"""Semantic-netlist-to-schematic projection and independent integrity review.

Architecture owns logical topology only. Electrical Realization owns exact
parts, evidence-backed physical terminals, CircuitBlock implementation topology,
and the canonical SemanticNetlist. This module projects that connectivity for
rendering and may diagnose integrity problems, but it may not create, merge,
repair, or restore physical nets from architecture edges.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
import re
import time
import uuid
from typing import Any, Dict, List, Mapping, MutableMapping, Sequence, Tuple

from llm import parse_json_from_llm
import schematic_generation as sg
from schematic_review import compact_electrical_review_payload, review_payload_diagnostics, build_recovery_plan

COMPILER_VERSION = "2.0"
MAX_REVIEW_CYCLES = 3

LOCAL_PARALLEL_SUPPORT_KINDS = {
    "decoupling",
    "bulk_capacitor",
    "bypass",
    "filter_capacitor",
    "flyback_diode",
    "tvs",
    "snubber",
    "pullup",
    "pulldown",
    "termination",
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _stable_id(prefix: str, *values: Any) -> str:
    basis = ":".join(_text(value) for value in values if _text(value))
    return f"{prefix}_{hashlib.sha1(basis.encode('utf-8')).hexdigest()[:12]}"




def _pin_role(value: Any) -> str:
    raw = _text(value).upper().replace(" ", "").replace("_", "")
    if not raw:
        return ""
    # Differential data conductor names end in +/- but are not supply rails.
    # In particular USB D- was previously promoted to GND, causing the compiler
    # reviewer to reject a valid host/device cable and visually draw data as a
    # return conductor.
    if re.search(r"(?:USB)?D[+-]$", raw) or re.search(r"(?:DP|DM|DPLUS|DMINUS)$", raw):
        return "signal"
    if raw in {"-", "GND", "GROUND", "RETURN", "RET", "0V", "VSS", "NEG", "NEGATIVE", "COMMON", "COM"}:
        return "return"
    if raw in {
        "B-", "BAT-", "BATT-", "VBAT-", "BT-", "BT2-", "BT2.0-",
        "VIN-", "VOUT-", "DC-", "XT60-", "PACK-", "IN-", "OUT-",
        "INPUT-", "OUTPUT-", "PWR-", "POWER-", "SUPPLY-",
    }:
        return "return"
    if raw in {"+", "VCC", "VDD", "VBAT", "VIN", "VOUT", "5V", "3V3", "9V", "12V", "24V", "POS", "POSITIVE"}:
        return "positive"
    if raw in {
        "B+", "BAT+", "BATT+", "VBAT+", "BT+", "BT2+", "BT2.0+",
        "VIN+", "VOUT+", "DC+", "XT60+", "PACK+", "IN+", "OUT+",
        "INPUT+", "OUTPUT+", "PWR+", "POWER+", "SUPPLY+",
    }:
        return "positive"
    if re.fullmatch(r"(?:1V8|2V5|3V3|5V|9V|12V|18V|24V|28V|48V)(?:OUT|IN)?", raw):
        return "positive"
    return sg._pin_semantic_role(value)

def _pin_aliases(pin: Mapping[str, Any]) -> set[str]:
    values = [
        pin.get("number"),
        pin.get("label"),
        pin.get("name"),
        pin.get("function"),
        *_list(pin.get("aliases")),
    ]
    return {sg._token(value) for value in values if sg._token(value)}


def _return_pins(part: Mapping[str, Any]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for raw_pin in _list(part.get("pins")):
        if not isinstance(raw_pin, Mapping):
            continue
        label = raw_pin.get("label") or raw_pin.get("name") or raw_pin.get("number")
        if _pin_role(label) == "return":
            result.append(dict(raw_pin))
    return result


def _preferred_return_pin(part: Mapping[str, Any]) -> Dict[str, Any] | None:
    pins = _return_pins(part)
    if len(pins) == 1:
        return pins[0]
    preferred = [
        pin for pin in pins
        if any(_pin_role(value) == "return" for value in _list(pin.get("preferred_aliases")))
    ]
    return preferred[0] if len(preferred) == 1 else None


def _positive_pins(part: Mapping[str, Any]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for raw_pin in _list(part.get("pins")):
        if not isinstance(raw_pin, Mapping):
            continue
        label = raw_pin.get("label") or raw_pin.get("name") or raw_pin.get("number")
        if _pin_role(label) == "positive":
            result.append(dict(raw_pin))
    return result


def _pin_endpoint(part_id: str, pin: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "part_id": part_id,
        "pin": _text(pin.get("label") or pin.get("name") or pin.get("number")),
        "pin_number": _text(pin.get("number") or pin.get("label") or pin.get("name")),
    }


def _endpoint_key(endpoint: Mapping[str, Any]) -> str:
    return f"{_text(endpoint.get('part_id'))}:{_text(endpoint.get('pin_number') or endpoint.get('pin'))}"


def _part_source_id(part: Mapping[str, Any]) -> str:
    values = [_text(value) for value in _list(part.get("source_component_ids")) if _text(value)]
    return values[0] if len(values) == 1 else ""


def _part_text(part: Mapping[str, Any]) -> str:
    return " ".join(
        _text(part.get(key))
        for key in (
            "label",
            "role",
            "value",
            "symbol_type",
            "source_component_type",
            "source_component_layer",
        )
    ).lower()


def _series_power_component(part: Mapping[str, Any]) -> bool:
    """Return whether a part is expected to pass one protected rail through.

    A fuse, breaker, contactor, or disconnect is not a branch/load.  It is a
    two-terminal series element and must therefore have one connected input and
    one connected output on distinct physical terminals.  This distinction is
    intentionally based on the selected component identity/role rather than on
    pin names such as IN/OUT, which are often incomplete in architecture data.
    """
    text = _part_text(part)
    return bool(re.search(
        r"\b(?:fuse|fuse holder|breaker|circuit breaker|disconnect|battery switch|"
        r"emergency.?stop|e.?stop|contactor|series switch|power isolation switch)\b",
        text,
    ))


def _source_like_part(part: Mapping[str, Any]) -> bool:
    text = _part_text(part)
    return bool(re.search(r"\b(?:battery|cell pack|power source|energy source|bench supply|adapter)\b", text))


def _power_distribution_part(part: Mapping[str, Any]) -> bool:
    return bool(re.search(
        r"\b(?:power distribution|fused distribution|distribution block|ground bus|negative bus|regulator|buck converter|buck regulator)\b",
        _part_text(part),
    ))


def _local_parallel_support_part(part: Mapping[str, Any]) -> bool:
    """Return whether a part only makes sense beside a target circuit.

    These components must remain visibly wired to the device they protect or
    bias.  Treating them as anonymous members of a global rail produces a
    logically connected but misleading schematic (for example an ESC bulk
    capacitor drawn in a corner with standalone VCC/GND symbols).
    """
    source_kind = _text(part.get("source_kind")).lower()
    support_kind = _text(part.get("support_kind")).lower()
    symbol_type = _text(part.get("symbol_type")).lower()
    text = _part_text(part)
    if source_kind == "ai_support_network" and support_kind in LOCAL_PARALLEL_SUPPORT_KINDS:
        return True
    if symbol_type == "capacitor" or re.search(r"\b(?:capacitor|decoupling|bypass|bulk capacitance)\b", text):
        return True
    if re.search(r"\b(?:flyback diode|freewheel diode|tvs|transient suppressor|snubber|pull[- ]?up|pull[- ]?down|termination resistor)\b", text):
        return True
    return False


def _target_token_score(support: Mapping[str, Any], candidate: Mapping[str, Any]) -> int:
    support_text = _part_text(support)
    candidate_text = " ".join(
        _text(candidate.get(key))
        for key in ("id", "label", "role", "source_component_type", "source_component_layer")
    ).lower()
    score = 0
    tokens = {
        token
        for token in re.split(r"[^a-z0-9]+", candidate_text)
        if len(token) >= 3 and token not in {"module", "board", "component", "power", "source"}
    }
    for token in tokens:
        if re.search(rf"\b{re.escape(token)}\b", support_text):
            score += 60
    if _source_like_part(candidate):
        score -= 100
    if _active_power_consumer(candidate):
        score += 30
    if _power_distribution_part(candidate):
        score += 25
    if re.search(r"\b(?:esc|motor driver|h[- ]?bridge|regulator|converter|controller|mcu|processor|transceiver)\b", candidate_text):
        score += 25
    if re.search(r"\b(?:esc|motor driver)\b", support_text) and re.search(r"\b(?:esc|motor driver)\b", candidate_text):
        score += 90
    return score


def annotate_local_support_topology(plan: MutableMapping[str, Any], architecture: Mapping[str, Any]) -> None:
    """Attach render/placement semantics for local electrical support parts.

    The semantic netlist remains authoritative.  ``render_segments`` only says
    which same-net endpoints should be drawn next to each other so the picture
    truthfully communicates the circuit's intent.
    """
    parts = [part for part in _list(plan.get("parts")) if isinstance(part, MutableMapping)]
    nets = [net for net in _list(plan.get("nets")) if isinstance(net, MutableMapping)]
    parts_by_id = {_text(part.get("id")): part for part in parts if _text(part.get("id"))}
    nets_by_part: Dict[str, List[MutableMapping[str, Any]]] = {}
    for net in nets:
        for endpoint in _list(net.get("endpoints")):
            if not isinstance(endpoint, Mapping):
                continue
            part_id = _text(endpoint.get("part_id"))
            if part_id:
                nets_by_part.setdefault(part_id, []).append(net)

    annotated: List[Dict[str, Any]] = []
    for support in sorted(parts, key=lambda item: _text(item.get("id"))):
        support_id = _text(support.get("id"))
        if not support_id or not _local_parallel_support_part(support):
            continue
        support_nets = nets_by_part.get(support_id, [])
        if len(support_nets) < 2:
            continue

        shared_counts: Dict[str, int] = {}
        for net in support_nets:
            for endpoint in _list(net.get("endpoints")):
                if not isinstance(endpoint, Mapping):
                    continue
                part_id = _text(endpoint.get("part_id"))
                if part_id and part_id != support_id:
                    shared_counts[part_id] = shared_counts.get(part_id, 0) + 1
        if not shared_counts:
            continue

        ranked: List[Tuple[int, int, str]] = []
        for candidate_id, shared_count in shared_counts.items():
            candidate = parts_by_id.get(candidate_id)
            if not candidate or _local_parallel_support_part(candidate):
                continue
            ranked.append((shared_count, _target_token_score(support, candidate), candidate_id))
        ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))
        if not ranked:
            continue
        shared_count, target_score, target_id = ranked[0]
        # A local parallel device should share both of its rails with the target.
        if shared_count < min(2, len(support_nets)):
            continue

        target_pin_ids: List[str] = []
        support_pin_ids: List[str] = []
        local_net_ids: List[str] = []
        rendered_segment_count = 0
        for net in support_nets:
            support_endpoint = next((
                endpoint for endpoint in _list(net.get("endpoints"))
                if isinstance(endpoint, Mapping) and _text(endpoint.get("part_id")) == support_id
            ), None)
            target_endpoint = next((
                endpoint for endpoint in _list(net.get("endpoints"))
                if isinstance(endpoint, Mapping) and _text(endpoint.get("part_id")) == target_id
            ), None)
            if not isinstance(support_endpoint, Mapping) or not isinstance(target_endpoint, Mapping):
                continue
            support_pin = _text(support_endpoint.get("pin_number") or support_endpoint.get("pin"))
            target_pin = _text(target_endpoint.get("pin_number") or target_endpoint.get("pin"))
            if not support_pin or not target_pin:
                continue
            net_id = _text(net.get("id"))
            segment_id = _stable_id("render_local_support", support_id, target_id, net_id, support_pin, target_pin)
            render_segments = [
                dict(item) for item in _list(net.get("render_segments"))
                if isinstance(item, Mapping)
            ]
            if not any(_text(item.get("id")) == segment_id for item in render_segments):
                render_segments.append({
                    "id": segment_id,
                    "support_part_id": support_id,
                    "target_part_id": target_id,
                    "from_part_id": support_id,
                    "from_pin": _text(support_endpoint.get("pin")) or support_pin,
                    "from_pin_number": support_pin,
                    "to_part_id": target_id,
                    "to_pin": _text(target_endpoint.get("pin")) or target_pin,
                    "to_pin_number": target_pin,
                    "render_policy": "explicit_wire",
                    "topology_role": "local_parallel_support",
                    "required_rendered_route": True,
                })
                net["render_segments"] = render_segments
            support_pin_ids.append(support_pin)
            target_pin_ids.append(target_pin)
            local_net_ids.append(net_id)
            rendered_segment_count += 1

        if rendered_segment_count < 2:
            continue
        support["topology_role"] = "local_parallel_support"
        support["render_policy"] = "explicit_wire"
        support["target_part_id"] = target_id
        support["target_pin_ids"] = list(dict.fromkeys(target_pin_ids))
        support["support_pin_ids"] = list(dict.fromkeys(support_pin_ids))
        support["local_support_net_ids"] = list(dict.fromkeys(local_net_ids))
        support["placement_constraints"] = {
            "adjacent_to": target_id,
            "near_pins": list(dict.fromkeys(target_pin_ids)),
            "maximum_distance_grid": 10,
            "preferred_side": "left",
            "orientation": "vertical",
            "keep_connection_short": True,
        }
        annotated.append({
            "support_part_id": support_id,
            "target_part_id": target_id,
            "shared_net_count": shared_count,
            "target_score": target_score,
            "net_ids": list(dict.fromkeys(local_net_ids)),
        })

    if annotated:
        diagnostics = _dict(plan.get("diagnostics"))
        diagnostics["local_support_topology"] = annotated
        plan["diagnostics"] = diagnostics


def _source_to_parts(plan: Mapping[str, Any]) -> Dict[str, List[str]]:
    result: Dict[str, List[str]] = {}
    for part in _list(plan.get("parts")):
        if not isinstance(part, Mapping):
            continue
        for source_id in _list(part.get("source_component_ids")):
            if _text(source_id):
                result.setdefault(_text(source_id), []).append(_text(part.get("id")))
    return result


def _net_return_like(net: Mapping[str, Any]) -> bool:
    net_class = _text(net.get("net_class")).upper()
    label = _text(net.get("label")).lower()
    return net_class in {"GND", "GROUND", "RETURN"} or bool(
        re.search(r"(?:^|[_ .-])(?:gnd|ground|0v|return)(?:$|[_ .-])", label)
    )


def _net_has_endpoint(net: Mapping[str, Any], part_id: str, pin: Mapping[str, Any] | None = None) -> bool:
    aliases = _pin_aliases(pin or {}) if pin else set()
    for endpoint in _list(net.get("endpoints")):
        if not isinstance(endpoint, Mapping) or _text(endpoint.get("part_id")) != part_id:
            continue
        if not aliases:
            return True
        token = sg._token(endpoint.get("pin") or endpoint.get("pin_number"))
        if token in aliases:
            return True
    return False


def _active_power_consumer(part: Mapping[str, Any]) -> bool:
    text = " ".join(
        _text(part.get(key))
        for key in ("label", "role", "source_component_type", "source_component_layer", "symbol_type")
    ).lower()
    if re.search(r"\b(?:battery|cell supply|power source|passive|capacitor|resistor|inductor|diode|connector)\b", text):
        return False
    if re.search(r"\b(?:brushless motor|brushed motor|motor phases?|mechanical)\b", text):
        return False
    return bool(re.search(
        r"\b(?:controller|computer|processor|mcu|microcontroller|board|sensor|camera|receiver|transmitter|vtx|display|monitor|driver|module|buzzer|beeper|servo|actuator)\b",
        text,
    ))


def _connection_positive_at_target(connection: Mapping[str, Any], target_part: Mapping[str, Any]) -> bool:
    target_pin = sg._resolve_pin(target_part, connection.get("to_pin") or connection.get("to_interface"))
    if target_pin and _pin_role(target_pin.get("label") or target_pin.get("number")) == "positive":
        return True
    label = " ".join(_text(connection.get(key)) for key in ("label", "interface", "wire", "description"))
    kind = _text(connection.get("kind") or connection.get("wire_kind")).lower()
    return kind in {"power", "resource"} and bool(
        re.search(r"\b(?:vbat|vcc|vdd|vin|5v|3v3|9v|12v|24v|positive|power)\b", label, flags=re.IGNORECASE)
    ) and not bool(re.search(r"\b(?:gnd|ground|return|negative|minus)\b", label, flags=re.IGNORECASE))


def _connected_endpoint_keys(plan: Mapping[str, Any]) -> set[str]:
    return {
        _endpoint_key(endpoint)
        for net in _list(plan.get("nets"))
        if isinstance(net, Mapping)
        for endpoint in _list(net.get("endpoints"))
        if isinstance(endpoint, Mapping)
    }


def _return_net_for_part(plan: Mapping[str, Any], part_id: str) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    part = next((item for item in _list(plan.get("parts")) if isinstance(item, Mapping) and _text(item.get("id")) == part_id), None)
    returns = _return_pins(part or {})
    for net in _list(plan.get("nets")):
        if not isinstance(net, Mapping) or not _net_return_like(net):
            continue
        if any(_net_has_endpoint(net, part_id, pin) for pin in returns):
            candidates.append(dict(net))
    return candidates


def _promote_explicit_return_nets(plan: MutableMapping[str, Any]) -> None:
    """Deprecated no-op: SemanticNet owns net class and return semantics."""
    diagnostics = _dict(plan.get("diagnostics"))
    diagnostics["compiler_return_reclassification_disabled"] = True
    plan["diagnostics"] = diagnostics
    return None

def _generic_signal_role(value: Any) -> str:
    token = sg._token(value).upper()
    for role in _GENERIC_SIGNAL_PIN_TOKENS:
        if token == role or token.endswith(f"_{role}") or token.startswith(f"{role}_"):
            return role
    return ""


def _physical_signal_pin_score(endpoint: Mapping[str, Any]) -> Tuple[int, str]:
    pin_number = _text(endpoint.get("pin_number"))
    pin = _text(endpoint.get("pin"))
    value = pin_number or pin
    compact = value.upper().replace(" ", "")
    score = 0
    if re.fullmatch(r"P[A-K]\d+", compact):
        score += 100
    elif re.fullmatch(r"GPIO\d+", compact):
        score += 95
    elif re.fullmatch(r"(?:J|H)\d+-\d+", compact):
        score += 90
    elif re.search(r"\d", compact):
        score += 45
    if _generic_signal_role(value):
        score -= 40
    return score, compact


def collapse_redundant_signal_endpoints(plan: MutableMapping[str, Any]) -> List[Dict[str, Any]]:
    """Deprecated no-op: endpoint identity is owned by SemanticNetlist.

    A renderer/compiler may not collapse logical aliases into a guessed physical
    endpoint. If duplicate or conflicting endpoints exist, Electrical
    Realization must resolve them before the netlist becomes canonical.
    """
    diagnostics = _dict(plan.get("diagnostics"))
    diagnostics["compiler_endpoint_collapse_disabled"] = True
    plan["diagnostics"] = diagnostics
    return []

def _series_terminal_groups(part: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Return explicit pass-through terminal groups for known series devices."""
    text = _part_text(part)
    pins = [pin for pin in _list(part.get("pins")) if isinstance(pin, Mapping)]

    def find(patterns: Sequence[str]) -> List[Dict[str, Any]]:
        output = []
        for pin in pins:
            label = " ".join(_text(pin.get(key)) for key in ("number", "label", "name", "function")).lower()
            if any(re.search(pattern, label, flags=re.IGNORECASE) for pattern in patterns):
                output.append(dict(pin))
        return output

    groups: List[Dict[str, Any]] = []
    if re.search(r"\b(?:fuse|breaker|circuit breaker)\b", text):
        inputs = find([r"\bin\b", r"input", r"line", r"battery", r"^a$"])
        outputs = find([r"\bout\b", r"output", r"load", r"^b$"])
        if inputs and outputs:
            groups.append({"id": "main", "input": inputs[0], "output": outputs[0], "kind": "main_power"})
    elif re.search(
        r"\bcontactor\b",
        " ".join(_text(part.get(key)) for key in ("label", "value", "symbol_type")).lower(),
    ):
        inputs = find([r"(?:^|\s)b\+(?:\s|$)", r"bat(?:tery)?\+", r"line\+", r"main.*in"])
        outputs = find([r"(?:^|\s)load\+(?:\s|$)", r"main.*out", r"switched.*out"])
        if inputs and outputs:
            groups.append({"id": "main", "input": inputs[0], "output": outputs[0], "kind": "main_power"})
        coil_pos = find([r"coil\+"])
        coil_neg = find([r"coil-"])
        if coil_pos and coil_neg:
            groups.append({"id": "coil", "input": coil_pos[0], "output": coil_neg[0], "kind": "coil"})
    elif re.search(r"\b(?:emergency.?stop|e.?stop|disconnect|battery switch|isolation switch|series switch)\b", text):
        inputs = find([r"\bcom\d*\b", r"common", r"bat.*in", r"line.*in", r"\bin\b"])
        outputs = find([r"\bnc\d*\b", r"sw.*out", r"load.*out", r"\bout\b"])
        if inputs and outputs:
            terminal_text = " ".join(
                " ".join(_text(pin.get(key)) for key in ("label", "name", "function"))
                for pin in (inputs[0], outputs[0])
            ).lower()
            high_current_series = bool(re.search(
                r"(?:bat(?:tery)?|vbat|line|load|sw(?:itched)?).*(?:in|out|\+)|(?:in|out).*(?:bat(?:tery)?|vbat|line|load|sw(?:itched)?|\+)",
                terminal_text,
            ))
            groups.append({
                "id": "contact",
                "input": inputs[0],
                "output": outputs[0],
                "kind": "main_power" if high_current_series else "control_series",
            })
    return groups


def _connection_matches_terminal(
    connection: Mapping[str, Any],
    component_id: str,
    pin: Mapping[str, Any],
    side: str,
) -> bool:
    if _text(connection.get(side)) != component_id:
        return False
    requested = connection.get(f"{side}_pin") or connection.get(f"{side}_interface")
    token = sg._token(requested)
    return bool(token and token in _pin_aliases(pin))


def _main_power_connection(connection: Mapping[str, Any]) -> bool:
    text = " ".join(_text(connection.get(key)) for key in ("label", "interface", "wire", "description", "kind", "wire_kind")).lower()
    if re.search(r"\b(?:coil|enable|control|signal|gpio|uart|i2c|pwm|dir)\b", text):
        return False
    return not bool(re.search(r"\b(?:gnd|ground|return|negative)\b", text))


def annotate_power_topology(plan: MutableMapping[str, Any], architecture: Mapping[str, Any]) -> None:
    """Deprecated no-op: architecture edges cannot annotate physical topology.

    Dependency phase/order and power semantics are emitted by the canonical
    SemanticNetlist. Geometry-only renderers may derive layout from those fields.
    """
    diagnostics = _dict(plan.get("diagnostics"))
    diagnostics["compiler_architecture_power_annotation_disabled"] = True
    plan["diagnostics"] = diagnostics
    return None

def _refresh_diagnostics(plan: MutableMapping[str, Any]) -> None:
    diagnostics = _dict(plan.get("diagnostics"))
    connected = {
        _text(endpoint.get("part_id"))
        for net in _list(plan.get("nets"))
        if isinstance(net, Mapping)
        for endpoint in _list(net.get("endpoints"))
        if isinstance(endpoint, Mapping) and _text(endpoint.get("part_id"))
    }
    diagnostics["unconnected_parts"] = [
        _text(part.get("id"))
        for part in _list(plan.get("parts"))
        if isinstance(part, Mapping) and _text(part.get("id")) not in connected
    ]
    connected_pins_by_part: Dict[str, set[str]] = {}
    for net in _list(plan.get("nets")):
        if not isinstance(net, Mapping):
            continue
        for endpoint in _list(net.get("endpoints")):
            if not isinstance(endpoint, Mapping):
                continue
            part_id = _text(endpoint.get("part_id"))
            pin_number = _text(endpoint.get("pin_number") or endpoint.get("pin"))
            if part_id and pin_number:
                connected_pins_by_part.setdefault(part_id, set()).add(pin_number)
    incomplete_core_parts: List[Dict[str, Any]] = []
    for part in _list(plan.get("parts")):
        if not isinstance(part, Mapping) or part.get("source_kind") != "architecture_component":
            continue
        text = " ".join(_text(part.get(key)) for key in ("label", "role", "value", "symbol_type")).lower()
        capabilities = {sg._token(value) for value in _list(part.get("source_capabilities")) if _text(value)}
        if capabilities & {"self_powered", "external_interface"}:
            continue
        connected_pin_count = len(connected_pins_by_part.get(_text(part.get("id")), set()))
        required_count = 0
        reason = ""
        if re.search(r"\b(battery|power source|energy source)\b", text):
            required_count = 2
            reason = "power_source_requires_source_and_return"
        elif part.get("symbol_type") in {"switch", "pushbutton"} or re.search(r"\b(microswitch|limit switch|dry contact|pushbutton|emergency.?stop|switch)\b", text):
            required_count = 2
            reason = "switch_requires_complete_contact_path"
        if required_count and connected_pin_count < required_count:
            incomplete_core_parts.append({
                "id": _text(part.get("id")),
                "reason": reason,
                "connected_pin_count": connected_pin_count,
                "minimum_required_pin_count": required_count,
            })
    diagnostics["incomplete_core_parts"] = incomplete_core_parts
    diagnostics.setdefault("compiler_inferred_returns", [])
    diagnostics.setdefault("compiler_unresolved_returns", [])
    diagnostics.setdefault("compiler_resolved_pin_assignments", [])
    diagnostics.setdefault("compiler_unresolved_pin_contentions", [])
    diagnostics.setdefault("warnings", [])
    if diagnostics["compiler_unresolved_returns"]:
        warning = "Some explicit powered modules still lack an unambiguous return domain."
        if warning not in diagnostics["warnings"]:
            diagnostics["warnings"].append(warning)
    plan["diagnostics"] = diagnostics


def _append_endpoint(net: MutableMapping[str, Any], endpoint: Mapping[str, Any]) -> bool:
    key = _endpoint_key(endpoint)
    if any(_endpoint_key(item) == key for item in _list(net.get("endpoints")) if isinstance(item, Mapping)):
        return False
    net.setdefault("endpoints", []).append(dict(endpoint))
    return True


def close_explicit_return_paths(plan: MutableMapping[str, Any], architecture: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Do not synthesize return-pin wiring from architecture semantics.

    Paired power/return topology must already be represented by Electrical
    Realization assignments. The compiler may render those assignments but may
    not choose a source/target return pin simply because architecture text
    implies that a powered part needs ground.
    """
    diagnostics = _dict(plan.get("diagnostics"))
    diagnostics.setdefault("compiler_inferred_returns", [])
    diagnostics.setdefault("compiler_unresolved_returns", [])
    diagnostics["compiler_return_synthesis_disabled"] = True
    plan["diagnostics"] = diagnostics
    return []


def _explicit_endpoint_pin(part: Mapping[str, Any], label: Any, semantic: str) -> Dict[str, Any] | None:
    """Resolve one physical endpoint for an explicit architecture conductor.

    Exact pin labels remain authoritative.  For module-level return conductors,
    multiple GND pads are electrically equivalent in the canonical model; use a
    stable first pad rather than dropping the entire explicit connection.
    """
    resolved = sg._resolve_pin(part, label)
    if resolved and (semantic == "signal" or _pin_role(resolved.get("label") or resolved.get("name") or resolved.get("number")) == semantic):
        return dict(resolved)
    candidates = _return_pins(part) if semantic == "return" else _positive_pins(part) if semantic == "positive" else []
    if not candidates:
        return None
    preferred = _preferred_return_pin(part) if semantic == "return" else None
    if preferred:
        return preferred
    return sorted(
        candidates,
        key=lambda pin: (
            _text(pin.get("number")),
            _text(pin.get("label") or pin.get("name")),
        ),
    )[0]


def reconcile_explicit_return_connections(
    plan: MutableMapping[str, Any],
    architecture: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """Do not materialize physical GND endpoints from architecture labels.

    Explicit architecture return relationships remain logical intent until
    Electrical Realization assigns verified terminals. normalize_schematic_plan
    already renders those realized assignments; this legacy compiler pass must
    not choose GND pads or create a physical return net on its own.
    """
    diagnostics = _dict(plan.get("diagnostics"))
    diagnostics["compiler_explicit_return_reconciliation_disabled"] = True
    plan["diagnostics"] = diagnostics
    return []


def _architecture_text_fragments(architecture: Mapping[str, Any]) -> List[str]:
    fragments: List[str] = []
    for value in _list(architecture.get("assumptions")):
        if _text(value):
            fragments.append(_text(value))
    for connection in _list(architecture.get("connections")):
        if not isinstance(connection, Mapping):
            continue
        fragments.extend(
            _text(connection.get(key))
            for key in ("label", "interface", "description", "reason")
            if _text(connection.get(key))
        )
        fragments.extend(_text(value) for value in _list(connection.get("assumptions")) if _text(value))
    for step in _list(architecture.get("workflow_steps")):
        if not isinstance(step, Mapping):
            continue
        fragments.extend(
            _text(step.get(key))
            for key in ("title", "goal", "description", "test")
            if _text(step.get(key))
        )
    return fragments


def _explicit_pin_assignment_hints(architecture: Mapping[str, Any]) -> List[Dict[str, Any]]:
    hints: List[Dict[str, Any]] = []
    patterns = [
        re.compile(r"\buse\s+(GPIO\s*\d+|IO\s*\d+)\s+for\s+([^.;,\n]+)", re.IGNORECASE),
        re.compile(r"\bassign\s+([^.;,\n]+?)\s+to\s+(GPIO\s*\d+|IO\s*\d+)\b", re.IGNORECASE),
    ]
    for fragment in _architecture_text_fragments(architecture):
        for pattern_index, pattern in enumerate(patterns):
            for match in pattern.finditer(fragment):
                if pattern_index == 0:
                    pin, role = match.group(1), match.group(2)
                else:
                    role, pin = match.group(1), match.group(2)
                role_tokens = {
                    token for token in re.findall(r"[a-z0-9]+", role.lower())
                    if token not in {"the", "a", "an", "pin", "firmware", "controller", "signal"}
                }
                if not role_tokens:
                    continue
                compact_pin = re.sub(r"\s+", "", pin.upper())
                if compact_pin.startswith("IO"):
                    compact_pin = f"GPIO{compact_pin[2:]}"
                hints.append({
                    "pin": compact_pin,
                    "role": role.strip(),
                    "role_tokens": role_tokens,
                    "source_text": fragment,
                })
    deduped: List[Dict[str, Any]] = []
    seen = set()
    for hint in hints:
        key = (hint["pin"], tuple(sorted(hint["role_tokens"])))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(hint)
    return deduped


def _connection_by_id(architecture: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    return {
        _text(item.get("id")): item
        for item in _list(architecture.get("connections"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }


def _component_by_id(architecture: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    return {
        _text(item.get("id")): item
        for item in _list(architecture.get("components"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }


def _endpoint_role_tokens(
    connection: Mapping[str, Any],
    *,
    component_id: str,
    components: Mapping[str, Mapping[str, Any]],
) -> set[str]:
    is_from = _text(connection.get("from")) == component_id
    peer_id = _text(connection.get("to") if is_from else connection.get("from"))
    peer = components.get(peer_id) or {}
    endpoint_pin = _text(connection.get("from_pin") if is_from else connection.get("to_pin"))
    text = " ".join(filter(None, [
        _text(connection.get("label")),
        _text(connection.get("interface")),
        _text(connection.get("description")),
        _text(peer.get("label") or peer.get("name") or peer_id),
        endpoint_pin,
    ])).lower()
    tokens = set(re.findall(r"[a-z0-9]+", text))
    pin_token = sg._token(endpoint_pin)
    if re.search(r"(?:^|_)rx(?:\d|_|$)", pin_token) or "uart_rx" in pin_token:
        tokens.add("rx")
    if re.search(r"(?:^|_)tx(?:\d|_|$)", pin_token) or "uart_tx" in pin_token:
        tokens.add("tx")
    return tokens


def resolve_architecture_pin_contentions(
    architecture: Mapping[str, Any],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Do not allocate or reassign physical pins from architecture text.

    Physical assignment is centralized in Electrical Realization. Legacy
    compiler pin-hint/flexible-GPIO repair used verified catalogs but still
    bypassed the realization decision ledger, so it is intentionally neutral.
    """
    return deepcopy(dict(architecture)), []

def _pin_contentions(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    references: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    parts = {
        _text(part.get("id")): part
        for part in _list(plan.get("parts"))
        if isinstance(part, Mapping) and _text(part.get("id"))
    }
    for net in _list(plan.get("nets")):
        if not isinstance(net, Mapping):
            continue
        net_class = _text(net.get("net_class")).upper()
        for endpoint in _list(net.get("endpoints")):
            if not isinstance(endpoint, Mapping):
                continue
            part_id = _text(endpoint.get("part_id"))
            pin_number = _text(endpoint.get("pin_number") or endpoint.get("pin"))
            part = parts.get(part_id) or {}
            pin = sg._resolve_pin(part, pin_number) or sg._resolve_pin(part, endpoint.get("pin"))
            role = _pin_role((pin or {}).get("label") or endpoint.get("pin"))
            if role in {"return", "positive"} or net_class in {"GND", "GROUND", "POWER", "VBAT", "VCC", "VDD", "VIN", "VOUT", "3V3", "5V", "9V", "12V", "24V"}:
                continue
            if part_id and pin_number:
                references.setdefault((part_id, pin_number), []).append({
                    "net_id": _text(net.get("id")),
                    "net_label": _text(net.get("label")),
                    "net_class": net_class,
                    "source_connection_ids": [_text(value) for value in _list(net.get("source_connection_ids")) if _text(value)],
                    "endpoint": dict(endpoint),
                })
    output: List[Dict[str, Any]] = []
    for (part_id, pin_number), refs in references.items():
        distinct_nets = {_text(ref.get("net_id")) for ref in refs}
        if len(distinct_nets) > 1:
            output.append({
                "part_id": part_id,
                "pin_number": pin_number,
                "references": refs,
                "net_ids": sorted(distinct_nets),
            })
    return output


def _pin_available_for_assignment(
    part: Mapping[str, Any],
    pin: Mapping[str, Any],
    *,
    occupied: set[Tuple[str, str]],
    output_required: bool,
) -> bool:
    part_id = _text(part.get("id"))
    pin_number = _text(pin.get("number"))
    if not part_id or not pin_number or pin.get("allocatable") is False or pin.get("reserved"):
        return False
    if output_required and pin.get("input_only"):
        return False
    return (part_id, pin_number) not in occupied


def explicit_pin_contention_operations(
    plan: Mapping[str, Any],
    architecture: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """Physical pin contention is diagnostic-only in the schematic compiler.

    The compiler may report a collision, but only Electrical Realization may
    choose a different verified terminal. Architecture prose/hints are not an
    allocation authority.
    """
    return []

def resolve_explicit_pin_contentions(
    plan: MutableMapping[str, Any],
    architecture: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    operations = explicit_pin_contention_operations(plan, architecture)
    diagnostics = _dict(plan.get("diagnostics"))
    applied_records = diagnostics.setdefault("compiler_resolved_pin_assignments", [])
    for operation in operations:
        if apply_compiler_operation(plan, operation):
            applied_records.append({
                "operation_id": operation["operation_id"],
                "part_id": operation["part_id"],
                "source_connection_id": operation["source_connection_id"],
                "from_pin_number": operation["from_pin_number"],
                "to_pin_number": operation["to_pin_number"],
                "to_pin_label": operation["to_pin_label"],
                "reason": operation["reason"],
                "evidence_text": operation["evidence_text"],
            })
    diagnostics["compiler_unresolved_pin_contentions"] = [
        {
            "part_id": contention["part_id"],
            "pin_number": contention["pin_number"],
            "net_ids": contention["net_ids"],
            "reason": "multiple_independent_signal_nets_share_one_physical_pin",
        }
        for contention in _pin_contentions(plan)
    ]
    plan["diagnostics"] = diagnostics
    return operations



def _connection_endpoint_side(connection: Mapping[str, Any], source_component_id: str) -> str:
    if _text(connection.get("from")) == source_component_id:
        return "from"
    if _text(connection.get("to")) == source_component_id:
        return "to"
    return ""


def _connection_requires_output(connection: Mapping[str, Any], source_component_id: str) -> bool:
    if _connection_endpoint_side(connection, source_component_id) != "from":
        return False
    kind = _text(connection.get("kind") or connection.get("wire_kind")).lower()
    text = " ".join(_text(connection.get(key)) for key in ("label", "interface", "description", "from_pin", "to_pin")).lower()
    if kind in {"power", "resource"} and not re.search(r"(?:signal|control|gpio|uart|i2c|spi|xshut|pwm|dir)", text):
        return False
    return bool(kind in {"control", "signal", "data", "human_interaction"} or re.search(r"(?:xshut|pwm|dir|tx|clock|scl|enable|output)", text))


def _connection_requires_internal_bias(connection: Mapping[str, Any], source_component_id: str) -> bool:
    if _connection_endpoint_side(connection, source_component_id) != "to":
        return False
    text = " ".join([
        _text(connection.get("label")), _text(connection.get("interface")),
        _text(connection.get("description")), _text(connection.get("reason")),
        *[_text(value) for value in _list(connection.get("assumptions"))],
    ]).lower()
    return bool(re.search(r"(?:internal|firmware).{0,18}pull[- ]?up|pull[- ]?up.{0,18}(?:internal|firmware)", text))


def _candidate_pin_score(pin: Mapping[str, Any], connection: Mapping[str, Any]) -> Tuple[int, str]:
    label = _text(pin.get("label") or pin.get("name") or pin.get("number")).lower()
    number = _text(pin.get("number"))
    pin_text = " ".join(filter(None, [
        label,
        _text(pin.get("function")).lower(),
        *[_text(value).lower() for value in _list(pin.get("aliases"))],
        *[_text(value).lower() for value in _list(pin.get("preferred_aliases"))],
    ]))
    text = " ".join(_text(connection.get(key)) for key in ("label", "interface", "description", "from_pin", "to_pin")).lower()
    score = 0
    gpio_match = re.search(r"(?:gpio|io)(\d+)", text)
    if gpio_match and gpio_match.group(1) in label:
        score += 100
    if "i2c" in text and any(alias in pin_text for alias in ("io21", "io22", "i2c_sda", "i2c_scl")):
        score += 30
    controller_is_source = bool(re.search(r"\b(?:tx|transmit|uart.*tx)\b", text))
    controller_is_target = bool(re.search(r"\b(?:rx|receive|uart.*rx)\b", text))
    if controller_is_target and re.search(r"uart[_ ]?rx|rx[_ ]?gpio", pin_text):
        score += 55
    if controller_is_source and re.search(r"uart[_ ]?tx|tx[_ ]?gpio", pin_text):
        score += 55
    if "xshut" in text:
        score += 15
    if "button" in text or "start" in text:
        score += 10
    # Avoid boot-strapping and UART0 pins when ordinary GPIOs are available.
    if label in {"io0", "io2", "io12", "io15", "tx", "rx"}:
        score -= 30
    # Stable low-risk preference used by the allocator.
    preferred_order = ["io23", "io19", "io18", "io17", "io16", "io5", "io4", "io13", "io27", "io26", "io25", "io33", "io32"]
    if label in preferred_order:
        score += max(0, 20 - preferred_order.index(label))
    return score, number


def resolve_invalid_catalog_assignments(
    plan: MutableMapping[str, Any],
    architecture: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """Do not repair physical assignments inside schematic compilation.

    Invalid direction/alternate-function/peripheral assignments must return to
    the Electrical Realization allocator, which has the selected-part evidence
    and conflict ledger.
    """
    diagnostics = _dict(plan.get("diagnostics"))
    diagnostics.setdefault("compiler_pin_reassignment_disabled", True)
    plan["diagnostics"] = diagnostics
    return []

def merge_nonisolated_regulator_returns(plan: MutableMapping[str, Any]) -> List[Dict[str, Any]]:
    """Deprecated no-op: compiler-side semantic net merging is forbidden."""
    diagnostics = _dict(plan.get("diagnostics"))
    diagnostics["compiler_semantic_net_merge_disabled"] = True
    plan["diagnostics"] = diagnostics
    return []

def _covered_connection_ids(plan: Mapping[str, Any]) -> set[str]:
    return {
        _text(source_id)
        for net in _list(plan.get("nets"))
        if isinstance(net, Mapping)
        for source_id in _list(net.get("source_connection_ids"))
        if _text(source_id)
    }


def compiler_issues(plan: Mapping[str, Any], architecture: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Return SemanticNetlist projection-integrity issues only.

    Architecture connections are traceability, never a coverage target. Any
    unresolved endpoint/support topology must be repaired upstream in Electrical
    Realization and cannot be restored here as a direct physical net.
    """
    issues = [dict(item) for item in sg._semantic_plan_issues(plan)]
    diagnostics = _dict(plan.get("diagnostics"))
    for item in _list(diagnostics.get("semantic_netlist_findings")):
        if not isinstance(item, Mapping):
            continue
        if _text(item.get("severity")).lower() not in {"blocker", "structural_blocker", "structural_blockers"}:
            continue
        issues.append({
            "code": _text(item.get("code") or "SEMANTIC_NETLIST.INCOMPLETE"),
            "subject_id": _text(item.get("subject_id")),
            "part_id": _text(item.get("part_id")),
            "message": _text(item.get("message")) or "Canonical SemanticNetlist remains incomplete.",
            "scope": "electrical_realization",
        })
    deduped: List[Dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for item in issues:
        key = (_text(item.get("code")), _text(item.get("subject_id") or item.get("part_id")), _text(item.get("message")))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped[:80]

def available_compiler_operations(plan: Mapping[str, Any], architecture: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """No topology repair operations exist at the schematic-compiler layer."""
    return []


def apply_compiler_operation(plan: MutableMapping[str, Any], operation: Mapping[str, Any]) -> bool:
    """Reject legacy net-mutating operations. SemanticNetlist is authoritative."""
    return False


def _architecture_component_text(component: Mapping[str, Any]) -> str:
    return " ".join(
        _text(component.get(key))
        for key in ("id", "label", "name", "type", "category", "role", "part_id", "voltage", "description")
    ).lower()


def _architecture_connection_text(connection: Mapping[str, Any]) -> str:
    return " ".join(
        _text(connection.get(key))
        for key in (
            "id", "label", "interface", "wire_kind", "kind", "from_pin", "to_pin",
            "description", "reason", "wire",
        )
    ).lower()


def _append_architecture_pin(component: MutableMapping[str, Any], pin: str) -> None:
    """Deprecated no-op: compiler repairs cannot mint physical pins.

    Architecture repair may clarify logical interfaces, but physical terminals
    must come from Electrical Realization evidence/connector authority.
    """
    return None


def _next_architecture_connection_id(connections: Sequence[Mapping[str, Any]], base: str) -> str:
    used = {_text(item.get("id")) for item in connections if isinstance(item, Mapping)}
    candidate = re.sub(r"[^a-zA-Z0-9_]+", "_", _text(base)).strip("_") or "compiler_connection"
    if candidate not in used:
        return candidate
    index = 2
    while f"{candidate}_{index}" in used:
        index += 1
    return f"{candidate}_{index}"



def _expand_index_range(token: str, available: Sequence[str] | None = None) -> List[str]:
    """Expand compact instance or pin ranges without inventing missing names."""
    value = _text(token).strip()
    # Accept both compact ranges (PC2-5) and repeated-prefix ranges (PC2-PC5).
    # The latter is common in architecture prose and must resolve to the real
    # carrier pins rather than survive as one synthetic endpoint.
    match = re.fullmatch(r"(.+?)(\d+)\s*-\s*([A-Za-z_]*)(\d+)", value)
    if not match:
        if available and value:
            lookup = {sg._token(item): item for item in available}
            key = sg._token(value)
            exact = lookup.get(key)
            if exact:
                return [exact]
            candidates = [item for token_key, item in lookup.items() if token_key.startswith(f"{key}_")]
            if len(candidates) == 1:
                return [candidates[0]]
        return [value] if value else []
    prefix, start_raw, repeated_prefix, end_raw = match.groups()
    if repeated_prefix and sg._token(repeated_prefix) != sg._token(prefix):
        return [value]
    start, end = int(start_raw), int(end_raw)
    step = 1 if end >= start else -1
    expanded = [f"{prefix}{index}" for index in range(start, end + step, step)]
    if available:
        lookup = {sg._token(item): item for item in available}
        resolved: List[str] = []
        for item in expanded:
            key = sg._token(item)
            exact = lookup.get(key)
            if exact:
                resolved.append(exact)
                continue
            # Carrier shorthand such as PC2-PC5 may reference architecture pins
            # named PC2_XSHUT1 through PC5_XSHUT4.  A unique prefix match is a
            # grounded alias, not an invented package pin.
            candidates = [value for token, value in lookup.items() if token.startswith(f"{key}_")]
            resolved.append(candidates[0] if len(candidates) == 1 else item)
        return resolved
    return expanded


def _named_quantity_groups(component: Mapping[str, Any]) -> List[Tuple[str, List[str]]]:
    """Return explicit ``instance:PIN,...`` groups declared by the architecture."""
    groups: List[Tuple[str, List[str]]] = []
    for raw in _list(component.get("pins")):
        label = _text(raw if not isinstance(raw, Mapping) else raw.get("name") or raw.get("label") or raw.get("pin"))
        if ":" not in label:
            continue
        prefix, pins_raw = label.split(":", 1)
        prefix = prefix.strip()
        pins = [part.strip() for part in re.split(r"[,;]", pins_raw) if part.strip()]
        if prefix and pins:
            groups.append((prefix, pins))
    quantity = int(component.get("quantity") or 1) if str(component.get("quantity") or "1").isdigit() else 1
    return groups if quantity > 1 and len(groups) == quantity else []


def _indexed_quantity_spec(component: Mapping[str, Any]) -> Dict[str, Any]:
    """Materialize quantity components whose pins already encode each instance.

    Architecture generation commonly emits compact but fully explicit forms
    such as ``SCL1-4``, ``ENC1_A/B/VCC/GND`` and
    ``FL_M+/-,FR_M+/-,RL_M+/-,RR_M+/-``.  Those labels contain enough
    information to create one physical part per device without asking an LLM
    to guess topology.  The returned alias map is also used to translate the
    aggregate connection endpoints back to each local terminal.
    """
    try:
        quantity = int(component.get("quantity") or 1)
    except (TypeError, ValueError):
        quantity = 1
    if quantity <= 1:
        return {}

    pins_by_index: Dict[int, List[str]] = {index: [] for index in range(1, quantity + 1)}
    alias_map: Dict[str, Tuple[int, str]] = {}
    fanout_map: Dict[str, List[Tuple[int, str]]] = {}
    instance_names: Dict[int, str] = {}
    strong_instance_evidence = False
    out_of_range_index = False

    def add(index: int, local_pin: str, source_alias: str = "") -> None:
        # Preserve electrical polarity suffixes.  Stripping "-" here turned
        # a real M- terminal into M and silently collapsed reversible loads.
        local = _text(local_pin).strip(" _.:")
        if not (1 <= index <= quantity) or not local:
            return
        if local not in pins_by_index[index]:
            pins_by_index[index].append(local)
        if source_alias:
            alias_map[sg._token(source_alias)] = (index, local)

    raw_labels = [
        _text(raw if not isinstance(raw, Mapping) else raw.get("name") or raw.get("label") or raw.get("pin") or raw.get("number"))
        for raw in _list(component.get("pins"))
    ]

    # First collect explicit position names such as FL/FR/RL/RR.  Stable source
    # order links those names to numbered encoder groups when both are present.
    positional_children: List[Tuple[str, str, str]] = []
    positional_order: List[str] = []
    known_positions = {
        "fl", "fr", "rl", "rr", "lf", "rf", "lr", "rr",
        "frontleft", "frontright", "rearleft", "rearright",
        "leftfront", "rightfront", "leftrear", "rightrear",
    }
    for raw_label in raw_labels:
        for child in sg._expand_explicit_pin_bundle(raw_label):
            # Compact wheel labels such as LF+/- expand to LF+ and LF-.  They
            # are just as explicit as FL_M+/- and must materialize as one
            # reversible motor instance rather than synthetic aggregate pins.
            compact = re.fullmatch(r"(FL|FR|RL|RR|LF|RF|LR)(?:[_ -]?M)?([+-])", child, flags=re.IGNORECASE)
            if compact:
                prefix, polarity = compact.groups()
                local = f"M{polarity}"
            else:
                match = re.fullmatch(r"([A-Za-z][A-Za-z0-9_-]*?)[ _.-]+(.+)", child)
                if not match:
                    continue
                prefix, local = match.groups()
            if sg._token(prefix) not in known_positions:
                continue
            if prefix not in positional_order:
                positional_order.append(prefix)
            positional_children.append((prefix, local, child))
    if len(positional_order) == quantity:
        strong_instance_evidence = True
        for index, prefix in enumerate(positional_order, start=1):
            instance_names[index] = prefix
        for prefix, local, child in positional_children:
            add(positional_order.index(prefix) + 1, local, child)

    for raw_label in raw_labels:
        range_match = re.fullmatch(r"(.+?)(\d+)\s*-\s*(?:([A-Za-z_]+))?(\d+)", raw_label)
        if range_match:
            base, start_raw, repeated_prefix, end_raw = range_match.groups()
            start, end = int(start_raw), int(end_raw)
            if (not repeated_prefix or sg._token(repeated_prefix) == sg._token(base)) and start == 1 and end == quantity:
                strong_instance_evidence = True
                local = base.strip(" _.:")
                refs: List[Tuple[int, str]] = []
                for index in range(1, quantity + 1):
                    add(index, local, f"{base}{index}")
                    refs.append((index, local))
                fanout_map[sg._token(raw_label)] = refs
                continue

        children = sg._expand_explicit_pin_bundle(raw_label)
        shorthand_prefix = None
        if children:
            shorthand_prefix = re.fullmatch(r"([A-Za-z][A-Za-z0-9]*?)(\d+)([ _.-])(.+)", children[0])
        for child_index, child in enumerate(children):
            # Bundle helpers may return ENC1_A/B/VCC/GND as ENC1_A, B, VCC,
            # GND. Reapply the explicit indexed prefix to subsequent suffixes
            # so every physical terminal remains assigned to the same device.
            expanded_child = child
            if child_index > 0 and shorthand_prefix and not re.search(r"\d", child):
                prefix, index_raw, separator, _suffix = shorthand_prefix.groups()
                expanded_child = f"{prefix}{index_raw}{separator}{child}"
            # ENC1_A -> instance 1 local ENC_A.  The prefix remains part of the
            # local terminal so encoder power and signal roles stay explicit.
            indexed = re.fullmatch(r"([A-Za-z][A-Za-z0-9]*?)(\d+)([ _.-].+)", expanded_child)
            if indexed:
                prefix, index_raw, suffix = indexed.groups()
                index = int(index_raw)
                if index > quantity:
                    out_of_range_index = True
                if 1 <= index <= quantity:
                    add(index, f"{prefix}{suffix}", expanded_child)
                    continue
            indexed_plain = re.fullmatch(r"([A-Za-z][A-Za-z_]*?)(\d+)", expanded_child)
            if indexed_plain:
                prefix, index_raw = indexed_plain.groups()
                index = int(index_raw)
                if index > quantity:
                    out_of_range_index = True
                if 1 <= index <= quantity:
                    add(index, prefix, expanded_child)

    # A plain per-device terminal declared beside explicit positional motor
    # terminals applies once to every materialized instance.  Preserve this as
    # a fanout mapping instead of collapsing all encoder outputs onto one net.
    if strong_instance_evidence:
        repeated_terminal = re.compile(
            r"^(?:ENC(?:ODER)?[_ -]?(?:A|B|VCC|GND|POWER)|VCC|VDD|VIN|GND|VSS|A|B)$",
            flags=re.IGNORECASE,
        )
        for raw_label in raw_labels:
            children = sg._expand_explicit_pin_bundle(raw_label) or ([raw_label] if raw_label else [])
            for child in children:
                if not repeated_terminal.fullmatch(child.strip()):
                    continue
                local = child.strip()
                refs: List[Tuple[int, str]] = []
                for index in range(1, quantity + 1):
                    add(index, local)
                    refs.append((index, local))
                fanout_map[sg._token(child)] = refs

    # A quantity-2 board with A1-A4/B1-B4 describes channels on each board,
    # not four board instances.  Do not mistake channel numbering beyond the
    # declared quantity for physical device indices unless positional or exact
    # 1..quantity evidence independently proves the grouping.
    if out_of_range_index and not strong_instance_evidence:
        return {}
    if not all(pins_by_index[index] for index in range(1, quantity + 1)):
        return {}

    groups = [
        (instance_names.get(index) or f"unit_{index}", pins_by_index[index])
        for index in range(1, quantity + 1)
    ]
    return {"groups": groups, "alias_map": alias_map, "fanout_map": fanout_map}


def _materialize_named_quantity_components(
    architecture: Mapping[str, Any],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Expand named aggregate electrical components into real physical instances.

    Model output commonly represents four ToF boards, two motor drivers, or four
    encoder motors as one quantity component whose pins are grouped with names
    such as ``front_left:VIN,GND,SDA,SCL``.  The generic quantity projection
    cannot safely infer how compound connection strings map to those instances,
    so this pass follows the architecture-authored names and creates explicit
    one-part/one-pin endpoint pairs before any validation or rendering occurs.
    """
    output = deepcopy(dict(architecture or {}))
    original_components = [dict(item) for item in _list(output.get("components")) if isinstance(item, Mapping)]
    original_connections = [dict(item) for item in _list(output.get("connections")) if isinstance(item, Mapping)]
    expansion_by_parent: Dict[str, Dict[str, Any]] = {}
    components: List[Dict[str, Any]] = []
    records: List[Dict[str, Any]] = []

    for component in original_components:
        component_id = _text(component.get("id"))
        groups = _named_quantity_groups(component)
        indexed_spec = {} if groups else _indexed_quantity_spec(component)
        if not groups:
            groups = _list(indexed_spec.get("groups"))
        if not component_id or not groups:
            components.append(component)
            continue
        prefix_map: Dict[str, Dict[str, Any]] = {}
        for index, (prefix, pins) in enumerate(groups, start=1):
            instance = deepcopy(component)
            instance_id = f"{component_id}_{index}"
            human = prefix.replace("_", " ").replace("-", " ").strip().title()
            base_label = _text(component.get("label") or component.get("name") or component_id)
            instance.update({
                "id": instance_id,
                "label": f"{human} {base_label}" if human and human.lower() not in base_label.lower() else f"{base_label} {index}",
                "name": f"{human} {base_label}" if human and human.lower() not in base_label.lower() else f"{base_label} {index}",
                "pins": pins,
                "quantity": 1,
                "source_component_id": component_id,
                "quantity_parent_id": component_id,
                "source_instance_index": index,
                "source_instance_count": len(groups),
                "source_instance_name": prefix,
                "compiler_quantity_instance": True,
            })
            components.append(instance)
            prefix_map[sg._token(prefix)] = {"id": instance_id, "prefix": prefix, "pins": pins}
        expansion_by_parent[component_id] = {
            "groups": groups,
            "prefix_map": prefix_map,
            "instances": [prefix_map[sg._token(prefix)] for prefix, _pins in groups],
            "alias_map": dict(indexed_spec.get("alias_map") or {}),
            "fanout_map": dict(indexed_spec.get("fanout_map") or {}),
        }
        records.append({
            "kind": "materialize_indexed_quantity_component" if indexed_spec else "materialize_named_quantity_component",
            "source_component_id": component_id,
            "instance_ids": [item["id"] for item in prefix_map.values()],
        })

    if not expansion_by_parent:
        output["components"] = components
        return output, records

    component_by_id = {_text(item.get("id")): item for item in components if _text(item.get("id"))}

    def component_pins(component_id: str) -> List[str]:
        item = component_by_id.get(component_id)
        if not item:
            return []
        pins: List[str] = []
        for raw_pin in _list(item.get("pins")):
            label = _text(
                raw_pin
                if not isinstance(raw_pin, Mapping)
                else raw_pin.get("name") or raw_pin.get("label") or raw_pin.get("pin")
            )
            expanded = sg._expand_explicit_pin_bundle(label) or ([label] if label else [])
            for pin in expanded:
                if pin and pin not in pins:
                    pins.append(pin)
        return pins

    def ensure_endpoint_pin(component_id: str, pin: str) -> None:
        # Keep the architecture-authored compact pin catalog intact. The
        # semantic compiler understands range declarations such as PWM1-4;
        # expanding the catalog itself would create competing interface IDs.
        return

    def resolve_prefixes(parent_id: str, raw_prefix: str) -> List[Dict[str, Any]]:
        info = expansion_by_parent.get(parent_id) or {}
        prefix_map = info.get("prefix_map") or {}
        raw = raw_prefix.strip()
        tokens: List[str] = []
        for piece in [part.strip() for part in raw.split("/") if part.strip()]:
            expanded = _expand_index_range(piece, [item.get("prefix", "") for item in info.get("instances", [])])
            tokens.extend(expanded)
        resolved = [prefix_map.get(sg._token(token)) for token in tokens]
        return [item for item in resolved if item]

    def endpoint_refs(component_id: str, raw_pin: Any) -> List[Tuple[str, str]]:
        value = _text(raw_pin)
        info = expansion_by_parent.get(component_id)
        if not info:
            pins = component_pins(component_id)
            refs: List[Tuple[str, str]] = []
            for chunk in [part.strip() for part in re.split(r"[;,]", value) if part.strip()]:
                # Expand explicit physical bundles before pairing an aggregate
                # quantity endpoint.  In particular CH1_OUT+/- is two motor
                # conductors, not one textual pin.
                children = sg._expand_explicit_pin_bundle(chunk)
                if not children:
                    children = [chunk]
                for child in children:
                    expanded = _expand_index_range(child, pins)
                    for pin in expanded:
                        ensure_endpoint_pin(component_id, pin)
                        refs.append((component_id, pin))
            if not refs:
                ensure_endpoint_pin(component_id, value)
            return refs or [(component_id, value)]

        refs: List[Tuple[str, str]] = []
        alias_map = info.get("alias_map") or {}
        fanout_map = info.get("fanout_map") or {}
        if alias_map or fanout_map:
            resolved_all = True
            direct_refs: List[Tuple[str, str]] = []
            for chunk in [part.strip() for part in re.split(r"[;,]", value) if part.strip()]:
                fanout = fanout_map.get(sg._token(chunk))
                if fanout:
                    direct_refs.extend((info["instances"][index - 1]["id"], local_pin) for index, local_pin in fanout)
                    continue
                children = sg._expand_explicit_pin_bundle(chunk)
                child_refs: List[Tuple[str, str]] = []
                for child in children:
                    child_fanout = fanout_map.get(sg._token(child))
                    if child_fanout:
                        child_refs.extend(
                            (info["instances"][index - 1]["id"], local_pin)
                            for index, local_pin in child_fanout
                        )
                        continue
                    mapped = alias_map.get(sg._token(child))
                    if not mapped:
                        resolved_all = False
                        break
                    index, local_pin = mapped
                    child_refs.append((info["instances"][index - 1]["id"], local_pin))
                if not resolved_all:
                    break
                direct_refs.extend(child_refs)
            if resolved_all and direct_refs:
                return direct_refs

        # Match repeated ``driver_a:VIN,driver_b:VIN`` and semicolon groups.
        matches = list(re.finditer(r"([A-Za-z][A-Za-z0-9_-]*(?:-\d+)?)\s*:\s*(.+?)(?=\s*[,;]\s*[A-Za-z][A-Za-z0-9_-]*(?:-\d+)?\s*:|$)", value))
        if matches:
            for match in matches:
                instances = resolve_prefixes(component_id, match.group(1))
                pin_tokens = [part.strip() for part in re.split(r"[/,]", match.group(2)) if part.strip()]
                for instance in instances:
                    for pin in pin_tokens:
                        ensure_endpoint_pin(instance["id"], pin)
                        refs.append((instance["id"], pin))
            return refs

        # Match ``front_left/front_right/... VIN`` or ``motor_1-4 MA/MB``.
        known_prefixes = [item.get("prefix", "") for item in info.get("instances", [])]
        for split_index in range(1, len(value.split())):
            words = value.split()
            prefix_expr = " ".join(words[:split_index])
            pin_expr = " ".join(words[split_index:])
            instances = resolve_prefixes(component_id, prefix_expr)
            if not instances:
                continue
            pin_tokens = [part.strip() for part in re.split(r"[/,]", pin_expr) if part.strip()]
            for instance in instances:
                for pin in pin_tokens:
                    ensure_endpoint_pin(instance["id"], pin)
                    refs.append((instance["id"], pin))
            return refs

        # A plain pin on an aggregate means the same terminal on every instance.
        pin_tokens = [part.strip() for part in re.split(r"[/,;]", value) if part.strip()]
        for instance in info.get("instances", []):
            for pin in pin_tokens:
                ensure_endpoint_pin(instance["id"], pin)
                refs.append((instance["id"], pin))
        return refs

    connections: List[Dict[str, Any]] = []
    for edge in original_connections:
        source_parent = _text(edge.get("from"))
        target_parent = _text(edge.get("to"))
        source_expanded = source_parent in expansion_by_parent
        target_expanded = target_parent in expansion_by_parent
        if not source_expanded and not target_expanded:
            connections.append(edge)
            continue
        # Direct aggregate controller-to-encoder supply/feedback declarations
        # are superseded by the deterministic conditioner and explicit encoder
        # harness materialized later in preflight.
        edge_text = _architecture_connection_text(edge)
        source_component = next((item for item in original_components if _text(item.get("id")) == source_parent), {})
        target_component = next((item for item in original_components if _text(item.get("id")) == target_parent), {})
        direct_encoder_controller_edge = bool(
            re.search(r"\bencoder\b", edge_text, flags=re.IGNORECASE)
            and (
                target_expanded
                and re.search(r"\b(?:controller|stm32)\b", _architecture_component_text(source_component), flags=re.IGNORECASE)
                or source_expanded
                and re.search(r"\b(?:controller|stm32)\b", _architecture_component_text(target_component), flags=re.IGNORECASE)
            )
        )
        if direct_encoder_controller_edge:
            records.append({"kind": "supersede_aggregate_encoder_connection", "connection_id": _text(edge.get("id"))})
            continue
        source_refs = endpoint_refs(source_parent, edge.get("from_pin"))
        target_refs = endpoint_refs(target_parent, edge.get("to_pin"))
        pairs: List[Tuple[Tuple[str, str], Tuple[str, str]]] = []
        if len(source_refs) == len(target_refs):
            pairs = list(zip(source_refs, target_refs))
        elif len(source_refs) == 1:
            pairs = [(source_refs[0], target) for target in target_refs]
        elif len(target_refs) == 1:
            pairs = [(source, target_refs[0]) for source in source_refs]
        else:
            # Do not guess a cross-product. Keep a visible verification record
            # while preserving every unambiguous prefix group already expanded.
            records.append({
                "kind": "unresolved_named_quantity_connection",
                "connection_id": _text(edge.get("id")),
                "source_endpoint_count": len(source_refs),
                "target_endpoint_count": len(target_refs),
            })
            continue
        for index, (source, target) in enumerate(pairs, start=1):
            derived = deepcopy(edge)
            derived["id"] = f"{_text(edge.get('id')) or 'connection'}__q{index}"
            derived["from"], derived["from_pin"] = source
            derived["to"], derived["to_pin"] = target
            derived["from_interface_id"] = ""
            derived["to_interface_id"] = ""
            derived["compiler_original_connection_id"] = _text(edge.get("id"))
            derived["compiler_quantity_conductor_index"] = index
            derived["compiler_quantity_conductor_count"] = len(pairs)
            connections.append(derived)
        records.append({
            "kind": "expand_named_quantity_connection",
            "connection_id": _text(edge.get("id")),
            "derived_connection_ids": [f"{_text(edge.get('id')) or 'connection'}__q{index}" for index in range(1, len(pairs) + 1)],
        })

    output["components"] = components
    output["connections"] = connections
    return output, records


def _complete_common_embedded_interfaces(
    architecture: Mapping[str, Any],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Deprecated no-op: schematic preflight cannot synthesize implementation.

    Historical blanket completion added regulators, conditioners, suppression
    parts, physical-looking MCU labels, sensor power drops, and return wiring
    directly from architecture text. Those choices now belong to Electrical
    Realization and later support-circuit synthesis. Keeping this callable as a
    no-op preserves import compatibility while removing it as an authority path.
    """
    return deepcopy(dict(architecture or {})), []

def _compiler_normalize_explicit_connections(
    architecture: Mapping[str, Any],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Preserve architecture logical connections without physical expansion.

    The previous compiler rewrote architecture pin text (including Raspberry
    Pi 3V3 remaps) and expanded composite USB links into VBUS/GND/D+/D- physical
    conductor labels. That made the schematic compiler a competing physical-pin
    authority. Physical conductor and terminal selection now belongs to
    Electrical Realization, so this pass is intentionally identity-only.
    """
    return deepcopy(dict(architecture or {})), [], []


def compile_architecture_schematic(architecture: Mapping[str, Any], user_request: str = "") -> Dict[str, Any]:
    """Project the canonical SemanticNetlist into a schematic plan.

    The compiler is no longer an electrical-topology author. Architecture
    connections have already become InterfaceIntent records upstream; exact
    SelectedPart identity, CircuitBlock support topology, PhysicalTerminal
    allocation, and SemanticNet connectivity are owned by Electrical
    Realization. This function may prepare renderer metadata only.
    """
    electrical_design = _dict(
        architecture.get("electrical_design")
        or _dict(architecture.get("system_model")).get("electrical_design")
    )
    plan = sg.semantic_netlist_to_schematic_plan(architecture, electrical_design)
    semantic_ready = electrical_design.get("semantic_netlist_ready") is True
    wiring_ready = electrical_design.get("wiring_ready") is True
    deterministic_review_required = bool(_list(electrical_design.get("deterministic_gates")))
    complete_reviewable = electrical_design.get("complete_reviewable") is True if deterministic_review_required else wiring_ready
    plan["generation_status"] = "complete" if semantic_ready and wiring_ready and complete_reviewable else "partial"
    plan["generation_mode"] = "semantic_netlist_projection"
    plan["compiler_version"] = COMPILER_VERSION
    plan["compiler_contract"] = {
        "architecture_connections_logically_authoritative": True,
        "architecture_connections_authoritative": False,
        "selected_part_owns_implementation_identity": True,
        "circuit_block_owns_local_support_topology": True,
        "semantic_netlist_owns_physical_connectivity": True,
        "renderer_geometry_only": True,
        "deterministic_erc_gates_authoritative": True,
        "complete_reviewable": complete_reviewable,
        "physical_endpoints_from_electrical_realization": True,
        "architecture_fallback_nets_disabled": True,
        "compiler_topology_repair_disabled": True,
        "user_request": _text(user_request),
    }
    diagnostics = _dict(plan.get("diagnostics"))
    diagnostics["compiler_projection_only"] = True
    diagnostics["compiler_skipped_topology_repairs"] = [
        "architecture_connection_fallback",
        "return_path_synthesis",
        "pin_contention_reassignment",
        "catalog_assignment_repair",
        "semantic_net_merge",
        "local_support_topology_inference",
    ]
    if not electrical_design:
        diagnostics["compiler_skipped_reason"] = "electrical_realization_missing"
    elif not _list(electrical_design.get("semantic_nets")):
        diagnostics["compiler_skipped_reason"] = "semantic_netlist_not_compiled"
    elif not wiring_ready:
        diagnostics["compiler_skipped_reason"] = "semantic_netlist_noncanonical_or_wiring_not_ready"
    elif not complete_reviewable:
        diagnostics["compiler_skipped_reason"] = "deterministic_electrical_review_not_complete"
    plan["diagnostics"] = diagnostics
    plan["compiled_architecture"] = deepcopy(dict(architecture or {}))
    return plan


def _compact_plan(plan: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "title": _text(plan.get("title")),
        "generation_mode": _text(plan.get("generation_mode")),
        "parts": [
            {
                "id": _text(part.get("id")),
                "label": _text(part.get("label")),
                "source_component_ids": deepcopy(_list(part.get("source_component_ids"))),
                "pins": deepcopy(_list(part.get("pins"))[:40]),
            }
            for part in _list(plan.get("parts"))[:120]
            if isinstance(part, Mapping)
        ],
        "nets": [
            {
                "id": _text(net.get("id")),
                "label": _text(net.get("label")),
                "net_class": _text(net.get("net_class")),
                "endpoints": deepcopy(_list(net.get("endpoints"))[:48]),
                "source_connection_ids": deepcopy(_list(net.get("source_connection_ids"))),
                "connection_segments": deepcopy(_list(net.get("connection_segments"))),
                "rationale": _text(net.get("rationale")),
            }
            for net in _list(plan.get("nets"))[:220]
            if isinstance(net, Mapping)
        ],
        "diagnostics": {
            "unconnected_parts": deepcopy(_list(_dict(plan.get("diagnostics")).get("unconnected_parts"))),
            "compiler_inferred_returns": deepcopy(_list(_dict(plan.get("diagnostics")).get("compiler_inferred_returns"))),
            "compiler_unresolved_returns": deepcopy(_list(_dict(plan.get("diagnostics")).get("compiler_unresolved_returns"))),
            "compiler_resolved_pin_assignments": deepcopy(_list(_dict(plan.get("diagnostics")).get("compiler_resolved_pin_assignments"))),
            "compiler_unresolved_pin_contentions": deepcopy(_list(_dict(plan.get("diagnostics")).get("compiler_unresolved_pin_contentions"))),
            "compiler_series_power_chains": deepcopy(_list(_dict(plan.get("diagnostics")).get("compiler_series_power_chains"))),
            "compiler_series_power_issues": deepcopy(_list(_dict(plan.get("diagnostics")).get("compiler_series_power_issues"))),
        },
    }


REVIEW_SYSTEM_PROMPT = """
You are Maverick's independent schematic-compiler reviewer. You are a new subagent with zero conversational memory.
You did not generate or compile this circuit. Review only the canonical Electrical Realization SemanticNetlist projection and its deterministic integrity issues. Architecture connections are logical traceability only and are not expected to appear one-for-one as physical nets.

Return exactly one JSON object. verdict must be one of pass or architecture_change_required. safe_patch is disabled because the schematic compiler has no authority to mutate physical connectivity.
- pass: the rendered projection preserves the supplied canonical SemanticNetlist with no unresolved netlist-integrity blocker.
- architecture_change_required: use this only when a deterministic issue explicitly says the logical architecture itself is insufficient. Missing SelectedPart evidence, PhysicalTerminal assignments, CircuitBlock support binding, or SemanticNet endpoints are Electrical Realization obligations, not architecture changes.

Check stable net identity, part membership, physical endpoint identity, required support-part presence in the supplied nets, connector boundaries, and preservation of differential/open-drain semantics. Do not demand one physical net per architecture edge: one logical interface may legally expand through several support components and several SemanticNet records.
Never invent, select, remap, merge, split, restore, or repair physical pins or nets. Never create a direct endpoint-to-endpoint net to satisfy an architecture relationship. Never weaken a validator or delete a requirement. Do not include hidden chain-of-thought; provide concise findings only.
""".strip()


def _normalize_reviewer(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, Mapping):
        return deepcopy(dict(raw))
    parsed = parse_json_from_llm(raw)
    if isinstance(parsed, Mapping):
        return deepcopy(dict(parsed))
    return {}


def _verdict(value: Any) -> str:
    token = _text(value).lower().replace("-", "_").replace(" ", "_")
    aliases = {"approved": "pass", "safe_fix": "safe_patch", "repair": "safe_patch", "redesign": "architecture_change_required"}
    token = aliases.get(token, token)
    return token if token in {"pass", "safe_patch", "architecture_change_required"} else "architecture_change_required"


_STRUCTURAL_REVIEW_CODES = {
    "SIGNAL_NET_COLLISION",
    "SIGNAL_PIN_CONTENTION",
    "MISSING_SOURCE_PATH",
    "MISSING_RETURN_PATH",
    "POWER_INPUT_UNCONNECTED",
    "RETURN_INPUT_UNCONNECTED",
    "ARCHITECTURE_CONNECTION_NOT_COMPILED",
    "CANONICAL_PART_OMITTED_UNCONNECTED",
    "DRIVER_LOAD_PATH_MISSING",
    "INDEPENDENT_POWER_DOMAINS_MERGED",
}


def _reviewer_claims_structural_blocker(reviewer: Mapping[str, Any]) -> bool:
    for item in _list(reviewer.get("blocking_issues")):
        if not isinstance(item, Mapping):
            continue
        code = _text(item.get("code") or item.get("rule_id")).upper()
        message = _text(item.get("message")).lower()
        if code in _STRUCTURAL_REVIEW_CODES:
            return True
        if re.search(
            r"\b(?:short(?:ed)?|collision|contention|unconnected|missing (?:source|return|ground|pin|endpoint)|"
            r"same physical pin|domains? merged|motor phases? merged|wireless.*copper)\b",
            message,
        ):
            return True
    return False


def review_compiled_schematic(
    plan: Mapping[str, Any],
    architecture: Mapping[str, Any],
    *,
    user_requirements: str = "",
    max_cycles: int = MAX_REVIEW_CYCLES,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    current = deepcopy(dict(plan))
    history: List[Dict[str, Any]] = []
    status = "blocked"
    final_verdict = "architecture_change_required"
    reviewer_summary = ""
    pending_proposal: Dict[str, Any] | None = None
    seen = set()

    for cycle in range(1, min(max(1, int(max_cycles)), MAX_REVIEW_CYCLES) + 1):
        issues = compiler_issues(current, architecture)
        operations = available_compiler_operations(current, architecture)
        operation_by_id = {_text(item.get("operation_id")): item for item in operations}
        context_id = f"fresh_compiled_schematic_{uuid.uuid4().hex[:12]}"
        electrical_design = _dict(architecture.get("electrical_design") or _dict(architecture.get("system_model")).get("electrical_design"))
        payload = compact_electrical_review_payload(
            electrical_design,
            deterministic_findings=[item for item in issues if isinstance(item, Mapping)],
            permitted_repair_operations=[],
        )
        review_user_prompt = json.dumps(payload, ensure_ascii=False, default=str)
        review_started = time.perf_counter()
        raw = sg.call_llm_json(
            system_prompt=REVIEW_SYSTEM_PROMPT,
            user_prompt=review_user_prompt,
            temperature=0,
            max_tokens=int(os.getenv("SCHEMATIC_COMPILER_REVIEW_MAX_TOKENS", "6000")),
            purpose=f"schematic_compiler_independent_review_{cycle}",
            reasoning_effort=os.getenv("SCHEMATIC_COMPILER_REVIEW_REASONING_EFFORT", "high"),
        )
        review_diagnostics = review_payload_diagnostics(
            payload,
            duration_ms=(time.perf_counter() - review_started) * 1000.0,
            repair_count=0,
        )
        review_prompt_chars = len(REVIEW_SYSTEM_PROMPT) + len(review_user_prompt)
        review_diagnostics["prompt_size"] = {
            "characters": review_prompt_chars,
            "bytes": len(REVIEW_SYSTEM_PROMPT.encode("utf-8")) + len(review_user_prompt.encode("utf-8")),
            "estimated_tokens": int((review_prompt_chars + 3) // 4),
            "system_characters": len(REVIEW_SYSTEM_PROMPT),
            "payload_characters": len(review_user_prompt),
        }
        reviewer = _normalize_reviewer(raw)
        reviewer_declared_verdict = _text(reviewer.get("verdict"))
        verdict = _verdict(reviewer_declared_verdict)
        reviewer_summary = _text(reviewer.get("summary"))
        if not issues:
            # The deterministic compiler has exact physical endpoint evidence.
            # A zero-memory reviewer may add useful procurement/test advisories,
            # but it may not invent structural blockers that are absent from the
            # compiled graph. Preserve those claims as nonblocking review notes.
            uncorroborated = [item for item in _list(reviewer.get("blocking_issues")) if isinstance(item, Mapping)]
            advisories = [dict(item) for item in _list(reviewer.get("remaining_advisories")) if isinstance(item, Mapping)]
            for item in uncorroborated:
                advisories.append({
                    "code": _text(item.get("code") or item.get("rule_id") or item.get("issue_id") or "REVIEWER.UNSUPPORTED_STRUCTURAL_CLAIM"),
                    "message": _text(item.get("message")),
                    "subject_id": _text(item.get("subject_id")),
                    "source": "independent_reviewer_uncorroborated",
                    "blocking": False,
                })
            reviewer["blocking_issues"] = []
            reviewer["remaining_advisories"] = advisories
            verdict = "pass"
        if issues and verdict == "pass":
            verdict = "safe_patch" if operations else "architecture_change_required"
        elif reviewer_declared_verdict and not issues and verdict == "safe_patch" and not operations:
            # Documentation checks and physical acceptance tests are advisories,
            # not reasons to fabricate a patch or block a complete circuit.
            verdict = "pass"
        elif reviewer_declared_verdict and not issues and verdict == "architecture_change_required" and not _reviewer_claims_structural_blocker(reviewer):
            # The schematic reviewer does not reopen architecture-level sourcing,
            # current-budget, procurement, or physical-test questions after the
            # compiled circuit has no structural issue.
            verdict = "pass"
        record = {
            "cycle": cycle,
            "reviewer_context_id": context_id,
            "fresh_context": True,
            "zero_memory": True,
            "verdict": verdict,
            "summary": reviewer_summary,
            "issue_count_before": len(issues),
            "blocking_issues": deepcopy(_list(reviewer.get("blocking_issues"))[:30]),
            "remaining_advisories": deepcopy(_list(reviewer.get("remaining_advisories"))[:30]),
            "applied_operations": [],
            "review_diagnostics": review_diagnostics,
        }
        if verdict == "pass" and not issues:
            status = "approved"
            final_verdict = "pass"
            history.append(record)
            break
        if verdict == "safe_patch":
            requested = [_text(value) for value in _list(reviewer.get("operation_ids")) if _text(value)]
            selected = [operation_by_id[value] for value in requested if value in operation_by_id]
            if not selected and operations:
                selected = operations
            before_fingerprint = hashlib.sha256(json.dumps(_compact_plan(current), sort_keys=True, default=str).encode()).hexdigest()
            for operation in selected:
                applied = apply_compiler_operation(current, operation)
                record["applied_operations"].append({"operation_id": operation.get("operation_id"), "applied": applied})
            _refresh_diagnostics(current)
            after_issues = compiler_issues(current, architecture)
            record["issue_count_after"] = len(after_issues)
            history.append(record)
            after_fingerprint = hashlib.sha256(json.dumps(_compact_plan(current), sort_keys=True, default=str).encode()).hexdigest()
            if not after_issues:
                status = "approved"
                final_verdict = "pass"
                record["verdict_after_repair"] = "pass"
                record["stopping_reason"] = "safe_patch_cleared_authoritative_compiler_issues"
                break
            if after_fingerprint != before_fingerprint and len(after_issues) < len(issues) and after_fingerprint not in seen:
                seen.add(after_fingerprint)
                continue
            verdict = "architecture_change_required"
            record["stopping_reason"] = "bounded_compiler_patch_did_not_improve"
        if verdict == "architecture_change_required":
            electrical_only = bool(issues) and all(
                _text(item.get("scope")).lower() == "electrical_realization"
                or _text(item.get("code")).startswith(("SEMANTIC_NETLIST.", "PHYSICAL_TERMINAL.", "SUPPORT.", "PART.", "ERC."))
                for item in issues
            )
            record["recovery_plan"] = build_recovery_plan([item for item in issues if isinstance(item, Mapping)])
            status = "awaiting_electrical_realization" if electrical_only else "awaiting_architecture_change"
            final_verdict = "architecture_change_required"
            pending_proposal = None if electrical_only else (_dict(reviewer.get("proposal")) or {
                "title": "Architecture clarification required",
                "summary": reviewer_summary or "The logical architecture lacks information required by Electrical Realization.",
                "affected_component_ids": sorted({
                    _text(item.get("part_id") or item.get("subject_id"))
                    for item in issues
                    if _text(item.get("part_id") or item.get("subject_id"))
                }),
            })
            if not history or history[-1] is not record:
                history.append(record)
            break
    else:
        status = "max_cycles_reached"

    review = {
        "status": status,
        "verdict": final_verdict,
        "approved": status == "approved",
        "zero_memory_reviewer": True,
        "fresh_context_per_cycle": True,
        "cycles": history,
        "reviewer_summary": reviewer_summary,
        "pending_architecture_proposal": pending_proposal,
        "remaining_issues": compiler_issues(current, architecture),
        "review_diagnostics": deepcopy(history[-1].get("review_diagnostics", {})) if history else {},
        "recovery_plan": deepcopy(history[-1].get("recovery_plan", [])) if history else [],
    }
    current["compiler_review"] = deepcopy(review)
    current["generation_status"] = "complete" if review["approved"] else ("partial" if _list(current.get("nets")) else "needs_architecture_changes")
    return current, review


__all__ = [
    "COMPILER_VERSION",
    "apply_compiler_operation",
    "available_compiler_operations",
    "close_explicit_return_paths",
    "reconcile_explicit_return_connections",
    "compile_architecture_schematic",
    "compiler_issues",
    "explicit_pin_contention_operations",
    "resolve_architecture_pin_contentions",
    "resolve_explicit_pin_contentions",
    "review_compiled_schematic",
]
