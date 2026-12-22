from __future__ import annotations

from architecture.electronic_engine import run_electronic_engine
from architecture.quality_gate import evaluate_candidate_quality


def _iface(identifier, name, kind, direction="passive", voltage=None, role=""):
    value = {
        "id": identifier,
        "name": name,
        "pin": name,
        "interface_kind": kind,
        "direction": direction,
        "interface_role": role,
        "signal_roles": [],
    }
    if voltage is not None:
        value["voltage_domain"] = voltage
    return value


def _edge(identifier, source, target, source_pin, target_pin, label, classification="control"):
    power = classification in {"positive_power", "ground", "ac_power", "ac_return"}
    conductors = []
    if classification == "positive_power":
        conductors = ["positive"]
    elif classification == "ground":
        conductors = ["return"]
    return {
        "id": identifier,
        "from": source,
        "to": target,
        "source_component_id": source,
        "target_component_id": target,
        "from_pin": source_pin,
        "to_pin": target_pin,
        "source_pin": source_pin,
        "target_pin": target_pin,
        "label": label,
        "wire": label,
        "interface": label,
        "classification": classification,
        "connection_kind": classification,
        "wire_kind": "power" if power else "data",
        "kind": "resource" if power else "data",
        "primary_kind": "resource" if power else "data",
        "power_conductors": conductors,
        "compatibility_status": "unverified",
    }


def _candidate():
    return {
        "id": "ac_zone_controller",
        "title": "Eight-channel field-load controller",
        "components": [
            {
                "id": "transformer_24vac",
                "label": "External 24 VAC Class 2 transformer",
                "type": "External power source",
                "category": "External power source",
                "voltage": "24 VAC secondary",
                "pins": ["SEC_HOT", "SEC_COMMON"],
                "typed_interfaces": [
                    _iface("xf_hot", "SEC_HOT", "power_source", "output", 24.0, "ac_line"),
                    _iface("xf_common", "SEC_COMMON", "ground", "passive", 0.0, "ac_common"),
                ],
            },
            {
                "id": "logic_supply_5v",
                "label": "External isolated 5 V logic supply",
                "type": "External power source",
                "category": "External power source",
                "voltage": "5 V isolated output",
                "pins": ["5V", "0V"],
                "typed_interfaces": [
                    _iface("s5_pos", "5V", "power_source", "output", 5.0, "regulated_output"),
                    _iface("s5_gnd", "0V", "ground", "passive", 0.0, "output_return"),
                ],
            },
            {
                "id": "wireless_mcu",
                "label": "Wireless microcontroller",
                "type": "Controller",
                "voltage": "5 V input",
                "pins": ["5V", "GND", "ZONE_GPIO[1..8]", "RAIN_IN"],
                "typed_interfaces": [
                    _iface("mcu_5v", "5V", "power_input", "input", 5.0, "power_input"),
                    _iface("mcu_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                    _iface("mcu_zone", "ZONE_GPIO[1..8]", "control", "output", role="zone_control"),
                    _iface("mcu_rain", "RAIN_IN", "control", "input", role="rain_input"),
                ],
            },
            {
                "id": "opto_bank",
                "label": "Eight optotriac drivers",
                "type": "Driver",
                "category": "Driver",
                "quantity": 8,
                "capabilities": ["driver", "consumes_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "pins": ["IN[1..8]", "GND", "OUT[1..8]"],
                "typed_interfaces": [
                    _iface("opto_in", "IN[1..8]", "control", "input", role="control_input"),
                    _iface("opto_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                    _iface("opto_out", "OUT[1..8]", "control", "output", role="isolated_gate_output"),
                ],
            },
            {
                "id": "triac_bank",
                "label": "Eight 24 VAC power triacs",
                "type": "Driver",
                "category": "Driver",
                "quantity": 8,
                "capabilities": ["driver", "consumes_power", "requires_positive_supply", "requires_return", "power_switching"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "pins": ["GATE[1..8]", "MT2_LINE", "MT1_SW[1..8]"],
                "typed_interfaces": [
                    _iface("triac_gate", "GATE[1..8]", "control", "input", role="gate_input"),
                    _iface("triac_line", "MT2_LINE", "power_input", "input", 24.0, "ac_line"),
                    _iface("triac_sw", "MT1_SW[1..8]", "power_source", "output", 24.0, "switched_ac_output"),
                ],
            },
            {
                "id": "field_load_bank",
                "label": "Eight 24 VAC zone solenoid valves",
                "type": "Actuator",
                "category": "Actuator",
                "quantity": 8,
                "voltage": "24 VAC",
                "capabilities": ["actuator", "inductive_load", "consumes_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "pins": ["ZONE[1..8]", "AC_COMMON"],
                "typed_interfaces": [
                    _iface("load_line", "ZONE[1..8]", "power_input", "input", 24.0, "ac_load_line"),
                    _iface("load_common", "AC_COMMON", "ground", "passive", 0.0, "ac_common"),
                ],
            },
            {
                "id": "rain_sensor",
                "label": "Rain sensor dry-contact input",
                "type": "Sensor",
                "capabilities": ["sensor", "dry_contact", "passive"],
                "pins": ["RAIN_SIG", "COM"],
                "typed_interfaces": [
                    _iface("rain_sig", "RAIN_SIG", "control", "passive", role="contact_signal"),
                    _iface("rain_com", "COM", "ground", "passive", 0.0, "common_reference"),
                ],
            },
            {
                "id": "rain_tvs",
                "part_id": "rain_tvs",
                "label": "Rain input TVS",
                "type": "Passive",
                "category": "Protection",
                "capabilities": ["passive"],
                "pins": ["A", "K"],
                "typed_interfaces": [],
            },
            {
                "id": "field_current_sensor",
                "label": "24 VAC branch current sensor",
                "type": "Sensor",
                "voltage": "5 V",
                "pins": ["5V", "GND", "ADC"],
                "typed_interfaces": [
                    _iface("current_5v", "5V", "power_input", "input", 5.0, "power_input"),
                    _iface("current_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                    _iface("current_adc", "ADC", "data", "output", role="analog_output"),
                ],
            },
        ],
        "connections": [
            _edge("logic_to_mcu", "logic_supply_5v", "wireless_mcu", "5V", "5V", "5V_LOGIC", "positive_power"),
            _edge("mcu_to_opto", "wireless_mcu", "opto_bank", "ZONE_GPIO[1..8]", "IN[1..8]", "ZONE_GATE_CONTROL"),
            _edge("opto_to_triac", "opto_bank", "triac_bank", "OUT[1..8]", "GATE[1..8]", "ISOLATED_GATE_DRIVE"),
            _edge("rain_to_mcu", "rain_sensor", "wireless_mcu", "RAIN_SIG", "RAIN_IN", "RAIN_INPUT"),
            _edge("logic_to_current", "logic_supply_5v", "field_current_sensor", "5V", "5V", "5V_SENSOR", "positive_power"),
        ],
        "materials": [
            {
                "id": "rain_tvs",
                "name": "Rain input TVS",
                "exact_part": "5 V TVS diode",
                "category": "Protection",
                "required": True,
                "selected_status": "selected",
                "why": "Required protection across rain input and logic return.",
            }
        ],
        "workflow_steps": [{"title": "Assemble and test", "connections_to_make": []}],
        "power_domains": [
            {
                "id": "logic_5v",
                "name": "5 V isolated logic",
                "source_component_ids": ["logic_supply_5v"],
                "consumer_component_ids": ["wireless_mcu", "opto_bank", "field_current_sensor", "ghost_component"],
                "return_reference": "",
                "positive_net_ids": ["5v_logic"],
                "return_net_ids": [],
            },
            {
                "id": "field_24vac",
                "name": "24 VAC field",
                "source_component_ids": ["transformer_24vac"],
                "consumer_component_ids": ["triac_bank", "field_load_bank"],
                "return_reference": "",
                "positive_net_ids": ["24vac_line"],
                "return_net_ids": [],
            },
        ],
        "safety_functions": [
            {
                "id": "overcurrent_shutdown",
                "hazard": "zone short circuit or overload",
                "detection_component_ids": ["field_current_sensor"],
                "logic_component_ids": ["wireless_mcu"],
                "actuation_component_ids": [],
                "safe_state": "all field outputs de-energized",
            }
        ],
    }


def test_isolated_ac_switching_chain_closes_without_false_dc_blockers():
    result = run_electronic_engine(_candidate())
    blocker_rules = {item.get("rule_id") for item in result["structural_blockers"]}
    assert not blocker_rules & {
        "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED",
        "POWER.MISSING_POSITIVE",
        "POWER.MISSING_RETURN",
        "POWER.NO_SOURCE",
        "DRIVER.MISSING_POWER",
        "DRIVER.MISSING_OUTPUT",
        "GRAPH.ISOLATED_LIVE_COMPONENT",
    }
    assert not any(
        component.get("id") == "provisional_operating_energy_source"
        for component in result["architecture"]["components"]
    )

    components = {item["id"]: item for item in result["architecture"]["components"]}
    assert components["opto_bank"]["power_requirements"]["requires_positive_supply"] is False
    assert components["opto_bank"]["power_requirements"]["requires_return"] is False
    assert "isolation_device" in components["opto_bank"]["capabilities"]
    assert "ac_load" in components["field_load_bank"]["capabilities"]

    edges = result["architecture"]["connections"]
    assert any(
        edge.get("from") == "transformer_24vac"
        and edge.get("to") == "triac_bank"
        and "ac_line" in set(edge.get("power_conductors") or [])
        for edge in edges
    )
    assert any(
        edge.get("from") == "triac_bank"
        and edge.get("to") == "field_load_bank"
        and "ac_line" in set(edge.get("power_conductors") or [])
        and int(edge.get("conductor_count") or 0) == 8
        for edge in edges
    )
    assert any(
        edge.get("from") == "transformer_24vac"
        and edge.get("to") == "field_load_bank"
        and "ac_return" in set(edge.get("power_conductors") or [])
        for edge in edges
    )
    assert not any(
        edge.get("from") == "logic_supply_5v"
        and edge.get("to") == "field_load_bank"
        for edge in edges
    )


def test_required_input_tvs_power_domains_and_safety_chain_are_repaired():
    result = run_electronic_engine(_candidate())
    architecture = result["architecture"]
    tvs = next(item for item in architecture["components"] if item["id"] == "rain_tvs")
    assert len(tvs.get("across_nets") or []) == 2
    assert len([
        edge for edge in architecture["connections"]
        if "rain_tvs" in {edge.get("from"), edge.get("to")}
    ]) >= 2

    domains = {item["id"]: item for item in architecture["power_domains"]}
    assert "ghost_component" not in domains["logic_5v"]["consumer_component_ids"]
    assert domains["logic_5v"]["return_reference"]
    assert domains["field_24vac"]["return_reference"]

    safety = architecture["safety_functions"][0]
    assert safety["actuation_component_ids"] == ["triac_bank"]

    quality = evaluate_candidate_quality(
        architecture,
        user_prompt=(
            "Design a production-ready eight-zone 24 VAC controller with a wireless MCU, "
            "rain sensing, current sensing, isolation, and overcurrent shutdown."
        ),
    )
    failure_codes = {item.get("code") for item in quality.get("failures") or []}
    assert not failure_codes & {
        "CROSS.POWER_DOMAIN_COMPONENT_MISSING",
        "POWER.DOMAIN_RETURN_MISSING",
        "POWER.DOMAIN_SOURCE_MISSING",
        "SAFETY.FUNCTION_INCOMPLETE",
        "QUALITY.DRIVER_OUTPUT_MISSING",
    }
