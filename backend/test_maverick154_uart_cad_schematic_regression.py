from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import auditor as auditor_module
from architecture.electronic_engine import run_electronic_engine
from main import app
from schematic_compiler import compile_architecture_schematic, compiler_issues
from schematic_generation import architecture_blockers_for_schematic


def rover_architecture() -> dict:
    return json.loads(
        Path(__file__).with_name("fixtures").joinpath("rover_154_architecture.json").read_text(encoding="utf-8")
    )


def _uart_blockers(engine: dict) -> list[dict]:
    return [
        issue for issue in engine.get("structural_blockers", [])
        if issue.get("rule_id") == "UART.MISSING_TX_RX"
    ]


def test_complete_crossed_txb0104_uart_is_not_a_blocker():
    engine = run_electronic_engine(rover_architecture())
    assert _uart_blockers(engine) == []
    shifter = next(component for component in engine["architecture"]["components"] if component["id"] == "uart_shifter")
    channels = {
        interface["name"]: interface
        for interface in shifter["typed_interfaces"]
        if interface["name"] in {"A1", "B1", "A2", "B2"}
    }
    assert set(channels) == {"A1", "B1", "A2", "B2"}
    assert all(interface["interface_kind"] == "data" for interface in channels.values())
    assert all(interface["protocol"] == "uart" for interface in channels.values())


def test_incomplete_translator_channel_still_reports_uart_blocker():
    architecture = rover_architecture()
    architecture["connections"] = [
        connection for connection in architecture["connections"]
        if connection.get("id") != "c20"
    ]
    assert _uart_blockers(run_electronic_engine(architecture))


def test_auditor_removes_stale_uart_issue_without_calling_model(monkeypatch):
    def unexpected_llm(*args, **kwargs):
        raise AssertionError("stale issue refresh must precede model invocation")

    monkeypatch.setattr(auditor_module, "call_llm_json", unexpected_llm)
    issue = {
        "issue_id": "UART.MISSING_TX_RX:uart_shifter",
        "rule_id": "UART.MISSING_TX_RX",
        "severity": "structural_blocker",
        "category": "requires_user_decision",
        "subject_id": "uart_shifter",
        "subject_ids": ["uart_shifter"],
        "message": "Full-duplex UART device UART level translator lacks a complete crossed TX/RX link.",
        "raw_issue": {},
    }
    response = app.test_client().post("/api/auditor/chat", json={
        "architecture": rover_architecture(),
        "design_revision": 1,
        "message": "Resolve this issue.",
        "selected_issue": issue,
        "selected_issue_id": issue["issue_id"],
        "issues": [issue],
        "messages": [],
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["issue_resolved"] is True
    assert body["operation"] is None


def test_rover_schematic_uses_real_pi_3v3_and_expands_usb_conductors():
    architecture = rover_architecture()
    plan = compile_architecture_schematic(architecture)
    assert len(plan["parts"]) == 13
    assert len(plan["nets"]) == 25
    assert compiler_issues(plan, architecture) == []

    three_v3 = next(net for net in plan["nets"] if net.get("label") == "3V3_LOGIC")
    assert {(endpoint["part_id"], endpoint["pin"]) for endpoint in three_v3["endpoints"]} == {
        ("raspberry_pi", "3V3"),
        ("uart_shifter", "VCCA"),
    }
    usb_labels = {
        net.get("label") for net in plan["nets"]
        if str(net.get("label") or "").startswith("USB_LIDAR_")
    }
    assert usb_labels == {
        "USB_LIDAR_VBUS", "USB_LIDAR_GND", "USB_LIDAR_DPLUS", "USB_LIDAR_DMINUS"
    }
    assert plan["diagnostics"]["compiler_resolved_source_remaps"]
    assert plan["diagnostics"]["compiler_expanded_connections"]


def test_composite_usb_is_expanded_in_schematic_instead_of_reported_as_architecture_blockers():
    assert architecture_blockers_for_schematic(rover_architecture()) == []


def test_direct_traction_estop_is_verification_gate_not_uart_blocker():
    engine = run_electronic_engine(rover_architecture())
    gates = [
        issue for issue in engine.get("verification_items", [])
        if issue.get("rule_id") == "SAFETY.ESTOP_DC_SWITCHING_UNVERIFIED"
    ]
    assert len(gates) == 1
    assert gates[0]["subject_id"] == "estop_switch"


def test_cost_requirement_requires_quantity_aware_procurement_evidence():
    architecture = rover_architecture()
    architecture["requirements"] = [{
        "id": "req_cost",
        "category": "constraint",
        "subject": "project_cost",
        "operator": "<=",
        "value": 1000,
        "unit": "USD",
        "priority": "required",
    }]
    engine = run_electronic_engine(architecture)
    assert any(
        issue.get("rule_id") == "COST.PROCUREMENT_VALIDATION_REQUIRED"
        for issue in engine.get("verification_items", [])
    )
