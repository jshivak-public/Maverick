from __future__ import annotations

import time

from architecture.streaming_fallback import (
    snapshot_has_usable_architecture,
    working_architecture_fallback,
)


class _Progress:
    def __init__(self):
        self.started_at = time.perf_counter()
        self.events = []


def _working_snapshot():
    return {
        "mode": "architecture",
        "message": "Candidate available.",
        "architecture": {
            "id": "irrigation",
            "title": "Smart irrigation controller",
            "components": [{"id": "mcu"}, {"id": "zone_driver"}],
            "connections": [{"id": "mcu_to_zone", "from": "mcu", "to": "zone_driver"}],
            "structural_blockers": [
                {
                    "rule_id": "POWER.MISSING_RETURN",
                    "subject_id": "zone_driver",
                    "severity": "structural_blocker",
                    "blocking": True,
                }
            ],
            "verification_items": [],
        },
    }


def test_stream_fallback_keeps_working_graph_diagnostic_only_and_fails_closed():
    progress = _Progress()
    snapshot = _working_snapshot()
    assert snapshot_has_usable_architecture(snapshot) is True

    result = working_architecture_fallback(
        snapshot,
        request_id="arch_test",
        progress=progress,
        error=RuntimeError("truncated retry"),
    )
    architecture = result["architecture"]

    assert [item["id"] for item in architecture["components"]] == ["mcu", "zone_driver"]
    assert architecture["connections"][0]["id"] == "mcu_to_zone"
    assert architecture["structural_blockers"][0]["rule_id"] == "POWER.MISSING_RETURN"
    assert architecture["failed_blockers"][0]["rule_id"] == "POWER.MISSING_RETURN"
    assert architecture["design_status"] == "needs_structural_fix"
    assert architecture["lifecycle_state"] == "working_architecture"
    assert architecture["commit_allowed"] is False
    assert architecture["downstream_generation_allowed"] is False
    assert architecture["workspace_display_allowed"] is True
    assert architecture["active_revision_replacement_allowed"] is False
    assert result["design_status"] == "working_architecture"
    assert result["working_candidate_summary"]["component_count"] == 2
    assert "remains visible" in result["message"].lower()


def test_unusable_snapshot_is_not_promoted_to_working_architecture():
    assert snapshot_has_usable_architecture({"architecture": {"components": [], "connections": []}}) is False
