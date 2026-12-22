from architecture.canonical_spatial_audit import (
    audit_canonical_spatial_integrity,
    build_deterministic_assembly_contract,
)


def _architecture():
    return {
        "components": [
            {"id": "chassis", "label": "Primary chassis", "type": "structure", "quantity": 1, "dimensions": {"x": 600, "y": 450, "z": 200}},
            {"id": "wheel", "label": "Drive wheel", "type": "mechanical", "quantity": 4, "dimensions": {"x": 100, "y": 40, "z": 100}},
            {"id": "camera", "label": "Cameras", "type": "sensor", "quantity": 2, "dimensions": {"x": 30, "y": 30, "z": 25}},
        ]
    }


def _part(part_id, component_id, name, category, primitive, position, dimensions, contract):
    return {
        "id": part_id,
        "source_component_ids": [component_id],
        "name": name,
        "category": category,
        "primitive": primitive,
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


def _good_prototype(plan):
    parts = [
        _part(
            "chassis", "chassis", "Chassis", "structure", "box",
            {"x": 0, "y": 0, "z": 100}, {"x": 600, "y": 450, "z": 200},
            {"instance_id": "chassis", "semantic_role": "primary_structure", "mobility_class": "fixed", "host_part_id": "", "relationship": "fixed"},
        )
    ]
    for index, (x, y) in enumerate(((200, 245), (200, -245), (-200, 245), (-200, -245)), 1):
        parts.append(
            _part(
                f"wheel__{index:02d}", "wheel", f"Wheel {index}", "wheel", "cylinder",
                {"x": x, "y": y, "z": 50}, {"x": 100, "y": 40, "z": 100},
                {
                    "instance_id": f"wheel__{index:02d}",
                    "semantic_role": "contact_element",
                    "mobility_class": "contact",
                    "host_part_id": "chassis",
                    "relationship": "supported",
                    "station": plan["instance_ledger"][index]["station"],
                    "contact_axis": "z",
                    "contact_side": "min",
                    "contact_value": 0,
                    "must_remain_exposed": True,
                },
            )
        )
    for index, x in enumerate((315, -315), 1):
        parts.append(
            _part(
                f"camera__{index:02d}", "camera", f"Camera {index}", "sensor", "sensor",
                {"x": x, "y": 0, "z": 150}, {"x": 30, "y": 30, "z": 25},
                {
                    "instance_id": f"camera__{index:02d}",
                    "semantic_role": "sensor",
                    "mobility_class": "fixed",
                    "host_part_id": "chassis",
                    "relationship": "supported",
                    "max_attachment_gap_mm": 15,
                    "must_remain_exposed": True,
                    "sensing_normal": {"x": 1 if x > 0 else -1, "y": 0, "z": 0},
                },
            )
        )
    return {"parts": parts}


def test_deterministic_contract_expands_quantities_and_assigns_host_paths():
    plan = build_deterministic_assembly_contract(_architecture())
    assert len(plan["instance_ledger"]) == 7
    wheel_instances = [item for item in plan["instance_ledger"] if item["source_component_id"] == "wheel"]
    assert [item["station"] for item in wheel_instances] == ["front_left", "front_right", "rear_left", "rear_right"]
    assert all(item["host_instance_id"] == "chassis" for item in wheel_instances)
    assert all(item["required_metadata"]["contact_value"] == 0 for item in wheel_instances)


def test_blanket_spatial_audit_accepts_supported_exposed_coplanar_assembly():
    architecture = _architecture()
    plan = build_deterministic_assembly_contract(architecture)
    result = audit_canonical_spatial_integrity(_good_prototype(plan), architecture, plan)
    assert result["valid"] is True
    assert result["counts"]["errors"] == 0


def test_blanket_spatial_audit_detects_floating_sensors_and_buried_contact_members():
    architecture = _architecture()
    plan = build_deterministic_assembly_contract(architecture)
    prototype = _good_prototype(plan)

    # Move both sensors into free space and bury the four contact members inside the chassis.
    for part in prototype["parts"]:
        if part["id"].startswith("camera__"):
            part["transform"]["position"]["x"] = 0
            part["transform"]["position"]["z"] = 500 if part["id"].endswith("01") else 600
        if part["id"].startswith("wheel__"):
            part["transform"]["position"]["y"] = 120 if "01" in part["id"] or "03" in part["id"] else -120
            part["transform"]["position"]["z"] = 100

    result = audit_canonical_spatial_integrity(prototype, architecture, plan)
    codes = {item["code"] for item in result["errors"]}
    assert "VP.FLOATING_FROM_DECLARED_HOST" in codes
    assert "VP.CONTACT_DATUM_MISALIGNED" in codes
    assert "VP.FUNCTIONAL_PART_BURIED" in codes
    assert result["valid"] is False
