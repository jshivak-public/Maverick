from __future__ import annotations

import time
import types

from electrical_design.evidence_adapter import ExistingEvidenceProvider, _fetch_action_made_progress
from electrical_design.part_resolution import _locked_manufacturer_conflict
from electrical_design.recovery import (
    ElectricalRealizationRecoveryContext,
    guard_network_proof_dispatch,
    network_proof_input_signature,
)
from electrical_design.selection_contract import physical_role_mismatch_reason


def test_sparse_manufacturer_record_does_not_suppress_alternate_source_recovery(monkeypatch) -> None:
    provider = ExistingEvidenceProvider(deadline_monotonic=time.monotonic() + 30)
    called = {"alternate": 0}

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
            },
        ]
        return result

    monkeypatch.setattr(
        provider,
        "_attempt_alternate_manufacturer_source_recovery",
        types.MethodType(fake_alternate, provider),
    )

    stale_url = "https://t-hobby.com/stale-v2207"
    result = provider._recover_after_source_failure(
        {
            "component_id": "motor_bank",
            "implementation_level": "external_device",
            "manufacturer": "T-MOTOR",
            "mpn": "V2207V2-1750KV",
            "exact_part": "V2207V2-1750KV",
            "maverick_replaceable_identity": True,
            # Identity is authoritative, but the record contains no ratings or
            # electrical interface facts. This is the live Aug-25 failure shape.
            "evidence_records": [{
                "evidence_id": "sparse-tmotor-record",
                "authority": "manufacturer",
                "source_url": stale_url,
                "verified_domain": True,
                "identity_binding": "product_family_variant",
                "content_hash": "sparse-hash",
            }],
            "official_source_candidates": [{
                "source_url": stale_url,
                "source_type": "html",
                "domain_trusted": True,
                "fetch_status": "fetch_failed",
                "failure": "FETCH_FORBIDDEN",
            }],
        },
        attempted_source=stale_url,
        require_bound=True,
    )

    assert called["alternate"] == 1
    assert any(
        item.get("source_url") == "https://store.tmotor.com/product/v2207-v2-fpv-motor.html"
        for item in result.get("official_source_candidates") or []
    )
    # A newly discovered official source must remain actionable rather than being
    # immediately converted to KNOWN_OFFICIAL_SOURCES_EXHAUSTED.
    assert result.get("proof_task_failed") != "KNOWN_OFFICIAL_SOURCES_EXHAUSTED"


def test_esd_protection_diode_is_valid_tvs_category_metadata() -> None:
    component = {
        "id": "input_protection__tvs",
        "canonical_role": "TVS transient voltage suppressor",
        "implementation_level": "discrete_component",
    }
    candidate = {
        "source_kind": "distributor",
        "source_provider": "digikey",
        "manufacturer": "Infineon",
        "mpn": "ESD108B1CSP0201XTSA1",
        "exact_part": "ESD108B1CSP0201XTSA1",
        "description": "ESD protection diode",
        "category": "Circuit Protection - ESD Suppressors / TVS Diodes",
    }
    assert physical_role_mismatch_reason(component, candidate) == ""


def test_network_retry_guard_resets_when_official_source_set_changes() -> None:
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=600, max_global_operations=20)
    design = {
        "selected_parts": [{
            "component_id": "esc",
            "implementation_level": "external_device",
            "manufacturer": "Spedix",
            "mpn": "IS30-4IN1",
            "exact_part": "IS30-4IN1",
            "selected_exact_identity": {"manufacturer": "Spedix", "mpn": "IS30-4IN1"},
            "official_source_candidates": [{
                "source_url": "https://spedix.io/blocked-product-page",
                "source_type": "html",
                "domain_trusted": True,
                "source_status": "EXHAUSTED",
            }],
        }],
    }
    work = {
        "action": "resolve_evidence",
        "stage": "PART_EVIDENCE",
        "component_ids": ["esc"],
        "proof_task_by_component": {"esc": "FETCH_DOCUMENT"},
    }
    sig = network_proof_input_signature(design, "resolve_evidence", work)
    diagnostics = {
        "target_component_ids": ["esc"],
        "proof_task_by_component": {"esc": "FETCH_DOCUMENT"},
        "target_input_signatures": {"esc": sig},
        "input_signature": sig,
    }
    assert context.record_action("resolve_evidence", diagnostics=diagnostics)
    assert context.record_action("resolve_evidence", diagnostics=diagnostics)

    same_guarded = guard_network_proof_dispatch(design, context, work)
    assert same_guarded["action"] == "mark_external_evidence_wait"

    changed = {
        **design,
        "selected_parts": [{
            **design["selected_parts"][0],
            "official_source_candidates": [
                *design["selected_parts"][0]["official_source_candidates"],
                {
                    "source_url": "https://docs.spedix.io/IS30-4IN1.pdf",
                    "source_type": "pdf",
                    "domain_trusted": True,
                },
            ],
        }],
    }
    changed_guarded = guard_network_proof_dispatch(changed, context, work)
    assert changed_guarded["action"] == "resolve_evidence"
    assert changed_guarded.get("dispatch_guarded") is not True


def test_model_proposed_manufacturer_can_be_corrected_by_external_evidence() -> None:
    durable_model_proposal = {
        "source_kind": "model",
        "manufacturer": "Model Suggested Vendor",
        "mpn": "SPMX224S30",
        "exact_part": "SPMX224S30",
        "user_locked_identity": False,
    }
    verified_candidate = {
        "source_kind": "distributor",
        "manufacturer": "Spektrum",
        "mpn": "SPMX224S30",
        "exact_part": "SPMX224S30",
    }
    assert _locked_manufacturer_conflict(durable_model_proposal, verified_candidate) is False

    authoritative_durable = {
        **durable_model_proposal,
        "evidence_records": [{
            "authority": "manufacturer",
            "verified_domain": True,
            "identity_binding": "exact_product",
            "content_hash": "authoritative-hash",
        }],
    }
    assert _locked_manufacturer_conflict(authoritative_durable, verified_candidate) is True


def test_sparse_old_record_does_not_count_as_new_fetch_progress() -> None:
    old_url = "https://www.st.com/old-stm32.pdf"
    before = {
        "evidence_records": [{
            "authority": "manufacturer",
            "verified_domain": True,
            "identity_binding": "product_family_variant",
            "content_hash": "old-hash",
            "source_url": old_url,
        }],
        "official_source_candidates": [{
            "source_url": old_url,
            "domain_trusted": True,
            "fetch_status": "fetched",
            "content_hash": "old-hash",
        }],
    }
    assert _fetch_action_made_progress(before, dict(before)) is False

    after = {
        **before,
        "official_source_candidates": [
            *before["official_source_candidates"],
            {
                "source_url": "https://www.st.com/en/microcontrollers-microprocessors/stm32g0b1cb.html",
                "domain_trusted": True,
                "fetch_status": "fetched",
                "content_hash": "new-hash",
            },
        ],
    }
    assert _fetch_action_made_progress(before, after) is True


def test_diagnostic_only_fetch_failure_triggers_alternate_source_recovery(monkeypatch) -> None:
    provider = ExistingEvidenceProvider(deadline_monotonic=time.monotonic() + 30)
    called = {"alternate": 0}

    def fake_alternate(self, candidate):
        called["alternate"] += 1
        result = dict(candidate)
        result["alternate_manufacturer_source_recovery_attempted"] = True
        result["official_source_candidates"] = [{
            "source_url": "https://store.tmotor.com/product/v2207-v2-fpv-motor.html",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "not_fetched",
        }]
        return result

    monkeypatch.setattr(
        provider,
        "_attempt_alternate_manufacturer_source_recovery",
        types.MethodType(fake_alternate, provider),
    )
    blocked = "https://t-hobby.com/stale-v2207"
    result = provider._recover_after_source_failure({
        "component_id": "motor_bank",
        "implementation_level": "external_device",
        "manufacturer": "T-MOTOR",
        "mpn": "V2207V2-1750KV",
        "maverick_replaceable_identity": True,
        "evidence_attempt_diagnostics": [{
            "candidate_url": blocked,
            "action_attempted": "fetch_parse_bind_promote_official_html",
            "terminal_failure_reason": "FETCH_FORBIDDEN",
        }],
    }, attempted_source=blocked, require_bound=True)

    assert called["alternate"] == 1
    assert result.get("proof_task_failed") != "KNOWN_OFFICIAL_SOURCES_EXHAUSTED"


def test_tvs_mpn_prefix_is_category_hint_even_when_distributor_description_is_missing() -> None:
    component = {
        "id": "input_protection__tvs",
        "canonical_role": "TVS transient voltage suppressor",
        "implementation_level": "discrete_component",
    }
    for mpn in ("ESD108B1CSP0201XTSA1", "DESD3V3E1BL-7B", "PESD3V3S1UL"):
        candidate = {
            "source_kind": "distributor",
            "source_provider": "digikey",
            "manufacturer": "Example Manufacturer",
            "mpn": mpn,
            "exact_part": mpn,
        }
        assert physical_role_mismatch_reason(component, candidate) == ""

    # A contradictory typed description must still defeat an MPN-like hint.
    bad = {
        "source_kind": "distributor",
        "source_provider": "digikey",
        "mpn": "ESD108FAKE",
        "description": "low dropout regulator",
    }
    assert "PHYSICAL_ROLE_CATEGORY_MISMATCH" in physical_role_mismatch_reason(component, bad)
