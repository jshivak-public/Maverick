from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from architecture.system_map import normalize_or_derive_system_map
from system_patch import (
    apply_system_patch_transaction,
    build_impact_analysis,
    build_system_patch,
    parse_change_intent,
    preview_requirement_change,
    traverse_dependency_graph,
    undo_system_patch_transaction,
    validate_system_patch,
)

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "system_map_delivery_rover.json"


def rover_architecture(revision=12):
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    architecture = deepcopy(fixture["architecture"])
    architecture["planning_contract"] = deepcopy(fixture["planning_contract"])
    architecture["system_map"] = normalize_or_derive_system_map(
        architecture,
        planning_contract=architecture["planning_contract"],
    )[0]
    architecture["architecture_revision"] = revision
    architecture["notes"] = ["Keep this unrelated note."]
    architecture["components"][8]["manual_metadata"] = {"placement": "front-left"}
    architecture["components"][8]["datasheet_evidence"] = ["range-sensor-datasheet"]
    return architecture


@pytest.mark.parametrize(
    "prompt_text,kind,new_value",
    [
        ("Increase payload from 20 lb to 40 lb while keeping two-hour runtime.", "payload", 40),
        ("Double the payload but don't reduce battery life.", "payload", 40),
        ("Make it carry 40 pounds.", "payload", 40),
        ("Change runtime to three hours.", "runtime", 3),
        ("Increase top speed to 10 miles per hour while preserving the payload.", "speed", 10),
    ],
)
def test_requirement_intent_parsing(prompt_text, kind, new_value):
    intent = parse_change_intent(prompt_text, rover_architecture())
    assert intent["handled"] is True
    assert intent["intent"] == "modify_requirement"
    assert intent["change_kind"] == kind
    assert intent["new_value"] == new_value


def test_non_requirement_requests_do_not_enter_requirement_flow():
    architecture = rover_architecture()
    assert parse_change_intent("Why did you choose this motor?", architecture)["handled"] is False
    assert parse_change_intent("Rename the rover to Atlas.", architecture)["handled"] is False
    sensor = parse_change_intent("Replace the front distance sensor with a 2D lidar while preserving the existing motors and battery.", architecture)
    assert sensor["handled"] is True
    assert sensor["intent"] == "multidisciplinary_component_change"


def test_dependency_traversal_reaches_payload_downstream_nodes_and_excludes_obstacle_sensor():
    architecture = rover_architecture()
    context = traverse_dependency_graph(architecture, ["req_payload"], max_depth=5)
    node_ids = set(context["node_ids"])
    assert "req_payload" in node_ids
    assert "mechanical_chassis" in node_ids
    assert "electrical_drive_motors" in node_ids
    assert "electrical_motor_driver" in node_ids
    assert "electrical_main_battery" in node_ids
    assert "sw_motor_control" in node_ids
    assert "electrical_range_sensor" not in node_ids


def test_payload_impact_analysis_has_cross_domain_traceability_and_uncertainty():
    architecture = rover_architecture()
    preview = preview_requirement_change(
        architecture,
        "Increase the payload from 20 pounds to 40 pounds while keeping the two-hour runtime.",
        current_revision=12,
    )
    analysis = preview["impact_analysis"]
    by_id = {item["id"]: item for item in analysis["changes"]}
    assert preview["ok"] is True
    assert by_id["impact_payload_requirement"]["before"] == 20
    assert by_id["impact_payload_requirement"]["after"] == 40
    assert by_id["impact_runtime_preserved"]["impact_type"] == "no_change"
    assert by_id["impact_budget_risk"]["impact_type"] == "rating_recheck"
    assert by_id["impact_budget_risk"]["after"]["projected_total_usd"] == 938
    assert by_id["impact_motor_torque"]["requires_user_decision"] is True
    assert by_id["impact_motor_torque"]["after"]["maximum_current_a_per_motor"] == 21
    assert by_id["impact_battery_capacity"]["after"]["capacity_ah"] == 25
    assert set(analysis["affected_domains"]) == {"requirements", "mechanical", "electrical", "software"}
    assert {item["artifact"] for item in analysis["affected_artifacts"]} >= {
        "requirements", "system_map", "electrical_architecture", "mechanical_specification",
        "bom", "schematic", "firmware_configuration", "test_plan", "cost_estimate",
    }
    assert analysis["unresolved_questions"]
    assert {item["artifact"] for item in analysis["unaffected_artifacts"]} >= {
        "project_metadata", "obstacle_sensor_selection", "manual_schematic_routing",
    }
    assert all(item.get("depends_on") is not None for item in analysis["affected_artifacts"])


def test_payload_patch_contains_bounded_supported_operations_and_preserves_runtime():
    architecture = rover_architecture()
    preview = preview_requirement_change(architecture, "Make it carry 40 pounds without losing battery life.")
    patch = preview["system_patch"]
    operation_names = {item["op"] for item in patch["operations"]}
    assert "set_requirement" in operation_names
    assert "update_system_node" in operation_names
    assert "update_component_specification" in operation_names
    assert "update_software_configuration" in operation_names
    assert "add_verification_item" in operation_names
    assert "mark_artifact_stale" not in operation_names
    assert "regenerate_derived_artifact" in operation_names
    assert "replace_component" in operation_names
    assert "update_architecture_field" in operation_names
    assert "upsert_bom_item" in operation_names
    assert "req_runtime" in patch["preserved_requirement_ids"]
    assert validate_system_patch(architecture, patch, current_revision=12)["valid"] is True


def test_invalid_patch_cases_are_rejected_without_mutation():
    architecture = rover_architecture()
    preview = preview_requirement_change(architecture, "Make it carry 40 pounds.")
    patch = deepcopy(preview["system_patch"])
    patch["base_revision"] = 11
    result = apply_system_patch_transaction(architecture, patch, preview["impact_analysis"], current_revision=12)
    assert result["ok"] is False
    assert result["status"] == "revision_conflict"
    assert result["architecture"] == architecture

    missing = deepcopy(preview["system_patch"])
    missing["operations"].append({"op": "update_system_node", "node_id": "missing_node", "changes": {"label": "bad"}})
    validation = validate_system_patch(architecture, missing, current_revision=12)
    assert validation["valid"] is False
    assert any(item["code"] == "system_node_not_found" for item in validation["errors"])

    unsupported = deepcopy(preview["system_patch"])
    unsupported["operations"] = [{"op": "regenerate_everything"}]
    validation = validate_system_patch(architecture, unsupported, current_revision=12)
    assert any(item["code"] == "unsupported_operation" for item in validation["errors"])


def test_preserved_requirement_cannot_be_modified():
    architecture = rover_architecture()
    patch = {
        "base_revision": 12,
        "preserved_requirement_ids": ["req_runtime"],
        "operations": [{
            "op": "update_requirement",
            "requirement_id": "req_runtime",
            "changes": {"minimum_runtime_hours": 1},
        }],
    }
    validation = validate_system_patch(architecture, patch, current_revision=12)
    assert validation["valid"] is False
    assert any(item["code"] == "preserved_requirement_modified" for item in validation["errors"])


def test_no_mutation_before_approval_and_reject_is_naturally_noop():
    architecture = rover_architecture()
    before = deepcopy(architecture)
    preview = preview_requirement_change(architecture, "Increase payload to 40 pounds while keeping runtime the same.")
    assert preview["handled"] is True
    assert architecture == before


def test_approved_payload_patch_applies_atomically_once_and_preserves_unrelated_work():
    architecture = rover_architecture()
    before = deepcopy(architecture)
    preview = preview_requirement_change(architecture, "Increase payload to 40 pounds while keeping runtime the same.")
    result = apply_system_patch_transaction(
        architecture,
        preview["system_patch"],
        preview["impact_analysis"],
        user_request="Increase payload to 40 pounds while keeping runtime the same.",
        current_revision=12,
    )
    assert result["ok"] is True
    assert result["design_revision_after"] == 13
    updated = result["architecture"]
    payload_node = next(item for item in updated["system_map"]["nodes"] if item["id"] == "req_payload")
    runtime_node = next(item for item in updated["system_map"]["nodes"] if item["id"] == "req_runtime")
    assert payload_node["specifications"]["minimum_payload_lb"] == 40
    assert runtime_node["specifications"]["minimum_runtime_hours"] == 2
    assert updated["notes"] == before["notes"]
    before_sensor = next(item for item in before["components"] if item["id"] == "range_sensor")
    after_sensor = next(item for item in updated["components"] if item["id"] == "range_sensor")
    assert after_sensor == before_sensor
    assert updated["artifact_statuses"]["schematic"]["status"] == "not_generated"
    assert updated["artifact_statuses"]["virtual_prototype"]["status"] == "not_generated"
    assert result["synchronization_status"] == "propagation_pending"
    assert result["revision_label"] == "Revision 13 — canonical system committed; explicit propagation remains open until every affected output is resolved"
    assert updated["artifact_dependencies"]["schematic"] == [
        "electrical_components", "electrical_connections", "electrical_ratings",
    ]
    assert len(updated["verification_items"]) >= 10
    assert len(updated["system_patch_history"]) == 1
    before_blocker_ids = {item.get("id") or item.get("code") for item in result["validation"]["electrical_before"]["structural_blockers"]}
    after_blocker_ids = {item.get("id") or item.get("code") for item in result["validation"]["electrical_after"]["structural_blockers"]}
    assert not (after_blocker_ids - before_blocker_ids)


def test_failed_operation_rolls_back_everything():
    architecture = rover_architecture()
    preview = preview_requirement_change(architecture, "Increase payload to 40 pounds.")
    patch = deepcopy(preview["system_patch"])
    # Bypass pre-validation with a valid ID, then create a runtime application failure via malformed node collection.
    broken_architecture = deepcopy(architecture)
    broken_architecture["system_map"]["nodes"] = tuple(broken_architecture["system_map"]["nodes"])
    result = apply_system_patch_transaction(
        broken_architecture,
        patch,
        preview["impact_analysis"],
        current_revision=12,
    )
    # Tuples normalize safely in the current implementation; force a deterministic failure instead.
    if result["ok"]:
        patch = deepcopy(preview["system_patch"])
        patch["operations"].insert(1, {"op": "update_bom_item", "bom_item_id": "missing", "changes": {"x": 1}})
        result = apply_system_patch_transaction(architecture, patch, preview["impact_analysis"], current_revision=12)
    assert result["ok"] is False
    assert result["architecture"] == architecture or result["architecture"] == broken_architecture
    assert result["design_revision_after"] == 12


def test_undo_restores_20_pound_state_and_records_new_revision():
    architecture = rover_architecture()
    preview = preview_requirement_change(architecture, "Increase payload to 40 pounds while keeping runtime the same.")
    applied = apply_system_patch_transaction(architecture, preview["system_patch"], preview["impact_analysis"], current_revision=12)
    undone = undo_system_patch_transaction(applied["architecture"], current_revision=13)
    assert undone["ok"] is True
    assert undone["design_revision_after"] == 14
    restored = undone["architecture"]
    payload_node = next(item for item in restored["system_map"]["nodes"] if item["id"] == "req_payload")
    assert payload_node["specifications"]["minimum_payload_lb"] == 20
    assert restored["system_patch_history"][-1]["undone"] is True


def test_stale_preview_cannot_apply_after_another_revision():
    architecture = rover_architecture()
    preview = preview_requirement_change(architecture, "Increase payload to 40 pounds.")
    changed = deepcopy(architecture)
    changed["architecture_revision"] = 13
    result = apply_system_patch_transaction(changed, preview["system_patch"], preview["impact_analysis"], current_revision=13)
    assert result["ok"] is False
    assert result["status"] == "revision_conflict"
    assert result["architecture"] == changed


def test_sensor_change_is_focused_and_preserves_motor_and_battery_operations():
    architecture = rover_architecture()
    preview = preview_requirement_change(
        architecture,
        "Replace the front distance sensor with a 2D lidar while preserving the existing motors and battery.",
    )
    assert preview["handled"] is True
    assert preview["impact_analysis"]["intent"]["change_kind"] == "sensor_replacement"
    replacement_ops = [item for item in preview["system_patch"]["operations"] if item["op"] == "replace_component"]
    assert [item["component_id"] for item in replacement_ops] == ["range_sensor"]
    assert not any(item.get("component_id") in {"drive_motors", "main_battery"} for item in replacement_ops)


def test_preview_endpoint_contract(client):
    response = client.post("/api/system/change/preview", json={
        "architecture": rover_architecture(),
        "design_revision": 12,
        "user_request": "Increase payload from 20 pounds to 40 pounds while keeping the two-hour runtime.",
    })
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["handled"] is True
    assert payload["action"] == "impact_preview"
    assert payload["impact_analysis"]["base_revision"] == 12
    assert payload["system_patch"]["base_revision"] == 12


@pytest.fixture
def client():
    from main import app
    app.config.update(TESTING=True)
    return app.test_client()


def test_apply_and_undo_endpoints_commit_only_after_explicit_call(client):
    architecture = rover_architecture()
    preview_response = client.post("/api/system/change/preview", json={
        "architecture": architecture,
        "design_revision": 12,
        "user_request": "Increase payload from 20 pounds to 40 pounds while keeping the two-hour runtime.",
    })
    preview = preview_response.get_json()
    assert architecture["architecture_revision"] == 12

    apply_response = client.post("/api/system/patch/apply", json={
        "architecture": architecture,
        "design_revision": 12,
        "impact_analysis": preview["impact_analysis"],
        "system_patch": preview["system_patch"],
        "user_request": "Increase payload from 20 pounds to 40 pounds while keeping the two-hour runtime.",
    })
    assert apply_response.status_code == 200
    applied = apply_response.get_json()
    assert applied["ok"] is True
    assert applied["design_revision_after"] == 13

    undo_response = client.post("/api/system/patch/undo", json={
        "architecture": applied["architecture"],
        "design_revision": 13,
        "patch_id": applied["patch_id"],
    })
    assert undo_response.status_code == 200
    undone = undo_response.get_json()
    assert undone["ok"] is True
    assert undone["design_revision_after"] == 14
    payload = next(node for node in undone["architecture"]["system_map"]["nodes"] if node["id"] == "req_payload")
    assert payload["specifications"]["minimum_payload_lb"] == 20


def test_apply_endpoint_rejects_stale_preview_without_partial_commit(client):
    architecture = rover_architecture()
    preview = preview_requirement_change(architecture, "Make it carry 40 pounds.")
    changed = deepcopy(architecture)
    changed["architecture_revision"] = 13
    response = client.post("/api/system/patch/apply", json={
        "architecture": changed,
        "design_revision": 13,
        "impact_analysis": preview["impact_analysis"],
        "system_patch": preview["system_patch"],
    })
    assert response.status_code == 409
    payload = response.get_json()
    assert payload["status"] == "revision_conflict"
    assert payload["architecture"] == changed


def grouped_proxy_rover_architecture(revision=1):
    """Small production-shaped fixture that reproduces the disabled approval bug.

    Requirement nodes reference electrical parts for traceability while grouped
    electrical subsystem nodes reference several canonical components.
    """
    return {
        "architecture_revision": revision,
        "title": "Grouped proxy rover",
        "planning_contract": {
            "requirements": [
                {"id": "req_payload", "description": "Carry 20 pounds", "minimum_payload_lb": 20},
                {"id": "req_runtime", "description": "Operate for two hours", "minimum_runtime_hours": 2},
                {"id": "req_budget", "description": "Cost less than $1,000", "maximum_cost_usd": 1000},
            ]
        },
        "components": [
            {
                "id": "motor_driver_board", "label": "Dual motor driver", "type": "Driver",
                "layer": "actuator", "role": "Power stage", "description": "Supplies both drive motors.",
            },
            {
                "id": "left_motor", "label": "Left geared motor", "type": "Actuator",
                "layer": "actuator", "role": "Left propulsion", "description": "Moves the rover.",
            },
            {
                "id": "battery_pack", "label": "Main battery pack", "type": "Power Source",
                "layer": "power", "role": "Runtime energy source", "description": "Powers the rover.",
            },
            {
                "id": "emergency_stop_switch", "label": "Emergency stop", "type": "Power Distribution",
                "layer": "power", "role": "Safety disconnect", "description": "Interrupts power.",
            },
        ],
        "connections": [],
        "materials": [],
        "system_map": {
            "version": 1,
            "nodes": [
                {
                    "id": "req_payload", "domain": "requirements", "kind": "requirement",
                    "label": "20-pound payload", "summary": "Carry 20 pounds.",
                    "specifications": {"payload_lb": 20}, "related_component_ids": [],
                },
                {
                    "id": "req_runtime", "domain": "requirements", "kind": "requirement",
                    "label": "Two-hour runtime", "summary": "Operate for two hours.",
                    "specifications": {"runtime_hours": 2},
                    "related_component_ids": ["battery_pack", "motor_driver_board"],
                },
                {
                    "id": "req_budget", "domain": "requirements", "kind": "requirement",
                    "label": "Budget below $1,000", "summary": "Remain under budget.",
                    "specifications": {"budget_usd": 1000}, "related_component_ids": [],
                },
                {
                    "id": "chassis_system", "domain": "mechanical", "kind": "structure",
                    "label": "Payload chassis", "summary": "Supports the payload.",
                    "specifications": {}, "related_component_ids": [],
                },
                {
                    "id": "drive_system", "domain": "electrical", "kind": "drive",
                    "label": "Differential drive", "summary": "Grouped motors and driver.",
                    "specifications": {}, "related_component_ids": ["motor_driver_board", "left_motor"],
                },
                {
                    "id": "power_system", "domain": "electrical", "kind": "power",
                    "label": "Power system", "summary": "Grouped battery and E-stop.",
                    "specifications": {}, "related_component_ids": ["battery_pack", "emergency_stop_switch"],
                },
            ],
            "relationships": [
                {"id": "r_payload_chassis", "from": "req_payload", "to": "chassis_system", "type": "constrains", "label": "Payload load"},
                {"id": "r_runtime_power", "from": "req_runtime", "to": "power_system", "type": "constrains", "label": "Runtime energy"},
                {"id": "r_power_drive", "from": "power_system", "to": "drive_system", "type": "powers", "label": "Drive power"},
            ],
        },
    }


def test_grouped_component_proxies_merge_duplicate_updates_and_leave_preview_applicable():
    architecture = grouped_proxy_rover_architecture()
    preview = preview_requirement_change(
        architecture,
        "Increase the payload from 20 pounds to 40 pounds while keeping the two-hour runtime.",
        current_revision=1,
    )
    assert preview["ok"] is True
    assert preview["patch_validation"]["valid"] is True

    operations = preview["system_patch"]["operations"]
    signatures = []
    for operation in operations:
        target = (
            operation.get("requirement_id") or operation.get("node_id")
            or operation.get("module_id") or operation.get("component_id")
            or operation.get("bom_item_id") or operation.get("artifact")
            or (operation.get("item") or {}).get("id")
        )
        signatures.append((operation["op"], target))
    mergeable = {
        "update_requirement", "update_system_node", "update_software_configuration",
        "update_component_specification", "update_bom_item",
    }
    mergeable_signatures = [signature for signature in signatures if signature[0] in mergeable]
    assert len(mergeable_signatures) == len(set(mergeable_signatures))

    drive_update = next(
        operation for operation in operations
        if operation.get("op") == "update_system_node" and operation.get("node_id") == "drive_system"
    )
    assert drive_update["changes"]["specifications.torque_target_status"] == "calculation_required"
    assert drive_update["changes"]["specifications.continuous_current_status"] == "rating_recheck_required"

    component_targets = {
        operation.get("component_id") for operation in operations
        if operation.get("op") == "update_component_specification"
    }
    assert "left_motor" in component_targets
    assert "motor_driver_board" in component_targets


def test_payload_patch_preserves_component_to_material_lineage_and_commits():
    """Regression for the production 422 approval rollback.

    Production architectures use graph component IDs such as
    ``main_fuse_block`` while the corresponding BoM/material identity is
    ``main_fuse`` through ``part_id``. The patch must update that existing row,
    not create a second required protective material that is absent from the
    live electrical graph.
    """
    architecture = rover_architecture(revision=1)
    for component in architecture["components"]:
        if component["id"] == "main_battery":
            component["part_id"] = "battery_material"
            component["description"] = "Main battery feeding fused propulsion and logic power."
        elif component["id"] == "motor_driver":
            component["part_id"] = "motor_driver_material"
        elif component["id"] == "drive_motors":
            component["part_id"] = "drive_motor_material"
        elif component["id"] == "emergency_stop":
            component["part_id"] = "emergency_stop"

    architecture["components"].append({
        "id": "main_fuse_block",
        "label": "40 A main fuse",
        "type": "Passive",
        "layer": "power",
        "role": "Battery harness protection",
        "part_id": "main_fuse",
        "interfaces": ["IN", "OUT"],
        "pins": ["IN", "OUT"],
        "description": "Series protection on battery positive.",
    })
    architecture["materials"] = [
        {"id": "battery_material", "name": "Main battery", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "Old battery"},
        {"id": "emergency_stop", "name": "Emergency stop", "category": "Safety Switch", "quantity": 1, "required": True, "exact_part": "Old emergency stop", "notes": "Wire in series with fused battery positive."},
        {"id": "motor_driver_material", "name": "Motor driver", "category": "Driver", "quantity": 1, "required": True, "exact_part": "Old driver"},
        {"id": "drive_motor_material", "name": "Drive motors", "category": "Actuator", "quantity": 2, "required": True, "exact_part": "Old motors"},
        {"id": "main_fuse", "name": "Main fuse", "category": "Protection", "quantity": 1, "required": True, "exact_part": "Old fuse"},
        {"id": "wire_harness", "name": "Wire harness", "category": "Wiring", "quantity": 1, "required": True, "exact_part": "Old wire"},
    ]
    architecture["connections"] = [
        connection for connection in architecture["connections"]
        if connection["id"] != "battery_to_estop"
    ]
    architecture["connections"][:0] = [
        {
            "id": "battery_to_fuse",
            "from": "main_battery",
            "to": "main_fuse_block",
            "classification": "positive_power",
            "label": "Battery positive",
            "from_pin": "BAT+",
            "to_pin": "IN",
        },
        {
            "id": "fuse_to_estop",
            "from": "main_fuse_block",
            "to": "emergency_stop",
            "classification": "positive_power",
            "label": "Fused battery power",
            "from_pin": "OUT",
            "to_pin": "IN",
        },
    ]

    preview = preview_requirement_change(
        architecture,
        "Increase the payload from 20 pounds to 40 pounds while keeping the two-hour runtime.",
        current_revision=1,
    )
    bom_upsert_ids = {
        operation["bom_item"]["id"]
        for operation in preview["system_patch"]["operations"]
        if operation["op"] == "upsert_bom_item"
    }
    assert "main_fuse" in bom_upsert_ids
    assert "main_fuse_block" not in bom_upsert_ids
    assert {"drive_motor_material", "motor_driver_material", "battery_material", "wire_harness"} <= bom_upsert_ids
    assert "emergency_stop" not in bom_upsert_ids
    assert len(bom_upsert_ids) == len([
        operation for operation in preview["system_patch"]["operations"]
        if operation["op"] == "upsert_bom_item"
    ])

    result = apply_system_patch_transaction(
        architecture,
        preview["system_patch"],
        preview["impact_analysis"],
        current_revision=1,
    )
    assert result["ok"] is True
    before_blockers = {
        item.get("id") or item.get("code")
        for item in result["validation"]["electrical_before"]["structural_blockers"]
    }
    after_blockers = {
        item.get("id") or item.get("code")
        for item in result["validation"]["electrical_after"]["structural_blockers"]
    }
    assert not (after_blockers - before_blockers)
    assert not any(item.get("id") == "main_fuse_block" for item in result["architecture"]["materials"])
