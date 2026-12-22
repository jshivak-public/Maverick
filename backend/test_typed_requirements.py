from __future__ import annotations

from copy import deepcopy

from architecture.model_contract import MODEL_CONTRACT_SCHEMA, normalize_model_contract
from domain.requirements import normalize_requirement, requirement_specifications
from domain.system_model import commit_system_model
from system_patch import apply_system_patch_transaction, parse_change_intent, preview_requirement_change
from test_system_patch import rover_architecture


def _typed_contract():
    return {
        "contract_id": "typed_rover_contract",
        "scope_summary": "Typed rover requirements.",
        "assumptions": [],
        "requirements": [
            {
                "id": "req_payload",
                "category": "performance",
                "subject": "payload_capacity",
                "operator": ">=",
                "value": 40,
                "unit": "lb",
                "tolerance": 0,
                "priority": "required",
                "source": "user",
                "description": "Carry at least 40 pounds",
                "verification_method": "load_test",
                "acceptance_criteria": {
                    "duration_minutes": 30,
                    "maximum_deflection_mm": 5,
                },
                "required": True,
                "minimum_quantity": 1,
            },
            {
                "id": "req_runtime",
                "category": "performance",
                "subject": "operating_runtime",
                "operator": ">=",
                "value": 2,
                "unit": "hour",
                "tolerance": 0,
                "priority": "required",
                "source": "user",
                "description": "Operate for two hours",
                "verification_method": "runtime_test",
                "acceptance_criteria": {"minimum_duration_hours": 2},
                "required": True,
                "minimum_quantity": 1,
            },
        ],
        "relationships": [
            {
                "id": "payload_uses_runtime",
                "description": "Payload operation consumes the runtime energy budget.",
                "required": True,
                "from_requirement_ids": ["req_runtime"],
                "to_requirement_ids": ["req_payload"],
                "minimum_count": 1,
                "directional": True,
                "allow_colocated": False,
                "acceptance_evidence": "A traced power relationship exists.",
            }
        ],
        "constraints": [],
        "verification_targets": [],
        "open_questions": [],
    }


def test_model_contract_schema_requires_machine_readable_requirement_condition():
    required = set(MODEL_CONTRACT_SCHEMA["properties"]["requirements"]["items"]["required"])
    assert {
        "category", "subject", "operator", "value", "unit", "tolerance",
        "priority", "source", "verification_method", "acceptance_criteria",
    } <= required


def test_typed_contract_normalizes_without_recovering_values_from_description():
    raw = _typed_contract()
    raw["requirements"][0]["description"] = "Authoritative payload target"
    contract, errors = normalize_model_contract(raw, "Build a rover")
    assert errors == []
    payload = contract["requirements"][0]
    assert payload["subject"] == "payload_capacity"
    assert payload["operator"] == ">="
    assert payload["value"] == 40
    assert payload["unit"] == "lb"
    assert payload["acceptance_criteria"]["maximum_deflection_mm"] == 5


def test_legacy_requirement_is_migrated_once_to_typed_condition_and_projection_aliases():
    requirement = normalize_requirement({
        "id": "req_budget",
        "description": "Keep the build under $1,000",
        "maximum_cost_usd": 1000,
        "required": True,
    })
    assert requirement["subject"] == "project_cost"
    assert requirement["operator"] == "<="
    assert requirement["value"] == 1000
    assert requirement["unit"] == "USD"
    specifications = requirement_specifications(requirement)
    assert specifications["value"] == 1000
    assert specifications["maximum_cost_usd"] == 1000
    assert specifications["budget_usd"] == 1000


def test_change_intent_uses_typed_values_even_when_description_has_no_number():
    architecture = rover_architecture()
    payload = architecture["planning_contract"]["requirements"][0]
    payload.clear()
    payload.update({
        "id": "req_payload",
        "category": "performance",
        "subject": "payload_capacity",
        "operator": ">=",
        "value": 20,
        "unit": "lb",
        "tolerance": 0,
        "priority": "required",
        "source": "user",
        "description": "Authoritative payload target",
        "verification_method": "load_test",
        "acceptance_criteria": {},
        "required": True,
        "minimum_quantity": 1,
    })

    intent = parse_change_intent(
        "Increase payload to 40 pounds while keeping runtime at two hours.",
        architecture,
    )
    assert intent["handled"] is True
    assert intent["old_value"] == 20
    assert intent["new_value"] == 40
    assert intent["requirement_operations"] == [
        {
            "op": "set_requirement",
            "requirement_id": "req_payload",
            "subject": "payload_capacity",
            "operator": ">=",
            "value": 40,
            "unit": "lb",
            "tolerance": 0,
            "old_value": 20,
        }
    ]
    assert any(item["requirement_id"] == "req_runtime" and item["value"] == 2 for item in intent["preserved_constraints"])


def test_generic_typed_cost_requirement_patch_commits_without_cost_specific_field_logic():
    architecture = rover_architecture()
    preview = preview_requirement_change(architecture, "Lower the project cost limit to $900.")
    assert preview["handled"] is True
    assert preview["intent"]["change_kind"] == "typed_requirement"
    operation = next(item for item in preview["system_patch"]["operations"] if item["op"] == "set_requirement")
    assert operation["subject"] == "project_cost"
    assert operation["value"] == 900
    assert operation["unit"] == "USD"

    result = apply_system_patch_transaction(
        architecture,
        preview["system_patch"],
        preview["impact_analysis"],
        current_revision=12,
    )
    assert result["ok"] is True
    updated = next(
        item for item in result["architecture"]["planning_contract"]["requirements"]
        if item["id"] == "req_budget"
    )
    assert updated["subject"] == "project_cost"
    assert updated["value"] == 900
    assert updated["maximum_cost_usd"] == 900


def test_canonical_system_model_projects_typed_requirements_to_system_map():
    architecture = rover_architecture()
    model, diagnostics = commit_system_model(architecture, revision=13)
    assert diagnostics["validation"]["valid"] is True
    payload = next(item for item in model["requirements"] if item["id"] == "req_payload")
    node = next(item for item in architecture["system_map"]["nodes"] if item["id"] == "req_payload")
    assert payload["subject"] == "payload_capacity"
    assert payload["value"] == 20
    assert node["kind"] == "typed_requirement"
    assert node["specifications"]["subject"] == "payload_capacity"
    assert node["specifications"]["value"] == 20
