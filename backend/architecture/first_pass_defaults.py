"""Deterministic first-pass engineering defaults.

This module closes common, topology-safe omissions before the authoritative
architecture validator runs.  It does not claim datasheet verification or
invent a branded part number.  It selects one explicit specification baseline,
keeps alternative specifications as options, materializes required passives in
the live graph, and records a provisional power-budget calculation when the
architecture already contains enough sizing inputs.
"""

from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple

from .peripheral_defaults import repair_unambiguous_peripheral_harnesses


def _list(value: Any) -> List[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _text(*values: Any) -> str:
    return " ".join(str(value or "") for value in values).strip()


def _token(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def _slug(value: Any, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")
    return cleaned or fallback


def _unique_id(existing: set[str], desired: str) -> str:
    candidate = _slug(desired)
    if candidate not in existing:
        existing.add(candidate)
        return candidate
    index = 2
    while f"{candidate}_{index}" in existing:
        index += 1
    result = f"{candidate}_{index}"
    existing.add(result)
    return result


_PLACEHOLDER_RE = re.compile(
    r"^\s*(?:tbd|to be determined|unselected|selection pending|pending selection|"
    r"select(?:ed)? after[^:;]*|specified after[^:;]*|choose(?: one)?|select(?: one| a| an)?)\s*[:;,-]*\s*",
    re.IGNORECASE,
)

_CHOICE_UNCERTAINTY_RE = re.compile(
    r"(?:selected material is unresolved|mutually exclusive or non-exact alternatives|"
    r"must be chosen before buildability|unresolved.*bom|selection pending)",
    re.IGNORECASE,
)

_SERIES_POWER_SWITCH_RE = re.compile(
    r"\b(?:drive|motor|traction|main|battery|safety)?[ -]*(?:dc[ -]*)?contactor\b|"
    r"\b(?:main|traction|motor|battery|safety)[ -]*(?:power[ -]*)?relay\b|"
    r"\b(?:emergency[ -]?stop|e[ -]?stop)[ -]*(?:disconnect|relay|contactor)\b|"
    r"\b(?:high[ -]?current|traction|motor|battery)[ -]*(?:disconnect|power switch)\b",
    re.IGNORECASE,
)

_LOAD_DRIVER_IDENTITY_RE = re.compile(
    r"\b(?:relay driver|contactor driver|coil driver|motor driver|h[ -]?bridge|electronic speed controller|esc)\b",
    re.IGNORECASE,
)

_SAFETY_CONTROL_RE = re.compile(
    r"\b(?:watchdog|safety relay|safety interlock|hardware interlock|drive enable|"
    r"motor enable|emergency[ -]?stop|e[ -]?stop|supervisor)\b",
    re.IGNORECASE,
)

_COIL_PIN_RE = re.compile(r"\b(?:coil|a1|a2|coil\+|coil-|coil_pos|coil_neg)\b", re.IGNORECASE)


def _clean_candidate(value: Any) -> str:
    candidate = _PLACEHOLDER_RE.sub("", _token(value))
    candidate = re.sub(r"^a\s+", "", candidate, flags=re.IGNORECASE)
    candidate = re.sub(r"\s+", " ", candidate).strip(" ;,:-")
    return candidate


def _material_blob(material: Mapping[str, Any]) -> str:
    return _text(
        material.get("id"), material.get("name"), material.get("category"),
        material.get("exact_part"), material.get("why"), material.get("notes"),
    ).lower()


def _is_external(material: Mapping[str, Any]) -> bool:
    return str(material.get("selected_status") or "").strip().lower() == "external" or bool(
        re.search(r"\b(?:external interface|user[- ]owned|customer supplied|existing device)\b", _material_blob(material))
    )


def _default_passive_spec(material: Mapping[str, Any], architecture: Mapping[str, Any]) -> str:
    blob = _material_blob(material)
    architecture_blob = _text(
        architecture.get("title"), architecture.get("summary"), architecture.get("assumptions"),
        *(_material_blob(item) for item in _list(architecture.get("materials")) if isinstance(item, Mapping)),
    ).lower()
    if re.search(r"\bi2c\b", blob) and re.search(r"pull[ -]?up", blob):
        rail = "3.3 V" if re.search(r"\b3(?:\.3)?\s*v\b|3v3", architecture_blob) else "5 V"
        return f"2 × 4.7 kΩ, 1%, 0.125 W pull-up resistors to the {rail} I2C rail"
    if "capacitor" in blob and re.search(r"\b(?:bulk|bulk capacitance|low[- ]?esr|electrolytic|motor|driver|esc|traction|battery|vbat|input|supply)\b", blob):
        voltage = 50 if re.search(r"\b(?:24|28|29(?:\.2)?)\s*v\b|24v", architecture_blob) else 35
        return f"1000 µF, {voltage} V, 105 °C low-ESR electrolytic capacitor"
    if "decoupling" in blob or "bypass capacitor" in blob:
        return "0.1 µF, 50 V, X7R ceramic decoupling capacitor"
    return ""


def resolve_first_pass_bom_selections(architecture: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """Select one explicit specification while preserving alternatives as options.

    A custom chassis, wheel/hub specification, passive value, wiring harness, or
    other specification-controlled item is still a real first-pass selection;
    it does not need a brand SKU to avoid being misclassified as an unresolved
    topology.  Exact supplier validation remains unverified.
    """
    for material in _list(architecture.get("materials")):
        if not isinstance(material, MutableMapping) or material.get("required") is False or _is_external(material):
            continue

        status = str(material.get("selected_status") or "selected").strip().lower().replace("-", "_")
        alternatives = [deepcopy(item) for item in _list(material.get("alternatives")) if _token(item)]
        existing_options = [deepcopy(item) for item in _list(material.get("selection_options")) if _token(item)]
        exact_part = _token(material.get("exact_part"))
        placeholder = bool(_PLACEHOLDER_RE.match(exact_part)) or not exact_part
        unresolved_status = status in {"uncertain", "alternative", "rejected", "unresolved", "needs_selection"}
        choice_text = bool(re.search(r"\b(?:choose|either|option)\b|\s+or\s+", exact_part, re.IGNORECASE))
        needs_selection = placeholder or unresolved_status or bool(alternatives) or choice_text
        if not needs_selection:
            continue

        option_values: List[Any] = []
        for item in [*existing_options, *alternatives]:
            if isinstance(item, Mapping):
                label = _clean_candidate(item.get("exact_part") or item.get("label") or item.get("name"))
                if label and len(label) > 5:
                    normalized_option = {**deepcopy(dict(item)), "label": label}
                    if normalized_option not in option_values:
                        option_values.append(normalized_option)
                continue
            label = _clean_candidate(item)
            if (
                label
                and len(label) > 5
                and label.lower() not in {"unselected", "fabricated", "purchased", "higher", "minimum"}
                and not re.fullmatch(r"(?:or )?(?:higher|greater|minimum)", label, re.IGNORECASE)
            ):
                if label not in option_values:
                    option_values.append(label)

        preferred = material.get("recommended_option") or material.get("recommended_exact_part")
        if not preferred and alternatives:
            first = alternatives[0]
            preferred = first.get("exact_part") or first.get("label") or first.get("name") if isinstance(first, Mapping) else first
        candidate = _clean_candidate(preferred or exact_part or material.get("name"))
        passive_default = _default_passive_spec(material, architecture)
        if passive_default:
            candidate = passive_default
        if not candidate:
            candidate = _token(material.get("name")) or str(material.get("id") or "Specification-controlled item")

        material["exact_part"] = candidate
        material["selected_status"] = "selected"
        material["alternatives"] = []
        material["selection_options"] = option_values
        material["provisional_selection"] = True
        material["selection_basis"] = "Maverick first-pass engineering default derived from the stated requirements and topology."
        material["verification_status"] = "unverified"
        material["generic_topology_valid"] = True
        material["safe_generic_graph"] = True

        retained_uncertainty = []
        for item in _list(material.get("uncertainty")):
            uncertainty_text = _token(item.get("issue") if isinstance(item, Mapping) else item)
            if uncertainty_text and not _CHOICE_UNCERTAINTY_RE.search(uncertainty_text):
                retained_uncertainty.append(deepcopy(item))
        material["uncertainty"] = retained_uncertainty

        note = _token(material.get("notes"))
        baseline_note = "Maverick selected this as the provisional baseline; supplier evidence may refine it without changing the current topology."
        if baseline_note.lower() not in note.lower():
            material["notes"] = f"{note} {baseline_note}".strip()
    return architecture


def _edge_blob(edge: Mapping[str, Any]) -> str:
    return _text(
        edge.get("label"), edge.get("interface"), edge.get("wire"), edge.get("wire_label"),
        edge.get("net_name"), edge.get("net_id"), edge.get("from_pin"), edge.get("to_pin"),
        edge.get("classification"), edge.get("wire_kind"), edge.get("protocol"), edge.get("signal_role"),
    ).lower()


def _is_ground_edge(edge: Mapping[str, Any]) -> bool:
    return bool(re.search(r"\b(?:gnd|ground|return|0v|vss|bat[-_ ]?negative|battery[-_ ]?negative)\b", _edge_blob(edge)))


def _is_positive_edge(edge: Mapping[str, Any]) -> bool:
    blob = _edge_blob(edge)
    return not _is_ground_edge(edge) and bool(re.search(
        r"\b(?:vbat|vin|vcc|vdd|positive|supply|rail|traction|logic|power|[0-9]+(?:\.[0-9]+)?v)\b", blob
    ))


def _is_i2c_edge(edge: Mapping[str, Any]) -> bool:
    return str(edge.get("protocol") or "").strip().lower() == "i2c" or bool(
        re.search(r"\b(?:i2c|sda|scl)\b", _edge_blob(edge))
    )


def _i2c_role(edge: Mapping[str, Any]) -> str:
    blob = _edge_blob(edge)
    if re.search(r"\bsda\b", blob):
        return "sda"
    if re.search(r"\bscl\b", blob):
        return "scl"
    return ""


def _component_blob(component: Mapping[str, Any]) -> str:
    return _text(
        component.get("id"), component.get("label"), component.get("name"), component.get("type"),
        component.get("category"), component.get("role"), component.get("description"), component.get("voltage"),
    ).lower()


def _component_identity(component: Mapping[str, Any]) -> str:
    return _text(
        component.get("id"), component.get("label"), component.get("name"),
        component.get("type"), component.get("category"), component.get("part_id"),
        component.get("exact_part"), component.get("role"), component.get("description"),
    )


def _is_series_power_switch(component: Mapping[str, Any]) -> bool:
    identity = _component_identity(component)
    return bool(_SERIES_POWER_SWITCH_RE.search(identity)) and not bool(_LOAD_DRIVER_IDENTITY_RE.search(identity))


def _pin_list(component: Mapping[str, Any]) -> List[str]:
    pins: List[str] = []
    for value in _list(component.get("pins")):
        if isinstance(value, Mapping):
            value = value.get("id") or value.get("name") or value.get("label")
        if _token(value):
            pins.append(_token(value))
    for interface in _list(component.get("typed_interfaces")):
        if isinstance(interface, Mapping):
            for key in ("pin", "pin_id", "id", "name", "label"):
                if _token(interface.get(key)):
                    pins.append(_token(interface.get(key)))
                    break
    return pins


def _coil_pin(component: Mapping[str, Any], positive: bool) -> str:
    pins = _pin_list(component)
    for pin in pins:
        normalized = re.sub(r"\s+", "", pin.lower())
        if positive and (
            "+" in normalized
            or "positive" in normalized
            or "pos" in normalized
            or normalized in {"a1", "coil1", "coil_1"}
        ):
            return pin
        if not positive and (
            "-" in normalized
            or "negative" in normalized
            or "neg" in normalized
            or normalized in {"a2", "coil2", "coil_2"}
        ):
            return pin
    coil_pins = [pin for pin in pins if "coil" in pin.lower() or pin.lower() in {"a1", "a2"}]
    if coil_pins:
        return coil_pins[0 if positive else min(1, len(coil_pins) - 1)]
    return "COIL+" if positive else "COIL-"


def _edge_uses_coil_pin(edge: Mapping[str, Any], component_id: str) -> bool:
    pin = _endpoint_pin(edge, component_id)
    return bool(_COIL_PIN_RE.search(pin)) or bool(re.search(r"\bcoil\b", _edge_blob(edge), re.IGNORECASE))


def _best_shared_net_provider(
    components: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    *,
    ground: bool,
    exclude_id: str,
) -> Tuple[str, str, str]:
    by_id = {str(item.get("id")): item for item in components if item.get("id")}
    candidates: List[Tuple[int, str, str, str]] = []
    for edge in edges:
        if ground and not _is_ground_edge(edge):
            continue
        if not ground and not _is_positive_edge(edge):
            continue
        source = str(edge.get("from") or edge.get("from_component_id") or "")
        target = str(edge.get("to") or edge.get("to_component_id") or "")
        for provider in (source, target):
            if not provider or provider == exclude_id:
                continue
            peer = by_id.get(provider, {})
            identity = _component_identity(peer).lower()
            score = 0
            if re.search(r"\b(?:ground bus|return bus|power distribution|distribution block)\b", identity):
                score += 6
            if re.search(r"\b(?:battery|power source|regulator|converter|fuse|protected)\b", identity):
                score += 4
            if re.search(r"\b(?:controller|sensor|actuator|motor)\b", identity):
                score -= 2
            if provider == source:
                score += 1
            pin = _endpoint_pin(edge, provider) or ("GND" if ground else "VOUT+")
            net = _edge_net(edge, "GND_COMMON" if ground else "PROTECTED_POWER")
            candidates.append((score, provider, pin, net))
    if not candidates:
        return "", "", ""
    _, provider, pin, net = sorted(candidates, key=lambda item: item[0], reverse=True)[0]
    return provider, pin, net


def _best_safety_enable_provider(
    components: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    contactor_id: str,
) -> Tuple[str, str, str]:
    by_id = {str(item.get("id")): item for item in components if item.get("id")}
    candidates: List[Tuple[int, str, str, str]] = []
    for component in components:
        component_id = str(component.get("id") or "")
        if not component_id or component_id == contactor_id or not _SAFETY_CONTROL_RE.search(_component_identity(component)):
            continue
        incident = _incident(edges, component_id)
        score = 5
        if re.search(r"\b(?:watchdog|hardware interlock|safety relay)\b", _component_identity(component), re.IGNORECASE):
            score += 3
        output_pin = "SAFE_OUT"
        net = "CONTACTOR_COIL_ENABLE"
        for edge in incident:
            blob = _edge_blob(edge)
            if re.search(r"\b(?:safe|enable|coil|contactor|relay|permission)\b", blob):
                output_pin = _endpoint_pin(edge, component_id) or output_pin
                net = _edge_net(edge, net)
                score += 2
                if str(edge.get("from") or edge.get("from_component_id") or "") == component_id:
                    score += 1
        if output_pin == "SAFE_OUT":
            for pin in _pin_list(component):
                if re.search(r"\b(?:safe|enable|relay_no|no|out|permission)\b", pin, re.IGNORECASE):
                    output_pin = pin
                    break
        candidates.append((score, component_id, output_pin, net))
    if candidates:
        _, provider, pin, net = sorted(candidates, key=lambda item: item[0], reverse=True)[0]
        return provider, pin, net
    # Do not energize a safety contactor directly from an arbitrary protected
    # rail.  Without an existing watchdog/interlock/E-stop authority, preserve
    # the main-contact topology and expose implementation options instead.
    return "", "", ""


def normalize_series_power_switches(architecture: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """Normalize contactors/series disconnects and complete safe coil references.

    A series contactor is not a motor/load driver.  Its LINE/LOAD contacts can
    carry a positive rail without a ground terminal, while its coil is a
    separate low-current load.  Treating the whole block as a generic Driver
    creates duplicate POWER.MISSING_RETURN and DRIVER.MISSING_POWER blockers.
    This pass separates those semantics, reuses the existing safety-enable and
    common-return nets when available, and otherwise records bounded design
    options instead of inventing a verified product topology.
    """
    components = architecture.setdefault("components", [])
    edges = architecture.setdefault("connections", [])
    existing_connection_ids = {
        str(item.get("id")) for item in edges if isinstance(item, Mapping) and item.get("id")
    }
    architecture_options = architecture.setdefault("first_pass_design_options", [])

    for component in components:
        if not isinstance(component, MutableMapping) or not _is_series_power_switch(component):
            continue
        component_id = str(component.get("id") or "")
        if not component_id:
            continue

        original_type = _token(component.get("type") or component.get("category"))
        if original_type and original_type.lower() != "power switch":
            component.setdefault("original_type", original_type)
        component["type"] = "Power Switch"
        component["category"] = "Power Switch"
        component["normalized_category"] = "power_switch"
        component["driver"] = False
        component["load_driver"] = False
        component["power_switch"] = True
        component["main_contacts_passive"] = True
        component["switching_model"] = "series_main_contacts_plus_separate_coil"
        capabilities = [
            value for value in _list(component.get("capabilities"))
            if _token(value).lower().replace(" ", "_") not in {"driver", "load_driver"}
        ]
        for capability in ("power_switching", "safety_control"):
            if capability not in capabilities:
                capabilities.append(capability)
        component["capabilities"] = capabilities

        incident = _incident(edges, component_id)
        coil_positive = next((edge for edge in incident if _edge_uses_coil_pin(edge, component_id) and _is_positive_edge(edge)), None)
        coil_return = next((edge for edge in incident if _edge_uses_coil_pin(edge, component_id) and _is_ground_edge(edge)), None)

        if not coil_positive:
            provider, provider_pin, net = _best_safety_enable_provider(components, edges, component_id)
            if provider:
                coil_positive = _make_connection(
                    _unique_id(existing_connection_ids, f"{component_id}_coil_enable"),
                    provider,
                    component_id,
                    source_pin=provider_pin,
                    target_pin=_coil_pin(component, True),
                    net_id=net or "CONTACTOR_COIL_ENABLE",
                    label=net or "CONTACTOR_COIL_ENABLE",
                    classification="positive_power",
                    signal_role="safety_enable",
                )
                coil_positive["kind"] = "safety"
                coil_positive["primary_kind"] = "safety"
                coil_positive["reason"] = "Provisional fail-safe contactor-coil feed derived from the existing safety-control or protected-power path."
                edges.append(coil_positive)

        if not coil_return:
            provider, provider_pin, net = _best_shared_net_provider(
                components, edges, ground=True, exclude_id=component_id
            )
            if provider:
                coil_return = _make_connection(
                    _unique_id(existing_connection_ids, f"{component_id}_coil_return"),
                    provider,
                    component_id,
                    source_pin=provider_pin,
                    target_pin=_coil_pin(component, False),
                    net_id=net or "GND_COMMON",
                    label=net or "GND_COMMON",
                    classification="ground_return",
                    signal_role="coil_return",
                )
                coil_return["reason"] = "Provisional contactor-coil return tied to the existing common source reference."
                edges.append(coil_return)

        coil_complete = bool(coil_positive and coil_return)
        component["coil_control_status"] = "provisional_connected" if coil_complete else "provisional_option_required"
        component["provisional_selection"] = True
        component["verification_status"] = "unverified"
        requirements = dict(component.get("power_requirements") or {})
        requirements["requires_positive_supply"] = coil_complete
        requirements["requires_return"] = coil_complete
        requirements["self_powered"] = False
        component["power_requirements"] = requirements

        options = [
            {
                "id": f"{component_id}_24v_fail_safe_coil",
                "label": "24 V fail-safe coil through watchdog/interlock",
                "recommended": True,
                "rationale": "Uses a normally de-energized contactor and the existing common return so loss of control power removes traction authority.",
            },
            {
                "id": f"{component_id}_low_side_driver",
                "label": "Low-side protected coil driver with flyback suppression",
                "recommended": False,
                "rationale": "Use when the watchdog output cannot directly carry coil current; preserves the same fail-safe behavior with a rated driver stage.",
            },
            {
                "id": f"{component_id}_integrated_safety_module",
                "label": "Integrated safety relay and contactor module",
                "recommended": False,
                "rationale": "Use when procurement favors a certified integrated module rather than separate interlock and coil-driver parts.",
            },
        ]
        component["design_options"] = options
        if not any(item.get("subject_id") == component_id for item in architecture_options if isinstance(item, Mapping)):
            architecture_options.append({
                "subject_id": component_id,
                "title": f"{_token(component.get('label')) or component_id} coil-control implementation",
                "selected_option_id": options[0]["id"],
                "options": deepcopy(options),
                "status": "provisional_selected" if coil_complete else "provisional_topology_only",
            })
    return architecture


def _is_driver(component: Mapping[str, Any]) -> bool:
    identity = _text(
        component.get("id"), component.get("label"), component.get("name"),
        component.get("type"), component.get("category"),
    ).lower()
    if re.search(r"\b(?:contactor|relay|switch|interlock)\b", identity):
        return False
    return bool(
        re.search(r"\b(?:motor driver|h[- ]?bridge|traction driver|dual[- ]channel driver|esc)\b", identity)
        or str(component.get("type") or "").strip().lower() == "driver"
        or str(component.get("category") or "").strip().lower() == "driver"
    )


def _is_controller(component: Mapping[str, Any]) -> bool:
    return bool(re.search(r"\b(?:controller|microcontroller|mcu|stm32|arduino|processor|computer)\b", _component_blob(component)))


def _material_represented(material_id: str, components: Sequence[Mapping[str, Any]]) -> bool:
    for component in components:
        if material_id in {
            str(component.get("part_id") or ""), str(component.get("bom_part_id") or ""),
            str(component.get("source_material_id") or ""), str(component.get("_source_material_id") or ""),
        }:
            return True
    return False


def _incident(edges: Sequence[Mapping[str, Any]], component_id: str) -> List[Mapping[str, Any]]:
    return [edge for edge in edges if str(edge.get("from") or edge.get("from_component_id") or "") == component_id or str(edge.get("to") or edge.get("to_component_id") or "") == component_id]


def _endpoint_pin(edge: Mapping[str, Any], component_id: str) -> str:
    if str(edge.get("from") or edge.get("from_component_id") or "") == component_id:
        return _token(edge.get("from_pin") or edge.get("source_pin"))
    return _token(edge.get("to_pin") or edge.get("target_pin"))


def _edge_net(edge: Mapping[str, Any], fallback: str) -> str:
    return _token(edge.get("net_id") or edge.get("net_name") or edge.get("wire_label") or edge.get("wire") or edge.get("label")) or fallback


def _make_connection(
    connection_id: str,
    source_id: str,
    target_id: str,
    *,
    source_pin: str,
    target_pin: str,
    net_id: str,
    label: str,
    classification: str,
    protocol: str = "",
    signal_role: str = "",
) -> Dict[str, Any]:
    kind = "data" if protocol else "resource"
    wire_kind = "data" if protocol else "power"
    return {
        "id": connection_id,
        "from": source_id,
        "to": target_id,
        "from_component_id": source_id,
        "to_component_id": target_id,
        "label": label,
        "interface": label,
        "kind": kind,
        "primary_kind": kind,
        "wire_kind": wire_kind,
        "classification": classification,
        "connection_kind": classification,
        "protocol": protocol or None,
        "signal_role": signal_role,
        "from_pin": source_pin,
        "to_pin": target_pin,
        "source_pin": source_pin,
        "target_pin": target_pin,
        "net_id": net_id,
        "net_name": net_id,
        "wire_label": label,
        "wire": label,
        "direction": "output",
        "compatibility_status": "unverified",
        "reason": "Deterministically materialized from a required first-pass support circuit.",
        "assumptions": [],
        "confidence": 0.9,
        "inferred": True,
    }


def _common_i2c_rail(
    components: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    participant_ids: set[str],
) -> Tuple[str, str, str]:
    candidates: List[Tuple[int, str, str, str]] = []
    by_id = {str(item.get("id")): item for item in components if item.get("id")}
    for edge in edges:
        if not _is_positive_edge(edge):
            continue
        source = str(edge.get("from") or edge.get("from_component_id") or "")
        target = str(edge.get("to") or edge.get("to_component_id") or "")
        if source not in participant_ids and target not in participant_ids:
            continue
        provider = source if target in participant_ids else target
        provider_component = by_id.get(provider, {})
        score = 3 if _is_controller(provider_component) else 2 if re.search(r"regulator|converter|distribution", _component_blob(provider_component)) else 1
        pin = _endpoint_pin(edge, provider) or ("3V3" if "3v3" in _edge_blob(edge) else "5V")
        candidates.append((score, provider, pin, _edge_net(edge, "I2C_PULLUP_RAIL")))
    if candidates:
        _, provider, pin, net = sorted(candidates, reverse=True)[0]
        return provider, pin, net
    controller = next((str(item.get("id")) for item in components if _is_controller(item)), "")
    if controller:
        controller_blob = _component_blob(by_id.get(controller, {}))
        return controller, "3V3" if "3.3" in controller_blob or "3v3" in controller_blob else "VCC", "3V3_LOGIC"
    return "", "", ""


def _materialize_i2c_pullups(
    architecture: MutableMapping[str, Any],
    material: Mapping[str, Any],
    existing_component_ids: set[str],
    existing_connection_ids: set[str],
) -> bool:
    components = architecture.setdefault("components", [])
    edges = architecture.setdefault("connections", [])
    i2c_edges = [edge for edge in edges if isinstance(edge, Mapping) and _is_i2c_edge(edge)]
    roles: Dict[str, Mapping[str, Any]] = {}
    participant_ids: set[str] = set()
    for edge in i2c_edges:
        role = _i2c_role(edge)
        if role and role not in roles:
            roles[role] = edge
        participant_ids.update(filter(None, [
            str(edge.get("from") or edge.get("from_component_id") or ""),
            str(edge.get("to") or edge.get("to_component_id") or ""),
        ]))
    if not {"sda", "scl"}.issubset(roles):
        return False

    material_id = str(material.get("id") or "i2c_pullups")
    component_id = _unique_id(existing_component_ids, material_id)
    rail_component, rail_pin, rail_net = _common_i2c_rail(components, edges, participant_ids)
    if not rail_component:
        return False

    component = {
        "id": component_id,
        "label": _token(material.get("name")) or "I2C pull-up resistor pair",
        "name": _token(material.get("name")) or "I2C pull-up resistor pair",
        "type": "Passive",
        "category": "Passive",
        "layer": "communication",
        "role": "Biases the shared SDA and SCL lines to the logic rail.",
        "description": "One pull-up resistor from SDA to the logic rail and one from SCL to the logic rail.",
        "part_id": material_id,
        "bom_part_id": material_id,
        "graph_represents_material": True,
        "quantity": material.get("quantity") or 1,
        "pins": ["VPU", "SDA", "SCL"],
        "interfaces": ["Pull-up rail", "SDA pull-up", "SCL pull-up"],
        "active": False,
        "passive": True,
        "requires_positive": False,
        "requires_return": False,
        "pullups_provided": True,
        "across_nets": [rail_net, _edge_net(roles["sda"], "I2C_SDA"), _edge_net(roles["scl"], "I2C_SCL")],
        "verification_status": "unverified",
        "assumptions": ["4.7 kΩ is the first-pass baseline; the selected device datasheets may justify another value."],
        "provisional_selection": True,
    }
    components.append(component)

    edges.append(_make_connection(
        _unique_id(existing_connection_ids, f"{component_id}_rail"),
        rail_component, component_id,
        source_pin=rail_pin, target_pin="VPU", net_id=rail_net, label=rail_net,
        classification="positive_power",
    ))
    for role in ("sda", "scl"):
        edge = roles[role]
        target = str(edge.get("from") or edge.get("from_component_id") or "")
        if not _is_controller(next((item for item in components if str(item.get("id")) == target), {})):
            target = str(edge.get("to") or edge.get("to_component_id") or "")
        target_pin = _endpoint_pin(edge, target) or role.upper()
        net = _edge_net(edge, f"I2C_{role.upper()}")
        edges.append(_make_connection(
            _unique_id(existing_connection_ids, f"{component_id}_{role}"),
            component_id, target,
            source_pin=role.upper(), target_pin=target_pin, net_id=net, label=net,
            classification="bus_bias", protocol="I2C", signal_role=f"pullup_{role}",
        ))
    architecture["i2c_pullups_provided"] = True
    return True


def _materialize_bulk_capacitors(
    architecture: MutableMapping[str, Any],
    material: Mapping[str, Any],
    existing_component_ids: set[str],
    existing_connection_ids: set[str],
) -> bool:
    components = architecture.setdefault("components", [])
    edges = architecture.setdefault("connections", [])
    drivers = [item for item in components if isinstance(item, Mapping) and _is_driver(item)]
    if not drivers:
        return False
    quantity = max(1, int(float(material.get("quantity") or 1)))
    targets = drivers[:quantity] if drivers else []
    if not targets:
        return False

    material_id = str(material.get("id") or "bulk_capacitor")
    added = 0
    for index, driver in enumerate(targets, start=1):
        driver_id = str(driver.get("id") or "")
        incident = _incident(edges, driver_id)
        positive_edge = next((edge for edge in incident if _is_positive_edge(edge)), None)
        ground_edge = next((edge for edge in incident if _is_ground_edge(edge)), None)
        if not positive_edge or not ground_edge:
            continue
        suffix = f"_{index}" if len(targets) > 1 else ""
        component_id = _unique_id(existing_component_ids, f"{material_id}{suffix}")
        positive_net = _edge_net(positive_edge, "MOTOR_SUPPLY")
        ground_net = _edge_net(ground_edge, "GND_COMMON")
        component = {
            "id": component_id,
            "label": f"{_token(material.get('name')) or 'Low-ESR bulk capacitor'} {index}",
            "name": _token(material.get("name")) or "Low-ESR bulk capacitor",
            "type": "Passive",
            "category": "Passive",
            "layer": "power",
            "role": "Local supply transient reservoir at the assigned high-current load input.",
            "description": "Connected directly across the assigned supply input and return.",
            "target_component_id": driver_id,
            "electrical_role": "passive",
            "normalized_category": "passive",
            "capabilities": ["passive", "bulk_decoupling"],
            "part_id": material_id,
            "bom_part_id": material_id,
            "graph_represents_material": True,
            "quantity_expanded": len(targets) > 1,
            "instance_index": index,
            "quantity": 1,
            "pins": ["+", "-"],
            "interfaces": ["Supply positive", "Supply return"],
            "active": False,
            "passive": True,
            "requires_positive": False,
            "requires_return": False,
            "across_nets": [positive_net, ground_net],
            "verification_status": "unverified",
            "assumptions": [
                "Capacitance, ESR, ripple-current rating, and voltage rating remain provisional until the selected ESC/motor-driver guidance and full-charge source voltage are verified."
            ],
            "placement_constraints": [
                f"Place adjacent to the battery-input positive and return terminals of {driver_id}; minimize the high-current loop area."
            ],
            "verification_obligations": [
                "Verify capacitance, ESR, ripple-current rating, temperature rating, polarity, and voltage derating against the selected ESC/motor-driver documentation."
            ],
            "provisional_selection": True,
        }
        components.append(component)
        edges.append(_make_connection(
            _unique_id(existing_connection_ids, f"{component_id}_positive"),
            driver_id, component_id,
            source_pin=_endpoint_pin(positive_edge, driver_id) or "VIN+", target_pin="+",
            net_id=positive_net, label=positive_net, classification="positive_power",
        ))
        edges.append(_make_connection(
            _unique_id(existing_connection_ids, f"{component_id}_ground"),
            driver_id, component_id,
            source_pin=_endpoint_pin(ground_edge, driver_id) or "GND", target_pin="-",
            net_id=ground_net, label=ground_net, classification="ground_return",
        ))
        added += 1
    return added > 0



_LINE_ENTRY_MATERIAL_RE = re.compile(
    r"\b(?:charge inlet|charging inlet|power inlet|mains inlet|ac inlet|iec\s*(?:c14|c20)|"
    r"fused inlet|fuse drawer|line entry module)\b",
    re.IGNORECASE,
)


def _represented_material_component(
    material_id: str,
    components: Sequence[MutableMapping[str, Any]],
) -> MutableMapping[str, Any] | None:
    for component in components:
        if material_id == str(component.get("id") or "") or material_id in {
            str(component.get("part_id") or ""), str(component.get("bom_part_id") or ""),
            str(component.get("source_material_id") or ""), str(component.get("_source_material_id") or ""),
        }:
            return component
    return None


def _line_entry_target(components: Sequence[MutableMapping[str, Any]]) -> MutableMapping[str, Any] | None:
    ranked: List[Tuple[int, MutableMapping[str, Any]]] = []
    for component in components:
        blob = _component_blob(component)
        if _LINE_ENTRY_MATERIAL_RE.search(blob):
            continue
        # A charging dock, receptacle, inlet, adapter, or external source is an
        # upstream boundary, never the onboard conversion target.  Earlier
        # matching accepted the word "charging" alone and could wire a dock to
        # itself or bind line-entry terminals to the wrong owner.
        if re.search(
            r"\b(?:charging dock|dock contacts?|charge contacts?|charge inlet|charging inlet|"
            r"power inlet|mains inlet|ac inlet|external adapter|wall adapter|bench supply|"
            r"receptacle|connector interface)\b",
            blob,
        ):
            continue
        if not re.search(r"\b(?:onboard charger|on-board charger|battery charger|ac[- ]?dc charger|charger module|ac[- ]?dc power supply)\b", blob):
            continue
        pins = " ".join(str(value) for value in _list(component.get("pins"))).lower()
        typed = " ".join(
            str(value) for interface in _list(component.get("typed_interfaces"))
            if isinstance(interface, Mapping)
            for value in (interface.get("name"), interface.get("pin"), interface.get("current_role"))
        ).lower()
        capabilities = " ".join(str(value) for value in _list(component.get("capabilities"))).lower()
        # Require conversion/charger evidence, not just a component name that
        # happens to mention a charging connection.
        conversion_evidence = bool(
            re.search(r"\b(?:battery_charger|battery charger|power_conversion|power conversion|charger module)\b", capabilities + " " + blob)
            or (re.search(r"\b(?:ac[_ -]?l|line|live)\b", pins + " " + typed) and re.search(r"\b(?:dc\+|dc out|battery out|charge out|vout)\b", pins + " " + typed))
        )
        if not conversion_evidence:
            continue
        score = 0
        if re.search(r"\b(?:onboard|on-board)\b", blob):
            score += 20
        if re.search(r"\b(?:battery charger|lifepo4 charger|charger module)\b", blob):
            score += 10
        if re.search(r"\b(?:ac[_ -]?l|line|live)\b", pins + " " + typed):
            score += 4
        if re.search(r"\b(?:ac[_ -]?n|neutral)\b", pins + " " + typed):
            score += 4
        if re.search(r"\b(?:dc\+|dc out|battery out|charge out|vout)\b", pins + " " + typed):
            score += 4
        ranked.append((score, component))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (-item[0], str(item[1].get("id") or "")))
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
        return None
    return ranked[0][1]


def _append_pin(component: MutableMapping[str, Any], pin: str) -> None:
    pins = component.setdefault("pins", [])
    if not isinstance(pins, list):
        pins = [pins]
        component["pins"] = pins
    normalized = {_slug(item.get("pin") if isinstance(item, Mapping) else item) for item in pins}
    if _slug(pin) not in normalized:
        pins.append(pin)


def _materialize_line_entry_module(
    architecture: MutableMapping[str, Any],
    material: Mapping[str, Any],
    existing_component_ids: set[str],
    existing_connection_ids: set[str],
) -> bool:
    """Connect a required fused line-entry part to one charger lifecycle branch."""
    if not _LINE_ENTRY_MATERIAL_RE.search(_material_blob(material)):
        return False
    components: List[MutableMapping[str, Any]] = [
        item for item in architecture.setdefault("components", [])
        if isinstance(item, MutableMapping)
    ]
    connections: List[MutableMapping[str, Any]] = [
        item for item in architecture.setdefault("connections", [])
        if isinstance(item, MutableMapping)
    ]
    material_id = str(material.get("id") or _slug(material.get("name") or "line_entry"))
    target = _line_entry_target(components)
    if target is None:
        return False
    component = _represented_material_component(material_id, components)
    if component is None:
        component_id = _unique_id(existing_component_ids, material_id)
        component = {
            "id": component_id,
            "label": _token(material.get("name")) or "Fused AC line-entry module",
            "name": _token(material.get("exact_part")) or _token(material.get("name")) or "Fused AC line-entry module",
            "type": "Power Distribution",
            "category": "connector",
            "layer": "power",
            "role": "Charging-lifecycle line entry, branch protection, and touch-safe mains boundary.",
            "description": "External AC boundary feeding the onboard charger through fused line and neutral conductors.",
            "part_id": material_id,
            "bom_part_id": material_id,
            "graph_represents_material": True,
            "quantity": 1,
            "required": True,
            "active": False,
            "passive": True,
            "charging_only": True,
            "capabilities": ["passive", "connector", "charging_only", "line_entry", "fused_protection"],
            "pins": ["AC_LINE_IN", "AC_NEUTRAL_IN", "PE", "AC_LINE_FUSED_OUT", "AC_NEUTRAL_OUT"],
            "verification_status": "unverified",
            "provisional_selection": bool(material.get("provisional_selection", True)),
            "assumptions": [
                "Verify mains voltage/current rating, fuse value, protective-earth treatment, creepage/clearance, enclosure bonding, and local safety approvals before build release."
            ],
        }
        architecture["components"].append(component)
        components.append(component)
    else:
        component["part_id"] = material_id
        component["bom_part_id"] = material_id
        component["graph_represents_material"] = True
        component["charging_only"] = True
        caps = list(component.get("capabilities") or [])
        for value in ("passive", "connector", "charging_only", "line_entry", "fused_protection"):
            if value not in caps:
                caps.append(value)
        component["capabilities"] = caps
        for pin in ("AC_LINE_IN", "AC_NEUTRAL_IN", "PE", "AC_LINE_FUSED_OUT", "AC_NEUTRAL_OUT"):
            _append_pin(component, pin)

    component_id = str(component.get("id") or material_id)
    target_id = str(target.get("id") or "")
    if not target_id:
        return False
    for pin in ("AC_LINE_IN", "AC_NEUTRAL_IN"):
        _append_pin(target, pin)

    incident = _incident(connections, component_id)
    has_line = any(
        target_id in {str(edge.get("from") or edge.get("from_component_id") or ""), str(edge.get("to") or edge.get("to_component_id") or "")}
        and re.search(r"\b(?:line|live|ac_l|l_fused)\b", _edge_blob(edge))
        for edge in incident
    )
    has_neutral = any(
        target_id in {str(edge.get("from") or edge.get("from_component_id") or ""), str(edge.get("to") or edge.get("to_component_id") or "")}
        and re.search(r"\b(?:neutral|ac_n)\b", _edge_blob(edge))
        for edge in incident
    )
    if not has_line:
        edge = _make_connection(
            _unique_id(existing_connection_ids, f"{component_id}_to_{target_id}_ac_line"),
            component_id, target_id,
            source_pin="AC_LINE_FUSED_OUT", target_pin="AC_LINE_IN",
            net_id="CHARGER_AC_LINE_FUSED", label="CHARGER_AC_LINE_FUSED",
            classification="positive_power", signal_role="AC_LINE",
        )
        edge.update({
            "charging_only": True,
            "lifecycle": "charging",
            "reason": "The fused line-entry module feeds the unique onboard charger AC-line input and is excluded from the live mission power-source graph.",
            "assumptions": ["Verify line/neutral polarity conventions and connector terminal numbering from selected documentation."],
        })
        architecture["connections"].append(edge)
    if not has_neutral:
        edge = _make_connection(
            _unique_id(existing_connection_ids, f"{component_id}_to_{target_id}_ac_neutral"),
            component_id, target_id,
            source_pin="AC_NEUTRAL_OUT", target_pin="AC_NEUTRAL_IN",
            net_id="CHARGER_AC_NEUTRAL", label="CHARGER_AC_NEUTRAL",
            classification="ground_return", signal_role="AC_NEUTRAL",
        )
        edge.update({
            "charging_only": True,
            "lifecycle": "charging",
            "reason": "The line-entry neutral conductor completes the charger-only AC branch without becoming the operating DC return.",
            "assumptions": ["Protective earth is a separate chassis-safety decision and must not be conflated with DC common return."],
        })
        architecture["connections"].append(edge)
    if isinstance(material, MutableMapping):
        material["graph_component_id"] = component_id
        material["graph_representation_status"] = "connected_charging_lifecycle"
    return True

def materialize_required_passives(architecture: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    components = architecture.setdefault("components", [])
    existing_component_ids = {str(item.get("id")) for item in components if isinstance(item, Mapping) and item.get("id")}
    existing_connection_ids = {
        str(item.get("id")) for item in _list(architecture.get("connections"))
        if isinstance(item, Mapping) and item.get("id")
    }
    for material in _list(architecture.get("materials")):
        if not isinstance(material, Mapping) or material.get("required") is False:
            continue
        material_id = str(material.get("id") or "")
        if not material_id:
            continue
        blob = _material_blob(material)
        if _LINE_ENTRY_MATERIAL_RE.search(blob):
            _materialize_line_entry_module(architecture, material, existing_component_ids, existing_connection_ids)
            continue
        if _material_represented(material_id, components):
            continue
        if re.search(r"\bi2c\b", blob) and re.search(r"pull[ -]?up", blob):
            _materialize_i2c_pullups(architecture, material, existing_component_ids, existing_connection_ids)
        elif "capacitor" in blob and re.search(r"\b(?:bulk|bulk capacitance|low[- ]?esr|electrolytic|motor|driver|esc|traction|battery|vbat|input|supply)\b", blob):
            _materialize_bulk_capacitors(architecture, material, existing_component_ids, existing_connection_ids)
    return architecture


def _first_number(pattern: str, values: Iterable[Any]) -> float | None:
    regex = re.compile(pattern, re.IGNORECASE)
    for value in values:
        match = regex.search(str(value or ""))
        if match:
            try:
                return float(match.group(1))
            except (TypeError, ValueError):
                continue
    return None


def derive_provisional_power_budget(architecture: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    components = [item for item in _list(architecture.get("components")) if isinstance(item, MutableMapping)]
    materials = [item for item in _list(architecture.get("materials")) if isinstance(item, Mapping)]
    sources = [
        item for item in components
        if re.search(r"\b(?:battery|power source|energy source|supply)\b", _component_blob(item))
        and not re.search(r"\b(?:charger|external tool|bench supply)\b", _component_blob(item))
    ]
    if not sources:
        return architecture
    source = sources[0]
    source_id = str(source.get("id") or "")
    source_material = next((
        item for item in materials
        if str(item.get("id") or "") in {
            str(source.get("part_id") or ""), str(source.get("bom_part_id") or ""), str(source.get("_source_material_id") or "")
        }
    ), {})
    all_text = [
        architecture.get("title"), architecture.get("summary"), architecture.get("assumptions"),
        source.get("label"), source.get("voltage"), source_material.get("name"), source_material.get("exact_part"), source_material.get("notes"),
        *(_text(item.get("name"), item.get("exact_part"), item.get("notes")) for item in materials),
        *(_text(item.get("label"), item.get("role"), item.get("description")) for item in components),
    ]
    capacity_ah = _first_number(r"(?<![\d.])(\d+(?:\.\d+)?)\s*ah\b", all_text)
    voltage_v = _first_number(r"(?<![\d.])(\d+(?:\.\d+)?)\s*v\b", [source.get("voltage"), source.get("label"), source_material.get("name"), source_material.get("exact_part")])
    runtime_h = _first_number(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", all_text)
    if runtime_h is None:
        word_hours = {"one": 1.0, "two": 2.0, "three": 3.0, "four": 4.0, "five": 5.0, "six": 6.0, "eight": 8.0}
        joined = " ".join(str(value or "") for value in all_text).lower()
        match = re.search(r"\b(one|two|three|four|five|six|eight)[ -]hours?\b", joined)
        if match:
            runtime_h = word_hours.get(match.group(1))
    fuse_a = None
    for material in materials:
        if re.search(r"\bfuse\b", _material_blob(material)):
            fuse_a = _first_number(r"(?<![\d.])(\d+(?:\.\d+)?)\s*a\b", [material.get("name"), material.get("exact_part"), material.get("notes")])
            if fuse_a:
                break
    if not any((capacity_ah, runtime_h, fuse_a)):
        return architecture

    usable_fraction = 0.8
    average_budget_a = round(capacity_ah * usable_fraction / runtime_h, 2) if capacity_ah and runtime_h else None
    continuous_target_a = round(fuse_a, 2) if fuse_a else round((average_budget_a or 5.0) * 2.0, 2)
    peak_target_a = round(max(continuous_target_a * 1.5, continuous_target_a + 5.0), 2)
    baseline_ah = capacity_ah or round((average_budget_a or continuous_target_a / 2) * (runtime_h or 2) / usable_fraction, 1)
    options = [
        {
            "id": "baseline_runtime",
            "label": f"Baseline: {baseline_ah:g} Ah pack",
            "recommended": True,
            "capacity_ah": baseline_ah,
            "usable_fraction": usable_fraction,
            "continuous_current_target_a": continuous_target_a,
            "peak_current_target_a": peak_target_a,
            "rationale": "Uses the selected pack size and existing branch-protection limit as the first-pass design envelope.",
        },
        {
            "id": "high_margin_runtime",
            "label": f"Higher margin: {round(baseline_ah * 1.25, 1):g} Ah pack",
            "recommended": False,
            "capacity_ah": round(baseline_ah * 1.25, 1),
            "usable_fraction": usable_fraction,
            "continuous_current_target_a": continuous_target_a,
            "peak_current_target_a": peak_target_a,
            "rationale": "Adds roughly 25% energy reserve for carpet, threshold, and route-duty uncertainty.",
        },
        {
            "id": "extended_runtime",
            "label": f"Extended runtime: {round(baseline_ah * 1.5, 1):g} Ah pack",
            "recommended": False,
            "capacity_ah": round(baseline_ah * 1.5, 1),
            "usable_fraction": usable_fraction,
            "continuous_current_target_a": continuous_target_a,
            "peak_current_target_a": peak_target_a,
            "rationale": "Trades mass and cost for a larger endurance reserve without changing the electrical topology.",
        },
    ]
    architecture["power_budget"] = {
        "status": "provisional_sized",
        "source_id": source_id,
        "nominal_voltage_v": voltage_v,
        "capacity_ah": capacity_ah,
        "runtime_target_h": runtime_h,
        "usable_fraction": usable_fraction,
        "average_current_budget_a": average_budget_a,
        "continuous_current_target_a": continuous_target_a,
        "peak_current_target_a": peak_target_a,
        "series_protection_limit_a": fuse_a,
        "basis": "Requirement-derived first-pass sizing; exact supplier ratings remain unverified.",
        "options": options,
    }
    source["battery_capacity_ah"] = capacity_ah or baseline_ah
    source["runtime_target_h"] = runtime_h
    source["design_target_continuous_rating_a"] = continuous_target_a
    source["design_target_peak_rating_a"] = peak_target_a
    source["power_budget_assumption"] = "Provisional requirement-derived sizing; not a datasheet rating."
    return architecture


def apply_first_pass_engineering_defaults(architecture: Mapping[str, Any] | None) -> Dict[str, Any]:
    result: Dict[str, Any] = deepcopy(dict(architecture or {}))
    resolve_first_pass_bom_selections(result)
    normalize_series_power_switches(result)
    # Complete unambiguous positive/return harnesses before materializing
    # across-net passives. Bulk/decoupling parts need both live nets in order to
    # become connected graph components rather than stranded BOM obligations.
    result = repair_unambiguous_peripheral_harnesses(result)
    materialize_required_passives(result)
    derive_provisional_power_budget(result)
    # A second idempotent harness pass connects any newly materialized support
    # components that expose canonical logical terminals.
    result = repair_unambiguous_peripheral_harnesses(result)
    return result
