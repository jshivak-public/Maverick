from __future__ import annotations

from copy import deepcopy

from electrical_design.part_resolution import extract_hard_constraints, evaluate_hard_constraints
from electrical_design.recovery import (
    AUTOMATIC_RECOVERY_EXHAUSTED,
    ElectricalRealizationRecoveryContext,
    deterministic_action_input_signature,
    next_realization_work_item,
    realization_progress_metrics,
    termination_for_context,
)


class FakeClock:
    def __init__(self, value: float = 0.0) -> None:
        self.value = float(value)

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += float(seconds)


def _terminal_part(component_id: str, evidence_revision: str = "e1") -> dict:
    return {
        "component_id": component_id,
        "manufacturer": "Acme",
        "mpn": f"{component_id.upper()}-1",
        "exact_part": f"{component_id.upper()}-1",
        "part_resolution_state": "INTERFACE_VERIFIED",
        "proof_state": "INTERFACE_VERIFIED",
        "schematic_ready": True,
        "evidence_revision": evidence_revision,
        "interfaces": ["UART"],
    }


def _terminal_revision(ids: list[str]) -> dict:
    return {
        "part_resolution_status": "parts_resolved",
        "parts_ready": True,
        "selected_parts": [_terminal_part(cid) for cid in ids],
        "part_resolution_summary": {
            "required_component_count": len(ids),
            "resolved_component_count": len(ids),
            "required_component_ids": list(ids),
            "resolved_component_ids": list(ids),
            "schematic_ready_component_ids": list(ids),
            "unresolved_component_ids": [],
            "evidence_incomplete_component_ids": [],
        },
        "terminal_resolution_status": "terminals_unresolved",
        "terminal_resolution_summary": {
            "schematic_ready_component_ids": list(ids),
            "unresolved_component_ids": list(ids),
            "unresolved_endpoint_ids": [],
            "decision_endpoint_ids": [],
        },
        "physical_terminals": [],
        "support_synthesis_status": "support_unresolved",
        "support_ready": False,
        "semantic_netlist_status": "netlist_partial",
        "semantic_netlist_ready": False,
        "erc_status": "pending",
        "findings": [],
        "interface_intents": [
            {
                "architecture_interface_id": f"if-{cid}",
                "protocol": "UART",
                "source": {"component_id": cid, "logical_role": "TX", "direction": "out"},
                "target": {"component_id": "peer", "logical_role": "RX", "direction": "in"},
            }
            for cid in ids
        ],
    }


def test_final_future_unlock_tail_decays_to_small_shutdown_margin() -> None:
    clock = FakeClock()
    ctx = ElectricalRealizationRecoveryContext(
        max_elapsed_seconds=600,
        max_global_operations=71,
        max_evidence_retrieval_attempts=80,
        clock=clock,
    )
    clock.advance(576.0)
    ctx.set_reachable_phases(["targeted_unresolved_retry"])
    assert ctx.remaining_seconds == 24.0
    # v7 returned zero here because the fixed 30s tail exceeded the remaining 24s.
    assert 19.0 <= ctx.phase_available_seconds("targeted_unresolved_retry") <= 20.1
    assert ctx.action_budget_available("resolve_evidence") is True
    assert ctx.deadline_for_action("resolve_evidence") <= 596.1


def test_component_local_terminal_stall_does_not_reopen_when_new_peer_appears() -> None:
    revision = _terminal_revision(["a", "b"])
    context = ElectricalRealizationRecoveryContext(max_global_operations=20, max_elapsed_seconds=600)

    initial_item = {"action": "hydrate_physical_terminals", "component_ids": ["a", "b"]}
    sig_a = deterministic_action_input_signature(revision, "hydrate_physical_terminals", {**initial_item, "component_ids": ["a"]})
    sig_b = deterministic_action_input_signature(revision, "hydrate_physical_terminals", {**initial_item, "component_ids": ["b"]})
    before = realization_progress_metrics(revision, revision["findings"])
    diagnostics = {
        "operation_performed": True,
        "target_component_ids": ["a", "b"],
        "target_input_signatures": {"a": sig_a, "b": sig_b},
        "input_signature": deterministic_action_input_signature(revision, "hydrate_physical_terminals", initial_item),
        "budget_usage": {"terminal_resolution_attempts": 1},
    }
    context.record_action("hydrate_physical_terminals", diagnostics=diagnostics)
    context.record_state(
        revision,
        revision["findings"],
        action="hydrate_physical_terminals",
        diagnostics=diagnostics,
        before_metrics=before,
    )
    assert context.component_input_signature_made_no_progress("hydrate_physical_terminals", "a", sig_a)
    assert context.component_input_signature_made_no_progress("hydrate_physical_terminals", "b", sig_b)

    # Add a genuinely new ready component C. The scheduler may process C, but A/B
    # must not get dragged through another identical terminal batch.
    updated = _terminal_revision(["a", "b", "c"])
    item = next_realization_work_item(updated, context, updated["findings"])
    assert item["action"] == "hydrate_physical_terminals"
    assert item["component_ids"] == ["c"]


def test_battery_capacity_upper_bound_is_a_real_hard_constraint() -> None:
    component = {
        "id": "operating_source",
        "selection_constraints": {
            "series_cells": 4,
            "chemistry": "LiPo",
            "min_capacity_mah": 1800,
            "max_capacity_mah": 2200,
        },
    }
    constraints = extract_hard_constraints(component)
    assert constraints["series_cells"] == 4
    assert constraints["min_capacity_mah"] == 1800
    assert constraints["max_capacity_mah"] == 2200

    phantom = {
        "implementation_level": "external_device",
        "specifications": {
            "series_cells": 4,
            "chemistry": "LiPo",
            "capacity_mah": 4480,
        },
    }
    evaluation = evaluate_hard_constraints(phantom, constraints)
    assert evaluation["hard_constraint_pass"] is False
    assert any("exceeds allowed 2200" in reason for reason in evaluation["rejection_reasons"])


def test_phase_exhaustion_with_unresolved_parts_is_not_mislabeled_as_terminal_root() -> None:
    design = {
        "part_resolution_status": "parts_unresolved",
        "parts_ready": False,
        "part_resolution_summary": {
            "required_component_count": 1,
            "resolved_component_count": 0,
            "required_component_ids": ["motor"],
            "resolved_component_ids": [],
            "unresolved_component_ids": ["motor"],
            "evidence_incomplete_component_ids": ["motor"],
            "schematic_ready_component_ids": [],
        },
        "terminal_resolution_status": "terminals_unresolved",
        "support_synthesis_status": "support_unresolved",
        "semantic_netlist_status": "netlist_partial",
        "erc_status": "pending",
        "findings": [{
            "id": "part:motor",
            "code": "PART_RESOLUTION.UNRESOLVED",
            "severity": "blocker",
            "classification": "blocker",
            "subject_id": "motor",
            "architecture_component_id": "motor",
            "root_cause_id": "part_resolution:motor",
            "is_root_cause_representative": True,
            "repairability": "automatic_evidence_resolution",
        }],
        "selected_parts": [{"component_id": "motor", "proof_state": "OFFICIAL_DOCUMENT_FOUND"}],
    }
    ctx = ElectricalRealizationRecoveryContext(
        max_elapsed_seconds=600,
        max_global_operations=20,
        max_part_discovery_attempts=1,
        max_evidence_retrieval_attempts=1,
        max_terminal_resolution_attempts=1,
    )
    # Consume both network lanes; unresolved part evidence remains the causal root.
    before = realization_progress_metrics(design, design["findings"])
    for action, budget_key in (("resolve_primary_parts", "part_discovery_attempts"), ("resolve_evidence", "evidence_retrieval_attempts")):
        diag = {"operation_performed": True, "target_component_ids": ["motor"], "budget_usage": {budget_key: 1}}
        ctx.record_action(action, diagnostics=diag)
        ctx.record_state(design, design["findings"], action=action, diagnostics=diag, before_metrics=before)
    stop = termination_for_context(design, design["findings"], ctx)
    assert stop is not None
    assert stop[0] in {AUTOMATIC_RECOVERY_EXHAUSTED, "WAITING_FOR_EXTERNAL_EVIDENCE"}
    assert "physical_terminals_phase_budget_exhausted" not in stop[1]


def test_targeted_cached_proof_marks_existing_source_only(monkeypatch) -> None:
    import sys
    import types
    from electrical_design.evidence_adapter import ExistingEvidenceProvider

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
        "component_id": "motor_bank",
        "manufacturer": "iFlight",
        "mpn": "XING2-2207-1750KV",
        "exact_part": "XING2-2207-1750KV",
        "implementation_level": "external_device",
        "datasheet_url": "https://iflightrc.com/example.pdf",
        "evidence_records": [{
            "evidence_id": "ev1", "authority": "manufacturer",
            "source_url": "https://iflightrc.com/example.pdf",
            "content_hash": "hash-motor", "identity_binding": "exact_product",
        }],
    }
    provider.resolve_rating_evidence(candidate)
    assert observed["material"]["proof_task_existing_source_only"] is True
    assert observed["material"]["defer_public_manufacturer_search"] is True
    assert observed["kwargs"]["targeted_evidence_types"] == ["rating_facts"]
