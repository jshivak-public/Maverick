from pathlib import Path

from architecture.canonical_access import downstream_conversion_projection


ROOT = Path(__file__).resolve().parent


def _blocked_architecture():
    return {
        "title": "Working system",
        "design_status": "needs_structural_fix",
        "components": [{"id": "a"}, {"id": "b"}],
        "connections": [{"id": "c", "from": "a", "to": "b"}],
        "structural_blockers": [{"id": "root", "severity": "structural_blocker", "blocking": True}],
        "canonical_model": {"schema_version": "7.0", "components": [{"id": "stale"}]},
        "downstream_generation_allowed": False,
        "commit_allowed": False,
        "buildable": False,
    }


def test_working_draft_projection_preserves_graph_and_strips_canonical_authority():
    projection, authority = downstream_conversion_projection(
        _blocked_architecture(),
        allow_working_architecture=True,
    )
    assert authority == "working_architecture_draft"
    assert [item["id"] for item in projection["components"]] == ["a", "b"]
    assert "canonical_model" not in projection
    assert projection["commit_allowed"] is False
    assert projection["downstream_generation_allowed"] is False


def test_all_downstream_routes_require_both_draft_and_user_confirmation_flags():
    schematic = (ROOT / "schematic_generation.py").read_text(encoding="utf-8")
    physical = (ROOT / "virtual_prototype_generation.py").read_text(encoding="utf-8")
    firmware = (ROOT / "software_workspace.py").read_text(encoding="utf-8")
    for source in (schematic, physical, firmware):
        assert 'payload.get("allow_working_architecture") is True' in source
        assert 'payload.get("user_confirmed_blocker_override") is True' in source
        assert "downstream_conversion_projection" in source


def test_draft_artifacts_are_forced_noncanonical():
    schematic = (ROOT / "schematic_generation.py").read_text(encoding="utf-8")
    physical = (ROOT / "virtual_prototype_generation.py").read_text(encoding="utf-8")
    firmware = (ROOT / "software_workspace.py").read_text(encoding="utf-8")
    assert "and not working_draft" in schematic
    assert "not working_draft" in physical and '"preview_only": working_draft or not can_commit_artifact' in physical
    assert 'workspace["canonical_status"] = "draft"' in firmware
    assert 'workspace["can_commit"] = False' in firmware
