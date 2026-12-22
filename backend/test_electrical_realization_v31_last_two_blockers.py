from __future__ import annotations

import time
import types

from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.part_resolution import (
    PartResolutionService,
    _locked_manufacturer_conflict,
    _looks_like_synthetic_model_identity,
)


def test_unanchored_littelfuse_0298_low_amp_pseudo_sku_is_rejected() -> None:
    assert _looks_like_synthetic_model_identity({
        "source_kind": "model",
        "manufacturer": "Littelfuse",
        "mpn": "0298005.ZXNV",
        "exact_part": "0298005.ZXNV",
    }) is True

    # A valid high-current 0298 member is not rejected merely for using the
    # manufacturer family syntax.
    assert _looks_like_synthetic_model_identity({
        "source_kind": "model",
        "manufacturer": "Littelfuse",
        "mpn": "0298080.TXN",
        "exact_part": "0298080.TXN",
    }) is False

    # External identity evidence always outranks the model-only heuristic.
    assert _looks_like_synthetic_model_identity({
        "source_kind": "distributor",
        "manufacturer": "Littelfuse",
        "mpn": "0298005.ZXNV",
        "exact_part": "0298005.ZXNV",
    }) is False


def test_locked_exact_part_cannot_change_manufacturer_to_mpn_suffix() -> None:
    durable = {
        "manufacturer": "Littelfuse, Inc.",
        "mpn": "0298005.ZXNV",
        "documentation": {"manufacturer": "Littelfuse"},
    }
    assert _locked_manufacturer_conflict(durable, {
        "manufacturer": "ZXNV",
        "mpn": "0298005.ZXNV",
    }) is True
    assert _locked_manufacturer_conflict(durable, {
        "manufacturer": "Littelfuse",
        "mpn": "0298005.ZXNV",
    }) is False


def test_finished_product_fetch_with_no_remaining_source_rotates_first_party(monkeypatch, tmp_path) -> None:
    # This test is about one explicitly supplied exhausted source set. Isolate
    # durable caches so old workspace discoveries cannot create extra candidates
    # and silently invalidate the test premise.
    import electrical_design.authoritative_evidence_cache as authoritative_cache_module
    import electrical_design.official_source_candidate_cache as source_cache_module
    from electrical_design.authoritative_evidence_cache import AuthoritativeEvidenceCache
    from electrical_design.official_source_candidate_cache import OfficialSourceCandidateCache

    authoritative_cache = AuthoritativeEvidenceCache(tmp_path / "authoritative" / "index.json")
    source_cache = OfficialSourceCandidateCache(tmp_path / "official_sources" / "index.json")
    monkeypatch.setattr(authoritative_cache_module, "get_authoritative_evidence_cache", lambda: authoritative_cache)
    monkeypatch.setattr(source_cache_module, "get_official_source_candidate_cache", lambda: source_cache)

    provider = ExistingEvidenceProvider(deadline_monotonic=time.monotonic() + 30)
    called = {"alternate": 0, "mirror": 0}

    def fake_alternate(self, candidate):
        called["alternate"] += 1
        result = dict(candidate)
        result["alternate_manufacturer_source_recovery_attempted"] = True
        result["official_source_candidates"] = [
            *list(candidate.get("official_source_candidates") or []),
            {
                "source_url": "https://store.tmotor.com/product/v2207-v2-fpv-motor.html",
                "source_type": "html",
                "domain_trusted": True,
                "fetch_status": "fetched",
                "content_hash": "tmotor-v2207-hash",
            },
        ]
        result["evidence_records"] = [{
            "evidence_id": "tmotor-v2207",
            "authority": "manufacturer",
            "source_url": "https://store.tmotor.com/product/v2207-v2-fpv-motor.html",
            "verified_domain": True,
            "identity_binding": "product_family_variant",
            "content_hash": "tmotor-v2207-hash",
        }]
        return result

    def fake_mirror(self, candidate):
        called["mirror"] += 1
        return dict(candidate)

    monkeypatch.setattr(provider, "_attempt_alternate_manufacturer_source_recovery", types.MethodType(fake_alternate, provider))
    monkeypatch.setattr(provider, "_attempt_authorized_mirror_recovery", types.MethodType(fake_mirror, provider))

    result = provider.fetch_official_document_evidence({
        "component_id": "motor_bank",
        "implementation_level": "external_device",
        "manufacturer": "T-MOTOR",
        "mpn": "V2207V2-1750KV",
        "exact_part": "V2207V2-1750KV",
        "manufacturer_product_url": "https://t-hobby.com/stale-v2207",
        "documentation": {
            "manufacturer": "T-MOTOR",
            "mpn": "V2207V2-1750KV",
            "manufacturer_product_url": "https://t-hobby.com/stale-v2207",
        },
        "official_source_candidates": [{
            "source_url": "https://t-hobby.com/stale-v2207",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "fetch_failed",
            "failure": "FETCH_FORBIDDEN",
        }],
        "maverick_replaceable_identity": True,
    })

    assert called == {"alternate": 1, "mirror": 0}
    assert result["evidence_records"][0]["authority"] == "manufacturer"


def test_finished_product_no_source_and_failed_rotation_requests_replacement(monkeypatch, tmp_path) -> None:
    import electrical_design.authoritative_evidence_cache as authoritative_cache_module
    import electrical_design.official_source_candidate_cache as source_cache_module
    from electrical_design.authoritative_evidence_cache import AuthoritativeEvidenceCache
    from electrical_design.official_source_candidate_cache import OfficialSourceCandidateCache

    authoritative_cache = AuthoritativeEvidenceCache(tmp_path / "authoritative" / "index.json")
    source_cache = OfficialSourceCandidateCache(tmp_path / "official_sources" / "index.json")
    monkeypatch.setattr(authoritative_cache_module, "get_authoritative_evidence_cache", lambda: authoritative_cache)
    monkeypatch.setattr(source_cache_module, "get_official_source_candidate_cache", lambda: source_cache)

    provider = ExistingEvidenceProvider(deadline_monotonic=time.monotonic() + 30)

    def fake_alternate(self, candidate):
        result = dict(candidate)
        result["alternate_manufacturer_source_recovery_attempted"] = True
        return result

    monkeypatch.setattr(provider, "_attempt_alternate_manufacturer_source_recovery", types.MethodType(fake_alternate, provider))
    result = provider.fetch_official_document_evidence({
        "component_id": "motor_bank",
        "implementation_level": "external_device",
        "manufacturer": "T-MOTOR",
        "mpn": "V2207V2-1750KV",
        "exact_part": "V2207V2-1750KV",
        "manufacturer_product_url": "https://t-hobby.com/stale-v2207",
        "official_source_candidates": [{
            "source_url": "https://t-hobby.com/stale-v2207",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "fetch_failed",
            "failure": "FETCH_FORBIDDEN",
        }],
        "maverick_replaceable_identity": True,
        "user_locked_identity": False,
    })
    assert result["proof_task_failed"] == "KNOWN_OFFICIAL_SOURCES_EXHAUSTED"
    assert result["proof_terminal_escalation"] == "replacement_required"


def test_manufacturer_search_has_independent_hard_wall_clock_cap(monkeypatch) -> None:
    class SlowProvider:
        deadline_monotonic = time.monotonic() + 10

        def search_manufacturer_candidates(self, query, **kwargs):
            time.sleep(1.0)
            return [{"manufacturer": "late"}]

    monkeypatch.setenv("ELECTRICAL_DISCOVERY_PROVIDER_CALL_MAX_SECONDS", "0.20")
    service = PartResolutionService(provider=SlowProvider())
    started = time.monotonic()
    values = service._provider_values(
        "search_manufacturer_candidates",
        component={"id": "fuse"},
        constraints={},
        query="0298005.ZXNV",
        operation="search_manufacturer_candidates",
    )
    elapsed = time.monotonic() - started
    assert values == []
    assert elapsed < 0.60


def test_tmotor_source_states_winding_lead_interface_and_ratings(monkeypatch) -> None:
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module

    schematic_evidence = _load_schematic_evidence_module()
    evidence = schematic_evidence._deterministic_evidence(
        {
            "id": "motor_bank",
            "name": "4 brushless motors",
            "canonical_role": "brushless motor",
            "implementation_level": "external_device",
            "manufacturer": "T-MOTOR",
            "mpn": "V2207V2-1750KV",
            "exact_part": "V2207V2-1750KV",
        },
        [{
            "page": 1,
            "text": (
                "V2207 V2.0 FPV Motor\n"
                "Test Item | 1750 | Configuration | 12N14P\n"
                "Shaft Diameter | 4mm | Lead | 20#150mm\n"
                "Rated Voltage(Lipo) | 5-6S\n"
                "Peak Current(60s) | 36.6A\n"
            ),
        }],
        "tmotor-hash",
        "https://store.tmotor.com/product/v2207-v2-fpv-motor.html",
    )

    assert evidence["interfaces"]
    assert evidence["interfaces"][0]["type"] == "electromechanical_winding_lead"
    assert evidence["interfaces"][0]["configuration"] == "12N14P"
    assert evidence["interfaces"][0]["lead_spec"] == "20#150mm"
    assert any(item.get("maximum_series_cells") == 6 for item in evidence["battery_ratings"])
    assert any(float(item.get("value") or 0) == 36.6 for item in evidence["current_ratings"])

    from electrical_design.implementation_proof import build_implementation_proof
    candidate = {
        "component_id": "motor_bank",
        "implementation_level": "external_device",
        "manufacturer": "T-MOTOR",
        "mpn": "V2207V2-1750KV",
        "exact_part": "V2207V2-1750KV",
        "evidence": {
            **evidence,
            "evidence_records": [{
                "evidence_id": "tmotor-v2207-v31",
                "authority": "manufacturer",
                "source_url": "https://store.tmotor.com/product/v2207-v2-fpv-motor.html",
                "verified_domain": True,
                "identity_binding": "product_family_variant",
                "content_hash": "tmotor-hash",
            }],
        },
    }
    proof = build_implementation_proof(candidate)
    assert proof["complete"] is True
    assert "verified_electrical_interface" not in proof["missing"]
    assert "verified_ratings" not in proof["missing"]


def test_motor_interface_focused_pages_include_configuration_and_lead() -> None:
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module

    schematic_evidence = _load_schematic_evidence_module()
    focused = schematic_evidence._focused_pages([
        {"page": 7, "text": "Configuration 12N14P  Lead 20#150mm  Rated Voltage(Lipo) 5-6S"},
    ], "interface_facts")
    assert focused and focused[0]["page"] == 7
