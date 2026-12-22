from __future__ import annotations

import json
from pathlib import Path

from architecture.service import (
    collect_architecture_issues_isolated,
    normalize_architecture_response,
    run_production_electronic_engine,
)


FIXTURE = Path(__file__).parent / "fixtures" / "rover_31_26_blocker_raw.json"
SENSORS = (
    "front_left_sensor",
    "front_center_sensor",
    "front_right_sensor",
    "side_left_sensor",
    "side_right_sensor",
)
MOTORS = ("motor_lf", "motor_lr", "motor_rf", "motor_rr")


def _raw_result() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _compiled() -> dict:
    normalized = normalize_architecture_response(_raw_result())
    return run_production_electronic_engine(normalized["architecture"])


def test_exact_26_blocker_rover_is_completed_before_release():
    architecture = _compiled()

    assert architecture.get("structural_blockers") == []
    assert collect_architecture_issues_isolated(_raw_result(), messages=[]) == []

    connections = architecture["connections"]
    for sensor_id in SENSORS:
        incoming = [edge for edge in connections if edge.get("to") == sensor_id]
        assert {edge.get("classification") for edge in incoming}.issuperset(
            {"positive_power", "ground", "data", "control"}
        )
        assert {edge.get("to_pin") for edge in incoming}.issuperset(
            {"VCC", "GND", "SDA", "SCL", "XSHUT"}
        )

    for motor_id in MOTORS:
        incoming = [edge for edge in connections if edge.get("to") == motor_id]
        outgoing = [edge for edge in connections if edge.get("from") == motor_id]
        assert {edge.get("to_pin") for edge in incoming}.issuperset({"ENC_VCC", "ENC_GND"})
        assert {edge.get("from_pin") for edge in outgoing}.issuperset({"ENC_A", "ENC_B"})

    watchdog_common = [
        edge for edge in connections
        if edge.get("to") == "hardware_watchdog" and edge.get("to_pin") == "RELAY_COM"
    ]
    assert len(watchdog_common) == 1
    assert watchdog_common[0].get("classification") == "positive_power"

    can_interface = next(
        component for component in architecture["components"]
        if component.get("id") == "can_interface"
    )
    assert can_interface.get("normalized_category") == "communication_can_transceiver"
    assert "physical_transceiver" in set(can_interface.get("capabilities") or [])


def test_rover_completion_is_idempotent():
    first = _compiled()
    second = run_production_electronic_engine(first)

    assert second.get("structural_blockers") == []
    assert len(second["components"]) == len(first["components"])
    assert len(second["connections"]) == len(first["connections"])


