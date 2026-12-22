"""Shared PDF upload support for Maverick chat and auditor surfaces.

Uploads are stored server-side and represented in the browser only by compact,
stable metadata. This keeps File objects and extracted PDF text out of
localStorage while allowing every agent to receive the same grounded document
context.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Mapping

import fitz
from flask import Blueprint, jsonify, request
from werkzeug.utils import secure_filename

from error_handling import frontend_safe_error, log_backend_exception
from security import current_demo_subject


document_upload_bp = Blueprint("document_upload", __name__)

_BASE_DIR = Path(__file__).resolve().parent
_UPLOAD_DIR = _BASE_DIR / "uploads" / "chat_documents"
_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

_MAX_UPLOAD_BYTES = int(os.getenv("MAVERICK_DOCUMENT_MAX_BYTES", str(25 * 1024 * 1024)))
_MAX_PAGES = int(os.getenv("MAVERICK_DOCUMENT_MAX_PAGES", "160"))
_MAX_TEXT_CHARS = int(os.getenv("MAVERICK_DOCUMENT_MAX_TEXT_CHARS", "120000"))
_ALLOWED_TYPES = {"application/pdf", "application/x-pdf", "application/octet-stream"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _clean_text(value: str) -> str:
    value = value.replace("\x00", " ")
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _record_path(attachment_id: str) -> Path:
    return _UPLOAD_DIR / f"{attachment_id}.json"


def _pdf_path(attachment_id: str) -> Path:
    return _UPLOAD_DIR / f"{attachment_id}.pdf"


def _safe_attachment_id(value: Any) -> str:
    token = re.sub(r"[^a-zA-Z0-9_-]+", "", _text(value))
    return token[:96]


def _extract_pdf(data: bytes, filename: str) -> Dict[str, Any]:
    document = fitz.open(stream=data, filetype="pdf")
    page_count = len(document)
    if page_count > _MAX_PAGES:
        raise ValueError(f"PDF has {page_count} pages; the current limit is {_MAX_PAGES} pages.")

    pages: List[Dict[str, Any]] = []
    total_chars = 0
    for index in range(page_count):
        raw = document[index].get_text("text") or ""
        cleaned = _clean_text(raw)
        if not cleaned:
            continue
        remaining = _MAX_TEXT_CHARS - total_chars
        if remaining <= 0:
            break
        cleaned = cleaned[:remaining]
        total_chars += len(cleaned)
        pages.append({"page": index + 1, "text": cleaned})

    combined = "\n\n".join(
        f"--- PAGE {page['page']} ---\n{page['text']}" for page in pages
    )[:_MAX_TEXT_CHARS]
    summary = combined[:8000]
    return {
        "page_count": page_count,
        "text": combined,
        "summary": summary,
        "pages": [{"page": page["page"], "excerpt": page["text"][:900]} for page in pages[:24]],
        "filename": filename,
    }


def load_attachment(attachment_id: Any) -> Dict[str, Any] | None:
    token = _safe_attachment_id(attachment_id)
    if not token:
        return None
    path = _record_path(token)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def attachment_records(raw_attachments: Any) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    seen = set()
    for raw in _list(raw_attachments):
        if isinstance(raw, Mapping):
            attachment_id = raw.get("attachment_id") or raw.get("id")
        else:
            attachment_id = raw
        token = _safe_attachment_id(attachment_id)
        if not token or token in seen:
            continue
        seen.add(token)
        record = load_attachment(token)
        subject = current_demo_subject()
        if record and (not record.get("demo_subject") or not subject or record.get("demo_subject") == subject):
            records.append(record)
    return records


def attachment_context(raw_attachments: Any, *, max_chars: int = 32000) -> str:
    chunks: List[str] = []
    remaining = max(0, int(max_chars))
    for record in attachment_records(raw_attachments):
        if remaining <= 0:
            break
        title = _text(record.get("filename") or record.get("title") or record.get("attachment_id"))
        text = _text(record.get("text") or record.get("summary"))
        if not text:
            continue
        chunk = (
            f"BEGIN USER-UPLOADED PDF: {title}\n"
            f"Attachment ID: {_text(record.get('attachment_id'))}\n"
            f"SHA-256: {_text(record.get('sha256'))}\n"
            f"{text[:remaining]}\n"
            f"END USER-UPLOADED PDF: {title}"
        )
        chunks.append(chunk)
        remaining -= len(chunk)
    return "\n\n".join(chunks)


def attachment_evidence_records(raw_attachments: Any) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for record in attachment_records(raw_attachments):
        evidence_id = _text(record.get("evidence_id")) or f"uploaded_{_text(record.get('attachment_id'))}"
        result.append({
            "evidence_id": evidence_id,
            "source_type": "user_supplied_document",
            "verified": True,
            "claim_verified": False,
            "record_type": "source_document",
            "authority_state": "document_supported",
            "confidence": {
                "score": 0.65,
                "level": "medium",
                "basis": "The source document is available, but no individual claim is verified merely by upload.",
            },
            "extraction": {
                "method": "raw_document",
                "status": "not_extracted",
            },
            "title": _text(record.get("filename")) or "Uploaded PDF",
            "document_hash": _text(record.get("sha256")),
            "attachment_id": _text(record.get("attachment_id")),
            "scope": _text(record.get("scope")),
            "owner_id": _text(record.get("owner_id")),
            "owner_type": "architecture" if _text(record.get("owner_id")) else "",
            "page_count": int(record.get("page_count") or 0),
            "source_references": [
                {
                    "document": _text(record.get("filename")) or "Uploaded PDF",
                    "page": item.get("page"),
                    "excerpt": _text(item.get("excerpt"))[:900],
                    "attachment_id": _text(record.get("attachment_id")),
                }
                for item in _list(record.get("pages"))[:24]
                if isinstance(item, Mapping)
            ],
            "summary": _text(record.get("summary"))[:8000],
        })
    return result


@document_upload_bp.route("/documents/upload", methods=["POST"])
def upload_document():
    try:
        uploaded = request.files.get("file") or request.files.get("pdf")
        if uploaded is None:
            return jsonify({"error": "PDF file required.", "error_code": "document_file_required"}), 400
        filename = secure_filename(uploaded.filename or "uploaded.pdf")
        if not filename.lower().endswith(".pdf"):
            return jsonify({"error": "Only PDF uploads are currently supported.", "error_code": "document_pdf_required"}), 400
        content_type = _text(uploaded.mimetype).lower()
        if content_type and content_type not in _ALLOWED_TYPES:
            return jsonify({"error": "Only PDF uploads are currently supported.", "error_code": "document_pdf_required"}), 400
        data = uploaded.read(_MAX_UPLOAD_BYTES + 1)
        if not data:
            return jsonify({"error": "The uploaded PDF is empty.", "error_code": "document_empty"}), 400
        if len(data) > _MAX_UPLOAD_BYTES:
            return jsonify({"error": f"PDF exceeds the {_MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload limit.", "error_code": "document_too_large"}), 413
        if not data.startswith(b"%PDF"):
            return jsonify({"error": "The uploaded file is not a valid PDF.", "error_code": "document_invalid_pdf"}), 400

        digest = hashlib.sha256(data).hexdigest()
        demo_subject = current_demo_subject()
        subject_namespace = hashlib.sha256(demo_subject.encode("utf-8")).hexdigest()[:10] if demo_subject else "local"
        attachment_id = f"pdf_{subject_namespace}_{digest[:20]}"
        parsed = _extract_pdf(data, filename)
        scope = _text(request.form.get("scope"))[:32]
        if scope not in {"chat", "architecture", "schematic", "auditor", "evidence"}:
            scope = "chat"
        owner_id = _safe_attachment_id(request.form.get("owner_id"))[:96]
        record = {
            "attachment_id": attachment_id,
            "demo_subject": demo_subject,
            "evidence_id": f"evidence_{digest[:20]}",
            "filename": filename,
            "mime_type": "application/pdf",
            "size_bytes": len(data),
            "sha256": digest,
            "uploaded_at": _utc_now(),
            "scope": scope,
            "owner_id": owner_id,
            **parsed,
        }
        _pdf_path(attachment_id).write_bytes(data)
        _record_path(attachment_id).write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")

        public_attachment = {
            "attachment_id": attachment_id,
            "evidence_id": record["evidence_id"],
            "filename": filename,
            "mime_type": "application/pdf",
            "size_bytes": len(data),
            "page_count": record["page_count"],
            "sha256": digest,
            "uploaded_at": record["uploaded_at"],
            "scope": record["scope"],
            "owner_id": record["owner_id"],
            "summary": record["summary"][:1600],
        }
        return jsonify({
            "status": "complete",
            "attachment": public_attachment,
            "evidence_record": attachment_evidence_records([public_attachment])[0],
        }), 201
    except ValueError as error:
        return jsonify({"error": str(error), "error_code": "document_invalid_pdf"}), 400
    except Exception as error:
        log_backend_exception("Document upload", error)
        return jsonify(frontend_safe_error("Maverick could not process that PDF.", "document_upload_failed")), 500


@document_upload_bp.route("/documents/<safeid:attachment_id>", methods=["GET"])
def read_document_metadata(attachment_id: str):
    record = load_attachment(attachment_id)
    subject = current_demo_subject()
    if not record or (record.get("demo_subject") and record.get("demo_subject") != subject):
        return jsonify({"error": "Uploaded document not found.", "error_code": "document_not_found"}), 404
    return jsonify({
        "attachment_id": record.get("attachment_id"),
        "evidence_id": record.get("evidence_id"),
        "filename": record.get("filename"),
        "mime_type": record.get("mime_type"),
        "size_bytes": record.get("size_bytes"),
        "page_count": record.get("page_count"),
        "sha256": record.get("sha256"),
        "uploaded_at": record.get("uploaded_at"),
        "summary": _text(record.get("summary"))[:1600],
    })
