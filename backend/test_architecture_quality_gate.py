"""Production quality-gate and normalization blanket regressions."""

from __future__ import annotations

from architecture import service
from architecture.capabilities import enrich_component_capabilities
from architecture.electronic_engine import run_electronic_engine
from architecture.quality_gate import evaluate_candidate_quality

# `select_better_architecture_candidate` lives in service; importing this way
# keeps the quality module free of service orchestration dependencies.


def _rule_ids(result):
    issues = result.get("issues") or []
    return {str(item.get("rule_id") or item.get("id") or "") for item in issues}


def _envelope(architecture):
    return {"mode": "architecture", "message": "test", "questions": [], "architecture": architecture}


def test_ground_only_candidate_fails_completeness_gate():
    result = _envelope({
        "materials": [{"id": "battery"}],
        "components": [
            {"id": "battery", "label": "Battery", "type": "Power Source", "capabilities": ["provides_power"]},
            {"id": "controller", "label": "Controller", "type": "Controller", "capabilities": ["controller", "requires_positive_supply", "requires_return"]},
            {"id": "motor", "label": "Motor", "type": "Actuator", "capabilities": ["actuator"]},
        ],
        "connections": [
            {"id": "g1", "from": "battery", "to": "controller", "label": "GND", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
            {"id": "g2", "from": "controller", "to": "motor", "label": "GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "-"},
        ],
        "workflow_steps": [{"order": 1, "title": "Build", "connections_to_make": ["g1", "g2"]}],
    })
    report = evaluate_candidate_quality(result, "build me a robot")
    assert report["complete"] is False
    assert {item["code"] for item in report["failures"]} & {
        "QUALITY.GROUND_ONLY_GRAPH", "QUALITY.NO_FUNCTIONAL_SIGNAL_PATH"
    }


def test_complete_controller_driver_load_candidate_passes_completeness_gate():
    result = _envelope({
        "materials": [{"id": "battery"}, {"id": "controller"}, {"id": "driver"}, {"id": "motor"}],
        "components": [
            {"id": "battery", "label": "Battery", "type": "Power Source", "capabilities": ["provides_power"]},
            {"id": "controller", "label": "Controller", "type": "Controller", "capabilities": ["controller"]},
            {"id": "driver", "label": "Motor driver", "type": "Driver", "capabilities": ["driver"]},
            {"id": "motor", "label": "Motor", "type": "Actuator", "capabilities": ["actuator"]},
        ],
        "connections": [
            {"id": "p", "from": "battery", "to": "driver", "label": "VBAT", "wire_kind": "power", "from_pin": "+", "to_pin": "VIN"},
            {"id": "g", "from": "battery", "to": "driver", "label": "GND", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
            {"id": "ctl", "from": "controller", "to": "driver", "label": "PWM", "wire_kind": "data", "from_pin": "PWM", "to_pin": "IN"},
            {"id": "out", "from": "driver", "to": "motor", "label": "MOTOR_OUT", "wire_kind": "power", "from_pin": "OUT1/OUT2", "to_pin": "+/-"},
        ],
        "workflow_steps": [{"order": 1, "title": "Build", "connections_to_make": ["p", "g", "ctl", "out"]}],
    })
    report = evaluate_candidate_quality(result, "build me a robot")
    assert report["complete"] is True


def test_brushless_motor_phase_drive_does_not_require_system_ground():
    architecture = {
        "components": [
            {"id": "battery", "label": "4S battery", "type": "Power Source", "voltage": "12-16.8V", "interfaces": ["+", "-"]},
            {"id": "aio", "label": "F4 AIO flight controller with 4-in-1 ESC", "type": "Controller", "voltage": "4S input", "interfaces": ["BAT+/GND", "M1-M4 three-phase outputs"]},
            {"id": "motor", "label": "Brushless motors", "type": "Actuator", "quantity": 4, "interfaces": ["three motor phases", "shaft"]},
        ],
        "connections": [
            {"id": "bp", "from": "battery", "to": "aio", "label": "VBAT", "wire_kind": "power", "from_pin": "+", "to_pin": "BAT+"},
            {"id": "bg", "from": "battery", "to": "aio", "label": "GND", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
            {"id": "phase", "from": "aio", "to": "motor", "label": "M1-M4_3PHASE", "wire_kind": "power", "from_pin": "M1-M4 A/B/C", "to_pin": "Phase A/B/C"},
        ],
    }
    result = run_electronic_engine(architecture)
    assert "POWER.MISSING_RETURN" not in _rule_ids(result)
    assert "POWER.MISSING_POSITIVE" not in _rule_ids(result)


def test_hbridge_motor_output_does_not_require_direct_source_return():
    architecture = {
        "components": [
            {"id": "battery", "label": "6V battery", "type": "Power Source", "voltage": "6V", "interfaces": ["+", "-"]},
            {"id": "driver", "label": "TB6612FNG H-bridge motor driver", "type": "Driver", "voltage": "6V motor supply", "interfaces": ["VM/GND", "AO1/AO2"]},
            {"id": "motor", "label": "Brushed DC motor", "type": "Actuator", "interfaces": ["motor terminals"]},
        ],
        "connections": [
            {"id": "bp", "from": "battery", "to": "driver", "label": "VM", "wire_kind": "power", "from_pin": "+", "to_pin": "VM"},
            {"id": "bg", "from": "battery", "to": "driver", "label": "GND", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
            {"id": "mo", "from": "driver", "to": "motor", "label": "LEFT_MOTOR", "wire_kind": "power", "from_pin": "AO1/AO2", "to_pin": "+/-"},
        ],
    }
    result = run_electronic_engine(architecture)
    motor_power_issues = {
        item.get("rule_id")
        for item in result.get("issues") or []
        if item.get("subject_id") == "motor"
    }
    assert "POWER.MISSING_RETURN" not in motor_power_issues
    assert "POWER.MISSING_POSITIVE" not in motor_power_issues


def test_ntc_probe_is_passive_and_has_no_independent_supply_requirement():
    component = enrich_component_capabilities({
        "id": "probe", "label": "W1209 NTC temperature probe", "type": "Sensor",
        "role": "Measures air temperature", "voltage": "Passive sensor input",
        "interfaces": ["2-wire NTC connection"], "pins": ["NTC lead 1", "NTC lead 2"],
        "part_id": "thermostat_module",
    })
    assert "passive" in component["capabilities"]
    assert component["power_requirements"]["requires_positive_supply"] is False
    assert component["power_requirements"]["requires_return"] is False


def test_isolated_passive_usb_c_cable_is_not_a_structural_blocker():
    result = run_electronic_engine({
        "components": [
            {"id": "cable", "label": "USB-C to USB-C charging cable", "type": "External Interface", "selected_status": "external", "interfaces": ["USB-C cable"]},
        ],
        "connections": [],
    })
    assert "GRAPH.ISOLATED_LIVE_COMPONENT" not in _rule_ids(result)


def test_i2c_sda_scl_survive_service_preprocessing():
    raw = _envelope({
        "materials": [],
        "components": [
            {"id": "controller", "label": "ESP32 controller", "type": "Controller", "interfaces": ["I2C"], "pins": ["SDA", "SCL"]},
            {"id": "display", "label": "I2C OLED", "type": "Display", "interfaces": ["I2C"], "pins": ["SDA", "SCL"]},
        ],
        "connections": [
            {"id": "sda", "from": "controller", "to": "display", "label": "I2C_SDA", "wire_kind": "data", "from_pin": "SDA", "to_pin": "SDA"},
            {"id": "scl", "from": "controller", "to": "display", "label": "I2C_SCL", "wire_kind": "data", "from_pin": "SCL", "to_pin": "SCL"},
        ],
        "workflow_steps": [],
    })
    normalized = service.normalize_architecture_response(raw)
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    screened = service.run_production_electronic_engine(prepared)
    ids = _rule_ids({"issues": (screened.get("validation_report") or {}).get("structural_blockers") or []})
    assert "I2C.MISSING_SDA" not in ids
    assert "I2C.MISSING_SCL" not in ids


def test_can_bias_resistor_is_not_treated_as_a_transceiver():
    component = enrich_component_capabilities({
        "id": "txd_pullup", "label": "TXD recessive pull-up resistor", "type": "Communication CAN Transceiver",
        "role": "Holds TXD high", "interfaces": ["TXCAN bias"], "pins": ["3V3", "TXD"],
    })
    assert "passive" in component["capabilities"]
    assert "physical_transceiver" not in component["capabilities"]
    assert "protocol_device" not in component["capabilities"]


def test_missing_required_filter_capacitor_remains_a_real_gap():
    material = {
        "id": "bulk_cap", "name": "470uF bulk capacitor", "category": "Passive",
        "quantity": 1, "required": True, "exact_part": "470uF 10V capacitor",
        "why": "Required bulk filtering that prevents supply collapse and instability", "notes": "Required live passive; solder directly across 5V and GND near the amplifier.",
    }
    result = run_electronic_engine({"materials": [material], "components": [], "connections": []})
    # Required capacitors are now materialized into the live graph even when
    # their owning rail cannot yet be inferred. The real blocker remains: both
    # capacitor terminals still need an unambiguous rail/return placement.
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED" in _rule_ids(result)
    assert any(component.get("id") == "bulk_cap" for component in result["architecture"]["components"])


def test_candidate_selection_prefers_complete_retry():
    first_report = {"complete": False, "failures": [{"code": "QUALITY.NO_CONNECTIONS"}], "score": 50, "metrics": {"edge_kind_counts": {}}}
    second_report = {"complete": True, "failures": [], "score": 95, "metrics": {"edge_kind_counts": {"signal": 2, "positive": 1}}}
    first = {"architecture": {"title": "first"}}
    second = {"architecture": {"title": "second"}}
    selected, _, report, name = service.select_better_architecture_candidate(
        first, [], first_report, second, [], second_report,
    )
    assert selected is second
    assert report is second_report
    assert name == "retry"



def test_temporary_first_power_protection_stays_in_bom_and_workflow_without_becoming_live_graph_blocker():
    material = {
        "id": "temporary_fused_lead",
        "name": "Inline fused first-power-up test lead",
        "category": "Safety support",
        "quantity": 1,
        "required": True,
        "exact_part": "Temporary connector lead with replaceable fuse",
        "why": "Limits fault current during first bench power-up.",
        "notes": "Temporary test item only; remove before normal operation.",
    }
    result = run_electronic_engine({"materials": [material], "components": [], "connections": []})
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING" not in _rule_ids(result)


def test_hbridge_output_wording_does_not_reclassify_physical_motor_as_driver():
    raw = _envelope({
        "materials": [
            {
                "id": "drive_motor",
                "name": "24 V worm-geared brushed drive motor",
                "category": "Live component",
                "quantity": 2,
                "required": True,
                "exact_part": "Generic 24V DC worm gear motor",
                "why": "Provides left/right differential drive.",
                "notes": "Verify shaft dimensions.",
            }
        ],
        "components": [
            {
                "id": "left_motor",
                "label": "Left 24 V geared motor",
                "type": "Actuator",
                "layer": "actuator",
                "role": "Left traction actuator",
                "part_id": "drive_motor",
                "voltage": "24V_FUSED via H-bridge output",
                "interfaces": ["Motor terminals", "Shaft"],
                "pins": ["M+", "M-", "Output shaft"],
            }
        ],
        "connections": [],
        "workflow_steps": [],
    })

    normalized = service.normalize_architecture_response(raw)
    motor = normalized["architecture"]["components"][0]

    assert motor["type"] == "Actuator"
    assert motor["category"] == "Actuator"
    assert "actuator" in motor["capabilities"]
    assert "driver" not in motor["capabilities"]


def test_rover_hbridge_motor_chain_passes_quality_gate_without_retry():
    raw = _envelope({
        "materials": [
            {"id": "battery_part", "name": "24 V battery", "category": "Power Source", "quantity": 1, "required": True},
            {"id": "controller_part", "name": "ESP32 controller", "category": "Controller", "quantity": 1, "required": True},
            {"id": "driver_part", "name": "Dual brushed DC motor driver", "category": "Driver", "quantity": 1, "required": True},
            {"id": "drive_motor", "name": "24 V worm-geared brushed drive motor", "category": "Live component", "quantity": 2, "required": True},
        ],
        "components": [
            {"id": "battery", "label": "24 V battery", "type": "Power Source", "part_id": "battery_part", "pins": ["B+", "B-"]},
            {"id": "controller", "label": "ESP32 rover controller", "type": "Controller", "part_id": "controller_part", "pins": ["PWM_L", "DIR_L", "PWM_R", "DIR_R", "GND"]},
            {"id": "motor_driver", "label": "Dual 30 A motor driver", "type": "Driver", "part_id": "driver_part", "pins": ["V+", "GND", "PWM1", "DIR1", "PWM2", "DIR2", "M1A", "M1B", "M2A", "M2B"]},
            {"id": "left_motor", "label": "Left 24 V geared motor", "type": "Actuator", "part_id": "drive_motor", "voltage": "24V_FUSED via H-bridge output", "pins": ["M+", "M-"]},
            {"id": "right_motor", "label": "Right 24 V geared motor", "type": "Actuator", "part_id": "drive_motor", "voltage": "24V_FUSED via H-bridge output", "pins": ["M+", "M-"]},
        ],
        "connections": [
            {"id": "driver_power", "from": "battery", "to": "motor_driver", "label": "24V_SW", "wire_kind": "power", "from_pin": "B+", "to_pin": "V+"},
            {"id": "driver_ground", "from": "battery", "to": "motor_driver", "label": "GND_COMMON", "wire_kind": "power", "from_pin": "B-", "to_pin": "GND"},
            {"id": "control_left", "from": "controller", "to": "motor_driver", "label": "PWM/DIR left", "wire_kind": "data", "from_pin": "PWM_L, DIR_L", "to_pin": "PWM1, DIR1"},
            {"id": "control_right", "from": "controller", "to": "motor_driver", "label": "PWM/DIR right", "wire_kind": "data", "from_pin": "PWM_R, DIR_R", "to_pin": "PWM2, DIR2"},
            {"id": "left_output", "from": "motor_driver", "to": "left_motor", "label": "MOTOR_LEFT", "interface": "Left H-bridge output", "wire_kind": "power", "from_pin": "M1A, M1B", "to_pin": "M+, M-", "wire": "12 AWG pair; nets M1A and M1B", "description": "Paired reversible motor conductors for left drive.", "kind": "resource", "direction": "output", "compatibility_status": "compatible", "reason": "Brushed motor is driven by paired H-bridge outputs."},
            {"id": "right_output", "from": "motor_driver", "to": "right_motor", "label": "MOTOR_RIGHT", "interface": "Right H-bridge output", "wire_kind": "power", "from_pin": "M2A, M2B", "to_pin": "M+, M-", "wire": "12 AWG pair; nets M2A and M2B", "description": "Paired reversible motor conductors for right drive.", "kind": "resource", "direction": "output", "compatibility_status": "compatible", "reason": "Brushed motor is driven by paired H-bridge outputs."},
        ],
        "workflow_steps": [{"order": 1, "title": "Wire drive", "connections_to_make": ["driver_power", "driver_ground", "control_left", "control_right", "left_output", "right_output"]}],
    })

    normalized = service.normalize_architecture_response(raw)
    components = {item["id"]: item for item in normalized["architecture"]["components"]}
    report = evaluate_candidate_quality(
        normalized,
        "Build a differential-drive indoor rover",
    )

    assert components["left_motor"]["type"] == "Actuator"
    assert components["right_motor"]["type"] == "Actuator"
    assert report["complete"] is True
    assert report["generation_retry_recommended"] is False
    assert not {
        "QUALITY.DRIVER_INPUT_MISSING",
        "QUALITY.DRIVER_OUTPUT_MISSING",
    } & {item["code"] for item in report["failures"]}


def test_real_motor_driver_identity_still_overrides_fused_rail_wording():
    raw = _envelope({
        "materials": [],
        "components": [
            {
                "id": "motor_driver",
                "label": "Dual brushed motor driver",
                "type": "Power Distribution",
                "role": "24V_FUSED traction power stage",
                "voltage": "24V_FUSED input",
                "interfaces": ["PWM/DIR input", "H-bridge outputs"],
            }
        ],
        "connections": [],
        "workflow_steps": [],
    })

    normalized = service.normalize_architecture_response(raw)
    driver = normalized["architecture"]["components"][0]

    assert driver["type"] == "Driver"
    assert "driver" in driver["capabilities"]


def test_fpv_stack_control_and_cvbs_paths_survive_production_quality_gate():
    """Regression for the user-reported score=100/reject FPV architecture.

    A combined FC/ESC stack is represented by separate functional nodes.  The
    FC-to-ESC M1-M4 harness is DShot control, not a U/V/W power bundle, and
    CVBS VIDEO pins are real analog conductors even when they are not named
    literal ANALOG/AOUT.
    """
    raw = _envelope({
        "materials": [
            {
                "id": "stack",
                "name": "F405 flight controller and 4-in-1 ESC stack",
                "category": "Controller/Driver PCB",
                "quantity": 1,
                "required": True,
                "exact_part": "Example F405 55A FC/ESC stack",
                "why": "Provides Betaflight control, BEC rails, and four motor drivers.",
            },
            {"id": "flight_pack", "name": "4S flight LiPo", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "4S 1500mAh LiPo"},
            {"id": "monitor_pack", "name": "3S monitor LiPo", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "3S 1500mAh LiPo"},
            {"id": "motor_part", "name": "Brushless motor", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "2207 brushless motor"},
            {"id": "camera_part", "name": "Analog FPV camera", "category": "Sensor", "quantity": 1, "required": True, "exact_part": "CVBS FPV camera"},
            {"id": "vtx_part", "name": "Analog VTX", "category": "Communication", "quantity": 1, "required": True, "exact_part": "5.8GHz analog VTX"},
            {"id": "monitor_part", "name": "FPV monitor", "category": "Display", "quantity": 1, "required": True, "exact_part": "5.8GHz FPV monitor"},
        ],
        "components": [
            {"id": "flight_battery", "label": "4S flight battery", "type": "Power Source", "part_id": "flight_pack", "voltage": "14.8V nominal, 16.8V full", "interfaces": ["XT60"], "pins": ["XT60_POS", "XT60_NEG"]},
            {"id": "esc", "label": "55A 4-in-1 ESC", "type": "Driver", "part_id": "stack", "voltage": "VBAT 13.2-16.8V", "interfaces": ["VBAT/GND input", "FC harness signal inputs", "M1-M4 three-phase outputs"], "pins": ["VBAT", "GND", "S1-S4", "M1_A_B_C"]},
            {"id": "flight_controller", "label": "F405 flight controller", "type": "Controller", "part_id": "stack", "role": "Runs Betaflight stabilization, OSD, and motor commands", "voltage": "VBAT input; 5V and 9V regulated outputs", "interfaces": ["ESC harness", "analog video I/O", "5V BEC", "9V BEC"], "pins": ["VBAT", "GND", "M1-M4", "5V", "9V", "CAM", "VTX"]},
            {"id": "motor", "label": "Brushless motor", "type": "Actuator", "part_id": "motor_part", "voltage": "4S via ESC", "interfaces": ["three motor phases"], "pins": ["U", "V", "W"]},
            {"id": "camera", "label": "Analog FPV camera", "type": "Sensor", "part_id": "camera_part", "voltage": "5V", "interfaces": ["CVBS analog video output"], "pins": ["5V", "GND", "VIDEO_OUT"]},
            {"id": "vtx", "label": "5.8GHz analog VTX", "type": "Communication", "part_id": "vtx_part", "voltage": "9V", "interfaces": ["CVBS video input", "5.8GHz RF output"], "pins": ["9V", "GND", "VIDEO_IN", "RF_OUT"]},
            {"id": "monitor_battery", "label": "3S monitor battery", "type": "Power Source", "part_id": "monitor_pack", "voltage": "11.1V nominal, 12.6V full", "interfaces": ["DC output"], "pins": ["POS", "NEG"]},
            {"id": "monitor", "label": "FPV ground monitor", "type": "Display", "part_id": "monitor_part", "voltage": "7-24V input", "interfaces": ["DC input", "5.8GHz RF receiver"], "pins": ["DC_POS", "DC_NEG", "RF_RX"]},
        ],
        "connections": [
            {"id": "bat_pos", "from": "flight_battery", "to": "esc", "label": "VBAT", "kind": "resource", "wire_kind": "power", "from_pin": "XT60_POS", "to_pin": "VBAT"},
            {"id": "bat_gnd", "from": "flight_battery", "to": "esc", "label": "GND", "kind": "resource", "wire_kind": "power", "from_pin": "XT60_NEG", "to_pin": "GND"},
            {"id": "fc_pos", "from": "esc", "to": "flight_controller", "label": "VBAT", "kind": "resource", "wire_kind": "power", "from_pin": "VBAT", "to_pin": "VBAT"},
            {"id": "fc_gnd", "from": "esc", "to": "flight_controller", "label": "GND", "kind": "resource", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
            {"id": "motor_commands", "from": "flight_controller", "to": "esc", "label": "MOTOR_COMMANDS", "interface": "FC motor outputs to ESC signal inputs", "kind": "control", "wire_kind": "data", "from_pin": "M1-M4", "to_pin": "FC harness signal inputs", "description": "Betaflight sends DShot motor commands."},
            {"id": "motor_phases", "from": "esc", "to": "motor", "label": "M1_PHASES", "interface": "three-phase motor drive", "kind": "resource", "wire_kind": "power", "from_pin": "M1_A_B_C", "to_pin": "U/V/W"},
            {"id": "cam_5v", "from": "flight_controller", "to": "camera", "label": "5V", "kind": "resource", "wire_kind": "power", "from_pin": "5V", "to_pin": "5V"},
            {"id": "cam_gnd", "from": "flight_controller", "to": "camera", "label": "GND", "kind": "resource", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
            {"id": "cam_video", "from": "camera", "to": "flight_controller", "label": "CAM_VIDEO", "interface": "CVBS analog video", "kind": "data", "wire_kind": "data", "from_pin": "VIDEO_OUT", "to_pin": "CAM"},
            {"id": "vtx_9v", "from": "flight_controller", "to": "vtx", "label": "9V", "kind": "resource", "wire_kind": "power", "from_pin": "9V", "to_pin": "9V"},
            {"id": "vtx_gnd", "from": "flight_controller", "to": "vtx", "label": "GND", "kind": "resource", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
            {"id": "vtx_video", "from": "flight_controller", "to": "vtx", "label": "VTX_VIDEO", "interface": "CVBS analog video", "kind": "data", "wire_kind": "data", "from_pin": "VTX", "to_pin": "VIDEO_IN"},
            {"id": "monitor_pos", "from": "monitor_battery", "to": "monitor", "label": "MONITOR_VBAT", "kind": "resource", "wire_kind": "power", "from_pin": "POS", "to_pin": "DC_POS"},
            {"id": "monitor_gnd", "from": "monitor_battery", "to": "monitor", "label": "MONITOR_GND", "kind": "resource", "wire_kind": "power", "from_pin": "NEG", "to_pin": "DC_NEG"},
            {"id": "rf_video", "from": "vtx", "to": "monitor", "label": "ANALOG_FPV_RF", "interface": "5.8GHz RF", "kind": "data", "wire_kind": "data", "from_pin": "RF_OUT", "to_pin": "RF_RX", "protocol": "rf"},
        ],
        "workflow_steps": [{"order": 1, "title": "Build and test", "connections_to_make": ["bat_pos", "bat_gnd", "motor_commands", "motor_phases", "cam_video", "vtx_video"]}],
    })

    normalized = service.normalize_architecture_response(raw)
    control_edge = next(edge for edge in normalized["architecture"]["connections"] if edge["id"] == "motor_commands")
    assert control_edge["wire_role"] == "control"
    assert control_edge["member_wires"] == []

    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    fc = next(component for component in prepared["components"] if component["id"] == "flight_controller")
    assert fc["type"] == "Controller"

    messages = [{"role": "user", "content": "Build a fast FPV drone with an analog camera and ground monitor."}]
    issues = service.collect_architecture_issues(normalized, messages)
    issue_text = "\n".join(str(issue) for issue in issues)
    assert "POWER.VOLTAGE_INCOMPATIBLE" not in issue_text
    assert "ANALOG.MISSING_SIGNAL" not in issue_text
    assert "BEC/regulator component is being treated as an ESC/driver" not in issue_text
    assert "Voltage mismatch: a 4S battery source" not in issue_text

    report = service.evaluate_quality_with_final_gate_preview(normalized, issues, messages)
    assert report["complete"] is True
    assert report["generation_retry_recommended"] is False
    assert report["release_allowed"] is True
    assert report["disposition"] == "accept"


def test_structural_blocker_penalty_cannot_be_hidden_by_connection_count():
    candidate = _envelope({
        "materials": [{"id": "controller"}, {"id": "load"}],
        "components": [
            {"id": "controller", "type": "Controller"},
            {"id": "load", "type": "Actuator"},
        ],
        "connections": [
            {"id": f"edge_{index}", "from": "controller", "to": "load", "wire_kind": "signal"}
            for index in range(20)
        ],
        "workflow_steps": [{"order": 1, "title": "Build"}],
    })
    report = evaluate_candidate_quality(candidate, issues=[{
        "rule_id": "POWER.MISSING_RETURN",
        "severity": "structural_blocker",
        "blocking": True,
        "message": "The load has no return path.",
    }])
    assert report["score"] < 100
    assert report["disposition"] == "blocked_candidate"
