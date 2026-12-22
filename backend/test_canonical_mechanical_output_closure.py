from architecture.canonical_spatial_audit import (
    audit_canonical_spatial_integrity,
    build_deterministic_assembly_contract,
    complete_required_interface_envelopes,
)
from architecture.graph_cleanup import (
    component_display_kind,
    ensure_required_mechanical_output_components,
)
from architecture.virtual_prototype import _world_aabb


def _mobile_architecture():
    return {
        "title": "Autonomous material-handling platform",
        "summary": "24 V differential-drive mobile platform",
        "typed_requirements": [
            {
                "id": "req_load_path",
                "statement": "Define the structural load path from the payload deck to the wheel contact patches.",
            },
            {
                "id": "req_stability",
                "statement": "Maintain a complete support polygon and loaded stability envelope.",
            },
        ],
        "components": [
            {
                "id": "chassis",
                "label": "Primary chassis",
                "type": "Mechanical Structure",
                "dimensions": {"x": 600, "y": 480, "z": 100},
            },
            {
                "id": "left_motor",
                "label": "Left encoder gearmotor",
                "type": "Actuator",
                "dimensions": {"x": 120, "y": 60, "z": 60},
            },
            {
                "id": "right_motor",
                "label": "Right encoder gearmotor",
                "type": "Actuator",
                "dimensions": {"x": 120, "y": 60, "z": 60},
            },
        ],
        "materials": [],
        "connections": [],
    }


def _part(part_id, component_id, name, category, position, dimensions, contract):
    return {
        "id": part_id,
        "source_component_ids": [component_id],
        "name": name,
        "category": category,
        "primitive": "box" if category == "chassis" else "cylinder",
        "parent_id": "root_assembly",
        "transform_space": "world",
        "transform": {
            "position": position,
            "rotation": {"x": 0, "y": 0, "z": 0},
            "scale": {"x": 1, "y": 1, "z": 1},
        },
        "dimensions": dimensions,
        "metadata": {"constraint_contract": contract},
    }


def _motor_only_prototype():
    return {
        "parts": [
            _part(
                "chassis",
                "chassis",
                "Primary chassis",
                "chassis",
                {"x": 0, "y": 0, "z": 100},
                {"x": 600, "y": 480, "z": 100},
                {
                    "instance_id": "chassis",
                    "semantic_role": "primary_structure",
                    "mobility_class": "fixed",
                    "host_part_id": "",
                    "relationship": "fixed",
                },
            ),
            _part(
                "left_motor",
                "left_motor",
                "Left encoder gearmotor",
                "motor",
                {"x": 0, "y": -270, "z": 100},
                {"x": 120, "y": 60, "z": 60},
                {
                    "instance_id": "left_motor",
                    "semantic_role": "actuator",
                    "mobility_class": "moving",
                    "host_part_id": "chassis",
                    "relationship": "supported",
                },
            ),
            _part(
                "right_motor",
                "right_motor",
                "Right encoder gearmotor",
                "motor",
                {"x": 0, "y": 270, "z": 100},
                {"x": 120, "y": 60, "z": 60},
                {
                    "instance_id": "right_motor",
                    "semantic_role": "actuator",
                    "mobility_class": "moving",
                    "host_part_id": "chassis",
                    "relationship": "supported",
                },
            ),
        ]
    }


def test_gearmotor_is_an_actuator_not_a_gear_load():
    component = {"id": "left_motor", "label": "Left encoder gearmotor", "type": "Actuator"}
    assert component_display_kind(component) == "actuator"


def test_requirement_driven_closure_adds_separate_contact_instances():
    architecture = ensure_required_mechanical_output_components(_mobile_architecture())

    derived = [item for item in architecture["components"] if item.get("derived_interface")]
    drive_contacts = [item for item in derived if item.get("mechanical_relationship") == "shaft"]
    support_contacts = [item for item in derived if item.get("mechanical_relationship") == "supported"]

    assert {item["mechanical_station"] for item in drive_contacts} == {"left", "right"}
    assert {item["mechanical_host_component_id"] for item in drive_contacts} == {"left_motor", "right_motor"}
    assert {item["mechanical_station"] for item in support_contacts} == {"front", "rear"}
    assert all(item["requires_part_selection"] for item in derived)
    assert all(item["excluded_from_committed_bom"] for item in derived)
    assert len(architecture["mechanical_obligations"]) == 4


def test_mobile_system_does_not_assign_ground_contact_to_unrelated_motor():
    architecture = _mobile_architecture()
    architecture["components"].append({
        "id": "cooling_fan_motor",
        "label": "Electronics cooling fan motor",
        "type": "Actuator",
    })
    result = ensure_required_mechanical_output_components(architecture)
    drive_contacts = [
        item for item in result["components"]
        if item.get("derived_interface") and item.get("mechanical_relationship") == "shaft"
    ]
    assert {item["mechanical_host_component_id"] for item in drive_contacts} == {
        "left_motor", "right_motor"
    }


def test_non_rolling_actuator_does_not_gain_contact_components():
    architecture = {
        "title": "Benchtop air mover",
        "typed_requirements": [{"statement": "Move air through a guarded duct."}],
        "components": [
            {"id": "frame", "label": "Frame", "type": "Mechanical Structure"},
            {"id": "fan_motor", "label": "Brushless fan motor", "type": "Actuator"},
        ],
        "materials": [],
        "connections": [],
    }
    result = ensure_required_mechanical_output_components(architecture)
    assert [item["id"] for item in result["components"]] == ["frame", "fan_motor"]
    assert not result.get("mechanical_obligations")


def test_interface_compiler_materializes_missing_contact_envelopes_and_passes_spatial_contract():
    architecture = ensure_required_mechanical_output_components(_mobile_architecture())
    plan = build_deterministic_assembly_contract(architecture)
    completed, diagnostics = complete_required_interface_envelopes(
        _motor_only_prototype(), architecture, plan
    )

    assert diagnostics["added_count"] == 4
    added = [part for part in completed["parts"] if part["id"] in diagnostics["added_interface_instance_ids"]]
    assert len(added) == 4
    assert all(part["metadata"]["derived_interface"] for part in added)
    assert all(part["metadata"]["requires_part_selection"] for part in added)
    assert all(abs(_world_aabb(part)["min"]["z"]) <= 1e-6 for part in added)

    left = next(part for part in added if part["id"].endswith("left"))
    right = next(part for part in added if part["id"].endswith("right"))
    assert left["transform"]["position"]["y"] < 0
    assert right["transform"]["position"]["y"] > 0
    assert left["metadata"]["constraint_contract"]["coaxial_with_part_id"] == "left_motor"
    assert right["metadata"]["constraint_contract"]["coaxial_with_part_id"] == "right_motor"

    review = audit_canonical_spatial_integrity(completed, architecture, plan)
    assert review["valid"] is True
    assert review["counts"]["errors"] == 0


def test_peer_contact_coaxial_reference_is_rejected_without_false_centerline_error():
    architecture = ensure_required_mechanical_output_components(_mobile_architecture())
    plan = build_deterministic_assembly_contract(architecture)
    completed, _ = complete_required_interface_envelopes(_motor_only_prototype(), architecture, plan)

    left = next(part for part in completed["parts"] if part["id"].endswith("contact_left"))
    right = next(part for part in completed["parts"] if part["id"].endswith("contact_right"))
    left["metadata"]["constraint_contract"]["coaxial_with_part_id"] = right["id"]

    review = audit_canonical_spatial_integrity(completed, architecture, plan)
    codes = [item["code"] for item in review["errors"]]
    assert "VP.INVALID_COAXIAL_REFERENCE" in codes
    assert "VP.COAXIAL_CENTERLINE_MISMATCH" not in codes
