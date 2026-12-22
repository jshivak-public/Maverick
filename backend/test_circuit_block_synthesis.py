from copy import deepcopy

from electrical_design.models import PhysicalTerminalStatus, SupportAuthority
from electrical_design.realization import build_electrical_design_revision
from electrical_design.recovery import unresolved_roots
from electrical_design.support_synthesis import (
    regenerate_affected_circuit_blocks,
    synthesize_circuit_blocks,
    validate_support_circuits,
)


def _part_component(component_id, name, kind, implementation_class="bare_ic", **extra):
    evidence_ids = extra.pop("evidence_ids", [f"evidence:{component_id}"])
    default_terminals = []
    for index, label in enumerate(("VDD", "GND", "VIN", "VOUT", "FB", "SDA", "SCL", "CANH", "CANL", "A", "B", "TX", "RX", "SCK", "MOSI", "MISO", "CS", "CC1", "CC2", "USB_DP", "USB_DM", "PWM", "GATE"), start=1):
        electrical_type = "ground" if label == "GND" else ("power" if label in {"VDD", "VIN", "VOUT"} else "signal")
        default_terminals.append({
            "physical_pin_number": str(index),
            "pin_name": label,
            "alternate_functions": [label],
            "logical_roles": [label],
            "electrical_type": electrical_type,
            "direction": "bidirectional",
            "status": "document_supported",
            "authority": "manufacturer_datasheet",
            "evidence_id": evidence_ids[0] if evidence_ids else f"evidence:{component_id}",
        })
    component = {
        "id": component_id,
        "name": name,
        "type": kind,
        "implementation_class": implementation_class,
        "manufacturer": extra.pop("manufacturer", "Example Semiconductor"),
        "mpn": extra.pop("mpn", f"{component_id.upper()}-001"),
        "datasheet_url": extra.pop("datasheet_url", f"https://manufacturer.example/{component_id}.pdf"),
        "evidence_ids": evidence_ids,
        "verified_physical_terminals": extra.pop("verified_physical_terminals", default_terminals),
    }
    component.update(extra)
    return component


def _fact(component_id, key, value, unit="", authority="datasheet_requirement", evidence_id=None, **metadata):
    return {
        "id": f"fact:{component_id}:{key}",
        "component_id": component_id,
        "fact_key": key,
        "value": value,
        "unit": unit,
        "status": "document_supported",
        "evidence_id": evidence_id or f"evidence:{component_id}",
        "source_authority": authority,
        "metadata": metadata,
    }


def _components(result, key=None):
    values = result["circuit_components"]
    if key is None:
        return values
    return [item for item in values if item.get("metadata", {}).get("requirement_key") == key]


def _blocks(result, kind):
    return [item for item in result["circuit_blocks"] if item["kind"] == kind]


def _codes(result):
    return {item["code"] for item in result["findings"]}


def test_bare_mcu_without_authoritative_support_basis_does_not_invent_decoupling():
    result = build_electrical_design_revision({
        "project_id": "mcu-decoupling",
        "components": [_part_component("mcu", "Application Microcontroller", "microcontroller")],
        "connections": [],
    })

    assert _blocks(result, "MCU_CORE")
    assert _blocks(result, "MCU_POWER")
    # A generic support part must not be invented merely because the role looks
    # like an IC.  It becomes materializable once manufacturer evidence names
    # the requirement or the selected part has a complete proof plus
    # authoritative supply and return terminals.
    assert not _components(result, "local_decoupling")
    assert result["support_synthesis_status"] == "support_resolved"


def test_i2c_bus_requires_two_pullups_without_verified_integrated_pullups():
    result = build_electrical_design_revision({
        "project_id": "i2c",
        "components": [
            _part_component("controller", "Controller MCU", "microcontroller"),
            _part_component("sensor", "Bare digital sensor", "sensor"),
        ],
        "connections": [{
            "id": "i2c-link",
            "from_component_id": "controller",
            "to_component_id": "sensor",
            "protocol": "I2C",
            "source_signal_role": "SDA",
            "target_signal_role": "SDA",
        }],
    })

    assert _blocks(result, "I2C_BUS")
    assert len(_components(result, "i2c_sda_pullup")) == 1
    assert len(_components(result, "i2c_scl_pullup")) == 1


def test_can_bus_creates_explicit_termination_support_contract():
    result = build_electrical_design_revision({
        "project_id": "can",
        "components": [
            _part_component("can_a", "CAN transceiver A", "transceiver"),
            _part_component("can_b", "CAN transceiver B", "transceiver"),
        ],
        "connections": [{
            "id": "can-bus",
            "from_component_id": "can_a",
            "to_component_id": "can_b",
            "protocol": "CAN",
            "source_signal_role": "CANH",
            "target_signal_role": "CANH",
        }],
    })

    terminations = _components(result, "can_termination")
    assert len(terminations) == 1
    assert terminations[0]["kind"] == "resistor"
    assert terminations[0]["value"] == 120.0
    assert terminations[0]["value_status"] == "proposed"
    assert terminations[0]["metadata"]["bus_end_assignment_required"] is True


def test_relay_or_solenoid_requires_flyback_when_no_integrated_clamp_is_evidenced():
    result = build_electrical_design_revision({
        "project_id": "relay",
        "components": [_part_component("coil", "24 V solenoid coil", "solenoid", implementation_class="external_device")],
        "connections": [],
    })

    flyback = _components(result, "flyback_diode")
    assert len(flyback) == 1
    assert flyback[0]["kind"] == "flyback_diode"
    assert "inductive" in flyback[0]["reason_required"].lower()
    assert flyback[0]["connection_requirements"]


def test_regulator_requires_input_and_output_capacitors_without_guessing_values():
    result = build_electrical_design_revision({
        "project_id": "regulator",
        "components": [_part_component("reg", "Adjustable LDO regulator", "regulator")],
        "connections": [],
    })

    cin = _components(result, "regulator_input_capacitor")[0]
    cout = _components(result, "regulator_output_capacitor")[0]
    assert cin["value"] is None and cout["value"] is None
    assert cin["value_status"] == "unresolved"
    assert cout["value_status"] == "unresolved"
    assert "SUPPORT.VALUE_UNRESOLVED" in _codes(result)


def test_mosfet_switch_gets_gate_default_bias_when_no_driver_guarantees_state():
    result = build_electrical_design_revision({
        "project_id": "mosfet",
        "components": [_part_component("q1", "N-channel MOSFET switch", "mosfet", implementation_class="discrete_component")],
        "connections": [],
    })

    bias = _components(result, "mosfet_gate_pulldown")
    assert len(bias) == 1
    assert bias[0]["kind"] == "resistor"
    assert bias[0]["value_status"] == "proposed"
    assert "gate" in bias[0]["role"].lower()


def test_external_connector_gets_connector_side_esd_component():
    connector = _part_component(
        "j1",
        "External sensor connector",
        "connector",
        implementation_class="connector",
        external_connector=True,
    )
    result = build_electrical_design_revision({"project_id": "connector", "components": [connector], "connections": []})

    esd = _components(result, "connector_esd")
    assert len(esd) == 1
    assert "connector" in esd[0]["placement_constraint"].lower()
    assert esd[0]["connection_requirements"]


def test_targeted_circuit_block_regeneration_preserves_unaffected_blocks():
    components = [
        _part_component("mcu", "Application Microcontroller", "microcontroller"),
        _part_component("reg", "Fixed regulator", "regulator"),
    ]
    result = build_electrical_design_revision({
        "project_id": "targeted-support-repair",
        "components": components,
        "connections": [],
    })
    target_block = _blocks(result, "REGULATOR")[0]
    target_id = target_block["id"]
    unaffected = next(item for item in result["circuit_blocks"] if item["id"] != target_id)
    unaffected_id = unaffected["id"]

    broken = deepcopy(result)
    for block in broken["circuit_blocks"]:
        if block["id"] == unaffected_id:
            block.setdefault("metadata", {})["targeted_repair_sentinel"] = "preserve-me"
    target_component = next(
        item for item in broken["circuit_components"]
        if item.get("circuit_block_id") == target_id
    )
    target_component["connection_requirements"] = []
    target_component["connectivity_status"] = "disconnected"
    broken["findings"] = validate_support_circuits(broken)
    assert any(
        item["code"] == "SUPPORT.DISCONNECTED_COMPONENT"
        for item in broken["findings"]
    )
    assert any(
        root["circuit_block_id"] == target_id
        for root in unresolved_roots(broken)
        if root["code"] == "SUPPORT.DISCONNECTED_COMPONENT"
    )

    repaired = regenerate_affected_circuit_blocks(
        broken,
        components=components,
        affected_circuit_block_ids=[target_id],
    )

    preserved = next(item for item in repaired["circuit_blocks"] if item["id"] == unaffected_id)
    assert preserved["metadata"]["targeted_repair_sentinel"] == "preserve-me"
    repaired_target_components = [
        item for item in repaired["circuit_components"]
        if item.get("circuit_block_id") == target_id
    ]
    assert repaired_target_components
    assert all(item.get("connection_requirements") for item in repaired_target_components)
    repaired_target_ids = {item["id"] for item in repaired_target_components}
    assert not any(
        item["code"] == "SUPPORT.DISCONNECTED_COMPONENT"
        and item.get("subject_id") in repaired_target_ids
        for item in validate_support_circuits(repaired)
    )


def test_required_support_part_removed_after_synthesis_is_a_deterministic_blocker():
    result = build_electrical_design_revision({
        "project_id": "missing-support",
        "components": [_part_component("mcu", "MCU", "microcontroller")],
        "datasheet_facts": [_fact("mcu", "local_decoupling", 0.1, "uF")],
        "connections": [],
    })
    broken = deepcopy(result)
    missing = _components(broken, "local_decoupling")[0]["id"]
    broken["circuit_components"] = [item for item in broken["circuit_components"] if item["id"] != missing]

    findings = validate_support_circuits(broken)
    assert any(item["code"] == "SUPPORT.MISSING_COMPONENT" and item["severity"] == "blocker" for item in findings)


def test_support_part_present_but_disconnected_is_a_blocker():
    result = build_electrical_design_revision({
        "project_id": "disconnected-support",
        "components": [_part_component("mcu", "MCU", "microcontroller")],
        "datasheet_facts": [_fact("mcu", "local_decoupling", 0.1, "uF")],
        "connections": [],
    })
    broken = deepcopy(result)
    component = _components(broken, "local_decoupling")[0]
    component["connection_requirements"] = []
    component["connectivity_status"] = "disconnected"

    findings = validate_support_circuits(broken)
    assert any(item["code"] == "SUPPORT.DISCONNECTED_COMPONENT" and item["subject_id"] == component["id"] for item in findings)


def test_evidence_backed_value_wins_over_generic_decoupling_default():
    result = build_electrical_design_revision({
        "project_id": "evidence-wins",
        "components": [_part_component("mcu", "MCU", "microcontroller")],
        "datasheet_facts": [
            _fact("mcu", "local_decoupling", 1.0, "uF", authority="datasheet_requirement"),
            _fact("mcu", "local_decoupling", 2.2, "uF", authority="manufacturer_reference", evidence_id="ref:circuit"),
        ],
        "connections": [],
    })

    cap = _components(result, "local_decoupling")[0]
    assert cap["value"] == 2.2
    assert cap["unit"] == "uF"
    assert cap["authority"] == "manufacturer_reference"
    assert cap["value_status"] == "document_supported"
    assert "ref:circuit" in cap["evidence_ids"]


def test_unresolved_datasheet_requirement_does_not_become_falsely_verified():
    result = build_electrical_design_revision({
        "project_id": "unknown-value",
        "components": [_part_component("reg", "LDO regulator", "regulator")],
        "datasheet_facts": [_fact("reg", "regulator_input_capacitor", None, "uF")],
        "connections": [],
    })

    cin = _components(result, "regulator_input_capacitor")[0]
    assert cin["value"] is None
    assert cin["value_status"] == "unresolved"
    assert cin["authority"] == "datasheet_requirement"
    assert any(item["code"] == "SUPPORT.VALUE_UNRESOLVED" and item["subject_id"] == cin["id"] for item in result["findings"])


def test_provider_required_support_statement_becomes_traceable_datasheet_fact_and_component():
    component = _part_component("mcu", "MCU", "microcontroller")
    component["part_selection"] = {
        "manufacturer": component["manufacturer"],
        "mpn": component["mpn"],
        "datasheet_url": component["datasheet_url"],
        "selection_status": "document_supported",
        "evidence_ids": ["evidence:mcu"],
        "evidence": {
            "document_hash": "abc123",
            "required_support": [{"statement": "Place a 10 uF minimum decoupling capacitor near VDD", "page": 12}],
        },
    }
    result = build_electrical_design_revision({"project_id": "provider-evidence", "components": [component], "connections": []})

    facts = [item for item in result["datasheet_facts"] if item["component_id"] == "mcu"]
    assert facts and facts[0]["source_reference"]["page"] == 12
    cap = _components(result, "local_decoupling")[0]
    assert cap["value"] == 10.0
    assert cap["unit"] == "uF"
    # The datasheet proves the 10 uF effective minimum, but nominal part
    # selection still requires derating/tolerance information, so it remains
    # provisional rather than falsely verified.
    assert cap["value_status"] == "proposed"
    assert cap["metadata"]["derating_selection_required"] is True
    assert "evidence:mcu" in cap["evidence_ids"]


def test_support_components_have_stable_selected_part_and_circuit_terminal_records_for_next_stage():
    result = build_electrical_design_revision({
        "project_id": "canonical-records",
        "components": [_part_component("mcu", "MCU", "microcontroller")],
        "datasheet_facts": [_fact("mcu", "local_decoupling", 0.1, "uF")],
        "connections": [],
    })
    support = _components(result, "local_decoupling")[0]
    part = next(item for item in result["selected_parts"] if item["id"] == support["selected_part_id"])
    terminal_ids = set(support["circuit_terminal_ids"])
    terminals = [item for item in result["circuit_terminals"] if item["id"] in terminal_ids]

    assert part["component_id"] == support["id"]
    assert part["manufacturer"] == "" and part["mpn"] == ""
    assert support["physical_terminal_ids"] == []
    assert len(terminals) == 2
    assert all(item["physical_terminal_status"] == "unresolved" for item in terminals)
    assert all(item["physical_terminal_id"] == "" for item in terminals)
    assert not any(item.get("component_id") == support["id"] for item in result["physical_terminals"])


def test_rs485_termination_and_documented_failsafe_bias_are_synthesized():
    result = build_electrical_design_revision({
        "project_id": "rs485",
        "components": [
            _part_component("a", "RS-485 transceiver A", "transceiver"),
            _part_component("b", "RS-485 transceiver B", "transceiver"),
        ],
        "datasheet_facts": [
            _fact("a", "rs485_bias_required", True),
            _fact("a", "rs485_bias_resistance", 680.0, "ohm"),
        ],
        "connections": [{
            "id": "rs485-bus",
            "from_component_id": "a",
            "to_component_id": "b",
            "protocol": "RS-485",
            "source_signal_role": "A",
            "target_signal_role": "A",
        }],
    })
    assert _components(result, "rs485_termination")
    assert _components(result, "rs485_bias_pullup")[0]["value"] == 680.0
    assert _components(result, "rs485_bias_pulldown")[0]["value_status"] == "document_supported"


def test_usb_c_sink_gets_two_provisional_cc_resistors_without_claiming_verified_value():
    result = build_electrical_design_revision({
        "project_id": "usb-c",
        "components": [
            _part_component("mcu", "USB device MCU", "microcontroller"),
            _part_component("j1", "USB-C receptacle", "connector", implementation_class="connector", external_connector=True),
        ],
        "connections": [{
            "id": "usb-c-link",
            "from_component_id": "mcu",
            "to_component_id": "j1",
            "protocol": "USB-C",
            "source_signal_role": "USB_DP",
            "target_signal_role": "USB_DP",
            "metadata": {"connector_type": "USB-C", "power_role": "sink"},
        }],
    })
    cc1 = _components(result, "usb_c_cc1")[0]
    cc2 = _components(result, "usb_c_cc2")[0]
    assert cc1["value"] == 5.1 and cc2["value"] == 5.1
    assert cc1["unit"] == "kohm"
    assert cc1["value_status"] == "proposed"
    assert cc1["authority"] == "generic_engineering_rule"


def test_regulator_feedback_can_use_deterministic_calculation_from_documented_limits():
    result = build_electrical_design_revision({
        "project_id": "feedback",
        "components": [_part_component("reg", "Adjustable regulator", "regulator")],
        "datasheet_facts": [
            _fact("reg", "adjustable_output", True),
            _fact("reg", "feedback_reference_voltage", 1.25, "V"),
            _fact("reg", "output_voltage_target", 5.0, "V"),
            _fact("reg", "feedback_bottom_resistance", 10.0, "kohm"),
        ],
        "connections": [],
    })
    top = _components(result, "regulator_feedback_top")[0]
    assert top["authority"] == "deterministic_calculation"
    assert top["value_status"] == "deterministically_verified"
    assert top["value"] == 33.0
    assert top["calculation_ids"]
    assert any(item["kind"] == "regulator_feedback_resistor" for item in result["calculation_records"])


def test_analog_rc_filter_calculates_missing_component_when_inputs_are_documented():
    result = build_electrical_design_revision({
        "project_id": "analog-filter",
        "components": [_part_component("adc", "Precision ADC", "adc")],
        "datasheet_facts": [
            _fact("adc", "rc_filter_required", True),
            _fact("adc", "rc_cutoff_frequency", 1.0, "kHz"),
            _fact("adc", "rc_filter_resistance", 1.0, "kohm"),
        ],
        "connections": [],
    })
    capacitor = _components(result, "rc_filter_capacitor")[0]
    assert capacitor["authority"] == "deterministic_calculation"
    assert capacitor["value_status"] == "deterministically_verified"
    assert capacitor["unit"] == "nF"
    assert capacitor["calculation_ids"]


def test_prebuilt_sensor_module_does_not_receive_bare_ic_internal_decoupling_block():
    result = build_electrical_design_revision({
        "project_id": "module-boundary",
        "components": [_part_component("sensor", "Commercial sensor breakout module", "sensor", implementation_class="prebuilt_module")],
        "connections": [],
    })
    assert not _blocks(result, "IC_POWER")
    assert not _components(result, "local_decoupling")
    assert _blocks(result, "SENSOR_INTERFACE")


def test_support_components_contribute_to_electrical_readiness_obligations():
    result = build_electrical_design_revision({
        "project_id": "readiness-support",
        "components": [_part_component("mcu", "MCU", "microcontroller")],
        "datasheet_facts": [_fact("mcu", "local_decoupling", 0.1, "uF")],
        "connections": [],
    })
    kinds = {item["kind"] for item in result["electrical_requirements"]}
    assert "support_component_value" in kinds
    assert "support_component_connectivity" in kinds
    assert "support_component_semantic_netlist" in kinds
    assert result["readiness_report"]["open_obligations"] > 0


def test_support_synthesis_does_not_claim_final_wiring_before_semantic_netlist_binding():
    result = build_electrical_design_revision({
        "project_id": "support-netlist-boundary",
        "components": [_part_component("reg", "Fixed regulator", "regulator")],
        "datasheet_facts": [
            _fact("reg", "local_decoupling", 0.1, "uF"),
            _fact("reg", "input_capacitance", 10.0, "uF"),
            _fact("reg", "output_capacitance", 10.0, "uF"),
        ],
        "connections": [],
    })
    # Isolate this task's gate from primary-terminal resolution: even if the
    # preceding physical-terminal stage were ready, support components still
    # need canonical SemanticNet bindings before final schematic wiring.
    result["wiring_ready"] = True
    result = synthesize_circuit_blocks(result, components=[_part_component("reg", "Fixed regulator", "regulator")])
    assert result["support_synthesis_status"] == "support_resolved"
    assert result["support_ready"] is True
    assert result["support_netlist_ready"] is False
    assert result["wiring_ready"] is False
    assert result["support_synthesis_summary"]["semantic_netlist_pending_component_ids"]
    kinds = {item["kind"] for item in result["electrical_requirements"]}
    assert "support_component_semantic_netlist" in kinds
