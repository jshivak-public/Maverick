from __future__ import annotations

from architecture import service
from architecture.canonical_pipeline import build_bom_items, normalize_components


def test_shared_material_identity_aggregates_physical_components_and_excludes_non_bom_nodes():
    architecture = {
        "materials": [{
            "id": "BOM-MOTOR-M42",
            "manufacturer": "Acme Motion",
            "mpn": "M-42",
            # Material inventory or purchasing quantity is not installed count.
            "quantity": 99,
        }],
        "components": [
            {"id": "left_motor", "name": "Left motor", "part_id": "BOM-MOTOR-M42", "quantity": 1},
            {"id": "right_motor", "name": "Right motor", "part_id": "BOM-MOTOR-M42", "quantity": 1},
            {"id": "navigation", "name": "Navigation service", "canonical_role": "software_service"},
            {"id": "building_mains", "name": "Building mains", "canonical_role": "external_boundary"},
        ],
    }

    components = normalize_components(architecture, {})
    by_id = {component["id"]: component for component in components}

    assert by_id["left_motor"]["canonical_bom_item_id"] == "BOM-MOTOR-M42"
    assert by_id["right_motor"]["canonical_bom_item_id"] == "BOM-MOTOR-M42"
    assert by_id["navigation"]["physical_representation"] == "virtual"
    assert by_id["navigation"]["canonical_bom_item_id"] == ""
    assert by_id["navigation"]["physical_instance_count"] == 0
    assert by_id["building_mains"]["physical_representation"] == "external_boundary"
    assert by_id["building_mains"]["canonical_bom_item_id"] == ""
    assert by_id["building_mains"]["bom_inclusion"] == "external_boundary"

    bom = build_bom_items(components)
    assert len(bom) == 1
    assert bom[0]["id"] == "BOM-MOTOR-M42"
    assert bom[0]["component_ids"] == ["left_motor", "right_motor"]
    assert bom[0]["quantity"] == 2
    assert bom[0]["quantity_source"] == "component_physical_instances"


def test_bom_quantity_comes_from_component_physical_instances_not_material_or_channel_count():
    architecture = {
        "components": [
            {
                "id": "motor_bank",
                "canonical_bom_item_id": "BOM-MOTOR",
                "manufacturer": "Acme Motion",
                "mpn": "M-42",
                "quantity": 4,
            },
            {
                "id": "spare_drive_pair",
                "canonical_bom_item_id": "BOM-MOTOR",
                "manufacturer": "Acme Motion",
                "mpn": "M-42",
                "quantity": 50,
                "physical_instance_ids": ["motor-5", "motor-6"],
            },
            {
                "id": "quad_driver_channel_a",
                "canonical_bom_item_id": "BOM-QUAD-DRIVER",
                "physical_instance_id": "driver-u1",
                "logical_channel": "A",
            },
            {
                "id": "quad_driver_channel_b",
                "canonical_bom_item_id": "BOM-QUAD-DRIVER",
                "physical_instance_id": "driver-u1",
                "logical_channel": "B",
            },
        ],
    }

    components = normalize_components(architecture, {})
    bom = {item["id"]: item for item in build_bom_items(components)}

    assert next(item for item in components if item["id"] == "spare_drive_pair")["physical_instance_count"] == 2
    assert bom["BOM-MOTOR"]["quantity"] == 6
    assert len(bom["BOM-MOTOR"]["physical_instance_ids"]) == 6
    assert bom["BOM-QUAD-DRIVER"]["quantity"] == 1


def test_legacy_bom_reference_migrates_to_canonical_identity_without_claiming_verification():
    architecture = {
        "materials": [{
            "id": "legacy-motor-row",
            "canonical_bom_item_id": "BOM-MOTOR-CANONICAL",
            "manufacturer": "Acme Motion",
            "mpn": "M-42",
        }],
        "components": [{
            "id": "legacy_motor",
            "part_id": "legacy-motor-row",
            "quantity": 1,
            "evidence_status": "verified",
        }],
    }

    component = normalize_components(architecture, {})[0]
    assert component["canonical_bom_item_id"] == "BOM-MOTOR-CANONICAL"
    assert component["legacy_bom_item_id"] == "legacy-motor-row"
    assert component["bom_identity_migrated"] is True
    assert component["bom_identity_evidence_state"] == "migrated_unverified"
    assert component["bom_identity_confidence"] <= 0.5

    bom = build_bom_items([component])
    assert bom[0]["id"] == "BOM-MOTOR-CANONICAL"
    assert bom[0]["bom_identity_migrated"] is True
    assert bom[0]["identity_evidence_state"] == "migrated_unverified"
    assert bom[0]["evidence_status"] == "migrated_unverified"


def test_repeated_exact_part_without_legacy_ids_derives_one_shared_bom_identity():
    architecture = {
        "components": [
            {"id": "fan_left", "manufacturer": "AirCo", "mpn": "FAN-12V", "quantity": 1},
            {"id": "fan_right", "manufacturer": "AirCo", "mpn": "FAN-12V", "quantity": 1},
        ],
    }

    components = normalize_components(architecture, {})
    identities = {component["canonical_bom_item_id"] for component in components}
    assert len(identities) == 1
    assert next(iter(identities)).startswith("bom_")
    assert all(component["bom_identity_evidence_state"] == "inferred_unverified" for component in components)
    assert build_bom_items(components)[0]["quantity"] == 2


def test_response_normalization_preserves_canonical_identity_and_traceability_authority():
    trace = [{
        "root_id": "req_transport",
        "path": ["controller", "decision_transport", "req_transport"],
    }]
    result = service.normalize_architecture_response({
        "mode": "architecture",
        "architecture": {
            "materials": [{
                "id": "BOM-CONTROLLER",
                "canonical_bom_item_id": "BOM-CONTROLLER",
                "physical_identity_id": "BOM-CONTROLLER",
                "name": "Controller",
                "exact_part": "Acme CTRL-1",
                "traceability_paths": trace,
            }],
            "components": [{
                "id": "controller",
                "label": "Controller",
                "part_id": "BOM-CONTROLLER",
                "canonical_bom_item_id": "BOM-CONTROLLER",
                "canonical_role": "controller",
                "traceability_paths": trace,
                "physical_instance_representation": {"mode": "aggregate", "quantity": 1},
                "typed_interfaces": [{
                    "id": "controller_tx",
                    "name": "TX",
                    "direction": "output",
                    "interface_kind": "digital",
                    "digital_output_high_min_v": 2.4,
                    "traceability_paths": trace,
                }],
            }],
            "connections": [{
                "id": "loopback",
                "from": "controller",
                "to": "controller",
                "from_interface_id": "controller_tx",
                "to_interface_id": "controller_tx",
                "relationship_type": "electrical_signal",
                "traceability_paths": trace,
                "description": "Internal diagnostic loopback",
            }],
        },
    })

    architecture = result["architecture"]
    material = architecture["materials"][0]
    component = architecture["components"][0]
    interface = component["typed_interfaces"][0]
    connection = architecture["connections"][0]

    assert material["canonical_bom_item_id"] == "bom_controller"
    assert material["traceability_paths"] == trace
    assert component["canonical_bom_item_id"] == "bom_controller"
    assert component["canonical_role"] == "controller"
    assert component["traceability_paths"] == trace
    assert component["physical_instance_representation"]["quantity"] == 1
    assert interface["traceability_paths"] == trace
    assert interface["digital_output_high_min_v"] == 2.4
    assert connection["relationship_type"] == "electrical_signal"
    assert connection["traceability_paths"] == trace
