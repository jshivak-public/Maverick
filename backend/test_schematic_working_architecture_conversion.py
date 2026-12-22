from architecture.canonical_access import (
    downstream_conversion_projection,
    working_architecture_conversion_allowed,
)


def _working_architecture():
    return {
        "title": "Working quadcopter",
        "design_status": "working_architecture",
        "lifecycle_state": "working_architecture",
        "components": [
            {"id": "battery", "type": "Power Source"},
            {"id": "esc", "type": "Motor Driver"},
        ],
        "connections": [
            {"id": "c1", "from": "battery", "to": "esc"},
        ],
        "structural_blockers": [
            {
                "id": "esc_motor_contract",
                "severity": "structural_blocker",
                "blocking": True,
            },
        ],
        "buildable": False,
        "blocked": True,
        "commit_allowed": False,
        "downstream_generation_allowed": False,
    }


def test_working_graph_is_convertible_without_being_released():
    architecture = _working_architecture()
    assert working_architecture_conversion_allowed(architecture) is True
    projection, authority = downstream_conversion_projection(
        architecture,
        allow_working_architecture=True,
    )
    assert authority == "working_architecture_draft"
    assert projection["artifact_conversion_authority"] == "working_architecture_draft"
    assert projection["structural_blockers"] == architecture["structural_blockers"]
    assert projection["downstream_generation_allowed"] is False


def test_working_graph_requires_explicit_draft_opt_in():
    projection, authority = downstream_conversion_projection(
        _working_architecture(),
        allow_working_architecture=False,
    )
    assert projection == {}
    assert authority == ""


def test_failed_or_empty_architecture_is_not_convertible():
    assert working_architecture_conversion_allowed({"design_status": "generation_failed", "components": [{"id": "x"}], "connections": [{"id": "c"}]}) is False
    assert working_architecture_conversion_allowed({"components": [], "connections": []}) is False


def test_production_schematic_route_requires_explicit_user_confirmation_for_working_drafts():
    from pathlib import Path

    source = (Path(__file__).resolve().parent / "schematic_generation.py").read_text(encoding="utf-8")
    assert 'payload.get("allow_working_architecture") is True' in source
    assert 'payload.get("user_confirmed_blocker_override") is True' in source
    assert "ENABLE_WORKING_ARCHITECTURE_SCHEMATIC_DEBUG" not in source


def test_working_projection_does_not_inherit_stale_canonical_authority():
    architecture = _working_architecture()
    architecture["canonical_model"] = {"schema_version": "7.0", "components": [{"id": "old"}]}
    architecture["system_model"] = {"schema_version": "7.0", "components": [{"id": "old"}]}
    architecture["canonical_release_contract"] = {"authority": "canonical_architecture_release"}
    projection, authority = downstream_conversion_projection(
        architecture,
        allow_working_architecture=True,
    )
    assert authority == "working_architecture_draft"
    assert "canonical_model" not in projection
    assert "system_model" not in projection
    assert "canonical_release_contract" not in projection
