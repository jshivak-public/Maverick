from __future__ import annotations

import auditor as auditor_module
from architecture.electronic_engine import run_electronic_engine
from architecture.service import normalize_architecture_response


def _raw_hbridge_response():
    return {
        "mode": "architecture",
        "architecture": {
            "title": "24 V rover drive",
            "materials": [],
            "components": [
                {
                    "id": "battery_pack",
                    "label": "24 V battery",
                    "type": "Power Source",
                    "voltage": "25.6 V nominal; 29.2 V full",
                    "interfaces": ["BAT+", "BAT-"],
                    "pins": ["BAT+", "BAT-"],
                },
                {
                    "id": "power_bus",
                    "label": "Fused 24 V distribution block",
                    "type": "Power Distribution",
                    "voltage": "24V_FUSED",
                    "interfaces": ["SOURCE", "MOTOR_BRANCH", "GND_BUS"],
                    "pins": ["SOURCE", "MOTOR_BRANCH", "GND_BUS"],
                },
                {
                    "id": "motor_driver",
                    "label": "Dual brushed motor driver",
                    "type": "Driver",
                    "role": "High-current drive stage for two motors",
                    "voltage": "24V_FUSED motor supply; 3.3 V control logic",
                    "interfaces": ["VIN+", "GND", "M1A", "M1B", "M2A", "M2B", "PWM1", "DIR1", "PWM2", "DIR2"],
                    "pins": ["VIN+", "GND", "M1A", "M1B", "M2A", "M2B", "PWM1", "DIR1", "PWM2", "DIR2"],
                    "description": "Dual H-bridge accepts PWM/DIR and drives two brushed motors.",
                },
                {
                    "id": "left_motor",
                    "label": "Left 24 V drive motor",
                    "type": "Actuator",
                    "voltage": "24 V switched H-bridge output",
                    "interfaces": ["M+", "M-", "SHAFT"],
                    "pins": ["M+", "M-", "SHAFT"],
                },
                {
                    "id": "right_motor",
                    "label": "Right 24 V drive motor",
                    "type": "Actuator",
                    "voltage": "24 V switched H-bridge output",
                    "interfaces": ["M+", "M-", "SHAFT"],
                    "pins": ["M+", "M-", "SHAFT"],
                },
            ],
            "connections": [
                {
                    "id": "c_bus_driver_vin",
                    "from": "power_bus",
                    "to": "motor_driver",
                    "label": "24V_MOTOR",
                    "interface": "motor driver positive supply",
                    "wire_kind": "power",
                    "from_pin": "MOTOR_BRANCH",
                    "to_pin": "VIN+",
                    "kind": "resource",
                },
                {
                    "id": "c_bus_driver_gnd",
                    "from": "power_bus",
                    "to": "motor_driver",
                    "label": "GND_COMMON",
                    "interface": "motor driver return",
                    "wire_kind": "power",
                    "from_pin": "GND_BUS",
                    "to_pin": "GND",
                    "kind": "resource",
                },
                *[
                    {
                        "id": edge_id,
                        "from": "motor_driver",
                        "to": motor_id,
                        "label": label,
                        "interface": interface,
                        "wire_kind": "power",
                        "from_pin": driver_pin,
                        "to_pin": motor_pin,
                        "description": description,
                        "reason": "Brushed motor is driven by the H-bridge output pair.",
                        "kind": "resource",
                    }
                    for edge_id, motor_id, label, interface, driver_pin, motor_pin, description in [
                        ("c_driver_left_mplus", "left_motor", "LEFT_MOTOR_A", "left H-bridge terminal A", "M1A", "M+", "Driver channel 1 terminal A feeds left motor terminal."),
                        ("c_driver_left_mminus", "left_motor", "LEFT_MOTOR_B", "left H-bridge terminal B", "M1B", "M-", "Driver channel 1 terminal B completes left motor drive circuit."),
                        ("c_driver_right_mplus", "right_motor", "RIGHT_MOTOR_A", "right H-bridge terminal A", "M2A", "M+", "Driver channel 2 terminal A feeds right motor terminal."),
                        ("c_driver_right_mminus", "right_motor", "RIGHT_MOTOR_B", "right H-bridge terminal B", "M2B", "M-", "Driver channel 2 terminal B completes right motor drive circuit."),
                    ]
                ],
            ],
            "workflow_steps": [],
            "validation_requirements": [],
        },
    }


def test_hbridge_outputs_are_not_split_or_compared_to_logic_voltage():
    normalized = normalize_architecture_response(_raw_hbridge_response())["architecture"]
    engine = run_electronic_engine(normalized)

    ids = {connection["id"] for connection in engine["architecture"]["connections"]}
    expected = {
        "c_driver_left_mplus",
        "c_driver_left_mminus",
        "c_driver_right_mplus",
        "c_driver_right_mminus",
    }
    assert expected <= ids
    assert not any(connection_id.endswith(("_positive", "_return")) for connection_id in ids if connection_id.startswith("c_driver_"))

    voltage_issues = [
        issue for issue in engine["issues"]
        if issue.get("rule_id") in {"POWER.VOLTAGE_INCOMPATIBLE", "POWER.VOLTAGE_CONFLICT_UNCERTAIN"}
    ]
    assert not any((issue.get("subject_id") or "").startswith("c_driver_") for issue in voltage_issues)

    components = {component["id"]: component for component in engine["architecture"]["components"]}
    driver_interfaces = {interface["name"]: interface for interface in components["motor_driver"]["typed_interfaces"]}
    assert driver_interfaces["M1A"]["interface_role"] == "load_output"
    assert driver_interfaces["M1A"]["direction"] == "output"
    assert driver_interfaces["M1A"]["voltage_domain"] == 24.0


def test_issue_panel_safety_wording_still_enters_repair_mode():
    prompt = (
        "Resolve this architecture issue: POWER.VOLTAGE_INCOMPATIBLE. "
        "Propose an approval-gated bounded repair immediately. Dry-run it against "
        "the authoritative validator and do not offer it unless it removes this exact issue."
    )
    assert auditor_module._auditor_repair_intent(prompt) is True
    assert auditor_module._auditor_explain_only_intent(prompt) is False


def test_issue_panel_request_uses_focused_llm_planner_before_generic_chat(monkeypatch):
    from main import app

    architecture = {
        "title": "Focused planner regression",
        "architecture_revision": 1,
        "components": [
            {"id": "driver", "label": "Driver", "type": "Driver", "pins": ["OUT"]},
            {"id": "load", "label": "Load", "type": "Actuator", "pins": ["IN"]},
        ],
        "connections": [{"id": "bad_edge", "from": "driver", "to": "load", "from_pin": "OUT", "to_pin": "IN", "kind": "resource"}],
        "materials": [],
    }
    issue = {
        "issue_id": "POWER.VOLTAGE_INCOMPATIBLE:bad_edge",
        "rule_id": "POWER.VOLTAGE_INCOMPATIBLE",
        "severity": "structural_blocker",
        "category": "requires_user_decision",
        "repairability": "not_repairable",
        "subject_id": "bad_edge",
        "subject_ids": ["driver", "load"],
        "message": "The endpoints appear to use incompatible voltage domains.",
        "evidence_ids": [],
        "raw_issue": {"connection_ids": ["bad_edge"], "affected_ids": ["driver", "load"]},
    }
    proposed = {
        "operation_id": "focused_fix",
        "operation": "disconnect_net",
        "connection_ids": ["bad_edge"],
        "reason": "Remove the exact invalid edge.",
        "rule_ids": ["POWER.VOLTAGE_INCOMPATIBLE"],
        "evidence_ids": [],
        "expected_design_revision": 1,
        "confidence": 0.8,
        "approval_required": True,
        "expected_result": {"removed_connection_ids": ["bad_edge"]},
    }
    calls = {"focused": 0}

    monkeypatch.setattr(auditor_module, "audit_architecture", lambda *args, **kwargs: {
        "architecture": architecture,
        "issues": [issue],
        "status": "needs_structural_fix",
        "issue_counts": {"structural_blockers": 1},
    })
    monkeypatch.setattr(auditor_module, "propose_operation", lambda *args, **kwargs: None)

    def focused(*args, **kwargs):
        calls["focused"] += 1
        return {"operation": proposed, "reason": "Graph-only bounded repair.", "rejected_reasons": []}

    monkeypatch.setattr(auditor_module, "propose_bounded_llm_operation", focused)
    monkeypatch.setattr(auditor_module, "_operation_effectiveness_preview", lambda *args, **kwargs: {
        "effective": True,
        "reason": "",
        "before_counts": {"structural_blockers": 1},
        "after_counts": {"structural_blockers": 0},
        "comparison": {"structural_blockers": "improved"},
        "diff": [],
    })
    monkeypatch.setattr(
        auditor_module,
        "call_llm_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("generic auditor chat should not run for a repair request")),
    )

    response = app.test_client().post("/api/auditor/chat", json={
        "architecture": architecture,
        "design_revision": 1,
        "message": (
            "Resolve this architecture issue. Propose an approval-gated bounded repair immediately. "
            "Dry-run it and do not offer it unless it removes this exact issue."
        ),
        "selected_issue": issue,
        "issues": [issue],
        "messages": [],
    })
    assert response.status_code == 200
    body = response.get_json()
    assert calls["focused"] == 1
    assert body["proposal_source"] == "focused_planner"
    assert body["operation"]["operation_id"] == "focused_fix"


def test_stale_hbridge_voltage_blocker_is_cleared_by_fresh_audit(monkeypatch):
    from main import app

    normalized = normalize_architecture_response(_raw_hbridge_response())["architecture"]
    normalized["architecture_revision"] = 1
    stale_issue = {
        "issue_id": "POWER.VOLTAGE_INCOMPATIBLE:c_driver_left_mplus_positive",
        "rule_id": "POWER.VOLTAGE_INCOMPATIBLE",
        "severity": "structural_blocker",
        "blocking": True,
        "subject_id": "c_driver_left_mplus_positive",
        "message": "Power connection joins incompatible voltage domains.",
    }
    monkeypatch.setattr(
        auditor_module,
        "call_llm_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("a stale false blocker must be cleared before any LLM call")),
    )

    response = app.test_client().post("/api/auditor/chat", json={
        "architecture": normalized,
        "design_revision": 1,
        "message": (
            "Resolve this architecture issue. Propose an approval-gated bounded repair immediately. "
            "Dry-run it and do not offer it unless it removes this exact issue."
        ),
        "selected_issue": stale_issue,
        "issues": [stale_issue],
        "messages": [],
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["issue_resolved"] is True
    assert body["operation"] is None
    assert body["audit_refresh"]
    assert not any(
        (issue.get("issue_id") or "").startswith("POWER.VOLTAGE_INCOMPATIBLE:c_driver_")
        for issue in body["audit_refresh"].get("issues", [])
    )
