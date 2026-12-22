"""Pre-wiring adapter to Maverick's existing schematic evidence providers.

Imports are intentionally lazy: electrical-realization unit tests and pure
normalization code do not require Flask or network/provider dependencies. In a
running backend, the adapter reuses schematic_evidence distributor, official
manufacturer, document cache, PDF parser, and evidence normalization.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import re
import time
from typing import Any, Callable, Mapping, Sequence

from hardware_knowledge.adapters import part_identity_from_legacy
from hardware_knowledge.models import SourceAttemptStatus, SourceAuthority
from hardware_knowledge.source_resolver import SourceResolver
from hardware_knowledge.sources import (
    EvidenceSourceType,
    canonical_attempt_status,
    next_source_for_fetch,
    normalize_source_url,
    source_from_legacy,
    source_to_legacy,
)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _stable_evidence_id(*parts: Any) -> str:
    payload = "|".join(_text(part) for part in parts if _text(part))
    return f"part_evidence_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]}" if payload else ""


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


def _manufacturer_evidence_records(candidate: Mapping[str, Any]) -> list[dict[str, Any]]:
    evidence = _mapping(candidate.get("evidence"))
    records: list[dict[str, Any]] = []
    for raw in [*_list(candidate.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(raw, Mapping):
            continue
        if _text(raw.get("authority")).casefold() != "manufacturer":
            continue
        records.append(deepcopy(dict(raw)))
    return records


_DOCUMENT_RECOVERABLE_PROOF_GAPS = {
    "datasheet_or_official_documentation",
    "official_manufacturer_documentation",
    "evidence",
    "verified_electrical_interface",
    "verified_ratings",
    "hard_constraints",
}


def _manufacturer_evidence_satisfies_current_need(candidate: Mapping[str, Any]) -> bool:
    """Return True only when existing manufacturer evidence closes source-backed proof gaps.

    A durable EvidenceRecord can be authoritative yet intentionally sparse.  Treating
    the mere existence of such a record as terminal success prevented alternate
    first-party/mirror recovery after a blocked storefront, leaving external devices
    stuck with missing ratings/interface facts.  Only source-backed proof gaps matter
    here; unrelated package/terminal/support work should not trigger extra web fetches.
    """
    if not _manufacturer_evidence_records(candidate):
        return False
    try:
        from electrical_design.implementation_proof import build_implementation_proof
        proof = build_implementation_proof(candidate)
    except Exception:
        # Preserve the safe historical behavior if proof evaluation is unavailable.
        return bool(_known_bound_document(candidate))
    missing = {_text(item) for item in _list(proof.get("missing")) if _text(item)}
    return not bool(missing.intersection(_DOCUMENT_RECOVERABLE_PROOF_GAPS))


def _known_fetched_document(candidate: Mapping[str, Any]) -> bool:
    evidence = _mapping(candidate.get("evidence"))
    if _text(evidence.get("document_hash") or candidate.get("evidence_revision")):
        return True
    if any(_text(item.get("content_hash") or item.get("document_hash")) for item in _manufacturer_evidence_records(candidate)):
        return True
    return any(
        isinstance(item, Mapping)
        and item.get("domain_trusted") is True
        and _text(item.get("fetch_status")).casefold() == "fetched"
        and _text(item.get("content_hash"))
        for item in _list(candidate.get("official_source_candidates"))
    )


def _fetched_source_fingerprints(candidate: Mapping[str, Any]) -> set[tuple[str, str]]:
    """Return durable trusted fetched-source fingerprints for one candidate.

    This intentionally ignores the mere existence of an old EvidenceRecord when
    deciding whether a *new* FETCH/recovery action succeeded.  Live runs can carry
    a sparse manufacturer record from an earlier pass while the current proof still
    needs a different document for ratings/interface facts.
    """
    values: set[tuple[str, str]] = set()
    for item in _list(candidate.get("official_source_candidates")):
        if not isinstance(item, Mapping) or item.get("domain_trusted") is not True:
            continue
        if _text(item.get("fetch_status")).casefold() != "fetched":
            continue
        url = _text(item.get("source_url"))
        digest = _text(item.get("content_hash") or item.get("document_hash"))
        if url and digest:
            values.add((url, digest))
    for record in _manufacturer_evidence_records(candidate):
        url = _text(record.get("source_url"))
        digest = _text(record.get("content_hash") or record.get("document_hash"))
        if url and digest:
            values.add((url, digest))
    return values


def _fetch_action_made_progress(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """A recovery FETCH succeeds only when it acquired *new* trusted bytes.

    Proof completeness is intentionally not a substitute here: a candidate can
    already carry an old sparse/bound EvidenceRecord while the current FETCH node
    is trying to acquire a different document.
    """
    return bool(_fetched_source_fingerprints(after) - _fetched_source_fingerprints(before))


def _known_bound_document(candidate: Mapping[str, Any]) -> bool:
    # A document hash proves FETCH_DOCUMENT, not BIND_DOCUMENT_IDENTITY.  v10
    # treated any hash/evidence_revision as already bound, which allowed EXTRACT_*
    # to skip the binding prerequisite and made the explicit BIND node a no-op.
    return any(
        _text(item.get("content_hash") or item.get("document_hash"))
        and _text(item.get("identity_binding")) in {"exact_product", "product_family_variant"}
        and _text(item.get("authority")).casefold() == "manufacturer"
        for item in _manufacturer_evidence_records(candidate)
    )


def _rehydrate_official_sources(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Rehydrate and rank source candidates without using one active URL as truth.

    Durable EvidenceRecords remain the evidence authority boundary. Source URLs
    are discovery/scheduling state only, and every URL keeps its own attempt
    status. Compatibility ``datasheet_url``/``manufacturer_product_url`` fields
    are rebuilt from the ranked collection after merge.
    """
    result = deepcopy(dict(candidate))
    try:
        from electrical_design.authoritative_evidence_cache import get_authoritative_evidence_cache
        authoritative_cache = get_authoritative_evidence_cache()
        cached = authoritative_cache.lookup_exact(result, include_stale=True)
        if cached:
            result = authoritative_cache.apply_to_candidate(result, cached)
    except Exception:
        pass
    try:
        from electrical_design.official_source_candidate_cache import get_official_source_candidate_cache
        result = get_official_source_candidate_cache().apply_to_candidate(result)
    except Exception:
        pass

    documentation = _mapping(result.get("documentation"))
    manufacturer = _text(result.get("manufacturer") or documentation.get("manufacturer"))
    identity = part_identity_from_legacy({**result, "documentation": documentation})
    raw_candidates: list[dict[str, Any]] = [
        deepcopy(dict(item))
        for item in _list(result.get("official_source_candidates"))
        if isinstance(item, Mapping)
    ]

    # Promoted records contribute durable source-attempt success, but the content
    # hash/binding stays in EvidenceRecord state rather than being treated as a
    # property of source discovery.
    for record in _manufacturer_evidence_records(result):
        url = _text(record.get("source_url"))
        if not url:
            continue
        raw_candidates.append({
            "source_url": url,
            "source_type": "manufacturer_datasheet" if url.casefold().split("?", 1)[0].endswith(".pdf") else "manufacturer_product_page",
            "authority": "manufacturer",
            "manufacturer": manufacturer or _text(record.get("manufacturer")),
            "domain_trusted": True,
            "source_status": "PARSED",
            "fetch_status": "fetched",
            "content_hash": _text(record.get("content_hash") or record.get("document_hash")),
            "identity_binding": _text(record.get("identity_binding")),
            "discovery_method": "legacy_pointer",
        })

    research = _mapping(result.get("hardware_evidence_research"))
    for item in _list(research.get("sources")):
        if isinstance(item, Mapping):
            raw_candidates.append(deepcopy(dict(item)))

    # Compatibility with pre-source-resolver research payloads. Search hits are
    # not automatically manufacturer authority; trust is recomputed from the
    # manufacturer registry before they enter the official scheduling collection.
    try:
        from electrical_design.manufacturer_registry import get_manufacturer_registry
        registry = get_manufacturer_registry()
    except Exception:
        registry = None
    for hit in _list(research.get("hits")):
        if not isinstance(hit, Mapping):
            continue
        url = _text(hit.get("url"))
        if not url:
            continue
        trusted = bool(registry and manufacturer and registry.is_domain_trusted(manufacturer, url))
        raw_candidates.append({
            "source_url": url,
            "source_type": "manufacturer_datasheet" if url.casefold().split("?", 1)[0].endswith(".pdf") else ("manufacturer_product_page" if trusted else "other_web_source"),
            "authority": "manufacturer" if trusted else "third_party",
            "manufacturer": manufacturer,
            "domain_trusted": trusted,
            "discovery_method": _text(hit.get("discovery_kind") or "general_web_search"),
            "source_provider": _text(hit.get("provider")),
            "fetch_status": "not_fetched",
            "title": _text(hit.get("title")),
        })

    # Legacy active pointers are admitted as source candidates rather than being
    # allowed to steer scheduling directly.
    for key, source_type in (
        ("datasheet_url", "manufacturer_datasheet"),
        ("manufacturer_product_url", "manufacturer_product_page"),
        ("official_product_url", "manufacturer_product_page"),
    ):
        url = _text(documentation.get(key) or result.get(key))
        if not url:
            continue
        trusted = bool(
            result.get("manufacturer_domain_trusted") is True
            or (registry and manufacturer and registry.is_domain_trusted(manufacturer, url))
        )
        raw_candidates.append({
            "source_url": url,
            "source_type": source_type,
            "authority": "manufacturer" if trusted else "third_party",
            "manufacturer": manufacturer,
            "domain_trusted": trusted,
            "discovery_method": "legacy_pointer",
            "fetch_status": "not_fetched",
        })

    # Preserve compatibility-only fetch metadata by URL while the typed resolver
    # owns authority/type/ranking/status merge semantics.
    legacy_metadata: dict[str, dict[str, Any]] = {}
    for item in raw_candidates:
        url = normalize_source_url(item.get("source_url") or item.get("url"))
        if not url:
            continue
        prior = legacy_metadata.get(url, {})
        merged = deepcopy(prior)
        for key, value in item.items():
            if value not in (None, "", [], {}):
                merged[key] = deepcopy(value)
        # Successful durable content/binding can never be erased by a later stale
        # cache rehydration row for the same URL.
        if _text(prior.get("content_hash")) and not _text(merged.get("content_hash")):
            merged["content_hash"] = _text(prior.get("content_hash"))
        if _text(prior.get("identity_binding")) and not _text(merged.get("identity_binding")):
            merged["identity_binding"] = _text(prior.get("identity_binding"))
        legacy_metadata[url] = merged

    typed_sources = []
    for item in raw_candidates:
        source = source_from_legacy(item, identity=identity, default_manufacturer=manufacturer)
        if source is not None:
            typed_sources.append(source)
    if identity is not None:
        ranked_sources = SourceResolver().resolve(identity, seed_sources=typed_sources)
    else:
        # Identity-less records are retained for compatibility but cannot enter
        # the typed resolver because source resolution is explicitly identity-led.
        ranked_sources = typed_sources

    excluded_urls = {
        normalize_source_url(item)
        for item in _list(result.get("proof_task_excluded_source_urls"))
        if normalize_source_url(item)
    }
    projected: list[dict[str, Any]] = []
    for source in ranked_sources:
        # A proof-task exclusion is a lane-local scheduling instruction. Keep the
        # failed URL in durable cache/diagnostics, but do not re-project it into
        # this invocation's compatibility source list where old callers may treat
        # mere presence as eligibility. Other independent sources remain intact.
        if normalize_source_url(source.url) in excluded_urls:
            continue
        item = source_to_legacy(source)
        metadata = legacy_metadata.get(normalize_source_url(source.url), {})
        for key in ("content_hash", "document_hash", "identity_binding", "updated_at", "discovery_stage"):
            if metadata.get(key) not in (None, "", [], {}):
                item[key] = deepcopy(metadata.get(key))
        projected.append(item)
    result["official_source_candidates"] = projected

    viable = [
        source for source in ranked_sources
        if normalize_source_url(source.url) not in excluded_urls
        and source.authority is SourceAuthority.MANUFACTURER
        and canonical_attempt_status(source.status) not in {
            SourceAttemptStatus.IDENTITY_MISMATCH,
            SourceAttemptStatus.FORBIDDEN,
            SourceAttemptStatus.NOT_FOUND,
            SourceAttemptStatus.EXHAUSTED,
        }
    ]
    datasheet_types = {
        EvidenceSourceType.MANUFACTURER_DATASHEET.value,
        EvidenceSourceType.MANUFACTURER_ORDERING_TABLE.value,
        EvidenceSourceType.MANUFACTURER_REFERENCE_MANUAL.value,
    }
    best_datasheet = next((source.url for source in viable if source.source_type in datasheet_types), "")
    best_product = next((source.url for source in viable if source.source_type not in datasheet_types), "")

    # These are migration projections only. They are rebuilt every time so an old
    # mutable pointer can never outrank the typed source collection by accident.
    documentation["datasheet_url"] = best_datasheet
    documentation["manufacturer_product_url"] = best_product
    result["datasheet_url"] = best_datasheet
    result["manufacturer_product_url"] = best_product
    result["official_product_url"] = best_product
    result["documentation"] = documentation
    return result


def rehydrate_durable_evidence(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Restore durable exact-identity evidence/source state before proof scheduling.

    Scheduling must see the same monotonic facts that the evidence executor sees;
    otherwise a fetched/hash-cached document can be incorrectly scheduled for
    FETCH_DOCUMENT again instead of BIND_DOCUMENT_IDENTITY.
    """
    return _rehydrate_official_sources(candidate)


_PERMANENT_FETCH_FAILURES = {
    "FETCH_FORBIDDEN", "FETCH_NOT_FOUND", "IDENTITY_BINDING_FAILED",
    "INVALID_URL", "UNTRUSTED_DOMAIN", "PROVIDER_EXHAUSTED",
}


def _typed_schedulable_sources(candidate: Mapping[str, Any]):
    identity = part_identity_from_legacy(candidate)
    documentation = _mapping(candidate.get("documentation"))
    manufacturer = _text(candidate.get("manufacturer") or documentation.get("manufacturer"))
    typed = []
    for raw in _list(candidate.get("official_source_candidates")):
        if not isinstance(raw, Mapping):
            continue
        source = source_from_legacy(raw, identity=identity, default_manufacturer=manufacturer)
        if source is not None:
            typed.append(source)
    if identity is not None:
        typed = SourceResolver().resolve(identity, seed_sources=typed)
    mirror_lane = candidate.get("proof_task_authorized_mirror_only") is True
    if mirror_lane:
        allowed = {
            SourceAuthority.MANUFACTURER,
            SourceAuthority.AUTHORIZED_DISTRIBUTOR,
            SourceAuthority.TRUSTED_CATALOG,
            SourceAuthority.APPROVED_REFERENCE,
        }
        return [source for source in typed if source.authority in allowed]
    return [
        source for source in typed
        if source.authority is SourceAuthority.MANUFACTURER and source.authority_verified
    ]


def _fetch_source_priority(source: Mapping[str, Any]) -> tuple[int, str]:
    """Compatibility view of the typed per-source scheduler."""
    typed = source_from_legacy(source)
    url = _text(source.get("source_url"))
    if typed is None:
        return (99, url)
    status = canonical_attempt_status(typed.status)
    if status is SourceAttemptStatus.UNTRIED:
        return (0, typed.url)
    if status is SourceAttemptStatus.TIMEOUT:
        return (1, typed.url)
    return (99, typed.url)


def _next_fetch_source(candidate: Mapping[str, Any]) -> str:
    """Return one eligible URL; an A-source failure never suppresses untried B."""
    sources = _typed_schedulable_sources(candidate)
    excluded = [
        _text(item) for item in _list(candidate.get("proof_task_excluded_source_urls")) if _text(item)
    ]
    selected = next_source_for_fetch(sources, excluded_urls=excluded)
    return selected.url if selected is not None else ""


def _has_untried_official_source(candidate: Mapping[str, Any]) -> bool:
    """Return True only when at least one trusted source has never been attempted."""
    excluded = {
        normalize_source_url(item)
        for item in _list(candidate.get("proof_task_excluded_source_urls"))
        if normalize_source_url(item)
    }
    return any(
        normalize_source_url(source.url) not in excluded
        and canonical_attempt_status(source.status) is SourceAttemptStatus.UNTRIED
        for source in _typed_schedulable_sources(candidate)
    )


_ALTERNATE_SOURCE_FAILURES = {
    "FETCH_TIMEOUT", "FETCH_FORBIDDEN", "FETCH_NOT_FOUND", "PROVIDER_EXHAUSTED",
    "IDENTITY_BINDING_FAILED", "EVIDENCE_RECORD_REJECTED", "DOCUMENT_PARSE_FAILED",
}


def _failed_or_exhausted_source_urls(candidate: Mapping[str, Any]) -> list[str]:
    """Return source-local failed URLs without changing any sibling source state."""
    failed_states = {
        SourceAttemptStatus.TIMEOUT,
        SourceAttemptStatus.FORBIDDEN,
        SourceAttemptStatus.NOT_FOUND,
        SourceAttemptStatus.IDENTITY_MISMATCH,
        SourceAttemptStatus.EXHAUSTED,
    }
    return [
        source.url
        for source in _typed_schedulable_sources(candidate)
        if canonical_attempt_status(source.status) in failed_states
    ]


def _source_failure(candidate: Mapping[str, Any], source_url: str) -> str:
    target = normalize_source_url(source_url)
    if not target:
        return ""
    for item in _list(candidate.get("official_source_candidates")):
        if not isinstance(item, Mapping) or normalize_source_url(item.get("source_url")) != target:
            continue
        explicit = _text(item.get("failure")).upper()
        if explicit:
            return explicit
        source = source_from_legacy(item)
        if source is None:
            return ""
        status = canonical_attempt_status(source.status)
        return {
            SourceAttemptStatus.TIMEOUT: "FETCH_TIMEOUT",
            SourceAttemptStatus.FORBIDDEN: "FETCH_FORBIDDEN",
            SourceAttemptStatus.NOT_FOUND: "FETCH_NOT_FOUND",
            SourceAttemptStatus.IDENTITY_MISMATCH: "IDENTITY_BINDING_FAILED",
            SourceAttemptStatus.EXHAUSTED: "PROVIDER_EXHAUSTED",
        }.get(status, "")
    return ""


_CATALOG_REPLACEMENT_LEVELS = {"bare_ic", "discrete_component", "connector"}
_CATALOG_ROLE_TERMS = (
    "mcu", "microcontroller", "processor", "supervisor", "watchdog", "reset",
    "regulator", "transceiver", "converter", "adc", "dac", "diode", "schottky",
    "tvs", "fuse", "mosfet", "transistor", "resistor", "capacitor", "inductor",
    "connector", "header", "receptacle",
)


def _catalog_replacement_allowed(component: Mapping[str, Any]) -> bool:
    level = _text(component.get("implementation_level") or component.get("implementation_class")).casefold()
    if level in _CATALOG_REPLACEMENT_LEVELS:
        return True
    text = " ".join(
        _text(component.get(key)).casefold()
        for key in ("canonical_role", "role", "kind", "type", "category", "name")
        if _text(component.get(key))
    )
    if any(term in text for term in _CATALOG_ROLE_TERMS):
        # Finished assemblies must remain on the product/manufacturer lane.
        return not any(marker in text for marker in (
            "module", "board", "flight controller", "esc", "camera", "receiver",
            "transmitter", "buzzer", "battery pack", "motor",
        ))
    return False


def _authorized_mirror_recovery_allowed(candidate: Mapping[str, Any]) -> bool:
    if not _catalog_replacement_allowed(candidate):
        return False
    manufacturer = _text(candidate.get("manufacturer") or _mapping(candidate.get("documentation")).get("manufacturer"))
    identity = _text(
        candidate.get("mpn") or candidate.get("product_code") or candidate.get("exact_part")
        or _mapping(candidate.get("documentation")).get("mpn")
    )
    return bool(manufacturer and identity)


def _alternate_manufacturer_source_recovery_allowed(candidate: Mapping[str, Any]) -> bool:
    """Finished products may rotate once to a different first-party URL.

    Catalog parts use the stricter authorized-datasheet-mirror lane instead.
    This lane is for exact finished products whose *known manufacturer URL* is
    stale/blocked (for example a vendor storefront migration), not for broad
    candidate discovery.
    """
    # First-party rotation is authority-preserving for catalog parts too.  A failed
    # ST/Littelfuse/Diodes PDF may have a different official product page on the
    # same verified manufacturer domain.  The mirror lane can still run first;
    # this lane only prevents a blocked first URL from being the final word.
    if candidate.get("alternate_manufacturer_source_recovery_attempted") is True:
        return False
    level = _text(candidate.get("implementation_level") or candidate.get("implementation_class")).casefold()
    role_text = " ".join(
        _text(candidate.get(key)).casefold()
        for key in ("canonical_role", "role", "kind", "type", "category", "name", "exact_part")
        if _text(candidate.get(key))
    )
    # First-party source rotation is safe for both finished devices and catalog
    # parts because every newly discovered source must still pass manufacturer
    # domain, fetch, authorship and identity-binding gates. Restricting this lane
    # to finished devices stranded exact MCU/supervisor orderables on one family
    # HTML page even when an official datasheet/ordering-table lane existed.
    manufacturer = _text(candidate.get("manufacturer") or _mapping(candidate.get("documentation")).get("manufacturer"))
    identity = _text(
        candidate.get("mpn") or candidate.get("product_code") or candidate.get("exact_part") or candidate.get("name")
        or _mapping(candidate.get("documentation")).get("mpn")
    )
    return bool(manufacturer and identity)


def _registered_manufacturer_source_rotation_allowed(candidate: Mapping[str, Any]) -> bool:
    """Return whether no-target FETCH may use curated first-party rotation.

    ``FETCH_DOCUMENT`` is intentionally not a broad discovery node.  When all
    durable source rows are already exhausted, only manufacturers with a known
    registry authority boundary may be rotated from this node.  Generic finished
    products still use VERIFY_MANUFACTURER for discovery; curated manufacturers
    such as T-MOTOR can use deterministic first-party storefront recovery here.
    """
    manufacturer = _text(
        candidate.get("manufacturer") or _mapping(candidate.get("documentation")).get("manufacturer")
    )
    if not manufacturer:
        return False
    try:
        from .manufacturer_registry import get_manufacturer_registry
        return bool(get_manufacturer_registry().lookup(manufacturer))
    except Exception:
        return False


class ElectricalEvidenceDeadlineExceeded(TimeoutError):
    """Raised before starting another provider operation after the shared deadline."""


class ExistingEvidenceProvider:
    """Reuse current distributor/manufacturer/datasheet resolution logic.

    Production schematic generation may attach a progress callback and a shared
    monotonic deadline. Progress is observational only and never engineering
    authority.
    """

    supports_strict_proof_tasks = True

    def __init__(
        self,
        *,
        progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
        deadline_monotonic: float | None = None,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> None:
        self.progress_callback = progress_callback
        self.deadline_monotonic = float(deadline_monotonic) if deadline_monotonic else None
        self.cancellation_check = cancellation_check

    def set_runtime_controls(
        self,
        *,
        progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
        deadline_monotonic: float | None = None,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> None:
        self.progress_callback = progress_callback
        if cancellation_check is not None:
            self.cancellation_check = cancellation_check
        if deadline_monotonic is not None:
            self.deadline_monotonic = float(deadline_monotonic)
            # The first runtime deadline is the request/global envelope. Later
            # calls narrow ``deadline_monotonic`` to the active adaptive phase.
            # Do not accidentally redefine the request envelope on every phase.
            if getattr(self, "_maverick_global_deadline", None) is None:
                self._maverick_global_deadline = float(deadline_monotonic)

    def _remaining_seconds(self) -> float | None:
        if self.deadline_monotonic is None:
            return None
        return max(0.0, self.deadline_monotonic - time.monotonic())

    def _check_deadline(self, operation: str) -> None:
        if callable(getattr(self, "cancellation_check", None)) and self.cancellation_check():
            raise ElectricalEvidenceDeadlineExceeded(f"Electrical Realization was cancelled before {operation}.")
        remaining = self._remaining_seconds()
        if remaining is not None and remaining <= 0.0:
            raise ElectricalEvidenceDeadlineExceeded(
                f"Electrical Realization deadline reached before {operation}."
            )

    def _emit(self, stage: str, message: str, **metadata: Any) -> None:
        callback = self.progress_callback
        if not callable(callback):
            return
        event = {
            "stage": stage,
            "message": message,
            "status": metadata.pop("status", "active"),
            **metadata,
        }
        remaining = self._remaining_seconds()
        if remaining is not None:
            event["remaining_seconds"] = int(round(remaining))
        try:
            callback(event)
        except Exception:
            return

    def _emit_attempt_telemetry(
        self,
        candidate: Mapping[str, Any],
        resolved: Mapping[str, Any],
    ) -> None:
        """Emit secret-safe per-substage evidence telemetry for new attempts.

        The evidence engine already records fetch/parse/binding/extraction facts,
        but production logs previously exposed only the outer 30-40s worker. This
        surfaces the exact failed stage without printing credentials or URL query
        strings (diagnostic source domains are already sanitized upstream).
        """
        prior = [item for item in (candidate.get("evidence_attempt_diagnostics") or []) if isinstance(item, Mapping)]
        current = [item for item in (resolved.get("evidence_attempt_diagnostics") or []) if isinstance(item, Mapping)]

        def key(item: Mapping[str, Any]) -> tuple[Any, ...]:
            return (
                _text(item.get("component_id")),
                _text(item.get("action_attempted")),
                _text(item.get("provider")),
                _text(item.get("source_domain")),
                _text(item.get("candidate_url")),
                _text(item.get("terminal_failure_reason")),
                int(item.get("elapsed_ms") or 0),
            )

        seen = {key(item) for item in prior}
        for raw in current:
            if key(raw) in seen:
                continue
            seen.add(key(raw))
            component_id = _text(raw.get("component_id") or candidate.get("component_id") or candidate.get("id"))
            action = _text(raw.get("action_attempted")) or "evidence_operation"
            provider = _text(raw.get("provider")) or "unknown"
            domain = _text(raw.get("source_domain")) or "-"
            failure = _text(raw.get("terminal_failure_reason")) or "-"
            elapsed_ms = int(raw.get("elapsed_ms") or 0)
            fetch = raw.get("fetch_success")
            parse = raw.get("parse_success")
            binding = _text(raw.get("identity_binding_result")) or "-"
            facts = int(raw.get("extracted_fact_count") or 0)
            promoted = bool(raw.get("proof_field_promoted"))
            message = (
                f"EVIDENCE SUBSTAGE component={component_id or '-'} action={action} "
                f"provider={provider} domain={domain} fetch={fetch} parse={parse} "
                f"binding={binding} facts={facts} promoted={promoted} "
                f"failure={failure} elapsed_ms={elapsed_ms}"
            )
            print(message, flush=True)
            self._emit(
                "evidence_substage",
                message,
                component_id=component_id,
                action_attempted=action,
                provider=provider,
                source_domain=domain,
                fetch_success=fetch,
                parse_success=parse,
                identity_binding_result=binding,
                extracted_fact_count=facts,
                proof_field_promoted=promoted,
                terminal_failure_reason=failure if failure != "-" else "",
                elapsed_ms=elapsed_ms,
                status="done" if not failure or failure == "-" else "warning",
            )

    def normalize_identity(self, query: str, *, component: Mapping[str, Any] | None = None, constraints: Mapping[str, Any] | None = None, source: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        from schematic_evidence import normalize_exact_product_identity

        component_id = _text((component or {}).get("id"))
        self._check_deadline("identity normalization")
        self._emit("part_identity", f"Normalizing exact identity for {component_id or query}", component_id=component_id)
        candidate = normalize_exact_product_identity(query, component=component or {})
        return [deepcopy(dict(candidate))] if isinstance(candidate, Mapping) and candidate else []

    def search_manufacturer_candidates(self, query: str, *, component: Mapping[str, Any] | None = None, constraints: Mapping[str, Any] | None = None, source: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        from schematic_evidence import lookup_manufacturer_candidates

        component_id = _text((component or {}).get("id"))
        self._check_deadline("manufacturer candidate lookup")
        self._emit("manufacturer_lookup", f"Searching official manufacturer candidates for {component_id or query}", component_id=component_id)
        values = [
            deepcopy(dict(item))
            for item in lookup_manufacturer_candidates(
                query,
                component=component or {},
                deadline_monotonic=self.deadline_monotonic,
                cancellation_check=self.cancellation_check,
            )
            if isinstance(item, Mapping)
        ]
        self._emit("manufacturer_lookup", f"Manufacturer lookup returned {len(values)} candidate(s) for {component_id or query}", component_id=component_id, status="done")
        return values

    def search_candidates(self, query: str, *, component: Mapping[str, Any] | None = None, constraints: Mapping[str, Any] | None = None, source: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        from schematic_evidence import lookup_part_candidates

        component_id = _text((component or {}).get("id"))
        self._check_deadline("distributor candidate lookup")
        self._emit("distributor_lookup", f"Searching distributor candidates for {component_id or query}", component_id=component_id)
        values = [
            deepcopy(dict(item))
            for item in lookup_part_candidates(
                query,
                deadline_monotonic=self.deadline_monotonic,
                cancellation_check=self.cancellation_check,
            )
            if isinstance(item, Mapping)
        ]
        self._emit("distributor_lookup", f"Distributor lookup returned {len(values)} candidate(s) for {component_id or query}", component_id=component_id, status="done")
        return values

    def propose_product_candidates(self, query: str, *, component: Mapping[str, Any] | None = None, constraints: Mapping[str, Any] | None = None, source: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        from schematic_evidence import propose_product_candidates

        component_id = _text((component or {}).get("id"))
        self._check_deadline("product candidate discovery")
        self._emit("candidate_discovery", f"Discovering concrete product candidates for {component_id or query}", component_id=component_id)
        values = [
            deepcopy(dict(item))
            for item in propose_product_candidates(
                query,
                component=component or {},
                constraints=constraints or {},
                source=source or {},
                deadline_monotonic=self.deadline_monotonic,
                cancellation_check=self.cancellation_check,
            )
            if isinstance(item, Mapping)
        ]
        self._emit("candidate_discovery", f"Candidate discovery returned {len(values)} proposal(s) for {component_id or query}", component_id=component_id, status="done")
        return values

    def search_compatible_candidates(self, query: str, *, component: Mapping[str, Any] | None = None, constraints: Mapping[str, Any] | None = None, source: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        """Discover a replacement from the cheapest evidence-bearing lane first.

        Catalog-standard ICs/discretes/connectors should not spend an LLM call to
        invent a new MPN when DigiKey/Mouser/native evidence already expose concrete
        manufacturer identities and datasheet URLs. Finished modules/devices remain
        on the product/manufacturer discovery lane. Distributor metadata is still
        discovery-only; every selected replacement must pass the same authoritative
        document binding and deterministic hard-constraint gates afterward.
        """
        from schematic_evidence import lookup_part_candidates, propose_product_candidates

        original = dict(component or {})
        component_id = _text(original.get("id"))
        replacement_component = deepcopy(original)
        replacement_of = _text(
            replacement_component.get("exact_part")
            or replacement_component.get("mpn")
            or replacement_component.get("product_code")
            or replacement_component.get("model")
        )
        for key in (
            "exact_part", "mpn", "manufacturer_part_number", "manufacturerPartNumber",
            "part_number", "partNumber", "product_code", "model_number", "model",
            "board_identity", "module_name", "product_name",
        ):
            replacement_component.pop(key, None)
        part_selection = replacement_component.get("part_selection")
        if isinstance(part_selection, Mapping):
            replacement_component["part_selection"] = {
                key: deepcopy(value)
                for key, value in dict(part_selection).items()
                if key not in {"exact_part", "mpn", "manufacturer_part_number", "product_code", "model"}
            }
        replacement_component["compatible_replacement_requested"] = True
        replacement_component["replacement_of_identity"] = replacement_of
        self._check_deadline("compatible product candidate discovery")
        self._emit("candidate_discovery", f"Discovering compatible evidenced replacements for {component_id or query}", component_id=component_id)

        if _catalog_replacement_allowed(replacement_component):
            catalog_values = [
                deepcopy(dict(item))
                for item in lookup_part_candidates(
                    query,
                    deadline_monotonic=self.deadline_monotonic,
                    cancellation_check=self.cancellation_check,
                )
                if isinstance(item, Mapping)
            ]
            concrete_catalog_values = [
                item for item in catalog_values
                if _text(item.get("mpn") or item.get("product_code") or item.get("exact_part"))
            ]
            if concrete_catalog_values:
                self._emit(
                    "candidate_discovery",
                    f"Compatible replacement catalog lane returned {len(concrete_catalog_values)} concrete candidate(s) for {component_id or query}",
                    component_id=component_id, status="done",
                )
                return concrete_catalog_values

        values = [
            deepcopy(dict(item))
            for item in propose_product_candidates(
                query,
                component=replacement_component,
                constraints=constraints or {},
                source=source or {},
                deadline_monotonic=self.deadline_monotonic,
                cancellation_check=self.cancellation_check,
            )
            if isinstance(item, Mapping)
        ]
        self._emit("candidate_discovery", f"Compatible replacement discovery returned {len(values)} proposal(s) for {component_id or query}", component_id=component_id, status="done")
        return values

    def resolve_evidence(
        self,
        candidate: Mapping[str, Any],
        *,
        force: bool = False,
        evidence_scope_override: str = "",
        targeted_evidence_types: Sequence[str] | None = None,
        escalation: str = "",
    ) -> dict[str, Any]:
        from schematic_evidence import resolve_part_evidence

        candidate = _rehydrate_official_sources(candidate)
        component_id = _text(candidate.get("component_id") or candidate.get("id"))
        identity = _text(candidate.get("exact_part") or candidate.get("mpn") or candidate.get("product_code"))
        self._check_deadline("part evidence resolution")
        self._emit("part_evidence", f"Resolving official electrical evidence for {component_id or identity}", component_id=component_id, identity=identity)
        documentation = {
            "manufacturer": _text(candidate.get("manufacturer")),
            "mpn": _text(candidate.get("mpn")),
            "datasheet_url": _text(candidate.get("datasheet_url")),
            "manufacturer_product_url": _text(candidate.get("manufacturer_product_url") or candidate.get("official_product_url") or candidate.get("product_url")),
        }
        # Once Maverick has both a concrete identity and a manufacturer, retries
        # should search the manufacturer's domain for the *missing proof* instead
        # of bouncing back through generic product discovery. Generic/unidentified
        # roles still defer public search so their small part budget is not spent
        # on low-specificity web queries.
        normalized_identity = candidate.get("normalized_identity") if isinstance(candidate.get("normalized_identity"), Mapping) else {}
        stable_identity = _text(
            documentation["mpn"]
            or candidate.get("product_code")
            or normalized_identity.get("exact_product")
            or candidate.get("exact_part")
        )
        targeted_manufacturer_search = bool(stable_identity and documentation["manufacturer"])
        known_evidence_records = _manufacturer_evidence_records(candidate)
        record_source_url = next((
            _text(item.get("source_url")) for item in known_evidence_records
            if _text(item.get("source_url")) and _text(item.get("authority")).casefold() == "manufacturer"
        ), "")
        if record_source_url and not (documentation["datasheet_url"] or documentation["manufacturer_product_url"]):
            if record_source_url.casefold().split("?", 1)[0].endswith(".pdf"):
                documentation["datasheet_url"] = record_source_url
            else:
                documentation["manufacturer_product_url"] = record_source_url
        known_official_source = bool(
            documentation["datasheet_url"]
            or documentation["manufacturer_product_url"]
            or _list(candidate.get("official_source_candidates"))
            or _text((candidate.get("evidence") if isinstance(candidate.get("evidence"), Mapping) else {}).get("document_hash"))
        )
        existing_source_only = bool(
            candidate.get("proof_task_existing_source_only") is True
            or (targeted_evidence_types and known_official_source)
        )
        material = {
            "id": _text(candidate.get("id") or candidate.get("component_id") or candidate.get("mpn") or candidate.get("product_code") or "part_candidate"),
            "name": _text(candidate.get("exact_part") or candidate.get("name") or candidate.get("mpn") or candidate.get("product_code")),
            "exact_part": _text(candidate.get("exact_part") or candidate.get("name") or candidate.get("mpn") or candidate.get("product_code")),
            "product_code": _text(candidate.get("product_code")),
            "product_family": _text(candidate.get("product_family")),
            "orderable_variant": _text(candidate.get("orderable_variant")),
            "package_variant": _text(candidate.get("package_variant")),
            "normalized_identity": deepcopy(candidate.get("normalized_identity") or {}),
            "family_relationship": deepcopy(candidate.get("family_relationship") or {}),
            "manufacturer": documentation["manufacturer"],
            "mpn": documentation["mpn"],
            "documentation": documentation,
            "procurement": deepcopy(candidate.get("procurement") or {}),
            "evidence": deepcopy(candidate.get("evidence") or {}),
            "evidence_records": deepcopy(candidate.get("evidence_records") or []),
            "hardware_evidence_research": deepcopy(candidate.get("hardware_evidence_research") or {}),
            "authoritative_evidence_cache": deepcopy(candidate.get("authoritative_evidence_cache") or {}),
            "official_source_candidates": deepcopy(candidate.get("official_source_candidates") or []),
            "category": _text(candidate.get("part_type") or candidate.get("implementation_level") or "electrical component"),
            "implementation_level": _text(candidate.get("implementation_level")),
            "source_kind": _text(candidate.get("source_kind")),
            "source_provider": _text(candidate.get("source_provider")),
            "reference_approved": candidate.get("reference_approved") is True,
            "approved": candidate.get("approved") is True,
            "manufacturer_domain": _text(candidate.get("manufacturer_domain")),
            "manufacturer_domain_trusted": candidate.get("manufacturer_domain_trusted") is True,
            "manufacturer_trust_basis": _text(candidate.get("manufacturer_trust_basis")),
            "official_domain_hypothesis": _text(candidate.get("official_domain_hypothesis")),
            "official_product_url_hypothesis": _text(candidate.get("official_product_url_hypothesis")),
            "official_datasheet_url_hypothesis": _text(candidate.get("official_datasheet_url_hypothesis")),
            # Search broadly only when identity + manufacturer are already
            # concrete. In that state the web lane is goal-directed document
            # recovery on an official manufacturer page, not candidate search.
            "defer_public_manufacturer_search": True if existing_source_only else (False if _text(escalation) else not targeted_manufacturer_search),
            "proof_task_existing_source_only": existing_source_only,
            "proof_task_fetch_only": candidate.get("proof_task_fetch_only") is True,
            "proof_task_bind_only": candidate.get("proof_task_bind_only") is True,
            "proof_task_target_source_url": _text(candidate.get("proof_task_target_source_url")),
            "proof_task_authorized_mirror_only": candidate.get("proof_task_authorized_mirror_only") is True,
            "proof_task_alternate_manufacturer_only": candidate.get("proof_task_alternate_manufacturer_only") is True,
            "proof_task_excluded_source_urls": deepcopy(candidate.get("proof_task_excluded_source_urls") or []),
            "allow_distributor_search": bool(
                candidate.get("allow_distributor_search") is True
                or candidate.get("proof_task_authorized_mirror_only") is True
            ),
            "evidence_research_escalation": _text(escalation),
            "interfaces": deepcopy(candidate.get("interfaces") or []),
            "interface_contract": deepcopy(candidate.get("interface_contract") or {}),
            "connector_contract": deepcopy(candidate.get("connector_contract") or {}),
            "ratings": deepcopy(candidate.get("ratings") or candidate.get("key_ratings") or {}),
            "specifications": deepcopy(candidate.get("specifications") or {}),
            # Demand-driven fact extraction is advisory to the parser/LLM only.
            # It never changes identity, source discovery, or proof semantics.
            "requested_fact_predicates": deepcopy(candidate.get("requested_fact_predicates") or []),
            "fact_extraction_request": deepcopy(candidate.get("fact_extraction_request") or {}),
        }
        implementation_level = _text(candidate.get("implementation_level") or candidate.get("implementation_class")).casefold()
        evidence_scope = _text(evidence_scope_override).casefold() or (
            "identity_electrical"
            if implementation_level in {"external_device", "user_supplied_device"}
            else "identity_document"
        )
        resolved = resolve_part_evidence(
            material,
            force=force,
            progress_callback=self.progress_callback,
            deadline_monotonic=self.deadline_monotonic,
            # Bare ICs/modules establish identity-bound official documentation
            # here and defer pins/support to dedicated stages. External devices
            # additionally need a bounded connector+rating extraction because
            # those facts are part of their implementation-proof contract.
            evidence_scope=evidence_scope,
            targeted_evidence_types=targeted_evidence_types,
        )
        self._emit_attempt_telemetry(candidate, resolved)
        result = deepcopy(dict(candidate))
        documentation = resolved.get("documentation") if isinstance(resolved.get("documentation"), Mapping) else {}
        evidence = resolved.get("evidence") if isinstance(resolved.get("evidence"), Mapping) else {}
        procurement = resolved.get("procurement") if isinstance(resolved.get("procurement"), Mapping) else {}
        resolution = resolved.get("evidence_resolution") if isinstance(resolved.get("evidence_resolution"), Mapping) else {}
        evidence_records = [
            deepcopy(dict(item))
            for item in [
                *(resolved.get("evidence_records") if isinstance(resolved.get("evidence_records"), list) else []),
                *(evidence.get("evidence_records") if isinstance(evidence.get("evidence_records"), list) else []),
            ]
            if isinstance(item, Mapping)
        ]
        deduped_records = {}
        for item in evidence_records:
            key = _text(item.get("evidence_id") or item.get("id") or item.get("source_url"))
            if key:
                deduped_records[key] = item
        evidence_records = list(deduped_records.values())
        result.update({
            "manufacturer": _text(documentation.get("manufacturer") or result.get("manufacturer")),
            "mpn": _text(documentation.get("mpn") or result.get("mpn")),
            "product_code": _text(resolved.get("product_code") or result.get("product_code")),
            "product_family": _text(resolved.get("product_family") or result.get("product_family")),
            "orderable_variant": _text(resolved.get("orderable_variant") or result.get("orderable_variant")),
            "package_variant": _text(resolved.get("package_variant") or result.get("package_variant")),
            "normalized_identity": deepcopy(resolved.get("normalized_identity") or evidence.get("normalized_identity") or result.get("normalized_identity") or {}),
            "family_relationship": deepcopy(resolved.get("family_relationship") or evidence.get("family_relationship") or result.get("family_relationship") or {}),
            "datasheet_url": _text(documentation.get("datasheet_url") or result.get("datasheet_url")),
            "manufacturer_product_url": _text(documentation.get("manufacturer_product_url") or result.get("manufacturer_product_url")),
            "official_product_url": _text(documentation.get("manufacturer_product_url") or result.get("official_product_url") or result.get("manufacturer_product_url")),
            "evidence": deepcopy(dict(evidence)),
            "evidence_records": deepcopy(evidence_records),
            "evidence_documents": [
                deepcopy(dict(item.get("evidence_document")))
                for item in evidence_records if isinstance(item.get("evidence_document"), Mapping)
            ],
            "procurement": deepcopy(dict(procurement)),
            "evidence_revision": _text(evidence.get("document_hash") or resolution.get("evidence_revision") or result.get("evidence_revision") or result.get("datasheet_revision")),
            "manufacturer_domain": _text(resolution.get("manufacturer_domain") or result.get("manufacturer_domain")),
            # A partial refresh must never erase previously established manufacturer
            # trust merely because the evidence resolver did not restate it.
            "manufacturer_domain_trusted": bool(
                resolution.get("manufacturer_domain_trusted") is True
                or result.get("manufacturer_domain_trusted") is True
                or candidate.get("manufacturer_domain_trusted") is True
            ),
            "manufacturer_trust_basis": _text(resolution.get("manufacturer_trust_basis") or result.get("manufacturer_trust_basis") or candidate.get("manufacturer_trust_basis")),
            "official_domain_hypothesis": _text(result.get("official_domain_hypothesis") or candidate.get("official_domain_hypothesis")),
            "official_product_url_hypothesis": _text(result.get("official_product_url_hypothesis") or candidate.get("official_product_url_hypothesis")),
            "official_datasheet_url_hypothesis": _text(result.get("official_datasheet_url_hypothesis") or candidate.get("official_datasheet_url_hypothesis")),
            "evidence_attempt_diagnostics": deepcopy(
                resolved.get("evidence_attempt_diagnostics")
                or result.get("evidence_attempt_diagnostics")
                or candidate.get("evidence_attempt_diagnostics")
                or []
            ),
            "hardware_evidence_research": deepcopy(
                resolved.get("hardware_evidence_research")
                or result.get("hardware_evidence_research")
                or candidate.get("hardware_evidence_research")
                or {}
            ),
            "authoritative_evidence_cache": deepcopy(
                resolved.get("authoritative_evidence_cache")
                or result.get("authoritative_evidence_cache")
                or candidate.get("authoritative_evidence_cache")
                or {}
            ),
            "official_source_candidates": deepcopy(
                resolved.get("official_source_candidates")
                or result.get("official_source_candidates")
                or candidate.get("official_source_candidates")
                or []
            ),
            "authorized_mirror_recovery_attempted": bool(
                resolved.get("authorized_mirror_recovery_attempted") is True
                or result.get("authorized_mirror_recovery_attempted") is True
                or candidate.get("authorized_mirror_recovery_attempted") is True
            ),
        })
        evidence_ids = [str(item).strip() for item in result.get("evidence_ids", []) if str(item).strip()] if isinstance(result.get("evidence_ids"), Sequence) and not isinstance(result.get("evidence_ids"), (str, bytes)) else []
        document_hash = _text(evidence.get("document_hash"))
        if document_hash:
            evidence_ids.append(_stable_evidence_id(result.get("manufacturer"), result.get("mpn") or result.get("product_code") or result.get("exact_part"), document_hash))
        for record in evidence_records:
            evidence_id = _text(record.get("evidence_id") or record.get("id"))
            if evidence_id:
                evidence_ids.append(evidence_id)
        result["evidence_ids"] = list(dict.fromkeys(item for item in evidence_ids if item))
        # Project newly extracted legacy evidence into atomic FactClaims. This is
        # additive migration state only; proof still runs in the existing layer
        # and the LLM cannot create PASS here.
        try:
            from hardware_knowledge.adapters import fact_claims_from_legacy
            from hardware_knowledge.facts import fact_claim_to_dict
            typed_fact_claims = [fact_claim_to_dict(item) for item in fact_claims_from_legacy(result)]
            if typed_fact_claims:
                result["fact_claims"] = typed_fact_claims
                result_evidence = deepcopy(dict(result.get("evidence") or {}))
                result_evidence["fact_claims"] = deepcopy(typed_fact_claims)
                result["evidence"] = result_evidence
        except Exception:
            pass
        self._emit(
            "part_evidence",
            f"Evidence lookup pass completed for {component_id or identity}",
            component_id=component_id,
            identity=identity,
            status="done",
        )
        return _rehydrate_official_sources(result)


    def verify_manufacturer_evidence(self, candidate: Mapping[str, Any], *, force: bool = False, escalation: str = "") -> dict[str, Any]:
        """Target manufacturer authority for an already-selected exact identity.

        A live VERIFY pass may discover/fetch a source but stop before the
        identity-binding substage. Treating that raw hash as proof can leave
        finished products at OFFICIAL_DOCUMENT_FOUND forever.
        Complete the cheap bind node immediately while the fetched content is
        hot, then choose the normal bounded alternate-source/replacement path if
        binding still cannot produce a manufacturer EvidenceRecord.
        """
        result = self.resolve_evidence(
            candidate, force=force, evidence_scope_override="identity_document", escalation=escalation,
        )
        source_failures = {
            _text(item.get("failure")).upper()
            for item in _list(result.get("official_source_candidates"))
            if isinstance(item, Mapping) and _text(item.get("failure"))
        }
        if (
            _known_fetched_document(result)
            and not _manufacturer_evidence_records(result)
            and not source_failures.intersection({
                "FETCH_TIMEOUT", "FETCH_FORBIDDEN", "FETCH_NOT_FOUND", "PROVIDER_EXHAUSTED",
                "IDENTITY_BINDING_FAILED", "EVIDENCE_RECORD_REJECTED",
            })
            and not _text(result.get("proof_task_failed"))
        ):
            try:
                result = self.bind_document_identity_evidence(result, force=False, escalation="")
            except TimeoutError:
                # Binding is opportunistic inside VERIFY.  The action deadline
                # remains authoritative; a late bind must not turn an ordinary
                # evidence miss into an orchestration failure.
                pass
        return self._recover_after_source_failure(result, require_bound=True)

    def find_official_document_evidence(self, candidate: Mapping[str, Any], *, force: bool = False, escalation: str = "") -> dict[str, Any]:
        """Discover an official manufacturer source without re-running product selection."""
        return self.resolve_evidence(
            candidate, force=force, evidence_scope_override="identity_document", escalation=escalation,
        )

    def _attempt_authorized_mirror_recovery(self, candidate: Mapping[str, Any]) -> dict[str, Any]:
        """Try one distributor-hosted manufacturer document for standard parts.

        Distributor metadata remains discovery-only. ``resolve_part_evidence``
        promotes the downloaded file only when the document itself proves
        manufacturer authorship and exact/family identity. This helper is called
        both when all first-party sources were already exhausted *and* immediately
        after the last first-party FETCH fails, so a 403/404 cannot strand the
        mirror lane behind another scheduler turn.
        """
        seed = _rehydrate_official_sources(candidate)
        if (
            not _authorized_mirror_recovery_allowed(seed)
            or seed.get("authorized_mirror_recovery_attempted") is True
        ):
            return seed
        mirror_scoped = deepcopy(dict(seed))
        mirror_scoped["authorized_mirror_recovery_attempted"] = True
        mirror_scoped["proof_task_authorized_mirror_only"] = True
        mirror_scoped["proof_task_excluded_source_urls"] = [
            _text(item.get("source_url"))
            for item in _list(seed.get("official_source_candidates"))
            if isinstance(item, Mapping) and _text(item.get("source_url"))
        ]
        mirror_scoped.pop("proof_task_existing_source_only", None)
        mirror_scoped.pop("proof_task_fetch_only", None)
        mirror_scoped.pop("proof_task_bind_only", None)
        mirror_scoped.pop("proof_task_target_source_url", None)
        mirror_scoped["datasheet_url"] = ""
        mirror_scoped["manufacturer_product_url"] = ""
        mirror_scoped["official_product_url"] = ""
        mirror_documentation = _mapping(mirror_scoped.get("documentation"))
        mirror_documentation["datasheet_url"] = ""
        mirror_documentation["manufacturer_product_url"] = ""
        mirror_scoped["documentation"] = mirror_documentation
        recovered = self.resolve_evidence(
            mirror_scoped, force=True, evidence_scope_override="identity_document", escalation=""
        )
        recovered["authorized_mirror_recovery_attempted"] = True
        recovered.pop("proof_task_authorized_mirror_only", None)
        return _rehydrate_official_sources(recovered)

    def _attempt_alternate_manufacturer_source_recovery(self, candidate: Mapping[str, Any]) -> dict[str, Any]:
        """Spend one bounded retry discovering a *different first-party* URL.

        This is intentionally separate from authorized distributor mirrors.
        It handles manufacturer storefront/site migrations for finished devices
        while preserving the same manufacturer-domain and exact/family binding
        gates used by the normal evidence pipeline.
        """
        seed = _rehydrate_official_sources(candidate)
        if not _alternate_manufacturer_source_recovery_allowed(seed):
            return seed
        scoped = deepcopy(dict(seed))
        scoped["alternate_manufacturer_source_recovery_attempted"] = True
        scoped["proof_task_alternate_manufacturer_only"] = True
        scoped["proof_task_excluded_source_urls"] = _failed_or_exhausted_source_urls(seed)
        scoped.pop("proof_task_existing_source_only", None)
        scoped.pop("proof_task_fetch_only", None)
        scoped.pop("proof_task_bind_only", None)
        scoped.pop("proof_task_target_source_url", None)
        scoped["datasheet_url"] = ""
        scoped["manufacturer_product_url"] = ""
        scoped["official_product_url"] = ""
        documentation = _mapping(scoped.get("documentation"))
        documentation["datasheet_url"] = ""
        documentation["manufacturer_product_url"] = ""
        scoped["documentation"] = documentation
        try:
            recovered = self.resolve_evidence(
                scoped,
                force=True,
                evidence_scope_override="identity_electrical",
                escalation="alternate_official_source",
            )
        except TimeoutError:
            return seed
        recovered["alternate_manufacturer_source_recovery_attempted"] = True
        recovered.pop("proof_task_alternate_manufacturer_only", None)
        # Evaluate actionability on the source set produced by this alternate pass
        # before global cache rehydration. Unrelated stale cache rows must not keep
        # terminalization open, while a canonical not_fetched source remains work.
        alternate_has_untried = _has_untried_official_source(recovered)
        rehydrated = _rehydrate_official_sources(recovered)
        rehydrated["alternate_manufacturer_source_has_untried_candidate"] = alternate_has_untried
        rehydrated.pop("proof_task_excluded_source_urls", None)
        return rehydrated

    def _recover_after_source_failure(
        self,
        candidate: Mapping[str, Any],
        *,
        attempted_source: str = "",
        require_bound: bool = True,
    ) -> dict[str, Any]:
        """Choose the one causal fallback immediately after a source failure.

        ``FETCH_DOCUMENT`` is allowed to succeed with a fetched-but-unbound hash;
        ``VERIFY_MANUFACTURER`` is not.  The explicit flag keeps those two DAG
        semantics separate instead of using one ambiguous "fetched == success"
        shortcut.
        """
        result = _rehydrate_official_sources(candidate)
        failures = {
            _text(item.get("failure")).upper()
            for item in _list(result.get("official_source_candidates"))
            if isinstance(item, Mapping) and _text(item.get("failure"))
        }
        attempted_failure = _source_failure(result, attempted_source) if attempted_source else ""
        if attempted_failure:
            failures.add(attempted_failure)
        proof_failure = _text(result.get("proof_task_failed")).upper()
        if proof_failure in {
            "FETCH_TIMEOUT", "FETCH_FORBIDDEN", "FETCH_NOT_FOUND", "PROVIDER_EXHAUSTED",
            "IDENTITY_BINDING_FAILED", "EVIDENCE_RECORD_REJECTED",
        }:
            failures.add(proof_failure)

        # Some lower provider paths persist the causal failure only in the typed
        # attempt diagnostics while the OfficialSourceCandidate row is rehydrated
        # without its failure field.  Treat the latest matching diagnostic as the
        # same source failure so fallback/rotation actually executes.
        recovery_failure_tokens = {
            "FETCH_TIMEOUT", "FETCH_FORBIDDEN", "FETCH_NOT_FOUND", "PROVIDER_EXHAUSTED",
            "IDENTITY_BINDING_FAILED", "EVIDENCE_RECORD_REJECTED",
        }
        for raw in reversed(_list(result.get("evidence_attempt_diagnostics"))[-24:]):
            if not isinstance(raw, Mapping):
                continue
            diagnostic_failure = _text(raw.get("terminal_failure_reason")).upper()
            if diagnostic_failure not in recovery_failure_tokens:
                continue
            diagnostic_url = _text(raw.get("candidate_url"))
            if attempted_source and diagnostic_url and diagnostic_url != attempted_source:
                continue
            failures.add(diagnostic_failure)
            break

        # A manufacturer EvidenceRecord is terminal only when it closes the
        # source-backed proof gaps that this evidence lane can satisfy.  Sparse
        # authoritative records (for example identity-only records with zero
        # ratings/interface facts) must not suppress recovery after a 403/timeout.
        if _manufacturer_evidence_satisfies_current_need(result):
            return result
        recovery_failures = {
            "FETCH_TIMEOUT", "FETCH_FORBIDDEN", "FETCH_NOT_FOUND", "PROVIDER_EXHAUSTED",
            "IDENTITY_BINDING_FAILED", "EVIDENCE_RECORD_REJECTED",
        }
        if (
            not require_bound
            and _known_fetched_document(result)
            and not failures.intersection(recovery_failures)
        ):
            return result
        if require_bound and _known_fetched_document(result) and not failures.intersection(recovery_failures):
            # VERIFY requires an identity-bound manufacturer record.  A fetched
            # source with no such record is a typed binding failure even if the
            # lower-level fetch helper did not attach a failure string.
            failures.add("IDENTITY_BINDING_FAILED")

        # One direct manufacturer timeout is enough to try the authorized
        # manufacturer-authored mirror before spending another 20s on the same
        # catalog URL. Identity/authorship gates remain unchanged.
        if _authorized_mirror_recovery_allowed(result) and failures.intersection({
            "FETCH_TIMEOUT", "FETCH_FORBIDDEN", "FETCH_NOT_FOUND", "PROVIDER_EXHAUSTED",
            # A fetched first-party page that cannot prove the exact orderable
            # identity is a source failure too. For standard catalog parts, one
            # authorized manufacturer-datasheet mirror is the causal next lane.
            "IDENTITY_BINDING_FAILED",
        }):
            try:
                recovered = self._attempt_authorized_mirror_recovery(result)
            except TimeoutError:
                # The failed first-party fetch may already have consumed the
                # action-local deadline.  A mirror recovery is opportunistic;
                # deadline exhaustion must not turn an ordinary evidence miss
                # into an orchestration failure.
                recovered = result
            if _manufacturer_evidence_satisfies_current_need(recovered):
                return recovered
            result = recovered

        # Finished devices cannot use distributor metadata as evidence. If the
        # known first-party URL itself is terminally stale/blocked, rotate once
        # through manufacturer-domain discovery instead (e.g. an official store
        # migration). The newly found page still has to fetch, bind and promote.
        if failures.intersection({
            "FETCH_TIMEOUT", "FETCH_FORBIDDEN", "FETCH_NOT_FOUND", "PROVIDER_EXHAUSTED",
            "IDENTITY_BINDING_FAILED", "EVIDENCE_RECORD_REJECTED",
        }):
            recovered = self._attempt_alternate_manufacturer_source_recovery(result)
            if _manufacturer_evidence_satisfies_current_need(recovered):
                return recovered
            result = recovered

        # A finished-device alternate-manufacturer pass is a single bounded
        # recovery lane.  If it ran and still could not promote a manufacturer
        # EvidenceRecord, park the component for external evidence rather than
        # scheduling VERIFY/FETCH against the same exhausted storefront again.
        # This does not mark the part verified; the unresolved blocker remains
        # visible in the working candidate and canonical promotion stays closed.
        if result.get("alternate_manufacturer_source_recovery_attempted") is True:
            terminal_failures = {
                _text(item.get("failure")).upper()
                for item in _list(result.get("official_source_candidates"))
                if isinstance(item, Mapping) and _text(item.get("failure"))
            }
            if attempted_failure:
                terminal_failures.add(attempted_failure)
            # Never terminalize while a newly discovered/untried official source
            # remains fetchable.  A source-set change is fresh evidence work, not
            # another execution of the same failed provider node.
            if "alternate_manufacturer_source_has_untried_candidate" in result:
                no_untried_official_source = not bool(result.get("alternate_manufacturer_source_has_untried_candidate"))
            else:
                no_untried_official_source = not _has_untried_official_source(result)
            if (
                no_untried_official_source
                and (
                    terminal_failures.intersection(recovery_failures)
                    or not _manufacturer_evidence_satisfies_current_need(result)
                )
            ):
                result["proof_task_failed"] = "KNOWN_OFFICIAL_SOURCES_EXHAUSTED"
                result["proof_task_failed_for"] = _text(result.get("proof_task_failed_for") or "VERIFY_MANUFACTURER")
                implementation_level = _text(result.get("implementation_level") or result.get("implementation_class")).casefold()
                replaceable = bool(
                    result.get("maverick_replaceable_identity") is True
                    and implementation_level != "bare_ic"
                    and result.get("user_locked_identity") is not True
                )
                result["proof_terminal_escalation"] = (
                    "replacement_required" if replaceable else "waiting_for_external_evidence"
                )
        return result

    def fetch_official_document_evidence(self, candidate: Mapping[str, Any], *, force: bool = False, escalation: str = "") -> dict[str, Any]:
        """Fetch/hash one already-discovered official source; never rediscover it."""
        candidate = _rehydrate_official_sources(candidate)
        documentation = _mapping(candidate.get("documentation"))
        source_candidates = [
            item for item in _list(candidate.get("official_source_candidates"))
            if isinstance(item, Mapping)
        ]
        has_current_source_pointer = bool(_text(
            candidate.get("datasheet_url")
            or candidate.get("manufacturer_product_url")
            or documentation.get("datasheet_url")
            or documentation.get("manufacturer_product_url")
        ))
        # Rehydration intentionally clears a top-level pointer when that URL is
        # permanently failed/excluded.  The durable source-candidate ledger is
        # still discovery authority: do not reinterpret an exhausted known set as
        # though FIND_OFFICIAL_DOCUMENT had never run.
        if not has_current_source_pointer and not source_candidates:
            result = deepcopy(dict(candidate))
            result["proof_prerequisite_missing"] = "FIND_OFFICIAL_DOCUMENT"
            result["proof_prerequisite_for"] = "FETCH_DOCUMENT"
            return result
        scoped = deepcopy(dict(candidate))
        scoped["proof_task_existing_source_only"] = True
        scoped["proof_task_fetch_only"] = True
        source_candidates = [item for item in _list(scoped.get("official_source_candidates")) if isinstance(item, Mapping)]
        target_source = _next_fetch_source(scoped)
        # Only fall back to legacy top-level URLs when no durable source-candidate
        # state exists. If the cache says a known URL is permanently exhausted,
        # selecting the same top-level URL would recreate the 403/404 retry loop.
        if not target_source and not source_candidates:
            target_source = _text(
                scoped.get("datasheet_url")
                or scoped.get("manufacturer_product_url")
                or _mapping(scoped.get("documentation")).get("datasheet_url")
                or _mapping(scoped.get("documentation")).get("manufacturer_product_url")
            )
        if not target_source:
            # Once every durable first-party source is exhausted, choose the
            # implementation-class-appropriate recovery lane.  Catalog parts may
            # use one manufacturer-authored authorized mirror; finished products
            # must instead rotate to one *different first-party manufacturer URL*.
            # The previous unconditional mirror call was a no-op for finished
            # products, so motors/ESCs with a stale storefront URL could remain in
            # FETCH_DOCUMENT forever without ever reaching the alternate source.
            if _catalog_replacement_allowed(candidate):
                recovered = self._attempt_authorized_mirror_recovery(candidate)
                if not _fetch_action_made_progress(candidate, recovered):
                    recovered = self._attempt_alternate_manufacturer_source_recovery(recovered)
            elif _registered_manufacturer_source_rotation_allowed(candidate):
                recovered = self._attempt_alternate_manufacturer_source_recovery(candidate)
            else:
                recovered = deepcopy(dict(candidate))
            # Do not let a stale/sparse manufacturer record from an earlier pass
            # masquerade as success for this recovery action.
            if _fetch_action_made_progress(candidate, recovered):
                return recovered
            result = deepcopy(dict(recovered))
            result["proof_task_failed"] = "KNOWN_OFFICIAL_SOURCES_EXHAUSTED"
            result["proof_task_failed_for"] = "FETCH_DOCUMENT"
            implementation_level = _text(
                result.get("implementation_level") or result.get("implementation_class")
            ).casefold()
            replaceable = bool(
                result.get("maverick_replaceable_identity") is True
                and implementation_level != "bare_ic"
                and result.get("user_locked_identity") is not True
            )
            result["proof_terminal_escalation"] = (
                "replacement_required" if replaceable else "waiting_for_external_evidence"
            )
            return result

        scoped["proof_task_target_source_url"] = target_source
        result = self.resolve_evidence(scoped, force=force, evidence_scope_override="identity_document", escalation="")
        result.pop("proof_task_existing_source_only", None)
        result.pop("proof_task_fetch_only", None)
        result.pop("proof_task_target_source_url", None)
        result = _rehydrate_official_sources(result)

        # Trigger the causal fallback from the source we just spent network time
        # on. In particular, a standard catalog PDF timeout should try the one
        # authorized mirror now rather than remain the highest-priority retryable
        # URL and consume another 20-second FETCH action.
        recovered_after_failure = self._recover_after_source_failure(
            result, attempted_source=target_source, require_bound=False
        )
        if _fetch_action_made_progress(candidate, recovered_after_failure):
            return recovered_after_failure
        result = recovered_after_failure

        # V8 only entered the mirror lane when *no* first-party source was
        # selectable before the FETCH. In live runs that meant STM32/ST could fail
        # the last known URL with PROVIDER_EXHAUSTED and return immediately, never
        # reaching the authorized-mirror recovery during the same bounded proof
        # action. Once the just-attempted source is terminal and no other untried
        # first-party URL remains, spend the one mirror attempt now.
        if (
            not _known_fetched_document(result)
            and not _next_fetch_source(result)
            and [item for item in _list(result.get("official_source_candidates")) if isinstance(item, Mapping)]
        ):
            if _catalog_replacement_allowed(result):
                recovered = self._attempt_authorized_mirror_recovery(result)
                if not _fetch_action_made_progress(candidate, recovered):
                    recovered = self._attempt_alternate_manufacturer_source_recovery(recovered)
            elif _registered_manufacturer_source_rotation_allowed(result):
                recovered = self._attempt_alternate_manufacturer_source_recovery(result)
            else:
                recovered = deepcopy(dict(result))
            if _fetch_action_made_progress(candidate, recovered):
                return recovered
            result = recovered
            if (
                result.get("authorized_mirror_recovery_attempted") is True
                or result.get("alternate_manufacturer_source_recovery_attempted") is True
            ):
                result["proof_task_failed"] = "KNOWN_OFFICIAL_SOURCES_EXHAUSTED"
                result["proof_task_failed_for"] = "FETCH_DOCUMENT"
                implementation_level = _text(
                    result.get("implementation_level") or result.get("implementation_class")
                ).casefold()
                replaceable = bool(
                    result.get("maverick_replaceable_identity") is True
                    and implementation_level != "bare_ic"
                    and result.get("user_locked_identity") is not True
                )
                result["proof_terminal_escalation"] = (
                    "replacement_required" if replaceable else "waiting_for_external_evidence"
                )
        return result

    def bind_document_identity_evidence(self, candidate: Mapping[str, Any], *, force: bool = False, escalation: str = "") -> dict[str, Any]:
        """Bind already-fetched official content; never fall back to discovery."""
        candidate = _rehydrate_official_sources(candidate)
        if not _known_fetched_document(candidate):
            result = deepcopy(dict(candidate))
            result["proof_prerequisite_missing"] = "FETCH_DOCUMENT"
            result["proof_prerequisite_for"] = "BIND_DOCUMENT_IDENTITY"
            return result
        scoped = deepcopy(dict(candidate))
        scoped["proof_task_existing_source_only"] = True
        scoped["proof_task_bind_only"] = True
        source_candidates = [item for item in _list(scoped.get("official_source_candidates")) if isinstance(item, Mapping)]
        target_source = next((
            _text(item.get("source_url")) for item in source_candidates
            if item.get("domain_trusted") is True
            and _text(item.get("fetch_status")).casefold() == "fetched"
            and _text(item.get("content_hash"))
            and _text(item.get("source_url"))
        ), "") or next((
            _text(item.get("source_url")) for item in _manufacturer_evidence_records(scoped)
            if _text(item.get("source_url"))
        ), "")
        if target_source:
            scoped["proof_task_target_source_url"] = target_source
        result = self.resolve_evidence(
            scoped, force=False, evidence_scope_override="identity_document", escalation=""
        )
        result.pop("proof_task_existing_source_only", None)
        result.pop("proof_task_bind_only", None)
        result.pop("proof_task_target_source_url", None)
        if not _known_bound_document(result):
            # The executor did real binding work but could not prove exact/family
            # identity. Preserve the fetched source/hash and report a typed failure;
            # never silently rediscover or pretend this DAG node succeeded.
            result["proof_task_failed"] = "IDENTITY_BINDING_FAILED"
            result["proof_task_failed_for"] = "BIND_DOCUMENT_IDENTITY"
        else:
            result.pop("proof_task_failed", None)
            result.pop("proof_task_failed_for", None)
        return _rehydrate_official_sources(result)

    def _strict_extraction(self, candidate: Mapping[str, Any], evidence_types: Sequence[str], proof_task: str, *, force: bool = False, escalation: str = "") -> dict[str, Any]:
        candidate = _rehydrate_official_sources(candidate)
        # EXTRACT_* is a strict DAG node. It may consume already fetched *and*
        # identity-bound authoritative content only. It cannot silently fall back
        # into FETCH/FIND/manufacturer/product discovery.
        if not _known_fetched_document(candidate):
            result = deepcopy(dict(candidate))
            result["proof_prerequisite_missing"] = "FETCH_DOCUMENT"
            result["proof_prerequisite_for"] = proof_task
            return result
        if not _known_bound_document(candidate):
            result = deepcopy(dict(candidate))
            result["proof_prerequisite_missing"] = "BIND_DOCUMENT_IDENTITY"
            result["proof_prerequisite_for"] = proof_task
            return result
        scoped = deepcopy(dict(candidate))
        scoped["proof_task_existing_source_only"] = True
        target_source = next((
            _text(item.get("source_url")) for item in _manufacturer_evidence_records(scoped)
            if _text(item.get("identity_binding")) in {"exact_product", "product_family_variant"}
            and _text(item.get("content_hash") or item.get("document_hash"))
            and _text(item.get("source_url"))
        ), "")
        if target_source:
            scoped["proof_task_target_source_url"] = target_source
        result = self.resolve_evidence(
            scoped, force=False, evidence_scope_override="identity_electrical",
            targeted_evidence_types=list(evidence_types), escalation="",
        )
        result.pop("proof_prerequisite_missing", None)
        result.pop("proof_prerequisite_for", None)
        result.pop("proof_task_existing_source_only", None)
        result.pop("proof_task_target_source_url", None)
        return _rehydrate_official_sources(result)

    def resolve_rating_evidence(self, candidate: Mapping[str, Any], *, force: bool = False, escalation: str = "") -> dict[str, Any]:
        """Extract ratings strictly from already-bound authoritative content."""
        return self._strict_extraction(candidate, ["rating_facts"], "EXTRACT_RATINGS", force=force, escalation=escalation)

    def resolve_interface_evidence(self, candidate: Mapping[str, Any], *, force: bool = False, escalation: str = "") -> dict[str, Any]:
        """Extract interface facts strictly from already-bound authoritative content."""
        return self._strict_extraction(candidate, ["interface_facts"], "EXTRACT_INTERFACE", force=force, escalation=escalation)

    def resolve_package_evidence(self, candidate: Mapping[str, Any], *, force: bool = False, escalation: str = "") -> dict[str, Any]:
        """Extract package/pin facts strictly from already-bound authoritative content."""
        return self._strict_extraction(candidate, ["pin_facts"], "VERIFY_PACKAGE", force=force, escalation=escalation)


    def resolve_terminal_evidence(
        self,
        candidate: Mapping[str, Any],
        *,
        force: bool = False,
        required_fields: Sequence[str] | None = None,
        unresolved_surfaces: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Hydrate only pin/connector evidence for an already-selected identity."""
        from schematic_evidence import resolve_terminal_evidence as resolve_selected_terminal_evidence

        component_id = _text(candidate.get("component_id") or candidate.get("id"))
        self._check_deadline("physical terminal evidence resolution")
        self._emit("terminal_evidence", f"Resolving physical terminal evidence for {component_id or _text(candidate.get('exact_part'))}", component_id=component_id)
        documentation = {
            "manufacturer": _text(candidate.get("manufacturer")),
            "mpn": _text(candidate.get("mpn")),
            "datasheet_url": _text(candidate.get("datasheet_url")),
            "manufacturer_product_url": _text(
                candidate.get("manufacturer_product_url")
                or candidate.get("official_product_url")
                or candidate.get("product_url")
            ),
        }
        material = {
            **deepcopy(dict(candidate)),
            "id": _text(candidate.get("id") or candidate.get("component_id") or candidate.get("mpn") or candidate.get("product_code") or "part_candidate"),
            "name": _text(candidate.get("exact_part") or candidate.get("name") or candidate.get("mpn") or candidate.get("product_code")),
            "exact_part": _text(candidate.get("exact_part") or candidate.get("name") or candidate.get("mpn") or candidate.get("product_code")),
            "manufacturer": documentation["manufacturer"],
            "mpn": documentation["mpn"],
            "documentation": documentation,
            "procurement": deepcopy(candidate.get("procurement") or {}),
            "evidence": deepcopy(candidate.get("evidence") or {}),
            "category": _text(candidate.get("part_type") or candidate.get("implementation_level") or "electrical component"),
            "implementation_level": _text(candidate.get("implementation_level") or candidate.get("module_classification")),
        }
        resolved = resolve_selected_terminal_evidence(
            material,
            force=force,
            required_fields=required_fields,
            unresolved_surfaces=unresolved_surfaces,
            progress_callback=self.progress_callback,
            deadline_monotonic=self.deadline_monotonic,
        )
        result = deepcopy(dict(candidate))
        resolved_documentation = resolved.get("documentation") if isinstance(resolved.get("documentation"), Mapping) else {}
        evidence = resolved.get("evidence") if isinstance(resolved.get("evidence"), Mapping) else {}
        terminal_resolution = (
            resolved.get("terminal_evidence_resolution")
            if isinstance(resolved.get("terminal_evidence_resolution"), Mapping)
            else {}
        )
        result.update({
            "manufacturer": _text(resolved_documentation.get("manufacturer") or result.get("manufacturer")),
            "mpn": _text(resolved_documentation.get("mpn") or result.get("mpn")),
            "datasheet_url": _text(resolved_documentation.get("datasheet_url") or result.get("datasheet_url")),
            "manufacturer_product_url": _text(
                resolved_documentation.get("manufacturer_product_url") or result.get("manufacturer_product_url")
            ),
            "official_product_url": _text(
                resolved_documentation.get("manufacturer_product_url")
                or result.get("official_product_url")
                or result.get("manufacturer_product_url")
            ),
            "evidence": deepcopy(dict(evidence)),
            "evidence_revision": _text(
                resolved.get("evidence_revision")
                or evidence.get("document_hash")
                or result.get("evidence_revision")
                or result.get("datasheet_revision")
            ),
            "terminal_evidence_resolution": deepcopy(dict(terminal_resolution)),
        })
        evidence_ids = [
            str(item).strip()
            for item in result.get("evidence_ids", [])
            if str(item).strip()
        ] if isinstance(result.get("evidence_ids"), Sequence) and not isinstance(result.get("evidence_ids"), (str, bytes)) else []
        document_hash = _text(evidence.get("document_hash"))
        if document_hash:
            evidence_ids.append(
                _stable_evidence_id(
                    result.get("manufacturer"),
                    result.get("mpn") or result.get("product_code") or result.get("exact_part"),
                    document_hash,
                )
            )
        result["evidence_ids"] = list(dict.fromkeys(item for item in evidence_ids if item))
        self._emit("terminal_evidence", f"Physical terminal evidence completed for {component_id or _text(candidate.get('exact_part'))}", component_id=component_id, status="done")
        return result


__all__ = ["ElectricalEvidenceDeadlineExceeded", "ExistingEvidenceProvider", "rehydrate_durable_evidence"]
