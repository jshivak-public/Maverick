"""Immutable evidence ingestion primitives.

This module owns the boundary between *fetch* and every later evidence stage.
Discovery returns :class:`EvidenceSource` objects; fetching bytes creates an
immutable :class:`EvidenceDocument`; parsing and identity binding are separate
operations.  Nothing here evaluates electrical proof or marks a part verified.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import threading
import urllib.parse
from typing import Any, Mapping

from .models import (
    EvidenceDocument,
    EvidenceIdentityBinding,
    EvidenceIdentityBindingStatus,
    EvidenceSource,
    PartIdentity,
    SourceAuthority,
    thaw_value,
)
from .sources import SourceIdentityScope


LEGACY_EVIDENCE_STORE_ROOT = (
    Path(__file__).resolve().parent.parent / ".maverick_cache" / "evidence_documents"
)
DEFAULT_EVIDENCE_STORE_ROOT = (
    Path(__file__).resolve().parent.parent / ".maverick_knowledge" / "evidence_documents"
)
_STORE_LOCK = threading.RLock()
_DEFAULT_STORE: "EvidenceDocumentStore | None" = None


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _text(value).casefold())


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def content_hash_bytes(content: bytes | bytearray | memoryview) -> str:
    """Return the exact SHA-256 of fetched bytes without text normalization."""
    return hashlib.sha256(bytes(content)).hexdigest()


def _stable_id(prefix: str, *values: Any) -> str:
    payload = "|".join(_text(item) for item in values)
    return f"{prefix}_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]}"


def evidence_document_to_dict(document: EvidenceDocument) -> dict[str, Any]:
    """JSON-safe representation used by caches/legacy adapters."""
    return {
        "document_id": document.document_id,
        "source_id": document.source_id,
        "source_url": document.source_url,
        "source_authority": document.source_authority.value,
        "manufacturer": document.manufacturer,
        "source_type": document.source_type,
        "content_hash": document.content_hash,
        "retrieved_at": document.retrieved_at,
        "mime_type": document.media_type,
        "media_type": document.media_type,
        "raw_storage_reference": document.raw_storage_reference,
        "parser_version": document.parser_version,
        "rendered": bool(document.rendered),
        "retrieval_mode": "browser_rendered" if document.rendered else "static",
        "source_attempt_id": document.source_attempt_id,
        "title": document.title,
        "revision": document.revision,
        # Compatibility only. New ingestion never sets identity binding here.
        "identity_binding": document.identity_binding,
        "metadata": thaw_value(document.metadata),
    }


def evidence_identity_binding_to_dict(binding: EvidenceIdentityBinding) -> dict[str, Any]:
    return {
        "binding_id": binding.binding_id,
        "document_id": binding.document_id,
        "selected_identity_key": binding.selected_identity_key,
        "status": binding.status.value,
        "binding_scope": binding.binding_scope,
        "matched_identity": binding.matched_identity,
        "reason": binding.reason,
        "identity_evidence_refs": list(binding.identity_evidence_refs),
    }


def evidence_identity_binding_from_dict(record: Mapping[str, Any]) -> EvidenceIdentityBinding | None:
    binding_id = _text(record.get("binding_id"))
    document_id = _text(record.get("document_id"))
    selected_identity_key = _text(record.get("selected_identity_key"))
    if not binding_id or not document_id or not selected_identity_key:
        return None
    try:
        status = EvidenceIdentityBindingStatus(_text(record.get("status")).upper())
    except ValueError:
        status = EvidenceIdentityBindingStatus.UNBOUND
    return EvidenceIdentityBinding(
        binding_id=binding_id,
        document_id=document_id,
        selected_identity_key=selected_identity_key,
        status=status,
        binding_scope=_text(record.get("binding_scope")),
        matched_identity=_text(record.get("matched_identity")),
        reason=_text(record.get("reason")),
        identity_evidence_refs=tuple(_text(item) for item in record.get("identity_evidence_refs", ()) if _text(item)),
    )


def evidence_document_from_dict(record: Mapping[str, Any]) -> EvidenceDocument | None:
    document_id = _text(record.get("document_id") or record.get("evidence_document_id"))
    source_id = _text(record.get("source_id"))
    source_url = _text(record.get("source_url") or record.get("locator") or record.get("url"))
    content_hash = _text(record.get("content_hash") or record.get("document_hash"))
    if not document_id or not source_id or not source_url or not content_hash:
        return None
    authority = _text(record.get("source_authority") or record.get("authority")).upper()
    try:
        source_authority = SourceAuthority(authority)
    except ValueError:
        source_authority = SourceAuthority.UNKNOWN
    return EvidenceDocument(
        document_id=document_id,
        source_id=source_id,
        content_hash=content_hash,
        locator=source_url,
        retrieved_at=_text(record.get("retrieved_at") or record.get("retrieval_timestamp")),
        media_type=_text(record.get("mime_type") or record.get("media_type") or record.get("content_type")),
        title=_text(record.get("title") or record.get("document_title")),
        revision=_text(record.get("revision") or record.get("document_revision")),
        identity_binding=_text(record.get("identity_binding")),
        source_url=source_url,
        source_authority=source_authority,
        manufacturer=_text(record.get("manufacturer")),
        source_type=_text(record.get("source_type")),
        raw_storage_reference=_text(record.get("raw_storage_reference")),
        parser_version=_text(record.get("parser_version")),
        rendered=bool(record.get("rendered") is True or _text(record.get("retrieval_mode")).casefold() == "browser_rendered"),
        source_attempt_id=_text(record.get("source_attempt_id")),
        metadata=record.get("metadata") if isinstance(record.get("metadata"), Mapping) else {},
    )


class EvidenceDocumentStore:
    """Content-addressed raw-byte store plus immutable document snapshots."""

    def __init__(self, root: str | Path | None = None):
        self.root = Path(root) if root is not None else DEFAULT_EVIDENCE_STORE_ROOT
        self.blob_root = self.root / "blobs"
        self.document_root = self.root / "documents"

    @staticmethod
    def _blob_reference(content_hash: str) -> str:
        return f"maverick-evidence://sha256/{content_hash}"

    def _blob_path(self, content_hash: str) -> Path:
        return self.blob_root / content_hash[:2] / content_hash

    def _document_path(self, document_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", document_id)
        return self.document_root / f"{safe}.json"

    def ingest(
        self,
        source: EvidenceSource,
        content: bytes | bytearray | memoryview,
        *,
        source_attempt_id: str,
        mime_type: str = "",
        parser_version: str = "",
        rendered: bool = False,
        retrieved_at: str = "",
        title: str = "",
        revision: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> EvidenceDocument:
        raw = bytes(content)
        digest = content_hash_bytes(raw)
        attempt_id = _text(source_attempt_id) or _stable_id("fetch_attempt", source.source_id, digest)
        document_id = _stable_id("evidence_document", source.source_id, digest, attempt_id)
        blob_path = self._blob_path(digest)
        raw_reference = self._blob_reference(digest)
        metadata_path = self._document_path(document_id)
        # Idempotent ingestion of the same source/content/attempt returns the
        # original immutable snapshot rather than manufacturing a new retrieval
        # timestamp or mutating persisted metadata.
        if metadata_path.is_file():
            try:
                existing_payload = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                existing_payload = None
            if isinstance(existing_payload, Mapping):
                existing_document = evidence_document_from_dict(existing_payload)
                if (
                    existing_document is not None
                    and existing_document.source_id == source.source_id
                    and existing_document.content_hash == digest
                    and existing_document.source_attempt_id == attempt_id
                ):
                    return existing_document
        document = EvidenceDocument(
            document_id=document_id,
            source_id=source.source_id,
            content_hash=digest,
            locator=source.url,
            retrieved_at=_text(retrieved_at) or _utc_now(),
            media_type=_text(mime_type),
            title=_text(title),
            revision=_text(revision),
            source_url=source.url,
            source_authority=source.authority,
            manufacturer=_text(source.manufacturer or source.publisher),
            source_type=_text(source.source_type),
            raw_storage_reference=raw_reference,
            parser_version=_text(parser_version),
            rendered=bool(rendered),
            source_attempt_id=attempt_id,
            metadata={
                "source_domain": (urllib.parse.urlparse(source.url).hostname or "").casefold().strip("."),
                "source_identity_scope": _text(source.identity_scope),
                "expected_claims": list(source.expected_claims),
                "discovery_method": _text(source.discovery_method),
                "authority_verified": bool(source.authority_verified),
                "trust_basis": _text(source.trust_basis),
                **dict(metadata or {}),
            },
        )
        with _STORE_LOCK:
            blob_path.parent.mkdir(parents=True, exist_ok=True)
            if blob_path.is_file():
                existing = blob_path.read_bytes()
                if content_hash_bytes(existing) != digest:
                    raise ValueError("Existing evidence blob does not match its content hash.")
            else:
                temporary = blob_path.with_suffix(".tmp")
                temporary.write_bytes(raw)
                temporary.replace(blob_path)

            metadata_path.parent.mkdir(parents=True, exist_ok=True)
            serialized = evidence_document_to_dict(document)
            if metadata_path.is_file():
                try:
                    existing_record = json.loads(metadata_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    existing_record = None
                if isinstance(existing_record, Mapping):
                    existing_document = evidence_document_from_dict(existing_record)
                    if existing_document is not None and existing_document != document:
                        raise ValueError("EvidenceDocument snapshots are immutable and cannot be overwritten.")
            else:
                temporary = metadata_path.with_suffix(".tmp")
                temporary.write_text(json.dumps(serialized, indent=2, sort_keys=True), encoding="utf-8")
                temporary.replace(metadata_path)
        return document

    def read_raw(self, document: EvidenceDocument) -> bytes:
        digest = _text(document.content_hash).casefold()
        path = self._blob_path(digest)
        raw = path.read_bytes()
        if content_hash_bytes(raw) != digest:
            raise ValueError("Persisted evidence bytes no longer match EvidenceDocument.content_hash.")
        return raw

    def load(self, document_id: str) -> EvidenceDocument | None:
        path = self._document_path(_text(document_id))
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return evidence_document_from_dict(payload) if isinstance(payload, Mapping) else None


    def find_by_source_hash(self, source_url: str, content_hash: str) -> EvidenceDocument | None:
        """Find a persisted snapshot without treating URL state as authority."""
        source_url = _text(source_url)
        digest = _text(content_hash).casefold()
        if not source_url or not digest or not self.document_root.is_dir():
            return None
        matches: list[EvidenceDocument] = []
        for path in self.document_root.glob("*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(payload, Mapping):
                continue
            if _text(payload.get("source_url")) != source_url or _text(payload.get("content_hash")).casefold() != digest:
                continue
            document = evidence_document_from_dict(payload)
            if document is not None:
                matches.append(document)
        if not matches:
            return None
        matches.sort(key=lambda item: (item.retrieved_at, item.document_id), reverse=True)
        return matches[0]


def get_evidence_document_store() -> EvidenceDocumentStore:
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = EvidenceDocumentStore()
    return _DEFAULT_STORE


def reset_evidence_document_store_for_tests() -> None:
    global _DEFAULT_STORE
    _DEFAULT_STORE = None


def source_scope_compatible(source: EvidenceSource, identity: PartIdentity) -> bool:
    """Return whether a source's declared identity scope can cover ``identity``.

    This is only a precondition for binding.  It never establishes that the
    document actually contains/matches the selected identity.
    """
    manufacturer = _token(source.manufacturer or source.publisher)
    selected_manufacturer = _token(identity.canonical_manufacturer or identity.manufacturer)
    if manufacturer and selected_manufacturer and manufacturer != selected_manufacturer:
        return False
    scope = _text(source.identity_scope).casefold()
    if scope in {"", SourceIdentityScope.UNKNOWN.value}:
        return False
    if scope == SourceIdentityScope.EXACT_PRODUCT.value:
        return identity.has_exact_expression
    if scope == SourceIdentityScope.ORDERING.value:
        return identity.has_exact_expression
    if scope == SourceIdentityScope.FAMILY_VARIANT.value:
        return bool(identity.product_family or identity.has_exact_expression)
    if scope == SourceIdentityScope.PRODUCT_FAMILY.value:
        return bool(identity.product_family or identity.has_exact_expression)
    if scope == SourceIdentityScope.REFERENCE.value:
        return bool(identity.product_family or identity.has_exact_expression)
    if scope == SourceIdentityScope.CATALOG.value:
        return identity.has_exact_expression
    return False


def binding_from_match(
    document: EvidenceDocument,
    source: EvidenceSource,
    identity: PartIdentity,
    match: Mapping[str, Any] | None,
) -> EvidenceIdentityBinding:
    """Adapt an identity matcher result into a separate immutable binding object."""
    match = match if isinstance(match, Mapping) else {}
    binding_scope = _text(match.get("binding") or match.get("identity_binding"))
    matched_identity = _text(match.get("matched_identity") or match.get("mpn") or match.get("exact_product"))
    status = EvidenceIdentityBindingStatus.UNBOUND
    reason = _text(match.get("reason"))
    if not source_scope_compatible(source, identity):
        status = EvidenceIdentityBindingStatus.SCOPE_INCOMPATIBLE
        reason = reason or "Evidence source identity scope is incompatible with the selected part identity."
    elif match.get("accepted") is not True:
        status = EvidenceIdentityBindingStatus.IDENTITY_MISMATCH
        reason = reason or "Fetched document did not bind to the selected part identity."
    elif binding_scope not in {"exact_product", "product_family_variant"}:
        status = EvidenceIdentityBindingStatus.SCOPE_INCOMPATIBLE
        reason = reason or "Document match did not establish an exact product or family+variant binding."
    else:
        status = EvidenceIdentityBindingStatus.COMPATIBLE
    return EvidenceIdentityBinding(
        binding_id=_stable_id("evidence_binding", document.document_id, identity.canonical_key, binding_scope, matched_identity),
        document_id=document.document_id,
        selected_identity_key=identity.canonical_key,
        status=status,
        binding_scope=binding_scope,
        matched_identity=matched_identity,
        reason=reason,
        identity_evidence_refs=(document.document_id,),
    )


def binding_allows_authoritative_promotion(binding: EvidenceIdentityBinding | None) -> bool:
    return bool(
        binding is not None
        and binding.status is EvidenceIdentityBindingStatus.COMPATIBLE
        and binding.binding_scope in {"exact_product", "product_family_variant"}
    )


__all__ = [
    "DEFAULT_EVIDENCE_STORE_ROOT",
    "LEGACY_EVIDENCE_STORE_ROOT",
    "EvidenceDocumentStore",
    "binding_allows_authoritative_promotion",
    "binding_from_match",
    "content_hash_bytes",
    "evidence_document_from_dict",
    "evidence_document_to_dict",
    "evidence_identity_binding_from_dict",
    "evidence_identity_binding_to_dict",
    "get_evidence_document_store",
    "reset_evidence_document_store_for_tests",
    "source_scope_compatible",
]
