from __future__ import annotations

import json
from pathlib import Path

from architecture import service
from architecture.capabilities import infer_capabilities, is_safety_control_component


FIXTURE = Path(__file__).parent / "fixtures" / "rover_quality_retry_false_reject_raw.json"


def _raw() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _messages() -> list[dict]:
    return [{"role": "user", "content": "Build the specified indoor delivery rover."}]


def test_safety_interlock_is_not_misclassified_as_a_physical_load_driver():
    component = next(
        item for item in _raw()["architecture"]["components"]
        if item["id"] == "safety_interlock_block"
    )
    assert is_safety_control_component(component) is True
    capabilities = infer_capabilities(component)
    assert "safety_control" in capabilities
    assert "power_switching" in capabilities
    assert "driver" not in capabilities


def test_powered_safety_interlock_receives_common_return_blanket_repair():
    result = service.normalize_architecture_response(_raw())
    prepared = service.preprocess_architecture_for_validation(result["architecture"])
    architecture = service.run_production_electronic_engine(prepared)

    assert not any(
        item.get("rule_id") == "POWER.MISSING_RETURN"
        and item.get("subject_id") == "safety_interlock_block"
        for item in architecture.get("structural_blockers") or []
    )
    return_edge = next(
        item for item in architecture.get("connections") or []
        if item.get("to") == "safety_interlock_block"
        and "return" in set(item.get("power_conductors") or [])
    )
    assert return_edge.get("from") in {"battery", "pdb"}
    assert return_edge.get("target_pin") == "GND"
    assert not any(
        item.get("rule") == "REPAIR.ORPHAN_PASSIVE_CONTACT_CONTRACT"
        and item.get("subject_id") == "safety_interlock_block"
        for item in architecture.get("repair_log") or []
    )


def test_exact_production_candidate_crosses_quality_gate_without_generation_retry():
    result = service.normalize_architecture_response(_raw())
    issues = service.collect_architecture_issues(result, _messages())
    report = service.evaluate_quality_with_final_gate_preview(result, issues, _messages())

    assert report["release_allowed"] is True
    assert report["generation_retry_recommended"] is False
    assert report["disposition"] in {"accept", "buildable_unverified"}
    assert not any(
        item.get("code") == "QUALITY.DRIVER_OUTPUT_MISSING"
        for item in report.get("failures", [])
    )
    assert not any(
        str(item.get("rule_id") or item.get("id")) == "DRIVER.MISSING_OUTPUT"
        and item.get("subject_id") == "safety_interlock_block"
        for item in issues
        if isinstance(item, dict)
    )


def test_quality_failure_fallback_preserves_a_substantial_graph():
    result = service.normalize_architecture_response(_raw())
    report = {
        "score": 40,
        "complete": False,
        "release_allowed": False,
        "disposition": "reject",
        "failures": [
            {
                "code": "QUALITY.TEST_REVIEW",
                "message": "Synthetic quality disagreement for fallback coverage.",
            }
        ],
    }

    preserved = service.architecture_quality_incomplete_result(report, selected_result=result)
    architecture = preserved["architecture"]

    assert preserved["design_status"] == "working_architecture"
    assert architecture["components"]
    assert architecture["connections"]
    assert architecture["materials"]
    assert architecture["design_status"] == "working_architecture"
    assert architecture["commit_allowed"] is False
    assert architecture["downstream_generation_allowed"] is False
    assert architecture["buildable"] is False
    assert preserved.get("failure_type") != "retryable_generation_failure"


def test_architecture_generation_does_not_make_a_second_model_call_for_rich_candidate(monkeypatch):
    raw_text = FIXTURE.read_text(encoding="utf-8")
    calls = []

    def fake_generate(_prompt, *, purpose="generation", temperature=0.12, max_tokens=None):
        calls.append(purpose)
        return raw_text

    monkeypatch.setattr(service, "generate_architecture_candidate_text", fake_generate)
    # This test controls the model-authored candidate and verifies that the
    # quality pipeline does not issue a second generation call.  Keep the
    # independent compiler-first route outside this isolated harness.
    monkeypatch.setattr(service, "ENABLE_ARCHITECTURE_PATTERN_COMPILER", False)
    monkeypatch.setattr(service, "ENABLE_ARCHITECTURE_QUALITY_RETRY", False)
    monkeypatch.setattr(service, "USE_PLANNING_PASS", False)
    monkeypatch.setattr(
        service,
        "plan_architecture_requirements",
        lambda *_args, **_kwargs: {
            "contract_id": "test_contract",
            "scope_summary": "Controlled rich candidate",
            "requirements": [],
            "relationships": [],
            "constraints": [],
            "verification_targets": [],
            "open_questions": [],
        },
    )

    result = service.ask_llm_for_architecture(_messages(), {})

    assert calls == ["generation"]
    assert result["architecture"]["components"]
    assert result["architecture"]["connections"]
    assert result["architecture"].get("design_status") != "generation_error"
