from __future__ import annotations

from architecture.electronic_engine import run_electronic_engine
from architecture.electronic_model import normalize_electronic_architecture
from architecture.electronic_rules import (
    validate_electronic_architecture,
    validate_interface_compatibility_contracts,
)
from architecture.service import collect_architecture_issues


def _endpoint(interface_id: str, kind: str, direction: str, **facts):
    return {
        "id": interface_id,
        "name": interface_id,
        "pin": interface_id,
        "kind": kind,
        "interface_kind": kind,
        "direction": direction,
        **facts,
    }


def _signal_architecture(*, confidence: float = 1.0):
    return {
        "components": [
            {
                "id": "compute",
                "label": "Linux compute",
                "type": "Computer",
                "optional": True,
                "canonical_role": "compute",
                "typed_interfaces": [],
            },
            {
                "id": "rt_mcu",
                "label": "STM32 real-time MCU",
                "type": "Load",
                "optional": True,
                "voltage": "24 V supply",
                "typed_interfaces": [_endpoint(
                    "gpio_out",
                    "digital",
                    "output",
                    digital_output_low_max_v=0.4,
                    digital_output_high_min_v=2.7,
                    digital_output_high_max_v=3.3,
                    confidence=confidence,
                )],
            },
            {
                "id": "motor_driver",
                "label": "Four-channel motor driver",
                "type": "Driver",
                "optional": True,
                "typed_interfaces": [_endpoint(
                    "command_in",
                    "digital",
                    "input",
                    digital_input_low_max_v=0.8,
                    digital_input_high_min_v=3.5,
                    digital_input_absolute_max_v=5.5,
                    confidence=confidence,
                )],
            },
        ],
        "connections": [{
            "id": "driver_command",
            "from": "rt_mcu",
            "to": "motor_driver",
            "from_interface_id": "gpio_out",
            "to_interface_id": "command_in",
            "classification": "control",
        }],
    }


def _rule_ids(issues):
    return {str(issue.get("rule_id") or issue.get("id")) for issue in issues}


def test_authoritative_engine_normalizes_roles_and_endpoint_semantics():
    result = run_electronic_engine(_signal_architecture())
    components = {
        component["id"]: component
        for component in result["architecture"]["components"]
    }

    assert components["rt_mcu"]["canonical_role"] == "controller"
    assert components["motor_driver"]["canonical_role"] == "motor_driver"
    gpio = components["rt_mcu"]["typed_interfaces"][0]
    assert gpio["digital_output_high_min_v"] == 2.7
    assert gpio["signal_semantics_version"] == "1.0"
    assert "logic_voltage_v" not in gpio


def test_engine_gates_proven_signal_mismatch_and_downgrades_low_confidence():
    proven = run_electronic_engine(_signal_architecture(confidence=1.0))
    proven_issue = next(
        issue for issue in proven["issues"]
        if issue.get("rule_id") == "SIGNAL.DIGITAL_HIGH_THRESHOLD_INCOMPATIBLE"
    )
    assert proven_issue["severity"] == "structural_blocker"

    uncertain = run_electronic_engine(_signal_architecture(confidence=0.5))
    uncertain_issue = next(
        issue for issue in uncertain["issues"]
        if issue.get("rule_id") == "SIGNAL.DIGITAL_HIGH_THRESHOLD_INCOMPATIBLE"
    )
    assert uncertain_issue["severity"] == "verification"


def test_engine_accepts_contained_analog_range_independent_of_supply_voltage():
    result = run_electronic_engine({
        "components": [
            {
                "id": "monitor",
                "label": "24 V current monitor",
                "type": "Sensor",
                "voltage": "24 V supply",
                "optional": True,
                "typed_interfaces": [_endpoint(
                    "monitor_out",
                    "analog",
                    "output",
                    analog_output_min_v=0.0,
                    analog_output_max_v=3.0,
                )],
            },
            {
                "id": "adc",
                "label": "ADC input channel",
                "type": "Sensor",
                "voltage": "5 V supply",
                "optional": True,
                "typed_interfaces": [_endpoint(
                    "adc_in",
                    "analog",
                    "input",
                    analog_input_min_v=0.0,
                    analog_input_max_v=5.0,
                    analog_input_absolute_max_v=5.5,
                )],
            },
        ],
        "connections": [{
            "id": "monitor_signal",
            "from": "monitor",
            "to": "adc",
            "from_interface_id": "monitor_out",
            "to_interface_id": "adc_in",
            "classification": "signal",
        }],
    })

    assert not (
        _rule_ids(result["issues"])
        & {
            "SIGNAL.ANALOG_INPUT_RANGE_INCOMPATIBLE",
            "SIGNAL.ANALOG_ABSOLUTE_MAX_EXCEEDED",
        }
    )


def test_engine_checks_open_drain_pullup_against_endpoint_tolerance():
    architecture = _signal_architecture()
    architecture["components"][0]["typed_interfaces"] = [_endpoint(
        "gpio_out",
        "digital",
        "output",
        open_drain=True,
        pullup_voltage_v=5.0,
        digital_output_low_max_v=0.4,
        tolerant_voltage_range_v=[0.0, 3.6],
    )]
    architecture["components"][1]["typed_interfaces"] = [_endpoint(
        "command_in",
        "digital",
        "input",
        open_drain=True,
        digital_input_low_max_v=0.8,
        digital_input_high_min_v=2.0,
        digital_input_absolute_max_v=5.5,
        tolerant_voltage_range_v=[0.0, 5.5],
    )]

    result = run_electronic_engine(architecture)
    issue = next(
        item for item in result["issues"]
        if item.get("rule_id") == "SIGNAL.OPEN_DRAIN_TOLERANCE_EXCEEDED"
    )
    assert issue["severity"] == "structural_blocker"


def test_active_cooling_fan_keeps_power_and_return_without_becoming_load():
    result = run_electronic_engine({
        "components": [
            {
                "id": "battery",
                "label": "12 V battery pack",
                "type": "Power Source",
                "capabilities": ["provides_power", "energy_storage"],
                "typed_interfaces": [
                    _endpoint(
                        "battery_pos", "power_source", "output",
                        voltage_domain=12.0,
                    ),
                    _endpoint(
                        "battery_gnd", "ground", "passive",
                        voltage_domain=0.0,
                    ),
                ],
            },
            {
                "id": "compute_fan",
                "label": "Active cooling fan",
                "type": "Thermal Support",
                "capabilities": [
                    "cooling_fan",
                    "thermal_management",
                    "consumes_power",
                    "requires_positive_supply",
                    "requires_return",
                ],
                "power_requirements": {
                    "requires_positive_supply": True,
                    "requires_return": True,
                },
                "typed_interfaces": [
                    _endpoint(
                        "fan_vin", "power_input", "input",
                        voltage_domain=12.0,
                    ),
                    _endpoint(
                        "fan_gnd", "ground", "passive",
                        voltage_domain=0.0,
                    ),
                    _endpoint("fan_thermal", "thermal", "passive"),
                    _endpoint("fan_mount", "mechanical", "passive"),
                ],
            },
        ],
        "connections": [
            {
                "id": "fan_positive",
                "from": "battery",
                "to": "compute_fan",
                "from_interface_id": "battery_pos",
                "to_interface_id": "fan_vin",
                "classification": "positive_power",
            },
            {
                "id": "fan_return",
                "from": "compute_fan",
                "to": "battery",
                "from_interface_id": "fan_gnd",
                "to_interface_id": "battery_gnd",
                "classification": "ground",
            },
            {
                "id": "fan_thermal_path",
                "from": "compute",
                "to": "compute_fan",
                "from_interface_id": "compute_thermal_surface",
                "to_interface_id": "fan_thermal",
                "classification": "thermal",
                "relationship_type": "thermal_interface",
            },
            {
                "id": "fan_mount",
                "from": "compute_fan",
                "to": "compute",
                "from_interface_id": "fan_mount",
                "to_interface_id": "compute_cooler_mount",
                "classification": "mechanical",
                "relationship_type": "mechanical_mount",
            },
        ],
    })
    fan = next(
        component for component in result["architecture"]["components"]
        if component["id"] == "compute_fan"
    )
    fan_blockers = {
        issue.get("rule_id")
        for issue in result["structural_blockers"]
        if issue.get("subject_id") == "compute_fan"
    }

    assert fan["canonical_role"] == "thermal_support"
    assert "POWER.MISSING_POSITIVE" not in fan_blockers
    assert "POWER.MISSING_RETURN" not in fan_blockers
    assert not any(rule_id.startswith("DRIVER.") for rule_id in fan_blockers)


def test_full_service_path_prefers_canonical_roles_over_legacy_load_labels():
    result = {
        "mode": "architecture",
        "message": "Canonical roles own topology semantics.",
        "questions": [],
        "architecture": {
            "title": "Role compatibility fixture",
            "summary": "MCU and encoder have stale legacy Load labels.",
            "materials": [],
            "components": [
                {
                    "id": "rt_mcu",
                    "label": "Real-time MCU",
                    "type": "Load",
                    "canonical_role": "controller",
                    "optional": True,
                    "typed_interfaces": [],
                },
                {
                    "id": "wheel_encoder",
                    "label": "Quadrature encoder",
                    "type": "Load",
                    "canonical_role": "sensor",
                    "optional": True,
                    "typed_interfaces": [],
                },
            ],
            "connections": [],
            "validation_requirements": [],
        },
    }

    issues = collect_architecture_issues(result)
    rendered = "\n".join(str(item) for item in issues)
    assert "Load driver path missing: Real-time MCU" not in rendered
    assert "Load driver path missing: Quadrature encoder" not in rendered


def test_driver_path_applicability_uses_canonical_roles_not_load_text():
    architecture = normalize_electronic_architecture({
        "components": [
            {
                "id": "controller",
                "label": "STM32 MCU that commands motor loads",
                "type": "Load",
            },
            {
                "id": "encoder",
                "label": "Quadrature wheel encoder monitoring interface",
                "type": "Load",
            },
            {
                "id": "driver",
                "label": "Dual motor driver",
                "type": "Driver",
            },
        ],
        "connections": [{
            "id": "misleading_output",
            "from": "driver",
            "to": "encoder",
            "from_pin": "M1A",
            "to_pin": "A",
            "classification": "power_transfer",
            "label": "H-bridge motor output",
        }],
    })
    issues = validate_electronic_architecture(architecture)
    missing_output_subjects = {
        issue.get("subject_id")
        for issue in issues
        if issue.get("rule_id") == "DRIVER.MISSING_OUTPUT"
    }

    assert architecture["components"][0]["canonical_role"] == "controller"
    assert architecture["components"][1]["canonical_role"] == "sensor"
    assert missing_output_subjects == {"driver"}


def test_preprocessor_family_ambiguity_is_verification_not_a_hard_conflict():
    architecture = {
        "components": [
            {
                "id": "controller",
                "typed_interfaces": [_endpoint(
                    "safe_out", "control", "output",
                    confidence=0.98,
                    source_of_truth="explicit",
                )],
            },
            {
                "id": "driver",
                "typed_interfaces": [_endpoint(
                    "safe_in", "control", "input",
                    confidence=0.98,
                    source_of_truth="explicit",
                )],
            },
        ],
        "connections": [{
            "id": "safe_command",
            "from": "controller",
            "to": "driver",
            "from_interface_id": "safe_out",
            "to_interface_id": "safe_in",
            "classification": "safety",
            "compatibility_status": "incompatible",
            "compatibility_evidence": [
                "Interface family mismatch for safety: control -> control.",
            ],
        }],
    }

    issue = validate_interface_compatibility_contracts(architecture)[0]
    assert issue["rule_id"] == "INTERFACE.INCOMPATIBLE_ENDPOINTS"
    assert issue["severity"] == "verification"


def test_direct_explicit_incompatible_status_remains_structural():
    architecture = {
        "components": [
            {"id": "source", "typed_interfaces": []},
            {"id": "sink", "typed_interfaces": []},
        ],
        "connections": [{
            "id": "proven_bad_link",
            "from": "source",
            "to": "sink",
            "classification": "data",
            "compatibility_status": "incompatible",
            "reason": "The selected endpoint constraint dimensions do not overlap.",
        }],
    }

    issue = validate_interface_compatibility_contracts(architecture)[0]
    assert issue["severity"] == "structural_blocker"


def test_legacy_endpoint_conflict_remains_verification_even_at_high_confidence():
    architecture = {
        "components": [
            {
                "id": "legacy_source",
                "typed_interfaces": [_endpoint(
                    "legacy_power", "power_output", "output",
                    family="power",
                    confidence=0.99,
                    source="legacy component.interfaces entry",
                    source_of_truth="explicit",
                )],
            },
            {
                "id": "legacy_sink",
                "typed_interfaces": [_endpoint(
                    "legacy_data", "data", "input",
                    family="data",
                    confidence=0.99,
                    source="legacy component.interfaces entry",
                    source_of_truth="explicit",
                )],
            },
        ],
        "connections": [{
            "id": "legacy_conflict",
            "from": "legacy_source",
            "to": "legacy_sink",
            "from_interface_id": "legacy_power",
            "to_interface_id": "legacy_data",
            "classification": "data",
            "compatibility_status": "incompatible",
            "compatibility_evidence": [
                "The model explicitly marked the connection incompatible.",
            ],
            "reason": "Interface family mismatch for data: power -> data.",
        }],
    }

    issue = validate_interface_compatibility_contracts(architecture)[0]
    assert issue["severity"] == "verification"


def test_authoritative_family_mismatch_remains_structural():
    architecture = {
        "components": [
            {
                "id": "source",
                "typed_interfaces": [_endpoint(
                    "power_out", "power_output", "output",
                    family="power",
                    confidence=0.99,
                    source="datasheet",
                    source_of_truth="datasheet",
                )],
            },
            {
                "id": "sink",
                "typed_interfaces": [_endpoint(
                    "data_in", "data", "input",
                    family="data",
                    confidence=0.99,
                    source="datasheet",
                    source_of_truth="datasheet",
                )],
            },
        ],
        "connections": [{
            "id": "proven_family_conflict",
            "from": "source",
            "to": "sink",
            "from_interface_id": "power_out",
            "to_interface_id": "data_in",
            "classification": "data",
            "compatibility_status": "incompatible",
            "compatibility_evidence": [
                "Interface family mismatch for data: power -> data.",
            ],
        }],
    }

    issue = validate_interface_compatibility_contracts(architecture)[0]
    assert issue["severity"] == "structural_blocker"


def test_endpoint_io_bank_domain_beats_migrated_component_logic_default():
    trace = [{
        "path": ["spi_1v8_out", "fpga", "decision_io_bank"],
        "relationship": "implements_decision",
        "root_id": "decision_io_bank",
    }]
    result = run_electronic_engine({
        "components": [
            {
                "id": "fpga",
                "type": "Controller",
                "optional": True,
                "logic_voltage_v": 3.3,
                "typed_interfaces": [_endpoint(
                    "spi_1v8_out", "data", "output",
                    protocol="spi",
                    voltage_domain=1.8,
                    digital_output_low_max_v=0.36,
                    digital_output_high_min_v=1.26,
                    digital_output_high_max_v=1.8,
                    traceability_paths=trace,
                    confidence=0.98,
                )],
            },
            {
                "id": "adc",
                "type": "Sensor",
                "optional": True,
                "typed_interfaces": [_endpoint(
                    "spi_1v8_in", "data", "input",
                    protocol="spi",
                    voltage_domain=1.8,
                    digital_input_low_max_v=0.54,
                    digital_input_high_min_v=1.26,
                    digital_input_absolute_max_v=2.1,
                    confidence=0.98,
                )],
            },
        ],
        "connections": [{
            "id": "spi_1v8",
            "from": "fpga",
            "to": "adc",
            "from_interface_id": "spi_1v8_out",
            "to_interface_id": "spi_1v8_in",
            "classification": "data",
            "protocol": "spi",
            "signal_roles": ["MOSI"],
        }],
    })

    assert "LOGIC.VOLTAGE_INCOMPATIBLE" not in _rule_ids(result["issues"])
    endpoint = result["architecture"]["components"][0]["typed_interfaces"][0]
    assert endpoint["logic_voltage_v"] == 1.8
    assert endpoint["traceability_paths"] == trace


def test_usb_vbus_composite_is_not_compared_as_ttl_logic():
    result = run_electronic_engine({
        "components": [
            {
                "id": "controller",
                "type": "Controller",
                "optional": True,
                "logic_voltage_v": 3.3,
                "typed_interfaces": [_endpoint(
                    "usb_vbus_out", "data", "bidirectional",
                    protocol="usb", voltage_domain=5.0,
                    signal_roles=["VBUS"], confidence=0.98,
                )],
            },
            {
                "id": "usb_port",
                "type": "External Interface",
                "optional": True,
                "typed_interfaces": [_endpoint(
                    "usb_vbus_in", "data", "bidirectional",
                    protocol="usb", voltage_domain=5.0,
                    signal_roles=["VBUS"], confidence=0.98,
                )],
            },
        ],
        "connections": [{
            "id": "usb_vbus",
            "from": "controller",
            "to": "usb_port",
            "from_interface_id": "usb_vbus_out",
            "to_interface_id": "usb_vbus_in",
            "classification": "data",
            "protocol": "usb",
            "signal_roles": ["D+", "D-", "GROUND", "VBUS"],
            "power_conductors": ["positive", "return"],
        }],
    })

    assert "LOGIC.VOLTAGE_INCOMPATIBLE" not in _rule_ids(result["issues"])


def test_passive_power_terminal_nominal_voltage_is_not_invented_as_withstand_rating():
    architecture = normalize_electronic_architecture({
        "components": [
            {
                "id": "wide_5v_source",
                "label": "Regulated 5 V source",
                "type": "Power source",
                "canonical_role": "power_converter",
                "optional": True,
                "typed_interfaces": [_endpoint(
                    "source_5v",
                    "power_source",
                    "output",
                    current_role="positive_output",
                    operating_voltage_domain={"min_v": 3.0, "max_v": 5.5},
                    voltage_domain={"min_v": 3.0, "max_v": 5.5},
                    confidence=1.0,
                    source_of_truth="test_fixture",
                )],
            },
            {
                "id": "pullup_pair",
                "label": "I2C pull-up resistor pair",
                "type": "Passive",
                "canonical_role": "passive_support",
                "capabilities": ["passive", "i2c_pullups"],
                "passive": True,
                "optional": True,
                "typed_interfaces": [_endpoint(
                    "pullup_rail",
                    "power_input",
                    "input",
                    current_role="positive_input",
                    signal_role="POSITIVE",
                    voltage_domain="5V",
                    confidence=1.0,
                    source_of_truth="test_fixture",
                )],
            },
        ],
        "connections": [{
            "id": "pullup_supply",
            "from": "wide_5v_source",
            "to": "pullup_pair",
            "from_interface_id": "source_5v",
            "to_interface_id": "pullup_rail",
            "classification": "positive_power",
            "power_conductors": ["positive"],
        }],
    })

    pullup = next(component for component in architecture["components"] if component["id"] == "pullup_pair")
    rail = next(interface for interface in pullup["typed_interfaces"] if interface["id"] == "pullup_rail")
    assert rail.get("voltage_rating_domain") in (None, "")

    result = run_electronic_engine(architecture)
    assert "POWER.COMPONENT_VOLTAGE_RATING_INSUFFICIENT" not in _rule_ids(result["issues"])
