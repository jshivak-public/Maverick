from __future__ import annotations

import time
import types

from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.part_resolution import _looks_like_synthetic_model_identity
from product_identity import match_manufacturer_document


def test_diodes_b140_family_ordering_pattern_binds_exact_reel_variant() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Diodes Incorporated",
            "mpn": "B140-13-F",
            "orderable_variant": "B140-13-F",
        },
        documentation={"manufacturer": "Diodes Incorporated", "product_family": "B120/B-B160/B"},
        pages=[{
            "page": 1,
            "text": (
                "B120/B - B160/B\n"
                "Product Summary: B120/B, B130/B, B140/B; B150/B, B160/B\n"
                "Ordering Information\n"
                "B1XX-13-F  SMA  5,000  Tape & Reel\n"
                "XX = Device Type, e.g., B120-13-F (SMA Package)"
            ),
        }],
    )
    assert result["accepted"] is True
    assert result["binding"] == "product_family_variant"
    assert result["match_strength"] == "manufacturer_order_pattern"
    assert result["orderable_variant"] == "B140-13-F"


def test_diodes_b140_family_rule_does_not_equate_smb_variant() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Diodes Incorporated",
            "mpn": "B140B-13-F",
            "orderable_variant": "B140B-13-F",
        },
        documentation={"manufacturer": "Diodes Incorporated", "product_family": "B120/B-B160/B"},
        pages=[{
            "page": 1,
            "text": (
                "B120/B - B160/B\nB140/B\n"
                "Ordering Information: B1XX-13-F SMA 5,000 Tape & Reel"
            ),
        }],
    )
    assert result["accepted"] is False


def test_unanchored_mic1832nymt_is_not_treated_as_real_orderable_identity() -> None:
    assert _looks_like_synthetic_model_identity({
        "source_kind": "model",
        "manufacturer": "Microchip Technology",
        "mpn": "MIC1832NYMT",
        "exact_part": "MIC1832NYMT",
    }) is True

    assert _looks_like_synthetic_model_identity({
        "source_kind": "model",
        "manufacturer": "Microchip Technology",
        "mpn": "MIC1832MY-TR",
        "exact_part": "MIC1832MY-TR",
    }) is False


def test_external_anchor_can_still_prove_future_mic1832_orderable() -> None:
    # The synthetic guard is deliberately model/unknown + unanchored only.
    assert _looks_like_synthetic_model_identity({
        "source_kind": "distributor",
        "manufacturer": "Microchip Technology",
        "mpn": "MIC1832NYMT",
        "exact_part": "MIC1832NYMT",
    }) is False


def test_verify_manufacturer_binds_hot_fetch_before_rotating_and_requests_replacement(monkeypatch) -> None:
    provider = ExistingEvidenceProvider(deadline_monotonic=time.monotonic() + 30)
    resolve_calls: list[dict] = []
    bind_calls: list[dict] = []

    def fake_resolve(self, candidate, *, force=False, evidence_scope_override="", targeted_evidence_types=None, escalation=""):
        resolve_calls.append({"candidate": dict(candidate), "escalation": escalation})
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
        # Live GS40 shape: fetch succeeded but no EvidenceRecord or explicit
        # failure was emitted yet.
        result["official_source_candidates"] = [{
            "source_url": "https://primary.example/gs40",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "fetched",
            "content_hash": "primary-hash",
        }]
        return result

    def fake_bind(self, candidate, *, force=False, escalation=""):
        bind_calls.append(dict(candidate))
        result = dict(candidate)
        result["proof_task_failed"] = "IDENTITY_BINDING_FAILED"
        result["proof_task_failed_for"] = "BIND_DOCUMENT_IDENTITY"
        result["official_source_candidates"] = [{
            "source_url": "https://primary.example/gs40",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "fetched",
            "content_hash": "primary-hash",
            "failure": "IDENTITY_BINDING_FAILED",
        }]
        return result

    monkeypatch.setattr(provider, "resolve_evidence", types.MethodType(fake_resolve, provider))
    monkeypatch.setattr(provider, "bind_document_identity_evidence", types.MethodType(fake_bind, provider))

    result = provider.verify_manufacturer_evidence({
        "component_id": "esc",
        "implementation_level": "external_device",
        "manufacturer": "Spedix",
        "mpn": "GS40",
        "exact_part": "GS40",
        "maverick_replaceable_identity": True,
        "user_locked_identity": False,
        "documentation": {"manufacturer": "Spedix", "mpn": "GS40"},
    })

    assert len(bind_calls) == 1
    assert len(resolve_calls) == 2
    assert resolve_calls[1]["candidate"]["proof_task_alternate_manufacturer_only"] is True
    assert result["proof_task_failed"] == "KNOWN_OFFICIAL_SOURCES_EXHAUSTED"
    assert result["proof_terminal_escalation"] == "replacement_required"


def test_fetch_document_may_stop_at_fetched_unbound_without_forcing_rotation(monkeypatch) -> None:
    provider = ExistingEvidenceProvider(deadline_monotonic=time.monotonic() + 30)
    called = {"alternate": 0}

    def fake_alternate(self, candidate):
        called["alternate"] += 1
        return dict(candidate)

    monkeypatch.setattr(provider, "_attempt_alternate_manufacturer_source_recovery", types.MethodType(fake_alternate, provider))
    candidate = {
        "official_source_candidates": [{
            "source_url": "https://manufacturer.example/datasheet.pdf",
            "source_type": "pdf",
            "domain_trusted": True,
            "fetch_status": "fetched",
            "content_hash": "hash",
        }],
    }
    result = provider._recover_after_source_failure(candidate, require_bound=False)
    assert called["alternate"] == 0
    assert result["official_source_candidates"][0]["content_hash"] == "hash"
