"""Persistent Maverick-native part identity and evidence discovery index.

This is deliberately *not* an authority database. It remembers identities and
URLs that Maverick has already learned from trusted manufacturer evidence or
verified distributor provenance so later realizations can skip repeated cold
start discovery. Electrical facts still require source-level evidence checks.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
from typing import Any, Mapping

from .manufacturer_registry import (
    get_manufacturer_registry,
    manufacturer_domain_is_plausible,
    manufacturer_identity_is_sane,
)
from .selection_contract import looks_like_implementation_requirement


DEFAULT_CACHE_PATH = Path(__file__).resolve().parent.parent / ".maverick_cache" / "native_evidence" / "index.json"
LEGACY_PART_CACHE_ROOT = Path(__file__).resolve().parent.parent / ".maverick_cache" / "electrical_parts"
_SCHEMA_VERSION = 2
_LOCK = threading.RLock()
_DEFAULT_STORE = None


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _text(value).casefold())


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _manufacturer_evidence_verified(candidate: Mapping[str, Any]) -> bool:
    records = [
        item for item in [
            *_list(candidate.get("evidence_records")),
            *_list((candidate.get("evidence") or {}).get("evidence_records") if isinstance(candidate.get("evidence"), Mapping) else []),
        ]
        if isinstance(item, Mapping)
    ]
    for record in records:
        if _text(record.get("authority")).casefold() != "manufacturer":
            continue
        if not (record.get("verified_domain") is True or record.get("document_authorship_verified") is True):
            continue
        if _text(record.get("identity_binding")) not in {"exact_product", "product_family_variant"}:
            continue
        if _text(record.get("content_hash")):
            return True
    return False


def _canonical_record(candidate: Mapping[str, Any], *, trust_level: str) -> dict[str, Any] | None:
    documentation = candidate.get("documentation") if isinstance(candidate.get("documentation"), Mapping) else {}
    manufacturer = _text(candidate.get("manufacturer") or documentation.get("manufacturer"))
    mpn = _text(candidate.get("mpn") or documentation.get("mpn"))
    exact_part = _text(
        candidate.get("exact_part")
        or candidate.get("product_code")
        or candidate.get("model")
        or mpn
    )
    identity = mpn or exact_part
    if (
        not manufacturer
        or not identity
        or not manufacturer_identity_is_sane(manufacturer)
        or looks_like_implementation_requirement(identity)
    ):
        return None
    evidence = candidate.get("evidence") if isinstance(candidate.get("evidence"), Mapping) else {}
    resolution = candidate.get("evidence_resolution") if isinstance(candidate.get("evidence_resolution"), Mapping) else {}
    product_url = _text(
        documentation.get("manufacturer_product_url")
        or candidate.get("manufacturer_product_url")
        or candidate.get("official_product_url")
        or candidate.get("official_product_url_hypothesis")
    )
    datasheet_url = _text(
        documentation.get("datasheet_url")
        or candidate.get("datasheet_url")
        or candidate.get("official_datasheet_url_hypothesis")
    )
    domain = _text(
        resolution.get("manufacturer_domain")
        or candidate.get("manufacturer_domain")
        or candidate.get("official_domain_hypothesis")
    ).casefold().strip(".")
    evidence_ids = []
    for item in _list(candidate.get("evidence_ids")):
        value = _text(item)
        if value and value not in evidence_ids:
            evidence_ids.append(value)
    records = []
    for item in [*_list(candidate.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(item, Mapping):
            continue
        record_id = _text(item.get("evidence_id") or item.get("id"))
        if record_id and record_id not in evidence_ids:
            evidence_ids.append(record_id)
        records.append({
            "evidence_id": record_id,
            "source_url": _text(item.get("source_url")),
            "content_hash": _text(item.get("content_hash")),
            "authority": _text(item.get("authority")),
            "identity_binding": _text(item.get("identity_binding")),
            "evidence_document_id": _text(item.get("evidence_document_id")),
            "source_id": _text(item.get("source_id")),
            "source_attempt_id": _text(item.get("source_attempt_id")),
            "mime_type": _text(item.get("mime_type") or item.get("media_type")),
            "raw_storage_reference": _text(item.get("raw_storage_reference")),
            "parser_version": _text(item.get("parser_version")),
            "rendered": item.get("rendered") is True,
            "retrieval_mode": _text(item.get("retrieval_mode")),
            "evidence_document": deepcopy(dict(item.get("evidence_document"))) if isinstance(item.get("evidence_document"), Mapping) else {},
            "evidence_binding": deepcopy(dict(item.get("evidence_binding"))) if isinstance(item.get("evidence_binding"), Mapping) else {},
        })
    return {
        "manufacturer": manufacturer,
        "mpn": mpn,
        "exact_part": exact_part,
        "product_code": _text(candidate.get("product_code")),
        "model": _text(candidate.get("model")),
        "product_family": _text(candidate.get("product_family")),
        "orderable_variant": _text(candidate.get("orderable_variant")),
        "package_variant": _text(candidate.get("package_variant")),
        "implementation_level": _text(candidate.get("implementation_level") or candidate.get("implementation_class")),
        "manufacturer_domain": domain,
        "manufacturer_product_url": product_url,
        "datasheet_url": datasheet_url,
        "trust_level": trust_level,
        "source_provider": _text(candidate.get("source_provider") or candidate.get("provider")),
        "evidence_revision": _text(candidate.get("evidence_revision") or evidence.get("document_hash")),
        "evidence_ids": evidence_ids[:32],
        "evidence_records": records[:16],
        "last_verified_at": _utc_now() if trust_level == "manufacturer_verified" else "",
        "updated_at": _utc_now(),
    }


class NativeEvidenceStore:
    """Small persistent identity index populated by successful Maverick runs."""

    def __init__(self, cache_path: str | Path | None = None, *, bootstrap_legacy: bool | None = None):
        using_default_path = cache_path is None
        self.cache_path = Path(cache_path) if cache_path is not None else DEFAULT_CACHE_PATH
        self._records: dict[str, dict[str, Any]] = {}
        self._load()
        should_bootstrap = using_default_path if bootstrap_legacy is None else bool(bootstrap_legacy)
        if should_bootstrap and not self._records:
            self._bootstrap_legacy_part_cache()

    def _record_key(self, record: Mapping[str, Any]) -> str:
        manufacturer = _token(record.get("manufacturer"))
        identity = _token(record.get("mpn") or record.get("exact_part") or record.get("product_code"))
        return f"{manufacturer}:{identity}" if manufacturer and identity else ""

    def _load(self) -> None:
        if not self.cache_path.is_file():
            return
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(payload, Mapping):
            return
        dropped_invalid = False
        registry = get_manufacturer_registry()
        for raw in _list(payload.get("records")):
            if not isinstance(raw, Mapping):
                continue
            record = deepcopy(dict(raw))
            manufacturer = _text(record.get("manufacturer"))
            identity = _text(record.get("mpn") or record.get("exact_part") or record.get("product_code"))
            domain = _text(record.get("manufacturer_domain"))
            valid = bool(
                manufacturer_identity_is_sane(manufacturer)
                and identity
                and not looks_like_implementation_requirement(identity)
            )
            if valid and domain:
                valid = manufacturer_domain_is_plausible(manufacturer, domain)
            if valid and _text(record.get("trust_level")) == "manufacturer_verified" and domain:
                valid = registry.is_domain_trusted(manufacturer, domain)
            key = self._record_key(record) if valid else ""
            if not key:
                dropped_invalid = True
                continue
            self._records[key] = record
        if dropped_invalid or int(payload.get("schema_version") or 0) != _SCHEMA_VERSION:
            self._persist()

    def _bootstrap_legacy_part_cache(self) -> None:
        """Seed the native index from already-verified normalized part-cache records.

        Only manufacturer-bound records are imported. Architecture/model proposals
        and unresolved cache entries are ignored, so migration cannot turn stale
        guesses into authority.
        """
        if not LEGACY_PART_CACHE_ROOT.is_dir():
            return
        imported = 0
        for path in LEGACY_PART_CACHE_ROOT.glob("*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            record = payload.get("record") if isinstance(payload, Mapping) else None
            if not isinstance(record, Mapping):
                continue
            if _manufacturer_evidence_verified(record):
                imported_record = self.remember_verified(record, persist=False)
            elif record.get("manufacturer_domain_trusted") is True:
                # Older caches sometimes retained trusted manufacturer identity/URL
                # without a full EvidenceRecord. Import that only as discovery so
                # the source must be fetched and identity-bound again before use.
                imported_record = self.remember_discovery(record, persist=False)
            else:
                imported_record = None
            if imported_record:
                imported += 1
        if imported:
            self._persist()

    def _persist(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": _SCHEMA_VERSION,
            "records": sorted(
                self._records.values(),
                key=lambda item: (_text(item.get("manufacturer")).casefold(), _text(item.get("mpn") or item.get("exact_part")).casefold()),
            ),
        }
        temporary = self.cache_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.cache_path)

    def remember_discovery(self, candidate: Mapping[str, Any], *, persist: bool = True) -> dict[str, Any] | None:
        """Remember a high-quality discovery identity without granting authority."""
        provider = _text(candidate.get("source_provider") or candidate.get("provider")).casefold()
        source_kind = _text(candidate.get("source_kind")).casefold()
        domain_trusted = candidate.get("manufacturer_domain_trusted") is True
        if provider in {"digikey", "mouser"} and candidate.get("source_authority_verified") is not True and not domain_trusted:
            return None
        if (source_kind == "model" or candidate.get("candidate_discovery_unverified") is True) and not domain_trusted:
            return None
        record = _canonical_record(candidate, trust_level="discovery")
        if not record:
            return None
        return self._merge(record, persist=persist)

    def remember_verified(self, candidate: Mapping[str, Any], *, persist: bool = True) -> dict[str, Any] | None:
        """Remember only manufacturer-bound evidence as a verified native record."""
        if not _manufacturer_evidence_verified(candidate):
            return None
        record = _canonical_record(candidate, trust_level="manufacturer_verified")
        if not record:
            return None
        return self._merge(record, persist=persist)

    def _merge(self, record: Mapping[str, Any], *, persist: bool) -> dict[str, Any] | None:
        key = self._record_key(record)
        if not key:
            return None
        with _LOCK:
            previous = deepcopy(self._records.get(key) or {})
            merged = {**previous, **{k: deepcopy(v) for k, v in record.items() if v not in (None, "", [], {})}}
            if previous.get("trust_level") == "manufacturer_verified" and record.get("trust_level") != "manufacturer_verified":
                merged["trust_level"] = "manufacturer_verified"
                merged["last_verified_at"] = previous.get("last_verified_at")
            merged["evidence_ids"] = list(dict.fromkeys([*_list(previous.get("evidence_ids")), *_list(record.get("evidence_ids"))]))[:32]
            self._records[key] = merged
            if persist:
                self._persist()
            return deepcopy(merged)

    def lookup(self, query: Any, *, manufacturer: Any = "", limit: int = 8) -> list[dict[str, Any]]:
        query_text = _text(query)
        query_token = _token(query_text)
        manufacturer_token = _token(manufacturer)
        if not query_token:
            return []
        ranked: list[tuple[int, str, dict[str, Any]]] = []
        with _LOCK:
            records = list(self._records.values())
        for raw in records:
            record = deepcopy(raw)
            record_manufacturer = _token(record.get("manufacturer"))
            if manufacturer_token and record_manufacturer and manufacturer_token != record_manufacturer:
                continue
            identities = {
                _token(record.get("mpn")),
                _token(record.get("exact_part")),
                _token(record.get("product_code")),
                _token(record.get("model")),
                _token(record.get("orderable_variant")),
            }
            identities.discard("")
            if query_token in identities:
                score = 0
            elif any(query_token in value or value in query_token for value in identities if len(value) >= 5):
                score = 1
            else:
                words = {token for token in re.findall(r"[a-z0-9]+", query_text.casefold()) if len(token) >= 3}
                haystack = " ".join(_text(record.get(key)).casefold() for key in ("manufacturer", "mpn", "exact_part", "product_code", "model", "product_family"))
                overlap = sum(1 for word in words if word in haystack)
                if not words or overlap < min(2, len(words)):
                    continue
                score = 2 + max(0, len(words) - overlap)
            trust_rank = 0 if record.get("trust_level") == "manufacturer_verified" else 1
            ranked.append((score * 10 + trust_rank, _text(record.get("mpn") or record.get("exact_part")), record))
        ranked.sort(key=lambda item: (item[0], item[1].casefold()))
        return [item[2] for item in ranked[:max(1, int(limit or 8))]]

    def candidate(self, record: Mapping[str, Any]) -> dict[str, Any]:
        verified = _text(record.get("trust_level")) == "manufacturer_verified"
        return {
            "manufacturer": _text(record.get("manufacturer")),
            "mpn": _text(record.get("mpn")),
            "exact_part": _text(record.get("exact_part") or record.get("mpn")),
            "product_code": _text(record.get("product_code")),
            "model": _text(record.get("model")),
            "product_family": _text(record.get("product_family")),
            "orderable_variant": _text(record.get("orderable_variant")),
            "package_variant": _text(record.get("package_variant")),
            "implementation_level": _text(record.get("implementation_level")),
            "manufacturer_product_url": _text(record.get("manufacturer_product_url")),
            "official_product_url": _text(record.get("manufacturer_product_url")),
            "datasheet_url": _text(record.get("datasheet_url")),
            "manufacturer_domain": _text(record.get("manufacturer_domain")),
            "official_domain_hypothesis": _text(record.get("manufacturer_domain")),
            "source_kind": "manufacturer" if verified else "native_cache",
            "source_provider": "maverick_native_evidence",
            "source_confidence": 0.95 if verified else 0.65,
            "native_cache_hit": True,
            # Do not assert current authority from cache alone. The normal evidence
            # resolver must re-bind/fetch the source before canonical promotion.
            "manufacturer_domain_trusted": False,
            "evidence_ids": deepcopy(_list(record.get("evidence_ids"))),
        }


def get_native_evidence_store() -> NativeEvidenceStore:
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = NativeEvidenceStore()
    return _DEFAULT_STORE


__all__ = ["NativeEvidenceStore", "get_native_evidence_store"]
