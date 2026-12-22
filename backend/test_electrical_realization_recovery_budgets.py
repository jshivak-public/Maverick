from __future__ import annotations

from copy import deepcopy
import time

from electrical_design.recovery import (
    AUTOMATIC_RECOVERY_EXHAUSTED,
    COMPLETE_REVIEWABLE,
    ElectricalRealizationRecoveryContext,
    INTERNAL_REALIZATION_ERROR,
    WAITING_FOR_EXTERNAL_EVIDENCE,
    WAITING_FOR_USER_DECISION,
    build_realization_action_timeout_diagnostics,
    converge_electrical_realization,
    next_realization_work_item,
    realization_progress_metrics,
    realization_stage_snapshot,
    termination_for_context,
)
from schematic_generation_state import deterministic_release_ready


PASS_GATES = [
    {"gate_id": gate_id, "status": "pass"}
    for gate_id in ("parts", "terminals", "support", "semantic_netlist", "power", "logic", "calculations")
]


def _part_root(part_id: str = "part:0") -> dict:
    return {
        "id": f"finding:{part_id}",
        "code": "PART_RESOLUTION.UNRESOLVED",
        "severity": "blocker",
        "classification": "blocker",
        "subject_id": part_id,
        "architecture_component_id": part_id,
        "root_cause_id": f"part_resolution:{part_id}",
        "is_root_cause_representative": True,
        "repairability": "automatic_evidence_resolution",
    }


def _unresolved_part_design(*, resolved: int = 0, total: int = 1, revision: str = "u0") -> dict:
    unresolved = [f"part:{index}" for index in range(resolved, total)]
    findings = [_part_root(part_id) for part_id in unresolved]
    return {
        "electrical_design_revision_id": f"edr:{revision}",
        "content_hash": f"hash:{revision}",
        "part_resolution_status": "parts_unresolved" if unresolved else "parts_resolved",
        "parts_ready": not unresolved,
        "part_resolution_summary": {
            "required_component_count": total,
            "resolved_component_count": resolved,
            "required_component_ids": [f"part:{index}" for index in range(total)],
            "resolved_component_ids": [f"part:{index}" for index in range(resolved)],
            "unresolved_component_ids": unresolved,
            "evidence_incomplete_component_ids": [],
        },
        "terminal_resolution_status": "terminals_unresolved",
        "terminal_resolution_summary": {
            "resolved_endpoint_count": 0,
            "unresolved_endpoint_ids": [],
            "decision_endpoint_ids": [],
            "physical_terminal_count": 0,
        },
        "support_synthesis_status": "support_unresolved",
        "support_ready": False,
        "support_synthesis_summary": {"required_support_component_count": 0},
        "semantic_netlist_status": "netlist_partial",
        "semantic_netlist_ready": False,
        "semantic_netlist_summary": {"resolved_net_count": 0},
        "wiring_ready": False,
        "erc_status": "pending",
        "complete_reviewable": False,
        "deterministic_gates": [],
        "findings": findings,
        "selected_parts": [],
        "physical_terminals": [],
        "semantic_nets": [],
    }


def _evidence_incomplete_design() -> dict:
    design = _unresolved_part_design(resolved=1, total=1, revision="e0")
    design["parts_ready"] = False
    design["part_resolution_status"] = "evidence_incomplete"
    design["part_resolution_summary"].update({
        "resolved_component_count": 0,
        "unresolved_component_ids": [],
        "evidence_incomplete_component_ids": ["part:0"],
    })
    design["findings"] = [_part_root("part:0")]
    return design


def _complete_design(*, revision: str = "done") -> dict:
    return {
        "electrical_design_revision_id": f"edr:{revision}",
        "content_hash": f"hash:{revision}",
        "part_resolution_status": "parts_resolved",
        "parts_ready": True,
        "part_resolution_summary": {
            "required_component_count": 1,
            "resolved_component_count": 1,
            "required_component_ids": ["part:0"],
            "resolved_component_ids": ["part:0"],
            "unresolved_component_ids": [],
            "evidence_incomplete_component_ids": [],
        },
        "terminal_resolution_status": "terminals_resolved",
        "terminal_wiring_ready": True,
        "terminal_resolution_summary": {
            "resolved_endpoint_count": 1,
            "unresolved_endpoint_ids": [],
            "decision_endpoint_ids": [],
            "physical_terminal_count": 1,
        },
        "support_synthesis_status": "support_resolved",
        "support_ready": True,
        "support_synthesis_summary": {"required_support_component_count": 0},
        "semantic_netlist_status": "netlist_resolved",
        "semantic_netlist_ready": True,
        "semantic_netlist_summary": {"resolved_net_count": 1},
        "wiring_ready": True,
        "electrical_analysis_summary": {"status": "pass", "deterministic": True},
        "erc_status": "pass",
        "complete_reviewable": True,
        "deterministic_gates": deepcopy(PASS_GATES),
        "findings": [],
        "selected_parts": [{"id": "selected:0", "component_id": "part:0", "manufacturer": "Vendor", "mpn": "P0"}],
        "physical_terminals": [{"id": "terminal:0", "component_id": "part:0", "physical_pin_number": "1", "status": "document_supported"}],
        "semantic_nets": [{"id": "net:0", "name": "VCC"}],
    }


def _converge(initial: dict, steps: list[tuple[dict, dict]], *, context: ElectricalRealizationRecoveryContext | None = None):
    holder = {"design": deepcopy(initial)}
    calls: list[str] = []

    def advance(action, _context):
        calls.append(action)
        index = min(len(calls) - 1, len(steps) - 1)
        design, diagnostics = steps[index]
        holder["design"] = deepcopy(design)
        return deepcopy(design), deepcopy(diagnostics)

    def gate():
        design = deepcopy(holder["design"])
        blockers = deepcopy(design.get("findings") or [])
        return deterministic_release_ready(design), design, blockers

    design, blockers, result_context = converge_electrical_realization(
        initial_design=deepcopy(initial),
        initial_blockers=deepcopy(initial.get("findings") or []),
        advance_once=advance,
        gate_check=gate,
        context=context,
    )
    return design, blockers, result_context, calls


def test_ten_noop_state_reads_consume_zero_recovery_attempts():
    design = _unresolved_part_design()
    ctx = ElectricalRealizationRecoveryContext(max_global_operations=2)
    blockers = design["findings"]
    ctx.record_state(design, blockers, action="initial", diagnostics={})
    for _ in range(10):
        ctx.record_state(
            design,
            blockers,
            action="state_read",
            diagnostics={"operation_performed": False},
        )
    assert ctx.operation_count == 0
    assert ctx.budget_usage()["global_operations"] == 0
    assert all(ctx.budget_usage()[key] == 0 for key in ctx.budget_usage() if key != "global_operations")
    assert termination_for_context(design, blockers, ctx) is None


def test_one_provider_call_consumes_one_relevant_budget_unit():
    initial = _evidence_incomplete_design()
    complete = _complete_design()
    _, _, ctx, calls = _converge(
        initial,
        [(complete, {
            "operation_performed": True,
            "budget_usage": {"evidence_retrieval_attempts": 1},
            "provider_failures": [],
        })],
    )
    assert calls == ["resolve_evidence"]
    assert ctx.operation_count == 1
    assert ctx.evidence_retrieval_attempts == 1
    assert ctx.part_discovery_attempts == 0
    assert ctx.stop_category == COMPLETE_REVIEWABLE


def test_progress_resets_repeat_detection():
    initial = _unresolved_part_design(resolved=0, total=2, revision="p0")
    same = deepcopy(initial)
    progressed = _unresolved_part_design(resolved=1, total=2, revision="p1")
    complete = _complete_design(revision="p2")
    ctx = ElectricalRealizationRecoveryContext(max_global_operations=8, max_identical_states=2)
    _, _, ctx, _ = _converge(
        initial,
        [
            (same, {"operation_performed": True, "budget_usage": {"part_discovery_attempts": 1}}),
            (same, {"operation_performed": True, "budget_usage": {"part_discovery_attempts": 1}}),
            (progressed, {"operation_performed": True, "budget_usage": {"part_discovery_attempts": 1}}),
            (complete, {"operation_performed": True, "budget_usage": {"part_discovery_attempts": 1}}),
        ],
        context=ctx,
    )
    assert ctx.stop_category == COMPLETE_REVIEWABLE
    assert ctx.progress_event_count >= 2
    assert ctx.action_history[1]["progress"]["measurable_progress"] is False
    assert ctx.action_history[2]["progress"]["measurable_progress"] is True
    assert ctx.consecutive_no_progress_actions == 0


def test_provider_failure_can_retry_and_succeed():
    initial = _unresolved_part_design()
    complete = _complete_design()
    _, _, ctx, calls = _converge(
        initial,
        [
            (initial, {
                "operation_performed": True,
                "budget_usage": {"part_discovery_attempts": 1},
                "provider_failures": [{"operation": "search_candidates", "error_type": "TimeoutError", "error": "timeout"}],
            }),
            (complete, {
                "operation_performed": True,
                "budget_usage": {"part_discovery_attempts": 1},
                "provider_failures": [],
            }),
        ],
        context=ElectricalRealizationRecoveryContext(max_provider_failures=3, max_global_operations=6),
    )
    assert len(calls) == 2
    assert ctx.stop_category == COMPLETE_REVIEWABLE
    assert ctx.part_discovery_attempts == 2
    assert ctx.provider_failures[0]["failure_kind"] == "API_PROVIDER_UNAVAILABLE"


def test_provider_exhaustion_without_selected_identity_is_not_external_evidence_wait():
    initial = _unresolved_part_design()
    failure = {
        "operation_performed": True,
        "budget_usage": {"part_discovery_attempts": 1},
        "provider_failures": [{"operation": "search_candidates", "error_type": "TimeoutError", "error": "provider timed out"}],
    }
    _, blockers, ctx, calls = _converge(
        initial,
        [(initial, failure), (initial, failure), (initial, failure)],
        context=ElectricalRealizationRecoveryContext(max_provider_failures=2, max_global_operations=8),
    )
    assert len(calls) == 2
    assert ctx.stop_category == AUTOMATIC_RECOVERY_EXHAUSTED
    snapshot = ctx.to_dict(initial, blockers)
    assert snapshot["provider_exhaustion"]["exhausted"] is True
    assert snapshot["retry_metadata"]["retryable"] is False
    assert snapshot["retry_metadata"]["failed_stage"] == "PART_SELECTION"
    assert snapshot["retry_metadata"]["remaining_root_ids"] == ["part_resolution:part:0"]


def test_user_ambiguity_becomes_waiting_for_user_decision_without_attempt():
    design = _complete_design(revision="decision")
    design["complete_reviewable"] = False
    design["terminal_resolution_status"] = "design_decision_required"
    design["terminal_wiring_ready"] = False
    design["terminal_resolution_summary"].update({
        "resolved_endpoint_count": 0,
        "unresolved_endpoint_ids": ["uart:tx"],
        "decision_endpoint_ids": ["uart:tx"],
    })
    design["semantic_netlist_ready"] = False
    design["wiring_ready"] = False
    design["deterministic_gates"] = []
    design["findings"] = [{
        "id": "decision:uart",
        "code": "PHYSICAL_TERMINAL.DESIGN_DECISION_REQUIRED",
        "severity": "verification",
        "subject_id": "uart:tx",
    }]
    ctx = ElectricalRealizationRecoveryContext()
    ctx.record_state(design, design["findings"], action="initial", diagnostics={})
    stop = termination_for_context(design, design["findings"], ctx)
    assert stop == (WAITING_FOR_USER_DECISION, "genuine_engineering_decision_required")
    assert ctx.operation_count == 0


def test_repeated_unchanged_real_actions_eventually_exhaust_with_root_evidence():
    initial = _unresolved_part_design()
    step = (initial, {
        "operation_performed": True,
        "budget_usage": {"part_discovery_attempts": 1},
        "provider_failures": [],
    })
    _, blockers, ctx, calls = _converge(
        initial,
        [step, step, step, step],
        context=ElectricalRealizationRecoveryContext(
            max_global_operations=10,
            max_identical_states=2,
            max_part_discovery_attempts=10,
        ),
    )
    assert len(calls) == 3
    assert ctx.stop_category == AUTOMATIC_RECOVERY_EXHAUSTED
    snapshot = ctx.to_dict(initial, blockers)
    assert len(snapshot["actual_actions_attempted"]) == 3
    assert snapshot["remaining_actionable_root_causes"][0]["root_id"] == "part_resolution:part:0"
    assert snapshot["repeat_evidence"]["consecutive_no_progress_real_actions"] == 3
    assert snapshot["retry_metadata"]["remaining_root_ids"] == ["part_resolution:part:0"]


def test_unresolved_required_parts_with_zero_attempted_actions_can_never_be_exhausted():
    design = _unresolved_part_design()
    ctx = ElectricalRealizationRecoveryContext(max_elapsed_seconds=0.001)
    ctx.started_at = time.monotonic() - 1.0
    ctx.record_state(design, design["findings"], action="initial", diagnostics={})
    stop = termination_for_context(design, design["findings"], ctx)
    assert stop is not None
    assert stop[0] == INTERNAL_REALIZATION_ERROR
    assert stop[0] != AUTOMATIC_RECOVERY_EXHAUSTED
    assert ctx.operation_count == 0
    assert any(
        item["kind"] == "INTERNAL_ORCHESTRATION_FAILED_TO_ATTEMPT_RESOLUTION"
        for item in ctx.failure_classifications
    )


def test_failure_metadata_distinguishes_candidate_document_and_provider_failures_without_stack_traces():
    no_candidate = _unresolved_part_design(revision="no-candidate")
    no_candidate["part_resolution_attempt"] = {
        "unresolved_parts": [{
            "part_id": "part:0",
            "architecture_identity": "Exact Requested Controller",
            "final_unresolved_reason": "No compatible candidate exists after deterministic compatibility filtering.",
        }]
    }
    ctx = ElectricalRealizationRecoveryContext()
    snapshot = ctx.to_dict(no_candidate, no_candidate["findings"])
    assert snapshot["unresolved_failure_classifications"] == [{
        "kind": "NO_COMPATIBLE_CANDIDATE",
        "part_id": "part:0",
        "architecture_identity": "Exact Requested Controller",
        "reason": "No compatible candidate exists after deterministic compatibility filtering.",
    }]

    document_missing = _unresolved_part_design(revision="document-missing")
    document_missing["part_resolution_attempt"] = {
        "unresolved_parts": [{
            "part_id": "part:0",
            "architecture_identity": "Vendor Module X",
            "resolution_wait_state": "WAITING_FOR_EXTERNAL_EVIDENCE",
            "final_unresolved_reason": "Manufacturer documentation is unavailable for the external terminal contract.",
        }]
    }
    snapshot = ctx.to_dict(document_missing, document_missing["findings"])
    assert snapshot["unresolved_failure_classifications"][0]["kind"] == "MANUFACTURER_DOCUMENT_UNAVAILABLE"

    provider_ctx = ElectricalRealizationRecoveryContext(max_provider_failures=1)
    provider_diagnostics = {
        "operation_performed": True,
        "budget_usage": {"part_discovery_attempts": 1},
        "provider_failures": [{
            "operation": "manufacturer_lookup",
            "error_type": "TimeoutError",
            "error": "provider timed out",
            "traceback": "SECRET INTERNAL STACK",
            "credential": "do-not-expose",
        }],
    }
    provider_ctx.record_action(
        "resolve_primary_parts",
        performed=True,
        diagnostics=provider_diagnostics,
    )
    provider_ctx.record_state(
        no_candidate,
        no_candidate["findings"],
        action="resolve_primary_parts",
        diagnostics=provider_diagnostics,
        before_metrics=realization_progress_metrics(no_candidate, no_candidate["findings"]),
    )
    stop = termination_for_context(no_candidate, no_candidate["findings"], provider_ctx)
    assert stop == (
        AUTOMATIC_RECOVERY_EXHAUSTED,
        "provider_failures_exhausted_without_external_wait_eligibility",
    )
    provider_snapshot = provider_ctx.to_dict(no_candidate, no_candidate["findings"])
    assert provider_snapshot["provider_failures"][0]["failure_kind"] == "API_PROVIDER_UNAVAILABLE"
    assert "traceback" not in provider_snapshot["provider_failures"][0]
    assert "credential" not in provider_snapshot["provider_failures"][0]


def test_recovery_context_exposes_one_shared_monotonic_deadline():
    ctx = ElectricalRealizationRecoveryContext(max_elapsed_seconds=0.08)
    assert 0.0 < ctx.remaining_seconds <= 0.08
    deadline = ctx.deadline_monotonic
    time.sleep(0.02)
    assert ctx.deadline_monotonic == deadline
    assert 0.0 <= ctx.remaining_seconds < 0.08
    time.sleep(0.07)
    assert ctx.deadline_exceeded is True
    assert ctx.remaining_seconds == 0.0


def test_provider_failures_are_scoped_per_component_instead_of_globally_exhausting():
    initial = _unresolved_part_design(resolved=0, total=3, revision="scoped0")
    complete = _complete_design(revision="scoped1")
    first_failures = {
        "operation_performed": True,
        "budget_usage": {"part_discovery_attempts": 1},
        "provider_failures": [
            {"operation": "manufacturer_lookup", "component_id": "part:0", "error_type": "TimeoutError", "error": "timeout"},
            {"operation": "manufacturer_lookup", "component_id": "part:1", "error_type": "HTTPError", "error": "403"},
            {"operation": "manufacturer_lookup", "component_id": "part:2", "error_type": "TimeoutError", "error": "timeout"},
        ],
    }
    _, _, ctx, calls = _converge(
        initial,
        [
            (initial, first_failures),
            (complete, {
                "operation_performed": True,
                "budget_usage": {"part_discovery_attempts": 1},
                "provider_failures": [],
            }),
        ],
        context=ElectricalRealizationRecoveryContext(max_provider_failures=2, max_global_operations=6),
    )
    # The legacy global counter would stop after the first action because there
    # are three failures total. None of the individual components exhausted its
    # own two-attempt provider budget, so automatic recovery must continue.
    assert len(calls) == 2
    assert ctx.stop_category == COMPLETE_REVIEWABLE


def test_bounded_action_timeout_is_not_classified_as_internal_orchestration_failure():
    design = _unresolved_part_design(resolved=0, total=1, revision="timeout")
    context = ElectricalRealizationRecoveryContext(max_iterations=4, max_elapsed_seconds=30)
    before = realization_progress_metrics(design, design.get("findings", []))
    context.record_action(
        "resolve_evidence",
        performed=True,
        diagnostics={"operation_performed": True},
    )
    context.record_state(
        design,
        design.get("findings", []),
        action="resolve_evidence",
        diagnostics={
            "operation_performed": True,
            "action_timeout": {
                "operation": "resolve_evidence",
                "error_type": "TimeoutError",
                "message": "Electrical Realization action deadline exceeded during evidence resolution.",
            },
        },
        before_metrics=before,
    )
    stop = termination_for_context(design, design.get("findings", []), context)
    # One bounded action timeout must not terminate a larger recovery envelope.
    # The scheduler can rotate to another target; repeated-scope/provider/phase/global
    # exhaustion remain bounded terminal conditions.
    assert stop is None
    assert context.failure_classifications[-1]["kind"] == "BOUNDED_ACTION_TIMEOUT"



def test_timeout_diagnostics_preserve_scheduler_scope_without_worker_locals():
    diagnostics = build_realization_action_timeout_diagnostics(
        "resolve_evidence",
        {
            "component_ids": ["part:2", "part:1", "part:2", ""],
            "interface_ids": ["if:uart", "if:uart", "if:i2c"],
        },
    )
    assert diagnostics["action"] == "resolve_evidence"
    assert diagnostics["action_timeout"]["error_type"] == "RealizationActionTimeout"
    assert diagnostics["bounded_exhaustion"] is True
    assert diagnostics["internal_errors"] == []
    assert diagnostics["target_component_ids"] == ["part:2", "part:1"]
    assert diagnostics["target_interface_ids"] == ["if:uart", "if:i2c"]

def test_part_resolution_defaults_to_single_component_checkpoint(monkeypatch):
    monkeypatch.delenv("SCHEMATIC_PART_RESOLUTION_BATCH_SIZE", raising=False)
    design = _unresolved_part_design(resolved=0, total=3, revision="default-batch")
    item = next_realization_work_item(design, None, design["findings"])
    assert item["action"] == "resolve_primary_parts"
    assert len(item["component_ids"]) == 1
    assert len(item["remaining_component_ids"]) == 2


def test_timed_out_scope_is_deprioritized_without_mutating_proof_state(monkeypatch):
    monkeypatch.setenv("SCHEMATIC_PART_RESOLUTION_BATCH_SIZE", "1")
    design = _unresolved_part_design(resolved=0, total=3, revision="timeout-rotation")
    first = next_realization_work_item(design, None, design["findings"])
    assert first["component_ids"] == ["part:0"]

    context = ElectricalRealizationRecoveryContext(max_global_operations=8, max_elapsed_seconds=120)
    before = realization_progress_metrics(design, design["findings"])
    timeout_diag = build_realization_action_timeout_diagnostics("resolve_primary_parts", first)
    context.record_action("resolve_primary_parts", performed=True, diagnostics=timeout_diag)
    context.record_state(
        design,
        design["findings"],
        action="resolve_primary_parts",
        diagnostics=timeout_diag,
        before_metrics=before,
    )

    second = next_realization_work_item(design, context, design["findings"])
    assert second["action"] == "resolve_primary_parts"
    assert second["component_ids"] == ["part:1"]


def test_part_resolution_work_items_are_small_and_least_attempted_first(monkeypatch):
    monkeypatch.setenv("SCHEMATIC_PART_RESOLUTION_BATCH_SIZE", "1")
    design = _unresolved_part_design(resolved=0, total=3, revision="batch")
    design["selected_parts"] = [
        {
            "component_id": "part:0",
            "resolution_diagnostics": {"attempt_number": 3},
            "resolution_attempts": {"candidate_discovery": 2},
        },
        {
            "component_id": "part:1",
            "resolution_diagnostics": {"attempt_number": 1},
            "resolution_attempts": {"candidate_discovery": 1},
        },
        {
            "component_id": "part:2",
            "resolution_diagnostics": {"attempt_number": 2},
            "resolution_attempts": {"candidate_discovery": 1},
        },
    ]

    item = next_realization_work_item(design, None, design["findings"])
    assert item["action"] == "resolve_primary_parts"
    assert item["component_ids"] == ["part:1"]


def test_selection_and_evidence_lanes_round_robin_after_bounded_attempt(monkeypatch):
    monkeypatch.setenv("SCHEMATIC_PART_RESOLUTION_BATCH_SIZE", "1")
    design = _unresolved_part_design(resolved=0, total=3, revision="lane-fairness")
    design["part_resolution_summary"].update({
        "unresolved_component_ids": ["part:0"],
        "evidence_incomplete_component_ids": ["part:1", "part:2"],
        "schematic_evidence_incomplete_component_ids": ["part:1", "part:2"],
    })
    design["selected_parts"] = [
        {"component_id": "part:0", "resolution_diagnostics": {"attempt_number": 0}},
        {"component_id": "part:1", "resolution_diagnostics": {"attempt_number": 0}},
        {"component_id": "part:2", "resolution_diagnostics": {"attempt_number": 0}},
    ]

    context = ElectricalRealizationRecoveryContext(max_global_operations=12, max_elapsed_seconds=120)
    first = next_realization_work_item(design, context, design["findings"])
    assert first["action"] == "resolve_evidence"
    assert first["component_ids"] == ["part:1"]

    before = realization_progress_metrics(design, design["findings"])
    timeout_diag = build_realization_action_timeout_diagnostics("resolve_evidence", first)
    context.record_action("resolve_evidence", performed=True, diagnostics=timeout_diag)
    context.record_state(
        design,
        design["findings"],
        action="resolve_evidence",
        diagnostics=timeout_diag,
        before_metrics=before,
    )

    # A second untouched evidence component must not keep a large evidence lane
    # ahead of an untouched product-selection lane for the whole request.
    second = next_realization_work_item(design, context, design["findings"])
    assert second["action"] == "resolve_primary_parts"
    assert second["component_ids"] == ["part:0"]


def test_distinct_timed_out_scopes_do_not_trigger_global_three_action_stall(monkeypatch):
    monkeypatch.setenv("SCHEMATIC_PART_RESOLUTION_BATCH_SIZE", "1")
    design = _unresolved_part_design(resolved=0, total=4, revision="three-timeouts")
    design["part_resolution_summary"].update({
        "unresolved_component_ids": [],
        "evidence_incomplete_component_ids": ["part:0", "part:1", "part:2", "part:3"],
        "schematic_evidence_incomplete_component_ids": ["part:0", "part:1", "part:2", "part:3"],
    })
    design["findings"] = []
    design["selected_parts"] = [
        {
            "component_id": f"part:{index}",
            "mpn": f"P{index}",
            "selected_exact_identity": {"manufacturer": "Vendor", "mpn": f"P{index}"},
            "part_resolution_state": "IDENTITY_SELECTED",
            "resolution_diagnostics": {"attempt_number": 0},
        }
        for index in range(4)
    ]

    context = ElectricalRealizationRecoveryContext(
        max_global_operations=20,
        max_elapsed_seconds=600,
        max_identical_states=2,
    )
    for expected in ["part:0", "part:1", "part:2"]:
        item = next_realization_work_item(design, context, design["findings"])
        assert item["action"] == "resolve_evidence"
        assert item["component_ids"] == [expected]
        before = realization_progress_metrics(design, design["findings"])
        timeout_diag = build_realization_action_timeout_diagnostics("resolve_evidence", item)
        context.record_action("resolve_evidence", performed=True, diagnostics=timeout_diag)
        context.record_state(
            design,
            design["findings"],
            action="resolve_evidence",
            diagnostics=timeout_diag,
            before_metrics=before,
        )

    # This reproduces the Aug-22 failure: operations=3 with an unchanged revision
    # must rotate to part:3, not become INTERNAL_REALIZATION_ERROR merely because
    # normalized blocker representatives are temporarily empty.
    assert context.consecutive_no_progress_actions >= 3
    assert termination_for_context(design, design["findings"], context) is None
    next_item = next_realization_work_item(design, context, design["findings"])
    assert next_item["component_ids"] == ["part:3"]


def test_unresolved_part_ledger_never_becomes_internal_missing_root_after_real_actions():
    design = _unresolved_part_design(resolved=0, total=1, revision="ledger-root")
    design["findings"] = []
    context = ElectricalRealizationRecoveryContext(
        max_global_operations=3,
        max_elapsed_seconds=600,
        max_identical_states=1,
    )
    item = next_realization_work_item(design, context, design["findings"])
    before = realization_progress_metrics(design, design["findings"])
    timeout_diag = build_realization_action_timeout_diagnostics(item["action"], item)
    for _ in range(2):
        context.record_action(item["action"], performed=True, diagnostics=timeout_diag)
        context.record_state(
            design,
            design["findings"],
            action=item["action"],
            diagnostics=timeout_diag,
            before_metrics=before,
        )

    stop = termination_for_context(design, design["findings"], context)
    assert stop is not None
    assert stop[0] != INTERNAL_REALIZATION_ERROR


def test_empty_unresolved_lists_fall_back_to_readiness_instead_of_internal_error(monkeypatch):
    """Real runtime can lose the latest scoped part summary when a worker times out.

    Required-but-not-schematic-ready components still remain authoritative roots;
    an explicitly empty summary projection must not be interpreted as zero roots.
    """
    monkeypatch.setenv("SCHEMATIC_PART_RESOLUTION_BATCH_SIZE", "1")
    design = _unresolved_part_design(resolved=0, total=3, revision="stale-summary")
    design["findings"] = []
    design["parts_ready"] = False
    design["schematic_parts_ready"] = False
    design["part_resolution_summary"].update({
        "unresolved_component_ids": [],
        "evidence_incomplete_component_ids": [],
        "schematic_evidence_incomplete_component_ids": [],
    })

    context = ElectricalRealizationRecoveryContext(
        max_global_operations=10,
        max_elapsed_seconds=600,
        max_identical_states=1,
    )
    before = realization_progress_metrics(design, design["findings"])
    for component_id in ("part:0", "part:1"):
        item = {
            "action": "resolve_evidence",
            "stage": "PART_EVIDENCE",
            "component_ids": [component_id],
        }
        diag = build_realization_action_timeout_diagnostics("resolve_evidence", item)
        context.record_action("resolve_evidence", performed=True, diagnostics=diag)
        context.record_state(
            design,
            design["findings"],
            action="resolve_evidence",
            diagnostics=diag,
            before_metrics=before,
        )

    stop = termination_for_context(design, design["findings"], context)
    assert stop is None or stop[0] != INTERNAL_REALIZATION_ERROR


def test_empty_revision_requires_bootstrap_instead_of_unscoped_network_action():
    stages = realization_stage_snapshot({})
    selection = next(item for item in stages if item["stage"] == "PART_SELECTION")
    assert selection["status"] != "complete"
    item = next_realization_work_item({})
    assert item["action"] == "initialize_electrical_revision"
    assert not item.get("component_ids")
    assert item["stage"] == "PART_SELECTION"


def test_global_operation_budget_preempts_pending_provider_retry():
    design = _unresolved_part_design(resolved=0, total=1, revision="global-hard-cap")
    context = ElectricalRealizationRecoveryContext(
        max_global_operations=2,
        max_elapsed_seconds=600,
        max_provider_failures=10,
    )
    context.provider_failures.append({
        "operation": "manufacturer_lookup",
        "component_id": "part:0",
        "error_type": "TimeoutError",
        "error": "retryable timeout",
    })
    before = realization_progress_metrics(design, design["findings"])
    diag = {"operation_performed": True, "budget_usage": {"part_discovery_attempts": 1}}
    for _ in range(2):
        context.record_action("resolve_primary_parts", performed=True, diagnostics=diag)
        context.record_state(
            design,
            design["findings"],
            action="resolve_primary_parts",
            diagnostics=diag,
            before_metrics=before,
        )

    assert context.operation_count == 2
    stop = termination_for_context(design, design["findings"], context)
    assert stop is not None
    assert stop[0] == AUTOMATIC_RECOVERY_EXHAUSTED
    assert "global_operation_budget_exhausted" in stop[1]
    assert next_realization_work_item(design, context, design["findings"])["action"] == "recovery_budget_exhausted"


def test_reported_action_budget_usage_is_hard_clamped_to_limit():
    context = ElectricalRealizationRecoveryContext(
        max_global_operations=10,
        max_terminal_resolution_attempts=2,
    )
    context.record_action(
        "hydrate_physical_terminals",
        performed=True,
        diagnostics={
            "operation_performed": True,
            "budget_usage": {"terminal_resolution_attempts": 10},
        },
    )
    assert context.terminal_resolution_attempts == 2
    assert context.action_budget_available("hydrate_physical_terminals") is False
    assert context.budget_overflow_events[-1]["kind"] == "ACTION_BUDGET_USAGE_CLAMPED"


def test_deterministic_no_progress_is_memoized_by_input_signature(monkeypatch):
    import electrical_design.recovery as recovery_module

    design = _complete_design(revision="memoized-input")
    design["complete_reviewable"] = False
    design["wiring_ready"] = False
    design["deterministic_gates"] = []
    terminal_item = {
        "action": "hydrate_physical_terminals",
        "stage": "PHYSICAL_TERMINALS",
        "component_ids": ["part:0"],
    }
    support_item = {
        "action": "synthesize_support_circuits",
        "stage": "SUPPORT_SYNTHESIS",
        "component_ids": ["part:0"],
    }
    monkeypatch.setattr(
        recovery_module,
        "progressive_realization_work_queue",
        lambda *_args, **_kwargs: [deepcopy(terminal_item), deepcopy(support_item)],
    )
    context = ElectricalRealizationRecoveryContext(max_global_operations=10, max_elapsed_seconds=600)
    before = realization_progress_metrics(design, [])

    first = next_realization_work_item(design, context, [])
    assert first["action"] == "hydrate_physical_terminals"
    sig1 = first["input_signature"]
    diag1 = {
        "operation_performed": True,
        "target_component_ids": ["part:0"],
        "input_signature": sig1,
    }
    context.record_action(first["action"], performed=True, diagnostics=diag1)
    context.record_state(design, [], action=first["action"], diagnostics=diag1, before_metrics=before)

    second = next_realization_work_item(design, context, [])
    assert second["action"] == "synthesize_support_circuits"
    sig2 = second["input_signature"]
    diag2 = {
        "operation_performed": True,
        "target_component_ids": ["part:0"],
        "input_signature": sig2,
    }
    context.record_action(second["action"], performed=True, diagnostics=diag2)
    context.record_state(design, [], action=second["action"], diagnostics=diag2, before_metrics=before)

    stalled = next_realization_work_item(design, context, [])
    assert stalled["action"] == "deterministic_input_stalled"

    # A real upstream engineering-state change produces a new signature and
    # unlocks the deterministic lane again.
    changed = deepcopy(design)
    changed["selected_parts"][0]["part_resolution_state"] = "INTERFACE_VERIFIED"
    unlocked = next_realization_work_item(changed, context, [])
    assert unlocked["action"] == "hydrate_physical_terminals"
    assert unlocked["input_signature"] != sig1
