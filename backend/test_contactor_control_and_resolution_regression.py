from __future__ import annotations

import auditor as auditor_module
from architecture.electronic_engine import run_electronic_engine
from main import app


def _contactor_architecture():
    return {
        "title": "Contactor control regression",
        "architecture_revision": 6,
        "components": [
            {"id": "battery", "label": "Battery", "type": "Power Source", "voltage": "25.6 V", "pins": ["+", "-"]},
            {"id": "pdb", "label": "Power distribution", "type": "Power Distribution", "voltage": "25.6 V", "pins": ["VBAT", "GND"]},
            {
                "id": "safety",
                "label": "Independent safety watchdog relay",
                "type": "Other",
                "voltage": "24 V",
                "pins": ["PWR+", "GND", "SAFE_OUT"],
                "typed_interfaces": [
                    {"id": "safety_generic", "name": "24 V output", "kind": "power", "direction": "output", "pin": "SAFE_OUT"},
                ],
            },
            {
                "id": "contactor",
                "label": "24 V traction contactor",
                "type": "Driver",
                "role": "Removes motor drive power",
                "voltage": "25.6 V main; 24 V coil",
                "pins": ["LINE+", "LOAD+", "COIL+", "COIL-"],
                "typed_interfaces": [
                    {"id": "contactor_main", "name": "DC main contacts", "kind": "power", "direction": "input", "pin": "LINE+"},
                    {"id": "contactor_coil", "name": "24 V coil", "kind": "power", "direction": "input", "pin": "COIL+"},
                ],
            },
            {"id": "motor_driver", "label": "Motor driver load", "type": "Actuator", "pins": ["VBAT", "GND"]},
        ],
        "connections": [
            {"id": "battery_pos", "from": "battery", "to": "pdb", "from_pin": "+", "to_pin": "VBAT", "label": "VBAT", "wire_kind": "power"},
            {"id": "battery_neg", "from": "battery", "to": "pdb", "from_pin": "-", "to_pin": "GND", "label": "GND", "wire_kind": "power"},
            {"id": "contactor_line", "from": "pdb", "to": "contactor", "from_pin": "VBAT", "to_pin": "LINE+", "label": "VBAT fused", "wire_kind": "power"},
            {
                "id": "contactor_control",
                "from": "safety",
                "to": "contactor",
                "from_pin": "SAFE_OUT",
                "to_pin": "COIL+",
                "label": "Contactor coil safe",
                "wire_kind": "power",
                "from_interface_id": "safety_generic",
                "to_interface_id": "contactor_main",
            },
            {
                "id": "contactor_return",
                "from": "pdb",
                "to": "contactor",
                "from_pin": "GND",
                "to_pin": "COIL-",
                "label": "Contactor coil return",
                "wire_kind": "power",
                "to_interface_id": "contactor_main",
            },
            {"id": "contactor_load", "from": "contactor", "to": "motor_driver", "from_pin": "LOAD+", "to_pin": "VBAT", "label": "Traction load output", "wire_kind": "power"},
        ],
        "materials": [],
    }


def test_explicit_safety_output_to_contactor_coil_is_normalized_as_control():
    result = run_electronic_engine(_contactor_architecture())
    assert not any(
        issue.get("rule_id") == "DRIVER.MISSING_CONTROL" and issue.get("subject_id") == "contactor"
        for issue in result["issues"]
    )

    architecture = result["architecture"]
    control = next(item for item in architecture["connections"] if item["id"] == "contactor_control")
    coil_return = next(item for item in architecture["connections"] if item["id"] == "contactor_return")
    contactor = next(item for item in architecture["components"] if item["id"] == "contactor")
    interfaces = {item["id"]: item for item in contactor.get("typed_interfaces") or []}

    assert control["classification"] == "control"
    assert "CONTROL" in control["signal_roles"]
    assert interfaces[control["target_interface_id"]]["interface_kind"] == "control"
    assert interfaces[control["target_interface_id"]]["pin"] == "COIL+"
    assert coil_return["classification"] == "ground"
    assert interfaces[coil_return["target_interface_id"]]["interface_kind"] == "ground"
    assert interfaces[coil_return["target_interface_id"]]["pin"] == "COIL-"

    repair_rules = {item.get("rule") for item in architecture.get("repair_log") or []}
    assert "REPAIR.CONTACTOR_COIL_CONTROL" in repair_rules
    assert "REPAIR.CONTACTOR_COIL_RETURN" in repair_rules


def test_redesign_aliases_from_log_become_executable_patch_operations():
    architecture = run_electronic_engine(_contactor_architecture())["architecture"]
    safety = next(item for item in architecture["components"] if item["id"] == "safety")
    contactor = next(item for item in architecture["components"] if item["id"] == "contactor")
    source_interface = next(item for item in safety["typed_interfaces"] if item.get("pin") == "SAFE_OUT")
    target_interface = next(item for item in contactor["typed_interfaces"] if item.get("pin") == "COIL+")

    replacement_source = {**source_interface, "id": "safety_safe_out_control", "kind": "control", "interface_kind": "control", "interface_role": "control_output"}
    replacement_target = {**target_interface, "id": "contactor_coil_control", "kind": "control", "interface_kind": "control", "interface_role": "control_input"}
    raw_operation = {
        "operation": "architecture_patch",
        "reason": "Retype the existing safety-output-to-coil path without changing hardware.",
        "operations": [
            {
                "operation": "update_component_property",
                "component_id": "safety",
                "property": "typed_interfaces",
                "update": {"replace_interface_id": source_interface["id"], "interface": replacement_source},
            },
            {
                "operation": "update_component_property",
                "component_id": "contactor",
                "property": "typed_interfaces",
                "update": {"replace_interface_id": target_interface["id"], "interface": replacement_target},
            },
            {"operation": "disconnect_net", "connection_id": "contactor_control"},
            {
                "operation": "connect_pins",
                "from_component_id": "safety",
                "to_component_id": "contactor",
                "from_interface_id": replacement_source["id"],
                "to_interface_id": replacement_target["id"],
                "from_pin": "SAFE_OUT",
                "to_pin": "COIL+",
                "classification": "control",
                "signal_role": "CONTROL",
            },
        ],
    }
    issue = {
        "issue_id": "DRIVER.MISSING_CONTROL:contactor",
        "rule_id": "DRIVER.MISSING_CONTROL",
        "severity": "structural_blocker",
        "category": "requires_user_decision",
        "subject_id": "contactor",
        "subject_ids": ["contactor", "safety"],
        "message": "Traction contactor has no controller/source input.",
        "evidence_ids": [],
    }

    operation, errors = auditor_module._sanitize_llm_operation(
        raw_operation,
        issue=issue,
        architecture=architecture,
        revision=6,
        evidence_records=[],
    )
    assert errors == []
    assert operation is not None
    updates = [item for item in operation["operations"] if item["operation"] == "update_component_property"]
    connect = next(item for item in operation["operations"] if item["operation"] == "connect_pins")
    assert all(isinstance(item.get("value"), list) for item in updates)
    assert connect["from_pin_id"] == replacement_source["id"]
    assert connect["to_pin_id"] == replacement_target["id"]


def test_direct_blocker_resolver_returns_concrete_path_instead_of_generic_failure(monkeypatch):
    architecture = _contactor_architecture()
    issue = {
        "issue_id": "DRIVER.MISSING_CONTROL:contactor",
        "rule_id": "DRIVER.MISSING_CONTROL",
        "severity": "structural_blocker",
        "category": "repairable_after_lookup",
        "subject_id": "contactor",
        "subject_ids": ["contactor"],
        "message": "Traction contactor has no controller/source input.",
        "required_fields": ["control_input_connection"],
        "evidence_ids": [],
    }
    monkeypatch.setattr(auditor_module, "audit_architecture", lambda *args, **kwargs: {"architecture": architecture, "issues": [issue]})
    monkeypatch.setattr(auditor_module, "propose_operation", lambda *args, **kwargs: None)
    monkeypatch.setattr(auditor_module, "propose_bounded_llm_operation", lambda *args, **kwargs: {"operation": None, "rejected_reasons": ["dry_run_not_effective"]})
    monkeypatch.setattr(
        auditor_module,
        "propose_architecture_redesign_options",
        lambda *args, **kwargs: {
            "message": "A verified coil-control interface is still required.",
            "options": [],
            "unresolved_questions": ["Which safety output drives COIL+?"],
            "rejected_reasons": ["missing_interface_mapping"],
        },
    )

    response = app.test_client().post("/api/auditor/propose-operation", json={
        "architecture": architecture,
        "design_revision": 6,
        "issue": issue,
        "existing_evidence": [],
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["operation"] is None
    assert body["resolution_path"]["status"] == "needs_evidence"
    assert "control input connection" in body["resolution_path"]["next_action"].lower()
    assert body["unresolved_questions"] == ["Which safety output drives COIL+?"]
    assert "Next step:" in body["message"]
