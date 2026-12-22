from __future__ import annotations

import copy
import json
from pathlib import Path

from architecture import service


FIXTURE = Path(__file__).parent / "fixtures" / "rover_blocker_growth_regression_raw.json"


def _production_architecture() -> dict:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    normalized = service.normalize_architecture_response(raw)
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return service.run_production_electronic_engine(prepared)


def test_exact_repeated_chat_conversion_has_no_structural_blockers():
    architecture = _production_architecture()
    assert architecture["structural_blockers"] == []


def test_power_completion_is_idempotent_and_does_not_grow_issue_count():
    first = _production_architecture()
    second = service.run_production_electronic_engine(copy.deepcopy(first))

    assert first["structural_blockers"] == []
    assert second["structural_blockers"] == []
    assert len(second["connections"]) == len(first["connections"])
    assert len({item["id"] for item in second["connections"]}) == len(second["connections"])


def test_estop_is_a_passive_dry_contact_not_a_power_consumer():
    architecture = _production_architecture()
    estop = next(item for item in architecture["components"] if item["id"] == "emergency_stop")

    assert {"dry_contact", "passive"}.issubset(set(estop.get("capabilities") or []))
    assert estop["power_requirements"]["requires_positive_supply"] is False
    assert estop["power_requirements"]["requires_return"] is False


def test_external_route_supervisor_is_not_a_rover_power_load():
    architecture = _production_architecture()
    supervisor = next(item for item in architecture["components"] if item["id"] == "supervisor")

    assert supervisor["self_powered"] is True
    assert "external_interface" in set(supervisor.get("capabilities") or [])
    assert supervisor["power_requirements"]["requires_positive_supply"] is False
    assert supervisor["power_requirements"]["requires_return"] is False


def test_common_returns_are_completed_for_active_host_and_safety_assembly():
    architecture = _production_architecture()
    connections = architecture["connections"]

    vision_return = next(
        item for item in connections
        if item.get("to") == "vision_computer" and item.get("classification") == "ground"
    )
    safety_return = next(
        item for item in connections
        if item.get("to") == "safety_assembly" and item.get("classification") == "ground"
    )

    assert vision_return["from"] == "logic_buck"
    assert safety_return["from"] == "power_distribution"
    assert vision_return["power_conductors"] == ["return"]
    assert safety_return["power_conductors"] == ["return"]


def test_host_powered_camera_inherits_completed_host_reference():
    architecture = _production_architecture()
    camera_link = next(item for item in architecture["connections"] if item["id"] == "c40")

    assert camera_link["protocol"] == "csi"
    assert set(camera_link["power_conductors"]) == {"positive", "return"}
    assert not any(
        item.get("subject_id") == "fiducial_camera"
        and item.get("rule_id") in {"POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"}
        for item in architecture.get("validation_issues") or []
    )


def test_floating_motor_pairs_are_not_split_into_fake_positive_and_ground():
    architecture = _production_architecture()
    connections = architecture["connections"]
    motor_bundle = next(item for item in connections if item["id"] == "c32")

    assert not any(item["id"] in {"c32_positive", "c32_return"} for item in connections)
    assert motor_bundle["classification"] == "power_transfer"
    assert motor_bundle["power_conductors"] == []
    assert motor_bundle["signal_roles"] == ["MOTOR_OUTPUT"]


def test_each_motor_driver_reaches_the_load_through_the_safety_assembly():
    architecture = _production_architecture()

    for index in range(1, 5):
        driver_id = f"motor_driver_{index}"
        assert not any(
            item.get("rule_id") == "DRIVER.MISSING_OUTPUT"
            and item.get("subject_id") == driver_id
            for item in architecture.get("validation_issues") or []
        )


def test_safety_brake_assembly_is_active_safety_control_not_generic_driver():
    architecture = _production_architecture()
    safety = next(item for item in architecture["components"] if item["id"] == "safety_assembly")
    capabilities = set(safety.get("capabilities") or [])

    assert {"safety_control", "power_switching"}.issubset(capabilities)
    assert "driver" not in capabilities
    assert safety["active"] is True
    assert safety["passive"] is False


def test_exact_candidate_is_released_without_a_quality_regeneration_loop():
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    messages = [{"role": "user", "content": "Build the specified indoor delivery rover."}]
    normalized = service.normalize_architecture_response(raw)
    issues = service.collect_architecture_issues(normalized, messages)
    report = service.evaluate_quality_with_final_gate_preview(normalized, issues, messages)

    assert report["release_allowed"] is True
    assert report["generation_retry_recommended"] is False
    assert report["disposition"] in {"accept", "release_with_review"}
