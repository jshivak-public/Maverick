from __future__ import annotations

from copy import deepcopy

from architecture.virtual_prototype import synchronize_virtual_prototype
from software_workspace import generate_project
from test_software_workspace import canonical_rover_firmware_model
from system_patch import apply_system_patch_transaction, preview_requirement_change, undo_system_patch_transaction
from test_system_patch import rover_architecture


def _part(part_id: str, component_id: str, label: str, pins: list[str], x: int) -> dict:
    return {
        "id": part_id,
        "label": label,
        "source_component_ids": [component_id],
        "x": x,
        "y": 100,
        "manual_metadata": {"owner_note": f"preserve-{part_id}"},
        "pins": [
            {"number": str(index + 1), "label": pin, "electricalType": "passive"}
            for index, pin in enumerate(pins)
        ],
    }


def synchronized_artifacts(architecture: dict) -> dict:
    prototype, _ = synchronize_virtual_prototype(architecture, previous=None)
    for part in prototype.get("parts", []):
        if "range_sensor" in part.get("source_component_ids", []):
            part["manual_note"] = "keep-unrelated-prototype-note"
            part["transform"]["position"]["x"] += 17

    software = generate_project(architecture, firmware_model=canonical_rover_firmware_model(architecture))
    software["files"]["src/custom_user_logic.cpp"] = "// unrelated manual firmware\n"

    schematic = {
        "schematicRevision": 3,
        "architectureSourceRevision": architecture["architecture_revision"],
        "schematicSyncStatus": "synced",
        "schematicParts": [
            _part("battery_symbol", "main_battery", "Main battery", ["+", "-"], 100),
            _part("driver_symbol", "motor_driver", "Motor driver", ["V+", "GND", "M1A", "M1B"], 320),
            _part("motor_symbol", "drive_motors", "Drive motors", ["M+", "M-"], 560),
            _part("sensor_symbol", "range_sensor", "Front range sensor", ["VCC", "GND", "DATA"], 320),
        ],
        "traces": [
            {
                "id": "manual_main_power",
                "points": [{"pinId": "battery_symbol-pin-1"}, {"pinId": "driver_symbol-pin-1"}],
                "netId": "24v_main",
                "netClass": "POWER",
                "manual": True,
                "customRoute": "preserve-this-route",
            },
            {
                "id": "manual_motor_output",
                "points": [{"pinId": "driver_symbol-pin-3"}, {"pinId": "motor_symbol-pin-1"}],
                "netId": "motor_left",
                "netClass": "MOTOR_OUTPUT",
                "manual": True,
            },
            {
                "id": "unrelated_sensor_trace",
                "points": [{"pinId": "sensor_symbol-pin-3"}, {"pinId": "driver_symbol-pin-2"}],
                "netId": "unrelated_sensor_data",
                "netClass": "SIGNAL",
                "manual": True,
                "customMetadata": {"keep": True},
            },
        ],
    }
    return {
        "schematic": schematic,
        "virtual_prototype": prototype,
        "software_workspace": software,
    }


def test_payload_preview_contains_concrete_atomic_synchronization_plan():
    architecture = rover_architecture()
    artifacts = synchronized_artifacts(architecture)
    preview = preview_requirement_change(
        architecture,
        "Increase payload from 20 pounds to 40 pounds while keeping the two-hour runtime.",
        current_revision=12,
        artifacts=artifacts,
    )
    plan = preview["synchronization_plan"]
    values = plan["proposed_values"]
    assert plan["status"] == "ready_for_explicit_propagation"
    assert plan["revision_label"] == "Revision 13 — proposed canonical revision with explicit change propagation"
    assert values["motor"]["exact_part"] == "Greartisan 24V 350W 60RPM DC Worm Gear Motor"
    assert values["motor_driver"]["continuous_current_a_per_channel"] == 30
    assert values["battery"]["capacity_ah"] == 25
    assert values["protection"] == {
        "exact_part": "Blue Sea Systems MIDI/AMI Fuse Block with 60A MIDI Fuse",
        "fuse_rating_a": 60,
        "main_wire_awg": 8,
        "motor_branch_wire_awg": 12,
        "estimated_fuse_price_usd": 31,
        "estimated_wire_price_usd": 35,
    }
    artifact_ids = {item["artifact"] for item in plan["artifacts"]}
    assert {
        "requirements", "system_map", "power_budget", "bom", "schematic",
        "firmware_workspace", "virtual_prototype", "mass_estimate",
        "test_plan", "flight_time_test", "build_plan",
    }.issubset(artifact_ids)
    graph = plan["propagation_graph"]
    assert graph["summary"]["complete"] is False
    assert graph["summary"]["all_current"] is False
    assert any(edge["type"] == "evaluated_unaffected" for edge in graph["edges"])
    prototype_plan = next(item for item in plan["artifacts"] if item["artifact"] == "virtual_prototype")
    assert prototype_plan["status"] == "stale_requires_ai_regeneration"


def test_approved_payload_revision_synchronizes_every_artifact_and_preserves_manual_work():
    architecture = rover_architecture()
    artifacts = synchronized_artifacts(architecture)
    before_artifacts = deepcopy(artifacts)
    preview = preview_requirement_change(
        architecture,
        "Increase payload from 20 pounds to 40 pounds while keeping the two-hour runtime.",
        current_revision=12,
        artifacts=artifacts,
    )
    result = apply_system_patch_transaction(
        architecture,
        preview["system_patch"],
        preview["impact_analysis"],
        current_revision=12,
        artifacts=artifacts,
        user_request="Increase payload from 20 pounds to 40 pounds while keeping the two-hour runtime.",
    )
    assert result["ok"] is True
    assert result["revision_label"] == "Revision 13 — canonical system committed; explicit propagation remains open until every affected output is resolved"
    assert result["synchronization_status"] == "propagation_pending"

    updated_architecture = result["architecture"]
    component_by_id = {item["id"]: item for item in updated_architecture["components"]}
    assert component_by_id["drive_motors"]["exact_part"] == "Greartisan 24V 350W 60RPM DC Worm Gear Motor"
    assert component_by_id["motor_driver"]["exact_part"] == "Cytron MDDS30 7-35V 30A Dual Channel SmartDrive"
    assert component_by_id["main_battery"]["design_ratings"]["capacity_ah"] == 25
    assert component_by_id["main_fuse"]["design_ratings"]["fuse_rating_a"] == 60
    assert updated_architecture["software_configuration"]["constants"] == {
        "PAYLOAD_LB": 40,
        "MAX_MOTOR_CURRENT_A": 21.0,
        "BATTERY_CAPACITY_AH": 25.0,
        "MAX_ACCELERATION_MPS2": 0.7,
    }
    assert updated_architecture["cost_estimate"]["projected_total_usd"] == 938
    statuses = updated_architecture["artifact_statuses"]
    assert statuses["virtual_prototype"]["status"] == "requires_regeneration"
    assert statuses["bom"]["status"] == "substitution_required"
    assert statuses["test_plan"]["status"] == "invalidated"
    assert statuses["build_plan"]["status"] == "blocked"
    assert statuses["system_map"]["status"] == "current"
    assert statuses["electrical_architecture"]["status"] == "current"
    assert statuses["schematic"]["status"] == "current"
    assert statuses["firmware_workspace"]["status"] == "current"
    graph = result["change_propagation_graph"]
    graph_nodes = {item.get("artifact_type"): item for item in graph["nodes"] if item.get("artifact_type")}
    assert graph_nodes["bom"]["resolution"] == "pending_regeneration"
    assert graph_nodes["schematic"]["resolution"] == "applied"
    assert graph_nodes["firmware_workspace"]["resolution"] == "applied"
    assert graph_nodes["virtual_prototype"]["resolution"] == "pending_regeneration"
    assert graph["summary"]["complete"] is False
    assert graph["summary"]["all_current"] is False

    bundle = result["synchronized_artifacts"]
    schematic = bundle["schematic"]["artifact"]
    assert schematic["schematicRevision"] == 4
    manual_power = next(item for item in schematic["traces"] if item["id"] == "manual_main_power")
    assert manual_power["manual"] is True
    assert manual_power["customRoute"] == "preserve-this-route"
    assert manual_power["minimumWireGauge"] == "8 AWG"
    assert manual_power["designCurrentA"] == 60
    unrelated_trace = next(item for item in schematic["traces"] if item["id"] == "unrelated_sensor_trace")
    assert unrelated_trace == before_artifacts["schematic"]["traces"][2]

    prototype = bundle["virtual_prototype"]["artifact"]
    preserved = next(item for item in prototype["parts"] if "range_sensor" in item.get("source_component_ids", []))
    assert preserved["manual_note"] == "keep-unrelated-prototype-note"
    assert preserved["transform"]["position"]["x"] == next(
        item for item in before_artifacts["virtual_prototype"]["parts"] if "range_sensor" in item.get("source_component_ids", [])
    )["transform"]["position"]["x"]
    assert prototype["architecture_revision"] == 12
    assert prototype["stale_against_architecture_revision"] == 13
    assert prototype["ai_regeneration_required"] is True
    assert bundle["virtual_prototype"]["status"] == "stale_requires_ai_regeneration"
    assert bundle["virtual_prototype"]["diagnostics"]["backend_geometry_generation"] is False
    assert bundle["virtual_prototype"]["validation"]["valid"] is True
    assert bundle["virtual_prototype"]["cad_validation"]["valid"] is True

    software = bundle["software_workspace"]["artifact"]
    assert software["files"]["src/custom_user_logic.cpp"] == "// unrelated manual firmware\n"
    assert "MAX_MOTOR_CURRENT_A = 21.0f" in software["files"]["include/safety_limits.h"]
    assert "MAX_ACCELERATION_MPS2 = 0.7f" in software["files"]["include/safety_limits.h"]
    assert "BATTERY_CAPACITY_AH = 25.0f" in software["files"]["include/hardware_config.h"]
    assert "PAYLOAD_LB = 40.0f" in software["files"]["include/system_requirements.h"]
    assert software["validation"]["ok"] is True


def test_synchronized_revision_undo_restores_all_artifacts_atomically():
    architecture = rover_architecture()
    artifacts = synchronized_artifacts(architecture)
    original = deepcopy(artifacts)
    preview = preview_requirement_change(
        architecture,
        "Increase payload to 40 pounds while keeping runtime the same.",
        current_revision=12,
        artifacts=artifacts,
    )
    applied = apply_system_patch_transaction(
        architecture,
        preview["system_patch"],
        preview["impact_analysis"],
        current_revision=12,
        artifacts=artifacts,
    )
    assert applied["ok"]
    undo = undo_system_patch_transaction(
        applied["architecture"],
        patch_id=applied["patch_id"],
        current_revision=13,
        artifacts={
            "schematic": applied["synchronized_artifacts"]["schematic"]["artifact"],
            "virtual_prototype": applied["synchronized_artifacts"]["virtual_prototype"]["artifact"],
            "software_workspace": applied["synchronized_artifacts"]["software_workspace"]["artifact"],
        },
    )
    assert undo["ok"] is True
    restored = undo["synchronized_artifacts"]
    assert restored["schematic"]["artifact"] == original["schematic"]
    assert restored["virtual_prototype"]["artifact"] == original["virtual_prototype"]
    assert restored["software_workspace"]["artifact"] == original["software_workspace"]
    assert undo["architecture"].get("system_revision_metrics") is None
    assert undo["architecture"].get("software_configuration") is None
    assert undo["architecture"].get("synchronization_state") is None
