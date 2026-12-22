from __future__ import annotations

from copy import deepcopy

from architecture import service
from architecture.repair_guard import assess_repair_candidate


def _candidate() -> dict:
    return {
        "mode": "architecture",
        "message": "candidate",
        "questions": [],
        "architecture": {
            "title": "Raspberry Pi plus real-time MCU robot",
            "materials": [],
            "components": [
                {"id": "battery_pack", "label": "24 V battery pack", "type": "Power Source", "voltage": "24 V", "pins": ["BAT+", "BAT-"], "interfaces": ["BAT+", "BAT-"]},
                {"id": "logic_regulator", "label": "24 V to 5 V DC-DC converter", "type": "Regulator", "voltage": "24 V input, 5 V output", "pins": ["VIN+", "VIN-", "5V", "GND"], "interfaces": ["VIN+", "VIN-", "5V", "GND"]},
                {"id": "raspberry_pi", "label": "Raspberry Pi 5 Linux SBC", "type": "Computer", "voltage": "5 V", "pins": ["5V", "GND", "USB_HOST", "CAN_H", "CAN_L"], "interfaces": ["5V", "GND", "USB host", "CAN"]},
                {"id": "teensy_mcu", "label": "Teensy 4.1 real-time motor and safety MCU with CAN", "type": "Controller", "voltage": "5 V", "pins": ["5V", "GND", "CAN_TX", "CAN_RX", "ESTOP_IN"], "interfaces": ["5V", "GND", "CAN"]},
                {"id": "mcu_can", "label": "Physical CAN transceiver for the real-time MCU", "type": "CAN transceiver", "voltage": "5 V", "pins": ["VCC", "GND", "TXD", "RXD", "CAN_H", "CAN_L"], "interfaces": ["CAN"]},
                {"id": "stereo_cameras", "label": "Stereo USB camera pair", "type": "Sensor", "voltage": "5 V USB", "pins": ["USB_DEVICE"], "interfaces": ["USB device"], "quantity": 2},
                {"id": "emergency_stop", "label": "Physical E-stop dry contact", "type": "Passive", "pins": ["NC", "COM"], "interfaces": ["NC", "COM"]},
                {"id": "motor_drivers", "label": "Four-channel motor driver stage", "type": "Driver", "voltage": "24 V", "pins": ["VIN+", "GND", "PWM", "ENABLE"], "interfaces": ["power", "control"]},
                {"id": "motors", "label": "Four independently controlled motors", "type": "Actuator", "quantity": 4, "pins": ["MOTOR+", "MOTOR-"], "interfaces": ["motor output"]},
            ],
            "connections": [
                {"id": "battery_to_logic", "from": "battery_pack", "to": "logic_regulator", "from_pin": "BAT+", "to_pin": "VIN+", "classification": "positive_power", "power_conductors": ["positive"]},
                {"id": "battery_return_logic", "from": "battery_pack", "to": "logic_regulator", "from_pin": "BAT-", "to_pin": "VIN-", "classification": "ground", "power_conductors": ["return"]},
                {"id": "logic_to_pi", "from": "logic_regulator", "to": "raspberry_pi", "from_pin": "5V", "to_pin": "5V", "classification": "positive_power", "power_conductors": ["positive"]},
                {"id": "logic_to_mcu", "from": "logic_regulator", "to": "teensy_mcu", "from_pin": "5V", "to_pin": "5V", "classification": "positive_power", "power_conductors": ["positive"]},
                {"id": "pi_camera_usb", "from": "raspberry_pi", "to": "stereo_cameras", "from_pin": "USB_HOST", "to_pin": "USB_DEVICE", "protocol": "USB", "classification": "data", "wire_kind": "data"},
                {"id": "pi_can_h", "from": "raspberry_pi", "to": "mcu_can", "from_pin": "CAN_H", "to_pin": "CAN_H", "protocol": "CAN", "signal_roles": ["CANH"], "classification": "data", "wire_kind": "data"},
                {"id": "pi_can_l", "from": "raspberry_pi", "to": "mcu_can", "from_pin": "CAN_L", "to_pin": "CAN_L", "protocol": "CAN", "signal_roles": ["CANL"], "classification": "data", "wire_kind": "data"},
                # Deliberately wrong generated edge: a dry contact is not a powered load.
                {"id": "motor_drivers_to_emergency_stop_inferred_supply", "from": "motor_drivers", "to": "emergency_stop", "from_pin": "ENABLE", "to_pin": "NC", "classification": "positive_power", "power_conductors": ["positive"]},
            ],
            "workflow_steps": [],
            "validation_requirements": [],
        },
    }


def _production() -> dict:
    normalized = service.normalize_architecture_response(_candidate())
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return service.run_production_electronic_engine(prepared)


def test_mixed_compute_robot_closes_usb_camera_contact_and_linux_can_adapter():
    architecture = _production()
    blockers = architecture.get("structural_blockers") or []
    forbidden = {
        ("POWER.MISSING_POSITIVE", "stereo_cameras"),
        ("POWER.MISSING_RETURN", "stereo_cameras"),
        ("CONTACT.MISSING_REFERENCE", "emergency_stop"),
        ("CAN.MISSING_CONTROLLER_TRANSCEIVER", "raspberry_pi"),
    }
    assert not any((item.get("rule_id"), item.get("subject_id")) in forbidden for item in blockers)
    component_ids = {item["id"] for item in architecture.get("components") or []}
    assert any(value.startswith("raspberry_pi_can_adapter") for value in component_ids)
    contact_edge = next(item for item in architecture.get("connections") or [] if item.get("id") == "motor_drivers_to_emergency_stop_inferred_supply")
    assert contact_edge.get("classification") == "control"
    assert not set(contact_edge.get("power_conductors") or [])
    camera_power = [
        item for item in architecture.get("connections") or []
        if item.get("to") == "stereo_cameras" and set(item.get("power_conductors") or []) & {"positive", "return"}
    ]
    assert {tuple(item.get("power_conductors") or []) for item in camera_power} >= {("positive",), ("return",)}


def test_repair_guard_rolls_back_a_four_to_ninety_three_blocker_explosion():
    before = _candidate()
    before_issues = [
        {"rule_id": "POWER.MISSING_POSITIVE", "subject_id": "stereo_cameras", "severity": "structural_blocker", "blocking": True, "root_cause_id": "camera_power"},
        {"rule_id": "POWER.MISSING_RETURN", "subject_id": "stereo_cameras", "severity": "structural_blocker", "blocking": True, "root_cause_id": "camera_power"},
        {"rule_id": "CONTACT.MISSING_REFERENCE", "subject_id": "emergency_stop", "severity": "structural_blocker", "blocking": True},
        {"rule_id": "CAN.MISSING_CONTROLLER_TRANSCEIVER", "subject_id": "raspberry_pi", "severity": "structural_blocker", "blocking": True},
    ]
    after = deepcopy(before)
    after["architecture"]["components"] = after["architecture"]["components"][:3]
    after["architecture"]["connections"] = []
    after_issues = [
        {"rule_id": f"POWER.CASCADE_{index}", "subject_id": f"load_{index}", "severity": "structural_blocker", "blocking": True}
        for index in range(93)
    ]
    assessment = assess_repair_candidate(before, before_issues, after, after_issues, operation_count=3)
    assert assessment.accepted is False
    assert assessment.reason in {"repair_deleted_unrelated_graph_content", "repair_introduced_new_root_causes", "repair_multiplied_structural_findings"}
    assert assessment.before_root_causes == 3
    assert assessment.after_root_causes == 93
