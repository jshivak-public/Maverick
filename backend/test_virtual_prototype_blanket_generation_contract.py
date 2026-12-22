from pathlib import Path


def test_generation_prompt_is_topology_independent_and_constraint_first():
    source = Path(__file__).with_name("virtual_prototype_generation.py").read_text(encoding="utf-8")
    assert "ASSEMBLY_PLAN_SYSTEM_PROMPT" in source
    assert "instance_ledger" in source
    assert "coordinate_contract" in source
    assert "attachment_graph" in source
    assert "constraint_equations" in source
    assert "virtual_prototype_constraint_planning" in source
    assert 'reasoning_effort=_viewport_reasoning_effort("plan")' in source
    assert 'max_retries=1' in source
    assert "For a four-wheel differential-drive rover" not in source
    assert "For a multirotor drone or FPV quadcopter" not in source


def test_generation_contract_requires_resolved_world_transform_self_audit():
    source = Path(__file__).with_name("virtual_prototype_generation.py").read_text(encoding="utf-8")
    assert "run a private numerical constraint audit over the exact world transforms" in source
    assert "every required instance" in source and "exists exactly once" in source
    assert "every part has a host or support path" in source
    assert "contained parts remain within their enclosure or mounting plane" in source
