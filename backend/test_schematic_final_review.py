from __future__ import annotations

from copy import deepcopy

import pytest

from electrical_design.analysis import analyze_electrical_design
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.support_synthesis import validate_support_circuits
from electrical_design.terminal_cache import NormalizedPhysicalTerminalCache
from electrical_design.terminal_resolution import resolve_revision_terminals
from schematic_review import (
    RECOVERY_TIERS,
    build_generation_receipt,
    build_recovery_plan,
    compact_electrical_review_payload,
    final_review_release_allowed,
    review_payload_diagnostics,
)
from schematic_review_regression_fixtures import FIXTURE_BUILDERS, reviewed_fixture


def _evaluate(design: dict) -> dict:
    body = deepcopy(design)
    support_findings = validate_support_circuits(body)
    body["findings"] = support_findings
    if any(item.get("severity") == "blocker" for item in support_findings):
        body["support_ready"] = False
    return analyze_electrical_design(body)


def _codes(result: dict) -> set[str]:
    return {str(item.get("code") or "") for item in result.get("findings", [])}


@pytest.mark.parametrize("fixture_name", sorted(FIXTURE_BUILDERS))
def test_reviewed_golden_systems_pass_all_deterministic_gates(fixture_name):
    result = _evaluate(reviewed_fixture(fixture_name))
    assert result["complete_reviewable"] is True, (fixture_name, _codes(result))
    assert all(gate["status"] == "pass" for gate in result["deterministic_gates"])


def _remove_ground(design):
    design["semantic_nets"] = [net for net in design["semantic_nets"] if net["id"] != "net:gnd"]


def _remove_decoupling(design):
    design["circuit_components"] = [item for item in design["circuit_components"] if "decoupling" not in item["id"]]


def _swap_uart_direction(design):
    design["interface_intents"] = [{
        "id": "intent:uart", "architecture_interface_id": "uart", "protocol": "UART",
        "source": {"component_id": "source", "logical_role": "UART_TX", "direction": "input", "voltage_domain": "3.3V"},
        "target": {"component_id": "load", "logical_role": "UART_RX", "direction": "output", "voltage_domain": "3.3V"},
    }]


def _remove_i2c_pullup(design):
    design["circuit_components"] = [item for item in design["circuit_components"] if "pullup" not in item["id"]]


def _wrong_pullup(design):
    next(item for item in design["circuit_components"] if "pullup" in item["id"])["value"] = 50.0


def _overvoltage(design):
    next(item for item in design["physical_terminals"] if item["id"] == "term:load:VCC")["recommended_operating_range"] = {"voltage_max": 2.5, "unit": "V"}


def _underrated_current(design):
    next(item for item in design["datasheet_facts"] if item["fact_key"] == "source_continuous_current_capacity")["value"] = 0.25



def _exceed_regulator_current(design):
    next(
        item for item in design["datasheet_facts"]
        if item.get("component_id") == "load" and item.get("fact_key") == "current_draw"
    )["value"] = 2.0
    design["datasheet_facts"].append(
        {"id": "fact:load:regulator_output_current_max", "component_id": "load", "fact_key": "regulator_output_current_max", "value": 1.0, "unit": "A", "status": "document_supported", "evidence_id": "ev:load", "source_authority": "datasheet_requirement"}
    )

def _wrong_dropout(design):
    facts = {item["fact_key"]: item for item in design["datasheet_facts"] if item.get("component_id") == "load"}
    facts["input_voltage"]["value"] = 5.2
    facts["output_voltage"]["value"] = 5.0
    facts["dropout_voltage"]["value"] = 0.5


def _remove_flyback(design):
    design["circuit_components"] = [item for item in design["circuit_components"] if "flyback" not in item["id"]]


def _wrong_cap_rating(design):
    design["datasheet_facts"] += [
        {"id": "fact:c1:capacitor_voltage_rating", "component_id": "c1", "fact_key": "capacitor_voltage_rating", "value": 6.3, "unit": "V", "status": "document_supported", "evidence_id": "ev:c1", "source_authority": "datasheet_requirement"},
        {"id": "fact:c1:capacitor_applied_voltage", "component_id": "c1", "fact_key": "capacitor_applied_voltage", "value": 12.0, "unit": "V", "status": "document_supported", "evidence_id": "ev:c1", "source_authority": "datasheet_requirement"},
    ]


def _wrong_connector_rating(design):
    design["datasheet_facts"] += [
        {"id": "fact:j1:required_current", "component_id": "j1", "fact_key": "required_current", "value": 4.0, "unit": "A", "status": "document_supported", "evidence_id": "ev:j1", "source_authority": "datasheet_requirement"},
        {"id": "fact:j1:connector_current_rating", "component_id": "j1", "fact_key": "connector_current_rating", "value": 2.0, "unit": "A", "status": "document_supported", "evidence_id": "ev:j1", "source_authority": "datasheet_requirement"},
    ]


def _remove_can_termination(design):
    design["circuit_components"] = [item for item in design["circuit_components"] if "can:term" not in item["id"]]


def _logic_level_mismatch(design):
    design["physical_terminals"] += [
        {"id": "term:source:TX", "component_id": "source", "part_id": "part:source", "physical_pin_number": "3", "pin_name": "TX", "status": "document_supported", "recommended_operating_range": {"voltage_max": 5.5, "unit": "V"}},
        {"id": "term:load:RX", "component_id": "load", "part_id": "part:load", "physical_pin_number": "3", "pin_name": "RX", "status": "document_supported", "recommended_operating_range": {"voltage_max": 3.6, "unit": "V"}},
    ]
    design["interface_intents"] = [{
        "id": "intent:logic", "architecture_interface_id": "logic", "protocol": "UART",
        "source": {"component_id": "source", "logical_role": "UART_TX", "direction": "output", "voltage_domain": "5V", "physical_terminal_id": "term:source:TX", "evidence_id": "ev:source"},
        "target": {"component_id": "load", "logical_role": "UART_RX", "direction": "input", "voltage_domain": "3.3V", "physical_terminal_id": "term:load:RX", "evidence_id": "ev:load"},
    }]


MUTATIONS = [
    ("battery_powered_sensor", _remove_ground, "ERC.MISSING_RETURN"),
    ("stm32_bare_mcu_board", _remove_decoupling, "SUPPORT.MISSING_COMPONENT"),
    ("esp32_module_system", _swap_uart_direction, "ERC.UART_DIRECTION"),
    ("i2c_mixed_voltage_sensor_node", _remove_i2c_pullup, "ERC.OPEN_DRAIN_PULLUP_MISSING"),
    ("i2c_mixed_voltage_sensor_node", _wrong_pullup, "ERC.I2C_PULLUP_OUT_OF_RANGE"),
    ("esp32_module_system", _overvoltage, "ERC.OVERVOLTAGE"),
    ("battery_powered_sensor", _underrated_current, "ERC.INSUFFICIENT_CURRENT_CAPACITY"),
    ("buck_regulator", _wrong_dropout, "ERC.REGULATOR_DROPOUT"),
    ("buck_regulator", _exceed_regulator_current, "ERC.REGULATOR_CURRENT_RATING"),
    ("relay_solenoid_driver", _remove_flyback, "ERC.FLYBACK_MISSING"),
    ("stm32_bare_mcu_board", _wrong_cap_rating, "ERC.CAPACITOR_UNDERRATED"),
    ("usb_c_device", _wrong_connector_rating, "ERC.CONNECTOR_CURRENT_RATING"),
    ("can_node", _remove_can_termination, "SUPPORT.MISSING_COMPONENT"),
    ("esp32_module_system", _logic_level_mismatch, "ERC.LOGIC_OVERVOLTAGE"),
]


@pytest.mark.parametrize("fixture_name,mutator,expected_code", MUTATIONS, ids=[item[2] for item in MUTATIONS])
def test_golden_mutations_produce_expected_deterministic_findings(fixture_name, mutator, expected_code):
    design = reviewed_fixture(fixture_name)
    mutator(design)
    result = _evaluate(design)
    assert expected_code in _codes(result), (fixture_name, expected_code, sorted(_codes(result)))
    blocker_roots = [
        item for item in result.get("findings", [])
        if str(item.get("classification") or item.get("severity") or "").lower() == "blocker"
        and item.get("is_root_cause_representative") is True
    ]
    assert blocker_roots, (fixture_name, expected_code, result.get("findings", []))
    assert result["complete_reviewable"] is False


def test_duplicate_physical_pin_mutation_produces_terminal_finding(tmp_path):
    def selected(component_id, level="bare_ic"):
        return {"id": f"part:{component_id}", "component_id": component_id, "manufacturer": "Fixture", "mpn": component_id.upper(), "implementation_level": level, "selection_status": "document_supported", "evidence_revision": "revA", "evidence_ids": ["ev:pin"]}
    def endpoint(component_id, role, direction, protocol, hint):
        return {"component_id": component_id, "logical_role": role, "direction": direction, "protocol": protocol, "voltage_domain": "3.3V", "physical_terminal": hint, "physical_terminal_status": "proposed"}
    revision = {
        "architecture_revision_id": "arch:dup:1", "parts_ready": True, "findings": [], "electrical_requirements": [],
        "selected_parts": [selected("mcu"), selected("uart", "prebuilt_module"), selected("pwm", "prebuilt_module")],
        "implementation_roles": [
            {"component_id": "mcu", "implementation_class": "bare_ic", "included_in_electrical_realization": True},
            {"component_id": "uart", "implementation_class": "prebuilt_module", "included_in_electrical_realization": True},
            {"component_id": "pwm", "implementation_class": "prebuilt_module", "included_in_electrical_realization": True},
        ],
        "interface_intents": [
            {"id": "intent:uart", "architecture_interface_id": "uart", "protocol": "UART", "source": endpoint("mcu", "UART_TX", "output", "UART", "PA9"), "target": endpoint("uart", "UART_RX", "input", "UART", "RX")},
            {"id": "intent:pwm", "architecture_interface_id": "pwm", "protocol": "PWM", "source": endpoint("mcu", "PWM", "output", "PWM", "PA9"), "target": endpoint("pwm", "PWM", "input", "PWM", "IN")},
        ],
    }
    components = [
        {"id": "mcu", "verified_physical_terminals": [{"physical_pin_number": "42", "pin_name": "PA9", "alternate_functions": ["USART1_TX", "PWM"], "electrical_type": "signal", "direction": "output", "verification_status": "document_supported", "evidence_id": "ev:pin"}]},
        {"id": "uart", "verified_physical_terminals": [{"physical_pin_number": "1", "pin_name": "RX", "alternate_functions": ["UART_RX"], "electrical_type": "signal", "direction": "input", "verification_status": "document_supported", "evidence_id": "ev:pin"}]},
        {"id": "pwm", "verified_physical_terminals": [{"physical_pin_number": "1", "pin_name": "IN", "alternate_functions": ["PWM"], "electrical_type": "signal", "direction": "input", "verification_status": "document_supported", "evidence_id": "ev:pin"}]},
    ]
    result = resolve_revision_terminals(
        revision,
        components=components,
        part_cache=NormalizedPartEvidenceCache(tmp_path / "parts"),
        terminal_cache=NormalizedPhysicalTerminalCache(tmp_path / "terms"),
    )
    assert "PHYSICAL_TERMINAL.DUPLICATE_OWNERSHIP" in _codes(result)
    duplicate = [item for item in result.get("findings", []) if item.get("code") == "PHYSICAL_TERMINAL.DUPLICATE_OWNERSHIP"]
    assert any(str(item.get("severity") or item.get("classification") or "").lower() == "blocker" for item in duplicate)
    assert result["wiring_ready"] is False


def test_compact_circuit_review_payload_contains_only_allowed_semantic_sections():
    design = _evaluate(reviewed_fixture("stm32_bare_mcu_board"))
    payload = compact_electrical_review_payload(design)
    assert set(payload) == {
        "selected_parts", "physical_pin_facts", "semantic_nets", "net_classes", "voltage_domains",
        "support_components", "calculation_results", "deterministic_findings", "evidence_summaries",
        "permitted_repair_operations",
    }
    forbidden_keys = {"points", "polyline", "polylines", "materials", "architecture", "route_geometry"}

    def assert_no_forbidden_keys(value):
        if isinstance(value, dict):
            assert not (forbidden_keys & {str(key).lower() for key in value})
            for nested in value.values():
                assert_no_forbidden_keys(nested)
        elif isinstance(value, list):
            for nested in value:
                assert_no_forbidden_keys(nested)

    assert_no_forbidden_keys(payload)
    assert "architecture" not in payload
    diagnostics = review_payload_diagnostics(payload, duration_ms=12.5, repair_count=2)
    assert diagnostics["prompt_size"]["estimated_tokens"] < 13000
    assert diagnostics["net_count"] == len(design["semantic_nets"])
    assert diagnostics["part_count"] == len(design["selected_parts"])
    assert diagnostics["review_duration_ms"] == 12.5
    assert diagnostics["repair_count"] == 2


@pytest.mark.parametrize("fixture_name", sorted(FIXTURE_BUILDERS))
def test_reviewed_fixture_payloads_stay_well_below_legacy_prompt_budget(fixture_name):
    design = _evaluate(reviewed_fixture(fixture_name))
    payload = compact_electrical_review_payload(design)
    diagnostics = review_payload_diagnostics(payload)
    # These reviewed small/medium fixtures remain far below the old ~18k-token
    # state dump, leaving ample room for the concise system prompt and response.
    assert diagnostics["prompt_size"]["estimated_tokens"] < 8000, (fixture_name, diagnostics)


def test_recovery_ladder_keeps_implementation_defects_local_before_architecture():
    issues = [
        {"id": "a", "code": "SCHEMATIC.EXTRA_RENDERED_CONNECTIVITY", "subject_id": "net:a"},
        {"id": "b", "code": "SUPPORT.MISSING_COMPONENT", "subject_id": "block:mcu"},
        {"id": "c", "code": "ERC.OVERVOLTAGE", "subject_id": "part:reg"},
        {"id": "d", "code": "PHYSICAL_TERMINAL.NO_VALID_ASSIGNMENT", "subject_id": "intent:uart"},
        {"id": "e", "code": "ARCHITECTURE.INFEASIBLE", "subject_id": "system", "metadata": {"architecture_infeasible": True}},
    ]
    plan = build_recovery_plan(issues)
    tiers = [row["recovery_tier"] for row in plan]
    assert tiers == sorted(tiers, key=RECOVERY_TIERS.index)
    assert plan[0]["recovery_tier"] == "bounded_local_circuit_patch"
    assert next(row for row in plan if row["rule_id"] == "SUPPORT.MISSING_COMPONENT")["recovery_tier"] == "regenerate_circuit_block"
    assert next(row for row in plan if row["rule_id"] == "ERC.OVERVOLTAGE")["recovery_tier"] == "try_alternate_selected_part"
    assert next(row for row in plan if row["rule_id"] == "PHYSICAL_TERMINAL.NO_VALID_ASSIGNMENT")["recovery_tier"] == "rerun_local_electrical_realization"
    assert plan[-1]["recovery_tier"] == "architecture_redesign"
    assert all(row["active"] is (row["recovery_tier"] == "bounded_local_circuit_patch") for row in plan)
    assert plan[-1]["deferred_until_prior_tiers_clear"] is True


def test_llm_pass_cannot_override_deterministic_failure():
    design = reviewed_fixture("battery_powered_sensor")
    _underrated_current(design)
    result = _evaluate(design)
    assert result["complete_reviewable"] is False
    assert final_review_release_allowed(result, reviewer_status="pass") is False
    clean = _evaluate(reviewed_fixture("battery_powered_sensor"))
    assert final_review_release_allowed(clean, reviewer_status="pass") is True
    assert final_review_release_allowed(clean, reviewer_status="pass", render_issues=[{"severity": "structural_blockers"}]) is False


def test_generation_receipt_is_machine_readable_and_release_bound():
    design = _evaluate(reviewed_fixture("can_node"))
    receipt = build_generation_receipt(
        architecture_revision_id="arch:review:1",
        electrical_design=design,
        review_status="approved",
        release_status="released",
        render_hash="render:abc",
    )
    assert set(receipt) == {
        "architecture_revision_id", "electrical_revision_id", "selected_part_count", "unresolved_part_count",
        "verified_pin_count", "unresolved_pin_count", "support_obligations", "calculation_summary",
        "deterministic_blockers", "pending_dependencies", "verification_items", "advisories", "review_status", "netlist_hash", "render_hash", "release_status",
    }
    assert receipt["architecture_revision_id"] == "arch:review:1"
    assert receipt["electrical_revision_id"] == design["electrical_design_revision_id"]
    assert receipt["review_status"] == "approved"
    assert receipt["release_status"] == "released"
    assert receipt["render_hash"] == "render:abc"
    assert len(receipt["netlist_hash"]) == 64
    assert receipt["deterministic_blockers"] == []
