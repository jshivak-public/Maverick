from __future__ import annotations

from copy import deepcopy

import auditor
from architecture.electronic_engine import run_electronic_engine
from chatbot_backend import apply_design_gate, normalize_architecture_response
from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
from architecture_test_fixtures.mutations import compile_mutation


def _missing_sda_case():
    spec = next(item for item in ARCHETYPE_SPECS if item.mutation == "missing_sda")
    return compile_mutation(spec).architecture


def test_controller_command_path_is_not_misclassified_as_driver_or_missing_uart():
    architecture = {
        "title": "Controller and motor driver",
        "components": [
            {
                "id": "navigation_computer",
                "label": "Navigation computer",
                "type": "Computer",
                "layer": "compute",
                "role": "Sends motion commands",
                "pins": ["TX", "RX", "5V", "GND"],
                "interfaces": ["UART"],
                "voltage": "5 V power; 3.3 V GPIO",
            },
            {
                "id": "motion_controller",
                "label": "ESP32 real-time controller",
                "type": "Controller",
                "layer": "compute",
                "role": "Receives navigation commands and commands the motor driver",
                "pins": ["RX2", "TX2", "MOTOR_TX", "5V", "GND"],
                "interfaces": ["UART full duplex", "motor driver command"],
                "voltage": "5 V power; 3.3 V GPIO",
            },
            {
                "id": "motor_driver",
                "label": "Dual motor driver",
                "type": "Driver",
                "layer": "actuator",
                "role": "Drives traction motor",
                "pins": ["S1", "0V", "B+", "B-", "M1A", "M1B"],
                "voltage": "12 V motor; 3.3 V control",
            },
            {
                "id": "motor",
                "label": "Traction motor",
                "type": "Actuator",
                "layer": "actuator",
                "pins": ["M+", "M-"],
                "voltage": "12 V reversible output",
            },
        ],
        "connections": [
            {"id": "nav_tx", "from": "navigation_computer", "to": "motion_controller", "from_pin": "TX", "to_pin": "RX2", "kind": "data", "label": "UART_TX"},
            {"id": "nav_rx", "from": "motion_controller", "to": "navigation_computer", "from_pin": "TX2", "to_pin": "RX", "kind": "data", "label": "UART_RX"},
            {"id": "motor_cmd", "from": "motion_controller", "to": "motor_driver", "from_pin": "MOTOR_TX", "to_pin": "S1", "kind": "control", "label": "MOTOR_COMMAND"},
            {"id": "motor_a", "from": "motor_driver", "to": "motor", "from_pin": "M1A", "to_pin": "M+", "kind": "resource", "wire_kind": "power", "label": "MOTOR_A"},
            {"id": "motor_b", "from": "motor_driver", "to": "motor", "from_pin": "M1B", "to_pin": "M-", "kind": "resource", "wire_kind": "power", "label": "MOTOR_B"},
        ],
    }
    result = run_electronic_engine(architecture)
    issues = result["issues"]
    assert not any(item.get("rule_id") == "DRIVER.MISSING_OUTPUT" and item.get("subject_id") == "motion_controller" for item in issues)
    assert not any(item.get("rule_id") == "UART.MISSING_TX_RX" and item.get("subject_id") == "motion_controller" for item in issues)

    # Exercise the exact HTTP production path as well. Normalization enriches
    # classifications and interfaces, which is where the user-reported false
    # controller-as-driver and missing-UART blockers originally appeared.
    gated = apply_design_gate(normalize_architecture_response({
        "mode": "architecture",
        "message": "Production path controller regression.",
        "questions": [],
        "architecture": architecture,
    }), [])
    production_architecture = gated["architecture"]
    production_issues = [
        *production_architecture.get("structural_blockers", []),
        *production_architecture.get("verification_items", []),
    ]
    assert not any(item.get("rule_id") == "DRIVER.MISSING_OUTPUT" and item.get("subject_id") == "motion_controller" for item in production_issues)
    assert not any(item.get("rule_id") == "UART.MISSING_TX_RX" and item.get("subject_id") == "motion_controller" for item in production_issues)


def test_redesign_planner_returns_only_dry_run_proven_option(monkeypatch):
    architecture = _missing_sda_case()
    audit = auditor.audit_architecture(architecture, design_revision=7)
    issue = next(item for item in audit["issues"] if item["rule_id"] == "I2C.MISSING_SDA")
    deterministic = auditor.propose_operation(issue, audit["architecture"], 7)
    assert deterministic and deterministic["operation"] == "connect_pins"
    raw_suboperation = {
        key: deepcopy(value)
        for key, value in deterministic.items()
        if key in {
            "operation", "from_component_id", "from_pin_id", "to_component_id", "to_pin_id",
            "net_id", "net_label", "wire_kind", "kind", "direction", "compatibility_status", "reason",
        }
    }

    response_payload = {
        "message": "The local I2C topology needs one missing crossed bus member.",
        "blockers": [{"rule_id": "I2C.MISSING_SDA", "subject_id": issue.get("subject_id"), "explanation": issue.get("message")}],
        "options": [{
            "id": "restore_sda",
            "label": "Restore the missing SDA path",
            "summary": "Connect the existing controller and peripheral SDA interfaces.",
            "rationale": "The two existing exact interfaces form the missing bus member.",
            "tradeoffs": ["No component replacement required"],
            "recommended": True,
            "operation": {
                "operation": "architecture_patch",
                "reason": "Restore the missing SDA relationship.",
                "operations": [raw_suboperation],
                "confidence": 0.95,
                "expected_result": {"rule_removed": "I2C.MISSING_SDA"},
            },
        }],
        "unresolved_questions": [],
    }
    import json
    monkeypatch.setattr(auditor, "call_llm_json", lambda **_: json.dumps(response_payload))

    result = auditor.propose_architecture_redesign_options(
        audit["architecture"], issue, design_revision=7, existing_evidence=[]
    )
    assert len(result["options"]) == 1
    assert result["options"][0]["operation"]["operation"] == "architecture_patch"
    assert result["options"][0]["preview"]["effective"] is True
