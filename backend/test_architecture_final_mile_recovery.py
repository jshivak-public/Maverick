from copy import deepcopy

from architecture import service
from architecture.repair_guard import (
    AUTOMATED_REPAIR_EXHAUSTED,
    AUTOMATED_REPAIR_IN_PROGRESS,
    CANONICAL_READY,
    WAITING_FOR_EXTERNAL_EVIDENCE,
    WAITING_FOR_USER_DECISION,
    RecoveryContext,
)
from architecture.release_contract import apply_candidate_release_contract


def _blocker(code, strategy, subject="target"):
    return {
        "issue_id": f"{code}:{subject}",
        "rule_id": code,
        "severity": "structural_blocker",
        "blocking": True,
        "repair_strategy": strategy,
        "repairability": strategy,
        "subject_id": subject,
        "message": f"{code} remains on {subject}.",
    }


def _candidate(state, blockers, *, revision=7):
    return {
        "mode": "architecture",
        "architecture": {
            "title": f"Candidate {state}",
            "state": state,
            "graph_hash": state,
            "architecture_revision": revision,
            "base_architecture_revision": revision,
            "materials": [{"id": "battery", "name": "Battery", "quantity": 1}],
            "components": [
                {
                    "id": "battery",
                    "label": "Battery",
                    "role": "power_source",
                    "component_type": "battery",
                    "interfaces": [{"id": "vbat", "type": "power", "direction": "output", "voltage_v": 12.0}],
                },
                {"id": "controller", "label": "Controller", "role": "controller"},
                {"id": "target", "label": "Target", "role": "sensor"},
            ],
            "connections": [
                {"id": "power", "from": "battery", "to": "controller", "wire_kind": "power"},
                {"id": "signal", "from": "controller", "to": "target", "wire_kind": "data"},
            ],
            "workflow_steps": [],
            "validation_requirements": [],
            "verification_items": [],
            "structural_blockers": deepcopy(blockers),
        },
    }


def _context(**overrides):
    values = {
        "max_model_calls": 8,
        "max_regenerations": 6,
        "max_deterministic_iterations": 8,
        "max_auditor_invocations": 1,
    }
    values.update(overrides)
    return RecoveryContext(**values)


def _install_closure_stubs(monkeypatch, *, deterministic_transform=None, authoritative_validate=None):
    monkeypatch.setattr(service, "normalize_architecture_response", lambda value: deepcopy(value))

    def gate(value, _messages=None, **_kwargs):
        copied = deepcopy(value)
        if authoritative_validate is not None:
            blockers = authoritative_validate(copied)
            copied["architecture"]["structural_blockers"] = deepcopy(blockers)
            return copied, deepcopy(blockers)
        return copied, deepcopy((copied.get("architecture") or {}).get("structural_blockers") or [])

    monkeypatch.setattr(service, "validate_and_gate_architecture", gate)
    monkeypatch.setattr(service, "_candidate_closure_graph_hash", lambda value: str((value.get("architecture") or {}).get("graph_hash") or ""))

    def deterministic(value, _messages, *, progress=None, max_cycles=None, snapshot_callback=None, initial_issues=None, initial_already_gated=False):
        working = deepcopy(value)
        before = working["architecture"].get("state")
        if deterministic_transform is not None:
            working = deterministic_transform(working)
        after = working["architecture"].get("state")
        blockers = deepcopy(working["architecture"].get("structural_blockers") or [])
        changed = before != after
        if changed and snapshot_callback:
            snapshot_callback(deepcopy(working), deepcopy(blockers), "deterministic_closure_1")
        return working, blockers, [{
            "tier": "deterministic_closure",
            "cycle": 1 if changed else 0,
            "status": "clear" if not blockers else ("repaired" if changed else "fixed_point_blocked"),
            "after_blockers": len(blockers),
        }]

    monkeypatch.setattr(service, "run_architecture_closure_cycles", deterministic)


def test_one_deterministic_blocker_repairs_automatically_without_manual_retry(monkeypatch):
    blocker = _blocker("POWER.MISSING_RETURN", "deterministic")
    calls = []
    events = []

    def transform(value):
        if value["architecture"]["state"] == "initial":
            value["architecture"]["state"] = "deterministically_closed"
            value["architecture"]["graph_hash"] = "deterministically_closed"
            value["architecture"]["structural_blockers"] = []
        return value

    _install_closure_stubs(monkeypatch, deterministic_transform=transform)
    result, issues, _history, context = service.close_architecture_candidate(
        _candidate("initial", [blocker]),
        [{"role": "user", "content": "Build it."}],
        recovery_context=_context(),
        progress=lambda message, **metadata: events.append((message, metadata.get("status"))),
        constrained_patch=lambda *_args, **_kwargs: calls.append("constrained"),
        subsystem_regeneration=lambda *_args, **_kwargs: calls.append("topology"),
    )

    assert issues == []
    assert calls == []
    assert context.recovery_state == CANONICAL_READY
    assert result["architecture"]["recovery_state"] == CANONICAL_READY
    assert any(message == "Repairing deterministic topology" for message, _ in events)
    assert any(message == "0 design blockers — finalizing canonical release" for message, _ in events)


def test_one_constrained_blocker_executes_bounded_patch_automatically(monkeypatch):
    blocker = _blocker("DRIVER.MISSING_OUTPUT", "constrained_llm")
    _install_closure_stubs(monkeypatch)
    calls = []

    def patch(current, issues, _context):
        calls.append((current["architecture"]["state"], len(issues)))
        return _candidate("patched", [])

    result, issues, _history, context = service.close_architecture_candidate(
        _candidate("initial", [blocker]),
        [{"role": "user", "content": "Build it."}],
        recovery_context=_context(),
        constrained_patch=patch,
    )

    assert calls == [("initial", 1)]
    assert issues == []
    assert result["architecture"]["state"] == "patched"
    assert context.stop_reason == "zero_blockers"


def test_one_topology_blocker_executes_scoped_regeneration(monkeypatch):
    blocker = _blocker("TRANSPORT.INCOMPLETE_TOPOLOGY", "topology_regeneration")
    _install_closure_stubs(monkeypatch)
    calls = []

    def regenerate(current, issues, _context):
        calls.append((current["architecture"]["state"], len(issues)))
        return _candidate("subsystem_regenerated", [])

    result, issues, _history, _context_result = service.close_architecture_candidate(
        _candidate("initial", [blocker]),
        [{"role": "user", "content": "Build it."}],
        recovery_context=_context(),
        subsystem_regeneration=regenerate,
    )

    assert calls == [("initial", 1)]
    assert issues == []
    assert result["architecture"]["state"] == "subsystem_regenerated"


def test_real_user_decision_pauses_automatic_recovery(monkeypatch):
    blocker = _blocker("INTENT.UNRESOLVED_BLOCKING_DECISION", "requires_user_decision")
    blocker["message"] = "Two mutually exclusive interface standards remain valid under the locked requirements."
    _install_closure_stubs(monkeypatch)
    called = []

    result, issues, _history, context = service.close_architecture_candidate(
        _candidate("decision", [blocker]),
        [{"role": "user", "content": "Build it."}],
        recovery_context=_context(),
        constrained_patch=lambda *_args, **_kwargs: called.append(True),
        subsystem_regeneration=lambda *_args, **_kwargs: called.append(True),
    )

    assert not called
    assert len(issues) == 1
    assert result["architecture"]["state"] == "decision"
    assert context.recovery_state == WAITING_FOR_USER_DECISION



def test_external_evidence_dependency_pauses_without_spending_model_budget(monkeypatch):
    blocker = _blocker("POWER.PEAK_CAPACITY_EXCEEDED", "not_repairable")
    blocker["requires_external_evidence"] = True
    blocker["message"] = "The source peak-current rating is not available in the approved evidence set."
    _install_closure_stubs(monkeypatch)
    called = []

    result, issues, _history, context = service.close_architecture_candidate(
        _candidate("evidence", [blocker]),
        [{"role": "user", "content": "Build it."}],
        recovery_context=_context(),
        constrained_patch=lambda *_args, **_kwargs: called.append("patch"),
        subsystem_regeneration=lambda *_args, **_kwargs: called.append("topology"),
    )

    assert not called
    assert len(issues) == 1
    assert result["architecture"]["state"] == "evidence"
    assert context.recovery_state == WAITING_FOR_EXTERNAL_EVIDENCE
    assert context.total_model_calls == 0


def test_budget_exhaustion_keeps_working_graph_visible_and_canonical_locked(monkeypatch):
    blocker = _blocker("DRIVER.MISSING_OUTPUT", "constrained_llm")
    _install_closure_stubs(monkeypatch)
    candidate, issues, history, context = service.close_architecture_candidate(
        _candidate("best", [blocker], revision=11),
        [{"role": "user", "content": "Build it."}],
        recovery_context=_context(max_model_calls=0, max_regenerations=0, max_auditor_invocations=0),
    )
    working = service.architecture_zero_blocker_failure_result(
        candidate,
        issues,
        generation_attempts=history,
        stop_reason=context.stop_reason,
        base_revision=11,
    )

    architecture = working["architecture"]
    assert context.recovery_state == AUTOMATED_REPAIR_EXHAUSTED
    assert architecture["recovery_state"] == AUTOMATED_REPAIR_EXHAUSTED
    assert architecture["workspace_display_allowed"] is True
    assert architecture["canonical_revision_unchanged"] is True
    assert architecture["base_architecture_revision"] == 11
    assert architecture["commit_allowed"] is False
    assert architecture["downstream_generation_allowed"] is False
    assert "Automatic architecture repair did not converge." in working["message"]


def test_auditor_can_close_final_blocker_but_cannot_override_authoritative_validation(monkeypatch):
    blocker = _blocker("DRIVER.MISSING_OUTPUT", "constrained_llm")

    def authoritative(candidate):
        # The auditor may claim clean, but the authoritative validator still
        # reproduces the blocker for this deliberately bad candidate.
        if candidate["architecture"].get("state") == "auditor_claimed_clean":
            return [deepcopy(blocker)]
        return deepcopy(candidate["architecture"].get("structural_blockers") or [])

    _install_closure_stubs(monkeypatch, authoritative_validate=authoritative)
    auditor_calls = []

    def auditor(_current, _issues, _context):
        auditor_calls.append(True)
        false_clean = _candidate("auditor_claimed_clean", [])
        false_clean["architecture"].update({"commit_allowed": True, "downstream_generation_allowed": True})
        return false_clean

    result, issues, _history, context = service.close_architecture_candidate(
        _candidate("initial", [blocker]),
        [{"role": "user", "content": "Build it."}],
        recovery_context=_context(max_model_calls=0, max_regenerations=0),
        auditor_repair=auditor,
    )

    assert auditor_calls == [True]
    assert issues
    assert result["architecture"]["state"] == "initial"  # best valid working graph retained
    assert context.recovery_state == AUTOMATED_REPAIR_EXHAUSTED


def test_auditor_closing_final_blocker_reenters_validator_and_releases(monkeypatch):
    blocker = _blocker("DRIVER.MISSING_OUTPUT", "constrained_llm")
    _install_closure_stubs(monkeypatch)
    calls = []

    def auditor(_current, _issues, _context):
        calls.append(True)
        return _candidate("auditor_closed", [])

    candidate, issues, _history, context = service.close_architecture_candidate(
        _candidate("initial", [blocker]),
        [{"role": "user", "content": "Build it."}],
        recovery_context=_context(max_model_calls=0, max_regenerations=0),
        auditor_repair=auditor,
    )
    released = apply_candidate_release_contract(candidate, base_revision=7)

    assert calls == [True]
    assert issues == []
    assert context.recovery_state == CANONICAL_READY
    assert released["architecture"]["commit_allowed"] is True
    assert released["architecture"]["downstream_generation_allowed"] is True
    assert released["architecture"]["recovery_state"] == CANONICAL_READY


def test_streaming_working_candidate_exposes_automatic_repair_state_and_stays_locked():
    blocker = _blocker("DRIVER.MISSING_OUTPUT", "constrained_llm")
    streamed = service.mark_streaming_candidate_unreleased(_candidate("streaming", [blocker]))
    architecture = streamed["architecture"]

    assert architecture["recovery_state"] == AUTOMATED_REPAIR_IN_PROGRESS
    assert architecture["automatic_repair_in_progress"] is True
    assert architecture["commit_allowed"] is False
    assert architecture["downstream_generation_allowed"] is False
