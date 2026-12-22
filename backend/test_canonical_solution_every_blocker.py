from __future__ import annotations

from architecture.electronic_rules import validate_interface_compatibility_contracts


def _component(component_id, label, category, capabilities, description="", typed_interfaces=None):
    return {
        "id": component_id,
        "label": label,
        "type": category,
        "category": category,
        "normalized_category": category,
        "capabilities": list(capabilities),
        "description": description,
        "typed_interfaces": typed_interfaces or [],
        "verification_status": "unverified",
    }


def test_controller_to_motor_driver_control_link_is_not_an_actuator_pair():
    architecture = {
        "components": [
            _component(
                "stm32_safety",
                "STM32H7 safety controller",
                "controller",
                ["controller", "protocol_host", "consumes_power", "safety_control"],
                "Controls motor enable, PWM commands, braking, and fault handling.",
            ),
            _component(
                "dual_motor_driver",
                "Dual motor driver",
                "driver",
                ["driver", "consumes_power"],
                "Dual brushed H-bridge traction power stage.",
            ),
        ],
        "connections": [
            {
                "id": "motor_command",
                "from": "stm32_safety",
                "to": "dual_motor_driver",
                "kind": "control",
                "classification": "control",
                "signal_role": "PWM_ENABLE",
                "protocol": "pwm",
                "compatibility_status": "unverified",
            }
        ],
    }
    issues = validate_interface_compatibility_contracts(architecture)
    assert not any(item["rule_id"] == "ACTUATOR.DRIVER_PROTOCOL_MISMATCH" for item in issues)


def test_controller_mentions_motors_but_identity_still_wins():
    architecture = {
        "components": [
            _component(
                "motor_driver",
                "Dual motor driver",
                "driver",
                ["driver", "consumes_power"],
                "Brushed motor power stage.",
            ),
            _component(
                "safety_controller",
                "Safety controller",
                "controller",
                ["controller", "safety_control", "consumes_power"],
                "Stops both drive motors and supervises motor faults.",
            ),
        ],
        "connections": [
            {
                "id": "safety_enable",
                "from": "safety_controller",
                "to": "motor_driver",
                "kind": "control",
                "compatibility_status": "unverified",
            }
        ],
    }
    issues = validate_interface_compatibility_contracts(architecture)
    assert issues == []


def test_real_smart_actuator_and_brushed_driver_mismatch_still_blocks():
    architecture = {
        "components": [
            _component(
                "motor_driver",
                "Dual brushed motor driver",
                "driver",
                ["driver", "consumes_power"],
            ),
            _component(
                "smart_actuator",
                "DYNAMIXEL smart servo actuator",
                "actuator",
                ["actuator", "protocol_device", "consumes_power"],
            ),
        ],
        "connections": [
            {
                "id": "invalid_output",
                "from": "motor_driver",
                "to": "smart_actuator",
                "kind": "power",
                "classification": "positive_power",
                "compatibility_status": "unverified",
            }
        ],
    }
    issues = validate_interface_compatibility_contracts(architecture)
    mismatch = next(item for item in issues if item["rule_id"] == "ACTUATOR.DRIVER_PROTOCOL_MISMATCH")
    assert mismatch["blocking"] is True
    assert mismatch["affected_ids"] == ["motor_driver", "smart_actuator"]



def test_controller_with_stray_actuator_capability_is_not_treated_as_load():
    architecture = {
        "components": [
            _component("driver", "Dual motor driver", "driver", ["driver", "consumes_power"]),
            _component(
                "controller",
                "STM32 motor safety controller",
                "controller",
                ["controller", "safety_control", "actuator", "consumes_power"],
                "Commands and supervises the traction motors.",
            ),
        ],
        "connections": [{
            "id": "control_link",
            "from": "controller",
            "to": "driver",
            "kind": "control",
            "compatibility_status": "unverified",
        }],
    }
    issues = validate_interface_compatibility_contracts(architecture)
    assert not any(item["rule_id"] == "ACTUATOR.DRIVER_PROTOCOL_MISMATCH" for item in issues)
