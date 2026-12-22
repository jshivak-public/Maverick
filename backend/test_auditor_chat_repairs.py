from __future__ import annotations

import json

import auditor as auditor_module
from auditor import execute_operation, validate_operation
from main import app


def duplicate_uart_architecture():
    return {
        "title": "UART duplicate cleanup",
        "architecture_revision": 3,
        "components": [
            {"id": "arduino", "label": "Arduino", "type": "Controller", "pins": ["D0/RX", "D1/TX"]},
            {"id": "hc05", "label": "HC-05", "type": "Communication", "pins": ["TXD", "RXD"]},
            {"id": "r1", "label": "Divider R1", "type": "Passive", "pins": ["A", "B"]},
            {"id": "r2", "label": "Divider R2", "type": "Passive", "pins": ["A", "B"]},
            {"id": "battery", "label": "Battery", "type": "Power Source", "pins": ["BAT-"]},
        ],
        "connections": [
            {"id": "hc05_tx_to_arduino_rx", "from": "hc05", "to": "arduino", "from_pin": "TXD", "to_pin": "D0/RX", "label": "UART RX", "kind": "data"},
            {"id": "arduino_tx_to_divider_r1", "from": "arduino", "to": "r1", "from_pin": "D1/TX", "to_pin": "A", "label": "UART TX", "kind": "data"},
            {"id": "divider_r1_to_r2", "from": "r1", "to": "r2", "from_pin": "B", "to_pin": "A", "label": "Divider midpoint", "kind": "data"},
            {"id": "divider_r2_to_hc05", "from": "r2", "to": "hc05", "from_pin": "B", "to_pin": "RXD", "label": "UART TX divided", "kind": "data"},
            {"id": "arduino_tx_to_divider_arduino_nano_controller_uart_divider_r2", "from": "arduino", "to": "r2", "from_pin": "D1/TX", "to_pin": "A", "label": "Duplicate TX", "kind": "data"},
            {"id": "divider_to_hc05_rx_uart_divider_r2_hc05_bluetooth", "from": "r2", "to": "hc05", "from_pin": "B", "to_pin": "RXD", "label": "Duplicate RX", "kind": "data"},
            {"id": "divider_to_ground_uart_divider_r1_battery", "from": "r1", "to": "battery", "from_pin": "B", "to_pin": "BAT-", "label": "Conflicting ground", "kind": "data"},
        ],
        "materials": [],
    }


def normalized_uart_issue():
    return {
        "issue_id": "UART.MISSING_TX_RX:hc05",
        "rule_id": "UART.MISSING_TX_RX",
        "severity": "structural_blocker",
        "category": "requires_user_decision",
        "subject_id": "hc05",
        "subject_ids": ["hc05", "arduino", "r1", "r2", "battery"],
        "message": "Full-duplex UART device HC-05 lacks a complete crossed TX/RX link.",
        "evidence_ids": [],
        "raw_issue": {"affected_ids": ["hc05", "arduino", "r1", "r2", "battery"]},
    }


def multi_disconnect_operation():
    ids = [
        "arduino_tx_to_divider_arduino_nano_controller_uart_divider_r2",
        "divider_to_hc05_rx_uart_divider_r2_hc05_bluetooth",
        "divider_to_ground_uart_divider_r1_battery",
    ]
    return {
        "operation_id": "repair_uart_duplicates",
        "operation": "disconnect_net",
        "connection_ids": ids,
        "reason": "Remove only the three conflicting duplicate UART-divider connections.",
        "rule_ids": ["UART.MISSING_TX_RX"],
        "evidence_ids": [],
        "expected_design_revision": 3,
        "confidence": 0.95,
        "approval_required": True,
        "expected_result": {"removed_connection_ids": ids, "revalidate": True},
    }


def test_disconnect_net_accepts_and_commits_multiple_exact_connection_ids():
    operation = multi_disconnect_operation()
    assert validate_operation(operation) == []
    result = execute_operation(
        duplicate_uart_architecture(),
        operation,
        design_revision=3,
        issue_category="requires_user_decision",
        user_approved=True,
    )
    assert result["committed"] is True
    remaining = {item["id"] for item in result["architecture"]["connections"]}
    assert not set(operation["connection_ids"]) & remaining
    assert {
        "hc05_tx_to_arduino_rx",
        "arduino_tx_to_divider_r1",
        "divider_r1_to_r2",
        "divider_r2_to_hc05",
    } <= remaining


def test_auditor_chat_refreshes_and_removes_a_stale_uart_blocker_without_calling_llm(monkeypatch):
    def unexpected_llm(*args, **kwargs):
        raise AssertionError("the auditor must not call the LLM for an issue the current validator no longer reports")

    monkeypatch.setattr(auditor_module, "call_llm_json", unexpected_llm)
    response = app.test_client().post("/api/auditor/chat", json={
        "architecture": duplicate_uart_architecture(),
        "design_revision": 3,
        "message": "Resolve this architecture issue and propose the bounded repair.",
        "selected_issue": normalized_uart_issue(),
        "issues": [normalized_uart_issue()],
        "messages": [],
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["issue_resolved"] is True
    assert body["operation"] is None
    assert body["audit_refresh"]
    assert not any(
        issue.get("rule_id") == "UART.MISSING_TX_RX"
        for issue in body["audit_refresh"].get("issues", [])
    )


def test_llm_exact_disconnect_is_reclassified_as_user_decision_without_evidence():
    issue = normalized_uart_issue()
    issue["category"] = "repairable_after_lookup"
    operation, errors = auditor_module._sanitize_llm_operation(
        multi_disconnect_operation(),
        issue=issue,
        architecture=duplicate_uart_architecture(),
        revision=3,
        evidence_records=[],
    )
    assert errors == []
    assert operation is not None
    assert operation["issue_category"] == "requires_user_decision"


def test_apply_endpoint_accepts_persisted_exact_disconnect_misclassified_as_lookup():
    operation = multi_disconnect_operation()
    operation["issue_category"] = "repairable_after_lookup"
    response = app.test_client().post("/api/auditor/apply-operation", json={
        "architecture": duplicate_uart_architecture(),
        "design_revision": 3,
        "operation": operation,
        "issue_category": "repairable_after_lookup",
        "existing_evidence": [],
        "user_approved": True,
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["committed"] is True
    remaining = {item["id"] for item in body["architecture"]["connections"]}
    assert not set(operation["connection_ids"]) & remaining


def test_user_approved_exact_disconnect_can_commit_with_non_safety_blocker_warning(monkeypatch):
    architecture = {
        "title": "Approved topology edit",
        "architecture_revision": 1,
        "components": [
            {"id": "a", "label": "A", "type": "Controller", "pins": ["TX"]},
            {"id": "b", "label": "B", "type": "Communication", "pins": ["RX"]},
        ],
        "connections": [
            {"id": "edge_to_remove", "from": "a", "to": "b", "from_pin": "TX", "to_pin": "RX", "kind": "data"},
        ],
        "materials": [],
    }

    def fake_engine(candidate):
        canonical = json.loads(json.dumps(candidate))
        blocker_count = 0 if canonical.get("connections") else 1
        blocker = {
            "id": "UART.REVIEW_AFTER_EDIT",
            "rule_id": "UART.REVIEW_AFTER_EDIT",
            "severity": "structural_blocker",
            "message": "Review the intentionally disconnected topology.",
        }
        return {
            "architecture": canonical,
            "issues": [blocker] if blocker_count else [],
            "issue_counts": {
                "structural_blockers": blocker_count,
                "verification_items": 0,
                "build_time_tests": 0,
                "advisories": 0,
                "informational": 0,
            },
            "structural_blockers": [blocker] if blocker_count else [],
            "verification_items": [],
            "build_time_tests": [],
            "advisories": [],
            "informational": [],
        }

    monkeypatch.setattr(auditor_module, "run_electronic_engine", fake_engine)
    operation = {
        "operation_id": "approved_exact_disconnect",
        "operation": "disconnect_net",
        "connection_ids": ["edge_to_remove"],
        "reason": "Apply the exact user-approved topology cleanup.",
        "rule_ids": ["UART.MISSING_TX_RX"],
        "evidence_ids": [],
        "expected_design_revision": 1,
        "confidence": 0.9,
        "approval_required": True,
        "expected_result": {"removed_connection_ids": ["edge_to_remove"]},
        "issue_category": "repairable_after_lookup",
    }
    result = execute_operation(
        architecture,
        operation,
        design_revision=1,
        issue_category="repairable_after_lookup",
        user_approved=True,
    )
    assert result["committed"] is True
    assert result["committed_with_warnings"] is True
    assert result["warning_reasons"] == ["structural blocker count increased"]
    assert result["architecture"]["connections"] == []
