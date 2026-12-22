from __future__ import annotations

import json

import auditor as auditor_module
from architecture.electronic_model import extract_signal_roles
from main import app


def _issue():
    return {
        "issue_id": "TEST.MISSING_LINK:device",
        "rule_id": "TEST.MISSING_LINK",
        "severity": "structural_blocker",
        "category": "automatically_repairable",
        "subject_id": "device",
        "subject_ids": ["device"],
        "message": "Device is missing a required link.",
        "evidence_ids": [],
        "raw_issue": {},
    }


def _architecture():
    return {
        "title": "Auditor effectiveness",
        "architecture_revision": 4,
        "components": [
            {"id": "device", "label": "Device", "type": "Controller", "pins": ["A"]},
            {"id": "peer", "label": "Peer", "type": "Sensor", "pins": ["B"]},
        ],
        "connections": [],
        "materials": [],
    }


def _operation():
    return {
        "operation_id": "connect_required_link",
        "operation": "connect_pins",
        "reason": "Connect the exact required endpoints.",
        "rule_ids": ["TEST.MISSING_LINK"],
        "evidence_ids": [],
        "expected_design_revision": 4,
        "confidence": 1.0,
        "approval_required": True,
        "connection": {
            "id": "required_link",
            "from": "device",
            "to": "peer",
            "from_pin": "A",
            "to_pin": "B",
            "kind": "data",
            "label": "Required link",
        },
        "expected_result": {"connection_id": "required_link"},
    }


def test_uart_txd_rxd_are_protocol_aware_and_not_misclassified_as_can():
    assert "TX" in extract_signal_roles("TXD", protocol="uart")
    assert "TXCAN" not in extract_signal_roles("TXD", protocol="uart")
    assert "RX" in extract_signal_roles("RXD", protocol="uart")
    assert "RXCAN" not in extract_signal_roles("RXD", protocol="uart")
    assert "TXCAN" in extract_signal_roles("TXD", protocol="can")
    assert "RXCAN" in extract_signal_roles("RXD", protocol="can")


def test_execute_operation_rejects_a_patch_when_selected_issue_remains(monkeypatch):
    issue = _issue()

    def fake_engine(candidate):
        canonical = json.loads(json.dumps(candidate))
        return {
            "architecture": canonical,
            "issues": [dict(issue)],
            "issue_counts": {
                "structural_blockers": 1,
                "verification_items": 0,
                "build_time_tests": 0,
                "advisories": 0,
                "informational": 0,
            },
            "structural_blockers": [dict(issue)],
            "verification_items": [],
            "build_time_tests": [],
            "advisories": [],
            "informational": [],
        }

    monkeypatch.setattr(auditor_module, "run_electronic_engine", fake_engine)
    architecture = _architecture()
    architecture["connections"] = [{
        "id": "existing_link",
        "from": "device",
        "to": "peer",
        "from_pin": "A",
        "to_pin": "B",
        "kind": "data",
    }]
    ineffective_operation = {
        "operation_id": "remove_unrelated_link",
        "operation": "disconnect_net",
        "connection_ids": ["existing_link"],
        "reason": "Remove an unrelated link without resolving the selected issue.",
        "rule_ids": ["TEST.MISSING_LINK"],
        "evidence_ids": [],
        "expected_design_revision": 4,
        "confidence": 1.0,
        "approval_required": True,
        "expected_result": {"removed_connection_ids": ["existing_link"]},
    }
    result = auditor_module.execute_operation(
        architecture,
        ineffective_operation,
        design_revision=4,
        issue_category="automatically_repairable",
        user_approved=True,
        target_issue=issue,
        require_issue_resolution=True,
    )
    assert result["committed"] is False
    assert "selected issue remains unresolved" in result["reason"]
    assert architecture["connections"][0]["id"] == "existing_link"


def test_repair_request_returns_first_dry_run_proven_proposal_without_general_chat(monkeypatch):
    issue = _issue()
    architecture = _architecture()

    monkeypatch.setattr(
        auditor_module,
        "audit_architecture",
        lambda *args, **kwargs: {
            "architecture": architecture,
            "issues": [issue],
            "status": "needs_structural_fix",
            "issue_counts": {"structural_blockers": 1, "verification_items": 0},
        },
    )
    monkeypatch.setattr(auditor_module, "propose_operation", lambda *args, **kwargs: _operation())
    monkeypatch.setattr(
        auditor_module,
        "_operation_effectiveness_preview",
        lambda *args, **kwargs: {
            "effective": True,
            "reason": "",
            "rejected": False,
            "before_counts": {"structural_blockers": 1, "verification_items": 0},
            "after_counts": {"structural_blockers": 0, "verification_items": 0},
            "comparison": {"structural_blockers": "improved"},
            "diff": [],
        },
    )
    monkeypatch.setattr(
        auditor_module,
        "call_llm_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("general auditor chat must not run before a repair proposal")),
    )

    response = app.test_client().post("/api/auditor/chat", json={
        "architecture": architecture,
        "design_revision": 4,
        "message": "Fix this blocker now.",
        "selected_issue": issue,
        "issues": [issue],
        "messages": [],
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["operation"]["operation_id"] == "connect_required_link"
    assert body["proposal_source"] == "deterministic"
    assert body["proposal_preview"]["after_counts"]["structural_blockers"] == 0

def test_real_missing_sda_repair_is_proposed_immediately_and_proven_without_llm(monkeypatch):
    from test_auditor import missing_sda_case

    architecture = missing_sda_case()
    audit = auditor_module.audit_architecture(architecture, design_revision=17)
    issue = next(item for item in audit["issues"] if item["rule_id"] == "I2C.MISSING_SDA")
    monkeypatch.setattr(
        auditor_module,
        "call_llm_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("deterministic safe repair should not call the model")),
    )
    response = app.test_client().post("/api/auditor/chat", json={
        "architecture": architecture,
        "design_revision": 17,
        "message": "Fix this blocker now.",
        "selected_issue": issue,
        "issues": [issue],
        "messages": [],
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["proposal_source"] == "deterministic"
    assert body["operation"]["operation"] == "connect_pins"
    assert body["operation"]["approval_required"] is True
    assert body["proposal_preview"]["before_counts"]["structural_blockers"] == 1
    assert body["proposal_preview"]["after_counts"]["structural_blockers"] == 0

def test_fix_the_only_blocker_auto_selects_it_and_returns_a_proposal(monkeypatch):
    from test_auditor import missing_sda_case

    architecture = missing_sda_case()
    monkeypatch.setattr(
        auditor_module,
        "call_llm_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("single deterministic blocker should not call the model")),
    )
    response = app.test_client().post("/api/auditor/chat", json={
        "architecture": architecture,
        "design_revision": 9,
        "message": "Fix the blocker.",
        "issues": [],
        "messages": [],
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["operation"]["operation"] == "connect_pins"
    assert body["proposal_preview"]["after_counts"]["structural_blockers"] == 0


def test_architecture_patch_merges_typed_interface_patch_alias_without_erasing_interfaces():
    architecture = {
        "title": "Typed patch alias",
        "architecture_revision": 3,
        "components": [
            {
                "id": "driver",
                "label": "Driver",
                "type": "Driver",
                "typed_interfaces": [
                    {
                        "id": "driver_gnd",
                        "component_id": "driver",
                        "pin": "GND",
                        "interface_kind": "ground",
                        "current_role": "return",
                    },
                    {
                        "id": "driver_out",
                        "component_id": "driver",
                        "pin": "OUT",
                        "interface_kind": "control",
                    },
                ],
            },
            {
                "id": "distribution",
                "label": "Distribution",
                "type": "Power Distribution",
                "typed_interfaces": [
                    {
                        "id": "distribution_gnd",
                        "component_id": "distribution",
                        "pin": "GND",
                        "interface_kind": "ground",
                        "current_role": "return",
                    }
                ],
            },
        ],
        "connections": [],
        "materials": [],
    }
    issue = {
        "issue_id": "POWER.MISSING_RETURN:driver",
        "rule_id": "POWER.MISSING_RETURN",
        "severity": "structural_blocker",
        "category": "requires_user_decision",
        "subject_id": "driver",
        "subject_ids": ["driver"],
        "message": "Driver return is missing.",
        "evidence_ids": [],
        "raw_issue": {},
    }
    raw_operation = {
        "operation": "architecture_patch",
        "reason": "Complete the return reference.",
        "confidence": 0.8,
        "operations": [
            {
                "operation": "update_component_property",
                "component_id": "driver",
                "property": "typed_interfaces",
                "patch": {
                    "driver_gnd": {
                        "pin": "GND",
                        "family": "power",
                        "interface_kind": "ground",
                        "current_role": "return",
                        "signal_role": "GROUND",
                    }
                },
            },
            {
                "operation": "connect_pins",
                "from_component_id": "driver",
                "from_interface_id": "driver_gnd",
                "from_pin": "GND",
                "to_component_id": "distribution",
                "to_interface_id": "distribution_gnd",
                "to_pin": "GND",
                "classification": "ground",
                "net_id": "gnd_common",
            },
        ],
    }
    operation, errors = auditor_module._sanitize_llm_operation(
        raw_operation,
        issue=issue,
        architecture=architecture,
        revision=3,
        evidence_records=[],
    )
    assert errors == []
    assert operation is not None
    typed_update = operation["operations"][0]
    assert typed_update["property"] == "typed_interfaces"
    assert isinstance(typed_update["value"], list)
    assert {item["id"] for item in typed_update["value"]} == {"driver_gnd", "driver_out"}
    driver_gnd = next(item for item in typed_update["value"] if item["id"] == "driver_gnd")
    assert driver_gnd["signal_role"] == "GROUND"


def test_execute_operation_rolls_back_if_issue_returns_after_persisted_state_validation(monkeypatch):
    issue = _issue()
    architecture = _architecture()
    architecture["components"][0]["role"] = "before"
    operation = {
        "operation_id": "update_role_once",
        "operation": "update_component_property",
        "reason": "Apply a bounded metadata correction.",
        "rule_ids": [issue["rule_id"]],
        "evidence_ids": [],
        "expected_design_revision": 4,
        "confidence": 1.0,
        "approval_required": True,
        "component_id": "device",
        "property": "role",
        "value": "after",
        "expected_result": {"remove_issue": issue["issue_id"]},
    }
    calls = {"count": 0}

    def fake_engine(candidate):
        calls["count"] += 1
        canonical = json.loads(json.dumps(candidate))
        # Before mutation: blocker exists. First post-mutation pass: it appears
        # resolved. Persisted-state pass: it reappears, which must force rollback.
        issues = [dict(issue)] if calls["count"] in {1, 3} else []
        return {
            "architecture": canonical,
            "issues": issues,
            "issue_counts": {
                "structural_blockers": len(issues),
                "verification_items": 0,
                "build_time_tests": 0,
                "advisories": 0,
                "informational": 0,
            },
            "structural_blockers": issues,
            "verification_items": [],
            "build_time_tests": [],
            "advisories": [],
            "informational": [],
        }

    monkeypatch.setattr(auditor_module, "run_electronic_engine", fake_engine)
    monkeypatch.setattr(auditor_module, "_refresh_multidisciplinary_map", lambda value: json.loads(json.dumps(value)))
    result = auditor_module.execute_operation(
        architecture,
        operation,
        design_revision=4,
        issue_category="requires_user_decision",
        user_approved=True,
        target_issue=issue,
        require_issue_resolution=True,
    )
    assert result["committed"] is False
    assert result["target_issue_resolved"] is False
    assert "returned during post-commit validation" in result["reason"]
    restored = next(component for component in result["architecture"]["components"] if component["id"] == "device")
    assert restored["role"] == "before"
