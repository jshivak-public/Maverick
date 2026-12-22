from architecture import service


def test_streamed_working_candidate_cannot_claim_downstream_release_before_final_packet():
    snapshot = {
        "mode": "architecture",
        "commit_allowed": True,
        "downstream_generation_allowed": True,
        "buildable": True,
        "architecture": {
            "components": [{"id": "controller"}, {"id": "load"}],
            "connections": [{"id": "control", "from": "controller", "to": "load"}],
            "structural_blockers": [],
            "commit_allowed": True,
            "downstream_generation_allowed": True,
            "buildable": True,
            "lifecycle_state": "buildable_unverified",
            "canonical_model": {
                "projection_metadata": {
                    "downstream_generation_allowed": True,
                    "architecture_lifecycle_state": "buildable_unverified",
                }
            },
        },
    }

    marked = service.mark_streaming_candidate_unreleased(snapshot)
    architecture = marked["architecture"]

    assert marked["downstream_generation_allowed"] is False
    assert marked["commit_allowed"] is False
    assert marked["buildable"] is False
    assert marked["lifecycle_state"] == "working_architecture"
    assert architecture["downstream_generation_allowed"] is False
    assert architecture["commit_allowed"] is False
    assert architecture["buildable"] is False
    assert architecture["repair_in_progress"] is True
    assert architecture["canonical_model"]["projection_metadata"]["downstream_generation_allowed"] is False
    assert architecture["canonical_model"]["projection_metadata"]["architecture_lifecycle_state"] == "working_architecture"
