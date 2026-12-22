from architecture.release_contract import apply_candidate_release_contract


def _model():
    return {
        "schema_version": "7.0",
        "revision": 1,
        "status": "complete",
        "completion_gate": {
            "complete": True,
            "blocker_count": 0,
            "error_count": 0,
            "all_must_requirements_have_implementation": True,
            "all_must_requirements_have_verification": True,
            "canonical_model_schema_valid": True,
        },
        "projection_metadata": {
            "canonical_revision": 1,
            "validation_status": "complete",
            "downstream_generation_allowed": False,
        },
    }


def test_release_contract_keeps_system_and_canonical_projection_aliases_synchronized():
    architecture = {
        "components": [{"id": "a"}, {"id": "b"}],
        "connections": [{"id": "ab", "source_component_id": "a", "target_component_id": "b"}],
        "structural_blockers": [],
        "system_model": _model(),
        "canonical_model": _model(),
    }
    released = apply_candidate_release_contract({"architecture": architecture})["architecture"]
    assert released["lifecycle_state"] == "buildable_unverified"
    assert released["downstream_generation_allowed"] is True
    for key in ("system_model", "canonical_model"):
        metadata = released[key]["projection_metadata"]
        assert metadata["downstream_generation_allowed"] is True
        assert metadata["architecture_lifecycle_state"] == "buildable_unverified"
