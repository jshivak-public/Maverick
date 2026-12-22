from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys
import types

from electrical_design.authoritative_evidence_cache import AuthoritativeEvidenceCache
from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.official_source_candidate_cache import OfficialSourceCandidateCache
from electrical_design.part_resolution import _opaque_catalog_identity_unanchored
from electrical_design.proof_work_queue import build_proof_work_queue
from electrical_design.recovery import (
    ElectricalRealizationRecoveryContext,
    deterministic_action_input_signature,
    next_realization_work_item,
    realization_progress_metrics,
)


def _base_part(component_id: str = "motor") -> dict:
    return {
        "component_id": component_id,
        "manufacturer": "Acme",
        "mpn": "ACME-123",
        "exact_part": "ACME-123",
        "part_resolution_state": "MANUFACTURER_VERIFIED",
        "proof_state": "MANUFACTURER_VERIFIED",
        "source_kind": "manufacturer",
        "source_authority_verified": True,
        "manufacturer_domain_trusted": True,
        "manufacturer_trust_basis": "test",
        "implementation_proof": {"complete": False, "missing": ["official_manufacturer_documentation", "verified_ratings"]},
    }


def test_official_source_candidate_survives_cache_reload_and_routes_to_fetch(tmp_path: Path) -> None:
    path = tmp_path / "sources.json"
    candidate = _base_part()
    cache = OfficialSourceCandidateCache(path)
    cache.remember(
        candidate,
        source_url="https://acme.example/ACME-123.pdf",
        source_type="pdf",
        domain_trusted=True,
        fetch_status="fetch_failed",
        failure="FETCH_TIMEOUT",
    )
    restored = OfficialSourceCandidateCache(path).apply_to_candidate(candidate)
    assert restored["official_source_candidates"][0]["source_url"].endswith("ACME-123.pdf")
    task = build_proof_work_queue({"id": "motor"}, restored, include_downstream=False)[0]
    assert task["task_type"] == "FETCH_DOCUMENT"
    assert task["source_already_discovered"] is True


def test_fetched_unbound_source_routes_to_bind_without_refetch_discovery(tmp_path: Path) -> None:
    path = tmp_path / "sources.json"
    candidate = _base_part()
    cache = OfficialSourceCandidateCache(path)
    cache.remember(
        candidate,
        source_url="https://acme.example/ACME-123.pdf",
        source_type="pdf",
        domain_trusted=True,
        fetch_status="fetched",
        content_hash="abc123",
    )
    restored = cache.apply_to_candidate(candidate)
    task = build_proof_work_queue({"id": "motor"}, restored, include_downstream=False)[0]
    assert task["task_type"] == "BIND_DOCUMENT_IDENTITY"


def test_strict_extract_ratings_reuses_bound_evidence_without_discovery(monkeypatch) -> None:
    observed = {}
    fake = types.ModuleType("schematic_evidence")

    def fake_resolve(material, **kwargs):
        observed["material"] = deepcopy(material)
        observed["kwargs"] = deepcopy(kwargs)
        return {
            **deepcopy(material),
            "documentation": deepcopy(material.get("documentation") or {}),
            "evidence": deepcopy(material.get("evidence") or {}),
            "evidence_records": deepcopy(material.get("evidence_records") or []),
            "evidence_resolution": {},
        }

    fake.resolve_part_evidence = fake_resolve
    monkeypatch.setitem(sys.modules, "schematic_evidence", fake)
    provider = ExistingEvidenceProvider()
    candidate = {
        **_base_part(),
        "datasheet_url": "https://acme.example/ACME-123.pdf",
        "evidence_records": [{
            "evidence_id": "ev1",
            "authority": "manufacturer",
            "manufacturer": "Acme",
            "mpn": "ACME-123",
            "source_url": "https://acme.example/ACME-123.pdf",
            "content_hash": "hash1",
            "identity_binding": "exact_product",
            "verified_domain": True,
        }],
    }
    provider.resolve_rating_evidence(candidate)
    assert observed["material"]["proof_task_existing_source_only"] is True
    assert observed["material"]["defer_public_manufacturer_search"] is True
    assert observed["kwargs"]["targeted_evidence_types"] == ["rating_facts"]


def test_replacement_required_routes_to_primary_selection_lane() -> None:
    design = {
        "electrical_design_revision_id": "edr:1",
        "parts_ready": False,
        "schematic_parts_ready": False,
        "part_resolution_status": "parts_unresolved",
        "part_resolution_summary": {
            "required_component_count": 1,
            "resolved_component_count": 0,
            "required_component_ids": ["esc"],
            "resolved_component_ids": [],
            "unresolved_component_ids": [],
            "schematic_evidence_incomplete_component_ids": ["esc"],
            "schematic_ready_component_ids": [],
        },
        "selected_parts": [{
            "component_id": "esc",
            "manufacturer": "OldVendor",
            "mpn": "OLD-ESC",
            "part_resolution_state": "REPLACEMENT_REQUIRED",
            "proof_state": "REPLACEMENT_REQUIRED",
            "resolution_invalidations": [{
                "kind": "authoritative_hard_constraint_invalidation",
                "evidence_ids": ["ev_incompatible"],
            }],
        }],
        "terminal_resolution_status": "terminals_unresolved",
        "terminal_resolution_summary": {},
        "support_synthesis_status": "support_unresolved",
        "support_synthesis_summary": {},
        "semantic_netlist_status": "netlist_partial",
        "semantic_netlist_summary": {},
        "erc_status": "pending",
        "findings": [],
    }
    item = next_realization_work_item(design, None, [])
    assert item["action"] == "resolve_primary_parts"
    assert item["component_ids"] == ["esc"]
    assert item["proof_task_by_component"]["esc"] == "SELECT_COMPATIBLE_REPLACEMENT"


def test_per_target_terminal_progress_blacklists_only_stalled_component() -> None:
    design = {
        "electrical_design_revision_id": "edr:t",
        "parts_ready": True,
        "selected_parts": [
            {"component_id": "a", "mpn": "A1", "proof_state": "INTERFACE_VERIFIED", "part_resolution_state": "INTERFACE_VERIFIED"},
            {"component_id": "b", "mpn": "B1", "proof_state": "INTERFACE_VERIFIED", "part_resolution_state": "INTERFACE_VERIFIED"},
        ],
        "part_resolution_summary": {
            "required_component_ids": ["a", "b"],
            "resolved_component_ids": ["a", "b"],
            "schematic_ready_component_ids": ["a", "b"],
            "unresolved_component_ids": [],
            "evidence_incomplete_component_ids": [],
        },
        "terminal_resolution_status": "terminals_unresolved",
        "terminal_resolution_summary": {"unresolved_component_ids": ["a", "b"]},
        "physical_terminals": [],
        "support_synthesis_status": "support_unresolved",
        "support_synthesis_summary": {},
        "semantic_netlist_status": "netlist_partial",
        "semantic_netlist_summary": {},
        "erc_status": "pending",
        "findings": [],
        "interface_intents": [],
    }
    ctx = ElectricalRealizationRecoveryContext(max_global_operations=10, max_elapsed_seconds=600)
    sig_a = deterministic_action_input_signature(design, "hydrate_physical_terminals", {"component_ids": ["a"]})
    sig_b = deterministic_action_input_signature(design, "hydrate_physical_terminals", {"component_ids": ["b"]})
    before = realization_progress_metrics(design, [])
    diagnostics = {
        "operation_performed": True,
        "target_component_ids": ["a", "b"],
        "target_input_signatures": {"a": sig_a, "b": sig_b},
        "target_progress": {"a": False, "b": True},
        "budget_usage": {"terminal_resolution_attempts": 1},
    }
    ctx.record_action("hydrate_physical_terminals", diagnostics=diagnostics)
    # Make the batch globally progressive to ensure per-target metadata wins.
    progressed = deepcopy(design)
    progressed["physical_terminals"] = [{"component_id": "b", "pin_name": "TX"}]
    ctx.record_state(progressed, [], action="hydrate_physical_terminals", diagnostics=diagnostics, before_metrics=before)
    assert ctx.component_input_signature_made_no_progress("hydrate_physical_terminals", "a", sig_a) is True
    assert ctx.component_input_signature_made_no_progress("hydrate_physical_terminals", "b", sig_b) is False


def test_authoritative_cache_reuses_exact_alias_without_regression(tmp_path: Path) -> None:
    cache = AuthoritativeEvidenceCache(tmp_path / "authoritative.json")
    proven = {
        "manufacturer": "RushFPV",
        "mpn": "TANK-SOLO",
        "exact_part": "Rush Tank Solo",
        "normalized_identity": {"manufacturer": "RushFPV", "mpn": "TANK-SOLO", "exact_product": "Rush Tank Solo"},
        "evidence_records": [{
            "evidence_id": "vtx-ev",
            "authority": "manufacturer",
            "manufacturer": "RushFPV",
            "mpn": "TANK-SOLO",
            "exact_product": "Rush Tank Solo",
            "source_url": "https://rushfpv.com/tank-solo",
            "content_hash": "vtxhash",
            "identity_binding": "exact_product",
            "verified_domain": True,
        }],
        "ratings": {"input_voltage_min_v": 7.0, "input_voltage_max_v": 36.0},
    }
    assert cache.remember_verified(proven) is not None
    alias = {"manufacturer": "RushFPV", "exact_part": "Rush Tank Solo"}
    hit = cache.lookup_exact(alias)
    assert hit is not None
    restored = cache.apply_to_candidate(alias, hit)
    assert restored["ratings"]["input_voltage_max_v"] == 36.0
    assert restored["evidence_records"][0]["content_hash"] == "vtxhash"


def test_opaque_model_catalog_code_requires_external_anchor() -> None:
    assert _opaque_catalog_identity_unanchored({
        "source_kind": "model",
        "manufacturer": "BatteryCo",
        "mpn": "CP.PT.000150",
        "exact_part": "CP.PT.000150",
    }) is True
    assert _opaque_catalog_identity_unanchored({
        "source_kind": "distributor",
        "source_authority_verified": True,
        "manufacturer": "BatteryCo",
        "mpn": "CP.PT.000150",
        "exact_part": "CP.PT.000150",
    }) is False
