from architecture.canonical_access import (
    canonical_gate_failure,
    canonical_generation_allowed,
    canonical_projection,
)


def _gate(complete=True):
    return {
        "blocker_count": 0 if complete else 1,
        "error_count": 0,
        "warning_count": 3,
        "all_must_requirements_have_implementation": True,
        "all_must_requirements_have_verification": True,
        "canonical_model_schema_valid": True,
        "complete": complete,
    }


def _compact_architecture(complete=True):
    return {
        "title": "Compact released architecture",
        "architecture_revision": 5,
        "system_revision_id": "proj:system_revision:5:abc",
        "lifecycle_state": "buildable_unverified",
        "commit_allowed": True,
        "downstream_generation_allowed": True,
        "buildable": True,
        "blocked": False,
        "structural_blockers": [],
        "components": [{"id": "fc", "label": "Flight controller"}],
        "connections": [{"id": "c1", "from": "battery", "to": "fc"}],
        "materials": [{"id": "fc_bom", "name": "Flight controller"}],
        "canonical_completion_gate": _gate(complete),
        "canonical_release_contract": {
            "contract_version": "1.0",
            "authority": "canonical_architecture_release",
            "canonical_model_schema_version": "7.0",
            "project_id": "proj",
            "system_revision_id": "proj:system_revision:5:abc",
            "architecture_revision": 5,
            "canonical_revision": 5,
            "lifecycle_state": "buildable_unverified",
            "completion_gate": _gate(complete),
            "projection_metadata": {
                "canonical_revision": 5,
                "validation_status": "complete" if complete else "incomplete",
                "downstream_generation_allowed": True,
            },
            "validation_issues": [],
        },
    }


def test_compact_release_contract_allows_downstream_generation_without_full_model():
    architecture = _compact_architecture()
    assert "canonical_model" not in architecture
    assert canonical_generation_allowed(architecture) is True
    projection = canonical_projection(architecture)
    assert projection["components"] == architecture["components"]
    assert projection["connections"] == architecture["connections"]
    assert projection["buildable"] is True
    assert projection["design_status"] == "architecture_complete"


def test_compact_release_contract_does_not_bypass_incomplete_gate():
    architecture = _compact_architecture(complete=False)
    assert canonical_generation_allowed(architecture) is False
    failure = canonical_gate_failure(architecture, "Schematic")
    assert failure["code"] == "CANONICAL_ARCHITECTURE_INCOMPLETE"


def test_compact_release_contract_requires_revision_bound_canonical_identity():
    architecture = _compact_architecture()
    architecture["canonical_release_contract"]["system_revision_id"] = ""
    assert canonical_generation_allowed(architecture) is False


def test_working_architecture_can_be_explicitly_projected_as_a_draft():
    from architecture.canonical_access import downstream_conversion_projection

    architecture = {
        "title": "Working architecture",
        "lifecycle_state": "working_architecture",
        "commit_allowed": False,
        "downstream_generation_allowed": False,
        "buildable": False,
        "blocked": True,
        "components": [{"id": "battery"}, {"id": "esc"}],
        "connections": [{"id": "c1", "from": "battery", "to": "esc"}],
        "structural_blockers": [{"id": "b1", "severity": "structural_blocker", "blocking": True}],
    }

    denied, denied_authority = downstream_conversion_projection(
        architecture,
        allow_working_architecture=False,
    )
    assert denied == {}
    assert denied_authority == ""

    projected, authority = downstream_conversion_projection(
        architecture,
        allow_working_architecture=True,
    )
    assert authority == "working_architecture_draft"
    assert projected["components"] == architecture["components"]
    assert projected["connections"] == architecture["connections"]
    assert projected["structural_blockers"] == architecture["structural_blockers"]
    assert projected["downstream_generation_allowed"] is False
    assert projected["commit_allowed"] is False


def test_released_architecture_still_uses_canonical_release_projection():
    from architecture.canonical_access import downstream_conversion_projection

    architecture = _compact_architecture()
    projected, authority = downstream_conversion_projection(
        architecture,
        allow_working_architecture=True,
    )
    assert authority == "canonical_release"
    assert projected["buildable"] is True
    assert projected["components"] == architecture["components"]
