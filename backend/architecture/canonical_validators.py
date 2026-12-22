"""Deterministic validators for Maverick's canonical architecture model.

The validators deliberately emit small structured issues.  They never make a
model claim pass merely because prose says it passes.
"""
from __future__ import annotations

from collections import defaultdict
import math
import re
from typing import Any, Callable, Mapping, Sequence

from .canonical_schema import (
    ARCHITECTURE_CLASSES,
    CANONICAL_ARCHITECTURE_SCHEMA_VERSION,
    CANONICAL_COLLECTIONS,
    CANONICAL_STATUSES,
)

from .implementation_identity import COMPOSITE_RULE_ID, find_composite_implementation_identities


_PLACEHOLDER_RE = re.compile(
    r"\b(?:or\s+similar|or\s+equivalent|equivalent|suitable|appropriate|generic|"
    r"tbd|tbc|to\s+be\s+selected|select\s+later|as\s+needed|for\s+example|"
    r"\d+\s*(?:-|–|to)\s*\d+\s*(?:mah|mb|gb|v|a|w|khz|mhz)?)\b",
    re.IGNORECASE,
)

_PRIMARY_CATEGORIES = {
    "microcontroller", "processor", "computer", "fpga", "sensor", "display",
    "storage", "regulator", "charger", "transceiver", "motor_driver",
    "power_converter", "battery_monitor", "adc", "dac", "radio",
}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def _text(*values: Any) -> str:
    return " ".join(str(value or "") for value in values).strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    match = re.search(r"[-+]?\d+(?:\.\d+)?", str(value).replace(",", ""))
    return float(match.group(0)) if match else None


def issue(
    validator: str,
    severity: str,
    message: str,
    *,
    object_ids: Sequence[Any] = (),
    repair_instruction: str = "",
    code: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> dict:
    stable_code = code or validator.upper()
    object_tokens = [_token(item) for item in object_ids if str(item or "").strip()]
    suffix = "_".join(object_tokens[:3]) or "architecture"
    return {
        "id": f"{_token(stable_code)}_{suffix}",
        "code": stable_code,
        "validator": validator,
        "severity": severity if severity in {"blocker", "error", "warning", "info"} else "warning",
        "object_ids": [str(item) for item in object_ids if str(item or "").strip()],
        "message": message,
        "repair_instruction": repair_instruction,
        "status": "open",
        "details": dict(details or {}),
    }


def _component_text(component: Mapping[str, Any]) -> str:
    return _text(
        component.get("name"), component.get("label"), component.get("category"),
        component.get("kind"), component.get("function"), component.get("role"),
        component.get("manufacturer"), component.get("mpn"), component.get("exact_part"),
    ).lower()


def _powered_components(model: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    output = []
    passive_terms = ("mechanical", "enclosure", "bracket", "screw", "spacer", "wire", "cable", "connector", "test point")
    for component in _list(model.get("components")):
        if not isinstance(component, Mapping):
            continue
        if component.get("powered") is False or component.get("power_required") is False:
            continue
        text = _component_text(component)
        ratings = _dict(component.get("key_ratings"))
        supply = component.get("source_rail_id") or component.get("power_rail_id") or ratings.get("supply_voltage_min_V") or ratings.get("supply_voltage_max_V")
        if supply or any(term in text for term in ("mcu", "processor", "sensor", "display", "flash", "memory", "regulator", "charger", "driver", "radio", "transceiver", "adc", "dac")):
            if not any(term in text for term in passive_terms):
                output.append(component)
    return output


def _requirement_priority(requirement: Mapping[str, Any]) -> str:
    return _token(requirement.get("priority") or requirement.get("required") or "must")


def _is_must(requirement: Mapping[str, Any]) -> bool:
    priority = _requirement_priority(requirement)
    return priority in {"must", "required", "true", "1"}


def _requirement_parameter(requirement: Mapping[str, Any]) -> str:
    return _token(requirement.get("parameter") or requirement.get("subject") or requirement.get("name"))


def _has_terms(model: Mapping[str, Any], *terms: str) -> bool:
    haystack = _text(
        model.get("title"), model.get("summary"),
        *[_component_text(item) for item in _list(model.get("components")) if isinstance(item, Mapping)],
        *[_text(item.get("parameter"), item.get("description"), item.get("acceptance_criteria")) for item in _list(model.get("requirements")) if isinstance(item, Mapping)],
    ).lower()
    return any(term.lower() in haystack for term in terms)


def validate_schema(model: Mapping[str, Any]) -> list[dict]:
    issues: list[dict] = []
    if str(model.get("schema_version") or "") != CANONICAL_ARCHITECTURE_SCHEMA_VERSION:
        issues.append(issue("validate_schema", "blocker", "Canonical schema version is missing or unsupported.", repair_instruction=f"Set schema_version to {CANONICAL_ARCHITECTURE_SCHEMA_VERSION}."))
    if not str(model.get("project_id") or "").strip():
        issues.append(issue("validate_schema", "blocker", "Canonical model has no project ID.", repair_instruction="Assign the current project ID."))
    if int(model.get("revision") or 0) < 1:
        issues.append(issue("validate_schema", "blocker", "Canonical model revision must be at least 1.", repair_instruction="Assign a positive canonical revision."))
    if model.get("status") not in CANONICAL_STATUSES:
        issues.append(issue("validate_schema", "blocker", "Canonical model status is invalid.", repair_instruction="Use draft, validating, repair_required, complete, or infeasible."))
    for collection in CANONICAL_COLLECTIONS:
        if not isinstance(model.get(collection), list):
            issues.append(issue("validate_schema", "blocker", f"Canonical collection '{collection}' is missing or is not an array.", object_ids=[collection], repair_instruction=f"Create the {collection} array."))
    ids: dict[str, str] = {}
    for collection in CANONICAL_COLLECTIONS:
        for index, record in enumerate(_list(model.get(collection))):
            if not isinstance(record, Mapping):
                issues.append(issue("validate_schema", "error", f"{collection}[{index}] is not an object.", object_ids=[collection, index], repair_instruction="Replace it with a typed object."))
                continue
            record_id = str(record.get("id") or "").strip()
            if not record_id:
                issues.append(issue("validate_schema", "error", f"{collection}[{index}] has no stable ID.", object_ids=[collection, index], repair_instruction="Assign a stable ID."))
            elif record_id in ids:
                issues.append(issue("validate_schema", "error", f"Duplicate canonical ID '{record_id}'.", object_ids=[record_id, ids[record_id]], repair_instruction="Give each canonical object a unique stable ID."))
            else:
                ids[record_id] = collection
    return issues


def validate_requirement_completeness(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    for requirement in _list(model.get("requirements")):
        if not isinstance(requirement, Mapping):
            continue
        rid = requirement.get("id")
        missing = [field for field in ("category", "subject", "parameter", "operator", "priority", "source", "verification_method", "acceptance_criteria") if requirement.get(field) in (None, "")]
        if requirement.get("value") is None:
            missing.append("value")
        if not str(requirement.get("unit") or "").strip():
            missing.append("unit")
        if missing:
            issues.append(issue("validate_requirement_completeness", "blocker" if _is_must(requirement) else "error", f"Requirement {rid} is not atomic and typed; missing {', '.join(missing)}.", object_ids=[rid], repair_instruction="Normalize it into one quantified requirement with acceptance criteria.", details={"missing_fields": missing}))
    if not _list(model.get("requirements")):
        issues.append(issue("validate_requirement_completeness", "blocker", "No normalized requirements were persisted.", repair_instruction="Normalize the user request into typed atomic requirements before component selection."))
    return issues


def validate_composite_implementation_identity(model: Mapping[str, Any]) -> list[dict]:
    """Defense-in-depth canonical validator for one-product-per-identity."""
    issues = []
    for finding in find_composite_implementation_identities(model):
        subject_id = finding.get("subject_id") or "architecture"
        analysis = finding.get("analysis") if isinstance(finding.get("analysis"), Mapping) else {}
        issues.append(issue(
            "validate_composite_implementation_identity",
            "blocker",
            str(finding.get("message") or "One exact implementation field names multiple physical products."),
            object_ids=[subject_id],
            repair_instruction=(
                "Preserve the proven exact product, create a separate unresolved physical component for the additional role, and rewire only relationships already owned by that role."
            ),
            code=COMPOSITE_RULE_ID,
            details={"subject_type": finding.get("subject_type"), "analysis": dict(analysis)},
        ))
    return issues


def validate_component_selection(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    components = [item for item in _list(model.get("components")) if isinstance(item, Mapping)]
    if not components:
        return [issue("validate_component_selection", "blocker", "No components are selected.", repair_instruction="Select the complete implementation components.")]
    primary_found = False
    for component in components:
        cid = component.get("id")
        text = _component_text(component)
        category = _token(component.get("category") or component.get("kind") or component.get("type"))
        custom = bool(component.get("custom_designed")) or category in {"custom_circuit", "custom_mechanical", "mechanical_structure"}
        commodity = bool(component.get("commodity_specification"))
        mpn = str(component.get("mpn") or component.get("manufacturer_part_number") or "").strip()
        manufacturer = str(component.get("manufacturer") or "").strip()
        exact_part = str(component.get("exact_part") or component.get("selected_part") or "").strip()
        architecturally_important = category in _PRIMARY_CATEGORIES or any(term in text for term in ("microcontroller", " mcu", "processor", "fpga", "sensor", "display", "flash", "storage", "regulator", "charger", "driver", "transceiver", "radio"))
        if any(term in text for term in ("microcontroller", " mcu", "processor", "fpga", "computer", "controller")):
            primary_found = True
        selection = _text(manufacturer, mpn, exact_part)
        if architecturally_important and not custom and not commodity:
            if not mpn or not manufacturer:
                issues.append(issue("validate_component_selection", "blocker", f"Component {cid} is not resolved to an exact manufacturer and part number.", object_ids=[cid], repair_instruction="Select one exact manufacturer part number and populate manufacturer, mpn, ratings, and selection reason."))
            if _PLACEHOLDER_RE.search(selection) or not selection:
                issues.append(issue("validate_unresolved_placeholders", "blocker", f"Component {cid} contains a placeholder or unselected option.", object_ids=[cid], repair_instruction="Replace the family, range, alternative list, or placeholder with one selected baseline."))
        if not str(component.get("function") or component.get("role") or "").strip():
            issues.append(issue("validate_component_selection", "error", f"Component {cid} has no architectural function.", object_ids=[cid], repair_instruction="Record the component's exact responsibility."))
    architecture_class = _token(_dict(model.get("architecture_class")).get("selected"))
    if architecture_class not in {"passive_analog_system", "discrete_digital_logic"} and not primary_found:
        issues.append(issue("validate_component_selection", "blocker", "The architecture has no selected primary compute or control element.", repair_instruction="Select the exact processor, controller, FPGA, or justified non-programmable control implementation."))
    return issues


def validate_power_sources(model: Mapping[str, Any]) -> list[dict]:
    if not _powered_components(model):
        return []
    sources = [item for item in _list(model.get("power_sources")) if isinstance(item, Mapping)]
    if not sources:
        return [issue("validate_power_sources", "blocker", "Powered components exist but no canonical power source is defined.", repair_instruction="Define chemistry/source, nominal/min/max voltage, capacity or current rating, protection, and return path.")]
    issues = []
    for source in sources:
        sid = source.get("id")
        if _number(source.get("nominal_voltage_V")) is None or _number(source.get("minimum_voltage_V")) is None or _number(source.get("maximum_voltage_V")) is None:
            issues.append(issue("validate_power_sources", "blocker", f"Power source {sid} lacks a complete voltage range.", object_ids=[sid], repair_instruction="Define nominal, minimum, and maximum source voltage."))
        if not str(source.get("return_path") or "").strip():
            issues.append(issue("validate_ground_and_return_paths", "blocker", f"Power source {sid} has no return path.", object_ids=[sid], repair_instruction="Define the source negative/ground return and its connection to system return."))
    return issues


def validate_power_rails(model: Mapping[str, Any]) -> list[dict]:
    if not _powered_components(model):
        return []
    rails = [item for item in _list(model.get("power_rails")) if isinstance(item, Mapping)]
    if not rails:
        return [issue("validate_power_rails", "blocker", "No canonical power rails are defined for powered components.", repair_instruction="Define each source/converter rail, voltage range, loads, current budget, capacitors, and return path.")]
    issues = []
    component_ids = {str(item.get("id")) for item in _list(model.get("components")) if isinstance(item, Mapping)}
    for rail in rails:
        rid = rail.get("id")
        required = ("source_id", "nominal_voltage_V", "minimum_voltage_V", "maximum_voltage_V", "continuous_load_A", "peak_load_A", "current_rating_A", "efficiency_assumption", "input_capacitance", "output_capacitance", "consumers", "return_path")
        missing = [field for field in required if rail.get(field) in (None, "", [])]
        if missing:
            issues.append(issue("validate_power_rails", "blocker", f"Power rail {rid} is incomplete; missing {', '.join(missing)}.", object_ids=[rid], repair_instruction="Complete the rail source, voltage range, current budget, consumers, capacitors, efficiency/loss assumption, and return.", details={"missing_fields": missing}))
        consumers = [str(item) for item in _list(rail.get("consumers"))]
        unknown = sorted(set(consumers) - component_ids)
        if unknown:
            issues.append(issue("validate_power_rails", "error", f"Power rail {rid} references unknown consumers: {', '.join(unknown)}.", object_ids=[rid, *unknown], repair_instruction="Reference canonical component IDs only."))
        rating = _number(rail.get("current_rating_A"))
        peak = _number(rail.get("peak_load_A"))
        if rating is not None and peak is not None and rating + 1e-9 < peak:
            issues.append(issue("validate_current_capacity", "blocker", f"Power rail {rid} peak load {peak:g} A exceeds its {rating:g} A rating.", object_ids=[rid], repair_instruction="Select a higher-rated conversion/distribution stage or reduce the peak load."))
    return issues




def validate_current_capacity(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    for rail in _list(model.get("power_rails")):
        if not isinstance(rail, Mapping):
            continue
        rid = rail.get("id")
        rating = _number(rail.get("current_rating_A"))
        continuous = _number(rail.get("continuous_load_A"))
        peak = _number(rail.get("peak_load_A"))
        if rating is None or continuous is None or peak is None:
            continue
        if continuous > rating + 1e-9:
            issues.append(issue("validate_current_capacity", "blocker", f"Power rail {rid} continuous load {continuous:g} A exceeds its {rating:g} A rating.", object_ids=[rid], repair_instruction="Increase current capacity or reduce the continuous load."))
        elif peak > rating + 1e-9:
            issues.append(issue("validate_current_capacity", "blocker", f"Power rail {rid} peak load {peak:g} A exceeds its {rating:g} A rating.", object_ids=[rid], repair_instruction="Increase peak current capability or reduce the transient load."))
        elif rating < max(continuous * 1.2, peak * 1.05):
            issues.append(issue("validate_current_capacity", "warning", f"Power rail {rid} has limited current margin.", object_ids=[rid], repair_instruction="Confirm transient response, thermal rise, and production derating."))
    return issues


def validate_voltage_compatibility(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    rails = {str(item.get("id")): item for item in _list(model.get("power_rails")) if isinstance(item, Mapping)}
    for component in _powered_components(model):
        cid = str(component.get("id") or "")
        rail_id = str(component.get("source_rail_id") or component.get("power_rail_id") or "")
        if not rail_id:
            issues.append(issue("validate_power_rails", "blocker", f"Powered component {cid} has no source rail assignment.", object_ids=[cid], repair_instruction="Assign exactly one valid source rail or switched domain."))
            continue
        rail = rails.get(rail_id)
        if rail is None:
            issues.append(issue("validate_power_rails", "blocker", f"Powered component {cid} references missing rail {rail_id}.", object_ids=[cid, rail_id], repair_instruction="Create the rail or correct the rail reference."))
            continue
        ratings = _dict(component.get("key_ratings"))
        cmin = _number(ratings.get("supply_voltage_min_V") or component.get("supply_voltage_min_V"))
        cmax = _number(ratings.get("supply_voltage_max_V") or component.get("supply_voltage_max_V"))
        rmin = _number(rail.get("minimum_voltage_V"))
        rmax = _number(rail.get("maximum_voltage_V"))
        if None not in (cmin, cmax, rmin, rmax) and (rmin < cmin - 1e-9 or rmax > cmax + 1e-9):
            issues.append(issue("validate_voltage_compatibility", "blocker", f"Rail {rail_id} ({rmin:g}-{rmax:g} V) is outside {cid}'s operating range ({cmin:g}-{cmax:g} V).", object_ids=[cid, rail_id], repair_instruction="Change the rail or component so the full voltage ranges overlap with margin."))
    return issues


def validate_ground_and_return_paths(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    connections = [item for item in _list(model.get("electrical_connections")) if isinstance(item, Mapping)]
    grounds = defaultdict(int)
    for connection in connections:
        kind = _token(connection.get("connection_type") or connection.get("kind"))
        if kind in {"ground", "return", "power_return"} or "gnd" in _text(connection.get("net_name"), connection.get("destination_pin")).lower():
            grounds[str(connection.get("source_component_id") or connection.get("from_component_id") or "")] += 1
            grounds[str(connection.get("destination_component_id") or connection.get("to_component_id") or "")] += 1
    for component in _powered_components(model):
        cid = str(component.get("id") or "")
        explicit = component.get("return_path") or component.get("ground_net")
        if not explicit and grounds.get(cid, 0) == 0:
            issues.append(issue("validate_ground_and_return_paths", "blocker", f"Powered component {cid} has no explicit ground/return path.", object_ids=[cid], repair_instruction="Add a canonical ground connection or named isolated return path."))
    return issues


def validate_component_connectivity(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    component_ids = {str(item.get("id")) for item in _list(model.get("components")) if isinstance(item, Mapping)}
    connected = defaultdict(int)
    for connection in _list(model.get("electrical_connections")):
        if not isinstance(connection, Mapping):
            continue
        cid = connection.get("id")
        source = str(connection.get("source_component_id") or connection.get("from_component_id") or "")
        target = str(connection.get("destination_component_id") or connection.get("to_component_id") or "")
        if not source or not target:
            issues.append(issue("validate_component_connectivity", "blocker", f"Electrical connection {cid} is missing an endpoint.", object_ids=[cid], repair_instruction="Reference exact canonical source and destination component IDs."))
        elif source not in component_ids or target not in component_ids:
            issues.append(issue("validate_component_connectivity", "blocker", f"Electrical connection {cid} references a missing component.", object_ids=[cid, source, target], repair_instruction="Correct the endpoint IDs."))
        else:
            connected[source] += 1
            connected[target] += 1
    for component in _powered_components(model):
        cid = str(component.get("id") or "")
        if connected.get(cid, 0) == 0:
            issues.append(issue("validate_component_connectivity", "blocker", f"Live component {cid} is isolated from the electrical architecture.", object_ids=[cid], repair_instruction="Define its power, return, and required signal/control connections."))
    return issues


def validate_interface_completeness(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    required = ("controller_component_id", "peripheral_component_id", "protocol", "direction", "signals", "logic_voltage_V", "firmware_owner_id", "initialization_order", "failure_handling", "sleep_behavior")
    for interface in _list(model.get("interfaces")):
        if not isinstance(interface, Mapping):
            continue
        iid = interface.get("id")
        protocol = _token(interface.get("protocol"))
        if protocol in {"power", "ground", "mechanical", "mount"}:
            continue
        missing = [field for field in required if interface.get(field) in (None, "", [])]
        if missing:
            issues.append(issue("validate_interface_completeness", "error", f"Interface {iid} is incomplete; missing {', '.join(missing)}.", object_ids=[iid], repair_instruction="Define endpoints, exact signals, voltage, bus speed/address/CS, firmware owner, initialization, failure handling, and sleep behavior.", details={"missing_fields": missing}))
    return issues


def _protocol_interfaces(model: Mapping[str, Any], protocol: str) -> list[Mapping[str, Any]]:
    return [item for item in _list(model.get("interfaces")) if isinstance(item, Mapping) and _token(item.get("protocol")) == protocol]


def validate_i2c(model: Mapping[str, Any]) -> list[dict]:
    buses = _protocol_interfaces(model, "i2c")
    if not buses:
        return []
    issues = []
    addresses = defaultdict(list)
    for interface in buses:
        iid = interface.get("id")
        signals = {_token(item) for item in _list(interface.get("signals"))}
        for required in ("sda", "scl"):
            if required not in signals:
                issues.append(issue("validate_i2c", "blocker", f"I²C interface {iid} is missing {required.upper()}.", object_ids=[iid], repair_instruction=f"Add the exact {required.upper()} conductor and pin assignment."))
        if not interface.get("pullups") and not interface.get("pullup_component_ids"):
            issues.append(issue("validate_i2c", "blocker", f"I²C interface {iid} has no pull-up network.", object_ids=[iid], repair_instruction="Select pull-up resistor values and rail, then validate rise time and sink current."))
        address = interface.get("device_address")
        bus_id = str(interface.get("bus_id") or interface.get("controller_component_id") or "i2c")
        if address not in (None, ""):
            addresses[(bus_id, str(address).lower())].append(str(iid))
        for field in ("bus_speed_Hz", "bus_capacitance_pF", "rise_time_ns", "sensor_startup_time_ms", "unpowered_device_behavior"):
            if interface.get(field) in (None, ""):
                issues.append(issue("validate_i2c", "error", f"I²C interface {iid} lacks {field} validation data.", object_ids=[iid], repair_instruction=f"Calculate or specify {field}."))
    for (bus_id, address), ids in addresses.items():
        if len(ids) > 1:
            issues.append(issue("validate_i2c", "blocker", f"I²C address {address} is duplicated on {bus_id}.", object_ids=ids, repair_instruction="Change address straps, use a mux, or select a non-conflicting device."))
    return issues


def validate_spi(model: Mapping[str, Any]) -> list[dict]:
    buses = _protocol_interfaces(model, "spi")
    if not buses:
        return []
    issues = []
    chip_selects = defaultdict(list)
    for interface in buses:
        iid = interface.get("id")
        signals = {_token(item) for item in _list(interface.get("signals"))}
        for required in ("sck", "mosi", "miso", "cs"):
            if required not in signals:
                issues.append(issue("validate_spi", "blocker", f"SPI interface {iid} is missing {required.upper()}.", object_ids=[iid], repair_instruction=f"Add the exact {required.upper()} signal and pin assignment."))
        for field in ("mode", "bus_speed_Hz", "chip_select", "inactive_chip_select_state", "miso_contention_behavior"):
            if interface.get(field) in (None, ""):
                issues.append(issue("validate_spi", "error", f"SPI interface {iid} lacks {field}.", object_ids=[iid], repair_instruction=f"Specify {field}."))
        key = (str(interface.get("bus_id") or interface.get("controller_component_id") or "spi"), str(interface.get("chip_select") or ""))
        if key[1]:
            chip_selects[key].append(str(iid))
    for (_bus, cs), ids in chip_selects.items():
        if len(ids) > 1:
            issues.append(issue("validate_spi", "blocker", f"SPI chip select {cs} is assigned to multiple peripherals.", object_ids=ids, repair_instruction="Assign one unique inactive-high chip select per peripheral."))
    return issues


def validate_uart(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    for interface in _protocol_interfaces(model, "uart"):
        iid = interface.get("id")
        signals = {_token(item) for item in _list(interface.get("signals"))}
        if not {"tx", "rx"} <= signals:
            issues.append(issue("validate_uart", "blocker", f"UART interface {iid} must define crossed TX and RX signals.", object_ids=[iid], repair_instruction="Define controller TX→peripheral RX and peripheral TX→controller RX."))
        for field in ("baud_rate", "logic_voltage_V", "tx_rx_crossed", "bootloader_conflict"):
            if interface.get(field) in (None, ""):
                issues.append(issue("validate_uart", "error", f"UART interface {iid} lacks {field}.", object_ids=[iid], repair_instruction=f"Specify and validate {field}."))
    return issues


def validate_support_circuitry(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    support = _text(*[_component_text(item) for item in _list(model.get("components")) if isinstance(item, Mapping)]).lower()
    if _has_terms(model, "microcontroller", " mcu", "processor"):
        for requirement, terms, instruction in (
            ("decoupling", ("100 nf", "0.1 uf", "decoupling"), "Add explicit local decoupling values at every supply pin and local bulk capacitance."),
            ("reset", ("reset pull", "supervisor", "nrst"), "Define reset pull-up/supervisor and reset behavior."),
            ("programming", ("swd", "jtag", "programming header", "debug connector", "test pads"), "Add programming/debug access including reference voltage and ground."),
        ):
            if not any(term in support for term in terms):
                severity = "blocker" if requirement in {"decoupling", "programming"} else "error"
                issues.append(issue(f"validate_{requirement}_access" if requirement == "programming" else f"validate_{requirement}", severity, f"Required MCU {requirement} circuitry is missing.", repair_instruction=instruction))
    return issues


def validate_decoupling(model: Mapping[str, Any]) -> list[dict]:
    return [item for item in validate_support_circuitry(model) if item["validator"] == "validate_decoupling"]


def validate_programming_access(model: Mapping[str, Any]) -> list[dict]:
    return [item for item in validate_support_circuitry(model) if item["validator"] == "validate_programming_access"]


def validate_battery_monitoring(model: Mapping[str, Any]) -> list[dict]:
    if not _list(model.get("power_sources")) or not _has_terms(model, "battery", "cell", "lipo", "li-ion", "lifepo4", "coin cell"):
        return []
    text = _text(*[_component_text(item) for item in _list(model.get("components")) if isinstance(item, Mapping)]).lower()
    calculations = _text(*[_text(item.get("name"), item.get("formula")) for item in _list(model.get("calculations")) if isinstance(item, Mapping)]).lower()
    if not any(term in text + " " + calculations for term in ("battery monitor", "fuel gauge", "voltage divider", "battery divider", "adc battery")):
        return [issue("validate_battery_monitoring", "blocker", "Battery-powered architecture has no battery-voltage or state-of-charge monitoring path.", repair_instruction="Select a fuel gauge or define a high-impedance/switched divider, ADC range, leakage, filtering, and brownout thresholds.")]
    return []


def validate_energy_budget(model: Mapping[str, Any]) -> list[dict]:
    battery_powered = bool(_list(model.get("power_sources"))) and _has_terms(model, "battery", "cell", "lipo", "li-ion", "lifepo4", "coin cell")
    if not battery_powered:
        return []
    calculations = [item for item in _list(model.get("calculations")) if isinstance(item, Mapping)]
    budgets = [item for item in calculations if any(term in _token(item.get("name")) for term in ("energy_budget", "runtime", "battery_life", "average_current"))]
    if not budgets:
        return [issue("validate_energy_budget", "blocker", "Battery-powered architecture has no component-level energy/runtime calculation.", repair_instruction="Calculate active/sleep current contributions, regulator/charger/divider/pull-up leakage, conversion loss, self-discharge, derating, and runtime margin.")]
    issues = []
    required_contributors = ("mcu", "sensor", "display", "storage", "regulator", "charger", "battery_monitor", "pull_up", "self_discharge")
    detailed_budgets = [
        calc for calc in budgets
        if _dict(calc.get("contributions"))
        or any(term in _token(calc.get("name")) for term in ("energy_budget", "average_current"))
    ]
    if not detailed_budgets:
        issues.append(issue("validate_energy_budget", "blocker", "Runtime calculations exist, but no component-level duty-cycle energy budget is present.", repair_instruction="Add one calculation with explicit active, standby, leakage, conversion-loss, and self-discharge contributions."))
    for calc in budgets:
        cid = calc.get("id")
        if calc in detailed_budgets:
            inputs_text = _text(calc.get("inputs"), calc.get("assumptions"), calc.get("formula"), calc.get("contributions")).lower().replace("-", "_")
            missing = [term for term in required_contributors if term not in inputs_text and term.replace("_", " ") not in inputs_text]
            applicable_missing = [term for term in missing if term not in {"display", "storage", "charger"} or _has_terms(model, term.replace("_", " "))]
            if applicable_missing:
                issues.append(issue("validate_energy_budget", "blocker", f"Energy calculation {cid} omits required contributors: {', '.join(applicable_missing)}.", object_ids=[cid], repair_instruction="Add each omitted active, standby, leakage, conversion-loss, and self-discharge contribution.", details={"missing_contributors": applicable_missing}))
        if calc.get("result") is None or not str(calc.get("unit") or "").strip() or calc.get("status") not in {"pass", "fail"}:
            issues.append(issue("validate_energy_budget", "blocker", f"Energy calculation {cid} has no numeric result, unit, or pass/fail comparison.", object_ids=[cid], repair_instruction="Compute the numeric result and compare it with the requirement limit using derated capacity."))
    return issues


def validate_storage_capacity(model: Mapping[str, Any]) -> list[dict]:
    if not _has_terms(model, "store", "storage", "logging", "logger", "record", "retention", "flash"):
        return []
    storage = _dict(model.get("storage_architecture"))
    required = ("sample_period_s", "samples_per_day", "retention_days", "record_size_bytes", "required_records", "required_storage_bytes", "allocated_storage_bytes", "integrity_method", "power_loss_recovery", "rolling_log_behavior", "flash_endurance")
    missing = [field for field in required if storage.get(field) in (None, "")]
    if missing:
        return [issue("validate_storage_capacity", "blocker", f"Storage architecture is incomplete; missing {', '.join(missing)}.", repair_instruction="Calculate sample count and bytes, then define record format, integrity, erase/write buffering, endurance, recovery, rollover, export, and full-storage behavior.", details={"missing_fields": missing})]
    required_bytes = _number(storage.get("required_storage_bytes"))
    allocated = _number(storage.get("allocated_storage_bytes"))
    if None not in (required_bytes, allocated) and allocated < required_bytes:
        return [issue("validate_storage_capacity", "blocker", f"Allocated storage ({allocated:g} bytes) is below the required {required_bytes:g} bytes.", repair_instruction="Increase usable allocation or reduce record size/sample retention with requirement approval.")]
    return []


def validate_memory_and_compute(model: Mapping[str, Any]) -> list[dict]:
    cls = _token(_dict(model.get("architecture_class")).get("selected"))
    if cls in {"passive_analog_system", "discrete_digital_logic"}:
        return []
    calculations = [item for item in _list(model.get("calculations")) if isinstance(item, Mapping)]
    compute = [item for item in calculations if any(term in _token(item.get("name")) for term in ("memory", "processor_utilization", "compute", "cpu", "fpga_resource"))]
    if cls in {"linux_capable_mpu_or_sbc", "fpga", "fpga_plus_processor_soc", "real_time_control_mcu_or_dsp"} and not compute:
        return [issue("validate_memory_and_compute", "blocker", "Compute-intensive architecture has no memory/resource/utilization budget.", repair_instruction="Calculate memory, CPU/FPGA resource, bandwidth, and utilization margin.")]
    return []


def validate_timing(model: Mapping[str, Any]) -> list[dict]:
    if not _has_terms(model, "sample", "control loop", "latency", "real-time", "period", "every ", "hz"):
        return []
    calculations = [item for item in _list(model.get("calculations")) if isinstance(item, Mapping)]
    if not any(any(term in _token(item.get("name")) for term in ("timing", "latency", "sample_rate", "control_loop", "bandwidth")) for item in calculations):
        return [issue("validate_timing", "error", "Timing-sensitive architecture has no numerical timing/latency calculation.", repair_instruction="Calculate sample periods, task deadlines, bus transaction time, control-loop rate, or latency as applicable.")]
    return []


def validate_power_states(model: Mapping[str, Any]) -> list[dict]:
    if not _has_terms(model, "battery", "low power", "sleep", "runtime"):
        return []
    states = [item for item in _list(model.get("power_states")) if isinstance(item, Mapping)]
    if not states:
        return [issue("validate_power_states", "blocker", "Power-sensitive architecture has no explicit sleep/wake state machine.", repair_instruction="Define every state, rails, peripherals, GPIO conditions, duration/current, wake source, timeout, and error transition.")]
    required = ("enter_conditions", "exit_conditions", "mcu_mode", "active_rails", "enabled_peripherals", "gpio_state", "expected_duration_ms", "typical_current_mA", "maximum_current_mA", "wake_source", "timeout_ms", "error_transition")
    issues = []
    for state in states:
        sid = state.get("id")
        missing = [field for field in required if state.get(field) in (None, "", [])]
        if missing:
            issues.append(issue("validate_power_states", "blocker", f"Power state {sid} is incomplete; missing {', '.join(missing)}.", object_ids=[sid], repair_instruction="Complete the state entry/exit, active hardware, current, duration, wake, timeout, and error transition.", details={"missing_fields": missing}))
    return issues


def validate_firmware_ownership(model: Mapping[str, Any]) -> list[dict]:
    cls = _token(_dict(model.get("architecture_class")).get("selected"))
    if cls in {"passive_analog_system", "discrete_digital_logic"}:
        return []
    modules = [item for item in _list(model.get("firmware_modules")) if isinstance(item, Mapping)]
    if not modules:
        return [issue("validate_firmware_ownership", "blocker", "Programmable architecture has no canonical firmware/software modules.", repair_instruction="Define boot, BSP/HAL, clock/power manager, drivers, application services, fault/watchdog, calibration, manufacturing test, and programming/update ownership as applicable.")]
    issues = []
    required = ("responsibilities", "hardware_dependency_ids", "interfaces_exposed", "tasks_or_interrupts", "timing_constraints", "error_behavior", "persistent_state", "test_strategy")
    for module in modules:
        mid = module.get("id")
        missing = [field for field in required if module.get(field) in (None, "", [])]
        if missing:
            issues.append(issue("validate_firmware_ownership", "error", f"Firmware module {mid} is incomplete; missing {', '.join(missing)}.", object_ids=[mid], repair_instruction="Complete ownership, dependencies, timing, errors, persistent state, and tests.", details={"missing_fields": missing}))
    owner_ids = {str(item.get("id")) for item in modules}
    for interface in _list(model.get("interfaces")):
        if not isinstance(interface, Mapping):
            continue
        owner = str(interface.get("firmware_owner_id") or "")
        if owner and owner not in owner_ids:
            issues.append(issue("validate_firmware_ownership", "error", f"Interface {interface.get('id')} references missing firmware owner {owner}.", object_ids=[interface.get("id"), owner], repair_instruction="Reference a canonical firmware module ID."))
    return issues


def validate_mechanical_constraints(model: Mapping[str, Any]) -> list[dict]:
    if not _has_terms(model, "handheld", "enclosure", "robot", "drone", "motor", "mechanical", "wearable", "pcb"):
        return []
    elements = [item for item in _list(model.get("mechanical_elements")) if isinstance(item, Mapping)]
    if not elements:
        return [issue("validate_mechanical_constraints", "blocker", "Physical architecture has no canonical mechanical integration definition.", repair_instruction="Define envelope, mass target, PCB outline, mounting, connectors, openings/keep-outs, battery volume, cable routing, thermal separation, access, assembly, and serviceability.")]
    issues = []
    if _has_terms(model, "temperature", "humidity", "ambient light", "environmental monitor"):
        text = _text(*[_text(item.get("name"), item.get("constraints"), item.get("placement_requirements"), item.get("vent_path"), item.get("optical_isolation")) for item in elements]).lower()
        required_terms = ("vent", "away from", "heat", "reflection", "light contamination")
        missing = [term for term in required_terms if term not in text]
        if missing:
            issues.append(issue("validate_mechanical_constraints", "blocker", f"Environmental-sensor placement omits: {', '.join(missing)}.", repair_instruction="Add venting, thermal separation from heat sources, and optical isolation from the display/LEDs."))
    return issues


def validate_requirement_traceability(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    implementation_links = defaultdict(set)
    verification_links = defaultdict(set)
    for collection in ("components", "subsystems", "interfaces", "electrical_connections", "firmware_modules", "calculations"):
        for item in _list(model.get(collection)):
            if not isinstance(item, Mapping):
                continue
            for rid in _list(item.get("requirement_ids")):
                implementation_links[str(rid)].add(str(item.get("id") or collection))
    for item in _list(model.get("verification_obligations")):
        if not isinstance(item, Mapping):
            continue
        for rid in _list(item.get("requirement_ids")):
            verification_links[str(rid)].add(str(item.get("id") or "verification"))
    for requirement in _list(model.get("requirements")):
        if not isinstance(requirement, Mapping) or not _is_must(requirement):
            continue
        rid = str(requirement.get("id") or "")
        if not implementation_links.get(rid):
            issues.append(issue("validate_requirement_traceability", "blocker", f"Must-have requirement {rid} has no implementation link.", object_ids=[rid], repair_instruction="Link it to a subsystem/component/interface/calculation/firmware object that implements it."))
        if not verification_links.get(rid):
            issues.append(issue("validate_verification_coverage", "blocker", f"Must-have requirement {rid} has no verification obligation.", object_ids=[rid], repair_instruction="Create a test/analysis/inspection/demonstration obligation with measurable acceptance criteria."))
    return issues


def validate_verification_coverage(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    for obligation in _list(model.get("verification_obligations")):
        if not isinstance(obligation, Mapping):
            continue
        vid = obligation.get("id")
        required = ("requirement_ids", "name", "method", "setup", "procedure", "measurements", "acceptance_criteria", "status")
        missing = [field for field in required if obligation.get(field) in (None, "", [])]
        if missing:
            issues.append(issue("validate_verification_coverage", "error", f"Verification obligation {vid} is incomplete; missing {', '.join(missing)}.", object_ids=[vid], repair_instruction="Complete setup, procedure, measurements, acceptance criteria, and planned status.", details={"missing_fields": missing}))
    return issues


def validate_cost(model: Mapping[str, Any]) -> list[dict]:
    reqs = [item for item in _list(model.get("requirements")) if isinstance(item, Mapping) and _requirement_parameter(item) in {"cost", "project_cost", "bom_cost"}]
    if not reqs:
        return []
    if not any("cost" in _token(item.get("name")) and item.get("result") is not None for item in _list(model.get("calculations")) if isinstance(item, Mapping)):
        return [issue("validate_cost", "blocker", "A cost requirement exists but no numerical BOM cost calculation is present.", repair_instruction="Sum selected quantities and unit costs, state exclusions, compare with the limit, and report margin.")]
    return []


def validate_mass(model: Mapping[str, Any]) -> list[dict]:
    reqs = [item for item in _list(model.get("requirements")) if isinstance(item, Mapping) and _requirement_parameter(item) in {"mass", "weight"}]
    if not reqs:
        return []
    if not any(any(term in _token(item.get("name")) for term in ("mass", "weight")) and item.get("result") is not None for item in _list(model.get("calculations")) if isinstance(item, Mapping)):
        return [issue("validate_mass", "blocker", "A mass/weight requirement exists but no numerical mass budget is present.", repair_instruction="Sum selected component and structure masses, compare with the limit, and include margin.")]
    return []


def validate_prohibited_technologies(model: Mapping[str, Any]) -> list[dict]:
    requirements_text = _text(*[_text(item.get("parameter"), item.get("description"), item.get("value"), item.get("acceptance_criteria")) for item in _list(model.get("requirements")) if isinstance(item, Mapping)]).lower()
    component_text = _text(*[_component_text(item) for item in _list(model.get("components")) if isinstance(item, Mapping)]).lower()
    issues = []
    prohibited = {
        "linux": ("linux", "raspberry pi", "sbc", "single board computer"),
        "fpga": ("fpga",),
        "cloud": ("cloud", "aws", "azure", "gcp"),
        "wireless": ("wifi", "wi-fi", "bluetooth", "ble", "lora", "cellular"),
    }
    for name, terms in prohibited.items():
        if (f"no {name}" in requirements_text or f"without {name}" in requirements_text or f"do not include {name}" in requirements_text) and any(term in component_text for term in terms):
            issues.append(issue("validate_prohibited_technologies", "blocker", f"Prohibited technology '{name}' is present without a recorded technical necessity.", repair_instruction="Remove it or add an explicit requirement-level justification showing why the lower-complexity architecture cannot satisfy the request."))
    return issues



def validate_architecture_class_invariants(model: Mapping[str, Any]) -> list[dict]:
    """Enforce architecture-specific minimum engineering closure.

    These checks keep a syntactically complete generic MCU graph from passing as
    a motor controller, FPGA platform, Linux computer, RF design, or precision
    acquisition system without the domain-defining support architecture.
    """
    cls = _token(_dict(model.get("architecture_class")).get("selected"))
    components = _text(*[_component_text(item) for item in _list(model.get("components")) if isinstance(item, Mapping)]).lower()
    interfaces = _text(*[_text(item) for item in _list(model.get("interfaces")) if isinstance(item, Mapping)]).lower()
    calculations = _text(*[_text(item) for item in _list(model.get("calculations")) if isinstance(item, Mapping)]).lower()
    firmware = _text(*[_text(item) for item in _list(model.get("firmware_modules")) if isinstance(item, Mapping)]).lower()
    mechanics = _text(*[_text(item) for item in _list(model.get("mechanical_elements")) if isinstance(item, Mapping)]).lower()
    rails = _text(*[_text(item) for item in _list(model.get("power_rails")) if isinstance(item, Mapping)]).lower()
    parameters = _text(*[_text(item) for item in _list(model.get("parameters")) if isinstance(item, Mapping)]).lower()
    risks = _text(*[_text(item) for item in _list(model.get("risks")) if isinstance(item, Mapping)]).lower()
    all_text = " ".join((components, interfaces, calculations, firmware, mechanics, rails, parameters, risks))
    issues: list[dict] = []

    def require_any(code: str, label: str, terms: Sequence[str], *, locations: str = "canonical architecture") -> None:
        if not any(term in all_text for term in terms):
            issues.append(issue(
                "validate_architecture_class_invariants", "blocker",
                f"{label} is missing for architecture class {cls}.",
                repair_instruction=f"Add the required {label.lower()} to the {locations}, link it to requirements, and re-run the complete validator suite.",
                code=code,
            ))

    if cls == "motor_control_system" or _has_terms(model, "motor controller", "stepper control", "foc"):
        require_any("CLASS.MOTOR.DRIVER", "Motor driver or switching power stage", ("motor driver", "h bridge", "half bridge", "gate driver", "inverter", "stepper driver"))
        require_any("CLASS.MOTOR.CURRENT_SENSE", "Motor-current sensing", ("current sense", "shunt", "hall current", "phase current"))
        require_any("CLASS.MOTOR.SWITCHING_PATH", "Flyback or controlled switching path", ("flyback", "freewheel", "body diode", "synchronous rectification", "switching path"))
        require_any("CLASS.MOTOR.FAULT", "Motor fault handling", ("overcurrent", "stall", "desaturation", "fault manager", "thermal shutdown"))
        require_any("CLASS.MOTOR.THERMAL", "Motor-stage thermal calculation", ("thermal", "junction temperature", "mosfet loss", "conduction loss", "switching loss"), locations="calculations")
        require_any("CLASS.MOTOR.PEAK", "Peak-current calculation", ("peak current", "stall current", "phase current", "surge current"), locations="calculations")

    if cls in {"fpga", "fpga_plus_processor_soc"}:
        require_any("CLASS.FPGA.CLOCK", "FPGA clock architecture", ("clock domain", "oscillator", "pll", "mmcm"))
        require_any("CLASS.FPGA.RESET", "FPGA reset architecture", ("reset domain", "power on reset", "reset synchronizer"))
        require_any("CLASS.FPGA.CONFIG", "FPGA configuration storage or boot source", ("configuration flash", "qspi flash", "spi configuration", "jtag configuration"))
        require_any("CLASS.FPGA.IO", "FPGA I/O standards and bank-voltage definition", ("lvcmos", "lvds", "i/o standard", "io standard", "bank voltage"))
        require_any("CLASS.FPGA.SEQUENCE", "FPGA power sequencing", ("power sequencing", "startup sequence", "rail sequence"))
        require_any("CLASS.FPGA.TIMING", "FPGA timing-closure obligation", ("timing closure", "setup slack", "hold slack", "static timing", "fmax"), locations="calculations and verification obligations")

    if cls == "linux_capable_mpu_or_sbc":
        require_any("CLASS.LINUX.BOOT", "Linux boot storage", ("emmc", "sd card", "boot flash", "nvme", "boot storage"))
        require_any("CLASS.LINUX.MEMORY", "System memory", ("ddr", "lpddr", "sdram", "system memory"))
        require_any("CLASS.LINUX.SEQUENCE", "MPU power sequencing", ("power sequencing", "startup sequence", "pmic sequence"))
        require_any("CLASS.LINUX.OS", "Operating-system ownership", ("linux", "kernel", "device tree", "systemd", "os service"), locations="software modules")
        require_any("CLASS.LINUX.SHUTDOWN", "Safe shutdown behavior", ("safe shutdown", "orderly shutdown", "filesystem sync", "power fail shutdown"), locations="firmware/software and power states")

    if cls in {"wireless_mcu", "rf_or_communication_system"}:
        require_any("CLASS.RF.FREQUENCY", "RF operating frequency", ("mhz", "ghz", "frequency band"))
        require_any("CLASS.RF.ANTENNA", "Selected antenna", ("antenna", "pcb trace antenna", "chip antenna", "u.fl", "ufl"))
        require_any("CLASS.RF.IMPEDANCE", "RF impedance definition", ("50 ohm", "50-ohm", "50ω", "impedance"))
        require_any("CLASS.RF.LINK", "RF link-budget calculation", ("link budget", "path loss", "receiver sensitivity", "fade margin"), locations="calculations")
        require_any("CLASS.RF.REGULATORY", "RF regulatory assumption or verification", ("fcc", "etsi", "regulatory", "certification"), locations="requirements, risks, or verification")
        require_any("CLASS.RF.KEEPOUT", "Antenna keep-out", ("antenna keep", "rf keep", "ground clearance"), locations="mechanical elements")

    precision_analog = _has_terms(model, "precision analog", "24-bit adc", "low noise acquisition", "instrumentation amplifier")
    if precision_analog:
        require_any("CLASS.ANALOG.REFERENCE", "Precision voltage reference", ("voltage reference", "reference voltage", "vref"))
        require_any("CLASS.ANALOG.GROUND", "Analog grounding strategy", ("analog ground", "star ground", "agnd", "ground plane"))
        require_any("CLASS.ANALOG.FILTER", "Analog anti-alias/input filtering", ("anti alias", "low pass filter", "rc filter", "input filter"))
        require_any("CLASS.ANALOG.NOISE", "Noise budget", ("noise budget", "input referred noise", "enob", "rms noise"), locations="calculations")
        require_any("CLASS.ANALOG.RANGE", "Input-range calculation", ("input range", "full scale", "gain budget"), locations="calculations")
        require_any("CLASS.ANALOG.CAL", "Calibration strategy", ("calibration", "zero calibration", "gain calibration"), locations="firmware and verification")

    if cls == "power_electronics_controller" or _has_terms(model, "power converter", "buck converter", "boost converter", "mppt"):
        require_any("CLASS.POWER.SWITCH", "Power switching stage", ("mosfet", "power switch", "half bridge", "switch node"))
        require_any("CLASS.POWER.FEEDBACK", "Voltage/current feedback", ("voltage feedback", "current feedback", "current sense", "feedback divider"))
        require_any("CLASS.POWER.PROTECTION", "Power-stage protection", ("overcurrent", "short circuit", "fuse", "tvS", "reverse polarity", "thermal shutdown"))
        require_any("CLASS.POWER.EFFICIENCY", "Converter efficiency/loss calculation", ("efficiency", "switching loss", "conduction loss", "thermal dissipation"), locations="calculations")

    return issues

def validate_unresolved_placeholders(model: Mapping[str, Any]) -> list[dict]:
    issues = []
    for collection in ("components", "power_sources", "power_rails", "interfaces", "mechanical_elements", "firmware_modules", "calculations"):
        for item in _list(model.get(collection)):
            if not isinstance(item, Mapping):
                continue
            text = _text(*[value for key, value in item.items() if key not in {"notes", "evidence"} and isinstance(value, (str, int, float))])
            if _PLACEHOLDER_RE.search(text):
                issues.append(issue("validate_unresolved_placeholders", "blocker", f"Canonical object {item.get('id')} contains unresolved selection language.", object_ids=[item.get("id")], repair_instruction="Replace ranges, alternatives, 'suitable', 'or equivalent', and TBD values with one selected baseline or an explicit unverified numeric assumption."))
    return issues


VALIDATOR_REGISTRY: tuple[Callable[[Mapping[str, Any]], list[dict]], ...] = (
    validate_schema,
    validate_composite_implementation_identity,
    validate_requirement_completeness,
    validate_component_selection,
    validate_power_sources,
    validate_power_rails,
    validate_current_capacity,
    validate_voltage_compatibility,
    validate_ground_and_return_paths,
    validate_component_connectivity,
    validate_interface_completeness,
    validate_i2c,
    validate_spi,
    validate_uart,
    validate_support_circuitry,
    validate_decoupling,
    validate_programming_access,
    validate_battery_monitoring,
    validate_energy_budget,
    validate_storage_capacity,
    validate_memory_and_compute,
    validate_timing,
    validate_power_states,
    validate_firmware_ownership,
    validate_mechanical_constraints,
    validate_requirement_traceability,
    validate_verification_coverage,
    validate_cost,
    validate_mass,
    validate_prohibited_technologies,
    validate_architecture_class_invariants,
    validate_unresolved_placeholders,
)


def run_canonical_validators(model: Mapping[str, Any]) -> list[dict]:
    output: list[dict] = []
    seen: set[tuple] = set()
    for validator in VALIDATOR_REGISTRY:
        try:
            found = validator(model)
        except Exception as error:  # validator failures are blockers, never hidden
            found = [issue(validator.__name__, "blocker", f"Validator crashed: {error}", repair_instruction="Repair the canonical object shape and rerun the complete validator suite.", code="VALIDATOR.EXECUTION_FAILED")]
        for item in found:
            key = (item.get("validator"), item.get("severity"), tuple(item.get("object_ids") or []), item.get("message"))
            if key not in seen:
                seen.add(key)
                output.append(item)
    return output


def validation_summary(issues: Sequence[Mapping[str, Any]]) -> dict:
    counts = {severity: 0 for severity in ("blocker", "error", "warning", "info")}
    for item in issues:
        severity = str(item.get("severity") or "warning")
        counts[severity] = counts.get(severity, 0) + 1
    return {
        "counts": counts,
        "blocker_count": counts["blocker"],
        "error_count": counts["error"],
        "warning_count": counts["warning"],
        "info_count": counts["info"],
        "complete": counts["blocker"] == 0 and counts["error"] == 0,
    }
