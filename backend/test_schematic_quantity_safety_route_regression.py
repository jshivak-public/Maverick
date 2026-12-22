from __future__ import annotations

import json
from pathlib import Path

import schematic_generation
from schematic_compiler import compile_architecture_schematic, compiler_issues


FIXTURE = Path(__file__).parent / "fixtures" / "rover_quantity_safety_regression_raw.json"


def _architecture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _pins(part):
    return {
        str(pin.get("label") or pin.get("name") or pin.get("number") or "")
        for pin in part.get("pins") or []
        if isinstance(pin, dict)
    }


def test_quantity_safety_architecture_compiles_without_structural_blockers():
    architecture = _architecture()
    plan = compile_architecture_schematic(
        architecture,
        "Generate the complete editable rover schematic",
    )
    compiled = plan["compiled_architecture"]

    assert compiler_issues(plan, architecture) == []
    assert compiler_issues(plan, compiled) == []
    assert schematic_generation.architecture_blockers_for_schematic(compiled) == []
    assert plan.get("diagnostics", {}).get("omitted_unconnected_parts") in (None, [])

    parts = {part["id"]: part for part in plan["parts"]}
    for index in range(1, 5):
        sensor = parts[f"range_sensors_{index}"]
        assert {"VIN", "GND", "SDA", "SCL", "XSHUT"}.issubset(_pins(sensor))

    assert "compiler_fail_safe_watchdog" in parts
    assert "compiler_encoder_input_conditioner" in parts
    assert "encoder_shifters_1" not in parts
    assert "encoder_shifters_2" not in parts
    assert "compiler_driver_left_branch_fuse" in parts
    assert "compiler_driver_right_branch_fuse" in parts


def test_dual_contact_estop_is_a_labeled_routable_block_not_a_floating_switch():
    plan = compile_architecture_schematic(_architecture())
    estop = next(part for part in plan["parts"] if part["id"] == "estop")

    assert estop["symbol_type"] == "blank_ic"
    assert {"NC1_A", "NC1_B", "NC2_COM", "NC2_NO"}.issubset(_pins(estop))
    assert not any(" with " in pin for pin in _pins(estop))

    compiled_connections = plan["compiled_architecture"]["connections"]
    status = next(edge for edge in compiled_connections if edge.get("id") == "c39")
    assert status["from_pin"] == "NC2_NO"
    assert any(
        edge.get("to") == "estop"
        and edge.get("to_pin") == "NC2_COM"
        and edge.get("label") == "GND_COMMON"
        for edge in compiled_connections
    )


def test_ai_support_parts_cannot_invent_generic_switches():
    support = schematic_generation._support_part({
        "id": "mystery_switch",
        "symbol_type": "switch",
        "support_kind": "switch",
        "pins": ["A", "B"],
        "evidence_basis": "model guessed a switch",
    }, 0)
    assert support is None
