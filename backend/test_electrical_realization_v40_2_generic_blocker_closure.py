from __future__ import annotations

from electrical_design.evidence_adapter import _alternate_manufacturer_source_recovery_allowed
from electrical_design.part_resolution import (
    _candidate_evidence_merge,
    _candidate_has_external_identity_anchor,
    _product_selection_sort_key,
    implementation_identity,
)
from electrical_design.part_state import replacement_authorization_reason
from manufacturer_adapters import get_manufacturer_adapter


def _bound_hobbywing() -> dict:
    return {
        "component_id": "esc",
        "manufacturer": "Hobbywing",
        "manufacturer_product_number": "30902063",
        "product_code": "30902063",
        "exact_part": "Hobbywing XRotor Micro 60A 4in1 30902063",
        "identity_mode": "MANUFACTURER_PRODUCT_NUMBER",
        "identity_binding_status": "EXACT_BOUND",
        "identity_authority": "MANUFACTURER_EXACT_ORDERABLE",
        "manufacturer_domain_trusted": True,
        "evidence_records": [{
            "evidence_id": "ev_hobbywing",
            "authority": "manufacturer",
            "source_url": "https://www.hobbywing.com/product/xrotor",
            "content_hash": "a" * 64,
            "identity_binding": "exact_product",
        }],
    }


def test_scoped_refresh_cannot_erase_exact_bound_manufacturer_evidence():
    current = _bound_hobbywing()
    refresh = {
        "component_id": "esc",
        "manufacturer": "Hobbywing",
        "manufacturer_product_number": "30902063",
        "identity_mode": "MANUFACTURER_PRODUCT_NUMBER",
        "official_source_candidates": [{
            "source_url": "https://www.hobbywing.com/product/xrotor",
            "authority": "manufacturer",
            "domain_trusted": True,
            "fetch_status": "fetched",
        }],
    }
    merged = _candidate_evidence_merge(current, refresh)
    assert implementation_identity(merged) == "30902063"
    assert merged["identity_binding_status"] == "EXACT_BOUND"
    assert merged["identity_authority"] == "MANUFACTURER_EXACT_ORDERABLE"
    assert merged["evidence_records"][0]["evidence_id"] == "ev_hobbywing"


def test_unrelated_low_authority_refresh_cannot_replace_selected_exact_identity():
    merged = _candidate_evidence_merge(
        _bound_hobbywing(),
        {
            "manufacturer": "Texas Instruments",
            "mpn": "LM66100DCKR",
            "exact_part": "LM66100DCKR",
            "source_kind": "model",
            "identity_authority": "MODEL_GENERATED_PROPOSAL",
            "identity_binding_status": "UNANCHORED",
        },
    )
    assert merged["manufacturer"] == "Hobbywing"
    assert implementation_identity(merged) == "30902063"
    assert merged["identity_merge_conflicts"][-1]["incoming_rejected"] is True


def test_model_only_marketing_identity_has_no_external_anchor():
    candidate = {
        "manufacturer": "Example Battery",
        "exact_part": "Example Black Series 1300mAh 14.8V 4S 100C Battery",
        "source_kind": "model",
        "identity_authority": "MODEL_GENERATED_PROPOSAL",
    }
    assert _candidate_has_external_identity_anchor(candidate) is False


def test_anchored_candidate_ranks_before_equivalent_model_only_candidate():
    model = {
        "manufacturer": "Example Battery",
        "mpn": "BAT-4S-1300",
        "source_kind": "model",
        "hard_constraint_pass": None,
        "unverified_constraints": ["capacity"],
    }
    anchored = {
        **model,
        "source_kind": "distributor",
        "source_authority_verified": True,
    }
    assert _product_selection_sort_key(anchored) < _product_selection_sort_key(model)


def test_unanchored_identity_conflict_does_not_authorize_replacement():
    record = {
        "identity_binding_status": "CONFLICT",
        "identity_authority": "MODEL_GENERATED_PROPOSAL",
        "identity_evidence_refs": ["search-hit-1"],
        "maverick_replaceable_identity": True,
    }
    assert replacement_authorization_reason(record) == ""


def test_authorized_distributor_identity_conflict_can_authorize_replacement():
    record = {
        "identity_binding_status": "CONFLICT",
        "identity_authority": "AUTHORIZED_DISTRIBUTOR_EXACT",
        "identity_evidence_refs": ["digikey-exact-row"],
        "maverick_replaceable_identity": True,
    }
    assert replacement_authorization_reason(record) == "authoritative_identity_conflict"


def test_tmotor_discovery_prioritizes_current_first_party_storefront():
    adapter = get_manufacturer_adapter("T-MOTOR")
    queries = list(adapter.discovery_queries({"mpn": "V2207V2-2550KV"}, "t-hobby.com"))
    assert queries
    assert "site:store.tmotor.com" in queries[0]
    store_index = next(i for i, q in enumerate(queries) if "site:store.tmotor.com" in q)
    stale_index = next(i for i, q in enumerate(queries) if "site:t-hobby.com" in q)
    assert store_index < stale_index


def test_catalog_exact_identity_can_rotate_to_alternate_first_party_document_lane():
    # An exact bare IC/supervisor may need a datasheet/ordering-table source when
    # its manufacturer family HTML page does not contain the exact orderable.
    assert _alternate_manufacturer_source_recovery_allowed({
        "implementation_level": "bare_ic",
        "manufacturer": "Microchip Technology",
        "mpn": "MCP130T-315I/TT",
        "exact_part": "MCP130T-315I/TT",
    }) is True


def test_fetch_or_binding_unknown_does_not_authorize_replacement_without_fact_failure():
    record = {
        "manufacturer": "STMicroelectronics",
        "mpn": "STM32G0B1CBT6",
        "identity_binding_status": "EXACT_BOUND",
        "identity_authority": "MANUFACTURER_EXACT_ORDERABLE",
        "proof_task_failed": "FETCH_TIMEOUT",
        "maverick_replaceable_identity": True,
        "implementation_proof": {"status": "UNKNOWN", "authoritative_fact_count": 0, "check_statuses": {}},
    }
    assert replacement_authorization_reason(record) == ""
