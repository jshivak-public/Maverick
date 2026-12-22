"""Evidence-backed schematic review pipeline.

The immediate architecture-to-schematic converter remains deterministic. This
module resolves component documentation asynchronously, caches exact datasheet
content by hash, asks an LLM only for semantic review, and returns a typed patch
that cannot control geometry.
"""

from __future__ import annotations

import hashlib
import html
from html.parser import HTMLParser
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, MutableMapping, Sequence

import fitz
from flask import Blueprint, Response, jsonify, request, stream_with_context

from error_handling import frontend_safe_error, log_backend_exception
from document_upload import attachment_context, attachment_evidence_records
from evidence_contract import (
    extract_battery_ratings,
    implementation_class_for_material,
    normalize_documentation,
    normalize_evidence,
    normalize_implementation_evidence,
    normalize_procurement,
    salvage_legacy_material_evidence,
    terminal_contract_fields,
)
from llm import call_llm_json, parse_json_from_llm
from security import current_demo_subject
from electrical_design.manufacturer_registry import get_manufacturer_registry
from manufacturer_adapters import (
    get_manufacturer_adapter_for_url,
    source_candidates_for,
)
from electrical_design.evidence_diagnostics import (
    count_extracted_facts,
    error_diagnostic_details,
    new_evidence_attempt_diagnostic,
)
from electrical_design.native_evidence import get_native_evidence_store
from electrical_design.authoritative_evidence_cache import get_authoritative_evidence_cache
from electrical_design.official_source_candidate_cache import get_official_source_candidate_cache
from electrical_design.hardware_evidence_research import (
    CallbackDiscoveryProvider,
    CallbackFetchProvider,
    CallbackSearchProvider,
    HardwareEvidenceResearchService,
    PlaywrightHeadlessBrowserProvider,
    ResearchHit,
    SourceAuthorityTier,
)
from hardware_knowledge.models import EvidenceDocument, PartIdentity, SourceAttemptStatus, SourceAuthority, thaw_value
from hardware_knowledge.sources import EvidenceSourceType, identity_scope_for, source_from_legacy, source_to_legacy, with_source_attempt
from hardware_knowledge.adapters import evidence_document_to_legacy, part_identity_from_legacy
from hardware_knowledge.evidence_scope import scope_battery_ratings
from hardware_knowledge.evidence_ingestion import (
    binding_allows_authoritative_promotion,
    binding_from_match,
    evidence_identity_binding_to_dict,
    get_evidence_document_store,
)
from product_identity import match_manufacturer_document, normalize_part_identity

schematic_evidence_bp = Blueprint("schematic_evidence", __name__)
LOGGER = logging.getLogger("maverick.backend")


def _stream_packet(payload: Mapping[str, Any]) -> str:
    return json.dumps(dict(payload), ensure_ascii=False, default=str) + "\n"


def _review_payload(body: Mapping[str, Any], progress=None) -> Dict[str, Any]:
    if configured_mode() == "off":
        return {"status": "disabled", "mode": "off", "patch": {"pin_patches": [], "support_requirements": [], "verification_issues": []}}
    materials = body.get("materials") or []
    job_id = _text(body.get("job_id") or body.get("jobId"))
    if job_id:
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if _job_visible_to_current_demo(job) and job.get("status") == "complete" and isinstance(job.get("result"), Mapping):
                materials = job["result"].get("materials") or materials
    if bool(body.get("resolve", True)):
        if progress:
            progress("Resolving exact components and manufacturer documentation")
        resolution = resolve_material_evidence(
            materials,
            force=bool(body.get("force")),
            schematic_state=body.get("schematic_state") or body.get("schematicState") or {},
            source_graph=body.get("source_graph") or body.get("sourceGraph") or {},
        )
        materials = resolution.get("materials") or materials
        if progress:
            counts = resolution.get("counts") or {}
            progress(
                f"Evidence resolution complete: {int(counts.get('parsed_datasheets') or 0)} parsed datasheet(s), "
                f"{int(counts.get('unresolved') or 0)} unresolved item(s)"
            )
    else:
        resolution = {"status": "skipped", "materials": materials}
    if progress:
        progress("Reviewing validator findings against the resolved evidence")
    review = semantic_schematic_review(
        body.get("schematic_state") or body.get("schematicState") or {},
        materials,
        body.get("validation_summary") or body.get("validationSummary") or {},
        _text(body.get("instruction")),
        body.get("attachments") or [],
    )
    if progress:
        progress("Evidence-backed review complete; preparing the typed patch")
    return {**review, "resolution": resolution, "materials": materials}

VALID_MODES = {"off", "async", "blocking"}
CACHE_ROOT = Path(__file__).resolve().parent / ".maverick_cache" / "schematic_evidence"
CACHE_ROOT.mkdir(parents=True, exist_ok=True)
RESULT_CACHE = CACHE_ROOT / "results"
DOCUMENT_CACHE = CACHE_ROOT / "documents"
FACT_CACHE = CACHE_ROOT / "facts"
RESULT_CACHE.mkdir(parents=True, exist_ok=True)
DOCUMENT_CACHE.mkdir(parents=True, exist_ok=True)
FACT_CACHE.mkdir(parents=True, exist_ok=True)

EVIDENCE_FACT_CACHE_VERSION = "8"
EVIDENCE_TASK_MAX_PAGES = max(1, min(8, int(os.getenv("SCHEMATIC_EVIDENCE_TASK_MAX_PAGES", "4"))))
EVIDENCE_TASK_PAGE_CHARS = max(1200, min(6000, int(os.getenv("SCHEMATIC_EVIDENCE_TASK_PAGE_CHARS", "3200"))))
EVIDENCE_TASK_TOTAL_CHARS = max(4000, min(24000, int(os.getenv("SCHEMATIC_EVIDENCE_TASK_TOTAL_CHARS", "12000"))))

MAX_DATASHEET_BYTES = int(os.getenv("SCHEMATIC_DATASHEET_MAX_BYTES", str(12 * 1024 * 1024)))
MAX_MATERIALS = int(os.getenv("SCHEMATIC_EVIDENCE_MAX_MATERIALS", "32"))
HTTP_TIMEOUT_SECONDS = float(os.getenv("SCHEMATIC_EVIDENCE_HTTP_TIMEOUT", "6"))
DATASHEET_HTTP_TIMEOUT_SECONDS = max(HTTP_TIMEOUT_SECONDS, float(os.getenv("SCHEMATIC_EVIDENCE_DATASHEET_HTTP_TIMEOUT", "15")))
SUCCESS_CACHE_TTL_SECONDS = int(os.getenv("SCHEMATIC_EVIDENCE_CACHE_TTL_SECONDS", str(7 * 24 * 60 * 60)))
INCOMPLETE_CACHE_TTL_SECONDS = int(os.getenv("SCHEMATIC_EVIDENCE_INCOMPLETE_CACHE_TTL_SECONDS", "600"))
MANUFACTURER_WEB_FALLBACK = str(os.getenv("SCHEMATIC_MANUFACTURER_WEB_FALLBACK", "1") or "1").strip().lower() not in {"0", "false", "off", "no"}
# Electrical Realization needs official product documentation even when the
# legacy post-schematic manufacturer fallback is disabled.  This separate
# switch preserves offline/developer control without making a stale schematic
# setting silently force every primary implementation to remain 0/N unresolved.
ELECTRICAL_PART_OFFICIAL_WEB_LOOKUP = str(
    os.getenv("ELECTRICAL_PART_OFFICIAL_WEB_LOOKUP", "1") or "1"
).strip().lower() not in {"0", "false", "off", "no"}
ELECTRICAL_PART_NATIVE_DISCOVERY = str(
    os.getenv("ELECTRICAL_PART_NATIVE_DISCOVERY", "1") or "1"
).strip().lower() not in {"0", "false", "off", "no"}
ELECTRICAL_PART_NATIVE_CRAWL_MAX_PAGES = max(2, min(24, int(os.getenv("ELECTRICAL_PART_NATIVE_CRAWL_MAX_PAGES", "10"))))
ELECTRICAL_PART_NATIVE_SITEMAP_MAX_URLS = max(100, min(10000, int(os.getenv("ELECTRICAL_PART_NATIVE_SITEMAP_MAX_URLS", "2500"))))

_EXECUTOR = ThreadPoolExecutor(max_workers=max(1, int(os.getenv("SCHEMATIC_EVIDENCE_WORKERS", "2"))))
_JOBS: MutableMapping[str, Dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_ACTIVE_JOB_BY_CACHE: MutableMapping[str, str] = {}

_DIGIKEY_TOKEN_LOCK = threading.Lock()
_DIGIKEY_TOKEN = ""
_DIGIKEY_TOKEN_EXPIRES_AT = 0.0

_NEXAR_TOKEN_LOCK = threading.Lock()
_NEXAR_TOKEN = ""
_NEXAR_TOKEN_EXPIRES_AT = 0.0

_HARDWARE_EVIDENCE_RESEARCH_SERVICE: HardwareEvidenceResearchService | None = None
_HARDWARE_EVIDENCE_RESEARCH_LOCK = threading.Lock()

GEOMETRY_KEYS = {
    "x", "y", "points", "route", "routes", "geometry", "position", "positions",
    "routeLane", "routeSide", "offset", "zoom", "width", "height",
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def configured_mode() -> str:
    mode = _text(os.getenv("SCHEMATIC_EVIDENCE_MODE", "async")).lower()
    return mode if mode in VALID_MODES else "async"


def _json_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _typed_selected_identity(
    material: Mapping[str, Any],
    documentation: Mapping[str, Any] | None = None,
) -> PartIdentity | None:
    merged = deepcopy(dict(material))
    documentation = dict(documentation or normalize_documentation(material.get("documentation"), material))
    merged["documentation"] = documentation
    for key in (
        "manufacturer", "mpn", "manufacturer_product_number", "product_code",
        "product_family", "variant_attributes", "ordering_code", "catalog_sku",
        "identity_mode", "identity_binding_status", "identity_authority",
    ):
        if documentation.get(key) not in (None, "", [], {}):
            merged[key] = documentation.get(key)
    try:
        return part_identity_from_legacy(merged)
    except Exception:
        return None


def _snapshot_fetched_content(
    *,
    source_url: str,
    content: bytes,
    manufacturer: str = "",
    source_type: str,
    authority: SourceAuthority = SourceAuthority.UNKNOWN,
    domain_trusted: bool = False,
    identity: PartIdentity | None = None,
    parser_version: str = "",
    rendered: bool = False,
    provider: str = "schematic_evidence",
    mime_type: str = "",
) -> EvidenceDocument | None:
    """Create the immutable FETCH snapshot used by later legacy stages."""
    source = source_from_legacy({
        "source_url": source_url,
        "source_type": source_type,
        "authority": authority.value.casefold(),
        "manufacturer": manufacturer,
        "domain_trusted": bool(domain_trusted),
        "identity_scope": identity_scope_for(identity, source_type).value,
        "source_provider": provider,
        "fetch_status": "not_fetched",
    }, default_manufacturer=manufacturer)
    if source is None:
        return None
    fetched = with_source_attempt(
        source,
        SourceAttemptStatus.FETCHED,
        operation="fetch_browser" if rendered else "fetch",
        provider=provider,
    )
    attempt = fetched.attempts[-1]
    try:
        return get_evidence_document_store().ingest(
            source,
            content,
            source_attempt_id=attempt.attempt_id,
            mime_type=mime_type,
            parser_version=parser_version,
            rendered=rendered,
            metadata={"legacy_pipeline": True},
        )
    except Exception:
        return None


def _stored_evidence_document(source_url: str, content_hash: str) -> EvidenceDocument | None:
    try:
        return get_evidence_document_store().find_by_source_hash(source_url, content_hash)
    except Exception:
        return None


def _typed_binding_for_match(
    document: EvidenceDocument | None,
    material: Mapping[str, Any],
    documentation: Mapping[str, Any],
    identity_match: Mapping[str, Any],
):
    if document is None:
        return None
    identity = _typed_selected_identity(material, documentation)
    if identity is None:
        return None
    metadata = thaw_value(document.metadata)
    source = source_from_legacy({
        "source_id": document.source_id,
        "source_url": document.source_url,
        "source_type": document.source_type,
        "authority": document.source_authority.value.casefold(),
        "manufacturer": document.manufacturer,
        "domain_trusted": document.source_authority is SourceAuthority.MANUFACTURER,
        "identity_scope": _text(metadata.get("source_identity_scope") if isinstance(metadata, Mapping) else ""),
        "source_provider": _text(metadata.get("fetch_provider") if isinstance(metadata, Mapping) else "evidence_document_store"),
        "fetch_status": "fetched",
    }, default_manufacturer=document.manufacturer)
    if source is None:
        return None
    return binding_from_match(document, source, identity, identity_match)


def _material_identity(material: Mapping[str, Any]) -> Dict[str, str]:
    documentation = normalize_documentation(material.get("documentation"), material)
    return {
        "id": _text(material.get("id")),
        "name": _text(material.get("name")),
        "exact_part": _text(material.get("exact_part")),
        "manufacturer": _text(documentation.get("manufacturer")),
        "mpn": _text(documentation.get("mpn")),
        "product_code": _text(material.get("product_code") or material.get("model_number")),
        "implementation_level": _text(material.get("implementation_level") or material.get("implementation_class") or material.get("component_form")),
        "datasheet_url": _text(documentation.get("datasheet_url")),
    }


def _implementation_class(material: Mapping[str, Any]) -> str:
    return implementation_class_for_material(material)


def _sanitize_implementation_evidence(material: Mapping[str, Any], value: Mapping[str, Any]) -> Dict[str, Any]:
    return normalize_implementation_evidence(material, value)


def _terminal_contract_fields(level: str) -> List[str]:
    return terminal_contract_fields(level)



def _resolution_cache_key(materials: Iterable[Mapping[str, Any]], namespace: str = "") -> str:
    identities = [_material_identity(item) for item in materials if isinstance(item, Mapping)]
    return _json_hash({"contract": 8, "namespace": _text(namespace), "materials": identities})


def _cache_file(cache_key: str) -> Path:
    return RESULT_CACHE / f"{cache_key}.json"


def _parse_iso_epoch(value: Any) -> float:
    try:
        return datetime.fromisoformat(_text(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _result_is_complete(result: Mapping[str, Any]) -> bool:
    counts = result.get("counts") if isinstance(result.get("counts"), Mapping) else {}
    eligible = int(counts.get("eligible_materials") or counts.get("materials") or 0)
    parsed = int(counts.get("parsed_datasheets") or 0)
    return eligible == 0 or parsed >= eligible


def _load_cached_result(cache_key: str) -> Dict[str, Any] | None:
    path = _cache_file(cache_key)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    created = _parse_iso_epoch(data.get("resolved_at")) or path.stat().st_mtime
    ttl = SUCCESS_CACHE_TTL_SECONDS if _result_is_complete(data) else INCOMPLETE_CACHE_TTL_SECONDS
    if time.time() - created > max(0, ttl):
        return None
    return data


def _save_cached_result(cache_key: str, result: Mapping[str, Any]) -> None:
    path = _cache_file(cache_key)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _safe_public_url(url: str) -> str:
    parsed = urllib.parse.urlparse(_text(url))
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Datasheet URL must be public HTTP or HTTPS.")
    if parsed.username or parsed.password:
        raise ValueError("Credentials in remote URLs are not allowed.")
    hostname = parsed.hostname.lower()
    if hostname in {"localhost", "localhost.localdomain"}:
        raise ValueError("Local datasheet URLs are not allowed.")
    try:
        addresses = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as error:
        raise ValueError("Datasheet hostname could not be resolved.") from error
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            raise ValueError("Private-network datasheet URLs are not allowed.")
    return parsed.geturl()




class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open_public_request(req: urllib.request.Request, *, timeout: int, max_redirects: int = 3):
    opener = urllib.request.build_opener(_NoRedirectHandler())
    current = req
    for _ in range(max_redirects + 1):
        try:
            return opener.open(current, timeout=timeout)
        except urllib.error.HTTPError as error:
            if error.code not in {301, 302, 303, 307, 308}:
                raise
            location = error.headers.get("Location")
            if not location:
                raise ValueError("Remote server returned an invalid redirect.") from error
            redirected = urllib.parse.urljoin(current.full_url, location)
            safe_url = _safe_public_url(redirected)
            method = current.get_method() if error.code in {307, 308} else "GET"
            data = current.data if method != "GET" else None
            current = urllib.request.Request(
                safe_url,
                data=data,
                headers=dict(current.header_items()),
                method=method,
            )
    raise ValueError("Remote server exceeded the redirect limit.")

def _http_bytes(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    data: bytes | None = None,
    limit: int = 4 * 1024 * 1024,
    timeout_seconds: float | None = None,
) -> tuple[bytes, Mapping[str, Any]]:
    merged_headers = {
        # A number of public manufacturer/CDN endpoints reject non-browser user
        # agents with 403 even though the same documentation is publicly
        # accessible. Use normal browser request headers; this does not bypass
        # authentication or anti-bot challenges, it only avoids self-identifying
        # as a synthetic crawler on otherwise public resources.
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
    }
    merged_headers.update(dict(headers or {}))
    safe_url = _safe_public_url(url)
    req = urllib.request.Request(safe_url, data=data, headers=merged_headers, method=method)
    timeout = HTTP_TIMEOUT_SECONDS if timeout_seconds is None else max(0.25, min(float(timeout_seconds), 30.0))
    with _open_public_request(req, timeout=timeout) as response:
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("Remote response exceeds the configured size limit.")
        return raw, response.headers


def _http_json(url: str, *, method: str = "GET", headers: Mapping[str, str] | None = None, body: Any = None, timeout_seconds: float | None = None) -> Dict[str, Any]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    merged_headers = {"Accept": "application/json"}
    merged_headers.update(dict(headers or {}))
    if data is not None:
        merged_headers.setdefault("Content-Type", "application/json")
    raw, _ = _http_bytes(url, method=method, headers=merged_headers, data=data, timeout_seconds=timeout_seconds)
    parsed = json.loads(raw.decode("utf-8", errors="replace"))
    return parsed if isinstance(parsed, dict) else {"items": parsed}


def _http_form_json(
    url: str, fields: Mapping[str, Any], *, timeout_seconds: float | None = None
) -> Dict[str, Any]:
    encoded = urllib.parse.urlencode({key: _text(value) for key, value in fields.items()}).encode("utf-8")
    raw, _ = _http_bytes(
        url,
        method="POST",
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        data=encoded,
        timeout_seconds=timeout_seconds,
    )
    parsed = json.loads(raw.decode("utf-8", errors="replace"))
    return parsed if isinstance(parsed, dict) else {}


def _walk_dicts(value: Any):
    if isinstance(value, Mapping):
        yield value
        for nested in value.values():
            yield from _walk_dicts(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _walk_dicts(nested)


def _first_product(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    candidates = []
    for item in _walk_dicts(payload):
        keys = {str(key).lower() for key in item.keys()}
        if keys.intersection({"manufacturerproductnumber", "mouserpartnumber", "producturl", "datasheeturl"}):
            candidates.append(item)
    return candidates[0] if candidates else None


def _digikey_access_token(
    *, force_refresh: bool = False, deadline_monotonic: float | None = None
) -> str:
    global _DIGIKEY_TOKEN, _DIGIKEY_TOKEN_EXPIRES_AT
    client_id = _text(os.getenv("DIGIKEY_CLIENT_ID"))
    client_secret = _text(os.getenv("DIGIKEY_CLIENT_SECRET"))
    manual_token = _text(os.getenv("DIGIKEY_ACCESS_TOKEN"))
    if not client_id:
        return ""

    with _DIGIKEY_TOKEN_LOCK:
        now = time.time()
        if not force_refresh and _DIGIKEY_TOKEN and now < _DIGIKEY_TOKEN_EXPIRES_AT - 45:
            return _DIGIKEY_TOKEN
        if client_secret:
            token_url = _text(os.getenv("DIGIKEY_TOKEN_URL", "https://api.digikey.com/v1/oauth2/token"))
            payload = _http_form_json(
                token_url,
                {
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "client_credentials",
                },
                timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
            )
            token = _text(payload.get("access_token"))
            if not token:
                raise RuntimeError("DigiKey OAuth did not return an access token.")
            expires_in = max(60, int(payload.get("expires_in") or 599))
            _DIGIKEY_TOKEN = token
            _DIGIKEY_TOKEN_EXPIRES_AT = now + expires_in
            return token
        if manual_token and not force_refresh:
            _DIGIKEY_TOKEN = manual_token
            _DIGIKEY_TOKEN_EXPIRES_AT = now + 300
            return manual_token
        return ""


def _digikey_json(
    url: str, *, method: str = "GET", body: Any = None, deadline_monotonic: float | None = None
) -> Dict[str, Any]:
    client_id = _text(os.getenv("DIGIKEY_CLIENT_ID"))
    token = _digikey_access_token(deadline_monotonic=deadline_monotonic)
    if not client_id or not token:
        return {}
    locale_headers = {
        "Authorization": f"Bearer {token}",
        "X-DIGIKEY-Client-Id": client_id,
        "X-DIGIKEY-Locale-Site": _text(os.getenv("DIGIKEY_LOCALE_SITE", "US")),
        "X-DIGIKEY-Locale-Language": _text(os.getenv("DIGIKEY_LOCALE_LANGUAGE", "en")),
        "X-DIGIKEY-Locale-Currency": _text(os.getenv("DIGIKEY_LOCALE_CURRENCY", "USD")),
        "X-DIGIKEY-Locale-ShipToCountry": _text(os.getenv("DIGIKEY_LOCALE_SHIP_TO", "US")),
    }
    try:
        return _http_json(
            url, method=method, headers=locale_headers, body=body,
            timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
        )
    except urllib.error.HTTPError as error:
        has_client_secret = bool(_text(os.getenv("DIGIKEY_CLIENT_SECRET")))
        if error.code != 401 or not has_client_secret:
            raise
        locale_headers["Authorization"] = f"Bearer {_digikey_access_token(force_refresh=True, deadline_monotonic=deadline_monotonic)}"
        return _http_json(
            url, method=method, headers=locale_headers, body=body,
            timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
        )


def _product_score(product: Mapping[str, Any], query: str) -> tuple[int, int, str]:
    query_token = re.sub(r"[^A-Z0-9]", "", _text(query).upper())
    fields = [
        product.get("ManufacturerProductNumber"), product.get("ManufacturerPartNumber"),
        product.get("DigiKeyPartNumber"), product.get("MouserPartNumber"),
        product.get("ProductDescription"), product.get("Description"),
    ]
    normalized = [re.sub(r"[^A-Z0-9]", "", _text(value).upper()) for value in fields if _text(value)]
    exact = 0 if query_token and query_token in normalized else 1
    contains = 0 if query_token and any(query_token in value or value in query_token for value in normalized) else 1
    return (exact, contains, _text(fields[0] or fields[1] or fields[2] or fields[3]))


def _best_product(payload: Mapping[str, Any], query: str) -> Mapping[str, Any] | None:
    candidates = []
    for item in _walk_dicts(payload):
        keys = {str(key).lower() for key in item.keys()}
        if keys.intersection({"manufacturerproductnumber", "manufacturerpartnumber", "mouserpartnumber", "digikeypartnumber", "producturl", "productdetailurl", "datasheeturl", "datasheeturl"}):
            candidates.append(item)
    if not candidates:
        return None
    return sorted(candidates, key=lambda item: _product_score(item, query))[0]


def _product_descriptor_text(value: Any) -> str:
    """Flatten distributor descriptor/category fields into stable selection metadata."""
    if isinstance(value, Mapping):
        for key in ("Name", "Value", "ProductDescription", "Description", "DetailedDescription", "CategoryName"):
            text = _text(value.get(key))
            if text:
                return text
        for nested in value.values():
            text = _product_descriptor_text(nested)
            if text:
                return text
        return ""
    if isinstance(value, (list, tuple)):
        for nested in value:
            text = _product_descriptor_text(nested)
            if text:
                return text
        return ""
    return _text(value)


def _distributor_product_metadata(product: Mapping[str, Any]) -> Dict[str, str]:
    """Extract category/description across real DigiKey/Mouser payload shapes.

    Both APIs have changed nesting over time (ProductDescription may be a
    string, mapping, translated value, or nested under Product/Category).  The
    selection role gate is safety-critical, so production adapters must carry
    the same semantic fields that tests do instead of silently collapsing to an
    opaque MPN.
    """
    description_keys = {
        "productdescription", "description", "detaileddescription",
        "productdetaildescription", "longdescription", "productsummary",
    }
    short_keys = {"shortdescription", "productdescription", "description"}
    category_keys = {
        "category", "productcategory", "categoryname", "family",
        "productfamily", "subcategory", "producttype", "componenttype",
    }

    def collect(keys: set[str]) -> list[str]:
        values: list[str] = []
        seen: set[int] = set()
        def walk(value: Any, depth: int = 0) -> None:
            if depth > 7 or value is None:
                return
            if isinstance(value, Mapping):
                marker = id(value)
                if marker in seen:
                    return
                seen.add(marker)
                for key, nested in value.items():
                    token = re.sub(r"[^a-z0-9]+", "", _text(key).casefold())
                    if token in keys:
                        text = _product_descriptor_text(nested)
                        if text and text not in values:
                            values.append(text)
                    walk(nested, depth + 1)
            elif isinstance(value, (list, tuple)):
                for nested in value:
                    walk(nested, depth + 1)
        walk(product)
        return values

    descriptions = collect(description_keys)
    shorts = collect(short_keys)
    categories = collect(category_keys)
    description = " | ".join(descriptions[:3])
    short_description = (shorts or descriptions or [""])[0]
    category = " | ".join(categories[:4])
    return {
        "description": description,
        "product_description": description,
        "short_description": short_description,
        "category": category,
        "part_type": category,
    }

def _digikey_lookup(query: str, *, deadline_monotonic: float | None = None) -> Dict[str, Any] | None:
    client_id = _text(os.getenv("DIGIKEY_CLIENT_ID"))
    if not client_id or not query:
        return None
    base = _text(os.getenv("DIGIKEY_API_BASE", "https://api.digikey.com/products/v4")).rstrip("/")
    payload: Dict[str, Any] = {}
    try:
        payload = _digikey_json(
            f"{base}/search/{urllib.parse.quote(query, safe='')}/productdetails",
            deadline_monotonic=deadline_monotonic,
        )
    except urllib.error.HTTPError as error:
        if error.code not in {400, 404}:
            raise
    product = _best_product(payload, query)
    if not product:
        payload = _digikey_json(
            f"{base}/search/keyword",
            method="POST",
            body={"Keywords": query, "Limit": 10, "Offset": 0},
            deadline_monotonic=deadline_monotonic,
        )
        product = _best_product(payload, query)
    if not product:
        return None
    manufacturer = product.get("Manufacturer")
    if isinstance(manufacturer, Mapping):
        manufacturer = manufacturer.get("Name") or manufacturer.get("Value")
    return {
        "provider": "DigiKey",
        "source_provider": "DigiKey",
        "source_kind": "distributor",
        "sku": _text(product.get("DigiKeyPartNumber") or product.get("ProductNumber")),
        "mpn": _text(product.get("ManufacturerProductNumber") or product.get("ManufacturerPartNumber")),
        "manufacturer": _text(manufacturer),
        "product_url": _text(product.get("ProductUrl")),
        "manufacturer_product_url": _text(product.get("ManufacturerProductUrl") or product.get("ProductPageUrl")),
        "datasheet_url": _text(product.get("DatasheetUrl") or product.get("DataSheetUrl")),
        "availability": product.get("QuantityAvailable") or product.get("ProductStatus"),
        "pricing": product.get("StandardPricing") or [],
        **_distributor_product_metadata(product),
    }


def _mouser_product(payload: Mapping[str, Any], query: str) -> Mapping[str, Any] | None:
    return _best_product(payload, query)


def _mouser_lookup(query: str, *, deadline_monotonic: float | None = None) -> Dict[str, Any] | None:
    api_key = _text(os.getenv("MOUSER_API_KEY"))
    if not api_key or not query:
        return None
    base = _text(os.getenv("MOUSER_API_BASE", "https://api.mouser.com/api/v2")).rstrip("/")
    encoded_key = urllib.parse.quote(api_key, safe="")
    exact_url = f"{base}/search/partnumber?apiKey={encoded_key}"
    payload = _http_json(
        exact_url,
        method="POST",
        body={"SearchByPartRequest": {"mouserPartNumber": query, "partSearchOptions": "Exact"}},
        timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
    )
    product = _mouser_product(payload, query)
    if not product:
        keyword_url = f"{base}/search/keyword?apiKey={encoded_key}"
        payload = _http_json(
            keyword_url,
            method="POST",
            body={"SearchByKeywordRequest": {
                "keyword": query,
                "records": 10,
                "startingRecord": 0,
                "searchOptions": "None",
                "searchWithYourSignUpLanguage": "",
            }},
            timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
        )
        product = _mouser_product(payload, query)
    if not product:
        return None
    return {
        "provider": "Mouser",
        "source_provider": "Mouser",
        "source_kind": "distributor",
        "sku": _text(product.get("MouserPartNumber")),
        "mpn": _text(product.get("ManufacturerPartNumber") or product.get("ManufacturerProductNumber")),
        "manufacturer": _text(product.get("Manufacturer")),
        "product_url": _text(product.get("ProductDetailUrl") or product.get("ProductUrl")),
        "manufacturer_product_url": _text(product.get("ManufacturerProductUrl")),
        "datasheet_url": _text(product.get("DataSheetUrl") or product.get("DatasheetUrl")),
        "availability": product.get("Availability") or product.get("AvailabilityInStock"),
        "pricing": product.get("PriceBreaks") or [],
        **_distributor_product_metadata(product),
    }


def _nexar_access_token(*, force_refresh: bool = False) -> str:
    """Return a cached Nexar supply token when the optional integration is configured."""
    global _NEXAR_TOKEN, _NEXAR_TOKEN_EXPIRES_AT
    manual_token = _text(os.getenv("NEXAR_ACCESS_TOKEN"))
    client_id = _text(os.getenv("NEXAR_CLIENT_ID"))
    client_secret = _text(os.getenv("NEXAR_CLIENT_SECRET"))
    if not manual_token and not (client_id and client_secret):
        return ""
    with _NEXAR_TOKEN_LOCK:
        now = time.time()
        if not force_refresh and _NEXAR_TOKEN and now < _NEXAR_TOKEN_EXPIRES_AT - 60:
            return _NEXAR_TOKEN
        if manual_token and not (client_id and client_secret):
            _NEXAR_TOKEN = manual_token
            _NEXAR_TOKEN_EXPIRES_AT = now + 300
            return manual_token
        token_url = _text(os.getenv("NEXAR_TOKEN_URL", "https://identity.nexar.com/connect/token"))
        payload = _http_form_json(token_url, {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": _text(os.getenv("NEXAR_SCOPE", "supply.domain")),
        })
        token = _text(payload.get("access_token"))
        if not token:
            if manual_token:
                _NEXAR_TOKEN = manual_token
                _NEXAR_TOKEN_EXPIRES_AT = now + 300
                return manual_token
            raise RuntimeError("Nexar OAuth did not return an access token.")
        expires_in = max(300, int(payload.get("expires_in") or 24 * 60 * 60))
        _NEXAR_TOKEN = token
        _NEXAR_TOKEN_EXPIRES_AT = now + expires_in
        return token


def _nexar_enabled() -> bool:
    return _text(os.getenv("ELECTRICAL_PART_ENABLE_NEXAR", "false")).casefold() not in {"0", "false", "off", "no"}


def _nexar_lookup(query: str) -> Dict[str, Any] | None:
    """Resolve MPN/manufacturer identity through optional Nexar/Octopart data.

    Nexar is disabled by default. When explicitly enabled it remains a discovery
    source only and never substitutes for manufacturer-authored electrical evidence.
    """
    if not _nexar_enabled() or not _text(query):
        return None
    token = _nexar_access_token()
    if not token:
        return None
    graphql_url = _text(os.getenv("NEXAR_GRAPHQL_URL", "https://api.nexar.com/graphql"))
    # JSON string escaping is compatible with GraphQL string literal escaping for
    # normal MPN/search text and avoids interpolating raw quotes into the query.
    gql_query = json.dumps(_text(query), ensure_ascii=False)
    graphql = (
        "query { supSearchMpn(q: " + gql_query + ") { hits results { part { "
        "mpn octopartUrl manufacturer { name homepageUrl } } } } }"
    )
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        payload = _http_json(graphql_url, method="POST", headers=headers, body={"query": graphql})
    except urllib.error.HTTPError as error:
        if error.code != 401 or not (_text(os.getenv("NEXAR_CLIENT_ID")) and _text(os.getenv("NEXAR_CLIENT_SECRET"))):
            raise
        headers["Authorization"] = f"Bearer {_nexar_access_token(force_refresh=True)}"
        payload = _http_json(graphql_url, method="POST", headers=headers, body={"query": graphql})
    data = payload.get("data") if isinstance(payload.get("data"), Mapping) else {}
    result_set = data.get("supSearchMpn") if isinstance(data.get("supSearchMpn"), Mapping) else {}
    results = [item for item in _list(result_set.get("results")) if isinstance(item, Mapping)]
    if not results:
        return None
    target = re.sub(r"[^A-Z0-9]", "", _text(query).upper())
    normalized_results: List[tuple[int, Mapping[str, Any]]] = []
    for item in results:
        part = item.get("part") if isinstance(item.get("part"), Mapping) else {}
        mpn = _text(part.get("mpn"))
        score = 0 if target and re.sub(r"[^A-Z0-9]", "", mpn.upper()) == target else 1
        normalized_results.append((score, part))
    part = sorted(normalized_results, key=lambda item: (item[0], _text(item[1].get("mpn"))))[0][1]
    manufacturer = part.get("manufacturer") if isinstance(part.get("manufacturer"), Mapping) else {}
    homepage = _text(manufacturer.get("homepageUrl"))
    domain_hypothesis = ""
    if homepage:
        try:
            domain_hypothesis = (urllib.parse.urlparse(homepage).hostname or "").casefold().strip(".")
        except Exception:
            domain_hypothesis = ""
    return {
        "provider": "Nexar/Octopart",
        "sku": "",
        "mpn": _text(part.get("mpn")),
        "manufacturer": _text(manufacturer.get("name")),
        "product_url": _text(part.get("octopartUrl")),
        "manufacturer_product_url": "",
        "manufacturer_homepage_url": homepage,
        "official_domain_hypothesis": domain_hypothesis,
        "datasheet_url": "",
        "availability": None,
        "pricing": [],
    }


MPN_STOP_WORDS = {
    "WITH", "AND", "FOR", "THE", "SERIES", "KIT", "MODULE", "BOARD", "CONTROLLER",
    "MOTOR", "BATTERY", "FRAME", "TRANSMITTER", "RECEIVER", "CAMERA", "ANTENNA",
    "FLIGHT", "STACK", "BRUSHLESS", "ANALOG", "DIGITAL", "SILICONE", "WIRE",
}


def _mpn_candidates(material: Mapping[str, Any], documentation: Mapping[str, Any]) -> List[str]:
    values = [documentation.get("mpn"), material.get("exact_part"), material.get("name")]
    candidates: List[str] = []
    for value in values:
        text = _text(value)
        if not text:
            continue
        candidates.append(text)
        for segment in re.split(r"[,;|()]", text):
            clean = clean_segment = re.sub(r"\s+", " ", segment).strip(" -")
            if 3 <= len(clean) <= 80:
                candidates.append(clean)
        for token in re.findall(r"\b[A-Za-z]{1,12}[A-Za-z0-9]*[-_/][A-Za-z0-9][A-Za-z0-9+._/-]{2,30}\b|\b[A-Z]{2,8}\d[A-Z0-9+._/-]{3,30}\b", text):
            if token.upper() not in MPN_STOP_WORDS:
                candidates.append(token)
    unique: List[str] = []
    seen = set()
    for candidate in candidates:
        normalized = re.sub(r"\s+", " ", candidate).strip()
        key = normalized.lower()
        if key and key not in seen:
            seen.add(key)
            unique.append(normalized)
    return unique[:8]


OFFICIAL_MANUFACTURER_DOMAINS = get_manufacturer_registry().domain_map()


def _manufacturer_name_hint(material: Mapping[str, Any], documentation: Mapping[str, Any]) -> str:
    registry = get_manufacturer_registry()
    metadata = material.get("metadata") if isinstance(material.get("metadata"), Mapping) else {}
    explicit = _text(
        documentation.get("manufacturer")
        or material.get("manufacturer")
        or material.get("brand")
        or metadata.get("manufacturer")
    )
    if explicit:
        return registry.canonical_name(explicit)
    identity = _text(
        material.get("exact_part")
        or material.get("product_name")
        or material.get("model")
        or material.get("name")
    )
    matched = registry.match_name(identity)
    if matched:
        return matched
    # Unknown commercial-module brands are common and must not force the
    # resolver through DigiKey/Mouser. Derive only a conservative discovery
    # hint; _discover_verified_official_domain still requires an HTTPS host and
    # page content that independently verifies both brand and product identity.
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9&.+_-]*", identity)
    if not tokens:
        return ""
    generic = {
        "board", "module", "sensor", "controller", "camera", "driver", "motor",
        "regulator", "receiver", "transmitter", "development", "dev", "breakout",
        "industrial", "power", "device", "system", "kit",
    }
    first = tokens[0]
    if first.casefold() in generic or len(first) < 3:
        return ""
    compound_suffixes = {
        "pi", "studio", "systems", "robotics", "electronics", "labs", "technology",
        "technologies", "semiconductor", "semiconductors", "microelectronics", "industry",
    }
    if len(tokens) > 1 and tokens[1].casefold() in compound_suffixes:
        return f"{first} {tokens[1]}"
    return first


def _search_result_urls(raw_html: str) -> List[str]:
    urls: List[str] = []
    for encoded in re.findall(r'(?:uddg=|href=["\'])(https?%3A%2F%2F[^&"\']+|https?://[^"\'<> ]+)', raw_html, flags=re.I):
        url = urllib.parse.unquote(html.unescape(encoded))
        if url not in urls:
            urls.append(url)
    return urls


def _remaining_deadline_seconds(deadline_monotonic: float | None) -> float | None:
    if deadline_monotonic is None:
        return None
    return max(0.0, float(deadline_monotonic) - time.monotonic())


def _deadline_timeout(default_seconds: float, deadline_monotonic: float | None) -> float:
    remaining = _remaining_deadline_seconds(deadline_monotonic)
    if remaining is None:
        return max(1.0, float(default_seconds))
    if remaining <= 0.25:
        raise TimeoutError("Evidence search deadline reached before another provider request.")
    return max(0.25, min(float(default_seconds), remaining))


def _brave_search_urls(
    query: str,
    *,
    max_results: int = 12,
    deadline_monotonic: float | None = None,
) -> List[str]:
    """Return Brave Web Search URLs as discovery hints only.

    Search-result provenance never establishes electrical authority. A URL still
    has to pass manufacturer-domain trust and exact/family identity binding after
    Maverick fetches the source itself.
    """
    api_key = _text(os.getenv("BRAVE_SEARCH_API_KEY") or os.getenv("BRAVE_API_KEY"))
    if not api_key or not _text(query):
        return []
    base = _text(
        os.getenv("BRAVE_SEARCH_API_BASE", "https://api.search.brave.com/res/v1/web/search")
    )
    count = max(1, min(20, int(max_results or 12)))
    url = base + ("&" if "?" in base else "?") + urllib.parse.urlencode({
        "q": _text(query),
        "count": count,
        "safesearch": "moderate",
    })
    payload = _http_json(
        url,
        headers={
            "X-Subscription-Token": api_key,
            "Accept": "application/json",
        },
        timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
    )
    web = payload.get("web") if isinstance(payload.get("web"), Mapping) else {}
    urls: List[str] = []
    for item in _list(web.get("results")):
        if not isinstance(item, Mapping):
            continue
        candidate = _text(item.get("url"))
        if candidate and candidate not in urls:
            urls.append(candidate)
        if len(urls) >= count:
            break
    return urls


def _duckduckgo_search_urls(
    query: str,
    *,
    max_results: int = 12,
    deadline_monotonic: float | None = None,
) -> List[str]:
    if not _text(query):
        return []
    search_url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": _text(query)})
    raw, _ = _http_bytes(
        search_url,
        headers={"Accept": "text/html"},
        limit=2 * 1024 * 1024,
        timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
    )
    return _search_result_urls(raw.decode("utf-8", errors="replace"))[:max(1, max_results)]


def _web_search_urls(
    query: str,
    *,
    max_results: int = 12,
    deadline_monotonic: float | None = None,
) -> List[str]:
    """Provider-independent public-search fallback for cold starts.

    AUTO uses a configured Brave index first when a key exists, then retains the
    no-key DuckDuckGo lane. Search results are discovery hints only and never
    electrical authority. Native manufacturer crawling remains a separate lane.
    """
    provider = _text(os.getenv("ELECTRICAL_PART_WEB_SEARCH_PROVIDER", "auto")).casefold() or "auto"
    if provider in {"off", "none", "disabled", "native"}:
        return []
    urls: List[str] = []
    brave_configured = bool(_text(os.getenv("BRAVE_SEARCH_API_KEY") or os.getenv("BRAVE_API_KEY")))
    if provider in {"brave", "brave_fallback"} or (provider == "auto" and brave_configured):
        try:
            try:
                brave_urls = _brave_search_urls(
                    query, max_results=max_results, deadline_monotonic=deadline_monotonic,
                )
            except TypeError as error:
                if "deadline_monotonic" not in str(error):
                    raise
                brave_urls = _brave_search_urls(query, max_results=max_results)
            urls.extend(brave_urls)
        except Exception as error:
            LOGGER.debug("Brave evidence discovery unavailable for %r: %s", query, error)
    if len(urls) < max_results and provider in {"auto", "brave_fallback", "duckduckgo", "ddg"}:
        try:
            try:
                ddg_urls = _duckduckgo_search_urls(
                    query, max_results=max_results, deadline_monotonic=deadline_monotonic,
                )
            except TypeError as error:
                if "deadline_monotonic" not in str(error):
                    raise
                ddg_urls = _duckduckgo_search_urls(query, max_results=max_results)
            for item in ddg_urls:
                if item not in urls:
                    urls.append(item)
                if len(urls) >= max_results:
                    break
        except Exception as error:
            LOGGER.debug("DuckDuckGo evidence discovery unavailable for %r: %s", query, error)
    return urls[:max_results]

def _hardware_evidence_research_service() -> HardwareEvidenceResearchService:
    """Build the production provider-independent hardware research service lazily.

    The service discovers/fetches/parses candidate sources. The existing
    manufacturer registry, identity-binding, EvidenceRecord promotion and
    electrical release gates remain authoritative.
    """
    global _HARDWARE_EVIDENCE_RESEARCH_SERVICE
    if _HARDWARE_EVIDENCE_RESEARCH_SERVICE is not None:
        return _HARDWARE_EVIDENCE_RESEARCH_SERVICE
    with _HARDWARE_EVIDENCE_RESEARCH_LOCK:
        if _HARDWARE_EVIDENCE_RESEARCH_SERVICE is not None:
            return _HARDWARE_EVIDENCE_RESEARCH_SERVICE

        def local_discovery(**kwargs):
            identity = _text(kwargs.get("identity"))
            manufacturer = _text(kwargs.get("manufacturer"))
            domain = _text(kwargs.get("domain"))
            material = kwargs.get("material") if isinstance(kwargs.get("material"), Mapping) else {}
            documentation = kwargs.get("documentation") if isinstance(kwargs.get("documentation"), Mapping) else {}
            hits = []
            # Exact known manufacturer URLs are the cheapest/highest-value cold
            # start lane. Fetch them before site crawling, distributor lookup or
            # general web search. They still have to pass trusted-domain and
            # identity/content binding before EvidenceRecord promotion.
            for key in (
                "manufacturer_product_url", "official_product_url",
                "datasheet_url", "official_datasheet_url",
            ):
                url = _text(material.get(key) or documentation.get(key))
                if not url or not manufacturer:
                    continue
                if get_manufacturer_registry().is_domain_trusted(manufacturer, url):
                    hits.append({
                        "url": url,
                        "provider": "known_authoritative_url",
                        "discovery_kind": "known_authoritative_url",
                        "authority_tier": SourceAuthorityTier.MANUFACTURER_TECHNICAL.value,
                    })
            try:
                records = get_native_evidence_store().lookup(identity, manufacturer=manufacturer, limit=8)
            except Exception:
                records = []
            for record in records:
                # This provider is intentionally the *verified* cache lane. Older
                # discovery-only cache entries remain useful to the legacy/native
                # candidate pipeline but must not be mislabeled as verified
                # research seeds.
                if _text(record.get("trust_level")) != "manufacturer_verified":
                    continue
                for key in ("manufacturer_product_url", "datasheet_url"):
                    url = _text(record.get(key))
                    if url:
                        hits.append({"url": url, "provider": "maverick_verified_local_cache", "discovery_kind": "verified_local_cache"})
            # Guessed/normalized official URLs are discovery seeds only. They are
            # fetched and parsed by the research service, so a bad guess can fail
            # cleanly and AUTO mode can escalate to public search instead of
            # short-circuiting the evidence pipeline.
            for key in ("official_product_url_hypothesis", "official_datasheet_url_hypothesis"):
                url = _text(material.get(key) or documentation.get(key))
                if not url or not domain:
                    continue
                normalized = _normalized_official_url_hypothesis(url, domain)
                if normalized and get_manufacturer_registry().is_domain_trusted(manufacturer, normalized):
                    hits.append({
                        "url": normalized,
                        "provider": "manufacturer_url_hypothesis",
                        "discovery_kind": "manufacturer_url_hypothesis",
                    })
            return hits

        def native_discovery(**kwargs):
            domain = _text(kwargs.get("domain"))
            identity = _text(kwargs.get("identity"))
            deadline_monotonic = kwargs.get("deadline_monotonic")
            return [
                {"url": url, "provider": "manufacturer_native_discovery", "discovery_kind": "manufacturer_site"}
                for url in _native_manufacturer_site_urls(
                    domain, identity, max_results=24, deadline_monotonic=deadline_monotonic
                )
            ] if domain and identity else []

        def distributor_discovery_factory(name, resolver):
            def discover(**kwargs):
                identity = _text(kwargs.get("identity"))
                deadline_monotonic = kwargs.get("deadline_monotonic")
                if not identity:
                    return []
                remaining = _remaining_deadline_seconds(deadline_monotonic)
                if remaining is not None and remaining <= 0.25:
                    return []
                if name == "Nexar/Octopart" and not _nexar_enabled():
                    return []
                # Production distributor adapters accept the request-scoped
                # monotonic deadline. Preserve compatibility with injected/test
                # resolvers, but never silently drop the deadline for production
                # network calls.
                try:
                    result = resolver(identity, deadline_monotonic=deadline_monotonic)
                except TypeError as error:
                    if "deadline_monotonic" not in str(error):
                        raise
                    result = resolver(identity)
                if not isinstance(result, Mapping):
                    return []
                hits = []
                for key in ("manufacturer_product_url", "datasheet_url", "product_url"):
                    url = _text(result.get(key))
                    if url:
                        hits.append({
                            "url": url,
                            "provider": name,
                            "discovery_kind": "authorized_distributor",
                            "authority_tier": SourceAuthorityTier.AUTHORIZED_DISTRIBUTOR.value,
                        })
                return hits
            return discover

        def search_callback(query, max_results, *, deadline_monotonic=None):
            return [
                {"url": url, "provider": _text(os.getenv("ELECTRICAL_PART_WEB_SEARCH_PROVIDER", "auto")) or "general_web", "discovery_kind": "general_web_search"}
                for url in _web_search_urls(
                    query, max_results=max_results, deadline_monotonic=deadline_monotonic,
                )
            ]

        def fetch_callback(*, url, timeout_seconds, max_bytes):
            return _http_bytes(
                url,
                headers={"Accept": "text/html,application/xhtml+xml,application/pdf,application/octet-stream;q=0.8"},
                limit=max_bytes,
                timeout_seconds=timeout_seconds,
            )

        def authority_resolver(manufacturer, url, provider):
            registry = get_manufacturer_registry()
            if manufacturer and registry.is_domain_trusted(manufacturer, url):
                return SourceAuthorityTier.MANUFACTURER_TECHNICAL.value
            if _text(provider).casefold() in {"digikey", "mouser", "nexar/octopart"}:
                return SourceAuthorityTier.AUTHORIZED_DISTRIBUTOR.value
            return SourceAuthorityTier.DISCOVERY_ONLY.value

        browser_mode = _text(os.getenv("HARDWARE_EVIDENCE_HEADLESS_BROWSER", "auto")).casefold() or "auto"
        browser_provider = None if browser_mode in {"off", "none", "disabled"} else PlaywrightHeadlessBrowserProvider(safe_url=_safe_public_url)
        if browser_provider is not None:
            capability = browser_provider.capability()
            if capability.get("available") is not True:
                LOGGER.warning(
                    "Hardware evidence browser fallback unavailable (%s). %s",
                    capability.get("reason"), capability.get("detail") or "Run python -m playwright install chromium.",
                )
        _HARDWARE_EVIDENCE_RESEARCH_SERVICE = HardwareEvidenceResearchService(
            local_cache_provider=CallbackDiscoveryProvider("maverick_verified_local_cache", local_discovery),
            manufacturer_discovery_provider=CallbackDiscoveryProvider("manufacturer_native_discovery", native_discovery),
            distributor_providers=[
                CallbackDiscoveryProvider("DigiKey", distributor_discovery_factory("DigiKey", _digikey_lookup)),
                CallbackDiscoveryProvider("Mouser", distributor_discovery_factory("Mouser", _mouser_lookup)),
                CallbackDiscoveryProvider("Nexar/Octopart", distributor_discovery_factory("Nexar/Octopart", _nexar_lookup)),
            ],
            general_search_provider=CallbackSearchProvider("general_web", search_callback),
            direct_fetch_provider=CallbackFetchProvider("direct_http", fetch_callback),
            browser_provider=browser_provider,
            authority_resolver=authority_resolver,
            search_mode=_text(os.getenv("HARDWARE_EVIDENCE_SEARCH_MODE", "auto")) or "auto",
            fetch_timeout_seconds=HTTP_TIMEOUT_SECONDS,
            pdf_fetch_timeout_seconds=DATASHEET_HTTP_TIMEOUT_SECONDS,
            browser_timeout_seconds=float(os.getenv("HARDWARE_EVIDENCE_BROWSER_TIMEOUT_SECONDS", "8")),
            max_document_bytes=MAX_DATASHEET_BYTES,
        )
        return _HARDWARE_EVIDENCE_RESEARCH_SERVICE


def _reset_hardware_evidence_research_service_for_tests() -> None:
    global _HARDWARE_EVIDENCE_RESEARCH_SERVICE
    with _HARDWARE_EVIDENCE_RESEARCH_LOCK:
        _HARDWARE_EVIDENCE_RESEARCH_SERVICE = None


class _NativeLinkParser(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.links: List[tuple[str, str]] = []
        self._href = ""
        self._label: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[tuple[str, str | None]]) -> None:
        if tag.casefold() != "a":
            return
        values = {str(key).casefold(): _text(value) for key, value in attrs}
        href = values.get("href", "")
        if href:
            self._href = urllib.parse.urljoin(self.base_url, href)
            self._label = []

    def handle_data(self, data: str) -> None:
        if self._href and _text(data):
            self._label.append(_text(data))

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == "a" and self._href:
            self.links.append((self._href, " ".join(self._label)))
            self._href = ""
            self._label = []


def _same_official_domain(url: str, domain: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return False
    host = (parsed.hostname or "").casefold().strip(".")
    root = _text(domain).casefold().strip(".")
    return parsed.scheme in {"http", "https"} and bool(host and root) and (host == root or host.endswith("." + root) or root.endswith("." + host))


def _native_identity_terms(value: Any) -> List[str]:
    generic = {
        "module", "board", "device", "product", "camera", "receiver", "transmitter",
        "motor", "battery", "pack", "controller", "sensor", "official", "the", "and",
        "for", "with", "analog", "digital", "active", "passive",
    }
    return [
        token for token in re.findall(r"[a-z0-9]+", _text(value).casefold())
        if (len(token) >= 2 or token.isdigit()) and token not in generic
    ]


def _native_url_score(url: str, label: str, product_identity: str) -> int:
    terms = list(dict.fromkeys(_native_identity_terms(product_identity)))
    if not terms:
        return 0
    parsed = urllib.parse.urlparse(url)
    haystack = urllib.parse.unquote(f"{parsed.path} {parsed.query} {label}").casefold()
    compact = re.sub(r"[^a-z0-9]+", "", haystack)
    score = 0
    for term in terms:
        if term in haystack:
            score += 6
        if re.sub(r"[^a-z0-9]+", "", term) in compact:
            score += 2
    if any(word in haystack for word in ("product", "products", "datasheet", "manual", "download", "support", "document", "resource")):
        score += 3
    if parsed.path.casefold().endswith(".pdf"):
        score += 2
    return score


def _native_same_domain_links(
    url: str, domain: str, *, limit: int = 1024 * 1024, deadline_monotonic: float | None = None
) -> List[tuple[str, str]]:
    raw, headers = _http_bytes(
        url, headers={"Accept": "text/html,application/xhtml+xml"}, limit=limit,
        timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
    )
    content_type = _text(headers.get("Content-Type") if isinstance(headers, Mapping) else "").casefold()
    if content_type and "html" not in content_type:
        return []
    parser = _NativeLinkParser(url)
    parser.feed(raw.decode("utf-8", errors="replace"))
    output: List[tuple[str, str]] = []
    seen: set[str] = set()
    for candidate, label in parser.links:
        try:
            parsed = urllib.parse.urlparse(candidate)
        except Exception:
            continue
        normalized = urllib.parse.urlunparse(parsed._replace(fragment=""))
        if normalized in seen or not _same_official_domain(normalized, domain):
            continue
        if parsed.scheme != "https":
            continue
        seen.add(normalized)
        output.append((normalized, label))
    return output


def _native_sitemap_urls(
    domain: str, product_identity: str, *, max_results: int = 24, deadline_monotonic: float | None = None
) -> List[str]:
    if not ELECTRICAL_PART_NATIVE_DISCOVERY or not domain:
        return []
    sitemap_candidates = [f"https://{domain}/sitemap.xml", f"https://{domain}/sitemap_index.xml"]
    try:
        robots, _ = _http_bytes(
            f"https://{domain}/robots.txt", headers={"Accept": "text/plain"}, limit=256 * 1024,
            timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
        )
        for match in re.findall(r"(?im)^\s*Sitemap:\s*(https?://\S+)", robots.decode("utf-8", errors="replace")):
            if _same_official_domain(match, domain) and match not in sitemap_candidates:
                sitemap_candidates.insert(0, match)
    except Exception:
        pass

    discovered: List[tuple[int, str]] = []
    visited: set[str] = set()
    queue = sitemap_candidates[:4]
    total_urls = 0
    while queue and len(visited) < 8 and total_urls < ELECTRICAL_PART_NATIVE_SITEMAP_MAX_URLS:
        if deadline_monotonic is not None and _remaining_deadline_seconds(deadline_monotonic) <= 0.25:
            break
        sitemap = queue.pop(0)
        if sitemap in visited or not _same_official_domain(sitemap, domain):
            continue
        visited.add(sitemap)
        try:
            raw, _ = _http_bytes(
                sitemap, headers={"Accept": "application/xml,text/xml,text/plain"}, limit=4 * 1024 * 1024,
                timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
            )
        except Exception:
            continue
        text = raw.decode("utf-8", errors="replace")
        locations = [html.unescape(item.strip()) for item in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", text, flags=re.I)]
        for location in locations:
            if not _same_official_domain(location, domain):
                continue
            path = urllib.parse.urlparse(location).path.casefold()
            if path.endswith(".xml") or "sitemap" in path:
                if len(queue) < 8 and location not in visited:
                    queue.append(location)
                continue
            total_urls += 1
            score = _native_url_score(location, "", product_identity)
            if score > 0:
                discovered.append((score, location))
            if total_urls >= ELECTRICAL_PART_NATIVE_SITEMAP_MAX_URLS:
                break
    discovered.sort(key=lambda item: (-item[0], len(item[1]), item[1]))
    output: List[str] = []
    for _, url in discovered:
        if url not in output:
            output.append(url)
        if len(output) >= max_results:
            break
    return output


def _native_product_slug_variants(product_identity: str) -> List[str]:
    # Manufacturer stores often use compact marketing slugs instead of the full
    # architecture label. Add deterministic role aliases and progressively trim
    # brand/spec tokens so native discovery can reach model-centric product paths
    # without needing a paid/public search engine.
    raw = _text(product_identity)
    semantic = raw
    semantic = re.sub(r"\bvideo\s+transmitter\b", "vtx", semantic, flags=re.I)
    semantic = re.sub(r"\bradio[-\s]+control\s+receiver\b", "receiver", semantic, flags=re.I)
    semantic = re.sub(r"\b(?:5(?:\.8)?|2(?:\.4)?)\s*ghz\b", " ", semantic, flags=re.I)
    semantic = re.sub(r"\s+", " ", semantic).strip()
    variants = list(dict.fromkeys([
        *(_official_identity_search_variants(raw) or [raw]),
        *(_official_identity_search_variants(semantic) or [semantic]),
    ]))
    output: List[str] = []
    for variant in variants:
        tokens = _native_identity_terms(variant)
        if not tokens:
            continue
        token_sets = [tokens]
        # The first token is often the manufacturer/brand while the site path
        # starts at the model family.
        if len(tokens) >= 3:
            token_sets.append(tokens[1:])
        # Long electrical descriptions produce poor guessed paths. Keep compact
        # model-centric prefixes as additional bounded hypotheses.
        if len(tokens) >= 4:
            token_sets.append(tokens[:3])
            token_sets.append(tokens[1:4])
        for candidate_tokens in token_sets:
            for joiner in ("-", "_"):
                slug = joiner.join(candidate_tokens)
                if slug and slug not in output:
                    output.append(slug)
    return output[:16]


def _native_manufacturer_site_urls(
    domain: str, product_identity: str, *, max_results: int = 20, deadline_monotonic: float | None = None
) -> List[str]:
    """Discover product/document URLs using only the trusted manufacturer site.

    This bounded crawler prefers sitemap/robots metadata, then common product
    slugs and one-hop/two-hop same-domain links. It never grants authority; the
    normal manufacturer evidence path fetches and identity-binds every winner.
    """
    domain = _normalized_domain_hypothesis(domain)
    if not ELECTRICAL_PART_NATIVE_DISCOVERY or not domain or not _text(product_identity):
        return []
    ranked: dict[str, int] = {}
    for url in _native_sitemap_urls(
        domain, product_identity, max_results=max_results * 2, deadline_monotonic=deadline_monotonic
    ):
        ranked[url] = max(ranked.get(url, 0), _native_url_score(url, "", product_identity) + 20)

    for slug in _native_product_slug_variants(product_identity):
        for path in (f"/products/{slug}", f"/product/{slug}", f"/products/{slug}.html", f"/product/{slug}.html", f"/{slug}"):
            url = f"https://{domain}{path}"
            ranked[url] = max(ranked.get(url, 0), _native_url_score(url, "", product_identity) + 5)

    crawl_budget = ELECTRICAL_PART_NATIVE_CRAWL_MAX_PAGES
    seed_pages = [f"https://{domain}/"]
    visited: set[str] = set()
    category_candidates: List[tuple[int, str]] = []
    while seed_pages and len(visited) < crawl_budget:
        if deadline_monotonic is not None and _remaining_deadline_seconds(deadline_monotonic) <= 0.25:
            break
        page = seed_pages.pop(0)
        if page in visited:
            continue
        visited.add(page)
        try:
            links = _native_same_domain_links(page, domain, deadline_monotonic=deadline_monotonic)
        except Exception:
            continue
        for url, label in links:
            score = _native_url_score(url, label, product_identity)
            if score > 0:
                ranked[url] = max(ranked.get(url, 0), score + (10 if page.endswith("/") else 4))
            category_haystack = f"{urllib.parse.urlparse(url).path} {label}".casefold()
            if any(token in category_haystack for token in ("product", "catalog", "camera", "module", "motor", "receiver", "support", "download")):
                category_candidates.append((score, url))
        if page.endswith("/"):
            category_candidates.sort(key=lambda item: (-item[0], len(item[1])))
            for _, candidate in category_candidates[: max(0, crawl_budget - 1)]:
                if candidate not in visited and candidate not in seed_pages:
                    seed_pages.append(candidate)

    ordered = sorted(ranked.items(), key=lambda item: (-item[1], len(item[0]), item[0]))
    return [url for url, score in ordered if score > 0][:max_results]


def _native_domain_hypotheses(manufacturer: str) -> List[str]:
    """Generate a tiny set of untrusted domain guesses for cold-start verification."""
    raw_tokens = [
        token for token in re.findall(r"[a-z0-9]+", _text(manufacturer).casefold())
        if token and token not in _DISCOVERY_CORPORATE_TOKENS
    ]
    if not raw_tokens:
        return []
    stems: List[str] = []
    joined = "".join(raw_tokens)
    if joined:
        stems.append(joined)
    if len(raw_tokens) > 1:
        stems.append("-".join(raw_tokens))
    stems.append(raw_tokens[0])
    output: List[str] = []
    for stem in stems:
        for suffix in (".com", ".io", ".cc"):
            candidate = _normalized_domain_hypothesis(stem + suffix)
            if candidate and candidate not in output:
                output.append(candidate)
    return output[:6]


_DISCOVERY_BLOCKED_DOMAINS = {
    "digikey.com", "mouser.com", "octopart.com", "findchips.com", "arrow.com",
    "avnet.com", "newark.com", "farnell.com", "rs-online.com", "lcsc.com",
    "amazon.com", "ebay.com", "aliexpress.com", "wikipedia.org", "github.com",
}
_DISCOVERY_CORPORATE_TOKENS = {
    "inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation",
    "company", "co", "group", "holdings", "technology", "technologies",
    "electronics", "semiconductor", "semiconductors", "systems",
}



def _official_identity_search_variants(product_identity: str) -> List[str]:
    """Return compact product-search variants without turning specs into identity.

    Vendor pages often omit capacity/voltage/package prose that architecture labels
    include. Keep the exact identity first, then progressively remove common numeric
    specification tokens while preserving brand/model words. This only broadens search;
    every accepted URL still has to pass official-domain and product-page checks.
    """
    text = _text(product_identity)
    if not text:
        return []
    text = re.sub(r"^\s*(?:proposed|unverified|proposed/unverified)\s*:\s*", "", text, flags=re.I).strip()
    variants: List[str] = [text]
    cleaned = re.sub(
        r"\b\d+(?:\.\d+)?\s*(?:mah|ah|wh|v|kv|a|ma|w|kw|c|s|ghz|mhz|khz|hz|mm|cm|inch|in)\b",
        " ",
        text,
        flags=re.I,
    )
    cleaned = re.sub(r"\b(?:with|including|using)\s+[A-Za-z0-9+._/-]+(?:\s+(?:plug|connector|lead|cable))?\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -_/,")
    if cleaned and cleaned.casefold() != text.casefold():
        variants.append(cleaned)
    # Architecture labels often append an electrical role to an otherwise exact
    # model name.
    # Remove only generic role words; the resulting page still has to be on the
    # trusted manufacturer domain and corroborate product tokens before it becomes
    # evidence authority.
    generic_role_words = {
        "camera", "module", "board", "device", "gps", "gnss", "receiver",
        "transmitter", "vtx", "buzzer", "motor", "battery", "pack", "lipo",
        "antenna", "controller", "regulator", "converter", "sensor", "active",
        "passive", "electrical", "analog", "digital",
    }
    role_trimmed_tokens = [
        token for token in re.findall(r"[A-Za-z0-9+._/-]+", cleaned or text)
        if token.casefold() not in generic_role_words
    ]
    role_trimmed = " ".join(role_trimmed_tokens).strip()
    if role_trimmed and role_trimmed.casefold() not in {item.casefold() for item in variants}:
        variants.append(role_trimmed)
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9+._/-]*", cleaned or text)
    meaningful = [
        token for token in tokens
        if not re.fullmatch(r"\d+(?:\.\d+)?(?:mah|ah|wh|v|kv|a|ma|w|c|s|ghz|mhz|khz|hz|mm|cm)?", token, flags=re.I)
    ]
    if len(meaningful) > 5:
        shortened = " ".join(meaningful[:5])
        if shortened and shortened.casefold() not in {item.casefold() for item in variants}:
            variants.append(shortened)
    return variants[:3]


def _normalized_domain_hypothesis(value: Any) -> str:
    raw = _text(value).lower()
    if not raw:
        return ""
    if "://" in raw:
        raw = urllib.parse.urlparse(raw).hostname or ""
    raw = raw.strip().strip(".")
    if not re.fullmatch(r"[a-z0-9.-]+", raw) or "." not in raw:
        return ""
    if any(raw == blocked or raw.endswith("." + blocked) for blocked in _DISCOVERY_BLOCKED_DOMAINS):
        return ""
    return raw


def _normalized_official_url_hypothesis(value: Any, domain_hypothesis: Any = "") -> str:
    """Keep a model-proposed official URL as *untrusted discovery metadata*.

    The URL can only accelerate lookup. It never establishes authority: callers
    still require the hostname to match an independently trusted manufacturer
    domain and later bind the fetched content to the selected exact product/family.
    """
    raw = _text(value)
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlparse(raw if "://" in raw else f"https://{raw}")
    except Exception:
        return ""
    host = (parsed.hostname or "").casefold().strip(".")
    if parsed.scheme.casefold() != "https" or not host:
        return ""
    if any(host == blocked or host.endswith("." + blocked) for blocked in _DISCOVERY_BLOCKED_DOMAINS):
        return ""
    domain = _normalized_domain_hypothesis(domain_hypothesis)
    if domain and not (host == domain or host.endswith("." + domain)):
        return ""
    return urllib.parse.urlunparse(("https", parsed.netloc, parsed.path or "/", "", parsed.query, ""))


def _verify_hypothesized_official_domain(
    manufacturer: str,
    product_identity: str,
    domain_hypothesis: str,
    *,
    allow_public_search: bool = True,
    deadline_monotonic: float | None = None,
) -> tuple[str, str]:
    """Verify an untrusted model-proposed manufacturer domain.

    A domain hypothesis never grants authority by itself. We require a public HTTPS
    manufacturer page that corroborates the brand, then a same-domain product page
    found via bounded site search that corroborates the requested product identity.
    Only after both checks does the manufacturer registry persist the domain.
    """
    manufacturer = _text(manufacturer)
    product_identity = _text(product_identity)
    domain = _normalized_domain_hypothesis(domain_hypothesis)
    if not manufacturer or not product_identity or not domain:
        return "", ""
    manufacturer_tokens = [
        token for token in re.findall(r"[a-z0-9]+", manufacturer.casefold())
        if len(token) >= 3 and token not in _DISCOVERY_CORPORATE_TOKENS
    ]
    if not manufacturer_tokens:
        return "", ""
    try:
        homepage, _ = _http_bytes(
            f"https://{domain}/", headers={"Accept": "text/html"}, limit=1024 * 1024,
            timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
        )
    except Exception:
        return "", ""
    homepage_text = re.sub(r"\s+", " ", html.unescape(homepage.decode("utf-8", errors="replace")).casefold())
    domain_compact = re.sub(r"[^a-z0-9]", "", domain)
    brand_ok = any(token in homepage_text for token in set(manufacturer_tokens)) or any(
        re.sub(r"[^a-z0-9]", "", token) in domain_compact for token in set(manufacturer_tokens)
    )
    if not brand_ok:
        return "", ""

    for variant in _official_identity_search_variants(product_identity):
        try:
            native_urls = _native_manufacturer_site_urls(
                domain, variant, max_results=12, deadline_monotonic=deadline_monotonic
            )
        except Exception as error:
            LOGGER.debug("Native manufacturer discovery unavailable for %s on %s: %s", variant, domain, error)
            native_urls = []

        discovery_batches: List[List[str]] = [native_urls]
        if allow_public_search:
            # Only reach public search after native candidates have been exhausted.
            # This preserves the no-paid/no-search fast path when the manufacturer
            # site itself exposes enough structure to identify the product.
            discovery_batches.append([])

        for batch_index, result_urls in enumerate(discovery_batches):
            if batch_index == 1:
                try:
                    result_urls = _web_search_urls(
                        f'site:{domain} "{variant}"', max_results=10, deadline_monotonic=deadline_monotonic
                    )
                except Exception:
                    result_urls = []
            for url in result_urls[:16]:
                parsed = urllib.parse.urlparse(url)
                host = (parsed.hostname or "").casefold().strip(".")
                if parsed.scheme != "https" or not (host == domain or host.endswith("." + domain) or domain.endswith("." + host)):
                    continue
                if parsed.path.casefold().endswith(".pdf"):
                    continue
                try:
                    page, _ = _http_bytes(
                        url, headers={"Accept": "text/html"}, limit=1024 * 1024,
                        timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
                    )
                except Exception:
                    continue
                page_text = re.sub(r"\s+", " ", html.unescape(page.decode("utf-8", errors="replace")).casefold())
                product_tokens = [token for token in re.findall(r"[a-z0-9]+", variant.casefold()) if len(token) >= 3]
                if not product_tokens:
                    continue
                token_matches = sum(1 for token in set(product_tokens) if token in page_text)
                phrase = re.sub(r"[^a-z0-9]+", " ", variant.casefold()).strip()
                if phrase not in page_text and token_matches < min(2, len(set(product_tokens))):
                    continue
                get_manufacturer_registry().register_verified(
                    manufacturer,
                    domain,
                    trust_basis="verified_official_domain",
                )
                return domain, url
    return "", ""


def _allow_distributor_evidence_lookup(material: Mapping[str, Any]) -> bool:
    """Use distributors for component-like parts, not finished commercial modules.

    Part-resolution already has a manufacturer/product discovery lane. Re-entering
    DigiKey/Mouser inside evidence resolution made cameras, batteries, modules, and
    controller boards spend tens of seconds on catalogs that generally do not carry
    them. Keep that lane opt-in for packaged modules/devices.
    """
    metadata = material.get("metadata") if isinstance(material.get("metadata"), Mapping) else {}
    if material.get("allow_distributor_search") is True or metadata.get("allow_distributor_search") is True:
        return True
    if _text(os.getenv("ELECTRICAL_PART_DISTRIBUTOR_SEARCH_FOR_MODULES", "false")).lower() in {"1", "true", "yes", "on"}:
        return True
    level = _implementation_class(material)
    if level in {"prebuilt_module", "board_module", "external_device", "user_supplied_device"}:
        return False
    return True


def _discover_verified_official_domain(
    manufacturer: str,
    product_identity: str,
    *,
    allow_web_override: bool = False,
    deadline_monotonic: float | None = None,
) -> str:
    """Conservatively discover and persist an unknown official manufacturer domain.

    Search results alone are not authority. The candidate must be HTTPS, avoid
    distributor/aggregator hosts, and the fetched page must strongly corroborate
    both manufacturer and product identity before trust is persisted. A lexical
    hostname/brand match is preferred but is not required when page evidence is
    stronger (brands frequently use a longer corporate domain).
    """
    manufacturer = _text(manufacturer)
    product_identity = _text(product_identity)
    if not (MANUFACTURER_WEB_FALLBACK or allow_web_override) or not manufacturer or not product_identity:
        return ""
    registry = get_manufacturer_registry()
    if registry.lookup(manufacturer):
        return registry.primary_domain(manufacturer)

    # Native cold start: test a tiny set of lexical domain hypotheses and prove
    # them from public manufacturer content + same-domain product discovery.
    # A failed guess is discarded and never persisted.
    if ELECTRICAL_PART_NATIVE_DISCOVERY:
        for hypothesis in _native_domain_hypotheses(manufacturer):
            try:
                verified_domain, _ = _verify_hypothesized_official_domain(
                    manufacturer,
                    product_identity,
                    hypothesis,
                    allow_public_search=False,
                    deadline_monotonic=deadline_monotonic,
                )
            except Exception:
                verified_domain = ""
            if verified_domain:
                return verified_domain

    manufacturer_tokens = [
        token for token in re.findall(r"[a-z0-9]+", manufacturer.casefold())
        if len(token) >= 4 and token not in _DISCOVERY_CORPORATE_TOKENS
    ]
    identity_variants = _official_identity_search_variants(product_identity) or [product_identity]
    product_tokens = [token for token in re.findall(r"[a-z0-9]+", identity_variants[-1].casefold()) if len(token) >= 3]
    if not manufacturer_tokens or not product_tokens:
        return ""
    result_urls: List[str] = []
    search_queries = [
        f'"{manufacturer}" "{variant}" official product'
        for variant in _official_identity_search_variants(product_identity)
    ]
    for query_text in search_queries:
        try:
            discovered = _web_search_urls(
                query_text, max_results=12, deadline_monotonic=deadline_monotonic
            )
        except Exception:
            continue
        for candidate_url in discovered:
            if candidate_url not in result_urls:
                result_urls.append(candidate_url)
        if len(result_urls) >= 12:
            break
    for url in result_urls[:12]:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").casefold().strip(".")
        if parsed.scheme != "https" or not host:
            continue
        if any(host == blocked or host.endswith("." + blocked) for blocked in _DISCOVERY_BLOCKED_DOMAINS):
            continue
        host_compact = re.sub(r"[^a-z0-9]", "", host)
        host_matches_brand = any(
            re.sub(r"[^a-z0-9]", "", token) in host_compact
            for token in manufacturer_tokens
        )
        try:
            page, _ = _http_bytes(
                url, headers={"Accept": "text/html"}, limit=1024 * 1024,
                timeout_seconds=_deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic),
            )
        except Exception:
            continue
        page_text = re.sub(r"\s+", " ", html.unescape(page.decode("utf-8", errors="replace")).casefold())
        manufacturer_matches = sum(1 for token in set(manufacturer_tokens) if token in page_text)
        product_matches = sum(1 for token in set(product_tokens) if token in page_text)
        if manufacturer_matches < 1 or product_matches < 1:
            continue
        # Brand domains are often not literal brand names (for example an
        # acronym may use a longer corporate domain).  A lexical host match is
        # strong evidence, but when it is absent require a stronger page-content
        # match before persisting trust.  Search-result provenance alone never
        # establishes authority.
        if not host_matches_brand:
            normalized_identity = re.sub(r"[^a-z0-9]+", " ", product_identity.casefold()).strip()
            exact_phrase_match = bool(normalized_identity and normalized_identity in page_text)
            required_product_matches = min(2, len(set(product_tokens)))
            if not exact_phrase_match and product_matches < required_product_matches:
                continue
        registry.register_verified(manufacturer, host, trust_basis="verified_official_domain")
        return host
    return ""


class _OfficialProductPageParser(HTMLParser):
    """Small dependency-free extractor for manufacturer product pages.

    Search engines and distributor links are discovery only. This parser is
    invoked only after the URL is already bound to a trusted manufacturer
    domain, so it can focus on preserving electrically useful page content and
    discovering same-domain technical documents.
    """

    _BREAK_TAGS = {
        "p", "div", "li", "tr", "td", "th", "section", "article", "h1",
        "h2", "h3", "h4", "h5", "h6", "br", "dt", "dd",
    }

    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.text_parts: List[str] = []
        self.links: List[tuple[str, str]] = []
        self.meta: List[str] = []
        self.json_ld: List[str] = []
        self._current_href = ""
        self._current_link_text: List[str] = []
        self._in_json_ld = False
        self._json_ld_buffer: List[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.casefold()
        values = {str(key).casefold(): _text(value) for key, value in attrs}
        if tag in {"style", "noscript", "svg"}:
            self._skip_depth += 1
            return
        if tag == "script":
            content_type = values.get("type", "").casefold()
            if "ld+json" in content_type:
                self._in_json_ld = True
                self._json_ld_buffer = []
            else:
                self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in self._BREAK_TAGS:
            self.text_parts.append("\n")
        if tag == "a":
            self._current_href = _text(values.get("href"))
            self._current_link_text = []
        elif tag == "meta":
            key = _text(values.get("name") or values.get("property") or values.get("itemprop"))
            content = _text(values.get("content"))
            if key and content:
                self.meta.append(f"{key}: {content}")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.casefold()
        if tag in {"style", "noscript", "svg"}:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if tag == "script":
            if self._in_json_ld:
                raw = "".join(self._json_ld_buffer).strip()
                if raw:
                    self.json_ld.append(raw)
                self._in_json_ld = False
                self._json_ld_buffer = []
            elif self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag == "a" and self._current_href:
            href = urllib.parse.urljoin(self.base_url, self._current_href)
            label = re.sub(r"\s+", " ", " ".join(self._current_link_text)).strip()
            self.links.append((href, label))
            self._current_href = ""
            self._current_link_text = []
        if tag in self._BREAK_TAGS:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self._json_ld_buffer.append(data)
            return
        if self._skip_depth:
            return
        value = _text(data)
        if not value:
            return
        self.text_parts.append(value)
        if self._current_href:
            self._current_link_text.append(value)


def _json_ld_evidence_lines(raw_values: Sequence[str]) -> List[str]:
    """Flatten useful JSON-LD product fields without trusting arbitrary scripts."""
    useful_keys = {
        "name", "mpn", "model", "sku", "description", "brand", "manufacturer",
        "category", "additionalproperty", "propertyid", "value", "unittext",
    }
    lines: List[str] = []
    seen: set[str] = set()

    def walk(value: Any, prefix: str = "") -> None:
        if isinstance(value, Mapping):
            for key, nested in value.items():
                token = _text(key).casefold()
                if token in useful_keys and not isinstance(nested, (Mapping, list)):
                    line = f"{prefix}{key}: {_text(nested)}".strip()
                    if _text(nested) and line not in seen:
                        seen.add(line)
                        lines.append(line)
                walk(nested, prefix)
        elif isinstance(value, list):
            for nested in value:
                walk(nested, prefix)

    for raw in raw_values:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        walk(parsed)
    return lines


def _official_product_page_prefers_browser(url: str) -> bool:
    """Use manufacturer capability metadata for browser-first retrieval."""
    return get_manufacturer_adapter_for_url(_text(url)).preferred_fetch_strategy(_text(url)) == "browser_first"


def _official_product_page_details(
    url: str,
    *,
    max_chars: int = 90000,
    deadline_monotonic: float | None = None,
    source_context: Mapping[str, Any] | None = None,
) -> tuple[List[Dict[str, Any]], str, List[Dict[str, str]]]:
    artifact = None
    already_rendered = False
    try:
        artifact = _hardware_evidence_research_service().cached_artifact(url)
    except Exception:
        artifact = None
    if artifact is not None and artifact.content:
        raw = bytes(artifact.content)
        headers = {"Content-Type": artifact.content_type or "text/html"}
        already_rendered = bool(getattr(artifact, "rendered", False))
    else:
        _check_evidence_deadline(deadline_monotonic, "official product page fetch")
        usable = _remaining_operation_seconds(
            deadline_monotonic, "official product page fetch", cleanup_reserve_seconds=2.5
        )
        raw, headers = b"", {}
        if _official_product_page_prefers_browser(url):
            try:
                service = _hardware_evidence_research_service()
                service._render_parse(url, timings={}, deadline_monotonic=deadline_monotonic)
                rendered = service.cached_artifact(url)
                if rendered is not None and rendered.content:
                    raw = bytes(rendered.content)
                    headers = {"Content-Type": rendered.content_type or "text/html"}
                    already_rendered = True
            except Exception:
                pass
        try:
            if not raw:
                raw, headers = _http_bytes(
                    url,
                    headers={"Accept": "text/html,application/xhtml+xml"},
                    limit=2 * 1024 * 1024,
                    timeout_seconds=(min(HTTP_TIMEOUT_SECONDS, usable) if usable is not None else None),
                )
        except urllib.error.HTTPError as error:
            # Reuse the provider-independent browser fallback for public
            # manufacturer HTML that rejects urllib with 403/429.  Rendering is
            # retrieval only; authority still comes from the already-verified
            # manufacturer domain and the normal identity-binding gate below.
            if error.code not in {403, 429}:
                raise
            service = _hardware_evidence_research_service()
            try:
                service._fetch_parse(
                    url, manufacturer="", deadline_monotonic=deadline_monotonic
                )
                rendered = service.cached_artifact(url)
            except Exception:
                raise error
            if rendered is None or not rendered.content:
                raise error
            raw = bytes(rendered.content)
            headers = {"Content-Type": rendered.content_type or "text/html"}
            already_rendered = bool(getattr(rendered, "rendered", False))

    # Some manufacturer storefronts return HTTP 200 with a large Shoplazza/JS
    # shell.  Because the shell contains navigation text, the generic short-page
    # browser heuristic is not sufficient.  Render the exact product page once
    # before identity/rating extraction; if Chromium is unavailable, retain the
    # bounded static response and let the normal identity gate fail safely.
    if not already_rendered and _official_product_page_prefers_browser(url):
        try:
            service = _hardware_evidence_research_service()
            service._render_parse(url, timings={}, deadline_monotonic=deadline_monotonic)
            rendered = service.cached_artifact(url)
            if rendered is not None and rendered.content:
                raw = bytes(rendered.content)
                headers = {"Content-Type": rendered.content_type or "text/html"}
                already_rendered = True
        except Exception:
            pass

    content_type = _text(headers.get("Content-Type")).lower()
    if raw:
        context = source_context if isinstance(source_context, Mapping) else {}
        documentation = normalize_documentation(context.get("documentation"), context) if context else {}
        manufacturer = _text(documentation.get("manufacturer") or context.get("manufacturer"))
        identity = _typed_selected_identity(context, documentation) if context else None
        registry = get_manufacturer_registry()
        _snapshot_fetched_content(
            source_url=url,
            content=raw,
            manufacturer=manufacturer,
            source_type=EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE.value,
            authority=(SourceAuthority.MANUFACTURER if manufacturer and registry.is_domain_trusted(manufacturer, url) else SourceAuthority.UNKNOWN),
            domain_trusted=bool(manufacturer and registry.is_domain_trusted(manufacturer, url)),
            identity=identity,
            parser_version="official_product_page_parser:1",
            rendered=already_rendered,
            provider=(getattr(artifact, "provider", "") if artifact is not None else ("playwright_headless" if already_rendered else "schematic_http")),
            mime_type=content_type or "text/html",
        )
    if "html" not in content_type and b"<html" not in raw[:2048].lower():
        raise ValueError("Official product URL did not return HTML content.")

    source = raw.decode("utf-8", errors="replace")
    parser = _OfficialProductPageParser(url)
    parser.feed(source)
    parser.close()

    candidate_lines: List[str] = []
    candidate_lines.extend(parser.meta)
    candidate_lines.extend(_json_ld_evidence_lines(parser.json_ld))
    candidate_lines.extend(re.split(r"[\r\n]+", " ".join(parser.text_parts).replace(" \n ", "\n")))

    lines: List[str] = []
    seen: set[str] = set()
    chars = 0
    for raw_line in candidate_lines:
        line = re.sub(r"\s+", " ", html.unescape(_text(raw_line))).strip()
        if len(line) < 3 or line in seen:
            continue
        seen.add(line)
        lines.append(line)
        chars += len(line) + 1
        if chars >= max_chars:
            break
    clean = "\n".join(lines)[:max_chars]

    base_host = (urllib.parse.urlparse(url).hostname or "").casefold().strip(".")
    documents: List[Dict[str, str]] = []
    document_seen: set[str] = set()
    keywords = ("datasheet", "data-sheet", "manual", "reference", "user guide", "user-guide", "specification", "spec sheet", "pinout")
    for href, label in parser.links:
        try:
            parsed = urllib.parse.urlparse(href)
            host = (parsed.hostname or "").casefold().strip(".")
        except Exception:
            continue
        if parsed.scheme not in {"http", "https"} or not host:
            continue
        if base_host and not (host == base_host or host.endswith("." + base_host) or base_host.endswith("." + host)):
            continue
        path_and_label = f"{parsed.path} {label}".casefold()
        is_pdf = parsed.path.casefold().endswith(".pdf")
        if not is_pdf and not any(keyword in path_and_label for keyword in keywords):
            continue
        normalized = urllib.parse.urlunparse(parsed._replace(fragment=""))
        if normalized in document_seen:
            continue
        document_seen.add(normalized)
        documents.append({"url": normalized, "label": label, "is_pdf": "1" if is_pdf else "0"})

    document_hash = hashlib.sha256(raw).hexdigest()
    pages = [{"page": 1, "score": 1, "text": clean}] if clean else []
    return pages, document_hash, documents


def _official_product_page_evidence_pages(
    url: str,
    *,
    max_chars: int = 90000,
    deadline_monotonic: float | None = None,
    source_context: Mapping[str, Any] | None = None,
) -> tuple[List[Dict[str, Any]], str]:
    """Fetch trusted manufacturer HTML as first-class authoritative evidence."""
    pages, document_hash, _ = _official_product_page_details(
        url, max_chars=max_chars, deadline_monotonic=deadline_monotonic, source_context=source_context
    )
    return pages, document_hash


def _official_product_page_document_links(
    url: str, *, deadline_monotonic: float | None = None
) -> List[Dict[str, str]]:
    """Discover same-domain technical documents linked by a trusted product page."""
    _, _, documents = _official_product_page_details(
        url, max_chars=24000, deadline_monotonic=deadline_monotonic
    )
    return documents


def _official_product_page_evidence_pages_with_deadline(
    url: str, deadline_monotonic: float | None, source_context: Mapping[str, Any] | None = None
) -> tuple[List[Dict[str, Any]], str]:
    """Preserve one-argument provider/test shims while bounding production I/O."""
    try:
        return _official_product_page_evidence_pages(
            url, deadline_monotonic=deadline_monotonic, source_context=source_context
        )
    except TypeError as error:
        message = str(error)
        if "source_context" in message:
            try:
                return _official_product_page_evidence_pages(url, deadline_monotonic=deadline_monotonic)
            except TypeError as nested:
                if "deadline_monotonic" not in str(nested):
                    raise
                return _official_product_page_evidence_pages(url)
        if "deadline_monotonic" not in message:
            raise
        return _official_product_page_evidence_pages(url)


_OFFICIAL_IDENTITY_GENERIC_TOKENS = {
    "the", "and", "for", "with", "module", "board", "device", "product",
    "controller", "sensor", "camera", "receiver", "transmitter", "motor",
    "battery", "pack", "development", "dev", "kit", "breakout", "official",
}


def _identity_words(value: Any) -> List[str]:
    return [token for token in re.findall(r"[a-z0-9]+", _text(value).casefold()) if token]


def _compact_identity(value: Any) -> str:
    return "".join(_identity_words(value))


def _canonical_known_source_override(
    material: Mapping[str, Any],
    documentation: Mapping[str, Any],
) -> Dict[str, Any]:
    """Apply manufacturer-generic deterministic source hypotheses.

    Compatibility wrapper retained for callers/tests that historically invoked
    the live-blocker override.  Exact SKU/URL pairs are intentionally forbidden:
    adapters may contribute only manufacturer-level family/orderable routes.
    """
    result = deepcopy(dict(documentation or {}))
    registry = get_manufacturer_registry()
    identity = normalize_part_identity(
        {**deepcopy(dict(material)), "documentation": deepcopy(result)},
        display_query=_text(material.get("exact_part") or material.get("name") or material.get("model")),
    )
    manufacturer = registry.canonical_name(_text(
        identity.get("manufacturer") or result.get("manufacturer") or material.get("manufacturer")
    ))
    if not manufacturer:
        return result

    candidates = source_candidates_for(identity, manufacturer)
    product = next((item.url for item in candidates if item.source_type in {"manufacturer_product_page", "manufacturer_ordering_page"}), "")
    datasheet = next((item.url for item in candidates if item.source_type == "manufacturer_datasheet"), "")
    if datasheet:
        result["datasheet_url"] = datasheet
    if product:
        result["manufacturer_product_url"] = product
    return result


def _normalized_selected_identity(
    material: Mapping[str, Any],
    documentation: Mapping[str, Any],
) -> Dict[str, Any]:
    registry = get_manufacturer_registry()
    identity = normalize_part_identity(
        {**deepcopy(dict(material)), "documentation": deepcopy(dict(documentation or {}))},
        display_query=_text(material.get("exact_part") or material.get("name") or material.get("model")),
    )
    manufacturer = _text(identity.get("manufacturer") or documentation.get("manufacturer") or material.get("manufacturer"))
    if manufacturer:
        identity["manufacturer"] = registry.canonical_name(manufacturer)
    return identity


def _document_identity_match(
    material: Mapping[str, Any],
    documentation: Mapping[str, Any],
    pages: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    identity = _normalized_selected_identity(material, documentation)
    result = match_manufacturer_document(
        identity,
        material=material,
        documentation=documentation,
        pages=pages,
    )
    return {**result, "normalized_identity": identity}


def _document_identity_binding(
    material: Mapping[str, Any],
    documentation: Mapping[str, Any],
    pages: Sequence[Mapping[str, Any]],
) -> tuple[str, str]:
    """Compatibility wrapper around structured product/family binding."""
    match = _document_identity_match(material, documentation, pages)
    if match.get("accepted") is not True:
        return "", ""
    return _text(match.get("binding")), _text(match.get("matched_identity") or match.get("product_family"))


def _official_source_type(url: str, document_title: str = "") -> str:
    title = _text(document_title).casefold()
    path = urllib.parse.urlparse(url).path.casefold()
    if "integration" in title or "integration" in path:
        return "manufacturer_integration_guide"
    if "wiring" in title or "wiring" in path:
        return "manufacturer_wiring_guide"
    if "manual" in title or "manual" in path or "user-guide" in path or "user_guide" in path:
        return "manufacturer_manual"
    if path.endswith(".pdf") or "datasheet" in title or "datasheet" in path:
        return "manufacturer_datasheet"
    return "manufacturer_product_page"


def _document_title(pages: Sequence[Mapping[str, Any]], fallback: str) -> str:
    for page in pages:
        if not isinstance(page, Mapping):
            continue
        for line in _text(page.get("text")).splitlines():
            line = re.sub(r"\s+", " ", line).strip()
            if 3 <= len(line) <= 220:
                return line
    return fallback


def _extracted_fact_types(evidence: Mapping[str, Any]) -> List[str]:
    facts: List[str] = []
    if any(_list(evidence.get(key)) for key in (
        "package_pins", "external_pads", "external_connectors", "external_terminal_labels",
        "connector_terminals", "pigtail_terminals",
    )):
        facts.append("physical_terminals")
    if any(_list(evidence.get(key)) for key in (
        "supply_ranges", "current_ratings", "battery_ratings", "motor_ratings", "logic_levels", "recommended_operating_limits", "absolute_maximums",
    )):
        facts.append("electrical_ratings")
    if _list(evidence.get("mechanical_dimensions")):
        facts.append("mechanical_dimensions")
    if (
        _list(evidence.get("interfaces"))
        or _text(evidence.get("protocol_compatibility"))
        or _text(evidence.get("firmware_compatibility"))
        or evidence.get("channel_count") not in (None, "")
    ):
        facts.append("electrical_interfaces")
    if _list(evidence.get("required_support")):
        facts.append("support_recommendations")
    if _list(evidence.get("reference_circuit_facts")):
        facts.append("reference_circuit")
    return facts


def _promoted_proof_fields(evidence: Mapping[str, Any]) -> List[str]:
    """Machine-readable proof fields established by one promoted source."""
    fields = ["official_manufacturer_documentation", "evidence"]
    fact_types = set(_extracted_fact_types(evidence))
    if "electrical_ratings" in fact_types:
        fields.append("verified_ratings")
    if "electrical_interfaces" in fact_types:
        fields.append("verified_electrical_interface")
    if "physical_terminals" in fact_types:
        fields.append("physical_terminals")
    if "support_recommendations" in fact_types or "reference_circuit" in fact_types:
        fields.append("support_requirements")
    if "mechanical_dimensions" in fact_types:
        fields.append("mechanical_dimensions")
    return fields


def _merge_implementation_evidence(
    material: Mapping[str, Any],
    previous: Mapping[str, Any],
    refreshed: Mapping[str, Any],
) -> Dict[str, Any]:
    """Monotonic evidence merge: refreshes may add proof but never erase it."""
    merged = deepcopy(dict(previous or {}))
    for key, value in dict(refreshed or {}).items():
        if isinstance(value, Mapping):
            current = merged.get(key) if isinstance(merged.get(key), Mapping) else {}
            merged[key] = {**deepcopy(dict(current)), **deepcopy(dict(value))}
        elif isinstance(value, list):
            combined = list(deepcopy(merged.get(key))) if isinstance(merged.get(key), list) else []
            for item in value:
                if item not in combined:
                    combined.append(deepcopy(item))
            merged[key] = combined
        elif value not in (None, "", [], {}):
            merged[key] = deepcopy(value)
    return _sanitize_implementation_evidence(material, merged)


def _has_bound_manufacturer_record(evidence: Mapping[str, Any], source_url: str = "") -> bool:
    for raw in _list(evidence.get("evidence_records")):
        if not isinstance(raw, Mapping):
            continue
        if _text(raw.get("authority")).casefold() != "manufacturer":
            continue
        if not (raw.get("verified_domain") is True or raw.get("document_authorship_verified") is True):
            continue
        if _text(raw.get("identity_binding")) not in {"exact_product", "product_family_variant"}:
            continue
        if source_url and _text(raw.get("source_url")) != source_url:
            continue
        if _text(raw.get("content_hash")):
            return True
    return False


def _document_manufacturer_authorship_verified(
    manufacturer: str,
    pages: Sequence[Mapping[str, Any]],
) -> bool:
    """Verify manufacturer authorship from document contents, independent of host.

    This is used only for authorized distributor/CDN mirrors.  It deliberately
    requires the canonical manufacturer name (or a non-trivial registered alias)
    to appear in the fetched document; a distributor API's manufacturer field is
    not sufficient by itself.
    """
    manufacturer = _text(manufacturer)
    if not manufacturer or not pages:
        return False
    registry = get_manufacturer_registry()
    record = registry.lookup(manufacturer) or {}
    names = [_text(record.get("canonical_name") or manufacturer)]
    names.extend(_text(item) for item in _list(record.get("aliases")) if _text(item))
    corpus = "\n".join(_text(page.get("text")) for page in pages[:8] if isinstance(page, Mapping))
    if not corpus:
        return False
    corpus_fold = corpus.casefold()
    corpus_compact = re.sub(r"[^a-z0-9]+", "", corpus_fold)
    for name in names:
        folded = name.casefold().strip()
        if not folded:
            continue
        compact = re.sub(r"[^a-z0-9]+", "", folded)
        if len(compact) >= 5 and compact in corpus_compact:
            return True
        # Short aliases such as TI/ST are accepted only as standalone tokens.
        if 2 <= len(folded) <= 4 and re.search(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", corpus, re.I):
            return True
    return False


def _promote_manufacturer_document_mirror(
    material: Mapping[str, Any],
    documentation: Mapping[str, Any],
    evidence: Mapping[str, Any],
    *,
    pages: Sequence[Mapping[str, Any]],
    source_url: str,
    content_hash: str,
    retrieval_via: str,
) -> tuple[Dict[str, Any], Dict[str, Any] | None]:
    """Promote a manufacturer-authored document retrieved through a mirror.

    Host trust is intentionally *not* inherited from DigiKey/Mouser.  Authority
    is established by (1) a verified distributor retrieval lane, (2) manufacturer
    authorship visible in the document, and (3) exact-product or proven-family
    identity binding.
    """
    manufacturer = _text(documentation.get("manufacturer") or material.get("manufacturer"))
    if not manufacturer or not source_url or not content_hash:
        return _sanitize_implementation_evidence(material, evidence), None
    if not _document_manufacturer_authorship_verified(manufacturer, pages):
        return _sanitize_implementation_evidence(material, evidence), None
    identity_match = _document_identity_match(material, documentation, pages)
    if identity_match.get("accepted") is not True:
        return _sanitize_implementation_evidence(material, evidence), None
    evidence_document = _stored_evidence_document(source_url, content_hash)
    typed_binding = _typed_binding_for_match(evidence_document, material, documentation, identity_match)
    if evidence_document is not None and not binding_allows_authoritative_promotion(typed_binding):
        return _sanitize_implementation_evidence(material, evidence), None

    registry = get_manufacturer_registry()
    binding = _text(identity_match.get("binding"))
    normalized_identity = deepcopy(dict(identity_match.get("normalized_identity") or {}))
    proven_family = _text(identity_match.get("product_family") or normalized_identity.get("product_family"))
    selected_variant = _text(identity_match.get("orderable_variant") or normalized_identity.get("orderable_variant") or normalized_identity.get("mpn"))
    exact_product = _text(normalized_identity.get("exact_product") or material.get("exact_part") or identity_match.get("matched_identity"))
    mpn = _text(normalized_identity.get("mpn") or documentation.get("mpn") or material.get("mpn") or material.get("manufacturer_part_number"))
    host = (urllib.parse.urlparse(source_url).hostname or "").casefold().strip(".")
    payload = {
        "manufacturer": registry.canonical_name(manufacturer),
        "exact_product": exact_product,
        "mpn": mpn,
        "product_family": proven_family,
        "orderable_variant": selected_variant,
        "source_url": source_url,
        "content_hash": content_hash,
        "identity_binding": binding,
        "retrieval_via": _text(retrieval_via),
    }
    evidence_id = f"manufacturer_mirror_evidence_{_json_hash(payload)[:20]}"
    family_relationship: Dict[str, Any] = {}
    if binding == "product_family_variant" and proven_family and selected_variant:
        family_relationship = {
            "proven": True,
            "manufacturer": registry.canonical_name(manufacturer),
            "product_family": proven_family,
            "orderable_variant": selected_variant,
            "exact_product": exact_product,
            "mpn": mpn,
            "evidence_id": evidence_id,
            "source_url": source_url,
            "content_hash": content_hash,
            "match_strength": _text(identity_match.get("match_strength")),
            "variant_row": deepcopy(dict(identity_match.get("variant_row") or {})),
        }
        normalized_identity["product_family"] = proven_family
        normalized_identity["family_relationship"] = deepcopy(family_relationship)

    record = {
        "evidence_id": evidence_id,
        "source_type": "manufacturer_datasheet_mirror",
        "source_url": source_url,
        "source_domain": host,
        "authority": "manufacturer",
        "manufacturer": registry.canonical_name(manufacturer),
        "product_family": proven_family,
        "exact_product": exact_product,
        "mpn": mpn,
        "model": _text(normalized_identity.get("model")),
        "package_variant": _text(normalized_identity.get("package_variant")),
        "orderable_variant": selected_variant,
        "document_title": _document_title(pages, "Manufacturer datasheet mirror"),
        "verified_domain": False,
        "document_authorship_verified": True,
        "retrieval_via": _text(retrieval_via),
        "identity_binding": binding,
        "identity_match_strength": _text(identity_match.get("match_strength")),
        "family_relationship": family_relationship,
        "extracted_fact_types": _extracted_fact_types(evidence),
        "promoted_proof_fields": _promoted_proof_fields(evidence),
        "retrieval_timestamp": _utc_now(),
        "content_hash": content_hash,
    }
    if evidence_document is not None:
        record = evidence_document_to_legacy(evidence_document, base=record)
    if typed_binding is not None:
        record["evidence_binding"] = evidence_identity_binding_to_dict(typed_binding)
    merged = deepcopy(dict(evidence))
    records = [deepcopy(dict(item)) for item in _list(merged.get("evidence_records")) if isinstance(item, Mapping)]
    by_id = {_text(item.get("evidence_id") or item.get("id")): item for item in records if _text(item.get("evidence_id") or item.get("id"))}
    by_id[evidence_id] = record
    merged["evidence_records"] = list(by_id.values())
    if normalized_identity:
        merged["normalized_identity"] = normalized_identity
    if family_relationship:
        merged["family_relationship"] = family_relationship
    return _sanitize_implementation_evidence(material, merged), record


def _promote_official_evidence_record(
    material: Mapping[str, Any],
    documentation: Mapping[str, Any],
    evidence: Mapping[str, Any],
    *,
    pages: Sequence[Mapping[str, Any]],
    source_url: str,
    content_hash: str,
) -> tuple[Dict[str, Any], Dict[str, Any] | None]:
    manufacturer = _text(documentation.get("manufacturer") or material.get("manufacturer"))
    registry = get_manufacturer_registry()
    if not manufacturer or not source_url or not content_hash or not registry.is_domain_trusted(manufacturer, source_url):
        return _sanitize_implementation_evidence(material, evidence), None

    identity_match = _document_identity_match(material, documentation, pages)
    if identity_match.get("accepted") is not True:
        return _sanitize_implementation_evidence(material, evidence), None
    evidence_document = _stored_evidence_document(source_url, content_hash)
    typed_binding = _typed_binding_for_match(evidence_document, material, documentation, identity_match)
    if evidence_document is not None and not binding_allows_authoritative_promotion(typed_binding):
        return _sanitize_implementation_evidence(material, evidence), None

    binding = _text(identity_match.get("binding"))
    matched_identity = _text(identity_match.get("matched_identity"))
    normalized_identity = deepcopy(dict(identity_match.get("normalized_identity") or {}))
    proven_family = _text(identity_match.get("product_family") or normalized_identity.get("product_family"))
    selected_variant = _text(identity_match.get("orderable_variant") or normalized_identity.get("orderable_variant") or normalized_identity.get("mpn"))
    title = _document_title(pages, "Manufacturer documentation")
    exact_product = _text(normalized_identity.get("exact_product") or material.get("exact_part") or matched_identity)
    mpn = _text(normalized_identity.get("mpn") or documentation.get("mpn") or material.get("mpn") or material.get("manufacturer_part_number"))
    host = (urllib.parse.urlparse(source_url).hostname or "").casefold().strip(".")
    identity_payload = {
        "manufacturer": registry.canonical_name(manufacturer),
        "exact_product": exact_product,
        "mpn": mpn,
        "product_family": proven_family,
        "orderable_variant": selected_variant,
        "source_url": source_url,
        "content_hash": content_hash,
        "identity_binding": binding,
    }
    evidence_id = f"manufacturer_evidence_{_json_hash(identity_payload)[:20]}"
    family_relationship: Dict[str, Any] = {}
    if binding == "product_family_variant" and proven_family and selected_variant:
        family_relationship = {
            "proven": True,
            "manufacturer": registry.canonical_name(manufacturer),
            "product_family": proven_family,
            "orderable_variant": selected_variant,
            "exact_product": exact_product,
            "mpn": mpn,
            "evidence_id": evidence_id,
            "source_url": source_url,
            "content_hash": content_hash,
            "match_strength": _text(identity_match.get("match_strength")),
            "variant_row": deepcopy(dict(identity_match.get("variant_row") or {})),
        }
        normalized_identity["product_family"] = proven_family
        normalized_identity["family_relationship"] = deepcopy(family_relationship)

    record = {
        "evidence_id": evidence_id,
        "source_type": _official_source_type(source_url, title),
        "source_url": source_url,
        "source_domain": host,
        "authority": "manufacturer",
        "manufacturer": registry.canonical_name(manufacturer),
        "product_family": proven_family,
        "exact_product": exact_product,
        "mpn": mpn,
        "model": _text(normalized_identity.get("model")),
        "package_variant": _text(normalized_identity.get("package_variant")),
        "orderable_variant": selected_variant,
        "document_title": title,
        "verified_domain": True,
        "identity_binding": binding,
        "identity_match_strength": _text(identity_match.get("match_strength")),
        "family_relationship": family_relationship,
        "extracted_fact_types": _extracted_fact_types(evidence),
        "promoted_proof_fields": _promoted_proof_fields(evidence),
        "retrieval_timestamp": _utc_now(),
        "content_hash": content_hash,
    }
    if evidence_document is not None:
        record = evidence_document_to_legacy(evidence_document, base=record)
    if typed_binding is not None:
        record["evidence_binding"] = evidence_identity_binding_to_dict(typed_binding)
    merged = deepcopy(dict(evidence))
    records = [deepcopy(dict(item)) for item in _list(merged.get("evidence_records")) if isinstance(item, Mapping)]
    by_id = {_text(item.get("evidence_id") or item.get("id")): item for item in records if _text(item.get("evidence_id") or item.get("id"))}
    by_id[evidence_id] = record
    merged["evidence_records"] = list(by_id.values())
    if normalized_identity:
        merged["normalized_identity"] = normalized_identity
    if family_relationship:
        merged["family_relationship"] = family_relationship
    return _sanitize_implementation_evidence(material, merged), record


def _verified_official_html_page(
    material: Mapping[str, Any],
    documentation: Mapping[str, Any],
    url: str,
    *,
    deadline_monotonic: float | None = None,
) -> bool:
    try:
        pages, _ = _official_product_page_evidence_pages_with_deadline(url, deadline_monotonic, {**material, "documentation": documentation})
    except Exception:
        return False
    binding, _ = _document_identity_binding(material, documentation, pages)
    return bool(binding)


def _manufacturer_documentation_lookup(
    material: Mapping[str, Any],
    documentation: Mapping[str, Any],
    distributor_results: Sequence[Mapping[str, Any]],
    *,
    allow_web_override: bool = False,
    deadline_monotonic: float | None = None,
) -> Dict[str, str] | None:
    """Find manufacturer-authoritative documentation for one selected product.

    Distributor results are discovery/provenance inputs, not automatically
    manufacturer documentation. A distributor-hosted PDF mirror must never block
    a later search of the verified manufacturer domain.
    """
    manufacturer = _manufacturer_name_hint(material, documentation)
    registry = get_manufacturer_registry()

    # Authorized distributor records may carry direct links to the manufacturer's
    # own product page/datasheet. Reuse only links that are already trusted for the
    # normalized manufacturer; ignore distributor/CDN mirrors here.
    trusted_datasheet = ""
    trusted_product_page = ""
    for result in distributor_results:
        result_manufacturer = _text(result.get("manufacturer") or manufacturer)
        if not manufacturer and result_manufacturer:
            manufacturer = result_manufacturer
        for key, target in (("datasheet_url", "datasheet"), ("manufacturer_product_url", "product")):
            url = _text(result.get(key))
            if not url or not result_manufacturer or not registry.is_domain_trusted(result_manufacturer, url):
                continue
            if target == "datasheet" and not trusted_datasheet:
                trusted_datasheet = url
            elif target == "product" and not trusted_product_page:
                trusted_product_page = url
    if trusted_datasheet or trusted_product_page:
        return {"datasheet_url": trusted_datasheet, "manufacturer_product_url": trusted_product_page}

    if not (MANUFACTURER_WEB_FALLBACK or allow_web_override):
        return None
    query = _text(documentation.get("mpn") or material.get("product_code") or material.get("exact_part") or material.get("name"))
    if not query:
        return None

    # Candidate discovery may provide exact official URL hypotheses. They are
    # never evidence by themselves, but when the manufacturer domain is already
    # independently trusted they let us bypass slow/fragile public site-search.
    # Content identity is still verified before EvidenceRecord promotion.
    domain = registry.primary_domain(manufacturer)
    if domain:
        product_hypothesis = _normalized_official_url_hypothesis(
            material.get("official_product_url_hypothesis") or documentation.get("official_product_url_hypothesis"),
            domain,
        )
        datasheet_hypothesis = _normalized_official_url_hypothesis(
            material.get("official_datasheet_url_hypothesis") or documentation.get("official_datasheet_url_hypothesis"),
            domain,
        )
        # Do not promote or return URL hypotheses directly. The research service
        # consumes them as manufacturer-domain discovery seeds, fetches/parses
        # them, and can recover through native/external discovery if a guess is
        # stale or wrong. Canonical identity/authority checks still happen later.
    defer_public_search = material.get("defer_public_manufacturer_search") is True
    if not domain and manufacturer:
        hypothesis = _text(
            material.get("official_domain_hypothesis")
            or documentation.get("official_domain_hypothesis")
        )
        if hypothesis:
            verified_domain, verified_product_url = _verify_hypothesized_official_domain(
                manufacturer, query, hypothesis, deadline_monotonic=deadline_monotonic
            )
            if verified_domain and verified_product_url:
                return {"datasheet_url": "", "manufacturer_product_url": verified_product_url}
        if defer_public_search:
            return None
        domain = _discover_verified_official_domain(
            manufacturer, query, allow_web_override=allow_web_override,
            deadline_monotonic=deadline_monotonic,
        )
    if not domain:
        return None

    # Manufacturer capability adapters may contribute deterministic family or
    # orderable source hypotheses.  These are generic manufacturer conventions
    # (never exact live-blocker URLs) and remain subject to fetch + identity gates.
    canonical_manufacturer = registry.canonical_name(manufacturer) if manufacturer else ""
    normalized_identity = normalize_part_identity(
        {**deepcopy(dict(material)), "documentation": deepcopy(dict(documentation or {}))},
        display_query=query,
    )
    adapter_candidates = [
        candidate for candidate in source_candidates_for(normalized_identity, canonical_manufacturer)
        if registry.is_domain_trusted(canonical_manufacturer, candidate.url)
    ]
    if adapter_candidates:
        datasheet = next((item.url for item in adapter_candidates if item.source_type == "manufacturer_datasheet"), "")
        product = next((item.url for item in adapter_candidates if item.source_type in {"manufacturer_product_page", "manufacturer_ordering_page"}), "")
        # A manufacturer adapter may know only a stable family page while the
        # selected identity is an exact orderable listed in that family's PDF.
        # Following same-domain technical links here is source discovery only;
        # the family HTML is NOT promoted as exact-product evidence. The linked
        # document must still fetch and bind the selected identity downstream.
        if product and not datasheet:
            try:
                linked_documents = _official_product_page_document_links(
                    product, deadline_monotonic=deadline_monotonic
                )
            except Exception:
                linked_documents = []
            for item in linked_documents:
                candidate = _text(item.get("url"))
                if (
                    candidate
                    and item.get("is_pdf") == "1"
                    and registry.is_domain_trusted(canonical_manufacturer, candidate)
                ):
                    datasheet = candidate
                    break
        if datasheet:
            # Prefer the document capable of binding an exact orderable over a
            # family HTML page that may correctly fail exact identity binding.
            return {"datasheet_url": datasheet, "manufacturer_product_url": ""}
        if product:
            return {"datasheet_url": "", "manufacturer_product_url": product}

    # A caller may defer public search for budget reasons, but native/cache
    # research remains useful and should still validate any concrete hypotheses.
    research_escalation = _text(material.get("evidence_research_escalation")).casefold()
    if research_escalation in {"alternate_evidence_lane", "alternate_official_source"}:
        # A proof-specific retry that already exhausted the identical source set
        # must actually change lanes. EXTERNAL still fetches/validates native
        # manufacturer candidates first, then forces the configured public-web
        # discovery adapter to look for a different official source. Dynamic
        # pages encountered on either lane retain the bounded browser fallback.
        research_mode = "external"
    else:
        research_mode = "native" if defer_public_search else (_text(os.getenv("HARDWARE_EVIDENCE_SEARCH_MODE", "auto")) or "auto")

    # Provider-independent *source discovery*: cache/reference -> native
    # manufacturer site -> distributor/catalog -> optional general-web fallback.
    # Production discovery does not fetch or parse any candidate URL. Fetching is
    # a later source-local attempt, and identity binding/EvidenceRecord promotion
    # remain downstream gates.
    try:
        research_service = _hardware_evidence_research_service()
        # FIND_OFFICIAL_DOCUMENT is not the end of the proof node: the caller
        # still needs time to fetch, parse, bind and promote the discovered
        # source.  Previously manufacturer research could consume essentially the
        # entire ~30 s action deadline (29+ s in live runs), causing the very next
        # official PDF/HTML fetch to start with zero time remaining.  Give source
        # discovery a bounded sub-deadline and reserve a small tail for the actual
        # evidence operation.
        research_deadline = deadline_monotonic
        if deadline_monotonic is not None:
            remaining = _remaining_deadline_seconds(deadline_monotonic)
            fetch_tail_reserve = min(8.0, max(3.0, remaining * 0.25))
            if remaining > fetch_tail_reserve + 0.5:
                research_deadline = min(
                    float(deadline_monotonic),
                    time.monotonic() + max(0.5, remaining - fetch_tail_reserve),
                )
        if hasattr(research_service, "discover_sources"):
            try:
                discovery = research_service.discover_sources(
                    material,
                    {**dict(documentation), "manufacturer": manufacturer},
                    manufacturer_domain=domain,
                    search_mode=research_mode,
                    max_results=24,
                    deadline_monotonic=research_deadline,
                )
            except TypeError as error:
                if "deadline_monotonic" not in str(error):
                    raise
                discovery = research_service.discover_sources(
                    material,
                    {**dict(documentation), "manufacturer": manufacturer},
                    manufacturer_domain=domain,
                    search_mode=research_mode,
                    max_results=24,
                )
            if isinstance(material, MutableMapping):
                material["hardware_evidence_research"] = discovery.to_dict()
                existing_sources = [
                    deepcopy(dict(item))
                    for item in _list(material.get("official_source_candidates"))
                    if isinstance(item, Mapping)
                ]
                material["official_source_candidates"] = [
                    *existing_sources,
                    *[source_to_legacy(item) for item in discovery.sources],
                ]
            excluded_urls = {
                _text(item) for item in _list(material.get("proof_task_excluded_source_urls")) if _text(item)
            }
            manufacturer_sources = [
                item for item in discovery.sources
                if item.authority is SourceAuthority.MANUFACTURER and item.url not in excluded_urls
            ]
            datasheet_types = {
                EvidenceSourceType.MANUFACTURER_DATASHEET.value,
                EvidenceSourceType.MANUFACTURER_ORDERING_TABLE.value,
                EvidenceSourceType.MANUFACTURER_REFERENCE_MANUAL.value,
            }
            datasheet_candidate = next(
                (_text(item.url) for item in manufacturer_sources if item.source_type in datasheet_types),
                "",
            )
            product_candidate = next(
                (
                    _text(item.url)
                    for item in manufacturer_sources
                    if item.source_type not in datasheet_types
                ),
                "",
            )
            if datasheet_candidate or product_candidate:
                return {
                    "datasheet_url": datasheet_candidate,
                    "manufacturer_product_url": product_candidate,
                }
        else:
            # Compatibility for injected/custom research services that still
            # implement the pre-migration combined discover+fetch API. Production
            # never uses this branch.
            try:
                research = research_service.research(
                    material,
                    {**dict(documentation), "manufacturer": manufacturer},
                    manufacturer_domain=domain,
                    search_mode=research_mode,
                    max_results=24,
                    deadline_monotonic=research_deadline,
                )
            except TypeError as error:
                if "deadline_monotonic" not in str(error):
                    raise
                research = research_service.research(
                    material,
                    {**dict(documentation), "manufacturer": manufacturer},
                    manufacturer_domain=domain,
                    search_mode=research_mode,
                    max_results=24,
                )
            if isinstance(material, MutableMapping):
                material["hardware_evidence_research"] = research.to_dict()
            if research.datasheet_url or research.manufacturer_product_url:
                datasheet_candidate = _text(research.datasheet_url)
                product_candidate = _text(research.manufacturer_product_url)
                excluded_urls = {
                    _text(item) for item in _list(material.get("proof_task_excluded_source_urls")) if _text(item)
                }
                if datasheet_candidate in excluded_urls:
                    datasheet_candidate = ""
                if product_candidate in excluded_urls:
                    product_candidate = ""
                if datasheet_candidate or product_candidate:
                    return {
                        "datasheet_url": datasheet_candidate,
                        "manufacturer_product_url": product_candidate,
                    }
    except Exception as error:
        LOGGER.debug("Hardware evidence research service unavailable for %r on %s: %s", query, domain, error)

    # The research service owns its bounded discovery slice. If it consumed that
    # slice without returning a source, hand control back to the caller so any
    # trusted hits it persisted can be fetched/bound with the reserved tail. Do
    # not immediately spend that tail on a second legacy discovery crawl.
    if (
        deadline_monotonic is not None
        and research_deadline is not None
        and float(research_deadline) < float(deadline_monotonic)
        and _remaining_deadline_seconds(research_deadline) <= 0.25
    ):
        return None
    # If the *outer* deadline itself is gone, legacy fallback is also forbidden.
    if deadline_monotonic is not None and _remaining_deadline_seconds(deadline_monotonic) <= 0.25:
        return None
    if defer_public_search:
        return None

    # Compatibility fallback for unusual sites/provider configurations. This
    # retains the prior native/web discovery path without weakening authority.
    accepted: List[str] = []
    if ELECTRICAL_PART_NATIVE_DISCOVERY:
        try:
            native_urls = _native_manufacturer_site_urls(
                domain, query, max_results=24, deadline_monotonic=deadline_monotonic
            )
            excluded_urls = {
                _text(item) for item in _list(material.get("proof_task_excluded_source_urls")) if _text(item)
            }
            accepted.extend(url for url in native_urls if _text(url) not in excluded_urls)
        except Exception as error:
            LOGGER.debug("Native manufacturer-site discovery unavailable for %r on %s: %s", query, domain, error)

    # General web search is retained only as an optional fallback for sites with
    # no useful sitemap/link structure. Brave is never used unless explicitly
    # selected by ELECTRICAL_PART_WEB_SEARCH_PROVIDER.
    # Guessed native product paths are only discovery hypotheses. Do not let a
    # pile of unverified slug guesses suppress external discovery of a concrete
    # manufacturer-hosted datasheet/document.
    if not any(urllib.parse.urlparse(url).path.casefold().endswith(".pdf") for url in accepted):
        searches: List[str] = []
        for variant in _official_identity_search_variants(query) or [query]:
            searches.extend([
                f'site:{domain} "{variant}"',
                f'site:{domain} {variant}',
                f'site:{domain} "{variant}" datasheet OR manual OR pinout filetype:pdf',
            ])
        for search in searches:
            for url in _web_search_urls(
                search, max_results=12, deadline_monotonic=deadline_monotonic,
            ):
                parsed = urllib.parse.urlparse(url)
                hostname = (parsed.hostname or "").lower()
                if (hostname == domain or hostname.endswith(f".{domain}") or domain.endswith(f".{hostname}")) and url not in accepted:
                    accepted.append(url)
    if not accepted:
        return None
    pdf = next((url for url in accepted if urllib.parse.urlparse(url).path.lower().endswith(".pdf")), "")
    page = ""
    for url in accepted:
        if deadline_monotonic is not None and _remaining_deadline_seconds(deadline_monotonic) <= 0.25:
            break
        if url == pdf or urllib.parse.urlparse(url).path.lower().endswith(".pdf"):
            continue
        if _verified_official_html_page(
            material, documentation, url, deadline_monotonic=deadline_monotonic
        ):
            page = url
            break
    # Manufacturer product pages frequently link the actual datasheet/manual from
    # buttons whose URL never appears in search results. Once the page itself has
    # passed trusted-domain + identity binding, follow only same-domain technical
    # document links. The linked document is still downloaded/content-bound by the
    # normal evidence promotion path before it becomes electrical authority.
    if page and not pdf:
        try:
            linked_documents = _official_product_page_document_links(
                page, deadline_monotonic=deadline_monotonic
            )
        except Exception:
            linked_documents = []
        for item in linked_documents:
            candidate = _text(item.get("url"))
            if not candidate or item.get("is_pdf") != "1":
                continue
            if registry.is_domain_trusted(manufacturer, candidate):
                pdf = candidate
                break
    if not page and not pdf:
        return None
    return {"datasheet_url": pdf, "manufacturer_product_url": page}


def _looks_like_mpn(value: Any) -> bool:
    text = _text(value)
    if not text or " " in text or len(text) < 4 or len(text) > 80:
        return False
    return bool(re.search(r"[A-Za-z]", text) and re.search(r"\d", text))


def normalize_exact_product_identity(query: str, *, component: Mapping[str, Any] | None = None) -> Dict[str, Any] | None:
    """Normalize an architecture-selected product into structured identity fields.

    Display prose is not an MPN. Manufacturer/domain authority remains handled by
    the registry; this function only normalizes explicit or code-like identity.
    """
    component = dict(component or {})
    query = _text(query)
    if not query:
        return None
    registry = get_manufacturer_registry()
    normalized_identity = normalize_part_identity(component, display_query=query)
    manufacturer = _text(normalized_identity.get("manufacturer")) or registry.match_name(query)
    if not manufacturer:
        documentation = component.get("documentation") if isinstance(component.get("documentation"), Mapping) else {}
        manufacturer = _manufacturer_name_hint({**component, "exact_part": query}, documentation)
    manufacturer = registry.canonical_name(manufacturer) if manufacturer else ""

    native_record = None
    try:
        native_matches = get_native_evidence_store().lookup(query, manufacturer=manufacturer, limit=1)
        native_record = native_matches[0] if native_matches else None
    except Exception:
        native_record = None
    if native_record:
        manufacturer = registry.canonical_name(native_record.get("manufacturer") or manufacturer)
        if not _text(normalized_identity.get("mpn")) and _text(native_record.get("mpn")):
            normalized_identity["mpn"] = _text(native_record.get("mpn"))
        for target, source_key in (("product_family", "product_family"), ("orderable_variant", "orderable_variant"), ("package_variant", "package_variant")):
            if not _text(normalized_identity.get(target)) and _text(native_record.get(source_key)):
                normalized_identity[target] = _text(native_record.get(source_key))
    normalized_identity["manufacturer"] = manufacturer

    implementation = _text(
        normalized_identity.get("implementation_level")
        or component.get("implementation_class")
        or component.get("implementation_level")
        or component.get("component_form")
    )
    normalized_identity["implementation_level"] = implementation
    mpn = _text(normalized_identity.get("mpn"))
    exact_product = _text(normalized_identity.get("exact_product") or mpn or normalized_identity.get("model") or query)
    candidate = {
        "manufacturer": manufacturer,
        "mpn": mpn,
        "model": _text(normalized_identity.get("model")),
        "product_code": _text(normalized_identity.get("orderable_variant") or component.get("product_code") or component.get("model_number")),
        "exact_part": exact_product,
        "product_family": _text(normalized_identity.get("product_family")),
        "package_variant": _text(normalized_identity.get("package_variant")),
        "orderable_variant": _text(normalized_identity.get("orderable_variant")),
        "implementation_level": implementation,
        "user_locked_identity": normalized_identity.get("user_locked_identity") is True,
        "display_description": _text(normalized_identity.get("display_description")),
        "normalized_identity": normalized_identity,
        "source_kind": "manufacturer" if manufacturer and registry.lookup(manufacturer) else "architecture",
        "source_provider": "maverick_native_evidence" if native_record else ("manufacturer_registry" if manufacturer and registry.lookup(manufacturer) else "architecture_identity"),
        "manufacturer_product_url": _text((native_record or {}).get("manufacturer_product_url")),
        "official_product_url": _text((native_record or {}).get("manufacturer_product_url")),
        "datasheet_url": _text((native_record or {}).get("datasheet_url")),
        "official_domain_hypothesis": _text((native_record or {}).get("manufacturer_domain")),
        "native_cache_hit": bool(native_record),
    }
    return registry.annotate_candidate(candidate)


def lookup_manufacturer_candidates(
    query: str,
    *,
    component: Mapping[str, Any] | None = None,
    deadline_monotonic: float | None = None,
    cancellation_check: Callable[[], bool] | None = None,
) -> List[Dict[str, Any]]:
    """Resolve exact product documentation from a trusted manufacturer domain."""
    if callable(cancellation_check) and cancellation_check():
        raise TimeoutError("Manufacturer candidate lookup cancelled before identity normalization.")
    _deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic)
    identity = normalize_exact_product_identity(query, component=component or {})
    if not identity:
        return []
    registry = get_manufacturer_registry()
    manufacturer = _text(identity.get("manufacturer"))
    if not manufacturer:
        return []
    material = {**dict(component or {}), **identity, "name": query, "exact_part": query}
    documentation = normalize_documentation({
        "manufacturer": manufacturer,
        "mpn": _text(identity.get("mpn")),
        "manufacturer_product_url": _text(identity.get("manufacturer_product_url")),
        "datasheet_url": _text(identity.get("datasheet_url")),
    }, material)
    try:
        official = _manufacturer_documentation_lookup(
            material, documentation, [],
            allow_web_override=ELECTRICAL_PART_OFFICIAL_WEB_LOOKUP,
            deadline_monotonic=deadline_monotonic,
        ) or {}
    except Exception:
        official = {}
    if not official:
        return []
    candidate = {
        **identity,
        "source_kind": "manufacturer",
        "source_provider": "official_manufacturer",
        "manufacturer_product_url": _text(official.get("manufacturer_product_url")),
        "official_product_url": _text(official.get("manufacturer_product_url")),
        "datasheet_url": _text(official.get("datasheet_url")),
    }
    return [registry.annotate_candidate(candidate)]


def _product_selection_web_query(query: str, constraints: Mapping[str, Any]) -> str:
    """Build a specification-rich public-web discovery query for commercial products.

    The result is discovery-only.  It helps cold-start selection for batteries,
    motors, FPV modules and similar products that are poorly covered by distributor
    APIs, while authoritative verification still happens after an exact product is
    selected.
    """
    terms = [_text(query)]
    cells = constraints.get("series_cells")
    if cells not in (None, ""):
        try:
            terms.append(f"{int(float(cells))}S")
        except (TypeError, ValueError):
            pass
    chemistry = _text(constraints.get("chemistry"))
    if chemistry:
        terms.append(chemistry.replace("_", " "))
    capacity = constraints.get("capacity_mah") or constraints.get("min_capacity_mah")
    if capacity not in (None, ""):
        try:
            terms.append(f"{int(round(float(capacity)))}mAh")
        except (TypeError, ValueError):
            pass
    motor_kv = constraints.get("motor_kv") or constraints.get("motor_kv_min")
    if motor_kv not in (None, ""):
        try:
            terms.append(f"{int(round(float(motor_kv)))}KV")
        except (TypeError, ValueError):
            pass
    firmware = _text(constraints.get("firmware_compatibility"))
    if firmware:
        terms.append(firmware)
    return " ".join(dict.fromkeys(term for term in terms if term)).strip()


def propose_product_candidates(
    query: str,
    *,
    component: Mapping[str, Any] | None = None,
    constraints: Mapping[str, Any] | None = None,
    source: Mapping[str, Any] | None = None,
    deadline_monotonic: float | None = None,
    cancellation_check: Callable[[], bool] | None = None,
) -> List[Dict[str, Any]]:
    """Propose concrete product identities without granting them evidence authority.

    Distributor catalogs cannot discover every commercial board/module Maverick
    may need.  This bounded model call is therefore used only as an identity
    discovery lane.  Returned candidates are deliberately stripped of URLs,
    ratings, pinouts, evidence, and trust flags; :func:`resolve_part_evidence`
    must subsequently prove an official manufacturer identity/document before a
    candidate can become a resolved implementation.
    """
    query = _text(query)
    if not query:
        return []
    if callable(cancellation_check) and cancellation_check():
        raise TimeoutError("Product candidate discovery cancelled before web discovery.")
    # Refuse to start discovery when the action-local provider deadline has
    # already expired.  This is the missing containment boundary that allowed
    # SELECT_EXACT_PRODUCT to outlive the outer realization worker.
    _deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic)
    component = dict(component or {})
    constraints = dict(constraints or {})
    source = dict(source or {})
    reference_context = source.get("reference_retrieval") if isinstance(source.get("reference_retrieval"), Mapping) else {}
    # Commercial/external product selection needs a real cold-start discovery lane.
    # Search results are supplied to the identity proposer as untrusted URL hints only;
    # they never become electrical evidence and every selected product still goes
    # through manufacturer authority/evidence verification.
    web_discovery_urls: List[str] = []
    selection_query = _product_selection_web_query(query, constraints)
    discovery_component_id = _text(component.get("id") or component.get("component_id") or query)
    web_started = time.monotonic()
    print(
        f"EVIDENCE SUBSTAGE START component={discovery_component_id or '-'} "
        "operation=product_candidate_web_discovery domain=-",
        flush=True,
    )
    try:
        # Public search is only a hint lane.  It must not consume the majority of
        # a one-part realization action before the identity proposer gets a turn.
        # Keep a small configurable slice for search and preserve the parent
        # deadline for the LLM + deterministic candidate checks.
        web_deadline = deadline_monotonic
        if deadline_monotonic is not None:
            try:
                web_cap = max(1.0, min(8.0, float(os.getenv("SCHEMATIC_PRODUCT_DISCOVERY_WEB_MAX_SECONDS", "4"))))
            except (TypeError, ValueError):
                web_cap = 4.0
            web_deadline = min(float(deadline_monotonic), time.monotonic() + web_cap)
        web_discovery_urls = _web_search_urls(
            selection_query, max_results=8, deadline_monotonic=web_deadline
        )
        print(
            f"EVIDENCE SUBSTAGE DONE component={discovery_component_id or '-'} "
            f"operation=product_candidate_web_discovery domain=- elapsed_ms="
            f"{max(0, int((time.monotonic() - web_started) * 1000))}",
            flush=True,
        )
    except Exception as error:
        print(
            f"EVIDENCE SUBSTAGE FAIL component={discovery_component_id or '-'} "
            f"operation=product_candidate_web_discovery domain=- elapsed_ms="
            f"{max(0, int((time.monotonic() - web_started) * 1000))} "
            f"error={type(error).__name__}",
            flush=True,
        )
        # A timeout of this *discovery-only* sub-lane is not a failure of product
        # selection. Continue to the model proposer while the parent action still
        # has budget; only the parent deadline is terminal.
        remaining_parent = _remaining_deadline_seconds(deadline_monotonic)
        if isinstance(error, TimeoutError) and remaining_parent is not None and remaining_parent <= 1.0:
            raise
        LOGGER.debug("Commercial product web discovery unavailable for %r: %s", selection_query, error)
    if callable(cancellation_check) and cancellation_check():
        raise TimeoutError("Product candidate discovery cancelled after web discovery.")
    remaining_for_llm = _remaining_deadline_seconds(deadline_monotonic)
    if remaining_for_llm is not None and remaining_for_llm <= 1.0:
        raise TimeoutError("Product candidate discovery deadline reached before LLM identity proposal.")
    # Reserve time for JSON parsing, candidate normalization, deterministic hard
    # constraint evaluation, and checkpoint construction after the model returns.
    llm_timeout_seconds = None if remaining_for_llm is None else max(0.5, remaining_for_llm - 1.0)

    prompt = {
        "requested_role_or_identity": query,
        "component": {
            key: component.get(key)
            for key in (
                "id", "name", "label", "type", "kind", "canonical_role",
                "implementation_class", "implementation_level", "manufacturer",
                "exact_part", "mpn", "product_code", "model_number",
                "compatible_replacement_requested", "replacement_of_identity",
            )
            if component.get(key) not in (None, "")
        },
        "hard_constraints": constraints,
        "public_web_discovery_urls": web_discovery_urls,
        "approved_reference_context": {
            "reference_ids": [
                _text(item.get("reference_id"))
                for item in (reference_context.get("references") or [])
                if isinstance(item, Mapping) and _text(item.get("reference_id"))
            ][:8],
            "domains": list(reference_context.get("domains") or [])[:12],
        },
    }
    model_started = time.monotonic()
    print(
        f"EVIDENCE SUBSTAGE START component={discovery_component_id or '-'} "
        "operation=product_candidate_model_discovery domain=azure_openai",
        flush=True,
    )
    try:
        raw = call_llm_json(
            system_prompt=(
                "You are a hardware product identity discovery assistant. Propose up to five concrete real-world "
                "product identities that could satisfy the supplied electrical role and hard constraints. This is "
                "DISCOVERY ONLY, not evidence. Return JSON with key candidates, where each candidate contains only "
                "manufacturer, exact_part, mpn_or_product_code, official_domain_hypothesis, "
                "official_product_url_hypothesis, official_datasheet_url_hypothesis, and reason. URL/domain hypotheses "
                "are untrusted discovery metadata and will be independently fetched, domain-checked, and identity-bound "
                "before use. Do not provide pinouts, ratings, prices, availability claims, or evidence. Do not claim any "
                "candidate is verified. Prefer products "
                "with official manufacturer documentation likely to exist. Public-web discovery URLs, when supplied, are "
                "untrusted discovery hints only: use recognizable product/model information from their URL paths/domains to "
                "improve concrete product selection, but never treat a URL or search result as evidence. For generic product "
                "requirements, prefer specific orderable products represented by those discovery hints over generic families. "
                "Do not put a family shorthand into mpn_or_product_code when the real product has named/revision variants. "
                "Preserve the full published variant "
                "in exact_part and only emit mpn_or_product_code when it is a manufacturer-published orderable/product code. "
                "For batteries, never synthesize a code from capacity/cell-count/C-rate/color (for example 1500mAh-4S-100C-Black); "
                "use the branded manufacturer product name and a real published product code only when the discovery hints support it. "
                "If compatible_replacement_requested is true, "
                "propose compatible alternatives that satisfy every hard constraint even when the original architecture "
                "named a different product. Otherwise, if the request already names a specific product, propose only "
                "normalization/manufacturer hypotheses for that same product."
            ),
            user_prompt=json.dumps(prompt, ensure_ascii=False),
            temperature=0.0,
            max_tokens=1800,
            purpose="electrical_part_candidate_discovery",
            max_retries=0,
            request_timeout_seconds=llm_timeout_seconds,
        )
        if callable(cancellation_check) and cancellation_check():
            raise TimeoutError("Product candidate discovery cancelled after LLM identity proposal.")
        if isinstance(raw, str):
            raw = parse_json_from_llm(raw)
        print(
            f"EVIDENCE SUBSTAGE DONE component={discovery_component_id or '-'} "
            f"operation=product_candidate_model_discovery domain=azure_openai elapsed_ms="
            f"{max(0, int((time.monotonic() - model_started) * 1000))}",
            flush=True,
        )
    except TimeoutError as error:
        print(
            f"EVIDENCE SUBSTAGE FAIL component={discovery_component_id or '-'} "
            f"operation=product_candidate_model_discovery domain=azure_openai elapsed_ms="
            f"{max(0, int((time.monotonic() - model_started) * 1000))} error={type(error).__name__}",
            flush=True,
        )
        raise
    except Exception as error:
        print(
            f"EVIDENCE SUBSTAGE FAIL component={discovery_component_id or '-'} "
            f"operation=product_candidate_model_discovery domain=azure_openai elapsed_ms="
            f"{max(0, int((time.monotonic() - model_started) * 1000))} error={type(error).__name__}",
            flush=True,
        )
        return []
    values = raw.get("candidates") if isinstance(raw, Mapping) else []
    output: List[Dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in values if isinstance(values, list) else []:
        if not isinstance(item, Mapping):
            continue
        manufacturer = _text(item.get("manufacturer"))
        identity = _text(item.get("exact_part") or item.get("product") or item.get("model"))
        code = _text(item.get("mpn_or_product_code") or item.get("mpn") or item.get("product_code"))
        stable_identity = code or identity
        if not stable_identity:
            continue
        key = (manufacturer.casefold(), stable_identity.casefold())
        if key in seen:
            continue
        seen.add(key)
        domain_hypothesis = _normalized_domain_hypothesis(item.get("official_domain_hypothesis"))
        output.append({
            "manufacturer": manufacturer,
            "mpn": code if _looks_like_mpn(code) else "",
            "product_code": code,
            "exact_part": identity or code,
            "source_kind": "model",
            "source_provider": "candidate_discovery",
            "source_confidence": 0.2,
            "official_domain_hypothesis": domain_hypothesis,
            "official_product_url_hypothesis": _normalized_official_url_hypothesis(item.get("official_product_url_hypothesis"), domain_hypothesis),
            "official_datasheet_url_hypothesis": _normalized_official_url_hypothesis(item.get("official_datasheet_url_hypothesis"), domain_hypothesis),
            "candidate_discovery_reason": _text(item.get("reason"))[:500],
            "candidate_discovery_unverified": True,
        })
        if len(output) >= 5:
            break
    return output

_EVIDENCE_TASK_FIELDS = {
    "pin_facts": ("package_pins",),
    "connector_facts": ("external_pads", "external_connectors", "external_terminal_labels", "connector_terminals", "pigtail_terminals"),
    "rating_facts": ("supply_ranges", "current_ratings", "battery_ratings", "motor_ratings", "logic_levels", "recommended_operating_limits", "absolute_maximums"),
    "interface_facts": (
        "interfaces", "logic_levels", "external_terminal_labels", "connector_terminals", "pigtail_terminals",
        "protocol_compatibility", "firmware_compatibility", "channel_count",
    ),
    "mechanical_facts": ("mechanical_dimensions",),
    "support_requirements": ("required_support",),
    "reference_circuit_facts": ("reference_circuit_facts",),
}

_EVIDENCE_TASK_KEYWORDS = {
    "pin_facts": re.compile(r"\b(pin(?:out| assignment| description| functions?)?|alternate function|gpio|package|ball|pad|vdd|vss|gnd|nc)\b", re.I),
    "connector_facts": re.compile(r"\b(connector|header|terminal|pigtail|wiring|pinout|port|pad|j\d+|cn\d+|screw terminal|edge connector)\b", re.I),
    "rating_facts": re.compile(r"\b(recommended operating|operating conditions|absolute maximum|electrical characteristics|voltage|current|logic level|vih|vil|voh|vol|supply|rating|battery|capacity|mah|watt hours?|wh|kv|motor)\b", re.I),
    "interface_facts": re.compile(r"\b(interface|protocol|firmware|blheli(?:[_ -]*32)?|dshot(?:150|300|600|1200)?|channel|channels|uart|usart|spi|i2c|i2s|can|usb|pwm|sbus|crsf|elrs|video|cvbs|logic level|rx|tx|connector|signal|motor|brushless|winding|configuration|lead|pigtail)\b", re.I),
    "mechanical_facts": re.compile(r"\b(dimension|dimensions|size|mechanical|outline|length|width|height|diameter|mm|millimeter|inch|inches)\b", re.I),
    "support_requirements": re.compile(r"\b(decoupl|bypass|pull[- ]?up|pull[- ]?down|bootstrap|reset|boot|crystal|oscillator|termination|filter|flyback|snubber|protection)\w*\b", re.I),
    "reference_circuit_facts": re.compile(r"\b(reference (?:design|circuit|schematic)|application circuit|typical application|recommended circuit|application schematic|layout example)\b", re.I),
}

_EVIDENCE_TASK_HEADINGS = {
    "pin_facts": "package pin / alternate-function",
    "connector_facts": "external connector / pad / terminal",
    "rating_facts": "operating limits / absolute maximum / electrical characteristics",
    "interface_facts": "electrical interface / protocol / signal contract",
    "mechanical_facts": "mechanical dimensions / board outline",
    "support_requirements": "required support / bypass / pull-up / protection",
    "reference_circuit_facts": "reference circuit / application schematic",
}


def _evidence_tasks_for_material(material: Mapping[str, Any]) -> List[str]:
    level = _implementation_class(material)
    if level in {"bare_ic", "discrete_component"}:
        return ["pin_facts", "rating_facts", "support_requirements", "reference_circuit_facts"]
    if level in {"prebuilt_module", "board_module"}:
        return ["connector_facts", "rating_facts", "mechanical_facts", "support_requirements", "reference_circuit_facts"]
    if level in {"external_device", "user_supplied_device"}:
        return ["connector_facts", "rating_facts", "mechanical_facts"]
    if level == "connector":
        return ["connector_facts", "rating_facts", "mechanical_facts"]
    return ["rating_facts"]


def _fact_cache_identity(material: Mapping[str, Any]) -> str:
    documentation = normalize_documentation(material.get("documentation"), material)
    return _json_hash({
        "material": _material_identity(material),
        "package": _text(material.get("package") or material.get("package_name")),
        "part_revision": _text(material.get("part_revision") or material.get("hardware_revision")),
        "datasheet_revision": _text(material.get("datasheet_revision") or documentation.get("datasheet_revision")),
        "evidence_revision": _text(material.get("evidence_revision")),
    })


def _fact_cache_path(document_hash: str, implementation_class: str, evidence_type: str, part_revision_key: str = "") -> Path:
    key = _json_hash({
        "contract": EVIDENCE_FACT_CACHE_VERSION,
        "document_hash": _text(document_hash),
        "implementation_class": _text(implementation_class),
        "evidence_type": _text(evidence_type),
        "part_revision_key": _text(part_revision_key),
    })
    return FACT_CACHE / f"{key}.json"


def _load_fact_cache(document_hash: str, implementation_class: str, evidence_type: str, part_revision_key: str = "") -> Dict[str, Any] | None:
    if not document_hash:
        return None
    path = _fact_cache_path(document_hash, implementation_class, evidence_type, part_revision_key)
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(value, Mapping) or _text(value.get("fact_cache_version")) != EVIDENCE_FACT_CACHE_VERSION:
        return None
    return deepcopy(dict(value))


def _save_fact_cache(
    document_hash: str,
    implementation_class: str,
    evidence_type: str,
    value: Mapping[str, Any],
    *,
    part_revision_key: str = "",
    page_count: int = 0,
) -> None:
    if not document_hash:
        return
    path = _fact_cache_path(document_hash, implementation_class, evidence_type, part_revision_key)
    payload = {
        "fact_cache_version": EVIDENCE_FACT_CACHE_VERSION,
        "document_hash": document_hash,
        "implementation_class": implementation_class,
        "evidence_type": evidence_type,
        "part_revision_key": _text(part_revision_key),
        "_page_count": max(0, int(page_count or 0)),
        **deepcopy(dict(value)),
    }
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _estimate_prompt_tokens(value: Any) -> int:
    # Provider-independent conservative estimate suitable for operational logs.
    # It intentionally avoids invoking a tokenizer or logging prompt contents.
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    return max(1, (len(encoded) + 3) // 4)


def _remaining_deadline_seconds(deadline_monotonic: float | None) -> float | None:
    if deadline_monotonic is None:
        return None
    return max(0.0, float(deadline_monotonic) - time.monotonic())


def _check_evidence_deadline(deadline_monotonic: float | None, operation: str) -> None:
    remaining = _remaining_deadline_seconds(deadline_monotonic)
    if remaining is not None and remaining <= 0.0:
        raise TimeoutError(f"Electrical Realization deadline reached before {operation}.")


def _remaining_operation_seconds(
    deadline_monotonic: float | None,
    operation: str,
    *,
    cleanup_reserve_seconds: float = 2.0,
) -> float | None:
    """Return usable time while preserving bounded unwind/checkpoint margin."""
    remaining = _remaining_deadline_seconds(deadline_monotonic)
    if remaining is None:
        return None
    usable = remaining - max(0.0, float(cleanup_reserve_seconds))
    if usable <= 0.0:
        raise TimeoutError(
            f"Electrical Realization has only {remaining:.2f}s left before {operation}; "
            "preserving cleanup/unwind margin."
        )
    return usable


def _emit_evidence_progress(
    progress_callback: Callable[[Mapping[str, Any]], None] | None,
    stage: str,
    message: str,
    *,
    deadline_monotonic: float | None = None,
    status: str = "active",
    **metadata: Any,
) -> None:
    if not callable(progress_callback):
        return
    payload: Dict[str, Any] = {
        "stage": stage,
        "message": message,
        "status": status,
        **metadata,
    }
    remaining = _remaining_deadline_seconds(deadline_monotonic)
    if remaining is not None:
        payload["remaining_seconds"] = int(round(remaining))
    try:
        progress_callback(payload)
    except Exception:
        return


def _emit_live_evidence_substage(
    progress_callback: Callable[[Mapping[str, Any]], None] | None,
    phase: str,
    operation: str,
    *,
    part_id: str = "",
    url: str = "",
    deadline_monotonic: float | None = None,
    elapsed_ms: float | None = None,
    error: str = "",
) -> None:
    """Emit telemetry *before* slow evidence calls so timeouts remain diagnosable.

    Post-hoc evidence diagnostics never execute when a worker is killed inside a
    fetch/browser/parser. These start/done/fail markers expose the exact active
    substage without printing full URLs or credentials.
    """
    domain = ""
    if url:
        try:
            domain = (urllib.parse.urlparse(url).hostname or "").casefold()
        except Exception:
            domain = ""
    bits = [
        f"EVIDENCE SUBSTAGE {phase.upper()}",
        f"component={part_id or '-'}",
        f"operation={operation}",
        f"domain={domain or '-'}",
    ]
    if elapsed_ms is not None:
        bits.append(f"elapsed_ms={int(max(0.0, elapsed_ms))}")
    if error:
        bits.append(f"error={type(error).__name__ if isinstance(error, BaseException) else str(error)[:120]}")
    message = " ".join(bits)
    print(message, flush=True)
    _emit_evidence_progress(
        progress_callback,
        "evidence_substage_live",
        message,
        deadline_monotonic=deadline_monotonic,
        status="warning" if phase.casefold() == "fail" else ("done" if phase.casefold() == "done" else "active"),
        part_id=part_id,
        evidence_operation=operation,
        source_domain=domain,
        elapsed_ms=int(max(0.0, elapsed_ms or 0.0)),
    )


def _focused_pages(pages: Sequence[Mapping[str, Any]], evidence_type: str) -> List[Dict[str, Any]]:
    matcher = _EVIDENCE_TASK_KEYWORDS.get(evidence_type)
    scored: List[tuple[int, int, Dict[str, Any]]] = []
    for raw in pages:
        if not isinstance(raw, Mapping):
            continue
        text = _text(raw.get("text"))
        if not text:
            continue
        score = len(matcher.findall(text)) if matcher is not None else 0
        # Keep the first pages weakly eligible for table-of-contents/overview
        # context, but never let them crowd out strongly matching sections.
        page_number = int(raw.get("page") or 0)
        if page_number <= 2:
            score += 1
        if score <= 0:
            continue
        scored.append((score, page_number, dict(raw)))
    chosen: List[Dict[str, Any]] = []
    total = 0
    for score, page_number, raw in sorted(scored, key=lambda item: (-item[0], item[1]))[:EVIDENCE_TASK_MAX_PAGES]:
        remaining = EVIDENCE_TASK_TOTAL_CHARS - total
        if remaining <= 0:
            break
        text = _text(raw.get("text"))[: min(EVIDENCE_TASK_PAGE_CHARS, remaining)]
        if not text:
            continue
        chosen.append({"page": page_number, "score": score, "text": text})
        total += len(text)
    return sorted(chosen, key=lambda item: item["page"])


def _task_contract(level: str, evidence_type: str) -> str:
    if evidence_type == "pin_facts":
        return (
            "Extract only physical package pins/pads for the selected bare IC or discrete. Include pin/pad number, pin name, alternate functions, electrical type, direction, power domain, required supply/ground, exposed pad, NC state, page and section."
        )
    if evidence_type == "connector_facts":
        return (
            "Extract only externally user-accessible wiring surfaces: external pads, connectors, terminal labels, connector terminals, or pigtails. Never expose internal IC/package pins from a module or board schematic."
        )
    if evidence_type == "rating_facts":
        return (
            "Extract documented supply ranges, logic levels, battery capacity/energy ratings for self-powered products, recommended operating limits, absolute maximum ratings, voltage/current ratings, and source page/section. Do not infer missing values."
        )
    if evidence_type == "interface_facts":
        return (
            "Extract only documented electrical interfaces/protocols and their externally relevant signal names, directions, logic-level facts, documented control-protocol compatibility, documented firmware family/compatibility, and documented channel count when stated. For electromechanical loads, source-stated winding/configuration and external lead/pigtail facts may establish the physical electrical interface even when there is no named digital protocol. Do not infer firmware, phase count, terminal labels, protocols, channel count, or internal-only signals."
        )
    if evidence_type == "mechanical_facts":
        return (
            "Extract only documented physical dimensions or mechanical-outline facts for the selected product. Preserve units, axes/labels, tolerances when stated, and page/section. Do not infer dimensions from images."
        )
    if evidence_type == "support_requirements":
        return (
            "Extract only explicit required support such as decoupling/bypass, pull-ups/pull-downs, reset/boot networks, oscillator/crystal requirements, termination, filtering, flyback, or protection. Preserve values and page/section where stated."
        )
    if evidence_type == "reference_circuit_facts":
        return (
            "Extract only explicit reference/application circuit facts that constrain implementation. Summarize the required topology and components with page/section; do not copy or invent unrelated schematic details."
        )
    return "Extract only the requested documented electrical facts and do not infer missing values."


def _merge_task_result(merged: Dict[str, Any], task_result: Mapping[str, Any], evidence_type: str) -> None:
    for key in _EVIDENCE_TASK_FIELDS.get(evidence_type, ()):
        value = task_result.get(key)
        if value not in (None, "", [], {}):
            merged[key] = deepcopy(value)
    if isinstance(task_result.get("source_references"), list):
        merged["source_references"] = [
            *list(merged.get("source_references") or []),
            *deepcopy(task_result.get("source_references") or []),
        ]
    if isinstance(task_result.get("unresolved_fields"), list):
        merged["unresolved_fields"] = list(dict.fromkeys([
            *list(merged.get("unresolved_fields") or []),
            *[_text(item) for item in task_result.get("unresolved_fields") or [] if _text(item)],
        ]))


def _llm_extract_evidence_task(
    material: Mapping[str, Any],
    pages: Sequence[Mapping[str, Any]],
    baseline: Mapping[str, Any],
    evidence_type: str,
    *,
    target_hints: Sequence[str] | None = None,
    deadline_monotonic: float | None = None,
) -> Dict[str, Any]:
    level = _implementation_class(material)
    fields = list(_EVIDENCE_TASK_FIELDS.get(evidence_type, ()))
    prompt = {
        "material": _material_identity(material),
        "implementation_class": level,
        "evidence_type": evidence_type,
        "requested_fields": fields,
        "implementation_contract": (
            _task_contract(level, evidence_type)
            + (
                " Demand-driven extraction is active. Extract only the target predicates: "
                + ", ".join(_text(item) for item in (target_hints or []) if _text(item))
                + ". Do not return unrelated facts."
                if any(_text(item) for item in (target_hints or [])) else ""
            )
        ),
        "target_hints": [_text(item) for item in (target_hints or []) if _text(item)][:24],
        "deterministic_baseline": {key: deepcopy(baseline.get(key)) for key in fields if key in baseline},
        "document_sections": [
            {"page": page.get("page"), "text": _text(page.get("text"))}
            for page in pages
        ],
    }
    _remaining_operation_seconds(
        deadline_monotonic, f"{evidence_type} LLM evidence extraction", cleanup_reserve_seconds=8.0
    )
    result = call_llm_json(
        system_prompt=(
            "Extract only the requested electrical evidence type from the supplied focused document sections. "
            "Return JSON containing only requested_fields plus unresolved_fields and source_references. "
            "Every fact must be grounded in the supplied section and carry page/section when available. "
            "Never invent values, terminal accessibility, connector identity, ratings, support values, or topology."
        ),
        user_prompt=json.dumps(prompt, ensure_ascii=False),
        temperature=0.0,
        max_tokens=2400,
        purpose=f"schematic_evidence_extract_{evidence_type}",
    )
    if isinstance(result, str):
        result = parse_json_from_llm(result)
    return deepcopy(dict(result)) if isinstance(result, Mapping) else {}


def _download_datasheet(
    url: str,
    *,
    deadline_monotonic: float | None = None,
    source_context: Mapping[str, Any] | None = None,
) -> tuple[Path, str]:
    _check_evidence_deadline(deadline_monotonic, "datasheet download")
    safe_url = _safe_public_url(url)
    try:
        artifact = _hardware_evidence_research_service().cached_artifact(url)
    except Exception:
        artifact = None
    if artifact is not None and artifact.content:
        content = bytes(artifact.content)
        content_type = _text(artifact.content_type).lower()
        if content.startswith(b"%PDF") or "pdf" in content_type:
            if len(content) > MAX_DATASHEET_BYTES:
                raise ValueError("Datasheet exceeds the configured size limit.")
            document_hash = hashlib.sha256(content).hexdigest()
            path = DOCUMENT_CACHE / f"{document_hash}.pdf"
            if not path.is_file():
                path.write_bytes(content)
            context = dict(source_context or {})
            documentation = normalize_documentation(context.get("documentation"), context)
            manufacturer = _text(context.get("manufacturer") or documentation.get("manufacturer"))
            identity = _typed_selected_identity(context, documentation) if context else None
            registry = get_manufacturer_registry()
            override_authority = _text(context.get("source_authority")).upper()
            try:
                source_authority = SourceAuthority(override_authority) if override_authority else (
                    SourceAuthority.MANUFACTURER if manufacturer and registry.is_domain_trusted(manufacturer, url) else SourceAuthority.UNKNOWN
                )
            except ValueError:
                source_authority = SourceAuthority.UNKNOWN
            source_type = _text(context.get("source_type")) or EvidenceSourceType.MANUFACTURER_DATASHEET.value
            _snapshot_fetched_content(
                source_url=url,
                content=content,
                manufacturer=manufacturer,
                source_type=source_type,
                authority=source_authority,
                domain_trusted=source_authority is SourceAuthority.MANUFACTURER,
                identity=identity,
                parser_version="pdf_page_parser:1",
                rendered=bool(getattr(artifact, "via_browser", False)),
                provider=_text(getattr(artifact, "provider", "")) or "hardware_evidence_cache",
                mime_type=_text(getattr(artifact, "content_type", "")) or "application/pdf",
            )
            return path, document_hash
    parsed = urllib.parse.urlparse(safe_url)
    origin = f"{parsed.scheme}://{parsed.netloc}/" if parsed.scheme and parsed.netloc else ""
    req = urllib.request.Request(
        safe_url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "application/pdf,application/octet-stream;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": origin,
            "Cache-Control": "no-cache",
        },
    )
    digest = hashlib.sha256()
    chunks: List[bytes] = []
    total = 0
    usable = _remaining_operation_seconds(
        deadline_monotonic, "datasheet download", cleanup_reserve_seconds=2.5
    )
    request_timeout = DATASHEET_HTTP_TIMEOUT_SECONDS
    if usable is not None:
        request_timeout = max(0.25, min(float(DATASHEET_HTTP_TIMEOUT_SECONDS), usable))
    with _open_public_request(req, timeout=request_timeout) as response:
        content_type = _text(response.headers.get("Content-Type")).lower()
        while True:
            chunk = response.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DATASHEET_BYTES:
                raise ValueError("Datasheet exceeds the configured size limit.")
            digest.update(chunk)
            chunks.append(chunk)
    content = b"".join(chunks)
    if not content.startswith(b"%PDF") and "pdf" not in content_type:
        raise ValueError("Resolved datasheet is not a PDF.")
    document_hash = digest.hexdigest()
    path = DOCUMENT_CACHE / f"{document_hash}.pdf"
    if not path.is_file():
        path.write_bytes(content)
    context = dict(source_context or {})
    documentation = normalize_documentation(context.get("documentation"), context)
    manufacturer = _text(context.get("manufacturer") or documentation.get("manufacturer"))
    identity = _typed_selected_identity(context, documentation) if context else None
    registry = get_manufacturer_registry()
    override_authority = _text(context.get("source_authority")).upper()
    try:
        source_authority = SourceAuthority(override_authority) if override_authority else (
            SourceAuthority.MANUFACTURER if manufacturer and registry.is_domain_trusted(manufacturer, url) else SourceAuthority.UNKNOWN
        )
    except ValueError:
        source_authority = SourceAuthority.UNKNOWN
    source_type = _text(context.get("source_type")) or EvidenceSourceType.MANUFACTURER_DATASHEET.value
    _snapshot_fetched_content(
        source_url=url,
        content=content,
        manufacturer=manufacturer,
        source_type=source_type,
        authority=source_authority,
        domain_trusted=source_authority is SourceAuthority.MANUFACTURER,
        identity=identity,
        parser_version="pdf_page_parser:1",
        rendered=False,
        provider=_text(context.get("source_provider")) or "schematic_http",
        mime_type=content_type or "application/pdf",
    )
    return path, document_hash


def _download_datasheet_with_deadline(
    url: str,
    deadline_monotonic: float | None,
    source_context: Mapping[str, Any] | None = None,
) -> tuple[Path, str]:
    """Call the deadline-aware downloader while preserving test/provider shims.

    A number of provider fixtures replace ``_download_datasheet`` with a simple
    one-argument callable. Keep that extension seam compatible; production uses
    the native deadline-aware implementation.
    """
    try:
        return _download_datasheet(
            url,
            deadline_monotonic=deadline_monotonic,
            source_context=source_context,
        )
    except TypeError as error:
        message = str(error)
        if "source_context" in message:
            try:
                return _download_datasheet(url, deadline_monotonic=deadline_monotonic)
            except TypeError as nested:
                if "deadline_monotonic" not in str(nested):
                    raise
                return _download_datasheet(url)
        if "deadline_monotonic" not in message:
            raise
        return _download_datasheet(url)


def _extract_pdf_pages(path: Path, max_pages: int = 60, max_chars: int = 180000) -> List[Dict[str, Any]]:
    """Extract a bounded local page corpus for later task-specific selection.

    This local corpus is intentionally broader than any LLM prompt. Each
    extraction task subsequently chooses only its relevant pages via
    ``_focused_pages``.
    """
    document = fitz.open(path)
    pages: List[Dict[str, Any]] = []
    total = 0
    keywords = re.compile(
        r"pin|terminal|connector|supply|operating|absolute maximum|electrical characteristics|logic|interface|i2c|spi|uart|decoupl|bypass|pull.?up|reset|boot|oscillator|reference circuit|typical application|protection|flyback|ordering(?: information)?|orderable|part number|product identification|device marking|marking|package",
        re.I,
    )
    scored = []
    for index in range(min(len(document), max_pages)):
        text = document[index].get_text("text") or ""
        score = len(keywords.findall(text)) + (2 if index < 2 else 0)
        if score:
            scored.append((score, index, text))
    for score, index, text in sorted(scored, key=lambda item: (-item[0], item[1]))[:36]:
        clean = re.sub(r"[ \t]+", " ", text).strip()
        if not clean:
            continue
        remaining = max_chars - total
        if remaining <= 0:
            break
        clean = clean[:remaining]
        pages.append({"page": index + 1, "score": score, "text": clean})
        total += len(clean)
    return sorted(pages, key=lambda item: item["page"])


def _deterministic_evidence(material: Mapping[str, Any], pages: List[Mapping[str, Any]], document_hash: str, datasheet_url: str) -> Dict[str, Any]:
    level = _implementation_class(material)
    package_pins: List[Dict[str, Any]] = []
    supply_ranges: List[Dict[str, Any]] = []
    current_ratings: List[Dict[str, Any]] = []
    battery_ratings: List[Dict[str, Any]] = []
    motor_ratings: List[Dict[str, Any]] = []
    mechanical_dimensions: List[Dict[str, Any]] = []
    interfaces: List[Any] = []
    protocol_compatibility = ""
    firmware_compatibility = ""
    channel_count: int | None = None
    required_support: List[Dict[str, Any]] = []
    references: List[Dict[str, Any]] = []
    seen_pin = set()
    seen_range = set()
    seen_battery_rating = set()
    all_text = "\n".join(_text(page.get("text")) for page in pages)
    motor_role_text = " ".join(
        _text(material.get(key))
        for key in ("canonical_role", "role", "kind", "type", "category", "name", "exact_part", "mpn")
        if _text(material.get(key))
    )
    motor_external_interface = bool(
        level == "external_device"
        and re.search(r"\b(?:motor|brushless|bldc)\b", motor_role_text, re.I)
    )
    documented_motor_configuration = ""
    documented_motor_lead = ""
    documented_motor_page = 0
    selected_motor_kv_match = re.search(
        r"(?<!\d)(?P<kv>\d{3,5})\s*KV\b",
        _text(material.get("mpn") or material.get("exact_part")),
        re.I,
    )
    selected_motor_kv = float(selected_motor_kv_match.group("kv")) if selected_motor_kv_match else None
    # Do not case-fold ``CAN`` as a bare token: ordinary datasheet prose uses
    # the English verb "can" constantly, which previously promoted bogus CAN
    # interfaces for TVS diodes and buzzers.  Accept CAN only in protocol-shaped
    # contexts while keeping the other unambiguous interface names case-insensitive.
    for interface in ("I2C", "SPI", "UART", "USB", "I2S", "SMBus", "1-Wire"):
        if re.search(rf"\b{re.escape(interface)}\b", all_text, re.I):
            interfaces.append(interface)
    if re.search(r"\b(?:CAN|FDCAN|CAN[- ]?FD)\b|controller\s+area\s+network|CAN\s+(?:bus|interface|transceiver|rx|tx)", all_text):
        interfaces.append("CAN")
    # Manufacturer product pages frequently write ranges as ``7-36V`` rather
    # than ``7V-36V``.  Accept both forms, but only promote the result when the
    # document line itself is part of the authoritative source being parsed.
    voltage_pattern = re.compile(
        r"(?P<low>\d+(?:\.\d+)?)\s*V?\s*(?:to|–|-|…|\.\.)\s*(?P<high>\d+(?:\.\d+)?)\s*V\b",
        re.I,
    )
    single_supply_voltage_pattern = re.compile(r"(?P<value>\d+(?:\.\d+)?)\s*V\b", re.I)
    single_supply_context_pattern = re.compile(
        r"\b(?:input voltage|supply voltage|operating voltage|working voltage|rated supply|power input|power supply|supply power|vdd|vcc|vin)\b",
        re.I,
    )
    current_pattern = re.compile(r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>mA|A)\b", re.I)
    dimension_pattern = re.compile(
        r"(?P<first>\d+(?:\.\d+)?)\s*(?P<unit>mm|cm|in(?:ch(?:es)?)?)\s*[x×]\s*"
        r"(?P<second>\d+(?:\.\d+)?)\s*(?P=unit)(?:\s*[x×]\s*(?P<third>\d+(?:\.\d+)?)\s*(?P=unit))?",
        re.I,
    )
    pin_pattern = re.compile(r"^\s*(?P<number>(?:[A-Z]{0,3}\d{1,4}|EP|PAD\d+))\s+(?P<name>[A-Z][A-Z0-9_+\-/]{1,24})\s+(?P<description>.{3,180})$", re.I)
    support_pattern = re.compile(r"\b(decoupl\w*|bypass\w*|pull[- ]?up|pull[- ]?down|reset|boot|oscillator|crystal)\b", re.I)
    package_pin_authority = level in {"bare_ic", "discrete_component"}
    for page in pages:
        page_number = int(page.get("page") or 0)
        lines = _text(page.get("text")).splitlines()
        compact_lines = [re.sub(r"\s+", " ", line).strip() for line in lines]
        compact_lines = [line for line in compact_lines if line]
        for line_index, compact in enumerate(compact_lines):
            # Some finished modules publish their external control contract as
            # feature/specification text rather than a conventional bus table.
            # These are document facts only: they become proof-capable later
            # because this document has already passed manufacturer/identity
            # binding; the selected product name itself never creates the fact.
            dshot_match = re.search(r"\bDShot(?:[_ -]?(150|300|600|1200))?\b", compact, re.I)
            if dshot_match and not protocol_compatibility:
                protocol_compatibility = f"DShot{dshot_match.group(1) or ''}"
                interfaces.append({
                    "interface": protocol_compatibility,
                    "protocol": protocol_compatibility,
                    "page": page_number,
                    "source_reference": {
                        "url": datasheet_url,
                        "section": "Protocol compatibility",
                        "quote": compact[:240],
                    },
                })
            blheli_match = re.search(r"\bBLHeli(?:[_ -]?32)?\b", compact, re.I)
            if blheli_match and not firmware_compatibility:
                firmware_compatibility = (
                    "BLHeli_32" if re.search(r"BLHeli[_ -]?32", blheli_match.group(0), re.I) else "BLHeli"
                )
                references.append({
                    "document": "Datasheet",
                    "url": datasheet_url,
                    "page": page_number,
                    "section": "Firmware compatibility",
                    "quote": compact[:240],
                })
            if channel_count is None:
                channel_match = re.search(r"\b([2-8])\s*(?:-?in-?1|in\s*1|channel(?:s)?)\b", compact, re.I)
                if channel_match:
                    channel_count = int(channel_match.group(1))
            if motor_external_interface:
                # Family product pages may enumerate several KV windings.  Only
                # promote the exact KV selected by the orderable identity and
                # only when that value is explicitly present in the bound source.
                # This turns ``motor_kv`` hard-constraint proof into a real
                # manufacturer fact without treating sibling family values as
                # evidence for the selected variant.
                if selected_motor_kv is not None and re.search(
                    rf"(?<!\d){int(selected_motor_kv)}\s*KV\b", compact, re.I
                ) and not any(float(item.get("motor_kv") or -1) == selected_motor_kv for item in motor_ratings):
                    motor_ratings.append({
                        "motor_kv": selected_motor_kv,
                        "context": compact[:220],
                        "page": page_number,
                    })
                    references.append({
                        "document": "Datasheet", "url": datasheet_url, "page": page_number,
                        "section": "Motor KV", "quote": compact[:240],
                    })
                configuration_match = re.search(
                    r"\bConfiguration\b\s*(?:[:|]\s*)?(?P<value>\d+\s*N\s*\d+\s*P)\b",
                    compact,
                    re.I,
                )
                if configuration_match and not documented_motor_configuration:
                    documented_motor_configuration = re.sub(r"\s+", "", configuration_match.group("value")).upper()
                    documented_motor_page = page_number
                lead_match = re.search(
                    r"\bLead\b\s*(?:[:|]\s*)?(?P<value>\d{1,3}\s*#\s*\d+(?:\.\d+)?\s*mm)\b",
                    compact,
                    re.I,
                )
                if lead_match and not documented_motor_lead:
                    documented_motor_lead = re.sub(r"\s+", "", lead_match.group("value"))
                    documented_motor_page = documented_motor_page or page_number
            match = voltage_pattern.search(compact)
            if match:
                key = (match.group("low"), match.group("high"), compact[:120])
                if key not in seen_range:
                    seen_range.add(key)
                    supply_ranges.append({"minimum_v": float(match.group("low")), "maximum_v": float(match.group("high")), "context": compact[:220], "page": page_number})
                    references.append({"document": "Datasheet", "url": datasheet_url, "page": page_number, "section": "Supply range", "quote": compact[:240]})
            elif single_supply_context_pattern.search(compact):
                # A single explicitly labelled supply/input voltage is a real
                # electrical rating, not an inferred range. Represent it as a
                # degenerate min=max interval so downstream proof/hard-constraint
                # logic can consume the documented value without fabrication.
                single_match = single_supply_voltage_pattern.search(compact)
                if single_match:
                    value = float(single_match.group("value"))
                    key = (f"{value:g}", f"{value:g}", compact[:120])
                    if key not in seen_range:
                        seen_range.add(key)
                        supply_ranges.append({"minimum_v": value, "maximum_v": value, "context": compact[:220], "page": page_number})
                        references.append({"document": "Datasheet", "url": datasheet_url, "page": page_number, "section": "Supply voltage", "quote": compact[:240]})
            current_match = current_pattern.search(compact)
            if current_match and re.search(r"\b(current|consumption|draw|input|max(?:imum)?|continuous|rated)\b", compact, re.I):
                current_ratings.append({
                    "value": float(current_match.group("value")),
                    "unit": current_match.group("unit"),
                    "context": compact[:220],
                    "page": page_number,
                })
            battery_windows = [compact]
            # HTML tables often split a label and value into adjacent text
            # nodes (for example ``Battery type`` / ``80mAh LiPo``).  Join only
            # one adjacent line so the numeric fact remains tightly grounded in
            # its source context instead of performing broad cross-document
            # inference.
            if line_index + 1 < len(compact_lines):
                battery_windows.append(f"{compact} {compact_lines[line_index + 1]}")
            for battery_window in battery_windows:
                for battery_rating in extract_battery_ratings(battery_window, page=page_number):
                    key = (
                        battery_rating.get("capacity_mah"), battery_rating.get("energy_wh"),
                        battery_rating.get("minimum_series_cells"), battery_rating.get("maximum_series_cells"),
                        battery_window[:120],
                    )
                    if key not in seen_battery_rating:
                        seen_battery_rating.add(key)
                        battery_ratings.append(battery_rating)
                        references.append({
                            "document": "Datasheet", "url": datasheet_url, "page": page_number,
                            "section": "Battery rating", "quote": battery_window[:240],
                        })
            dimension_match = dimension_pattern.search(compact)
            if dimension_match and re.search(r"\b(dimension|dimensions|size|outline|mechanical|length|width|height)\b", compact, re.I):
                values = [float(dimension_match.group("first")), float(dimension_match.group("second"))]
                if dimension_match.group("third"):
                    values.append(float(dimension_match.group("third")))
                mechanical_dimensions.append({
                    "values": values,
                    "unit": dimension_match.group("unit"),
                    "context": compact[:220],
                    "page": page_number,
                })
            # Deterministic generic pin-table parsing is physically authoritative
            # only for package-level implementations. For modules/boards, the
            # same text may describe an internal MCU and is intentionally not
            # promoted to an external terminal contract.
            pin_match = pin_pattern.match(compact) if package_pin_authority else None
            if pin_match and len(package_pins) < 256:
                key = (pin_match.group("number").upper(), pin_match.group("name").upper())
                if key not in seen_pin:
                    seen_pin.add(key)
                    description = pin_match.group("description")[:220]
                    package_pins.append({
                        "package_pin_number": pin_match.group("number"),
                        "pin_number": pin_match.group("number"),
                        "pin_name": pin_match.group("name"),
                        "name": pin_match.group("name"),
                        "description": description,
                        "page": page_number,
                        "source_document": "Datasheet",
                        "source_section": "Pin table",
                        "accessibility": "package_pin",
                    })
            if support_pattern.search(compact) and 12 <= len(compact) <= 260 and len(required_support) < 32:
                required_support.append({"statement": compact, "page": page_number})
        if lines:
            references.append({"document": "Datasheet", "url": datasheet_url, "page": page_number, "section": "Parsed page"})

    # A brushless motor is an electromechanical load, not a digital-protocol
    # device.  Manufacturer pages therefore often document its electrical
    # interface as winding configuration + external lead construction instead of
    # naming a protocol or pinout.  When *both* facts are explicitly present on
    # the identity-bound manufacturer source, preserve that source-stated
    # interface without inventing a phase count or terminal labels.  Downstream
    # wiring still has to derive concrete connections from the architecture/ESC
    # contract; this only proves that the selected motor exposes a documented
    # electrical winding/lead interface.
    if motor_external_interface and documented_motor_configuration and documented_motor_lead:
        interfaces.append({
            "type": "electromechanical_winding_lead",
            "configuration": documented_motor_configuration,
            "lead_spec": documented_motor_lead,
            "page": documented_motor_page,
            "source": "manufacturer_document",
        })
        references.append({
            "document": "Datasheet",
            "url": datasheet_url,
            "page": documented_motor_page,
            "section": "Motor winding / lead specification",
            "quote": f"Configuration {documented_motor_configuration}; Lead {documented_motor_lead}",
        })
    # Product pages may include sibling/recommended batteries. Scope those
    # manufacturer-authored rows to the selected exact product before any row
    # can participate in proof or durable fact persistence. If scoping is
    # ambiguous, the helper fails closed and leaves the rating UNKNOWN.
    battery_ratings = scope_battery_ratings(material, battery_ratings)

    unresolved = []
    if package_pin_authority and not package_pins:
        unresolved.append("package_pins")
    if not package_pin_authority and not _terminal_contract_fields(level):
        unresolved.append("implementation_class")
    if not supply_ranges and not battery_ratings:
        unresolved.append("supply_ranges")
    return _sanitize_implementation_evidence(material, {
        "document_hash": document_hash,
        "implementation_class": level,
        "package_pins": package_pins,
        "pinout": deepcopy(package_pins),
        "supply_ranges": supply_ranges,
        "current_ratings": current_ratings,
        "battery_ratings": battery_ratings,
        "motor_ratings": motor_ratings,
        "mechanical_dimensions": mechanical_dimensions,
        "interfaces": interfaces,
        "protocol_compatibility": protocol_compatibility,
        "firmware_compatibility": firmware_compatibility,
        "channel_count": channel_count,
        "required_support": required_support,
        "unresolved_fields": unresolved,
        "source_references": references,
        "extracted_at": _utc_now(),
        "extraction_method": "deterministic_pdf",
    })


def _llm_extract_evidence(
    material: Mapping[str, Any],
    pages: List[Mapping[str, Any]],
    baseline: Mapping[str, Any],
    *,
    progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
    deadline_monotonic: float | None = None,
    evidence_types: Sequence[str] | None = None,
) -> Dict[str, Any]:
    enabled = _text(os.getenv("SCHEMATIC_EVIDENCE_LLM_EXTRACTION", "1")).lower() not in {"0", "false", "off", "no"}
    if not enabled or not pages:
        return _sanitize_implementation_evidence(material, baseline)

    level = _implementation_class(material)
    document_hash = _text(baseline.get("document_hash"))
    requested_fact_predicates = sorted({
        _text(item) for item in _list(material.get("requested_fact_predicates")) if _text(item)
    })
    part_revision_key = _fact_cache_identity(material)
    if requested_fact_predicates:
        # Targeted extraction caches must never masquerade as a complete broad
        # rating/interface extraction on a later proof task.
        part_revision_key = f"{part_revision_key}|facts:{','.join(requested_fact_predicates)}"
    merged = deepcopy(dict(baseline))
    metrics: List[Dict[str, Any]] = []
    extracted_any = False
    part_label = _text(material.get("exact_part") or material.get("name") or material.get("id"))

    task_specs: List[Dict[str, Any]] = []
    requested_evidence_types = [
        _text(item)
        for item in (evidence_types or _evidence_tasks_for_material(material))
        if _text(item) in _EVIDENCE_TASK_FIELDS
    ]
    for evidence_type in requested_evidence_types:
        _check_evidence_deadline(deadline_monotonic, f"{evidence_type} evidence extraction")
        cached = _load_fact_cache(document_hash, level, evidence_type, part_revision_key)
        if cached is not None:
            metrics.append({
                "part_id": _text(material.get("id")),
                "evidence_type": evidence_type,
                "document_count": 1 if document_hash else 0,
                "page_count": int(cached.get("_page_count") or 0),
                "prompt_token_estimate": 0,
                "cache": "hit",
                "elapsed_ms": 0,
            })
            _merge_task_result(merged, cached, evidence_type)
            _emit_evidence_progress(
                progress_callback,
                "evidence_cache",
                f"Using cached { _EVIDENCE_TASK_HEADINGS.get(evidence_type, evidence_type) } evidence for {part_label}",
                deadline_monotonic=deadline_monotonic,
                status="done",
                evidence_type=evidence_type,
                part_id=_text(material.get("id")),
            )
            continue

        focused = _focused_pages(pages, evidence_type)
        if not focused:
            metrics.append({
                "part_id": _text(material.get("id")),
                "evidence_type": evidence_type,
                "document_count": 1 if document_hash else 0,
                "page_count": 0,
                "prompt_token_estimate": 0,
                "cache": "miss",
                "elapsed_ms": 0,
            })
            continue

        diagnostic_prompt = {
            "material": _material_identity(material),
            "implementation_class": level,
            "evidence_type": evidence_type,
            "requested_fields": list(_EVIDENCE_TASK_FIELDS.get(evidence_type, ())),
            "requested_fact_predicates": requested_fact_predicates,
            "implementation_contract": (
                _task_contract(level, evidence_type)
                + (
                    " Demand-driven extraction is active. Extract only the target predicates: "
                    + ", ".join(requested_fact_predicates)
                    + ". Do not spend output on unrelated facts."
                    if requested_fact_predicates else ""
                )
            ),
            "document_sections": [{"page": item.get("page"), "text": _text(item.get("text"))} for item in focused],
        }
        task_specs.append({
            "evidence_type": evidence_type,
            "focused": focused,
            "prompt_token_estimate": _estimate_prompt_tokens(diagnostic_prompt),
        })

    if task_specs:
        max_workers = max(1, min(4, int(os.getenv("SCHEMATIC_EVIDENCE_MAX_PARALLEL_TASKS", "3"))))
        _emit_evidence_progress(
            progress_callback,
            "evidence_extraction",
            f"Extracting {len(task_specs)} evidence type(s) for {part_label} with up to {max_workers} parallel task(s)",
            deadline_monotonic=deadline_monotonic,
            part_id=_text(material.get("id")),
        )

        def run_task(spec: Mapping[str, Any]) -> tuple[str, Dict[str, Any], int]:
            evidence_type = _text(spec.get("evidence_type"))
            _check_evidence_deadline(deadline_monotonic, f"{evidence_type} evidence extraction")
            started = time.monotonic()
            _emit_evidence_progress(
                progress_callback,
                "evidence_extraction",
                f"Extracting {_EVIDENCE_TASK_HEADINGS.get(evidence_type, evidence_type)} evidence for {part_label}",
                deadline_monotonic=deadline_monotonic,
                evidence_type=evidence_type,
                part_id=_text(material.get("id")),
            )
            result = _llm_extract_evidence_task(
                material,
                spec.get("focused") or [],
                baseline,
                evidence_type,
                target_hints=[
                    _text(item) for item in _list(material.get("requested_fact_predicates")) if _text(item)
                ],
                deadline_monotonic=deadline_monotonic,
            )
            elapsed_ms = int(round((time.monotonic() - started) * 1000))
            return evidence_type, result, elapsed_ms

        with ThreadPoolExecutor(max_workers=min(max_workers, len(task_specs))) as executor:
            future_map = {executor.submit(run_task, spec): spec for spec in task_specs}
            for future in as_completed(future_map):
                spec = future_map[future]
                evidence_type = _text(spec.get("evidence_type"))
                _check_evidence_deadline(deadline_monotonic, f"collecting {evidence_type} evidence")
                task_result: Dict[str, Any] = {}
                elapsed_ms = 0
                try:
                    evidence_type, task_result, elapsed_ms = future.result()
                except Exception:
                    for pending in future_map:
                        if pending is not future:
                            pending.cancel()
                    raise
                if task_result:
                    _save_fact_cache(
                        document_hash,
                        level,
                        evidence_type,
                        task_result,
                        part_revision_key=part_revision_key,
                        page_count=len(spec.get("focused") or []),
                    )
                    _merge_task_result(merged, task_result, evidence_type)
                    extracted_any = True
                metric = {
                    "part_id": _text(material.get("id")),
                    "evidence_type": evidence_type,
                    "document_count": 1 if document_hash else 0,
                    "page_count": len(spec.get("focused") or []),
                    "prompt_token_estimate": int(spec.get("prompt_token_estimate") or 0),
                    "cache": "miss",
                    "elapsed_ms": elapsed_ms,
                }
                metrics.append(metric)
                LOGGER.info(
                    "schematic evidence extraction part_id=%s evidence_type=%s document_count=%s page_count=%s prompt_token_estimate=%s cache=%s elapsed_ms=%s",
                    metric["part_id"], metric["evidence_type"], metric["document_count"], metric["page_count"],
                    metric["prompt_token_estimate"], metric["cache"], metric["elapsed_ms"],
                )
                _emit_evidence_progress(
                    progress_callback,
                    "evidence_extraction",
                    f"{_EVIDENCE_TASK_HEADINGS.get(evidence_type, evidence_type).capitalize()} evidence complete for {part_label}",
                    deadline_monotonic=deadline_monotonic,
                    status="done",
                    evidence_type=evidence_type,
                    part_id=_text(material.get("id")),
                )

    merged["implementation_class"] = level
    merged["extraction_method"] = "deterministic_pdf+focused_llm" if extracted_any or any(item["cache"] == "hit" for item in metrics) else _text(baseline.get("extraction_method") or "deterministic_pdf")
    merged["extracted_at"] = _utc_now()
    merged["extraction_metrics"] = sorted(metrics, key=lambda item: _text(item.get("evidence_type")))
    merged["fact_cache_version"] = EVIDENCE_FACT_CACHE_VERSION
    return _sanitize_implementation_evidence(material, merged)


def _material_is_electrically_relevant(material: Mapping[str, Any], relevant_ids: set[str] | None = None) -> bool:
    material_id = _text(material.get("id"))
    if relevant_ids and material_id in relevant_ids:
        return True
    documentation = normalize_documentation(material.get("documentation"), material)
    if (
        documentation.get("datasheet_url")
        or documentation.get("manufacturer_product_url")
        or documentation.get("mpn")
        or material.get("evidence")
        or material.get("evidence_records")
    ):
        return True
    text = " ".join(_text(material.get(key)) for key in ("category", "type", "name", "exact_part", "why")).lower()
    excluded = r"\b(mechanical|frame|propeller|mounting|hardware|screw|spacer|strap|heat.?shrink|wire assortment|tool|charger|bag|cable|enclosure|adhesive|insulation)\b"
    included = r"\b(ic|integrated circuit|controller|processor|mcu|sensor|driver|esc|receiver|transmitter|camera|display|monitor|battery|power source|regulator|converter|connector|motor|actuator|buzzer|capacitor|resistor|inductor|diode|mosfet|transistor|relay|switch|antenna|oscillator|crystal)\b"
    if re.search(excluded, text) and not re.search(included, text):
        return False
    return bool(re.search(included, text))


def _relevant_material_ids(schematic_state: Any, source_graph: Any = None) -> set[str]:
    state = schematic_state if isinstance(schematic_state, Mapping) else {}
    graph = source_graph if isinstance(source_graph, Mapping) else state.get("sourceGraph") if isinstance(state.get("sourceGraph"), Mapping) else {}
    nodes = [node for node in _list(graph.get("nodes")) if isinstance(node, Mapping)]
    node_by_id = {_text(node.get("id")): node for node in nodes}
    ids: set[str] = set()
    for part in _list(state.get("schematicParts")):
        if not isinstance(part, Mapping) or part.get("visualOnly"):
            continue
        architecture_id = _text(part.get("architectureNodeId"))
        node = node_by_id.get(architecture_id)
        if node and _text(node.get("part_id")):
            ids.add(_text(node.get("part_id")))
    for requirement in _list(graph.get("validation_requirements")):
        if not isinstance(requirement, Mapping):
            continue
        ids.update(_text(item) for item in _list(requirement.get("related_material_ids")) if _text(item))
    return ids


def _resolve_single_material(
    raw_material: Mapping[str, Any],
    *,
    allow_official_web_override: bool = False,
    progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
    deadline_monotonic: float | None = None,
    evidence_scope: str = "full",
    targeted_evidence_types: Sequence[str] | None = None,
    force_revalidation: bool = False,
) -> Dict[str, Any]:
    material = deepcopy(dict(raw_material))
    evidence_scope = _text(evidence_scope).casefold() or "full"
    if evidence_scope not in {"full", "identity_document", "identity_electrical"}:
        evidence_scope = "full"
    _check_evidence_deadline(deadline_monotonic, "material evidence resolution")
    part_label = _text(material.get("exact_part") or material.get("name") or material.get("id"))
    _emit_evidence_progress(
        progress_callback,
        "part_evidence",
        f"Resolving documentation and evidence for {part_label or 'selected part'}",
        deadline_monotonic=deadline_monotonic,
        part_id=_text(material.get("id")),
    )
    salvage_legacy_material_evidence(material)
    documentation = normalize_documentation(material.get("documentation"), material)
    procurement = normalize_procurement(material.get("procurement"), material)
    raw_evidence = deepcopy(dict(material.get("evidence"))) if isinstance(material.get("evidence"), Mapping) else {}
    if isinstance(material.get("evidence_records"), list):
        raw_evidence["evidence_records"] = [
            *list(raw_evidence.get("evidence_records") or []),
            *deepcopy(material.get("evidence_records") or []),
        ]
    evidence = _sanitize_implementation_evidence(material, raw_evidence)
    warnings: List[str] = []
    evidence_attempt_diagnostics: List[Dict[str, Any]] = [
        new_evidence_attempt_diagnostic(**dict(item))
        for item in _list(material.get("evidence_attempt_diagnostics"))
        if isinstance(item, Mapping)
    ]
    registry = get_manufacturer_registry()

    # Trust establishment is provenance-driven. Approved references may establish
    # an official manufacturer domain; arbitrary model-authored URLs may not.
    trust_candidate = {
        **material,
        "manufacturer": _text(documentation.get("manufacturer") or material.get("manufacturer")),
        "manufacturer_product_url": _text(documentation.get("manufacturer_product_url")),
        "datasheet_url": _text(documentation.get("datasheet_url")),
    }
    if material.get("reference_authority_verified") is True and (material.get("approved") is True or material.get("reference_approved") is True):
        trust_candidate["reference_authority_verified"] = True
        trust_candidate["approved"] = material.get("approved") is True
        trust_candidate["reference_approved"] = material.get("reference_approved") is True
        registry.establish_from_approved_reference(trust_candidate)
    manufacturer_hint = _manufacturer_name_hint(material, documentation)
    if manufacturer_hint:
        documentation["manufacturer"] = manufacturer_hint
    documentation = _canonical_known_source_override(material, documentation)

    def _has_trusted_manufacturer_documentation(current: Mapping[str, Any]) -> bool:
        """Return whether a current documentation pointer is truly first-party.

        Distributor/catalog mirrors are useful retrieval paths, but their mere
        presence must never suppress discovery of manufacturer-hosted evidence.
        Authority is recomputed from the normalized manufacturer and actual URL.
        """
        current_manufacturer = _text(
            current.get("manufacturer")
            or material.get("manufacturer")
            or manufacturer_hint
        )
        if not current_manufacturer:
            return False
        return any(
            bool(url) and registry.is_domain_trusted(current_manufacturer, url)
            for url in (
                _text(current.get("datasheet_url")),
                _text(current.get("manufacturer_product_url")),
            )
        )

    # Rehydrate discovery-only official URL candidates before deciding that
    # FIND_OFFICIAL_DOCUMENT is necessary. These records do not grant evidence
    # authority; they only preserve a manufacturer-domain URL across fetch errors.
    try:
        restored_source_state = get_official_source_candidate_cache().apply_to_candidate({**material, "documentation": documentation})
        source_candidates = [
            deepcopy(dict(item)) for item in _list(restored_source_state.get("official_source_candidates"))
            if isinstance(item, Mapping) and item.get("domain_trusted") is True and _text(item.get("source_url"))
        ]
        material["official_source_candidates"] = source_candidates
        if not _text(documentation.get("datasheet_url")):
            pdf_source = next((_text(item.get("source_url")) for item in source_candidates if _text(item.get("source_type")).casefold() == "pdf"), "")
            if pdf_source:
                documentation["datasheet_url"] = pdf_source
        if not _text(documentation.get("manufacturer_product_url")):
            html_source = next((_text(item.get("source_url")) for item in source_candidates if _text(item.get("source_type")).casefold() != "pdf"), "")
            if html_source:
                documentation["manufacturer_product_url"] = html_source
    except Exception as error:
        warnings.append(f"Official source-candidate cache unavailable: {error}")

    # Reuse durable authoritative evidence before any public/provider lookup.
    # This cache contains only EvidenceRecords that previously passed the same
    # manufacturer authority + exact/family identity gates used below.  A stale
    # cache entry is still merged monotonically so a failed revalidation cannot
    # erase prior proof, but the source is fetched again according to policy.
    authoritative_cache_hit: Dict[str, Any] | None = None
    authoritative_cache_revalidation_required = False
    promotion_succeeded_this_run = False
    try:
        authoritative_cache = get_authoritative_evidence_cache()
        authoritative_cache_hit = authoritative_cache.lookup_exact(
            {**material, "documentation": documentation, "evidence": evidence},
            documentation,
            include_stale=True,
        )
        if authoritative_cache_hit:
            restored = authoritative_cache.apply_to_candidate(
                {**material, "documentation": documentation, "evidence": evidence},
                authoritative_cache_hit,
            )
            material.update({
                key: deepcopy(restored.get(key))
                for key in (
                    "normalized_identity", "family_relationship", "product_family",
                    "orderable_variant", "package", "package_variant", "ratings",
                    "specifications", "interfaces", "interface_contract",
                    "connector_contract", "verified_physical_terminals",
                    "evidence_ids", "hardware_evidence_research", "authoritative_evidence_cache",
                )
                if restored.get(key) not in (None, "", [], {})
            })
            documentation = normalize_documentation(restored.get("documentation"), restored)
            evidence = _sanitize_implementation_evidence(restored, restored.get("evidence") or {})
            authoritative_cache_revalidation_required = bool(
                authoritative_cache_hit.get("stale") is True or force_revalidation
            )
            evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                component_id=_text(material.get("id")),
                selected_identity=_text(documentation.get("mpn") or material.get("exact_part")),
                manufacturer=_text(documentation.get("manufacturer") or manufacturer_hint),
                required_proof_field="official_manufacturer_documentation",
                action_attempted="reuse_durable_authoritative_evidence",
                provider="maverick_authoritative_evidence_cache",
                candidate_url=_text(documentation.get("datasheet_url") or documentation.get("manufacturer_product_url")),
                expected_authority="manufacturer",
                fetch_success=True,
                parse_success=True,
                document_hash_created=bool(authoritative_cache_hit.get("document_hashes")),
                identity_binding_result="cached_exact_identity",
                EvidenceRecord_created=True,
                proof_field_promoted=True,
                retryable=authoritative_cache_revalidation_required,
                terminal_failure_reason="",
            ))
    except Exception as error:
        warnings.append(f"Authoritative evidence cache unavailable: {error}")

    queries = _mpn_candidates(material, documentation)
    strict_fetch_only = material.get("proof_task_fetch_only") is True
    strict_bind_only = material.get("proof_task_bind_only") is True
    strict_target_source_url = _text(material.get("proof_task_target_source_url"))
    targeted_extraction_requested = bool(targeted_evidence_types)
    strict_existing_source_lane = bool(
        material.get("proof_task_existing_source_only") is True
        or strict_fetch_only
        or strict_bind_only
        or targeted_extraction_requested
    )
    authorized_mirror_only = material.get("proof_task_authorized_mirror_only") is True
    alternate_manufacturer_only = material.get("proof_task_alternate_manufacturer_only") is True
    excluded_recovery_source_urls = {
        _text(item) for item in _list(material.get("proof_task_excluded_source_urls")) if _text(item)
    }
    existing_source_only = strict_existing_source_lane

    # Recovery-only lanes must not be silently repopulated with the same failed
    # first-party URL by the durable source cache or authoritative evidence
    # rehydration above. Preserve the source-candidate history for diagnostics,
    # but clear only the local URL slots that drive this invocation.
    if authorized_mirror_only or alternate_manufacturer_only:
        documentation = deepcopy(dict(documentation))
        documentation["datasheet_url"] = ""
        documentation["manufacturer_product_url"] = ""
        material["datasheet_url"] = ""
        material["manufacturer_product_url"] = ""
        material["official_product_url"] = ""

    # Evidence hierarchy: architecture/reference identity first, then official
    # manufacturer documentation, then authorized distributors.
    if (
        not existing_source_only
        and not authorized_mirror_only
        and not _has_trusted_manufacturer_documentation(documentation)
        and (authoritative_cache_revalidation_required or not _has_bound_manufacturer_record(evidence))
    ):
        lookup_started = time.monotonic()
        try:
            _check_evidence_deadline(deadline_monotonic, "official manufacturer documentation lookup")
            _emit_evidence_progress(progress_callback, "manufacturer_documentation", f"Looking up official documentation for {part_label}", deadline_monotonic=deadline_monotonic, part_id=_text(material.get("id")))
            _emit_live_evidence_substage(progress_callback, "start", "manufacturer_documentation_lookup", part_id=_text(material.get("id")), deadline_monotonic=deadline_monotonic)
            official = _manufacturer_documentation_lookup(material, documentation, [], allow_web_override=allow_official_web_override, deadline_monotonic=deadline_monotonic)
            _emit_live_evidence_substage(progress_callback, "done", "manufacturer_documentation_lookup", part_id=_text(material.get("id")), deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-lookup_started)*1000)
            official_manufacturer = _text(documentation.get("manufacturer") or manufacturer_hint or material.get("manufacturer"))
            if official:
                official_datasheet = _text(official.get("datasheet_url"))
                official_product = _text(official.get("manufacturer_product_url"))
                current_datasheet = _text(documentation.get("datasheet_url"))
                current_product = _text(documentation.get("manufacturer_product_url"))
                if official_datasheet and (not current_datasheet or not registry.is_domain_trusted(official_manufacturer, current_datasheet)):
                    documentation["datasheet_url"] = official_datasheet
                if official_product and (not current_product or not registry.is_domain_trusted(official_manufacturer, current_product)):
                    documentation["manufacturer_product_url"] = official_product
                source_cache = get_official_source_candidate_cache()
                for discovered_url, discovered_type in ((official_datasheet, "pdf"), (official_product, "html")):
                    if discovered_url and official_manufacturer and registry.is_domain_trusted(official_manufacturer, discovered_url):
                        source_cache.remember(
                            {**material, "documentation": documentation, "manufacturer": official_manufacturer},
                            source_url=discovered_url, source_type=discovered_type, domain_trusted=True,
                            discovery_stage="FIND_OFFICIAL_DOCUMENT", fetch_status="not_fetched",
                        )
                material.update(source_cache.apply_to_candidate({**material, "documentation": documentation}))
            research_state = material.get("hardware_evidence_research") if isinstance(material.get("hardware_evidence_research"), Mapping) else {}
            # The research service may discover a trustworthy manufacturer-domain
            # URL but run out of time while fetching it. Persist that discovery
            # separately from EvidenceRecord authority and carry the URL forward as
            # the exact FETCH_DOCUMENT target instead of repeating discovery.
            research_hits = [item for item in _list(research_state.get("hits")) if isinstance(item, Mapping)]
            source_cache = get_official_source_candidate_cache()
            trusted_research_urls: list[tuple[str, str]] = []
            for hit in research_hits:
                hit_url = _text(hit.get("url"))
                if not hit_url or not official_manufacturer or not registry.is_domain_trusted(official_manufacturer, hit_url):
                    continue
                path = urllib.parse.urlparse(hit_url).path.casefold()
                hit_type = "pdf" if path.endswith(".pdf") or "datasheet" in _text(hit.get("title")).casefold() else "html"
                trusted_research_urls.append((hit_url, hit_type))
                try:
                    source_cache.remember(
                        {**material, "documentation": documentation, "manufacturer": official_manufacturer},
                        source_url=hit_url, source_type=hit_type, domain_trusted=True,
                        discovery_stage="FIND_OFFICIAL_DOCUMENT", fetch_status="not_fetched",
                    )
                except Exception:
                    pass
            if not _text(documentation.get("datasheet_url")):
                discovered_pdf = next((url for url, kind in trusted_research_urls if kind == "pdf"), "")
                if discovered_pdf:
                    documentation["datasheet_url"] = discovered_pdf
            if not _text(documentation.get("manufacturer_product_url")):
                discovered_html = next((url for url, kind in trusted_research_urls if kind == "html"), "")
                if discovered_html:
                    documentation["manufacturer_product_url"] = discovered_html
            material.update(source_cache.apply_to_candidate({**material, "documentation": documentation}))
            research_errors = [
                item for item in _list(research_state.get("attempts"))
                if isinstance(item, Mapping) and _text(item.get("status")).casefold() == "error"
            ]
            research_terminal = _text(research_errors[-1].get("terminal_failure_reason")).upper() if research_errors else ""
            evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                component_id=_text(material.get("id")),
                selected_identity=_text(documentation.get("mpn") or material.get("exact_part") or material.get("name")),
                manufacturer=_text(documentation.get("manufacturer") or manufacturer_hint),
                required_proof_field="official_manufacturer_documentation",
                action_attempted="official_manufacturer_documentation_lookup",
                provider="hardware_evidence_research",
                query=(queries[0] if queries else part_label),
                candidate_url=_text(documentation.get("datasheet_url") or documentation.get("manufacturer_product_url")),
                expected_authority="manufacturer",
                terminal_failure_reason="" if official else (research_terminal or "SEARCH_NO_RESULTS"),
                retryable=(research_errors[-1].get("retryable") is True) if research_errors else not bool(official),
                elapsed_ms=(time.monotonic() - lookup_started) * 1000,
            ))
            # Preserve Prompt-1 stage diagnostics from inside provider-independent
            # research. This prevents a known HTTP/search/fetch failure from being
            # collapsed back into a generic provider/search summary at the outer
            # part-resolution layer.
            for research_attempt in research_errors:
                evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                    component_id=_text(material.get("id")),
                    selected_identity=_text(documentation.get("mpn") or material.get("exact_part") or material.get("name")),
                    manufacturer=_text(documentation.get("manufacturer") or manufacturer_hint),
                    required_proof_field="official_manufacturer_documentation",
                    action_attempted=_text(research_attempt.get("stage")) or "hardware_evidence_research",
                    provider=_text(research_attempt.get("provider")) or "hardware_evidence_research",
                    query=_text(research_attempt.get("query")),
                    candidate_url=_text(research_attempt.get("url")),
                    expected_authority="manufacturer",
                    HTTP_status_error=_text(research_attempt.get("HTTP_status_error")),
                    fetch_success=False if _text(research_attempt.get("stage")) in {"fetch_parse", "linked_document_fetch"} else None,
                    parse_success=False if _text(research_attempt.get("stage")) == "fetch_parse" else None,
                    retryable=research_attempt.get("retryable") is True,
                    terminal_failure_reason=_text(research_attempt.get("terminal_failure_reason")) or "PROVIDER_EXHAUSTED",
                    elapsed_ms=research_attempt.get("elapsed_ms") or 0,
                ))
        except Exception as error:
            _emit_live_evidence_substage(progress_callback, "fail", "manufacturer_documentation_lookup", part_id=_text(material.get("id")), deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-lookup_started)*1000, error=error)
            warnings.append(f"Manufacturer documentation lookup unavailable: {error}")
            http_error, retryable, category = error_diagnostic_details(error)
            evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                component_id=_text(material.get("id")), selected_identity=_text(documentation.get("mpn") or material.get("exact_part")),
                manufacturer=_text(documentation.get("manufacturer") or manufacturer_hint), required_proof_field="official_manufacturer_documentation",
                action_attempted="official_manufacturer_documentation_lookup", provider="manufacturer_registry+native_search",
                query=(queries[0] if queries else part_label), HTTP_status_error=http_error, retryable=retryable,
                terminal_failure_reason=category, elapsed_ms=(time.monotonic() - lookup_started) * 1000,
            ))

    distributor_results: List[Dict[str, Any]] = []
    use_distributor_evidence = _allow_distributor_evidence_lookup(material)
    if (
        not existing_source_only
        and use_distributor_evidence
        and (
            authorized_mirror_only
            or not documentation.get("manufacturer")
            or (not documentation.get("datasheet_url") and not documentation.get("manufacturer_product_url"))
        )
        and (authoritative_cache_revalidation_required or not _has_bound_manufacturer_record(evidence))
    ):
        discovery_resolvers = [_digikey_lookup, _mouser_lookup]
        if _nexar_enabled():
            discovery_resolvers.append(_nexar_lookup)
        for resolver in discovery_resolvers:
            for query in queries:
                try:
                    _check_evidence_deadline(deadline_monotonic, f"{resolver.__name__} lookup")
                    resolver_name = resolver.__name__.replace("_lookup", "").lstrip("_")
                    resolver_label = "DigiKey" if resolver_name.casefold() == "digikey" else "Mouser" if resolver_name.casefold() == "mouser" else resolver_name.title()
                    _emit_evidence_progress(progress_callback, "distributor_lookup", f"Checking {resolver_label} for {part_label}", deadline_monotonic=deadline_monotonic, part_id=_text(material.get("id")))
                    result = resolver(query)
                    if result:
                        result = {**result, "source_authority_verified": True}
                        distributor_results.append(result)
                        registry.establish_from_distributor({**result, "source_provider": result.get("provider")})
                        try:
                            get_native_evidence_store().remember_discovery({**result, "source_provider": result.get("provider")})
                        except Exception:
                            pass
                        break
                except Exception as error:
                    resolver_name = resolver.__name__.replace("_lookup", "").lstrip("_")
                    resolver_label = "DigiKey" if resolver_name.casefold() == "digikey" else "Mouser" if resolver_name.casefold() == "mouser" else resolver_name.title()
                    warnings.append(f"{resolver_label} lookup unavailable: {error}")
                    break

    for result in distributor_results:
        if not documentation.get("manufacturer") and result.get("manufacturer"):
            documentation["manufacturer"] = registry.canonical_name(result["manufacturer"])
        if not documentation.get("mpn") and result.get("mpn"):
            documentation["mpn"] = result["mpn"]
        # In authorized-mirror-only recovery keep distributor URLs out of the
        # manufacturer documentation slots. They are candidate retrieval paths,
        # not authority. The mirror promotion block below must inspect the bytes
        # and prove manufacturer authorship + exact/family identity first.
        if not authorized_mirror_only:
            if not documentation.get("datasheet_url") and result.get("datasheet_url"):
                documentation["datasheet_url"] = result["datasheet_url"]
            if not documentation.get("manufacturer_product_url") and result.get("manufacturer_product_url"):
                documentation["manufacturer_product_url"] = result["manufacturer_product_url"]
        procurement.setdefault("distributor_links", []).append({
            "provider": result.get("provider"),
            "sku": result.get("sku"),
            "url": result.get("product_url"),
            "retrieved_at": _utc_now(),
            "availability": result.get("availability"),
            "pricing": result.get("pricing") or [],
        })

    # A distributor may establish the manufacturer identity/domain; after that,
    # prefer official manufacturer documentation over distributor URLs when it is
    # still missing.
    if (
        not existing_source_only
        and not authorized_mirror_only
        and not _has_trusted_manufacturer_documentation(documentation)
        and (authoritative_cache_revalidation_required or not _has_bound_manufacturer_record(evidence))
    ):
        try:
            _check_evidence_deadline(deadline_monotonic, "official manufacturer documentation refresh")
            official = _manufacturer_documentation_lookup(material, documentation, distributor_results, allow_web_override=allow_official_web_override, deadline_monotonic=deadline_monotonic)
            if official:
                official_manufacturer = _text(documentation.get("manufacturer") or manufacturer_hint or material.get("manufacturer"))
                official_datasheet = _text(official.get("datasheet_url"))
                official_product = _text(official.get("manufacturer_product_url"))
                current_datasheet = _text(documentation.get("datasheet_url"))
                current_product = _text(documentation.get("manufacturer_product_url"))
                if official_datasheet and (not current_datasheet or not registry.is_domain_trusted(official_manufacturer, current_datasheet)):
                    documentation["datasheet_url"] = official_datasheet
                if official_product and (not current_product or not registry.is_domain_trusted(official_manufacturer, current_product)):
                    documentation["manufacturer_product_url"] = official_product
                source_cache = get_official_source_candidate_cache()
                for discovered_url, discovered_type in ((official_datasheet, "pdf"), (official_product, "html")):
                    if discovered_url and official_manufacturer and registry.is_domain_trusted(official_manufacturer, discovered_url):
                        source_cache.remember(
                            {**material, "documentation": documentation, "manufacturer": official_manufacturer},
                            source_url=discovered_url, source_type=discovered_type, domain_trusted=True,
                            discovery_stage="FIND_OFFICIAL_DOCUMENT", fetch_status="not_fetched",
                        )
                material.update(source_cache.apply_to_candidate({**material, "documentation": documentation}))
        except Exception as error:
            warnings.append(f"Manufacturer documentation lookup unavailable: {error}")

    documentation = normalize_documentation(documentation, material)
    procurement = normalize_procurement(procurement, material)
    manufacturer = _text(
        documentation.get("manufacturer")
        or material.get("manufacturer")
        or (material.get("normalized_identity") if isinstance(material.get("normalized_identity"), Mapping) else {}).get("manufacturer")
    )
    manufacturer_product_url = _text(documentation.get("manufacturer_product_url"))
    datasheet_url = _text(documentation.get("datasheet_url"))
    # Recovery-only discovery explicitly excludes URLs already exhausted in this
    # proof node.  The flag existed previously but was never applied, allowing an
    # "alternate" pass to rediscover and refetch the identical ST/T-MOTOR URL.
    if authorized_mirror_only or alternate_manufacturer_only:
        if datasheet_url in excluded_recovery_source_urls:
            datasheet_url = ""
            documentation["datasheet_url"] = ""
        if manufacturer_product_url in excluded_recovery_source_urls:
            manufacturer_product_url = ""
            documentation["manufacturer_product_url"] = ""
    # Strict proof DAG nodes consume exactly one previously discovered source.
    # FETCH/BIND/EXTRACT must not fan back out across every known URL or trigger
    # alternate-source discovery inside the same recovery action.
    if strict_existing_source_lane and strict_target_source_url:
        target_path = urllib.parse.urlparse(strict_target_source_url).path.casefold()
        if target_path.endswith(".pdf"):
            datasheet_url = strict_target_source_url
            manufacturer_product_url = ""
        else:
            manufacturer_product_url = strict_target_source_url
            datasheet_url = ""
    strict_target_domain_trusted = bool(
        strict_target_source_url
        and any(
            isinstance(item, Mapping)
            and item.get("domain_trusted") is True
            and _text(item.get("source_url")) == strict_target_source_url
            for item in _list(material.get("official_source_candidates"))
        )
    )
    # Recompute authority from the *actual fetched URL* and every durable
    # manufacturer identity carried by the selected part.  A source discovered
    # through an authorized-mirror lane can still be a first-party URL (the
    # the selected orderable live run did exactly this); discovery provenance must not demote a
    # genuinely trusted manufacturer host.  Conversely, an untrusted distributor
    # URL remains untrusted and still needs document-authorship verification.
    authority_manufacturers = list(dict.fromkeys(
        item for item in (
            manufacturer,
            _text(material.get("manufacturer")),
            _text((material.get("normalized_identity") if isinstance(material.get("normalized_identity"), Mapping) else {}).get("manufacturer")),
            _text((material.get("part_identity") if isinstance(material.get("part_identity"), Mapping) else {}).get("manufacturer")),
        ) if item
    ))

    def actual_manufacturer_domain_trusted(url: str) -> bool:
        return bool(url) and any(registry.is_domain_trusted(item, url) for item in authority_manufacturers)

    datasheet_domain_trusted = bool(
        datasheet_url
        and (
            actual_manufacturer_domain_trusted(datasheet_url)
            or (strict_target_domain_trusted and datasheet_url == strict_target_source_url)
        )
    )
    product_page_domain_trusted = bool(
        manufacturer_product_url
        and (
            actual_manufacturer_domain_trusted(manufacturer_product_url)
            or (strict_target_domain_trusted and manufacturer_product_url == strict_target_source_url)
        )
    )
    domain_trusted = bool(datasheet_domain_trusted or product_page_domain_trusted)
    trust_basis = registry.trust_basis(manufacturer) if domain_trusted else ""

    # FETCH_DOCUMENT is a strict proof-DAG node: acquire/hash exactly one known
    # source and return the durable OfficialSourceCandidate state.  It must not
    # silently perform parsing, identity binding, extraction, distributor lookup,
    # or alternate-source discovery in the same recovery action.
    if strict_fetch_only and datasheet_url:
        pdf_started = time.monotonic()
        pdf_fetch_success = False
        pdf_document_hash = ""
        try:
            _check_evidence_deadline(deadline_monotonic, "strict datasheet fetch")
            _emit_live_evidence_substage(progress_callback, "start", "official_pdf_fetch", part_id=_text(material.get("id")), url=datasheet_url, deadline_monotonic=deadline_monotonic)
            _path, document_hash = _download_datasheet_with_deadline(datasheet_url, deadline_monotonic, {**material, "documentation": documentation})
            pdf_fetch_success = True
            pdf_document_hash = document_hash
            get_official_source_candidate_cache().remember(
                {**material, "documentation": documentation, "manufacturer": manufacturer},
                source_url=datasheet_url, source_type="pdf", domain_trusted=bool(datasheet_domain_trusted),
                discovery_stage="FETCH_DOCUMENT", fetch_status="fetched", content_hash=document_hash,
            )
            _emit_live_evidence_substage(progress_callback, "done", "official_pdf_fetch", part_id=_text(material.get("id")), url=datasheet_url, deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-pdf_started)*1000)
            evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                component_id=_text(material.get("id")), selected_identity=_text(documentation.get("mpn") or material.get("exact_part")),
                manufacturer=manufacturer, required_proof_field="official_manufacturer_documentation",
                action_attempted="fetch_known_official_pdf", provider="manufacturer",
                query=(queries[0] if queries else part_label), candidate_url=datasheet_url, expected_authority="manufacturer",
                fetch_success=True, document_type="pdf", parse_success=None, document_hash_created=bool(document_hash),
                EvidenceRecord_created=False, proof_field_promoted=False, retryable=False, terminal_failure_reason="",
                elapsed_ms=(time.monotonic() - pdf_started) * 1000,
            ))
        except Exception as error:
            _emit_live_evidence_substage(progress_callback, "fail", "official_pdf_fetch", part_id=_text(material.get("id")), url=datasheet_url, deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-pdf_started)*1000, error=error)
            http_error, retryable, category = error_diagnostic_details(error)
            try:
                get_official_source_candidate_cache().remember(
                    {**material, "documentation": documentation, "manufacturer": manufacturer},
                    source_url=datasheet_url, source_type="pdf", domain_trusted=bool(datasheet_domain_trusted),
                    discovery_stage="FETCH_DOCUMENT", fetch_status="fetch_failed", content_hash=pdf_document_hash, failure=category,
                )
            except Exception:
                pass
            evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                component_id=_text(material.get("id")), selected_identity=_text(documentation.get("mpn") or material.get("exact_part")),
                manufacturer=manufacturer, required_proof_field="official_manufacturer_documentation",
                action_attempted="fetch_known_official_pdf", provider="manufacturer",
                query=(queries[0] if queries else part_label), candidate_url=datasheet_url, expected_authority="manufacturer",
                HTTP_status_error=http_error, fetch_success=False, document_type="pdf", parse_success=None,
                document_hash_created=False, retryable=retryable, terminal_failure_reason=category,
                elapsed_ms=(time.monotonic() - pdf_started) * 1000,
            ))

    # Promote fetched official documentation into a durable, identity-bound
    # EvidenceRecord.  The merge is monotonic: a later timeout/partial extraction
    # may add a warning but cannot erase previously verified manufacturer facts.
    if (
        not strict_fetch_only
        and datasheet_url
        and (
            strict_bind_only
            or targeted_extraction_requested
            or authoritative_cache_revalidation_required
            or not _has_bound_manufacturer_record(evidence, datasheet_url)
        )
    ):
        prior_evidence = deepcopy(evidence)
        pdf_started = time.monotonic()
        pdf_fetch_success = False
        pdf_document_hash = ""
        try:
            _check_evidence_deadline(deadline_monotonic, "datasheet download")
            _emit_evidence_progress(progress_callback, "datasheet", f"Downloading authoritative datasheet for {part_label}", deadline_monotonic=deadline_monotonic, part_id=_text(material.get("id")))
            _emit_live_evidence_substage(progress_callback, "start", "official_pdf_fetch", part_id=_text(material.get("id")), url=datasheet_url, deadline_monotonic=deadline_monotonic)
            path, document_hash = _download_datasheet_with_deadline(datasheet_url, deadline_monotonic, {**material, "documentation": documentation})
            pdf_fetch_success = True
            pdf_document_hash = document_hash
            try:
                get_official_source_candidate_cache().remember(
                    {**material, "documentation": documentation, "manufacturer": manufacturer},
                    source_url=datasheet_url, source_type="pdf", domain_trusted=bool(datasheet_domain_trusted),
                    discovery_stage="FETCH_DOCUMENT", fetch_status="fetched", content_hash=document_hash,
                )
            except Exception:
                pass
            _emit_live_evidence_substage(progress_callback, "done", "official_pdf_fetch", part_id=_text(material.get("id")), url=datasheet_url, deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-pdf_started)*1000)
            parse_started = time.monotonic()
            _emit_live_evidence_substage(progress_callback, "start", "official_pdf_parse", part_id=_text(material.get("id")), url=datasheet_url, deadline_monotonic=deadline_monotonic)
            pages = _extract_pdf_pages(path)
            _emit_live_evidence_substage(progress_callback, "done", "official_pdf_parse", part_id=_text(material.get("id")), url=datasheet_url, deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-parse_started)*1000)
            baseline = _deterministic_evidence(material, pages, document_hash, datasheet_url)
            if evidence_scope == "identity_document":
                # PART_SELECTION only needs durable identity-bound manufacturer
                # documentation. Detailed ratings/pins/support are owned by later
                # PART_EVIDENCE / PHYSICAL_TERMINALS / SUPPORT_SYNTHESIS stages.
                # Skipping four focused LLM extraction tasks here prevents one
                # primary part from consuming the shared realization deadline.
                refreshed = baseline
            else:
                try:
                    extraction_started = time.monotonic()
                    _emit_live_evidence_substage(progress_callback, "start", "official_pdf_extract", part_id=_text(material.get("id")), url=datasheet_url, deadline_monotonic=deadline_monotonic)
                    refreshed = _llm_extract_evidence(
                        material,
                        pages,
                        baseline,
                        progress_callback=progress_callback,
                        deadline_monotonic=deadline_monotonic,
                        evidence_types=(
                            list(targeted_evidence_types)
                            if targeted_evidence_types
                            else (["connector_facts", "rating_facts"] if evidence_scope == "identity_electrical" else None)
                        ),
                    )
                    _emit_live_evidence_substage(progress_callback, "done", "official_pdf_extract", part_id=_text(material.get("id")), url=datasheet_url, deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-extraction_started)*1000)
                except Exception as error:
                    _emit_live_evidence_substage(progress_callback, "fail", "official_pdf_extract", part_id=_text(material.get("id")), url=datasheet_url, deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-extraction_started)*1000, error=error)
                    warnings.append(f"LLM evidence extraction unavailable: {error}")
                    refreshed = baseline
            merged = _merge_implementation_evidence(material, prior_evidence, refreshed)
            if datasheet_domain_trusted:
                promoted, record = _promote_official_evidence_record(
                    material,
                    documentation,
                    merged,
                    pages=pages,
                    source_url=datasheet_url,
                    content_hash=document_hash,
                )
                if record:
                    evidence = promoted
                    promotion_succeeded_this_run = True
                    try:
                        get_official_source_candidate_cache().remember(
                            {**material, "documentation": documentation, "manufacturer": manufacturer},
                            source_url=datasheet_url, source_type="pdf", domain_trusted=True,
                            discovery_stage="BIND_DOCUMENT_IDENTITY", fetch_status="fetched",
                            content_hash=document_hash, identity_binding=_text(record.get("identity_binding")),
                        )
                    except Exception:
                        pass
                else:
                    # A trusted manufacturer domain is not sufficient by itself;
                    # wrong-product/sibling-product documents must not contaminate
                    # the selected implementation evidence.
                    evidence = prior_evidence
                    warnings.append("Trusted manufacturer datasheet did not identify the selected product or an explicitly covering family/variant.")
            else:
                # A distributor/CDN host is not itself manufacturer authority.
                # However, an authorized distributor may mirror the *manufacturer's
                # own datasheet*. If the fetched document independently proves both
                # manufacturer authorship and exact/family identity, promote that
                # document without trusting the mirror domain.
                distributor_source = next((
                    _text(item.get("provider"))
                    for item in distributor_results
                    if item.get("source_authority_verified") is True
                    and _text(item.get("datasheet_url")) == datasheet_url
                ), "")
                if distributor_source:
                    promoted, record = _promote_manufacturer_document_mirror(
                        material,
                        documentation,
                        merged,
                        pages=pages,
                        source_url=datasheet_url,
                        content_hash=document_hash,
                        retrieval_via=distributor_source,
                    )
                    if record:
                        evidence = promoted
                        promotion_succeeded_this_run = True
                        try:
                            get_official_source_candidate_cache().remember(
                                {**material, "documentation": documentation, "manufacturer": manufacturer},
                                source_url=manufacturer_product_url, source_type="html", domain_trusted=True,
                                discovery_stage="BIND_DOCUMENT_IDENTITY", fetch_status="fetched",
                                content_hash=page_hash, identity_binding=_text(record.get("identity_binding")),
                            )
                        except Exception:
                            pass
                    else:
                        # Do not retain a raw document hash from a distributor mirror
                        # that failed manufacturer-authorship / identity binding.
                        # Otherwise generic implementation proof can mistake an
                        # untrusted mirror fetch for authoritative product evidence.
                        evidence = prior_evidence
                        warnings.append("Distributor datasheet mirror could not be proven to be manufacturer-authored for the selected exact/family identity.")
                else:
                    # An untrusted document must not become durable implementation
                    # evidence merely because it was parseable. Facts may be used for
                    # discovery diagnostics, but physical authority remains unchanged.
                    evidence = prior_evidence
            bound_record = next((
                dict(item) for item in _list(evidence.get("evidence_records"))
                if isinstance(item, Mapping) and _text(item.get("source_url")) == datasheet_url
                and _text(item.get("authority")).casefold() == "manufacturer"
            ), {})
            identity_match = _document_identity_match(material, documentation, pages)
            rejection_reason = ""
            failure_category = ""
            if not bound_record:
                if not datasheet_domain_trusted and not distributor_source:
                    failure_category = "SOURCE_AUTHORITY_INSUFFICIENT"
                    rejection_reason = "Fetched document source was not established as manufacturer authority."
                elif identity_match.get("accepted") is not True:
                    failure_category = "IDENTITY_BINDING_FAILED"
                    rejection_reason = _text(identity_match.get("reason") or "Document did not bind to the selected exact/family identity.")
                else:
                    failure_category = "EVIDENCE_RECORD_REJECTED"
                    rejection_reason = "Document passed parsing/identity checks but no EvidenceRecord was promoted."
            evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                component_id=_text(material.get("id")), selected_identity=_text(documentation.get("mpn") or material.get("exact_part")),
                manufacturer=manufacturer, required_proof_field="official_manufacturer_documentation",
                action_attempted="fetch_parse_bind_promote_official_pdf", provider="manufacturer_or_authorized_mirror",
                query=(queries[0] if queries else part_label), candidate_url=datasheet_url, expected_authority="manufacturer",
                fetch_success=True, document_type="pdf", parse_success=True, document_hash_created=bool(document_hash),
                extracted_fact_count=count_extracted_facts(merged), identity_binding_result=_text(bound_record.get("identity_binding") or identity_match.get("binding")),
                EvidenceRecord_created=bool(bound_record), EvidenceRecord_rejection_reason=rejection_reason,
                proof_field_promoted=bool(bound_record), retryable=False, terminal_failure_reason=failure_category,
                elapsed_ms=(time.monotonic() - pdf_started) * 1000,
            ))
        except Exception as error:
            active_pdf_operation = "official_pdf_parse" if pdf_fetch_success else "official_pdf_fetch"
            _emit_live_evidence_substage(progress_callback, "fail", active_pdf_operation, part_id=_text(material.get("id")), url=datasheet_url, deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-pdf_started)*1000, error=error)
            warnings.append(f"Datasheet could not be parsed: {error}")
            http_error, retryable, category = error_diagnostic_details(error)
            if pdf_fetch_success:
                category = "DOCUMENT_PARSE_FAILED"
                retryable = False
            evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                component_id=_text(material.get("id")), selected_identity=_text(documentation.get("mpn") or material.get("exact_part")),
                manufacturer=manufacturer, required_proof_field="official_manufacturer_documentation",
                action_attempted="fetch_parse_bind_promote_official_pdf", provider="manufacturer",
                query=(queries[0] if queries else part_label), candidate_url=datasheet_url, expected_authority="manufacturer",
                HTTP_status_error=http_error, fetch_success=pdf_fetch_success, document_type="pdf",
                parse_success=False if pdf_fetch_success else None, document_hash_created=bool(pdf_document_hash),
                retryable=retryable, terminal_failure_reason=category, elapsed_ms=(time.monotonic() - pdf_started) * 1000,
            ))
            try:
                get_official_source_candidate_cache().remember(
                    {**material, "documentation": documentation, "manufacturer": manufacturer},
                    source_url=datasheet_url, source_type="pdf", domain_trusted=bool(datasheet_domain_trusted),
                    discovery_stage="FETCH_DOCUMENT",
                    fetch_status="fetched" if pdf_fetch_success else "fetch_failed",
                    content_hash=pdf_document_hash, failure=category,
                )
            except Exception:
                pass
            evidence = prior_evidence
            if not _has_bound_manufacturer_record(evidence):
                unresolved = list(evidence.get("unresolved_fields") or [])
                if "datasheet_parse" not in unresolved:
                    unresolved.append("datasheet_parse")
                evidence["unresolved_fields"] = unresolved

    # A direct manufacturer PDF can be slow or CDN-blocked even when the vendor
    # publishes an authoritative HTML product page.  If PDF acquisition failed,
    # recover by discovering and identity-binding a same-domain product page before
    # declaring the part externally blocked.  This is especially important for
    # exact ICs where the MPN is already known: a transient PDF timeout must not
    # force another broad candidate-discovery pass.
    if (
        not strict_existing_source_lane
        and not _has_bound_manufacturer_record(evidence)
        and manufacturer
        and not _text(documentation.get("manufacturer_product_url"))
        and registry.primary_domain(manufacturer)
    ):
        domain = registry.primary_domain(manufacturer)
        page_candidates: List[str] = []
        try:
            _check_evidence_deadline(deadline_monotonic, "official product-page fallback discovery")
            for variant in _official_identity_search_variants(_text(documentation.get("mpn") or material.get("exact_part") or material.get("name"))):
                for candidate in _native_manufacturer_site_urls(domain, variant, max_results=10):
                    if candidate not in page_candidates:
                        page_candidates.append(candidate)
                if len(page_candidates) >= 10:
                    break
        except Exception as error:
            warnings.append(f"Official product-page fallback discovery unavailable: {error}")
        for page_url in page_candidates[:10]:
            if not registry.is_domain_trusted(manufacturer, page_url):
                continue
            try:
                parsed_page = urllib.parse.urlparse(page_url)
                if parsed_page.path.casefold().endswith(".pdf"):
                    continue
                _check_evidence_deadline(deadline_monotonic, "official product-page fallback")
                pages, page_hash = _official_product_page_evidence_pages_with_deadline(page_url, deadline_monotonic, {**material, "documentation": documentation})
                if not pages:
                    continue
                baseline = _deterministic_evidence(material, pages, page_hash, page_url)
                baseline["extraction_method"] = "official_product_page"
                merged = _merge_implementation_evidence(material, evidence, baseline)
                promoted, record = _promote_official_evidence_record(
                    material,
                    documentation,
                    merged,
                    pages=pages,
                    source_url=page_url,
                    content_hash=page_hash,
                )
                if record:
                    evidence = promoted
                    documentation["manufacturer_product_url"] = page_url
                    manufacturer_product_url = page_url
                    product_page_domain_trusted = True
                    warnings.append("Official product page verified after direct datasheet retrieval was unavailable.")
                    break
            except Exception:
                continue

    # If a concrete manufacturer URL existed but the vendor/CDN blocked the
    # download, the earlier distributor-discovery branch may have been skipped
    # because documentation looked "complete" before the fetch.  At this point
    # authority is still missing, so perform one bounded distributor lookup now
    # specifically to obtain an alternate manufacturer-authored datasheet mirror.
    # This does not make the distributor the evidence authority.
    if (
        not strict_existing_source_lane
        and not authorized_mirror_only
        and not _has_bound_manufacturer_record(evidence)
        and use_distributor_evidence
        and not distributor_results
    ):
        for resolver in (_digikey_lookup, _mouser_lookup):
            for query in queries[:2]:
                try:
                    _check_evidence_deadline(deadline_monotonic, f"{resolver.__name__} evidence fallback")
                    resolver_name = resolver.__name__.replace("_lookup", "").lstrip("_")
                    resolver_label = "DigiKey" if resolver_name.casefold() == "digikey" else "Mouser" if resolver_name.casefold() == "mouser" else resolver_name.title()
                    _emit_evidence_progress(
                        progress_callback,
                        "distributor_evidence_fallback",
                        f"Trying {resolver_label} manufacturer-datasheet mirror for {part_label}",
                        deadline_monotonic=deadline_monotonic,
                        part_id=_text(material.get("id")),
                    )
                    result = resolver(query)
                    if result:
                        result = {**result, "source_authority_verified": True}
                        distributor_results.append(result)
                        registry.establish_from_distributor({**result, "source_provider": result.get("provider")})
                        break
                except Exception as error:
                    warnings.append(f"{resolver_label} evidence fallback unavailable: {error}")
                    break

    # If the manufacturer-hosted PDF was blocked (common 403/anti-bot behavior),
    # try exact datasheet mirrors returned by authorized distributor APIs.  The
    # mirror is accepted only after content-level manufacturer authorship and
    # exact/family identity verification; distributor metadata alone is never
    # sufficient.
    if not strict_existing_source_lane and not _has_bound_manufacturer_record(evidence) and distributor_results:
        mirror_candidates: List[tuple[str, str]] = []
        for result in distributor_results:
            if result.get("source_authority_verified") is not True:
                continue
            mirror_url = _text(result.get("datasheet_url"))
            provider_name = _text(result.get("provider"))
            if not mirror_url or mirror_url == datasheet_url:
                continue
            pair = (mirror_url, provider_name)
            if pair not in mirror_candidates:
                mirror_candidates.append(pair)
        for mirror_url, provider_name in mirror_candidates[:3]:
            prior_evidence = deepcopy(evidence)
            try:
                _check_evidence_deadline(deadline_monotonic, "authorized distributor datasheet mirror")
                _emit_evidence_progress(
                    progress_callback,
                    "datasheet_mirror",
                    f"Trying manufacturer-authored datasheet mirror for {part_label}",
                    deadline_monotonic=deadline_monotonic,
                    part_id=_text(material.get("id")),
                )
                mirror_path, mirror_hash = _download_datasheet_with_deadline(
                    mirror_url,
                    deadline_monotonic,
                    {
                        **material,
                        "documentation": documentation,
                        "source_authority": SourceAuthority.AUTHORIZED_DISTRIBUTOR.value,
                        "source_type": EvidenceSourceType.AUTHORIZED_DISTRIBUTOR.value,
                        "source_provider": provider_name or "authorized_distributor",
                    },
                )
                mirror_pages = _extract_pdf_pages(mirror_path)
                mirror_baseline = _deterministic_evidence(material, mirror_pages, mirror_hash, mirror_url)
                mirror_merged = _merge_implementation_evidence(material, prior_evidence, mirror_baseline)
                promoted, record = _promote_manufacturer_document_mirror(
                    material,
                    documentation,
                    mirror_merged,
                    pages=mirror_pages,
                    source_url=mirror_url,
                    content_hash=mirror_hash,
                    retrieval_via=provider_name or "authorized_distributor",
                )
                if record:
                    evidence = promoted
                    promotion_succeeded_this_run = True
                    warnings.append(f"Manufacturer-authored datasheet verified through {provider_name or 'authorized distributor'} mirror after direct manufacturer retrieval was unavailable.")
                    break
            except Exception as error:
                warnings.append(f"Authorized distributor datasheet mirror unavailable: {error}")
                evidence = prior_evidence

    # HTML fetch helpers necessarily parse enough markup to produce stable text,
    # but strict FETCH_DOCUMENT still stops before identity binding/promotion or
    # alternate-source fallback.
    if strict_fetch_only and manufacturer_product_url:
        html_started = time.monotonic()
        html_fetch_success = False
        html_page_hash = ""
        try:
            _check_evidence_deadline(deadline_monotonic, "strict official product-page fetch")
            _emit_live_evidence_substage(progress_callback, "start", "official_html_fetch_parse", part_id=_text(material.get("id")), url=manufacturer_product_url, deadline_monotonic=deadline_monotonic)
            _pages, page_hash = _official_product_page_evidence_pages_with_deadline(manufacturer_product_url, deadline_monotonic, {**material, "documentation": documentation})
            html_fetch_success = True
            html_page_hash = page_hash
            get_official_source_candidate_cache().remember(
                {**material, "documentation": documentation, "manufacturer": manufacturer},
                source_url=manufacturer_product_url, source_type="html", domain_trusted=bool(product_page_domain_trusted),
                discovery_stage="FETCH_DOCUMENT", fetch_status="fetched", content_hash=page_hash,
            )
            _emit_live_evidence_substage(progress_callback, "done", "official_html_fetch_parse", part_id=_text(material.get("id")), url=manufacturer_product_url, deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-html_started)*1000)
            evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                component_id=_text(material.get("id")), selected_identity=_text(documentation.get("mpn") or material.get("exact_part")),
                manufacturer=manufacturer, required_proof_field="official_manufacturer_documentation",
                action_attempted="fetch_known_official_html", provider="manufacturer",
                query=(queries[0] if queries else part_label), candidate_url=manufacturer_product_url, expected_authority="manufacturer",
                fetch_success=True, document_type="html", parse_success=True, document_hash_created=bool(page_hash),
                EvidenceRecord_created=False, proof_field_promoted=False, retryable=False, terminal_failure_reason="",
                elapsed_ms=(time.monotonic() - html_started) * 1000,
            ))
        except Exception as error:
            _emit_live_evidence_substage(progress_callback, "fail", "official_html_fetch_parse", part_id=_text(material.get("id")), url=manufacturer_product_url, deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-html_started)*1000, error=error)
            http_error, retryable, category = error_diagnostic_details(error)
            try:
                get_official_source_candidate_cache().remember(
                    {**material, "documentation": documentation, "manufacturer": manufacturer},
                    source_url=manufacturer_product_url, source_type="html", domain_trusted=bool(product_page_domain_trusted),
                    discovery_stage="FETCH_DOCUMENT", fetch_status="fetch_failed", content_hash=html_page_hash, failure=category,
                )
            except Exception:
                pass
            evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                component_id=_text(material.get("id")), selected_identity=_text(documentation.get("mpn") or material.get("exact_part")),
                manufacturer=manufacturer, required_proof_field="official_manufacturer_documentation",
                action_attempted="fetch_known_official_html", provider="manufacturer",
                query=(queries[0] if queries else part_label), candidate_url=manufacturer_product_url, expected_authority="manufacturer",
                HTTP_status_error=http_error, fetch_success=False, document_type="html", parse_success=None,
                document_hash_created=False, retryable=retryable, terminal_failure_reason=category,
                elapsed_ms=(time.monotonic() - html_started) * 1000,
            ))

    # Commercial hardware often publishes the authoritative electrical contract
    # as HTML rather than as a standalone PDF.  If no accepted manufacturer
    # record exists yet, use the official product/manual page as a first-class
    # source.  This also provides a safe fallback when a discovered PDF was a
    # same-manufacturer but wrong-product document.
    if (
        not strict_fetch_only
        and product_page_domain_trusted
        and manufacturer_product_url
        and (
            strict_bind_only
            or targeted_extraction_requested
            or authoritative_cache_revalidation_required
            or not _has_bound_manufacturer_record(evidence, manufacturer_product_url)
        )
        and (
            strict_bind_only
            or targeted_extraction_requested
            or authoritative_cache_revalidation_required
            or not _has_bound_manufacturer_record(evidence)
        )
    ):
        prior_evidence = deepcopy(evidence)
        html_started = time.monotonic()
        html_fetch_success = False
        html_page_hash = ""
        try:
            _check_evidence_deadline(deadline_monotonic, "official product page evidence extraction")
            _emit_evidence_progress(
                progress_callback,
                "manufacturer_product_page",
                f"Extracting official product-page evidence for {part_label}",
                deadline_monotonic=deadline_monotonic,
                part_id=_text(material.get("id")),
            )
            _emit_live_evidence_substage(progress_callback, "start", "official_html_fetch_parse", part_id=_text(material.get("id")), url=manufacturer_product_url, deadline_monotonic=deadline_monotonic)
            pages, page_hash = _official_product_page_evidence_pages_with_deadline(manufacturer_product_url, deadline_monotonic, {**material, "documentation": documentation})
            html_fetch_success = True
            html_page_hash = page_hash
            try:
                get_official_source_candidate_cache().remember(
                    {**material, "documentation": documentation, "manufacturer": manufacturer},
                    source_url=manufacturer_product_url, source_type="html", domain_trusted=bool(product_page_domain_trusted),
                    discovery_stage="FETCH_DOCUMENT", fetch_status="fetched", content_hash=page_hash,
                )
            except Exception:
                pass
            _emit_live_evidence_substage(progress_callback, "done", "official_html_fetch_parse", part_id=_text(material.get("id")), url=manufacturer_product_url, deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-html_started)*1000)
            if pages:
                baseline = _deterministic_evidence(material, pages, page_hash, manufacturer_product_url)
                baseline["extraction_method"] = "official_product_page"
                baseline["source_references"] = [
                    *list(baseline.get("source_references") or []),
                    {"document": "Official product page", "url": manufacturer_product_url, "page": 1, "section": "Product page"},
                ]
                if evidence_scope == "identity_document":
                    refreshed = baseline
                else:
                    try:
                        refreshed = _llm_extract_evidence(
                            material,
                            pages,
                            baseline,
                            progress_callback=progress_callback,
                            deadline_monotonic=deadline_monotonic,
                            evidence_types=(
                            list(targeted_evidence_types)
                            if targeted_evidence_types
                            else (["connector_facts", "rating_facts"] if evidence_scope == "identity_electrical" else None)
                        ),
                        )
                    except Exception as error:
                        warnings.append(f"Official product-page evidence extraction unavailable: {error}")
                        refreshed = baseline
                merged = _merge_implementation_evidence(material, prior_evidence, refreshed)
                promoted, record = _promote_official_evidence_record(
                    material,
                    documentation,
                    merged,
                    pages=pages,
                    source_url=manufacturer_product_url,
                    content_hash=page_hash,
                )
                if record:
                    evidence = promoted
                    promotion_succeeded_this_run = True
                else:
                    evidence = prior_evidence
                    warnings.append("Trusted manufacturer product page did not identify the selected product or an explicitly covering family/variant.")
                identity_match = _document_identity_match(material, documentation, pages)
                failure_category = "" if record else ("IDENTITY_BINDING_FAILED" if identity_match.get("accepted") is not True else "EVIDENCE_RECORD_REJECTED")
                evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                    component_id=_text(material.get("id")), selected_identity=_text(documentation.get("mpn") or material.get("exact_part")),
                    manufacturer=manufacturer, required_proof_field="official_manufacturer_documentation",
                    action_attempted="fetch_parse_bind_promote_official_html", provider="manufacturer",
                    query=(queries[0] if queries else part_label), candidate_url=manufacturer_product_url, expected_authority="manufacturer",
                    fetch_success=True, document_type="html", parse_success=True, document_hash_created=bool(page_hash),
                    extracted_fact_count=count_extracted_facts(merged), identity_binding_result=_text((record or {}).get("identity_binding") or identity_match.get("binding")),
                    EvidenceRecord_created=bool(record), EvidenceRecord_rejection_reason="" if record else _text(identity_match.get("reason") or "EvidenceRecord promotion rejected."),
                    proof_field_promoted=bool(record), retryable=False, terminal_failure_reason=failure_category,
                    elapsed_ms=(time.monotonic() - html_started) * 1000,
                ))
        except Exception as error:
            _emit_live_evidence_substage(progress_callback, "fail", "official_html_fetch_parse", part_id=_text(material.get("id")), url=manufacturer_product_url, deadline_monotonic=deadline_monotonic, elapsed_ms=(time.monotonic()-html_started)*1000, error=error)
            warnings.append(f"Official product page could not be parsed: {error}")
            http_error, retryable, category = error_diagnostic_details(error)
            if html_fetch_success:
                category = "DOCUMENT_PARSE_FAILED"
                retryable = False
            evidence_attempt_diagnostics.append(new_evidence_attempt_diagnostic(
                component_id=_text(material.get("id")), selected_identity=_text(documentation.get("mpn") or material.get("exact_part")),
                manufacturer=manufacturer, required_proof_field="official_manufacturer_documentation",
                action_attempted="fetch_parse_bind_promote_official_html", provider="manufacturer",
                query=(queries[0] if queries else part_label), candidate_url=manufacturer_product_url, expected_authority="manufacturer",
                HTTP_status_error=http_error, fetch_success=html_fetch_success, document_type="html",
                parse_success=False if html_fetch_success else None, document_hash_created=bool(html_page_hash),
                retryable=retryable, terminal_failure_reason=category, elapsed_ms=(time.monotonic() - html_started) * 1000,
            ))
            evidence = prior_evidence

    level = _implementation_class(material)
    has_bound_official_evidence = _has_bound_manufacturer_record(evidence)
    if not datasheet_url and not has_bound_official_evidence:
        unresolved = list(evidence.get("unresolved_fields") or [])
        if "datasheet_url" not in unresolved:
            unresolved.append("datasheet_url")
        evidence["unresolved_fields"] = unresolved

    material["documentation"] = normalize_documentation(documentation, material)
    material["procurement"] = normalize_procurement(procurement, material)
    material["evidence"] = _sanitize_implementation_evidence(material, evidence)
    material["evidence_records"] = deepcopy(material["evidence"].get("evidence_records") or [])
    normalized_identity = deepcopy(dict(material["evidence"].get("normalized_identity") or {}))
    if not normalized_identity:
        normalized_identity = _normalized_selected_identity(material, material["documentation"])
    family_relationship = deepcopy(dict(material["evidence"].get("family_relationship") or {}))
    if family_relationship:
        normalized_identity["product_family"] = _text(family_relationship.get("product_family") or normalized_identity.get("product_family"))
        normalized_identity["family_relationship"] = family_relationship
    material["normalized_identity"] = normalized_identity
    material["product_family"] = _text(normalized_identity.get("product_family") or material.get("product_family"))
    material["orderable_variant"] = _text(normalized_identity.get("orderable_variant") or material.get("orderable_variant"))
    material["package_variant"] = _text(normalized_identity.get("package_variant") or material.get("package_variant"))
    material["family_relationship"] = family_relationship
    resolved_by_pdf = bool(datasheet_url and _has_bound_manufacturer_record(material["evidence"], datasheet_url))
    has_official_page_evidence = bool(
        manufacturer_product_url and _has_bound_manufacturer_record(material["evidence"], manufacturer_product_url)
    )
    terminal_fields = _terminal_contract_fields(level)
    has_official_contract = bool(
        has_bound_official_evidence and any(_list(material["evidence"].get(key)) for key in terminal_fields)
    )
    evidence_record_hash = ""
    for record in _list(material["evidence"].get("evidence_records")):
        if isinstance(record, Mapping) and _text(record.get("authority")).casefold() == "manufacturer":
            evidence_record_hash = _text(record.get("content_hash"))
            if evidence_record_hash:
                break
    try:
        restored_source_state = get_official_source_candidate_cache().apply_to_candidate(material)
        material["official_source_candidates"] = deepcopy(restored_source_state.get("official_source_candidates") or material.get("official_source_candidates") or [])
    except Exception:
        material["official_source_candidates"] = deepcopy(material.get("official_source_candidates") or [])
    material["evidence_attempt_diagnostics"] = evidence_attempt_diagnostics[-64:]
    material["evidence_resolution"] = {
        "status": "resolved" if resolved_by_pdf or has_official_page_evidence or has_bound_official_evidence or has_official_contract else "partial",
        "warnings": warnings,
        "resolved_at": _utc_now(),
        "queries": queries,
        "manufacturer_domain": registry.primary_domain(manufacturer) if manufacturer else "",
        "manufacturer_domain_trusted": domain_trusted,
        "manufacturer_trust_basis": trust_basis,
        "evidence_revision": evidence_record_hash or _text(material["evidence"].get("document_hash")) or (_json_hash({"manufacturer": manufacturer, "product_url": manufacturer_product_url, "evidence": material["evidence"]}) if has_official_contract else ""),
    }
    _emit_evidence_progress(
        progress_callback,
        "part_evidence",
        f"Evidence {'resolved' if material['evidence_resolution']['status'] == 'resolved' else 'partially resolved'} for {part_label}",
        deadline_monotonic=deadline_monotonic,
        status="done",
        part_id=_text(material.get("id")),
    )
    # Persist the complete promoted engineering snapshot separately from the
    # discovery index.  Do not renew a stale cache timestamp merely because a
    # revalidation attempt failed; the old proof remains usable monotonically,
    # but policy will continue asking for revalidation on later runs.
    try:
        if authoritative_cache_hit is None or promotion_succeeded_this_run:
            cached = get_authoritative_evidence_cache().remember_verified(material)
            if cached:
                material["authoritative_evidence_cache"] = {
                    "cache_hit": authoritative_cache_hit is not None,
                    "cache_key": _text(cached.get("cache_key")),
                    "stale": False,
                    "cached_at": _text(cached.get("cached_at")),
                    "revalidate_after": _text(cached.get("revalidate_after")),
                    "document_hashes": deepcopy(_list(cached.get("document_hashes"))),
                }
    except Exception as error:
        warnings.append(f"Authoritative evidence cache persist unavailable: {error}")

    # Successful manufacturer-bound evidence also becomes Maverick-native
    # discovery knowledge.  Unlike the authoritative cache above, this index is
    # discovery-only and never grants electrical proof by itself.
    try:
        get_native_evidence_store().remember_verified(material)
    except Exception:
        pass
    return material



def resolve_terminal_evidence(
    raw_material: Mapping[str, Any],
    *,
    force: bool = False,
    required_fields: Sequence[str] | None = None,
    unresolved_surfaces: Sequence[str] | None = None,
    progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
    deadline_monotonic: float | None = None,
) -> Dict[str, Any]:
    """Target only the physical-terminal contract for an already selected part.

    This path deliberately does not perform distributor candidate search or part
    replacement. Exact implementation selection has already happened upstream;
    terminal hydration only recovers pin/connector/header/pad evidence for that
    selected identity.
    """
    material = deepcopy(dict(raw_material))
    _check_evidence_deadline(deadline_monotonic, "terminal evidence resolution")
    part_label = _text(material.get("exact_part") or material.get("name") or material.get("id"))
    _emit_evidence_progress(progress_callback, "terminal_evidence", f"Resolving external terminal contract for {part_label}", deadline_monotonic=deadline_monotonic, part_id=_text(material.get("id")))
    salvage_legacy_material_evidence(material)
    level = _implementation_class(material)
    allowed_fields = list(_terminal_contract_fields(level))
    requested = [
        _text(item) for item in (required_fields or allowed_fields)
        if _text(item) in allowed_fields
    ] or allowed_fields
    target_hints = [_text(item) for item in (unresolved_surfaces or []) if _text(item)]
    evidence = _sanitize_implementation_evidence(
        material,
        material.get("evidence") if isinstance(material.get("evidence"), Mapping) else {},
    )
    documentation = normalize_documentation(material.get("documentation"), material)
    procurement = normalize_procurement(material.get("procurement"), material)
    warnings: List[str] = []
    attempts: List[Dict[str, Any]] = []
    registry = get_manufacturer_registry()

    if not allowed_fields:
        material["documentation"] = documentation
        material["procurement"] = procurement
        material["evidence"] = evidence
        material["terminal_evidence_resolution"] = {
            "status": "not_applicable",
            "implementation_class": level,
            "required_fields": [],
            "target_hints": target_hints,
            "attempts": [],
            "warnings": [],
        }
        return material

    # Reuse exact manufacturer/document identity first. This is documentation
    # retrieval only; it does not reopen product selection or distributor search.
    if not documentation.get("datasheet_url"):
        try:
            _check_evidence_deadline(deadline_monotonic, "terminal manufacturer documentation lookup")
            official = _manufacturer_documentation_lookup(material, documentation, [], allow_web_override=ELECTRICAL_PART_OFFICIAL_WEB_LOOKUP, deadline_monotonic=deadline_monotonic)
            attempts.append({
                "strategy": "official_manufacturer_documentation",
                "status": "found" if official else "not_found",
            })
            if official:
                if official.get("datasheet_url"):
                    documentation["datasheet_url"] = _text(official.get("datasheet_url"))
                if official.get("manufacturer_product_url"):
                    documentation["manufacturer_product_url"] = _text(official.get("manufacturer_product_url"))
        except Exception as error:
            warnings.append(f"Manufacturer terminal-document lookup unavailable: {error}")
            attempts.append({
                "strategy": "official_manufacturer_documentation",
                "status": "error",
                "error": str(error)[:1000],
            })

    documentation = normalize_documentation(documentation, material)
    datasheet_url = _text(documentation.get("datasheet_url"))
    evidence_type = "pin_facts" if level in {"bare_ic", "discrete_component"} else "connector_facts"
    document_hash = _text(evidence.get("document_hash"))

    if datasheet_url:
        try:
            _check_evidence_deadline(deadline_monotonic, "terminal datasheet download")
            path, document_hash = _download_datasheet_with_deadline(datasheet_url, deadline_monotonic, {**material, "documentation": documentation})
            pages = _extract_pdf_pages(path)
            baseline = _deterministic_evidence(material, pages, document_hash, datasheet_url)
            merged = deepcopy(dict(evidence))
            merged["document_hash"] = document_hash
            merged["implementation_class"] = level

            # Deterministic package-pin parsing is safe for bare devices. Module
            # connector surfaces remain LLM/document-extraction only because a
            # generic table can describe an internal MCU.
            if level in {"bare_ic", "discrete_component"}:
                for field in requested:
                    if isinstance(baseline.get(field), list) and baseline.get(field):
                        merged[field] = deepcopy(baseline.get(field))

            part_revision_key = _fact_cache_identity(material)
            cached = None if force else _load_fact_cache(document_hash, level, evidence_type, part_revision_key)
            task_result: Dict[str, Any] = cached or {}
            focused = [] if cached else _focused_pages(pages, evidence_type)
            if cached:
                attempts.append({
                    "strategy": f"targeted_{evidence_type}",
                    "status": "cache_hit",
                    "page_count": int(cached.get("_page_count") or 0),
                })
            elif focused:
                _check_evidence_deadline(deadline_monotonic, f"targeted {evidence_type} extraction")
                _emit_evidence_progress(progress_callback, "terminal_evidence", f"Extracting targeted terminal evidence for {part_label}", deadline_monotonic=deadline_monotonic, part_id=_text(material.get("id")))
                task_result = _llm_extract_evidence_task(
                    material,
                    focused,
                    baseline,
                    evidence_type,
                    target_hints=target_hints,
                    deadline_monotonic=deadline_monotonic,
                )
                attempts.append({
                    "strategy": f"targeted_{evidence_type}",
                    "status": "extracted" if task_result else "empty",
                    "page_count": len(focused),
                })
                if task_result:
                    _save_fact_cache(
                        document_hash,
                        level,
                        evidence_type,
                        task_result,
                        part_revision_key=part_revision_key,
                        page_count=len(focused),
                    )
            else:
                attempts.append({
                    "strategy": f"targeted_{evidence_type}",
                    "status": "no_relevant_pages",
                    "page_count": 0,
                })

            if task_result:
                _merge_task_result(merged, task_result, evidence_type)
            merged["extracted_at"] = _utc_now()
            merged["extraction_method"] = "targeted_terminal_evidence"
            merged["fact_cache_version"] = EVIDENCE_FACT_CACHE_VERSION
            evidence = _sanitize_implementation_evidence(material, merged)
        except Exception as error:
            warnings.append(f"Targeted terminal evidence extraction unavailable: {error}")
            attempts.append({
                "strategy": f"targeted_{evidence_type}",
                "status": "error",
                "error": str(error)[:1000],
            })
    else:
        attempts.append({
            "strategy": "targeted_terminal_document",
            "status": "no_authoritative_datasheet",
        })

    # Terminal fields are implementation-specific alternatives, not a checklist
    # that requires every possible surface to exist. A board with a documented
    # header does not also need external pads and pigtails. Bare parts are the
    # exception: their authoritative wireable surface is the package pin table.
    if level in {"bare_ic", "discrete_component"}:
        contract_present = bool(_list(evidence.get("package_pins")))
        missing_fields = [] if contract_present else ["package_pins"]
    else:
        contract_present = any(_list(evidence.get(field)) for field in requested)
        missing_fields = [] if contract_present else list(requested)

    unresolved_fields = [
        _text(item) for item in _list(evidence.get("unresolved_fields")) if _text(item)
    ]
    # Clear stale terminal-field gaps as soon as an authoritative surface has
    # been recovered. Catalog completeness still checks unresolved connector
    # parents/interfaces after this extraction step.
    unresolved_fields = [
        item for item in unresolved_fields
        if item not in requested or not contract_present
    ]
    if not contract_present:
        for field in missing_fields:
            if field not in unresolved_fields:
                unresolved_fields.append(field)
    evidence["unresolved_fields"] = unresolved_fields

    manufacturer = _text(documentation.get("manufacturer") or material.get("manufacturer"))
    trusted_url = _text(documentation.get("manufacturer_product_url") or documentation.get("datasheet_url"))
    domain_trusted = bool(manufacturer and trusted_url and registry.is_domain_trusted(manufacturer, trusted_url))
    material["documentation"] = documentation
    material["procurement"] = procurement
    material["evidence"] = _sanitize_implementation_evidence(material, evidence)
    if document_hash:
        material["evidence_revision"] = document_hash
    material["terminal_evidence_resolution"] = {
        "status": "resolved" if not missing_fields else "unresolved",
        "implementation_class": level,
        "required_fields": requested,
        "missing_fields": missing_fields,
        "target_hints": target_hints,
        "attempts": attempts,
        "warnings": warnings,
        "manufacturer_domain_trusted": domain_trusted,
        "evidence_revision": _text(material.get("evidence_revision") or material["evidence"].get("document_hash")),
    }
    _emit_evidence_progress(progress_callback, "terminal_evidence", f"Terminal evidence {'resolved' if not missing_fields else 'still incomplete'} for {part_label}", deadline_monotonic=deadline_monotonic, status="done", part_id=_text(material.get("id")))
    return material


def resolve_material_evidence(
    materials: Any,
    *,
    force: bool = False,
    schematic_state: Any = None,
    source_graph: Any = None,
    cache_namespace: str | None = None,
    allow_official_web_override: bool = False,
    progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
    deadline_monotonic: float | None = None,
    evidence_scope: str = "full",
    targeted_evidence_types: Sequence[str] | None = None,
) -> Dict[str, Any]:
    all_materials = [deepcopy(item) for item in _list(materials)[:MAX_MATERIALS] if isinstance(item, Mapping)]
    relevant_ids = _relevant_material_ids(schematic_state, source_graph)
    eligible_indexes = [
        index for index, item in enumerate(all_materials)
        if _material_is_electrically_relevant(item, relevant_ids)
    ]
    cache_materials = [all_materials[index] for index in eligible_indexes]
    namespace = current_demo_subject() if cache_namespace is None else _text(cache_namespace)
    evidence_scope = _text(evidence_scope).casefold() or "full"
    targeted_key = ",".join(sorted(_text(item) for item in (targeted_evidence_types or []) if _text(item)))
    recovery_mode_key = (
        "authorized_mirror" if any(
            isinstance(item, Mapping) and item.get("proof_task_authorized_mirror_only") is True
            for item in cache_materials
        ) else "alternate_manufacturer" if any(
            isinstance(item, Mapping) and item.get("proof_task_alternate_manufacturer_only") is True
            for item in cache_materials
        ) else "standard"
    )
    cache_key = _resolution_cache_key(
        cache_materials, f"{namespace}:{evidence_scope}:{targeted_key}:{recovery_mode_key}"
    )
    if not force:
        cached = _load_cached_result(cache_key)
        if cached:
            cached = deepcopy(cached)
            cached["cache_hit"] = True
            return cached

    resolved_by_index: Dict[int, Dict[str, Any]] = {}
    for index in eligible_indexes:
        _check_evidence_deadline(deadline_monotonic, "material evidence batch")
        resolved_by_index[index] = _resolve_single_material(
            all_materials[index],
            allow_official_web_override=allow_official_web_override,
            progress_callback=progress_callback,
            deadline_monotonic=deadline_monotonic,
            evidence_scope=evidence_scope,
            targeted_evidence_types=targeted_evidence_types,
            force_revalidation=force,
        )
    resolved: List[Dict[str, Any]] = []
    for index, item in enumerate(all_materials):
        if index in resolved_by_index:
            resolved.append(resolved_by_index[index])
        else:
            skipped = deepcopy(item)
            skipped["evidence_resolution"] = {
                "status": "skipped_non_electrical",
                "warnings": [],
                "resolved_at": _utc_now(),
            }
            resolved.append(skipped)

    eligible = [resolved[index] for index in eligible_indexes]
    counts = {
        "materials": len(resolved),
        "eligible_materials": len(eligible),
        "skipped_non_electrical": len(resolved) - len(eligible),
        "datasheets": sum(1 for item in eligible if item.get("documentation", {}).get("datasheet_url")),
        "parsed_datasheets": sum(1 for item in eligible if item.get("evidence", {}).get("document_hash")),
        "unresolved": sum(1 for item in eligible if item.get("evidence", {}).get("unresolved_fields")),
    }
    result = {
        "status": "complete",
        "cache_key": cache_key,
        "cache_hit": False,
        "resolved_at": _utc_now(),
        "counts": counts,
        "materials": resolved,
    }
    _save_cached_result(cache_key, result)
    return result

def lookup_part_candidates(
    query: str,
    *,
    deadline_monotonic: float | None = None,
    cancellation_check: Callable[[], bool] | None = None,
) -> List[Dict[str, Any]]:
    """Return native learned identities first, then live distributor discovery.

    Neither the native cache nor distributor metadata is electrical authority. A
    selected candidate still has to pass official manufacturer evidence binding.
    """
    query = _text(query)
    if not query:
        return []
    candidates: List[Dict[str, Any]] = []
    try:
        store = get_native_evidence_store()
        for record in store.lookup(query, limit=5):
            candidates.append(store.candidate(record))
    except Exception:
        pass
    for resolver in (_digikey_lookup, _mouser_lookup):
        if callable(cancellation_check) and cancellation_check():
            raise TimeoutError("Distributor candidate lookup cancelled.")
        _deadline_timeout(HTTP_TIMEOUT_SECONDS, deadline_monotonic)
        try:
            result = resolver(query, deadline_monotonic=deadline_monotonic)
        except Exception:
            result = None
        if not isinstance(result, Mapping):
            continue
        item = deepcopy(dict(result))
        item["source_kind"] = "distributor"
        item["source_provider"] = _text(item.get("provider"))
        item["source_authority_verified"] = True
        item = get_manufacturer_registry().annotate_candidate(item)
        candidates.append(item)
        try:
            get_native_evidence_store().remember_discovery(item)
        except Exception:
            pass
    unique: List[Dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for candidate in candidates:
        identity = _text(candidate.get("mpn") or candidate.get("product_code") or candidate.get("exact_part"))
        key = (_text(candidate.get("manufacturer")).casefold(), identity.casefold())
        if not all(key) or key in seen:
            continue
        seen.add(key)
        unique.append(candidate)
    return unique


def resolve_part_evidence(
    material: Mapping[str, Any],
    *,
    force: bool = False,
    progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
    deadline_monotonic: float | None = None,
    evidence_scope: str = "full",
    targeted_evidence_types: Sequence[str] | None = None,
) -> Dict[str, Any]:
    """Resolve one exact part using the existing documentation/evidence stack.

    Electrical realization calls this before pin allocation. The function uses
    the same DigiKey/Mouser/manufacturer/PDF machinery as schematic review and
    returns only normalized metadata; it does not synthesize schematic wiring.
    """
    result = resolve_material_evidence(
        [deepcopy(dict(material))],
        force=force,
        cache_namespace="electrical_part_resolution",
        allow_official_web_override=ELECTRICAL_PART_OFFICIAL_WEB_LOOKUP,
        progress_callback=progress_callback,
        deadline_monotonic=deadline_monotonic,
        evidence_scope=evidence_scope,
        targeted_evidence_types=targeted_evidence_types,
    )
    materials = result.get("materials") if isinstance(result, Mapping) else []
    return deepcopy(materials[0]) if isinstance(materials, list) and materials and isinstance(materials[0], Mapping) else deepcopy(dict(material))


def _job_snapshot(job: Mapping[str, Any]) -> Dict[str, Any]:
    private_keys = {"future", "demo_subject", "active_cache_key", "error_detail"}
    snapshot = {key: deepcopy(value) for key, value in job.items() if key not in private_keys}
    if snapshot.get("status") == "failed":
        snapshot["error"] = "Evidence resolution failed. Retry or upload the relevant datasheet directly."
    return snapshot


def _job_visible_to_current_demo(job: Mapping[str, Any] | None) -> bool:
    if not isinstance(job, Mapping):
        return False
    owner = _text(job.get("demo_subject"))
    subject = current_demo_subject()
    if subject:
        return bool(owner) and owner == subject
    return not owner


def _prune_jobs() -> None:
    if len(_JOBS) <= 128:
        return
    completed = sorted(
        ((job_id, job) for job_id, job in _JOBS.items() if job.get("status") in {"complete", "failed"}),
        key=lambda pair: pair[1].get("finished_at_epoch", 0),
    )
    for job_id, _ in completed[: max(0, len(_JOBS) - 96)]:
        _JOBS.pop(job_id, None)


def _run_job(
    job_id: str,
    materials: List[Mapping[str, Any]],
    force: bool,
    schematic_state: Any,
    source_graph: Any,
    cache_namespace: str,
) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job:
            job["status"] = "running"
            job["started_at"] = _utc_now()
    try:
        result = resolve_material_evidence(
            materials,
            force=force,
            schematic_state=schematic_state,
            source_graph=source_graph,
            cache_namespace=cache_namespace,
        )
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job:
                job.update({"status": "complete", "result": result, "finished_at": _utc_now(), "finished_at_epoch": time.time()})
                _ACTIVE_JOB_BY_CACHE.pop(_text(job.get("active_cache_key") or job.get("cache_key")), None)
    except Exception as error:
        log_backend_exception("Schematic evidence background resolution", error)
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job:
                job.update({
                    "status": "failed",
                    "error": "Evidence resolution failed.",
                    "error_detail": type(error).__name__,
                    "finished_at": _utc_now(),
                    "finished_at_epoch": time.time(),
                })
                _ACTIVE_JOB_BY_CACHE.pop(_text(job.get("active_cache_key") or job.get("cache_key")), None)


def start_evidence_job(
    materials: Any,
    *,
    force: bool = False,
    schematic_state: Any = None,
    source_graph: Any = None,
) -> Dict[str, Any]:
    safe_materials = [deepcopy(item) for item in _list(materials)[:MAX_MATERIALS] if isinstance(item, Mapping)]
    relevant_ids = _relevant_material_ids(schematic_state, source_graph)
    cache_materials = [item for item in safe_materials if _material_is_electrically_relevant(item, relevant_ids)]
    demo_subject = current_demo_subject()
    cache_key = _resolution_cache_key(cache_materials, demo_subject)
    cached = None if force else _load_cached_result(cache_key)
    active_cache_key = f"{demo_subject}:{cache_key}" if demo_subject else cache_key
    with _JOBS_LOCK:
        _prune_jobs()
        active_id = _ACTIVE_JOB_BY_CACHE.get(active_cache_key)
        active_job = _JOBS.get(active_id) if active_id else None
        if active_job and _job_visible_to_current_demo(active_job) and active_job.get("status") in {"queued", "running"}:
            snapshot = _job_snapshot(active_job)
            snapshot["deduplicated"] = True
            return snapshot

        job_id = f"evidence_{cache_key[:16]}_{uuid.uuid4().hex[:12]}"
        job = {
            "job_id": job_id,
            "status": "complete" if cached else "queued",
            "cache_key": cache_key,
            "active_cache_key": active_cache_key,
            "demo_subject": demo_subject,
            "created_at": _utc_now(),
            "result": cached,
            "deduplicated": False,
        }
        _JOBS[job_id] = job
        if not cached:
            _ACTIVE_JOB_BY_CACHE[active_cache_key] = job_id
            job["future"] = _EXECUTOR.submit(
                _run_job, job_id, safe_materials, force, deepcopy(schematic_state), deepcopy(source_graph), demo_subject
            )
        return _job_snapshot(job)

def _contains_geometry(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if str(key) in GEOMETRY_KEYS:
                return True
            if _contains_geometry(nested):
                return True
    elif isinstance(value, list):
        return any(_contains_geometry(item) for item in value)
    return False


def _schematic_index(state: Mapping[str, Any]) -> Dict[str, Any]:
    parts = [part for part in _list(state.get("schematicParts")) if isinstance(part, Mapping) and not part.get("visualOnly")]
    part_ids = {_text(part.get("id")) for part in parts if _text(part.get("id"))}
    pin_ids = set()
    for part in parts:
        part_id = _text(part.get("id"))
        for index, pin in enumerate(_list(part.get("pins"))):
            pin = pin if isinstance(pin, Mapping) else {"number": index + 1}
            number = _text(pin.get("number")) or str(index + 1)
            pin_ids.add(f"{part_id}-pin-{number}")
    traces = [trace for trace in _list(state.get("traces")) if isinstance(trace, Mapping)]
    net_ids = {_text(trace.get("netId")) for trace in traces if _text(trace.get("netId"))}
    trace_refs = []
    for index, trace in enumerate(traces):
        trace_refs.append({
            "index": index,
            "netId": _text(trace.get("netId")),
            "sourceArchitectureEdgeId": _text(trace.get("sourceArchitectureEdgeId")),
        })
    return {
        "part_ids": part_ids,
        "pin_ids": pin_ids,
        "net_ids": net_ids,
        "trace_refs": trace_refs,
        "parts": parts,
        "traces": traces,
    }


def normalize_issue_code(value: Any) -> str:
    token = re.sub(r"[^A-Z0-9]+", "_", _text(value).upper()).strip("_")
    return token or "REVIEW"


def sanitize_semantic_patch(raw_patch: Any, schematic_state: Mapping[str, Any]) -> Dict[str, Any]:
    patch = raw_patch if isinstance(raw_patch, Mapping) else {}
    if _contains_geometry(patch):
        return {
            "pin_patches": [],
            "support_requirements": [],
            "resolution_actions": [],
            "proposed_changes": [],
            "verification_issues": [{
                "code": "EVIDENCE.GEOMETRY_PATCH_REJECTED",
                "severity": "verification",
                "message": "The semantic reviewer attempted to control schematic geometry, so its patch was rejected.",
                "subjectId": "schematic",
                "subjectType": "schematic",
            }],
            "rejected": True,
            "rejection_reason": "geometry_fields",
        }
    index = _schematic_index(schematic_state)
    pin_patches = []
    for item in _list(patch.get("pin_patches")):
        if not isinstance(item, Mapping):
            continue
        part_id = _text(item.get("partId") or item.get("part_id"))
        pin_id = _text(item.get("pinId") or item.get("pin_id"))
        if part_id not in index["part_ids"] or pin_id not in index["pin_ids"] or not pin_id.startswith(f"{part_id}-pin-"):
            continue
        clean = {"partId": part_id, "pinId": pin_id}
        for key in ("label", "function", "electrical_type", "datasheet_pin_number", "datasheet_pin_name", "mapping_status", "evidence_reference", "physical_terminal_id", "canonical_pin_id", "equivalent_pin_ids"):
            value = item.get(key)
            if value not in (None, "", [], {}):
                clean[key] = deepcopy(value)
        pin_patches.append(clean)

    support_requirements = []
    for item in _list(patch.get("support_requirements")):
        if not isinstance(item, Mapping):
            continue
        kind = _text(item.get("kind")).lower()
        target_part = _text(item.get("targetPartId") or item.get("target_part_id"))
        if kind not in {"decoupling", "pullup"} or target_part not in index["part_ids"]:
            continue
        clean = deepcopy(dict(item))
        clean["kind"] = kind
        clean["targetPartId"] = target_part
        clean["id"] = _text(item.get("id")) or f"EVIDENCE.{kind.upper()}:{target_part}:{len(support_requirements) + 1}"
        required_pin_fields = (
            ("positivePinId", "returnPinId", "positiveNetId", "returnNetId")
            if kind == "decoupling"
            else ("signalPinId", "supplyPinId", "signalNetId", "supplyNetId")
        )
        valid = True
        for field in required_pin_fields:
            value = _text(clean.get(field))
            if field.endswith("PinId") and value not in index["pin_ids"]:
                valid = False
            if field.endswith("NetId") and value not in index["net_ids"]:
                valid = False
        if valid:
            support_requirements.append(clean)

    resolution_actions = []
    for number, item in enumerate(_list(patch.get("resolution_actions")), start=1):
        if not isinstance(item, Mapping):
            continue
        action_type = _text(item.get("type") or item.get("action")).lower()
        clean = {"id": _text(item.get("id")) or f"EVIDENCE.ACTION:{number}", "type": action_type}
        if action_type == "connect_pins":
            from_pin = _text(item.get("fromPinId") or item.get("from_pin_id"))
            to_pin = _text(item.get("toPinId") or item.get("to_pin_id"))
            if from_pin not in index["pin_ids"] or to_pin not in index["pin_ids"] or from_pin == to_pin:
                continue
            clean.update({
                "fromPinId": from_pin,
                "toPinId": to_pin,
                "netId": _text(item.get("netId") or item.get("net_id")),
                "netClass": normalize_issue_code(item.get("netClass") or item.get("net_class") or "SIGNAL"),
                "label": _text(item.get("label") or "Evidence-backed connection"),
                "reason": _text(item.get("reason")),
            })
            resolution_actions.append(clean)
            continue
        if action_type in {"set_trace_properties", "mark_nonconductive"}:
            net_id = _text(item.get("netId") or item.get("net_id"))
            source_edge_id = _text(item.get("sourceArchitectureEdgeId") or item.get("source_architecture_edge_id"))
            trace_index = item.get("traceIndex") if isinstance(item.get("traceIndex"), int) else item.get("trace_index")
            trace_index = trace_index if isinstance(trace_index, int) else None
            has_selector = bool(net_id or source_edge_id or trace_index is not None)
            matches = [ref for ref in index["trace_refs"] if (
                has_selector
                and (not net_id or ref["netId"] == net_id)
                and (not source_edge_id or ref["sourceArchitectureEdgeId"] == source_edge_id)
                and (trace_index is None or ref["index"] == trace_index)
            )]
            if not matches:
                continue
            clean.update({
                "netId": net_id,
                "sourceArchitectureEdgeId": source_edge_id,
                "traceIndex": trace_index,
                "label": _text(item.get("label")),
                "netClass": normalize_issue_code(item.get("netClass") or item.get("net_class")) if _text(item.get("netClass") or item.get("net_class")) else "",
                "nonConductiveRelationship": True if action_type == "mark_nonconductive" else bool(item.get("nonConductiveRelationship") or item.get("non_conductive_relationship")),
                "reason": _text(item.get("reason")),
            })
            resolution_actions.append(clean)

    proposed_changes = []
    for item in _list(patch.get("proposed_changes")):
        if isinstance(item, Mapping):
            title = _text(item.get("title") or item.get("summary") or item.get("message"))
            detail = _text(item.get("detail") or item.get("description") or item.get("reason"))
            if title:
                proposed_changes.append({"title": title, "detail": detail})
        else:
            title = _text(item)
            if title:
                proposed_changes.append({"title": title, "detail": ""})

    verification_issues = []
    severity_aliases = {
        "structural_blocker": "structural_blockers", "structural_blockers": "structural_blockers",
        "blocking": "structural_blockers", "blocker": "structural_blockers",
        "error": "verification", "warning": "verification", "verification": "verification",
        "advisory": "advisory", "info": "information", "information": "information",
    }
    for number, item in enumerate(_list(patch.get("verification_issues")), start=1):
        if isinstance(item, str):
            item = {"message": item}
        if not isinstance(item, Mapping):
            continue
        message = _text(item.get("message") or item.get("issue") or item.get("detail") or item.get("description"))
        if not message:
            continue
        severity = severity_aliases.get(_text(item.get("severity") or "verification").lower(), "verification")
        issue_type = _text(item.get("type") or item.get("category"))
        code = _text(item.get("code")) or (f"EVIDENCE.{normalize_issue_code(issue_type)}" if issue_type else "EVIDENCE.REVIEW")
        evidence_payload = item.get("evidence") if isinstance(item.get("evidence"), Mapping) else {}
        for key in ("pins", "nets", "net_id", "netId", "net_ids", "netIds", "parts", "part_id", "partId"):
            if item.get(key) not in (None, "", [], {}):
                evidence_payload = {**evidence_payload, key: deepcopy(item.get(key))}
        verification_issues.append({
            "id": _text(item.get("id")) or f"EVIDENCE.REVIEW:{number}",
            "code": code,
            "severity": severity,
            "message": message,
            "subjectId": _text(item.get("subjectId") or item.get("subject_id") or item.get("partId") or item.get("part_id") or item.get("netId") or item.get("net_id") or "schematic"),
            "subjectType": _text(item.get("subjectType") or item.get("subject_type") or ("component" if item.get("partId") or item.get("part_id") else "net" if item.get("netId") or item.get("net_id") else "schematic")),
            "evidence": evidence_payload,
        })
    return {
        "pin_patches": pin_patches,
        "support_requirements": support_requirements,
        "resolution_actions": resolution_actions,
        "proposed_changes": proposed_changes,
        "verification_issues": verification_issues,
        "rejected": False,
    }


def _compact_schematic(state: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "parts": [
            {
                "id": part.get("id"), "label": part.get("label") or part.get("name"),
                "type": part.get("type"), "architectureNodeId": part.get("architectureNodeId"),
                "pins": part.get("pins") or [],
            }
            for part in _list(state.get("schematicParts"))
            if isinstance(part, Mapping) and not part.get("visualOnly")
        ],
        "nets": [
            {
                "netId": trace.get("netId"), "netClass": trace.get("netClass"),
                "label": trace.get("label"),
                "pinIds": [_text(point.get("pinId")) for point in _list(trace.get("points")) if isinstance(point, Mapping) and _text(point.get("pinId"))],
            }
            for trace in _list(state.get("traces"))
            if isinstance(trace, Mapping)
            and not trace.get("visualOnly")
            and not trace.get("nonConductiveRelationship")
            and not trace.get("nonConductive")
        ],
        "relationships": [
            {
                "netId": trace.get("netId"), "netClass": trace.get("netClass"),
                "label": trace.get("label"), "kind": trace.get("kind") or trace.get("wireKind"),
                "pinIds": [_text(point.get("pinId")) for point in _list(trace.get("points")) if isinstance(point, Mapping) and _text(point.get("pinId"))],
            }
            for trace in _list(state.get("traces"))
            if isinstance(trace, Mapping)
            and not trace.get("visualOnly")
            and (trace.get("nonConductiveRelationship") or trace.get("nonConductive"))
        ],
    }


def _compact_validation_summary(value: Any) -> Dict[str, Any]:
    summary = value if isinstance(value, Mapping) else {}
    issues = []
    for item in _list(summary.get("issues"))[:48]:
        if not isinstance(item, Mapping):
            continue
        issues.append({
            "id": item.get("id"),
            "code": item.get("code"),
            "severity": item.get("severity"),
            "subjectId": item.get("subjectId") or item.get("subject_id"),
            "subjectType": item.get("subjectType") or item.get("subject_type"),
            "message": item.get("message"),
            "focus": item.get("focus") or {},
            "evidence": item.get("evidence") or {},
        })
    return {
        "status": summary.get("status"),
        "counts": summary.get("counts") or {},
        "issues": issues,
    }


def _review_prompt_payload(
    schematic_state: Mapping[str, Any],
    materials: Sequence[Mapping[str, Any]],
    validation_summary: Any = None,
    *,
    instruction: str = "",
    conversation: Any = None,
    selected_issue: Any = None,
    attachments: Any = None,
) -> Dict[str, Any]:
    history = []
    for item in _list(conversation)[-12:]:
        if not isinstance(item, Mapping):
            continue
        role = _text(item.get("role")).lower()
        content = _text(item.get("content"))
        if role in {"user", "assistant"} and content:
            history.append({"role": role, "content": content[:6000]})
    return {
        "instruction": _text(instruction),
        "selected_issue": selected_issue if isinstance(selected_issue, Mapping) else None,
        "conversation": history,
        "schematic": _compact_schematic(schematic_state),
        "validation": _compact_validation_summary(validation_summary),
        "uploaded_documents": {
            "evidence_records": attachment_evidence_records(attachments),
            "document_context": attachment_context(attachments, max_chars=36000),
        },
        "materials": [
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "exact_part": item.get("exact_part"),
                "documentation": item.get("documentation") or {},
                "evidence": item.get("evidence") or {},
            }
            for item in materials
        ],
    }


def _trace_points(trace: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    points = trace.get("points")
    if isinstance(points, list):
        return [item for item in points if isinstance(item, Mapping)]
    return []


def _part_pin_records(part: Mapping[str, Any]) -> List[Dict[str, str]]:
    part_id = _text(part.get("id"))
    output = []
    for index, pin in enumerate(_list(part.get("pins"))):
        pin = pin if isinstance(pin, Mapping) else {"number": index + 1, "label": pin}
        number = _text(pin.get("number")) or str(index + 1)
        output.append({
            "id": f"{part_id}-pin-{number}",
            "number": number,
            "label": _text(pin.get("label") or pin.get("name") or pin.get("function") or number),
        })
    return output


def _find_issue_part(state: Mapping[str, Any], selected_issue: Mapping[str, Any]) -> Mapping[str, Any] | None:
    subject = _text(
        selected_issue.get("subjectId") or selected_issue.get("subject_id")
        or selected_issue.get("partId") or selected_issue.get("part_id")
    ).lower()
    if not subject:
        return None
    candidates = [part for part in _list(state.get("schematicParts")) if isinstance(part, Mapping) and not part.get("visualOnly")]
    exact = [part for part in candidates if subject in {
        _text(part.get("id")).lower(),
        _text(part.get("label") or part.get("name")).lower(),
        _text(part.get("architectureNodeId")).lower(),
    }]
    if len(exact) == 1:
        return exact[0]
    fuzzy = [part for part in candidates if subject and (
        subject in _text(part.get("label") or part.get("name")).lower()
        or _text(part.get("label") or part.get("name")).lower() in subject
    )]
    return fuzzy[0] if len(fuzzy) == 1 else None


def _existing_connected_pin_ids(state: Mapping[str, Any]) -> set[str]:
    return {
        _text(point.get("pinId"))
        for trace in _list(state.get("traces")) if isinstance(trace, Mapping)
        for point in _trace_points(trace)
        if _text(point.get("pinId"))
    }


def _rail_candidate(
    state: Mapping[str, Any],
    *,
    target_part_id: str,
    kind: str,
    preferred_voltage: str = "",
) -> Dict[str, str] | None:
    ranked = []
    for trace in _list(state.get("traces")):
        if not isinstance(trace, Mapping):
            continue
        points = _trace_points(trace)
        source_pin = next((_text(point.get("pinId")) for point in points if _text(point.get("pinId")) and not _text(point.get("pinId")).startswith(f"{target_part_id}-pin-")), "")
        if not source_pin:
            continue
        net_class = _text(trace.get("netClass") or trace.get("net_class")).upper()
        label = _text(trace.get("label") or trace.get("netId") or trace.get("net_id"))
        combined = f"{net_class} {label}".upper()
        if kind == "return":
            if not re.search(r"\b(GND|GROUND|RETURN|0V|COMMON)\b", combined):
                continue
            score = 100
        else:
            if net_class not in {"POWER", "REGULATED_POWER", "BATTERY"} and not re.search(r"\b(?:3V3|5V|12V|24V|VCC|VBUS|POWER|BAT)\b", combined):
                continue
            score = 60 + (35 if preferred_voltage and preferred_voltage.upper() in combined else 0)
            if net_class == "REGULATED_POWER":
                score += 8
        ranked.append((score, {
            "fromPinId": source_pin,
            "netId": _text(trace.get("netId") or trace.get("net_id")) or f"evidence_{kind}_rail",
            "netClass": net_class or ("GND" if kind == "return" else "POWER"),
            "label": label or ("GND_COMMON" if kind == "return" else "POWER_RAIL"),
        }))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return ranked[0][1] if ranked else None


def deterministic_selected_issue_patch(
    schematic_state: Mapping[str, Any],
    selected_issue: Any,
) -> Dict[str, Any]:
    """Produce a bounded typed fallback for common connectivity blockers.

    The LLM remains responsible for explaining and reasoning.  This deterministic
    fallback guarantees that a repairable selected blocker consistently receives
    an approval card when the current schematic already contains the necessary
    target pin and rail.  It never creates pins, nets, or components.
    """
    issue = selected_issue if isinstance(selected_issue, Mapping) else {}
    code = _text(issue.get("code") or issue.get("rule_id") or issue.get("id")).upper()
    if not any(token in code for token in (
        "POWER_INPUT_UNCONNECTED", "RETURN_INPUT_UNCONNECTED", "MISSING_POSITIVE",
        "MISSING_RETURN", "POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN",
    )):
        return {"resolution_actions": [], "proposed_changes": [], "verification_issues": []}
    part = _find_issue_part(schematic_state, issue)
    if not part:
        return {"resolution_actions": [], "proposed_changes": [], "verification_issues": []}
    part_id = _text(part.get("id"))
    connected = _existing_connected_pin_ids(schematic_state)
    pins = _part_pin_records(part)
    actions = []
    proposed = []
    label_text = " ".join(pin["label"] for pin in pins).upper()
    preferred_voltage = "5V" if "5V" in label_text or "VBUS" in label_text else "3V3" if "3V3" in label_text or "3.3V" in label_text else ""

    def add(kind: str, regex: str) -> None:
        target = next((pin for pin in pins if re.search(regex, pin["label"], flags=re.IGNORECASE) and pin["id"] not in connected), None)
        if not target:
            return
        rail = _rail_candidate(schematic_state, target_part_id=part_id, kind=kind, preferred_voltage=preferred_voltage)
        if not rail:
            return
        actions.append({
            "id": f"EVIDENCE.CONNECT_{kind.upper()}:{part_id}:{target['number']}",
            "type": "connect_pins",
            "fromPinId": rail["fromPinId"],
            "toPinId": target["id"],
            "netId": rail["netId"],
            "netClass": rail["netClass"],
            "label": rail["label"],
            "reason": f"Connect {part.get('label') or part_id} {target['label']} to the existing {rail['label']} net.",
        })
        proposed.append({
            "title": f"Connect {part.get('label') or part_id} {kind}",
            "detail": f"Join {target['label']} to the existing {rail['label']} net, then rerun deterministic validation.",
        })

    positive_requested = "RETURN" not in code or "POSITIVE" in code or "POWER_INPUT" in code
    return_requested = "POSITIVE" not in code or "RETURN" in code or "POWER_INPUT" in code
    if positive_requested:
        add("supply", r"(?:VBUS|VCC|VIN\+?|VOUT\+|BAT\+|(?:^|\b)(?:3\.3|3V3|5|12|24)V(?:\b|$)|POWER)")
    if return_requested:
        add("return", r"(?:GND|GROUND|0V|VIN-|VOUT-|BAT-|B-)")
    verification = []
    if actions and preferred_voltage:
        verification.append({
            "code": "EVIDENCE.SUPPLY_RATING_REQUIRES_CONFIRMATION",
            "severity": "verification",
            "message": f"Confirm the selected device and connector are intended for the existing {preferred_voltage} rail before applying the repair.",
            "subjectId": part_id,
            "subjectType": "component",
        })
    return {"resolution_actions": actions, "proposed_changes": proposed, "verification_issues": verification}


_REVIEW_SYSTEM_PROMPT = (
    "You are Maverick's integrated schematic verification engineer. Review electrical semantics against supplied "
    "datasheet evidence and the deterministic validator findings. Explain what you found in a direct conversational "
    "answer, and attempt a safe repair for every selected or blocking issue. Never draw, route, place, move, resize, "
    "or directly edit geometry. Return one JSON object with exactly these top-level keys: message, proposed_changes, "
    "pin_patches, support_requirements, resolution_actions, verification_issues. proposed_changes is a concise array "
    "of {title, detail} objects describing edits that require user approval. Pin patches may annotate existing pins but "
    "must not renumber them. support_requirements may only be decoupling or pullup and must reference existing part, "
    "pin, and net IDs. resolution_actions may only use: connect_pins, set_trace_properties, or mark_nonconductive. "
    "connect_pins references existing fromPinId and toPinId and supplies netId, netClass, label, and reason; routing is "
    "performed later by deterministic code. set_trace_properties or mark_nonconductive identifies an existing trace by "
    "netId, sourceArchitectureEdgeId, or traceIndex. Do not invent evidence. If an issue cannot be safely auto-solved, "
    "say why and keep it in verification_issues. Each verification issue uses code, severity, message, subjectId, "
    "subjectType, and evidence. Allowed severities: structural_blockers, verification, advisory, information."
)


def _run_semantic_review(
    schematic_state: Any,
    materials: Any,
    validation_summary: Any = None,
    *,
    instruction: str = "",
    conversation: Any = None,
    selected_issue: Any = None,
    attachments: Any = None,
    purpose: str = "schematic_evidence_review",
) -> Dict[str, Any]:
    state = schematic_state if isinstance(schematic_state, Mapping) else {}
    safe_materials = [item for item in _list(materials) if isinstance(item, Mapping)]
    prompt = _review_prompt_payload(
        state,
        safe_materials,
        validation_summary,
        instruction=instruction,
        conversation=conversation,
        selected_issue=selected_issue,
        attachments=attachments,
    )
    try:
        raw = call_llm_json(
            system_prompt=_REVIEW_SYSTEM_PROMPT,
            user_prompt=json.dumps(prompt, ensure_ascii=False),
            temperature=0.0,
            max_tokens=6500,
            purpose=purpose,
        )
        if isinstance(raw, str):
            raw = parse_json_from_llm(raw)
        raw_mapping = raw if isinstance(raw, Mapping) else {}
        sanitized = sanitize_semantic_patch(raw_mapping, state)
        fallback = deterministic_selected_issue_patch(state, selected_issue)
        existing_actions = {_text(item.get("id")) for item in _list(sanitized.get("resolution_actions")) if isinstance(item, Mapping)}
        for action in _list(fallback.get("resolution_actions")):
            if isinstance(action, Mapping) and _text(action.get("id")) not in existing_actions:
                sanitized.setdefault("resolution_actions", []).append(action)
        if fallback.get("proposed_changes"):
            sanitized.setdefault("proposed_changes", []).extend(_list(fallback.get("proposed_changes")))
        if fallback.get("verification_issues"):
            sanitized.setdefault("verification_issues", []).extend(_list(fallback.get("verification_issues")))
        assistant_message = _text(
            raw_mapping.get("message")
            or raw_mapping.get("assistant_message")
            or raw_mapping.get("summary")
        )
        if not assistant_message:
            assistant_message = "I completed the schematic review and prepared the safe changes shown below."
        if fallback.get("resolution_actions") and "proposal" not in assistant_message.lower() and "approval" not in assistant_message.lower():
            assistant_message += " I also prepared a bounded typed connectivity repair from the existing pins and nets for your approval."
    except Exception as error:
        assistant_message = f"I could not complete the semantic datasheet review: {error}"
        sanitized = sanitize_semantic_patch({
            "verification_issues": [{
                "code": "EVIDENCE.REVIEW_UNAVAILABLE",
                "severity": "verification",
                "message": f"The semantic datasheet review was unavailable: {error}",
                "subjectId": "schematic",
                "subjectType": "schematic",
            }]
        }, state)
    return {
        "status": "complete",
        "reviewed_at": _utc_now(),
        "message": assistant_message,
        "patch": sanitized,
    }


def semantic_schematic_review(
    schematic_state: Any,
    materials: Any,
    validation_summary: Any = None,
    instruction: str = "",
    attachments: Any = None,
) -> Dict[str, Any]:
    return _run_semantic_review(
        schematic_state,
        materials,
        validation_summary,
        instruction=instruction or "Verify the complete schematic, explain every important finding, and propose safe repairs.",
        attachments=attachments,
        purpose="schematic_evidence_review",
    )


def semantic_schematic_chat(
    schematic_state: Any,
    materials: Any,
    validation_summary: Any,
    conversation: Any,
    instruction: str,
    selected_issue: Any = None,
    attachments: Any = None,
) -> Dict[str, Any]:
    return _run_semantic_review(
        schematic_state,
        materials,
        validation_summary,
        instruction=instruction,
        conversation=conversation,
        selected_issue=selected_issue,
        attachments=attachments,
        purpose="schematic_evidence_chat",
    )


@schematic_evidence_bp.route("/schematic/evidence/jobs", methods=["POST"])
def create_evidence_job():
    try:
        body = request.get_json(silent=True) or {}
        mode = _text(body.get("mode") or configured_mode()).lower()
        mode = mode if mode in VALID_MODES else configured_mode()
        if configured_mode() == "off" or mode == "off":
            return jsonify({"status": "disabled", "mode": "off", "materials": body.get("materials") or []})
        materials = body.get("materials") or []
        force = bool(body.get("force"))
        schematic_state = body.get("schematic_state") or body.get("schematicState") or {}
        source_graph = body.get("source_graph") or body.get("sourceGraph") or {}
        if mode == "blocking":
            return jsonify(resolve_material_evidence(materials, force=force, schematic_state=schematic_state, source_graph=source_graph))
        return jsonify(start_evidence_job(materials, force=force, schematic_state=schematic_state, source_graph=source_graph)), 202
    except Exception as error:
        log_backend_exception("Create schematic evidence job", error)
        return jsonify(frontend_safe_error("Could not start evidence resolution.", "schematic_evidence_job_failed")), 500


@schematic_evidence_bp.route("/schematic/evidence/jobs/<safeid:job_id>", methods=["GET"])
def read_evidence_job(job_id: str):
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not _job_visible_to_current_demo(job):
            return jsonify({"error": "Evidence job not found.", "code": "schematic_evidence_job_not_found"}), 404
        return jsonify(_job_snapshot(job))


@schematic_evidence_bp.route("/schematic/evidence/review", methods=["POST"])
def review_schematic_evidence():
    try:
        return jsonify(_review_payload(request.get_json(silent=True) or {}))
    except Exception as error:
        log_backend_exception("Review schematic evidence", error)
        return jsonify(frontend_safe_error("Could not complete the evidence-backed schematic review.", "schematic_evidence_review_failed")), 500


@schematic_evidence_bp.route("/schematic/evidence/review/stream", methods=["POST"])
def review_schematic_evidence_stream():
    body = request.get_json(silent=True) or {}
    started_at = time.monotonic()

    @stream_with_context
    def generate():
        sequence = 0

        def progress_packet(message: str, status: str = "active") -> str:
            nonlocal sequence
            sequence += 1
            return _stream_packet({
                "type": "progress",
                "event": {
                    "id": f"schematic_evidence_review_{sequence}",
                    "message": message,
                    "elapsed": max(0, int(time.monotonic() - started_at)),
                    "status": status,
                    "type": "stage",
                },
            })

        try:
            yield progress_packet("Validating the current schematic and review request")
            if configured_mode() == "off":
                yield _stream_packet({
                    "type": "final",
                    "data": {"status": "disabled", "mode": "off", "patch": {"pin_patches": [], "support_requirements": [], "verification_issues": []}},
                })
                return

            materials = body.get("materials") or []
            job_id = _text(body.get("job_id") or body.get("jobId"))
            if job_id:
                with _JOBS_LOCK:
                    job = _JOBS.get(job_id)
                    if _job_visible_to_current_demo(job) and job.get("status") == "complete" and isinstance(job.get("result"), Mapping):
                        materials = job["result"].get("materials") or materials

            if bool(body.get("resolve", True)):
                yield progress_packet("Resolving exact components and manufacturer documentation")
                resolution = resolve_material_evidence(
                    materials,
                    force=bool(body.get("force")),
                    schematic_state=body.get("schematic_state") or body.get("schematicState") or {},
                    source_graph=body.get("source_graph") or body.get("sourceGraph") or {},
                )
                materials = resolution.get("materials") or materials
                counts = resolution.get("counts") or {}
                yield progress_packet(
                    f"Evidence resolution complete: {int(counts.get('parsed_datasheets') or 0)} parsed datasheet(s), "
                    f"{int(counts.get('unresolved') or 0)} unresolved item(s)",
                    "done",
                )
            else:
                resolution = {"status": "skipped", "materials": materials}

            yield progress_packet("Reviewing validator findings against the resolved evidence")
            review = semantic_schematic_review(
                body.get("schematic_state") or body.get("schematicState") or {},
                materials,
                body.get("validation_summary") or body.get("validationSummary") or {},
                _text(body.get("instruction")),
                body.get("attachments") or [],
            )
            yield progress_packet("Evidence-backed review complete; preparing the typed patch", "done")
            yield _stream_packet({"type": "final", "data": {**review, "resolution": resolution, "materials": materials}})
        except Exception as error:
            log_backend_exception("Stream schematic evidence review", error)
            safe = frontend_safe_error(
                "Could not complete the evidence-backed schematic review.",
                "schematic_evidence_review_failed",
            )
            yield _stream_packet({"type": "error", "error": safe.get("error") or safe.get("message"), "data": safe})

    return Response(generate(), mimetype="application/x-ndjson")


@schematic_evidence_bp.route("/schematic/evidence/chat", methods=["POST"])
def chat_schematic_evidence():
    try:
        body = request.get_json(silent=True) or {}
        if configured_mode() == "off":
            return jsonify({
                "status": "disabled",
                "message": "Evidence review is disabled.",
                "patch": {
                    "pin_patches": [],
                    "support_requirements": [],
                    "resolution_actions": [],
                    "proposed_changes": [],
                    "verification_issues": [],
                },
            })
        materials = [item for item in _list(body.get("materials")) if isinstance(item, Mapping)]
        review = semantic_schematic_chat(
            body.get("schematic_state") or body.get("schematicState") or {},
            materials,
            body.get("validation_summary") or body.get("validationSummary") or {},
            body.get("messages") or body.get("conversation") or [],
            _text(body.get("message") or body.get("instruction")),
            body.get("selected_issue") or body.get("selectedIssue"),
            body.get("attachments") or [],
        )
        return jsonify({**review, "materials": materials})
    except Exception as error:
        log_backend_exception("Schematic evidence chat", error)
        return jsonify(frontend_safe_error("Could not complete the schematic review chat.", "schematic_evidence_chat_failed")), 500
