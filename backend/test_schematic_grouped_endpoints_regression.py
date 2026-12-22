from __future__ import annotations

import json
from pathlib import Path

import schematic_generation
from schematic_compiler import compile_architecture_schematic, compiler_issues


FIXTURE = Path(__file__).parent / "fixtures" / "rover_grouped_endpoints_regression.json"


def _architecture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_grouped_rover_endpoints_compile_to_complete_individual_devices():
    plan = compile_architecture_schematic(
        _architecture(),
        "Generate the complete editable indoor delivery rover schematic.",
    )
    compiled = plan["compiled_architecture"]

    assert compiler_issues(plan, compiled) == []
    assert schematic_generation.architecture_blockers_for_schematic(compiled) == []
    assert plan.get("diagnostics", {}).get("omitted_unconnected_parts") in (None, [])

    parts = {part["id"]: part for part in plan["parts"]}
    for index in range(1, 5):
        assert f"motors_{index}" in parts
        assert f"range_sensors_{index}" in parts

    motor_components = {
        component["id"]: component
        for component in compiled["components"]
        if str(component.get("id", "")).startswith("motors_")
    }
    assert len(motor_components) == 4
    for motor in motor_components.values():
        assert {"M+", "M-", "ENC_A", "ENC_B", "ENC_VCC", "ENC_GND"}.issubset(set(motor["pins"]))

    connections = {connection["id"]: connection for connection in compiled["connections"]}
    assert [connections[f"c23__q{index}"]["from_pin"] for index in range(1, 5)] == [
        "PC2_XSHUT1",
        "PC3_XSHUT2",
        "PC4_XSHUT3",
        "PC5_XSHUT4",
    ]
    assert [connections[f"c23__q{index}"]["to"] for index in range(1, 5)] == [
        "range_sensors_1",
        "range_sensors_2",
        "range_sensors_3",
        "range_sensors_4",
    ]

    expected_motor_outputs = {
        "c40__q1": ("motor_driver_left", "CH1_OUT+", "motors_1", "M+"),
        "c40__q2": ("motor_driver_left", "CH1_OUT-", "motors_1", "M-"),
        "c40__q3": ("motor_driver_left", "CH2_OUT+", "motors_3", "M+"),
        "c40__q4": ("motor_driver_left", "CH2_OUT-", "motors_3", "M-"),
        "c41__q1": ("motor_driver_right", "CH1_OUT+", "motors_2", "M+"),
        "c41__q2": ("motor_driver_right", "CH1_OUT-", "motors_2", "M-"),
        "c41__q3": ("motor_driver_right", "CH2_OUT+", "motors_4", "M+"),
        "c41__q4": ("motor_driver_right", "CH2_OUT-", "motors_4", "M-"),
    }
    for connection_id, expected in expected_motor_outputs.items():
        connection = connections[connection_id]
        assert (
            connection["from"],
            connection["from_pin"],
            connection["to"],
            connection["to_pin"],
        ) == expected

    assert connections["c38"]["from_pin"] == "LEFT_PWM/LEFT_DIR"
    assert connections["c39"]["from_pin"] == "RIGHT_PWM/RIGHT_DIR"

    three_v_three_loads = {
        connection["to"]
        for connection in compiled["connections"]
        if connection.get("from") == "compiler_3v3_logic_regulator"
        and connection.get("from_pin") == "3V3_OUT"
    }
    assert {
        "imu_sensor",
        "range_sensors_1",
        "range_sensors_2",
        "range_sensors_3",
        "range_sensors_4",
        "radio_module",
        "compiler_encoder_input_conditioner",
    }.issubset(three_v_three_loads)

    for index in range(1, 5):
        assert f"compiler_motors_{index}_encoder_supply" in connections
        assert f"compiler_motors_{index}_encoder_return" in connections
        assert f"compiler_motors_{index}_enc_a_to_conditioner" in connections
        assert f"compiler_motors_{index}_enc_b_to_conditioner" in connections
