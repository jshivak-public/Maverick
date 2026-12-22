"""Regressions for the architecture candidate/commit quality policy."""

from architecture.quality_gate import evaluate_candidate_quality


def _candidate():
    return {
        "mode": "architecture",
        "architecture": {
            "materials": [{"id": "controller"}],
            "components": [
                {"id": "controller", "type": "Controller", "requirement_ids": ["controller"]},
                {"id": "load", "type": "Actuator", "requirement_ids": ["load"]},
            ],
            "connections": [
                {"id": "signal", "from": "controller", "to": "load", "wire_kind": "signal"},
            ],
            "workflow_steps": [{"order": 1, "title": "Build", "connections_to_make": ["signal"]}],
        },
    }


def test_contract_drift_without_structural_blockers_is_buildable_unverified():
    contract = {
        "contract_id": "soft-release",
        "requirements": [
            {"id": "controller", "description": "controller", "minimum_quantity": 1},
            {"id": "load", "description": "load", "minimum_quantity": 1},
            {"id": "charger", "description": "external charger", "minimum_quantity": 1},
        ],
        "relationships": [],
    }
    report = evaluate_candidate_quality(_candidate(), model_contract=contract)
    assert report["complete"] is False
    assert report["retry_recommended"] is True
    assert report["generation_retry_recommended"] is False
    assert report["release_allowed"] is True
    assert report["disposition"] == "buildable_unverified"


def test_empty_candidate_still_requests_generation_retry_and_is_not_released():
    report = evaluate_candidate_quality({"architecture": {}})
    assert report["generation_retry_recommended"] is True
    assert report["release_allowed"] is False
    assert report["disposition"] == "reject"


def test_connectionless_multicomponent_candidate_retries_but_can_still_be_shown_after_retry():
    candidate = _candidate()
    candidate["architecture"]["connections"] = []
    report = evaluate_candidate_quality(candidate)
    assert report["generation_retry_recommended"] is True
    assert report["release_allowed"] is False


def test_score_zero_or_structurally_blocked_candidate_cannot_commit():
    candidate = _candidate()
    issues = [{
        "rule_id": "POWER.MISSING_RETURN",
        "severity": "structural_blocker",
        "blocking": True,
        "message": "The load has no return path.",
    }]
    report = evaluate_candidate_quality(candidate, issues=issues)
    assert report["release_allowed"] is False
    assert report["generation_retry_recommended"] is True
    assert report["disposition"] == "blocked_candidate"


def test_power_source_capabilities_are_idempotent_across_normalization_passes():
    from architecture.capabilities import enrich_component_capabilities

    component = {
        "id": "cells",
        "label": "Transmitter battery cells",
        "type": "rechargeable_battery_cells",
        "role": "Ground-side operating energy",
        "interfaces": ["transmitter battery compartment"],
        "pins": ["positive", "negative"],
    }
    first = enrich_component_capabilities(dict(component))
    second = enrich_component_capabilities(dict(first))
    assert "provides_power" in second["capabilities"]
    assert "passive" not in second["capabilities"]


def test_explicit_positive_terminal_overrides_stale_ground_net_metadata():
    from architecture import service

    connection = {
        "label": "transmitter battery positive",
        "wire_kind": "power",
        "from_pin": "positive",
        "to_pin": "battery_positive",
        "net_id": "gnd_common",
        "wire_label": "GND_COMMON",
    }
    assert service.infer_wire_role(connection) == "source_power"


def test_repairable_structural_issue_is_held_as_blocked_candidate_for_bounded_repair():
    candidate = _candidate()
    issues = [{
        "rule_id": "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING",
        "severity": "structural_blocker",
        "blocking": True,
        "repairability": "constrained_llm",
        "message": "Required contactor flyback diode is present in the BOM but absent from the live graph.",
    }]
    report = evaluate_candidate_quality(candidate, issues=issues)
    assert report["complete"] is False
    assert report["generation_retry_recommended"] is False
    assert report["release_allowed"] is False
    assert report["disposition"] == "blocked_candidate"
    assert report["metrics"]["repairable_structural_blocker_count"] == 1
    assert report["metrics"]["hard_structural_blocker_count"] == 0
