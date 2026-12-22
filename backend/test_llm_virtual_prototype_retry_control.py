import importlib
from types import SimpleNamespace

import pytest


def _response(content, finish_reason, completion_tokens):
    return SimpleNamespace(
        choices=[SimpleNamespace(
            finish_reason=finish_reason,
            message=SimpleNamespace(content=content),
        )],
        usage=SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=completion_tokens,
            total_tokens=100 + completion_tokens,
        ),
    )


def _load_llm(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_MODEL", "gpt-5.6-terra")
    monkeypatch.setenv("AZURE_OPENAI_VIRTUAL_PROTOTYPE_MODEL", "gpt-5.6-sol")
    monkeypatch.setenv("AZURE_OPENAI_MAX_OUTPUT_TOKENS", "27000")
    import llm
    return importlib.reload(llm)


def test_endpoint_can_disable_generic_retry(monkeypatch):
    module = _load_llm(monkeypatch)
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return _response("", "length", kwargs.get("max_completion_tokens", 0))

    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    monkeypatch.setattr(module, "_azure_openai_client", lambda: client)

    with pytest.raises(RuntimeError, match="incomplete/truncated"):
        module.call_llm_json(
            system_prompt="Return JSON.",
            user_prompt="Create an assembly.",
            purpose="virtual_prototype_viewport",
            max_tokens=16000,
            reasoning_effort="low",
            max_retries=0,
        )

    assert len(calls) == 1
    assert calls[0]["model"] == "gpt-5.6-sol"
    assert calls[0]["reasoning_effort"] == "low"


def test_generic_vp_retry_reserves_visible_output_when_used(monkeypatch):
    module = _load_llm(monkeypatch)
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return _response("", "length", kwargs.get("max_completion_tokens", 0))
            return _response('{"ok":true}', "stop", 50)

    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    monkeypatch.setattr(module, "_azure_openai_client", lambda: client)

    result = module.call_llm_json(
        system_prompt="Return JSON.",
        user_prompt="Create an assembly.",
        purpose="virtual_prototype_viewport",
        max_tokens=9000,
        reasoning_effort="low",
        max_retries=1,
    )

    assert result == '{"ok":true}'
    assert len(calls) == 2
    assert calls[0]["max_completion_tokens"] == 9000
    assert calls[0]["reasoning_effort"] == "low"
    assert calls[1]["max_completion_tokens"] == 18000
    assert calls[1]["reasoning_effort"] == "none"


def test_auditor_and_repair_calls_use_sol_deployment_by_default(monkeypatch):
    module = _load_llm(monkeypatch)
    assert module._model_for_purpose("auditor_operation_proposal") == "gpt-5.6-sol"
    assert module._model_for_purpose("auditor_architecture_redesign") == "gpt-5.6-sol"
    assert module._model_for_purpose("architecture_repair_patch") == "gpt-5.6-sol"
    assert module._model_for_purpose("quality_retry") == "gpt-5.6-sol"
    assert module._model_for_purpose("generation") == "gpt-5.6-terra"
