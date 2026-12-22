from __future__ import annotations

from architecture.implementation_identity import architecture_part_identity
from architecture.pattern_compiler import compile_pattern_architecture, deterministic_pattern_selection
from electrical_design.part_resolution import (
    _query_for_component,
    _specific_architecture_identity,
    evaluate_hard_constraints,
    extract_hard_constraints,
)
from hardware_knowledge.adapters import component_requirement_from_legacy
from hardware_knowledge.models import IdentityMode, SelectionPolicy


def _fpv_prompt() -> str:
    return (
        "Build a 5-inch FPV drone with a 4S battery, four brushless motors, "
        "ExpressLRS, analog FPV video, and a lost-model beeper."
    )


def _block(selection: dict, block_id: str) -> dict:
    return next(item for item in selection["blocks"] if item["id"] == block_id)


def _component(architecture: dict, component_id: str) -> dict:
    return next(item for item in architecture["components"] if item["id"] == component_id)


def _material(architecture: dict, material_id: str) -> dict:
    return next(item for item in architecture["materials"] if item["id"] == material_id)


def test_user_selected_exact_part_remains_exact_required() -> None:
    prompt = "Build a flight controller using exactly STM32F405RGT6 with an IMU."
    selection = deterministic_pattern_selection(prompt)
    result = compile_pattern_architecture(prompt, selection)["architecture"]
    compute = _material(result, "compute")

    assert compute["exact_part"] == "STMicroelectronics STM32F405RGT6"
    assert compute["selection_policy"] == "EXACT_REQUIRED"
    assert compute["component_requirement"]["selection_policy"] == "EXACT_REQUIRED"
    assert compute["preferred_candidates"]
    assert all(item["locked"] is True for item in compute["preferred_candidates"])

    typed = component_requirement_from_legacy(compute)
    assert typed.selection_policy is SelectionPolicy.EXACT_REQUIRED
    assert typed.preferred_candidates[0].locked is True


def test_generic_architecture_emits_requirement_contract_with_preference() -> None:
    selection = deterministic_pattern_selection(_fpv_prompt())
    motor = _block(selection, "motor_bank")
    contract = motor["component_requirement"]

    assert contract["component_id"] == "motor_bank"
    assert contract["role"] == "motor_bank"
    assert contract["taxonomy"] == "generic_powered_peripheral"
    assert contract["quantity"] == 4
    assert contract["selection_policy"] == "PREFERRED_WITH_FALLBACK"
    assert contract["hard_constraints"]
    assert contract["required_proof"]
    assert contract["preferred_candidates"]

    typed = component_requirement_from_legacy(motor)
    assert typed.selection_policy is SelectionPolicy.PREFERRED_WITH_FALLBACK
    assert typed.quantity == 4
    assert typed.taxonomy == "generic_powered_peripheral"


def test_fpv_reference_choices_are_preferences_not_mandatory_implementations() -> None:
    selection = deterministic_pattern_selection(_fpv_prompt())
    motor = _block(selection, "motor_bank")
    esc = _block(selection, "esc")
    receiver = _block(selection, "radio_control_receiver")
    buzzer = _block(selection, "status_buzzer")

    assert motor["selection_policy"] == "PREFERRED_WITH_FALLBACK"
    assert esc["selection_policy"] == "PREFERRED_WITH_FALLBACK"
    assert receiver["selection_policy"] == "PREFERRED_WITH_FALLBACK"
    assert buzzer["selection_policy"] == "PREFERRED_WITH_FALLBACK"
    assert motor["preferred_candidates"][0]["identity"]["identity_mode"] == "FAMILY_VARIANT"
    assert esc["preferred_candidates"][0]["identity"]["identity_mode"] == "MANUFACTURER_PRODUCT_NUMBER"
    assert receiver["preferred_candidates"][0]["label"] == "RadioMaster RP1 ExpressLRS receiver"
    assert buzzer["preferred_candidates"][0]["label"].startswith("VIFLY Finder 2")


def test_preferred_family_variant_does_not_create_synthetic_mpn() -> None:
    prompt = _fpv_prompt()
    architecture = compile_pattern_architecture(prompt, deterministic_pattern_selection(prompt))["architecture"]
    motor = _material(architecture, "motor_bank")

    assert motor["exact_part"].startswith("T-Motor V2207V2-2550KV")  # legacy display compatibility
    assert motor["selection_policy"] == "PREFERRED_WITH_FALLBACK"
    assert motor["mpn"] == ""
    assert motor["manufacturer_part_number"] == "" if "manufacturer_part_number" in motor else True

    preferred_identity = motor["preferred_candidates"][0]["identity"]
    assert preferred_identity["identity_mode"] == IdentityMode.FAMILY_VARIANT.value
    assert preferred_identity["product_family"] == "V2207 V2"
    assert preferred_identity["variant_attributes"] == {"kv": 2550}
    assert not preferred_identity.get("mpn")

    # New requirement-first records must not be reinterpreted by architecture
    # normalization as a mandatory exact implementation.
    assert architecture_part_identity(motor) is None


def test_electrical_boundary_searches_requirement_not_preferred_label() -> None:
    prompt = _fpv_prompt()
    architecture = compile_pattern_architecture(prompt, deterministic_pattern_selection(prompt))["architecture"]
    motor = _component(architecture, "motor_bank")

    assert _specific_architecture_identity(motor) == ""
    query = _query_for_component(motor)
    assert "brushless" in query.casefold()
    assert "t-motor" not in query.casefold()



def test_preferred_identity_text_does_not_become_a_hidden_hard_constraint() -> None:
    prompt = _fpv_prompt()
    architecture = compile_pattern_architecture(prompt, deterministic_pattern_selection(prompt))["architecture"]
    motor = _component(architecture, "motor_bank")

    constraints = extract_hard_constraints(motor)
    assert "motor_kv" not in constraints
    assert constraints["motor_kv_min"] == 2300
    assert constraints["motor_kv_max"] == 2700

    alternate = {
        "manufacturer": "Alternative Motor Co",
        "mpn": "ALT-2400",
        "specifications": {
            "supply_voltage_min_v": 12.0,
            "supply_voltage_max_v": 18.0,
            "motor_kv": 2400,
            "motor_type": "brushless",
        },
    }
    assert evaluate_hard_constraints(alternate, constraints)["hard_constraint_pass"] is True

def test_fallback_constraints_remain_usable_when_preference_is_unavailable() -> None:
    selection = deterministic_pattern_selection(_fpv_prompt())
    motor = _block(selection, "motor_bank")
    constraints = {item["field"]: item["expected"] for item in motor["hard_constraints"]}

    replacement = {
        "manufacturer": "Alternative Motor Co",
        "mpn": "ALT-2500",
        "specifications": {
            "supply_voltage_min_v": 12.0,
            "supply_voltage_max_v": 18.0,
            "motor_kv": 2500,
            "motor_type": "brushless",
        },
    }
    result = evaluate_hard_constraints(replacement, constraints)
    assert result["hard_constraint_pass"] is True
    assert result["rejection_reasons"] == []


def test_same_requirement_can_be_satisfied_by_two_different_candidates() -> None:
    selection = deterministic_pattern_selection(_fpv_prompt())
    motor = _block(selection, "motor_bank")
    constraints = {item["field"]: item["expected"] for item in motor["hard_constraints"]}

    candidates = [
        {
            "manufacturer": "Motor Vendor A",
            "mpn": "A-2400",
            "specifications": {
                "supply_voltage_min_v": 12.0,
                "supply_voltage_max_v": 18.0,
                "motor_kv": 2400,
                "motor_type": "brushless",
            },
        },
        {
            "manufacturer": "Motor Vendor B",
            "mpn": "B-2600",
            "specifications": {
                "supply_voltage_min_v": 10.0,
                "supply_voltage_max_v": 20.0,
                "motor_kv": 2600,
                "motor_type": "brushless",
            },
        },
    ]

    results = [evaluate_hard_constraints(candidate, constraints) for candidate in candidates]
    assert [result["hard_constraint_pass"] for result in results] == [True, True]


def test_reference_preference_survives_architecture_payload_normalization() -> None:
    prompt = _fpv_prompt()
    architecture = compile_pattern_architecture(prompt, deterministic_pattern_selection(prompt))["architecture"]
    motor = _component(architecture, "motor_bank")

    assert motor["exact_part"].startswith("T-Motor V2207V2-2550KV")
    assert motor["selection_policy"] == "PREFERRED_WITH_FALLBACK"
    assert motor["component_requirement"]["preferred_candidates"]
    assert motor["selection_constraints"]["motor_kv_min"] == 2300
    assert motor["selection_constraints"]["motor_kv_max"] == 2700


def test_top_level_component_requirements_projection_is_explicit_and_deduplicated() -> None:
    prompt = _fpv_prompt()
    architecture = compile_pattern_architecture(prompt, deterministic_pattern_selection(prompt))["architecture"]

    requirements = architecture["component_requirements"]
    requirement_ids = [item["requirement_id"] for item in requirements]
    assert requirements
    assert len(requirement_ids) == len(set(requirement_ids))

    motor = next(item for item in requirements if item["component_id"] == "motor_bank")
    assert motor["selection_policy"] == "PREFERRED_WITH_FALLBACK"
    assert motor["quantity"] == 4
    assert {item["field"] for item in motor["hard_constraints"]} >= {
        "supply_voltage_v", "motor_type", "motor_kv_min", "motor_kv_max",
    }
    assert len(motor["preferred_candidates"]) == 1
    assert motor["preferred_candidates"][0]["identity"]["identity_mode"] == "FAMILY_VARIANT"
    assert not motor["preferred_candidates"][0]["identity"].get("mpn")


def test_top_level_component_requirements_survive_service_normalization() -> None:
    from architecture.service import normalize_architecture_response

    prompt = _fpv_prompt()
    result = compile_pattern_architecture(prompt, deterministic_pattern_selection(prompt))
    normalized = normalize_architecture_response(result)["architecture"]

    motor = next(item for item in normalized["component_requirements"] if item["component_id"] == "motor_bank")
    assert motor["selection_policy"] == "PREFERRED_WITH_FALLBACK"
    assert motor["preferred_candidates"][0]["identity"]["identity_mode"] == "FAMILY_VARIANT"
    assert {item["field"]: item["expected"] for item in motor["hard_constraints"]}["motor_kv_min"] == 2300
    assert {item["field"]: item["expected"] for item in motor["hard_constraints"]}["motor_kv_max"] == 2700


def test_canonical_bom_projection_retains_requirement_contract_fields() -> None:
    from architecture.canonical_pipeline import build_bom_items

    component = {
        "id": "motor_bank",
        "label": "Propulsion motors",
        "kind": "actuator",
        "quantity": 4,
        "canonical_bom_item_id": "motor_bank",
        "selection_policy": "PREFERRED_WITH_FALLBACK",
        "preferred_candidates": [{
            "candidate_id": "reference_motor",
            "label": "Reference motor family",
            "locked": False,
        }],
        "selection_constraints": {"motor_kv_min": 2300, "motor_kv_max": 2700},
        "hard_constraints": [
            {"constraint_id": "kv_min", "field": "motor_kv_min", "operator": "GTE", "expected": 2300},
            {"constraint_id": "kv_max", "field": "motor_kv_max", "operator": "LTE", "expected": 2700},
        ],
        "required_proof": [{"requirement_id": "kv_proof", "proof_type": "motor_kv_rating", "mandatory": True}],
        "taxonomy": "brushless_dc_motor",
        "component_requirement": {
            "requirement_id": "requirement_motor_bank",
            "component_id": "motor_bank",
            "role": "propulsion_motor",
            "taxonomy": "brushless_dc_motor",
            "component_class": "brushless_dc_motor",
            "quantity": 4,
            "hard_constraints": [
                {"constraint_id": "kv_min", "field": "motor_kv_min", "operator": "GTE", "expected": 2300},
                {"constraint_id": "kv_max", "field": "motor_kv_max", "operator": "LTE", "expected": 2700},
            ],
            "soft_constraints": [],
            "required_proof": [{"requirement_id": "kv_proof", "proof_type": "motor_kv_rating", "mandatory": True}],
            "preferred_candidates": [{"candidate_id": "reference_motor", "label": "Reference motor family", "locked": False}],
            "selection_policy": "PREFERRED_WITH_FALLBACK",
        },
    }

    row = build_bom_items([component])[0]
    assert row["selection_policy"] == "PREFERRED_WITH_FALLBACK"
    assert row["selection_constraints"] == {"motor_kv_min": 2300, "motor_kv_max": 2700}
    assert row["component_requirement"]["role"] == "propulsion_motor"
    assert row["component_requirement"]["preferred_candidates"][0]["candidate_id"] == "reference_motor"
