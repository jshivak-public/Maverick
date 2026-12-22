from __future__ import annotations

from copy import deepcopy

from architecture.electronic_rules import validate_safety_chains
from test_compound_robot_pattern_compiler import _compile


def _codes(architecture):
    return {item["code"] for item in validate_safety_chains(architecture)}


def test_robot_estop_chain_is_conditioned_fail_low_and_non_bypassable():
    _selection, architecture = _compile()
    assert _codes(architecture) == set()

    safety_edges = [
        item for item in architecture["connections"]
        if item.get("safety_chain_relation") is True
    ]
    assert safety_edges
    assert all(item.get("relationship_type") == "safety_dependency" for item in safety_edges)
    assert all(item.get("classification") == "control" for item in safety_edges)

    driver_enable_edges = [
        item for item in architecture["connections"]
        if item.get("target_component_id") == "motor_driver_bank"
        and item.get("target_interface_id") == "motor_driver_bank_enable"
    ]
    assert [item.get("source_component_id") for item in driver_enable_edges] == [
        "motor_safety_gate"
    ]

    missing_gate_output = deepcopy(architecture)
    missing_gate_output["connections"] = [
        item for item in missing_gate_output["connections"]
        if item.get("id") != "motor_safety_gate_to_driver_enable"
    ]
    assert "SAFETY.CHAIN_PATH_MISSING" in _codes(missing_gate_output)

    software_bypass = deepcopy(architecture)
    software_bypass["connections"].append({
        "id": "unsafe_mcu_enable_bypass",
        "source_component_id": "realtime_mcu",
        "target_component_id": "motor_driver_bank",
        "source_interface_id": "realtime_mcu_motor_enable",
        "target_interface_id": "motor_driver_bank_enable",
        "source_pin": "MOTOR_ENABLE[1..4]",
        "target_pin": "HW_ENABLE[1..4]",
        "classification": "safety",
        "relationship_type": "safety_dependency",
        "label": "UNSAFE_DIRECT_DRIVER_ENABLE",
    })
    assert "SAFETY.SOFTWARE_BYPASS" in _codes(software_bypass)

    ambiguous_default = deepcopy(architecture)
    gate = next(
        item for item in ambiguous_default["components"]
        if item.get("id") == "motor_safety_gate"
    )
    gate.pop("wire_break_state", None)
    assert "SAFETY.FAIL_SAFE_POLARITY_UNDEFINED" in _codes(ambiguous_default)
