from __future__ import annotations

from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.recovery import ElectricalRealizationRecoveryContext, progressive_realization_work_queue
from electrical_design.selection_contract import looks_like_implementation_requirement
from product_identity import match_manufacturer_document
import pytest


def test_unbranded_battery_spec_prose_is_selection_requirement() -> None:
    assert looks_like_implementation_requirement(
        "14.8V 5000mAh 4S Li-Polymer Battery Pack with PCM"
    ) is True
    assert looks_like_implementation_requirement(
        "CNHL Black Series 4S 5000mAh 70C LiPo Battery"
    ) is False


def test_finished_hardware_manufacturers_are_known_without_web_discovery(tmp_path) -> None:
    registry = ManufacturerRegistry(tmp_path / "registry.json")
    assert registry.match_name("Rush Tank Solo 5.8 GHz analog VTX") == "RushFPV"
    assert registry.is_domain_trusted("RushFPV", "https://rushfpv.net/products/tank-solo")
    assert registry.match_name("VIFLY Finder 2 self-contained powered module") == "VIFLY"
    assert registry.is_domain_trusted("VIFLY", "https://viflydrone.com/products/vifly-finder-v2-fpv-racing-drone-buzzer")


def test_vifly_marketing_descriptor_binds_to_official_product_page() -> None:
    result = match_manufacturer_document(
        {"manufacturer": "VIFLY", "exact_product": "VIFLY Finder 2 self-contained powered module"},
        material={"manufacturer": "VIFLY"},
        documentation={"manufacturer": "VIFLY"},
        pages=[{"text": "VIFLY Finder V2 FPV Racing Drone Buzzer\nInput voltage: 5V\n"}],
    )
    assert result["accepted"] is True
    assert result["binding"] == "exact_product"


def test_rush_marketing_descriptor_binds_to_official_product_page() -> None:
    result = match_manufacturer_document(
        {"manufacturer": "RushFPV", "exact_product": "Rush Tank Solo 5.8 GHz analog VTX"},
        material={"manufacturer": "RushFPV"},
        documentation={"manufacturer": "RushFPV"},
        pages=[{"text": "RUSHFPV\nTANK SOLO VTX\nInput Voltage: 7-36V\nTBS SmartAudio\n"}],
    )
    assert result["accepted"] is True
    assert result["binding"] == "exact_product"


def test_nested_distributor_metadata_is_not_lost() -> None:
    pytest.importorskip("flask")
    import schematic_evidence

    metadata = schematic_evidence._distributor_product_metadata({
        "Product": {
            "ProductDescription": {"ProductDescription": "Schottky Barrier Rectifier 40 V 1 A"},
            "Category": {"Name": "Diodes - Rectifiers - Single"},
        }
    })
    assert "Schottky" in metadata["description"]
    assert "Diodes" in metadata["category"]


def _unresolved_design() -> dict:
    return {
        "parts_ready": False,
        "schematic_parts_ready": False,
        "part_resolution_summary": {
            "required_component_ids": ["vtx"],
            "unresolved_component_ids": [],
            "schematic_evidence_incomplete_component_ids": ["vtx"],
        },
        "selected_parts": [{
            "component_id": "vtx",
            "implementation_level": "external_device",
            "manufacturer": "RushFPV",
            "exact_part": "Rush Tank Solo 5.8 GHz analog VTX",
            "selected_exact_identity": {
                "manufacturer": "RushFPV",
                "exact_part": "Rush Tank Solo 5.8 GHz analog VTX",
            },
            "part_resolution_state": "IDENTITY_SELECTED",
            "proof_state": "IDENTITY_SELECTED",
        }],
    }


def test_same_network_proof_node_gets_at_most_two_executions_before_finished_device_replacement() -> None:
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=600, max_global_operations=71)
    context.action_history = [
        {
            "action": "resolve_evidence",
            "target_component_ids": ["vtx"],
            "proof_task_by_component": {"vtx": "VERIFY_MANUFACTURER"},
            # Even if bookkeeping called this progress, it did not change the DAG node.
            "progress": {"measurable_progress": True},
        },
        {
            "action": "resolve_evidence",
            "target_component_ids": ["vtx"],
            "proof_task_by_component": {"vtx": "VERIFY_MANUFACTURER"},
            "progress": {"measurable_progress": True},
        },
    ]
    design = _unresolved_design()
    design["selected_parts"][0]["maverick_replaceable_identity"] = True
    queue = progressive_realization_work_queue(design, context)
    network = [item for item in queue if item.get("action") in {"resolve_evidence", "resolve_primary_parts"}]
    assert network == []
    waits = [item for item in queue if item.get("action") == "mark_external_evidence_wait"]
    assert waits
    assert waits[0]["component_ids"] == ["vtx"]
    assert waits[0]["proof_task_by_component"]["vtx"] == "VERIFY_MANUFACTURER"


def test_bare_ic_repeated_proof_failure_waits_instead_of_silent_replacement() -> None:
    design = _unresolved_design()
    part = design["selected_parts"][0]
    part.update({
        "component_id": "mcu",
        "implementation_level": "bare_ic",
        "manufacturer": "STMicroelectronics",
        "mpn": "STM32G0B1CBT6",
        "exact_part": "STM32G0B1CBT6",
        "selected_exact_identity": {"manufacturer": "STMicroelectronics", "mpn": "STM32G0B1CBT6"},
        "maverick_replaceable_identity": True,
    })
    design["part_resolution_summary"]["required_component_ids"] = ["mcu"]
    design["part_resolution_summary"]["schematic_evidence_incomplete_component_ids"] = ["mcu"]
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=600, max_global_operations=71)
    context.action_history = [
        {"action": "resolve_evidence", "target_component_ids": ["mcu"], "proof_task_by_component": {"mcu": "VERIFY_MANUFACTURER"}, "progress": {"measurable_progress": True}},
        {"action": "resolve_evidence", "target_component_ids": ["mcu"], "proof_task_by_component": {"mcu": "VERIFY_MANUFACTURER"}, "progress": {"measurable_progress": True}},
    ]
    queue = progressive_realization_work_queue(design, context)
    assert any(item.get("action") == "waiting_for_external_evidence" for item in queue)
    assert not any(item.get("action") == "resolve_primary_parts" and "mcu" in (item.get("component_ids") or []) for item in queue)


def test_fresh_replacement_is_prioritized_over_unrelated_evidence() -> None:
    design = {
        "parts_ready": False,
        "schematic_parts_ready": False,
        "part_resolution_summary": {
            "required_component_ids": ["tvs", "vtx"],
            "unresolved_component_ids": ["tvs"],
            "schematic_evidence_incomplete_component_ids": ["vtx"],
            "replacement_required_component_ids": ["tvs"],
        },
        "selected_parts": [
            {
                "component_id": "tvs",
                "implementation_level": "bare_ic",
                "manufacturer": "Diodes Incorporated",
                "mpn": "DESD3V3E1BL-7B",
                "exact_part": "DESD3V3E1BL-7B",
                "selected_exact_identity": {"manufacturer": "Diodes Incorporated", "mpn": "DESD3V3E1BL-7B"},
                "part_resolution_state": "REPLACEMENT_REQUIRED",
                "proof_state": "REPLACEMENT_REQUIRED",
                "hard_constraint_pass": False,
                "resolution_invalidations": [{
                    "kind": "authoritative_hard_constraint_invalidation",
                    "evidence_ids": ["ev_tvs"],
                }],
            },
            {
                "component_id": "vtx",
                "implementation_level": "external_device",
                "manufacturer": "RushFPV",
                "exact_part": "Rush Tank Solo 5.8 GHz analog VTX",
                "selected_exact_identity": {"manufacturer": "RushFPV", "exact_part": "Rush Tank Solo 5.8 GHz analog VTX"},
                "part_resolution_state": "IDENTITY_SELECTED",
                "proof_state": "IDENTITY_SELECTED",
            },
        ],
    }
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=600, max_global_operations=71)
    queue = progressive_realization_work_queue(design, context)
    network = [item for item in queue if item.get("action") in {"resolve_evidence", "resolve_primary_parts"}]
    assert network
    assert network[0]["action"] == "resolve_primary_parts"
    assert network[0]["component_ids"] == ["tvs"]
    assert network[0]["proof_task_by_component"]["tvs"] == "SELECT_COMPATIBLE_REPLACEMENT"
