from __future__ import annotations

from electrical_design.part_cache import _record_is_safe
from electrical_design.recovery import ElectricalRealizationRecoveryContext, guard_network_proof_dispatch
from electrical_design.selection_contract import exact_identity_record
from product_identity import match_manufacturer_document


def _record_task(context: ElectricalRealizationRecoveryContext, *, action: str, component_id: str, task: str) -> None:
    assert context.record_action(
        action,
        diagnostics={
            "target_component_ids": [component_id],
            "proof_task_by_component": {component_id: task},
            "budget_usage": {},
        },
    )


def test_dispatch_guard_stops_third_compatible_replacement_before_network() -> None:
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=600, max_global_operations=71)
    for _ in range(2):
        _record_task(
            context,
            action="resolve_primary_parts",
            component_id="fuse",
            task="SELECT_COMPATIBLE_REPLACEMENT",
        )
    design = {
        "selected_parts": [{
            "component_id": "fuse",
            "implementation_level": "discrete_component",
            "maverick_replaceable_identity": True,
        }]
    }
    guarded = guard_network_proof_dispatch(
        design,
        context,
        {
            "action": "resolve_primary_parts",
            "component_ids": ["fuse"],
            "proof_task_by_component": {"fuse": "SELECT_COMPATIBLE_REPLACEMENT"},
        },
    )
    assert guarded["action"] == "resolve_primary_parts"
    assert guarded["component_ids"] == ["fuse"]
    assert guarded["proof_task_by_component"] == {"fuse": "SELECT_EXACT_PRODUCT"}
    assert guarded["dispatch_guarded"] is True
    assert guarded["dispatch_guard_bypass_reason"] == "replacement_not_authorized"


def test_dispatch_guard_rotates_exhausted_replaceable_evidence_to_one_replacement_lane() -> None:
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=600, max_global_operations=71)
    for _ in range(2):
        _record_task(context, action="resolve_evidence", component_id="esc", task="VERIFY_MANUFACTURER")
    design = {
        "selected_parts": [{
            "component_id": "esc",
            "implementation_level": "external_device",
            "maverick_replaceable_identity": True,
            "source_kind": "model",
        }]
    }
    guarded = guard_network_proof_dispatch(
        design,
        context,
        {
            "action": "resolve_evidence",
            "component_ids": ["esc"],
            "proof_task_by_component": {"esc": "VERIFY_MANUFACTURER"},
        },
    )
    assert guarded["action"] == "resolve_evidence"
    assert guarded["proof_task_by_component"] == {"esc": "VERIFY_MANUFACTURER"}
    assert guarded["dispatch_guard_bypass_reason"] in {"unknown_proof_not_terminal", "replacement_not_authorized"}


def test_dispatch_guard_never_silently_replaces_bare_ic() -> None:
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=600, max_global_operations=71)
    for _ in range(2):
        _record_task(context, action="resolve_evidence", component_id="mcu", task="FETCH_DOCUMENT")
    design = {
        "selected_parts": [{
            "component_id": "mcu",
            "implementation_level": "bare_ic",
            "maverick_replaceable_identity": True,
            "manufacturer": "STMicroelectronics",
            "mpn": "STM32G0B1CBT6",
        }]
    }
    guarded = guard_network_proof_dispatch(
        design,
        context,
        {
            "action": "resolve_evidence",
            "component_ids": ["mcu"],
            "proof_task_by_component": {"mcu": "FETCH_DOCUMENT"},
        },
    )
    assert guarded["action"] == "mark_external_evidence_wait"


def test_1n5822_t_can_bind_family_document_through_packaging_suffix() -> None:
    result = match_manufacturer_document(
        {"manufacturer": "Diodes Incorporated", "mpn": "1N5822-T", "orderable_variant": "1N5822-T"},
        documentation={"manufacturer": "Diodes Incorporated", "product_family": "1N5820 - 1N5822"},
        pages=[{"page": 1, "text": "1N5820 1N5821 1N5822 Schottky Barrier Rectifiers\nMaximum Ratings"}],
    )
    assert result["accepted"] is True
    assert result["binding"] == "product_family_variant"
    assert result["match_strength"] == "orderable_packaging_suffix"
    assert result["orderable_variant"] == "1N5822-T"


def test_adm810_reel_suffix_can_bind_exact_base_order_code() -> None:
    result = match_manufacturer_document(
        {"manufacturer": "Analog Devices", "mpn": "ADM810TARTZ-REEL7", "orderable_variant": "ADM810TARTZ-REEL7"},
        documentation={"manufacturer": "Analog Devices", "product_family": "ADM810"},
        pages=[{"page": 1, "text": "ADM810TARTZ\nADM810 Microprocessor Supervisory Circuits"}],
    )
    assert result["accepted"] is True
    assert result["match_strength"] == "orderable_packaging_suffix"
    assert result["packaging_base_identity"] == "ADM810TARTZ"


def test_packaging_suffix_binding_does_not_strip_electrical_voltage_variant() -> None:
    result = match_manufacturer_document(
        {"manufacturer": "Diodes Incorporated", "mpn": "AP2202K-5.0TRG1", "orderable_variant": "AP2202K-5.0TRG1"},
        documentation={"manufacturer": "Diodes Incorporated", "product_family": "AP2202"},
        pages=[{"page": 1, "text": "AP2202K 600mA Low Dropout Regulator"}],
    )
    assert result["accepted"] is False


def test_unanchored_short_model_family_token_is_not_exact_physical_identity() -> None:
    assert exact_identity_record({
        "manufacturer": "Holybro",
        "exact_part": "Tekko32",
        "product_code": "Tekko32",
        "source_kind": "model",
        "source_provider": "candidate_discovery",
        "candidate_discovery_unverified": True,
    }) == {}


def test_distributor_ss14_is_still_allowed_as_exact_identity() -> None:
    result = exact_identity_record({
        "manufacturer": "Diodes Incorporated",
        "mpn": "SS14",
        "exact_part": "SS14",
        "source_kind": "distributor",
        "provider": "DigiKey",
    })
    assert result["mpn"] == "SS14"


def test_stale_interface_pass_without_any_interface_fact_is_rejected_from_part_cache() -> None:
    stale = {
        "manufacturer": "VIFLY",
        "exact_part": "VIFLY Finder 2",
        "implementation_level": "external_device",
        "implementation_proof": {
            "checks": {
                "stable_identity": "pass",
                "verified_electrical_interface": "pass",
                "verified_ratings": "pending",
            }
        },
    }
    assert _record_is_safe(stale) is False


def test_interface_pass_with_real_terminal_fact_remains_cache_safe() -> None:
    current = {
        "manufacturer": "Example",
        "exact_part": "Example Module 2",
        "implementation_level": "external_device",
        "external_terminal_labels": ["VCC", "GND", "SIGNAL"],
        "implementation_proof": {
            "checks": {
                "stable_identity": "pass",
                "verified_electrical_interface": "pass",
                "verified_ratings": "pending",
            }
        },
    }
    assert _record_is_safe(current) is True
