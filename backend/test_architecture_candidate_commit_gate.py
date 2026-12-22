from architecture.release_contract import (
    apply_candidate_release_contract,
    candidate_is_committable,
    mark_architecture_committed,
)


def _graph(blockers=None, verification=None):
    return {
        "architecture": {
            "title": "Candidate",
            "architecture_revision": 7,
            "components": [
                {"id": "source", "label": "Source"},
                {"id": "load", "label": "Load"},
            ],
            "connections": [
                {"id": "source_to_load", "from": "source", "to": "load"},
            ],
            "structural_blockers": blockers or [],
            "verification_items": verification or [],
            "system_model": {
                "components": [{"id": "source"}, {"id": "load"}],
                "projection_metadata": {"downstream_generation_allowed": True},
            },
        }
    }


def test_structurally_blocked_graph_is_preserved_as_candidate_not_committed():
    result = apply_candidate_release_contract(
        _graph([
            {
                "issue_id": "ANALOG.MISSING_SIGNAL:soil",
                "rule_id": "ANALOG.MISSING_SIGNAL",
                "severity": "structural_blocker",
                "subject_id": "soil",
                "message": "The soil sensor has no path to an ADC input.",
                "repairability": "constrained_llm",
            }
        ]),
        base_revision=5,
        generation_attempts=[
            {
                "tier": "deterministic_closure",
                "status": "fixed_point_blocked",
                "before_blockers": 1,
                "after_blockers": 1,
                "reason": "The graph stopped changing.",
            }
        ],
    )
    architecture = result["architecture"]
    assert architecture["components"]
    assert architecture["lifecycle_state"] == "working_architecture"
    assert architecture["commit_allowed"] is False
    assert architecture["downstream_generation_allowed"] is False
    assert architecture["active_revision_replacement_allowed"] is True
    assert architecture["base_architecture_revision"] == 5
    assert architecture["candidate_preservation_policy"]["working_architecture_visible"] is True
    assert architecture["system_model"]["projection_metadata"]["downstream_generation_allowed"] is False
    assert architecture["system_model"]["projection_metadata"]["architecture_lifecycle_state"] == "working_architecture"
    assert architecture["resolution_ledger"][0]["rule_id"] == "ANALOG.MISSING_SIGNAL"
    assert architecture["resolution_ledger"][0]["attempts"]
    assert candidate_is_committable(architecture) is False


def test_zero_structural_blocker_graph_can_commit_with_verification_pending():
    result = apply_candidate_release_contract(
        _graph([], [{"rule_id": "ANALOG.RANGE_UNKNOWN", "severity": "verification"}]),
        base_revision=7,
    )
    architecture = result["architecture"]
    assert architecture["lifecycle_state"] == "buildable_unverified"
    assert architecture["commit_allowed"] is True
    assert architecture["downstream_generation_allowed"] is True
    assert architecture["active_revision_replacement_allowed"] is True
    assert architecture["structural_blocker_count"] == 0
    assert architecture["resolution_ledger"] == []
    assert candidate_is_committable(architecture) is True
    assert architecture["system_model"]["projection_metadata"]["architecture_lifecycle_state"] == "buildable_unverified"

    committed = mark_architecture_committed(
        architecture,
        revision=8,
        committed_at="2026-08-02T00:00:00Z",
    )
    assert committed["lifecycle_state"] == "committed_architecture"
    assert committed["architecture_revision"] == 8
    assert committed["committed_at"] == "2026-08-02T00:00:00Z"
    assert committed["system_model"]["projection_metadata"]["downstream_generation_allowed"] is True
    assert committed["system_model"]["projection_metadata"]["architecture_lifecycle_state"] == "committed_architecture"


def test_fatal_generation_shell_never_becomes_committable():
    result = apply_candidate_release_contract({
        "failure_type": "generation_failed",
        "architecture": {
            "components": [{"id": "placeholder"}],
            "connections": [],
            "structural_blockers": [],
        },
    })
    assert result["commit_allowed"] is False
    assert result["architecture"]["lifecycle_state"] == "working_architecture"


def test_blocked_candidate_cannot_be_promoted_to_committed_revision():
    result = apply_candidate_release_contract(
        _graph([{"rule_id": "POWER.MISSING_RETURN", "message": "Return path is absent."}]),
    )
    try:
        mark_architecture_committed(result["architecture"])
    except ValueError as error:
        assert "structural blockers" in str(error)
    else:
        raise AssertionError("blocked candidate was incorrectly promoted")
