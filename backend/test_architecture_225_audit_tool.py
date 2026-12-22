import importlib.util
from pathlib import Path


_TOOL = Path(__file__).parent / "tools" / "run_225_architecture_generation_audit.py"
_SPEC = importlib.util.spec_from_file_location("architecture_225_audit_tool", _TOOL)
_MODULE = importlib.util.module_from_spec(_SPEC)
assert _SPEC and _SPEC.loader
_SPEC.loader.exec_module(_MODULE)


def test_audit_corpus_has_225_unique_generation_payloads():
    cases = _MODULE._build_cases()
    assert len(cases) == 225
    assert len({case["case_id"] for case in cases}) == 225
    assert len({_MODULE._fingerprint(case["raw"]) for case in cases}) == 225
    assert {case["mode"] for case in cases} == {
        "canonical_baseline",
        "catalog_fault_injection",
        "integration_closure_stress",
    }


def test_representative_integration_stress_case_closes_all_reported_families():
    case = next(case for case in _MODULE._build_cases() if case["mode"] == "integration_closure_stress")
    result = _MODULE._run_case(case)
    assert result["blockers_before"] >= 6
    assert result["blockers_after"] == 0
    assert result["invalid_endpoint_count_after"] == 0
