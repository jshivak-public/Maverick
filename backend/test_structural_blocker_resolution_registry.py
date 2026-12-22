from __future__ import annotations

import ast
from copy import deepcopy
from pathlib import Path

import pytest

from architecture.blocker_resolvers import (
    BLOCKER_RESOLVERS,
    canonicalize_structural_finding,
    get_blocker_resolver,
    resolve_driver_missing_control,
    resolve_mechanical_path_contract,
    resolve_power_harness_contract,
    resolve_uart_contract,
)
from architecture.electronic_model import normalize_electronic_architecture
from architecture.electronic_repair import (
    repair_required_bulk_capacitor_contracts,
    synthesize_required_protection_material_components,
)
from architecture.electronic_rules import (
    validate_required_material_graph_coverage,
    validate_uart,
)
from architecture.repair_guard import route_repair_strategy


CORE_DETERMINISTIC_CODES = {
    "POWER.MISSING_POSITIVE",
    "POWER.MISSING_RETURN",
    "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING",
    "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED",
    "MECHANICAL.PATH_MISSING",
    "UART.TX_TO_TX",
    "UART.MISSING_TX_RX",
    "DRIVER.MISSING_CONTROL",
    "PASSIVE.ACROSS_NET_INCOMPLETE",
}


def _finding(code: str, subject_id: str = "subject", repairability: str = "deterministic") -> dict:
    return {
        "id": code,
        "rule_id": code,
        "code": code,
        "severity": "structural_blocker",
        "blocking": True,
        "subject_id": subject_id,
        "repairability": repairability,
    }


def test_registry_machine_modes_have_callable_paths_and_valid_escalations():
    assert CORE_DETERMINISTIC_CODES <= set(BLOCKER_RESOLVERS)
    for rule_id, spec in BLOCKER_RESOLVERS.items():
        assert spec.rule_id == rule_id
        assert callable(spec.resolver)
        assert spec.affected_scope
        assert spec.execution_path
        if spec.default_repairability == "deterministic":
            assert spec.safe_for_automatic_execution is True
            assert spec.execution_path == "registered_deterministic_resolver"
            assert spec.fallback_tier in {"constrained_llm", "topology_regeneration", "needs_lookup"}
        elif spec.default_repairability == "constrained_llm":
            assert spec.safe_for_automatic_execution is True
            assert spec.execution_path == "constrained_patch"
            assert spec.fallback_tier in {"topology_regeneration", "needs_lookup"}
        elif spec.default_repairability == "topology_regeneration":
            assert spec.safe_for_automatic_execution is True
            assert spec.execution_path == "subsystem_regeneration"
            assert spec.fallback_tier == "alternate_reference_regeneration"


def test_pattern_compiler_structural_codes_are_all_registered():
    source = Path(__file__).with_name("architecture").joinpath("pattern_compiler.py").read_text()
    tree = ast.parse(source)
    codes = {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_semantic_blocker"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }
    assert codes
    assert codes <= set(BLOCKER_RESOLVERS)
    assert all(BLOCKER_RESOLVERS[code].default_repairability == "topology_regeneration" for code in codes)


def test_unknown_machine_repairability_fails_closed_instead_of_defaulting_to_llm():
    issue = canonicalize_structural_finding(_finding("FUTURE.UNKNOWN_BLOCKER", repairability="constrained_llm"))
    assert issue["resolver_registered"] is False
    assert issue["repairability"] == "not_repairable"
    assert issue["resolution_contract_error"] == "unregistered_machine_repairability_demoted"
    assert route_repair_strategy(issue) == "not_repairable"


def _regulated_power_graph(*, target_voltage: str | None = "5 V") -> dict:
    target = {
        "id": "sensor",
        "label": "Peripheral sensor",
        "type": "Sensor",
        "pins": (["5V", "GND"] if target_voltage else ["V+", "GND"]),
        "typed_interfaces": [
            {"id": "sensor_5v", "name": ("5V" if target_voltage else "V+"), "kind": "power_input", "direction": "input", **({"voltage_domain": target_voltage} if target_voltage else {})},
            {"id": "sensor_gnd", "name": "GND", "kind": "ground", "direction": "passive"},
        ],
    }
    if target_voltage:
        target["voltage"] = target_voltage
    return normalize_electronic_architecture({
        "components": [
            {"id": "battery", "label": "4S battery", "type": "Power Source", "voltage": "14.8 V", "pins": ["BAT+", "BAT-"]},
            {
                "id": "regulator",
                "label": "5 V buck regulator",
                "type": "Regulator",
                "role": "14.8 V input, regulated 5 V output",
                "voltage": "14.8 V input, regulated 5 V output",
                "pins": ["VIN", "GND", "5V"],
                "typed_interfaces": [
                    {"id": "reg_vin", "name": "VIN", "kind": "power_input", "direction": "input", "voltage_domain": "14.8 V"},
                    {"id": "reg_5v", "name": "5V regulated output", "kind": "power_source", "direction": "output", "voltage_domain": "5 V"},
                    {"id": "reg_gnd", "name": "GND", "kind": "ground", "direction": "passive"},
                ],
            },
            target,
        ],
        "connections": [
            {"id": "battery_reg_pos", "from": "battery", "to": "regulator", "source_component_id": "battery", "target_component_id": "regulator", "from_pin": "BAT+", "to_pin": "VIN", "classification": "positive_power", "wire_kind": "power", "kind": "resource"},
            {"id": "battery_reg_return", "from": "battery", "to": "regulator", "source_component_id": "battery", "target_component_id": "regulator", "from_pin": "BAT-", "to_pin": "GND", "classification": "ground", "wire_kind": "power", "kind": "resource"},
        ],
    })


def test_missing_peripheral_power_and_return_use_unique_compatible_regulated_pair():
    outcome = resolve_power_harness_contract(
        _regulated_power_graph(), _finding("POWER.MISSING_POSITIVE", "sensor")
    )
    assert outcome.status == "applied"
    sensor_edges = [edge for edge in outcome.architecture["connections"] if edge.get("to") == "sensor"]
    assert {edge.get("classification") for edge in sensor_edges} >= {"positive_power", "ground"}
    assert {edge.get("from") for edge in sensor_edges} == {"regulator"}
    assert not any(edge.get("from") == "battery" and edge.get("to") == "sensor" for edge in sensor_edges)


def test_unknown_target_voltage_is_promoted_without_direct_battery_guess():
    outcome = resolve_power_harness_contract(
        _regulated_power_graph(target_voltage=None), _finding("POWER.MISSING_RETURN", "sensor")
    )
    assert outcome.status == "promoted"
    assert outcome.next_tier == "needs_lookup"
    assert outcome.reason == "target_voltage_domain_unknown"
    assert not any(edge.get("to") == "sensor" for edge in outcome.architecture["connections"])


@pytest.mark.parametrize(
    "name",
    [
        "bulk capacitor",
        "bulk capacitance",
        "low-ESR capacitor",
        "low-ESR electrolytic",
        "ESC input capacitor",
        "input bulk capacitor",
        "transient suppression capacitor",
    ],
)
def test_required_bulk_capacitor_names_materialize_real_two_terminal_graph_component(name):
    architecture = normalize_electronic_architecture({
        "materials": [{
            "id": "required_cap",
            "name": name,
            "category": "Passive",
            "required": True,
            "why": "Required directly across the ESC input supply and return.",
            "notes": "Value, voltage rating, ESR, and ripple-current rating are not yet verified.",
            "owning_component_id": "esc",
        }],
        "components": [
            {"id": "battery", "label": "4S battery", "type": "Power Source", "voltage": "14.8 V", "pins": ["BAT+", "BAT-"]},
            {"id": "esc", "label": "4-in-1 ESC", "type": "Driver", "voltage": "4S input", "pins": ["VBAT", "GND"]},
        ],
        "connections": [
            {"id": "vbat", "from": "battery", "to": "esc", "source_component_id": "battery", "target_component_id": "esc", "from_pin": "BAT+", "to_pin": "VBAT", "classification": "positive_power", "wire_kind": "power", "kind": "resource", "net_id": "VBAT"},
            {"id": "gnd", "from": "battery", "to": "esc", "source_component_id": "battery", "target_component_id": "esc", "from_pin": "BAT-", "to_pin": "GND", "classification": "ground", "wire_kind": "power", "kind": "resource", "net_id": "GND"},
        ],
    })
    synthesize_required_protection_material_components(architecture)
    repair_required_bulk_capacitor_contracts(architecture)

    cap = next(component for component in architecture["components"] if component.get("id") == "required_cap")
    incident = [edge for edge in architecture["connections"] if "required_cap" in {edge.get("from"), edge.get("to")}]
    assert cap["owning_component_id"] == "esc"
    assert cap["across_nets"] == ["VBAT", "GND"]
    assert len(incident) == 2
    assert {edge.get("net_id") for edge in incident} == {"VBAT", "GND"}
    assert "exact_part" not in cap
    assert len(cap.get("verification_obligations") or []) >= 3
    assert validate_required_material_graph_coverage(architecture) == []


def test_mechanical_path_resolver_connects_only_unambiguous_actuator_load_pair():
    architecture = {
        "components": [
            {"id": "motor", "label": "BLDC motor", "type": "Actuator", "capabilities": ["actuator"]},
            {"id": "propeller", "label": "Propeller", "type": "Mechanical", "quantity": 1},
        ],
        "connections": [],
    }
    outcome = resolve_mechanical_path_contract(
        architecture,
        {**_finding("MECHANICAL.PATH_MISSING", "propeller"), "evidence": [{"candidate_actuator_ids": ["motor"]}]},
    )
    assert outcome.status == "applied"
    edge = outcome.architecture["connections"][0]
    assert (edge["from"], edge["to"], edge["wire_kind"]) == ("motor", "propeller", "mechanical")


def _miswired_uart_graph() -> dict:
    return normalize_electronic_architecture({
        "components": [
            {
                "id": "controller", "label": "Flight controller", "type": "Controller",
                "typed_interfaces": [
                    {"id": "fc_tx", "name": "UART TX", "kind": "data", "protocol": "uart", "direction": "output", "signal_roles": ["TX"]},
                    {"id": "fc_rx", "name": "UART RX", "kind": "data", "protocol": "uart", "direction": "input", "signal_roles": ["RX"]},
                ],
            },
            {
                "id": "receiver", "label": "ExpressLRS receiver", "type": "Receiver", "role": "CRSF receiver",
                "typed_interfaces": [
                    {"id": "rx_tx", "name": "RX_TX", "kind": "data", "protocol": "uart", "direction": "output", "signal_roles": ["TX"]},
                    {"id": "rx_rx", "name": "RX_RX", "kind": "data", "protocol": "uart", "direction": "input", "signal_roles": ["RX"]},
                ],
            },
        ],
        "connections": [
            {"id": "wrong_a", "from": "controller", "to": "receiver", "source_component_id": "controller", "target_component_id": "receiver", "source_interface_id": "fc_tx", "target_interface_id": "rx_tx", "from_pin": "TX", "to_pin": "RX_TX", "protocol": "uart", "classification": "data", "wire_kind": "data", "signal_roles": ["TX"]},
            {"id": "wrong_b", "from": "receiver", "to": "controller", "source_component_id": "receiver", "target_component_id": "controller", "source_interface_id": "rx_rx", "target_interface_id": "fc_rx", "from_pin": "RX_RX", "to_pin": "RX", "protocol": "uart", "classification": "data", "wire_kind": "data", "signal_roles": ["RX"]},
        ],
    })


def test_obvious_uart_crossing_problem_has_real_deterministic_resolver():
    architecture = _miswired_uart_graph()
    before = validate_uart(architecture)
    assert any(issue.get("rule_id") == "UART.TX_TO_TX" for issue in before)
    outcome = resolve_uart_contract(architecture, _finding("UART.TX_TO_TX", "receiver"))
    assert outcome.status == "applied"
    after = validate_uart(normalize_electronic_architecture(outcome.architecture))
    assert not any(issue.get("rule_id") in {"UART.TX_TO_TX", "UART.MISSING_TX_RX"} for issue in after)


def test_driver_missing_control_repairs_one_unambiguous_controller_interface_else_promotes():
    architecture = {
        "components": [
            {"id": "mcu", "label": "MCU controller", "type": "Controller", "capabilities": ["controller"], "typed_interfaces": [{"id": "pwm", "name": "PWM", "kind": "control", "direction": "output", "protocol": "pwm", "signal_roles": ["CONTROL"]}]},
            {"id": "driver", "label": "Motor driver", "type": "Driver", "typed_interfaces": [{"id": "pwm_in", "name": "PWM input", "kind": "control", "direction": "input", "protocol": "pwm", "signal_roles": ["CONTROL"]}]},
        ],
        "connections": [],
    }
    applied = resolve_driver_missing_control(architecture, _finding("DRIVER.MISSING_CONTROL", "driver"))
    assert applied.status == "applied"
    assert len(applied.architecture["connections"]) == 1

    ambiguous = deepcopy(architecture)
    ambiguous["components"][0]["typed_interfaces"].append(
        {"id": "pwm2", "name": "PWM2", "kind": "control", "direction": "output", "protocol": "pwm", "signal_roles": ["CONTROL"]}
    )
    promoted = resolve_driver_missing_control(ambiguous, _finding("DRIVER.MISSING_CONTROL", "driver"))
    assert promoted.status == "promoted"
    assert promoted.next_tier == "constrained_llm"
    assert promoted.architecture["connections"] == []


def test_registry_overrides_validator_legacy_machine_hint_for_core_rules():
    for code in CORE_DETERMINISTIC_CODES:
        issue = canonicalize_structural_finding(_finding(code, repairability="constrained_llm"))
        spec = get_blocker_resolver(code)
        assert spec is not None
        assert issue["repairability"] == "deterministic"
        assert issue["resolver_registered"] is True
        assert callable(spec.resolver)


def test_engine_never_leaves_failed_registered_deterministic_root_labelled_deterministic():
    from architecture.electronic_engine import run_electronic_engine

    result = run_electronic_engine(_regulated_power_graph(target_voltage=None))
    power_roots = [
        issue for issue in result["structural_blockers"]
        if issue.get("rule_id") in {"POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"}
        and issue.get("subject_id") == "sensor"
    ]
    assert {issue.get("rule_id") for issue in power_roots} == {
        "POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"
    }
    assert all(issue.get("repairability") == "needs_lookup" for issue in power_roots)
    assert all(issue.get("repair_promoted_from") == "deterministic" for issue in power_roots)
    assert "POWER.MISSING_POSITIVE:sensor" in result["registered_resolver_outcomes"]
    assert result["blocker_resolvers"]
