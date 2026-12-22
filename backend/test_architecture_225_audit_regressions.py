from architecture.electronic_engine import run_electronic_engine
from architecture.first_pass_defaults import apply_first_pass_engineering_defaults


def _iface(interface_id, component_id, pin, kind, direction, *, role="", protocol="", voltage=None):
    value = {
        "id": interface_id,
        "component_id": component_id,
        "owner_component_id": component_id,
        "name": pin,
        "pin": pin,
        "kind": kind,
        "interface_kind": kind,
        "direction": direction,
        "current_role": role or None,
        "protocol": protocol or None,
        "required": True,
    }
    if voltage is not None:
        value["voltage_domain"] = voltage
    return value


def _edge(edge_id, source, target, source_pin, target_pin, classification, *, source_interface="", target_interface="", label=""):
    return {
        "id": edge_id,
        "from": source,
        "to": target,
        "source_component_id": source,
        "target_component_id": target,
        "from_pin": source_pin,
        "to_pin": target_pin,
        "source_pin": source_pin,
        "target_pin": target_pin,
        "source_interface_id": source_interface,
        "target_interface_id": target_interface,
        "from_interface_id": source_interface,
        "to_interface_id": target_interface,
        "classification": classification,
        "connection_kind": classification,
        "kind": "resource",
        "wire_kind": "power",
        "label": label or edge_id,
        "net_id": label or edge_id,
    }


def test_malformed_charging_endpoint_ownership_is_rebound_to_declared_component():
    architecture = {
        "components": [
            {
                "id": "charging_dock",
                "label": "External charging dock AC boundary",
                "type": "External Interface",
                "charging_only": True,
                "support_only": True,
                "pins": ["AC_LINE_OUT", "AC_NEUTRAL_OUT"],
                "typed_interfaces": [
                    _iface("dock_line", "charging_dock", "AC_LINE_OUT", "power_source", "output", role="positive_output"),
                    _iface("dock_neutral", "charging_dock", "AC_NEUTRAL_OUT", "ground", "passive", role="return"),
                ],
            },
            {
                "id": "onboard_charger",
                "label": "Onboard LiFePO4 battery charger",
                "type": "Regulator",
                "charging_only": True,
                "pins": ["AC_LINE_IN", "AC_NEUTRAL_IN", "DC+", "DC-"],
                "typed_interfaces": [
                    _iface("charger_line", "onboard_charger", "AC_LINE_IN", "power_input", "input", role="positive_input"),
                    _iface("charger_neutral", "onboard_charger", "AC_NEUTRAL_IN", "ground", "passive", role="return"),
                ],
            },
        ],
        "connections": [
            # Reversed ownership reproduces the user-reported blocker.
            _edge(
                "charging_dock_to_onboard_charger_ac_line",
                "charging_dock",
                "onboard_charger",
                "AC_LINE_OUT",
                "AC_LINE_IN",
                "positive_power",
                source_interface="charger_line",
                target_interface="dock_line",
                label="CHARGER_AC_LINE",
            ),
            _edge(
                "charging_dock_to_onboard_charger_ac_neutral",
                "charging_dock",
                "onboard_charger",
                "AC_NEUTRAL_OUT",
                "AC_NEUTRAL_IN",
                "ground_return",
                label="CHARGER_AC_NEUTRAL",
            ),
        ],
        "materials": [],
    }
    result = run_electronic_engine(architecture)
    invalid = [issue for issue in result["issues"] if issue.get("rule_id") == "GRAPH.INVALID_INTERFACE_ENDPOINT"]
    assert not invalid
    all_edges = list(result["architecture"].get("connections") or []) + list(result["architecture"].get("support_connections") or [])
    edge = next(item for item in all_edges if item["id"] == "charging_dock_to_onboard_charger_ac_line")
    assert edge["source_interface_id"] == "dock_line"
    assert edge["target_interface_id"] == "charger_line"


def test_line_entry_target_never_selects_dock_or_external_boundary():
    architecture = {
        "components": [
            {
                "id": "charging_dock",
                "label": "Charging dock AC inlet and connector interface",
                "type": "External Interface",
                "support_only": True,
                "charging_only": True,
                "pins": ["AC_LINE_OUT", "AC_NEUTRAL_OUT"],
            },
            {
                "id": "onboard_charger",
                "label": "Onboard battery charger module",
                "type": "Regulator",
                "charging_only": True,
                "capabilities": ["battery_charger", "power_conversion", "charging_only"],
                "pins": ["AC_LINE_IN", "AC_NEUTRAL_IN", "DC+", "DC-"],
            },
        ],
        "connections": [],
        "materials": [
            {
                "id": "line_entry",
                "name": "IEC C14 fused line entry module",
                "exact_part": "IEC C14 fused line entry module",
                "required": True,
                "selected_status": "selected",
            }
        ],
    }
    repaired = apply_first_pass_engineering_defaults(architecture)
    line_entry = next(item for item in repaired["components"] if item.get("part_id") == "line_entry")
    line_edges = [item for item in repaired["connections"] if line_entry["id"] in {item.get("from"), item.get("to")}]
    assert line_edges
    assert all("onboard_charger" in {item.get("from"), item.get("to")} for item in line_edges)
    assert all("charging_dock" not in {item.get("from"), item.get("to")} for item in line_edges)


def test_unique_operating_source_closes_controller_return_without_fake_sources():
    architecture = {
        "components": [
            {
                "id": "battery",
                "label": "24 V onboard battery",
                "type": "Power Source",
                "pins": ["BAT+", "BAT-"],
                "typed_interfaces": [
                    _iface("battery_pos", "battery", "BAT+", "power_source", "output", role="positive_output", voltage=24.0),
                    _iface("battery_neg", "battery", "BAT-", "ground", "passive", role="return", voltage=0.0),
                ],
            },
            {
                "id": "logic_converter",
                "label": "5 V logic converter",
                "type": "Regulator",
                "pins": ["VIN", "GND", "5V", "GND_OUT"],
                "typed_interfaces": [
                    _iface("converter_in", "logic_converter", "VIN", "power_input", "input", role="positive_input", voltage=24.0),
                    _iface("converter_gnd", "logic_converter", "GND", "ground", "passive", role="return", voltage=0.0),
                    _iface("converter_out", "logic_converter", "5V", "power_source", "output", role="positive_output", voltage=5.0),
                    _iface("converter_gnd_out", "logic_converter", "GND_OUT", "ground", "passive", role="return", voltage=0.0),
                ],
            },
            {
                "id": "stm32_controller",
                "label": "STM32 safety controller",
                "type": "Controller",
                "pins": ["5V", "GND"],
                "typed_interfaces": [
                    _iface("stm32_5v", "stm32_controller", "5V", "power_input", "input", role="positive_input", voltage=5.0),
                    _iface("stm32_gnd", "stm32_controller", "GND", "ground", "passive", role="return", voltage=0.0),
                ],
            },
            {
                "id": "camera_pair",
                "label": "Front and rear camera pair",
                "type": "Sensor",
                "self_powered": True,
                "pins": ["5V_OUT"],
                "typed_interfaces": [_iface("camera_out", "camera_pair", "5V_OUT", "power_source", "output", role="positive_output", voltage=5.0)],
            },
            {
                "id": "emergency_stop_switch",
                "label": "Emergency stop switch",
                "type": "Passive",
                "capabilities": ["dry_contact", "passive"],
                "pins": ["NC", "COM"],
                "typed_interfaces": [],
            },
            {
                "id": "motor_controller",
                "label": "Dual motor controller",
                "type": "Driver",
                "self_powered": True,
                "pins": ["AUX_5V_OUT"],
                "typed_interfaces": [_iface("motor_aux", "motor_controller", "AUX_5V_OUT", "power_source", "output", role="positive_output", voltage=5.0)],
            },
        ],
        "connections": [
            _edge("battery_to_converter", "battery", "logic_converter", "BAT+", "VIN", "positive_power", source_interface="battery_pos", target_interface="converter_in", label="24V_RAW"),
            _edge("battery_return_converter", "battery", "logic_converter", "BAT-", "GND", "ground_return", source_interface="battery_neg", target_interface="converter_gnd", label="GND_COMMON"),
            _edge("converter_to_stm32", "logic_converter", "stm32_controller", "5V", "5V", "positive_power", source_interface="converter_out", target_interface="stm32_5v", label="5V_LOGIC"),
        ],
        "materials": [],
    }
    result = run_electronic_engine(architecture)
    stm32_rules = {issue.get("rule_id") for issue in result["issues"] if issue.get("subject_id") == "stm32_controller"}
    assert "POWER.MISSING_RETURN" not in stm32_rules
    all_source_ids = {
        source_id
        for issue in result["issues"]
        for evidence in issue.get("evidence") or []
        if isinstance(evidence, dict)
        for source_id in evidence.get("available_source_ids") or []
    }
    assert not ({"camera_pair", "emergency_stop_switch", "motor_controller"} & all_source_ids)


def test_line_and_neutral_edges_compile_to_distinct_semantic_interfaces():
    architecture = {
        "components": [
            {
                "id": "line_entry",
                "label": "Fused AC line entry",
                "type": "Power Distribution",
                "support_only": True,
                "charging_only": True,
                "pins": ["AC_LINE_FUSED_OUT", "AC_NEUTRAL_OUT"],
                "typed_interfaces": [],
            },
            {
                "id": "charger",
                "label": "Onboard battery charger",
                "type": "Power / Charger",
                "support_only": True,
                "charging_only": True,
                "pins": ["AC_LINE_IN", "AC_NEUTRAL_IN"],
                "typed_interfaces": [],
            },
        ],
        "connections": [
            _edge("line", "line_entry", "charger", "AC_LINE_FUSED_OUT", "AC_LINE_IN", "positive_power"),
            _edge("neutral", "line_entry", "charger", "AC_NEUTRAL_OUT", "AC_NEUTRAL_IN", "ground_return"),
        ],
        "materials": [],
    }
    result = run_electronic_engine(architecture)
    all_edges = list(result["architecture"].get("connections") or []) + list(result["architecture"].get("support_connections") or [])
    line = next(item for item in all_edges if item["id"] == "line")
    neutral = next(item for item in all_edges if item["id"] == "neutral")
    assert line["source_interface_id"] != neutral["source_interface_id"]
    assert line["target_interface_id"] != neutral["target_interface_id"]


def test_existing_radiated_rf_interface_without_pin_is_canonicalized():
    architecture = {
        "components": [
            {
                "id": "radio",
                "label": "Onboard radio",
                "type": "Communication",
                "self_powered": True,
                "typed_interfaces": [{
                    "id": "radio_air",
                    "component_id": "radio",
                    "kind": "rf",
                    "interface_kind": "rf",
                    "protocol": "rf",
                    "direction": "output",
                    "signal_role": "air_link",
                    "conductive": False,
                }],
                "pins": [],
            },
            {
                "id": "remote_peer",
                "label": "External remote peer",
                "type": "External Interface",
                "self_powered": True,
                "typed_interfaces": [{
                    "id": "remote_air",
                    "component_id": "remote_peer",
                    "kind": "rf",
                    "interface_kind": "rf",
                    "protocol": "rf",
                    "direction": "input",
                    "signal_role": "air_link",
                    "conductive": False,
                }],
                "pins": [],
            },
        ],
        "connections": [{
            "id": "air_link",
            "from": "radio",
            "to": "remote_peer",
            "source_component_id": "radio",
            "target_component_id": "remote_peer",
            "source_interface_id": "radio_air",
            "target_interface_id": "remote_air",
            "classification": "rf_wireless",
            "connection_kind": "rf",
            "kind": "data",
            "wire_kind": "data",
            "signal_role": "air_link",
            "conductive": False,
            "label": "2.4 GHz over-air link",
        }],
        "materials": [],
    }
    result = run_electronic_engine(architecture)
    edge = result["architecture"]["connections"][0]
    assert edge["source_pin"]
    assert edge["target_pin"]
    assert edge["conductive"] is False
