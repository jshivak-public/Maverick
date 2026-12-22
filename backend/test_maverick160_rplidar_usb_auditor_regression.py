from __future__ import annotations

import auditor as auditor_module
from architecture.electronic_engine import run_electronic_engine
from main import app


def rplidar_composite_usb_architecture(*, persisted_legacy_protocol: bool = False) -> dict:
    usb_connection = {
        "id": "c24",
        "from": "raspberry_pi",
        "to": "rplidar",
        "label": "USB_5V_DATA",
        "interface": "USB host composite connection",
        "wire_kind": "data",
        "from_pin": "USB host",
        "to_pin": "USB",
        "wire": "USB-A to USB cable",
        "description": "USB supplies LiDAR 5 V and carries serial scan data to Pi.",
        "kind": "data",
        "direction": "bidirectional",
        "compatibility_status": "compatible",
    }
    if persisted_legacy_protocol:
        usb_connection.update({"protocol": "uart", "power_conductors": ["positive"]})
    return {
        "architecture_revision": 1,
        "components": [
            {
                "id": "battery_pack",
                "label": "12 V battery",
                "type": "Power Source",
                "layer": "power",
                "voltage": "12 V",
                "pins": ["VBAT+", "VBAT-"],
            },
            {
                "id": "logic_buck",
                "label": "5 V regulator",
                "type": "Regulator",
                "layer": "power",
                "voltage": "12 V input, 5 V output",
                "pins": ["VIN", "GND_IN", "VOUT", "GND_OUT"],
            },
            {
                "id": "raspberry_pi",
                "label": "Raspberry Pi 4",
                "type": "Controller",
                "layer": "compute",
                "voltage": "5V_LOGIC",
                "interfaces": ["5 V power", "USB host"],
                "pins": ["5V", "GND", "USB host"],
            },
            {
                "id": "rplidar",
                "label": "RPLIDAR A1 obstacle scanner",
                "type": "Sensor",
                "layer": "sensor",
                "voltage": "5 V via USB",
                "interfaces": ["USB serial and power"],
                "pins": ["USB"],
            },
        ],
        "connections": [
            {
                "id": "c1",
                "from": "battery_pack",
                "to": "logic_buck",
                "label": "12V",
                "wire_kind": "power",
                "from_pin": "VBAT+",
                "to_pin": "VIN",
                "kind": "resource",
                "direction": "output",
            },
            {
                "id": "c2",
                "from": "battery_pack",
                "to": "logic_buck",
                "label": "GND_COMMON",
                "wire_kind": "power",
                "from_pin": "VBAT-",
                "to_pin": "GND_IN",
                "kind": "resource",
                "direction": "output",
            },
            {
                "id": "c3",
                "from": "logic_buck",
                "to": "raspberry_pi",
                "label": "5V_LOGIC",
                "wire_kind": "power",
                "from_pin": "VOUT",
                "to_pin": "5V",
                "kind": "resource",
                "direction": "output",
            },
            {
                "id": "c4",
                "from": "logic_buck",
                "to": "raspberry_pi",
                "label": "GND_COMMON",
                "wire_kind": "power",
                "from_pin": "GND_OUT",
                "to_pin": "GND",
                "kind": "resource",
                "direction": "output",
            },
            usb_connection,
        ],
    }


def _rule_subjects(result: dict) -> set[tuple[str, str]]:
    return {
        (str(item.get("rule_id")), str(item.get("subject_id")))
        for item in result.get("issues") or []
    }


def test_composite_usb_host_device_link_carries_vbus_return_and_data_quartet():
    result = run_electronic_engine(rplidar_composite_usb_architecture())
    connection = next(item for item in result["architecture"]["connections"] if item["id"] == "c24")
    assert connection["protocol"] == "usb"
    assert set(connection["power_conductors"]) == {"positive", "return"}
    issues = _rule_subjects(result)
    assert ("POWER.MISSING_RETURN", "rplidar") not in issues
    assert ("POWER.MISSING_POSITIVE", "rplidar") not in issues
    assert not any(rule.startswith("USB.MISSING_") for rule, subject in issues if subject in {"rplidar", "raspberry_pi"})
    assert ("UART.MISSING_TX_RX", "rplidar") not in issues


def test_persisted_positive_only_uart_misclassification_is_repaired_deterministically():
    result = run_electronic_engine(rplidar_composite_usb_architecture(persisted_legacy_protocol=True))
    connection = next(item for item in result["architecture"]["connections"] if item["id"] == "c24")
    assert connection["protocol"] == "usb"
    assert set(connection["power_conductors"]) == {"positive", "return"}
    assert any(
        item.get("rule") == "CONNECTION.COMPOSITE_USB_PROTOCOL" and item.get("subject_id") == "c24"
        for item in result["repair_log"]
    )
    assert ("POWER.MISSING_RETURN", "rplidar") not in _rule_subjects(result)


def test_auditor_refresh_removes_stale_rplidar_return_blocker_without_llm(monkeypatch):
    architecture = rplidar_composite_usb_architecture(persisted_legacy_protocol=True)
    stale_issue = {
        "issue_id": "POWER.MISSING_RETURN:rplidar",
        "rule_id": "POWER.MISSING_RETURN",
        "subject_id": "rplidar",
        "severity": "structural_blocker",
        "blocking": True,
        "message": "RPLIDAR A1 obstacle scanner has no ground/return path to a real source reference.",
        "required_fields": ["return_connection"],
    }
    monkeypatch.setattr(
        auditor_module,
        "call_llm_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("stale USB blocker must not invoke an LLM")),
    )
    response = app.test_client().post(
        "/api/auditor/chat",
        json={
            "architecture": architecture,
            "design_revision": 1,
            "message": "Resolve this architecture issue immediately.",
            "selected_issue": stale_issue,
            "issues": [stale_issue],
            "messages": [],
        },
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["issue_resolved"] is True
    assert body["resolution_kind"] == "deterministic_revalidation"
    assert body["operation"] is None
    assert "VBUS, GND, D+, and D-" in body["message"]
    assert not any(
        item.get("rule_id") == "POWER.MISSING_RETURN" and item.get("subject_id") == "rplidar"
        for item in body["audit_refresh"]["issues"]
    )
