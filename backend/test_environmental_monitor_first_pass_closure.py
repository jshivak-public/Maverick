import json

from architecture import service
from architecture.pattern_compiler import PATTERN_COMPILER_VERSION
from architecture.canonical_pipeline import (
    _derived_prompt_requirements,
    build_canonical_repair_prompt,
    run_canonical_pipeline,
)
from architecture.reference_profiles import (
    ENVIRONMENTAL_MONITOR_PROMPT,
    build_environmental_monitor_reference_candidate,
    matches_environmental_monitor_reference_profile,
)


def _messages():
    return [{"role": "user", "content": ENVIRONMENTAL_MONITOR_PROMPT}]


def test_word_number_battery_life_is_normalized():
    requirements = _derived_prompt_requirements(ENVIRONMENTAL_MONITOR_PROMPT)
    battery = next(item for item in requirements if item["parameter"] == "battery_life")
    assert battery["operator"] == ">="
    assert battery["value"] == 6
    assert battery["unit"] == "month"
    assert battery["verification_method"] == "analysis_and_test"


def test_environmental_reference_profile_closes_legacy_and_canonical_gates():
    assert matches_environmental_monitor_reference_profile(ENVIRONMENTAL_MONITOR_PROMPT)
    result = service.normalize_architecture_response(
        build_environmental_monitor_reference_candidate(ENVIRONMENTAL_MONITOR_PROMPT)
    )
    issues = service.collect_architecture_issues(result, _messages())
    issues = service.collect_authoritative_architecture_issues(result, issues, _messages())
    assert issues == []

    quality = service.evaluate_quality_with_final_gate_preview(result, issues, _messages())
    assert quality["score"] == 100
    assert quality["complete"] is True
    assert quality["release_allowed"] is True

    gated = service.apply_design_gate(result, issues, messages=_messages())
    final_result, diagnostics = run_canonical_pipeline(
        gated,
        user_prompt=ENVIRONMENTAL_MONITOR_PROMPT,
        repair_callback=None,
        max_repair_passes=0,
    )
    architecture = final_result["architecture"]
    gate = architecture["canonical_completion_gate"]
    canonical = architecture["canonical_model"]
    assert gate["complete"] is True
    assert gate["blocker_count"] == 0
    assert gate["error_count"] == 0
    assert gate["all_must_requirements_have_implementation"] is True
    assert gate["all_must_requirements_have_verification"] is True
    assert diagnostics["status"] == "complete"
    assert any(item["parameter"] == "battery_life" and item["value"] == 6 for item in canonical["requirements"])
    runtime_test = next(item for item in canonical["verification_obligations"] if item["name"] == "Verify six-month battery runtime")
    assert runtime_test["requirement_ids"]
    assert "integrated_charge_mAh" in runtime_test["measurements"]
    assert len(runtime_test["procedure"]) >= 4


def test_production_service_compiles_patterns_before_legacy_graph_generation(monkeypatch):
    # Supported hardware requests are compiled from a bounded design contract.
    # The legacy model-generated graph path must not run.
    monkeypatch.setattr(service, "USE_PLANNING_PASS", False)
    monkeypatch.setattr(service, "ENABLE_MODEL_PATTERN_SELECTION", False)
    monkeypatch.setattr(service, "ARCHITECTURE_SYNTHESIS_MODE", "pattern_compiler_experimental")
    monkeypatch.setattr(service, "ENABLE_ARCHITECTURE_PATTERN_COMPILER", True)
    monkeypatch.setattr(service, "ENABLE_ARCHITECTURE_QUALITY_RETRY", False)
    monkeypatch.setattr(service, "ENABLE_VALIDATION_REPAIR", False)

    def no_legacy_graph(*_args, **_kwargs):
        raise AssertionError("legacy full-graph generation must not run for a supported compiler pattern")

    monkeypatch.setattr(service, "generate_architecture_candidate_text", no_legacy_graph)
    progress = []
    result = service.ask_llm_for_architecture(
        _messages(),
        {},
        progress=lambda stage, **metadata: progress.append((stage, metadata)),
    )
    architecture = result["architecture"]
    assert architecture["compiler_owned_topology"] is True
    assert architecture["compiler_version"] == PATTERN_COMPILER_VERSION
    assert architecture["design_status"] == "buildable_unverified"
    assert architecture["commit_allowed"] is True
    assert architecture["candidate_quality"]["complete"] is True
    assert result.get("questions") == []
    assert len(architecture["components"]) >= 8
    assert any("Selecting known hardware architecture patterns" in stage for stage, _ in progress)
    assert not any("Repairing architecture" in stage for stage, _ in progress)


def test_onboard_charger_remains_live_and_is_not_a_driver():
    result = service.normalize_architecture_response(
        build_environmental_monitor_reference_candidate(ENVIRONMENTAL_MONITOR_PROMPT)
    )
    charger = next(item for item in result["architecture"]["components"] if item["id"] == "cmp_chg")
    assert service.component_kind(charger) == "regulator"
    service.collect_authoritative_architecture_issues(
        result,
        service.collect_architecture_issues(result, _messages()),
        _messages(),
    )
    assert any(item["id"] == "cmp_chg" for item in result["architecture"]["components"])


def test_repair_prompt_is_bounded_even_for_recursive_large_models():
    huge = {
        "schema_version": "7.0",
        "project_id": "large",
        "revision": 1,
        "status": "repair_required",
        "architecture_class": {"selected": "sensor_and_data_acquisition_system"},
        "components": [
            {
                "id": f"CMP-{index:03d}",
                "name": "x" * 5000,
                "metadata": {"nested": [{"blob": "y" * 10000} for _ in range(30)]},
            }
            for index in range(100)
        ],
    }
    issues = [
        {
            "id": f"ISSUE-{index:03d}",
            "validator": "validate_component_selection",
            "severity": "blocker",
            "object_ids": [f"CMP-{index:03d}"],
            "message": "m" * 5000,
            "repair_instruction": "r" * 5000,
        }
        for index in range(100)
    ]
    prompt = build_canonical_repair_prompt(huge, issues, "p" * 10000)
    assert len(prompt) <= 52000
    assert "ISSUE-000" in prompt
    assert "canonical architecture repair engine" in prompt
