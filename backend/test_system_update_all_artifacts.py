from __future__ import annotations

from pathlib import Path


def test_system_change_preview_and_apply_are_not_payload_only():
    source = Path(__file__).with_name("system_patch.py").read_text(encoding="utf-8")

    assert 'if validation.get("valid"):' in source
    assert 'and _text(intent.get("change_kind")) == "payload"' not in source
    assert 'synchronized_artifacts = synchronize_all_artifacts(' in source
    assert 'The propagation graph now shows which outputs were updated' in source


def test_schematic_sync_does_not_claim_topology_changes_are_current():
    source = Path(__file__).with_name("system_revision_sync.py").read_text(encoding="utf-8")

    assert 'def _patch_requires_schematic_regeneration' in source
    assert '"status": "requires_regeneration"' in source
    assert 'propagation_pending' in source
    assert 'Synchronize conductor requirements with the approved 40 lb payload power budget.' not in source


def test_change_propagation_has_explicit_human_dispositions_and_no_bundle_green_shortcut():
    sync_source = Path(__file__).with_name("system_revision_sync.py").read_text(encoding="utf-8")
    patch_source = Path(__file__).with_name("system_patch.py").read_text(encoding="utf-8")

    assert 'def build_change_propagation_graph' in sync_source
    assert 'def resolve_change_propagation' in sync_source
    assert '"accepted_unchanged"' in sync_source
    assert '"unresolved"' in sync_source
    assert '"evaluated_unaffected"' in sync_source
    assert '@system_patch_bp.route("/system/propagation/resolve", methods=["POST", "OPTIONS"])' in patch_source
    assert 'explicit propagation remains open until every affected output is resolved' in patch_source
