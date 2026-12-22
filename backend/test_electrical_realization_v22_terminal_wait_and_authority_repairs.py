from __future__ import annotations

import time

import pytest

from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.recovery import ElectricalRealizationRecoveryContext, progressive_realization_work_queue
from electrical_design.selection_contract import physical_role_mismatch_reason


def _manufacturer_record(*, mpn: str, manufacturer: str = "Diodes Incorporated") -> dict:
    return {
        "evidence_id": "ev_exact",
        "authority": "manufacturer",
        "manufacturer": manufacturer,
        "mpn": mpn,
        "source_url": "https://www.diodes.com/assets/Datasheets/example.pdf",
        "content_hash": "abc123",
        "identity_binding": "exact_product",
        "verified_domain": True,
    }


def test_metadata_poor_distributor_result_does_not_override_bound_manufacturer_identity() -> None:
    component = {
        "id": "input_protection__tvs",
        "canonical_role": "TVS transient voltage suppressor",
        "implementation_level": "discrete_component",
    }
    candidate = {
        "provider": "DigiKey",
        "source_kind": "distributor",
        "manufacturer": "Diodes Incorporated",
        "mpn": "DESD3V3E1BL-7B",
        "exact_part": "DESD3V3E1BL-7B",
        # Deliberately no distributor category/description: durable manufacturer
        # authority is stronger than missing catalog metadata.
        "evidence": {"evidence_records": [_manufacturer_record(mpn="DESD3V3E1BL-7B")]},
    }
    assert physical_role_mismatch_reason(component, candidate) == ""


def test_authoritative_identity_does_not_hide_explicit_wrong_role_metadata() -> None:
    component = {
        "id": "input_protection__diode",
        "canonical_role": "reverse polarity diode",
        "implementation_level": "discrete_component",
    }
    candidate = {
        "provider": "DigiKey",
        "source_kind": "distributor",
        "manufacturer": "Diodes Incorporated",
        "mpn": "AP2202K-5.0TRG1",
        "exact_part": "AP2202K-5.0TRG1",
        "description": "600mA low dropout regulator",
        "evidence": {"evidence_records": [_manufacturer_record(mpn="AP2202K-5.0TRG1")]},
    }
    assert "PHYSICAL_ROLE_CATEGORY_MISMATCH" in physical_role_mismatch_reason(component, candidate)


def test_tmotor_is_a_first_party_manufacturer_authority(tmp_path) -> None:
    registry = ManufacturerRegistry(tmp_path / "registry.json")
    assert registry.match_name("T-Motor V2207 V2 1750KV") == "T-MOTOR"
    assert registry.is_domain_trusted("T-Motor", "https://store.tmotor.com/product/v2207-v2-fpv-motor.html")


def _stalled_design() -> dict:
    return {
        "parts_ready": False,
        "schematic_parts_ready": False,
        "part_resolution_summary": {
            "required_component_ids": ["buzzer", "mcu"],
            "unresolved_component_ids": [],
            "schematic_evidence_incomplete_component_ids": ["buzzer", "mcu"],
        },
        "selected_parts": [
            {
                "component_id": "buzzer",
                "implementation_level": "external_device",
                "manufacturer": "VIFLY",
                "mpn": "VIFLY-FINDER-2",
                "exact_part": "VIFLY Finder 2 self-contained powered module",
                "selected_exact_identity": {"manufacturer": "VIFLY", "mpn": "VIFLY-FINDER-2"},
                "part_resolution_state": "OFFICIAL_DOCUMENT_FOUND",
                "proof_state": "OFFICIAL_DOCUMENT_FOUND",
                "evidence": {
                    "evidence_records": [{
                        "evidence_id": "vifly_ev",
                        "authority": "manufacturer",
                        "manufacturer": "VIFLY",
                        "mpn": "VIFLY-FINDER-2",
                        "source_url": "https://viflydrone.com/products/finder-v2",
                        "content_hash": "viflyhash",
                        "identity_binding": "exact_product",
                        "verified_domain": True,
                    }]
                },
            },
            {
                "component_id": "mcu",
                "implementation_level": "bare_ic",
                "manufacturer": "STMicroelectronics",
                "mpn": "STM32G0B1CBT6",
                "exact_part": "STM32G0B1CBT6",
                "selected_exact_identity": {"manufacturer": "STMicroelectronics", "mpn": "STM32G0B1CBT6"},
                "part_resolution_state": "OFFICIAL_DOCUMENT_FOUND",
                "proof_state": "OFFICIAL_DOCUMENT_FOUND",
            },
        ],
    }


def test_exhausted_scoped_proof_node_is_scheduled_for_durable_wait_persistence() -> None:
    design = _stalled_design()
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=600, max_global_operations=71)
    # The buzzer has executed the exact same extraction node twice. The MCU is
    # still fresh and must remain actionable; previously that meant the buzzer's
    # scheduler-local wait was never persisted before the global timeout.
    context.action_history = [
        {
            "action": "resolve_evidence",
            "target_component_ids": ["buzzer"],
            "proof_task_by_component": {"buzzer": "EXTRACT_RATINGS"},
            "progress": {"measurable_progress": False},
        },
        {
            "action": "resolve_evidence",
            "target_component_ids": ["buzzer"],
            "proof_task_by_component": {"buzzer": "EXTRACT_RATINGS"},
            "progress": {"measurable_progress": False},
        },
    ]
    queue = progressive_realization_work_queue(design, context)
    assert queue[0]["action"] == "mark_external_evidence_wait"
    assert queue[0]["component_ids"] == ["buzzer"]
    assert queue[0]["proof_task_by_component"]["buzzer"] == "EXTRACT_RATINGS"
    # The unrelated MCU remains eligible for evidence work after the cheap wait
    # checkpoint is persisted.
    assert any(item.get("action") == "resolve_evidence" and "mcu" in (item.get("component_ids") or []) for item in queue)


def test_st_product_page_candidate_is_derived_without_generic_site_crawl() -> None:
    pytest.importorskip("flask")
    import schematic_evidence

    result = schematic_evidence._manufacturer_documentation_lookup(
        {
            "manufacturer": "STMicroelectronics",
            "mpn": "STM32G0B1CBT6",
            "exact_part": "STM32G0B1CBT6",
            "implementation_level": "bare_ic",
        },
        {"manufacturer": "STMicroelectronics", "mpn": "STM32G0B1CBT6"},
        [],
        allow_web_override=True,
        deadline_monotonic=time.monotonic() + 5.0,
    )
    assert result is not None
    assert result["manufacturer_product_url"] == (
        "https://www.st.com/en/microcontrollers-microprocessors/stm32g0b1cb.html"
    )


def test_plain_english_can_does_not_create_can_bus_evidence() -> None:
    pytest.importorskip("flask")
    import schematic_evidence

    evidence = schematic_evidence._deterministic_evidence(
        {"implementation_level": "external_device", "manufacturer": "VIFLY", "exact_part": "Finder V2"},
        [{"page": 1, "text": "The buzzer can power itself after the main battery is ejected."}],
        "hash",
        "https://viflydrone.com/products/finder-v2",
    )
    assert "CAN" not in evidence["interfaces"]


def test_explicit_can_bus_text_still_creates_can_interface_evidence() -> None:
    pytest.importorskip("flask")
    import schematic_evidence

    evidence = schematic_evidence._deterministic_evidence(
        {"implementation_level": "external_device", "manufacturer": "Example", "exact_part": "CAN-1"},
        [{"page": 1, "text": "CAN bus interface, 1 Mbit/s"}],
        "hash",
        "https://example.com/can-1",
    )
    assert "CAN" in evidence["interfaces"]
