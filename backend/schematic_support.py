"""Domain-agnostic support-network inference for editable schematics.

The architecture graph is intentionally kept as the source of functional truth.
This module inspects the *converted* schematic and derives only generic support
obligations that are implied by electrical interface semantics:

- local supply bypass/decoupling for active devices with explicit supply/return pins
- pull resistors for nets explicitly identified as open-drain/open-collector buses

It never keys off product names or project categories. Exact values remain
verification items because delivered modules and datasheets can supersede the
safe defaults used for editable first-pass schematics.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple


DEFAULT_DECOUPLING_VALUE = "100 nF"
DEFAULT_PULLUP_VALUE = "4.7 kOhm"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9+.-]+", "_", _text(value).lower()).strip("_")


def _part_text(part: Mapping[str, Any]) -> str:
    return " ".join(
        _text(part.get(key))
        for key in (
            "id",
            "label",
            "name",
            "type",
            "architectureType",
            "architectureLayer",
            "role",
            "description",
        )
        if _text(part.get(key))
    ).lower()


def _pin_text(pin: Mapping[str, Any]) -> str:
    return " ".join(
        _text(pin.get(key))
        for key in (
            "number",
            "label",
            "name",
            "function",
            "electrical_type",
            "electricalType",
            "source_pin_label",
        )
        if _text(pin.get(key))
    ).lower()


def _trace_points(trace: Any) -> List[Mapping[str, Any]]:
    if isinstance(trace, list):
        return [point for point in trace if isinstance(point, Mapping)]
    if isinstance(trace, Mapping):
        return [point for point in _list(trace.get("points")) if isinstance(point, Mapping)]
    return []


def _trace_meta(trace: Any) -> Mapping[str, Any]:
    return trace if isinstance(trace, Mapping) else {}


def _pin_id(part_id: str, pin: Mapping[str, Any], index: int) -> str:
    number = _text(pin.get("number")) or str(index + 1)
    return f"{part_id}-pin-{number}"


def _pin_kind(pin: Mapping[str, Any]) -> str:
    text = _pin_text(pin)
    compact = re.sub(r"\s+", "", text).upper()
    field_tokens = {
        re.sub(r"\s+", "", _text(pin.get(key))).upper()
        for key in ("number", "label", "name", "function", "source_pin_label")
        if _text(pin.get(key))
    }
    explicit = _text(pin.get("electrical_type") or pin.get("electricalType")).lower()
    if explicit in {"power_in", "power_input", "supply", "positive_supply"}:
        return "positive"
    if explicit in {"power_out", "power_output", "source_output"}:
        return "positive_output"
    if explicit == "power":
        return "positive"
    if explicit in {"ground", "power_return", "return", "negative_supply"}:
        return "return"
    if explicit in {"open_drain", "open-drain", "open_collector", "open-collector"}:
        return "open_drain"
    negative_tokens = {"-", "GND", "0V", "B-", "BAT-", "BATT-", "VBAT-", "BT-", "BT2.0-", "BT2-"}
    positive_tokens = {"+", "B+", "BAT+", "BATT+", "VBAT+", "BT+", "BT2.0+", "BT2+"}
    if compact in negative_tokens or field_tokens.intersection(negative_tokens):
        return "return"
    if compact in positive_tokens or field_tokens.intersection(positive_tokens):
        return "positive"
    if re.search(r"\b(gnd|ground|return|0v|vss|batt-|battery negative|negative terminal)\b", text):
        return "return"
    if re.search(r"\b(vcc|vdd|vbat|vbus|vin|supply|power|batt\+|battery positive|positive terminal|[0-9](?:\.[0-9]+)?v)\b", text):
        return "positive"
    if re.search(r"\b(open[-_ ]?drain|open[-_ ]?collector)\b", text):
        return "open_drain"
    return "signal"


def _is_passive_or_nonlocal_device(part: Mapping[str, Any]) -> bool:
    text = _part_text(part)
    part_type = _text(part.get("type")).lower()
    if part_type in {"resistor", "capacitor", "inductor", "vcc", "gnd", "connector", "blank_connector"}:
        return True
    return bool(
        re.search(
            r"\b(resistor|capacitor|inductor|passive|fuse|switch|connector|jack|"
            r"battery|cell|power source|wall supply|bench supply|generator|"
            r"speaker|motor|actuator|load|antenna|mechanical|enclosure|frame|tool)\b",
            text,
        )
    )


def _is_generated_support(part: Mapping[str, Any]) -> bool:
    return bool(part.get("generatedSupport") or part.get("autoSupport") or part.get("supportRequirementId"))


def _is_self_contained_module(part: Mapping[str, Any]) -> bool:
    if part.get("requiresExternalDecoupling") is True or part.get("requires_external_decoupling") is True:
        return False
    if any(
        part.get(key) is True
        for key in (
            "moduleLevel",
            "module_level",
            "selfContainedModule",
            "self_contained_module",
            "includesDecoupling",
            "includes_decoupling",
        )
    ):
        return True
    text = _part_text(part)
    if re.search(r"\b(bare|discrete|integrated circuit|ic|chip|soc|die|sensor ic|transceiver ic)\b", text):
        return False
    return bool(
        re.search(
            r"\b(development board|dev board|evaluation board|single-board|single board|pcb assembly|"
            r"breakout|carrier(?: board)?|controller board|compute module|sensor module|imu module|"
            r"camera module|power module|regulator module|converter module|motor driver|driver board|"
            r"nucleo|arduino|raspberry pi|openmv|sabertooth|pololu carrier|adafruit breakout|"
            r"stack|receiver|transmitter|handheld|radio controller|monitor|display unit|"
            r"commercial assembly|finished module|off[- ]the[- ]shelf module)\b",
            text,
        )
    )


def _trace_endpoint_pin_ids(trace: Any) -> Tuple[str, str]:
    pins = [_text(point.get("pinId")) for point in _trace_points(trace) if _text(point.get("pinId"))]
    if len(pins) < 2:
        return "", ""
    return pins[0], pins[-1]


def _net_semantics(trace: Any) -> str:
    meta = _trace_meta(trace)
    return " ".join(
        _text(meta.get(key))
        for key in (
            "netId",
            "netClass",
            "label",
            "kind",
            "wireKind",
            "fromPinLabel",
            "toPinLabel",
            "sourceArchitectureEdgeId",
        )
        if _text(meta.get(key))
    ).lower()


def _requires_pullup(text: str) -> bool:
    return bool(
        re.search(
            r"\b(sda|scl|i2c|i²c|smbus|smbclk|smbdata|one[-_ ]?wire|1[-_ ]?wire|"
            r"open[-_ ]?drain|open[-_ ]?collector)\b",
            text,
        )
    )


def _preferred_supply_pin(pin_ids: Sequence[str], pin_details: Mapping[str, Mapping[str, Any]]) -> str:
    if not pin_ids:
        return ""

    def rank(pin_id: str) -> Tuple[int, str]:
        text = _pin_text(pin_details.get(pin_id, {}))
        if re.search(r"\b(1v8|1\.8v)\b", text):
            return (0, pin_id)
        if re.search(r"\b(3v3|3\.3v)\b", text):
            return (1, pin_id)
        if re.search(r"\b(5v|5\.0v)\b", text):
            return (2, pin_id)
        if re.search(r"\b(vcc|vdd)\b", text):
            return (3, pin_id)
        if re.search(r"\b(vbat|vbus|vin)\b", text):
            return (4, pin_id)
        return (5, pin_id)

    return sorted(pin_ids, key=rank)[0]


def infer_support_requirements(
    schematic_state: Mapping[str, Any] | None,
) -> Dict[str, Any]:
    state = schematic_state if isinstance(schematic_state, Mapping) else {}
    parts = [
        part for part in _list(state.get("schematicParts"))
        if isinstance(part, Mapping) and not part.get("visualOnly")
    ]
    traces = [
        trace for trace in _list(state.get("traces"))
        if not (isinstance(trace, Mapping) and trace.get("visualOnly"))
    ]

    part_by_id: Dict[str, Mapping[str, Any]] = {}
    pin_to_part: Dict[str, str] = {}
    pin_details: Dict[str, Mapping[str, Any]] = {}
    pins_by_part: MutableMapping[str, List[str]] = defaultdict(list)
    for part in parts:
        part_id = _text(part.get("id"))
        if not part_id:
            continue
        part_by_id[part_id] = part
        for index, raw_pin in enumerate(_list(part.get("pins"))):
            pin = raw_pin if isinstance(raw_pin, Mapping) else {"number": index + 1, "label": raw_pin}
            pin_id = _pin_id(part_id, pin, index)
            pin_to_part[pin_id] = part_id
            pin_details[pin_id] = pin
            pins_by_part[part_id].append(pin_id)

    pin_nets: MutableMapping[str, set[str]] = defaultdict(set)
    pin_incoming: MutableMapping[str, int] = defaultdict(int)
    pin_outgoing: MutableMapping[str, int] = defaultdict(int)
    net_pins: MutableMapping[str, set[str]] = defaultdict(set)
    net_semantics: MutableMapping[str, List[str]] = defaultdict(list)
    for index, trace in enumerate(traces):
        start_pin, end_pin = _trace_endpoint_pin_ids(trace)
        meta = _trace_meta(trace)
        net_id = _text(meta.get("netId")) or f"TRACE:{index + 1}"
        if start_pin:
            pin_nets[start_pin].add(net_id)
            net_pins[net_id].add(start_pin)
            pin_outgoing[start_pin] += 1
        if end_pin:
            pin_nets[end_pin].add(net_id)
            net_pins[net_id].add(end_pin)
            pin_incoming[end_pin] += 1
        net_semantics[net_id].append(_net_semantics(trace))

    support_parts = [part for part in parts if _is_generated_support(part) or _text(part.get("type")).lower() in {"resistor", "capacitor"}]
    support_net_pairs: MutableMapping[str, set[frozenset[str]]] = defaultdict(set)
    for part in support_parts:
        part_id = _text(part.get("id"))
        nets: List[str] = []
        for pin_id in pins_by_part.get(part_id, []):
            nets.extend(sorted(pin_nets.get(pin_id, set())))
        unique_nets = sorted(set(nets))
        if len(unique_nets) >= 2:
            support_net_pairs[_text(part.get("type")).lower()].add(frozenset(unique_nets[:2]))

    requirements: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()

    # One local decoupling requirement per active device supply domain.
    for part_id, part in part_by_id.items():
        if _is_passive_or_nonlocal_device(part) or _is_self_contained_module(part):
            continue
        pin_ids = pins_by_part.get(part_id, [])
        positive_pins = [
            pin_id for pin_id in pin_ids
            if _pin_kind(pin_details.get(pin_id, {})) == "positive"
            and (
                pin_incoming.get(pin_id, 0) > 0
                or pin_outgoing.get(pin_id, 0) == 0
            )
        ]
        return_pins = [pin_id for pin_id in pin_ids if _pin_kind(pin_details.get(pin_id, {})) == "return"]
        if not positive_pins or not return_pins:
            continue

        return_pin = return_pins[0]
        return_nets = sorted(pin_nets.get(return_pin, set()))
        if not return_nets:
            continue
        return_net = return_nets[0]

        for positive_pin in positive_pins:
            positive_nets = sorted(pin_nets.get(positive_pin, set()))
            if not positive_nets:
                continue
            positive_net = positive_nets[0]
            if positive_net == return_net:
                continue
            if frozenset((positive_net, return_net)) in support_net_pairs.get("capacitor", set()):
                continue
            requirement_id = f"SUPPORT.DECOUPLING:{part_id}:{_token(positive_net)}"
            if requirement_id in seen_ids:
                continue
            seen_ids.add(requirement_id)
            requirements.append({
                "id": requirement_id,
                "kind": "decoupling",
                "componentType": "capacitor",
                "label": DEFAULT_DECOUPLING_VALUE,
                "targetPartId": part_id,
                "targetPartLabel": _text(part.get("label") or part.get("name") or part_id),
                "positivePinId": positive_pin,
                "returnPinId": return_pin,
                "positiveNetId": positive_net,
                "returnNetId": return_net,
                "required": True,
                "confidence": 1.0,
                "provenance": "deterministic_support_policy",
                "reason": "An active device with explicit supply and return pins needs a local high-frequency bypass path.",
                "verification": "Confirm the device or module datasheet and place the capacitor physically close to the supply pins.",
            })

    # Pull resistors are inferred only from explicit open-drain/open-collector semantics.
    pullup_nets: Dict[str, str] = {}
    unresolved_pullup_nets: set[str] = set()
    satisfied_pullup_nets: set[str] = set()
    for pin_id, details in pin_details.items():
        part_id = pin_to_part.get(pin_id, "")
        combined = f"{_pin_text(details)} {' '.join(net_semantics.get(next(iter(pin_nets.get(pin_id, set())), ''), []))}"
        if _pin_kind(details) == "open_drain" or _requires_pullup(combined):
            for net_id in sorted(pin_nets.get(pin_id, set())):
                pullup_nets.setdefault(net_id, pin_id)

    for signal_net, signal_pin in sorted(pullup_nets.items()):
        signal_part_id = pin_to_part.get(signal_pin, "")
        signal_part = part_by_id.get(signal_part_id, {})
        supply_candidates = [
            pin_id
            for pin_id in pins_by_part.get(signal_part_id, [])
            if _pin_kind(pin_details.get(pin_id, {})) in {"positive", "positive_output"} and pin_nets.get(pin_id)
        ]
        if not supply_candidates:
            # Search another device on the same signal net for a compatible local logic rail.
            related_parts = {
                pin_to_part.get(pin_id, "")
                for pin_id in net_pins.get(signal_net, set())
                if pin_to_part.get(pin_id, "")
            }
            for related_part_id in related_parts:
                supply_candidates.extend(
                    pin_id
                    for pin_id in pins_by_part.get(related_part_id, [])
                    if _pin_kind(pin_details.get(pin_id, {})) in {"positive", "positive_output"} and pin_nets.get(pin_id)
                )
        supply_pin = _preferred_supply_pin(supply_candidates, pin_details)
        if not supply_pin:
            unresolved_pullup_nets.add(signal_net)
            continue
        supply_net = sorted(pin_nets.get(supply_pin, set()))[0]
        if supply_net == signal_net:
            continue
        if frozenset((signal_net, supply_net)) in support_net_pairs.get("resistor", set()):
            satisfied_pullup_nets.add(signal_net)
            continue
        requirement_id = f"SUPPORT.PULLUP:{_token(signal_net)}"
        if requirement_id in seen_ids:
            continue
        seen_ids.add(requirement_id)
        requirements.append({
            "id": requirement_id,
            "kind": "pullup",
            "componentType": "resistor",
            "label": DEFAULT_PULLUP_VALUE,
            "targetPartId": signal_part_id,
            "targetPartLabel": _text(signal_part.get("label") or signal_part.get("name") or signal_part_id),
            "signalPinId": signal_pin,
            "supplyPinId": supply_pin,
            "signalNetId": signal_net,
            "supplyNetId": supply_net,
            "required": True,
            "confidence": 1.0,
            "provenance": "deterministic_support_policy",
            "reason": "The net is explicitly identified as open-drain/open-collector and therefore needs a defined inactive level.",
            "verification": "Confirm the logic rail and resistor value against bus capacitance, speed, and the connected-device datasheets.",
        })

    pullup_requirements = [item for item in requirements if item.get("kind") == "pullup"]
    support_decisions: List[Dict[str, Any]] = []
    model_decisions = [
        item for item in _list(state.get("schematicSupportDecisions"))
        if isinstance(item, Mapping)
    ]
    for requirement in [item for item in requirements if item.get("kind") == "decoupling"]:
        target_part_id = _text(requirement.get("targetPartId"))
        target_part = part_by_id.get(target_part_id, {})
        target_aliases = {
            target_part_id,
            _text(target_part.get("architectureNodeId")),
            *[_text(value) for value in _list(target_part.get("architectureNodeIds"))],
        }
        model_match = next((
            item for item in model_decisions
            if _text(item.get("kind")).lower() == "decoupling"
            and (not _list(item.get("target_ids")) or target_aliases.intersection({_text(value) for value in _list(item.get("target_ids"))}))
        ), None)
        model_decision = _text((model_match or {}).get("decision"))
        contradicts = bool(model_decision and re.search(r"\b(no|none|not required|do not add|without)\b", model_decision, flags=re.IGNORECASE))
        support_decisions.append({
            "kind": "decoupling",
            "status": "required_pending",
            "required": True,
            "target_part_id": target_part_id,
            "value": _text(requirement.get("label")) or DEFAULT_DECOUPLING_VALUE,
            "model_decision": model_decision or "not_provided",
            "effective_decision": "required",
            "override_source": "deterministic_support_policy" if contradicts else "",
            "reason": _text(requirement.get("reason")),
            "provenance": "deterministic_support_policy",
        })
    if pullup_requirements:
        support_decisions.append({
            "kind": "pullup",
            "status": "required_pending",
            "required": True,
            "net_ids": sorted({_text(item.get("signalNetId")) for item in pullup_requirements if _text(item.get("signalNetId"))}),
            "reason": "Explicit open-drain/open-collector interface evidence requires pull-up networks.",
            "provenance": "deterministic_support_policy",
        })
    if satisfied_pullup_nets:
        support_decisions.append({
            "kind": "pullup",
            "status": "required_materialized",
            "required": True,
            "net_ids": sorted(satisfied_pullup_nets),
            "reason": "Existing resistor networks already satisfy the explicit open-drain pull-up requirement.",
            "provenance": "deterministic_support_policy",
        })
    if unresolved_pullup_nets:
        support_decisions.append({
            "kind": "pullup",
            "status": "unresolved_missing_evidence",
            "required": None,
            "net_ids": sorted(unresolved_pullup_nets),
            "reason": "Open-drain behavior is present, but no verified compatible supply rail is available.",
            "provenance": "deterministic_support_policy",
        })
    if not pullup_nets:
        support_decisions.append({
            "kind": "pullup",
            "status": "not_required",
            "required": False,
            "net_ids": [],
            "reason": "Pull-ups are not required from the available interface evidence; no open-drain or open-collector net is represented.",
            "provenance": "deterministic_support_policy",
        })

    return {
        "requirements": requirements,
        "decisions": support_decisions,
        "counts": {
            "decoupling": sum(1 for item in requirements if item.get("kind") == "decoupling"),
            "pullup": sum(1 for item in requirements if item.get("kind") == "pullup"),
        },
    }


def support_value_review_issues(schematic_state: Mapping[str, Any] | None) -> List[Dict[str, Any]]:
    state = schematic_state if isinstance(schematic_state, Mapping) else {}
    issues: List[Dict[str, Any]] = []
    for part in _list(state.get("schematicParts")):
        if not isinstance(part, Mapping) or not part.get("generatedSupport"):
            continue
        requirement_id = _text(part.get("supportRequirementId"))
        kind = _text(part.get("supportKind"))
        target_part_id = _text(part.get("targetPartId"))
        if not requirement_id or kind not in {"decoupling", "pullup"}:
            continue
        label = _text(part.get("label") or part.get("name"))
        issues.append({
            "code": "SCHEMATIC.SUPPORT_VALUE_VERIFY",
            "severity": "verification",
            "message": (
                f"Confirm the generated {kind} value {label or 'and placement'} against the exact connected-device datasheets."
            ),
            "subject_id": _text(part.get("id")) or requirement_id,
            "subject_type": "component",
            "subject_label": label or kind.title(),
            "focus": {
                "kind": "component",
                "partId": _text(part.get("id")),
                "targetPartId": target_part_id,
                "supportRequirementId": requirement_id,
            },
        })
    return issues
