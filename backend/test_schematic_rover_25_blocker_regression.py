from __future__ import annotations

import json
from pathlib import Path

import schematic_generation
from schematic_compiler import compile_architecture_schematic, compiler_issues


FIXTURE = Path(__file__).parent / "fixtures" / "rover_schematic_25_blocker_regression.json"


def _architecture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _endpoints(net):
    return {(item["part_id"], item["pin"]) for item in net.get("endpoints", [])}


def test_direct_chat_rover_compiles_without_the_25_blocker_inflation():
    architecture = _architecture()
    plan = compile_architecture_schematic(
        architecture,
        "Generate the complete editable indoor delivery rover schematic.",
    )
    compiled = plan["compiled_architecture"]

    assert compiler_issues(plan, compiled) == []
    assert schematic_generation.architecture_blockers_for_schematic(compiled) == []

    parts = {part["id"]: part for part in plan["parts"]}
    assert "wifi" in parts
    for index in range(1, 5):
        assert f"motors_{index}" in parts
        pins = {pin.get("label") or pin.get("name") or pin["number"] for pin in parts[f"motors_{index}"]["pins"]}
        assert {"M+", "M-", "ENC_A", "ENC_B", "ENC_VCC", "ENC_GND"}.issubset(pins)

    nets = plan["nets"]
    wifi_nets = [net for net in nets if any(item["part_id"] == "wifi" for item in net["endpoints"])]
    wifi_endpoints = set().union(*(_endpoints(net) for net in wifi_nets))
    assert {("wifi", "5V"), ("wifi", "GND")}.issubset(wifi_endpoints)
    assert any({("stm32_f405", "PA2"), ("wifi", "RX0")}.issubset(_endpoints(net)) for net in wifi_nets)
    assert any(
        any(part_id == "wifi" for part_id, _pin in _endpoints(net))
        and ("stm32_f405", "PA3") in _endpoints(net)
        for net in wifi_nets
    )

    buck3_input_nets = [
        net for net in nets
        if ("buck3v3", "VIN") in _endpoints(net)
    ]
    assert len(buck3_input_nets) == 1
    assert _endpoints(buck3_input_nets[0]) == {("pdu", "24V_LOGIC"), ("buck3v3", "VIN")}
    assert ("buck5", "VOUT") not in _endpoints(buck3_input_nets[0])

    motor_phase_nets = [
        net for net in nets
        if any(str(source_id).startswith(("c46", "c47")) for source_id in net.get("source_connection_ids", []))
    ]
    assert len(motor_phase_nets) == 8
    assert len({tuple(sorted(_endpoints(net))) for net in motor_phase_nets}) == 8
    for index in range(1, 5):
        incident = [net for net in motor_phase_nets if any(item["part_id"] == f"motors_{index}" for item in net["endpoints"])]
        assert len(incident) == 2
        assert {next(item["pin"] for item in net["endpoints"] if item["part_id"] == f"motors_{index}") for net in incident} == {"M+", "M-"}

    encoder_input_nets = [
        net for net in nets
        if any(
            item["part_id"] == "compiler_encoder_input_conditioner" and str(item["pin"]).startswith("IN")
            for item in net["endpoints"]
        )
    ]
    assert len(encoder_input_nets) == 8
    motor_encoder_outputs = [
        (item["part_id"], item["pin"])
        for net in encoder_input_nets
        for item in net["endpoints"]
        if item["part_id"].startswith("motors_")
    ]
    assert len(set(motor_encoder_outputs)) == 8

    left_control = [net for net in nets if any(str(value).startswith("c44") for value in net.get("source_connection_ids", []))]
    right_control = [net for net in nets if any(str(value).startswith("c45") for value in net.get("source_connection_ids", []))]
    assert {pin for net in left_control for part, pin in _endpoints(net) if part == "stm32_f405"} == {"PA8", "PA9"}
    assert {pin for net in right_control for part, pin in _endpoints(net) if part == "stm32_f405"} == {"PB0", "PB1"}
    assert all(not any(part == "driver_right" for part, _pin in _endpoints(net)) for net in left_control)
    assert all(not any(part == "driver_left" for part, _pin in _endpoints(net)) for net in right_control)
