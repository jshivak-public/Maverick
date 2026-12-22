from copy import deepcopy

from architecture import service


def _candidate(blockers):
    return {
        "mode": "architecture",
        "architecture": {
            "title": "Generated candidate",
            "materials": [{"id": "source", "name": "Source", "quantity": 1}],
            "components": [
                {"id": "source", "label": "Source"},
                {"id": "load", "label": "Load"},
            ],
            "connections": [{"id": "edge", "from": "source", "to": "load"}],
            "workflow_steps": [],
            "validation_requirements": [],
            "structural_blockers": deepcopy(blockers),
            "verification_items": [],
        },
    }


def _stub_generation(monkeypatch, final_candidate):
    parsed = _candidate([])
    # These tests exercise the shared candidate/commit lifecycle around a
    # controlled model-authored fixture.  Keep the compiler-first path out of
    # this harness so a broad prompt cannot substitute an unrelated compiled
    # topology for the fixture under test.
    monkeypatch.setattr(service, "ENABLE_ARCHITECTURE_PATTERN_COMPILER", False)
    monkeypatch.setattr(service, "USE_PLANNING_PASS", False)
    monkeypatch.setattr(
        service,
        "plan_architecture_requirements",
        lambda *_args, **_kwargs: {
            "contract_id": "test_contract",
            "scope_summary": "Controlled fixture",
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
    monkeypatch.setattr(service, "MAX_READY_REPAIR_ATTEMPTS", 3)
    monkeypatch.setattr(service, "generate_architecture_candidate_text", lambda *args, **kwargs: "{}")
    monkeypatch.setattr(service, "parse_architecture_json_or_retry", lambda *args, **kwargs: deepcopy(parsed))
    monkeypatch.setattr(service, "salvage_architecture_schema", lambda value: value)
    monkeypatch.setattr(service, "validate_raw_architecture_schema", lambda value: [])
    monkeypatch.setattr(service, "normalize_architecture_response", lambda value: deepcopy(value))
    # This harness isolates the candidate/commit lifecycle from canonical
    # projection coverage. Canonical release handoff is exercised separately
    # by test_generation_canonical_release_handoff.py.
    monkeypatch.setattr(
        service,
        "finalize_generated_architecture_canonical_authority",
        lambda value, *_args, **_kwargs: deepcopy(value),
    )
    monkeypatch.setattr(service, "collect_architecture_issues", lambda *args, **kwargs: [])
    monkeypatch.setattr(service, "collect_authoritative_architecture_issues", lambda result, issues, messages: issues)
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
    monkeypatch.setattr(service, "run_architecture_closure_cycles", lambda *args, **kwargs: (
        deepcopy(final_candidate),
        [],
        [{"tier": "deterministic_closure", "status": "clear" if not final_candidate["architecture"].get("structural_blockers") else "fixed_point_blocked"}],
    ))


def test_clean_first_pass_still_crosses_shared_commit_contract(monkeypatch):
    final_candidate = _candidate([])
    _stub_generation(monkeypatch, final_candidate)
    result = service.ask_llm_for_architecture(
        [{"role": "user", "content": "Generate a system."}],
        {},
        current_architecture={"architecture_revision": 11},
    )
    architecture = result["architecture"]
    assert architecture["commit_allowed"] is True
    assert architecture["lifecycle_state"] == "buildable_unverified"
    assert architecture["base_architecture_revision"] == 11
    assert result["design_status"] == "buildable_unverified"


def test_blocked_first_pass_fails_final_release_and_never_commits(monkeypatch):
    blockers = [{
        "issue_id": "POWER.MISSING_RETURN:load",
        "rule_id": "POWER.MISSING_RETURN",
        "severity": "structural_blocker",
        "blocking": True,
        "subject_id": "load",
        "message": "The load has no represented return path.",
    }]
    final_candidate = _candidate(blockers)
    _stub_generation(monkeypatch, final_candidate)
    result = service.ask_llm_for_architecture(
        [{"role": "user", "content": "Generate a system."}],
        {},
        current_architecture={"architecture_revision": 11},
    )
    architecture = result["architecture"]
    assert architecture["commit_allowed"] is False
    assert architecture["lifecycle_state"] == "working_architecture"
    assert architecture["design_status"] == "needs_structural_fix"
    assert architecture["downstream_generation_allowed"] is False
    assert architecture["workspace_display_allowed"] is True
    assert architecture["active_revision_replacement_allowed"] is False
    assert [item["id"] for item in architecture["components"]] == ["source", "load"]
    assert architecture["failed_blockers"][0]["rule_id"] == "POWER.MISSING_RETURN"
    assert result["design_status"] == "working_architecture"
    assert result["failure_type"] == "repair_exhausted"


def test_full_recovery_passes_complete_locked_context_to_generation(monkeypatch):
    current = {
        "architecture_revision": 7,
        "title": "Soil controller",
        "summary": "A diagnostic candidate that must remain isolated.",
        "planning_contract": {
            "user_prompt": "Build a soil monitoring controller.",
            "requirements": [{"id": "req_runtime", "description": "Operate continuously."}],
        },
        "requirements": [{"id": "req_voltage", "description": "Use 3.3 V sensor logic."}],
        "components": [
            {"id": "soil_sensor_unique_token", "label": "Soil sensor"},
            {"id": "controller", "label": "Controller"},
        ],
        "connections": [{"id": "wrong_feed", "from": "rail_5v", "to": "soil_sensor_unique_token"}],
    }
    blockers = [{
        "rule_id": "POWER.INCOMPATIBLE_DOMAIN",
        "subject_id": "soil_sensor_unique_token",
        "message": "5 V is connected to a 3.3 V-only input.",
    }]
    attempts = [{"tier": "deterministic", "status": "rejected", "reason": "ambiguous rail"}]
    captured = {}

    def fake_generation(messages, canvas, progress=None, recovery_context=None, current_architecture=None):
        captured.update({
            "messages": deepcopy(messages),
            "canvas": deepcopy(canvas),
            "recovery_context": deepcopy(recovery_context),
            "current_architecture": deepcopy(current_architecture),
        })
        return {"mode": "architecture", "architecture": {"commit_allowed": False}}

    monkeypatch.setattr(service, "ask_llm_for_architecture", fake_generation)
    service.recover_architecture_from_locked_contract(
        current,
        blockers,
        failed_attempts=attempts,
    )

    context = captured["recovery_context"]
    assert context["current_architecture"] == current
    assert context["planning_contract"] == current["planning_contract"]
    assert context["requirements"] == current["requirements"]
    assert context["blockers"] == blockers
    assert context["failed_attempts"] == attempts
    assert captured["canvas"]["nodes"] == current["components"]
    assert captured["canvas"]["edges"] == current["connections"]
    assert "Build a soil monitoring controller" in captured["messages"][0]["content"]


def test_recovery_prompt_contains_current_graph_blockers_and_failed_attempts(monkeypatch):
    monkeypatch.setattr(service, "MAX_RECOVERY_ARCHITECTURE_CHARS", 80000)
    suffix = service._architecture_recovery_prompt_suffix({
        "current_architecture": {
            "components": [{"id": "soil_sensor_unique_token"}],
            "connections": [{"id": "wrong_feed_unique_token"}],
        },
        "planning_contract": {"requirements": [{"id": "locked_req_unique_token"}]},
        "requirements": [{"id": "explicit_req_unique_token"}],
        "blockers": [{"rule_id": "POWER.UNIQUE_DOMAIN_BLOCKER"}],
        "failed_attempts": [{"reason": "unique_failed_attempt_token"}],
    })

    assert "soil_sensor_unique_token" in suffix
    assert "wrong_feed_unique_token" in suffix
    assert "locked_req_unique_token" in suffix
    assert "explicit_req_unique_token" in suffix
    assert "POWER.UNIQUE_DOMAIN_BLOCKER" in suffix
    assert "unique_failed_attempt_token" in suffix
    assert "Return a complete replacement architecture" in suffix


def test_closure_handled_quality_defects_do_not_trigger_full_regeneration(monkeypatch):
    result = _candidate([])
    blocker = {
        "rule_id": "POWER.MISSING_RETURN",
        "severity": "structural_blocker",
        "blocking": True,
        "repairability": "constrained_llm",
        "subject_id": "load",
        "message": "The load has no represented return path.",
    }

    def fake_gate(candidate, issues, messages=None):
        gated = deepcopy(candidate)
        gated["architecture"]["structural_blockers"] = [deepcopy(blocker)]
        return gated

    monkeypatch.setattr(service, "apply_design_gate", fake_gate)
    monkeypatch.setattr(service, "evaluate_candidate_quality", lambda *args, **kwargs: {
        "complete": False,
        "retry_recommended": True,
        "generation_retry_recommended": True,
        "release_allowed": False,
        "disposition": "reject",
        "score": 24,
        "failures": [{
            "code": "QUALITY.DRIVER_OUTPUT_MISSING",
            "message": "Driver output path is incomplete.",
        }],
        "warnings": [],
        "retryable_validation_issues": [],
        "metrics": {},
    })

    report = service.evaluate_quality_with_final_gate_preview(
        result,
        [blocker],
        [{"role": "user", "content": "Build a controller and load."}],
    )

    assert report["generation_retry_recommended"] is False
    assert report["closure_first"] is True
    assert report["release_allowed"] is False


def test_generation_streams_initial_and_deterministic_closure_snapshots(monkeypatch):
    final_candidate = _candidate([{
        "rule_id": "POWER.MISSING_RETURN",
        "severity": "structural_blocker",
        "blocking": True,
        "subject_id": "load",
        "message": "The load has no represented return path.",
    }])
    _stub_generation(monkeypatch, final_candidate)
    monkeypatch.setattr(service, "apply_design_gate", lambda result, issues, messages=None: deepcopy(result))

    def fake_closure(
        result,
        messages,
        *,
        progress=None,
        max_cycles=None,
        snapshot_callback=None,
        initial_issues=None,
        initial_already_gated=False,
    ):
        closed = deepcopy(final_candidate)
        if snapshot_callback:
            snapshot_callback(closed, closed["architecture"]["structural_blockers"], "deterministic_closure_1")
        return closed, closed["architecture"]["structural_blockers"], [{
            "tier": "deterministic_closure",
            "cycle": 1,
            "status": "fixed_point_blocked",
        }]

    monkeypatch.setattr(service, "run_architecture_closure_cycles", fake_closure)
    snapshots = []
    result = service.ask_llm_for_architecture(
        [{"role": "user", "content": "Generate a system."}],
        {},
        candidate_callback=lambda snapshot, stage=None: snapshots.append((stage, deepcopy(snapshot))),
    )

    stages = [stage for stage, _snapshot in snapshots]
    assert stages[0] == "initial_candidate"
    assert "deterministic_closure_1" in stages
    assert snapshots[0][1]["architecture"]["workspace_display_allowed"] is True
    assert result["architecture"]["lifecycle_state"] == "working_architecture"
    assert result["architecture"]["workspace_display_allowed"] is True
    assert result["architecture"]["downstream_generation_allowed"] is False
    assert [item["id"] for item in result["architecture"]["components"]] == ["source", "load"]


def test_noop_constrained_patch_escalates_to_subsystem_regeneration(monkeypatch):
    blocker = {
        "rule_id": "INTERFACE.INCOMPATIBLE_ENDPOINTS",
        "repair_strategy": "constrained_llm",
        "severity": "structural_blocker",
        "blocking": True,
        "subject_id": "load",
        "message": "A bounded local connection is missing.",
    }
    blocked_candidate = _candidate([blocker])
    clean_candidate = _candidate([])
    _stub_generation(monkeypatch, blocked_candidate)

    closure_calls = {"count": 0}

    def closure(result, messages, **kwargs):
        closure_calls["count"] += 1
        incoming = deepcopy(result)
        if closure_calls["count"] > 1 and not (incoming.get("architecture") or {}).get("structural_blockers"):
            return incoming, [], [{"tier": "deterministic_closure", "status": "clear"}]
        candidate = deepcopy(blocked_candidate)
        return candidate, deepcopy(candidate["architecture"]["structural_blockers"]), [
            {"tier": "deterministic_closure", "status": "fixed_point_blocked"}
        ]

    def gate(candidate, messages):
        copied = deepcopy(candidate)
        return copied, deepcopy((copied.get("architecture") or {}).get("structural_blockers") or [])

    calls = {"patch": 0, "topology": 0}

    def no_op_patch(**kwargs):
        calls["patch"] += 1
        return deepcopy(kwargs["result"])

    def regenerate(**kwargs):
        calls["topology"] += 1
        return deepcopy(clean_candidate)

    monkeypatch.setattr(service, "run_architecture_closure_cycles", closure)
    monkeypatch.setattr(service, "validate_and_gate_architecture", gate)
    monkeypatch.setattr(service, "repair_architecture_with_patch", no_op_patch)
    monkeypatch.setattr(service, "regenerate_model_authored_topology", regenerate)
    monkeypatch.setattr(service, "ARCHITECTURE_SYNTHESIS_MODE", "reference_constrained")
    monkeypatch.setattr(service, "ARCHITECTURE_REFERENCE_RETRY_MAX_ATTEMPTS", 0)

    result = service.ask_llm_for_architecture(
        [{"role": "user", "content": "Generate a system."}],
        {},
    )

    assert calls == {"patch": 1, "topology": 1}
    history = result["architecture"].get("repair_guard_history") or []
    assert [item["tier"] for item in history[:2]] == [
        "constrained_llm",
        "topology_regeneration",
    ]
    assert history[0]["next_tier"] == "topology_regeneration"
    assert result["architecture"]["commit_allowed"] is True
