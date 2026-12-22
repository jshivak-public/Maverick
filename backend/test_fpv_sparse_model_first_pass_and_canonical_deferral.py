from copy import deepcopy

from architecture import service


def _sparse_fpv_architecture():
    components = [
        {"id": "battery_4s", "label": "4S LiPo battery", "type": "Power Source", "role": "14.8 V operating source", "voltage": "14.8 V", "pins": ["VBAT", "GND"]},
        {"id": "flight_controller", "label": "STM32F405 flight controller", "type": "Controller", "role": "Flight controller with integrated 5 V and 9 V BEC outputs", "voltage": "VBAT input; 5 V and 9 V outputs", "pins": ["VBAT", "GND", "5V", "9V", "UART1_TX", "UART1_RX", "UART2_TX", "UART2_RX", "CAM_IN", "VTX_OUT", "VTX_TX", "BUZ-"]},
        {"id": "esc", "label": "4-in-1 brushless ESC", "type": "Driver", "role": "Four-channel three-phase motor driver", "voltage": "4S", "pins": ["VBAT", "GND", "M1", "M2", "M3", "M4", "M1_A/B/C", "M2_A/B/C", "M3_A/B/C", "M4_A/B/C"]},
        *[
            {"id": f"motor_{i}", "label": "EMAX ECO II 2207 1700KV brushless motor", "type": "Actuator", "role": "Brushless propulsion motor", "voltage": "4S", "pins": ["A", "B", "C"]}
            for i in range(1, 5)
        ],
        {"id": "elrs_receiver", "label": "ExpressLRS receiver", "type": "Communication", "role": "Full-duplex CRSF receiver", "voltage": "5 V", "pins": ["5V", "GND", "TX", "RX"]},
        {"id": "camera", "label": "Analog FPV camera", "type": "Communication", "role": "Analog video source", "voltage": "5 V", "pins": ["5V", "GND", "VIDEO"]},
        {"id": "vtx", "label": "Analog video transmitter", "type": "Communication", "role": "Analog VTX with SmartAudio", "voltage": "7-36 V", "pins": ["9V", "GND", "VIDEO_IN", "SA"]},
        {"id": "gps", "label": "GNSS receiver", "type": "Sensor", "role": "UART GPS module", "voltage": "5 V", "pins": ["5V", "GND", "TX", "RX"]},
        {"id": "buzzer", "label": "VIFLY Finder 2 self-powered buzzer module", "type": "Actuator", "role": "Self-powered recovery buzzer module", "voltage": "5 V", "pins": ["5V", "GND", "BEEP"]},
        {"id": "propellers", "label": "5-inch tri-blade propeller set", "type": "Mechanical Load", "role": "Propeller load set", "quantity": 4, "pins": []},
    ]
    connections = [
        {"id": "battery_to_fc", "from": "battery_4s", "to": "flight_controller", "label": "VBAT", "interface": "power", "wire_kind": "power", "from_pin": "VBAT", "to_pin": "VBAT"},
        {"id": "battery_to_fc_return", "from": "battery_4s", "to": "flight_controller", "label": "GND", "interface": "return", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
        {"id": "battery_to_esc", "from": "battery_4s", "to": "esc", "label": "VBAT", "interface": "power", "wire_kind": "power", "from_pin": "VBAT", "to_pin": "VBAT"},
        {"id": "battery_to_esc_return", "from": "battery_4s", "to": "esc", "label": "GND", "interface": "return", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
        {"id": "fc_to_esc", "from": "flight_controller", "to": "esc", "label": "DShot M1-M4", "interface": "control", "wire_kind": "data", "from_pin": "M1-M4", "to_pin": "M1-M4"},
        *[
            {"id": f"esc_to_motor_{i}", "from": "esc", "to": f"motor_{i}", "label": f"ESC motor output {i}", "interface": "three-phase output", "wire_kind": "power", "from_pin": f"M{i}_A/B/C", "to_pin": "A/B/C"}
            for i in range(1, 5)
        ],
        {"id": "elrs_tx", "from": "elrs_receiver", "to": "flight_controller", "label": "CRSF TX", "interface": "uart", "wire_kind": "data", "from_pin": "TX", "to_pin": "UART1_RX"},
        {"id": "camera_video", "from": "camera", "to": "flight_controller", "label": "CVBS video", "interface": "analog", "wire_kind": "data", "from_pin": "VIDEO", "to_pin": "CAM_IN"},
        {"id": "fc_to_vtx_video", "from": "flight_controller", "to": "vtx", "label": "OSD video", "interface": "analog", "wire_kind": "data", "from_pin": "VTX_OUT", "to_pin": "VIDEO_IN"},
        {"id": "fc_to_vtx_control", "from": "flight_controller", "to": "vtx", "label": "SmartAudio control", "interface": "uart", "wire_kind": "data", "from_pin": "VTX_TX", "to_pin": "SA"},
        {"id": "gps_tx", "from": "gps", "to": "flight_controller", "label": "GPS TX", "interface": "uart", "wire_kind": "data", "from_pin": "TX", "to_pin": "UART2_RX"},
        {"id": "fc_to_buzzer", "from": "flight_controller", "to": "buzzer", "label": "BUZZER CONTROL", "interface": "control", "wire_kind": "data", "from_pin": "BUZ-", "to_pin": "BEEP"},
    ]
    return {
        "title": "Sparse model-authored FPV architecture",
        "summary": "4S F405 analog FPV quad",
        "synthesis_mode": "model_authored",
        "topology_author": "maverick_generation_model",
        "components": components,
        "connections": connections,
        "materials": [],
        "workflow_steps": [],
        "validation_requirements": [],
    }


def test_model_authored_sparse_fpv_gets_only_unambiguous_harness_completion():
    prepared = service.preprocess_architecture_for_validation(deepcopy(_sparse_fpv_architecture()))
    added = [edge for edge in prepared["connections"] if edge.get("repair_rule") == "ARCHITECTURE.FIRST_PASS_HARNESS"]
    assert added
    assert any(edge.get("to") == "elrs_receiver" and "SUPPLY" in str(edge.get("label")) for edge in added)
    assert any(edge.get("to") == "elrs_receiver" and "GND" in str(edge.get("label")) for edge in added)
    assert any({edge.get("from"), edge.get("to")} == {"motor_1", "propellers"} or {edge.get("from"), edge.get("to")} == {"motor_2", "propellers"} for edge in prepared["connections"] if edge.get("wire_kind") == "mechanical")

    screened = service.run_production_electronic_engine(prepared)
    blocker_pairs = {(str(item.get("rule_id") or item.get("code")), str(item.get("subject_id"))) for item in screened.get("structural_blockers") or []}
    for motor_id in ("motor_1", "motor_2", "motor_3", "motor_4"):
        assert ("POWER.MISSING_RETURN", motor_id) not in blocker_pairs
        assert ("POWER.MISSING_POSITIVE", motor_id) not in blocker_pairs
    for peripheral_id in ("elrs_receiver", "camera", "vtx", "gps", "buzzer"):
        assert ("POWER.MISSING_POSITIVE", peripheral_id) not in blocker_pairs
        assert ("POWER.MISSING_RETURN", peripheral_id) not in blocker_pairs


def test_canonical_release_is_deferred_without_multiplying_electronic_blockers():
    result = {
        "mode": "architecture",
        "message": "Working architecture",
        "architecture": _sparse_fpv_architecture(),
    }
    original = [
        {"id": "POWER.MISSING_POSITIVE", "rule_id": "POWER.MISSING_POSITIVE", "severity": "structural_blocker", "blocking": True, "subject_id": "camera", "message": "Camera supply missing."},
        {"id": "POWER.MISSING_RETURN", "rule_id": "POWER.MISSING_RETURN", "severity": "structural_blocker", "blocking": True, "subject_id": "camera", "message": "Camera return missing."},
    ]
    result["architecture"]["structural_blockers"] = deepcopy(original)
    finalized = service.finalize_generated_architecture_canonical_authority(result, [{"role": "user", "content": "Design an FPV quadcopter"}])
    architecture = finalized["architecture"]
    assert architecture["canonical_release_deferred"] is True
    assert architecture["canonical_completion_gate"]["deferred"] is True
    assert len(architecture["structural_blockers"]) == len(original)
    assert "canonical_model" not in architecture


def test_zero_blocker_fpv_release_handoff_is_lossless_and_does_not_run_second_design_gate():
    result = service.normalize_architecture_response({
        "mode": "architecture",
        "message": "Generated FPV architecture",
        "architecture": _sparse_fpv_architecture(),
    })
    gated, blockers = service.validate_and_gate_architecture(
        result,
        [{"role": "user", "content": "Design a complete 5-inch 4S FPV quadcopter"}],
    )
    assert blockers == []
    original_component_ids = [item["id"] for item in gated["architecture"]["components"]]
    original_connection_ids = [item["id"] for item in gated["architecture"]["connections"]]

    finalized = service.finalize_generated_architecture_canonical_authority(
        gated,
        [{"role": "user", "content": "Design a complete 5-inch 4S FPV quadcopter"}],
    )
    architecture = finalized["architecture"]
    model = architecture["canonical_model"]

    assert architecture["structural_blockers"] == []
    assert architecture["canonical_completion_gate"]["complete"] is True
    assert model["schema_version"] == "7.0"
    assert model["projection_metadata"]["projection_kind"] == "validated_release_handoff"
    assert model["projection_metadata"]["source_graph_preserved"] is True
    assert [item["id"] for item in architecture["components"]] == original_component_ids
    assert [item["id"] for item in architecture["connections"]] == original_connection_ids

    all_ids = []
    for collection in (
        "requirements", "assumptions", "subsystems", "components", "power_sources",
        "power_rails", "electrical_connections", "interfaces", "mechanical_elements",
        "firmware_modules", "software_tasks", "parameters", "calculations", "evidence",
        "verification_obligations", "risks", "validation_issues", "change_history", "power_states",
    ):
        all_ids.extend(
            str(item.get("id"))
            for item in model.get(collection, [])
            if isinstance(item, dict) and item.get("id")
        )
    assert len(all_ids) == len(set(all_ids))
