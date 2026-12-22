import importlib


def test_virtual_prototype_purposes_use_dedicated_azure_deployment(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_MODEL", "gpt-5.6-terra")
    monkeypatch.setenv("AZURE_OPENAI_SCHEMATIC_MODEL", "gpt-5.6-schematic")
    monkeypatch.setenv("AZURE_OPENAI_VIRTUAL_PROTOTYPE_MODEL", "gpt-5.6-sol")

    import llm

    module = importlib.reload(llm)

    assert module._model_for_purpose("virtual_prototype_viewport") == "gpt-5.6-sol"
    assert module._model_for_purpose("virtual_prototype_viewport_repair") == "gpt-5.6-sol"
    assert module._model_for_purpose("virtual_prototype_constraint_planning") == "gpt-5.6-sol"
    assert module._model_for_purpose("virtual_prototype_independent_review_1") == "gpt-5.6-sol"
    assert module._model_for_purpose("architecture_generation") == "gpt-5.6-terra"
    assert module._model_for_purpose("schematic_generation") == "gpt-5.6-schematic"


def test_virtual_prototype_model_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_MODEL", "gpt-5.6-terra")
    monkeypatch.delenv("AZURE_OPENAI_SCHEMATIC_MODEL", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_VIRTUAL_PROTOTYPE_MODEL", raising=False)

    import llm

    module = importlib.reload(llm)
    assert module._model_for_purpose("virtual_prototype_viewport") == "gpt-5.6-terra"
    assert module._model_for_purpose("schematic_generation") == "gpt-5.6-terra"
