from __future__ import annotations

import sys
import time
import types

import pytest

from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.recovery import ElectricalRealizationRecoveryContext, guard_network_proof_dispatch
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


def test_diodes_compound_reel_suffix_binds_base_device_document() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Diodes Incorporated",
            "mpn": "B340A-13-F",
            "orderable_variant": "B340A-13-F",
        },
        documentation={"manufacturer": "Diodes Incorporated", "product_family": "B340A"},
        pages=[{"page": 1, "text": "B340A 3.0A Schottky Barrier Rectifier\nMaximum Ratings"}],
    )
    assert result["accepted"] is True
    assert result["binding"] == "product_family_variant"
    assert result["match_strength"] == "orderable_packaging_suffix"
    assert result["packaging_base_identity"] == "B340A"
    assert result["orderable_variant"] == "B340A-13-F"


def test_diodes_7_f_reel_suffix_binds_base_device_document() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Diodes Incorporated",
            "mpn": "1N5819HW-7-F",
            "orderable_variant": "1N5819HW-7-F",
        },
        documentation={"manufacturer": "Diodes Incorporated"},
        pages=[{"page": 1, "text": "1N5819HW Schottky Barrier Rectifier"}],
    )
    assert result["accepted"] is True
    assert result["match_strength"] == "orderable_packaging_suffix"
    assert result["packaging_base_identity"] == "1N5819HW"


def test_littelfuse_drt_order_suffix_binds_base_device_document() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Littelfuse",
            "mpn": "0154001.DRT",
            "orderable_variant": "0154001.DRT",
        },
        documentation={"manufacturer": "Littelfuse", "product_family": "154 Series"},
        pages=[{"page": 1, "text": "0154001 154 Series OMNI-BLOK Fuse and Holder Assembly"}],
    )
    assert result["accepted"] is True
    assert result["binding"] == "product_family_variant"
    assert result["match_strength"] == "orderable_packaging_suffix"
    assert result["packaging_base_identity"] == "0154001"


def test_packaging_repairs_still_do_not_strip_electrical_voltage_variant() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Diodes Incorporated",
            "mpn": "AP2202K-5.0TRG1",
            "orderable_variant": "AP2202K-5.0TRG1",
        },
        documentation={"manufacturer": "Diodes Incorporated", "product_family": "AP2202"},
        pages=[{"page": 1, "text": "AP2202K 600mA Low Dropout Regulator"}],
    )
    assert result["accepted"] is False


def test_failed_last_first_party_fetch_enters_authorized_mirror_in_same_action(monkeypatch) -> None:
    provider = ExistingEvidenceProvider(deadline_monotonic=time.monotonic() + 30)
    calls: list[dict] = []

    def fake_resolve(self, candidate, *, force=False, evidence_scope_override="", targeted_evidence_types=None, escalation=""):
        calls.append(dict(candidate))
        result = dict(candidate)
        if candidate.get("proof_task_authorized_mirror_only") is True:
            record = {
                "evidence_id": "manufacturer_mirror_v26",
                "authority": "manufacturer",
                "source_type": "manufacturer_datasheet_mirror",
                "source_url": "https://authorized-distributor.invalid/exm26.pdf",
                "content_hash": "mirrorhash26",
                "identity_binding": "exact_product",
                "document_authorship_verified": True,
            }
            result["evidence_records"] = [record]
            result["evidence"] = {"document_hash": "mirrorhash26", "evidence_records": [record]}
            return result
        result["official_source_candidates"] = [{
            "source_url": "https://st.example.invalid/stm32g0b1",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "fetch_failed",
            "failure": "PROVIDER_EXHAUSTED",
        }]
        return result

    monkeypatch.setattr(provider, "resolve_evidence", types.MethodType(fake_resolve, provider))
    candidate = {
        "component_id": "primary_controller_v26_unique",
        "implementation_level": "bare_ic",
        "manufacturer": "Example Semiconductor V26",
        "mpn": "EXM26A",
        "exact_part": "EXM26A",
        "manufacturer_product_url": "https://st.example.invalid/stm32g0b1",
        "documentation": {"manufacturer_product_url": "https://st.example.invalid/stm32g0b1"},
        "official_source_candidates": [{
            "source_url": "https://st.example.invalid/stm32g0b1",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "not_fetched",
        }],
    }

    result = provider.fetch_official_document_evidence(candidate)

    assert len(calls) == 2
    assert calls[0]["proof_task_target_source_url"] == "https://st.example.invalid/stm32g0b1"
    assert calls[0].get("proof_task_authorized_mirror_only") is not True
    assert calls[1]["proof_task_authorized_mirror_only"] is True
    assert calls[1]["datasheet_url"] == ""
    assert result["authorized_mirror_recovery_attempted"] is True
    assert result.get("proof_terminal_escalation") != "waiting_for_external_evidence"


def test_selection_ping_pong_without_durable_identity_stays_in_selection_not_external_wait() -> None:
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=600, max_global_operations=71)
    _record_task(context, action="resolve_primary_parts", component_id="operating_source", task="SELECT_EXACT_PRODUCT")
    _record_task(context, action="resolve_primary_parts", component_id="operating_source", task="SELECT_COMPATIBLE_REPLACEMENT")
    design = {
        "selected_parts": [{
            "component_id": "operating_source",
            "implementation_level": "external_device",
            "maverick_replaceable_identity": True,
            "exact_part": "",
            "mpn": "",
            "product_code": "",
            "selected_exact_identity": {},
        }]
    }

    guarded = guard_network_proof_dispatch(
        design,
        context,
        {
            "action": "resolve_primary_parts",
            "component_ids": ["operating_source"],
            "proof_task_by_component": {"operating_source": "SELECT_EXACT_PRODUCT"},
        },
    )

    assert guarded["action"] == "resolve_primary_parts"
    assert guarded["component_ids"] == ["operating_source"]
    assert guarded["proof_task_by_component"] == {"operating_source": "SELECT_EXACT_PRODUCT"}
    assert guarded.get("dispatch_guarded") is not True


def test_rating_parser_accepts_working_voltage_on_authoritative_page() -> None:
    # Import only when the full backend runtime dependencies are available. The
    # pure V26 repairs above remain runnable in minimal CI environments.
    schematic_evidence = pytest.importorskip("schematic_evidence")
    result = schematic_evidence._deterministic_evidence(
        {"implementation_level": "external_device"},
        [{"page": 1, "text": "Working Voltage: 5V\nAlarm sound pressure: 110 dB"}],
        "hash-v26",
        "https://manufacturer.invalid/product",
    )
    assert any(
        item.get("minimum_v") == 5.0 and item.get("maximum_v") == 5.0
        for item in result.get("supply_ranges", [])
    )
