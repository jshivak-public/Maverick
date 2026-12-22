from __future__ import annotations

import json
from pathlib import Path

from architecture.service import (
    collect_architecture_issues_isolated,
    finalize_architecture_display_contract,
    normalize_architecture_response,
    run_production_electronic_engine,
)


FIXTURE = Path(__file__).parent / "fixtures" / "rover_i2c_power_tree_regression_raw.json"


def _raw_result():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _production_architecture():
    normalized = normalize_architecture_response(_raw_result())
    return run_production_electronic_engine(normalized["architecture"])


def test_exact_i2c_power_tree_failure_is_repaired_before_release():
    architecture = _production_architecture()

    assert architecture["structural_blockers"] == []
    assert architecture["design_status"] == "needs_verification"

    components = {component["id"]: component for component in architecture["components"]}
    assert components["gear_motors"]["normalized_category"] == "actuator"
    assert "driver" not in components["gear_motors"]["capabilities"]

    regulator = components["inferred_3v3_logic_regulator"]
    assert regulator["normalized_category"] == "regulator"
    assert regulator["verification_status"] == "unverified"

    incoming = {}
    for connection in architecture["connections"]:
        incoming.setdefault(connection.get("to"), []).append(connection)

    for component_id in ("imu", "i2c_mux", "range_sensors"):
        edges = incoming[component_id]
        assert any(edge.get("classification") == "positive_power" for edge in edges)
        assert any(edge.get("classification") == "ground" for edge in edges)
        assert {
            edge.get("from")
            for edge in edges
            if edge.get("classification") in {"positive_power", "ground"}
        } == {"inferred_3v3_logic_regulator"}

    camera_edge = next(connection for connection in architecture["connections"] if connection["id"] == "c30")
    assert camera_edge["composite_power_transport"] == "csi_host_power"
    assert set(camera_edge["power_conductors"]) == {"positive", "return"}


def test_power_tree_repair_is_idempotent():
    first = _production_architecture()
    second = run_production_electronic_engine(first)

    assert second["structural_blockers"] == []
    assert len(second["components"]) == len(first["components"])
    assert len(second["connections"]) == len(first["connections"])
    assert sum(
        component["id"] == "inferred_3v3_logic_regulator"
        for component in second["components"]
    ) == 1


def test_screening_and_final_display_gate_do_not_reintroduce_i2c_blockers():
    assert collect_architecture_issues_isolated(_raw_result(), messages=[]) == []

    normalized = normalize_architecture_response(_raw_result())
    architecture = finalize_architecture_display_contract(normalized["architecture"])

    assert architecture["structural_blockers"] == []
    assert architecture["design_status"] == "needs_verification"
    messages = [issue.get("message", "") for issue in architecture["verification_items"]]
    assert any("inferred_3v3_logic_regulator" in message for message in messages)
