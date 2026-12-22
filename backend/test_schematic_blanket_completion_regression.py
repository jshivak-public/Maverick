from __future__ import annotations

import json
from pathlib import Path

import schematic_generation
from schematic_compiler import (
    _complete_common_embedded_interfaces,
    compile_architecture_schematic,
    compiler_issues,
    review_compiled_schematic,
)
from schematic_validation import validate_schematic_state


FIXTURE = Path(__file__).parent / "fixtures" / "rover_schematic_blanket_completion_regression_raw.json"


def _architecture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _pin_tokens(component):
    values = []
    for pin in component.get("pins") or []:
        if isinstance(pin, dict):
            values.append(str(pin.get("name") or pin.get("label") or pin.get("pin") or pin.get("number") or ""))
        else:
            values.append(str(pin))
    return set(values)


def test_blanket_preflight_completes_startup_safety_sensor_motor_and_encoder_paths():
    completed, records = _complete_common_embedded_interfaces(_architecture())
    components = {item["id"]: item for item in completed["components"]}
    connections = completed["connections"]

    assert "compiler_precontactor_aux_fuse" in components
    assert any(item.get("kind") == "remove_postcontactor_startup_feeds" for item in records)

    def has_edge(source, source_pin, target, target_pin):
        return any(
            edge.get("from") == source
            and edge.get("to") == target
            and edge.get("from_pin") == source_pin
            and edge.get("to_pin") == target_pin
            for edge in connections
        )

    assert has_edge("main_fuse_component", "LOAD", "compiler_precontactor_aux_fuse", "LINE")
    assert has_edge("compiler_precontactor_aux_fuse", "LOAD", "logic_buck", "VIN+")
    assert has_edge("compiler_precontactor_aux_fuse", "LOAD", "watchdog", "24V")
    assert has_edge("battery", "BAT-", "watchdog", "GND")
    assert has_edge("compiler_precontactor_aux_fuse", "LOAD", "estop_input", "COM")
    assert has_edge("estop_input", "NC", "watchdog", "SAFE_COM")
    assert has_edge("watchdog", "SAFE_OUT", "main_contactor", "COIL+")

    for sensor_id in ("front_left_tof", "front_right_tof", "left_tof", "right_tof"):
        assert any(edge.get("to") == sensor_id and edge.get("to_pin") == "XSHUT" for edge in connections)

    for motor_id in ("motor_fl", "motor_rl", "motor_fr", "motor_rr"):
        assert "ENC_V" in _pin_tokens(components[motor_id])
        assert "ENC_VCC" not in _pin_tokens(components[motor_id])
        assert any(edge.get("to") == motor_id and edge.get("to_pin") == "ENC_V" for edge in connections)
        assert any(edge.get("to") == motor_id and edge.get("to_pin") == "ENC_GND" for edge in connections)


def test_exact_rover_compiles_to_distinct_physical_conductors_without_blockers():
    architecture = _architecture()
    plan = compile_architecture_schematic(architecture, "Generate the complete editable rover schematic")
    compiled = plan["compiled_architecture"]

    assert compiler_issues(plan, architecture) == []
    assert compiler_issues(plan, compiled) == []
    assert schematic_generation.architecture_blockers_for_schematic(compiled) == []

    nets = {item["id"]: item for item in plan["nets"]}
    scl_segments = nets["arch_c13"]["connection_segments"]
    assert all("SDA" not in str(item.get("from_pin")) and "SDA" not in str(item.get("to_pin")) for item in scl_segments)

    sensor_power = nets["arch_c14"]
    assert all("GND" not in str(item.get("from_pin")) and "GND" not in str(item.get("to_pin")) for item in sensor_power["connection_segments"])
    assert {item.get("part_id") for item in sensor_power["endpoints"]}.issuperset(
        {"front_left_tof", "front_right_tof", "left_tof", "right_tof"}
    )

    for connection_id in ("c30", "c31", "c32", "c33"):
        positive = nets[f"arch_{connection_id}_1"]
        negative = nets[f"arch_{connection_id}_2"]
        assert any(str(endpoint.get("pin")) == "M+" for endpoint in positive["endpoints"])
        assert any(str(endpoint.get("pin")) == "M-" for endpoint in negative["endpoints"])


def test_uncorroborated_zero_memory_reviewer_cannot_reopen_clean_graph(monkeypatch):
    architecture = _architecture()
    plan = compile_architecture_schematic(architecture)
    compiled = plan["compiled_architecture"]
    assert compiler_issues(plan, compiled) == []

    def fake_review(**_kwargs):
        return {
            "verdict": "architecture_change_required",
            "summary": "Claims the already connected ToF VIN and watchdog supply are missing.",
            "blocking_issues": [
                {
                    "code": "POWER_INPUT_UNCONNECTED",
                    "subject_id": "front_left_tof",
                    "message": "Front-left ToF VIN is unconnected.",
                },
                {
                    "code": "POWER_INPUT_UNCONNECTED",
                    "subject_id": "watchdog",
                    "message": "Watchdog 24V input is unconnected.",
                },
            ],
            "operation_ids": [],
            "remaining_advisories": [],
        }

    monkeypatch.setattr(schematic_generation, "call_llm_json", fake_review)
    reviewed, review = review_compiled_schematic(plan, compiled)
    assert review["approved"] is True
    assert review["verdict"] == "pass"
    assert review["remaining_issues"] == []
    assert review["cycles"][0]["blocking_issues"] == []
    assert any(
        item.get("source") == "independent_reviewer_uncorroborated"
        for item in review["cycles"][0]["remaining_advisories"]
    )
    assert compiler_issues(reviewed, compiled) == []
