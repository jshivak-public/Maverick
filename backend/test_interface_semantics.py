from __future__ import annotations

from architecture.interface_semantics import (
    CANONICAL_COMPONENT_ROLES,
    DRIVER_PATH_REQUIRED_ROLES,
    LEGACY_LOGIC_EVIDENCE_CONFIDENCE,
    CanonicalComponentRole,
    classify_component_role,
    component_requires_driver_path,
    normalize_endpoint_signal_semantics,
    validate_architecture_interface_semantics,
    validate_endpoint_signal_compatibility,
)


def _ids(issues):
    return {issue["id"] for issue in issues}


def test_canonical_role_vocabulary_is_closed_and_complete():
    assert set(CANONICAL_COMPONENT_ROLES) == {
        "compute",
        "controller",
        "sensor",
        "actuator",
        "motor",
        "load",
        "motor_driver",
        "power_switch",
        "power_converter",
        "communication_bridge",
        "safety_device",
        "passive_support",
        "mechanical_support",
        "thermal_support",
        "external_boundary",
        "software_service",
    }
    assert DRIVER_PATH_REQUIRED_ROLES == {
        CanonicalComponentRole.ACTUATOR,
        CanonicalComponentRole.MOTOR,
        CanonicalComponentRole.LOAD,
    }


def test_mcu_linux_compute_encoder_and_bridge_are_not_loads():
    cases = (
        (
            {"id": "rt_mcu", "label": "STM32 real-time MCU", "type": "Load"},
            CanonicalComponentRole.CONTROLLER,
        ),
        (
            {"id": "sbc", "label": "Linux single-board computer", "type": "Load"},
            CanonicalComponentRole.COMPUTE,
        ),
        (
            {"id": "wheel_encoder", "label": "Quadrature wheel encoder", "type": "Load"},
            CanonicalComponentRole.SENSOR,
        ),
        (
            {"id": "adc_1", "label": "ADC input channel", "type": "Load"},
            CanonicalComponentRole.SENSOR,
        ),
        (
            {"id": "can_bridge", "label": "USB CAN communication bridge", "type": "Load"},
            CanonicalComponentRole.COMMUNICATION_BRIDGE,
        ),
    )
    for component, expected in cases:
        assert classify_component_role(component) == expected
        assert not component_requires_driver_path(component)


def test_only_actual_actuators_motors_and_loads_require_driver_paths():
    for role in CanonicalComponentRole:
        assert component_requires_driver_path(role) is (
            role
            in {
                CanonicalComponentRole.ACTUATOR,
                CanonicalComponentRole.MOTOR,
                CanonicalComponentRole.LOAD,
            }
        )
    assert classify_component_role({
        "id": "motor_driver",
        "label": "Four-channel motor driver",
        "type": "Motor Driver",
    }) == CanonicalComponentRole.MOTOR_DRIVER
    assert not component_requires_driver_path("motor_driver")
    assert component_requires_driver_path({
        "id": "left_motor",
        "label": "Brushed DC wheel motor",
    })


def test_half_bridge_power_stage_is_not_misclassified_as_communication_bridge():
    gate_driver = {
        "id": "inverter_gate_driver",
        "label": "Three-channel half-bridge gate-driver bank",
        "type": "Driver",
        "exact_part": "UCC27211A-Q1 half-bridge gate driver",
    }
    inverter = {
        "id": "inverter",
        "label": "Three-phase 100 V MOSFET traction inverter",
        "type": "Power Stage",
        "exact_part": "Six MOSFETs with half-bridge gate drivers",
    }

    assert classify_component_role(gate_driver) == CanonicalComponentRole.MOTOR_DRIVER
    assert classify_component_role(inverter) == CanonicalComponentRole.MOTOR_DRIVER
    assert not component_requires_driver_path(gate_driver)
    assert not component_requires_driver_path(inverter)


def test_encoder_equipped_motor_remains_a_motor_not_a_sensor():
    motor = {
        "id": "left_front_motor",
        "part_id": "gear_motors",
        "label": "24 V encoder-equipped traction assembly",
        "type": "Actuator",
        "description": "Encoder-equipped drive motor.",
    }
    encoder = {
        "id": "motor_shaft_encoder",
        "label": "Quadrature motor shaft encoder",
        "type": "Sensor",
    }

    assert classify_component_role(motor) == CanonicalComponentRole.MOTOR
    assert component_requires_driver_path(motor)
    assert classify_component_role(encoder) == CanonicalComponentRole.SENSOR
    assert not component_requires_driver_path(encoder)


def test_legacy_global_logic_voltage_migrates_only_to_signal_endpoint():
    component = {
        "id": "mcu",
        "logic_voltage_v": 3.3,
        "voltage": "24 V supply",
    }
    signal = normalize_endpoint_signal_semantics(
        component,
        {"id": "gpio", "kind": "control", "direction": "output"},
    )
    power = normalize_endpoint_signal_semantics(
        component,
        {"id": "vin", "kind": "resource", "direction": "input"},
    )

    assert signal["logic_voltage_v"] == 3.3
    assert signal["logic_voltage_migrated"] is True
    assert signal["confidence"] == LEGACY_LOGIC_EVIDENCE_CONFIDENCE
    migration = next(
        item for item in signal["evidence"]
        if item.get("source") == "legacy_component.logic_voltage_v"
    )
    assert migration["status"] == "migrated_unverified"
    assert migration["verified"] is False
    assert "logic_voltage_v" not in power
    assert "logic_voltage_migrated" not in power


def test_supply_voltage_is_never_reinterpreted_as_signal_voltage():
    endpoint = normalize_endpoint_signal_semantics(
        {"id": "board", "voltage": "12 V", "supply_voltage_v": 12.0},
        {"id": "gpio", "kind": "control", "direction": "output"},
    )
    assert "logic_voltage_v" not in endpoint
    assert "digital_output_high_max_v" not in endpoint


def test_zero_to_three_volt_monitor_into_zero_to_five_volt_adc_passes():
    issues = validate_endpoint_signal_compatibility(
        {
            "id": "monitor_out",
            "kind": "analog",
            "direction": "output",
            "analog_output_min_v": 0.0,
            "analog_output_max_v": 3.0,
        },
        {
            "id": "adc_in",
            "kind": "analog",
            "direction": "input",
            "analog_input_min_v": 0.0,
            "analog_input_max_v": 5.0,
            "analog_input_absolute_max_v": 5.5,
        },
    )
    assert issues == []


def test_analog_compatibility_requires_containment_not_overlap():
    issues = validate_endpoint_signal_compatibility(
        {
            "id": "monitor_out",
            "kind": "analog",
            "analog_output_min_v": -0.25,
            "analog_output_max_v": 3.0,
        },
        {
            "id": "adc_in",
            "kind": "analog",
            "analog_input_min_v": 0.0,
            "analog_input_max_v": 5.0,
            "analog_input_absolute_max_v": 5.5,
        },
    )
    assert "SIGNAL.ANALOG_INPUT_RANGE_INCOMPATIBLE" in _ids(issues)


def test_analog_absolute_maximum_is_checked_independently():
    issues = validate_endpoint_signal_compatibility(
        {
            "kind": "analog",
            "analog_output_min_v": 0.0,
            "analog_output_max_v": 4.0,
        },
        {
            "kind": "analog",
            "analog_input_min_v": 0.0,
            "analog_input_max_v": 5.0,
            "analog_input_absolute_max_v": 3.6,
        },
    )
    assert "SIGNAL.ANALOG_ABSOLUTE_MAX_EXCEEDED" in _ids(issues)


def test_digital_push_pull_uses_thresholds_not_equal_nominal_voltages():
    issues = validate_endpoint_signal_compatibility(
        {
            "id": "gpio_out",
            "kind": "digital",
            "digital_output_low_max_v": 0.35,
            "digital_output_high_min_v": 2.9,
            "digital_output_high_max_v": 3.3,
            "logic_family": "3.3V CMOS",
        },
        {
            "id": "driver_in",
            "kind": "digital",
            "digital_input_low_max_v": 0.8,
            "digital_input_high_min_v": 2.0,
            "digital_input_absolute_max_v": 5.5,
            "logic_family": "5V TTL-compatible",
        },
    )
    assert issues == []


def test_digital_low_high_and_absolute_maximum_failures_are_distinct():
    source = {
        "kind": "digital",
        "digital_output_low_max_v": 1.0,
        "digital_output_high_min_v": 2.1,
        "digital_output_high_max_v": 5.0,
    }
    target = {
        "kind": "digital",
        "digital_input_low_max_v": 0.8,
        "digital_input_high_min_v": 2.4,
        "digital_input_absolute_max_v": 3.6,
    }
    assert _ids(validate_endpoint_signal_compatibility(source, target)) == {
        "SIGNAL.DIGITAL_LOW_THRESHOLD_INCOMPATIBLE",
        "SIGNAL.DIGITAL_HIGH_THRESHOLD_INCOMPATIBLE",
        "SIGNAL.DIGITAL_ABSOLUTE_MAX_EXCEEDED",
    }


def test_compatible_open_drain_pullup_and_endpoint_tolerances_pass():
    issues = validate_endpoint_signal_compatibility(
        {
            "id": "sda_out",
            "kind": "digital",
            "open_drain": True,
            "pullup_voltage_v": 3.3,
            "digital_output_low_max_v": 0.4,
            "tolerant_voltage_range_v": [0.0, 5.5],
        },
        {
            "id": "sda_in",
            "kind": "digital",
            "open_drain": True,
            "pullup_voltage_v": 3.3,
            "digital_input_low_max_v": 0.8,
            "digital_input_high_min_v": 2.0,
            "digital_input_absolute_max_v": 5.5,
            "tolerant_voltage_range_v": [0.0, 5.5],
        },
    )
    assert issues == []


def test_open_drain_requires_pullup_and_checks_each_endpoint_tolerance():
    missing = validate_endpoint_signal_compatibility(
        {"kind": "digital", "open_drain": True},
        {"kind": "digital", "open_drain": True},
    )
    assert "SIGNAL.OPEN_DRAIN_PULLUP_MISSING" in _ids(missing)

    out_of_tolerance = validate_endpoint_signal_compatibility(
        {
            "kind": "digital",
            "open_drain": True,
            "pullup_voltage_v": 5.0,
            "digital_output_low_max_v": 0.4,
            "tolerant_voltage_range_v": [0.0, 3.6],
        },
        {
            "kind": "digital",
            "open_drain": True,
            "digital_input_low_max_v": 0.8,
            "digital_input_high_min_v": 2.0,
            "digital_input_absolute_max_v": 5.5,
            "tolerant_voltage_range_v": [0.0, 5.5],
        },
    )
    assert "SIGNAL.OPEN_DRAIN_TOLERANCE_EXCEEDED" in _ids(out_of_tolerance)


def test_architecture_helper_resolves_endpoint_ids_and_returns_structured_issue():
    architecture = {
        "components": [
            {
                "id": "mcu",
                "typed_interfaces": [{
                    "id": "gpio",
                    "kind": "digital",
                    "digital_output_low_max_v": 0.4,
                    "digital_output_high_min_v": 2.9,
                    "digital_output_high_max_v": 3.3,
                }],
            },
            {
                "id": "driver",
                "typed_interfaces": [{
                    "id": "command",
                    "kind": "digital",
                    "digital_input_low_max_v": 0.8,
                    "digital_input_high_min_v": 3.5,
                    "digital_input_absolute_max_v": 5.5,
                }],
            },
        ],
        "connections": [{
            "id": "command_link",
            "from": "mcu",
            "to": "driver",
            "from_interface_id": "gpio",
            "to_interface_id": "command",
            "classification": "control",
        }],
    }
    issues = validate_architecture_interface_semantics(architecture)
    issue = next(
        item for item in issues
        if item["id"] == "SIGNAL.DIGITAL_HIGH_THRESHOLD_INCOMPATIBLE"
    )
    assert issue["subject_type"] == "connection"
    assert issue["subject_id"] == "command_link"
    assert issue["connection_ids"] == ["command_link"]
    assert set(issue["interface_ids"]) == {"gpio", "command"}
    assert set(issue["affected_ids"]) == {"mcu", "driver"}
    assert issue["severity"] == "structural_blocker"


def test_explicit_analog_protocol_beats_generic_normalized_data_kind():
    issues = validate_endpoint_signal_compatibility(
        {
            "id": "analog_source",
            "interface_kind": "analog",
            "kind": "signal",
            "protocol": "analog",
            "signal_roles": ["ANALOG"],
            "confidence": 0.98,
        },
        {
            "id": "normalized_adc_node",
            "interface_kind": "data",
            "kind": "signal",
            "protocol": "analog",
            "signal_roles": ["ANALOG"],
            "confidence": 0.98,
        },
        include_unknown=True,
    )
    assert "SIGNAL.TYPE_INCOMPATIBLE" not in _ids(issues)
    assert "SIGNAL.ANALOG_CHARACTERISTICS_UNKNOWN" in _ids(issues)


def test_generic_information_endpoints_are_verification_not_silent_digital():
    issues = validate_endpoint_signal_compatibility(
        {"id": "legacy_out", "interface_kind": "data", "kind": "signal"},
        {"id": "legacy_in", "interface_kind": "data", "kind": "signal"},
        include_unknown=True,
    )
    assert _ids(issues) == {"SIGNAL.MODE_UNVERIFIED"}
    assert issues[0]["severity"] == "verification"


def test_low_confidence_open_drain_pullup_gap_is_verification():
    issues = validate_endpoint_signal_compatibility(
        {"kind": "digital", "open_drain": True, "confidence": 0.5},
        {"kind": "digital", "open_drain": True, "confidence": 0.5},
    )
    issue = next(
        item for item in issues
        if item["id"] == "SIGNAL.OPEN_DRAIN_PULLUP_MISSING"
    )
    assert issue["severity"] == "verification"


def test_spi_thresholds_outrank_incidental_analog_component_role():
    issues = validate_endpoint_signal_compatibility(
        {
            "id": "spi_cs_out",
            "kind": "control",
            "protocol": "spi",
            "signal_roles": ["ANALOG", "CS"],
            "digital_output_high_max_v": 1.8,
            "confidence": 0.98,
        },
        {
            "id": "spi_cs_in",
            "kind": "control",
            "protocol": "spi",
            "signal_roles": ["CS"],
            "digital_input_absolute_max_v": 2.1,
            "confidence": 0.98,
        },
    )
    assert "SIGNAL.TYPE_INCOMPATIBLE" not in _ids(issues)


def test_propeller_with_stale_actuator_role_does_not_require_electrical_driver():
    propeller = {
        "id": "propeller_set",
        "label": "proposed/unverified: Gemfan Hurricane 51466 set",
        "type": "Actuator",
        "category": "Actuator",
        "canonical_role": "actuator",
        "part_id": "propeller_part",
    }
    assert not component_requires_driver_path(propeller)


def test_motor_with_propeller_context_still_requires_driver():
    motor = {
        "id": "motor_1",
        "label": "2207 brushless motor",
        "type": "Actuator",
        "canonical_role": "motor",
        "role": "Drives the propeller",
    }
    assert component_requires_driver_path(motor)
