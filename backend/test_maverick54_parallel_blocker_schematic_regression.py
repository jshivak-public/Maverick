from __future__ import annotations

from copy import deepcopy

import pytest

pytest.importorskip("flask")

from architecture.electronic_engine import run_electronic_engine
from system_patch import apply_system_patch_transaction, preview_requirement_change
import schematic_generation as generation


def receiver_power_architecture():
    return {
        "title": "Generic controller and powered UART peripheral",
        "architecture_revision": 3,
        "materials": [],
        "components": [
            {
                "id": "battery",
                "label": "4S battery",
                "type": "Power Source",
                "voltage": "14.8V nominal",
                "pins": ["VBAT", "GND"],
                "typed_interfaces": [
                    {"id": "battery_vbat", "component_id": "battery", "name": "VBAT", "pin": "VBAT", "interface_kind": "power_source", "direction": "output", "voltage_domain": {"nominal_v": 14.8}},
                    {"id": "battery_gnd", "component_id": "battery", "name": "GND", "pin": "GND", "interface_kind": "ground", "direction": "passive", "voltage_domain": {"nominal_v": 0}},
                ],
            },
            {
                "id": "controller",
                "label": "STM32F405 controller",
                "type": "Controller",
                "voltage": "VBAT input; regulated 5V output",
                "pins": ["VBAT", "GND", "5V", "TX1", "RX1"],
                "typed_interfaces": [
                    {"id": "controller_vbat", "component_id": "controller", "name": "VBAT", "pin": "VBAT", "interface_kind": "power_input", "direction": "input", "voltage_domain": {"nominal_v": 14.8}},
                    {"id": "controller_gnd", "component_id": "controller", "name": "GND", "pin": "GND", "interface_kind": "ground", "direction": "passive", "voltage_domain": {"nominal_v": 0}},
                    {"id": "controller_5v", "component_id": "controller", "name": "5V regulated output", "pin": "5V", "interface_kind": "power_source", "direction": "output", "voltage_domain": {"nominal_v": 5}},
                    {"id": "controller_tx", "component_id": "controller", "name": "TX1", "pin": "TX1", "interface_kind": "data", "direction": "output", "protocol": "uart", "signal_role": "TX"},
                    {"id": "controller_rx", "component_id": "controller", "name": "RX1", "pin": "RX1", "interface_kind": "data", "direction": "input", "protocol": "uart", "signal_role": "RX"},
                ],
            },
            {
                "id": "receiver",
                "label": "Generic 5V UART receiver",
                "type": "Communication",
                "voltage": "5V",
                "interfaces": ["UART"],
                "pins": ["TX", "RX"],
                "typed_interfaces": [
                    {"id": "receiver_tx", "component_id": "receiver", "name": "TX", "pin": "TX", "interface_kind": "data", "direction": "output", "protocol": "uart", "signal_role": "TX"},
                    {"id": "receiver_rx", "component_id": "receiver", "name": "RX", "pin": "RX", "interface_kind": "data", "direction": "input", "protocol": "uart", "signal_role": "RX"},
                ],
            },
        ],
        "connections": [
            {"id": "battery_positive", "from": "battery", "to": "controller", "from_pin": "VBAT", "to_pin": "VBAT", "from_interface_id": "battery_vbat", "to_interface_id": "controller_vbat", "wire_kind": "power", "classification": "positive_power", "label": "VBAT"},
            {"id": "battery_return", "from": "battery", "to": "controller", "from_pin": "GND", "to_pin": "GND", "from_interface_id": "battery_gnd", "to_interface_id": "controller_gnd", "wire_kind": "power", "classification": "ground", "label": "GND"},
            {"id": "receiver_tx", "from": "receiver", "to": "controller", "from_pin": "TX", "to_pin": "RX1", "from_interface_id": "receiver_tx", "to_interface_id": "controller_rx", "wire_kind": "data", "classification": "data", "protocol": "uart", "label": "UART_RX"},
            {"id": "receiver_rx", "from": "controller", "to": "receiver", "from_pin": "TX1", "to_pin": "RX", "from_interface_id": "controller_tx", "to_interface_id": "receiver_rx", "wire_kind": "data", "classification": "data", "protocol": "uart", "label": "UART_TX"},
        ],
    }


def test_engine_blanket_completion_closes_unique_host_power_and_return_without_exact_pad_names():
    result = run_electronic_engine(receiver_power_architecture())
    receiver_issues = [
        item for item in result["structural_blockers"]
        if item.get("subject_id") == "receiver"
    ]
    assert not any(item.get("code") in {"POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"} for item in receiver_issues)
    receiver_edges = [
        item for item in result["architecture"]["connections"]
        if "receiver" in {item.get("from"), item.get("to")}
    ]
    assert any(item.get("classification") == "positive_power" for item in receiver_edges)
    assert any(item.get("classification") == "ground" for item in receiver_edges)
    receiver = next(item for item in result["architecture"]["components"] if item["id"] == "receiver")
    assert "5V_SUPPLY_IN" in receiver.get("pins", [])
    assert "GND_RETURN" in receiver.get("pins", [])


def test_implement_fix_returns_update_system_patch_and_committing_it_removes_power_blockers():
    architecture = receiver_power_architecture()
    preview = preview_requirement_change(
        architecture,
        "Implement the fix for the receiver missing positive supply and return blockers.",
        current_revision=3,
        reasoning_mode="hybrid_llm",
        artifacts={},
    )
    assert preview["ok"] is True
    assert preview["handled"] is True
    assert preview["intent"]["intent"] == "structural_harness_repair"
    assert {item.get("op") for item in preview["system_patch"]["operations"]} >= {
        "upsert_connection",
        "update_component_specification",
    }
    result = apply_system_patch_transaction(
        architecture,
        preview["system_patch"],
        preview["impact_analysis"],
        current_revision=3,
        artifacts={},
    )
    assert result["ok"] is True
    validation = run_electronic_engine(result["architecture"])
    assert not any(
        item.get("subject_id") == "receiver"
        and item.get("code") in {"POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"}
        for item in validation["structural_blockers"]
    )


def semicolon_motor_architecture():
    return {
        "title": "Four-motor semicolon bundle",
        "materials": [
            {"id": "esc_material", "name": "4-in-1 ESC", "quantity": 1},
            {"id": "motor_material", "name": "Brushless motor", "quantity": 4},
        ],
        "components": [
            {
                "id": "esc",
                "label": "4-in-1 ESC",
                "type": "Driver",
                "part_id": "esc_material",
                "pins": [
                    "M1A", "M1B", "M1C", "M2A", "M2B", "M2C",
                    "M3A", "M3B", "M3C", "M4A", "M4B", "M4C",
                ],
            },
            {
                "id": "motor_set",
                "label": "Four motors",
                "type": "Actuator",
                "part_id": "motor_material",
                "quantity": 4,
                "pins": "A/B/C;motor_2_A/B/C;motor_3_A/B/C;motor_4_A/B/C",
            },
        ],
        "connections": [
            {
                "id": "esc_to_motors",
                "from": "esc",
                "to": "motor_set",
                "from_pin": "M1A/B/C;M2A/B/C;M3A/B/C;M4A/B/C",
                "to_pin": "motor_set_1:A/B/C;motor_2_A/B/C;motor_3_A/B/C;motor_4_A/B/C",
                "label": "ESC motor phases",
                "interface": "three-phase motor output",
                "wire_kind": "power",
                "kind": "resource",
            }
        ],
    }


def test_semicolon_four_motor_bundle_expands_to_twelve_resolved_rendered_nets():
    raw_plan = {
        "generation_status": "complete",
        "parts": [
            {"id": "esc", "source_component_ids": ["esc"]},
            {"id": "motor_set", "source_component_ids": ["motor_set"]},
        ],
        "nets": [],
        "architecture_change_proposals": [],
    }
    plan = generation.normalize_schematic_plan(raw_plan, semicolon_motor_architecture())
    motor_nets = [item for item in plan["nets"] if item.get("net_class") == "MOTOR_OUTPUT"]
    assert len(motor_nets) == 12
    assert plan["diagnostics"]["dropped_endpoints"] == []
    assert plan["diagnostics"]["dropped_nets"] == []
    incident = {f"motor_set_{index}": set() for index in range(1, 5)}
    for net in motor_nets:
        for endpoint in net.get("endpoints", []):
            if endpoint.get("part_id") in incident:
                incident[endpoint["part_id"]].add(endpoint.get("pin"))
    assert incident == {f"motor_set_{index}": {"A", "B", "C"} for index in range(1, 5)}
