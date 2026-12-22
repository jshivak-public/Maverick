from __future__ import annotations

from copy import deepcopy

from electrical_design.analysis import analyze_electrical_design
from electrical_design.units import parse_quantity, UnitError


def _trace(component_id: str) -> dict:
    return {"architecture_revision_id": "arch:erc:1", "architecture_component_ids": [component_id], "architecture_interface_ids": [], "requirement_ids": [], "evidence_ids": [f"ev:{component_id}"]}


def _part(component_id: str, part_type: str = "ic") -> dict:
    return {
        "id": f"part:{component_id}", "component_id": component_id,
        "manufacturer": "Fixture Devices", "mpn": f"FX-{component_id.upper()}",
        "part_type": part_type, "implementation_level": "bare_ic" if part_type == "ic" else "external_device",
        "selection_status": "document_supported", "evidence_ids": [f"ev:{component_id}"],
        "traceability": _trace(component_id),
    }


def _terminal(component_id: str, name: str, pin: str, *, vmax: float | None = None) -> dict:
    term = {
        "id": f"term:{component_id}:{name}", "component_id": component_id, "part_id": f"part:{component_id}",
        "terminal": name, "physical_pin_number": pin, "pin_name": name,
        "status": "document_supported", "evidence_id": f"ev:{component_id}", "evidence_ids": [f"ev:{component_id}"],
        "source": {"kind": "manufacturer_datasheet"}, "direction": "bidirectional", "electrical_type": "signal",
        "recommended_operating_range": {}, "absolute_max": {}, "traceability": _trace(component_id),
    }
    if vmax is not None:
        term["recommended_operating_range"] = {"voltage_max": vmax, "unit": "V"}
    return term


def _endpoint(component_id: str, name: str, pin: str) -> dict:
    return {
        "part_id": f"part:{component_id}", "component_id": component_id,
        "physical_terminal_id": f"term:{component_id}:{name}", "physical_pin_number": pin,
        "pin_name": name, "physical_terminal_status": "document_supported", "resolved": True,
        "evidence_ids": [f"ev:{component_id}"],
    }


def _net(net_id: str, net_class: str, signal_type: str, endpoints: list[dict], *, voltage_domain: str = "", interface_ids: list[str] | None = None) -> dict:
    return {
        "id": net_id, "name": net_id, "net_class": net_class, "signal_type": signal_type,
        "voltage_domain": voltage_domain, "endpoints": endpoints, "architecture_interface_ids": list(interface_ids or []),
        "realization_status": "resolved", "physical_net_id": net_id,
    }


def _fact(component_id: str, key: str, value, unit: str = "") -> dict:
    return {
        "id": f"fact:{component_id}:{key}", "component_id": component_id, "fact_key": key,
        "value": value, "unit": unit, "status": "document_supported", "evidence_id": f"ev:{component_id}",
        "source_authority": "datasheet_requirement", "traceability": _trace(component_id),
    }


def _base() -> dict:
    parts = [_part("source", "power_source"), _part("load", "module")]
    terms = [
        _terminal("source", "VOUT", "1", vmax=6.0), _terminal("source", "GND", "2"),
        _terminal("load", "VCC", "1", vmax=5.5), _terminal("load", "GND", "2"),
    ]
    return {
        "architecture_revision_id": "arch:erc:1",
        "parts_ready": True,
        "terminal_wiring_ready": True,
        "terminal_resolution_status": "terminals_resolved",
        "support_ready": True,
        "support_synthesis_status": "support_resolved",
        "semantic_netlist_ready": True,
        "semantic_netlist_status": "netlist_resolved",
        "wiring_ready": True,
        "selected_parts": parts,
        "physical_terminals": terms,
        "implementation_roles": [
            {"component_id": "source", "implementation_class": "external_device"},
            {"component_id": "load", "implementation_class": "board_module"},
        ],
        "interface_intents": [], "circuit_blocks": [], "circuit_components": [], "circuit_terminals": [],
        "semantic_nets": [
            _net("net:5v", "POWER", "power", [_endpoint("source", "VOUT", "1"), _endpoint("load", "VCC", "1")], voltage_domain="5V"),
            _net("net:gnd", "GND", "return", [_endpoint("source", "GND", "2"), _endpoint("load", "GND", "2")]),
        ],
        "datasheet_facts": [
            _fact("source", "source_continuous_current_capacity", 2.0, "A"),
            _fact("load", "current_draw", 1.0, "A"),
        ],
        "calculation_records": [], "findings": [],
    }


def _codes(result: dict) -> set[str]:
    return {item["code"] for item in result["findings"]}


def _gate(result: dict, name: str) -> dict:
    return next(item for item in result["deterministic_gates"] if item["gate_id"] == name)


def test_unit_parser_rejects_dimension_mismatch():
    assert abs(parse_quantity(3300, "mV", expected_dimension="voltage").value - 3.3) < 1e-12
    try:
        parse_quantity(5, "A", expected_dimension="voltage")
    except UnitError:
        pass
    else:
        raise AssertionError("dimension mismatch must be rejected")


def test_overvoltage_is_deterministic_blocker():
    design = _base()
    next(item for item in design["physical_terminals"] if item["id"] == "term:load:VCC")["recommended_operating_range"] = {"voltage_max": 3.6, "unit": "V"}
    result = analyze_electrical_design(design)
    assert "ERC.OVERVOLTAGE" in _codes(result)
    assert _gate(result, "power_gate")["status"] == "fail"


def test_insufficient_current_capacity_blocks():
    design = _base()
    next(item for item in design["datasheet_facts"] if item["fact_key"] == "current_draw")["value"] = 3.0
    result = analyze_electrical_design(design)
    assert "ERC.INSUFFICIENT_CURRENT_CAPACITY" in _codes(result)


def test_regulator_dropout_blocks():
    design = _base()
    design["datasheet_facts"] += [
        _fact("load", "input_voltage", 5.0, "V"), _fact("load", "output_voltage", 4.8, "V"), _fact("load", "dropout_voltage", 0.35, "V"),
    ]
    result = analyze_electrical_design(design)
    assert "ERC.REGULATOR_DROPOUT" in _codes(result)


def test_resistor_under_rated_blocks():
    design = _base()
    design["datasheet_facts"] += [
        _fact("r1", "resistance", 100, "ohm"), _fact("r1", "applied_voltage", 10, "V"), _fact("r1", "power_rating", 0.25, "W"),
    ]
    result = analyze_electrical_design(design)
    assert "ERC.RESISTOR_UNDERRATED" in _codes(result)
    calc = next(item for item in result["calculation_records"] if item.get("rule_id") == "ERC.RESISTOR.POWER")
    assert calc["calculation_id"] and calc["typed_inputs"] and calc["margin"] and calc["overridable"] is False


def test_capacitor_under_rated_blocks():
    design = _base()
    design["datasheet_facts"] += [_fact("c1", "capacitor_voltage_rating", 6.3, "V"), _fact("c1", "capacitor_applied_voltage", 12, "V")]
    result = analyze_electrical_design(design)
    assert "ERC.CAPACITOR_UNDERRATED" in _codes(result)


def test_5v_output_into_3v3_input_blocks():
    design = _base()
    design["selected_parts"] += [_part("mcu"), _part("sensor")]
    design["physical_terminals"] += [_terminal("mcu", "TX", "3", vmax=5.5), _terminal("sensor", "RX", "4", vmax=3.6)]
    design["interface_intents"] = [{
        "id": "intent:uart", "architecture_interface_id": "uart", "protocol": "UART",
        "source": {"component_id": "mcu", "logical_role": "UART_TX", "direction": "output", "voltage_domain": "5V", "physical_terminal_id": "term:mcu:TX", "evidence_id": "ev:mcu"},
        "target": {"component_id": "sensor", "logical_role": "UART_RX", "direction": "input", "voltage_domain": "3.3V", "physical_terminal_id": "term:sensor:RX", "evidence_id": "ev:sensor"},
    }]
    result = analyze_electrical_design(design)
    assert "ERC.LOGIC_OVERVOLTAGE" in _codes(result)
    assert _gate(result, "logic_gate")["status"] == "fail"


def test_open_drain_bus_without_pullup_blocks():
    design = _base()
    design["interface_intents"] = [{
        "id": "intent:i2c", "architecture_interface_id": "i2c", "protocol": "I2C",
        "source": {"component_id": "load", "logical_role": "SDA", "direction": "bidirectional", "voltage_domain": "3.3V"},
        "target": {"component_id": "source", "logical_role": "SDA", "direction": "bidirectional", "voltage_domain": "3.3V"},
    }]
    result = analyze_electrical_design(design)
    assert "ERC.OPEN_DRAIN_PULLUP_MISSING" in _codes(result)


def test_bad_i2c_pullup_is_rejected_from_calculated_bounds():
    design = _base()
    design["interface_intents"] = [{
        "id": "intent:i2c", "architecture_interface_id": "i2c", "protocol": "I2C",
        "source": {"component_id": "load", "logical_role": "SDA", "direction": "bidirectional", "voltage_domain": "3.3V"},
        "target": {"component_id": "source", "logical_role": "SDA", "direction": "bidirectional", "voltage_domain": "3.3V"},
    }]
    design["circuit_blocks"] = [{"id": "block:i2c", "architecture_interface_ids": ["i2c"]}]
    design["circuit_components"] = [{"id": "pull:sda", "circuit_block_id": "block:i2c", "role": "SDA pull-up", "value": 4.7, "unit": "kohm", "evidence_ids": ["ev:pull"]}]
    design["datasheet_facts"] += [
        _fact("load", "i2c_bus_capacitance", 100, "pF"), _fact("load", "i2c_rise_time_target", 300, "ns"),
        _fact("load", "i2c_sink_current", 3, "mA"), _fact("load", "i2c_vol_max", 0.4, "V"), _fact("load", "i2c_bus_voltage", 3.3, "V"),
    ]
    result = analyze_electrical_design(design)
    assert "ERC.I2C_PULLUP_OUT_OF_RANGE" in _codes(result)
    bound = next(item for item in result["calculation_records"] if item.get("rule_id") == "ERC.I2C.PULLUP_BOUNDS")
    assert bound["limit"]["min_ohm"] < bound["limit"]["max_ohm"]


def test_missing_flyback_blocks_inductive_load():
    design = _base()
    design["datasheet_facts"].append(_fact("load", "inductive_load", True, ""))
    result = analyze_electrical_design(design)
    assert "ERC.FLYBACK_MISSING" in _codes(result)


def test_insufficient_motor_driver_current_blocks():
    design = _base()
    design["selected_parts"] += [_part("driver"), _part("motor", "external_device")]
    design["datasheet_facts"] += [_fact("driver", "driver_continuous_current", 2, "A"), _fact("motor", "motor_stall_current", 5, "A")]
    design["interface_intents"] = [{
        "id": "intent:motor", "architecture_interface_id": "motor", "protocol": "PWM",
        "source": {"component_id": "driver", "logical_role": "MOTOR_OUT", "direction": "output"},
        "target": {"component_id": "motor", "logical_role": "MOTOR_IN", "direction": "input"},
    }]
    result = analyze_electrical_design(design)
    assert "ERC.MOTOR_DRIVER_CURRENT" in _codes(result)


def test_missing_return_blocks():
    design = _base()
    design["semantic_nets"][1]["endpoints"] = [_endpoint("source", "GND", "2")]
    result = analyze_electrical_design(design)
    assert "ERC.MISSING_RETURN" in _codes(result)


def test_connector_rating_too_low_blocks():
    design = _base()
    design["datasheet_facts"] += [_fact("j1", "required_current", 4, "A"), _fact("j1", "connector_current_rating", 2, "A")]
    result = analyze_electrical_design(design)
    assert "ERC.CONNECTOR_CURRENT_RATING" in _codes(result)


def test_valid_circuit_passes_all_deterministic_gates_and_is_complete_reviewable():
    result = analyze_electrical_design(_base())
    assert result["complete_reviewable"] is True
    assert result["erc_status"] == "complete_reviewable"
    assert all(item["status"] == "pass" and item["overridable"] is False for item in result["deterministic_gates"])
    assert not any(item["severity"] == "blocker" and item["code"].startswith("ERC.") for item in result["findings"])
