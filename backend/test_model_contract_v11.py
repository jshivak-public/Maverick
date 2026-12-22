from __future__ import annotations

from pathlib import Path

from architecture import service
from architecture.model_contract import (
    evaluate_model_contract,
    load_cached_model_contract,
    model_contract_cache_key,
    normalize_model_contract,
    save_cached_model_contract,
)


def _raw_contract():
    return {
        "contract_id": "original_device_plan",
        "scope_summary": "An original model-selected hardware scope.",
        "assumptions": ["The planning model selected this scope."],
        "requirements": [
            {
                "id": "function_alpha",
                "description": "perform alpha",
                "required": True,
                "minimum_quantity": 1,
                "acceptance_evidence": "a live component implements alpha",
            },
            {
                "id": "function_beta",
                "description": "perform beta",
                "required": True,
                "minimum_quantity": 1,
                "acceptance_evidence": "a live component implements beta",
            },
        ],
        "relationships": [
            {
                "id": "alpha_to_beta",
                "description": "alpha reaches beta",
                "required": True,
                "from_requirement_ids": ["function_alpha"],
                "to_requirement_ids": ["function_beta"],
                "minimum_count": 1,
                "directional": True,
                "allow_colocated": False,
                "acceptance_evidence": "one mapped live relationship",
            }
        ],
        "constraints": [],
        "verification_targets": [],
        "open_questions": [],
    }


def test_contract_cache_is_prompt_and_context_sensitive(tmp_path):
    first = model_contract_cache_key("make a device", {"canvas": []})
    second = model_contract_cache_key("make a device", {"canvas": ["existing"]})
    third = model_contract_cache_key("make another device", {"canvas": []})
    assert first != second
    assert first != third

    contract, errors = normalize_model_contract(_raw_contract(), "make a device")
    assert errors == []
    save_cached_model_contract(str(tmp_path), first, contract)
    loaded = load_cached_model_contract(str(tmp_path), first, "make a device")
    assert loaded is not None
    assert loaded["contract_id"] == "original_device_plan"


def test_model_contract_normalization_recovers_architecture_wrapper():
    wrapped = {
        "mode": "maverick_architecture",
        "message": "Planning complete",
        "questions": [],
        "architecture": _raw_contract(),
    }

    contract, errors = normalize_model_contract(wrapped, "make a device")

    assert errors == []
    assert contract["contract_id"] == "original_device_plan"
    assert contract["scope_summary"] == "An original model-selected hardware scope."
    assert [item["id"] for item in contract["requirements"]] == [
        "function_alpha",
        "function_beta",
    ]


def test_planning_service_accepts_legacy_wrapped_contract(tmp_path, monkeypatch):
    wrapped_response = {
        "mode": "maverick_architecture",
        "message": "Planning complete",
        "questions": [],
        "architecture": _raw_contract(),
    }

    monkeypatch.setattr(service, "ENABLE_MODEL_CONTRACT_CACHE", False)
    monkeypatch.setattr(service, "ENABLE_MODEL_PLAN_CRITIC", False)
    monkeypatch.setattr(
        service,
        "call_llm_json",
        lambda *args, **kwargs: __import__("json").dumps(wrapped_response),
    )

    contract = service.plan_architecture_requirements(
        "make a device",
        request_context={"current_canvas": {}, "recent_conversation": []},
    )

    assert contract["contract_id"] == "original_device_plan"
    assert len(contract["requirements"]) == 2
    assert contract["cache_hit"] is False


def test_service_reuses_cached_model_contract_without_new_llm_call(tmp_path, monkeypatch):
    prompt = "make a completely original device"
    context = {"current_canvas": {}, "recent_conversation": []}
    cache_key = model_contract_cache_key(prompt, context)
    contract, errors = normalize_model_contract(_raw_contract(), prompt)
    assert errors == []
    save_cached_model_contract(str(tmp_path), cache_key, contract)

    monkeypatch.setattr(service, "MODEL_CONTRACT_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(service, "ENABLE_MODEL_CONTRACT_CACHE", True)
    monkeypatch.setattr(service, "call_llm_json", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("LLM should not be called")))

    loaded = service.plan_architecture_requirements(prompt, request_context=context)
    assert loaded["cache_hit"] is True
    assert loaded["contract_id"] == "original_device_plan"


def test_colocated_relationship_is_supported_only_when_model_allows_it():
    raw = _raw_contract()
    raw["relationships"][0]["allow_colocated"] = True
    contract, errors = normalize_model_contract(raw, "make a device")
    assert errors == []
    architecture = {
        "components": [
            {
                "id": "integrated_module",
                "quantity": 1,
                "requirement_ids": ["function_alpha", "function_beta"],
            }
        ],
        "connections": [],
    }
    failures, metrics = evaluate_model_contract(architecture, contract)
    assert failures == []
    assert metrics["relationship_counts"]["alpha_to_beta"] == 1


def test_normalization_preserves_model_contract_mapping_ids():
    raw = {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": {
            "title": "Original device",
            "summary": "test",
            "difficulty": "Beginner",
            "estimated_build_time": "1 hour",
            "assumptions": [],
            "materials": [
                {
                    "id": "module_a",
                    "name": "Module A",
                    "category": "Other",
                    "quantity": 1,
                    "required": True,
                    "exact_part": "Module A",
                    "why": "test",
                    "notes": "",
                    "requirement_ids": ["function_alpha"],
                }
            ],
            "components": [
                {
                    "id": "module_a",
                    "label": "Module A",
                    "type": "Other",
                    "layer": "other",
                    "role": "alpha",
                    "part_id": "module_a",
                    "voltage": "",
                    "interfaces": ["out"],
                    "pins": ["OUT"],
                    "requirement_ids": ["function_alpha"],
                },
                {
                    "id": "module_b",
                    "label": "Module B",
                    "type": "Other",
                    "layer": "other",
                    "role": "beta",
                    "part_id": "module_a",
                    "voltage": "",
                    "interfaces": ["in"],
                    "pins": ["IN"],
                    "requirement_ids": ["function_beta"],
                },
            ],
            "connections": [
                {
                    "id": "a_to_b",
                    "from": "module_a",
                    "to": "module_b",
                    "label": "LINK",
                    "interface": "link",
                    "wire_kind": "data",
                    "from_pin": "OUT",
                    "to_pin": "IN",
                    "wire": "wire",
                    "description": "link",
                    "relationship_ids": ["alpha_to_beta"],
                }
            ],
            "workflow_steps": [],
            "safety_notes": [],
            "next_steps": [],
            "validation_requirements": [],
        },
    }
    normalized = service.normalize_architecture_response(raw)["architecture"]
    component = next(item for item in normalized["components"] if item["id"] == "module_a")
    connection = next(item for item in normalized["connections"] if item["id"] == "a_to_b")
    assert component["requirement_ids"] == ["function_alpha"]
    assert connection["relationship_ids"] == ["alpha_to_beta"]


def test_production_contract_files_contain_no_prompt_specific_profiles():
    architecture_dir = Path(service.__file__).resolve().parent
    production_authority_files = [
        architecture_dir / "service.py",
        architecture_dir / "model_contract.py",
        architecture_dir / "intent_contract.py",
        architecture_dir / "design_intent.py",
    ]
    text = "\n".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for path in production_authority_files
    )
    forbidden = [
        "PROFILES =",
        '"multirotor_drone"',
        '"bluetooth_speaker"',
        '"line_following_robot"',
        '"can_data_logger"',
    ]
    for value in forbidden:
        assert value not in text

    service_source = (architecture_dir / "service.py").read_text(encoding="utf-8")
    assert "from .pattern_compiler import" not in service_source
    assert 'ARCHITECTURE_SYNTHESIS_MODE", "model_authored"' in service_source


def test_legacy_prompt_topology_guards_are_not_used_in_production():
    source = Path(service.__file__).read_text(encoding="utf-8", errors="ignore")
    forbidden_calls = [
        "supplemental_issues.extend(validate_prompt_intent_alignment",
        "supplemental_issues.extend(validate_io_chain_generic",
        "supplemental_issues.extend(validate_user_functional_chain",
        "for issue in validate_prompt_intent_alignment",
        "for issue in validate_io_chain_generic",
        "for issue in validate_user_functional_chain",
    ]
    for value in forbidden_calls:
        assert value not in source

    assert service.validate_prompt_intent_alignment({}, []) == []
    assert service.validate_io_chain_generic({}, []) == []
    assert service.validate_user_functional_chain({}, []) == []


def test_model_quality_guard_does_not_infer_topology_from_prompt_keywords():
    result = {
        "mode": "architecture",
        "architecture": {
            "materials": [],
            "components": [],
            "connections": [],
        },
    }
    issues = service.validate_model_quality_guard(
        result,
        [{"role": "user", "content": "connect an external source to an output"}],
    )
    assert not any("functional signal path" in str(issue).lower() for issue in issues)


def test_model_planning_cannot_be_silently_zero_token_disabled():
    assert service.ARCHITECTURE_PLANNING_MAX_TOKENS >= 1000


def test_production_source_has_no_project_architecture_profiles_or_keyword_templates():
    architecture_dir = Path(service.__file__).resolve().parent
    production_authority_files = [
        architecture_dir / "service.py",
        architecture_dir / "model_contract.py",
        architecture_dir / "intent_contract.py",
        architecture_dir / "design_intent.py",
    ]
    production = "\n".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for path in production_authority_files
    ).lower()
    forbidden = [
        "profiles =",
        "multirotor_drone",
        "bluetooth_speaker",
        "line_following_robot",
        "can_data_logger",
        "build me a drone",
        "bluetooth speaker",
        "can bus data logger",
        "line-following robot",
    ]
    for value in forbidden:
        assert value not in production
