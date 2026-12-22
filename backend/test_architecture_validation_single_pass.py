from __future__ import annotations

from copy import deepcopy

import architecture.service as service


def _minimal_result(*, gated: bool = False) -> dict:
    return {
        "mode": "architecture",
        "message": "test",
        "architecture": {
            "components": [],
            "connections": [],
            "materials": [],
            "structural_blockers": [],
            "electronic_gate_applied": gated,
        },
    }


def test_validate_and_gate_invokes_authoritative_gate_once(monkeypatch) -> None:
    calls = []

    monkeypatch.setattr(service, "collect_pre_gate_architecture_issues", lambda _result: [])

    def fake_gate(result, issues=None, messages=None):
        calls.append({"issues": deepcopy(issues), "messages": deepcopy(messages)})
        result = deepcopy(result)
        result["architecture"]["electronic_gate_applied"] = True
        result["architecture"]["structural_blockers"] = []
        return result

    monkeypatch.setattr(service, "apply_design_gate", fake_gate)

    gated, blockers = service.validate_and_gate_architecture(
        _minimal_result(),
        messages=[{"role": "user", "content": "Build a test system."}],
    )

    assert len(calls) == 1
    assert blockers == []
    assert gated["architecture"]["electronic_gate_applied"] is True
    assert "validation_elapsed_seconds" in gated["architecture"]


def test_quality_preview_reuses_already_gated_candidate(monkeypatch) -> None:
    result = _minimal_result(gated=True)

    def unexpected_gate(*_args, **_kwargs):
        raise AssertionError("quality preview repeated the authoritative design gate")

    monkeypatch.setattr(service, "apply_design_gate", unexpected_gate)
    monkeypatch.setattr(
        service,
        "evaluate_candidate_quality",
        lambda *_args, **_kwargs: {
            "complete": True,
            "retry_recommended": False,
            "release_allowed": True,
            "disposition": "accept",
            "score": 100,
            "failures": [],
            "warnings": [],
            "metrics": {},
        },
    )

    report = service.evaluate_quality_with_final_gate_preview(
        result,
        [],
        [{"role": "user", "content": "Build a test system."}],
        gated_preview=result,
    )

    assert report["metrics"]["post_gate_structural_blocker_count"] == 0
    assert report["release_allowed"] is True
