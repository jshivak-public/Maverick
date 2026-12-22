from __future__ import annotations

import pytest

pytest.importorskip("flask")

from architecture import service


def test_fast_prompt_uses_authoritative_requirements_and_omits_derived_artifacts(monkeypatch):
    monkeypatch.setattr(service, "MAVERICK_ARCHITECTURE_FAST_MODE", True)
    prompt = service.build_architecture_prompt(
        [{
            "role": "user",
            "content": (
                "Create a new architecture. "
                "BEGIN_MAVERICK_USER_REQUIREMENTS Build a 12 V sensor node with UART. "
                "END_MAVERICK_USER_REQUIREMENTS "
                "BEGIN_MAVERICK_IDEA_CONTEXT Add many optional future systems. "
                "END_MAVERICK_IDEA_CONTEXT"
            ),
        }],
        {"architecture": {"title": "Old project", "components": [{"id": "old"}]}},
    )

    assert "Build a 12 V sensor node with UART." in prompt
    assert "Add many optional future systems" not in prompt
    assert "Old project" not in prompt
    assert '"workflow_steps":[]' in prompt
    assert '"validation_requirements":[]' in prompt
    assert "typed interfaces" in prompt.lower()
    assert len(prompt) < 9000


def test_fast_mode_caps_architecture_generation_budget():
    if service.MAVERICK_ARCHITECTURE_FAST_MODE:
        assert service.ARCHITECTURE_GENERATION_MAX_TOKENS <= service.FAST_ARCHITECTURE_MAX_TOKENS
        assert service.ARCHITECTURE_GENERATION_MAX_TOKENS <= 10000
        assert service.USE_PLANNING_PASS is False
        assert service.ENABLE_ARCHITECTURE_QUALITY_RETRY is False
        assert service.ENABLE_VALIDATION_REPAIR is False
