from __future__ import annotations

import copy

from architecture import service


def _raw_rover_candidate() -> dict:
    return {
        "mode": "architecture",
        "message": "candidate",
        "questions": [],
        "architecture": {
            "title": "Indoor delivery rover",
            "materials": [],
            "components": [
                {
                    "id": "battery_pack",
                    "label": "25.6 V LiFePO4 battery pack",
                    "type": "battery pack",
                    "voltage": "25.6 V nominal",
                    "interfaces": ["BAT+", "BAT-"],
                    "pins": ["BAT+", "BAT-"],
                },
                {
                    "id": "buck_19v",
                    "label": "18-36 V input to 19 V output buck converter",
                    "type": "DC-DC buck converter",
                    "interfaces": ["VIN+", "VIN-", "VOUT+", "VOUT-"],
                    "pins": ["VIN+", "VIN-", "VOUT+", "VOUT-"],
                },
                {
                    "id": "buck_5v",
                    "label": "18-36 V input to 5 V output buck converter",
                    "type": "DC-DC buck converter",
                    "interfaces": ["VIN+", "VIN-", "VOUT+", "VOUT-"],
                    "pins": ["VIN+", "VIN-", "VOUT+", "VOUT-"],
                },
                {
                    "id": "jetson_orin_nano",
                    "label": "Jetson Orin Nano",
                    "type": "single board computer",
                    "voltage": "19 V input",
                    "interfaces": ["19V", "GND", "USB host"],
                    "pins": ["19V", "GND", "USB"],
                },
                {
                    "id": "stm32_controller",
                    "label": "STM32 safety controller",
                    "type": "microcontroller safety controller",
                    "voltage": "5 V input",
                    "interfaces": ["5V", "GND", "GPIO"],
                    "pins": ["5V", "GND", "GPIO"],
                },
                {
                    "id": "lidar_sensor",
                    "label": "2D LiDAR",
                    "type": "USB LiDAR sensor",
                    "voltage": "5 V input",
                    "interfaces": ["USB device"],
                    "pins": ["USB"],
                },
                {
                    "id": "front_rear_cameras",
                    "label": "Front and rear cameras",
                    "type": "USB camera sensors",
                    "quantity": 2,
                    "voltage": "5 V USB input",
                    "interfaces": ["USB device"],
                    "pins": ["USB"],
                },
                {
                    "id": "ultrasonic_array",
                    "label": "Four ultrasonic sensors",
                    "type": "powered ultrasonic sensor array",
                    "voltage": "5 V input",
                    "interfaces": ["VCC", "GND", "TRIG", "ECHO"],
                    "pins": ["VCC", "GND", "TRIG", "ECHO"],
                },
            ],
            "connections": [
                {
                    "id": "usb_lidar",
                    "from": "jetson_orin_nano",
                    "to": "lidar_sensor",
                    "protocol": "USB",
                    "interface": "USB host to USB device",
                    "from_pin": "USB",
                    "to_pin": "USB",
                },
                {
                    "id": "usb_cameras",
                    "from": "front_rear_cameras",
                    "to": "jetson_orin_nano",
                    "protocol": "USB",
                    "interface": "USB camera data connection",
                    "from_pin": "USB",
                    "to_pin": "USB",
                },
                {
                    "id": "ultrasonic_trigger",
                    "from": "stm32_controller",
                    "to": "ultrasonic_array",
                    "interface": "GPIO trigger",
                    "from_pin": "GPIO",
                    "to_pin": "TRIG",
                },
                {
                    "id": "ultrasonic_echo",
                    "from": "ultrasonic_array",
                    "to": "stm32_controller",
                    "interface": "GPIO echo",
                    "from_pin": "ECHO",
                    "to_pin": "GPIO",
                },
            ],
            "workflow_steps": [],
        },
    }


def _production_architecture() -> dict:
    normalized = service.normalize_architecture_response(_raw_rover_candidate())
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return service.run_production_electronic_engine(prepared)


def test_generation_completes_unique_battery_converter_and_load_power_tree():
    architecture = _production_architecture()
    forbidden = {"POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN", "GRAPH.ISOLATED_LIVE_COMPONENT"}
    assert not any(
        item.get("rule_id") in forbidden
        and item.get("subject_id") in {
            "jetson_orin_nano", "stm32_controller", "lidar_sensor",
            "front_rear_cameras", "ultrasonic_array",
        }
        for item in architecture.get("structural_blockers") or []
    )

    edges = {(item.get("from"), item.get("to"), tuple(item.get("power_conductors") or [])) for item in architecture["connections"]}
    assert ("battery_pack", "buck_19v", ("positive",)) in edges
    assert ("battery_pack", "buck_5v", ("positive",)) in edges
    assert ("buck_19v", "jetson_orin_nano", ("positive",)) in edges
    assert ("buck_5v", "stm32_controller", ("positive",)) in edges
    assert not any(item.get("from") == "buck_19v" and item.get("to") == "buck_5v" for item in architecture["connections"])


def test_usb_host_device_links_carry_unverified_vbus_and_return_and_are_oriented_from_host():
    architecture = _production_architecture()
    links = {item["id"]: item for item in architecture["connections"] if item["id"] in {"usb_lidar", "usb_cameras"}}
    assert set(links) == {"usb_lidar", "usb_cameras"}
    for link in links.values():
        assert link["from"] == "jetson_orin_nano"
        assert set(link.get("power_conductors") or []) == {"positive", "return"}
        assert link.get("composite_power_transport") == "usb_host_power"
        assert link.get("usb_power_verification_status") == "unverified"


def test_controller_5v_remains_an_input_and_trigger_echo_remain_control_signals():
    architecture = _production_architecture()
    components = {item["id"]: item for item in architecture["components"]}
    controller_interfaces = {item.get("name"): item for item in components["stm32_controller"].get("typed_interfaces") or []}
    ultrasonic_interfaces = {item.get("name"): item for item in components["ultrasonic_array"].get("typed_interfaces") or []}

    assert controller_interfaces["5V"]["interface_kind"] == "power_input"
    assert controller_interfaces["5V"]["direction"] == "input"
    assert ultrasonic_interfaces["TRIG"]["interface_kind"] == "control"
    assert ultrasonic_interfaces["TRIG"]["direction"] == "input"
    assert ultrasonic_interfaces["ECHO"]["interface_kind"] == "control"
    assert ultrasonic_interfaces["ECHO"]["direction"] == "output"


def test_power_completion_is_idempotent_for_saved_architectures():
    first = _production_architecture()
    second = service.run_production_electronic_engine(copy.deepcopy(first))
    assert second.get("structural_blockers") == first.get("structural_blockers")
    assert len(second["connections"]) == len(first["connections"])
    assert len({item["id"] for item in second["connections"]}) == len(second["connections"])
