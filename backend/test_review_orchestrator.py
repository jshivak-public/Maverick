from __future__ import annotations

from copy import deepcopy

import review_orchestrator as orchestrator
from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
from architecture_test_fixtures.motifs import compile_archetype
from architecture_test_fixtures.mutations import compile_mutation
from main import app


def _spec_with(**criteria):
    return next(spec for spec in ARCHETYPE_SPECS if all(getattr(spec, key) == value for key, value in criteria.items()))


def _canonical_i2c():
    return compile_archetype(_spec_with(name="I2C sensor hub"))


def _missing_sda():
    return compile_mutation(_spec_with(mutation="missing_sda")).architecture


def test_independent_reviewer_pass_releases_architecture(monkeypatch):
    calls = []

    def reviewer(**kwargs):
        calls.append(kwargs)
        return {
            "verdict": "pass",
            "summary": "No design blocker remains.",
            "remaining_advisories": [{"code": "BUILD.TEST", "message": "Measure current after assembly."}],
        }

    monkeypatch.setattr(orchestrator, "_fresh_review_call", reviewer)
    result = orchestrator.orchestrate_architecture_review(
        _canonical_i2c(),
        user_requirements="Build a small I2C sensor hub.",
        max_cycles=3,
    )

    assert result["approved"] is True
    assert result["status"] == "approved"
    assert result["verdict"] == "pass"
    assert len(calls) == 1
    assert result["architecture"]["review_release_status"] == "approved"
    assert result["architecture"]["review_orchestrator"]["zero_memory_reviewer"] is True
    assert result["cycles"][0]["reviewer_context_id"].startswith("fresh_arch_")


def test_safe_patch_releases_after_authoritative_recheck_without_a_second_model_call(monkeypatch):
    contexts = []
    revisions = []

    def reviewer(**kwargs):
        contexts.append(kwargs["reviewer_context_id"])
        revisions.append(kwargs["artifact"].get("architecture_revision"))
        if len(contexts) == 1:
            operation_id = kwargs["audit"]["selected_safe_operation_ids"][0]
            return {
                "verdict": "safe_patch",
                "summary": "Connect the missing SDA conductor.",
                "operation_ids": [operation_id],
                "blocking_issues": [{"issue_id": "I2C.MISSING_SDA:sensor", "rule_id": "I2C.MISSING_SDA", "subject_id": "sensor", "message": "SDA is missing."}],
            }
        return {"verdict": "pass", "summary": "The repaired revision is structurally complete."}

    monkeypatch.setattr(orchestrator, "_fresh_review_call", reviewer)
    result = orchestrator.orchestrate_architecture_review(
        _missing_sda(),
        user_requirements="Build an I2C sensor hub.",
        design_revision=7,
        max_cycles=4,
    )

    assert result["approved"] is True
    assert result["design_revision"] == 8
    assert len(contexts) == 1
    assert revisions == [7]
    assert result["cycles"][0]["operations"][0]["committed"] is True
    assert result["cycles"][0]["verdict"] == "pass"
    assert result["cycles"][0]["stopping_reason"] == "authoritative_validation_clear_after_safe_patch"
    assert not any(issue.get("rule_id") == "I2C.MISSING_SDA" for issue in result["remaining_issues"])


def test_single_cycle_safe_patch_releases_when_authoritative_blockers_clear(monkeypatch):
    def audit(current, **_kwargs):
        fixed = bool(current.get("review_test_fixed"))
        return {
            "architecture": deepcopy(current),
            "validation_counts": {
                "structural_blockers": 0 if fixed else 1,
                "verification_items": 0,
                "build_time_tests": 0,
                "advisories": 0,
                "informational": 0,
            },
            "issues": [] if fixed else [{
                "issue_id": "TEST.MISSING_PATH:controller",
                "rule_id": "TEST.MISSING_PATH",
                "severity": "structural_blockers",
                "blocking": True,
                "subject_id": "controller",
                "message": "A required path is missing.",
            }],
            "operations": [] if fixed else [{
                "operation_id": "repair_test_path",
                "operation": "update_component_property",
                "issue_category": "automatically_repairable",
                "approval_required": False,
                "issue_id": "TEST.MISSING_PATH:controller",
            }],
            "selected_safe_operation_ids": [] if fixed else ["repair_test_path"],
            "design_fingerprint": "fixed" if fixed else "open",
        }

    def execute(current, operation, **_kwargs):
        repaired = deepcopy(current)
        repaired["review_test_fixed"] = True
        return {
            "committed": True,
            "architecture": repaired,
            "design_revision_before": 11,
            "design_revision_after": 12,
            "comparison": {},
            "diff": [{"field": "review_test_fixed", "after": True}],
        }

    def reviewer(**kwargs):
        operation_id = kwargs["audit"]["selected_safe_operation_ids"][0]
        return {
            "verdict": "safe_patch",
            "summary": "Apply the bounded SDA repair.",
            "operation_ids": [operation_id],
            "blocking_issues": [{
                "issue_id": "TEST.MISSING_PATH:controller",
                "rule_id": "TEST.MISSING_PATH",
                "subject_id": "controller",
                "message": "A required path is missing.",
            }],
        }

    monkeypatch.setattr(orchestrator.architecture_auditor, "audit_architecture", audit)
    monkeypatch.setattr(orchestrator.architecture_auditor, "execute_operation", execute)
    monkeypatch.setattr(orchestrator, "_fresh_review_call", reviewer)
    result = orchestrator.orchestrate_architecture_review(
        {"architecture_revision": 11, "components": [{"id": "controller"}], "connections": []},
        user_requirements="Connect the required controller path.",
        design_revision=11,
        max_cycles=1,
    )

    assert result["approved"] is True
    assert result["status"] == "approved"
    assert result["verdict"] == "pass"
    assert result["cycles"][0]["stopping_reason"] == "authoritative_validation_clear_after_safe_patch"
    assert result["validation_counts"]["structural_blockers"] == 0


def test_reviewer_cannot_promote_seventeen_verification_items_to_blockers(monkeypatch):
    reviewer_blockers = [
        {
            "issue_id": f"REVIEW.VERIFICATION_{index + 1}:controller",
            "rule_id": f"REVIEW.VERIFICATION_{index + 1}",
            "subject_id": "controller",
            "message": message,
        }
        for index, message in enumerate([
            "Exact motor current rating needs a vendor datasheet.",
            "Battery runtime reserve is unverified.",
            "The total budget needs supplier quotes.",
            "Stopping distance requires a physical test.",
            "Thermal margin must be validated.",
            "Encoder connector pinout needs evidence.",
            "Motor driver peak current needs verification.",
            "Chassis strength requires an acceptance test.",
            "Payload retention needs physical validation.",
            "Wheel traction remains unverified.",
            "Ramp performance needs a runtime test.",
            "Threshold crossing needs a physical test.",
            "Camera lighting performance needs validation.",
            "Wi-Fi coverage needs route commissioning evidence.",
            "The exact emergency-stop part is not selected.",
            "Supplier pricing is not yet proven.",
            "Current sizing requires measured load data.",
        ])
    ]
    monkeypatch.setattr(orchestrator, "_fresh_review_call", lambda **_: {
        "verdict": "architecture_change_required",
        "summary": "Seventeen verification obligations remain.",
        "blocking_issues": reviewer_blockers,
    })

    result = orchestrator.orchestrate_architecture_review(
        _canonical_i2c(),
        user_requirements="Build a small I2C sensor hub.",
        max_cycles=1,
    )

    assert result["approved"] is True
    assert result["status"] == "approved"
    assert result["verdict"] == "pass"
    assert result["cycles"][0]["blocking_issues"] == []
    assert len(result["cycles"][0]["remaining_advisories"]) == 17


def test_fundamental_change_stops_for_user_approval(monkeypatch):
    architecture = _missing_sda()

    monkeypatch.setattr(orchestrator, "_fresh_review_call", lambda **_: {
        "verdict": "architecture_change_required",
        "summary": "The selected controller cannot support the required bus topology.",
        "blocking_issues": [{
            "issue_id": "I2C.MISSING_SDA:endpoint",
            "rule_id": "I2C.MISSING_SDA",
            "subject_id": "endpoint",
            "message": "The source architecture must change.",
        }],
        "proposal": {
            "title": "Replace the controller",
            "summary": "Use a controller with the required interface.",
            "cost_effect": "+$12",
            "affected_artifacts": ["architecture", "schematic", "software_workspace"],
        },
    })
    monkeypatch.setattr(orchestrator.architecture_auditor, "propose_architecture_redesign_options", lambda *args, **kwargs: {
        "message": "One bounded redesign is available.",
        "options": [{
            "id": "replace_controller",
            "label": "Replace controller",
            "summary": "Select a compatible controller.",
            "operation": {
                "operation_id": "replace_controller_1",
                "operation": "architecture_patch",
                "reason": "Replace the incompatible controller.",
                "rule_ids": ["I2C.MISSING_SDA"],
                "evidence_ids": [],
                "expected_design_revision": 1,
                "confidence": 0.9,
                "approval_required": True,
                "expected_result": {"rule_removed": "I2C.MISSING_SDA"},
                "issue_id": "I2C.MISSING_SDA:endpoint",
                "issue_category": "requires_user_decision",
                "operations": [{"operation": "update_component_property", "component_id": "controller", "property": "description", "value": "Compatible controller"}],
            },
            "preview": {"effective": True},
        }],
        "unresolved_questions": [],
    })

    result = orchestrator.orchestrate_architecture_review(
        architecture,
        user_requirements="Build an I2C sensor hub.",
        max_cycles=3,
    )

    assert result["approved"] is False
    assert result["status"] == "awaiting_user_approval"
    decision = result["pending_decision"]
    assert decision["requires_user_approval"] is True
    assert decision["options"][0]["operation"]["proposal_source"] == "review_orchestrator"
    assert decision["options"][0]["operation"]["review_run_id"] == result["review_run_id"]
    assert result["architecture"]["review_release_status"] == "awaiting_user_approval"


def test_http_endpoint_registers_review_and_returns_fresh_run(monkeypatch):
    monkeypatch.setattr(orchestrator, "_fresh_review_call", lambda **_: {
        "verdict": "pass",
        "summary": "Independent review passed.",
    })
    response = app.test_client().post("/api/review/orchestrate", json={
        "artifact_type": "architecture",
        "architecture": _canonical_i2c(),
        "user_requirements": "Build an I2C sensor hub.",
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["approved"] is True
    assert body["review_run_id"].startswith("review_arch_")

    read = app.test_client().get(f"/api/review/runs/{body['review_run_id']}")
    assert read.status_code == 200
    assert read.get_json()["review_run_id"] == body["review_run_id"]


def test_schematic_review_passes_with_fresh_context(monkeypatch):
    state = {
        "schematicRevision": 2,
        "architectureSourceRevision": 1,
        "schematicParts": [],
        "traces": [],
    }
    monkeypatch.setattr(orchestrator.schematic_auditor, "_audit", lambda *args, **kwargs: {
        "validation_counts": {"structural_blockers": 0, "verification_items": 1, "advisories": 0},
        "issues": [],
        "operations": [],
        "schematic_fingerprint": "schematic-fingerprint",
        "validation": {"counts": {"structural_blockers": 0}},
    })
    seen = []
    monkeypatch.setattr(orchestrator, "_fresh_review_call", lambda **kwargs: seen.append(kwargs["reviewer_context_id"]) or {
        "verdict": "pass",
        "summary": "The schematic is complete; one build-time check remains.",
    })

    result = orchestrator.orchestrate_schematic_review(
        state,
        architecture={"architecture_revision": 1, "components": []},
        user_requirements="Create the circuit.",
    )
    assert result["approved"] is True
    assert result["schematic_state"]["reviewOrchestrator"]["fresh_context_per_cycle"] is True
    assert seen[0].startswith("fresh_schematic_")


def test_schematic_reviewer_can_apply_novel_bounded_raw_operation(monkeypatch):
    state = {
        "schematicRevision": 1,
        "architectureSourceRevision": 3,
        "schematicParts": [],
        "traces": [{"id": "trace_1", "netId": "N1", "label": "old", "points": []}],
    }

    def audit(current, revision, architecture_revision, source_graph):
        fixed = bool(current.get("review_test_fixed"))
        return {
            "validation_counts": {
                "structural_blockers": 0 if fixed else 1,
                "verification_items": 0,
                "advisories": 0,
            },
            "issues": [] if fixed else [{
                "issue_id": "SCHEMATIC.NET_LABEL:trace_1",
                "rule_id": "SCHEMATIC.NET_LABEL",
                "severity": "structural_blockers",
                "category": "automatically_repairable",
                "subject_id": "trace_1",
                "message": "The net label must be corrected.",
            }],
            "operations": [],
            "schematic_fingerprint": f"schematic-{revision}-{'fixed' if fixed else 'open'}",
            "validation": {"counts": {"structural_blockers": 0 if fixed else 1}},
        }

    contexts = []

    def reviewer(**kwargs):
        contexts.append(kwargs["reviewer_context_id"])
        if len(contexts) == 1:
            return {
                "verdict": "safe_patch",
                "summary": "Correct the existing net label without changing architecture.",
                "blocking_issues": [{
                    "issue_id": "SCHEMATIC.NET_LABEL:trace_1",
                    "rule_id": "SCHEMATIC.NET_LABEL",
                    "subject_id": "trace_1",
                    "message": "The net label must be corrected.",
                }],
                "raw_operations": [{
                    "operation": "update_net_label",
                    "net_id": "N1",
                    "label": "VBAT",
                }],
            }
        return {"verdict": "pass", "summary": "The corrected schematic is complete."}

    def execute(current, operation, revision, architecture_revision, source_graph, user_approved=False):
        assert operation["operation"] == "update_net_label"
        assert operation["expected_schematic_revision"] == revision
        assert operation["architecture_source_revision"] == architecture_revision
        assert operation["approval_required"] is False
        updated = deepcopy(current)
        updated["review_test_fixed"] = True
        updated["schematicRevision"] = revision + 1
        return {
            "committed": True,
            "status": "committed",
            "reason": "Applied bounded reviewer patch.",
            "schematic_revision_before": revision,
            "schematic_revision_after": revision + 1,
            "schematic_state": updated,
            "diff": {"schematic_changed": True},
        }

    monkeypatch.setattr(orchestrator.schematic_auditor, "_audit", audit)
    monkeypatch.setattr(orchestrator.schematic_auditor, "_execute_operation", execute)
    monkeypatch.setattr(orchestrator, "_fresh_review_call", reviewer)

    result = orchestrator.orchestrate_schematic_review(
        state,
        architecture={"architecture_revision": 3, "components": []},
        user_requirements="Create a complete circuit.",
        max_cycles=3,
    )

    assert result["approved"] is True
    assert result["schematic_revision"] == 2
    assert len(contexts) == 1
    assert result["cycles"][0]["operations"][0]["committed"] is True
    assert result["cycles"][0]["stopping_reason"] == "safe_patch_cleared_authoritative_blockers"


def test_schematic_reviewer_cannot_replace_route_blockers_with_stale_compiler_claims(monkeypatch):
    state = {
        "schematicRevision": 1,
        "architectureSourceRevision": 4,
        "schematicParts": [],
        "traces": [{"id": "trace_gnd", "netId": "GND_COMMON", "points": [{"pinId": "a"}, {"pinId": "b"}]}],
    }

    def audit(current, revision, architecture_revision, source_graph):
        fixed = bool(current.get("route_fixed"))
        route_operation = {
            "operation_id": "reroute_gnd_common",
            "operation": "reroute_net",
            "reason": "Repair the current dangling ground route.",
            "rule_ids": ["SCHEMATIC.ROUTE_DANGLING"],
            "evidence_ids": [],
            "expected_schematic_revision": revision,
            "architecture_source_revision": architecture_revision,
            "confidence": 0.99,
            "approval_required": False,
            "expected_result": {"rule_removed": "SCHEMATIC.ROUTE_DANGLING:GND_COMMON"},
            "issue_id": "SCHEMATIC.ROUTE_DANGLING:GND_COMMON",
            "issue_category": "automatically_repairable",
            "trace_index": 0,
            "net_id": "GND_COMMON",
        }
        issue = {
            "issue_id": "SCHEMATIC.ROUTE_DANGLING:GND_COMMON",
            "rule_id": "SCHEMATIC.ROUTE_DANGLING",
            "severity": "structural_blockers",
            "category": "automatically_repairable",
            "blocking": True,
            "subject_id": "GND_COMMON",
            "message": "The current ground route is dangling.",
            "proposed_operations": [route_operation],
            "proposed_operation_ids": ["reroute_gnd_common"],
        }
        return {
            "validation_counts": {
                "structural_blockers": 0 if fixed else 1,
                "verification_items": 0,
                "advisories": 0,
            },
            "issues": [] if fixed else [issue],
            "remaining_issues": [] if fixed else [issue],
            "operations": [] if fixed else [route_operation],
            "schematic_fingerprint": f"route-{'fixed' if fixed else 'open'}-{revision}",
            "validation": {"counts": {"structural_blockers": 0 if fixed else 1}},
        }

    reviewer_calls = []

    def reviewer(**kwargs):
        reviewer_calls.append(kwargs)
        if len(reviewer_calls) == 1:
            return {
                "verdict": "architecture_change_required",
                "summary": "Stale compiler concerns were mistaken for current layout blockers.",
                "blocking_issues": [
                    {
                        "issue_id": "review.NET_DOMAIN_SHORT:arch_c20",
                        "rule_id": "review.NET_DOMAIN_SHORT",
                        "subject_id": "arch_c20",
                        "message": "A historical compiler net-domain claim.",
                    },
                    {
                        "issue_id": "review.ENCODER_CONDITIONING_BYPASS:c48",
                        "rule_id": "review.ENCODER_CONDITIONING_BYPASS",
                        "subject_id": "c48",
                        "message": "A historical encoder compiler claim.",
                    },
                    {
                        "issue_id": "review.DRIVE_SIDE_ROUTING:c44",
                        "rule_id": "review.DRIVE_SIDE_ROUTING",
                        "subject_id": "c44",
                        "message": "A historical drive-side compiler claim.",
                    },
                ],
            }
        return {"verdict": "pass", "summary": "The current routed schematic is clear."}

    def execute(current, operation, revision, architecture_revision, source_graph, user_approved=False):
        assert operation["operation_id"] == "reroute_gnd_common"
        updated = deepcopy(current)
        updated["route_fixed"] = True
        updated["schematicRevision"] = revision + 1
        return {
            "committed": True,
            "status": "committed",
            "reason": "Rerouted current net.",
            "schematic_revision_before": revision,
            "schematic_revision_after": revision + 1,
            "schematic_state": updated,
            "diff": [{"net_id": "GND_COMMON", "rerouted": True}],
        }

    monkeypatch.setattr(orchestrator.schematic_auditor, "_audit", audit)
    monkeypatch.setattr(orchestrator.schematic_auditor, "_execute_operation", execute)
    monkeypatch.setattr(orchestrator, "_fresh_review_call", reviewer)

    result = orchestrator.orchestrate_schematic_review(
        state,
        architecture={"architecture_revision": 4, "components": [], "connections": []},
        user_requirements="Generate a complete routed schematic.",
        max_cycles=1,
    )

    assert len(reviewer_calls) == 1
    assert result["approved"] is True
    assert result["status"] == "approved"
    assert result["validation_counts"]["structural_blockers"] == 0
    assert result["remaining_issues"] == []
    assert result["reviewer_blockers"] == []
    assert result["cycles"][0]["verdict"] == "safe_patch"
    assert result["cycles"][0]["blocking_issues"] == []
    assert result["cycles"][0]["operations"][0]["committed"] is True
