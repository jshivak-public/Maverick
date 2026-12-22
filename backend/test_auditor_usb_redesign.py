from __future__ import annotations

from copy import deepcopy

from architecture.electronic_engine import run_electronic_engine
from auditor import execute_operation, propose_operation


def _iface(interface_id: str, name: str, kind: str, protocol: str, role: str, direction: str) -> dict:
    return {
        "id": interface_id,
        "name": name,
        "interface_kind": kind,
        "protocol": protocol,
        "signal_roles": [role] if role else [],
        "direction": direction,
        "required": True,
        "required_for_operation": True,
    }


def malformed_pi_lidar_architecture() -> dict:
    return {
        "architecture_revision": 1,
        "components": [
            {
                "id": "pi5",
                "label": "Raspberry Pi 5 navigator",
                "type": "Computer",
                "layer": "compute",
                "typed_interfaces": [
                    _iface("pi5_usb_vbus", "USB VBUS", "power_source", "USB", "VBUS", "output"),
                    _iface("pi5_usb_gnd", "USB GND", "ground", "USB", "GROUND", "bidirectional"),
                    _iface("pi5_usb_dplus", "USB D+", "data", "USB", "D+", "bidirectional"),
                    _iface("pi5_usb_dminus", "USB D-", "data", "USB", "D-", "bidirectional"),
                    _iface("pi5_data_usb_a", "USB-A opaque port", "data", "USB", "DATA", "bidirectional"),
                ],
            },
            {
                "id": "lidar",
                "label": "YDLIDAR X4",
                "type": "Sensor",
                "layer": "sensor",
                "typed_interfaces": [
                    _iface("lidar_uart_tx", "UART TX", "data", "UART", "TX", "output"),
                    _iface("lidar_5v", "5V input", "power_input", "", "POSITIVE_INPUT", "input"),
                    _iface("lidar_gnd", "Ground", "ground", "", "GROUND", "bidirectional"),
                ],
            },
        ],
        "connections": [
            {
                "id": "c_lidar_pi_uart",
                "from": "lidar",
                "to": "pi5",
                "from_interface_id": "lidar_uart_tx",
                "to_interface_id": "pi5_data_usb_a",
                "protocol": "UART",
                "wire_kind": "data",
                "classification": "data",
                "label": "LiDAR UART direct to Pi USB",
            }
        ],
    }


def _usb_issues(engine: dict) -> set[tuple[str, str]]:
    return {
        (str(issue.get("rule_id")), str(issue.get("subject_id")))
        for issue in engine.get("issues") or []
        if str(issue.get("rule_id") or "").startswith("USB.")
    }


def test_usb_missing_dplus_offers_approval_gated_bridge_redesign_and_commits_atomically():
    original = malformed_pi_lidar_architecture()
    engine = run_electronic_engine(original)
    issue = next(
        item for item in engine["issues"]
        if item.get("rule_id") == "USB.MISSING_DPLUS" and item.get("subject_id") == "pi5"
    )
    proposal = propose_operation(issue, engine["architecture"], 1)

    assert proposal is not None
    assert proposal["operation"] == "architecture_patch"
    assert proposal["approval_required"] is True
    assert proposal["correlated_rule_ids"] == [
        "USB.MISSING_DPLUS", "USB.MISSING_DMINUS", "USB.MISSING_VBUS", "USB.MISSING_GND"
    ]
    nested = proposal["operations"]
    assert any(item.get("operation") == "add_component" for item in nested)
    assert sum(item.get("operation") == "connect_pins" for item in nested) >= 7

    before = deepcopy(engine["architecture"])
    rejected = execute_operation(
        before,
        proposal,
        design_revision=1,
        issue_category="requires_user_decision",
        user_approved=False,
        target_issue=issue,
        require_issue_resolution=True,
    )
    assert rejected["committed"] is False
    assert before == engine["architecture"]

    proposal["issue_category"] = "requires_user_decision"
    applied = execute_operation(
        before,
        proposal,
        design_revision=1,
        issue_category="requires_user_decision",
        user_approved=True,
        target_issue=issue,
        require_issue_resolution=True,
    )
    assert applied["committed"] is True
    after = applied["architecture"]
    assert "c_lidar_pi_uart" not in {item.get("id") for item in after["connections"]}
    assert any("usb_uart_adapter" in str(item.get("id")) for item in after["components"])
    assert not _usb_issues(applied["validation_after"])
    assert original == malformed_pi_lidar_architecture()


def test_usb_redesign_keeps_data_and_power_conductors_separate():
    engine = run_electronic_engine(malformed_pi_lidar_architecture())
    issue = next(item for item in engine["issues"] if item.get("rule_id") == "USB.MISSING_DPLUS" and item.get("subject_id") == "pi5")
    proposal = propose_operation(issue, engine["architecture"], 1)
    proposal["issue_category"] = "requires_user_decision"
    applied = execute_operation(
        engine["architecture"], proposal, design_revision=1,
        issue_category="requires_user_decision", user_approved=True,
        target_issue=issue, require_issue_resolution=True,
    )
    labels = {str(item.get("label")) for item in applied["architecture"]["connections"]}
    assert {"USB_VBUS", "USB_GND", "USB_DPLUS", "USB_DMINUS"} <= labels
    assert len({"USB_VBUS", "USB_GND", "USB_DPLUS", "USB_DMINUS"} & labels) == 4
