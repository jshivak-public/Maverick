from __future__ import annotations

from electrical_design.models import ImplementationClass
from electrical_design.part_resolution import (
    _candidate_resolution_complete,
    evaluate_hard_constraints,
    extract_hard_constraints,
)
from electrical_design.realization import classify_component


def test_architecture_logical_terminal_inventory_is_not_a_hard_part_selection_interface_constraint():
    component = {
        "id": "logic_regulator",
        "type": "Regulator",
        "interfaces": ["VIN", "GND", "VOUT"],
        "typed_interfaces": [
            {"id": "vin", "name": "VIN", "role": "power_input"},
            {"id": "gnd", "name": "GND", "role": "ground"},
            {"id": "vout", "name": "VOUT", "role": "power_source"},
        ],
    }

    constraints = extract_hard_constraints(component)

    assert "interfaces" not in constraints


def test_explicit_selection_interface_constraint_remains_authoritative():
    component = {
        "id": "communications_device",
        "interfaces": ["VCC", "GND", "TX", "RX"],
        "selection_constraints": {"interfaces": ["uart"]},
    }

    assert extract_hard_constraints(component)["interfaces"] == ["uart"]


def test_direct_required_interface_remains_authoritative_but_pin_aliases_do_not():
    component = {
        "id": "communications_device",
        "interfaces": ["VCC", "GND", "TX", "RX"],
        "required_interface": "uart",
    }

    assert extract_hard_constraints(component)["interfaces"] == ["uart"]


def test_evidenced_candidate_is_not_held_unresolved_by_architecture_terminal_aliases():
    constraints = extract_hard_constraints({
        "id": "input_protection",
        "interfaces": ["VIN", "GND", "VPROTECTED"],
    })
    candidate = {
        "implementation_proof": {"complete": True},
        "hard_constraint_pass": None,
        "hard_constraint_count": 3,
        "unverified_constraints": ["interfaces"],
    }

    evaluation = evaluate_hard_constraints(candidate, constraints)
    candidate.update(evaluation)

    assert evaluation["hard_constraint_pass"] is True
    assert evaluation["hard_constraint_count"] == 0
    assert evaluation["unverified_constraints"] == []
    assert _candidate_resolution_complete(candidate) is True


def test_concrete_semiconductor_mpn_is_bare_ic_before_package_hydration():
    for component in (
        {
            "id": "logic_converter",
            "type": "Regulator",
            "manufacturer": "Texas Instruments",
            "mpn": "TLV75533PDBVR",
            "exact_part": "Texas Instruments TLV75533PDBVR",
        },
        {
            "id": "controller",
            "type": "Controller",
            "manufacturer": "STMicroelectronics",
            "mpn": "STM32F405RGT6",
            "exact_part": "STMicroelectronics STM32F405RGT6",
        },
        {
            "id": "watchdog",
            "type": "Sensor",
            "label": "Hardware watchdog timer",
            "role": "Detect loss of firmware watchdog service",
            "manufacturer": "Texas Instruments",
            "mpn": "TPS3431SDRBR",
            "exact_part": "Texas Instruments TPS3431SDRBR",
        },
    ):
        role = classify_component(component, architecture_revision_id="arch:1")
        assert role["implementation_class"] == ImplementationClass.BARE_IC.value
        assert role["requires_internal_circuit_synthesis"] is True


def test_commercial_module_with_mpn_stays_module_not_bare_ic():
    component = {
        "id": "gnss",
        "type": "Communication",
        "label": "GNSS receiver module",
        "manufacturer": "u-blox",
        "mpn": "MAX-M10S-00B",
        "exact_part": "u-blox MAX-M10S-00B module",
    }

    role = classify_component(component, architecture_revision_id="arch:1")

    assert role["implementation_class"] == ImplementationClass.PREBUILT_MODULE.value
    assert role["requires_internal_circuit_synthesis"] is False


def test_reference_compiler_outputs_do_not_turn_logical_pins_into_selection_constraints():
    from architecture.pattern_compiler import compile_pattern_architecture, deterministic_pattern_selection
    from test_architecture_pattern_compiler import DRONE_PROMPT
    from electrical_design.realization import collect_realization_components

    protected_prompt = DRONE_PROMPT + " Add reverse polarity protection and TVS input protection."
    source = compile_pattern_architecture(protected_prompt, deterministic_pattern_selection(protected_prompt))
    components = {item["id"]: item for item in collect_realization_components(source["architecture"])}

    for component_id in (
        "input_protection",
        "logic_converter",
        "sensor_converter",
        "primary_controller",
        "gnss_receiver",
        "fpv_camera",
    ):
        constraints = extract_hard_constraints(components[component_id])
        assert "interfaces" not in constraints, (component_id, constraints)

    assert classify_component(components["logic_converter"], architecture_revision_id="arch:compiler")["implementation_class"] == ImplementationClass.BARE_IC.value
    assert classify_component(components["sensor_converter"], architecture_revision_id="arch:compiler")["implementation_class"] == ImplementationClass.BARE_IC.value
    assert classify_component(components["primary_controller"], architecture_revision_id="arch:compiler")["implementation_class"] == ImplementationClass.BARE_IC.value
    assert classify_component(components["hardware_watchdog"], architecture_revision_id="arch:compiler")["implementation_class"] == ImplementationClass.BARE_IC.value
    assert classify_component(components["gnss_receiver"], architecture_revision_id="arch:compiler")["implementation_class"] == ImplementationClass.PREBUILT_MODULE.value


def test_reference_compiler_input_protection_is_a_split_selection_requirement_not_a_composite_exact_product():
    from architecture.pattern_compiler import compile_pattern_architecture, deterministic_pattern_selection
    from electrical_design.selection_contract import expand_composite_requirement_source
    from test_architecture_pattern_compiler import DRONE_PROMPT

    protected_prompt = DRONE_PROMPT + " Add reverse polarity protection and TVS input protection."
    source = compile_pattern_architecture(protected_prompt, deterministic_pattern_selection(protected_prompt))
    architecture = source["architecture"]
    components = {item["id"]: item for item in architecture.get("components") or []}
    protection = components["input_protection"]

    assert protection.get("exact_part") in (None, "")
    assert protection.get("mpn") in (None, "")
    assert protection.get("manufacturer") in (None, "")
    assert protection.get("part_search_query") == "high-current reverse polarity MOSFET + TVS transient voltage suppressor"

    expanded = expand_composite_requirement_source(architecture)
    expanded_components = {item["id"]: item for item in expanded.get("components") or []}
    assert "input_protection" not in expanded_components
    assert {"input_protection__mosfet", "input_protection__tvs"}.issubset(expanded_components)
    assert "input_protection__diode" not in expanded_components
    assert "input_protection__fuse" not in expanded_components
    for component_id in ("input_protection__mosfet", "input_protection__tvs"):
        item = expanded_components[component_id]
        assert item.get("exact_part") in (None, "")
        assert item.get("implementation_requirement", {}).get("requires_product_selection") is True
