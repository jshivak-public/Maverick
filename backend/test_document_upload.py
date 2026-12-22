from __future__ import annotations

import io

import fitz

import document_upload
from main import app


def _pdf_bytes(text: str) -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    data = document.tobytes()
    document.close()
    return data


def test_pdf_upload_creates_compact_metadata_and_grounded_evidence(monkeypatch, tmp_path):
    monkeypatch.setattr(document_upload, "_UPLOAD_DIR", tmp_path)
    client = app.test_client()
    response = client.post(
        "/api/documents/upload",
        data={
            "scope": "architecture_auditor",
            "owner_id": "workspace-1",
            "file": (io.BytesIO(_pdf_bytes("Supply voltage 3.3 V. Pin 1 is VCC and pin 2 is GND.")), "sensor-datasheet.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 201
    payload = response.get_json()
    attachment = payload["attachment"]
    assert attachment["filename"] == "sensor-datasheet.pdf"
    assert attachment["page_count"] == 1
    assert attachment["attachment_id"].startswith("pdf_")
    assert "text" not in attachment
    assert payload["evidence_record"]["source_type"] == "user_supplied_document"
    assert payload["evidence_record"]["verified"] is True

    context = document_upload.attachment_context([attachment])
    assert "Supply voltage 3.3 V" in context
    metadata = client.get(f"/api/documents/{attachment['attachment_id']}")
    assert metadata.status_code == 200
    assert metadata.get_json()["sha256"] == attachment["sha256"]


def test_upload_rejects_non_pdf(monkeypatch, tmp_path):
    monkeypatch.setattr(document_upload, "_UPLOAD_DIR", tmp_path)
    response = app.test_client().post(
        "/api/documents/upload",
        data={"file": (io.BytesIO(b"not a pdf"), "notes.txt")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "document_pdf_required"
