"""Typed source semantics for Maverick's hardware knowledge pipeline.

This module deliberately contains no network clients and no product-specific URL
knowledge.  It describes source *candidates* and source-local attempt state only.
Fetching/parsing is owned by evidence providers; product identity is supplied by
:class:`hardware_knowledge.models.PartIdentity`.
"""
from __future__ import annotations

from dataclasses import replace
from enum import Enum
import hashlib
import re
import urllib.parse
from typing import Any, Iterable, Mapping, Sequence

from .models import (
    EvidenceSource,
    PartIdentity,
    SourceAttempt,
    SourceAttemptStatus,
    SourceAuthority,
)


class EvidenceSourceType(str, Enum):
    MANUFACTURER_PRODUCT_PAGE = "manufacturer_product_page"
    MANUFACTURER_DATASHEET = "manufacturer_datasheet"
    MANUFACTURER_ORDERING_TABLE = "manufacturer_ordering_table"
    MANUFACTURER_FAMILY_DOCUMENTATION = "manufacturer_family_documentation"
    MANUFACTURER_REFERENCE_MANUAL = "manufacturer_reference_manual"
    AUTHORIZED_DISTRIBUTOR = "authorized_distributor"
    TRUSTED_CATALOG = "trusted_catalog"
    OTHER_WEB_SOURCE = "other_web_source"


class SourceDiscoveryMethod(str, Enum):
    MANUFACTURER_SITE = "manufacturer_site"
    MANUFACTURER_LINK = "manufacturer_link"
    MANUFACTURER_REGISTRY = "manufacturer_registry"
    APPROVED_REFERENCE = "approved_reference"
    AUTHORIZED_DISTRIBUTOR = "authorized_distributor"
    TRUSTED_CATALOG = "trusted_catalog"
    GENERAL_WEB = "general_web"
    CACHE_REHYDRATION = "cache_rehydration"
    LEGACY_POINTER = "legacy_pointer"
    UNKNOWN = "unknown"


class SourceIdentityScope(str, Enum):
    EXACT_PRODUCT = "exact_product"
    FAMILY_VARIANT = "family_variant"
    PRODUCT_FAMILY = "product_family"
    ORDERING = "ordering"
    REFERENCE = "reference"
    CATALOG = "catalog"
    UNKNOWN = "unknown"


_SOURCE_TYPE_RANK: dict[str, int] = {
    EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE.value: 900,
    EvidenceSourceType.MANUFACTURER_ORDERING_TABLE.value: 875,
    EvidenceSourceType.MANUFACTURER_DATASHEET.value: 850,
    EvidenceSourceType.MANUFACTURER_FAMILY_DOCUMENTATION.value: 700,
    EvidenceSourceType.MANUFACTURER_REFERENCE_MANUAL.value: 650,
    EvidenceSourceType.AUTHORIZED_DISTRIBUTOR.value: 450,
    EvidenceSourceType.TRUSTED_CATALOG.value: 350,
    EvidenceSourceType.OTHER_WEB_SOURCE.value: 100,
}

_AUTHORITY_RANK: dict[SourceAuthority, int] = {
    SourceAuthority.MANUFACTURER: 220,
    SourceAuthority.STANDARDS_BODY: 200,
    SourceAuthority.USER_PROVIDED: 150,
    SourceAuthority.APPROVED_REFERENCE: 130,
    SourceAuthority.AUTHORIZED_DISTRIBUTOR: 100,
    SourceAuthority.TRUSTED_CATALOG: 70,
    SourceAuthority.THIRD_PARTY: 25,
    SourceAuthority.MODEL: 0,
    SourceAuthority.UNKNOWN: 0,
}

_DISCOVERY_RANK: dict[str, int] = {
    SourceDiscoveryMethod.MANUFACTURER_SITE.value: 70,
    SourceDiscoveryMethod.MANUFACTURER_LINK.value: 65,
    SourceDiscoveryMethod.MANUFACTURER_REGISTRY.value: 60,
    SourceDiscoveryMethod.APPROVED_REFERENCE.value: 45,
    SourceDiscoveryMethod.AUTHORIZED_DISTRIBUTOR.value: 35,
    SourceDiscoveryMethod.TRUSTED_CATALOG.value: 20,
    SourceDiscoveryMethod.GENERAL_WEB.value: 5,
    SourceDiscoveryMethod.LEGACY_POINTER.value: -10,
    # A cache is useful as a seed but must not win forever merely because it was
    # persisted earlier or carried an old numeric score.
    SourceDiscoveryMethod.CACHE_REHYDRATION.value: -35,
    SourceDiscoveryMethod.UNKNOWN.value: -20,
}

_SCOPE_RANK: dict[str, int] = {
    SourceIdentityScope.EXACT_PRODUCT.value: 80,
    SourceIdentityScope.ORDERING.value: 75,
    SourceIdentityScope.FAMILY_VARIANT.value: 60,
    SourceIdentityScope.PRODUCT_FAMILY.value: 40,
    SourceIdentityScope.REFERENCE.value: 25,
    SourceIdentityScope.CATALOG.value: 15,
    SourceIdentityScope.UNKNOWN.value: 0,
}

_EXPECTED_CLAIMS: dict[str, tuple[str, ...]] = {
    EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE.value: (
        "identity",
        "product_family",
        "variant_attributes",
        "commercial_status",
    ),
    EvidenceSourceType.MANUFACTURER_DATASHEET.value: (
        "identity",
        "electrical_ratings",
        "interfaces",
        "terminals",
        "package",
        "support_requirements",
    ),
    EvidenceSourceType.MANUFACTURER_ORDERING_TABLE.value: (
        "exact_orderable_identity",
        "package_variant",
        "variant_attributes",
    ),
    EvidenceSourceType.MANUFACTURER_FAMILY_DOCUMENTATION.value: (
        "product_family",
        "family_variant",
        "family_ratings",
    ),
    EvidenceSourceType.MANUFACTURER_REFERENCE_MANUAL.value: (
        "interfaces",
        "behavior",
        "registers",
        "support_requirements",
    ),
    EvidenceSourceType.AUTHORIZED_DISTRIBUTOR.value: (
        "identity_corroboration",
        "manufacturer_document_links",
        "procurement",
    ),
    EvidenceSourceType.TRUSTED_CATALOG.value: (
        "identity_corroboration",
        "specification_discovery",
        "procurement",
    ),
    EvidenceSourceType.OTHER_WEB_SOURCE.value: ("discovery",),
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).casefold()).strip("_")


def normalize_source_url(value: Any) -> str:
    """Return a stable HTTP(S) URL without fragments or tracking parameters.

    Query parameters are preserved because some manufacturer catalog URLs use
    them as part of the product identity. Only common analytics parameters are
    removed; source resolution must not accidentally collapse two orderable URLs.
    """
    raw = _text(value)
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return ""
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
        return ""
    host = parsed.hostname.casefold().strip(".")
    if parsed.port:
        host = f"{host}:{parsed.port}"
    query_items = []
    for key, val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        if key.casefold().startswith("utm_") or key.casefold() in {"gclid", "fbclid"}:
            continue
        query_items.append((key, val))
    query = urllib.parse.urlencode(query_items, doseq=True)
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    return urllib.parse.urlunparse((parsed.scheme.casefold(), host, path, "", query, ""))


def source_id_for_url(url: Any) -> str:
    canonical = normalize_source_url(url)
    if not canonical:
        return ""
    return f"source_{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:20]}"


def _source_type_token(value: Any) -> str:
    token = _token(value)
    aliases = {
        "product_page": EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE.value,
        "manufacturer_product_page": EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE.value,
        "official_product_page": EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE.value,
        "html": EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE.value,
        "datasheet": EvidenceSourceType.MANUFACTURER_DATASHEET.value,
        "manufacturer_datasheet": EvidenceSourceType.MANUFACTURER_DATASHEET.value,
        "pdf": EvidenceSourceType.MANUFACTURER_DATASHEET.value,
        "ordering_table": EvidenceSourceType.MANUFACTURER_ORDERING_TABLE.value,
        "manufacturer_ordering_table": EvidenceSourceType.MANUFACTURER_ORDERING_TABLE.value,
        "family_documentation": EvidenceSourceType.MANUFACTURER_FAMILY_DOCUMENTATION.value,
        "manufacturer_family_documentation": EvidenceSourceType.MANUFACTURER_FAMILY_DOCUMENTATION.value,
        "reference_manual": EvidenceSourceType.MANUFACTURER_REFERENCE_MANUAL.value,
        "manufacturer_reference_manual": EvidenceSourceType.MANUFACTURER_REFERENCE_MANUAL.value,
        "authorized_distributor": EvidenceSourceType.AUTHORIZED_DISTRIBUTOR.value,
        "distributor": EvidenceSourceType.AUTHORIZED_DISTRIBUTOR.value,
        "trusted_catalog": EvidenceSourceType.TRUSTED_CATALOG.value,
        "catalog": EvidenceSourceType.TRUSTED_CATALOG.value,
        "other_web": EvidenceSourceType.OTHER_WEB_SOURCE.value,
        "other_web_source": EvidenceSourceType.OTHER_WEB_SOURCE.value,
        "web": EvidenceSourceType.OTHER_WEB_SOURCE.value,
    }
    return aliases.get(token, token)


def infer_source_type(
    url: Any,
    *,
    title: Any = "",
    authority: SourceAuthority = SourceAuthority.UNKNOWN,
    provider: Any = "",
    hinted_type: Any = "",
) -> EvidenceSourceType:
    """Infer only a generic document class; never infer a product identity."""
    token = _source_type_token(hinted_type)
    if token:
        try:
            hinted = EvidenceSourceType(token)
        except ValueError:
            hinted = None
        if hinted is not None:
            # Generic ``html``/``pdf`` hints above are manufacturer-specific only
            # when the authority actually says manufacturer.
            if authority is SourceAuthority.MANUFACTURER:
                return hinted
            if hinted in {
                EvidenceSourceType.AUTHORIZED_DISTRIBUTOR,
                EvidenceSourceType.TRUSTED_CATALOG,
                EvidenceSourceType.OTHER_WEB_SOURCE,
            }:
                return hinted

    provider_token = _token(provider)
    if authority is SourceAuthority.AUTHORIZED_DISTRIBUTOR or provider_token in {"digikey", "mouser", "authorized_distributor"}:
        return EvidenceSourceType.AUTHORIZED_DISTRIBUTOR
    if authority is SourceAuthority.TRUSTED_CATALOG or provider_token in {"octopart", "nexar_octopart", "trusted_catalog"}:
        return EvidenceSourceType.TRUSTED_CATALOG
    if authority is not SourceAuthority.MANUFACTURER:
        return EvidenceSourceType.OTHER_WEB_SOURCE

    canonical = normalize_source_url(url)
    parsed = urllib.parse.urlparse(canonical)
    haystack = f"{urllib.parse.unquote(parsed.path)} {parsed.query} {_text(title)}".casefold()
    is_pdf = parsed.path.casefold().endswith(".pdf") or ".pdf " in haystack
    if re.search(r"\border(?:ing|able)?\b|ordering[-_ ]?(?:guide|table|information)|order[-_ ]?code", haystack):
        return EvidenceSourceType.MANUFACTURER_ORDERING_TABLE
    if re.search(r"reference[-_ ]?manual|programming[-_ ]?manual|technical[-_ ]?reference", haystack):
        return EvidenceSourceType.MANUFACTURER_REFERENCE_MANUAL
    if re.search(r"family|series|portfolio|selection[-_ ]?guide", haystack) and not re.search(r"datasheet", haystack):
        return EvidenceSourceType.MANUFACTURER_FAMILY_DOCUMENTATION
    if is_pdf or re.search(r"datasheet|data[-_ ]?sheet|specification[-_ ]?sheet|technical[-_ ]?data", haystack):
        return EvidenceSourceType.MANUFACTURER_DATASHEET
    return EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE


def expected_claims_for(source_type: Any) -> tuple[str, ...]:
    token = _source_type_token(source_type)
    return _EXPECTED_CLAIMS.get(token, ("discovery",))


def identity_scope_for(identity: PartIdentity | None, source_type: Any) -> SourceIdentityScope:
    token = _source_type_token(source_type)
    if token == EvidenceSourceType.MANUFACTURER_ORDERING_TABLE.value:
        return SourceIdentityScope.ORDERING
    if token == EvidenceSourceType.MANUFACTURER_REFERENCE_MANUAL.value:
        return SourceIdentityScope.REFERENCE
    if token == EvidenceSourceType.AUTHORIZED_DISTRIBUTOR.value or token == EvidenceSourceType.TRUSTED_CATALOG.value:
        return SourceIdentityScope.CATALOG
    if identity is None:
        return SourceIdentityScope.UNKNOWN
    mode = identity.mode.value
    if mode in {"EXACT_MPN", "MANUFACTURER_PRODUCT_NUMBER", "CATALOG_SKU"}:
        return SourceIdentityScope.EXACT_PRODUCT
    if mode == "ORDERING_TABLE":
        return SourceIdentityScope.ORDERING
    if mode == "FAMILY_VARIANT":
        return SourceIdentityScope.FAMILY_VARIANT
    if identity.product_family:
        return SourceIdentityScope.PRODUCT_FAMILY
    return SourceIdentityScope.UNKNOWN


def canonical_attempt_status(value: SourceAttemptStatus | str | None) -> SourceAttemptStatus:
    if isinstance(value, SourceAttemptStatus):
        status = value
    else:
        token = _text(value).upper()
        try:
            status = SourceAttemptStatus(token)
        except ValueError:
            token = _token(value)
            if token in {"not_fetched", "pending", "discovered", "found", "unknown", ""}:
                return SourceAttemptStatus.UNTRIED
            if token in {"fetch_failed", "failed", "error"}:
                return SourceAttemptStatus.EXHAUSTED
            return SourceAttemptStatus.UNTRIED
    if status in {SourceAttemptStatus.DISCOVERED, SourceAttemptStatus.UNKNOWN}:
        return SourceAttemptStatus.UNTRIED
    if status is SourceAttemptStatus.FAILED:
        return SourceAttemptStatus.EXHAUSTED
    if status is SourceAttemptStatus.REJECTED:
        return SourceAttemptStatus.IDENTITY_MISMATCH
    return status


def _authority_from_legacy(value: Any, *, domain_trusted: bool = False) -> SourceAuthority:
    token = _token(value)
    if domain_trusted or token in {
        "manufacturer", "manufacturer_datasheet", "manufacturer_source_candidate",
        "manufacturer_technical", "first_party", "official",
    }:
        return SourceAuthority.MANUFACTURER
    if token in {"authorized_distributor", "distributor", "digikey", "mouser"}:
        return SourceAuthority.AUTHORIZED_DISTRIBUTOR
    if token in {"trusted_catalog", "catalog", "octopart", "nexar_octopart"}:
        return SourceAuthority.TRUSTED_CATALOG
    if token in {"approved_reference", "approved_reference_design", "reference_design"}:
        return SourceAuthority.APPROVED_REFERENCE
    if token in {"user", "user_provided", "user_verified"}:
        return SourceAuthority.USER_PROVIDED
    if token in {"model", "llm"}:
        return SourceAuthority.MODEL
    if token:
        return SourceAuthority.THIRD_PARTY
    return SourceAuthority.UNKNOWN


def _discovery_method(value: Any, *, provider: Any = "", cached: bool = False) -> str:
    if cached:
        return SourceDiscoveryMethod.CACHE_REHYDRATION.value
    token = _token(value)
    aliases = {
        "manufacturer_site": SourceDiscoveryMethod.MANUFACTURER_SITE.value,
        "native_manufacturer": SourceDiscoveryMethod.MANUFACTURER_SITE.value,
        "manufacturer_html_link": SourceDiscoveryMethod.MANUFACTURER_LINK.value,
        "linked_document": SourceDiscoveryMethod.MANUFACTURER_LINK.value,
        "manufacturer_registry": SourceDiscoveryMethod.MANUFACTURER_REGISTRY.value,
        "approved_reference": SourceDiscoveryMethod.APPROVED_REFERENCE.value,
        "approved_reference_corpus": SourceDiscoveryMethod.APPROVED_REFERENCE.value,
        "authorized_distributor": SourceDiscoveryMethod.AUTHORIZED_DISTRIBUTOR.value,
        "trusted_catalog": SourceDiscoveryMethod.TRUSTED_CATALOG.value,
        "general_web": SourceDiscoveryMethod.GENERAL_WEB.value,
        "general_web_search": SourceDiscoveryMethod.GENERAL_WEB.value,
        "cache": SourceDiscoveryMethod.CACHE_REHYDRATION.value,
        "cache_rehydration": SourceDiscoveryMethod.CACHE_REHYDRATION.value,
        "legacy_pointer": SourceDiscoveryMethod.LEGACY_POINTER.value,
    }
    if token in aliases:
        return aliases[token]
    provider_token = _token(provider)
    if provider_token in {"digikey", "mouser"}:
        return SourceDiscoveryMethod.AUTHORIZED_DISTRIBUTOR.value
    if provider_token in {"octopart", "nexar_octopart"}:
        return SourceDiscoveryMethod.TRUSTED_CATALOG.value
    if provider_token in {"approved_reference_corpus"}:
        return SourceDiscoveryMethod.APPROVED_REFERENCE.value
    return SourceDiscoveryMethod.UNKNOWN.value


def legacy_status(record: Mapping[str, Any]) -> SourceAttemptStatus:
    explicit = _text(record.get("source_status") or record.get("status")).upper()
    if explicit:
        try:
            return canonical_attempt_status(SourceAttemptStatus(explicit))
        except ValueError:
            pass
    fetch_status = _token(record.get("fetch_status"))
    failure = _text(record.get("failure") or record.get("terminal_failure_reason")).upper()
    if fetch_status == "fetched":
        if _text(record.get("identity_binding")):
            return SourceAttemptStatus.PARSED
        return SourceAttemptStatus.FETCHED
    if failure == "IDENTITY_BINDING_FAILED":
        return SourceAttemptStatus.IDENTITY_MISMATCH
    if failure == "FETCH_TIMEOUT" or "TIMEOUT" in failure:
        return SourceAttemptStatus.TIMEOUT
    if failure in {"FETCH_FORBIDDEN", "HTTP_403", "FORBIDDEN"}:
        return SourceAttemptStatus.FORBIDDEN
    if failure in {"FETCH_NOT_FOUND", "HTTP_404", "NOT_FOUND"}:
        return SourceAttemptStatus.NOT_FOUND
    if failure in {"PROVIDER_EXHAUSTED", "DOCUMENT_PARSE_FAILED", "EVIDENCE_RECORD_REJECTED", "INVALID_URL", "UNTRUSTED_DOMAIN"}:
        return SourceAttemptStatus.EXHAUSTED
    if fetch_status in {"", "not_fetched", "pending"}:
        return SourceAttemptStatus.UNTRIED
    if fetch_status == "fetch_failed":
        return SourceAttemptStatus.EXHAUSTED
    return SourceAttemptStatus.UNTRIED


def source_from_legacy(
    record: Mapping[str, Any],
    *,
    identity: PartIdentity | None = None,
    default_manufacturer: str = "",
    cached: bool = False,
) -> EvidenceSource | None:
    url = normalize_source_url(
        record.get("source_url")
        or record.get("url")
        or record.get("datasheet_url")
        or record.get("manufacturer_product_url")
    )
    if not url:
        return None
    domain_trusted = record.get("domain_trusted") is True or record.get("verified_domain") is True
    authority = _authority_from_legacy(
        record.get("authority") or record.get("authority_tier") or record.get("source_kind") or record.get("source_type"),
        domain_trusted=domain_trusted,
    )
    manufacturer = _text(record.get("manufacturer") or default_manufacturer)
    provider = _text(record.get("provider") or record.get("source_provider") or record.get("discovered_by"))
    discovery = _discovery_method(
        record.get("discovery_method") or record.get("discovery_kind") or record.get("discovery_stage"),
        provider=provider,
        cached=cached,
    )
    source_type = infer_source_type(
        url,
        title=record.get("title"),
        authority=authority,
        provider=provider,
        hinted_type=record.get("source_type"),
    )
    raw_expected = record.get("expected_claims")
    if isinstance(raw_expected, str):
        expected_values = (raw_expected,)
    elif isinstance(raw_expected, Sequence):
        expected_values = tuple(raw_expected)
    else:
        expected_values = expected_claims_for(source_type.value)
    expected = tuple(_text(item) for item in expected_values if _text(item))
    scope = _text(record.get("source_identity_scope") or record.get("identity_scope")) or identity_scope_for(identity, source_type.value).value
    source = EvidenceSource(
        source_id=_text(record.get("source_id")) or source_id_for_url(url),
        uri=url,
        source_type=source_type.value,
        authority=authority,
        manufacturer=manufacturer,
        publisher=_text(record.get("publisher") or manufacturer),
        expected_claims=expected,
        discovery_method=discovery,
        identity_scope=scope,
        ranking=0,
        status=legacy_status(record),
        authority_verified=bool(domain_trusted or record.get("authority_verified") is True or record.get("source_authority_verified") is True),
        trust_basis=_text(record.get("manufacturer_trust_basis") or record.get("trust_basis")),
        discovered_by=provider,
    )
    return replace(source, ranking=compute_source_ranking(source, identity))


def source_to_legacy(source: EvidenceSource) -> dict[str, Any]:
    status = canonical_attempt_status(source.status)
    fetch_status = "not_fetched"
    failure = ""
    if status in {SourceAttemptStatus.FETCHED, SourceAttemptStatus.PARSED}:
        fetch_status = "fetched"
    elif status is SourceAttemptStatus.TIMEOUT:
        fetch_status, failure = "fetch_failed", "FETCH_TIMEOUT"
    elif status is SourceAttemptStatus.FORBIDDEN:
        fetch_status, failure = "fetch_failed", "FETCH_FORBIDDEN"
    elif status is SourceAttemptStatus.NOT_FOUND:
        fetch_status, failure = "fetch_failed", "FETCH_NOT_FOUND"
    elif status is SourceAttemptStatus.IDENTITY_MISMATCH:
        fetch_status, failure = "fetch_failed", "IDENTITY_BINDING_FAILED"
    elif status is SourceAttemptStatus.EXHAUSTED:
        fetch_status, failure = "fetch_failed", "PROVIDER_EXHAUSTED"
    return {
        "source_id": source.source_id,
        "source_url": source.url,
        "source_type": source.source_type,
        "authority": source.authority.value.casefold(),
        "manufacturer": source.manufacturer or source.publisher,
        "expected_claims": list(source.expected_claims),
        "discovery_method": source.discovery_method,
        "source_identity_scope": source.identity_scope,
        "source_ranking": int(source.ranking),
        "source_status": status.value,
        "fetch_status": fetch_status,
        "failure": failure,
        "domain_trusted": bool(source.authority is SourceAuthority.MANUFACTURER and source.authority_verified),
        "authority_verified": source.authority_verified,
        "manufacturer_trust_basis": source.trust_basis,
        "source_provider": source.discovered_by,
    }


def compute_source_ranking(source: EvidenceSource, identity: PartIdentity | None = None) -> int:
    source_type = _source_type_token(source.source_type)
    discovery = _token(source.discovery_method)
    # _token turns enum values into the same snake-case form used by the maps.
    score = _SOURCE_TYPE_RANK.get(source_type, 100)
    score += _AUTHORITY_RANK.get(source.authority, 0)
    score += _DISCOVERY_RANK.get(discovery, -20)
    score += _SCOPE_RANK.get(_token(source.identity_scope), 0)
    if source.authority_verified:
        score += 35
    # A manufacturer source claiming a different manufacturer must not be boosted
    # merely by first-party-looking metadata. Identity merge/binding will decide
    # whether it is usable; source discovery stays conservative.
    if identity is not None:
        expected_manufacturer = _token(identity.canonical_manufacturer or identity.manufacturer)
        actual_manufacturer = _token(source.manufacturer or source.publisher)
        if expected_manufacturer and actual_manufacturer and expected_manufacturer != actual_manufacturer:
            score -= 300
    return int(score)


def _authority_score(source: EvidenceSource) -> tuple[int, int]:
    return (_AUTHORITY_RANK.get(source.authority, 0), 1 if source.authority_verified else 0)


def _method_score(source: EvidenceSource) -> int:
    return _DISCOVERY_RANK.get(_token(source.discovery_method), -20)


def _type_score(source: EvidenceSource) -> int:
    return _SOURCE_TYPE_RANK.get(_source_type_token(source.source_type), 100)


def _scope_score(source: EvidenceSource) -> int:
    return _SCOPE_RANK.get(_token(source.identity_scope), 0)


def _status_strength(status: SourceAttemptStatus) -> int:
    canonical = canonical_attempt_status(status)
    return {
        SourceAttemptStatus.UNTRIED: 0,
        SourceAttemptStatus.TIMEOUT: 20,
        SourceAttemptStatus.EXHAUSTED: 30,
        SourceAttemptStatus.NOT_FOUND: 35,
        SourceAttemptStatus.FORBIDDEN: 35,
        SourceAttemptStatus.IDENTITY_MISMATCH: 40,
        SourceAttemptStatus.FETCHED: 70,
        SourceAttemptStatus.PARSED: 80,
    }.get(canonical, 0)


def merge_same_source(left: EvidenceSource, right: EvidenceSource, *, identity: PartIdentity | None = None) -> EvidenceSource:
    """Monotonically merge metadata for one URL.

    Lower-authority web/catalog metadata can add non-conflicting expected-claim
    hints, but it can never overwrite manufacturer authority, manufacturer name,
    source type, or stronger discovery provenance for the same URL.
    """
    if normalize_source_url(left.url) != normalize_source_url(right.url):
        raise ValueError("merge_same_source requires the same canonical URL")
    stronger_authority = right if _authority_score(right) > _authority_score(left) else left
    stronger_type = right if _type_score(right) > _type_score(left) else left
    stronger_method = right if _method_score(right) > _method_score(left) else left
    stronger_scope = right if _scope_score(right) > _scope_score(left) else left
    stronger_status = right if _status_strength(right.status) > _status_strength(left.status) else left
    attempts: list[SourceAttempt] = []
    seen_attempts: set[str] = set()
    for attempt in (*left.attempts, *right.attempts):
        if attempt.attempt_id in seen_attempts:
            continue
        seen_attempts.add(attempt.attempt_id)
        attempts.append(attempt)
    claims = tuple(dict.fromkeys((*left.expected_claims, *right.expected_claims)))
    manufacturer = stronger_authority.manufacturer or stronger_authority.publisher or left.manufacturer or right.manufacturer
    publisher = stronger_authority.publisher or manufacturer
    merged = EvidenceSource(
        source_id=left.source_id or right.source_id or source_id_for_url(left.url),
        uri=normalize_source_url(left.url),
        source_type=stronger_type.source_type,
        authority=stronger_authority.authority,
        manufacturer=manufacturer,
        publisher=publisher,
        expected_claims=claims,
        discovery_method=stronger_method.discovery_method,
        identity_scope=stronger_scope.identity_scope,
        ranking=0,
        status=canonical_attempt_status(stronger_status.status),
        attempts=tuple(attempts),
        authority_verified=stronger_authority.authority_verified,
        trust_basis=stronger_authority.trust_basis or stronger_method.trust_basis,
        discovered_by=stronger_method.discovered_by or stronger_authority.discovered_by,
    )
    return replace(merged, ranking=compute_source_ranking(merged, identity))


def rank_sources(identity: PartIdentity | None, sources: Iterable[EvidenceSource]) -> list[EvidenceSource]:
    by_url: dict[str, EvidenceSource] = {}
    for source in sources:
        url = normalize_source_url(source.url)
        if not url:
            continue
        normalized = replace(
            source,
            uri=url,
            source_id=source.source_id or source_id_for_url(url),
            status=canonical_attempt_status(source.status),
            expected_claims=source.expected_claims or expected_claims_for(source.source_type),
            identity_scope=source.identity_scope or identity_scope_for(identity, source.source_type).value,
        )
        normalized = replace(normalized, ranking=compute_source_ranking(normalized, identity))
        prior = by_url.get(url)
        by_url[url] = merge_same_source(prior, normalized, identity=identity) if prior else normalized

    def bucket(source: EvidenceSource) -> int:
        status = canonical_attempt_status(source.status)
        if status is SourceAttemptStatus.UNTRIED:
            return 0
        if status is SourceAttemptStatus.TIMEOUT:
            return 1
        if status in {SourceAttemptStatus.FETCHED, SourceAttemptStatus.PARSED}:
            return 2
        return 3

    return sorted(by_url.values(), key=lambda source: (bucket(source), -source.ranking, source.url))


def next_source_for_fetch(
    sources: Sequence[EvidenceSource],
    *,
    excluded_urls: Iterable[str] = (),
) -> EvidenceSource | None:
    """Select one source without allowing source-A failure to suppress source B."""
    excluded = {normalize_source_url(value) for value in excluded_urls if normalize_source_url(value)}
    ranked = list(sources)
    # First pass is *only* never-attempted sources. A timeout on the highest-ranked
    # source therefore cannot starve any other source in the set.
    for desired in (SourceAttemptStatus.UNTRIED, SourceAttemptStatus.TIMEOUT):
        eligible = [
            source for source in ranked
            if normalize_source_url(source.url) not in excluded
            and canonical_attempt_status(source.status) is desired
        ]
        if eligible:
            return sorted(eligible, key=lambda source: (-source.ranking, source.url))[0]
    return None


def _attempt_id(source: EvidenceSource, status: SourceAttemptStatus, *, operation: str, provider: str, error_type: str, error_message: str) -> str:
    payload = "|".join((source.source_id, status.value, operation, provider, error_type, error_message))
    return f"attempt_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:20]}"


def with_source_attempt(
    source: EvidenceSource,
    status: SourceAttemptStatus,
    *,
    operation: str = "",
    provider: str = "",
    error_type: str = "",
    error_message: str = "",
    started_at: str = "",
    completed_at: str = "",
) -> EvidenceSource:
    canonical = canonical_attempt_status(status)
    attempt = SourceAttempt(
        attempt_id=_attempt_id(
            source, canonical, operation=operation, provider=provider,
            error_type=error_type, error_message=error_message,
        ),
        status=canonical,
        source_id=source.source_id,
        provider=_text(provider),
        operation=_text(operation),
        started_at=_text(started_at),
        completed_at=_text(completed_at),
        error_type=_text(error_type),
        error_message=_text(error_message)[:500],
    )
    attempts = (*source.attempts, attempt)
    return replace(source, status=canonical, attempts=attempts)


__all__ = [
    "EvidenceSourceType",
    "SourceDiscoveryMethod",
    "SourceIdentityScope",
    "canonical_attempt_status",
    "compute_source_ranking",
    "expected_claims_for",
    "identity_scope_for",
    "infer_source_type",
    "legacy_status",
    "merge_same_source",
    "next_source_for_fetch",
    "normalize_source_url",
    "rank_sources",
    "source_from_legacy",
    "source_id_for_url",
    "source_to_legacy",
    "with_source_attempt",
]
