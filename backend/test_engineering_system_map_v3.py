from __future__ import annotations

from copy import deepcopy

from domain.system_model import (
    SYSTEM_MODEL_VERSION,
    derive_architecture_health,
    migrate_architecture_to_system_model,
    project_system_map,
    validate_system_model,
)


def architecture_fixture() -> dict:
    return {
        "title": "Generic autonomous product",
        "architecture_revision": 3,
        "planning_contract": {
            "requirements": [
                {
                    "id": "req_runtime",
                    "statement": "Operate for at least two hours.",
                    "subject": "runtime",
                    "operator": ">=",
                    "value": 2,
                    "unit": "h",
                    "source": "user",
                    "verification_method": "test",
                }
            ]
        },
        "components": [
            {
                "id": "battery",
                "label": "Battery pack",
                "role": "Primary energy store",
                "domain": "electrical",
                "selection_rationale": "Provides the required system energy.",
            },
            {
                "id": "controller",
                "label": "STM32 controller",
                "role": "Main control computer",
                "domain": "electrical",
                "selection_rationale": "Provides the required processing and peripherals.",
            },
            {
                "id": "frame",
                "label": "Structural frame",
                "role": "Supports and locates system components",
                "domain": "mechanical",
                "selection_rationale": "Provides the required structural envelope.",
            },
        ],
        "connections": [
            {
                "id": "battery_to_controller",
                "from_component_id": "battery",
                "to_component_id": "controller",
                "kind": "power",
                "label": "VBAT power",
                "nominal_voltage": 24,
                "connector": "XT30",
            }
        ],
    }


def test_legacy_project_normalizes_into_richer_canonical_model():
    model, diagnostics = migrate_architecture_to_system_model(architecture_fixture(), revision=3)

    assert model["schema_version"] == SYSTEM_MODEL_VERSION
    assert diagnostics["validation"]["valid"] is True
    assert model["requirements"]
    assert model["functions"]
    assert model["subsystems"]
    assert model["components"]
    assert model["software_elements"]
    assert model["interfaces"]
    assert all(component.get("subsystem_ids") for component in model["components"])
    assert any(element.get("execution_target") == "controller" for element in model["software_elements"])
    assert validate_system_model(model)["valid"] is True


def test_system_map_is_projection_of_canonical_model_with_all_internal_views_data():
    model, _ = migrate_architecture_to_system_model(architecture_fixture(), revision=3)
    projection = project_system_map(model)

    assert projection["version"] == 2
    assert projection["system_revision"] == 3
    assert {item["id"] for item in projection["requirements"]} == {item["id"] for item in model["requirements"]}
    assert {item["id"] for item in projection["functions"]} == {item["id"] for item in model["functions"]}
    assert {item["id"] for item in projection["subsystems"]} == {item["id"] for item in model["subsystems"]}
    assert {item["id"] for item in projection["components"]} == {item["id"] for item in model["components"]}
    assert {item["id"] for item in projection["software_elements"]} == {item["id"] for item in model["software_elements"]}
    assert {item["id"] for item in projection["interfaces"]} == {item["id"] for item in model["interfaces"]}
    assert projection["nodes"]
    assert projection["relationships"]
    assert projection["architecture_health"]


def test_architecture_health_classifies_incomplete_interfaces_without_mutating_model():
    model, _ = migrate_architecture_to_system_model(architecture_fixture(), revision=3)
    broken = deepcopy(model)
    broken["interfaces"].append({
        "id": "missing_endpoint",
        "interface_type": "digital_bus",
        "from_component_id": "controller",
        "protocol": "",
    })
    before = deepcopy(broken)

    health = derive_architecture_health(broken)

    assert any(item["code"] == "ARCH.INTERFACE_ENDPOINT_MISSING" and item["severity"] == "blocking" for item in health["findings"])
    assert any(item["code"] == "ARCH.DIGITAL_INTERFACE_PROTOCOL_MISSING" for item in health["findings"])
    assert broken == before


def test_saved_model_reload_preserves_ids_and_links():
    model, _ = migrate_architecture_to_system_model(architecture_fixture(), revision=3)
    saved = deepcopy(model)
    reloaded, _ = migrate_architecture_to_system_model({"system_model": saved}, revision=3)

    assert {item["id"] for item in reloaded["requirements"]} == {item["id"] for item in saved["requirements"]}
    assert {item["id"] for item in reloaded["components"]} == {item["id"] for item in saved["components"]}
    assert {item["id"] for item in reloaded["interfaces"]} == {item["id"] for item in saved["interfaces"]}
    assert reloaded["revision_history"] == saved["revision_history"]
