from architecture.electronic_engine import run_electronic_engine


def _iface(interface_id, component_id, pin, kind, direction, voltage=None, role=""):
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
        "required": True,
    }
    if voltage is not None:
        value["voltage_domain"] = voltage
    return value


def _edge(edge_id, source, target, source_pin, target_pin, classification, source_if, target_if, label):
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
        "source_interface_id": source_if,
        "target_interface_id": target_if,
        "from_interface_id": source_if,
        "to_interface_id": target_if,
        "classification": classification,
        "connection_kind": classification,
        "kind": "resource",
        "wire_kind": "power",
        "label": label,
        "net_id": label,
    }


def _architecture():
    return {
        "title": "Generic mobile electromechanical system",
        "components": [
            {
                "id": "logic_5v",
                "label": "5 V logic converter",
                "type": "Regulator",
                "capabilities": ["power_conversion", "provides_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "pins": ["VIN", "GND_IN", "5V", "GND_OUT"],
                "typed_interfaces": [
                    _iface("logic_vin", "logic_5v", "VIN", "power_input", "input", {"min_v": 18.0, "max_v": 32.0}),
                    _iface("logic_gnd_in", "logic_5v", "GND_IN", "ground", "passive", 0.0),
                    _iface("logic_5v_out", "logic_5v", "5V", "power_source", "output", 5.0, "source"),
                    _iface("logic_gnd_out", "logic_5v", "GND_OUT", "ground", "passive", 0.0),
                ],
            },
            {
                "id": "stm32_controller",
                "label": "STM32 safety controller",
                "type": "Controller",
                "capabilities": ["controller", "protocol_host", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "pins": ["5V", "GND"],
                "typed_interfaces": [
                    _iface("stm32_5v", "stm32_controller", "5V", "power_input", "input", 5.0),
                    _iface("stm32_gnd", "stm32_controller", "GND", "ground", "passive", 0.0),
                ],
            },
            {
                "id": "left_motor",
                "label": "myACTUATOR RMD-X8 Pro V3 24 V 1:8 CAN servo motor",
                "name": "myACTUATOR RMD-X8 Pro V3",
                "exact_part": "myACTUATOR RMD-X8 Pro V3 24 V 1:8",
                "type": "Actuator",
                "category": "Actuator",
                "capabilities": ["actuator", "consumes_power", "inductive_load", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "pins": [],
                "typed_interfaces": [],
            },
            {
                "id": "legacy_motor_driver",
                "label": "Sabertooth dual motor driver",
                "type": "Driver",
                "capabilities": ["driver", "consumes_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "pins": ["B+", "B-", "M1+", "M1-", "M2+", "M2-"],
                "typed_interfaces": [],
            },
            {
                "id": "estop_switch",
                "label": "Emergency stop",
                "type": "Passive",
                "capabilities": ["dry_contact", "passive"],
                "pins": [],
                "typed_interfaces": [],
            },
            {
                "id": "bumper_switches",
                "label": "Front/rear bumper contacts",
                "type": "Passive",
                "capabilities": ["dry_contact", "passive"],
                "pins": [],
                "typed_interfaces": [],
            },
        ],
        "connections": [
            _edge("logic_to_stm32_pos", "logic_5v", "stm32_controller", "5V", "5V", "positive_power", "logic_5v_out", "stm32_5v", "5V_LOGIC"),
            _edge("logic_to_stm32_gnd", "logic_5v", "stm32_controller", "GND_OUT", "GND", "ground", "logic_gnd_out", "stm32_gnd", "GND_COMMON"),
        ],
        "materials": [
            {
                "id": "battery_pack",
                "name": "25.6 V LiFePO4 battery pack",
                "exact_part": "25.6 V LiFePO4 battery pack",
                "type": "Power Source",
                "category": "Power Source",
                "voltage": "25.6 V nominal",
                "required": True,
                "selected_status": "selected",
            }
        ],
    }


def test_user_reported_smart_actuator_and_orphan_contacts_close_canonically():
    result = run_electronic_engine(_architecture())
    blockers = result["structural_blockers"]
    rules_by_subject = {(item.get("rule_id"), item.get("subject_id")) for item in blockers}

    assert ("GRAPH.ISOLATED_LIVE_COMPONENT", "left_motor") not in rules_by_subject
    assert ("POWER.MISSING_POSITIVE", "left_motor") not in rules_by_subject
    assert ("POWER.MISSING_RETURN", "left_motor") not in rules_by_subject
    assert ("CONTACT.MISSING_REFERENCE", "estop_switch") not in rules_by_subject
    assert ("CONTACT.MISSING_REFERENCE", "bumper_switches") not in rules_by_subject

    architecture = result["architecture"]
    left_motor = next(item for item in architecture["components"] if item["id"] == "left_motor")
    assert left_motor.get("integrated_driver") is True
    assert left_motor.get("self_contained_powered_module") is True

    legacy = next(item for item in architecture["components"] if item["id"] == "legacy_motor_driver")
    assert legacy.get("optional") is True
    assert legacy.get("selected_status") == "rejected_incompatible_alternative"

    actuator_edges = [item for item in architecture["connections"] if "left_motor" in {item.get("from"), item.get("to")}]
    roles = {role for edge in actuator_edges for role in edge.get("signal_roles") or []}
    classes = {edge.get("classification") for edge in actuator_edges}
    assert {"CANH", "CANL"}.issubset(roles)
    assert "positive_power" in classes
    assert "ground" in classes

    for contact_id in ("estop_switch", "bumper_switches"):
        contact_edges = [item for item in architecture["connections"] if contact_id in {item.get("from"), item.get("to")}]
        text = " ".join(str(value) for edge in contact_edges for value in (
            edge.get("source_pin"), edge.get("target_pin"), edge.get("signal_role"), edge.get("label")
        ))
        assert "NC" in text
        assert "COM" in text or "GND_LOGIC" in text


def test_wifi_adapter_cannot_become_operating_energy_source_from_bad_capability_tag():
    architecture = _architecture()
    architecture["components"].append({
        "id": "wifi_adapter",
        "label": "Wi-Fi 6 USB adapter",
        "type": "Communication",
        "category": "External Interface",
        "capabilities": ["provides_power", "external_interface", "protocol_device", "self_powered"],
        "pins": ["VBUS"],
        "typed_interfaces": [_iface("wifi_vbus", "wifi_adapter", "VBUS", "power_source", "output", 5.0, "source")],
    })
    result = run_electronic_engine(architecture)
    available = {
        source_id
        for issue in result["issues"]
        for evidence in issue.get("evidence") or []
        if isinstance(evidence, dict)
        for source_id in evidence.get("available_source_ids") or []
    }
    assert "wifi_adapter" not in available
