from __future__ import annotations

import pytest

pytest.importorskip("flask")

from review_orchestrator import _counts_for_schematic_issues, _reviewer_blocker_issues


def test_reviewer_only_blockers_are_public_and_counted():
    reviewer = {
        "summary": "Architecture wiring remains incomplete.",
        "blocking_issues": [
            {
                "issue_id": "ARCH.ENCODER_FEEDBACK_UNWIRED:stm32",
                "rule_id": "ARCH.ENCODER_FEEDBACK_UNWIRED",
                "subject_id": "stm32",
                "message": "Encoder feedback is not represented.",
            },
            {
                "issue_id": "ARCH.TOF_ADDRESS_CONTROL_UNWIRED:tof",
                "rule_id": "ARCH.TOF_ADDRESS_CONTROL_UNWIRED",
                "subject_id": "tof",
                "message": "ToF address control is not represented.",
            },
        ],
    }
    issues = _reviewer_blocker_issues(reviewer)
    assert len(issues) == 2
    assert all(item["blocking"] and item["severity"] == "structural_blockers" for item in issues)
    assert all(item["source"] == "independent_reviewer" for item in issues)
    assert _counts_for_schematic_issues(issues)["structural_blockers"] == 2
