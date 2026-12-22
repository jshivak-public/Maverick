from __future__ import annotations

import json
from copy import deepcopy

from flask import Flask

import schematic_generation
from architecture import service


def ground_station_architecture(*, include_monitor: bool = False):
    components = [
        {
            "id": "ground_antenna_a",
            "label": "Ground RHCP Antenna A",
            "type": "Communication",
            "layer": "communication",
            "part_id": "ground_antenna",
            "pins": ["SMA male"],
        },
        {
            "id": "ground_antenna_b",
            "label": "Ground RHCP Antenna B",
            "type": "Communication",
            "layer": "communication",
            "part_id": "ground_antenna",
            "pins": ["SMA male"],
        },
        {
            "id": "monitor_battery",
            "label": "3S Ground Monitor Battery",
            "type": "Power Source",
            "layer": "power",
            "part_id": "monitor_battery",
            "pins": ["XT60 VBAT+", "XT60 GND-"],
        },
    ]
    if include_monitor:
        components.append({
            "id": "ground_monitor",
            "label": "Ground FPV Monitor",
            "type": "Display",
            "layer": "display",
            "part_id": "monitor",
            "pins": ["DC+", "DC-", "ANT A SMA female", "ANT B SMA female"],
        })
    return {
        "title": "Analog FPV ground station",
        "materials": [
            {
                "id": "monitor",
                "name": "Ground FPV Monitor",
                "category": "External Interface",
                "exact_part": "Eachine LCD5802D 7 Inch 5.8GHz Diversity FPV Monitor",
                "why": "Receives and displays live analog video.",
            },
            {
                "id": "ground_antenna",
                "name": "Ground monitor antennas",
                "category": "RF Communication",
                "exact_part": "Foxeer RHCP SMA antenna",
            },
            {
                "id": "monitor_battery",
                "name": "Ground monitor battery",
                "category": "Power Source",
                "exact_part": "3S LiPo battery with XT60",
            },
        ],
        "components": components,
        "connections": [
            {
                "id": "ground_ant_a_to_monitor",
                "from": "ground_antenna_a",
                "to": "ground_monitor",
                "from_pin": "SMA male",
                "to_pin": "ANT A SMA female",
                "interface": "Monitor RF input A",
                "kind": "data",
            },
            {
                "id": "ground_ant_b_to_monitor",
                "from": "ground_antenna_b",
                "to": "ground_monitor",
                "from_pin": "SMA male",
                "to_pin": "ANT B SMA female",
                "interface": "Monitor RF input B",
                "kind": "data",
            },
            {
                "id": "monitor_battery_to_monitor_pos",
                "from": "monitor_battery",
                "to": "ground_monitor",
                "from_pin": "XT60 VBAT+",
                "to_pin": "DC+",
                "interface": "Monitor DC input",
                "kind": "resource",
            },
            {
                "id": "monitor_battery_to_monitor_gnd",
                "from": "monitor_battery",
                "to": "ground_monitor",
                "from_pin": "XT60 GND-",
                "to_pin": "DC-",
                "interface": "Monitor DC return",
                "kind": "resource",
            },
        ],
    }


def ground_station_plan(*, status: str = "complete", with_proposal: bool = False):
    proposals = []
    if with_proposal:
        proposals = [{
            "id": "add_ground_monitor",
            "title": "Add ground monitor",
            "summary": "Expose the monitor as a canonical component.",
            "affected_component_ids": ["ground_monitor"],
        }]
    return {
        "schema_version": "1.0",
        "generation_status": status,
        "title": "Analog FPV ground monitor schematic",
        "parts": [
            {"id": "ground_antenna_a", "source_component_ids": ["ground_antenna_a"]},
            {"id": "ground_antenna_b", "source_component_ids": ["ground_antenna_b"]},
            {"id": "monitor_battery", "source_component_ids": ["monitor_battery"]},
            {"id": "ground_monitor", "source_component_ids": ["ground_monitor"]},
        ],
        "nets": [
            {
                "id": "monitor_rf_a",
                "label": "RF A",
                "net_class": "RF",
                "endpoints": [
                    {"part_id": "ground_antenna_a", "pin": "SMA male"},
                    {"part_id": "ground_monitor", "pin": "ANT A SMA female"},
                ],
            },
            {
                "id": "monitor_rf_b",
                "label": "RF B",
                "net_class": "RF",
                "endpoints": [
                    {"part_id": "ground_antenna_b", "pin": "SMA male"},
                    {"part_id": "ground_monitor", "pin": "ANT B SMA female"},
                ],
            },
            {
                "id": "monitor_vbat",
                "label": "MONITOR_VBAT",
                "net_class": "POWER",
                "endpoints": [
                    {"part_id": "monitor_battery", "pin": "XT60 VBAT+"},
                    {"part_id": "ground_monitor", "pin": "DC+"},
                ],
            },
            {
                "id": "monitor_gnd",
                "label": "MONITOR_GND",
                "net_class": "GND",
                "endpoints": [
                    {"part_id": "monitor_battery", "pin": "XT60 GND-"},
                    {"part_id": "ground_monitor", "pin": "DC-"},
                ],
            },
        ],
        "architecture_change_proposals": proposals,
    }


def test_architecture_endpoint_repair_restores_missing_ground_monitor():
    architecture = ground_station_architecture()
    service.normalize_connection_component_endpoints(architecture)

    monitor = next(component for component in architecture["components"] if component["id"] == "ground_monitor")
    assert monitor["type"] == "Display"
    assert monitor["layer"] == "display"
    assert set(monitor["pins"]) == {"DC+", "DC-", "ANT A SMA female", "ANT B SMA female"}
    assert len(architecture["connections"]) == 4
    assert architecture["_endpoint_component_repairs"][0]["component_id"] == "ground_monitor"


def test_schematic_normalization_keeps_monitor_battery_and_both_diversity_antennas_connected():
    plan = schematic_generation.normalize_schematic_plan(
        ground_station_plan(),
        ground_station_architecture(),
    )

    assert {"ground_monitor", "monitor_battery", "ground_antenna_a", "ground_antenna_b"}.issubset(
        {part["id"] for part in plan["parts"]}
    )
    assert len(plan["nets"]) == 4
    assert plan["diagnostics"]["unconnected_parts"] == []
    assert plan["diagnostics"]["incomplete_core_parts"] == []
    assert schematic_generation._semantic_plan_issues(plan) == []
    assert plan["diagnostics"]["recovered_architecture_components"][0]["component_id"] == "ground_monitor"


def test_generation_retries_model_declared_partial_plan_and_returns_complete_ground_station(monkeypatch):
    monkeypatch.setenv("SCHEMATIC_GENERATION_MODE", "legacy_ai")
    responses = iter([
        ground_station_plan(status="needs_architecture_changes", with_proposal=True),
        ground_station_plan(status="complete"),
    ])
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["purpose"])
        return deepcopy(next(responses))

    monkeypatch.setattr(schematic_generation, "call_llm_json", fake_call)
    monkeypatch.setattr(schematic_generation, "architecture_blockers_for_schematic", lambda _architecture: [])
    monkeypatch.setenv("SCHEMATIC_GENERATION_MAX_REPAIR_PASSES", "3")
    app = Flask(__name__)
    app.register_blueprint(schematic_generation.schematic_generation_bp, url_prefix="/api")
    response = app.test_client().post(
        "/api/schematic/generate/stream",
        json={"architecture": ground_station_architecture(), "user_request": "Generate the complete ground station schematic."},
    )

    packets = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
    final = next(packet["data"] for packet in packets if packet.get("type") == "final")
    assert calls == ["schematic_generation", "schematic_generation_repair_1"]
    assert final["status"] == "complete"
    assert final["blockers"] == []
    assert final["architecture_change_proposals"] == []
    assert {"ground_monitor", "monitor_battery", "ground_antenna_a", "ground_antenna_b"}.issubset(
        {part["id"] for part in final["schematic_plan"]["parts"]}
    )
    assert final["schematic_plan"]["diagnostics"]["repair_history"][-1]["after_issue_count"] == 0
