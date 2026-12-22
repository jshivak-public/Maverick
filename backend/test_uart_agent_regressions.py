from __future__ import annotations

import auditor as auditor_module
from auditor import audit_architecture, execute_operation, validate_operation
from chatbot_backend import apply_design_gate, normalize_architecture_response
from main import app


def _production(raw_architecture: dict) -> dict:
    envelope = {
        "mode": "architecture",
        "message": "UART regression fixture.",
        "questions": [],
        "architecture": raw_architecture,
    }
    return apply_design_gate(normalize_architecture_response(envelope), [])["architecture"]


def _rule_ids(issues) -> set[str]:
    return {
        str(item.get("rule_id") or item.get("id") or "")
        for item in issues or []
        if isinstance(item, dict)
    }


def usb_lidar_architecture() -> dict:
    """A USB-operated lidar whose product metadata also advertises UART."""
    return {
        "title": "USB-operated RPLIDAR",
        "components": [
            {
                "id": "host",
                "label": "Compute host",
                "type": "Controller",
                "interfaces": ["USB host"],
                "pins": ["USB VBUS", "USB GND", "USB D+", "USB D-"],
            },
            {
                "id": "lidar_sensor",
                "label": "RPLIDAR A1M8",
                "type": "Sensor",
                # UART is a product capability, not the selected operating path.
                "interfaces": ["UART", "Micro-USB"],
                "pins": ["Micro-USB VBUS", "Micro-USB GND", "Micro-USB D+", "Micro-USB D-"],
            },
            {
                "id": "supply",
                "label": "5 V regulated supply",
                "type": "Power Source",
                "voltage": "5V",
                "pins": ["5V", "GND"],
            },
        ],
        "connections": [
            {
                "id": "host_power",
                "from": "supply",
                "to": "host",
                "from_pin": "5V",
                "to_pin": "USB VBUS",
                "label": "USB VBUS",
                "wire_kind": "power",
            },
            {
                "id": "host_ground",
                "from": "supply",
                "to": "host",
                "from_pin": "GND",
                "to_pin": "USB GND",
                "label": "USB GND",
                "wire_kind": "ground",
            },
            {
                "id": "lidar_vbus",
                "from": "host",
                "to": "lidar_sensor",
                "from_pin": "USB VBUS",
                "to_pin": "Micro-USB VBUS",
                "label": "Micro-USB VBUS",
                "protocol": "USB",
                "wire_kind": "power",
            },
            {
                "id": "lidar_ground",
                "from": "host",
                "to": "lidar_sensor",
                "from_pin": "USB GND",
                "to_pin": "Micro-USB GND",
                "label": "Micro-USB GND",
                "protocol": "USB",
                "wire_kind": "ground",
            },
            {
                "id": "lidar_dplus",
                "from": "host",
                "to": "lidar_sensor",
                "from_pin": "USB D+",
                "to_pin": "Micro-USB D+",
                "label": "USB D+",
                "protocol": "USB",
                "wire_kind": "data",
            },
            {
                "id": "lidar_dminus",
                "from": "host",
                "to": "lidar_sensor",
                "from_pin": "USB D-",
                "to_pin": "Micro-USB D-",
                "label": "USB D-",
                "protocol": "USB",
                "wire_kind": "data",
            },
        ],
    }


def incomplete_full_duplex_uart_architecture() -> dict:
    return {
        "title": "Incomplete full-duplex UART link",
        "components": [
            {
                "id": "host",
                "label": "Host controller",
                "type": "Controller",
                "interfaces": ["UART TX", "UART RX"],
                "pins": ["TX", "RX"],
            },
            {
                "id": "device",
                "label": "Serial peripheral",
                "type": "Communication",
                "interfaces": ["UART TX", "UART RX"],
                "pins": ["TX", "RX"],
            },
            {
                "id": "supply",
                "label": "5 V supply",
                "type": "Power Source",
                "voltage": "5V",
                "pins": ["5V", "GND"],
            },
        ],
        "connections": [
            {
                "id": "host_pos",
                "from": "supply",
                "to": "host",
                "label": "5V",
                "wire_kind": "power",
                "from_pin": "5V",
                "to_pin": "5V",
            },
            {
                "id": "host_ret",
                "from": "supply",
                "to": "host",
                "label": "GND",
                "wire_kind": "power",
                "from_pin": "GND",
                "to_pin": "GND",
            },
            {
                "id": "device_pos",
                "from": "supply",
                "to": "device",
                "label": "5V",
                "wire_kind": "power",
                "from_pin": "5V",
                "to_pin": "5V",
            },
            {
                "id": "device_ret",
                "from": "supply",
                "to": "device",
                "label": "GND",
                "wire_kind": "power",
                "from_pin": "GND",
                "to_pin": "GND",
            },
            {
                "id": "host_tx_to_device_rx",
                "from": "host",
                "to": "device",
                "protocol": "UART",
                "label": "Host TX to device RX",
                "wire_kind": "data",
                "from_pin": "TX",
                "to_pin": "RX",
            },
        ],
    }


def test_broad_uart_capability_does_not_block_a_usb_operating_path():
    architecture = _production(usb_lidar_architecture())
    assert "UART.MISSING_TX_RX" not in _rule_ids(architecture.get("structural_blockers"))


def test_true_incomplete_full_duplex_uart_gets_a_transactional_crossed_link_repair():
    architecture = _production(incomplete_full_duplex_uart_architecture())
    assert "UART.MISSING_TX_RX" in _rule_ids(architecture.get("structural_blockers"))

    audit = audit_architecture(architecture, design_revision=9)
    issue = next(item for item in audit["issues"] if item["rule_id"] == "UART.MISSING_TX_RX")
    operation = issue["proposed_operations"][0]

    assert operation["operation"] == "connect_pins_batch"
    assert len(operation["connections"]) == 1
    assert validate_operation(operation) == []

    result = execute_operation(
        audit["architecture"],
        operation,
        design_revision=9,
        issue_category=issue["category"],
        user_approved=True,
        target_issue=issue,
        require_issue_resolution=True,
    )
    assert result["committed"] is True
    assert "UART.MISSING_TX_RX" not in _rule_ids(result["validation_after"]["issues"])


def test_auditor_first_issue_prompt_returns_a_proven_uart_solution_without_llm(monkeypatch):
    architecture = _production(incomplete_full_duplex_uart_architecture())
    audit = audit_architecture(architecture, design_revision=4)
    issue = next(item for item in audit["issues"] if item["rule_id"] == "UART.MISSING_TX_RX")

    def unexpected_llm(*args, **kwargs):
        raise AssertionError("deterministic UART repair should be returned before an LLM call")

    monkeypatch.setattr(auditor_module, "call_llm_json", unexpected_llm)
    response = app.test_client().post("/api/auditor/chat", json={
        "architecture": architecture,
        "design_revision": 4,
        "message": "What should I do about this?",
        "selected_issue": issue,
        "selected_issue_id": issue["issue_id"],
        "issues": audit["issues"],
        "messages": [],
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["operation"]["operation"] == "connect_pins_batch"
    assert body["proposal_source"] == "deterministic"
    assert body["proposal_preview"]["effective"] is True
    assert body["proposal_preview"]["after_counts"]["structural_blockers"] < body["proposal_preview"]["before_counts"]["structural_blockers"]
    assert "confirmed" in body["message"].lower()


def test_normalized_deterministic_operations_use_public_auditor_categories():
    architecture = _production(incomplete_full_duplex_uart_architecture())
    audit = audit_architecture(architecture, design_revision=2)
    issue = next(item for item in audit["issues"] if item["rule_id"] == "UART.MISSING_TX_RX")
    operation = issue["proposed_operations"][0]
    assert operation["issue_category"] == "automatically_repairable"


def test_lookup_blocker_returns_a_clean_first_turn_resolution_path_without_llm(monkeypatch):
    from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
    from architecture_test_fixtures.mutations import compile_mutation

    spec = next(item for item in ARCHETYPE_SPECS if item.name == "Temperature data logger")
    mutation = compile_mutation(spec)
    architecture = _production(mutation.architecture)
    audit = audit_architecture(architecture, design_revision=6)
    issue = next(item for item in audit["issues"] if item["rule_id"] == mutation.expectation.rule_id)
    assert issue["category"] == "repairable_after_lookup"
    assert issue["proposed_operations"] == []

    def unexpected_llm(*args, **kwargs):
        raise AssertionError("missing evidence should produce a concrete resolution path, not an LLM guess")

    monkeypatch.setattr(auditor_module, "call_llm_json", unexpected_llm)
    response = app.test_client().post("/api/auditor/chat", json={
        "architecture": architecture,
        "design_revision": 6,
        "message": "Resolve this issue.",
        "selected_issue": issue,
        "selected_issue_id": issue["issue_id"],
        "issues": audit["issues"],
        "messages": [],
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["operation"] is None
    assert body["resolution_path"]["status"] == "needs_evidence"
    assert body["resolution_path"]["required_fields"]
    assert "next step" in body["message"].lower()


def test_wireless_reclassification_proposal_removes_conductive_air_link_blocker():
    from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
    from architecture_test_fixtures.mutations import compile_mutation

    spec = next(item for item in ARCHETYPE_SPECS if item.name == "BLE beacon")
    mutation = compile_mutation(spec)
    architecture = _production(mutation.architecture)
    audit = audit_architecture(architecture, design_revision=7)
    issue = next(item for item in audit["issues"] if item["rule_id"] == "RF.CONDUCTIVE_AIR_LINK")
    operation = issue["proposed_operations"][0]
    assert operation["operation"] == "disconnect_net"

    result = execute_operation(
        audit["architecture"],
        operation,
        design_revision=7,
        issue_category=issue["category"],
        user_approved=True,
        target_issue=issue,
        require_issue_resolution=True,
    )
    assert result["committed"] is True
    assert "RF.CONDUCTIVE_AIR_LINK" not in _rule_ids(result["validation_after"]["issues"])
    converted = next(
        item for item in result["architecture"]["connections"]
        if item.get("id") == operation["connection_id"]
    )
    assert converted["nonconductive_relationship"] is True
    assert converted["conductive"] is False


def test_mechanical_relationship_reclassification_removes_electrical_mismatch():
    from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
    from architecture_test_fixtures.mutations import compile_mutation

    spec = next(item for item in ARCHETYPE_SPECS if item.name == "Servo pan-tilt mechanism")
    mutation = compile_mutation(spec)
    architecture = _production(mutation.architecture)
    audit = audit_architecture(architecture, design_revision=8)
    issue = next(item for item in audit["issues"] if item["rule_id"] == "MECHANICAL.ELECTRICAL_MISMATCH")
    operation = issue["proposed_operations"][0]
    assert operation["relationship_classification"] == "mechanical"

    result = execute_operation(
        audit["architecture"],
        operation,
        design_revision=8,
        issue_category=issue["category"],
        user_approved=True,
        target_issue=issue,
        require_issue_resolution=True,
    )
    assert result["committed"] is True
    assert "MECHANICAL.ELECTRICAL_MISMATCH" not in _rule_ids(result["validation_after"]["issues"])
    relationship = next(
        item for item in result["architecture"]["connections"]
        if item.get("id") == operation["connection_id"]
    )
    assert relationship["classification"] == "mechanical"
    assert relationship["conductive"] is False


def test_common_missing_usb_and_can_conductors_get_effective_first_turn_repairs():
    from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
    from architecture_test_fixtures.mutations import compile_mutation

    names = [
        "USB environmental sensor",
        "USB-to-UART adapter",
        "USB power bank",
        "CAN telemetry logger",
        "Automotive instrument display",
    ]
    for name in names:
        spec = next(item for item in ARCHETYPE_SPECS if item.name == name)
        mutation = compile_mutation(spec)
        architecture = _production(mutation.architecture)
        audit = audit_architecture(architecture, design_revision=10)
        issue = next(item for item in audit["issues"] if item["rule_id"] == mutation.expectation.rule_id)
        operation = issue["proposed_operations"][0]
        assert operation["operation"] == "connect_pins", name
        result = execute_operation(
            audit["architecture"],
            operation,
            design_revision=10,
            issue_category=issue["category"],
            user_approved=True,
            target_issue=issue,
            require_issue_resolution=True,
        )
        assert result["committed"] is True, name
        assert mutation.expectation.rule_id not in _rule_ids(result["validation_after"]["issues"]), name
