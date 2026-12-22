from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import schematic_generation
from schematic_compiler import (
    _complete_common_embedded_interfaces,
    compile_architecture_schematic,
    compiler_issues,
    review_compiled_schematic,
)


FIXTURE = Path(__file__).parent / "fixtures" / "rover_schematic_hidden_blockers_regression_raw.json"


def _architecture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _ids(items):
    return {str(item.get("id") or "") for item in items}


def test_rover_preflight_completes_support_topology_idempotently():
    completed, records = _complete_common_embedded_interfaces(_architecture())
    component_ids = _ids(completed["components"])
    assert {
        "compiler_3v3_logic_regulator",
        "compiler_encoder_input_conditioner",
        "compiler_contactor_coil_suppression",
    }.issubset(component_ids)
    assert sum(1 for item in records if item.get("kind") == "add_tof_address_control") == 4

    connections = completed["connections"]
    assert all(any(
        edge.get("to") == sensor_id and edge.get("to_pin") == "XSHUT"
        for edge in connections
    ) for sensor_id in {"front_left_tof", "front_right_tof", "side_left_tof", "side_right_tof"})
    assert all(any(
        edge.get("to") == motor_id and edge.get("to_pin") == "ENC_VCC"
        for edge in connections
    ) for motor_id in {"left_front_motor", "left_rear_motor", "right_front_motor", "right_rear_motor"})
    assert all(any(
        edge.get("to") == motor_id and edge.get("to_pin") == "ENC_GND"
        for edge in connections
    ) for motor_id in {"left_front_motor", "left_rear_motor", "right_front_motor", "right_rear_motor"})

    completed_again, _ = _complete_common_embedded_interfaces(completed)
    assert len(completed_again["components"]) == len(completed["components"])
    signatures = {
        (edge.get("from"), edge.get("to"), edge.get("label"), edge.get("from_pin"), edge.get("to_pin"))
        for edge in completed_again["connections"]
    }
    assert len(signatures) == len(completed_again["connections"])


def test_rover_compiler_has_no_structural_issue_after_preflight(monkeypatch):
    architecture = _architecture()
    plan = compile_architecture_schematic(architecture, "Generate the complete rover schematic")
    compiled_architecture = plan["compiled_architecture"]
    assert compiler_issues(plan, compiled_architecture) == []
    assert schematic_generation.architecture_blockers_for_schematic(compiled_architecture) == []

    captured = {}

    def fake_review(**kwargs):
        payload = json.loads(kwargs["user_prompt"])
        captured.update(payload)
        return {
            "verdict": "pass",
            "summary": "The explicit source, return, address-control, encoder, and coil-support topology is complete.",
            "blocking_issues": [],
            "operation_ids": [],
            "remaining_advisories": [
                {"code": "SUPPORT.PART_SELECTION", "message": "Verify exact support-part ratings from datasheets."}
            ],
        }

    monkeypatch.setattr(schematic_generation, "call_llm_json", fake_review)
    reviewed, review = review_compiled_schematic(
        plan,
        compiled_architecture,
        user_requirements="Build a complete editable rover schematic.",
    )
    assert review["approved"] is True
    assert review["remaining_issues"] == []
    assert captured["architecture"]["components"]
    assert compiler_issues(reviewed, compiled_architecture) == []


