"""Generic CircuitBlock and support-circuit synthesis.

This module consumes canonical Electrical Realization records.  It does not
render schematics or generate semantic/physical nets.  Instead it expands
selected implementation roles and logical interfaces into reusable CircuitBlock
records plus canonical circuit-component records with explicit terminal and
future-connection contracts.

Authority precedence is strict and deterministic:
  1. manufacturer reference/application circuit
  2. explicit selected-part datasheet requirement
  3. deterministic calculation from documented limits
  4. bounded deterministic engineering rule with explicit applicability proof
  5. approved generic engineering rule (provisional when value/topology is a default)
  6. unresolved blocker

Generic defaults are never upgraded to document-supported status merely because
Maverick synthesized them.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import math
import time
import re
from typing import Any, Iterable, Mapping, MutableMapping, Sequence

from .models import (
    CalculationRecord,
    CircuitBlock,
    CircuitComponent,
    CircuitTerminal,
    DatasheetFact,
    ElectricalRequirements,
    ImplementationClass,
    PhysicalTerminal,
    PhysicalTerminalStatus,
    SelectedPart,
    SupportAuthority,
    SupportObligationStatus,
    SupportSynthesisStatus,
    Traceability,
    to_primitive,
)
from .part_state import normalize_attempt_counters, reconcile_revision_part_states
from .proof_work_queue import build_proof_work_queue
from .prerequisites import (
    STAGE_PREREQUISITES,
    component_schematic_contract_authority,
    component_terminal_authority,
    intent_physical_endpoint_authority,
)


_AUTHORITY_RANK = {
    SupportAuthority.MANUFACTURER_REFERENCE.value: 1,
    SupportAuthority.DATASHEET_REQUIREMENT.value: 2,
    SupportAuthority.DETERMINISTIC_CALCULATION.value: 3,
    SupportAuthority.DETERMINISTIC_ENGINEERING_RULE.value: 3,
    SupportAuthority.GENERIC_ENGINEERING_RULE.value: 4,
    SupportAuthority.UNRESOLVED.value: 5,
}

_CLOSED_VALUE_STATUSES = {
    PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value,
    PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
    PhysicalTerminalStatus.USER_VERIFIED.value,
}

# Standard-value helpers are deliberately conservative.  They are only used
# when an explicit calculation provides the required minimum/ratio.  They are
# not a source of design requirements by themselves.
_E6 = (1.0, 1.5, 2.2, 3.3, 4.7, 6.8)
_E12 = (1.0, 1.2, 1.5, 1.8, 2.2, 2.7, 3.3, 3.9, 4.7, 5.6, 6.8, 8.2)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).lower()).strip("_")


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple, set)) else []


def _unique(values: Iterable[Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        item = _text(value)
        if not item or item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _stable_id(prefix: str, *parts: Any) -> str:
    payload = "|".join(_text(part) for part in parts)
    return f"{prefix}:{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]}"


def _trace(
    architecture_revision_id: str,
    *,
    component_ids: Iterable[Any] = (),
    interface_ids: Iterable[Any] = (),
    requirement_ids: Iterable[Any] = (),
    evidence_ids: Iterable[Any] = (),
) -> Traceability:
    return Traceability(
        architecture_revision_id=_text(architecture_revision_id),
        architecture_component_ids=_unique(component_ids),
        architecture_interface_ids=_unique(interface_ids),
        requirement_ids=_unique(requirement_ids),
        evidence_ids=_unique(evidence_ids),
    )


def _authority(value: Any, default: str = SupportAuthority.DATASHEET_REQUIREMENT.value) -> str:
    token = _token(value)
    aliases = {
        "manufacturer_reference": SupportAuthority.MANUFACTURER_REFERENCE.value,
        "manufacturer_application": SupportAuthority.MANUFACTURER_REFERENCE.value,
        "application_circuit": SupportAuthority.MANUFACTURER_REFERENCE.value,
        "reference_circuit": SupportAuthority.MANUFACTURER_REFERENCE.value,
        "reference_design": SupportAuthority.MANUFACTURER_REFERENCE.value,
        "datasheet": SupportAuthority.DATASHEET_REQUIREMENT.value,
        "datasheet_requirement": SupportAuthority.DATASHEET_REQUIREMENT.value,
        "document_supported": SupportAuthority.DATASHEET_REQUIREMENT.value,
        "calculation": SupportAuthority.DETERMINISTIC_CALCULATION.value,
        "deterministic_calculation": SupportAuthority.DETERMINISTIC_CALCULATION.value,
        "deterministic_rule": SupportAuthority.DETERMINISTIC_ENGINEERING_RULE.value,
        "deterministic_engineering_rule": SupportAuthority.DETERMINISTIC_ENGINEERING_RULE.value,
        "generic": SupportAuthority.GENERIC_ENGINEERING_RULE.value,
        "generic_rule": SupportAuthority.GENERIC_ENGINEERING_RULE.value,
        "generic_engineering_rule": SupportAuthority.GENERIC_ENGINEERING_RULE.value,
        "unresolved": SupportAuthority.UNRESOLVED.value,
    }
    return aliases.get(token, default)


def _status_for_authority(authority: str, *, has_value: bool, exact: bool = True) -> str:
    if not has_value:
        return PhysicalTerminalStatus.UNRESOLVED.value
    if authority in {SupportAuthority.MANUFACTURER_REFERENCE.value, SupportAuthority.DATASHEET_REQUIREMENT.value}:
        return PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value if exact else PhysicalTerminalStatus.PROPOSED.value
    if authority in {
        SupportAuthority.DETERMINISTIC_CALCULATION.value,
        SupportAuthority.DETERMINISTIC_ENGINEERING_RULE.value,
    }:
        return PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value if exact else PhysicalTerminalStatus.PROPOSED.value
    if authority == SupportAuthority.GENERIC_ENGINEERING_RULE.value:
        return PhysicalTerminalStatus.PROPOSED.value
    return PhysicalTerminalStatus.UNRESOLVED.value


def _numeric_value(value: Any) -> tuple[float | None, str, dict[str, Any]]:
    """Return numeric value/unit without inventing conversions or precision."""
    metadata: dict[str, Any] = {}
    if isinstance(value, Mapping):
        raw = dict(value)
        comparator = _text(raw.get("comparator") or raw.get("constraint"))
        if comparator:
            metadata["comparator"] = comparator
        for key in ("minimum", "min", "value", "nominal", "recommended"):
            candidate = raw.get(key)
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                metadata["value_key"] = key
                return float(candidate), _text(raw.get("unit")), metadata
            if isinstance(candidate, str):
                parsed = _numeric_value(candidate)
                if parsed[0] is not None:
                    metadata.update(parsed[2])
                    metadata["value_key"] = key
                    return parsed[0], _text(raw.get("unit") or parsed[1]), metadata
        return None, _text(raw.get("unit")), metadata
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value), "", metadata
    text = _text(value)
    if not text:
        return None, "", metadata
    match = re.search(
        r"(?P<cmp>>=|<=|>|<|minimum|min(?:imum)?\s+of|at\s+least)?\s*"
        r"(?P<value>\d+(?:\.\d+)?)\s*"
        r"(?P<unit>pF|nF|uF|µF|mF|F|mΩ|ohm|ohms|Ω|kΩ|kohm|kohms|MΩ|Mohm|V|mV|A|mA|Hz|kHz|MHz)?",
        text,
        re.I,
    )
    if not match:
        return None, "", metadata
    cmp_text = _text(match.group("cmp")).lower()
    if cmp_text:
        metadata["comparator"] = ">=" if cmp_text in {">=", "minimum", "min", "minimum of", "at least"} else cmp_text
    elif re.search(r"\b(min(?:imum)?|at\s+least)\b", text, re.I):
        metadata["comparator"] = ">="
    return float(match.group("value")), _text(match.group("unit")), metadata


def _standard_at_or_above(value: float, series: Sequence[float] = _E12) -> float:
    if value <= 0:
        return value
    exponent = math.floor(math.log10(value))
    for exp in range(exponent - 1, exponent + 3):
        scale = 10.0 ** exp
        for base in series:
            candidate = base * scale
            if candidate + 1e-15 >= value:
                return candidate
    return value


def _component_text(component: Mapping[str, Any], selected: Mapping[str, Any]) -> str:
    metadata = _mapping(component.get("metadata"))
    fields = (
        component.get("name"), component.get("label"), component.get("type"), component.get("kind"),
        component.get("role"), component.get("category"), metadata.get("role"), metadata.get("category"),
        selected.get("part_type"), selected.get("exact_part"), selected.get("mpn"),
    )
    return " ".join(_text(value) for value in fields if _text(value)).lower()


def _part_by_component(revision: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        _text(item.get("component_id")): dict(item)
        for item in _list(revision.get("selected_parts"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }


def _role_by_component(revision: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        _text(item.get("component_id")): dict(item)
        for item in _list(revision.get("implementation_roles"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }


def _terminals_by_component(revision: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for item in _list(revision.get("physical_terminals")):
        if not isinstance(item, Mapping):
            continue
        component_id = _text(item.get("component_id"))
        if component_id:
            result.setdefault(component_id, []).append(dict(item))
    return result


def _facts_by_component(revision: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for item in _list(revision.get("datasheet_facts")):
        if not isinstance(item, Mapping):
            continue
        component_id = _text(item.get("component_id"))
        if component_id:
            result.setdefault(component_id, []).append(dict(item))
    return result


def _interface_records(revision: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [dict(item) for item in _list(revision.get("interface_intents")) if isinstance(item, Mapping)]


def _fact_matches(fact: Mapping[str, Any], keys: Sequence[str]) -> bool:
    key = _token(fact.get("fact_key"))
    return any(key == _token(candidate) or key.endswith("_" + _token(candidate)) for candidate in keys)


def _best_fact(facts: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for raw in facts:
        if not _fact_matches(raw, keys):
            continue
        item = dict(raw)
        authority = _authority(item.get("source_authority"), SupportAuthority.DATASHEET_REQUIREMENT.value)
        item["source_authority"] = authority
        item["authority_rank"] = _AUTHORITY_RANK[authority]
        candidates.append(item)
    if not candidates:
        return None
    candidates.sort(key=lambda item: (
        int(item.get("authority_rank") or 5),
        0 if _text(item.get("status")) in _CLOSED_VALUE_STATUSES else 1,
        _text(item.get("id")),
    ))
    return candidates[0]


def _fact_bool(facts: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> bool | None:
    fact = _best_fact(facts, keys)
    if not fact:
        return None
    value = fact.get("value")
    if isinstance(value, bool):
        return value
    token = _token(value)
    if token in {"true", "yes", "required", "external", "enabled"}:
        return True
    if token in {"false", "no", "not_required", "internal", "disabled", "integrated"}:
        return False
    return None


def _terminals_matching(terminals: Sequence[Mapping[str, Any]], patterns: Sequence[str]) -> list[str]:
    output: list[str] = []
    for terminal in terminals:
        text = " ".join([
            _text(terminal.get("pin_name")), _text(terminal.get("terminal")),
            " ".join(_text(item) for item in _list(terminal.get("logical_roles"))),
            " ".join(_text(item) for item in _list(terminal.get("alternate_functions"))),
            _text(terminal.get("electrical_type")),
        ]).lower()
        if any(re.search(pattern, text, re.I) for pattern in patterns):
            terminal_id = _text(terminal.get("id"))
            if terminal_id:
                output.append(terminal_id)
    return _unique(output)


def _support_statement_kind(statement: str) -> str:
    text = statement.lower()
    if re.search(r"\b(decoupl|bypass)\w*", text):
        return "local_decoupling"
    if re.search(r"\b(input|vin)\b.*\bcapacit", text):
        return "regulator_input_capacitor"
    if re.search(r"\b(output|vout)\b.*\bcapacit", text):
        return "regulator_output_capacitor"
    if re.search(r"\breset\b.*pull", text):
        return "reset_bias"
    if re.search(r"\bboot\b.*(pull|strap)", text):
        return "boot_strap"
    if re.search(r"\b(crystal|oscillator|xtal)\b", text):
        return "oscillator_support"
    if re.search(r"\bi2c\b.*pull", text):
        return "i2c_pullup"
    if re.search(r"\bcan\b.*terminat", text):
        return "can_termination"
    if re.search(r"\b(rs[- ]?485|485)\b.*terminat", text):
        return "rs485_termination"
    if re.search(r"\b(rs[- ]?485|485)\b.*bias", text):
        return "rs485_bias"
    if re.search(r"\busb[- ]?c\b.*\bcc\b", text):
        return "usb_c_cc"
    if re.search(r"\b(esd|electrostatic|tvs)\b", text):
        return "esd_protection"
    if re.search(r"\b(flyback|freewheel|freewheeling|clamp diode)\b", text):
        return "flyback_clamp"
    if re.search(r"\breverse.?polarity\b", text):
        return "reverse_polarity"
    if re.search(r"\bfuse\b", text):
        return "fuse"
    if re.search(r"\bgate\b.*\bresistor\b", text):
        return "mosfet_gate_resistor"
    if re.search(r"\bgate\b.*pull[- ]?down", text):
        return "mosfet_gate_pulldown"
    if re.search(r"\b(current sense|shunt)\b", text):
        return "current_sense"
    if re.search(r"\badc\b.*\b(divider|attenuat)", text):
        return "adc_divider"
    if re.search(r"\brc\b.*\b(filter|low.?pass)\b", text):
        return "rc_filter"
    if re.search(r"\btest point\b", text):
        return "test_point"
    if re.search(r"\b(program|debug|swd|jtag)\b.*\b(connector|header)\b", text):
        return "programming_connector"
    return "support_requirement"


def datasheet_facts_from_selected_part(
    selected_part: Mapping[str, Any],
    *,
    architecture_revision_id: str,
    requirement_ids: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Normalize provider-extracted support statements into DatasheetFact.

    Statements remain evidence, not executable truth: values are parsed only
    when explicitly present in the statement and page/source data is retained.
    """
    component_id = _text(selected_part.get("component_id"))
    evidence = _mapping(selected_part.get("evidence"))
    default_evidence_ids = _unique(_list(selected_part.get("evidence_ids")))
    facts: list[dict[str, Any]] = []
    for index, raw in enumerate(_list(evidence.get("required_support")), start=1):
        if isinstance(raw, str):
            raw = {"statement": raw}
        if not isinstance(raw, Mapping):
            continue
        statement = _text(raw.get("statement") or raw.get("requirement") or raw.get("text"))
        if not statement:
            continue
        fact_key = _text(raw.get("fact_key")) or _support_statement_kind(statement)
        parsed_value, parsed_unit, parsed_meta = _numeric_value(raw.get("value") if raw.get("value") not in (None, "") else statement)
        authority = _authority(raw.get("source_authority") or raw.get("source_type"), SupportAuthority.DATASHEET_REQUIREMENT.value)
        evidence_id = _text(raw.get("evidence_id")) or (default_evidence_ids[0] if default_evidence_ids else "")
        page = raw.get("page") if isinstance(raw.get("page"), int) else None
        source_ref = {
            "document": "Datasheet" if authority != SupportAuthority.MANUFACTURER_REFERENCE.value else "Manufacturer reference/application circuit",
            "url": _text(selected_part.get("datasheet_url")),
            "page": page,
            "statement": statement[:320],
        }
        fact = DatasheetFact(
            id=_stable_id("datasheet_fact", component_id, fact_key, index, statement),
            component_id=component_id,
            fact_key=fact_key,
            value=parsed_value if parsed_value is not None else raw.get("value"),
            unit=_text(raw.get("unit") or parsed_unit),
            status=PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value if evidence_id or _text(selected_part.get("datasheet_url")) else PhysicalTerminalStatus.PROPOSED.value,
            evidence_id=evidence_id,
            source_authority=authority,
            source_reference=source_ref,
            metadata={
                "statement": statement,
                **parsed_meta,
                **({"minimum": raw.get("minimum")} if raw.get("minimum") not in (None, "") else {}),
            },
            traceability=_trace(
                architecture_revision_id,
                component_ids=[component_id],
                requirement_ids=requirement_ids,
                evidence_ids=[evidence_id] if evidence_id else default_evidence_ids,
            ),
        )
        facts.append(to_primitive(fact))
    return facts


def merge_datasheet_facts(*collections: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for collection in collections:
        for raw in collection:
            if not isinstance(raw, Mapping):
                continue
            item = deepcopy(dict(raw))
            fact_id = _text(item.get("id")) or _stable_id("datasheet_fact", item.get("component_id"), item.get("fact_key"), item.get("value"), item.get("unit"))
            item["id"] = fact_id
            prior = by_id.get(fact_id)
            if not prior:
                by_id[fact_id] = item
                continue
            prior_rank = _AUTHORITY_RANK.get(_authority(prior.get("source_authority")), 5)
            rank = _AUTHORITY_RANK.get(_authority(item.get("source_authority")), 5)
            if rank < prior_rank or (_text(item.get("status")) in _CLOSED_VALUE_STATUSES and _text(prior.get("status")) not in _CLOSED_VALUE_STATUSES):
                by_id[fact_id] = item
    return sorted(by_id.values(), key=lambda item: (_text(item.get("component_id")), _text(item.get("fact_key")), _text(item.get("id"))))


def _block_kind(component: Mapping[str, Any], selected: Mapping[str, Any], role: Mapping[str, Any]) -> list[str]:
    text = _component_text(component, selected)
    implementation = _text(role.get("implementation_class") or selected.get("implementation_level"))
    result: list[str] = []
    is_mcu = implementation == ImplementationClass.BARE_IC.value and bool(re.search(r"\b(mcu|microcontroller|processor|soc|controller)\b", text))
    if is_mcu:
        result.extend(["MCU_CORE", "MCU_POWER"])
    elif implementation == ImplementationClass.BARE_IC.value:
        result.append("IC_POWER")
    if re.search(r"\b(regulator|ldo|buck|boost|dc.?dc|converter)\b", text):
        result.append("REGULATOR")
    if re.search(r"\b(can transceiver|can controller)\b", text):
        result.append("CAN_INTERFACE")
    if re.search(r"\b(rs[- ]?485|485 transceiver)\b", text):
        result.append("RS485_INTERFACE")
    if re.search(r"\b(motor driver|h.?bridge|gate driver)\b", text):
        result.append("MOTOR_DRIVER")
    if re.search(r"\bmosfet\b", text):
        result.append("MOSFET_SWITCH")
    if re.search(r"\b(relay|solenoid|coil)\b", text):
        result.append("RELAY_DRIVER")
    if re.search(r"\b(adc|analog.?to.?digital)\b", text):
        result.append("ANALOG_INPUT")
    if re.search(r"\bsensor\b", text):
        result.append("SENSOR_INTERFACE")
    if implementation == ImplementationClass.CONNECTOR.value or re.search(r"\b(connector|header|receptacle|port)\b", text):
        result.append("CONNECTOR_PROTECTION")
    return _unique(result)


def _deterministic_local_decoupling_applicable(
    selected: Mapping[str, Any],
    terminals: Sequence[Mapping[str, Any]],
) -> bool:
    """Return True only for the narrow, auditable 100 nF local-bypass policy.

    The policy is allowed only when an exact evidenced bare IC has authoritative
    physical supply *and* return terminals.  If those terminals are absent,
    support synthesis must not invent a required capacitor that semantic netlist
    compilation cannot physically attach.
    """
    proof = _mapping(selected.get("implementation_proof"))
    if proof.get("complete") is not True:
        return False
    if not _text(selected.get("manufacturer")):
        return False
    if not (_unique(_list(selected.get("evidence_ids"))) or _list(selected.get("evidence_records"))):
        return False
    implementation_level = _token(
        selected.get("implementation_level")
        or selected.get("module_classification")
        or proof.get("implementation_level")
    )
    if implementation_level not in {"bare_ic", "discrete_component"}:
        return False

    verified_power = False
    verified_return = False
    for terminal in terminals:
        if not isinstance(terminal, Mapping):
            continue
        status = _text(
            terminal.get("status")
            or terminal.get("physical_terminal_status")
            or terminal.get("verification_status")
        )
        if status not in _CLOSED_VALUE_STATUSES:
            continue
        electrical_type = _token(terminal.get("electrical_type") or terminal.get("terminal_type"))
        logical_role = _token(terminal.get("logical_role") or terminal.get("pin_name") or terminal.get("terminal"))
        if electrical_type in {"power", "power_input", "supply"} or logical_role in {"vdd", "vcc", "vin", "supply", "power"}:
            verified_power = True
        if electrical_type in {"ground", "return", "power_return"} or logical_role in {"gnd", "ground", "return", "vss"}:
            verified_return = True
    return verified_power and verified_return


def _interface_block_kind(intent: Mapping[str, Any]) -> str:
    protocol = _token(intent.get("protocol"))
    if protocol in {"i2c", "i_2_c", "smbus"}:
        return "I2C_BUS"
    if protocol == "can" or protocol.startswith("can_"):
        return "CAN_INTERFACE"
    if protocol in {"rs485", "rs_485"}:
        return "RS485_INTERFACE"
    if protocol.startswith("usb"):
        return "USB_INTERFACE"
    if protocol in {"spi", "qspi", "ospi"}:
        return "SPI_INTERFACE"
    if protocol in {"open_drain", "open_collector", "one_wire", "1_wire"}:
        return "OPEN_DRAIN_INTERFACE"
    return ""


def _block(
    kind: str,
    *,
    owner_component_id: str,
    component_ids: Sequence[str],
    interface_ids: Sequence[str],
    part_ids: Sequence[str],
    architecture_revision_id: str,
    requirement_ids: Sequence[str] = (),
    evidence_ids: Sequence[str] = (),
    description: str = "",
) -> dict[str, Any]:
    block_id = _stable_id("circuit_block", architecture_revision_id, kind, owner_component_id, ",".join(sorted(interface_ids)))
    return to_primitive(CircuitBlock(
        id=block_id,
        component_ids=_unique(component_ids),
        kind=kind,
        status="ready",
        description=description or kind.replace("_", " ").title(),
        owner_component_id=owner_component_id,
        architecture_interface_ids=_unique(interface_ids),
        primary_part_ids=_unique(part_ids),
        requirement_ids=_unique(requirement_ids),
        evidence_ids=_unique(evidence_ids),
        synthesis_authority=SupportAuthority.UNRESOLVED.value,
        traceability=_trace(
            architecture_revision_id,
            component_ids=component_ids,
            interface_ids=interface_ids,
            requirement_ids=requirement_ids,
            evidence_ids=evidence_ids,
        ),
    ))


def _support_terminal_templates(kind: str) -> list[tuple[str, str, str]]:
    """Return stable generic circuit terminal roles when topology is universal."""
    if kind in {"resistor", "capacitor", "fuse", "current_sense_resistor"}:
        return [("1", "passive_terminal", "bidirectional"), ("2", "passive_terminal", "bidirectional")]
    if kind in {"diode", "flyback_diode", "tvs_diode"}:
        return [("A", "anode", "passive"), ("K", "cathode", "passive")]
    if kind == "test_point":
        return [("TP", "test", "passive")]
    return []


def _circuit_terminals(
    component_id: str,
    kind: str,
    *,
    architecture_revision_id: str,
    owner_component_id: str,
    evidence_ids: Sequence[str],
) -> list[dict[str, Any]]:
    """Create topology endpoints without fabricating physical package pins.

    A resistor/capacitor/diode has deterministic circuit connectivity even when
    its final commercial package is not selected. These CircuitTerminal records
    are therefore safe synthesis endpoints. PhysicalTerminal remains empty until
    a provider/user/manufacturer-backed support-part catalog resolves package
    pins or pads.
    """
    terminals: list[dict[str, Any]] = []
    for name, electrical_type, direction in _support_terminal_templates(kind):
        terminal_id = _stable_id("circuit_terminal", component_id, name)
        terminals.append(to_primitive(CircuitTerminal(
            id=terminal_id,
            circuit_component_id=component_id,
            name=name,
            electrical_type=electrical_type,
            direction=direction,
            physical_terminal_id="",
            physical_terminal_status=PhysicalTerminalStatus.UNRESOLVED.value,
            required=True,
            metadata={
                "support_kind": kind,
                "physical_mapping_required": True,
                "evidence_ids": _unique(evidence_ids),
            },
            traceability=_trace(
                architecture_revision_id,
                component_ids=[owner_component_id],
                evidence_ids=evidence_ids,
            ),
        )))
    return terminals


def _connection_contracts(kind: str, terminal_ids: Sequence[str], target: Mapping[str, Any]) -> list[dict[str, Any]]:
    ids = list(terminal_ids)
    if not ids:
        return []
    owner = _text(target.get("owner_component_id"))
    interface_id = _text(target.get("interface_id"))
    roles = _list(target.get("roles"))
    target_terminal_ids = _unique(_list(target.get("target_terminal_ids")))
    target_power_ids = _unique(_list(target.get("power_terminal_ids")))
    target_ground_ids = _unique(_list(target.get("ground_terminal_ids")))

    def contract(
        index: int,
        logical: str,
        relationship: str,
        targets: Sequence[str] = (),
        logical_targets: Sequence[str] = (),
    ) -> dict[str, Any]:
        resolved_logical_targets = _unique(logical_targets or (roles if not targets else []))
        return {
            "circuit_terminal_id": ids[index],
            "physical_terminal_id": "",
            "terminal_role": logical,
            "target_component_id": owner,
            "architecture_interface_id": interface_id,
            "target_terminal_ids": _unique(targets),
            "target_logical_roles": resolved_logical_targets,
            "relationship": relationship,
            "required": True,
            "resolution_status": "specified" if (targets or resolved_logical_targets or owner or interface_id) else "unresolved",
        }

    if kind in {"local_decoupling", "bulk_capacitor", "regulator_input_capacitor", "regulator_output_capacitor"} and len(ids) >= 2:
        positive_role = "VIN" if kind == "regulator_input_capacitor" else ("VOUT" if kind == "regulator_output_capacitor" else "SUPPLY")
        return [
            contract(0, "positive", "parallel_supply", target_power_ids, [positive_role]),
            contract(1, "return", "parallel_return", target_ground_ids, ["GROUND"]),
        ]
    if kind in {"i2c_sda_pullup", "i2c_scl_pullup", "open_drain_pullup", "reset_bias", "boot_strap", "spi_cs_bias", "mosfet_gate_pulldown"} and len(ids) >= 2:
        return [contract(0, "signal", "bias", target_terminal_ids), contract(1, "bias_rail", "bias_to_rail", target_power_ids or target_ground_ids)]
    if kind in {"can_termination", "rs485_termination"} and len(ids) >= 2:
        bus_roles = ["CANH", "CANL"] if kind == "can_termination" else ["A", "B"]
        return [contract(0, "bus_line_a", "across_bus", logical_targets=[bus_roles[0]]), contract(1, "bus_line_b", "across_bus", logical_targets=[bus_roles[1]])]
    if kind in {"flyback_diode", "tvs_diode", "connector_esd", "usb_esd"} and len(ids) >= 2:
        return [contract(0, "protected_node", "clamp", logical_targets=["PROTECTED_NODE"]), contract(1, "clamp_return", "clamp_return", target_ground_ids, ["GROUND"])]
    if kind in {"mosfet_gate_resistor", "fuse", "current_sense_resistor"} and len(ids) >= 2:
        return [contract(0, "series_in", "series"), contract(1, "series_out", "series")]
    if kind == "test_point":
        return [contract(0, "observed_node", "test_access")]
    return [contract(index, f"terminal_{index + 1}", "support_connection") for index in range(len(ids))]


def _value_candidate(
    facts: Sequence[Mapping[str, Any]],
    keys: Sequence[str],
    *,
    generic_value: Any = None,
    generic_unit: str = "",
    generic_reason: str = "",
    generic_authority: str = SupportAuthority.GENERIC_ENGINEERING_RULE.value,
    generic_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    fact = _best_fact(facts, keys)
    if fact:
        numeric, parsed_unit, parsed_meta = _numeric_value(fact.get("value"))
        raw_value = numeric if numeric is not None else fact.get("value")
        unit = _text(fact.get("unit") or parsed_unit)
        evidence_id = _text(fact.get("evidence_id"))
        authority = _authority(fact.get("source_authority"), SupportAuthority.DATASHEET_REQUIREMENT.value)
        has_value = raw_value not in (None, "", [], {})
        fact_metadata = {"datasheet_fact_id": _text(fact.get("id")), **_mapping(fact.get("metadata")), **parsed_meta}
        comparator = _text(fact_metadata.get("comparator"))
        is_minimum_constraint = comparator in {">=", ">", "minimum", "min"}
        value_status = _status_for_authority(authority, has_value=has_value)
        provisional = False
        if has_value and is_minimum_constraint and not fact_metadata.get("selected_nominal_value") and not fact_metadata.get("derating_factor"):
            # The document proves a minimum effective value, not a purchasable
            # nominal component after bias/temperature/tolerance derating.
            value_status = PhysicalTerminalStatus.PROPOSED.value
            provisional = True
            fact_metadata["value_semantics"] = "minimum_effective_requirement"
            fact_metadata["derating_selection_required"] = True
        return {
            "value": raw_value,
            "unit": unit,
            "authority": authority,
            "authority_rank": _AUTHORITY_RANK[authority],
            "value_status": value_status,
            "evidence_ids": _unique([evidence_id, *_list(_mapping(fact.get("traceability")).get("evidence_ids"))]),
            "calculation_ids": [],
            "provisional": provisional,
            "metadata": fact_metadata,
        }
    if generic_value not in (None, "", [], {}):
        authority = _authority(generic_authority, SupportAuthority.GENERIC_ENGINEERING_RULE.value)
        deterministic_rule = authority == SupportAuthority.DETERMINISTIC_ENGINEERING_RULE.value
        return {
            "value": generic_value,
            "unit": generic_unit,
            "authority": authority,
            "authority_rank": _AUTHORITY_RANK[authority],
            "value_status": _status_for_authority(authority, has_value=True),
            "evidence_ids": [],
            "calculation_ids": [],
            "provisional": not deterministic_rule,
            "metadata": {
                "generic_rule": generic_reason,
                **deepcopy(dict(generic_metadata or {})),
            },
        }
    return {
        "value": None,
        "unit": generic_unit,
        "authority": SupportAuthority.UNRESOLVED.value,
        "authority_rank": 5,
        "value_status": PhysicalTerminalStatus.UNRESOLVED.value,
        "evidence_ids": [],
        "calculation_ids": [],
        "provisional": False,
        "metadata": {},
    }


def _calculated_feedback(
    component_id: str,
    facts: Sequence[Mapping[str, Any]],
    architecture_revision_id: str,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    vref_fact = _best_fact(facts, ["feedback_reference_voltage", "regulator_feedback_reference_voltage", "vref"])
    vout_fact = _best_fact(facts, ["output_voltage_target", "regulator_output_voltage", "vout"])
    bottom_fact = _best_fact(facts, ["feedback_bottom_resistance", "r_feedback_bottom", "r_bottom"])
    if not (vref_fact and vout_fact and bottom_fact):
        return None, []
    vref, vref_unit, _ = _numeric_value(vref_fact.get("value"))
    vout, vout_unit, _ = _numeric_value(vout_fact.get("value"))
    bottom, bottom_unit, _ = _numeric_value(bottom_fact.get("value"))
    if vref is None or vout is None or bottom is None or vref <= 0 or vout <= vref:
        return None, []
    if vref_unit and vout_unit and _token(vref_unit) != _token(vout_unit):
        return None, []
    top = bottom * (vout / vref - 1.0)
    standard = _standard_at_or_above(top, _E12)
    calc_id = _stable_id("calc", component_id, "regulator_feedback_top", vref, vout, bottom)
    evidence_ids = _unique([
        _text(vref_fact.get("evidence_id")), _text(vout_fact.get("evidence_id")), _text(bottom_fact.get("evidence_id")),
    ])
    calc = to_primitive(CalculationRecord(
        id=calc_id,
        kind="regulator_feedback_resistor",
        expression="R_top = R_bottom * (V_out / V_ref - 1)",
        inputs={"v_ref": vref, "v_out": vout, "r_bottom": bottom, "raw_r_top": top},
        result=standard,
        unit=bottom_unit or "ohm",
        status=PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
        traceability=_trace(architecture_revision_id, component_ids=[component_id], evidence_ids=evidence_ids),
    ))
    candidate = {
        "value": standard,
        "unit": bottom_unit or "ohm",
        "authority": SupportAuthority.DETERMINISTIC_CALCULATION.value,
        "authority_rank": 3,
        "value_status": PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
        "evidence_ids": evidence_ids,
        "calculation_ids": [calc_id],
        "provisional": False,
        "metadata": {"calculation_id": calc_id, "raw_value": top, "standard_series": "E12"},
    }
    return candidate, [calc]



def _to_ohms(value: float | None, unit: str) -> float | None:
    if value is None:
        return None
    token = _token(unit)
    if token in {"kohm", "kohms", "k", "k_ohm"}:
        return value * 1_000.0
    if token in {"mohm", "m_ohm"} and "M" in _text(unit):
        return value * 1_000_000.0
    if token in {"ohm", "ohms", ""} or _text(unit) == "Ω":
        return value
    return None


def _to_farads(value: float | None, unit: str) -> float | None:
    if value is None:
        return None
    raw = _text(unit)
    token = _token(raw)
    if raw in {"uF", "µF"} or token == "uf":
        return value * 1e-6
    if raw == "nF" or token == "nf":
        return value * 1e-9
    if raw == "pF" or token == "pf":
        return value * 1e-12
    if raw == "mF" or token == "mf":
        return value * 1e-3
    if raw == "F" or token in {"f", ""}:
        return value
    return None


def _to_hz(value: float | None, unit: str) -> float | None:
    if value is None:
        return None
    raw = _text(unit)
    token = _token(raw)
    if raw == "MHz" or token == "mhz":
        return value * 1e6
    if raw == "kHz" or token == "khz":
        return value * 1e3
    if raw == "Hz" or token in {"hz", ""}:
        return value
    return None


def _calculated_rc_filter(
    component_id: str,
    facts: Sequence[Mapping[str, Any]],
    architecture_revision_id: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]]]:
    cutoff_fact = _best_fact(facts, ["rc_cutoff_frequency", "filter_cutoff_frequency", "cutoff_frequency"])
    r_fact = _best_fact(facts, ["rc_filter_resistance", "filter_resistance"])
    c_fact = _best_fact(facts, ["rc_filter_capacitance", "filter_capacitance"])
    if not cutoff_fact:
        return None, None, []
    fc_value, fc_unit, _ = _numeric_value(cutoff_fact.get("value"))
    fc = _to_hz(fc_value, _text(cutoff_fact.get("unit") or fc_unit))
    if not fc or fc <= 0:
        return None, None, []
    evidence_ids = _unique([_text(cutoff_fact.get("evidence_id")), _text(r_fact.get("evidence_id")) if r_fact else "", _text(c_fact.get("evidence_id")) if c_fact else ""])
    if r_fact and not c_fact:
        r_value, r_unit, _ = _numeric_value(r_fact.get("value"))
        resistance = _to_ohms(r_value, _text(r_fact.get("unit") or r_unit))
        if resistance and resistance > 0:
            capacitance_f = 1.0 / (2.0 * math.pi * resistance * fc)
            capacitance_nf = capacitance_f * 1e9
            standard_nf = _standard_at_or_above(capacitance_nf, _E12)
            calc_id = _stable_id("calc", component_id, "rc_filter_c", resistance, fc)
            calc = to_primitive(CalculationRecord(
                id=calc_id,
                kind="rc_filter_capacitance",
                expression="C = 1 / (2*pi*R*f_c)",
                inputs={"resistance_ohm": resistance, "cutoff_hz": fc, "raw_capacitance_f": capacitance_f},
                result=standard_nf,
                unit="nF",
                status=PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
                traceability=_trace(architecture_revision_id, component_ids=[component_id], evidence_ids=evidence_ids),
            ))
            return None, {
                "value": standard_nf, "unit": "nF", "authority": SupportAuthority.DETERMINISTIC_CALCULATION.value,
                "authority_rank": 3, "value_status": PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
                "evidence_ids": evidence_ids, "calculation_ids": [calc_id], "provisional": False,
                "metadata": {"calculation_id": calc_id, "raw_capacitance_f": capacitance_f, "standard_series": "E12"},
            }, [calc]
    if c_fact and not r_fact:
        c_value, c_unit, _ = _numeric_value(c_fact.get("value"))
        capacitance = _to_farads(c_value, _text(c_fact.get("unit") or c_unit))
        if capacitance and capacitance > 0:
            resistance_ohm = 1.0 / (2.0 * math.pi * capacitance * fc)
            standard_ohm = _standard_at_or_above(resistance_ohm, _E12)
            calc_id = _stable_id("calc", component_id, "rc_filter_r", capacitance, fc)
            calc = to_primitive(CalculationRecord(
                id=calc_id,
                kind="rc_filter_resistance",
                expression="R = 1 / (2*pi*C*f_c)",
                inputs={"capacitance_f": capacitance, "cutoff_hz": fc, "raw_resistance_ohm": resistance_ohm},
                result=standard_ohm,
                unit="ohm",
                status=PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
                traceability=_trace(architecture_revision_id, component_ids=[component_id], evidence_ids=evidence_ids),
            ))
            return {
                "value": standard_ohm, "unit": "ohm", "authority": SupportAuthority.DETERMINISTIC_CALCULATION.value,
                "authority_rank": 3, "value_status": PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
                "evidence_ids": evidence_ids, "calculation_ids": [calc_id], "provisional": False,
                "metadata": {"calculation_id": calc_id, "raw_resistance_ohm": resistance_ohm, "standard_series": "E12"},
            }, None, [calc]
    return None, None, []


def _adc_divider_ratio(
    component_id: str,
    facts: Sequence[Mapping[str, Any]],
    architecture_revision_id: str,
) -> tuple[float | None, list[dict[str, Any]]]:
    source_fact = _best_fact(facts, ["analog_input_max_voltage", "source_max_voltage", "input_max_voltage"])
    adc_fact = _best_fact(facts, ["adc_max_voltage", "adc_full_scale_voltage", "adc_input_max_voltage"])
    if not source_fact or not adc_fact:
        return None, []
    source, source_unit, _ = _numeric_value(source_fact.get("value"))
    adc, adc_unit, _ = _numeric_value(adc_fact.get("value"))
    if source is None or adc is None or source <= 0 or adc <= 0 or adc >= source:
        return None, []
    if source_unit and adc_unit and _token(source_unit) != _token(adc_unit):
        return None, []
    ratio = adc / source
    evidence_ids = _unique([_text(source_fact.get("evidence_id")), _text(adc_fact.get("evidence_id"))])
    calc_id = _stable_id("calc", component_id, "adc_divider_ratio", source, adc)
    calc = to_primitive(CalculationRecord(
        id=calc_id,
        kind="adc_divider_ratio",
        expression="V_adc / V_source = R_bottom / (R_top + R_bottom)",
        inputs={"source_max_voltage": source, "adc_max_voltage": adc},
        result=ratio,
        unit="ratio",
        status=PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
        traceability=_trace(architecture_revision_id, component_ids=[component_id], evidence_ids=evidence_ids),
    ))
    return ratio, [calc]


_SUPPORT_DISPOSITION_DETERMINISTIC = "deterministic_calculation"
_SUPPORT_DISPOSITION_EVIDENCE = "authoritative_evidence_lookup"
_SUPPORT_DISPOSITION_REPAIR = "bounded_local_repair"
_SUPPORT_DISPOSITION_VERIFY = "explicit_verification_requirement"
_SUPPORT_DISPOSITION_USER = "explicit_user_decision"
_SUPPORT_TERMINAL_DISPOSITIONS = {_SUPPORT_DISPOSITION_VERIFY, _SUPPORT_DISPOSITION_USER}
_SUPPORT_RETRYABLE_DISPOSITIONS = {_SUPPORT_DISPOSITION_EVIDENCE, _SUPPORT_DISPOSITION_REPAIR}


def _support_resolution_disposition(value: Mapping[str, Any], *, value_required: bool) -> str:
    """Give every unresolved/provisional support value a bounded next step.

    The support synthesizer must never emit a provisional component with no
    explanation of how that provisional state terminates.  Closed values record
    their proof lane; generic/minimum-only values become explicit verification
    work; values for which no safe local choice exists become an explicit design
    decision.  Provider-backed lookup/repair lanes may opt in through metadata.
    """
    if not value_required:
        return "not_applicable"
    metadata = _mapping(value.get("metadata"))
    requested = _token(metadata.get("resolution_disposition"))
    aliases = {
        "deterministic_calculation": _SUPPORT_DISPOSITION_DETERMINISTIC,
        "authoritative_evidence_lookup": _SUPPORT_DISPOSITION_EVIDENCE,
        "bounded_local_repair": _SUPPORT_DISPOSITION_REPAIR,
        "explicit_verification_requirement": _SUPPORT_DISPOSITION_VERIFY,
        "explicit_user_decision": _SUPPORT_DISPOSITION_USER,
    }
    if requested in aliases:
        return aliases[requested]

    authority = _authority(value.get("authority"), SupportAuthority.UNRESOLVED.value)
    status = _token(value.get("value_status"))
    if status in {_token(item) for item in _CLOSED_VALUE_STATUSES}:
        if authority in {SupportAuthority.DETERMINISTIC_CALCULATION.value, SupportAuthority.DETERMINISTIC_ENGINEERING_RULE.value}:
            return _SUPPORT_DISPOSITION_DETERMINISTIC
        return _SUPPORT_DISPOSITION_EVIDENCE
    if status == _token(PhysicalTerminalStatus.PROPOSED.value):
        return _SUPPORT_DISPOSITION_VERIFY
    return _SUPPORT_DISPOSITION_USER


def _support_component(
    block: MutableMapping[str, Any],
    *,
    requirement_key: str,
    kind: str,
    role: str,
    reason: str,
    value: Mapping[str, Any],
    architecture_revision_id: str,
    target: Mapping[str, Any],
    placement: str = "",
    value_required: bool = True,
    metadata: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    owner = _text(block.get("owner_component_id"))
    component_id = _stable_id("circuit_component", block.get("id"), requirement_key)
    selected_part_id = _stable_id("part", component_id)
    evidence_ids = _unique([*_list(block.get("evidence_ids")), *_list(value.get("evidence_ids"))])
    authority = _text(value.get("authority")) or SupportAuthority.UNRESOLVED.value
    terminal_kind = kind
    terminals = _circuit_terminals(
        component_id,
        terminal_kind,
        architecture_revision_id=architecture_revision_id,
        owner_component_id=owner,
        evidence_ids=evidence_ids,
    )
    terminal_ids = [_text(item.get("id")) for item in terminals]
    connection_requirements = _connection_contracts(requirement_key, terminal_ids, target)
    value_status = _text(value.get("value_status")) or PhysicalTerminalStatus.UNRESOLVED.value
    resolution_disposition = _support_resolution_disposition(value, value_required=value_required)
    component_status = "resolved" if value_status in _CLOSED_VALUE_STATUSES or not value_required else ("provisional" if value_status == PhysicalTerminalStatus.PROPOSED.value else "unresolved")
    component = to_primitive(CircuitComponent(
        id=component_id,
        circuit_block_id=_text(block.get("id")),
        owner_component_id=owner,
        kind=kind,
        role=role,
        reason_required=reason,
        status=component_status,
        value=value.get("value"),
        unit=_text(value.get("unit")),
        value_status=value_status,
        authority=authority,
        authority_rank=int(value.get("authority_rank") or _AUTHORITY_RANK.get(authority, 5)),
        selected_part_id=selected_part_id,
        circuit_terminal_ids=terminal_ids,
        physical_terminal_ids=[],
        evidence_ids=evidence_ids,
        calculation_ids=_unique(_list(value.get("calculation_ids"))),
        placement_constraint=placement,
        connection_requirements=connection_requirements,
        connectivity_status="specified" if connection_requirements else "unresolved",
        required=True,
        provisional=bool(value.get("provisional")),
        metadata={
            "requirement_key": requirement_key,
            "value_required": bool(value_required),
            "resolution_disposition": resolution_disposition,
            "resolution_terminal": resolution_disposition in _SUPPORT_TERMINAL_DISPOSITIONS,
            "retryable_resolution": resolution_disposition in _SUPPORT_RETRYABLE_DISPOSITIONS,
            **_mapping(value.get("metadata")),
            **dict(metadata or {}),
        },
        traceability=_trace(
            architecture_revision_id,
            component_ids=_list(block.get("component_ids")),
            interface_ids=_list(block.get("architecture_interface_ids")),
            requirement_ids=_list(block.get("requirement_ids")),
            evidence_ids=evidence_ids,
        ),
    ))
    # A support SelectedPart is intentionally provisional until a concrete MPN
    # is selected.  It gives the existing part-selection infrastructure a stable
    # identity to resolve in a later pass without pretending a generic value is
    # a commercial part.
    exact_label = ""
    if value.get("value") not in (None, "", [], {}):
        comparator = _text(_mapping(value.get("metadata")).get("comparator"))
        prefix = f"{comparator} " if comparator else ""
        exact_label = f"{prefix}{value.get('value')} {_text(value.get('unit'))} {kind}".strip()
    support_part = to_primitive(SelectedPart(
        id=selected_part_id,
        component_id=component_id,
        manufacturer="",
        mpn="",
        exact_part=exact_label,
        part_type=kind,
        implementation_level=ImplementationClass.DISCRETE_COMPONENT.value if kind != "connector" else ImplementationClass.CONNECTOR.value,
        selection_status=PhysicalTerminalStatus.PROPOSED.value if exact_label else PhysicalTerminalStatus.UNRESOLVED.value,
        module_classification=ImplementationClass.DISCRETE_COMPONENT.value if kind != "connector" else ImplementationClass.CONNECTOR.value,
        selection_reason=f"Support component synthesized by {authority}: {reason}",
        source_confidence=1.0 if authority in {SupportAuthority.DETERMINISTIC_CALCULATION.value, SupportAuthority.MANUFACTURER_REFERENCE.value} else (0.9 if authority == SupportAuthority.DATASHEET_REQUIREMENT.value else 0.5),
        source_provider=authority,
        hard_constraint_pass=None,
        evidence_ids=evidence_ids,
        traceability=_trace(
            architecture_revision_id,
            component_ids=_list(block.get("component_ids")),
            interface_ids=_list(block.get("architecture_interface_ids")),
            evidence_ids=evidence_ids,
        ),
    ))
    return component, terminals, support_part


def _add_expected(block: MutableMapping[str, Any], requirement_key: str, count: int = 1) -> None:
    metadata = _mapping(block.get("metadata"))
    expected = [dict(item) for item in _list(metadata.get("expected_support")) if isinstance(item, Mapping)]
    expected.append({"requirement_key": requirement_key, "count": int(max(1, count))})
    metadata["expected_support"] = expected
    block["metadata"] = metadata


def _generic_value(value: Any, unit: str, reason: str) -> dict[str, Any]:
    return _value_candidate([], [], generic_value=value, generic_unit=unit, generic_reason=reason)


def _unresolved_value(unit: str = "") -> dict[str, Any]:
    return _value_candidate([], [], generic_value=None, generic_unit=unit)


def _owner_target(
    owner_component_id: str,
    terminals: Sequence[Mapping[str, Any]],
    *,
    interface_id: str = "",
    roles: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        "owner_component_id": owner_component_id,
        "interface_id": interface_id,
        "roles": list(roles),
        "target_terminal_ids": [],
        "power_terminal_ids": _terminals_matching(terminals, [r"\b(vdd|vcc|vin|vbat|supply|power_in|power)\b"]),
        "ground_terminal_ids": _terminals_matching(terminals, [r"\b(gnd|ground|vss|return)\b"]),
    }


def _append_support(
    block: MutableMapping[str, Any],
    collections: MutableMapping[str, list[dict[str, Any]]],
    *,
    requirement_key: str,
    kind: str,
    role: str,
    reason: str,
    value: Mapping[str, Any],
    architecture_revision_id: str,
    target: Mapping[str, Any],
    placement: str = "",
    value_required: bool = True,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    _add_expected(block, requirement_key)
    component, terminals, selected_part = _support_component(
        block,
        requirement_key=requirement_key,
        kind=kind,
        role=role,
        reason=reason,
        value=value,
        architecture_revision_id=architecture_revision_id,
        target=target,
        placement=placement,
        value_required=value_required,
        metadata=metadata,
    )
    collections["circuit_components"].append(component)
    collections["circuit_terminals"].extend(terminals)
    collections["selected_parts"].append(selected_part)
    block.setdefault("support_component_ids", []).append(component["id"])
    block.setdefault("circuit_terminal_ids", []).extend(component.get("circuit_terminal_ids", []))
    block.setdefault("evidence_ids", []).extend(component.get("evidence_ids", []))
    block.setdefault("calculation_ids", []).extend(component.get("calculation_ids", []))
    return component


def _synthesize_component_blocks(
    component: Mapping[str, Any],
    role: Mapping[str, Any],
    selected: Mapping[str, Any],
    terminals: Sequence[Mapping[str, Any]],
    facts: Sequence[Mapping[str, Any]],
    architecture_revision_id: str,
    collections: MutableMapping[str, list[dict[str, Any]]],
    *,
    allow_generic_local_decoupling: bool = True,
) -> list[dict[str, Any]]:
    component_id = _text(component.get("id"))
    requirement_ids = _unique(_list(component.get("requirement_ids")))
    evidence_ids = _unique([*_list(selected.get("evidence_ids")), *[_text(fact.get("evidence_id")) for fact in facts]])
    part_id = _text(selected.get("id"))
    blocks: list[dict[str, Any]] = []
    kinds = _block_kind(component, selected, role)
    text = _component_text(component, selected)
    target = _owner_target(component_id, terminals)

    for kind in kinds:
        block = _block(
            kind,
            owner_component_id=component_id,
            component_ids=[component_id],
            interface_ids=[],
            part_ids=[part_id] if part_id else [],
            architecture_revision_id=architecture_revision_id,
            requirement_ids=requirement_ids,
            evidence_ids=evidence_ids,
        )
        blocks.append(block)

        if kind in {"MCU_POWER", "IC_POWER"}:
            integrated = _fact_bool(facts, ["integrated_decoupling", "internal_decoupling"])
            decoupling_fact = _best_fact(
                facts,
                ["local_decoupling", "decoupling_capacitance", "bypass_capacitance", "mcu_decoupling"],
            )
            explicit_external_decoupling = bool(integrated is False or decoupling_fact)
            if integrated is not True and (allow_generic_local_decoupling or explicit_external_decoupling):
                deterministic_bypass = _deterministic_local_decoupling_applicable(selected, terminals)
                decoupling = _value_candidate(
                    facts,
                    ["local_decoupling", "decoupling_capacitance", "bypass_capacitance", "mcu_decoupling"],
                    generic_value=0.1,
                    generic_unit="uF",
                    generic_reason="Approved generic IC local-decoupling candidate; must be confirmed against the selected part datasheet/reference circuit.",
                    generic_authority=(
                        SupportAuthority.DETERMINISTIC_ENGINEERING_RULE.value
                        if deterministic_bypass
                        else SupportAuthority.GENERIC_ENGINEERING_RULE.value
                    ),
                    generic_metadata=(
                        {
                            "engineering_policy_id": "ER.LOCAL_DECOUPLING.100NF.V1",
                            "policy_basis": "fully evidenced IC identity plus authoritative supply/return terminals",
                            "policy_scope": "one 100 nF ceramic local bypass per owning IC supply domain unless manufacturer evidence specifies otherwise",
                        }
                        if deterministic_bypass
                        else {}
                    ),
                )
                _append_support(
                    block,
                    collections,
                    requirement_key="local_decoupling",
                    kind="capacitor",
                    role="local supply decoupling",
                    reason="Provide a local high-frequency charge path at the IC supply pins.",
                    value=decoupling,
                    architecture_revision_id=architecture_revision_id,
                    target=target,
                    placement="Adjacent to the owning IC supply pin(s); minimize the supply-return loop area.",
                    metadata={"per_supply_pin_preferred": True},
                )
            bulk_required = _fact_bool(facts, ["bulk_capacitance_required", "bulk_input_capacitor_required"])
            bulk_fact = _best_fact(facts, ["bulk_capacitance", "bulk_input_capacitance"])
            if bulk_required is True or bulk_fact:
                bulk = _value_candidate(facts, ["bulk_capacitance", "bulk_input_capacitance"])
                _append_support(
                    block,
                    collections,
                    requirement_key="bulk_capacitor",
                    kind="capacitor",
                    role="local bulk energy storage",
                    reason="Documented current-step/bulk-capacitance requirement for the owning device.",
                    value=bulk,
                    architecture_revision_id=architecture_revision_id,
                    target=target,
                    placement="Near the high-current supply entry or owning device power pins.",
                )

        elif kind == "REGULATOR":
            cin = _value_candidate(facts, ["regulator_input_capacitor", "input_capacitance", "cin", "input_capacitor"])
            cout = _value_candidate(facts, ["regulator_output_capacitor", "output_capacitance", "cout", "output_capacitor"])
            _append_support(
                block, collections,
                requirement_key="regulator_input_capacitor", kind="capacitor", role="regulator input bypass",
                reason="A bare regulator IC requires its documented input bypass/stability network; value remains unresolved when the datasheet is silent.",
                value=cin, architecture_revision_id=architecture_revision_id, target=target,
                placement="As close as practical to the regulator VIN and return pins.",
            )
            _append_support(
                block, collections,
                requirement_key="regulator_output_capacitor", kind="capacitor", role="regulator output stability capacitor",
                reason="A bare regulator IC requires its documented output stability/transient network; value remains unresolved when the datasheet is silent.",
                value=cout, architecture_revision_id=architecture_revision_id, target=target,
                placement="As close as practical to the regulator VOUT and return pins.",
            )
            adjustable = _fact_bool(facts, ["adjustable_output", "feedback_network_required"])
            if adjustable is True or _best_fact(facts, ["feedback_reference_voltage", "feedback_top_resistance", "feedback_bottom_resistance"]):
                bottom = _value_candidate(facts, ["feedback_bottom_resistance", "r_feedback_bottom", "r_bottom"])
                top = _value_candidate(facts, ["feedback_top_resistance", "r_feedback_top", "r_top"])
                calculated_top, calc_records = _calculated_feedback(component_id, facts, architecture_revision_id)
                if calculated_top and int(calculated_top.get("authority_rank") or 5) < int(top.get("authority_rank") or 5):
                    top = calculated_top
                    collections["calculation_records"].extend(calc_records)
                _append_support(
                    block, collections,
                    requirement_key="regulator_feedback_top", kind="resistor", role="regulator feedback upper resistor",
                    reason="Set the regulator output according to the selected part feedback equation.",
                    value=top, architecture_revision_id=architecture_revision_id, target={**target, "roles": ["VOUT", "FB"]},
                    placement="Close to the regulator feedback pin; keep the feedback node away from switching nodes.",
                )
                _append_support(
                    block, collections,
                    requirement_key="regulator_feedback_bottom", kind="resistor", role="regulator feedback lower resistor",
                    reason="Set the regulator output according to the selected part feedback equation.",
                    value=bottom, architecture_revision_id=architecture_revision_id, target={**target, "roles": ["FB", "GND"]},
                    placement="Close to the regulator feedback pin and local signal ground.",
                )

        elif kind == "MOSFET_SWITCH":
            direct_gate = bool(_terminals_matching(terminals, [r"\bgate\b"])) or "mosfet" in text
            driver_integrated = _fact_bool(facts, ["integrated_gate_driver", "external_gate_bias_not_required"])
            if direct_gate and driver_integrated is not True:
                pulldown = _value_candidate(
                    facts,
                    ["mosfet_gate_pulldown", "gate_pulldown_resistance", "gate_bias_resistance"],
                    generic_value=100.0,
                    generic_unit="kohm",
                    generic_reason="Approved generic gate-default candidate for directly driven MOSFETs; confirm against switching/leakage requirements.",
                )
                _append_support(
                    block, collections,
                    requirement_key="mosfet_gate_pulldown", kind="resistor", role="MOSFET gate default-state bias",
                    reason="Prevent an undriven MOSFET gate from floating when no dedicated gate driver guarantees state.",
                    value=pulldown, architecture_revision_id=architecture_revision_id,
                    target={**target, "roles": ["GATE", "GND"]},
                    placement="Close to the MOSFET gate/source terminals.",
                )
                gate_r_fact = _best_fact(facts, ["mosfet_gate_resistor", "gate_resistance", "gate_resistor"])
                if gate_r_fact or _fact_bool(facts, ["gate_resistor_required"]) is True:
                    gate_r = _value_candidate(facts, ["mosfet_gate_resistor", "gate_resistance", "gate_resistor"])
                    _append_support(
                        block, collections,
                        requirement_key="mosfet_gate_resistor", kind="resistor", role="MOSFET gate series resistor",
                        reason="Documented or explicitly required gate slew/ringing control.",
                        value=gate_r, architecture_revision_id=architecture_revision_id,
                        target={**target, "roles": ["GATE"]}, placement="Close to the MOSFET gate or gate-driver output as specified by the selected part guidance.",
                    )

        elif kind == "RELAY_DRIVER":
            clamp_integrated = _fact_bool(facts, ["integrated_flyback", "integrated_coil_clamp"])
            flyback_required = _fact_bool(facts, ["flyback_required", "coil_clamp_required"])
            if clamp_integrated is not True and (flyback_required is True or re.search(r"\b(relay|solenoid|coil)\b", text)):
                flyback = _value_candidate(facts, ["flyback_diode", "flyback_clamp", "coil_clamp_voltage"])
                _append_support(
                    block, collections,
                    requirement_key="flyback_diode", kind="flyback_diode", role="inductive-load flyback/clamp",
                    reason="Clamp inductive energy from a relay/solenoid/coil when no documented integrated clamp exists.",
                    value=flyback, architecture_revision_id=architecture_revision_id,
                    target={**target, "roles": ["COIL_POSITIVE", "COIL_RETURN"]},
                    placement="Close to the inductive load or switching device to minimize the high-di/dt loop.",
                    metadata={"exact_voltage_current_rating_required_before_release": True},
                )

        elif kind == "CONNECTOR_PROTECTION":
            metadata = _mapping(component.get("metadata"))
            external = component.get("external_connector") is True or metadata.get("external_connector") is True or metadata.get("off_board") is True
            esd_required = _fact_bool(facts, ["connector_esd_required", "esd_protection_required"])
            if external or esd_required is True:
                esd = _value_candidate(facts, ["connector_esd", "esd_protection", "tvs_standoff_voltage"])
                _append_support(
                    block, collections,
                    requirement_key="connector_esd", kind="tvs_diode", role="connector-side ESD/transient clamp",
                    reason="External connector exposure requires an explicit protection decision; exact device/rating remains unresolved without source evidence.",
                    value=esd, architecture_revision_id=architecture_revision_id,
                    target={**target, "roles": ["EXTERNAL_SIGNAL", "RETURN"]},
                    placement="At the connector entry before sensitive circuitry, with the shortest practical discharge path to the designated return/chassis.",
                    metadata={"protection_device_rating_required": True},
                )

        elif kind == "MOTOR_DRIVER":
            bulk_required = _fact_bool(facts, ["bulk_capacitance_required", "driver_bulk_capacitance_required"])
            bulk_fact = _best_fact(facts, ["bulk_capacitance", "driver_bulk_capacitance"])
            if bulk_required is True or bulk_fact:
                bulk = _value_candidate(facts, ["bulk_capacitance", "driver_bulk_capacitance"])
                _append_support(
                    block, collections,
                    requirement_key="bulk_capacitor", kind="capacitor", role="driver input bulk capacitor",
                    reason="The selected driver/application guidance requires local bulk energy storage for load-current transients.",
                    value=bulk, architecture_revision_id=architecture_revision_id, target=target,
                    placement="Near the high-current driver supply input with a low-inductance return path.",
                )
            current_sense = _best_fact(facts, ["current_sense_resistance", "shunt_resistance"])
            if current_sense or _fact_bool(facts, ["current_sense_required"]) is True:
                value = _value_candidate(facts, ["current_sense_resistance", "shunt_resistance"])
                _append_support(
                    block, collections,
                    requirement_key="current_sense", kind="current_sense_resistor", role="driver current sense",
                    reason="Selected driver/protection requirements call for a current-sense element.",
                    value=value, architecture_revision_id=architecture_revision_id, target={**target, "roles": ["CURRENT_PATH", "SENSE"]},
                    placement="In the documented current path with Kelvin sensing where the selected implementation requires it.",
                )

        elif kind == "ANALOG_INPUT":
            divider_required = _fact_bool(facts, ["adc_divider_required", "input_divider_required"])
            ratio, ratio_calcs = _adc_divider_ratio(component_id, facts, architecture_revision_id)
            if divider_required is True or ratio is not None or _best_fact(facts, ["adc_divider_top_resistance", "adc_divider_bottom_resistance"]):
                top = _value_candidate(facts, ["adc_divider_top_resistance", "divider_top_resistance"])
                bottom = _value_candidate(facts, ["adc_divider_bottom_resistance", "divider_bottom_resistance"])
                if ratio_calcs:
                    collections["calculation_records"].extend(ratio_calcs)
                common_meta = {"required_ratio": ratio} if ratio is not None else {}
                _append_support(
                    block, collections, requirement_key="adc_divider_top", kind="resistor", role="ADC divider upper resistor",
                    reason="Scale the documented source range into the ADC input range without exceeding the ADC limit.",
                    value=top, architecture_revision_id=architecture_revision_id, target={**target, "roles": ["ANALOG_SOURCE", "ADC_INPUT"]},
                    placement="Close to the ADC input when practical; observe source-impedance and leakage constraints.", metadata=common_meta,
                )
                _append_support(
                    block, collections, requirement_key="adc_divider_bottom", kind="resistor", role="ADC divider lower resistor",
                    reason="Complete the documented ADC attenuation network.",
                    value=bottom, architecture_revision_id=architecture_revision_id, target={**target, "roles": ["ADC_INPUT", "GND"]},
                    placement="Close to the ADC input when practical; observe source-impedance and leakage constraints.", metadata=common_meta,
                )
            rc_required = _fact_bool(facts, ["rc_filter_required", "analog_filter_required"])
            r_fact = _best_fact(facts, ["rc_filter_resistance", "filter_resistance"])
            c_fact = _best_fact(facts, ["rc_filter_capacitance", "filter_capacitance"])
            if rc_required is True or r_fact or c_fact or _best_fact(facts, ["rc_cutoff_frequency", "filter_cutoff_frequency"]):
                r_value = _value_candidate(facts, ["rc_filter_resistance", "filter_resistance"])
                c_value = _value_candidate(facts, ["rc_filter_capacitance", "filter_capacitance"])
                calc_r, calc_c, calc_records = _calculated_rc_filter(component_id, facts, architecture_revision_id)
                collections["calculation_records"].extend(calc_records)
                if calc_r and int(calc_r.get("authority_rank") or 5) < int(r_value.get("authority_rank") or 5):
                    r_value = calc_r
                if calc_c and int(calc_c.get("authority_rank") or 5) < int(c_value.get("authority_rank") or 5):
                    c_value = calc_c
                _append_support(
                    block, collections, requirement_key="rc_filter_resistor", kind="resistor", role="analog RC filter resistor",
                    reason="Documented analog filtering/anti-alias requirement.", value=r_value, architecture_revision_id=architecture_revision_id,
                    target={**target, "roles": ["ANALOG_SOURCE", "FILTER_NODE"]}, placement="Close to the ADC/sensor input when used for anti-alias/noise filtering.",
                )
                _append_support(
                    block, collections, requirement_key="rc_filter_capacitor", kind="capacitor", role="analog RC filter capacitor",
                    reason="Documented analog filtering/anti-alias requirement.", value=c_value, architecture_revision_id=architecture_revision_id,
                    target={**target, "roles": ["FILTER_NODE", "GND"]}, placement="Close to the ADC/sensor input and quiet return.",
                )


    # Cross-cutting protection/verification supports attach once to the most
    # electrically relevant block instead of being duplicated across every
    # block emitted for the same primary component.
    if blocks:
        preferred_order = {
            "CONNECTOR_PROTECTION": 0, "MCU_POWER": 1, "IC_POWER": 1, "REGULATOR": 1,
            "MOTOR_DRIVER": 2, "MOSFET_SWITCH": 2, "ANALOG_INPUT": 3, "SENSOR_INTERFACE": 4, "MCU_CORE": 5,
        }
        attachment_block = sorted(blocks, key=lambda item: (preferred_order.get(_text(item.get("kind")), 20), _text(item.get("id"))))[0]
        explicit_rules = [
            ("reverse_polarity", "diode", ["reverse_polarity_required", "reverse_polarity_protection"], ["reverse_polarity_device", "reverse_polarity_drop"], "Reverse-polarity protection required by documented design intent."),
            ("fuse", "fuse", ["fuse_required"], ["fuse_rating", "fuse_current"], "Input/branch fuse required by documented design intent."),
            ("current_sense", "current_sense_resistor", ["current_sense_required"], ["current_sense_resistance", "shunt_resistance"], "Current-sense element required by documented measurement/protection intent."),
            ("tvs", "tvs_diode", ["tvs_required", "transient_protection_required"], ["tvs_standoff_voltage", "tvs_clamp_voltage"], "Transient-voltage suppression required by documented electrical exposure/protection intent."),
            ("test_point", "test_point", ["test_point_required"], ["test_point_required"], "Test access required by documented verification/manufacturing intent."),
        ]
        existing_keys = {_text(_mapping(item.get("metadata")).get("requirement_key")) for item in collections["circuit_components"] if _text(item.get("owner_component_id")) == component_id}
        for requirement_key, support_kind, trigger_keys, value_keys, reason in explicit_rules:
            if requirement_key in existing_keys:
                continue
            trigger = _fact_bool(facts, trigger_keys)
            value_fact = _best_fact(facts, value_keys)
            if trigger is True or value_fact:
                value = _value_candidate(facts, value_keys)
                _append_support(
                    attachment_block, collections,
                    requirement_key=requirement_key, kind=support_kind, role=requirement_key.replace("_", " "),
                    reason=reason, value=value, architecture_revision_id=architecture_revision_id, target=target,
                    value_required=support_kind not in {"test_point"},
                    placement=("Near the protected power/connector entry." if requirement_key in {"reverse_polarity", "fuse", "tvs"} else ""),
                )

    # Optional MCU sub-blocks are created only when the selected part evidence or
    # documented terminal catalog shows the corresponding function.
    if "MCU_CORE" in kinds:
        extra_blocks: list[tuple[str, Sequence[str], str]] = []
        if _best_fact(facts, ["reset_bias", "reset_pullup", "reset_pulldown"]) or _terminals_matching(terminals, [r"\b(n?reset|nrst)\b"]):
            extra_blocks.append(("MCU_RESET", ["reset_bias", "reset_pullup", "reset_pulldown"], "Reset-state support defined by selected-part evidence."))
        if _best_fact(facts, ["boot_strap", "boot_pullup", "boot_pulldown"]) or _terminals_matching(terminals, [r"\bboot\d*\b"]):
            extra_blocks.append(("MCU_BOOT", ["boot_strap", "boot_pullup", "boot_pulldown"], "Boot-mode strap support defined by selected-part evidence."))
        if _best_fact(facts, ["oscillator_support", "crystal_load_capacitance", "external_clock_required"]) or _terminals_matching(terminals, [r"\b(osc|xtal)\w*\b"]):
            extra_blocks.append(("MCU_CLOCK", ["oscillator_support", "crystal_load_capacitance", "external_clock_required"], "Clock/oscillator support defined by selected-part evidence."))
        if _best_fact(facts, ["programming_connector", "programming_debug_connector_required"]) or _terminals_matching(terminals, [r"\b(swd|jtag|tck|tms|swdio|swclk)\b"]):
            extra_blocks.append(("MCU_PROGRAMMING", ["programming_connector", "programming_debug_connector_required"], "Programming/debug access defined by selected-part evidence."))
        for kind, keys, reason in extra_blocks:
            block = _block(
                kind, owner_component_id=component_id, component_ids=[component_id], interface_ids=[],
                part_ids=[part_id] if part_id else [], architecture_revision_id=architecture_revision_id,
                requirement_ids=requirement_ids, evidence_ids=evidence_ids, description=reason,
            )
            blocks.append(block)
            if kind == "MCU_RESET":
                bias = _value_candidate(facts, ["reset_bias", "reset_pullup", "reset_pulldown"])
                if bias.get("value") not in (None, "", [], {}) or _best_fact(facts, ["reset_bias", "reset_pullup", "reset_pulldown"]):
                    _append_support(block, collections, requirement_key="reset_bias", kind="resistor", role="reset bias", reason="Selected-part documentation requires an external reset bias network.", value=bias, architecture_revision_id=architecture_revision_id, target={**target, "roles": ["RESET"]}, placement="Close to the reset pin; route away from high-noise switching nodes.")
            elif kind == "MCU_BOOT":
                strap = _value_candidate(facts, ["boot_strap", "boot_pullup", "boot_pulldown"])
                if strap.get("value") not in (None, "", [], {}) or _best_fact(facts, ["boot_strap", "boot_pullup", "boot_pulldown"]):
                    _append_support(block, collections, requirement_key="boot_strap", kind="resistor", role="boot-mode strap", reason="Selected-part documentation requires an external boot-state strap.", value=strap, architecture_revision_id=architecture_revision_id, target={**target, "roles": ["BOOT"]}, placement="Close to the boot/configuration pin.")
            elif kind == "MCU_CLOCK":
                # Do not invent crystal frequency or load capacitors.  We only
                # create them when evidence explicitly requires an external clock.
                required = _fact_bool(facts, ["external_clock_required"])
                oscillator_fact = _best_fact(facts, ["oscillator_support", "crystal_frequency", "external_clock_required"])
                if required is True or oscillator_fact:
                    osc = _value_candidate(facts, ["crystal_frequency", "oscillator_frequency", "oscillator_support"])
                    _append_support(block, collections, requirement_key="oscillator", kind="crystal", role="external oscillator/crystal", reason="Selected-part documentation requires/provides an external clock implementation.", value=osc, architecture_revision_id=architecture_revision_id, target={**target, "roles": ["OSC_IN", "OSC_OUT"]}, placement="Close to oscillator pins with short, symmetric traces and a quiet return region.")
                    load = _value_candidate(facts, ["crystal_load_capacitance", "oscillator_load_capacitance"])
                    if load.get("value") not in (None, "", [], {}):
                        for side in ("1", "2"):
                            _append_support(block, collections, requirement_key=f"oscillator_load_cap_{side}", kind="capacitor", role=f"oscillator load capacitor {side}", reason="Selected-part/crystal evidence specifies the load capacitance network.", value=load, architecture_revision_id=architecture_revision_id, target={**target, "roles": [f"OSC_{side}", "GND"]}, placement="Immediately adjacent to the oscillator network; minimize parasitic loop area.")
            elif kind == "MCU_PROGRAMMING":
                connector_required = _fact_bool(facts, ["programming_debug_connector_required"])
                if connector_required is True:
                    value = _unresolved_value()
                    _append_support(block, collections, requirement_key="programming_connector", kind="connector", role="programming/debug connector", reason="Selected-part or product requirements call for external programming/debug access.", value=value, architecture_revision_id=architecture_revision_id, target={**target, "roles": ["DEBUG"]}, value_required=False, metadata={"connector_specification_required": True})

    return blocks


def _synthesize_interface_block(
    intent: Mapping[str, Any],
    revision: Mapping[str, Any],
    components_by_id: Mapping[str, Mapping[str, Any]],
    role_by_component: Mapping[str, Mapping[str, Any]],
    facts_by_component: Mapping[str, Sequence[Mapping[str, Any]]],
    terminals_by_component: Mapping[str, Sequence[Mapping[str, Any]]],
    architecture_revision_id: str,
    collections: MutableMapping[str, list[dict[str, Any]]],
) -> dict[str, Any] | None:
    kind = _interface_block_kind(intent)
    source = _mapping(intent.get("source"))
    target_ep = _mapping(intent.get("target"))
    if not kind:
        terminal_by_id = {
            _text(item.get("id")): item
            for item in _list(revision.get("physical_terminals"))
            if isinstance(item, Mapping) and _text(item.get("id"))
        }
        endpoint_terminal_ids = _unique([source.get("physical_terminal_id"), target_ep.get("physical_terminal_id")])
        if any(_token(_mapping(terminal_by_id.get(terminal_id)).get("electrical_type")) in {"open_drain", "open_collector"} for terminal_id in endpoint_terminal_ids):
            kind = "OPEN_DRAIN_INTERFACE"
    if not kind:
        return None
    source_id = _text(source.get("component_id"))
    target_id = _text(target_ep.get("component_id"))
    interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
    component_ids = _unique([source_id, target_id])
    owner = source_id or target_id
    part_by_component = _part_by_component(revision)
    evidence_ids = _unique([*_list(intent.get("evidence_ids")), *[_text(item) for component_id in component_ids for item in _list(part_by_component.get(component_id, {}).get("evidence_ids"))]])
    requirement_ids = _unique(_list(intent.get("requirement_ids")))
    block = _block(
        kind,
        owner_component_id=owner,
        component_ids=component_ids,
        interface_ids=[interface_id],
        part_ids=[_text(part_by_component.get(component_id, {}).get("id")) for component_id in component_ids],
        architecture_revision_id=architecture_revision_id,
        requirement_ids=requirement_ids,
        evidence_ids=evidence_ids,
    )
    owner_terminals = list(terminals_by_component.get(owner, []))
    combined_facts = [dict(fact) for component_id in component_ids for fact in facts_by_component.get(component_id, [])]
    target = _owner_target(owner, owner_terminals, interface_id=interface_id, roles=[_text(source.get("logical_role")), _text(target_ep.get("logical_role"))])

    if kind == "I2C_BUS":
        integrated = any(_fact_bool(facts_by_component.get(component_id, []), ["integrated_i2c_pullups", "i2c_pullups_integrated"]) is True for component_id in component_ids)
        if not integrated:
            value = _value_candidate(
                combined_facts,
                ["i2c_pullup", "i2c_pullup_resistance", "open_drain_pullup_resistance"],
                generic_value=4.7,
                generic_unit="kohm",
                generic_reason="Approved provisional I2C pull-up candidate. Final resistance must be checked against bus capacitance, speed, sink-current and device/module-integrated pull-ups.",
            )
            for signal in ("SDA", "SCL"):
                _append_support(
                    block, collections,
                    requirement_key=f"i2c_{signal.lower()}_pullup", kind="resistor", role=f"I2C {signal} pull-up",
                    reason="I2C is an open-drain/open-collector bus and requires a pull-up unless a verified module/part already provides one.",
                    value=value, architecture_revision_id=architecture_revision_id,
                    target={**target, "roles": [signal, "BUS_SUPPLY"]},
                    placement="On the bus with a short connection to the selected logic rail; avoid duplicating verified module pull-ups.",
                )

    elif kind == "CAN_INTERFACE":
        integrated = any(_fact_bool(facts_by_component.get(component_id, []), ["integrated_can_termination", "can_termination_integrated"]) is True for component_id in component_ids)
        if not integrated:
            value = _value_candidate(
                combined_facts,
                ["can_termination", "can_termination_resistance"],
                generic_value=120.0,
                generic_unit="ohm",
                generic_reason="Classical high-speed CAN nominal termination candidate; actual termination count/location must match verified physical bus topology.",
            )
            _append_support(
                block, collections,
                requirement_key="can_termination", kind="resistor", role="CAN differential termination",
                reason="A CAN physical bus requires termination at verified bus ends unless termination is already integrated/documented.",
                value=value, architecture_revision_id=architecture_revision_id,
                target={**target, "roles": ["CANH", "CANL"]},
                placement="At a verified physical end of the CAN trunk, across CANH and CANL.",
                metadata={"bus_end_assignment_required": True},
            )

    elif kind == "RS485_INTERFACE":
        integrated = any(_fact_bool(facts_by_component.get(component_id, []), ["integrated_rs485_termination", "rs485_termination_integrated"]) is True for component_id in component_ids)
        if not integrated:
            value = _value_candidate(
                combined_facts,
                ["rs485_termination", "rs485_termination_resistance"],
                generic_value=120.0,
                generic_unit="ohm",
                generic_reason="Common RS-485 twisted-pair termination candidate; verify against cable characteristic impedance and bus-end topology.",
            )
            _append_support(
                block, collections,
                requirement_key="rs485_termination", kind="resistor", role="RS-485 differential termination",
                reason="The RS-485 bus termination decision must be explicit and located at verified cable/bus ends.",
                value=value, architecture_revision_id=architecture_revision_id,
                target={**target, "roles": ["A", "B"]}, placement="At the verified end of the RS-485 cable/trunk.", metadata={"bus_end_assignment_required": True},
            )
        bias_required = any(_fact_bool(facts_by_component.get(component_id, []), ["rs485_bias_required", "failsafe_bias_required"]) is True for component_id in component_ids)
        if bias_required:
            bias = _value_candidate(combined_facts, ["rs485_bias_resistance", "failsafe_bias_resistance"])
            for side in ("pullup", "pulldown"):
                _append_support(block, collections, requirement_key=f"rs485_bias_{side}", kind="resistor", role=f"RS-485 failsafe {side}", reason="Selected transceiver/application guidance requires external failsafe biasing.", value=bias, architecture_revision_id=architecture_revision_id, target={**target, "roles": ["A", "B", "BUS_SUPPLY", "GND"]}, placement="At the designated bias node; do not duplicate integrated failsafe bias networks.")

    elif kind == "SPI_INTERFACE":
        roles = {_token(source.get("logical_role")), _token(target_ep.get("logical_role"))}
        cs_involved = bool(roles.intersection({"cs", "chip_select", "nss", "ss"}))
        bias_required = any(_fact_bool(facts_by_component.get(component_id, []), ["spi_chip_select_bias_required", "chip_select_bias_required"]) is True for component_id in component_ids)
        if cs_involved and bias_required:
            bias = _value_candidate(
                combined_facts,
                ["spi_chip_select_bias", "chip_select_bias_resistance"],
                generic_value=10.0,
                generic_unit="kohm",
                generic_reason="Provisional chip-select default-state bias. Confirm the idle polarity, internal pulls, leakage and startup behavior for the selected devices.",
            )
            _append_support(
                block, collections,
                requirement_key="spi_cs_bias", kind="resistor", role="SPI chip-select bias",
                reason="The documented SPI startup/default-state requirement calls for external chip-select bias.",
                value=bias, architecture_revision_id=architecture_revision_id,
                target={**target, "roles": ["CS", "BIAS_RAIL"]},
                placement="Near the receiving device chip-select input when the selected-device guidance requires it.",
            )

    elif kind == "OPEN_DRAIN_INTERFACE":
        integrated = any(_fact_bool(facts_by_component.get(component_id, []), ["integrated_pullup", "open_drain_pullup_integrated"]) is True for component_id in component_ids)
        if not integrated:
            pullup = _value_candidate(
                combined_facts,
                ["open_drain_pullup", "open_drain_pullup_resistance"],
                generic_value=4.7,
                generic_unit="kohm",
                generic_reason="Provisional open-drain pull-up candidate; verify rise-time, capacitance, sink current and logic rail.",
            )
            _append_support(
                block, collections, requirement_key="open_drain_pullup", kind="resistor", role="open-drain pull-up",
                reason="A verified open-drain/open-collector signal requires an external pull-up unless a documented implementation already provides one.",
                value=pullup, architecture_revision_id=architecture_revision_id,
                target={**target, "roles": ["OPEN_DRAIN_SIGNAL", "LOGIC_SUPPLY"]}, placement="On the signal with a short connection to the selected logic rail.",
            )

    elif kind == "USB_INTERFACE":
        interface_text = " ".join([
            _text(intent.get("protocol")), _text(intent.get("id")),
            _text(_mapping(intent.get("source")).get("logical_role")),
            _text(_mapping(intent.get("target")).get("logical_role")),
            _text(_mapping(intent.get("metadata")).get("connector_type")),
        ]).lower()
        type_c = "type-c" in interface_text or "type_c" in interface_text or "usb-c" in interface_text or "usb_c" in interface_text
        if type_c:
            role_text = _token(_mapping(intent.get("metadata")).get("power_role") or _mapping(intent.get("metadata")).get("usb_c_role"))
            cc_fact = _best_fact(combined_facts, ["usb_c_cc", "usb_c_cc_resistance"])
            if cc_fact or role_text in {"sink", "ufp", "device"}:
                cc = _value_candidate(
                    combined_facts,
                    ["usb_c_cc", "usb_c_cc_resistance"],
                    generic_value=5.1 if role_text in {"sink", "ufp", "device"} else None,
                    generic_unit="kohm",
                    generic_reason="USB-C sink Rd nominal candidate; source Rp must not be guessed because advertised current changes the required value.",
                )
                for cc_name in ("CC1", "CC2"):
                    _append_support(block, collections, requirement_key=f"usb_c_{cc_name.lower()}", kind="resistor", role=f"USB-C {cc_name} configuration resistor", reason="USB-C configuration-channel termination is required for the documented connector power/data role.", value=cc, architecture_revision_id=architecture_revision_id, target={**target, "roles": [cc_name, "GND" if role_text in {"sink", "ufp", "device"} else "VBUS"]}, placement="Close to the USB-C receptacle/controller as required by the selected implementation.")
        esd_integrated = any(_fact_bool(facts_by_component.get(component_id, []), ["integrated_usb_esd", "usb_esd_integrated"]) is True for component_id in component_ids)
        external_usb = any(_mapping(components_by_id.get(component_id, {})).get("external_connector") is True or _mapping(_mapping(components_by_id.get(component_id, {})).get("metadata")).get("external_connector") is True for component_id in component_ids)
        esd_required = any(_fact_bool(facts_by_component.get(component_id, []), ["usb_esd_required", "esd_protection_required"]) is True for component_id in component_ids)
        if not esd_integrated and (external_usb or esd_required):
            esd = _value_candidate(combined_facts, ["usb_esd", "usb_esd_standoff_voltage", "esd_protection"])
            _append_support(block, collections, requirement_key="usb_esd", kind="tvs_diode", role="USB connector ESD protection", reason="External USB lines require an explicit ESD-protection decision; exact capacitance/standoff/clamp ratings require evidence.", value=esd, architecture_revision_id=architecture_revision_id, target={**target, "roles": ["USB_SIGNAL", "GND"]}, placement="Immediately behind the connector with a short discharge path and minimal high-speed stub.", metadata={"low_capacitance_requirement_unresolved": esd.get("value") in (None, "")})

    return block


def _block_status(block: MutableMapping[str, Any], components_by_id: Mapping[str, Mapping[str, Any]]) -> None:
    support_ids = _unique(_list(block.get("support_component_ids")))
    block["support_component_ids"] = support_ids
    block["terminal_ids"] = _unique(_list(block.get("terminal_ids")))
    block["circuit_terminal_ids"] = _unique(_list(block.get("circuit_terminal_ids")))
    block["evidence_ids"] = _unique(_list(block.get("evidence_ids")))
    block["calculation_ids"] = _unique(_list(block.get("calculation_ids")))
    if not support_ids:
        block["status"] = "ready"
        block["synthesis_authority"] = SupportAuthority.UNRESOLVED.value
        return
    components = [components_by_id[item] for item in support_ids if item in components_by_id]
    ranks = [int(item.get("authority_rank") or 5) for item in components]
    # Resolution dispositions describe only *open* support proof work.  Closed
    # deterministic/evidence-backed values must not make a provisional block look
    # retryable merely because another support component in the same block is open.
    dispositions = _unique(
        _text(_mapping(item.get("metadata")).get("resolution_disposition"))
        for item in components
        if (
            item.get("provisional") is True
            or _text(item.get("status")) in {"provisional", "unresolved"}
        )
        and _text(_mapping(item.get("metadata")).get("resolution_disposition"))
    )
    block_metadata = _mapping(block.get("metadata"))
    block_metadata["support_resolution_dispositions"] = dispositions
    block_metadata["support_terminal_dispositions"] = [item for item in dispositions if item in _SUPPORT_TERMINAL_DISPOSITIONS]
    block_metadata["support_retryable_dispositions"] = [item for item in dispositions if item in _SUPPORT_RETRYABLE_DISPOSITIONS]
    block["metadata"] = block_metadata
    if any(_text(item.get("status")) == "unresolved" for item in components):
        block["status"] = "blocked"
    elif any(item.get("provisional") is True or _text(item.get("status")) == "provisional" for item in components):
        block["status"] = "provisional"
    else:
        block["status"] = "resolved"
    best_rank = min(ranks) if ranks else 5
    authority = next((name for name, rank in _AUTHORITY_RANK.items() if rank == best_rank), SupportAuthority.UNRESOLVED.value)
    block["synthesis_authority"] = authority




def _support_obligation(
    *,
    architecture_revision_id: str,
    subject_type: str,
    subject_id: str,
    component_ids: Sequence[str] = (),
    interface_ids: Sequence[str] = (),
    block_kinds: Sequence[str] = (),
    status: str,
    prerequisites: Sequence[Mapping[str, Any]] = (),
    block_ids: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        "id": _stable_id("support_obligation", architecture_revision_id, subject_type, subject_id, ",".join(sorted(_unique(block_kinds)))),
        "subject_type": subject_type,
        "subject_id": subject_id,
        "component_ids": _unique(component_ids),
        "architecture_interface_ids": _unique(interface_ids),
        "block_kinds": _unique(block_kinds),
        "status": status,
        "declared_prerequisites": list(STAGE_PREREQUISITES["support_synthesis"]),
        "prerequisites": [deepcopy(dict(item)) for item in prerequisites],
        "circuit_block_ids": _unique(block_ids),
    }


def _resolve_support_obligation_states(
    obligations: Sequence[Mapping[str, Any]],
    *,
    block_by_id: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for raw in obligations:
        item = deepcopy(dict(raw))
        if _token(item.get("status")) != "activated":
            result.append(item)
            continue
        blocks = [_mapping(block_by_id.get(block_id)) for block_id in _list(item.get("circuit_block_ids")) if _mapping(block_by_id.get(block_id))]
        dispositions = _unique(
            disposition
            for block in blocks
            for disposition in _list(_mapping(block.get("metadata")).get("support_resolution_dispositions"))
            if _text(disposition)
        )
        item["resolution_dispositions"] = dispositions
        item["terminal_resolution"] = bool(dispositions) and all(disposition in _SUPPORT_TERMINAL_DISPOSITIONS for disposition in dispositions)
        item["retryable"] = any(disposition in _SUPPORT_RETRYABLE_DISPOSITIONS for disposition in dispositions)
        if not blocks:
            item["status"] = SupportObligationStatus.NOT_APPLICABLE.value
        elif any(_token(block.get("status")) in {"blocked", "unresolved"} for block in blocks):
            item["status"] = SupportObligationStatus.UNRESOLVED.value
        elif any(_token(block.get("status")) == "provisional" for block in blocks):
            item["status"] = SupportObligationStatus.PROVISIONAL.value
        elif any(_unique(_list(block.get("support_component_ids"))) for block in blocks):
            item["status"] = SupportObligationStatus.VERIFIED.value
        else:
            item["status"] = SupportObligationStatus.RESOLVED.value
        result.append(item)
    return result


def _support_obligation_findings(
    obligations: Sequence[Mapping[str, Any]],
    architecture_revision_id: str,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for obligation in obligations:
        status = _token(obligation.get("status"))
        if status != SupportObligationStatus.PENDING_DEPENDENCY.value:
            continue
        missing = [
            _text(item.get("prerequisite"))
            for item in _list(obligation.get("prerequisites"))
            if isinstance(item, Mapping) and item.get("satisfied") is False
        ]
        findings.append({
            "id": _stable_id("finding", "support_pending_dependency", obligation.get("id")),
            "code": "SUPPORT.PENDING_DEPENDENCY",
            "severity": "pending_dependency",
            "classification": "pending_dependency",
            "subject_type": _text(obligation.get("subject_type")) or "support_obligation",
            "subject_id": _text(obligation.get("subject_id")),
            "message": "Support synthesis is waiting for authoritative upstream inputs; no support failure has been declared.",
            "affected_component_ids": _unique(_list(obligation.get("component_ids"))),
            "affected_circuit_block_ids": _unique(_list(obligation.get("circuit_block_ids"))),
            "traceability": {
                "architecture_revision_id": architecture_revision_id,
                "architecture_component_ids": _unique(_list(obligation.get("component_ids"))),
                "architecture_interface_ids": _unique(_list(obligation.get("architecture_interface_ids"))),
                "requirement_ids": [],
                "evidence_ids": [],
            },
            "metadata": {
                "support_obligation_id": _text(obligation.get("id")),
                "missing_prerequisites": _unique(missing),
            },
        })
    return findings


def _support_summary(
    body: MutableMapping[str, Any],
    *,
    circuit_components: Sequence[Mapping[str, Any]],
    support_findings: Sequence[Mapping[str, Any]],
    obligations: Sequence[Mapping[str, Any]],
    terminal_ready: bool,
) -> None:
    blockers = [item for item in support_findings if _token(item.get("classification") or item.get("severity")) == "blocker"]
    provisional_findings = [item for item in support_findings if _text(item.get("code")) == "SUPPORT.PROVISIONAL_VALUE"]
    pending = [item for item in obligations if _token(item.get("status")) == SupportObligationStatus.PENDING_DEPENDENCY.value]
    unresolved = [item for item in obligations if _token(item.get("status")) == SupportObligationStatus.UNRESOLVED.value]
    provisional_obligations = [item for item in obligations if _token(item.get("status")) == SupportObligationStatus.PROVISIONAL.value]
    verification_obligations = [
        item for item in obligations
        if _SUPPORT_DISPOSITION_VERIFY in _list(item.get("resolution_dispositions"))
    ]
    user_decision_obligations = [
        item for item in obligations
        if _SUPPORT_DISPOSITION_USER in _list(item.get("resolution_dispositions"))
    ]
    retryable_obligations = [item for item in obligations if item.get("retryable") is True]
    terminal_disposition_obligations = [item for item in obligations if item.get("terminal_resolution") is True]
    required_components = [dict(item) for item in circuit_components if isinstance(item, Mapping) and item.get("required") is not False]

    if pending:
        support_status = SupportSynthesisStatus.SUPPORT_PENDING_DEPENDENCY.value
        support_ready = False
    elif blockers or unresolved:
        support_status = SupportSynthesisStatus.SUPPORT_UNRESOLVED.value
        support_ready = False
    elif provisional_findings or provisional_obligations:
        support_status = SupportSynthesisStatus.SUPPORT_PROVISIONAL.value
        support_ready = False
    else:
        support_status = SupportSynthesisStatus.SUPPORT_RESOLVED.value
        support_ready = True

    support_netlist_ready = all(_unique(_list(item.get("semantic_net_ids"))) for item in required_components) if required_components else True
    body["support_obligations"] = sorted(
        [deepcopy(dict(item)) for item in obligations],
        key=lambda item: (_text(item.get("subject_type")), _text(item.get("subject_id")), _text(item.get("id"))),
    )
    body["terminal_wiring_ready"] = terminal_ready
    body["support_synthesis_status"] = support_status
    body["support_ready"] = support_ready
    body["support_netlist_ready"] = support_netlist_ready
    body["wiring_ready"] = bool(terminal_ready and support_ready and support_netlist_ready)
    counts = {
        status.value: sum(1 for item in obligations if _token(item.get("status")) == status.value)
        for status in SupportObligationStatus
    }
    advanced_component_ids = sorted({
        _text(component_id)
        for obligation in obligations
        if _token(obligation.get("status")) in {
            SupportObligationStatus.NOT_APPLICABLE.value,
            SupportObligationStatus.RESOLVED.value,
            SupportObligationStatus.VERIFIED.value,
            "activated",
        }
        for component_id in _list(obligation.get("component_ids"))
        if _text(component_id)
    })
    pending_component_ids = sorted({
        _text(component_id)
        for obligation in obligations
        if _token(obligation.get("status")) in {
            SupportObligationStatus.PENDING_DEPENDENCY.value,
            SupportObligationStatus.UNRESOLVED.value,
            SupportObligationStatus.PROVISIONAL.value,
        }
        for component_id in _list(obligation.get("component_ids"))
        if _text(component_id)
    })
    closed_obligation_count = sum(
        1 for item in obligations
        if _token(item.get("status")) in {
            SupportObligationStatus.NOT_APPLICABLE.value,
            SupportObligationStatus.RESOLVED.value,
            SupportObligationStatus.VERIFIED.value,
        }
    )
    pending_dependency_obligation_count = sum(
        1 for item in obligations
        if _token(item.get("status")) == SupportObligationStatus.PENDING_DEPENDENCY.value
    )
    eligible_obligation_count = max(0, len(obligations) - pending_dependency_obligation_count)
    body["support_synthesis_summary"] = {
        "declared_prerequisites": list(STAGE_PREREQUISITES["support_synthesis"]),
        "circuit_block_count": len(_list(body.get("circuit_blocks"))),
        "support_component_count": len(circuit_components),
        "required_support_component_count": len(required_components),
        "advanced_component_ids": advanced_component_ids,
        "pending_component_ids": pending_component_ids,
        "blocker_count": len(blockers),
        "pending_dependency_count": len(pending),
        "provisional_count": len(provisional_findings) + len(provisional_obligations),
        "obligation_count": len(obligations),
        "closed_obligation_count": closed_obligation_count,
        "eligible_obligation_count": eligible_obligation_count,
        "pending_dependency_obligation_count": pending_dependency_obligation_count,
        "provisional_obligation_count": len(provisional_obligations),
        "materialized_support_component_count": len(circuit_components),
        "obligation_status_counts": counts,
        "verification_required_obligation_ids": sorted(_text(item.get("id")) for item in verification_obligations if _text(item.get("id"))),
        "user_decision_obligation_ids": sorted(_text(item.get("id")) for item in user_decision_obligations if _text(item.get("id"))),
        "retryable_obligation_ids": sorted(_text(item.get("id")) for item in retryable_obligations if _text(item.get("id"))),
        "terminal_disposition_obligation_ids": sorted(_text(item.get("id")) for item in terminal_disposition_obligations if _text(item.get("id"))),
        "retryable_component_ids": sorted({
            _text(component_id)
            for item in retryable_obligations
            for component_id in _list(item.get("component_ids"))
            if _text(component_id)
        }),
        "verification_required_component_ids": sorted({
            _text(component_id)
            for item in verification_obligations
            for component_id in _list(item.get("component_ids"))
            if _text(component_id)
        }),
        "user_decision_component_ids": sorted({
            _text(component_id)
            for item in user_decision_obligations
            for component_id in _list(item.get("component_ids"))
            if _text(component_id)
        }),
        "unresolved_component_ids": sorted({_text(item.get("subject_id")) for item in blockers if _text(item.get("subject_type")) == "circuit_component"}),
        "provisional_component_ids": sorted({_text(item.get("subject_id")) for item in provisional_findings}),
        "terminal_wiring_ready": terminal_ready,
        "support_ready": support_ready,
        "support_netlist_ready": support_netlist_ready,
        "semantic_netlist_pending_component_ids": sorted(_text(item.get("id")) for item in required_components if not _unique(_list(item.get("semantic_net_ids")))),
    }


def _update_support_readiness_requirements(body: MutableMapping[str, Any]) -> None:
    architecture_revision_id = _text(body.get("architecture_revision_id"))
    base_requirements = [
        dict(item) for item in _list(body.get("electrical_requirements"))
        if isinstance(item, Mapping) and not _text(item.get("kind")).startswith("support_component_")
    ]
    components = [dict(item) for item in _list(body.get("circuit_components")) if isinstance(item, Mapping)]
    by_owner: dict[str, list[dict[str, Any]]] = {}
    for component in components:
        by_owner.setdefault(_text(component.get("owner_component_id")), []).append(component)
        component_id = _text(component.get("id"))
        evidence_ids = _unique(_list(component.get("evidence_ids")))
        trace = _mapping(component.get("traceability"))
        metadata = _mapping(component.get("metadata"))
        value_required = metadata.get("value_required") is not False
        value_status = _text(component.get("value_status")) if value_required else PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value
        base_requirements.append(to_primitive(ElectricalRequirements(
            id=_stable_id("requirement", "support_value", component_id),
            kind="support_component_value",
            subject_type="circuit_component",
            subject_id=component_id,
            description="Resolve the support component value/rating from the highest-authority available source; generic defaults remain provisional.",
            status=value_status,
            blocking_scope="electrical_realization",
            required=True,
            traceability=_trace(
                architecture_revision_id,
                component_ids=_list(trace.get("architecture_component_ids")),
                interface_ids=_list(trace.get("architecture_interface_ids")),
                requirement_ids=_list(trace.get("requirement_ids")),
                evidence_ids=evidence_ids,
            ),
            metadata={"authority": _text(component.get("authority")), "circuit_block_id": _text(component.get("circuit_block_id"))},
        )))
        contracts = [item for item in _list(component.get("connection_requirements")) if isinstance(item, Mapping)]
        connectivity = _token(component.get("connectivity_status"))
        connection_status = (
            PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value
            if contracts and connectivity not in {"disconnected", "invalid", "missing", "unresolved"}
            else PhysicalTerminalStatus.UNRESOLVED.value
        )
        base_requirements.append(to_primitive(ElectricalRequirements(
            id=_stable_id("requirement", "support_connectivity", component_id),
            kind="support_component_connectivity",
            subject_type="circuit_component",
            subject_id=component_id,
            description="Maintain an explicit canonical connection contract for this support component so it cannot exist only in BOM text or notes.",
            status=connection_status,
            blocking_scope="electrical_realization",
            required=True,
            traceability=_trace(
                architecture_revision_id,
                component_ids=_list(trace.get("architecture_component_ids")),
                interface_ids=_list(trace.get("architecture_interface_ids")),
                requirement_ids=_list(trace.get("requirement_ids")),
                evidence_ids=evidence_ids,
            ),
            metadata={"circuit_block_id": _text(component.get("circuit_block_id"))},
        )))
        semantic_net_ids = _unique(_list(component.get("semantic_net_ids")))
        netlist_status = (
            PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value
            if semantic_net_ids
            else PhysicalTerminalStatus.UNRESOLVED.value
        )
        base_requirements.append(to_primitive(ElectricalRequirements(
            id=_stable_id("requirement", "support_semantic_netlist", component_id),
            kind="support_component_semantic_netlist",
            subject_type="circuit_component",
            subject_id=component_id,
            description="Bind this synthesized support component to canonical SemanticNet records before schematic wiring; support synthesis alone does not imply physical connectivity.",
            status=netlist_status,
            blocking_scope="electrical_realization",
            required=True,
            traceability=_trace(
                architecture_revision_id,
                component_ids=_list(trace.get("architecture_component_ids")),
                interface_ids=_list(trace.get("architecture_interface_ids")),
                requirement_ids=_list(trace.get("requirement_ids")),
                evidence_ids=evidence_ids,
            ),
            metadata={"circuit_block_id": _text(component.get("circuit_block_id")), "semantic_net_ids": semantic_net_ids},
        )))

    for requirement in base_requirements:
        if _text(requirement.get("kind")) != "support_circuit":
            continue
        owner = _text(requirement.get("subject_id"))
        support = by_owner.get(owner, [])
        if not support:
            continue
        statuses = [_text(item.get("value_status")) for item in support if _mapping(item.get("metadata")).get("value_required") is not False]
        if any(status == PhysicalTerminalStatus.UNRESOLVED.value for status in statuses):
            requirement["status"] = PhysicalTerminalStatus.UNRESOLVED.value
        elif any(status == PhysicalTerminalStatus.PROPOSED.value for status in statuses):
            requirement["status"] = PhysicalTerminalStatus.PROPOSED.value
        elif all(_list(item.get("connection_requirements")) for item in support):
            requirement["status"] = PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value

    # Stable de-duplication by requirement ID is important for revision hashes.
    by_id: dict[str, dict[str, Any]] = {}
    for requirement in base_requirements:
        requirement_id = _text(requirement.get("id"))
        if requirement_id:
            by_id[requirement_id] = requirement
    body["electrical_requirements"] = sorted(
        by_id.values(),
        key=lambda item: (_text(item.get("kind")), _text(item.get("subject_id")), _text(item.get("id"))),
    )


def validate_support_circuits(revision: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Deterministically validate canonical CircuitBlock support obligations."""
    blocks = [dict(item) for item in _list(revision.get("circuit_blocks")) if isinstance(item, Mapping)]
    components = [dict(item) for item in _list(revision.get("circuit_components")) if isinstance(item, Mapping)]
    by_block: dict[str, list[dict[str, Any]]] = {}
    for component in components:
        by_block.setdefault(_text(component.get("circuit_block_id")), []).append(component)
    findings: list[dict[str, Any]] = []
    architecture_revision_id = _text(revision.get("architecture_revision_id"))

    for block in blocks:
        block_id = _text(block.get("id"))
        actual = by_block.get(block_id, [])
        by_key: dict[str, list[dict[str, Any]]] = {}
        for component in actual:
            key = _text(_mapping(component.get("metadata")).get("requirement_key"))
            if key:
                by_key.setdefault(key, []).append(component)
        for expected in _list(_mapping(block.get("metadata")).get("expected_support")):
            if not isinstance(expected, Mapping):
                continue
            key = _text(expected.get("requirement_key"))
            count = max(1, int(expected.get("count") or 1))
            if len(by_key.get(key, [])) < count:
                findings.append({
                    "id": _stable_id("finding", "support_missing", block_id, key),
                    "code": "SUPPORT.MISSING_COMPONENT",
                    "severity": "blocker",
                    "subject_type": "circuit_block",
                    "subject_id": block_id,
                    "message": f"CircuitBlock {block.get('kind')} requires support component '{key}', but the canonical circuit component is missing.",
                    "traceability": deepcopy(block.get("traceability") or {"architecture_revision_id": architecture_revision_id}),
                })
        for component in actual:
            component_id = _text(component.get("id"))
            contracts = [item for item in _list(component.get("connection_requirements")) if isinstance(item, Mapping)]
            connectivity = _token(component.get("connectivity_status"))
            if component.get("required") is not False and (not contracts or connectivity in {"disconnected", "invalid", "missing"}):
                findings.append({
                    "id": _stable_id("finding", "support_disconnected", component_id),
                    "code": "SUPPORT.DISCONNECTED_COMPONENT",
                    "severity": "blocker",
                    "subject_type": "circuit_component",
                    "subject_id": component_id,
                    "message": f"Required support component {component_id} has no valid connection contract; it cannot exist only as BOM/notes metadata.",
                    "evidence_ids": _unique(_list(component.get("evidence_ids"))),
                    "traceability": deepcopy(component.get("traceability") or {"architecture_revision_id": architecture_revision_id}),
                })
            metadata = _mapping(component.get("metadata"))
            if metadata.get("value_required") is not False and _text(component.get("value_status")) == PhysicalTerminalStatus.UNRESOLVED.value:
                findings.append({
                    "id": _stable_id("finding", "support_value", component_id),
                    "code": "SUPPORT.VALUE_UNRESOLVED",
                    "severity": "blocker",
                    "subject_type": "circuit_component",
                    "subject_id": component_id,
                    "message": f"Required support component {component_id} has no evidence-backed or deterministically calculated value.",
                    "evidence_ids": _unique(_list(component.get("evidence_ids"))),
                    "traceability": deepcopy(component.get("traceability") or {"architecture_revision_id": architecture_revision_id}),
                    "metadata": {"resolution_disposition": _text(metadata.get("resolution_disposition")) or _SUPPORT_DISPOSITION_USER},
                })
            elif component.get("provisional") is True or _text(component.get("value_status")) == PhysicalTerminalStatus.PROPOSED.value:
                findings.append({
                    "id": _stable_id("finding", "support_provisional", component_id),
                    "code": "SUPPORT.PROVISIONAL_VALUE",
                    "severity": "verification",
                    "subject_type": "circuit_component",
                    "subject_id": component_id,
                    "message": f"Support component {component_id} uses a provisional generic engineering value and is not yet verified against higher-authority evidence.",
                    "evidence_ids": _unique(_list(component.get("evidence_ids"))),
                    "traceability": deepcopy(component.get("traceability") or {"architecture_revision_id": architecture_revision_id}),
                    "metadata": {"resolution_disposition": _text(metadata.get("resolution_disposition")) or _SUPPORT_DISPOSITION_VERIFY},
                })
    findings.sort(key=lambda item: (_text(item.get("severity")), _text(item.get("code")), _text(item.get("subject_id"))))
    return findings


def _normalize_support_finding_summary(body: Mapping[str, Any]) -> dict[str, Any]:
    from .findings import normalize_revision_findings

    normalized = normalize_revision_findings(body)
    support_findings = [
        item for item in _list(normalized.get("findings"))
        if isinstance(item, Mapping) and _text(item.get("code")).startswith("SUPPORT.")
    ]
    summary = _mapping(normalized.get("support_synthesis_summary"))
    summary["blocker_count"] = sum(
        1 for item in support_findings
        if _token(item.get("classification") or item.get("severity")) == "blocker"
        and item.get("is_root_cause_representative") is True
    )
    summary["pending_dependency_count"] = sum(
        1 for item in support_findings
        if _token(item.get("classification") or item.get("severity")) == "pending_dependency"
    )
    summary["verification_item_count"] = sum(
        1 for item in support_findings
        if _token(item.get("classification") or item.get("severity")) in {"verification", "verification_required"}
    )
    normalized["support_synthesis_summary"] = summary
    return normalized


def synthesize_circuit_blocks(
    revision: Mapping[str, Any],
    *,
    components: Sequence[Mapping[str, Any]] | None = None,
    eligible_component_ids: Sequence[str] | None = None,
    eligible_interface_ids: Sequence[str] | None = None,
    cancellation_check: Any | None = None,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """Expand electrical realization into canonical CircuitBlocks/components."""
    body = deepcopy(dict(revision))
    architecture_revision_id = _text(body.get("architecture_revision_id"))
    component_records = [dict(item) for item in (components or []) if isinstance(item, Mapping)]
    components_by_id = {_text(item.get("id")): item for item in component_records if _text(item.get("id"))}
    roles = _role_by_component(body)
    parts = _part_by_component(body)
    terminals_by_component = _terminals_by_component(body)
    facts_by_component = _facts_by_component(body)

    def ensure_running(stage: str) -> None:
        if deadline_monotonic is not None and time.monotonic() >= float(deadline_monotonic):
            raise TimeoutError(f"Support synthesis deadline reached during {stage}.")
        if callable(cancellation_check) and cancellation_check():
            raise RuntimeError(f"Support synthesis cancelled during {stage}.")

    component_scope = {
        _text(value) for value in (eligible_component_ids or []) if _text(value)
    } if eligible_component_ids is not None else None
    interface_scope = {
        _text(value) for value in (eligible_interface_ids or []) if _text(value)
    } if eligible_interface_ids is not None else None
    all_interface_records = _interface_records(body)
    if component_scope is not None and interface_scope is None:
        interface_scope = {
            _text(intent.get("architecture_interface_id") or intent.get("id"))
            for intent in all_interface_records
            if isinstance(intent, Mapping)
            and any(
                _text(_mapping(intent.get(endpoint)).get("component_id")) in component_scope
                for endpoint in ("source", "target")
            )
        }

    prior_blocks = [dict(item) for item in _list(body.get("circuit_blocks")) if isinstance(item, Mapping)]
    prior_circuit_components = [dict(item) for item in _list(body.get("circuit_components")) if isinstance(item, Mapping)]
    prior_circuit_terminals = [dict(item) for item in _list(body.get("circuit_terminals")) if isinstance(item, Mapping)]
    prior_obligations = [dict(item) for item in _list(body.get("support_obligations")) if isinstance(item, Mapping)]
    scoped = component_scope is not None or interface_scope is not None

    def block_is_scoped(block: Mapping[str, Any]) -> bool:
        if not scoped:
            return True
        owner = _text(block.get("owner_component_id"))
        block_components = {_text(value) for value in _list(block.get("component_ids")) if _text(value)}
        block_interfaces = {_text(value) for value in _list(block.get("architecture_interface_ids")) if _text(value)}
        return bool(
            (component_scope is not None and (owner in component_scope or block_components & component_scope))
            or (interface_scope is not None and block_interfaces & interface_scope)
        )

    prior_scoped_block_ids = {_text(item.get("id")) for item in prior_blocks if block_is_scoped(item) and _text(item.get("id"))}
    prior_keep_blocks = [item for item in prior_blocks if _text(item.get("id")) not in prior_scoped_block_ids]
    prior_keep_components = [item for item in prior_circuit_components if _text(item.get("circuit_block_id")) not in prior_scoped_block_ids]
    prior_keep_component_ids = {_text(item.get("id")) for item in prior_keep_components if _text(item.get("id"))}
    prior_keep_terminals = [item for item in prior_circuit_terminals if _text(item.get("circuit_component_id")) in prior_keep_component_ids]

    def obligation_is_scoped(obligation: Mapping[str, Any]) -> bool:
        if not scoped:
            return True
        subject_type = _text(obligation.get("subject_type"))
        subject_id = _text(obligation.get("subject_id"))
        if component_scope is not None and (subject_type == "component" and subject_id in component_scope):
            return True
        if interface_scope is not None and (subject_type == "interface_intent" and subject_id in interface_scope):
            return True
        return bool(
            component_scope is not None
            and {_text(value) for value in _list(obligation.get("component_ids")) if _text(value)} & component_scope
        ) or bool(
            interface_scope is not None
            and {_text(value) for value in _list(obligation.get("architecture_interface_ids")) if _text(value)} & interface_scope
        )

    prior_keep_obligations = [item for item in prior_obligations if not obligation_is_scoped(item)]

    collections: dict[str, list[dict[str, Any]]] = {
        "circuit_components": [],
        "circuit_terminals": [],
        "selected_parts": [],
        "calculation_records": [],
    }
    blocks: list[dict[str, Any]] = []
    support_obligations: list[dict[str, Any]] = []

    for component_id in sorted(roles):
        ensure_running(f"component {component_id}")
        if component_scope is not None and component_id not in component_scope:
            continue
        role = roles[component_id]
        if role.get("included_in_electrical_realization") is False or _text(role.get("implementation_class")) == ImplementationClass.MECHANICAL_ONLY.value:
            continue
        component = components_by_id.get(component_id, {"id": component_id})
        selected = parts.get(component_id, {})
        block_kinds = _block_kind(component, selected, role)
        part_check = component_schematic_contract_authority(body, component_id)
        if not block_kinds:
            # "No support required" is itself a downstream conclusion about the
            # selected physical implementation. Do not close that obligation for
            # an evidence-pending placeholder: it remains a dependency hole until
            # the schematic contract is authoritative.
            support_obligations.append(_support_obligation(
                architecture_revision_id=architecture_revision_id,
                subject_type="component",
                subject_id=component_id,
                component_ids=[component_id],
                block_kinds=[],
                status=(
                    SupportObligationStatus.NOT_APPLICABLE.value
                    if part_check.get("satisfied")
                    else SupportObligationStatus.PENDING_DEPENDENCY.value
                ),
                prerequisites=[part_check],
            ))
            continue
        terminal_check = component_terminal_authority(body, component_id)
        prerequisites_satisfied = bool(part_check.get("satisfied") and terminal_check.get("satisfied"))
        generated = _synthesize_component_blocks(
            component,
            role,
            selected,
            terminals_by_component.get(component_id, []),
            facts_by_component.get(component_id, []),
            architecture_revision_id,
            collections,
            allow_generic_local_decoupling=(
                _token(body.get("terminal_resolution_status")) != "terminals_resolved"
            ),
        )
        if not prerequisites_satisfied:
            for generated_block in generated:
                generated_block["status"] = "pending_dependency"
                generated_block.setdefault("metadata", {})["draft_until_prerequisites_close"] = True
        blocks.extend(generated)
        support_obligations.append(_support_obligation(
            architecture_revision_id=architecture_revision_id,
            subject_type="component",
            subject_id=component_id,
            component_ids=[component_id],
            block_kinds=block_kinds,
            status=("activated" if prerequisites_satisfied else SupportObligationStatus.PENDING_DEPENDENCY.value),
            prerequisites=[part_check, terminal_check],
            block_ids=[item.get("id") for item in generated],
        ))

    for intent in all_interface_records:
        ensure_running("interface support")
        interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
        if interface_scope is not None and interface_id not in interface_scope:
            continue
        block_kind = _interface_block_kind(intent)
        if not block_kind:
            continue
        endpoint_check = intent_physical_endpoint_authority(body, intent)
        component_ids = _unique([
            _mapping(intent.get("source")).get("component_id"),
            _mapping(intent.get("target")).get("component_id"),
        ])
        part_checks = [component_schematic_contract_authority(body, component_id) for component_id in component_ids]
        prerequisites_satisfied = bool(endpoint_check.get("satisfied") and all(item.get("satisfied") for item in part_checks))
        block = _synthesize_interface_block(
            intent,
            body,
            components_by_id,
            roles,
            facts_by_component,
            terminals_by_component,
            architecture_revision_id,
            collections,
        )
        if block:
            if not prerequisites_satisfied:
                block["status"] = "pending_dependency"
                block.setdefault("metadata", {})["draft_until_prerequisites_close"] = True
            blocks.append(block)
            support_obligations.append(_support_obligation(
                architecture_revision_id=architecture_revision_id,
                subject_type="interface_intent",
                subject_id=interface_id,
                component_ids=component_ids,
                interface_ids=[interface_id],
                block_kinds=[block_kind],
                status=("activated" if prerequisites_satisfied else SupportObligationStatus.PENDING_DEPENDENCY.value),
                prerequisites=[*part_checks, endpoint_check],
                block_ids=[block.get("id")],
            ))
        else:
            support_obligations.append(_support_obligation(
                architecture_revision_id=architecture_revision_id,
                subject_type="interface_intent",
                subject_id=interface_id,
                component_ids=component_ids,
                interface_ids=[interface_id],
                block_kinds=[block_kind],
                status=SupportObligationStatus.PENDING_DEPENDENCY.value,
                prerequisites=[*part_checks, endpoint_check],
            ))

    # De-duplicate same-kind component blocks when an interface block already
    # covers the same owner/role. Stable IDs make this deterministic.
    block_by_id: dict[str, dict[str, Any]] = {}
    for block in blocks:
        block_id = _text(block.get("id"))
        if not block_id:
            continue
        if block_id not in block_by_id:
            block_by_id[block_id] = block
            continue
        prior = block_by_id[block_id]
        for key in ("component_ids", "architecture_interface_ids", "support_component_ids", "terminal_ids", "circuit_terminal_ids", "primary_part_ids", "requirement_ids", "evidence_ids", "calculation_ids"):
            prior[key] = _unique([*_list(prior.get(key)), *_list(block.get(key))])
        expected = [*_list(_mapping(prior.get("metadata")).get("expected_support")), *_list(_mapping(block.get("metadata")).get("expected_support"))]
        prior["metadata"] = {**_mapping(prior.get("metadata")), **_mapping(block.get("metadata")), "expected_support": expected}

    if scoped:
        for prior_block in prior_keep_blocks:
            block_by_id.setdefault(_text(prior_block.get("id")), prior_block)
        support_obligations = [*prior_keep_obligations, *support_obligations]
        collections["circuit_components"] = [*prior_keep_components, *collections["circuit_components"]]
        collections["circuit_terminals"] = [*prior_keep_terminals, *collections["circuit_terminals"]]

    circuit_components = collections["circuit_components"]
    component_by_id = {_text(item.get("id")): item for item in circuit_components}
    for block in block_by_id.values():
        _block_status(block, component_by_id)
    support_obligations = _resolve_support_obligation_states(support_obligations, block_by_id=block_by_id)

    # Preserve primary realization records, replacing only prior synthesized
    # support records owned by circuit blocks. This keeps the operation
    # deterministic/idempotent across revision rebuilds.
    prior_circuit_ids = {
        _text(item.get("id")) for item in _list(body.get("circuit_components")) if isinstance(item, Mapping)
    }
    prior_support_part_ids = {
        _text(item.get("selected_part_id")) for item in _list(body.get("circuit_components")) if isinstance(item, Mapping)
    }
    kept_support_part_ids = {
        _text(item.get("selected_part_id")) for item in prior_keep_components if _text(item.get("selected_part_id"))
    } if scoped else set()
    primary_parts = [dict(item) for item in _list(body.get("selected_parts")) if isinstance(item, Mapping) and _text(item.get("id")) not in prior_support_part_ids]
    kept_support_parts = [
        dict(item) for item in _list(body.get("selected_parts"))
        if isinstance(item, Mapping) and _text(item.get("id")) in kept_support_part_ids
    ]
    # CircuitBlock synthesis never adds PhysicalTerminal records for unresolved
    # generic support parts. Existing primary physical terminals pass through
    # untouched; exact support-part resolution may add evidence-backed physical
    # terminals in a later realization pass.
    primary_terminals = [dict(item) for item in _list(body.get("physical_terminals")) if isinstance(item, Mapping) and _text(item.get("component_id")) not in prior_circuit_ids]
    kept_support_terminals = [
        dict(item) for item in _list(body.get("physical_terminals"))
        if isinstance(item, Mapping) and _text(item.get("component_id")) in prior_keep_component_ids
    ] if scoped else []
    prior_keep_calc_ids = {
        _text(calc_id) for block in prior_keep_blocks for calc_id in _list(block.get("calculation_ids")) if _text(calc_id)
    } if scoped else set()
    existing_calcs = [dict(item) for item in _list(body.get("calculation_records")) if isinstance(item, Mapping) and (not _text(item.get("id")).startswith("calc:") or _text(item.get("id")) in prior_keep_calc_ids)]

    body["circuit_blocks"] = sorted(block_by_id.values(), key=lambda item: (_text(item.get("kind")), _text(item.get("owner_component_id")), _text(item.get("id"))))
    body["circuit_components"] = sorted(circuit_components, key=lambda item: (_text(item.get("circuit_block_id")), _text(_mapping(item.get("metadata")).get("requirement_key")), _text(item.get("id"))))
    body["circuit_terminals"] = sorted(collections["circuit_terminals"], key=lambda item: (_text(item.get("circuit_component_id")), _text(item.get("name")), _text(item.get("id"))))
    body["selected_parts"] = sorted([*primary_parts, *kept_support_parts, *collections["selected_parts"]], key=lambda item: (_text(item.get("component_id")), _text(item.get("id"))))
    body["physical_terminals"] = sorted([*primary_terminals, *kept_support_terminals], key=lambda item: (_text(item.get("component_id")), _text(item.get("pin_name") or item.get("terminal")), _text(item.get("id"))))
    body["calculation_records"] = sorted([*existing_calcs, *collections["calculation_records"]], key=lambda item: _text(item.get("id")))
    _update_support_readiness_requirements(body)

    existing_findings = [
        dict(item) for item in _list(body.get("findings"))
        if isinstance(item, Mapping) and not _text(item.get("code")).startswith("SUPPORT.")
    ]
    support_findings = validate_support_circuits(body)
    pending_findings = _support_obligation_findings(support_obligations, architecture_revision_id)
    support_findings = [*support_findings, *pending_findings]
    body["findings"] = [*existing_findings, *support_findings]

    terminal_ready = bool(body.get("terminal_wiring_ready")) if "terminal_wiring_ready" in body else bool(body.get("wiring_ready"))
    _support_summary(
        body,
        circuit_components=circuit_components,
        support_findings=support_findings,
        obligations=support_obligations,
        terminal_ready=terminal_ready,
    )

    # Support synthesis is a distinct proof stage. Count one logical attempt per
    # primary selected part that reached this stage; this counter is independent
    # from identity/document/terminal retries and therefore cannot trigger a new
    # product-discovery cycle.
    obligation_component_ids = {
        _text(component_id)
        for obligation in support_obligations
        if isinstance(obligation, Mapping)
        for component_id in _list(obligation.get("component_ids"))
        if _text(component_id)
    }
    updated_parts: list[dict[str, Any]] = []
    for raw_part in _list(body.get("selected_parts")):
        if not isinstance(raw_part, Mapping):
            continue
        part = deepcopy(dict(raw_part))
        component_id = _text(part.get("component_id"))
        # Synthesized support-component selections are not architecture primary
        # parts and must not consume the parent product's support retry budget.
        if component_id in obligation_component_ids and not _text(part.get("circuit_block_id")):
            attempts = normalize_attempt_counters(part.get("resolution_attempts"))
            attempts["support_attempts"] += 1
            part["resolution_attempts"] = attempts
            part["current_strategy"] = "support_fact_resolution"
        updated_parts.append(part)
    body["selected_parts"] = updated_parts
    body = reconcile_revision_part_states(body)
    component_by_id = {
        _text(item.get("id")): dict(item) for item in _list(components)
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    refreshed_parts: list[dict[str, Any]] = []
    for raw_part in _list(body.get("selected_parts")):
        if not isinstance(raw_part, Mapping):
            continue
        part = deepcopy(dict(raw_part))
        component_id = _text(part.get("component_id"))
        part["proof_work_queue"] = build_proof_work_queue(
            component_by_id.get(component_id, {"id": component_id}), part, include_downstream=True
        )
        refreshed_parts.append(part)
    if refreshed_parts:
        body["selected_parts"] = refreshed_parts
    return _normalize_support_finding_summary(body)


def regenerate_affected_circuit_blocks(
    revision: Mapping[str, Any],
    *,
    components: Sequence[Mapping[str, Any]] | None = None,
    affected_circuit_block_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Regenerate only affected CircuitBlock-owned records when safely possible.

    The synthesis engine remains the authority for deriving a correct candidate,
    but local recovery replaces only records owned by the requested blocks. If a
    requested block cannot be identified in the regenerated candidate, the safe
    fallback is the complete deterministic synthesis result.
    """
    targets = {
        _text(value)
        for value in (affected_circuit_block_ids or [])
        if _text(value)
    }
    if not targets:
        return synthesize_circuit_blocks(revision, components=components)

    prior = deepcopy(dict(revision))
    regenerated = synthesize_circuit_blocks(prior, components=components)
    regenerated_blocks = {
        _text(item.get("id")): dict(item)
        for item in _list(regenerated.get("circuit_blocks"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    if not targets.issubset(regenerated_blocks):
        # Never preserve a stale structure when target identity is ambiguous.
        return regenerated

    prior_blocks = [dict(item) for item in _list(prior.get("circuit_blocks")) if isinstance(item, Mapping)]
    prior_components = [dict(item) for item in _list(prior.get("circuit_components")) if isinstance(item, Mapping)]
    new_components = [dict(item) for item in _list(regenerated.get("circuit_components")) if isinstance(item, Mapping)]
    prior_target_component_ids = {
        _text(item.get("id")) for item in prior_components
        if _text(item.get("circuit_block_id")) in targets and _text(item.get("id"))
    }
    new_target_components = [
        item for item in new_components if _text(item.get("circuit_block_id")) in targets
    ]
    new_target_component_ids = {_text(item.get("id")) for item in new_target_components if _text(item.get("id"))}
    prior_target_part_ids = {
        _text(item.get("selected_part_id")) for item in prior_components
        if _text(item.get("circuit_block_id")) in targets and _text(item.get("selected_part_id"))
    }
    new_target_part_ids = {
        _text(item.get("selected_part_id")) for item in new_target_components if _text(item.get("selected_part_id"))
    }
    prior_target_calc_ids = {
        _text(calc_id)
        for block in prior_blocks if _text(block.get("id")) in targets
        for calc_id in _list(block.get("calculation_ids")) if _text(calc_id)
    }
    new_target_calc_ids = {
        _text(calc_id)
        for block_id, block in regenerated_blocks.items() if block_id in targets
        for calc_id in _list(block.get("calculation_ids")) if _text(calc_id)
    }

    body = deepcopy(regenerated)
    body["circuit_blocks"] = sorted(
        [
            *[item for item in prior_blocks if _text(item.get("id")) not in targets],
            *[regenerated_blocks[block_id] for block_id in sorted(targets)],
        ],
        key=lambda item: (_text(item.get("kind")), _text(item.get("owner_component_id")), _text(item.get("id"))),
    )
    body["circuit_components"] = sorted(
        [
            *[item for item in prior_components if _text(item.get("circuit_block_id")) not in targets],
            *new_target_components,
        ],
        key=lambda item: (_text(item.get("circuit_block_id")), _text(_mapping(item.get("metadata")).get("requirement_key")), _text(item.get("id"))),
    )
    body["circuit_terminals"] = sorted(
        [
            *[
                dict(item) for item in _list(prior.get("circuit_terminals"))
                if isinstance(item, Mapping) and _text(item.get("circuit_component_id")) not in prior_target_component_ids
            ],
            *[
                dict(item) for item in _list(regenerated.get("circuit_terminals"))
                if isinstance(item, Mapping) and _text(item.get("circuit_component_id")) in new_target_component_ids
            ],
        ],
        key=lambda item: (_text(item.get("circuit_component_id")), _text(item.get("name")), _text(item.get("id"))),
    )
    body["selected_parts"] = sorted(
        [
            *[
                dict(item) for item in _list(prior.get("selected_parts"))
                if isinstance(item, Mapping) and _text(item.get("id")) not in prior_target_part_ids
            ],
            *[
                dict(item) for item in _list(regenerated.get("selected_parts"))
                if isinstance(item, Mapping) and _text(item.get("id")) in new_target_part_ids
            ],
        ],
        key=lambda item: (_text(item.get("component_id")), _text(item.get("id"))),
    )
    body["calculation_records"] = sorted(
        [
            *[
                dict(item) for item in _list(prior.get("calculation_records"))
                if isinstance(item, Mapping) and _text(item.get("id")) not in prior_target_calc_ids
            ],
            *[
                dict(item) for item in _list(regenerated.get("calculation_records"))
                if isinstance(item, Mapping) and _text(item.get("id")) in new_target_calc_ids
            ],
        ],
        key=lambda item: _text(item.get("id")),
    )

    # Recompute global support gates over the locally merged block set. Locality
    # never means skipping deterministic validation of cross-block invariants or
    # prerequisite semantics.
    body["electrical_requirements"] = deepcopy(_list(prior.get("electrical_requirements")))
    _update_support_readiness_requirements(body)
    existing_findings = [
        dict(item) for item in _list(prior.get("findings"))
        if isinstance(item, Mapping) and not _text(item.get("code")).startswith("SUPPORT.")
    ]
    obligations = [dict(item) for item in _list(regenerated.get("support_obligations")) if isinstance(item, Mapping)]
    support_findings = validate_support_circuits(body)
    support_findings = [*support_findings, *_support_obligation_findings(obligations, _text(body.get("architecture_revision_id")))]
    body["findings"] = [*existing_findings, *support_findings]
    terminal_ready = bool(body.get("terminal_wiring_ready")) if "terminal_wiring_ready" in body else bool(prior.get("wiring_ready"))
    _support_summary(
        body,
        circuit_components=[dict(item) for item in _list(body.get("circuit_components")) if isinstance(item, Mapping)],
        support_findings=support_findings,
        obligations=obligations,
        terminal_ready=terminal_ready,
    )
    return _normalize_support_finding_summary(body)


__all__ = [
    "datasheet_facts_from_selected_part",
    "merge_datasheet_facts",
    "regenerate_affected_circuit_blocks",
    "synthesize_circuit_blocks",
    "validate_support_circuits",
]
