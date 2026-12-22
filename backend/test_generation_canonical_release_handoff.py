from architecture import service
from architecture.canonical_access import canonical_generation_allowed
from architecture.reference_profiles import (
    ENVIRONMENTAL_MONITOR_PROMPT,
    build_environmental_monitor_reference_candidate,
)
from architecture.release_contract import apply_candidate_release_contract


def _messages():
    return [{"role": "user", "content": ENVIRONMENTAL_MONITOR_PROMPT}]


def test_generated_zero_blocker_graph_receives_current_canonical_release_authority():
    candidate = service.normalize_architecture_response(
        build_environmental_monitor_reference_candidate(ENVIRONMENTAL_MONITOR_PROMPT)
    )
    gated, blockers = service.validate_and_gate_architecture(candidate, _messages())
    assert blockers == []

    canonicalized = service.finalize_generated_architecture_canonical_authority(
        gated,
        _messages(),
    )
    architecture = canonicalized["architecture"]
    assert architecture["canonical_model"]["schema_version"] == "7.0"
    assert architecture["canonical_completion_gate"]["complete"] is True
    assert canonical_generation_allowed(architecture) is True

    released = apply_candidate_release_contract(canonicalized)["architecture"]
    assert released["commit_allowed"] is True
    assert released["downstream_generation_allowed"] is True
    assert released["lifecycle_state"] == "buildable_unverified"
    for key in ("system_model", "canonical_model"):
        assert released[key]["projection_metadata"]["downstream_generation_allowed"] is True


def test_release_projection_does_not_resurrect_stale_quality_failures(monkeypatch):
    candidate = service.normalize_architecture_response(
        build_environmental_monitor_reference_candidate(ENVIRONMENTAL_MONITOR_PROMPT)
    )
    gated, blockers = service.validate_and_gate_architecture(candidate, _messages())
    assert blockers == []

    monkeypatch.setattr(service, "evaluate_candidate_quality", lambda *_args, **_kwargs: {
        "score": 10,
        "disposition": "blocked_candidate",
        "failures": [{
            "code": "QUALITY.DRIVER_INPUT_MISSING",
            "message": "Stale pre-repair quality finding",
        }],
    })
    canonicalized = service.finalize_generated_architecture_canonical_authority(gated, _messages())
    architecture = canonicalized["architecture"]
    assert architecture["canonical_completion_gate"]["complete"] is True
    assert architecture.get("structural_blockers") == []
    released = apply_candidate_release_contract(canonicalized)
    assert released["architecture"]["commit_allowed"] is True
    assert released["design_status"] == "buildable_unverified"
    assert released.get("structural_blockers") == []
