from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from architecture.electronic_engine import run_electronic_engine
from architecture.electronic_rules import validate_required_material_graph_coverage
from architecture.first_pass_defaults import apply_first_pass_engineering_defaults
from architecture.service import validate_generic_build_readiness


BACKEND = Path(__file__).resolve().parent


def _fixture(name: str):
    payload = json.loads((BACKEND / "fixtures" / name).read_text(encoding="utf-8"))
    return deepcopy(payload.get("architecture") or payload)


def test_first_pass_selects_wheel_and_chassis_and_preserves_alternatives_as_options():
    architecture = apply_first_pass_engineering_defaults(
        _fixture("rover_first_pass_auditor_regression_raw.json")
    )
    materials = {item["id"]: item for item in architecture["materials"]}

    for material_id in ("wheel", "chassis"):
        material = materials[material_id]
        assert material["selected_status"] == "selected"
        assert material["exact_part"]
        assert not material["exact_part"].lower().startswith(("tbd", "unselected", "selection pending"))
        assert material["provisional_selection"] is True
        assert material["verification_status"] == "unverified"

    readiness = validate_generic_build_readiness({"architecture": architecture, "questions": []})
    assert not any("Unresolved BOM choice: wheel" in issue for issue in readiness)
    assert not any("Unresolved BOM choice: chassis" in issue for issue in readiness)


def test_first_pass_materializes_bulk_capacitors_at_each_motor_driver_and_sizes_source():
    architecture = apply_first_pass_engineering_defaults(
        _fixture("rover_7_blocker_raw.json")
    )
    materials = {item["id"]: item for item in architecture["materials"]}
    bulk = materials["bulk_capacitor"]
    assert bulk["selected_status"] == "selected"
    assert "1000" in bulk["exact_part"]
    assert "50 V" in bulk["exact_part"]

    capacitors = [
        component for component in architecture["components"]
        if component.get("part_id") == "bulk_capacitor"
    ]
    assert len(capacitors) == 2
    for capacitor in capacitors:
        assert len(capacitor.get("across_nets") or []) == 2
        incident = [
            edge for edge in architecture["connections"]
            if capacitor["id"] in {
                edge.get("from") or edge.get("source_component_id"),
                edge.get("to") or edge.get("target_component_id"),
            }
        ]
        assert len(incident) >= 2

    budget = architecture["power_budget"]
    assert budget["status"] == "provisional_sized"
    assert budget["continuous_current_target_a"] > 0
    assert budget["peak_current_target_a"] >= budget["continuous_current_target_a"]
    assert len(budget["options"]) == 3
    assert sum(bool(option.get("recommended")) for option in budget["options"]) == 1

    engine = run_electronic_engine(architecture)
    relevant_rules = {issue.get("rule_id") for issue in engine["issues"]}
    assert "POWER.CAPACITY_UNKNOWN" not in relevant_rules
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING" not in relevant_rules
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED" not in relevant_rules


def test_first_pass_materializes_i2c_pullup_pair_on_live_bus():
    architecture = {
        "title": "3.3 V controller with I2C sensor",
        "materials": [
            {
                "id": "i2c_pullups",
                "name": "I2C pull-up resistor pair",
                "category": "Passive",
                "quantity": 1,
                "required": True,
                "exact_part": "Selection pending",
                "selected_status": "uncertain",
            }
        ],
        "components": [
            {
                "id": "controller",
                "label": "3.3 V MCU controller",
                "type": "Controller",
                "voltage": "3.3 V",
                "pins": ["3V3", "GND", "SDA", "SCL"],
            },
            {
                "id": "sensor",
                "label": "I2C sensor",
                "type": "Sensor",
                "voltage": "3.3 V",
                "pins": ["VDD", "GND", "SDA", "SCL"],
            },
        ],
        "connections": [
            {
                "id": "sensor_power",
                "from": "controller",
                "to": "sensor",
                "from_pin": "3V3",
                "to_pin": "VDD",
                "net_id": "3V3_LOGIC",
                "label": "3V3_LOGIC",
                "classification": "positive_power",
                "wire_kind": "power",
            },
            {
                "id": "sensor_ground",
                "from": "controller",
                "to": "sensor",
                "from_pin": "GND",
                "to_pin": "GND",
                "net_id": "GND_COMMON",
                "label": "GND_COMMON",
                "classification": "ground_return",
                "wire_kind": "power",
            },
            {
                "id": "i2c_sda",
                "from": "controller",
                "to": "sensor",
                "from_pin": "SDA",
                "to_pin": "SDA",
                "net_id": "I2C_SDA",
                "label": "I2C_SDA",
                "protocol": "i2c",
                "wire_kind": "data",
                "signal_role": "SDA",
            },
            {
                "id": "i2c_scl",
                "from": "controller",
                "to": "sensor",
                "from_pin": "SCL",
                "to_pin": "SCL",
                "net_id": "I2C_SCL",
                "label": "I2C_SCL",
                "protocol": "i2c",
                "wire_kind": "data",
                "signal_role": "SCL",
            },
        ],
    }

    repaired = apply_first_pass_engineering_defaults(architecture)
    material = repaired["materials"][0]
    assert material["selected_status"] == "selected"
    assert "4.7 kΩ" in material["exact_part"]

    pullups = [component for component in repaired["components"] if component.get("part_id") == "i2c_pullups"]
    assert len(pullups) == 1
    pullup_id = pullups[0]["id"]
    incident = [
        edge for edge in repaired["connections"]
        if pullup_id in {
            edge.get("from") or edge.get("source_component_id"),
            edge.get("to") or edge.get("target_component_id"),
        }
    ]
    assert len(incident) == 3
    assert {edge.get("net_id") for edge in incident} == {"3V3_LOGIC", "I2C_SDA", "I2C_SCL"}

    coverage = validate_required_material_graph_coverage(repaired)
    assert not any(issue.get("rule_id") in {
        "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING",
        "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED",
    } for issue in coverage)


def test_first_pass_models_drive_safety_contactor_as_series_switch_and_completes_coil_return():
    architecture = {
        "title": "24 V rover with fail-safe drive contactor",
        "materials": [],
        "components": [
            {
                "id": "battery",
                "label": "24 V battery",
                "type": "Power Source",
                "pins": ["BAT+", "BAT-"],
                "voltage": "24 V",
            },
            {
                "id": "distribution",
                "label": "24 V protected power distribution",
                "type": "Power Distribution",
                "pins": ["IN+", "GND", "SAFETY+", "DRIVE+"],
            },
            {
                "id": "watchdog",
                "label": "Independent hardware watchdog interlock",
                "type": "Safety",
                "pins": ["VIN", "GND", "SAFE_OUT"],
                "role": "Drops contactor permission when the controller heartbeat is lost.",
            },
            {
                "id": "drive_safety_contactor",
                "label": "Drive safety contactor",
                "type": "Driver",
                "pins": ["LINE", "LOAD", "COIL+", "COIL-"],
                "role": "Switches the protected drive rail only while the safety chain is healthy.",
            },
            {
                "id": "motor_driver",
                "label": "Dual motor driver",
                "type": "Driver",
                "pins": ["VIN", "GND", "PWM", "OUT1", "OUT2"],
            },
            {
                "id": "controller",
                "label": "Motion controller",
                "type": "Controller",
                "pins": ["5V", "GND", "PWM"],
            },
            {
                "id": "motor",
                "label": "DC drive motor",
                "type": "Actuator",
                "pins": ["M+", "M-"],
            },
        ],
        "connections": [
            {
                "id": "battery_positive",
                "from": "battery",
                "to": "distribution",
                "from_pin": "BAT+",
                "to_pin": "IN+",
                "label": "24V_FUSED",
                "net_id": "24V_FUSED",
                "classification": "positive_power",
                "wire_kind": "power",
            },
            {
                "id": "battery_return",
                "from": "battery",
                "to": "distribution",
                "from_pin": "BAT-",
                "to_pin": "GND",
                "label": "GND_COMMON",
                "net_id": "GND_COMMON",
                "classification": "ground_return",
                "wire_kind": "power",
            },
            {
                "id": "watchdog_supply",
                "from": "distribution",
                "to": "watchdog",
                "from_pin": "SAFETY+",
                "to_pin": "VIN",
                "label": "24V_SAFETY",
                "net_id": "24V_SAFETY",
                "classification": "positive_power",
                "wire_kind": "power",
            },
            {
                "id": "watchdog_return",
                "from": "distribution",
                "to": "watchdog",
                "from_pin": "GND",
                "to_pin": "GND",
                "label": "GND_COMMON",
                "net_id": "GND_COMMON",
                "classification": "ground_return",
                "wire_kind": "power",
            },
            {
                "id": "contactor_line",
                "from": "distribution",
                "to": "drive_safety_contactor",
                "from_pin": "DRIVE+",
                "to_pin": "LINE",
                "label": "24V_DRIVE_FUSED",
                "net_id": "24V_DRIVE_FUSED",
                "classification": "positive_power",
                "wire_kind": "power",
            },
            {
                "id": "contactor_load",
                "from": "drive_safety_contactor",
                "to": "motor_driver",
                "from_pin": "LOAD",
                "to_pin": "VIN",
                "label": "24V_DRIVE_ENABLED",
                "net_id": "24V_DRIVE_ENABLED",
                "classification": "positive_power",
                "wire_kind": "power",
            },
            {
                "id": "driver_return",
                "from": "distribution",
                "to": "motor_driver",
                "from_pin": "GND",
                "to_pin": "GND",
                "label": "GND_COMMON",
                "net_id": "GND_COMMON",
                "classification": "ground_return",
                "wire_kind": "power",
            },
            {
                "id": "driver_control",
                "from": "controller",
                "to": "motor_driver",
                "from_pin": "PWM",
                "to_pin": "PWM",
                "label": "DRIVE_PWM",
                "classification": "control",
                "wire_kind": "signal",
                "protocol": "pwm",
            },
            {
                "id": "driver_output",
                "from": "motor_driver",
                "to": "motor",
                "from_pin": "OUT1/OUT2",
                "to_pin": "M+/M-",
                "label": "MOTOR_OUTPUT",
                "classification": "positive_power",
                "wire_kind": "power",
            },
        ],
    }

    repaired = apply_first_pass_engineering_defaults(architecture)
    contactor = next(item for item in repaired["components"] if item["id"] == "drive_safety_contactor")
    assert contactor["type"] == "Power Switch"
    assert contactor["driver"] is False
    assert contactor["coil_control_status"] == "provisional_connected"
    assert len(contactor["design_options"]) == 3
    assert sum(bool(option.get("recommended")) for option in contactor["design_options"]) == 1

    incident = [
        edge for edge in repaired["connections"]
        if "drive_safety_contactor" in {
            edge.get("from") or edge.get("from_component_id"),
            edge.get("to") or edge.get("to_component_id"),
        }
    ]
    assert any(edge.get("to_pin") == "COIL+" for edge in incident)
    assert any(edge.get("to_pin") == "COIL-" and edge.get("classification") == "ground_return" for edge in incident)

    engine = run_electronic_engine(repaired)
    contactor_issues = {
        issue.get("rule_id")
        for issue in engine["issues"]
        if issue.get("subject_id") == "drive_safety_contactor"
    }
    assert "POWER.MISSING_RETURN" not in contactor_issues
    assert "DRIVER.MISSING_POWER" not in contactor_issues


def test_first_pass_does_not_energize_contactor_without_safety_authority_and_returns_options():
    architecture = {
        "title": "24 V contactor draft",
        "materials": [],
        "components": [
            {"id": "battery", "label": "24 V battery", "type": "Power Source", "pins": ["+", "-"]},
            {"id": "contactor", "label": "Drive safety contactor", "type": "Driver", "pins": ["LINE", "LOAD", "COIL+", "COIL-"]},
            {"id": "load", "label": "Motor distribution", "type": "Power Distribution", "pins": ["IN+"]},
        ],
        "connections": [
            {"id": "line", "from": "battery", "to": "contactor", "from_pin": "+", "to_pin": "LINE", "label": "24V", "classification": "positive_power"},
            {"id": "load", "from": "contactor", "to": "load", "from_pin": "LOAD", "to_pin": "IN+", "label": "24V_SWITCHED", "classification": "positive_power"},
        ],
    }
    repaired = apply_first_pass_engineering_defaults(architecture)
    contactor = next(item for item in repaired["components"] if item["id"] == "contactor")
    assert contactor["coil_control_status"] == "provisional_option_required"
    assert contactor["power_requirements"]["requires_positive_supply"] is False
    assert contactor["power_requirements"]["requires_return"] is False
    assert not any(edge.get("to") == "contactor" and edge.get("to_pin") == "COIL+" for edge in repaired["connections"])
    assert contactor["design_options"][0]["recommended"] is True


def test_first_pass_materializes_ordinary_esc_input_capacitor_language_after_harness_completion():
    architecture = {
        "title": "4S FPV power stage",
        "materials": [
            {
                "id": "bom_capacitor",
                "name": "Low-ESR electrolytic capacitor for ESC battery input",
                "category": "Passive",
                "quantity": 1,
                "required": True,
                "exact_part": "Value and voltage rating per ESC datasheet",
                "why": "Limits battery-lead voltage transients.",
                "notes": "Install across VBAT_FUSED and GND_ESC at the ESC input.",
            }
        ],
        "components": [
            {
                "id": "battery_4s",
                "label": "4S LiPo battery",
                "type": "Power Source",
                "role": "source",
                "pins": ["BAT+", "BAT-"],
                "voltage": "14.8 V nominal, 16.8 V full",
            },
            {
                "id": "esc_4in1",
                "label": "4-in-1 ESC",
                "type": "Motor Driver",
                "role": "propulsion motor driver",
                "pins": ["VBAT", "GND", "M1", "M2", "M3", "M4"],
                "voltage": "4S",
            },
        ],
        "connections": [
            {
                "id": "esc_positive",
                "from": "battery_4s",
                "to": "esc_4in1",
                "from_pin": "BAT+",
                "to_pin": "VBAT",
                "net_id": "VBAT_FUSED",
                "label": "VBAT_FUSED",
                "classification": "positive_power",
                "wire_kind": "power",
            },
            {
                "id": "esc_return",
                "from": "battery_4s",
                "to": "esc_4in1",
                "from_pin": "BAT-",
                "to_pin": "GND",
                "net_id": "GND_ESC",
                "label": "GND_ESC",
                "classification": "ground_return",
                "wire_kind": "power",
            },
        ],
    }

    repaired = apply_first_pass_engineering_defaults(architecture)
    capacitors = [
        component for component in repaired["components"]
        if component.get("part_id") == "bom_capacitor"
    ]
    assert len(capacitors) == 1
    capacitor = capacitors[0]
    assert capacitor["target_component_id"] == "esc_4in1"
    assert capacitor["across_nets"] == ["VBAT_FUSED", "GND_ESC"]
    assert any("adjacent" in item.lower() and "esc_4in1" in item for item in capacitor["placement_constraints"])
    assert capacitor["provisional_selection"] is True

    incident = [
        edge for edge in repaired["connections"]
        if capacitor["id"] in {edge.get("from"), edge.get("to")}
    ]
    assert {edge.get("net_id") for edge in incident} == {"VBAT_FUSED", "GND_ESC"}
    assert {edge.get("to_pin") for edge in incident} == {"+", "-"}

    issues = validate_required_material_graph_coverage(repaired)
    assert not any(issue.get("rule_id") in {
        "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING",
        "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED",
    } for issue in issues)
