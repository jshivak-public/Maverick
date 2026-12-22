from __future__ import annotations

from copy import deepcopy

from schematic_compiler import collapse_redundant_signal_endpoints
from schematic_validation import validate_schematic_state


def test_generic_and_physical_uart_aliases_are_not_collapsed_by_compiler():
    plan = {
        "nets": [{
            "id": "semantic_uart",
            "net_class": "UART",
            "endpoints": [
                {"part_id": "stm32", "pin": "TX", "pin_number": "TX"},
                {"part_id": "stm32", "pin": "PA2", "pin_number": "PA2"},
                {"part_id": "pi", "pin": "RX", "pin_number": "RX"},
                {"part_id": "pi", "pin": "GPIO15", "pin_number": "GPIO15"},
            ],
        }],
    }
    before = deepcopy(plan["nets"])
    operations = collapse_redundant_signal_endpoints(plan)
    assert operations == []
    assert plan["nets"] == before
    assert plan["diagnostics"]["compiler_endpoint_collapse_disabled"] is True


def _motor_state(*, unresolved: bool):
    label = "Exact motor TBD; select after torque calculations" if unresolved else "Selected 24 V encoder gearmotor"
    return {
        "generatedFromArchitecture": True,
        "schematicParts": [
            {
                "id": "driver",
                "type": "blank_ic",
                "label": "Motor driver",
                "generatedFromArchitecture": True,
                "pins": [
                    {"number": "M1A", "label": "M1A"},
                    {"number": "M1B", "label": "M1B"},
                ],
            },
            {
                "id": "motor",
                "type": "blank_ic",
                "label": label,
                "architectureType": "Actuator",
                "generatedFromArchitecture": True,
                "pins": [
                    {"number": "M+", "label": "M+"},
                    {"number": "M-", "label": "M-"},
                    {"number": "ENC_A", "label": "ENC_A"},
                    {"number": "ENC_B", "label": "ENC_B"},
                    {"number": "GND", "label": "GND", "electrical_type": "ground"},
                ],
            },
        ],
        "traces": [
            {
                "netId": "motor_a",
                "netClass": "MOTOR_OUTPUT",
                "points": [{"pinId": "driver-pin-M1A"}, {"pinId": "motor-pin-M+"}],
            },
            {
                "netId": "motor_b",
                "netClass": "MOTOR_OUTPUT",
                "points": [{"pinId": "driver-pin-M1B"}, {"pinId": "motor-pin-M-"}],
            },
        ],
    }


def test_unselected_encoder_motor_return_is_verification_not_structural_blocker():
    result = validate_schematic_state(_motor_state(unresolved=True))
    motor_issues = [issue for issue in result["issues"] if issue.get("subjectId") in {"motor", "motor-pin-GND"}]
    assert any(issue["code"] == "SCHEMATIC.MOTOR_ENCODER_RETURN_UNRESOLVED" for issue in motor_issues)
    assert not any(issue["code"] == "SCHEMATIC.RETURN_UNCONNECTED" for issue in motor_issues)
    assert not any(issue.get("blocking") for issue in motor_issues)


def test_selected_encoder_motor_still_requires_real_return():
    result = validate_schematic_state(_motor_state(unresolved=False))
    assert any(
        issue["code"] == "SCHEMATIC.RETURN_UNCONNECTED" and issue.get("subjectId") == "motor-pin-GND"
        for issue in result["issues"]
    )
