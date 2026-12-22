from __future__ import annotations

from copy import deepcopy

from architecture.electronic_engine import run_electronic_engine
from architecture.electronic_rules import validate_electronic_architecture
from architecture.implementation_identity import (
    COMPOSITE_RULE_ID,
    analyze_implementation_identity,
    find_composite_implementation_identities,
    repair_composite_implementation_identities,
)
from architecture.service import normalize_architecture_response, normalize_material
from architecture.canonical_pipeline import run_canonical_release_handoff
from electrical_design.realization import build_electrical_design_revision


def _composite_graph() -> dict:
    return {
        "project_id": "identity-regression",
        "materials": [
            {
                "id": "u_watchdog",
                "canonical_bom_item_id": "u_watchdog",
                "name": "watchdog + reset supervisor",
                "category": "Other",
                "quantity": 1,
                "required": True,
                "exact_part": "Acme WD1234 plus management-rail-compatible open-drain reset supervisor",
                "manufacturer": "Acme",
                "mpn": "WD1234",
                "unit_cost_usd": 2.75,
                "evidence_ids": ["ev-watchdog"],
                "requirement_ids": ["REQ-WATCHDOG", "REQ-RESET"],
            }
        ],
        "components": [
            {
                "id": "u_watchdog",
                "label": "watchdog + reset supervisor",
                "name": "watchdog + reset supervisor",
                "type": "Other",
                "category": "Other",
                "layer": "compute",
                "role": "watchdog and reset supervisor",
                "description": "programmable watchdog and reset supervisor",
                "part_id": "u_watchdog",
                "bom_part_id": "u_watchdog",
                "canonical_bom_item_id": "u_watchdog",
                "exact_part": "Acme WD1234 plus management-rail-compatible open-drain reset supervisor",
                "manufacturer": "Acme",
                "mpn": "WD1234",
                "quantity": 1,
                "required": True,
                "typed_interfaces": [
                    {"id": "u_watchdog_wdi", "name": "watchdog WDI", "kind": "signal"},
                    {"id": "u_watchdog_reset", "name": "reset supervisor RESET_N output", "kind": "signal"},
                ],
                "requirement_ids": ["REQ-WATCHDOG", "REQ-RESET"],
            },
            {
                "id": "host",
                "label": "host controller",
                "name": "host controller",
                "type": "Other",
                "category": "Other",
                "layer": "compute",
                "role": "controller",
                "part_id": "host",
                "required": False,
            },
        ],
        "connections": [
            {
                "id": "watchdog_wdi",
                "from": "host",
                "to": "u_watchdog",
                "label": "watchdog WDI control",
                "to_interface_id": "u_watchdog_wdi",
                "wire_kind": "data",
            },
            {
                "id": "reset_supervisor_output",
                "from": "u_watchdog",
                "to": "host",
                "label": "reset supervisor RESET_N",
                "from_interface_id": "u_watchdog_reset",
                "wire_kind": "data",
            },
        ],
    }


def _split_by_engine() -> dict:
    result = run_electronic_engine(_composite_graph())
    assert not [issue for issue in result["issues"] if issue.get("code") == COMPOSITE_RULE_ID]
    return result


def test_exact_ic_plus_generic_second_device_is_split_deterministically():
    result = _split_by_engine()
    architecture = result["architecture"]

    materials = {item["id"]: item for item in architecture["materials"]}
    components = {item["id"]: item for item in architecture["components"]}
    original = materials["u_watchdog"]
    assert original["exact_part"] == "Acme WD1234"
    assert original["mpn"] == "WD1234"
    assert original["unit_cost_usd"] == 2.75
    assert original["evidence_ids"] == ["ev-watchdog"]

    new_materials = [item for key, item in materials.items() if key != "u_watchdog"]
    assert len(new_materials) == 1
    unresolved = new_materials[0]
    assert "reset supervisor" in unresolved["name"].lower()
    assert unresolved["implementation_unresolved"] is True
    assert unresolved["exact_part"] == ""
    assert unresolved["manufacturer"] == ""
    assert unresolved["mpn"] == ""
    assert unresolved["evidence_ids"] == []
    assert unresolved.get("unit_cost_usd") in (None, "")
    assert unresolved["quantity"] == 1

    split_components = [item for key, item in components.items() if key not in {"u_watchdog", "host"}]
    assert len(split_components) == 1
    split_component = split_components[0]
    assert split_component["part_id"] == unresolved["id"]
    assert split_component["implementation_unresolved"] is True
    assert "reset supervisor" in split_component["role"].lower()
    assert "reset supervisor" not in components["u_watchdog"]["role"].lower()

    reset_edge = next(item for item in architecture["connections"] if item["id"] == "reset_supervisor_output")
    watchdog_edge = next(item for item in architecture["connections"] if item["id"] == "watchdog_wdi")
    assert reset_edge["from"] == split_component["id"]
    assert watchdog_edge["to"] == "u_watchdog"


def test_verified_integrated_multifunction_product_is_not_split():
    record = {
        "exact_part": "Acme IC9000 plus reset supervisor",
        "manufacturer": "Acme",
        "mpn": "IC9000",
        "evidence_records": [
            {
                "evidence_id": "manufacturer-datasheet-ic9000",
                "authority": "manufacturer",
                "verified_domain": True,
                "integrated_functions_verified": True,
            }
        ],
    }
    analysis = analyze_implementation_identity(record)
    assert analysis["composite"] is False
    assert analysis["integrated_verified"] is True


def test_model_authored_integration_boolean_alone_cannot_bypass_validator():
    record = {
        "exact_part": "Acme IC9000 plus reset supervisor",
        "manufacturer": "Acme",
        "mpn": "IC9000",
        "integration_verified": True,
    }
    assert analyze_implementation_identity(record)["composite"] is True


def test_legitimate_product_name_containing_plus_is_not_false_positive():
    assert analyze_implementation_identity({
        "exact_part": "Acme Sensor+ Pro 2000",
        "manufacturer": "Acme",
        "mpn": "PRO2000",
    })["composite"] is False
    assert analyze_implementation_identity({
        "exact_part": "Acme Compute + Pro 2000",
        "manufacturer": "Acme",
        "mpn": "PRO2000",
    })["composite"] is False


def test_composite_survives_compatibility_normalization_and_validator_catches_it():
    material = normalize_material(
        {
            "id": "u1",
            "name": "watchdog assembly",
            "exact_part": "Acme WD1234 plus external reset supervisor",
            "manufacturer": "Acme",
            "mpn": "WD1234",
            "quantity": 1,
            "required": True,
        },
        0,
    )
    assert material["exact_part"] == "Acme WD1234 plus external reset supervisor"
    assert material["normalized_identity"]["mpn"] == "WD1234"
    issues = validate_electronic_architecture({"materials": [material], "components": [], "connections": []})
    composite = [item for item in issues if item.get("code") == COMPOSITE_RULE_ID]
    assert len(composite) == 1
    assert composite[0]["repairability"] == "deterministic"


def test_ambiguous_composite_blocks_instead_of_inventing_topology():
    architecture = _composite_graph()
    architecture["connections"] = [architecture["connections"][0]]  # no reset-supervisor relationship evidence
    original = deepcopy(architecture)
    repaired, outcomes = repair_composite_implementation_identities(architecture, split_all_safe=True)
    assert repaired == original
    assert outcomes[-1]["changed"] is False
    engine = run_electronic_engine(architecture)
    blockers = [item for item in engine["issues"] if item.get("code") == COMPOSITE_RULE_ID]
    assert len(blockers) == 1
    assert blockers[0]["repairability"] == "topology_regeneration"


def test_split_graph_reaches_zero_structural_blockers():
    result = _split_by_engine()
    assert result["structural_blockers"] == []
    assert find_composite_implementation_identities(result["architecture"]) == []


def test_electrical_realization_receives_individual_part_identities():
    architecture = _split_by_engine()["architecture"]
    revision = build_electrical_design_revision(architecture, advance_downstream=False)
    selected = {item["component_id"]: item for item in revision["selected_parts"]}

    exact = selected["u_watchdog"]
    assert exact["manufacturer"] == "Acme"
    assert exact["mpn"] == "WD1234"
    assert exact["exact_part"] == "Acme WD1234"
    assert "plus" not in exact["exact_part"].lower()

    reset_parts = [item for cid, item in selected.items() if cid not in {"u_watchdog", "host"}]
    assert len(reset_parts) == 1
    unresolved = reset_parts[0]
    assert unresolved["manufacturer"] == ""
    assert unresolved["mpn"] == ""
    assert unresolved["exact_part"] == ""


def test_composite_mpn_field_is_also_an_identity_blocker():
    findings = find_composite_implementation_identities({
        "materials": [{
            "id": "u2",
            "manufacturer": "Acme",
            "mpn": "WD1234 plus external reset supervisor",
            "exact_part": "Acme watchdog assembly",
        }]
    })
    assert len(findings) == 1
    assert findings[0]["analysis"]["field"] == "mpn"


def test_model_authored_architecture_adapter_splits_before_release():
    raw = {
        "mode": "architecture",
        "message": "candidate",
        "architecture": {
            "title": "Identity normalization fixture",
            "materials": [
                {
                    "id": "u_watchdog",
                    "name": "watchdog + reset supervisor",
                    "category": "Other",
                    "quantity": 1,
                    "required": True,
                    "exact_part": "Acme WD1234 plus external reset supervisor",
                    "manufacturer": "Acme",
                    "mpn": "WD1234",
                    "why": "watchdog and reset functions",
                    "notes": "",
                },
                {
                    "id": "host",
                    "name": "host controller",
                    "category": "Other",
                    "quantity": 1,
                    "required": False,
                    "exact_part": "Acme HOST1000",
                    "manufacturer": "Acme",
                    "mpn": "HOST1000",
                    "why": "fixture endpoint",
                    "notes": "",
                },
            ],
            "components": [
                {
                    "id": "u_watchdog",
                    "label": "watchdog + reset supervisor",
                    "type": "Other",
                    "layer": "compute",
                    "role": "watchdog and reset supervisor",
                    "part_id": "u_watchdog",
                    "voltage": "",
                    "interfaces": ["watchdog WDI", "reset supervisor RESET_N"],
                    "pins": [],
                    "exact_part": "Acme WD1234 plus external reset supervisor",
                    "manufacturer": "Acme",
                    "mpn": "WD1234",
                },
                {
                    "id": "host",
                    "label": "host controller",
                    "type": "Other",
                    "layer": "compute",
                    "role": "controller",
                    "part_id": "host",
                    "voltage": "",
                    "interfaces": ["WDI", "RESET_N"],
                    "pins": [],
                },
            ],
            "connections": [
                {
                    "id": "watchdog_wdi",
                    "from": "host",
                    "to": "u_watchdog",
                    "label": "watchdog WDI control",
                    "interface": "watchdog WDI",
                    "wire_kind": "data",
                    "from_pin": "",
                    "to_pin": "",
                    "wire": "",
                    "description": "watchdog WDI",
                    "kind": "control",
                    "direction": "output",
                    "from_interface_id": "",
                    "to_interface_id": "",
                    "compatibility_status": "unverified",
                    "reason": "",
                    "assumptions": [],
                    "confidence": 0.5,
                },
                {
                    "id": "reset_out",
                    "from": "u_watchdog",
                    "to": "host",
                    "label": "reset supervisor RESET_N",
                    "interface": "reset supervisor RESET_N",
                    "wire_kind": "data",
                    "from_pin": "",
                    "to_pin": "",
                    "wire": "",
                    "description": "reset supervisor output",
                    "kind": "signal",
                    "direction": "output",
                    "from_interface_id": "",
                    "to_interface_id": "",
                    "compatibility_status": "unverified",
                    "reason": "",
                    "assumptions": [],
                    "confidence": 0.5,
                },
            ],
            "workflow_steps": [],
            "validation_requirements": [],
        },
    }
    normalized = normalize_architecture_response(raw)["architecture"]
    assert find_composite_implementation_identities(normalized) == []
    assert len(normalized["materials"]) == 3
    reset_component = next(item for item in normalized["components"] if item.get("implementation_unresolved"))
    assert reset_component["mpn"] == ""
    assert next(item for item in normalized["connections"] if item["id"] == "reset_out")["from"] == reset_component["id"]


def test_canonical_release_handoff_blocks_composite_identity_if_upstream_gate_is_bypassed():
    source = _composite_graph()
    source["structural_blockers"] = []
    result, diagnostics = run_canonical_release_handoff({"architecture": source}, user_prompt="fixture")
    architecture = result["architecture"]
    codes = {item.get("code") for item in architecture.get("canonical_validation_issues") or []}
    assert COMPOSITE_RULE_ID in codes
    assert architecture["buildable"] is False
    assert diagnostics["completion_gate"].get("complete") is False


def test_split_uses_typed_reset_semantics_and_does_not_move_watchdog_input():
    architecture = _composite_graph()
    component = next(item for item in architecture["components"] if item["id"] == "u_watchdog")
    component["typed_interfaces"] = [
        {
            "id": "u_watchdog_wdi",
            "name": "WDI",
            "pin": "WDI",
            "kind": "control",
            "interface_role": "watchdog_input",
            "signal_roles": ["watchdog_input"],
        },
        {
            "id": "u_watchdog_reset",
            "name": "RESET_N",
            "pin": "RESET_N",
            "kind": "control",
            "interface_role": "open_drain_reset_output",
            "signal_roles": ["open_drain_reset_output"],
        },
    ]
    watchdog_edge = next(item for item in architecture["connections"] if item["id"] == "watchdog_wdi")
    watchdog_edge.update({
        "id": "controller_to_supervisor_watchdog",
        "label": "service heartbeat",
        "to_interface_id": "u_watchdog_wdi",
        "to_pin": "WDI",
    })
    reset_edge = next(item for item in architecture["connections"] if item["id"] == "reset_supervisor_output")
    reset_edge.update({
        "id": "supervisor_to_controller_reset",
        "label": "hardware safety output",
        "from_interface_id": "u_watchdog_reset",
        "from_pin": "RESET_N",
    })

    repaired, outcomes = repair_composite_implementation_identities(architecture, split_all_safe=True)
    assert outcomes[-1]["changed"] is True
    split_component = next(
        item for item in repaired["components"]
        if item.get("implementation_unresolved") is True and "reset supervisor" in str(item.get("role") or "").lower()
    )
    watchdog_edge = next(item for item in repaired["connections"] if item["id"] == "controller_to_supervisor_watchdog")
    reset_edge = next(item for item in repaired["connections"] if item["id"] == "supervisor_to_controller_reset")
    assert watchdog_edge["to"] == "u_watchdog"
    assert reset_edge["from"] == split_component["id"]


def test_split_normalizes_identifier_separators_before_secondary_role_matching():
    architecture = _composite_graph()
    reset_edge = next(item for item in architecture["connections"] if item["id"] == "reset_supervisor_output")
    reset_edge["id"] = "supervisor_to_controller_reset"
    reset_edge["label"] = "safety output"
    # Deliberately omit a typed role so the deterministic fallback must rely on
    # the normalized underscore-delimited identifier.
    component = next(item for item in architecture["components"] if item["id"] == "u_watchdog")
    for interface in component.get("typed_interfaces") or []:
        if interface.get("id") == "u_watchdog_reset":
            interface.pop("interface_role", None)
            interface.pop("signal_roles", None)
            interface["name"] = "OUT"
    reset_edge["from_pin"] = "OUT"

    repaired, outcomes = repair_composite_implementation_identities(architecture, split_all_safe=True)
    assert outcomes[-1]["changed"] is True
    split_component = next(
        item for item in repaired["components"]
        if item.get("implementation_unresolved") is True and "reset supervisor" in str(item.get("role") or "").lower()
    )
    reset_edge = next(item for item in repaired["connections"] if item["id"] == "supervisor_to_controller_reset")
    assert reset_edge["from"] == split_component["id"]
