from __future__ import annotations

from copy import deepcopy

from architecture.electronic_engine import run_electronic_engine
from architecture.service import (
    apply_design_gate,
    collect_architecture_issues,
    normalize_architecture_response,
    recover_architecture_from_locked_contract,
)


def _iface(interface_id, name, kind, direction, voltage=None, role=""):
    item = {
        "id": interface_id,
        "name": name,
        "pin": name,
        "interface_kind": kind,
        "kind": kind,
        "direction": direction,
        "interface_role": role,
        "confidence": 1.0,
        "source_of_truth": "explicit",
        "signal_roles": ["ANALOG"] if kind == "analog" else ["GROUND"] if kind == "ground" else [],
    }
    if voltage is not None:
        item["voltage_domain"] = voltage
    return item


def _rated_passive_architecture(rating_v=50.0):
    return {
        "title": "24 VAC protected input",
        "materials": [],
        "components": [
            {
                "id": "ac_transformer",
                "label": "24 VAC Class 2 transformer",
                "type": "Power Source",
                "capabilities": ["provides_power"],
                "voltage": "24 VAC nominal",
                "typed_interfaces": [
                    _iface("ac_line", "24VAC_LINE", "power_source", "output", 24.0, "ac_line"),
                    _iface("ac_com", "24VAC_COM", "ground", "passive", 0.0, "ac_return"),
                ],
            },
            {
                "id": "passives",
                "label": f"Protection and filter passives, {rating_v:g} V rated",
                "type": "Passive",
                "category": "Protection",
                "capabilities": ["passive", "protection"],
                "voltage": f"{rating_v:g} V rated",
                "typed_interfaces": [
                    _iface("passive_line", "AC_LINE", "power_input", "passive", rating_v, "protected_net"),
                    _iface("passive_return", "AC_COM", "ground", "passive", 0.0, "protected_return"),
                ],
            },
        ],
        "connections": [
            {
                "id": "ac_transformer_to_passives_ac_line",
                "from": "ac_transformer",
                "to": "passives",
                "source_component_id": "ac_transformer",
                "target_component_id": "passives",
                "source_interface_id": "ac_line",
                "target_interface_id": "passive_line",
                "from_interface_id": "ac_line",
                "to_interface_id": "passive_line",
                "source_pin": "24VAC_LINE",
                "target_pin": "AC_LINE",
                "classification": "ac_power",
                "power_conductors": ["ac_line"],
            },
            {
                "id": "ac_transformer_to_passives_ac_return",
                "from": "ac_transformer",
                "to": "passives",
                "source_component_id": "ac_transformer",
                "target_component_id": "passives",
                "source_interface_id": "ac_com",
                "target_interface_id": "passive_return",
                "from_interface_id": "ac_com",
                "to_interface_id": "passive_return",
                "source_pin": "24VAC_COM",
                "target_pin": "AC_COM",
                "classification": "ac_return",
                "power_conductors": ["ac_return"],
            },
        ],
    }


def _rule_ids(result):
    return {
        str(item.get("rule_id") or item.get("code") or item.get("id") or "")
        for item in result.get("issues") or []
        if isinstance(item, dict)
    }


def test_passive_voltage_rating_is_not_treated_as_operating_domain():
    result = run_electronic_engine(_rated_passive_architecture(50.0))
    assert "POWER.VOLTAGE_INCOMPATIBLE" not in _rule_ids(result)
    passive = next(item for item in result["architecture"]["components"] if item["id"] == "passives")
    line = next(item for item in passive["typed_interfaces"] if item["id"] == "passive_line")
    assert line["operating_voltage_domain"] == 24.0
    assert line["voltage_rating_domain"] == 50.0


def test_under_rated_passive_remains_a_real_structural_blocker():
    result = run_electronic_engine(_rated_passive_architecture(16.0))
    assert "POWER.VOLTAGE_INCOMPATIBLE" not in _rule_ids(result)
    assert "POWER.COMPONENT_VOLTAGE_RATING_INSUFFICIENT" in _rule_ids(result)


def _analog_conditioning_envelope():
    materials = [
        {
            "id": "mcu_mat",
            "name": "ESP32-C3 module",
            "category": "Controller",
            "quantity": 1,
            "required": True,
            "exact_part": "ESP32-C3-WROOM-02",
            "why": "Main controller",
        },
        {
            "id": "moisture_ports",
            "name": "Four-port moisture sensor terminal assembly",
            "category": "Connector",
            "quantity": 1,
            "required": True,
            "exact_part": "4-position terminal block",
            "why": "Provides four external sensor ports",
        },
        {
            "id": "analog_dividers",
            "name": "Moisture analog protection resistor set",
            "category": "Passive",
            "quantity": 4,
            "required": True,
            "exact_part": "100 kOhm / 47 kOhm divider resistor pairs",
            "why": "Scales 0-5 V sensor outputs to the MCU ADC range",
            "notes": "One voltage divider per port",
        },
        {
            "id": "adc_capacitors",
            "name": "ADC filter capacitors",
            "category": "Passive",
            "quantity": 4,
            "required": True,
            "exact_part": "100 nF, 50 V capacitors",
            "why": "Filters each moisture ADC input",
            "notes": "Each capacitor connects ADC input to GND",
        },
    ]
    components = [
        {
            "id": "mcu",
            "part_id": "mcu_mat",
            "label": "ESP32-C3 controller",
            "type": "Controller",
            "capabilities": ["controller"],
            "typed_interfaces": [
                _iface("mcu_gnd", "GND", "ground", "passive", 0.0),
                *[_iface(f"adc{i}", f"ADC{i}", "analog", "input", 3.3, "analog_input") for i in range(1, 5)],
            ],
        },
        {
            "id": "moisture_ports_node",
            "part_id": "moisture_ports",
            "label": "Four moisture sensor ports",
            "type": "Sensor interface",
            "quantity": 4,
            "aggregate_node": True,
            "channel_count": 4,
            "capabilities": ["external_interface"],
            "typed_interfaces": [
                _iface(f"aout{i}", f"AOUT{i}", "analog", "output", 5.0, "analog_output")
                for i in range(1, 5)
            ],
        },
    ]
    connections = []
    for index in range(1, 5):
        connections.append({
            "id": f"soil{index}",
            "from": "moisture_ports_node",
            "to": "mcu",
            "source_component_id": "moisture_ports_node",
            "target_component_id": "mcu",
            "source_interface_id": f"aout{index}",
            "target_interface_id": f"adc{index}",
            "from_interface_id": f"aout{index}",
            "to_interface_id": f"adc{index}",
            "source_pin": f"AOUT{index}",
            "target_pin": f"ADC{index}",
            "classification": "signal",
            "protocol": "analog",
            "signal_roles": ["ANALOG"],
            "label": f"SOIL_ADC_{index}",
        })
    return {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": {
            "title": "Smart irrigation controller",
            "materials": materials,
            "components": components,
            "connections": connections,
            "workflow_steps": [],
        },
    }


def test_required_analog_passives_materialize_and_wire_without_quantity_false_positive():
    normalized = normalize_architecture_response(_analog_conditioning_envelope())
    messages = [{"role": "user", "content": "Design a four-sensor smart irrigation controller."}]
    issues = collect_architecture_issues(normalized, messages)
    gated = apply_design_gate(normalized, issues, messages=messages)
    architecture = gated["architecture"]
    blocker_rules = {
        str(item.get("rule_id") or item.get("code") or "")
        for item in architecture.get("structural_blockers") or []
        if isinstance(item, dict)
    }
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING" not in blocker_rules
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED" not in blocker_rules
    assert not any("Quantity mismatch" in str(item) for item in architecture.get("structural_blockers") or [])

    component_ids = {item["id"] for item in architecture["components"]}
    assert {"analog_dividers", "adc_capacitors"}.issubset(component_ids)
    assert len([
        edge for edge in architecture["connections"]
        if "analog_dividers" in {edge.get("from"), edge.get("to")}
    ]) >= 12
    assert len([
        edge for edge in architecture["connections"]
        if "adc_capacitors" in {edge.get("from"), edge.get("to")}
    ]) >= 8


def test_recovery_closes_existing_graph_before_calling_full_regeneration(monkeypatch):
    initial = run_electronic_engine(_rated_passive_architecture(50.0))["architecture"]
    # Simulate a saved pre-fix blocker ledger; the current graph is authoritative.
    initial["structural_blockers"] = [{
        "rule_id": "POWER.VOLTAGE_INCOMPATIBLE",
        "severity": "structural_blocker",
        "blocking": True,
        "subject_id": "ac_transformer_to_passives_ac_line",
    }]

    def _must_not_generate(*_args, **_kwargs):
        raise AssertionError("full model regeneration should not run when deterministic closure clears the graph")

    monkeypatch.setattr("architecture.service.generate_architecture_candidate_text", _must_not_generate)
    recovered = recover_architecture_from_locked_contract(
        initial,
        initial["structural_blockers"],
        user_request="Recover the smart irrigation architecture.",
    )
    architecture = recovered["architecture"]
    assert architecture["commit_allowed"] is True
    assert architecture.get("structural_blockers") == []
