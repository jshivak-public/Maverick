from __future__ import annotations

import json

from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module


def _task_result(evidence_type: str):
    if evidence_type == "pin_facts":
        return {"package_pins": [{"package_pin_number": "1", "pin_name": "VDD", "electrical_type": "power_in", "page": 7}]}
    if evidence_type == "rating_facts":
        return {
            "recommended_operating_limits": [{"parameter": "VDD", "minimum_v": 1.8, "maximum_v": 3.6, "page": 31}],
            "absolute_maximums": [{"parameter": "VDD", "maximum_v": 4.0, "page": 29}],
        }
    if evidence_type == "support_requirements":
        return {"required_support": [{"statement": "0.1 uF bypass capacitor required at VDD", "value": 0.1, "unit": "uF", "page": 44}]}
    if evidence_type == "reference_circuit_facts":
        return {"reference_circuit_facts": [{"statement": "Typical application connects the bypass capacitor between VDD and VSS", "page": 45}]}
    return {}


def test_large_document_is_split_into_focused_bounded_evidence_tasks_and_cached(tmp_path):
    module = _load_schematic_evidence_module()
    module.FACT_CACHE = tmp_path / "facts"
    module.FACT_CACHE.mkdir(parents=True, exist_ok=True)
    calls = []

    def fake_llm(**kwargs):
        prompt = json.loads(kwargs["user_prompt"])
        calls.append(prompt)
        return _task_result(prompt["evidence_type"])

    logs = []
    class FakeLogger:
        def info(self, template, *args):
            logs.append((template, args))
    module.LOGGER = FakeLogger()
    module.call_llm_json = fake_llm

    filler = "Unrelated marketing and mechanical information. " * 180
    pages = [{"page": number, "text": filler} for number in range(1, 61)]
    pages[6] = {"page": 7, "text": ("Pin assignment package VDD VSS alternate function GPIO. " * 150)}
    pages[28] = {"page": 29, "text": ("Absolute maximum ratings voltage current VDD. " * 150)}
    pages[30] = {"page": 31, "text": ("Recommended operating conditions electrical characteristics VDD supply. " * 150)}
    pages[43] = {"page": 44, "text": ("Bypass decoupling capacitor required at VDD. " * 150)}
    pages[44] = {"page": 45, "text": ("Typical application reference circuit application schematic. " * 150)}

    material = {"id": "mcu:focused", "implementation_level": "bare_ic", "exact_part": "MCU-FOCUSED"}
    baseline = {"document_hash": "sha256:focused-large"}
    first = module._llm_extract_evidence(material, pages, baseline)

    assert {item["evidence_type"] for item in calls} == {
        "pin_facts", "rating_facts", "support_requirements", "reference_circuit_facts"
    }
    for prompt in calls:
        assert 1 <= len(prompt["document_sections"]) <= module.EVIDENCE_TASK_MAX_PAGES
        assert sum(len(section["text"]) for section in prompt["document_sections"]) <= module.EVIDENCE_TASK_TOTAL_CHARS
        assert module._estimate_prompt_tokens(prompt) < 5000
    assert first["package_pins"]
    assert first["recommended_operating_limits"]
    assert first["required_support"]
    assert first["reference_circuit_facts"]
    assert all(metric["cache"] == "miss" for metric in first["extraction_metrics"])
    assert all(metric["prompt_token_estimate"] < 5000 for metric in first["extraction_metrics"])
    assert all(metric["page_count"] <= module.EVIDENCE_TASK_MAX_PAGES for metric in first["extraction_metrics"])
    assert len(logs) == 4
    assert all(entry[1][0] == "mcu:focused" for entry in logs)

    call_count = len(calls)
    second = module._llm_extract_evidence(material, pages, baseline)
    assert len(calls) == call_count, "normalized fact caches should eliminate repeat LLM extraction"
    assert all(metric["cache"] == "hit" for metric in second["extraction_metrics"])
    assert all(metric["prompt_token_estimate"] == 0 for metric in second["extraction_metrics"])
    assert all(metric["page_count"] > 0 for metric in second["extraction_metrics"])


def test_fact_cache_is_independent_per_evidence_type(tmp_path):
    module = _load_schematic_evidence_module()
    module.FACT_CACHE = tmp_path / "facts"
    module.FACT_CACHE.mkdir(parents=True, exist_ok=True)
    calls = []
    module.call_llm_json = lambda **kwargs: calls.append(json.loads(kwargs["user_prompt"])["evidence_type"]) or _task_result(calls[-1])
    material = {"id": "mcu:independent", "implementation_level": "bare_ic", "exact_part": "MCU-INDEPENDENT"}
    baseline = {"document_hash": "sha256:independent"}
    pages = [
        {"page": 2, "text": "Pin assignment package VDD GPIO alternate function."},
        {"page": 3, "text": "Recommended operating conditions voltage current electrical characteristics."},
        {"page": 4, "text": "Bypass decoupling capacitor required."},
        {"page": 5, "text": "Typical application reference circuit schematic."},
    ]
    module._llm_extract_evidence(material, pages, baseline)
    assert set(calls) == {"pin_facts", "rating_facts", "support_requirements", "reference_circuit_facts"}

    # Delete only the rating-fact cache. Only that fact class should be re-extracted.
    rating_path = module._fact_cache_path(
        "sha256:independent", "bare_ic", "rating_facts", module._fact_cache_identity(material)
    )
    rating_path.unlink()
    calls.clear()
    result = module._llm_extract_evidence(material, pages, baseline)
    assert calls == ["rating_facts"]
    metrics = {item["evidence_type"]: item for item in result["extraction_metrics"]}
    assert metrics["rating_facts"]["cache"] == "miss"
    assert metrics["pin_facts"]["cache"] == "hit"
    assert metrics["support_requirements"]["cache"] == "hit"
    assert metrics["reference_circuit_facts"]["cache"] == "hit"


def test_fact_cache_is_scoped_to_exact_part_revision_even_when_document_hash_is_shared(tmp_path):
    module = _load_schematic_evidence_module()
    module.FACT_CACHE = tmp_path / "facts"
    module.FACT_CACHE.mkdir(parents=True, exist_ok=True)
    calls = []
    module.call_llm_json = lambda **kwargs: calls.append(json.loads(kwargs["user_prompt"])["evidence_type"]) or _task_result(calls[-1])
    pages = [
        {"page": 2, "text": "Pin assignment package VDD GPIO alternate function."},
        {"page": 3, "text": "Recommended operating conditions voltage current electrical characteristics."},
        {"page": 4, "text": "Bypass decoupling capacitor required."},
        {"page": 5, "text": "Typical application reference circuit schematic."},
    ]
    shared_document = {"document_hash": "sha256:shared-family-datasheet"}
    first = {"id": "mcu:a", "implementation_level": "bare_ic", "exact_part": "MCU-A", "datasheet_revision": "revA"}
    second = {"id": "mcu:b", "implementation_level": "bare_ic", "exact_part": "MCU-B", "datasheet_revision": "revB"}

    module._llm_extract_evidence(first, pages, shared_document)
    first_calls = len(calls)
    module._llm_extract_evidence(second, pages, shared_document)

    assert first_calls == 4
    assert len(calls) == 8, "a shared family datasheet must not cross-contaminate exact part/revision fact caches"
