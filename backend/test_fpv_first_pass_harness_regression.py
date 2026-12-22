from __future__ import annotations

from copy import deepcopy

from architecture import service


def _candidate():
    return {
        "mode": "architecture",
        "message": "FPV baseline",
        "questions": [],
        "architecture": {
            "title": "5-inch analog FPV drone",
            "summary": "4S F405 analog FPV quad",
            "difficulty": "Intermediate",
            "estimated_build_time": "8 hours",
            "assumptions": [],
            "materials": [
                {"id": "bat", "name": "4S LiPo", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "4S 2200mAh LiPo", "why": "Power", "notes": ""},
                {"id": "fcpart", "name": "F405 FC", "category": "Controller", "quantity": 1, "required": True, "exact_part": "F405 flight controller", "why": "Control", "notes": ""},
                {"id": "rxpart", "name": "ELRS receiver", "category": "Communication", "quantity": 1, "required": True, "exact_part": "EP1 2.4 GHz ExpressLRS receiver", "why": "Control link", "notes": ""},
                {"id": "vtxpart", "name": "VTX", "category": "Communication", "quantity": 1, "required": True, "exact_part": "Rush Tank Solo analog VTX", "why": "Video", "notes": ""},
                {"id": "beeppart", "name": "Beeper", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "VIFLY Finder 2", "why": "Recovery", "notes": ""},
            ],
            "components": [
                {"id": "battery", "label": "4S LiPo", "type": "Power Source", "layer": "power", "role": "Power", "part_id": "bat", "voltage": "14.8V", "interfaces": ["XT60"], "pins": ["VBAT", "GND"]},
                {"id": "flight_controller", "label": "F405 Flight Controller", "type": "Controller", "layer": "compute", "role": "Flight control with 5V and 9V BEC outputs", "part_id": "fcpart", "voltage": "VBAT input; 5V and 9V outputs", "interfaces": ["UART1", "UART2", "analog OSD", "buzzer output"], "pins": ["VBAT", "GND", "5V", "9V", "UART1_TX", "UART1_RX", "UART2_TX", "CAM_IN", "VTX_OUT", "BUZ-"]},
                {"id": "receiver", "label": "EP1 2.4 GHz ExpressLRS receiver", "type": "Communication", "layer": "communication", "role": "Full-duplex CRSF receiver", "part_id": "rxpart", "voltage": "5V", "interfaces": ["UART CRSF"], "pins": ["5V", "GND", "TX", "RX"]},
                {"id": "vtx", "label": "Rush Tank Solo analog VTX", "type": "Communication", "layer": "communication", "role": "Analog video transmitter with SmartAudio", "part_id": "vtxpart", "voltage": "7-36V input", "interfaces": ["CVBS input", "SmartAudio", "MMCX"], "pins": ["9V", "GND", "VIDEO_IN", "SA", "MMCX"]},
                {"id": "beeper", "label": "VIFLY Finder 2", "type": "Actuator", "layer": "actuator", "role": "Lost-model beeper", "part_id": "beeppart", "voltage": "5V", "interfaces": ["buzzer signal"], "pins": ["5V", "GND", "BEEP"]},
            ],
            "connections": [
                {"id": "bat_fc_pos", "from": "battery", "to": "flight_controller", "label": "VBAT", "interface": "power", "wire_kind": "power", "from_pin": "VBAT", "to_pin": "VBAT", "wire": "VBAT", "kind": "resource", "direction": "output", "compatibility_status": "compatible", "reason": "", "assumptions": [], "confidence": 0.9},
                {"id": "bat_fc_gnd", "from": "battery", "to": "flight_controller", "label": "GND", "interface": "return", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND", "wire": "GND", "kind": "resource", "direction": "output", "compatibility_status": "compatible", "reason": "", "assumptions": [], "confidence": 0.9},
            ],
            "workflow_steps": [],
            "validation_requirements": [],
            "safety_notes": [],
            "next_steps": [],
        },
    }


def test_isolated_fpv_peripherals_are_completed_without_model_repair():
    normalized = service.normalize_architecture_response(deepcopy(_candidate()))
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    screened = service.run_production_electronic_engine(prepared)

    blocker_rules = {str(item.get("rule_id") or item.get("code")) for item in screened.get("structural_blockers") or []}
    assert "GRAPH.ISOLATED_LIVE_COMPONENT" not in blocker_rules
    assert "POWER.MISSING_POSITIVE" not in blocker_rules
    assert "POWER.MISSING_RETURN" not in blocker_rules
    assert "UART.MISSING_TX_RX" not in blocker_rules
    assert "ANALOG.MISSING_SIGNAL" not in blocker_rules
    assert service.validate_role_paths(prepared) == []

    inferred = [item for item in prepared["connections"] if item.get("repair_rule") == "ARCHITECTURE.FIRST_PASS_HARNESS"]
    assert len(inferred) >= 10
    assert any(item.get("label") == "UART_DEVICE_TX_TO_HOST_RX" for item in inferred)
    assert any(item.get("label") == "UART_HOST_TX_TO_DEVICE_RX" for item in inferred)
    assert any(item.get("label") == "ANALOG_SIGNAL_FROM_HOST" for item in inferred)
    assert any(item.get("label") == "MODULE_CONTROL" for item in inferred)
