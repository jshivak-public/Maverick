"""Compatibility cache for already-promoted authoritative hardware evidence.

The JSON file under ``.maverick_cache`` is now explicitly disposable. Durable
identity, immutable documents, FactClaims, aliases and historical proof context
are written through to :mod:`hardware_knowledge.store`. This module remains as a
legacy runtime projection so existing schematic/electrical consumers can reuse
learned evidence while they migrate to ``HardwareKnowledgeStore`` directly.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import threading
from typing import Any, Mapping, Sequence

from .manufacturer_registry import (
    get_manufacturer_registry,
    manufacturer_identity_is_sane,
)
from .selection_contract import looks_like_implementation_requirement
from hardware_knowledge.adapters import evidence_document_from_legacy, part_identity_from_legacy
from hardware_knowledge.evidence_ingestion import (
    evidence_identity_binding_from_dict,
    source_scope_compatible,
)
from hardware_knowledge.models import EvidenceIdentityBindingStatus, SourceAuthority, thaw_value
from hardware_knowledge.sources import source_from_legacy

DEFAULT_CACHE_PATH = Path(__file__).resolve().parent.parent / ".maverick_cache" / "authoritative_evidence" / "index.json"
_SCHEMA_VERSION = 2
_LOCK = threading.RLock()
_DEFAULT_CACHE = None


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _text(value).casefold())


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _parse_time(value: Any) -> datetime | None:
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _stable_identity(candidate: Mapping[str, Any], documentation: Mapping[str, Any] | None = None) -> tuple[str, str]:
    documentation = _mapping(documentation) or _mapping(candidate.get("documentation"))
    normalized = _mapping(candidate.get("normalized_identity"))
    manufacturer = _text(
        candidate.get("manufacturer")
        or documentation.get("manufacturer")
        or normalized.get("manufacturer")
    )
    # Exact/orderable identity only.  Product-family names are intentionally not
    # lookup keys because terminals/package facts may differ between variants.
    identity = _text(
        candidate.get("mpn")
        or normalized.get("mpn")
        or candidate.get("orderable_variant")
        or normalized.get("orderable_variant")
        or candidate.get("product_code")
        or documentation.get("mpn")
        or normalized.get("exact_product")
        or candidate.get("exact_part")
        or candidate.get("model")
    )
    return manufacturer, identity


def _exact_identity_aliases(candidate: Mapping[str, Any], documentation: Mapping[str, Any] | None = None) -> set[str]:
    documentation = _mapping(documentation) or _mapping(candidate.get("documentation"))
    normalized = _mapping(candidate.get("normalized_identity"))
    values = (
        candidate.get("mpn"), normalized.get("mpn"), documentation.get("mpn"),
        candidate.get("orderable_variant"), normalized.get("orderable_variant"),
        candidate.get("product_code"), normalized.get("exact_product"),
        candidate.get("exact_part"), candidate.get("model"),
    )
    return {_token(value) for value in values if _token(value)}


def _cached_exact_identity_aliases(record: Mapping[str, Any]) -> set[str]:
    normalized = _mapping(record.get("normalized_identity"))
    values = (
        record.get("exact_identity"), record.get("mpn"), record.get("orderable_variant"),
        record.get("exact_product"), normalized.get("mpn"), normalized.get("orderable_variant"),
        normalized.get("exact_product"),
    )
    return {_token(value) for value in values if _token(value)}


def _manufacturer_records(candidate: Mapping[str, Any]) -> list[dict[str, Any]]:
    evidence = _mapping(candidate.get("evidence"))
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in [*_list(candidate.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(raw, Mapping):
            continue
        item = deepcopy(dict(raw))
        if _text(item.get("authority")).casefold() != "manufacturer":
            continue
        if _text(item.get("identity_binding")) not in {"exact_product", "product_family_variant"}:
            continue
        if not _text(item.get("content_hash")):
            continue
        if not (item.get("verified_domain") is True or item.get("document_authorship_verified") is True):
            continue
        key = _text(item.get("evidence_id") or item.get("id") or f"{item.get('source_url')}:{item.get('content_hash')}")
        if key and key not in seen:
            seen.add(key)
            records.append(item)
    return records


def _typed_document_provenance_valid(
    record: Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> bool:
    """Validate new immutable-document provenance without invalidating legacy rows.

    Old cache entries may not yet contain an ``evidence_document`` snapshot, so
    absence remains a migration-compatible condition.  Once a typed document is
    present, however, its exact bytes/source scope and separate identity binding
    become mandatory for authoritative reuse.
    """
    raw_document = record.get("evidence_document")
    if not isinstance(raw_document, Mapping):
        return True
    document = evidence_document_from_legacy(record)
    if document is None:
        return False
    if _text(document.content_hash).casefold() != _text(record.get("content_hash")).casefold():
        return False
    if _text(document.source_url) != _text(record.get("source_url")):
        return False
    try:
        identity = part_identity_from_legacy(candidate)
    except Exception:
        identity = None
    if identity is None:
        return False
    metadata = thaw_value(document.metadata)
    source = source_from_legacy({
        "source_id": document.source_id,
        "source_url": document.source_url,
        "source_type": document.source_type,
        "authority": document.source_authority.value.casefold(),
        "manufacturer": document.manufacturer,
        "domain_trusted": document.source_authority is SourceAuthority.MANUFACTURER,
        "identity_scope": _text(metadata.get("source_identity_scope") if isinstance(metadata, Mapping) else ""),
        "fetch_status": "fetched",
    }, default_manufacturer=document.manufacturer)
    if source is None or not source_scope_compatible(source, identity):
        return False
    raw_binding = record.get("evidence_binding")
    if not isinstance(raw_binding, Mapping):
        return False
    binding = evidence_identity_binding_from_dict(raw_binding)
    return bool(
        binding is not None
        and binding.status is EvidenceIdentityBindingStatus.COMPATIBLE
        and binding.document_id == document.document_id
        and (
            binding.selected_identity_key == identity.canonical_key
            or _token(binding.matched_identity) in _exact_identity_aliases(candidate)
        )
        and binding.binding_scope in {"exact_product", "product_family_variant"}
    )


def _record_matches_exact_identity(record: Mapping[str, Any], manufacturer: str, identity: str) -> bool:
    if _token(record.get("manufacturer")) != _token(manufacturer):
        return False
    cached_identity = _text(
        record.get("mpn")
        or record.get("orderable_variant")
        or record.get("exact_product")
    )
    if _token(cached_identity) != _token(identity):
        return False
    binding = _text(record.get("identity_binding"))
    if binding == "product_family_variant":
        relationship = _mapping(record.get("family_relationship"))
        return bool(
            relationship.get("proven") is True
            and _token(relationship.get("orderable_variant") or relationship.get("mpn")) == _token(identity)
            and _text(relationship.get("content_hash") or relationship.get("evidence_id"))
        )
    return binding == "exact_product"


def _json_safe_copy(value: Any) -> Any:
    """Return a deterministic JSON-safe copy without private transport metadata."""
    if isinstance(value, Mapping):
        output = {}
        for key, item in value.items():
            name = str(key)
            folded = name.casefold()
            if any(marker in folded for marker in ("authorization", "api_key", "apikey", "token", "cookie", "secret", "password")):
                continue
            output[name] = _json_safe_copy(item)
        return output
    if isinstance(value, (list, tuple, set)):
        return [_json_safe_copy(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _document_hashes(records: Sequence[Mapping[str, Any]]) -> list[str]:
    return list(dict.fromkeys(_text(item.get("content_hash")) for item in records if _text(item.get("content_hash"))))


def _cache_key(manufacturer: str, identity: str, document_hashes: Sequence[str]) -> str:
    payload = {
        "manufacturer": _token(manufacturer),
        "identity": _token(identity),
        "document_hashes": sorted(_text(item) for item in document_hashes if _text(item)),
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return f"authoritative_evidence:{digest[:32]}"


def _cache_record_is_trustworthy(record: Mapping[str, Any]) -> bool:
    manufacturer = _text(record.get("manufacturer"))
    identity = _text(record.get("exact_identity") or record.get("mpn") or record.get("orderable_variant"))
    if not manufacturer_identity_is_sane(manufacturer) or not identity:
        return False
    if looks_like_implementation_requirement(identity):
        return False
    registry = get_manufacturer_registry()
    evidence_records = [item for item in _list(record.get("evidence_records")) if isinstance(item, Mapping)]
    if not evidence_records:
        return False
    for evidence in evidence_records:
        if _text(evidence.get("authority")).casefold() != "manufacturer":
            return False
        if not _record_matches_exact_identity(evidence, manufacturer, identity):
            return False
        if not _typed_document_provenance_valid(
            evidence,
            {
                "manufacturer": manufacturer,
                "mpn": _text(record.get("mpn") or identity),
                "orderable_variant": _text(record.get("orderable_variant")),
                "exact_part": _text(record.get("exact_product") or identity),
                "normalized_identity": deepcopy(_mapping(record.get("normalized_identity"))),
            },
        ):
            return False
        source_url = _text(evidence.get("source_url"))
        authorship = evidence.get("document_authorship_verified") is True
        domain_verified = evidence.get("verified_domain") is True and registry.is_domain_trusted(manufacturer, source_url)
        if not (authorship or domain_verified):
            return False
    return True


def _fact_surfaces(candidate: Mapping[str, Any]) -> dict[str, Any]:
    evidence = _mapping(candidate.get("evidence"))
    surfaces: dict[str, Any] = {}
    for key in (
        "supply_ranges", "current_ratings", "battery_ratings", "motor_ratings", "logic_levels", "recommended_operating_limits",
        "absolute_maximums", "mechanical_dimensions", "interfaces", "required_support",
        "reference_circuit_facts", "package_pins", "external_pads", "external_connectors",
        "external_terminal_labels", "connector_terminals", "pigtail_terminals", "module_pins",
        "pinout", "source_references", "extraction_method", "document_hash", "unresolved_fields",
        "fact_claims",
    ):
        if key in evidence and evidence.get(key) not in (None, "", [], {}):
            surfaces[key] = deepcopy(evidence.get(key))
    return surfaces


class AuthoritativeEvidenceCache:
    """Disposable exact-identity projection of durable hardware knowledge.

    Records remain keyed by exact/orderable identity for runtime compatibility.
    When a HardwareKnowledgeStore is configured, promotions write through and a
    cache miss can be reconstructed from durable facts/documents.
    """

    def __init__(
        self,
        cache_path: str | Path | None = None,
        *,
        revalidate_after_seconds: int | None = None,
        knowledge_store: Any | None = None,
    ):
        configured_path = _text(os.getenv("MAVERICK_AUTHORITATIVE_EVIDENCE_CACHE_PATH"))
        self.cache_path = Path(cache_path) if cache_path is not None else (Path(configured_path) if configured_path else DEFAULT_CACHE_PATH)
        if revalidate_after_seconds is None:
            try:
                revalidate_after_seconds = int(os.getenv("MAVERICK_AUTHORITATIVE_EVIDENCE_REVALIDATE_SECONDS", str(30 * 24 * 60 * 60)))
            except ValueError:
                revalidate_after_seconds = 30 * 24 * 60 * 60
        self.revalidate_after_seconds = max(0, int(revalidate_after_seconds))
        # A custom cache path is usually a test/temporary cache. Avoid silently
        # writing the process-global durable store in that case unless a store is
        # explicitly supplied. The default production cache always migrates to
        # durable hardware knowledge.
        if knowledge_store is not None:
            self.knowledge_store = knowledge_store
        elif cache_path is None:
            try:
                from hardware_knowledge.store import get_hardware_knowledge_store
                self.knowledge_store = get_hardware_knowledge_store()
            except Exception:
                self.knowledge_store = None
        else:
            self.knowledge_store = None
        self._records: dict[str, dict[str, Any]] = {}
        self._load()
        if self.knowledge_store is not None and self.cache_path.is_file():
            try:
                migrate = getattr(self.knowledge_store, "migrate_authoritative_cache_file", None)
                if callable(migrate):
                    migrate(self.cache_path)
            except Exception:
                # Durable migration is best-effort compatibility. It must never
                # make the existing verified-cache path unavailable.
                pass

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
        for raw in _list(payload.get("records")):
            if not isinstance(raw, Mapping):
                continue
            record = deepcopy(dict(raw))
            key = _text(record.get("cache_key"))
            if not key or not _cache_record_is_trustworthy(record):
                dropped_invalid = True
                continue
            record["schema_version"] = _SCHEMA_VERSION
            self._records[key] = record
        if dropped_invalid or int(payload.get("schema_version") or 0) != _SCHEMA_VERSION:
            self._persist()

    def _persist(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": _SCHEMA_VERSION,
            "records": sorted(
                self._records.values(),
                key=lambda item: (
                    _text(item.get("manufacturer")).casefold(),
                    _text(item.get("exact_identity")).casefold(),
                    _text(item.get("cached_at")),
                ),
            ),
        }
        temporary = self.cache_path.with_suffix(self.cache_path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.cache_path)

    def remember_verified(self, candidate: Mapping[str, Any], *, persist: bool = True) -> dict[str, Any] | None:
        manufacturer, identity = _stable_identity(candidate)
        if (
            not manufacturer
            or not identity
            or not manufacturer_identity_is_sane(manufacturer)
            or looks_like_implementation_requirement(identity)
        ):
            return None
        all_records = _manufacturer_records(candidate)
        records = [
            item for item in all_records
            if _record_matches_exact_identity(item, manufacturer, identity)
            and _typed_document_provenance_valid(item, candidate)
        ]
        if not records:
            return None
        document_hashes = _document_hashes(records)
        if not document_hashes:
            return None
        now = _utc_now()
        documentation = _mapping(candidate.get("documentation"))
        evidence = _mapping(candidate.get("evidence"))
        normalized_identity = _mapping(candidate.get("normalized_identity"))
        typed_identity = part_identity_from_legacy(candidate)
        family_relationship = _mapping(candidate.get("family_relationship") or evidence.get("family_relationship") or normalized_identity.get("family_relationship"))
        source_urls = list(dict.fromkeys(
            _text(item.get("source_url")) for item in records if _text(item.get("source_url"))
        ))
        record = {
            "schema_version": _SCHEMA_VERSION,
            "cache_key": _cache_key(manufacturer, identity, document_hashes),
            "manufacturer": manufacturer,
            "exact_identity": identity,
            # Preserve typed commercial identity semantics. Older cache rows may
            # still have only ``exact_identity``/``mpn``; migration remains
            # backward-compatible, but new rows never fabricate an MPN merely
            # because an exact product identifier exists.
            "identity_mode": typed_identity.mode.value if typed_identity is not None else _text(candidate.get("identity_mode")),
            "identity_binding_status": typed_identity.binding_status.value if typed_identity is not None else _text(candidate.get("identity_binding_status")),
            "identity_authority": typed_identity.authority.name if typed_identity is not None else _text(candidate.get("identity_authority")),
            "mpn": _text(typed_identity.mpn if typed_identity is not None else (candidate.get("mpn") or normalized_identity.get("mpn") or documentation.get("mpn"))),
            "manufacturer_product_number": _text(typed_identity.manufacturer_product_number if typed_identity is not None else candidate.get("manufacturer_product_number")),
            "ordering_code": _text(typed_identity.ordering_code if typed_identity is not None else candidate.get("ordering_code")),
            "catalog_sku": _text(typed_identity.catalog_sku if typed_identity is not None else candidate.get("catalog_sku")),
            "variant_attributes": deepcopy(typed_identity.variant_mapping if typed_identity is not None else _mapping(candidate.get("variant_attributes"))),
            "orderable_variant": _text(candidate.get("orderable_variant") or normalized_identity.get("orderable_variant") or (typed_identity.ordering_code if typed_identity is not None else "")),
            "exact_product": _text(normalized_identity.get("exact_product") or candidate.get("exact_part") or identity),
            "product_family": _text(candidate.get("product_family") or normalized_identity.get("product_family") or family_relationship.get("product_family")),
            "family_relationship": deepcopy(family_relationship),
            "package": _text(candidate.get("package")),
            "package_variant": _text(candidate.get("package_variant") or normalized_identity.get("package_variant")),
            "normalized_identity": deepcopy(normalized_identity),
            "manufacturer_product_url": _text(documentation.get("manufacturer_product_url") or candidate.get("manufacturer_product_url") or candidate.get("official_product_url")),
            "datasheet_url": _text(documentation.get("datasheet_url") or candidate.get("datasheet_url")),
            "official_source_urls": source_urls,
            "document_hashes": document_hashes,
            "evidence_records": records,
            "evidence_documents": [
                deepcopy(dict(item.get("evidence_document")))
                for item in records if isinstance(item.get("evidence_document"), Mapping)
            ],
            "evidence": _fact_surfaces(candidate),
            "ratings": deepcopy(candidate.get("ratings") if isinstance(candidate.get("ratings"), Mapping) else {}),
            "specifications": deepcopy(candidate.get("specifications") if isinstance(candidate.get("specifications"), Mapping) else {}),
            "interfaces": deepcopy(_list(candidate.get("interfaces"))),
            "interface_contract": deepcopy(candidate.get("interface_contract") if isinstance(candidate.get("interface_contract"), Mapping) else {}),
            "connector_contract": deepcopy(candidate.get("connector_contract") if isinstance(candidate.get("connector_contract"), Mapping) else {}),
            "verified_physical_terminals": deepcopy(_list(candidate.get("verified_physical_terminals"))),
            "hardware_evidence_research": deepcopy(candidate.get("hardware_evidence_research") if isinstance(candidate.get("hardware_evidence_research"), Mapping) else {}),
            "provenance": {
                "authority": "manufacturer",
                "evidence_ids": [_text(item.get("evidence_id") or item.get("id")) for item in records if _text(item.get("evidence_id") or item.get("id"))],
                "source_urls": source_urls,
                "document_hashes": document_hashes,
                "identity_bindings": [_text(item.get("identity_binding")) for item in records],
                "evidence_document_ids": [_text(item.get("evidence_document_id")) for item in records if _text(item.get("evidence_document_id"))],
                "source_attempt_ids": [_text(item.get("source_attempt_id")) for item in records if _text(item.get("source_attempt_id"))],
                "raw_storage_references": [_text(item.get("raw_storage_reference")) for item in records if _text(item.get("raw_storage_reference"))],
                "retrieval_timestamps": [_text(item.get("retrieval_timestamp")) for item in records if _text(item.get("retrieval_timestamp"))],
            },
            "cached_at": _iso(now),
            "revalidate_after": _iso(now + timedelta(seconds=self.revalidate_after_seconds)),
        }
        record = _json_safe_copy(record)
        with _LOCK:
            self._records[record["cache_key"]] = deepcopy(record)
            if persist:
                self._persist()
        if persist:
            self._persist_durable_knowledge(candidate, record)
        return deepcopy(record)

    def _persist_durable_knowledge(self, candidate: Mapping[str, Any], record: Mapping[str, Any]) -> None:
        if self.knowledge_store is None:
            return
        try:
            from hardware_knowledge.store import persist_legacy_authoritative_candidate
            persist_legacy_authoritative_candidate(self.knowledge_store, candidate, snapshot=record)
        except Exception:
            # Cache promotion remains compatible while durable storage rolls out.
            # Failure here never weakens proof or mutates the selected identity.
            return

    def _durable_lookup(self, candidate: Mapping[str, Any], documentation: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
        if self.knowledge_store is None:
            return None
        try:
            identity = part_identity_from_legacy({**dict(candidate), "documentation": _mapping(documentation) or _mapping(candidate.get("documentation"))})
        except Exception:
            identity = None
        if identity is None:
            return None
        try:
            snapshot = self.knowledge_store.legacy_snapshot_for_identity(identity)
            if snapshot:
                item = deepcopy(dict(snapshot))
                item["stale"] = False
                return item
            # Tolerate authority/binding differences in the working candidate by
            # resolving the same exact commercial expression through aliases.
            query = identity.exact_identifier or identity.product_family
            matches = self.knowledge_store.find_candidate_identities(
                query, manufacturer=identity.canonical_manufacturer or identity.manufacturer, limit=10
            )
            for stored_identity in matches:
                if _token(stored_identity.exact_identifier or stored_identity.product_family) != _token(query):
                    continue
                snapshot = self.knowledge_store.legacy_snapshot_for_identity(stored_identity)
                if snapshot:
                    item = deepcopy(dict(snapshot))
                    item["stale"] = False
                    return item
        except Exception:
            return None
        return None

    def lookup_exact(
        self,
        candidate: Mapping[str, Any],
        documentation: Mapping[str, Any] | None = None,
        *,
        include_stale: bool = True,
    ) -> dict[str, Any] | None:
        manufacturer, identity = _stable_identity(candidate, documentation)
        aliases = _exact_identity_aliases(candidate, documentation)
        if not manufacturer or not identity or not aliases:
            return None
        matches: list[dict[str, Any]] = []
        now = _utc_now()
        with _LOCK:
            records = list(self._records.values())
        for raw in records:
            if _token(raw.get("manufacturer")) != _token(manufacturer):
                continue
            if not aliases.intersection(_cached_exact_identity_aliases(raw)):
                continue
            # Re-check exact identity on every contained EvidenceRecord.  This
            # protects against old/corrupt cache entries and sibling-family bleed.
            evidence_records = [item for item in _list(raw.get("evidence_records")) if isinstance(item, Mapping)]
            cached_identity = _text(raw.get("exact_identity") or raw.get("mpn") or identity)
            if not evidence_records or not all(_record_matches_exact_identity(item, manufacturer, cached_identity) for item in evidence_records):
                continue
            revalidate_after = _parse_time(raw.get("revalidate_after"))
            stale = bool(revalidate_after and now >= revalidate_after)
            if stale and not include_stale:
                continue
            item = deepcopy(raw)
            item["stale"] = stale
            matches.append(item)
        if not matches:
            return self._durable_lookup(candidate, documentation)
        matches.sort(key=lambda item: _parse_time(item.get("cached_at")) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        return matches[0]

    def augment_verified_facts(self, candidate: Mapping[str, Any], *, persist: bool = True) -> dict[str, Any] | None:
        """Add later verified engineering facts without renewing source freshness.

        Terminal hydration happens after source retrieval/promotion.  Updating those
        facts must not make an old source look freshly revalidated, so existing
        ``cached_at``/``revalidate_after`` values are preserved.  A missing cache
        entry may still be created from an already-authoritative EvidenceRecord.
        """
        manufacturer, identity = _stable_identity(candidate)
        if not manufacturer or not identity:
            return None
        records = [
            item for item in _manufacturer_records(candidate)
            if _record_matches_exact_identity(item, manufacturer, identity)
            and _typed_document_provenance_valid(item, candidate)
        ]
        if not records:
            return None
        current_hashes = sorted(_document_hashes(records))
        existing = self.lookup_exact(candidate, include_stale=True)
        if existing is None or sorted(_list(existing.get("document_hashes"))) != current_hashes:
            return self.remember_verified(candidate, persist=persist)

        updated = deepcopy(existing)
        updated.pop("stale", None)
        fact_surfaces = _fact_surfaces(candidate)
        cached_evidence = _mapping(updated.get("evidence"))
        for key, value in fact_surfaces.items():
            if value not in (None, "", [], {}):
                cached_evidence[key] = deepcopy(value)
        updated["evidence"] = cached_evidence
        for key in (
            "ratings", "specifications", "interfaces", "interface_contract",
            "connector_contract", "verified_physical_terminals",
        ):
            value = candidate.get(key)
            if value not in (None, "", [], {}):
                updated[key] = deepcopy(value)
        updated["fact_augmented_at"] = _iso(_utc_now())
        updated = _json_safe_copy(updated)
        with _LOCK:
            self._records[_text(updated.get("cache_key"))] = deepcopy(updated)
            if persist:
                self._persist()
        if persist:
            self._persist_durable_knowledge(candidate, updated)
        return deepcopy(updated)

    def apply_to_candidate(self, candidate: Mapping[str, Any], cached: Mapping[str, Any]) -> dict[str, Any]:
        """Merge a previously authoritative exact-identity snapshot into working state."""
        result = deepcopy(dict(candidate))
        documentation = _mapping(result.get("documentation"))
        if _text(cached.get("manufacturer_product_url")):
            documentation["manufacturer_product_url"] = _text(cached.get("manufacturer_product_url"))
        if _text(cached.get("datasheet_url")):
            documentation["datasheet_url"] = _text(cached.get("datasheet_url"))
        documentation["manufacturer"] = _text(documentation.get("manufacturer") or cached.get("manufacturer"))
        cached_mode = _text(cached.get("identity_mode")).upper()
        if cached_mode == "EXACT_MPN":
            documentation["mpn"] = _text(documentation.get("mpn") or cached.get("mpn") or cached.get("exact_identity"))
        elif cached_mode == "MANUFACTURER_PRODUCT_NUMBER":
            product_number = _text(cached.get("manufacturer_product_number") or cached.get("exact_identity"))
            if product_number:
                documentation["manufacturer_product_number"] = _text(documentation.get("manufacturer_product_number") or product_number)
                result["manufacturer_product_number"] = _text(result.get("manufacturer_product_number") or product_number)
                result["product_code"] = _text(result.get("product_code") or product_number)
        elif not cached_mode:
            # Legacy cache rows predate typed identity modes. Preserve their old
            # compatibility behavior without applying it to new typed records.
            documentation["mpn"] = _text(documentation.get("mpn") or cached.get("mpn") or cached.get("exact_identity"))
        result["documentation"] = documentation

        existing_evidence = _mapping(result.get("evidence"))
        cached_evidence = _mapping(cached.get("evidence"))
        merged_evidence = deepcopy(existing_evidence)
        for key, value in cached_evidence.items():
            if isinstance(value, Mapping):
                merged_evidence[key] = {**deepcopy(dict(value)), **deepcopy(_mapping(merged_evidence.get(key)))}
            elif isinstance(value, list):
                combined = deepcopy(value)
                for item in _list(merged_evidence.get(key)):
                    if item not in combined:
                        combined.append(deepcopy(item))
                merged_evidence[key] = combined
            elif merged_evidence.get(key) in (None, "", [], {}):
                merged_evidence[key] = deepcopy(value)
        current_records = [deepcopy(dict(item)) for item in _list(merged_evidence.get("evidence_records")) if isinstance(item, Mapping)]
        for item in _list(cached.get("evidence_records")):
            if not isinstance(item, Mapping):
                continue
            evidence_id = _text(item.get("evidence_id") or item.get("id"))
            if evidence_id and not any(_text(existing.get("evidence_id") or existing.get("id")) == evidence_id for existing in current_records):
                current_records.append(deepcopy(dict(item)))
        merged_evidence["evidence_records"] = current_records
        if isinstance(cached.get("normalized_identity"), Mapping) and cached.get("normalized_identity"):
            merged_evidence["normalized_identity"] = deepcopy(dict(cached.get("normalized_identity") or {}))
        if isinstance(cached.get("family_relationship"), Mapping) and cached.get("family_relationship"):
            merged_evidence["family_relationship"] = deepcopy(dict(cached.get("family_relationship") or {}))
        result["evidence"] = merged_evidence
        result["evidence_records"] = deepcopy(current_records)
        result["evidence_documents"] = [
            deepcopy(dict(item.get("evidence_document")))
            for item in current_records if isinstance(item.get("evidence_document"), Mapping)
        ]

        for key in (
            "normalized_identity", "family_relationship", "ratings", "specifications", "interfaces",
            "interface_contract", "connector_contract", "verified_physical_terminals",
            "hardware_evidence_research",
        ):
            cached_value = cached.get(key)
            if result.get(key) in (None, "", [], {}) and cached_value not in (None, "", [], {}):
                result[key] = deepcopy(cached_value)
        for key in ("product_family", "package", "package_variant", "orderable_variant", "manufacturer_product_number", "ordering_code", "catalog_sku"):
            if not _text(result.get(key)) and _text(cached.get(key)):
                result[key] = _text(cached.get(key))
        evidence_ids = [_text(item) for item in _list(result.get("evidence_ids")) if _text(item)]
        evidence_ids.extend(
            _text(item.get("evidence_id") or item.get("id"))
            for item in current_records
            if _text(item.get("evidence_id") or item.get("id"))
        )
        result["evidence_ids"] = list(dict.fromkeys(evidence_ids))
        if not isinstance(result.get("hardware_evidence_research"), Mapping) or not result.get("hardware_evidence_research"):
            result["hardware_evidence_research"] = {
                "source": "maverick_authoritative_evidence_cache",
                "cache_hit": True,
                "manufacturer_product_url": _text(cached.get("manufacturer_product_url")),
                "datasheet_url": _text(cached.get("datasheet_url")),
            }
        source_candidates = [deepcopy(dict(item)) for item in _list(result.get("official_source_candidates")) if isinstance(item, Mapping)]
        seen_sources = {_text(item.get("source_url")) for item in source_candidates if _text(item.get("source_url"))}
        for url in _list(cached.get("official_source_urls")):
            url = _text(url)
            if not url or url in seen_sources:
                continue
            source_candidates.append({
                "source_url": url,
                "source_type": "pdf" if url.casefold().split("?", 1)[0].endswith(".pdf") else "html",
                "authority": "manufacturer_source_candidate",
                "domain_trusted": True,
                "fetch_status": "fetched",
                "content_hash": _text((_list(cached.get("document_hashes")) or [""])[0]),
                "identity_binding": "cached_exact_identity",
            })
            seen_sources.add(url)
        result["official_source_candidates"] = source_candidates

        result["authoritative_evidence_cache"] = {
            "cache_hit": True,
            "cache_key": _text(cached.get("cache_key")),
            "stale": cached.get("stale") is True,
            "cached_at": _text(cached.get("cached_at")),
            "revalidate_after": _text(cached.get("revalidate_after")),
            "document_hashes": deepcopy(_list(cached.get("document_hashes"))),
        }
        return result


def get_authoritative_evidence_cache() -> AuthoritativeEvidenceCache:
    global _DEFAULT_CACHE
    if _DEFAULT_CACHE is None:
        _DEFAULT_CACHE = AuthoritativeEvidenceCache()
    return _DEFAULT_CACHE


def reset_authoritative_evidence_cache_for_tests() -> None:
    global _DEFAULT_CACHE
    _DEFAULT_CACHE = None


__all__ = [
    "AuthoritativeEvidenceCache",
    "get_authoritative_evidence_cache",
    "reset_authoritative_evidence_cache_for_tests",
]
