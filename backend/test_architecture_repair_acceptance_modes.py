from copy import deepcopy

from architecture import service
from architecture.repair_guard import (
    LOCAL_PATCH,
    DETERMINISTIC_CLOSURE,
    TOPOLOGY_REPLACEMENT,
    RecoveryContext,
    assess_repair_candidate,
)


def _blocker(code, subject, *, strategy="topology_regeneration", severity="structural_blocker"):
    return {
        "rule_id": code,
        "root_cause_id": f"{code}:{subject}",
        "subject_id": subject,
        "severity": severity,
        "blocking": True,
        "repairability": strategy,
        "repair_strategy": strategy,
        "message": f"{code} on {subject}",
    }


def _revision(tag="locked"):
    return {
        "revision_id": f"project:design_intent:{tag}",
        "content_hash": f"hash-{tag}",
        "schema_version": "1.0",
        "explicit_requirements": [
            {"id": "req_control", "statement": "Provide the mandatory controller.", "required": True, "category": "safety"},
        ],
        "required_domain_roles": [
            {"id": "role_controller", "role": "controller"},
        ],
        "unresolved_decisions": [],
    }


def _component(component_id, role, *, requirement=True):
    item = {
        "id": component_id,
        "label": component_id.replace("_", " ").title(),
        "canonical_role": role,
        "role": role,
        "component_type": role,
    }
    if requirement:
        item["requirement_ids"] = ["req_control"]
    return item


def _battery():
    return {
        "id": "battery",
        "label": "12 V Battery",
        "canonical_role": "power_source",
        "role": "power_source",
        "component_type": "battery",
        "voltage": "12 V",
        "typed_interfaces": [
            {
                "id": "VBAT",
                "name": "VBAT",
                "interface_kind": "power_source",
                "direction": "output",
                "current_role": "source",
                "voltage_domain": {"nominal_v": 12.0},
            }
        ],
    }


def _candidate(state, blockers, *, include_battery=True, include_controller=True, revision=None):
    components = []
    if include_battery:
        components.append(_battery())
    if include_controller:
        components.append(_component("controller", "controller"))
    components.append(_component("load", "actuator"))
    connections = []
    ids = {item["id"] for item in components}
    if "battery" in ids and "controller" in ids:
        connections.append({"id": "power", "from": "battery", "to": "controller", "wire_kind": "power"})
    if "controller" in ids and "load" in ids:
        connections.append({"id": "control", "from": "controller", "to": "load", "wire_kind": "data"})
    elif "battery" in ids and "load" in ids:
        connections.append({"id": "fallback_edge", "from": "battery", "to": "load", "wire_kind": "power"})
    revision = deepcopy(revision or _revision())
    architecture = {
        "title": state,
        "state": state,
        "graph_hash": state,
        "synthesis_mode": "model_authored",
        "components": components,
        "connections": connections,
        "materials": [],
        "workflow_steps": [],
        "structural_blockers": deepcopy(blockers),
        "design_intent_revision": deepcopy(revision),
        "design_intent_revision_id": revision["revision_id"],
        "design_intent_content_hash": revision["content_hash"],
        "design_intent_schema_version": revision["schema_version"],
    }
    return {
        "mode": "architecture",
        "architecture": architecture,
        "design_intent_revision": deepcopy(revision),
        "design_intent_revision_id": revision["revision_id"],
        "design_intent_content_hash": revision["content_hash"],
        "design_intent_schema_version": revision["schema_version"],
    }


def _issues(prefix, count, *, strategy="topology_regeneration"):
    return [_blocker(f"TEST.{prefix}_{index}", f"node_{index}", strategy=strategy) for index in range(count)]


def test_local_patch_that_turns_one_blocker_into_two_new_roots_is_rejected():
    before_issues = [_blocker("DRIVER.MISSING_CONTROL", "load", strategy="constrained_llm")]
    after_issues = [
        _blocker("POWER.MISSING_POSITIVE", "load", strategy="deterministic"),
        _blocker("POWER.MISSING_RETURN", "load", strategy="deterministic"),
    ]
    before = _candidate("before", before_issues)
    after = _candidate("after", after_issues)

    assessment = assess_repair_candidate(
        before, before_issues, after, after_issues,
        operation_count=1,
        repair_mode=LOCAL_PATCH,
    )

    assert assessment.accepted is False
    assert assessment.reason == "repair_introduced_new_root_causes"
    assert assessment.repair_mode == LOCAL_PATCH



def test_deterministic_closure_accepts_three_to_one_even_when_root_ids_change():
    before_issues = [
        _blocker("TEST.COARSE_A", "node", strategy="deterministic"),
        _blocker("TEST.COARSE_B", "node", strategy="deterministic"),
        _blocker("TEST.COARSE_C", "node", strategy="deterministic"),
    ]
    after_issues = [
        _blocker("TEST.PRECISE_REMAINDER", "node", strategy="constrained_llm"),
    ]
    before = _candidate("before", before_issues)
    after = _candidate("after", after_issues)

    assessment = assess_repair_candidate(
        before, before_issues, after, after_issues,
        operation_count=2,
        repair_mode=DETERMINISTIC_CLOSURE,
    )

    assert assessment.accepted is True
    assert assessment.reason == "deterministic_closure_improved_candidate"
    assert assessment.before_score.structural_blocker_count == 3
    assert assessment.after_score.structural_blocker_count == 1
    assert assessment.added_root_causes


def test_deterministic_closure_still_rejects_candidate_that_loses_operating_source():
    before_issues = _issues("OLD", 3, strategy="deterministic")
    after_issues = _issues("NEW", 1, strategy="constrained_llm")
    before = _candidate("before", before_issues)
    after = _candidate("after", after_issues, include_battery=False)

    assessment = assess_repair_candidate(
        before, before_issues, after, after_issues,
        operation_count=2,
        repair_mode=DETERMINISTIC_CLOSURE,
    )

    assert assessment.accepted is False
    assert assessment.reason == "deterministic_closure_removed_operating_energy_source"

def test_topology_replacement_accepts_thirteen_to_four_with_new_root_ids():
    before_issues = _issues("OLD", 13)
    after_issues = _issues("NEW", 4)
    before = _candidate("before", before_issues)
    after = _candidate("after", after_issues)

    assessment = assess_repair_candidate(
        before, before_issues, after, after_issues,
        repair_mode=TOPOLOGY_REPLACEMENT,
    )

    assert assessment.accepted is True
    assert assessment.reason == "topology_replacement_improved_candidate_score"
    assert len(assessment.added_root_causes) == 4
    assert assessment.before_score.structural_blocker_count == 13
    assert assessment.after_score.structural_blocker_count == 4


def test_topology_replacement_four_to_three_that_loses_source_is_rejected():
    before_issues = _issues("OLD", 4)
    after_issues = _issues("NEW", 3)
    before = _candidate("before", before_issues)
    after = _candidate("after", after_issues, include_battery=False)

    assessment = assess_repair_candidate(
        before, before_issues, after, after_issues,
        repair_mode=TOPOLOGY_REPLACEMENT,
    )

    assert assessment.accepted is False
    assert assessment.reason == "replacement_removed_operating_energy_source"


def test_topology_replacement_four_to_two_that_loses_mandatory_controller_is_rejected():
    before_issues = _issues("OLD", 4)
    after_issues = _issues("NEW", 2)
    before = _candidate("before", before_issues)
    after = _candidate("after", after_issues, include_controller=False)

    assessment = assess_repair_candidate(
        before, before_issues, after, after_issues,
        repair_mode=TOPOLOGY_REPLACEMENT,
    )

    assert assessment.accepted is False
    assert assessment.reason == "replacement_lost_mandatory_role"


def _install_closure_stubs(monkeypatch):
    monkeypatch.setattr(service, "normalize_architecture_response", lambda value: deepcopy(value))

    observed_revisions = []

    def validate(value, _messages=None, **_kwargs):
        architecture = value.get("architecture") or {}
        observed_revisions.append((
            value.get("design_intent_revision_id"),
            architecture.get("design_intent_revision_id"),
        ))
        return deepcopy(value), deepcopy(architecture.get("structural_blockers") or [])

    monkeypatch.setattr(service, "validate_and_gate_architecture", validate)
    monkeypatch.setattr(service, "_candidate_closure_graph_hash", lambda value: str((value.get("architecture") or {}).get("graph_hash") or ""))

    def deterministic(value, _messages, **_kwargs):
        copy = deepcopy(value)
        blockers = deepcopy((copy.get("architecture") or {}).get("structural_blockers") or [])
        return copy, blockers, [{"tier": "deterministic_closure", "cycle": 0, "status": "fixed_point_blocked" if blockers else "clear"}]

    monkeypatch.setattr(service, "run_architecture_closure_cycles", deterministic)
    return observed_revisions


def test_topology_replacement_four_to_zero_is_accepted_and_reaches_release_state(monkeypatch):
    before_issues = [
        _blocker("TRANSPORT.INCOMPLETE_TOPOLOGY", f"bus_{index}", strategy="topology_regeneration")
        for index in range(4)
    ]
    _install_closure_stubs(monkeypatch)

    def regenerate(_current, _issues, _context):
        return _candidate("closed", [])

    result, issues, history, context = service.close_architecture_candidate(
        _candidate("before", before_issues),
        [{"role": "user", "content": "Build it."}],
        recovery_context=RecoveryContext(max_model_calls=4, max_regenerations=4, max_deterministic_iterations=4),
        subsystem_regeneration=regenerate,
        initial_issues=before_issues,
        initial_already_gated=True,
    )

    assert issues == []
    assert result["architecture"]["state"] == "closed"
    assert context.stop_reason == "zero_blockers"
    replacement_record = next(item for item in history if item.get("tier") == "topology_regeneration")
    assert replacement_record["accepted"] is True
    assert replacement_record["repair_mode"] == TOPOLOGY_REPLACEMENT


def test_recovery_context_retains_best_candidate_when_later_regeneration_is_worse():
    context = RecoveryContext()
    a = _candidate("A", _issues("A", 13))
    b = _candidate("B", _issues("B", 4))
    c = _candidate("C", _issues("C", 6))

    assert context.remember_best(a, a["architecture"]["structural_blockers"]) is True
    assert context.remember_best(b, b["architecture"]["structural_blockers"]) is True
    assert context.remember_best(c, c["architecture"]["structural_blockers"]) is False
    assert context.best_candidate["architecture"]["state"] == "B"
    assert context.best_score.structural_blocker_count == 4


def test_replacement_candidates_remain_bound_to_original_locked_design_intent(monkeypatch):
    locked = _revision("original")
    rogue = _revision("rogue")
    blocker = _blocker("TRANSPORT.INCOMPLETE_TOPOLOGY", "bus", strategy="topology_regeneration")
    observed = _install_closure_stubs(monkeypatch)

    def regenerate(_current, _issues, _context):
        return _candidate("replacement", [], revision=rogue)

    result, issues, _history, context = service.close_architecture_candidate(
        _candidate("before", [blocker], revision=locked),
        [{"role": "user", "content": "Build it."}],
        recovery_context=RecoveryContext(max_model_calls=4, max_regenerations=4, max_deterministic_iterations=4),
        subsystem_regeneration=regenerate,
        initial_issues=[blocker],
        initial_already_gated=True,
    )

    assert issues == []
    assert context.stop_reason == "zero_blockers"
    assert result["design_intent_revision_id"] == locked["revision_id"]
    assert result["architecture"]["design_intent_revision_id"] == locked["revision_id"]
    assert result["design_intent_revision"]["content_hash"] == locked["content_hash"]
    assert all(pair == (locked["revision_id"], locked["revision_id"]) for pair in observed)
