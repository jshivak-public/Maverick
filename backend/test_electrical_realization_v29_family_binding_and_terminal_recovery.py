from __future__ import annotations

import time
import types

import pytest

from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.hardware_evidence_research import (
    HardwareEvidenceResearchService,
    ResearchDeadlineExceeded,
    ResearchHit,
)
from product_identity import match_manufacturer_document


def test_diodes_b3xxa_order_pattern_binds_selected_reel_variant() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Diodes Incorporated",
            "mpn": "B340A-13-F",
            "orderable_variant": "B340A-13-F",
        },
        documentation={"manufacturer": "Diodes Incorporated", "product_family": "B320A-B360A"},
        pages=[{
            "page": 1,
            "text": (
                "B320A - B360A 3.0A SURFACE MOUNT SCHOTTKY BARRIER RECTIFIER\n"
                "Ordering Information: B3XXA-13-F\n"
                "XX = Device Type"
            ),
        }],
    )
    assert result["accepted"] is True
    assert result["binding"] == "product_family_variant"
    assert result["match_strength"] == "manufacturer_order_pattern"
    assert result["orderable_variant"] == "B340A-13-F"


def test_diodes_order_pattern_does_not_bind_outside_documented_family() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Diodes Incorporated",
            "mpn": "B310A-13-F",
            "orderable_variant": "B310A-13-F",
        },
        documentation={"manufacturer": "Diodes Incorporated", "product_family": "B320A-B360A"},
        pages=[{
            "page": 1,
            "text": "B320A - B360A\nOrdering Information: B3XXA-13-F\nXX = Device Type",
        }],
    )
    assert result["accepted"] is False


def test_littelfuse_218_part_number_composition_binds_mxp_without_literal_full_sku() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Littelfuse",
            "mpn": "0218.250MXP",
            "orderable_variant": "0218.250MXP",
        },
        documentation={"manufacturer": "Littelfuse", "product_family": "218 Series"},
        pages=[{
            "page": 1,
            "text": (
                "218 Series 5x20 mm Time-Lag Fuse\n"
                "Amp Code   Ampere Rating   Voltage Rating\n"
                ".250       0.25            250\n"
                "Part Numbering System: 0218 xxxx M X E P\n"
                "Packaging Code: MX"
            ),
        }],
    )
    assert result["accepted"] is True
    assert result["match_strength"] == "manufacturer_part_number_composition"
    assert result["packaging_base_identity"] == "0218.250"


def test_littelfuse_part_number_composition_does_not_equate_mxep_leaded_variant() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Littelfuse",
            "mpn": "0218.250MXEP",
            "orderable_variant": "0218.250MXEP",
        },
        documentation={"manufacturer": "Littelfuse", "product_family": "218 Series"},
        pages=[{
            "page": 1,
            "text": (
                "218 Series 5x20 mm Time-Lag Fuse\n"
                ".250 0.25 250\n"
                "Part Numbering System: 0218 xxxx M X E P\nPackaging Code: MX"
            ),
        }],
    )
    assert result["accepted"] is False


def test_tmotor_v2207_v2_page_binds_exact_kv_option_without_fuzzy_family_match() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "T-MOTOR",
            "mpn": "V2207V2-1750KV",
            "orderable_variant": "V2207V2-1750KV",
        },
        documentation={"manufacturer": "T-MOTOR", "product_family": "V2207 V2"},
        pages=[{
            "page": 1,
            "text": "V2207 V2.0 FPV Motor\nKV options: 1750KV / 1950KV / 2550KV\nPeak Current 36.6A",
        }],
    )
    assert result["accepted"] is True
    assert result["match_strength"] == "manufacturer_variant_option"
    assert result["orderable_variant"] == "V2207V2-1750KV"


def test_tmotor_v2207_v2_page_does_not_bind_absent_kv_option() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "T-MOTOR",
            "mpn": "V2207V2-1600KV",
            "orderable_variant": "V2207V2-1600KV",
        },
        documentation={"manufacturer": "T-MOTOR", "product_family": "V2207 V2"},
        pages=[{
            "page": 1,
            "text": "V2207 V2.0 FPV Motor\nKV options: 1750KV / 1950KV / 2550KV",
        }],
    )
    assert result["accepted"] is False


def test_finished_product_failed_alternate_source_is_parked(monkeypatch) -> None:
    provider = ExistingEvidenceProvider(deadline_monotonic=time.monotonic() + 30)
    calls: list[dict] = []

    def fake_resolve(self, candidate, *, force=False, evidence_scope_override="", targeted_evidence_types=None, escalation=""):
        calls.append({"candidate": dict(candidate), "escalation": escalation})
        result = dict(candidate)
        if candidate.get("proof_task_alternate_manufacturer_only") is True:
            result["official_source_candidates"] = [{
                "source_url": "https://alternate.example/gs40",
                "source_type": "html",
                "domain_trusted": True,
                "fetch_status": "fetched",
                "content_hash": "alternate-hash",
                "failure": "IDENTITY_BINDING_FAILED",
            }]
            return result
        result["official_source_candidates"] = [{
            "source_url": "https://primary.example/gs40",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "fetch_failed",
            "failure": "FETCH_TIMEOUT",
        }]
        return result

    monkeypatch.setattr(provider, "resolve_evidence", types.MethodType(fake_resolve, provider))
    result = provider.verify_manufacturer_evidence({
        "component_id": "esc",
        "implementation_level": "prebuilt_module",
        "manufacturer": "Spedix",
        "mpn": "GS40",
        "exact_part": "GS40",
        "documentation": {"manufacturer": "Spedix", "mpn": "GS40"},
    })

    assert len(calls) == 2
    assert calls[1]["candidate"]["proof_task_alternate_manufacturer_only"] is True
    assert result["alternate_manufacturer_source_recovery_attempted"] is True
    assert result["proof_task_failed"] == "KNOWN_OFFICIAL_SOURCES_EXHAUSTED"
    assert result["proof_terminal_escalation"] == "waiting_for_external_evidence"


def test_finished_product_identity_binding_failure_rotates_to_alternate_source(monkeypatch) -> None:
    provider = ExistingEvidenceProvider(deadline_monotonic=time.monotonic() + 30)
    calls: list[dict] = []

    def fake_resolve(self, candidate, *, force=False, evidence_scope_override="", targeted_evidence_types=None, escalation=""):
        calls.append({"candidate": dict(candidate), "escalation": escalation})
        result = dict(candidate)
        if candidate.get("proof_task_alternate_manufacturer_only") is True:
            result["official_source_candidates"] = [{
                "source_url": "https://alternate.example/v2207",
                "source_type": "html",
                "domain_trusted": True,
                "fetch_status": "fetched",
                "content_hash": "hash-alt",
                "failure": "IDENTITY_BINDING_FAILED",
            }]
            return result
        # Important regression shape: a hash exists even though binding failed.
        result["official_source_candidates"] = [{
            "source_url": "https://primary.example/v2207",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "fetched",
            "content_hash": "hash-primary",
            "failure": "IDENTITY_BINDING_FAILED",
        }]
        return result

    monkeypatch.setattr(provider, "resolve_evidence", types.MethodType(fake_resolve, provider))
    result = provider.verify_manufacturer_evidence({
        "component_id": "motor_bank",
        "implementation_level": "external_device",
        "manufacturer": "T-MOTOR",
        "mpn": "V2207V2-1750KV",
        "exact_part": "V2207V2-1750KV",
        "documentation": {"manufacturer": "T-MOTOR", "mpn": "V2207V2-1750KV"},
    })

    assert len(calls) == 2
    assert calls[1]["escalation"] == "alternate_official_source"
    assert result["proof_terminal_escalation"] == "waiting_for_external_evidence"


def test_network_search_provider_is_hard_wall_clock_bounded(monkeypatch) -> None:
    class SlowSearch:
        name = "slow_search"

        def search(self, query, *, max_results=12, deadline_monotonic=None):
            time.sleep(0.8)
            return [ResearchHit(url="https://example.com/late", provider=self.name)]

    monkeypatch.setenv("HARDWARE_EVIDENCE_PROVIDER_CALL_MAX_SECONDS", "0.5")
    service = HardwareEvidenceResearchService(general_search_provider=SlowSearch())
    started = time.monotonic()
    with pytest.raises(ResearchDeadlineExceeded):
        service._search_with_deadline(
            service.general_search_provider,
            "example",
            max_results=5,
            deadline_monotonic=time.monotonic() + 5,
        )
    assert time.monotonic() - started < 0.75


def test_littelfuse_and_tmotor_exact_parts_do_not_have_product_specific_source_overrides(monkeypatch) -> None:
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module

    schematic_evidence = _load_schematic_evidence_module()
    fuse = schematic_evidence._canonical_known_source_override(
        {"manufacturer": "Littelfuse", "mpn": "0218.250MXP", "exact_part": "0218.250MXP"},
        {"manufacturer": "Littelfuse", "mpn": "0218.250MXP"},
    )
    motor = schematic_evidence._canonical_known_source_override(
        {"manufacturer": "T-MOTOR", "mpn": "V2207V2-1750KV", "exact_part": "V2207V2-1750KV"},
        {"manufacturer": "T-MOTOR", "mpn": "V2207V2-1750KV"},
    )
    assert fuse.get("datasheet_url", "") == ""
    assert motor.get("manufacturer_product_url", "") == ""

def test_first_party_diodes_family_document_promotes_record_even_without_doc_manufacturer(monkeypatch) -> None:
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module

    schematic_evidence = _load_schematic_evidence_module()
    material = {
        "id": "b340a-v29",
        "manufacturer": "Diodes Incorporated",
        "mpn": "B340A-13-F",
        "exact_part": "B340A-13-F",
        "implementation_level": "discrete_component",
    }
    documentation = {
        # Regression shape: source recovery can retain the exact MPN while an
        # intermediate normalized documentation payload drops the manufacturer.
        "mpn": "B340A-13-F",
        "product_family": "B320A-B360A",
    }
    pages = [{
        "page": 1,
        "text": (
            "Diodes Incorporated\n"
            "B320A - B360A 3.0A SURFACE MOUNT SCHOTTKY BARRIER RECTIFIER\n"
            "Ordering Information: B3XXA-13-F\nXX = Device Type"
        ),
    }]

    promoted, record = schematic_evidence._promote_official_evidence_record(
        material,
        documentation,
        {},
        pages=pages,
        source_url="https://www.diodes.com/assets/Datasheets/B320A-B360A.pdf",
        content_hash="sha256:v29-b340a",
    )

    assert record is not None
    assert record["authority"] == "manufacturer"
    assert record["identity_binding"] == "product_family_variant"
    assert record["orderable_variant"] == "B340A-13-F"
    assert promoted["evidence_records"]
