"""Durable hardware knowledge storage abstractions.

This module is deliberately independent from resolver/provider implementations.
The resolver consumes typed identities/sources/facts; local development persists
those objects in SQLite plus content-addressed object files.  Production can
replace :class:`SQLiteHardwareKnowledgeStore` with Postgres/object storage while
keeping the same interface.

Disposable caches (HTTP/browser/LLM/workspace state) must not be placed beneath
``DEFAULT_KNOWLEDGE_ROOT``.  Clearing ``.maverick_cache`` therefore cannot erase
knowledge committed through this store.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any

from .adapters import (
    evidence_documents_from_legacy,
    fact_claims_from_legacy,
    part_identity_from_legacy,
    part_identity_to_legacy,
)
from .evidence_ingestion import (
    DEFAULT_EVIDENCE_STORE_ROOT,
    LEGACY_EVIDENCE_STORE_ROOT,
    EvidenceDocumentStore,
    evidence_document_from_dict,
    evidence_document_to_dict,
)
from .facts import fact_claim_from_dict, fact_claim_to_dict
from .models import (
    EvidenceDocument,
    EvidenceSource,
    FactClaim,
    IdentityAuthority,
    IdentityBindingStatus,
    PartIdentity,
    ProofResult,
    SourceAttempt,
    SourceAttemptStatus,
    VerifiedPart,
    thaw_value,
)
from .sources import source_from_legacy, source_to_legacy


DEFAULT_KNOWLEDGE_ROOT = Path(__file__).resolve().parent.parent / ".maverick_knowledge"
DEFAULT_KNOWLEDGE_DB = DEFAULT_KNOWLEDGE_ROOT / "hardware_knowledge.sqlite3"
DEFAULT_OBJECT_ROOT = DEFAULT_KNOWLEDGE_ROOT / "objects"
SCHEMA_VERSION = 2
# Bump independently from the DB schema whenever legacy authoritative-cache
# migration gains new recoverable data. This lets idempotent migrations safely
# backfill documents/facts that an older migration version could not project.
AUTHORITATIVE_CACHE_MIGRATION_VERSION = 2
_DEFAULT_STORE: "HardwareKnowledgeStore | None" = None
_DEFAULT_LOCK = threading.RLock()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _text(value).casefold())


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _json_load(value: Any, default: Any) -> Any:
    text = _text(value)
    if not text:
        return deepcopy(default)
    try:
        return json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return deepcopy(default)


def _stable_id(prefix: str, *parts: Any) -> str:
    payload = "|".join(_text(part) for part in parts)
    return f"{prefix}_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]}"



def _identity_key(identity: PartIdentity) -> str:
    """Storage key that ignores presentation labels for coded identities."""
    if identity.mode.value == "MANUFACTURER_PRODUCT_NAME":
        return identity.canonical_key
    if not identity.display_name:
        return identity.canonical_key
    return replace(identity, display_name="").canonical_key

def _proof_result_to_dict(result: ProofResult) -> dict[str, Any]:
    claim = result.claim
    return {
        "claim": {
            "claim_id": claim.claim_id,
            "proof_requirement_id": claim.proof_requirement_id,
            "subject_id": claim.subject_id,
            "predicate": claim.predicate,
            "fact_claim_ids": list(claim.fact_claim_ids),
            "evaluation_method": claim.evaluation_method.value,
            "expected": thaw_value(claim.expected),
            "operator": claim.operator.value if claim.operator is not None else "",
        },
        "status": result.status.value,
        "reason": result.reason,
        "evaluated_at": result.evaluated_at,
    }


def _verified_part_to_dict(part: VerifiedPart) -> dict[str, Any]:
    return {
        "verified_part_id": part.verified_part_id,
        "candidate_id": part.candidate.candidate_id,
        "requirement_id": part.candidate.requirement_id,
        "identity": part_identity_to_legacy(part.candidate.identity) if part.candidate.identity else {},
        "evidence_document_ids": list(part.candidate.evidence_document_ids),
        "fact_claims": [fact_claim_to_dict(item) for item in part.candidate.fact_claims],
        "required_proof_requirement_ids": list(part.required_proof_requirement_ids),
        "proof_results": [_proof_result_to_dict(item) for item in part.proof_results],
        "verified_at": part.verified_at,
    }


class HardwareKnowledgeStore(ABC):
    """Resolver-facing durable knowledge interface.

    Implementations may use SQLite/files, Postgres/object storage, or another
    durable backend.  Methods traffic in typed domain objects rather than cache
    filenames or provider-specific records.
    """

    @abstractmethod
    def store_identity(self, identity: PartIdentity, *, aliases: Sequence[str] = ()) -> str: ...

    @abstractmethod
    def find_candidate_identities(self, query: str = "", *, manufacturer: str = "", limit: int = 50) -> tuple[PartIdentity, ...]: ...

    @abstractmethod
    def find_verified_identities(self, query: str = "", *, manufacturer: str = "", limit: int = 50) -> tuple[PartIdentity, ...]: ...

    @abstractmethod
    def store_alias(self, identity: PartIdentity, alias: str) -> None: ...

    @abstractmethod
    def store_evidence_source(self, source: EvidenceSource, *, identity: PartIdentity | None = None) -> None: ...

    @abstractmethod
    def find_evidence_sources(self, identity: PartIdentity) -> tuple[EvidenceSource, ...]: ...

    @abstractmethod
    def store_source_attempt(self, attempt: SourceAttempt) -> None: ...

    @abstractmethod
    def source_failure_history(self, *, source_id: str = "", identity: PartIdentity | None = None) -> tuple[SourceAttempt, ...]: ...

    @abstractmethod
    def store_evidence_document(self, document: EvidenceDocument, *, identity: PartIdentity | None = None, raw_content: bytes | None = None) -> None: ...

    @abstractmethod
    def load_evidence_document(self, document_id: str) -> EvidenceDocument | None: ...

    @abstractmethod
    def read_evidence_bytes(self, document_id: str) -> bytes | None: ...

    @abstractmethod
    def store_fact_claim(self, claim: FactClaim, *, identity: PartIdentity | None = None) -> None: ...

    @abstractmethod
    def load_fact_claims(self, *, identity: PartIdentity | None = None, subject_id: str = "", predicates: Sequence[str] = ()) -> tuple[FactClaim, ...]: ...

    @abstractmethod
    def query_part_facts(self, identity: PartIdentity, *, predicates: Sequence[str] = ()) -> tuple[FactClaim, ...]: ...

    @abstractmethod
    def store_proof_snapshot(self, identity: PartIdentity, snapshot: Mapping[str, Any] | Sequence[ProofResult] | ProofResult, *, requirement_id: str = "", status: str = "") -> str: ...

    @abstractmethod
    def store_verified_part_snapshot(self, verified: VerifiedPart | Mapping[str, Any], *, identity: PartIdentity | None = None, requirement_id: str = "") -> str: ...

    @abstractmethod
    def legacy_snapshot_for_identity(self, identity: PartIdentity) -> dict[str, Any] | None: ...

    # Optional continuity hooks. They are intentionally concrete (not abstract) so
    # alternate store implementations that predate identity continuity remain
    # source-compatible with the stable resolver interface.
    def store_component_identity_association(
        self,
        *,
        requirement_id: str,
        component_id: str,
        identity: PartIdentity,
        status: str = "SELECTED",
    ) -> None:
        return None

    def find_component_identity_association(
        self,
        *,
        requirement_id: str = "",
        component_id: str = "",
    ) -> PartIdentity | None:
        return None


class SQLiteHardwareKnowledgeStore(HardwareKnowledgeStore):
    """Durable local implementation backed by SQLite and content-addressed files."""

    def __init__(self, db_path: str | Path | None = None, *, object_root: str | Path | None = None):
        configured_root = _text(os.getenv("MAVERICK_HARDWARE_KNOWLEDGE_ROOT"))
        configured_db = _text(os.getenv("MAVERICK_HARDWARE_KNOWLEDGE_DB"))
        root = Path(configured_root) if configured_root else DEFAULT_KNOWLEDGE_ROOT
        self.db_path = Path(db_path) if db_path is not None else (Path(configured_db) if configured_db else root / "hardware_knowledge.sqlite3")
        self.object_root = Path(object_root) if object_root is not None else root / "objects"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.object_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys=ON")
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._create_schema()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _create_schema(self) -> None:
        schema = """
        CREATE TABLE IF NOT EXISTS schema_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS manufacturers (
            manufacturer_id TEXT PRIMARY KEY,
            canonical_name TEXT NOT NULL,
            normalized_name TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS parts (
            part_id TEXT PRIMARY KEY,
            manufacturer_id TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(manufacturer_id) REFERENCES manufacturers(manufacturer_id)
        );
        CREATE TABLE IF NOT EXISTS part_identities (
            identity_key TEXT PRIMARY KEY,
            part_id TEXT NOT NULL,
            mode TEXT NOT NULL,
            manufacturer TEXT,
            canonical_manufacturer TEXT,
            exact_identifier TEXT,
            product_family TEXT,
            binding_status TEXT NOT NULL,
            authority INTEGER NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(part_id) REFERENCES parts(part_id)
        );
        CREATE INDEX IF NOT EXISTS idx_identity_exact ON part_identities(manufacturer, exact_identifier);
        CREATE INDEX IF NOT EXISTS idx_identity_family ON part_identities(manufacturer, product_family);
        CREATE TABLE IF NOT EXISTS part_aliases (
            identity_key TEXT NOT NULL,
            alias TEXT NOT NULL,
            normalized_alias TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(identity_key, normalized_alias),
            FOREIGN KEY(identity_key) REFERENCES part_identities(identity_key) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_alias_lookup ON part_aliases(normalized_alias);
        CREATE TABLE IF NOT EXISTS part_variants (
            identity_key TEXT PRIMARY KEY,
            product_family TEXT,
            variant_json TEXT NOT NULL,
            FOREIGN KEY(identity_key) REFERENCES part_identities(identity_key) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS evidence_sources (
            source_id TEXT PRIMARY KEY,
            url TEXT NOT NULL,
            source_type TEXT,
            authority TEXT,
            manufacturer TEXT,
            expected_claims_json TEXT NOT NULL,
            discovery_method TEXT,
            identity_scope TEXT,
            ranking INTEGER NOT NULL,
            status TEXT,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS identity_sources (
            identity_key TEXT NOT NULL,
            source_id TEXT NOT NULL,
            PRIMARY KEY(identity_key, source_id),
            FOREIGN KEY(identity_key) REFERENCES part_identities(identity_key) ON DELETE CASCADE,
            FOREIGN KEY(source_id) REFERENCES evidence_sources(source_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS source_attempts (
            attempt_id TEXT PRIMARY KEY,
            source_id TEXT,
            status TEXT NOT NULL,
            provider TEXT,
            operation TEXT,
            started_at TEXT,
            completed_at TEXT,
            error_type TEXT,
            error_message TEXT,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS evidence_documents (
            document_id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            source_url TEXT NOT NULL,
            source_authority TEXT,
            manufacturer TEXT,
            source_type TEXT,
            retrieved_at TEXT,
            mime_type TEXT,
            parser_version TEXT,
            rendered INTEGER NOT NULL,
            source_attempt_id TEXT,
            original_raw_reference TEXT,
            durable_object_reference TEXT,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(source_id) REFERENCES evidence_sources(source_id)
        );
        CREATE INDEX IF NOT EXISTS idx_documents_hash ON evidence_documents(content_hash);
        CREATE TABLE IF NOT EXISTS identity_documents (
            identity_key TEXT NOT NULL,
            document_id TEXT NOT NULL,
            PRIMARY KEY(identity_key, document_id),
            FOREIGN KEY(identity_key) REFERENCES part_identities(identity_key) ON DELETE CASCADE,
            FOREIGN KEY(document_id) REFERENCES evidence_documents(document_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS fact_claims (
            fact_id TEXT PRIMARY KEY,
            identity_key TEXT,
            subject_id TEXT NOT NULL,
            predicate TEXT NOT NULL,
            value_json TEXT NOT NULL,
            unit TEXT,
            evidence_document_id TEXT NOT NULL,
            source_authority TEXT,
            extraction_method TEXT,
            confidence REAL,
            timestamp TEXT,
            version TEXT,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(identity_key) REFERENCES part_identities(identity_key),
            FOREIGN KEY(evidence_document_id) REFERENCES evidence_documents(document_id)
        );
        CREATE INDEX IF NOT EXISTS idx_fact_identity_predicate ON fact_claims(identity_key, predicate);
        CREATE INDEX IF NOT EXISTS idx_fact_subject_predicate ON fact_claims(subject_id, predicate);
        CREATE TABLE IF NOT EXISTS proof_snapshots (
            snapshot_id TEXT PRIMARY KEY,
            identity_key TEXT NOT NULL,
            requirement_id TEXT,
            status TEXT,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(identity_key) REFERENCES part_identities(identity_key)
        );
        CREATE TABLE IF NOT EXISTS verified_part_snapshots (
            snapshot_id TEXT PRIMARY KEY,
            identity_key TEXT NOT NULL,
            requirement_id TEXT,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(identity_key) REFERENCES part_identities(identity_key)
        );
        CREATE INDEX IF NOT EXISTS idx_verified_identity ON verified_part_snapshots(identity_key);
        CREATE TABLE IF NOT EXISTS component_identity_associations (
            component_id TEXT PRIMARY KEY,
            requirement_id TEXT NOT NULL,
            identity_key TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(identity_key) REFERENCES part_identities(identity_key)
        );
        CREATE INDEX IF NOT EXISTS idx_component_identity_requirement
            ON component_identity_associations(requirement_id, updated_at DESC);
        CREATE TABLE IF NOT EXISTS migrations (
            migration_key TEXT PRIMARY KEY,
            source_kind TEXT NOT NULL,
            migrated_at TEXT NOT NULL,
            details_json TEXT NOT NULL
        );
        """
        with self._lock:
            self._connection.executescript(schema)
            self._connection.execute(
                "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            self._connection.commit()

    def _manufacturer_id(self, identity: PartIdentity) -> str | None:
        name = _text(identity.canonical_manufacturer or identity.manufacturer)
        if not name:
            return None
        normalized = _token(name)
        manufacturer_id = _stable_id("manufacturer", normalized)
        self._connection.execute(
            "INSERT OR IGNORE INTO manufacturers(manufacturer_id, canonical_name, normalized_name, created_at) VALUES(?,?,?,?)",
            (manufacturer_id, name, normalized, _utc_now()),
        )
        return manufacturer_id

    def store_identity(self, identity: PartIdentity, *, aliases: Sequence[str] = ()) -> str:
        now = _utc_now()
        storage_identity = replace(identity, display_name="") if identity.mode.value != "MANUFACTURER_PRODUCT_NAME" and identity.display_name else identity
        payload = part_identity_to_legacy(storage_identity)
        if storage_identity.mode.value != "MANUFACTURER_PRODUCT_NAME":
            payload.pop("exact_part", None)
        manufacturer_id = self._manufacturer_id(identity)
        part_id = _stable_id("part", _identity_key(identity))
        with self._lock:
            if manufacturer_id is not None:
                self._connection.execute(
                    "INSERT OR IGNORE INTO parts(part_id, manufacturer_id, created_at) VALUES(?,?,?)",
                    (part_id, manufacturer_id, now),
                )
            else:
                self._connection.execute(
                    "INSERT OR IGNORE INTO parts(part_id, manufacturer_id, created_at) VALUES(?,?,?)",
                    (part_id, None, now),
                )
            existing = self._connection.execute(
                "SELECT authority, binding_status FROM part_identities WHERE identity_key=?",
                (_identity_key(identity),),
            ).fetchone()
            if existing is None or int(existing["authority"] or 0) <= int(identity.authority):
                self._connection.execute(
                    """INSERT INTO part_identities(
                        identity_key, part_id, mode, manufacturer, canonical_manufacturer,
                        exact_identifier, product_family, binding_status, authority,
                        payload_json, created_at, updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(identity_key) DO UPDATE SET
                        mode=excluded.mode,
                        manufacturer=excluded.manufacturer,
                        canonical_manufacturer=excluded.canonical_manufacturer,
                        exact_identifier=excluded.exact_identifier,
                        product_family=excluded.product_family,
                        binding_status=CASE WHEN excluded.authority >= part_identities.authority THEN excluded.binding_status ELSE part_identities.binding_status END,
                        authority=MAX(part_identities.authority, excluded.authority),
                        payload_json=CASE WHEN excluded.authority >= part_identities.authority THEN excluded.payload_json ELSE part_identities.payload_json END,
                        updated_at=excluded.updated_at
                    """,
                    (
                        _identity_key(identity), part_id, identity.mode.value, identity.manufacturer,
                        identity.canonical_manufacturer, identity.exact_identifier, identity.product_family,
                        identity.binding_status.value, int(identity.authority), _json(payload), now, now,
                    ),
                )
            if identity.variant_mapping:
                self._connection.execute(
                    "INSERT OR REPLACE INTO part_variants(identity_key, product_family, variant_json) VALUES(?,?,?)",
                    (_identity_key(identity), identity.product_family, _json(identity.variant_mapping)),
                )
            self._connection.commit()
        for alias in [*identity.aliases, identity.exact_identifier, identity.display_name, identity.product_family, *aliases]:
            if _text(alias):
                self.store_alias(identity, _text(alias))
        return _identity_key(identity)

    def store_alias(self, identity: PartIdentity, alias: str) -> None:
        alias = _text(alias)
        if not alias:
            return
        self.store_identity(identity) if not self._identity_exists(_identity_key(identity)) else None
        with self._lock:
            self._connection.execute(
                "INSERT OR IGNORE INTO part_aliases(identity_key, alias, normalized_alias, created_at) VALUES(?,?,?,?)",
                (_identity_key(identity), alias, _token(alias), _utc_now()),
            )
            self._connection.commit()

    def _identity_exists(self, key: str) -> bool:
        return self._connection.execute("SELECT 1 FROM part_identities WHERE identity_key=?", (key,)).fetchone() is not None

    def _identity_rows(self, query: str, manufacturer: str, limit: int, *, verified_only: bool) -> list[sqlite3.Row]:
        clauses: list[str] = []
        args: list[Any] = []
        if manufacturer:
            clauses.append("(lower(i.manufacturer)=lower(?) OR lower(i.canonical_manufacturer)=lower(?))")
            args.extend([manufacturer, manufacturer])
        if query:
            q = f"%{_token(query)}%"
            clauses.append("(replace(lower(i.exact_identifier),'-','') LIKE ? OR replace(lower(i.product_family),'-','') LIKE ? OR EXISTS (SELECT 1 FROM part_aliases a WHERE a.identity_key=i.identity_key AND a.normalized_alias LIKE ?))")
            args.extend([q, q, q])
        if verified_only:
            clauses.append("EXISTS (SELECT 1 FROM verified_part_snapshots v WHERE v.identity_key=i.identity_key)")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        args.append(max(1, int(limit)))
        return list(self._connection.execute(
            f"SELECT i.* FROM part_identities i{where} ORDER BY i.authority DESC, i.updated_at DESC LIMIT ?",
            tuple(args),
        ).fetchall())

    def _identity_from_row(self, row: sqlite3.Row) -> PartIdentity | None:
        payload = _json_load(row["payload_json"], {})
        return part_identity_from_legacy(payload) if isinstance(payload, Mapping) else None

    def find_candidate_identities(self, query: str = "", *, manufacturer: str = "", limit: int = 50) -> tuple[PartIdentity, ...]:
        with self._lock:
            rows = self._identity_rows(query, manufacturer, limit, verified_only=False)
        return tuple(item for item in (self._identity_from_row(row) for row in rows) if item is not None)

    def find_verified_identities(self, query: str = "", *, manufacturer: str = "", limit: int = 50) -> tuple[PartIdentity, ...]:
        with self._lock:
            rows = self._identity_rows(query, manufacturer, limit, verified_only=True)
        return tuple(item for item in (self._identity_from_row(row) for row in rows) if item is not None)

    def store_evidence_source(self, source: EvidenceSource, *, identity: PartIdentity | None = None) -> None:
        payload = source_to_legacy(source)
        with self._lock:
            self._connection.execute(
                """INSERT INTO evidence_sources(source_id,url,source_type,authority,manufacturer,expected_claims_json,discovery_method,identity_scope,ranking,status,payload_json,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(source_id) DO UPDATE SET
                     url=excluded.url, source_type=excluded.source_type,
                     authority=CASE WHEN evidence_sources.authority IN ('MANUFACTURER','STANDARDS_BODY') THEN evidence_sources.authority ELSE excluded.authority END,
                     manufacturer=CASE WHEN evidence_sources.manufacturer!='' THEN evidence_sources.manufacturer ELSE excluded.manufacturer END,
                     expected_claims_json=excluded.expected_claims_json,
                     discovery_method=excluded.discovery_method,
                     identity_scope=excluded.identity_scope,
                     ranking=MAX(evidence_sources.ranking, excluded.ranking),
                     status=excluded.status,
                     payload_json=excluded.payload_json,
                     updated_at=excluded.updated_at
                """,
                (
                    source.source_id, source.url, source.source_type, source.authority.value,
                    source.manufacturer or source.publisher, _json(list(source.expected_claims)),
                    source.discovery_method, source.identity_scope, int(source.ranking), source.status.value,
                    _json(payload), _utc_now(),
                ),
            )
            if identity is not None:
                self.store_identity(identity)
                self._connection.execute(
                    "INSERT OR IGNORE INTO identity_sources(identity_key, source_id) VALUES(?,?)",
                    (_identity_key(identity), source.source_id),
                )
            self._connection.commit()

    def find_evidence_sources(self, identity: PartIdentity) -> tuple[EvidenceSource, ...]:
        with self._lock:
            rows = self._connection.execute(
                """SELECT s.payload_json FROM evidence_sources s
                   JOIN identity_sources x ON x.source_id=s.source_id
                   WHERE x.identity_key=? ORDER BY s.ranking DESC, s.updated_at DESC""",
                (_identity_key(identity),),
            ).fetchall()
        output: list[EvidenceSource] = []
        for row in rows:
            payload = _json_load(row["payload_json"], {})
            if isinstance(payload, Mapping):
                source = source_from_legacy(payload, identity=identity, default_manufacturer=identity.manufacturer)
                if source is not None:
                    output.append(source)
        return tuple(output)

    def store_source_attempt(self, attempt: SourceAttempt) -> None:
        payload = {
            "attempt_id": attempt.attempt_id, "source_id": attempt.source_id, "status": attempt.status.value,
            "query": attempt.query, "provider": attempt.provider, "operation": attempt.operation,
            "started_at": attempt.started_at, "completed_at": attempt.completed_at,
            "error_type": attempt.error_type, "error_message": attempt.error_message,
        }
        with self._lock:
            self._connection.execute(
                """INSERT OR REPLACE INTO source_attempts(attempt_id,source_id,status,provider,operation,started_at,completed_at,error_type,error_message,payload_json,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    attempt.attempt_id, attempt.source_id or None, attempt.status.value, attempt.provider,
                    attempt.operation, attempt.started_at, attempt.completed_at, attempt.error_type,
                    attempt.error_message, _json(payload), _utc_now(),
                ),
            )
            if attempt.source_id:
                self._connection.execute(
                    "UPDATE evidence_sources SET status=?, updated_at=? WHERE source_id=?",
                    (attempt.status.value, _utc_now(), attempt.source_id),
                )
            self._connection.commit()

    def source_failure_history(self, *, source_id: str = "", identity: PartIdentity | None = None) -> tuple[SourceAttempt, ...]:
        clauses = ["a.status NOT IN ('UNTRIED','FETCHED','PARSED')"]
        args: list[Any] = []
        joins = ""
        if source_id:
            clauses.append("a.source_id=?")
            args.append(source_id)
        if identity is not None:
            joins = " JOIN identity_sources x ON x.source_id=a.source_id"
            clauses.append("x.identity_key=?")
            args.append(_identity_key(identity))
        query = f"SELECT DISTINCT a.* FROM source_attempts a{joins} WHERE {' AND '.join(clauses)} ORDER BY a.created_at DESC"
        with self._lock:
            rows = self._connection.execute(query, tuple(args)).fetchall()
        output: list[SourceAttempt] = []
        for row in rows:
            payload = _json_load(row["payload_json"], {})
            try:
                output.append(SourceAttempt(
                    attempt_id=_text(payload.get("attempt_id")), source_id=_text(payload.get("source_id")),
                    status=SourceAttemptStatus(_text(payload.get("status")) or "EXHAUSTED"), query=_text(payload.get("query")),
                    provider=_text(payload.get("provider")), operation=_text(payload.get("operation")),
                    started_at=_text(payload.get("started_at")), completed_at=_text(payload.get("completed_at")),
                    error_type=_text(payload.get("error_type")), error_message=_text(payload.get("error_message")),
                ))
            except ValueError:
                continue
        return tuple(output)

    def _object_path(self, content_hash: str) -> Path:
        digest = _text(content_hash).casefold()
        return self.object_root / "sha256" / digest[:2] / digest

    def store_evidence_document(self, document: EvidenceDocument, *, identity: PartIdentity | None = None, raw_content: bytes | None = None) -> None:
        if raw_content is not None:
            digest = hashlib.sha256(raw_content).hexdigest()
            if digest != document.content_hash:
                raise ValueError("EvidenceDocument raw bytes do not match content_hash.")
            path = self._object_path(digest)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError("Durable evidence object is corrupt.")
            if not path.is_file():
                temp = path.with_suffix(".tmp")
                temp.write_bytes(raw_content)
                temp.replace(path)
        durable_ref = f"maverick-knowledge://sha256/{document.content_hash}" if self._object_path(document.content_hash).is_file() else ""
        # A document always references a source. If it was loaded from a legacy
        # cache record, synthesize the typed source without pretending discovery
        # authority is stronger than the document itself.
        source = source_from_legacy({
            "source_id": document.source_id,
            "source_url": document.source_url,
            "source_type": document.source_type,
            "authority": document.source_authority.value,
            "manufacturer": document.manufacturer,
            "domain_trusted": document.source_authority.value == "MANUFACTURER",
            "fetch_status": "fetched",
        }, identity=identity, default_manufacturer=document.manufacturer)
        if source is not None:
            self.store_evidence_source(source, identity=identity)
        payload = evidence_document_to_dict(document)
        with self._lock:
            existing = self._connection.execute("SELECT content_hash,payload_json FROM evidence_documents WHERE document_id=?", (document.document_id,)).fetchone()
            if existing is not None and _text(existing["content_hash"]) != document.content_hash:
                raise ValueError("EvidenceDocument IDs are immutable and cannot be overwritten with new content.")
            self._connection.execute(
                """INSERT OR IGNORE INTO evidence_documents(document_id,source_id,content_hash,source_url,source_authority,manufacturer,source_type,retrieved_at,mime_type,parser_version,rendered,source_attempt_id,original_raw_reference,durable_object_reference,payload_json,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    document.document_id, document.source_id, document.content_hash, document.source_url,
                    document.source_authority.value, document.manufacturer, document.source_type,
                    document.retrieved_at, document.mime_type, document.parser_version, int(document.rendered),
                    document.source_attempt_id or None, document.raw_storage_reference, durable_ref,
                    _json(payload), _utc_now(),
                ),
            )
            if identity is not None:
                self.store_identity(identity)
                self._connection.execute(
                    "INSERT OR IGNORE INTO identity_documents(identity_key, document_id) VALUES(?,?)",
                    (_identity_key(identity), document.document_id),
                )
            self._connection.commit()

    def load_evidence_document(self, document_id: str) -> EvidenceDocument | None:
        with self._lock:
            row = self._connection.execute("SELECT payload_json FROM evidence_documents WHERE document_id=?", (_text(document_id),)).fetchone()
        if row is None:
            return None
        payload = _json_load(row["payload_json"], {})
        return evidence_document_from_dict(payload) if isinstance(payload, Mapping) else None

    def read_evidence_bytes(self, document_id: str) -> bytes | None:
        with self._lock:
            row = self._connection.execute("SELECT content_hash,durable_object_reference FROM evidence_documents WHERE document_id=?", (_text(document_id),)).fetchone()
        if row is None or not _text(row["durable_object_reference"]):
            return None
        path = self._object_path(_text(row["content_hash"]))
        if not path.is_file():
            return None
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != _text(row["content_hash"]):
            raise ValueError("Durable evidence object hash mismatch.")
        return raw

    def store_fact_claim(self, claim: FactClaim, *, identity: PartIdentity | None = None) -> None:
        if self.load_evidence_document(claim.evidence_document_id) is None:
            raise ValueError("FactClaim cannot be stored before its EvidenceDocument.")
        if identity is not None:
            self.store_identity(identity)
        payload = fact_claim_to_dict(claim)
        with self._lock:
            existing = self._connection.execute("SELECT payload_json FROM fact_claims WHERE fact_id=?", (claim.fact_id,)).fetchone()
            if existing is not None and _json_load(existing["payload_json"], {}) != payload:
                raise ValueError("FactClaim IDs are immutable and cannot be silently mutated.")
            self._connection.execute(
                """INSERT OR IGNORE INTO fact_claims(fact_id,identity_key,subject_id,predicate,value_json,unit,evidence_document_id,source_authority,extraction_method,confidence,timestamp,version,payload_json,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    claim.fact_id, _identity_key(identity) if identity is not None else None,
                    claim.subject_id, claim.predicate, _json(thaw_value(claim.value)), claim.unit,
                    claim.evidence_document_id, claim.source_authority.value, claim.extraction_method.value,
                    claim.confidence, claim.timestamp, claim.version, _json(payload), _utc_now(),
                ),
            )
            self._connection.commit()

    def load_fact_claims(self, *, identity: PartIdentity | None = None, subject_id: str = "", predicates: Sequence[str] = ()) -> tuple[FactClaim, ...]:
        clauses: list[str] = []
        args: list[Any] = []
        if identity is not None:
            clauses.append("identity_key=?")
            args.append(_identity_key(identity))
        if subject_id:
            clauses.append("subject_id=?")
            args.append(subject_id)
        normalized_predicates = [_text(item) for item in predicates if _text(item)]
        if normalized_predicates:
            placeholders = ",".join("?" for _ in normalized_predicates)
            clauses.append(f"predicate IN ({placeholders})")
            args.extend(normalized_predicates)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._lock:
            rows = self._connection.execute(f"SELECT payload_json FROM fact_claims{where} ORDER BY created_at ASC", tuple(args)).fetchall()
        output: list[FactClaim] = []
        for row in rows:
            payload = _json_load(row["payload_json"], {})
            if isinstance(payload, Mapping):
                claim = fact_claim_from_dict(payload)
                if claim is not None:
                    output.append(claim)
        return tuple(output)

    def query_part_facts(self, identity: PartIdentity, *, predicates: Sequence[str] = ()) -> tuple[FactClaim, ...]:
        return self.load_fact_claims(identity=identity, predicates=predicates)

    def store_proof_snapshot(self, identity: PartIdentity, snapshot: Mapping[str, Any] | Sequence[ProofResult] | ProofResult, *, requirement_id: str = "", status: str = "") -> str:
        self.store_identity(identity)
        if isinstance(snapshot, ProofResult):
            payload: Any = _proof_result_to_dict(snapshot)
            status = status or snapshot.status.value
        elif isinstance(snapshot, Mapping):
            payload = deepcopy(dict(snapshot))
            status = status or _text(snapshot.get("status"))
        else:
            payload = [_proof_result_to_dict(item) for item in snapshot]
            if not status:
                statuses = {_text(item.get("status")) for item in payload if isinstance(item, Mapping)}
                status = statuses.pop() if len(statuses) == 1 else "MIXED"
        fingerprint = hashlib.sha256(_json(payload).encode("utf-8")).hexdigest()
        snapshot_id = _stable_id("proof_snapshot", _identity_key(identity), requirement_id, fingerprint)
        with self._lock:
            self._connection.execute(
                "INSERT OR IGNORE INTO proof_snapshots(snapshot_id,identity_key,requirement_id,status,payload_json,created_at) VALUES(?,?,?,?,?,?)",
                (snapshot_id, _identity_key(identity), requirement_id, status, _json(payload), _utc_now()),
            )
            self._connection.commit()
        return snapshot_id

    def store_verified_part_snapshot(self, verified: VerifiedPart | Mapping[str, Any], *, identity: PartIdentity | None = None, requirement_id: str = "") -> str:
        if isinstance(verified, VerifiedPart):
            identity = identity or verified.candidate.identity
            if identity is None:
                raise ValueError("VerifiedPart snapshot requires an identity.")
            payload = _verified_part_to_dict(verified)
            requirement_id = requirement_id or verified.candidate.requirement_id
        else:
            payload = deepcopy(dict(verified))
            identity = identity or part_identity_from_legacy(payload.get("identity") if isinstance(payload.get("identity"), Mapping) else payload)
            if identity is None:
                raise ValueError("Verified snapshot requires a typed identity.")
            requirement_id = requirement_id or _text(payload.get("requirement_id"))
        self.store_identity(identity)
        fingerprint = hashlib.sha256(_json(payload).encode("utf-8")).hexdigest()
        snapshot_id = _stable_id("verified_snapshot", _identity_key(identity), requirement_id, fingerprint)
        with self._lock:
            self._connection.execute(
                "INSERT OR IGNORE INTO verified_part_snapshots(snapshot_id,identity_key,requirement_id,payload_json,created_at) VALUES(?,?,?,?,?)",
                (snapshot_id, _identity_key(identity), requirement_id, _json(payload), _utc_now()),
            )
            self._connection.commit()
        return snapshot_id

    def store_component_identity_association(
        self,
        *,
        requirement_id: str,
        component_id: str,
        identity: PartIdentity,
        status: str = "SELECTED",
    ) -> None:
        component_id = _text(component_id)
        if not component_id:
            return
        requirement_id = _text(requirement_id)
        normalized_status = _text(status).upper() or "SELECTED"
        if normalized_status not in {"SELECTED", "VERIFIED"}:
            raise ValueError("Component identity association status must be SELECTED or VERIFIED.")
        self.store_identity(identity)
        identity_key = _identity_key(identity)
        now = _utc_now()
        with self._lock:
            existing = self._connection.execute(
                "SELECT identity_key,status,created_at FROM component_identity_associations WHERE component_id=?",
                (component_id,),
            ).fetchone()
            created_at = _text(existing["created_at"]) if existing is not None else now
            # Do not let a weaker write for the same exact identity erase a
            # durable VERIFIED association. A different exact identity is a new
            # selection and intentionally replaces the current component pointer.
            if (
                existing is not None
                and _text(existing["identity_key"]) == identity_key
                and _text(existing["status"]).upper() == "VERIFIED"
                and normalized_status == "SELECTED"
            ):
                normalized_status = "VERIFIED"
            self._connection.execute(
                """INSERT INTO component_identity_associations(
                       component_id,requirement_id,identity_key,status,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?)
                   ON CONFLICT(component_id) DO UPDATE SET
                     requirement_id=excluded.requirement_id,
                     identity_key=excluded.identity_key,
                     status=excluded.status,
                     updated_at=excluded.updated_at""",
                (component_id, requirement_id, identity_key, normalized_status, created_at, now),
            )
            self._connection.commit()

    def find_component_identity_association(
        self,
        *,
        requirement_id: str = "",
        component_id: str = "",
    ) -> PartIdentity | None:
        requirement_id = _text(requirement_id)
        component_id = _text(component_id)
        if not requirement_id and not component_id:
            return None
        with self._lock:
            row = None
            if component_id:
                row = self._connection.execute(
                    """SELECT i.payload_json
                       FROM component_identity_associations a
                       JOIN part_identities i ON i.identity_key=a.identity_key
                       WHERE a.component_id=? AND a.status IN ('SELECTED','VERIFIED')
                       ORDER BY CASE WHEN a.requirement_id=? THEN 0 ELSE 1 END,
                                CASE a.status WHEN 'VERIFIED' THEN 0 ELSE 1 END,
                                a.updated_at DESC
                       LIMIT 1""",
                    (component_id, requirement_id),
                ).fetchone()
            if row is None and requirement_id:
                row = self._connection.execute(
                    """SELECT i.payload_json
                       FROM component_identity_associations a
                       JOIN part_identities i ON i.identity_key=a.identity_key
                       WHERE a.requirement_id=? AND a.status IN ('SELECTED','VERIFIED')
                       ORDER BY CASE a.status WHEN 'VERIFIED' THEN 0 ELSE 1 END,
                                a.updated_at DESC
                       LIMIT 1""",
                    (requirement_id,),
                ).fetchone()
        if row is None:
            return None
        payload = _json_load(row["payload_json"], {})
        return part_identity_from_legacy(payload) if isinstance(payload, Mapping) else None

    def _documents_for_identity(self, identity: PartIdentity) -> tuple[EvidenceDocument, ...]:
        with self._lock:
            rows = self._connection.execute(
                """SELECT d.payload_json FROM evidence_documents d
                   JOIN identity_documents x ON x.document_id=d.document_id
                   WHERE x.identity_key=? ORDER BY d.retrieved_at DESC""",
                (_identity_key(identity),),
            ).fetchall()
        output: list[EvidenceDocument] = []
        for row in rows:
            payload = _json_load(row["payload_json"], {})
            if isinstance(payload, Mapping):
                doc = evidence_document_from_dict(payload)
                if doc is not None:
                    output.append(doc)
        return tuple(output)

    def legacy_snapshot_for_identity(self, identity: PartIdentity) -> dict[str, Any] | None:
        facts = self.query_part_facts(identity)
        documents = self._documents_for_identity(identity)
        sources = self.find_evidence_sources(identity)
        if not facts and not documents and not sources:
            return None
        identity_payload = part_identity_to_legacy(identity)
        evidence_records: list[dict[str, Any]] = []
        for document in documents:
            evidence_records.append({
                "evidence_id": document.document_id,
                "evidence_document_id": document.document_id,
                "source_url": document.source_url,
                "authority": document.source_authority.value.casefold(),
                "manufacturer": document.manufacturer,
                "content_hash": document.content_hash,
                "evidence_document": evidence_document_to_dict(document),
                # This is a compatibility projection from a durable exact-identity
                # association, not a new proof decision.
                "identity_binding": "product_family_variant" if identity.mode.value == "FAMILY_VARIANT" else "exact_product",
                "verified_domain": document.source_authority.value == "MANUFACTURER",
                "document_authorship_verified": document.source_authority.value == "MANUFACTURER",
            })
        urls = [source.url for source in sources]
        return {
            **identity_payload,
            "manufacturer": identity.manufacturer or identity.canonical_manufacturer,
            "exact_identity": identity.exact_identifier or identity.product_family,
            "official_source_urls": list(dict.fromkeys(urls)),
            "document_hashes": list(dict.fromkeys(document.content_hash for document in documents)),
            "evidence_records": evidence_records,
            "evidence_documents": [evidence_document_to_dict(document) for document in documents],
            "evidence": {"fact_claims": [fact_claim_to_dict(fact) for fact in facts]},
            "fact_claims": [fact_claim_to_dict(fact) for fact in facts],
            "cache_key": f"hardware_knowledge:{_identity_key(identity)}",
            "hardware_knowledge_store": {"durable": True, "cache_hit": False},
            "cached_at": "",
            "revalidate_after": "",
            "stale": False,
        }

    def migrate_authoritative_cache_file(self, cache_path: str | Path, *, legacy_document_root: str | Path | None = None) -> int:
        """Import existing promoted JSON cache records into durable typed rows.

        Migration is idempotent per cache file contents. Invalid/untrusted rows
        should already have been filtered by ``AuthoritativeEvidenceCache``; this
        adapter still requires a parseable physical identity and immutable
        documents before facts are imported.
        """
        path = Path(cache_path)
        if not path.is_file():
            return 0
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        records = payload.get("records") if isinstance(payload, Mapping) else None
        if not isinstance(records, list):
            return 0
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        migration_key = _stable_id(
            "authoritative_cache", AUTHORITATIVE_CACHE_MIGRATION_VERSION, str(path.resolve()), digest
        )
        with self._lock:
            if self._connection.execute("SELECT 1 FROM migrations WHERE migration_key=?", (migration_key,)).fetchone() is not None:
                return 0

        if legacy_document_root is not None:
            legacy_root = Path(legacy_document_root)
        else:
            cache_root = next((parent for parent in path.parents if parent.name == ".maverick_cache"), None)
            legacy_root = (cache_root / "evidence_documents") if cache_root is not None else LEGACY_EVIDENCE_STORE_ROOT
        migrated = 0
        for raw in records:
            if not isinstance(raw, Mapping):
                continue
            source = dict(raw)
            normalized = source.get("normalized_identity") if isinstance(source.get("normalized_identity"), Mapping) else {}
            identity = part_identity_from_legacy({**dict(normalized), **source})
            if identity is None:
                continue
            if identity.binding_status is not IdentityBindingStatus.EXACT_BOUND or identity.authority < IdentityAuthority.AUTHORIZED_DISTRIBUTOR_EXACT:
                identity = replace(
                    identity,
                    binding_status=IdentityBindingStatus.EXACT_BOUND if identity.has_exact_expression else IdentityBindingStatus.FAMILY_BOUND,
                    authority=(IdentityAuthority.MANUFACTURER_FAMILY_VARIANT if identity.mode.value == "FAMILY_VARIANT" else IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE),
                    identity_evidence_refs=tuple(dict.fromkeys([*identity.identity_evidence_refs, *[ _text(item) for item in raw.get("document_hashes", []) if _text(item) ]])),
                )
            self.store_identity(identity, aliases=[
                _text(raw.get("exact_identity")),
                _text(raw.get("mpn")),
                _text(raw.get("orderable_variant")),
                _text(raw.get("exact_product")),
                _text(raw.get("display_description")),
                _text(normalized.get("display_description")),
            ])
            documents: list[EvidenceDocument] = []
            # Use the generic legacy adapter first. Older authoritative-cache
            # rows often stored immutable document metadata directly in
            # ``evidence_records`` rather than under ``evidence_documents``.
            # Ignoring those rows migrated identity but silently dropped the
            # very manufacturer document needed to persist typed engineering
            # facts.
            for document in evidence_documents_from_legacy(raw):
                raw_bytes: bytes | None = None
                legacy_path = legacy_root / "blobs" / document.content_hash[:2] / document.content_hash
                if legacy_path.is_file():
                    try:
                        raw_bytes = legacy_path.read_bytes()
                    except OSError:
                        raw_bytes = None
                self.store_evidence_document(document, identity=identity, raw_content=raw_bytes)
                documents.append(document)
            for item in raw.get("evidence_documents", []) if isinstance(raw.get("evidence_documents"), list) else []:
                if not isinstance(item, Mapping):
                    continue
                document = evidence_document_from_dict(item)
                if document is None or any(existing.document_id == document.document_id for existing in documents):
                    continue
                raw_bytes: bytes | None = None
                legacy_path = legacy_root / "blobs" / document.content_hash[:2] / document.content_hash
                if legacy_path.is_file():
                    try:
                        raw_bytes = legacy_path.read_bytes()
                    except OSError:
                        raw_bytes = None
                self.store_evidence_document(document, identity=identity, raw_content=raw_bytes)
                documents.append(document)
            # Some older cache rows carry documents only nested in EvidenceRecords.
            for evidence_record in raw.get("evidence_records", []) if isinstance(raw.get("evidence_records"), list) else []:
                if not isinstance(evidence_record, Mapping) or not isinstance(evidence_record.get("evidence_document"), Mapping):
                    continue
                document = evidence_document_from_dict(evidence_record["evidence_document"])
                if document is None or any(item.document_id == document.document_id for item in documents):
                    continue
                raw_bytes = None
                legacy_path = legacy_root / "blobs" / document.content_hash[:2] / document.content_hash
                if legacy_path.is_file():
                    try:
                        raw_bytes = legacy_path.read_bytes()
                    except OSError:
                        pass
                self.store_evidence_document(document, identity=identity, raw_content=raw_bytes)
                documents.append(document)
            # Preserve typed facts already promoted by previous migrations.
            fact_rows: list[Mapping[str, Any]] = []
            evidence = raw.get("evidence") if isinstance(raw.get("evidence"), Mapping) else {}
            for item in [*(raw.get("fact_claims", []) if isinstance(raw.get("fact_claims"), list) else []), *(evidence.get("fact_claims", []) if isinstance(evidence.get("fact_claims"), list) else [])]:
                if isinstance(item, Mapping):
                    fact_rows.append(item)
            migrated_fact_ids: set[str] = set()
            for item in fact_rows:
                fact = fact_claim_from_dict(item)
                if fact is not None and self.load_evidence_document(fact.evidence_document_id) is not None:
                    try:
                        self.store_fact_claim(fact, identity=identity)
                    except ValueError:
                        # Legacy caches can contain duplicate compatibility facts
                        # with a stable ID but different non-semantic metadata.
                        # Durable FactClaim immutability wins; never mutate the
                        # first stored claim during migration.
                        continue
                    migrated_fact_ids.add(fact.fact_id)
            # Older promoted rows may still carry typed-able ratings only in the
            # legacy evidence dictionaries. Convert them now while the exact
            # document provenance is still available. Explicit typed claims win
            # on a stable fact ID; compatibility projection must never mutate an
            # already-stored immutable claim.
            for fact in fact_claims_from_legacy(raw):
                if fact.fact_id in migrated_fact_ids:
                    continue
                document = self.load_evidence_document(fact.evidence_document_id)
                if document is None:
                    continue
                # Manufacturer product pages commonly contain recommendation
                # carousels for sibling products. For exact-orderable migrations,
                # only persist engineering facts whose evidence anchor explicitly
                # carries the selected product identifier. Datasheets/family docs
                # remain document-scoped and are not subjected to this filter.
                source_type = _token(document.source_type or document.media_type)
                exact_token = _token(identity.exact_identifier)
                if (
                    source_type in {"manufacturerproductpage", "productpage"}
                    and exact_token
                    and not fact.predicate.startswith(("identity.", "source.", "evidence."))
                    and exact_token not in _token(fact.text_anchor)
                ):
                    continue
                try:
                    self.store_fact_claim(fact, identity=identity)
                except ValueError:
                    continue
                migrated_fact_ids.add(fact.fact_id)
            # Store a migration audit snapshot, not a universal validity claim.
            self.store_verified_part_snapshot({
                "migration_source": "AuthoritativeEvidenceCache",
                "requirement_id": "legacy_cache_context",
                "identity": part_identity_to_legacy(identity),
                "document_ids": [item.document_id for item in documents],
                "fact_ids": [item.fact_id for item in self.query_part_facts(identity)],
            }, identity=identity, requirement_id="legacy_cache_context")
            migrated += 1
        with self._lock:
            self._connection.execute(
                "INSERT OR REPLACE INTO migrations(migration_key,source_kind,migrated_at,details_json) VALUES(?,?,?,?)",
                (migration_key, "AuthoritativeEvidenceCache", _utc_now(), _json({
                    "source": str(path), "records": migrated, "sha256": digest,
                    "migration_version": AUTHORITATIVE_CACHE_MIGRATION_VERSION,
                })),
            )
            self._connection.commit()
        return migrated



def persist_legacy_authoritative_candidate(
    store: HardwareKnowledgeStore,
    candidate: Mapping[str, Any],
    *,
    snapshot: Mapping[str, Any] | None = None,
) -> PartIdentity | None:
    """Bridge one already-promoted legacy candidate into durable typed knowledge.

    This adapter deliberately persists identity, documents and facts separately.
    The optional verified snapshot records the old build context for audit only;
    it is never used as a universal future-build verdict.
    """
    identity = part_identity_from_legacy(candidate)
    if identity is None:
        return None
    # AuthoritativeEvidenceCache only invokes this after manufacturer/exact or
    # family+variant promotion. Preserve that binding without inventing an MPN.
    if identity.has_exact_expression and (
        identity.binding_status is not IdentityBindingStatus.EXACT_BOUND
        or identity.authority < IdentityAuthority.AUTHORIZED_DISTRIBUTOR_EXACT
    ):
        identity = replace(
            identity,
            binding_status=IdentityBindingStatus.EXACT_BOUND,
            authority=(
                IdentityAuthority.MANUFACTURER_FAMILY_VARIANT
                if identity.mode.value == "FAMILY_VARIANT"
                else IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE
            ),
        )
    aliases = [
        candidate.get("mpn"), candidate.get("orderable_variant"),
        candidate.get("exact_part"), candidate.get("model"),
    ]
    store.store_identity(identity, aliases=[_text(item) for item in aliases if _text(item)])

    documents = evidence_documents_from_legacy(candidate)
    current_objects = EvidenceDocumentStore(DEFAULT_EVIDENCE_STORE_ROOT)
    legacy_objects = EvidenceDocumentStore(LEGACY_EVIDENCE_STORE_ROOT)
    for document in documents:
        raw: bytes | None = None
        for object_store in (current_objects, legacy_objects):
            try:
                raw = object_store.read_raw(document)
                break
            except (OSError, ValueError):
                continue
        store.store_evidence_document(document, identity=identity, raw_content=raw)

    for source_record in candidate.get("official_source_candidates", []) if isinstance(candidate.get("official_source_candidates"), list) else []:
        if not isinstance(source_record, Mapping):
            continue
        source = source_from_legacy(source_record, identity=identity, default_manufacturer=identity.manufacturer)
        if source is not None:
            store.store_evidence_source(source, identity=identity)

    for fact in fact_claims_from_legacy(candidate):
        if store.load_evidence_document(fact.evidence_document_id) is not None:
            store.store_fact_claim(fact, identity=identity)

    audit_snapshot = dict(snapshot or {})
    if not audit_snapshot:
        audit_snapshot = {
            "migration_source": "AuthoritativeEvidenceCache",
            "requirement_id": _text(candidate.get("requirement_id") or candidate.get("component_id") or "legacy_runtime_context"),
            "identity": part_identity_to_legacy(identity),
            "document_ids": [item.document_id for item in documents],
            "fact_ids": [item.fact_id for item in store.query_part_facts(identity)],
        }
    store.store_verified_part_snapshot(
        audit_snapshot,
        identity=identity,
        requirement_id=_text(audit_snapshot.get("requirement_id") or candidate.get("requirement_id") or "legacy_runtime_context"),
    )
    return identity

def get_hardware_knowledge_store() -> HardwareKnowledgeStore:
    global _DEFAULT_STORE
    with _DEFAULT_LOCK:
        if _DEFAULT_STORE is None:
            _DEFAULT_STORE = SQLiteHardwareKnowledgeStore()
        return _DEFAULT_STORE


def reset_hardware_knowledge_store_for_tests() -> None:
    global _DEFAULT_STORE
    with _DEFAULT_LOCK:
        if isinstance(_DEFAULT_STORE, SQLiteHardwareKnowledgeStore):
            try:
                _DEFAULT_STORE.close()
            except Exception:
                pass
        _DEFAULT_STORE = None


__all__ = [
    "DEFAULT_KNOWLEDGE_DB",
    "DEFAULT_KNOWLEDGE_ROOT",
    "DEFAULT_OBJECT_ROOT",
    "HardwareKnowledgeStore",
    "SQLiteHardwareKnowledgeStore",
    "get_hardware_knowledge_store",
    "persist_legacy_authoritative_candidate",
    "reset_hardware_knowledge_store_for_tests",
]
