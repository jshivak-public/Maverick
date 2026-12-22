from pathlib import Path

ROOT = Path(__file__).resolve().parent


def test_viewport_generation_supports_long_sol_authoring_with_live_heartbeats_and_compact_recovery():
    source = (ROOT / "virtual_prototype_generation.py").read_text(encoding="utf-8")
    assert "VIEWPORT_SYSTEM_PROMPT" in source
    assert "VIEWPORT_RECOVERY_SYSTEM_PROMPT" in source
    assert 'purpose="virtual_prototype_viewport"' in source
    assert 'purpose="virtual_prototype_viewport_recovery"' in source
    assert '_vp_token_budget("VIRTUAL_PROTOTYPE_MAX_TOKENS", 26000, 18000, 30000)' in source
    assert '_env_int_bounded("VIRTUAL_PROTOTYPE_RECOVERY_MAX_TOKENS", 24000, 16000, 30000)' in source
    assert 'reasoning_effort=_viewport_reasoning_effort("recovery")' in source
    assert 'interval_seconds=6.0' in source
    assert 'f"{stage_prefix}_heartbeat"' in source
    assert 'max_retries=1' in source
    assert '"design_mode":"placement"' in source
    assert "Do not produce manufacturing CAD history in this call" in source


def test_viewport_prompt_uses_canonical_physical_manifest_not_full_architecture_history():
    source = (ROOT / "virtual_prototype_generation.py").read_text(encoding="utf-8")
    assert "def _physical_generation_manifest" in source
    assert '"PHYSICAL GENERATION MANIFEST:' in source
    assert "component_is_off_product_external" in source
    assert "_compact_prototype(existing)" in source
    assert '"typed_requirements"' in source
    assert '"parameters"' in source
    assert "_compact_assembly_plan" in source


def test_initial_draft_is_streamed_before_parallel_audit_and_repair():
    source = (ROOT / "virtual_prototype_generation.py").read_text(encoding="utf-8")
    assert "def _prototype_preview_packet" in source
    assert '"type": "preview"' in source
    assert "Initial prototype generated. Independent Sol auditors" in source
    assert "_run_parallel_model_calls_with_heartbeats" in source
    assert "SPECIALIST_AUDITOR_PROMPTS" in source
    assert "VIEWPORT_REPAIR_SYSTEM_PROMPT" in source
    assert "Deterministic world-space audit found" in source


def test_all_virtual_prototype_retries_reserve_visible_json_for_each_stage():
    source = (ROOT / "llm.py").read_text(encoding="utf-8")
    assert 'normalized_purpose.startswith("virtual_prototype")' in source
    assert 'active_reasoning_effort = "none"' in source
    for key in (
        "VIRTUAL_PROTOTYPE_PLAN_RETRY_MAX_TOKENS",
        "VIRTUAL_PROTOTYPE_RETRY_MAX_TOKENS",
        "VIRTUAL_PROTOTYPE_AUDITOR_RETRY_MAX_TOKENS",
        "VIRTUAL_PROTOTYPE_REPAIR_RETRY_MAX_TOKENS",
        "VIRTUAL_PROTOTYPE_REVIEW_RETRY_MAX_TOKENS",
    ):
        assert key in source
    assert "max_retries=None" in source
