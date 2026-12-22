from __future__ import annotations

from architecture import service
from architecture.blocker_resolvers import (
    get_blocker_resolver,
    resolve_power_voltage_domain_contract,
)
from architecture.pattern_compiler import (
    compile_pattern_architecture,
    deterministic_pattern_selection,
    normalize_pattern_selection,
)


FPV_4S_LIPO = """
Design a complete 5-inch FPV quadcopter for freestyle flying. Use a 4S LiPo
battery, four brushless motors, a 4-in-1 ESC, an STM32F405 flight controller,
ExpressLRS, and analog FPV video.
"""


def _blocking_codes(result: dict, prompt: str) -> list[str]:
    issues = service.collect_architecture_issues_isolated(
        result,
        [{"role": "user", "content": prompt}],
    )
    return [
        str(item.get("code") or item.get("rule_id") or "")
        for item in issues
        if isinstance(item, dict)
        and bool(item.get("blocking", item.get("severity") == "structural_blocker"))
    ]


def test_4s_lipo_notation_compiles_pack_voltage_instead_of_one_cell_voltage():
    selection = deterministic_pattern_selection(FPV_4S_LIPO)
    assert selection["power"]["pattern"] == "battery_regulated"
    assert selection["power"]["input_voltage_v"] == 14.8
    assert selection["power"]["exact_source"].startswith("4S LiPo")

    esc = next(block for block in selection["blocks"] if block.get("pattern") == "brushless_motor_esc")
    assert esc["supply_voltage_v"] == 14.8

    result = service.normalize_architecture_response(
        compile_pattern_architecture(FPV_4S_LIPO, selection)
    )
    assert "POWER.VOLTAGE_INCOMPATIBLE" not in _blocking_codes(result, FPV_4S_LIPO)


def test_locked_4s_lipo_intent_overrides_sparse_one_cell_model_power_selection():
    raw = deterministic_pattern_selection(FPV_4S_LIPO)
    raw["power"].update({
        "input_voltage_v": 3.7,
        "exact_source": "Protected single-cell Li-ion battery",
    })
    for block in raw["blocks"]:
        if block.get("pattern") == "brushless_motor_esc":
            block["supply_voltage_v"] = 7.4

    normalized = normalize_pattern_selection(raw, FPV_4S_LIPO)
    assert normalized["power"]["input_voltage_v"] == 14.8
    assert normalized["power"]["exact_source"].startswith("4S LiPo")
    esc = next(block for block in normalized["blocks"] if block.get("pattern") == "brushless_motor_esc")
    assert esc["supply_voltage_v"] == 14.8


def test_series_battery_normalization_updates_compiler_power_source_interface():
    result = service.normalize_architecture_response({
        "mode": "architecture",
        "architecture": {
            "title": "4S pack normalization",
            "materials": [],
            "connections": [],
            "components": [{
                "id": "battery",
                "label": "4S LiPo battery",
                "type": "Power Source",
                "category": "Power Source",
                "voltage": "3.7 V",
                "pins": ["BAT+", "BAT-"],
                "typed_interfaces": [
                    {
                        "id": "battery_pos",
                        "name": "BAT+",
                        "pin": "BAT+",
                        "kind": "power_source",
                        "interface_kind": "power_source",
                        "direction": "output",
                        "source": "pattern_compiler",
                        "voltage_domain": 3.7,
                        "operating_voltage_domain": 3.7,
                        "provided_properties": {"voltage_v": 3.7},
                    },
                    {
                        "id": "battery_neg",
                        "name": "BAT-",
                        "pin": "BAT-",
                        "kind": "ground",
                        "interface_kind": "ground",
                        "direction": "passive",
                        "source": "pattern_compiler",
                        "voltage_domain": 0.0,
                    },
                ],
            }],
        },
    })
    battery = result["architecture"]["components"][0]
    assert battery["pack_series_cells"] == 4
    assert battery["pack_nominal_voltage_v"] == 14.8
    positive = next(item for item in battery["typed_interfaces"] if item["id"] == "battery_pos")
    assert positive["operating_voltage_domain"] == {
        "min_v": 12.0,
        "nominal_v": 14.8,
        "max_v": 16.8,
    }
    assert positive["provided_properties"]["voltage_v"] == 14.8


def test_voltage_blocker_resolver_repairs_only_derived_compiler_pack_contracts():
    architecture = {
        "canonical_requirements": [{"value": "Use a 4S LiPo battery"}],
        "components": [
            {
                "id": "operating_source",
                "label": "LiPo battery",
                "type": "Power Source",
                "capabilities": ["power_source", "battery"],
                "voltage": "3.7 V",
                "typed_interfaces": [{
                    "id": "source_pos",
                    "name": "BAT+",
                    "kind": "power_source",
                    "interface_kind": "power_source",
                    "direction": "output",
                    "source": "pattern_compiler",
                    "voltage_domain": 3.7,
                    "operating_voltage_domain": 3.7,
                    "provided_properties": {"voltage_v": 3.7},
                }],
            },
            {
                "id": "esc",
                "label": "4-in-1 ESC",
                "type": "Driver",
                "capabilities": ["driver", "power_switching"],
                "material_evidence": "BLHeli_32-compatible 4-in-1 ESC rated for the selected battery and motor current",
                "voltage": "7.4 V",
                "typed_interfaces": [{
                    "id": "esc_vin",
                    "name": "VBAT",
                    "kind": "power_input",
                    "interface_kind": "power_input",
                    "direction": "input",
                    "source": "pattern_compiler",
                    "voltage_domain": 7.4,
                    "operating_voltage_domain": 7.4,
                    "required_properties": {"voltage_v": 7.4},
                }],
            },
        ],
        "connections": [{
            "id": "operating_source_to_esc_operating_positive",
            "from": "operating_source",
            "to": "esc",
            "from_interface_id": "source_pos",
            "to_interface_id": "esc_vin",
            "classification": "positive_power",
            "wire_kind": "positive_power",
        }],
        "materials": [],
    }
    finding = {
        "code": "POWER.VOLTAGE_INCOMPATIBLE",
        "rule_id": "POWER.VOLTAGE_INCOMPATIBLE",
        "subject_id": "operating_source_to_esc_operating_positive",
        "affected_ids": ["operating_source", "esc"],
    }
    outcome = resolve_power_voltage_domain_contract(architecture, finding)
    assert outcome.changed is True
    assert outcome.status == "applied"
    source = next(item for item in outcome.architecture["components"] if item["id"] == "operating_source")
    esc = next(item for item in outcome.architecture["components"] if item["id"] == "esc")
    assert source["typed_interfaces"][0]["operating_voltage_domain"]["nominal_v"] == 14.8
    assert esc["typed_interfaces"][0]["operating_voltage_domain"]["nominal_v"] == 14.8

    spec = get_blocker_resolver("POWER.VOLTAGE_INCOMPATIBLE")
    assert spec is not None
    assert spec.default_repairability == "deterministic"
    assert spec.fallback_tier == "topology_regeneration"
