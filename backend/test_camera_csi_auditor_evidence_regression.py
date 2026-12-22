from __future__ import annotations

import io

import fitz

import auditor as auditor_module
import document_upload
from architecture.electronic_engine import run_electronic_engine
from main import app


def _pdf_bytes(text: str) -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    data = document.tobytes()
    document.close()
    return data


def _camera_architecture(*, declare_host_power: bool) -> dict:
    description = (
        "Camera image transport and host-supplied camera power."
        if declare_host_power
        else "Camera image transport over a CSI ribbon."
    )
    voltage = "CSI host supplied" if declare_host_power else "Unverified"
    return {
        "title": "CSI camera regression",
        "architecture_revision": 3,
        "components": [
            {
                "id": "battery",
                "label": "24 V battery",
                "type": "Power Source",
                "voltage": "24 V",
                "pins": ["POS", "NEG"],
            },
            {
                "id": "buck",
                "label": "5 V logic buck",
                "type": "Regulator",
                "voltage": "24 V in, 5 V out",
                "pins": ["VIN", "GND_IN", "VOUT", "GND_OUT"],
            },
            {
                "id": "companion_pi",
                "label": "Raspberry Pi companion computer",
                "type": "Computer",
                "voltage": "5 V",
                "interfaces": ["CSI"],
                "pins": ["5V", "GND", "CSI"],
            },
            {
                "id": "camera_node",
                "label": "Fiducial camera",
                "type": "Sensor",
                "voltage": voltage,
                "interfaces": ["CSI"],
                "pins": ["CSI_RIBBON"],
            },
        ],
        "connections": [
            {
                "id": "battery_pos",
                "from": "battery",
                "to": "buck",
                "from_pin": "POS",
                "to_pin": "VIN",
                "label": "24V_LOGIC",
                "wire_kind": "power",
            },
            {
                "id": "battery_return",
                "from": "battery",
                "to": "buck",
                "from_pin": "NEG",
                "to_pin": "GND_IN",
                "label": "GND_COMMON",
                "wire_kind": "power",
            },
            {
                "id": "pi_5v",
                "from": "buck",
                "to": "companion_pi",
                "from_pin": "VOUT",
                "to_pin": "5V",
                "label": "5V_LOGIC",
                "wire_kind": "power",
            },
            {
                "id": "pi_ground",
                "from": "buck",
                "to": "companion_pi",
                "from_pin": "GND_OUT",
                "to_pin": "GND",
                "label": "GND_COMMON",
                "wire_kind": "power",
            },
            {
                "id": "camera_csi",
                "from": "companion_pi",
                "to": "camera_node",
                "from_pin": "CSI",
                "to_pin": "CSI_RIBBON",
                "label": "CSI_CAMERA",
                "interface": "MIPI CSI-2 ribbon",
                "wire": "15-pin CSI ribbon",
                "wire_kind": "data",
                "description": description,
            },
        ],
        "materials": [],
    }


def test_declared_host_powered_csi_link_carries_positive_and_return():
    result = run_electronic_engine(_camera_architecture(declare_host_power=True))
    camera_power_issues = [
        issue
        for issue in result["issues"]
        if issue.get("subject_id") == "camera_node"
        and issue.get("rule_id") in {"POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"}
    ]
    assert camera_power_issues == []

    edge = next(item for item in result["architecture"]["connections"] if item["id"] == "camera_csi")
    assert edge["protocol"] == "csi"
    assert set(edge["power_conductors"]) == {"positive", "return"}
    assert edge["composite_power_transport"] == "csi_host_power"


def test_issue_focused_datasheet_reaches_proposal_and_redesign_planners(monkeypatch, tmp_path):
    monkeypatch.setattr(document_upload, "_UPLOAD_DIR", tmp_path)
    captured: dict = {}

    def fake_focused(*args, **kwargs):
        captured["focused_evidence"] = kwargs.get("existing_evidence") or []
        captured["repair_context"] = kwargs.get("repair_context") or ""
        return {"operation": None, "reason": "No bounded operation in test.", "rejected_reasons": []}

    def fake_redesign(*args, **kwargs):
        captured["redesign_evidence"] = kwargs.get("existing_evidence") or []
        captured["document_context"] = kwargs.get("document_context") or ""
        return {
            "message": "Evidence was received; no test redesign emitted.",
            "options": [],
            "unresolved_questions": [],
            "rejected_reasons": [],
        }

    monkeypatch.setattr(auditor_module, "propose_bounded_llm_operation", fake_focused)
    monkeypatch.setattr(auditor_module, "propose_architecture_redesign_options", fake_redesign)
    monkeypatch.setattr(auditor_module, "propose_operation", lambda *args, **kwargs: None)

    client = app.test_client()
    upload = client.post(
        "/api/documents/upload",
        data={
            "scope": "architecture_auditor",
            "owner_id": "architecture_revision_3",
            "file": (
                io.BytesIO(_pdf_bytes(
                    "Raspberry Pi Camera Module 3 receives operating power and ground through the MIPI CSI ribbon from the Raspberry Pi host."
                )),
                "camera-module-3-datasheet.pdf",
            ),
        },
        content_type="multipart/form-data",
    )
    assert upload.status_code == 201
    attachment = upload.get_json()["attachment"]

    issue = {
        "issue_id": "POWER.MISSING_POSITIVE:camera_node",
        "rule_id": "POWER.MISSING_POSITIVE",
        "severity": "structural_blockers",
        "category": "repairable_after_lookup",
        "subject_id": "camera_node",
        "subject_ids": ["camera_node"],
        "message": "Fiducial camera has no positive-supply path from a real source.",
        "required_fields": ["positive_supply_connection"],
    }
    response = client.post(
        "/api/auditor/propose-operation",
        json={
            "architecture": _camera_architecture(declare_host_power=False),
            "design_revision": 3,
            "issue": issue,
            "existing_evidence": [],
            "attachments": [attachment],
        },
    )
    assert response.status_code == 200
    assert response.get_json()["ok"] is True

    all_evidence = [
        *captured.get("focused_evidence", []),
        *captured.get("redesign_evidence", []),
    ]
    assert any(item.get("owner_id") == "camera_node" for item in all_evidence)
    assert any(item.get("linked_issue_id") == issue["issue_id"] for item in all_evidence)
    assert "Camera Module 3 receives operating power and ground" in captured["repair_context"]
    assert "Camera Module 3 receives operating power and ground" in captured["document_context"]
