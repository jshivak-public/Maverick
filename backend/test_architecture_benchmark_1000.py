from __future__ import annotations

import json

from architecture_benchmark.manifest import build_manifest
from architecture_benchmark.reference_architecture import build_reference_architecture
from architecture_benchmark.runner import ArchitectureBenchmarkRunner
from architecture_benchmark.scoring import canonicalize_for_benchmark, score_architecture
from architecture.multidisciplinary_rules import validate_multidisciplinary_architecture
from domain.system_model import SYSTEM_MODEL_VERSION


def _stratified_manifest(per_level: int = 1):
    manifest = build_manifest()
    return [
        case
        for level in range(1, 8)
        for case in [item for item in manifest if item["complexity_level"] == level][:per_level]
    ]


def test_manifest_has_1000_unique_meaningfully_varied_architectures():
    manifest = build_manifest()
    assert len(manifest) == 1000
    assert len({case["architecture_id"] for case in manifest}) == 1000
    assert len({case["prompt"] for case in manifest}) == 1000
    assert {level: sum(case["complexity_level"] == level for case in manifest) for level in range(1, 8)} == {
        1: 140, 2: 150, 3: 160, 4: 130, 5: 140, 6: 140, 7: 140,
    }
    for level in range(1, 8):
        cases = [case for case in manifest if case["complexity_level"] == level]
        assert len({case["compute_architecture"] for case in cases}) >= 4
        assert len({case["runtime"] for case in cases}) >= 3
        assert len({case["power_source"] for case in cases}) >= 4
        assert len({case["specification_quality"] for case in cases}) == 4
        assert len({case["control_partition"] for case in cases}) == 3


def test_reference_pipeline_closes_multidisciplinary_blockers_across_all_levels():
    for case in _stratified_manifest(per_level=2):
        architecture = build_reference_architecture(case, include_extensions=True)
        canonical = canonicalize_for_benchmark(architecture)
        model = canonical["system_model"]
        assert model["schema_version"] == SYSTEM_MODEL_VERSION
        assert model["title"] == case["product"]
        assert model["compute_nodes"]
        assert model["power_domains"]
        assert model["mechanical_constraints"]
        issues = validate_multidisciplinary_architecture(model, context=case)
        assert not [issue for issue in issues if issue["severity"] in {"blocker", "critical"}], (
            case["architecture_id"], issues
        )
        score = score_architecture(canonical, case, canonical=True)
        assert score["passed"] is True


def test_fpga_cases_keep_hdl_separate_from_processor_software():
    case = next(case for case in build_manifest() if case["complexity_level"] == 4 and "fpga" in case["compute_architecture"])
    model = canonicalize_for_benchmark(build_reference_architecture(case, include_extensions=True))["system_model"]
    assert model["programmable_logic"]
    assert all(item["logical_modules"] for item in model["programmable_logic"])
    assert all(item["clock_domain_ids"] and item["reset_domain_ids"] for item in model["programmable_logic"])
    assert all(item["timing_constraints"] and item["verification_artifacts"] for item in model["programmable_logic"])
    # HDL-only targets must not be disguised as normal processor firmware.
    if case["runtime"] == "hdl_only":
        assert not [item for item in model["software_deployments"] if item["target_component_id"] == "controller"]


def test_redundancy_cases_have_two_real_compute_members_and_health_path():
    case = next(case for case in build_manifest() if case["redundancy"] == "dual_channel")
    architecture = build_reference_architecture(case, include_extensions=True)
    component_ids = {item["id"] for item in architecture["components"]}
    assert {"controller", "controller_backup"} <= component_ids
    assert any(connection["id"] == "controller_redundancy_health_link" for connection in architecture["connections"])
    model = canonicalize_for_benchmark(architecture)["system_model"]
    group = next(item for item in model["redundancy_groups"] if item["id"] == "redundancy_primary")
    assert group["member_ids"] == ["controller", "controller_backup"]
    assert group["fault_detection"]
    assert group["common_cause_mitigation"]


def test_runner_persists_results_and_reuses_cache(tmp_path):
    cases = _stratified_manifest(per_level=1)
    output = tmp_path / "benchmark"
    runner = ArchitectureBenchmarkRunner(output, mode="offline", batch_size=3, workers=2, retries=1, use_cache=True)
    first = runner.run(cases)
    assert first["summary"]["completed_case_count"] == 7
    assert first["summary"]["error_count"] == 0
    assert first["summary"]["after"]["pass_count"] == 7
    assert (output / "results" / "results.json").exists()
    assert (output / "results" / "summary.json").exists()
    assert (output / "results" / "report.md").exists()
    persisted = json.loads((output / "results" / "summary.json").read_text())
    assert persisted["completed_case_count"] == 7

    second = runner.run(cases)
    assert second["summary"]["completed_case_count"] == 7
    assert second["summary"]["error_count"] == 0
    assert len(list((output / "cache").glob("*.json"))) == 7


def test_compute_architecture_redundancy_is_honored_even_when_axis_says_none():
    case = next(
        case for case in build_manifest()
        if case["redundancy"] == "none" and "redund" in case["compute_architecture"]
    )
    architecture = build_reference_architecture(case, include_extensions=True)
    component_ids = {item["id"] for item in architecture["components"]}
    assert {"controller", "controller_backup"} <= component_ids
    model = canonicalize_for_benchmark(architecture)["system_model"]
    assert any(len(group["member_ids"]) >= 2 for group in model["redundancy_groups"])
    issues = validate_multidisciplinary_architecture(model, context=case)
    assert not [issue for issue in issues if issue["code"].startswith("REDUNDANCY.") and issue["blocking"]]


def test_explicit_closed_loop_product_creates_complete_provisional_loop_when_axis_conflicts():
    case = next(
        case for case in build_manifest()
        if case["control_mode"] != "closed_loop" and "servo" in case["product"].lower()
    )
    architecture = build_reference_architecture(case, include_extensions=True)
    model = canonicalize_for_benchmark(architecture)["system_model"]
    assert model["control_loops"]
    loop = model["control_loops"][0]
    assert loop["sensor_ids"] and loop["controller_ids"] and loop["actuator_ids"]
    issues = validate_multidisciplinary_architecture(model, context=case)
    assert not [issue for issue in issues if issue["code"].startswith("CONTROL.") and issue["blocking"]]


def test_explicit_safety_product_creates_complete_provisional_safety_chain():
    case = next(
        case for case in build_manifest()
        if case["complexity_level"] < 5 and "safety" in case["product"].lower()
    )
    architecture = build_reference_architecture(case, include_extensions=True)
    model = canonicalize_for_benchmark(architecture)["system_model"]
    assert model["safety_functions"]
    safety = model["safety_functions"][0]
    assert safety["detection_component_ids"]
    assert safety["logic_component_ids"]
    assert safety["actuation_component_ids"]
    issues = validate_multidisciplinary_architecture(model, context=case)
    assert not [issue for issue in issues if issue["code"].startswith("SAFETY.") and issue["blocking"]]


def test_redundant_runtime_creates_real_redundancy_even_when_axis_says_none():
    case = next(
        case for case in build_manifest()
        if case["redundancy"] == "none" and "redundant" in case["runtime"]
    )
    architecture = build_reference_architecture(case, include_extensions=True)
    model = canonicalize_for_benchmark(architecture)["system_model"]
    group = next(item for item in model["redundancy_groups"] if item["id"] == "redundancy_primary")
    assert len(group["member_ids"]) >= 2
    issues = validate_multidisciplinary_architecture(model, context=case)
    assert not [issue for issue in issues if issue["code"].startswith("REDUNDANCY.") and issue["blocking"]]
