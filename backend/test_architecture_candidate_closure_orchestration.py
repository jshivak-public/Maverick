from copy import deepcopy

from architecture import service
from architecture.repair_guard import RecoveryContext


def _blocker(code, strategy, subject):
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


def _candidate(state, blockers):
    return {
        "mode": "architecture",
        "architecture": {
            "title": f"Candidate {state}",
            "state": state,
            "graph_hash": state,
            "materials": [{"id": "battery", "name": "Battery", "quantity": 1}],
            "components": [
                {
                    "id": "battery",
                    "label": "Battery",
                    "role": "power_source",
                    "component_type": "battery",
                    "interfaces": [{"id": "vbat", "type": "power", "direction": "output", "voltage_v": 12.0}],
                },
                {"id": "controller", "label": "Controller"},
                {"id": "load", "label": "Load"},
            ],
            "connections": [
                {"id": "power", "from": "battery", "to": "controller", "wire_kind": "power"},
                {"id": "signal", "from": "controller", "to": "load", "wire_kind": "data"},
            ],
            "workflow_steps": [],
            "validation_requirements": [],
            "verification_items": [],
            "structural_blockers": deepcopy(blockers),
        },
    }


def _install_unit_closure_stubs(monkeypatch, deterministic_transform=None):
    monkeypatch.setattr(service, "normalize_architecture_response", lambda value: deepcopy(value))
    monkeypatch.setattr(
        service,
        "validate_and_gate_architecture",
        lambda value, _messages=None, **_kwargs: (
            deepcopy(value),
            deepcopy((value.get("architecture") or {}).get("structural_blockers") or []),
        ),
    )
    monkeypatch.setattr(
        service,
        "_candidate_closure_graph_hash",
        lambda value: str((value.get("architecture") or {}).get("graph_hash") or ""),
    )

    def fake_deterministic(
        value,
        _messages,
        *,
        progress=None,
        max_cycles=None,
        snapshot_callback=None,
        initial_issues=None,
        initial_already_gated=False,
    ):
        working = deepcopy(value)
        before_state = (working.get("architecture") or {}).get("state")
        if deterministic_transform is not None:
            working = deterministic_transform(working)
        blockers = deepcopy((working.get("architecture") or {}).get("structural_blockers") or [])
        after_state = (working.get("architecture") or {}).get("state")
        changed = after_state != before_state
        history = [{
            "tier": "deterministic_closure",
            "cycle": 1 if changed else 0,
            "status": "clear" if not blockers else ("repaired" if changed else "fixed_point_blocked"),
            "after_blockers": len(blockers),
        }]
        if changed and snapshot_callback:
            snapshot_callback(deepcopy(working), deepcopy(blockers), "deterministic_closure_1")
        return working, blockers, history

    monkeypatch.setattr(service, "run_architecture_closure_cycles", fake_deterministic)


def _context():
    return RecoveryContext(
        max_model_calls=12,
        max_regenerations=8,
        max_deterministic_iterations=12,
    )


def test_full_regeneration_reenters_start_and_deterministic_repair_then_continues(monkeypatch):
    d1 = _blocker("POWER.MISSING_RETURN", "deterministic", "controller")
    c1 = _blocker("DRIVER.MISSING_OUTPUT", "constrained_llm", "load")
    t1 = _blocker("TRANSPORT.INCOMPLETE_TOPOLOGY", "topology_regeneration", "controller")
    deterministic_seen = []

    def deterministic_transform(value):
        architecture = value["architecture"]
        deterministic_seen.append(architecture["state"])
        if architecture["state"] == "full_two":
            architecture["state"] = "full_one"
            architecture["graph_hash"] = "full_one"
            architecture["structural_blockers"] = [deepcopy(c1)]
        return value

    _install_unit_closure_stubs(monkeypatch, deterministic_transform)
    calls = []

    def constrained(current, _issues, _ctx):
        calls.append(("constrained", current["architecture"]["state"]))
        if current["architecture"]["state"] == "initial":
            raise RuntimeError("local patch cannot repair initial topology")
        return _candidate("closed", [])

    def subsystem(current, _issues, _ctx):
        calls.append(("subsystem", current["architecture"]["state"]))
        raise RuntimeError("scoped regeneration unavailable for initial graph")

    def full(_current, _issues, _ctx):
        calls.append(("full", "generated"))
        return _candidate("full_two", [d1, c1])

    result, issues, history, context = service.close_architecture_candidate(
        _candidate("initial", [d1, c1, t1]),
        [{"role": "user", "content": "Build a system."}],
        recovery_context=_context(),
        constrained_patch=constrained,
        subsystem_regeneration=subsystem,
        full_isolated_regeneration=full,
    )

    assert "full_two" in deterministic_seen
    assert ("constrained", "full_one") in calls
    assert issues == []
    assert result["architecture"]["state"] == "closed"
    assert context.stop_reason == "zero_blockers"
    assert any(item.get("tier") == "full_isolated_regeneration" for item in history)


def test_constrained_llm_executes_after_full_regeneration(monkeypatch):
    c1 = _blocker("DRIVER.MISSING_OUTPUT", "constrained_llm", "load")
    t1 = _blocker("TRANSPORT.INCOMPLETE_TOPOLOGY", "topology_regeneration", "controller")
    _install_unit_closure_stubs(monkeypatch)
    calls = []

    def constrained(current, _issues, _ctx):
        state = current["architecture"]["state"]
        calls.append(("constrained", state))
        if state == "initial":
            raise RuntimeError("initial local patch failed")
        return _candidate("closed", [])

    def subsystem(current, _issues, _ctx):
        calls.append(("subsystem", current["architecture"]["state"]))
        raise RuntimeError("subsystem retry failed")

    def full(_current, _issues, _ctx):
        calls.append(("full", "generated"))
        return _candidate("full_constrained", [c1])

    result, issues, _history, context = service.close_architecture_candidate(
        _candidate("initial", [c1, t1]),
        [{"role": "user", "content": "Build a system."}],
        recovery_context=_context(),
        constrained_patch=constrained,
        subsystem_regeneration=subsystem,
        full_isolated_regeneration=full,
    )

    assert ("full", "generated") in calls
    assert ("constrained", "full_constrained") in calls
    assert issues == []
    assert result["architecture"]["state"] == "closed"
    assert context.stop_reason == "zero_blockers"


def test_deterministic_resolver_executes_on_regenerated_candidate(monkeypatch):
    d1 = _blocker("POWER.MISSING_RETURN", "deterministic", "controller")
    t1 = _blocker("TRANSPORT.INCOMPLETE_TOPOLOGY", "topology_regeneration", "controller")
    deterministic_seen = []

    def deterministic_transform(value):
        architecture = value["architecture"]
        deterministic_seen.append(architecture["state"])
        if architecture["state"] == "subsystem_with_deterministic_root":
            architecture["state"] = "subsystem_closed"
            architecture["graph_hash"] = "subsystem_closed"
            architecture["structural_blockers"] = []
        return value

    _install_unit_closure_stubs(monkeypatch, deterministic_transform)

    def subsystem(_current, _issues, _ctx):
        return _candidate("subsystem_with_deterministic_root", [d1])

    result, issues, _history, context = service.close_architecture_candidate(
        _candidate("initial", [d1, t1]),
        [{"role": "user", "content": "Build a system."}],
        recovery_context=_context(),
        subsystem_regeneration=subsystem,
    )

    assert "subsystem_with_deterministic_root" in deterministic_seen
    assert result["architecture"]["state"] == "subsystem_closed"
    assert issues == []
    assert context.stop_reason == "zero_blockers"


def test_requires_user_decision_stops_automatic_repair(monkeypatch):
    decision = _blocker("ARCHITECTURE.USER_DECISION_REQUIRED", "requires_user_decision", "controller")
    decision["requires_user_confirmation"] = True
    _install_unit_closure_stubs(monkeypatch)
    called = []

    def should_not_run(*_args, **_kwargs):
        called.append(True)
        return _candidate("unexpected", [])

    result, issues, history, context = service.close_architecture_candidate(
        _candidate("decision", [decision]),
        [{"role": "user", "content": "Build a system."}],
        recovery_context=_context(),
        constrained_patch=should_not_run,
        subsystem_regeneration=should_not_run,
        alternate_reference_regeneration=should_not_run,
        full_isolated_regeneration=should_not_run,
    )

    assert not called
    assert len(issues) == 1
    assert result["architecture"]["state"] == "decision"
    assert context.stop_reason == "requires_user_decision"
    assert history[-1]["status"] == "paused"


def test_external_evidence_requirement_pauses_without_spending_repair_tiers(monkeypatch):
    evidence = _blocker("BOM.EXTERNAL_EVIDENCE_REQUIRED", "needs_lookup", "controller")
    evidence["requires_external_evidence"] = True
    evidence["message"] = "A manufacturer rating must be verified from external evidence before release."
    _install_unit_closure_stubs(monkeypatch)
    called = []

    def should_not_run(*_args, **_kwargs):
        called.append(True)
        return _candidate("unexpected", [])

    result, issues, history, context = service.close_architecture_candidate(
        _candidate("evidence", [evidence]),
        [{"role": "user", "content": "Build a system."}],
        recovery_context=_context(),
        constrained_patch=should_not_run,
        subsystem_regeneration=should_not_run,
        alternate_reference_regeneration=should_not_run,
        full_isolated_regeneration=should_not_run,
    )

    assert not called
    assert len(issues) == 1
    assert result["architecture"]["state"] == "evidence"
    assert context.stop_reason == "external_evidence_required"
    assert history[-1]["status"] == "paused"


def test_exact_graph_repeat_escalates_instead_of_spinning(monkeypatch):
    c1 = _blocker("DRIVER.MISSING_OUTPUT", "constrained_llm", "load")
    _install_unit_closure_stubs(monkeypatch)
    calls = []

    def constrained(current, _issues, _ctx):
        calls.append("constrained")
        return deepcopy(current)

    def subsystem(_current, _issues, _ctx):
        calls.append("subsystem")
        return _candidate("topology_closed", [])

    result, issues, history, context = service.close_architecture_candidate(
        _candidate("repeat", [c1]),
        [{"role": "user", "content": "Build a system."}],
        recovery_context=_context(),
        constrained_patch=constrained,
        subsystem_regeneration=subsystem,
    )

    assert calls == ["constrained", "subsystem"]
    assert issues == []
    assert result["architecture"]["state"] == "topology_closed"
    assert context.stop_reason == "zero_blockers"
    assert any(
        item.get("reason") == "same_root_signature_on_same_graph"
        for item in history
        if isinstance(item, dict)
    )


def _install_ask_stubs(monkeypatch, initial_candidate):
    monkeypatch.setattr(service, "ARCHITECTURE_SYNTHESIS_MODE", "model_authored")
    monkeypatch.setattr(service, "ENABLE_ARCHITECTURE_PATTERN_COMPILER", False)
    monkeypatch.setattr(service, "USE_PLANNING_PASS", False)
    monkeypatch.setattr(
        service,
        "plan_architecture_requirements",
        lambda *_args, **_kwargs: {
            "contract_id": "closure_test_contract",
            "scope_summary": "Controlled closure fixture",
            "requirements": [],
            "relationships": [],
            "constraints": [],
            "verification_targets": [],
            "open_questions": [],
        },
    )
    monkeypatch.setattr(service, "ENABLE_ARCHITECTURE_QUALITY_GATE", True)
    monkeypatch.setattr(service, "ENABLE_ARCHITECTURE_QUALITY_RETRY", False)
    monkeypatch.setattr(service, "ENABLE_VALIDATION_REPAIR", True)
    monkeypatch.setattr(service, "generate_architecture_candidate_text", lambda *args, **kwargs: "{}")
    monkeypatch.setattr(service, "parse_architecture_json_or_retry", lambda *args, **kwargs: deepcopy(initial_candidate))
    monkeypatch.setattr(service, "salvage_architecture_schema", lambda value: value)
    monkeypatch.setattr(service, "validate_raw_architecture_schema", lambda _value: [])
    monkeypatch.setattr(service, "normalize_architecture_response", lambda value: deepcopy(value))
    monkeypatch.setattr(service, "finalize_generated_architecture_canonical_authority", lambda value, *_args, **_kwargs: deepcopy(value))
    monkeypatch.setattr(service, "collect_architecture_issues", lambda *args, **kwargs: [])
    monkeypatch.setattr(service, "collect_authoritative_architecture_issues", lambda _result, issues, _messages: issues)
    monkeypatch.setattr(service, "apply_design_gate", lambda value, _issues, messages=None: deepcopy(value))
    monkeypatch.setattr(service, "evaluate_quality_with_final_gate_preview", lambda *args, **kwargs: {
        "complete": True,
        "retry_recommended": False,
        "generation_retry_recommended": False,
        "release_allowed": True,
        "disposition": "accept",
        "score": 100,
        "failures": [],
        "warnings": [],
        "metrics": {},
    })

    def identity_closure(value, _messages, **_kwargs):
        copy = deepcopy(value)
        blockers = deepcopy((copy.get("architecture") or {}).get("structural_blockers") or [])
        return copy, blockers, [{
            "tier": "deterministic_closure",
            "cycle": 0,
            "status": "not_needed" if not blockers else "fixed_point_blocked",
            "after_blockers": len(blockers),
        }]

    monkeypatch.setattr(service, "run_architecture_closure_cycles", identity_closure)


def test_second_regenerated_candidate_reaches_zero_and_commits_once(monkeypatch):
    t1 = _blocker("TRANSPORT.INCOMPLETE_TOPOLOGY", "topology_regeneration", "controller")
    t2 = _blocker("DRIVER.MISSING_CONTROL", "topology_regeneration", "load")
    initial = _candidate("initial", [t1, t2])
    _install_ask_stubs(monkeypatch, initial)
    regenerated = iter([
        _candidate("regen_one", [t1]),
        _candidate("regen_two", []),
    ])
    monkeypatch.setattr(service, "regenerate_model_authored_topology", lambda **_kwargs: deepcopy(next(regenerated)))

    real_release = service.apply_candidate_release_contract
    committed = []

    def counted_release(*args, **kwargs):
        value = real_release(*args, **kwargs)
        if (value.get("architecture") or {}).get("commit_allowed"):
            committed.append(deepcopy(value))
        return value

    monkeypatch.setattr(service, "apply_candidate_release_contract", counted_release)
    result = service.ask_llm_for_architecture(
        [{"role": "user", "content": "Generate a system."}],
        {},
        current_architecture={"architecture_revision": 9},
    )

    assert result["architecture"]["commit_allowed"] is True
    assert result["architecture"]["downstream_generation_allowed"] is True
    assert len(committed) == 1
    assert result["architecture"]["base_architecture_revision"] == 9


def test_failed_working_candidate_stays_visible_while_canonical_revision_is_unchanged(monkeypatch):
    decision = _blocker("ARCHITECTURE.USER_DECISION_REQUIRED", "requires_user_decision", "controller")
    decision["requires_user_confirmation"] = True
    initial = _candidate("decision", [decision])
    _install_ask_stubs(monkeypatch, initial)
    canonical = {
        "architecture_revision": 17,
        "components": [{"id": "canonical_old", "label": "Canonical old"}],
        "connections": [],
    }
    canonical_before = deepcopy(canonical)

    result = service.ask_llm_for_architecture(
        [{"role": "user", "content": "Generate a system."}],
        {},
        current_architecture=canonical,
    )

    architecture = result["architecture"]
    assert canonical == canonical_before
    assert architecture["workspace_display_allowed"] is True
    assert architecture["active_revision_replacement_allowed"] is False
    assert architecture["commit_allowed"] is False
    assert architecture["base_architecture_revision"] == 17
    assert architecture["candidate_preservation_policy"]["canonical_revision_not_replaced"] is True
    assert [item["id"] for item in architecture["components"]] == ["battery", "controller", "load"]
    assert result["failure_type"] == "repair_paused"
    assert result["recovery_stop_reason"] == "requires_user_decision"


def test_streamed_working_candidates_never_unlock_downstream_before_zero(monkeypatch):
    t1 = _blocker("TRANSPORT.INCOMPLETE_TOPOLOGY", "topology_regeneration", "controller")
    t2 = _blocker("DRIVER.MISSING_CONTROL", "topology_regeneration", "load")
    initial = _candidate("initial", [t1, t2])
    _install_ask_stubs(monkeypatch, initial)
    regenerated = iter([
        _candidate("regen_one", [t1]),
        _candidate("regen_two", []),
    ])
    monkeypatch.setattr(service, "regenerate_model_authored_topology", lambda **_kwargs: deepcopy(next(regenerated)))
    snapshots = []

    def capture(snapshot, **_kwargs):
        snapshots.append(deepcopy(snapshot))

    result = service.ask_llm_for_architecture(
        [{"role": "user", "content": "Generate a system."}],
        {},
        current_architecture={"architecture_revision": 4},
        candidate_callback=capture,
    )

    assert snapshots
    assert all((item.get("architecture") or {}).get("commit_allowed") is False for item in snapshots)
    assert all((item.get("architecture") or {}).get("downstream_generation_allowed") is False for item in snapshots)
    assert result["architecture"]["commit_allowed"] is True
    assert result["architecture"]["downstream_generation_allowed"] is True
