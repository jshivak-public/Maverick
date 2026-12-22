from __future__ import annotations

from copy import deepcopy

from architecture import service


def _model_authored_fpv_candidate():
    return {
        "mode": "architecture",
        "message": "FPV candidate",
        "questions": [],
        "architecture": {
            "title": "5-inch FPV quadcopter",
            "summary": "4S freestyle quad",
            "difficulty": "Intermediate",
            "estimated_build_time": "8 hours",
            "assumptions": [],
            "synthesis_mode": "model_authored",
            "topology_author": "maverick_generation_model",
            "materials": [
                {"id": "battery_part", "name": "4S LiPo", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "4S 2200 mAh LiPo", "why": "Power", "notes": ""},
                {"id": "fc_part", "name": "F405 FC", "category": "Controller", "quantity": 1, "required": True, "exact_part": "STM32F405 flight controller", "why": "Control", "notes": ""},
                {"id": "esc_part", "name": "4-in-1 ESC", "category": "Driver", "quantity": 1, "required": True, "exact_part": "4S 50 A 4-in-1 ESC", "why": "Motor drive", "notes": ""},
                {"id": "motor_part", "name": "2207 motors", "category": "Actuator", "quantity": 4, "required": True, "exact_part": "2207 2400 KV brushless motor", "why": "Propulsion", "notes": ""},
                {"id": "prop_part", "name": "5-inch propellers", "category": "Mechanical Load", "quantity": 4, "required": True, "exact_part": "5x4.3x3 propeller set", "why": "Thrust", "notes": ""},
                {"id": "buzzer_part", "name": "Recovery buzzer", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "VIFLY Finder 2", "why": "Recovery", "notes": ""},
            ],
            "components": [
                {"id": "battery", "label": "4S LiPo", "type": "Power Source", "layer": "power", "role": "Source", "part_id": "battery_part", "voltage": "14.8 V", "interfaces": ["VBAT"], "pins": ["VBAT", "GND"]},
                {"id": "flight_controller", "label": "STM32F405 flight controller", "type": "Controller", "layer": "compute", "role": "Flight control and buzzer command", "part_id": "fc_part", "voltage": "5 V", "interfaces": ["motor control", "buzzer output"], "pins": ["5V", "GND", "M1", "M2", "M3", "M4", "BUZ-"]},
                {"id": "esc", "label": "4-in-1 brushless ESC", "type": "Driver", "layer": "actuator", "role": "Four three-phase motor channels", "part_id": "esc_part", "voltage": "4S", "interfaces": ["DShot", "three-phase output"], "pins": ["VBAT", "GND", "M1", "M2", "M3", "M4", "A", "B", "C"]},
                {"id": "motor_bank", "label": "Four 2207 brushless motors", "type": "Actuator", "layer": "actuator", "role": "Propulsion motor bank", "part_id": "motor_part", "voltage": "4S", "interfaces": ["three-phase input", "shaft output"], "pins": ["A", "B", "C"], "quantity": 4},
                {"id": "propeller_set", "label": "Four 5-inch propellers", "type": "Mechanical Load", "layer": "mechanical", "role": "Propeller load set", "part_id": "prop_part", "voltage": "", "interfaces": ["motor shaft coupling"], "pins": [], "quantity": 4},
                {"id": "recovery_buzzer", "label": "VIFLY Finder 2 recovery buzzer module", "type": "Actuator", "layer": "actuator", "role": "Self-powered lost-model recovery buzzer", "part_id": "buzzer_part", "voltage": "5 V operating input", "interfaces": ["buzzer control"], "pins": ["5V", "GND", "BEEP"]},
            ],
            "connections": [
                {"id": "battery_to_esc", "from": "battery", "to": "esc", "label": "VBAT", "interface": "power", "wire_kind": "power", "from_pin": "VBAT", "to_pin": "VBAT", "wire": "12 AWG", "kind": "resource"},
                {"id": "battery_return_to_esc", "from": "battery", "to": "esc", "label": "GND", "interface": "return", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND", "wire": "12 AWG", "kind": "resource"},
                {"id": "battery_to_fc", "from": "battery", "to": "flight_controller", "label": "VBAT", "interface": "power", "wire_kind": "power", "from_pin": "VBAT", "to_pin": "VBAT", "wire": "18 AWG", "kind": "resource"},
                {"id": "battery_return_to_fc", "from": "battery", "to": "flight_controller", "label": "GND", "interface": "return", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND", "wire": "18 AWG", "kind": "resource"},
                {"id": "fc_to_esc", "from": "flight_controller", "to": "esc", "label": "DShot M1-M4", "interface": "control", "wire_kind": "data", "from_pin": "M1-M4", "to_pin": "M1-M4", "wire": "signal harness", "kind": "control"},
                {"id": "esc_to_motors", "from": "esc", "to": "motor_bank", "label": "Three-phase motor outputs", "interface": "three-phase drive", "wire_kind": "power", "from_pin": "A/B/C x4", "to_pin": "A/B/C x4", "wire": "motor phase wires", "kind": "resource"},
                {"id": "fc_to_buzzer_control", "from": "flight_controller", "to": "recovery_buzzer", "label": "BUZZER CONTROL", "interface": "control", "wire_kind": "data", "from_pin": "BUZ-", "to_pin": "BEEP", "wire": "signal", "kind": "control"},
                {"id": "fc_to_buzzer_power", "from": "flight_controller", "to": "recovery_buzzer", "label": "5V", "interface": "power", "wire_kind": "power", "from_pin": "5V", "to_pin": "5V", "wire": "22 AWG", "kind": "resource"},
                {"id": "fc_to_buzzer_return", "from": "flight_controller", "to": "recovery_buzzer", "label": "GND", "interface": "return", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND", "wire": "22 AWG", "kind": "resource"},
            ],
            "workflow_steps": [],
            "validation_requirements": [{"id": "verify", "requirement": "Verify final assembly", "status": "passed", "reason": "Fixture"}],
            "safety_notes": [],
            "next_steps": [],
        },
    }


def test_model_authored_first_pass_completes_only_unambiguous_motor_prop_relation():
    candidate = _model_authored_fpv_candidate()
    prepared = service.preprocess_architecture_for_validation(deepcopy(candidate["architecture"]))

    mechanical = [
        edge for edge in prepared["connections"]
        if edge.get("wire_kind") == "mechanical"
        and {edge.get("from"), edge.get("to")} == {"motor_bank", "propeller_set"}
    ]
    assert len(mechanical) == 1
    assert prepared["normalization_authority"] == "representation_and_mandatory_relation_completion"
    assert mechanical[0].get("inferred") is True


def test_raw_missing_paths_are_not_frozen_as_stale_pre_gate_blockers():
    issues = service.collect_pre_gate_architecture_issues(_model_authored_fpv_candidate())
    text = "\n".join(str(item) for item in issues)
    assert "Mechanical path missing" not in text
    assert "Load driver path missing" not in text


def test_final_repaired_graph_has_no_propeller_or_recovery_buzzer_role_blocker():
    candidate = _model_authored_fpv_candidate()
    prepared = service.preprocess_architecture_for_validation(deepcopy(candidate["architecture"]))
    screened = service.run_production_electronic_engine(prepared)
    role_issues = service.validate_role_paths(screened)
    text = "\n".join(role_issues)
    assert "5-inch propellers" not in text
    assert "recovery buzzer" not in text.lower()
    buzzer = next(item for item in screened["components"] if item.get("id") == "recovery_buzzer")
    assert service.component_is_self_contained_powered_module(buzzer)


def test_raw_buzzer_without_integrated_driver_still_blocks():
    architecture = {
        "components": [
            {"id": "controller", "label": "MCU", "type": "Controller", "role": "Controller", "pins": ["GPIO"]},
            {"id": "raw_buzzer", "label": "Raw passive piezo buzzer", "type": "Actuator", "role": "Sound load", "pins": ["+", "-"]},
        ],
        "connections": [
            {"id": "gpio", "from": "controller", "to": "raw_buzzer", "wire_kind": "data", "label": "GPIO"},
        ],
    }
    text = "\n".join(service.validate_role_paths(architecture))
    assert "Load driver path missing: Raw passive piezo buzzer" in text


def test_ambiguous_propeller_pairing_is_not_invented():
    architecture = {
        "synthesis_mode": "model_authored",
        "topology_author": "maverick_generation_model",
        "components": [
            {"id": "motor_left", "label": "Brushless motor", "type": "Actuator", "role": "Motor"},
            {"id": "motor_right", "label": "Brushless motor", "type": "Actuator", "role": "Motor"},
            {"id": "propeller", "label": "Propeller", "type": "Mechanical Load", "role": "Propeller"},
        ],
        "connections": [],
        "workflow_steps": [],
    }
    prepared = service.preprocess_architecture_for_validation(deepcopy(architecture))
    assert not any(edge.get("wire_kind") == "mechanical" for edge in prepared.get("connections", []))
    assert any("Mechanical path missing" in issue for issue in service.validate_role_paths(prepared))


def test_stale_actuator_role_on_brand_named_propeller_is_normalized_to_mechanical_load():
    architecture = {
        "synthesis_mode": "model_authored",
        "topology_author": "maverick_generation_model",
        "components": [
            {
                "id": "motor_bank",
                "label": "Four 2207 brushless motors",
                "type": "Actuator",
                "category": "Actuator",
                "canonical_role": "motor",
                "role": "Four-motor propulsion bank",
                "quantity": 4,
                "part_id": "motor_part",
            },
            {
                "id": "propeller_set",
                "label": "proposed/unverified: Gemfan Hurricane 51466 set",
                "type": "Actuator",
                "category": "Actuator",
                "canonical_role": "actuator",
                "role": "Passive thrust-producing propeller set",
                "quantity": 4,
                "part_id": "propeller_part",
            },
        ],
        "connections": [],
        "workflow_steps": [],
    }

    prepared = service.preprocess_architecture_for_validation(deepcopy(architecture))
    propeller = next(item for item in prepared["components"] if item.get("id") == "propeller_set")
    assert service.component_kind(propeller) == "mechanical_load"
    assert propeller.get("type") == "Mechanical Load"
    assert any(
        edge.get("wire_kind") == "mechanical"
        and {edge.get("from"), edge.get("to")} == {"motor_bank", "propeller_set"}
        for edge in prepared.get("connections", [])
    )
    role_text = "\n".join(service.validate_role_paths(prepared))
    assert "Gemfan Hurricane 51466" not in role_text


def test_lost_model_buzzer_with_supply_return_and_buz_minus_is_active_module():
    architecture = {
        "synthesis_mode": "model_authored",
        "topology_author": "maverick_generation_model",
        "components": [
            {
                "id": "flight_controller",
                "label": "STM32F405 flight controller",
                "type": "Controller",
                "role": "Flight controller with 5 V rail and buzzer output",
                "pins": ["5V", "GND", "BUZ-"],
            },
            {
                "id": "lost_model_buzzer",
                "label": "Lost-model buzzer",
                "type": "Actuator",
                "category": "Actuator",
                "canonical_role": "actuator",
                "role": "Lost-model recovery beeper",
                "pins": ["5V", "GND", "BUZ-"],
                "interfaces": ["buzzer control"],
            },
        ],
        "connections": [
            {"id": "buzzer_5v", "from": "flight_controller", "to": "lost_model_buzzer", "from_pin": "5V", "to_pin": "5V", "wire_kind": "power", "label": "5V"},
            {"id": "buzzer_gnd", "from": "flight_controller", "to": "lost_model_buzzer", "from_pin": "GND", "to_pin": "GND", "wire_kind": "power", "label": "GND"},
            {"id": "buzzer_control", "from": "flight_controller", "to": "lost_model_buzzer", "from_pin": "BUZ-", "to_pin": "BUZ-", "wire_kind": "data", "label": "BUZZER_CONTROL"},
        ],
        "workflow_steps": [],
    }

    prepared = service.preprocess_architecture_for_validation(deepcopy(architecture))
    buzzer = next(item for item in prepared["components"] if item.get("id") == "lost_model_buzzer")
    assert buzzer.get("self_contained_powered_module") is True
    assert service.component_is_self_contained_powered_module(buzzer) is True
    role_text = "\n".join(service.validate_role_paths(prepared))
    assert "Lost-model buzzer" not in role_text


def test_two_terminal_raw_lost_model_piezo_still_requires_driver():
    architecture = {
        "components": [
            {"id": "controller", "label": "MCU", "type": "Controller", "pins": ["GPIO"]},
            {
                "id": "raw_buzzer",
                "label": "Lost-model passive piezo buzzer",
                "type": "Actuator",
                "canonical_role": "actuator",
                "pins": ["+", "-"],
            },
        ],
        "connections": [
            {"id": "gpio", "from": "controller", "to": "raw_buzzer", "wire_kind": "data", "label": "GPIO"},
        ],
    }
    role_text = "\n".join(service.validate_role_paths(architecture))
    assert "Load driver path missing: Lost-model passive piezo buzzer" in role_text
