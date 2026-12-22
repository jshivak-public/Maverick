"""Durable discovery-only cache for manufacturer source URLs.

An OfficialSourceCandidate is *not* electrical evidence. It records that Maverick
previously discovered a URL on a manufacturer-authoritative domain for an exact
selected identity. Fetch/hash/identity-binding gates remain mandatory before an
EvidenceRecord can contribute proof. Keeping this state separately prevents a
transient fetch failure from forcing expensive FIND_OFFICIAL_DOCUMENT work again.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
from typing import Any, Mapping

from hardware_knowledge.adapters import part_identity_from_legacy
from hardware_knowledge.source_resolver import SourceResolver
from hardware_knowledge.sources import normalize_source_url, source_from_legacy

DEFAULT_CACHE_PATH = Path(__file__).resolve().parent.parent / ".maverick_cache" / "official_source_candidates" / "index.json"
_SCHEMA_VERSION = 1
_LOCK = threading.RLock()
_DEFAULT_CACHE = None


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _text(value).casefold())


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _identity_aliases(candidate: Mapping[str, Any]) -> set[str]:
    documentation = _mapping(candidate.get("documentation"))
    normalized = _mapping(candidate.get("normalized_identity"))
    values = (
        candidate.get("mpn"), normalized.get("mpn"), documentation.get("mpn"),
        candidate.get("orderable_variant"), normalized.get("orderable_variant"),
        candidate.get("product_code"), normalized.get("exact_product"),
        candidate.get("exact_part"), candidate.get("model"), candidate.get("name"),
    )
    return {_token(value) for value in values if _token(value)}


def _manufacturer(candidate: Mapping[str, Any]) -> str:
    documentation = _mapping(candidate.get("documentation"))
    normalized = _mapping(candidate.get("normalized_identity"))
    return _text(candidate.get("manufacturer") or documentation.get("manufacturer") or normalized.get("manufacturer"))


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class OfficialSourceCandidateCache:
    def __init__(self, cache_path: str | Path | None = None) -> None:
        configured = _text(os.getenv("MAVERICK_OFFICIAL_SOURCE_CANDIDATE_CACHE_PATH"))
        self.cache_path = Path(cache_path) if cache_path is not None else (Path(configured) if configured else DEFAULT_CACHE_PATH)
        self._records: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.cache_path.is_file():
            return
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(payload, Mapping):
            return
        self._records = [deepcopy(dict(item)) for item in payload.get("records", []) if isinstance(item, Mapping)]

    def _persist(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": _SCHEMA_VERSION, "records": self._records[-2048:]}
        temporary = self.cache_path.with_suffix(self.cache_path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.cache_path)

    def remember(
        self,
        candidate: Mapping[str, Any],
        *,
        source_url: str,
        source_type: str = "",
        domain_trusted: bool = False,
        discovery_stage: str = "FIND_OFFICIAL_DOCUMENT",
        fetch_status: str = "not_fetched",
        content_hash: str = "",
        identity_binding: str = "",
        failure: str = "",
        discovery_method: str = "",
        persist: bool = True,
    ) -> dict[str, Any] | None:
        manufacturer = _manufacturer(candidate)
        aliases = sorted(_identity_aliases(candidate))
        url = _text(source_url)
        if not manufacturer or not aliases or not url or not domain_trusted:
            return None
        now = _utc_now()
        record = {
            "manufacturer": manufacturer,
            "identity_aliases": aliases,
            "source_url": url,
            "source_type": _text(source_type) or ("pdf" if url.casefold().split("?", 1)[0].endswith(".pdf") else "html"),
            "authority": "manufacturer_source_candidate",
            "domain_trusted": True,
            "discovery_stage": _text(discovery_stage) or "FIND_OFFICIAL_DOCUMENT",
            "original_discovery_method": _text(discovery_method) or _text(discovery_stage) or "FIND_OFFICIAL_DOCUMENT",
            "fetch_status": _text(fetch_status) or "not_fetched",
            "content_hash": _text(content_hash),
            "identity_binding": _text(identity_binding),
            "failure": _text(failure)[:240],
            "updated_at": now,
        }
        key = (_token(manufacturer), tuple(aliases), url)
        with _LOCK:
            replaced = False
            for index, prior in enumerate(self._records):
                prior_key = (_token(prior.get("manufacturer")), tuple(sorted(prior.get("identity_aliases") or [])), _text(prior.get("source_url")))
                if prior_key == key:
                    merged = deepcopy(prior)
                    for field, value in record.items():
                        if value not in (None, "", [], {}):
                            merged[field] = deepcopy(value)
                    self._records[index] = merged
                    record = merged
                    replaced = True
                    break
            if not replaced:
                self._records.append(record)
            if persist:
                self._persist()
        return deepcopy(record)

    def lookup_exact(self, candidate: Mapping[str, Any]) -> list[dict[str, Any]]:
        manufacturer = _manufacturer(candidate)
        aliases = _identity_aliases(candidate)
        if not manufacturer or not aliases:
            return []
        matches: list[dict[str, Any]] = []
        with _LOCK:
            records = deepcopy(self._records)
        for record in records:
            if _token(record.get("manufacturer")) != _token(manufacturer):
                continue
            record_aliases = {_token(item) for item in (record.get("identity_aliases") or []) if _token(item)}
            if not aliases.intersection(record_aliases):
                continue
            if record.get("domain_trusted") is not True or not _text(record.get("source_url")):
                continue
            hydrated = deepcopy(record)
            # Cached discovery is useful state, not a permanent ranking claim.
            # SourceResolver will re-rank it against any freshly discovered URL.
            hydrated["discovery_method"] = "cache_rehydration"
            matches.append(hydrated)
        matches.sort(key=lambda item: _text(item.get("updated_at")), reverse=True)
        return matches

    def apply_to_candidate(self, candidate: Mapping[str, Any]) -> dict[str, Any]:
        result = deepcopy(dict(candidate))
        existing = [deepcopy(dict(item)) for item in (result.get("official_source_candidates") or []) if isinstance(item, Mapping)]
        by_url: dict[str, dict[str, Any]] = {
            _text(item.get("source_url")): item
            for item in existing
            if _text(item.get("source_url"))
        }
        fetch_rank = {"": 0, "not_fetched": 1, "fetch_failed": 2, "fetched": 3}
        binding_rank = {"": 0, "product_family_variant": 1, "exact_product": 2}
        for cached in self.lookup_exact(candidate):
            url = _text(cached.get("source_url"))
            if not url:
                continue
            prior = deepcopy(by_url.get(url) or {})
            if not prior:
                by_url[url] = deepcopy(cached)
                continue

            # Same-URL source candidates represent one monotonic discovery state.
            # v9 previously appended only unseen URLs, so a candidate carrying
            # ``not_fetched`` masked the durable cache's later ``fetched+hash``
            # record forever. FETCH_DOCUMENT then appeared to make no progress and
            # was scheduled repeatedly. Merge the cached state instead, preserving
            # whichever side owns the stronger fetch/binding proof.
            merged = deepcopy(prior)
            for field, value in cached.items():
                if value not in (None, "", [], {}):
                    merged[field] = deepcopy(value)

            # A cache lookup must not rewrite fresh discovery provenance/type for
            # the same URL. It may strengthen fetch/binding state below, but source
            # authority/ranking semantics remain owned by the fresh record.
            for field in (
                "discovery_method", "source_ranking", "expected_claims",
                "source_identity_scope", "source_type", "authority",
                "source_provider", "manufacturer_trust_basis",
            ):
                if prior.get(field) not in (None, "", [], {}):
                    merged[field] = deepcopy(prior.get(field))

            prior_fetch = _text(prior.get("fetch_status")).casefold()
            cached_fetch = _text(cached.get("fetch_status")).casefold()
            if fetch_rank.get(prior_fetch, 0) > fetch_rank.get(cached_fetch, 0):
                merged["fetch_status"] = prior_fetch
                if _text(prior.get("content_hash")):
                    merged["content_hash"] = _text(prior.get("content_hash"))
            elif cached_fetch == "fetched" and _text(cached.get("content_hash")):
                merged["content_hash"] = _text(cached.get("content_hash"))

            prior_binding = _text(prior.get("identity_binding")).casefold()
            cached_binding = _text(cached.get("identity_binding")).casefold()
            if binding_rank.get(prior_binding, 0) > binding_rank.get(cached_binding, 0):
                merged["identity_binding"] = prior_binding

            # A successful later fetch should not keep an obsolete fetch failure as
            # the active diagnostic for this URL.
            if _text(merged.get("fetch_status")).casefold() == "fetched":
                merged["failure"] = ""
            by_url[url] = merged

        # Preserve all compatibility metadata but derive URL order from the typed
        # source resolver. Updated-at/cache order must never be scheduling truth.
        ordered: list[dict[str, Any]] = []
        identity = part_identity_from_legacy(result)
        manufacturer = _manufacturer(result)
        typed = []
        canonical_by_url: dict[str, dict[str, Any]] = {}
        for url, item in by_url.items():
            canonical = normalize_source_url(url)
            if not canonical:
                continue
            canonical_by_url[canonical] = deepcopy(item)
            source = source_from_legacy(item, identity=identity, default_manufacturer=manufacturer)
            if source is not None:
                typed.append(source)
        if identity is not None and typed:
            ranked = SourceResolver().resolve(identity, seed_sources=typed)
            emitted: set[str] = set()
            for source in ranked:
                canonical = normalize_source_url(source.url)
                if canonical in canonical_by_url and canonical not in emitted:
                    ordered.append(deepcopy(canonical_by_url[canonical]))
                    emitted.add(canonical)
            for canonical, item in canonical_by_url.items():
                if canonical not in emitted:
                    ordered.append(deepcopy(item))
        else:
            ordered = [deepcopy(item) for item in by_url.values()]
        result["official_source_candidates"] = ordered
        return result


def get_official_source_candidate_cache() -> OfficialSourceCandidateCache:
    global _DEFAULT_CACHE
    if _DEFAULT_CACHE is None:
        _DEFAULT_CACHE = OfficialSourceCandidateCache()
    return _DEFAULT_CACHE


def reset_official_source_candidate_cache_for_tests() -> None:
    global _DEFAULT_CACHE
    _DEFAULT_CACHE = None


__all__ = [
    "OfficialSourceCandidateCache",
    "get_official_source_candidate_cache",
    "reset_official_source_candidate_cache_for_tests",
]
