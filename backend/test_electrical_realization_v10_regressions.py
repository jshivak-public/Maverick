from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from electrical_design.implementation_proof import build_implementation_proof
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import (
    PartResolutionService,
    evaluate_hard_constraints,
)
from electrical_design.realization import build_electrical_design_revision


class StrictTaskProvider:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def resolve_rating_evidence(self, candidate, *, force=False, escalation=""):
        self.calls.append("EXTRACT_RATINGS")
        result = deepcopy(dict(candidate))
        result["ratings"] = {"max_current_a": 30.0}
        return result

    def resolve_interface_evidence(self, candidate, *, force=False, escalation=""):
        self.calls.append("EXTRACT_INTERFACE")
        return deepcopy(dict(candidate))

    def verify_manufacturer_evidence(self, candidate, *, force=False, escalation=""):
        self.calls.append("VERIFY_MANUFACTURER")
        return deepcopy(dict(candidate))

    def resolve_evidence(self, candidate, *, force=False, escalation=""):
        self.calls.append("RESOLVE_EVIDENCE")
        return deepcopy(dict(candidate))


class ReplacementProvider:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def search_compatible_candidates(self, *_args, **_kwargs):
        self.calls.append("SELECT_COMPATIBLE_REPLACEMENT")
        return [{
            "manufacturer": "NewCo",
            "mpn": "NEW-ESC",
            "exact_part": "NEW-ESC",
            "part_type": "external_device",
            "source_kind": "manufacturer",
            "source_authority_verified": True,
        }]

    def resolve_evidence(self, candidate, *, force=False, escalation=""):
        self.calls.append("RESOLVE_EVIDENCE")
        return deepcopy(dict(candidate))

    def search_candidates(self, *_args, **_kwargs):
        self.calls.append("SEARCH_CANDIDATES")
        return []

    def propose_product_candidates(self, *_args, **_kwargs):
        self.calls.append("PROPOSE_PRODUCT_CANDIDATES")
        return []

    def search_manufacturer_candidates(self, *_args, **_kwargs):
        self.calls.append("SEARCH_MANUFACTURER_CANDIDATES")
        return []

    def normalize_identity(self, *_args, **_kwargs):
        self.calls.append("NORMALIZE_IDENTITY")
        return []


def _bound_motor_revision() -> tuple[dict, dict]:
    source = {
        "project_id": "v10_strict_task",
        "components": [{
            "id": "motor",
            "type": "Motor",
            "manufacturer": "Acme",
            "mpn": "M1",
            "exact_part": "M1",
        }],
        "connections": [],
    }
    revision = build_electrical_design_revision(source, advance_downstream=False)
    selected = revision["selected_parts"][0]
    selected.update({
        "manufacturer_domain_trusted": True,
        "datasheet_url": "https://acme.example/M1.pdf",
        "evidence_records": [{
            "evidence_id": "ev1",
            "authority": "manufacturer",
            "manufacturer": "Acme",
            "mpn": "M1",
            "source_url": "https://acme.example/M1.pdf",
            "content_hash": "hash1",
            "identity_binding": "exact_product",
            "verified_domain": True,
        }],
    })
    selected["implementation_proof"] = build_implementation_proof(selected)
    revision["selected_parts"] = [selected]
    return source, revision


def test_scheduler_proof_task_is_executed_exactly_once(tmp_path: Path) -> None:
    source, revision = _bound_motor_revision()
    provider = StrictTaskProvider()
    service = PartResolutionService(
        provider=provider,
        cache=NormalizedPartEvidenceCache(tmp_path / "parts"),
    )

    result = service.resolve(
        source,
        existing_revision=revision,
        force=True,
        allow_provider_search=False,
        eligible_component_ids=["motor"],
        proof_task_by_component={"motor": "EXTRACT_RATINGS"},
    )

    assert provider.calls == ["EXTRACT_RATINGS"]
    selected = result["selected_parts"][0]
    assert selected["resolution_diagnostics"]["scheduled_proof_task"] == "EXTRACT_RATINGS"
    assert [item["task_type"] for item in selected["proof_work_queue"] if item.get("phase") == "part_resolution"] == ["EXTRACT_INTERFACE"]


def test_scheduled_replacement_does_not_fall_back_to_generic_discovery(tmp_path: Path) -> None:
    source = {
        "project_id": "v10_replacement",
        "components": [{
            "id": "esc",
            "type": "ESC",
            "manufacturer": "OldCo",
            "mpn": "OLD-ESC",
            "exact_part": "OLD-ESC",
            "allow_replacement": True,
        }],
        "connections": [],
    }
    revision = build_electrical_design_revision(source, advance_downstream=False)
    selected = revision["selected_parts"][0]
    selected["part_resolution_state"] = "REPLACEMENT_REQUIRED"
    selected["proof_state"] = "REPLACEMENT_REQUIRED"
    selected["maverick_replaceable_identity"] = True
    selected["resolution_invalidations"] = [{
        "kind": "authoritative_hard_constraint_invalidation",
        "evidence_ids": ["ev_incompatible"],
    }]
    revision["selected_parts"] = [selected]

    provider = ReplacementProvider()
    service = PartResolutionService(
        provider=provider,
        cache=NormalizedPartEvidenceCache(tmp_path / "parts"),
    )
    result = service.resolve(
        source,
        existing_revision=revision,
        allow_provider_search=True,
        eligible_component_ids=["esc"],
        proof_task_by_component={"esc": "SELECT_COMPATIBLE_REPLACEMENT"},
    )

    assert provider.calls == ["SELECT_COMPATIBLE_REPLACEMENT"]
    part = result["selected_parts"][0]
    assert part["mpn"] == "NEW-ESC"
    assert part["resolution_diagnostics"]["scheduled_proof_task"] == "SELECT_COMPATIBLE_REPLACEMENT"


def test_identity_capacity_can_only_reject_not_prove() -> None:
    incompatible = evaluate_hard_constraints(
        {"exact_part": "PH3-4480mAh-15.2V"},
        {"max_capacity_mah": 2200},
    )
    assert incompatible["hard_constraint_pass"] is False
    assert any("4480" in reason and "2200" in reason for reason in incompatible["rejection_reasons"])

    compatible_hint_only = evaluate_hard_constraints(
        {"exact_part": "PACK-2200mAh"},
        {"max_capacity_mah": 2200},
    )
    # The model string can avoid an obvious negative rejection, but without
    # authoritative ratings it must not become a positive hard-constraint pass.
    assert compatible_hint_only["hard_constraint_pass"] is None
    assert "max_capacity_mah" in compatible_hint_only["unverified_constraints"]


def test_identical_network_proof_task_stalls_after_two_no_progress_attempts() -> None:
    from electrical_design.recovery import ElectricalRealizationRecoveryContext, next_realization_work_item

    design = {
        "electrical_design_revision_id": "edr:replacement-stall",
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
            "manufacturer": "OldCo",
            "mpn": "OLD-ESC",
            "part_resolution_state": "REPLACEMENT_REQUIRED",
            "proof_state": "REPLACEMENT_REQUIRED",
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
    context = ElectricalRealizationRecoveryContext(max_global_operations=10, max_elapsed_seconds=600)
    for _ in range(2):
        context.action_history.append({
            "action": "resolve_primary_parts",
            "target_component_ids": ["esc"],
            "proof_task_by_component": {"esc": "SELECT_COMPATIBLE_REPLACEMENT"},
            "progress": {"measurable_progress": False},
        })

    item = next_realization_work_item(design, context, [])
    assert item["action"] == "waiting_for_external_evidence"
    assert item["component_ids"] == ["esc"]
