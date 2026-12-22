from pathlib import Path

ROOT = Path(__file__).resolve().parent


def test_structured_sol_stages_default_to_medium_reasoning_and_retry_without_reasoning_on_length():
    source = (ROOT / "virtual_prototype_generation.py").read_text(encoding="utf-8")
    llm = (ROOT / "llm.py").read_text(encoding="utf-8")
    assert "def _viewport_reasoning_effort" in source
    for stage in ("PLAN", "AUDIT", "REVIEW", "GENERATION", "REPAIR"):
        assert f'"{stage}": "medium"' in source
    assert '"RECOVERY": "none"' in source
    assert "VIRTUAL_PROTOTYPE_FAST_MODE" in source
    assert "VIRTUAL_PROTOTYPE_ALLOW_HIGH_REASONING" in source
    assert 'normalized_purpose.startswith("virtual_prototype")' in llm
    assert 'active_reasoning_effort = "none"' in llm


def test_constraint_plan_is_detailed_canonical_complete_and_enabled_by_default():
    source = (ROOT / "virtual_prototype_generation.py").read_text(encoding="utf-8")
    spatial = (ROOT / "architecture" / "canonical_spatial_audit.py").read_text(encoding="utf-8")
    assert '_env_bool("VIRTUAL_PROTOTYPE_USE_CONSTRAINT_PLAN", True)' in source
    assert "_build_constraint_plan_prompt" in source
    assert '_env_int_bounded("VIRTUAL_PROTOTYPE_PLAN_MAX_TOKENS", 14000, 9000, 20000)' in source
    assert 'purpose="virtual_prototype_constraint_planning"' in source
    assert "build_deterministic_assembly_contract" in source
    assert "merge_assembly_contract" in source
    assert "canonical_invariants" in source
    assert "functional_chains" in source
    assert "risk_register" in source
    assert "typed_requirements" in source
    assert "verification_obligations" in source
    assert '"contract_provenance": "deterministic_canonical_fallback"' in spatial
