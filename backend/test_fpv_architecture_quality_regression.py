"""Regressions for complete FPV drone architectures rejected by false blockers."""

from architecture import service
from architecture.electronic_model import infer_protocol


def _rule_ids(screened):
    report = screened.get("validation_report") or {}
    issues = (
        list(report.get("structural_blockers") or [])
        + list(report.get("verification_items") or [])
        + list(report.get("build_time_tests") or [])
    )
    return {str(item.get("rule_id") or item.get("code") or item.get("id") or "") for item in issues}


def test_motor_role_that_mentions_esc_remains_an_actuator():
    motor = {
        "id": "motor_fr",
        "label": "Front-right brushless motor",
        "type": "Actuator",
        "role": "Produces front-right thrust from ESC channel 1.",
        "part_id": "EMAX ECO II 2207 2400KV Brushless Motor",
        "interfaces": ["three motor leads", "shaft"],
    }

    assert service.component_kind(motor) == "actuator"

    architecture = {"components": [motor], "materials": [], "connections": []}
    service.normalize_component_display_types(architecture)
    assert architecture["components"][0]["type"] == "Actuator"


def test_driver_acronym_does_not_match_inside_unrelated_words():
    assert service.text_has_driver_stage("Produces thrust at motor output 1") is False
    assert service.text_has_driver_stage("50A ESC board") is True


def test_cvbs_and_composite_video_are_inferred_as_analog():
    assert infer_protocol("CVBS video, 28AWG") == "analog"
    assert infer_protocol("Camera composite video enters FC OSD path") == "analog"
    assert infer_protocol("analog camera input") == "analog"
    assert infer_protocol("analog VTX video input") == "analog"


def test_rf_fpv_monitor_does_not_require_a_wired_analog_input():
    raw = {
        "mode": "architecture",
        "message": "FPV path",
        "questions": [],
        "architecture": {
            "materials": [
                {"id": "fc_part", "name": "Flight controller", "exact_part": "F405 flight controller"},
                {"id": "camera_part", "name": "Camera", "exact_part": "Analog FPV camera"},
                {"id": "vtx_part", "name": "VTX", "exact_part": "5.8GHz analog VTX"},
                {"id": "monitor_part", "name": "Monitor", "exact_part": "5.8GHz diversity FPV monitor"},
            ],
            "components": [
                {
                    "id": "flight_controller",
                    "label": "F405 flight controller",
                    "type": "Controller",
                    "part_id": "fc_part",
                    "voltage": "5V",
                    "interfaces": ["analog CAM/VTX OSD path"],
                    "pins": ["CAM", "VTX"],
                },
                {
                    "id": "fpv_camera",
                    "label": "Analog FPV camera",
                    "type": "Sensor",
                    "part_id": "camera_part",
                    "voltage": "5V",
                    "interfaces": ["composite VIDEO"],
                    "pins": ["VIDEO"],
                },
                {
                    "id": "vtx",
                    "label": "5.8GHz analog VTX",
                    "type": "Communication",
                    "part_id": "vtx_part",
                    "voltage": "9V",
                    "interfaces": ["composite VIDEO IN", "MMCX RF output"],
                    "pins": ["VIDEO_IN", "MMCX_RF"],
                },
                {
                    "id": "ground_monitor",
                    "label": "5.8GHz diversity FPV monitor",
                    "type": "Display",
                    "selected_status": "external",
                    "part_id": "monitor_part",
                    "voltage": "internal battery powered",
                    "interfaces": ["dual SMA 5.8GHz receivers", "LCD display"],
                    "pins": ["SMA_A", "SMA_B"],
                },
            ],
            "connections": [
                {
                    "id": "cam_video",
                    "from": "fpv_camera",
                    "to": "flight_controller",
                    "kind": "data",
                    "wire_kind": "data",
                    "interface": "Composite video input",
                    "from_pin": "VIDEO",
                    "to_pin": "CAM",
                    "wire": "CVBS video, 28AWG",
                },
                {
                    "id": "osd_video",
                    "from": "flight_controller",
                    "to": "vtx",
                    "kind": "data",
                    "wire_kind": "data",
                    "interface": "Composite video output",
                    "from_pin": "VTX",
                    "to_pin": "VIDEO_IN",
                    "wire": "CVBS video, 28AWG",
                },
                {
                    "id": "rf_video",
                    "from": "vtx",
                    "to": "ground_monitor",
                    "kind": "data",
                    "wire_kind": "data",
                    "protocol": "rf",
                    "interface": "5.8GHz RF air link",
                    "from_pin": "MMCX_RF",
                    "to_pin": "SMA_A/SMA_B",
                },
            ],
            "workflow_steps": [
                {
                    "order": 1,
                    "title": "Wire FPV path",
                    "connections_to_make": ["cam_video", "osd_video", "rf_video"],
                }
            ],
        },
    }

    normalized = service.normalize_architecture_response(raw)
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    screened = service.run_production_electronic_engine(prepared)

    assert "ANALOG.MISSING_SIGNAL" not in _rule_ids(screened)
