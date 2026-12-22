"""Reviewed deterministic fixtures for final schematic review regression tests.

These fixtures are intentionally generic and small. They exercise the canonical
Electrical Realization contracts without relying on rendered geometry or model
arithmetic.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any


def _trace(component_id: str) -> dict[str, Any]:
    return {
        "architecture_revision_id": "arch:review:1",
        "architecture_component_ids": [component_id],
        "architecture_interface_ids": [],
        "requirement_ids": [],
        "evidence_ids": [f"ev:{component_id}"],
    }


def _part(component_id: str, implementation_level: str = "board_module", part_type: str = "module") -> dict[str, Any]:
    return {
        "id": f"part:{component_id}",
        "component_id": component_id,
        "manufacturer": "Reviewed Fixture Devices",
        "mpn": f"RFD-{component_id.upper()}",
        "part_type": part_type,
        "implementation_level": implementation_level,
        "selection_status": "document_supported",
        "datasheet_url": f"https://manufacturer.example/{component_id}.pdf",
        "datasheet_revision": "revA",
        "evidence_ids": [f"ev:{component_id}"],
        "hard_constraint_pass": True,
        "traceability": _trace(component_id),
    }


def _role(component_id: str, implementation_class: str) -> dict[str, Any]:
    return {
        "component_id": component_id,
        "implementation_class": implementation_class,
        "included_in_electrical_realization": True,
    }


def _terminal(component_id: str, name: str, pin: str, *, vmax: float | None = None, direction: str = "bidirectional", electrical_type: str = "signal") -> dict[str, Any]:
    item = {
        "id": f"term:{component_id}:{name}",
        "component_id": component_id,
        "part_id": f"part:{component_id}",
        "terminal": name,
        "physical_pin_number": pin,
        "pin_name": name,
        "status": "document_supported",
        "evidence_id": f"ev:{component_id}",
        "evidence_ids": [f"ev:{component_id}"],
        "source": {"kind": "manufacturer_datasheet"},
        "direction": direction,
        "electrical_type": electrical_type,
        "recommended_operating_range": {},
        "absolute_max": {},
        "required": electrical_type in {"power", "power_in", "ground", "return"},
        "traceability": _trace(component_id),
    }
    if vmax is not None:
        item["recommended_operating_range"] = {"voltage_max": vmax, "unit": "V"}
    return item


def _endpoint(component_id: str, name: str, pin: str) -> dict[str, Any]:
    return {
        "part_id": f"part:{component_id}",
        "component_id": component_id,
        "physical_terminal_id": f"term:{component_id}:{name}",
        "physical_pin_number": pin,
        "pin_name": name,
        "physical_terminal_status": "document_supported",
        "resolved": True,
        "evidence_ids": [f"ev:{component_id}"],
    }


def _net(net_id: str, net_class: str, signal_type: str, endpoints: list[dict[str, Any]], *, voltage_domain: str = "", interface_ids: list[str] | None = None) -> dict[str, Any]:
    return {
        "id": net_id,
        "name": net_id,
        "net_class": net_class,
        "signal_type": signal_type,
        "voltage_domain": voltage_domain,
        "endpoints": endpoints,
        "architecture_interface_ids": list(interface_ids or []),
        "realization_status": "resolved",
        "physical_net_id": net_id,
    }


def _fact(component_id: str, key: str, value: Any, unit: str = "") -> dict[str, Any]:
    return {
        "id": f"fact:{component_id}:{key}",
        "component_id": component_id,
        "fact_key": key,
        "value": value,
        "unit": unit,
        "status": "document_supported",
        "evidence_id": f"ev:{component_id}",
        "source_authority": "datasheet_requirement",
        "traceability": _trace(component_id),
    }


def _base(name: str, *, load_level: str = "board_module", load_type: str = "module", rail: str = "5V") -> dict[str, Any]:
    voltage = 5.0 if rail == "5V" else 3.3
    return {
        "fixture_name": name,
        "architecture_revision_id": "arch:review:1",
        "electrical_design_revision_id": f"electrical:{name}:1",
        "parts_ready": True,
        "terminal_wiring_ready": True,
        "terminal_resolution_status": "terminals_resolved",
        "support_ready": True,
        "support_synthesis_status": "support_resolved",
        "semantic_netlist_ready": True,
        "semantic_netlist_status": "netlist_resolved",
        "wiring_ready": True,
        "selected_parts": [_part("source", "external_device", "power_source"), _part("load", load_level, load_type)],
        "physical_terminals": [
            _terminal("source", "VOUT", "1", vmax=6.0, direction="output", electrical_type="power"),
            _terminal("source", "GND", "2", direction="none", electrical_type="ground"),
            _terminal("load", "VCC", "1", vmax=5.5 if voltage >= 5 else 3.6, direction="input", electrical_type="power_in"),
            _terminal("load", "GND", "2", direction="none", electrical_type="ground"),
        ],
        "implementation_roles": [_role("source", "external_device"), _role("load", load_level)],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "circuit_terminals": [],
        "semantic_nets": [
            _net(f"net:{rail.lower()}", "POWER", "power", [_endpoint("source", "VOUT", "1"), _endpoint("load", "VCC", "1")], voltage_domain=rail),
            _net("net:gnd", "GND", "return", [_endpoint("source", "GND", "2"), _endpoint("load", "GND", "2")]),
        ],
        "datasheet_facts": [_fact("source", "source_continuous_current_capacity", 2.0, "A"), _fact("load", "current_draw", 1.0, "A")],
        "calculation_records": [],
        "findings": [],
    }


def _support_component(component_id: str, block_id: str, key: str, role: str, value: float, unit: str) -> dict[str, Any]:
    return {
        "id": component_id,
        "circuit_block_id": block_id,
        "role": role,
        "value": value,
        "unit": unit,
        "value_status": "document_supported",
        "status": "resolved",
        "required": True,
        "provisional": False,
        "connectivity_status": "semantic_netlist_bound",
        "connection_requirements": [{"from": "A", "to": "B"}],
        "semantic_net_ids": ["net:gnd"],
        "evidence_ids": [f"ev:{component_id}"],
        "metadata": {"requirement_key": key, "value_required": True, "source_authority": "datasheet_requirement"},
    }


def _add_mcu_decoupling(design: dict[str, Any], owner: str = "load") -> None:
    block_id = f"block:{owner}:power"
    design["circuit_blocks"].append({
        "id": block_id,
        "kind": "MCU_POWER",
        "owner_component_id": owner,
        "metadata": {"expected_support": [{"requirement_key": "local_decoupling", "count": 1}]},
        "traceability": _trace(owner),
    })
    design["circuit_components"].append(_support_component(f"support:{owner}:decoupling", block_id, "local_decoupling", "local decoupling capacitor", 0.1, "uF"))


def stm32_bare_mcu_board() -> dict[str, Any]:
    design = _base("stm32_bare_mcu_board", load_level="bare_ic", load_type="ic", rail="3.3V")
    design["selected_parts"][1].update({"manufacturer": "STMicroelectronics", "mpn": "STM32F405RGT6"})
    _add_mcu_decoupling(design)
    return design


def esp32_module_system() -> dict[str, Any]:
    design = _base("esp32_module_system", load_level="prebuilt_module", load_type="module", rail="3.3V")
    design["selected_parts"][1].update({"manufacturer": "Espressif Systems", "mpn": "ESP32-WROOM-32E"})
    return design


def rp2040_bare_ic() -> dict[str, Any]:
    design = _base("rp2040_bare_ic", load_level="bare_ic", load_type="ic", rail="3.3V")
    design["selected_parts"][1].update({"manufacturer": "Raspberry Pi Ltd", "mpn": "RP2040"})
    _add_mcu_decoupling(design)
    return design


def i2c_mixed_voltage_sensor_node() -> dict[str, Any]:
    """3.3 V host to 1.8 V I2C sensor through an exact bidirectional shifter."""
    design = _base("i2c_mixed_voltage_sensor_node", rail="3.3V")
    design["selected_parts"].append({
        **_part("level_shifter", "board_module", "level_translator"),
        "manufacturer": "Reviewed Logic Devices",
        "mpn": "RLD-I2C-BIDIR-1",
    })
    design["implementation_roles"].append(_role("level_shifter", "board_module"))
    design["physical_terminals"] += [
        _terminal("source", "SDA", "3", vmax=3.6),
        _terminal("level_shifter", "SDA_A", "1", vmax=3.6),
        _terminal("level_shifter", "SDA_B", "2", vmax=1.9),
        _terminal("load", "SDA", "3", vmax=1.9),
    ]
    design["interface_intents"] = [
        {
            "id": "intent:i2c_3v3", "architecture_interface_id": "i2c_3v3", "protocol": "I2C",
            "source": {"component_id": "source", "logical_role": "SDA", "direction": "bidirectional", "voltage_domain": "3.3V"},
            "target": {"component_id": "level_shifter", "logical_role": "SDA_A", "direction": "bidirectional", "voltage_domain": "3.3V"},
        },
        {
            "id": "intent:i2c_1v8", "architecture_interface_id": "i2c_1v8", "protocol": "I2C",
            "source": {"component_id": "level_shifter", "logical_role": "SDA_B", "direction": "bidirectional", "voltage_domain": "1.8V"},
            "target": {"component_id": "load", "logical_role": "SDA", "direction": "bidirectional", "voltage_domain": "1.8V"},
        },
    ]
    design["semantic_nets"] += [
        _net("net:i2c_3v3", "SIGNAL", "open_drain", [_endpoint("source", "SDA", "3"), _endpoint("level_shifter", "SDA_A", "1")], voltage_domain="3.3V", interface_ids=["i2c_3v3"]),
        _net("net:i2c_1v8", "SIGNAL", "open_drain", [_endpoint("level_shifter", "SDA_B", "2"), _endpoint("load", "SDA", "3")], voltage_domain="1.8V", interface_ids=["i2c_1v8"]),
    ]
    for suffix, owner in (("3v3", "source"), ("1v8", "load")):
        block_id = f"block:i2c:{suffix}"
        interface_id = f"i2c_{suffix}"
        design["circuit_blocks"].append({
            "id": block_id, "kind": "I2C_BUS", "architecture_interface_ids": [interface_id],
            "metadata": {"expected_support": [{"requirement_key": "sda_pullup", "count": 1}]},
            "traceability": _trace(owner),
        })
        pullup = _support_component(f"support:i2c:{suffix}:sda_pullup", block_id, "sda_pullup", "SDA pull-up", 2.2, "kohm")
        pullup["semantic_net_ids"] = [f"net:i2c_{suffix}"]
        design["circuit_components"].append(pullup)
    design["datasheet_facts"] += [
        _fact("source", "i2c_bus_capacitance", 100, "pF"), _fact("source", "i2c_rise_time_target", 300, "ns"),
        _fact("source", "i2c_sink_current", 3, "mA"), _fact("source", "i2c_vol_max", 0.4, "V"), _fact("source", "i2c_bus_voltage", 3.3, "V"),
        _fact("load", "i2c_bus_capacitance", 100, "pF"), _fact("load", "i2c_rise_time_target", 300, "ns"),
        _fact("load", "i2c_sink_current", 3, "mA"), _fact("load", "i2c_vol_max", 0.4, "V"), _fact("load", "i2c_bus_voltage", 1.8, "V"),
    ]
    return design


def can_node() -> dict[str, Any]:
    design = _base("can_node", rail="5V")
    design["interface_intents"] = [{"id": "intent:can", "architecture_interface_id": "can", "protocol": "CAN", "source": {"component_id": "source"}, "target": {"component_id": "load"}}]
    design["semantic_nets"] += [
        _net("net:can_h", "SIGNAL", "differential", [], interface_ids=["can"]),
        _net("net:can_l", "SIGNAL", "differential", [], interface_ids=["can"]),
    ]
    design["circuit_blocks"].append({"id": "block:can", "kind": "CAN_INTERFACE", "architecture_interface_ids": ["can"], "metadata": {"expected_support": [{"requirement_key": "can_termination", "count": 1}]}, "traceability": _trace("load")})
    design["circuit_components"].append(_support_component("support:can:term", "block:can", "can_termination", "CAN termination resistor", 120, "ohm"))
    return design


def rs485_node() -> dict[str, Any]:
    design = _base("rs485_node", rail="5V")
    design["interface_intents"] = [{"id": "intent:rs485", "architecture_interface_id": "rs485", "protocol": "RS485", "source": {"component_id": "source"}, "target": {"component_id": "load"}}]
    design["semantic_nets"] += [
        _net("net:rs485_a", "SIGNAL", "differential", [], interface_ids=["rs485"]),
        _net("net:rs485_b", "SIGNAL", "differential", [], interface_ids=["rs485"]),
    ]
    design["circuit_blocks"].append({"id": "block:rs485", "kind": "RS485_INTERFACE", "architecture_interface_ids": ["rs485"], "metadata": {"expected_support": [{"requirement_key": "rs485_termination", "count": 1}]}, "traceability": _trace("load")})
    design["circuit_components"].append(_support_component("support:rs485:term", "block:rs485", "rs485_termination", "RS-485 termination resistor", 120, "ohm"))
    return design


def usb_c_device() -> dict[str, Any]:
    design = _base("usb_c_device", rail="5V")
    design["circuit_blocks"].append({"id": "block:usb", "kind": "USB_INTERFACE", "owner_component_id": "load", "metadata": {"expected_support": [{"requirement_key": "usb_cc", "count": 2}, {"requirement_key": "usb_esd", "count": 1}]}, "traceability": _trace("load")})
    design["circuit_components"] += [
        _support_component("support:usb:cc1", "block:usb", "usb_cc", "USB-C CC resistor", 5.1, "kohm"),
        _support_component("support:usb:cc2", "block:usb", "usb_cc", "USB-C CC resistor", 5.1, "kohm"),
        _support_component("support:usb:esd", "block:usb", "usb_esd", "connector-side ESD", 1, "ratio"),
    ]
    return design


def buck_regulator() -> dict[str, Any]:
    design = _base("buck_regulator", load_level="bare_ic", load_type="regulator", rail="5V")
    design["datasheet_facts"] += [_fact("load", "input_voltage", 12.0, "V"), _fact("load", "output_voltage", 5.0, "V"), _fact("load", "dropout_voltage", 0.5, "V")]
    return design


def battery_powered_sensor() -> dict[str, Any]:
    design = _base("battery_powered_sensor", rail="3.3V")
    design["selected_parts"][0].update({"manufacturer": "Reviewed Battery Co", "mpn": "BAT-1S"})
    return design


def brushed_motor_driver() -> dict[str, Any]:
    design = _base("brushed_motor_driver", rail="5V")
    design["selected_parts"] += [_part("motor", "external_device", "motor")]
    design["implementation_roles"] += [_role("motor", "external_device")]
    design["datasheet_facts"] += [_fact("load", "driver_continuous_current", 6.0, "A"), _fact("motor", "motor_stall_current", 4.0, "A")]
    design["interface_intents"] = [{"id": "intent:motor", "architecture_interface_id": "motor", "protocol": "PWM", "source": {"component_id": "load", "logical_role": "MOTOR_OUT", "direction": "output"}, "target": {"component_id": "motor", "logical_role": "MOTOR_IN", "direction": "input"}}]
    return design


def relay_solenoid_driver() -> dict[str, Any]:
    design = _base("relay_solenoid_driver", rail="5V")
    block = {"id": "block:load:relay", "kind": "RELAY_DRIVER", "owner_component_id": "load", "metadata": {"expected_support": [{"requirement_key": "flyback", "count": 1}]}, "traceability": _trace("load")}
    design["circuit_blocks"].append(block)
    design["circuit_components"].append(_support_component("support:load:flyback", block["id"], "flyback", "flyback diode", 1, "ratio"))
    design["datasheet_facts"].append(_fact("load", "inductive_load", True, ""))
    return design


def analog_adc_front_end() -> dict[str, Any]:
    design = _base("analog_adc_front_end", rail="3.3V")
    design["datasheet_facts"] += [
        _fact("load", "divider_input_voltage", 12.0, "V"), _fact("load", "divider_top_resistance", 27.0, "kohm"),
        _fact("load", "divider_bottom_resistance", 10.0, "kohm"), _fact("load", "adc_max_voltage", 3.3, "V"),
    ]
    return design


FIXTURE_BUILDERS = {
    "stm32_bare_mcu_board": stm32_bare_mcu_board,
    "esp32_module_system": esp32_module_system,
    "rp2040_bare_ic": rp2040_bare_ic,
    "i2c_mixed_voltage_sensor_node": i2c_mixed_voltage_sensor_node,
    "can_node": can_node,
    "rs485_node": rs485_node,
    "usb_c_device": usb_c_device,
    "buck_regulator": buck_regulator,
    "battery_powered_sensor": battery_powered_sensor,
    "brushed_motor_driver": brushed_motor_driver,
    "relay_solenoid_driver": relay_solenoid_driver,
    "analog_adc_front_end": analog_adc_front_end,
}


def reviewed_fixture(name: str) -> dict[str, Any]:
    return deepcopy(FIXTURE_BUILDERS[name]())


__all__ = ["FIXTURE_BUILDERS", "reviewed_fixture"]
