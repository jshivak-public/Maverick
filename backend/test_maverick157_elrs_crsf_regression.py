from __future__ import annotations

import auditor as auditor_module
from auditor import audit_architecture
from chatbot_backend import apply_design_gate, normalize_architecture_response


def _production(raw_architecture: dict) -> dict:
    envelope = {
        "mode": "architecture",
        "message": "ELRS/CRSF regression fixture.",
        "questions": [],
        "architecture": raw_architecture,
    }
    return apply_design_gate(normalize_architecture_response(envelope), [])["architecture"]


def _receiver_rules(architecture: dict) -> set[str]:
    return {
        str(item.get("rule_id") or item.get("id") or "")
        for item in architecture.get("structural_blockers") or []
        if isinstance(item, dict) and item.get("subject_id") == "elrs_receiver"
    }


def crsf_elrs_receiver_architecture(*, persisted_terminals: bool = False, missing_return: bool = False) -> dict:
    """ELRS receiver linked to a flight-controller UART using CRSF naming."""
    receiver_to_fc = {
        "id": "receiver_tx_to_fc_rx",
        "from": "elrs_receiver",
        "to": "flight_controller",
        "protocol": "CRSF",
        "label": "CRSF receiver TX to FC RX",
        "wire_kind": "data",
    }
    fc_to_receiver = {
        "id": "fc_tx_to_receiver_rx",
        "from": "flight_controller",
        "to": "elrs_receiver",
        "protocol": "CRSF",
        "label": "CRSF FC TX to receiver RX",
        "wire_kind": "data",
    }
    if persisted_terminals:
        receiver_to_fc.update({"from_terminal": "TX", "to_terminal": "RX2"})
        fc_to_receiver.update({"from_terminal": "TX2", "to_terminal": "RX"})
    else:
        receiver_to_fc.update({"from_pin": "TX", "to_pin": "RX2"})
        fc_to_receiver.update({"from_pin": "TX2", "to_pin": "RX"})
    connections = [receiver_to_fc]
    if not missing_return:
        connections.append(fc_to_receiver)
    return {
        "title": "5-inch FPV quad with ELRS control",
        "components": [
            {
                "id": "flight_controller",
                "label": "F405 flight controller",
                "type": "Controller",
                "interfaces": ["UART2 CRSF"],
                "pins": ["TX2", "RX2"],
            },
            {
                "id": "elrs_receiver",
                "label": "ELRS receiver",
                "type": "Communication",
                "interfaces": ["2.4GHz ELRS RF", "CRSF UART"],
                "pins": ["TX", "RX"],
            },
        ],
        "connections": connections,
    }


def test_crsf_alias_is_validated_as_complete_crossed_uart_for_elrs_receiver():
    architecture = _production(crsf_elrs_receiver_architecture())
    assert "UART.MISSING_TX_RX" not in _receiver_rules(architecture)


def test_persisted_crsf_terminal_fields_preserve_complete_elrs_uart_link():
    architecture = _production(crsf_elrs_receiver_architecture(persisted_terminals=True))
    assert "UART.MISSING_TX_RX" not in _receiver_rules(architecture)


def test_incomplete_crsf_receiver_link_still_blocks():
    architecture = _production(crsf_elrs_receiver_architecture(missing_return=True))
    assert "UART.MISSING_TX_RX" in _receiver_rules(architecture)


def test_auditor_revalidation_drops_stale_elrs_uart_false_positive_without_llm(monkeypatch):
    architecture = _production(crsf_elrs_receiver_architecture(persisted_terminals=True))
    stale = {
        "issue_id": "UART.MISSING_TX_RX:elrs_receiver",
        "rule_id": "UART.MISSING_TX_RX",
        "severity": "structural_blocker",
        "blocking": True,
        "subject_type": "component",
        "subject_id": "elrs_receiver",
        "message": "Stale false-positive ELRS UART blocker.",
    }
    architecture["structural_blockers"] = [stale]
    architecture["validation_issues"] = [stale]

    def unexpected_llm(*args, **kwargs):
        raise AssertionError("stale CRSF/UART issue should disappear during deterministic revalidation")

    monkeypatch.setattr(auditor_module, "call_llm_json", unexpected_llm)
    audit = audit_architecture(architecture, design_revision=12)
    assert not any(
        item.get("rule_id") == "UART.MISSING_TX_RX"
        and item.get("subject_id") == "elrs_receiver"
        for item in audit["issues"]
    )
