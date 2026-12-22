"""Hard semantic contracts shared by architecture normalization and validation.

These predicates intentionally distrust free-form generated metadata when it
conflicts with stable physical identity. They are small and dependency-free so
normalizers, validators, and deterministic repair code can share one source of
truth without circular imports.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence


def _token(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _slug(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _token(value)).strip("_")


def component_identity_text(component: Mapping[str, Any]) -> str:
    """Stable object identity, excluding free-form connection prose."""
    return _token(" ".join(
        str(component.get(key) or "")
        for key in (
            "id", "label", "name", "exact_part", "manufacturer_part_number",
            "mpn", "part_id", "type", "category", "normalized_category",
        )
    ))


def _source_identity_kind(component: Mapping[str, Any]) -> str:
    identity = component_identity_text(component)
    category = _slug(
        component.get("normalized_category")
        or component.get("category")
        or component.get("type")
    )
    if category in {"battery", "energy_storage", "energy_storage_source"} or re.search(
        r"\b(?:battery(?: pack)?|cell pack|rechargeable battery|lipo|li[ -]?ion|"
        r"lifepo4|supercapacitor(?: bank)?|energy storage)\b",
        identity,
    ):
        return "energy_storage"
    if category in {"generator", "energy_generator"} or re.search(
        r"\b(?:generator|alternator|fuel cell|solar panel|photovoltaic(?: array)?)\b", identity
    ):
        return "generator"
    if category in {"regulator", "power_regulator", "power_converter"} or re.search(
        r"\b(?:buck|boost|buck[ -]?boost|ldo|voltage regulator|dc[ -]?dc converter|"
        r"power converter|regulated converter)\b",
        identity,
    ):
        return "regulator_output"
    if category in {"power_source", "external_power_source", "energy_source"} or re.search(
        r"\b(?:power supply|mains supply|dc source|regulated source|bench supply|"
        r"wall adapter|ac adapter|dc adapter|power bank|ups)\b",
        identity,
    ):
        return "power_supply"
    external_identity = _token(" ".join(
        str(component.get(key) or "")
        for key in ("role", "description", "selected_status", "power", "power_source")
    ))
    if re.search(
        r"\b(?:powered host|usb host|host computer|laptop|desktop|single board computer|"
        r"companion computer|vehicle host|external host)\b",
        f"{identity} {external_identity}",
    ) and (
        component.get("self_powered") is True
        or component.get("external_interface") is True
        or _slug(component.get("selected_status")) in {
            "external", "external_device", "external_interface", "user_owned"
        }
        or category == "external_interface"
    ):
        return "external_powered_host"
    return ""


def hard_energy_source_exclusion(component: Mapping[str, Any]) -> bool:
    """Return True when physical identity can never be an energy-source role.

    A specific source identity (for example a solar panel accidentally labeled
    Sensor) wins over a broad category, but malformed flags such as
    ``provides_power=true`` can never promote an antenna, passive connector,
    ordinary sensor/load, transceiver, actuator, motor, heatsink, or structure.
    """
    identity = component_identity_text(component)
    # Concrete physical object identity wins even when a generated category
    # falsely says "Power Source". This is the hard exclusion boundary.
    if re.search(
        r"\b(?:antenna|rf connector|sma connector|mmcx|u\.fl|ufl|coax connector|connector|"
        r"heatsink|heat sink|heat spreader|bracket|frame|chassis|enclosure|"
        r"propeller|wheel|gear|pulley|belt|shaft|motor|servo|actuator|transceiver|"
        r"sensor|camera|microphone|speaker|buzzer|heater|lamp|load|"
        r"capacitor|resistor|inductor|ferrite bead|diode|fuse|polyfuse|varistor)\b",
        identity,
    ):
        return True
    source_kind = _source_identity_kind(component)
    if source_kind:
        return False
    category = _slug(
        component.get("normalized_category")
        or component.get("category")
        or component.get("type")
    )
    if category in {
        "passive", "connector", "mechanical_structure", "mechanical_load",
        "sensor", "actuator", "motor", "driver", "communication",
        "communication_transceiver", "communication_can_transceiver",
        "assembly_support", "support", "tool",
    }:
        return True
    return False


def _positive_voltage_values(value: Any) -> list[float]:
    if isinstance(value, bool) or value is None:
        return []
    if isinstance(value, (int, float)):
        return [float(value)] if float(value) > 0 else []
    if isinstance(value, Mapping):
        values: list[float] = []
        for item in value.values():
            values.extend(_positive_voltage_values(item))
        return values
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        values: list[float] = []
        for item in value:
            values.extend(_positive_voltage_values(item))
        return values
    return [
        float(match)
        for match in re.findall(r"(?<![a-z0-9])([0-9]+(?:\.[0-9]+)?)\s*v\b", _token(value))
        if float(match) > 0
    ]


def _verified_power_export(interface: Mapping[str, Any], component: Mapping[str, Any]) -> bool:
    if component.get("verified_power_export") is True or component.get("power_export_verified") is True:
        return True
    status = _slug(interface.get("verification_status") or interface.get("evidence_status"))
    source = _slug(interface.get("source_of_truth") or interface.get("source"))
    if status in {
        "verified", "document_supported", "datasheet_verified", "test_verified",
        "deterministically_checked", "simulation_verified",
    } and source not in {"", "legacy_interface", "inferred", "model_inferred"}:
        return True
    for evidence in interface.get("evidence") or []:
        if not isinstance(evidence, Mapping):
            continue
        evidence_status = _slug(evidence.get("status"))
        if evidence.get("verified") is True or evidence_status in {
            "verified", "document_supported", "datasheet_verified", "test_verified"
        }:
            return True
    return False


def _power_output_interfaces(component: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return concrete positive-output interfaces from typed or legacy data.

    The final normalized graph uses ``typed_interfaces``, but a few internal
    callers validate service-normalized legacy graphs directly. Legacy
    ``interfaces``/``pins`` still count as an actual represented interface when
    the physical source identity and terminal name unambiguously establish an
    output (BAT+, VBAT, VOUT, etc.). Free-form description text never counts.
    """
    source_kind = _source_identity_kind(component)
    raw_interfaces: list[Any] = list(component.get("typed_interfaces") or [])
    if not raw_interfaces:
        raw_interfaces.extend(component.get("interfaces") or [])
        if not raw_interfaces:
            raw_interfaces.extend(component.get("pins") or [])

    output: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_interfaces):
        interface = dict(raw) if isinstance(raw, Mapping) else {"name": str(raw or "")}
        kind = _slug(interface.get("interface_kind") or interface.get("kind"))
        current_role = _slug(interface.get("current_role"))
        direction = _slug(interface.get("direction"))
        name = _token(" ".join(str(interface.get(key) or "") for key in ("name", "pin", "id", "interface_role")))
        compact = re.sub(r"[^a-z0-9+]+", "", name)
        power_named = bool(
            re.search(r"(?:^|[^a-z0-9])(?:vout|vbat|vbus|power out|power output|supply out|regulated output|rail out|positive|pos)(?:$|[^a-z0-9])", name)
            or re.search(r"(?:^|\s)(?:bat|battery|cell|b)\+(?:\s|$)", name)
            or re.fullmatch(r"(?:bat|battery|cell|b)\+", compact)
            or re.fullmatch(r"(?:vout|out|pwrout|powerout|source)\+?", compact)
            or re.fullmatch(r"(?:3v3|5v|9v|12v|19v|24v|28v|48v)", compact)
            or compact == "+"
        )
        # A stable source role plus an unmistakable positive terminal is enough
        # to correct stale input/direction metadata at the contract boundary.
        physical_source_terminal = bool(source_kind and power_named and kind != "ground")
        if kind == "power_source" or current_role in {"source", "positive_output"} or (
            direction == "output" and power_named
        ) or physical_source_terminal:
            interface_id = str(interface.get("id") or interface.get("name") or interface.get("pin") or f"power_output_{index}")
            if interface_id in seen:
                continue
            seen.add(interface_id)
            interface.setdefault("id", interface_id)
            interface.setdefault("name", interface_id)
            output.append(interface)
    return output


def normalize_source_output_interfaces(component: dict[str, Any]) -> dict[str, Any]:
    """Correct source-positive terminal direction from stable source identity.

    Batteries are frequently emitted with ``VBAT+`` and then generically
    normalized as a power input. For a real source role, the positive terminal
    is physically an output. Ground/return remains passive.
    """
    source_kind = _source_identity_kind(component)
    if source_kind not in {"energy_storage", "generator", "power_supply"}:
        return component
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, dict):
            continue
        name = _token(" ".join(str(interface.get(key) or "") for key in ("name", "pin", "id", "interface_role")))
        if re.search(r"\b(?:gnd|ground|return|vss|0v|negative|bat-|battery-)\b", name):
            continue
        if re.search(r"\b(?:vbat|bat\+|battery\+|positive|pos|vout|output|supply|rail|vbus)\b", name):
            interface["interface_kind"] = "power_source"
            interface["kind"] = "power_source"
            interface["direction"] = "output"
            interface["current_role"] = "source"
            roles = [role for role in interface.get("signal_roles") or [] if role != "GROUND"]
            if "POSITIVE" not in roles:
                roles.append("POSITIVE")
            interface["signal_roles"] = roles
            interface["signal_role"] = "POSITIVE"
    return component


def classify_energy_source_contract(component: Mapping[str, Any]) -> dict[str, Any]:
    """Return the hardened source contract for a normalized component."""
    source_kind = _source_identity_kind(component)
    excluded = hard_energy_source_exclusion(component)
    outputs = _power_output_interfaces(component)
    voltage_domains: list[Any] = []
    valid_output_ids: list[str] = []
    for interface in outputs:
        voltage = interface.get("operating_voltage_domain") or interface.get("voltage_domain")
        values = _positive_voltage_values(voltage)
        if not values:
            values = _positive_voltage_values(component.get("voltage_domains") or component.get("voltage"))
        if values:
            valid_output_ids.append(str(interface.get("id") or interface.get("name") or "power_output"))
            voltage_domains.append(voltage or component.get("voltage"))
    external_verified = True
    if source_kind == "external_powered_host":
        external_verified = any(_verified_power_export(interface, component) for interface in outputs)
    eligible = bool(
        source_kind
        and not excluded
        and valid_output_ids
        and external_verified
    )
    root = eligible and source_kind in {
        "energy_storage", "generator", "power_supply", "external_powered_host"
    }
    downstream = eligible and source_kind == "regulator_output"
    if excluded:
        reason = "hard_semantic_exclusion"
    elif not source_kind:
        reason = "no_valid_source_role"
    elif not outputs:
        reason = "no_power_output_interface"
    elif not valid_output_ids:
        reason = "power_output_missing_voltage_domain"
    elif not external_verified:
        reason = "external_host_power_export_not_verified"
    else:
        reason = "valid_source_contract"
    return {
        "eligible": eligible,
        "root_operating_source": root,
        "downstream_power_source": downstream,
        "source_kind": source_kind or "none",
        "hard_excluded": excluded,
        "power_output_interface_ids": valid_output_ids,
        "voltage_domains": voltage_domains,
        "reason": reason,
        "contract_version": "1.0",
    }


def is_root_operating_energy_source(component: Mapping[str, Any]) -> bool:
    contract = component.get("energy_source_contract")
    if not isinstance(contract, Mapping):
        contract = classify_energy_source_contract(component)
    return bool(contract.get("root_operating_source"))


def is_downstream_power_source(component: Mapping[str, Any]) -> bool:
    contract = component.get("energy_source_contract")
    if not isinstance(contract, Mapping):
        contract = classify_energy_source_contract(component)
    return bool(contract.get("downstream_power_source"))
