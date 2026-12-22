from __future__ import annotations

from copy import deepcopy

import electrical_design.official_source_candidate_cache as source_cache_module
from electrical_design.evidence_adapter import ExistingEvidenceProvider, rehydrate_durable_evidence
from electrical_design.official_source_candidate_cache import OfficialSourceCandidateCache
from electrical_design.part_resolution import _existing_candidate
from electrical_design.proof_work_queue import BIND_DOCUMENT_IDENTITY, build_proof_work_queue
from electrical_design.selection_contract import looks_like_implementation_requirement, physical_role_mismatch_reason


def test_lip_battery_pseudo_sku_is_not_a_product_or_manufacturer() -> None:
    assert looks_like_implementation_requirement("LIP-4S1P-2200") is True
    component = {
        "id": "operating_source",
        "type": "Battery",
        "manufacturer": "LIP-4S1P-2200",
        "mpn": "LIP-4S1P-2200",
        "exact_part": "LIP-4S1P-2200",
        "implementation_requirement": {"requires_product_selection": True},
        "part_search_query": "4S LiPo 2200 mAh battery",
    }
    assert _existing_candidate(component, "external_device") is None


def test_opaque_distributor_candidate_cannot_inherit_discrete_role() -> None:
    component = {
        "id": "input_protection__diode",
        "role": "reverse polarity diode",
        "implementation_requirement": {"description": "reverse polarity diode"},
    }
    opaque_wrong = {
        "provider": "DigiKey",
        "source_kind": "distributor",
        "manufacturer": "Diodes Incorporated",
        "mpn": "AP2202K-5.0TRG1",
        "exact_part": "AP2202K-5.0TRG1",
    }
    reason = physical_role_mismatch_reason(component, opaque_wrong)
    assert "PHYSICAL_ROLE_CATEGORY_UNVERIFIED" in reason

    with_description = {**opaque_wrong, "description": "600mA low dropout regulator"}
    reason = physical_role_mismatch_reason(component, with_description)
    assert "PHYSICAL_ROLE_CATEGORY_MISMATCH" in reason


def test_part_scheduler_rehydrates_fetched_source_before_choosing_task(tmp_path) -> None:
    prior_cache = source_cache_module._DEFAULT_CACHE
    try:
        cache = OfficialSourceCandidateCache(tmp_path / "sources.json")
        source_cache_module._DEFAULT_CACHE = cache
        selected = {
            "component_id": "primary_controller",
            "implementation_level": "bare_ic",
            "manufacturer": "Example Semiconductor",
            "mpn": "EX123",
            "exact_part": "EX123",
            "selected_exact_identity": {
                "manufacturer": "Example Semiconductor",
                "mpn": "EX123",
                "exact_part": "EX123",
            },
        }
        cache.remember(
            selected,
            source_url="https://example.invalid/EX123.pdf",
            source_type="pdf",
            domain_trusted=True,
            discovery_stage="FETCH_DOCUMENT",
            fetch_status="fetched",
            content_hash="sha256:ex123",
        )
        hydrated = rehydrate_durable_evidence(selected)
        queue = build_proof_work_queue(
            {"id": "primary_controller", "implementation_level": "bare_ic"},
            hydrated,
            include_downstream=False,
        )
        assert queue[0]["task_type"] == BIND_DOCUMENT_IDENTITY
    finally:
        source_cache_module._DEFAULT_CACHE = prior_cache


def test_fetch_prefers_untried_official_source_over_timed_out_source(monkeypatch) -> None:
    provider = ExistingEvidenceProvider()
    captured = []

    def fake_resolve(candidate, **kwargs):
        captured.append(deepcopy(dict(candidate)))
        return deepcopy(dict(candidate))

    monkeypatch.setattr(provider, "resolve_evidence", fake_resolve)
    candidate = {
        "manufacturer": "Example Semiconductor",
        "mpn": "EX123",
        "exact_part": "EX123",
        "datasheet_url": "https://example.invalid/EX123.pdf",
        "manufacturer_product_url": "https://example.invalid/EX123",
        "official_source_candidates": [
            {
                "source_url": "https://example.invalid/EX123.pdf",
                "source_type": "pdf",
                "domain_trusted": True,
                "fetch_status": "fetch_failed",
                "failure": "FETCH_TIMEOUT",
            },
            {
                "source_url": "https://example.invalid/EX123",
                "source_type": "html",
                "domain_trusted": True,
                "fetch_status": "not_fetched",
            },
        ],
    }
    provider.fetch_official_document_evidence(candidate)
    assert captured
    assert captured[0]["proof_task_target_source_url"] == "https://example.invalid/EX123"


def test_permanently_failed_known_source_becomes_terminal_external_wait(monkeypatch) -> None:
    provider = ExistingEvidenceProvider()
    calls = []
    monkeypatch.setattr(provider, "resolve_evidence", lambda *args, **kwargs: calls.append(1) or {})
    candidate = {
        "manufacturer": "Example Fuse",
        "mpn": "FUSE-1",
        "exact_part": "FUSE-1",
        "manufacturer_product_url": "https://example.invalid/fuse",
        "official_source_candidates": [{
            "source_url": "https://example.invalid/fuse",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "fetch_failed",
            "failure": "FETCH_FORBIDDEN",
        }],
    }
    result = provider.fetch_official_document_evidence(candidate)
    assert calls == []
    assert result["proof_task_failed"] == "KNOWN_OFFICIAL_SOURCES_EXHAUSTED"
    assert result["proof_terminal_escalation"] == "waiting_for_external_evidence"
