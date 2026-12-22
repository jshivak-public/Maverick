from architecture.first_pass_defaults import apply_first_pass_engineering_defaults
from architecture.electronic_engine import run_electronic_engine


def _iface(i, name, kind, direction="passive", protocol="", role="", voltage=None):
    value = {
        "id": i,
        "name": name,
        "pin": name,
        "interface_kind": kind,
        "direction": direction,
        "protocol": protocol,
        "signal_roles": [role] if role else [],
    }
    if voltage is not None:
        value["voltage_domain"] = voltage
    return value


def _edge(i, source, target, source_pin, target_pin, label, classification, protocol=""):
    return {
        "id": i,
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
        "net_id": label,
        "classification": classification,
        "connection_kind": classification,
        "kind": "data" if protocol else "resource",
        "primary_kind": "data" if protocol else "resource",
        "wire_kind": "data" if protocol else "power",
        "protocol": protocol,
        "compatibility_status": "unverified",
    }


def test_orphan_internal_host_module_gets_provisional_host_power_and_return_bundle():
    architecture = {
        "components": [
            {
                "id": "battery",
                "label": "24 V onboard battery",
                "type": "Power Source",
                "pins": ["BAT+", "BAT-"],
                "typed_interfaces": [
                    _iface("battery_pos", "BAT+", "power_source", "output", voltage=24.0),
                    _iface("battery_neg", "BAT-", "ground", voltage=0.0),
                ],
            },
            {
                "id": "logic_5v",
                "label": "5 V logic converter",
                "type": "Regulator",
                "pins": ["VIN+", "VIN-", "5V", "GND_OUT"],
                "typed_interfaces": [
                    _iface("logic_5v_out", "5V", "power_source", "output", voltage=5.0),
                    _iface("logic_5v_gnd", "GND_OUT", "ground", voltage=0.0),
                ],
            },
            {
                "id": "compute",
                "label": "Companion computer",
                "type": "Computer",
                "pins": ["USB", "5V", "GND"],
                "typed_interfaces": [
                    _iface("compute_usb", "USB", "data", "bidirectional", "usb", "HOST"),
                    _iface("compute_5v", "5V", "power_input", "input", voltage=5.0),
                    _iface("compute_gnd", "GND", "ground", voltage=0.0),
                ],
            },
            {
                "id": "wifi_module",
                "label": "Wi-Fi 6 module",
                "type": "Communication",
                "required": True,
                "capabilities": ["consumes_power", "protocol_device"],
                "pins": [],
                "typed_interfaces": [],
            },
        ],
        "connections": [
            _edge("battery_to_buck", "battery", "logic_5v", "BAT+", "VIN+", "24V_RAW", "positive_power"),
            _edge("battery_return_buck", "battery", "logic_5v", "BAT-", "VIN-", "GND_COMMON", "ground_return"),
            _edge("buck_to_compute", "logic_5v", "compute", "5V", "5V", "5V_LOGIC", "positive_power"),
            _edge("battery_return_compute", "battery", "compute", "BAT-", "GND", "GND_COMMON", "ground_return"),
        ],
        "materials": [],
    }

    repaired = apply_first_pass_engineering_defaults(architecture)
    wifi = next(item for item in repaired["components"] if item["id"] == "wifi_module")
    assert wifi["host_component_id"] == "compute"
    assert wifi["operating_protocol"] == "usb"
    incident = [
        edge for edge in repaired["connections"]
        if "wifi_module" in {edge.get("from"), edge.get("to")}
    ]
    assert any(edge.get("protocol") == "usb" for edge in incident)
    assert any("5V" in str(edge.get("label")) and edge.get("to") == "wifi_module" for edge in incident)
    assert any("GND" in str(edge.get("label")) and "wifi_module" in {edge.get("from"), edge.get("to")} for edge in incident)

    result = run_electronic_engine(repaired)
    wifi_rules = {
        issue.get("rule_id") for issue in result["issues"]
        if issue.get("subject_id") == "wifi_module"
    }
    assert "GRAPH.ISOLATED_LIVE_COMPONENT" not in wifi_rules
    assert "POWER.MISSING_POSITIVE" not in wifi_rules
    assert "POWER.MISSING_RETURN" not in wifi_rules


def test_unambiguous_passive_contacts_get_complete_reference_conductors():
    architecture = {
        "components": [
            {
                "id": "safety_controller",
                "label": "STM32 safety controller",
                "type": "Controller",
                "pins": ["GPIO_ESTOP", "GPIO_BUMPER", "GND"],
                "typed_interfaces": [
                    _iface("safety_gpio_estop", "GPIO_ESTOP", "control", "input", "dry_contact", "CONTACT_SENSE"),
                    _iface("safety_gpio_bumper", "GPIO_BUMPER", "control", "input", "dry_contact", "CONTACT_SENSE"),
                    _iface("safety_gnd", "GND", "ground", voltage=0.0),
                ],
            },
            {
                "id": "emergency_stop",
                "label": "Emergency-stop switch",
                "type": "Passive",
                "capabilities": ["dry_contact", "passive"],
                "pins": ["NC", "COM"],
                "typed_interfaces": [
                    _iface("estop_nc", "NC", "control", "passive", "dry_contact", "NC"),
                    _iface("estop_com", "COM", "control", "passive", "dry_contact", "COM"),
                ],
            },
            {
                "id": "bumper",
                "label": "Front and rear bumper contacts",
                "type": "Passive",
                "capabilities": ["dry_contact", "passive"],
                "pins": ["NC", "COM"],
                "typed_interfaces": [
                    _iface("bumper_nc", "NC", "control", "passive", "dry_contact", "NC"),
                    _iface("bumper_com", "COM", "control", "passive", "dry_contact", "COM"),
                ],
            },
        ],
        "connections": [
            _edge("estop_signal", "emergency_stop", "safety_controller", "NC", "GPIO_ESTOP", "ESTOP_NC", "control", "dry_contact"),
            _edge("bumper_signal", "bumper", "safety_controller", "NC", "GPIO_BUMPER", "BUMPER_NC", "control", "dry_contact"),
        ],
        "materials": [],
    }
    result = run_electronic_engine(architecture)
    rules = {
        (issue.get("rule_id"), issue.get("subject_id"))
        for issue in result["issues"]
    }
    assert ("CONTACT.MISSING_REFERENCE", "emergency_stop") not in rules
    assert ("CONTACT.MISSING_REFERENCE", "bumper") not in rules
    for contact_id in ("emergency_stop", "bumper"):
        assert any(
            contact_id in {edge.get("from"), edge.get("to")}
            and "GND" in str(edge.get("label") or edge.get("net_id"))
            for edge in result["architecture"]["connections"]
        )


def test_required_fused_line_entry_is_connected_to_unique_onboard_charger():
    architecture = {
        "components": [
            {
                "id": "onboard_charger",
                "label": "Onboard LiFePO4 battery charger",
                "type": "Regulator",
                "pins": ["AC_LINE_IN", "AC_NEUTRAL_IN", "DC+", "DC-"],
                "charging_only": True,
            }
        ],
        "connections": [],
        "materials": [
            {
                "id": "charge_inlet",
                "name": "Schurter 6200.2300 IEC C14 inlet with fuse drawer",
                "exact_part": "Schurter 6200.2300 IEC C14 inlet with fuse drawer",
                "category": "Electrical protection",
                "required": True,
                "selected_status": "selected",
                "why": "Provide touch-safe AC line entry and branch fuse protection for the onboard charger.",
            }
        ],
    }

    repaired = apply_first_pass_engineering_defaults(architecture)
    inlet = next(item for item in repaired["components"] if item.get("part_id") == "charge_inlet")
    incident = [
        edge for edge in repaired["connections"]
        if inlet["id"] in {edge.get("from"), edge.get("to")}
    ]
    assert len(incident) >= 2
    assert any("LINE" in str(edge.get("label")) for edge in incident)
    assert any("NEUTRAL" in str(edge.get("label")) for edge in incident)

    result = run_electronic_engine(repaired)
    rules = {
        issue.get("rule_id") for issue in result["issues"]
        if issue.get("subject_id") in {"charge_inlet", inlet["id"]}
    }
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING" not in rules
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED" not in rules
