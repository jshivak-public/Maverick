"""Provider-independent hardware evidence research.

This module deliberately stops at *research*.  Search results, distributor
metadata, rendered pages, and parsed facts are discovery inputs.  Canonical
Maverick electrical evidence is still created only by the existing authority,
identity-binding, EvidenceRecord, ERC, and release gates.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import atexit
from enum import Enum
from html.parser import HTMLParser
import hashlib
import html
import ipaddress
import json
import os
import re
import socket
import time
import urllib.parse
import urllib.error
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

import fitz

from electrical_design.evidence_diagnostics import error_diagnostic_details
from manufacturer_adapters import (
    get_manufacturer_adapter,
    get_manufacturer_adapter_for_url,
    source_candidates_for,
)
from hardware_knowledge.adapters import part_identity_from_legacy
from hardware_knowledge.models import (
    EvidenceDocument,
    EvidenceSource,
    PartIdentity,
    SourceAttempt,
    SourceAttemptStatus,
    SourceAuthority,
    thaw_value,
)
from hardware_knowledge.source_resolver import SourceResolver
from hardware_knowledge.evidence_ingestion import (
    EvidenceDocumentStore,
    get_evidence_document_store,
)
from hardware_knowledge.sources import (
    EvidenceSourceType,
    SourceDiscoveryMethod,
    expected_claims_for,
    infer_source_type,
    next_source_for_fetch,
    normalize_source_url,
    rank_sources,
    source_from_legacy,
    source_id_for_url,
    source_to_legacy,
    with_source_attempt,
)


class ResearchDeadlineExceeded(TimeoutError):
    """Raised before another research operation would exceed its component deadline."""


class BrowserUnavailableError(RuntimeError):
    """Headless fallback was requested but Playwright/Chromium is unavailable."""


class DynamicPageRequiredError(RuntimeError):
    """Static HTTP returned a client-rendered shell that requires a browser."""


def _safe_error_fields(error: BaseException) -> dict[str, Any]:
    if isinstance(error, BrowserUnavailableError):
        http_error, retryable, category = type(error).__name__, False, "BROWSER_UNAVAILABLE"
    elif isinstance(error, DynamicPageRequiredError):
        http_error, retryable, category = type(error).__name__, True, "DYNAMIC_PAGE_REQUIRED"
    elif isinstance(error, ResearchDeadlineExceeded):
        http_error, retryable, category = type(error).__name__, True, "FETCH_TIMEOUT"
    else:
        http_error, retryable, category = error_diagnostic_details(error)
    return {
        "error": type(error).__name__,
        "HTTP_status_error": http_error,
        "retryable": retryable,
        "terminal_failure_reason": category,
    }


class SearchMode(str, Enum):
    NATIVE = "native"
    EXTERNAL = "external"
    AUTO = "auto"


class SourceAuthorityTier(str, Enum):
    MANUFACTURER_TECHNICAL = "manufacturer_technical"
    AUTHORIZED_DISTRIBUTOR = "authorized_distributor"
    SECONDARY_MANUFACTURER_MIRROR = "secondary_manufacturer_mirror"
    DISCOVERY_ONLY = "discovery_only"


SOURCE_AUTHORITY_RANK = {
    SourceAuthorityTier.MANUFACTURER_TECHNICAL.value: 400,
    SourceAuthorityTier.AUTHORIZED_DISTRIBUTOR.value: 300,
    SourceAuthorityTier.SECONDARY_MANUFACTURER_MIRROR.value: 200,
    SourceAuthorityTier.DISCOVERY_ONLY.value: 0,
}


def _safe_state_url(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return ""
    host = parsed.hostname
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return urllib.parse.urlunparse((parsed.scheme, host, parsed.path or "/", "", "", ""))


@dataclass(frozen=True)
class ResearchHit:
    url: str
    provider: str
    query: str = ""
    title: str = ""
    snippet: str = ""
    authority_tier: str = SourceAuthorityTier.DISCOVERY_ONLY.value
    discovery_kind: str = "search"

    def safe_dict(self) -> dict[str, Any]:
        value = asdict(self)
        # Snippets are discovery-only and can be large/noisy. Keep only a short
        # diagnostic preview; callers must never promote it as an evidence fact.
        value["snippet"] = str(value.get("snippet") or "")[:280]
        value["url"] = _safe_state_url(value.get("url"))
        return value


@dataclass
class FetchArtifact:
    url: str
    provider: str
    content: bytes
    content_type: str = ""
    final_url: str = ""
    rendered: bool = False
    elapsed_ms: int = 0

    @property
    def document_hash(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


@dataclass
class ParsedDocument:
    url: str
    document_type: str
    text: str
    document_hash: str
    links: list[dict[str, str]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    tables: list[list[list[str]]] = field(default_factory=list)
    engineering_facts: dict[str, Any] = field(default_factory=dict)
    rendered: bool = False

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["url"] = _safe_state_url(value.get("url"))
        safe_links = []
        for item in value.get("links") or []:
            if not isinstance(item, Mapping):
                continue
            safe_links.append({"url": _safe_state_url(item.get("url")), "label": str(item.get("label") or "")[:300]})
        value["links"] = safe_links
        facts = value.get("engineering_facts") if isinstance(value.get("engineering_facts"), Mapping) else {}
        linked = facts.get("linked_technical_documents") if isinstance(facts, Mapping) else None
        if isinstance(linked, list):
            facts = dict(facts)
            facts["linked_technical_documents"] = [
                {"url": _safe_state_url(item.get("url")), "label": str(item.get("label") or "")[:300]}
                for item in linked if isinstance(item, Mapping)
            ]
            value["engineering_facts"] = facts
        return value


@dataclass
class ResearchResult:
    manufacturer: str
    identity: str
    search_mode: str
    manufacturer_domain: str
    manufacturer_product_url: str = ""
    datasheet_url: str = ""
    hits: list[ResearchHit] = field(default_factory=list)
    documents: list[ParsedDocument] = field(default_factory=list)
    attempts: list[dict[str, Any]] = field(default_factory=list)
    timings_ms: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        attempts = []
        for raw in self.attempts:
            item = dict(raw)
            if "url" in item:
                item["url"] = _safe_state_url(item.get("url"))
            if "query" in item:
                item["query"] = str(item.get("query") or "")[:300]
            if "error" in item:
                item["error"] = str(item.get("error") or "")[:120]
            attempts.append(item)
        return {
            "manufacturer": self.manufacturer,
            "identity": self.identity,
            "search_mode": self.search_mode,
            "manufacturer_domain": self.manufacturer_domain,
            "manufacturer_product_url": _safe_state_url(self.manufacturer_product_url),
            "datasheet_url": _safe_state_url(self.datasheet_url),
            "hits": [item.safe_dict() for item in self.hits],
            "documents": [item.to_dict() for item in self.documents],
            "attempts": attempts,
            "timings_ms": {
                key: max(0, int(value or 0))
                for key, value in self.timings_ms.items()
            },
        }


@dataclass
class SourceDiscoveryResult:
    """Discovery-only output from the provider stack.

    No URL in this object has been fetched merely because it was discovered.
    ``sources`` is the authoritative scheduling surface; ``hits`` and
    ``attempts`` are compatibility/diagnostic projections.
    """

    manufacturer: str
    identity: str
    search_mode: str
    manufacturer_domain: str
    sources: list[EvidenceSource] = field(default_factory=list)
    hits: list[ResearchHit] = field(default_factory=list)
    attempts: list[dict[str, Any]] = field(default_factory=list)
    timings_ms: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "manufacturer": self.manufacturer,
            "identity": self.identity,
            "search_mode": self.search_mode,
            "manufacturer_domain": self.manufacturer_domain,
            "sources": [source_to_legacy(item) for item in self.sources],
            "hits": [item.safe_dict() for item in self.hits],
            "attempts": [dict(item) for item in self.attempts],
            "timings_ms": {key: max(0, int(value or 0)) for key, value in self.timings_ms.items()},
        }


@dataclass
class SourceFetchResult:
    """One-source retrieval result with fetch and parse kept distinct.

    ``evidence_document`` is the immutable raw-byte snapshot created by FETCH.
    ``document`` is the later parser output retained for legacy consumers.
    """

    source: EvidenceSource
    attempts: tuple[SourceAttempt, ...] = ()
    evidence_document: EvidenceDocument | None = None
    evidence_documents: tuple[EvidenceDocument, ...] = ()
    document: ParsedDocument | None = None
    discovered_sources: tuple[EvidenceSource, ...] = ()

    @property
    def status(self) -> SourceAttemptStatus:
        return self.source.status


class DiscoveryProvider(Protocol):
    name: str
    def discover(self, *, identity: str, manufacturer: str, domain: str, material: Mapping[str, Any], documentation: Mapping[str, Any], deadline_monotonic: float | None = None) -> Sequence[ResearchHit]: ...


class SearchProvider(Protocol):
    name: str
    def search(self, query: str, *, max_results: int = 12, deadline_monotonic: float | None = None) -> Sequence[ResearchHit]: ...


class FetchProvider(Protocol):
    name: str
    def fetch(self, url: str, *, timeout_seconds: float, max_bytes: int) -> FetchArtifact: ...


class BrowserProvider(Protocol):
    name: str
    def render(self, url: str, *, timeout_seconds: float, max_bytes: int) -> FetchArtifact: ...


class DocumentParser(Protocol):
    name: str
    def parse(self, artifact: FetchArtifact) -> ParsedDocument: ...


def _text(value: Any) -> str:
    return str(value or "").strip()


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").casefold().strip(".")
    except Exception:
        return ""


def _same_domain(url: str, domain: str) -> bool:
    host = _host(url)
    root = _text(domain).casefold().strip(".")
    return bool(host and root) and (host == root or host.endswith("." + root) or root.endswith("." + host))


def _identity_terms(value: str) -> list[str]:
    generic = {
        "module", "board", "device", "product", "official", "datasheet", "manual",
        "the", "and", "for", "with", "analog", "digital", "transmitter", "receiver",
    }
    return [item for item in re.findall(r"[a-z0-9]+", value.casefold()) if len(item) >= 2 and item not in generic]


def _identity_variants(value: str) -> list[str]:
    raw = re.sub(r"\s+", " ", _text(value))
    if not raw:
        return []
    aliases = raw
    aliases = re.sub(r"\bvideo\s+transmitter\b", "VTX", aliases, flags=re.I)
    aliases = re.sub(r"\bradio[-\s]+control\s+receiver\b", "receiver", aliases, flags=re.I)
    aliases = re.sub(r"\bflight\s+controller\b", "FC", aliases, flags=re.I)
    output = [raw]
    if aliases.casefold() != raw.casefold():
        output.append(aliases)
    compact = re.sub(r"[^A-Za-z0-9._+-]+", " ", raw).strip()
    if compact and compact not in output:
        output.append(compact)
    return output[:4]


def goal_directed_queries(identity: str, manufacturer: str, domain: str) -> list[str]:
    """Build precise manufacturer-aware research queries; results remain discovery-only."""
    adapter = get_manufacturer_adapter(manufacturer, domains=(domain,) if domain else ())
    queries = list(adapter.discovery_queries({"mpn": identity}, domain))
    # Preserve generic identity aliases for unknown/marketing-name hardware.
    variants = _identity_variants(identity) or [_text(identity)]
    for variant in variants:
        if domain:
            queries.extend([f'"{variant}" site:{domain}', f'"{variant}" datasheet site:{domain}'])
        if manufacturer:
            queries.append(f'"{variant}" datasheet "{manufacturer}"')
    return list(dict.fromkeys(item for item in queries if item.strip()))[:12]


def _score_candidate(url: str, text: str, identity: str, *, is_pdf: bool) -> int:
    haystack = f"{urllib.parse.unquote(url)} {text[:30000]}".casefold()
    compact = re.sub(r"[^a-z0-9]+", "", haystack)
    score = 0
    for term in list(dict.fromkeys(_identity_terms(identity))):
        if term in haystack:
            score += 8
        if re.sub(r"[^a-z0-9]+", "", term) in compact:
            score += 2
    if is_pdf:
        score += 3
    if any(token in haystack for token in ("datasheet", "manual", "technical", "product", "specification")):
        score += 2
    return score


def _engineering_facts(text: str, tables: Sequence[Sequence[Sequence[str]]] = ()) -> dict[str, Any]:
    corpus = re.sub(r"\s+", " ", _text(text))
    interfaces = []
    for name in ("UART", "I2C", "SPI", "CAN", "USB", "RS-485", "RS485", "PWM", "CVBS", "MIPI", "Ethernet"):
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", corpus, re.I):
            canonical = "RS-485" if name == "RS485" else name
            if canonical not in interfaces:
                interfaces.append(canonical)
    voltages = list(dict.fromkeys(re.findall(r"\b\d+(?:\.\d+)?\s*(?:mV|V|kV)\b", corpus, re.I)))[:32]
    currents = list(dict.fromkeys(re.findall(r"\b\d+(?:\.\d+)?\s*(?:uA|µA|mA|A)\b", corpus, re.I)))[:32]
    dimensions = list(dict.fromkeys(re.findall(r"\b\d+(?:\.\d+)?\s*[x×]\s*\d+(?:\.\d+)?(?:\s*[x×]\s*\d+(?:\.\d+)?)?\s*(?:mm|cm|in)\b", corpus, re.I)))[:24]
    pins = []
    for rowset in tables:
        for row in rowset:
            joined = " | ".join(_text(cell) for cell in row)
            if re.search(r"\b(pin|connector|pad|terminal)\b", joined, re.I) or re.search(r"\b(?:GND|VCC|VIN|TX|RX|SDA|SCL|MISO|MOSI)\b", joined, re.I):
                if joined and joined not in pins:
                    pins.append(joined[:240])
            if len(pins) >= 48:
                break
    return {
        "interfaces": interfaces,
        "voltage_mentions": voltages,
        "current_mentions": currents,
        "dimension_mentions": dimensions,
        "connector_pin_rows": pins,
    }


class _ResearchHtmlParser(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.text: list[str] = []
        self.meta: dict[str, str] = {}
        self.links: list[dict[str, str]] = []
        self.json_ld: list[str] = []
        self._skip = 0
        self._href = ""
        self._href_text: list[str] = []
        self._json = False
        self._json_buf: list[str] = []
        self._table_depth = 0
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self.tables: list[list[list[str]]] = []
        self._table: list[list[str]] | None = None

    def handle_starttag(self, tag: str, attrs: Sequence[tuple[str, str | None]]) -> None:
        tag = tag.casefold()
        values = {str(k).casefold(): _text(v) for k, v in attrs}
        if tag in {"script", "style", "noscript", "svg"}:
            if tag == "script" and "ld+json" in values.get("type", "").casefold():
                self._json = True
                self._json_buf = []
            else:
                self._skip += 1
        if tag == "meta":
            key = values.get("property") or values.get("name") or values.get("itemprop")
            content = values.get("content")
            if key and content:
                self.meta[key] = content
        if tag == "a" and values.get("href"):
            self._href = urllib.parse.urljoin(self.base_url, values["href"])
            self._href_text = []
        if tag == "table":
            self._table_depth += 1
            if self._table_depth == 1:
                self._table = []
        elif tag == "tr" and self._table_depth:
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.casefold()
        if tag == "script" and self._json:
            self.json_ld.append("".join(self._json_buf))
            self._json = False
            self._json_buf = []
        elif tag in {"script", "style", "noscript", "svg"} and self._skip:
            self._skip -= 1
        if tag == "a" and self._href:
            self.links.append({"url": self._href, "label": " ".join(self._href_text)[:300]})
            self._href = ""
            self._href_text = []
        if tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", " ".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._table is not None and any(self._row):
                self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table_depth:
            self._table_depth -= 1
            if self._table_depth == 0 and self._table:
                self.tables.append(self._table[:80])
                self._table = None

    def handle_data(self, data: str) -> None:
        if self._json:
            self._json_buf.append(data)
            return
        if self._skip:
            return
        value = _text(data)
        if not value:
            return
        self.text.append(value)
        if self._href:
            self._href_text.append(value)
        if self._cell is not None:
            self._cell.append(value)


class HtmlEvidenceParser:
    name = "html_parser"

    def parse(self, artifact: FetchArtifact) -> ParsedDocument:
        source = artifact.content.decode("utf-8", errors="replace")
        parser = _ResearchHtmlParser(artifact.final_url or artifact.url)
        parser.feed(source)
        parser.close()
        metadata: dict[str, Any] = dict(parser.meta)
        jsonld_products: list[dict[str, Any]] = []
        for raw in parser.json_ld:
            try:
                value = json.loads(raw)
            except Exception:
                continue
            stack = value if isinstance(value, list) else [value]
            for item in stack:
                if isinstance(item, Mapping):
                    jsonld_products.append(dict(item))
        if jsonld_products:
            metadata["json_ld"] = jsonld_products[:12]
            for item in jsonld_products:
                item_type = _text(item.get("@type")).casefold()
                if item_type and item_type not in {"product", "productmodel"} and "product" not in item_type:
                    continue
                brand = item.get("brand")
                if isinstance(brand, Mapping):
                    brand = brand.get("name")
                manufacturer = item.get("manufacturer")
                if isinstance(manufacturer, Mapping):
                    manufacturer = manufacturer.get("name")
                for key, value in (
                    ("product_name", item.get("name")),
                    ("mpn", item.get("mpn")),
                    ("sku", item.get("sku")),
                    ("manufacturer", manufacturer or brand),
                    ("family", item.get("productGroupID") or item.get("category")),
                    ("model", item.get("model")),
                ):
                    if _text(value) and not _text(metadata.get(key)):
                        metadata[key] = _text(value)
        text = re.sub(r"\s+", " ", html.unescape(" ".join(parser.text))).strip()
        # Common OpenGraph/product metadata is useful for product identity but is
        # still only parsed research until the canonical identity-binding gate.
        for source_key, target_key in (
            ("og:title", "product_name"),
            ("product:retailer_item_id", "sku"),
            ("product:brand", "manufacturer"),
        ):
            if _text(parser.meta.get(source_key)) and not _text(metadata.get(target_key)):
                metadata[target_key] = _text(parser.meta.get(source_key))
        for table in parser.tables:
            for row in table:
                if len(row) < 2:
                    continue
                label = _text(row[0]).casefold()
                value = _text(row[1])
                if not value:
                    continue
                if label in {"mpn", "part number", "manufacturer part number", "model number"} and not _text(metadata.get("mpn")):
                    metadata["mpn"] = value
                elif label in {"sku", "product code", "item number"} and not _text(metadata.get("sku")):
                    metadata["sku"] = value
                elif "manufacturer" in label and not _text(metadata.get("manufacturer")):
                    metadata["manufacturer"] = value
                elif "family" in label and not _text(metadata.get("family")):
                    metadata["family"] = value
                elif "package" in label and not _text(metadata.get("package")):
                    metadata["package"] = value
        links = []
        for item in parser.links:
            url = _text(item.get("url"))
            if not url.startswith(("http://", "https://")):
                continue
            links.append({"url": url, "label": _text(item.get("label"))})
        engineering_facts = _engineering_facts(text, parser.tables)
        engineering_facts["linked_technical_documents"] = [
            item for item in links
            if urllib.parse.urlparse(item.get("url", "")).path.casefold().endswith(".pdf")
            or re.search(r"datasheet|manual|technical|document|download|spec", f"{item.get('url', '')} {item.get('label', '')}", re.I)
        ][:64]
        return ParsedDocument(
            url=artifact.final_url or artifact.url,
            document_type="html",
            text=text[:180000],
            document_hash=artifact.document_hash,
            links=links[:400],
            metadata=metadata,
            tables=parser.tables[:24],
            engineering_facts=engineering_facts,
            rendered=artifact.rendered,
        )


class PdfEvidenceParser:
    name = "pdf_parser"

    def parse(self, artifact: FetchArtifact) -> ParsedDocument:
        document = fitz.open(stream=artifact.content, filetype="pdf")
        pages = []
        for index in range(min(len(document), 40)):
            pages.append(document[index].get_text("text") or "")
        text = "\n".join(pages)
        return ParsedDocument(
            url=artifact.final_url or artifact.url,
            document_type="pdf",
            text=text[:300000],
            document_hash=artifact.document_hash,
            engineering_facts=_engineering_facts(text),
        )


class CallbackDiscoveryProvider:
    def __init__(self, name: str, callback: Callable[..., Sequence[Any]]):
        self.name = name
        self.callback = callback

    def discover(self, *, identity: str, manufacturer: str, domain: str, material: Mapping[str, Any], documentation: Mapping[str, Any], deadline_monotonic: float | None = None) -> Sequence[ResearchHit]:
        raw = self.callback(
            identity=identity, manufacturer=manufacturer, domain=domain,
            material=material, documentation=documentation,
            deadline_monotonic=deadline_monotonic,
        )
        hits: list[ResearchHit] = []
        for item in raw or []:
            if isinstance(item, str):
                hits.append(ResearchHit(url=item, provider=self.name, discovery_kind=self.name))
            elif isinstance(item, Mapping) and _text(item.get("url")):
                hits.append(ResearchHit(
                    url=_text(item.get("url")), provider=_text(item.get("provider") or self.name),
                    title=_text(item.get("title")), snippet=_text(item.get("snippet")),
                    authority_tier=_text(item.get("authority_tier")) or SourceAuthorityTier.DISCOVERY_ONLY.value,
                    discovery_kind=_text(item.get("discovery_kind")) or self.name,
                ))
        return hits


class CallbackSearchProvider:
    def __init__(self, name: str, callback: Callable[..., Sequence[Any]]):
        self.name = name
        self.callback = callback

    def search(self, query: str, *, max_results: int = 12, deadline_monotonic: float | None = None) -> Sequence[ResearchHit]:
        try:
            raw = self.callback(query, max_results, deadline_monotonic=deadline_monotonic)
        except TypeError as error:
            if "deadline_monotonic" not in str(error):
                raise
            raw = self.callback(query, max_results)
        hits: list[ResearchHit] = []
        for item in raw or []:
            if isinstance(item, str):
                hits.append(ResearchHit(url=item, provider=self.name, query=query))
            elif isinstance(item, Mapping) and _text(item.get("url")):
                hits.append(ResearchHit(
                    url=_text(item.get("url")), provider=_text(item.get("provider") or self.name), query=query,
                    title=_text(item.get("title")), snippet=_text(item.get("snippet")),
                    authority_tier=SourceAuthorityTier.DISCOVERY_ONLY.value,
                ))
        return hits


class CallbackFetchProvider:
    def __init__(self, name: str, callback: Callable[..., Any]):
        self.name = name
        self.callback = callback

    def fetch(self, url: str, *, timeout_seconds: float, max_bytes: int) -> FetchArtifact:
        started = time.monotonic()
        value = self.callback(url=url, timeout_seconds=timeout_seconds, max_bytes=max_bytes)
        if isinstance(value, FetchArtifact):
            return value
        if isinstance(value, tuple):
            content = bytes(value[0])
            headers = value[1] if len(value) > 1 and isinstance(value[1], Mapping) else {}
            final_url = _text(value[2]) if len(value) > 2 else url
        elif isinstance(value, Mapping):
            content = bytes(value.get("content") or b"")
            headers = value.get("headers") if isinstance(value.get("headers"), Mapping) else {}
            final_url = _text(value.get("final_url") or url)
        else:
            content, headers, final_url = bytes(value or b""), {}, url
        if len(content) > max_bytes:
            raise ValueError("Remote response exceeds the configured research size limit.")
        return FetchArtifact(
            url=url, provider=self.name, content=content,
            content_type=_text(headers.get("Content-Type") or headers.get("content-type")),
            final_url=final_url, elapsed_ms=int((time.monotonic() - started) * 1000),
        )


def _public_https_url(url: str) -> str:
    parsed = urllib.parse.urlparse(_text(url))
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Headless evidence navigation requires a public HTTPS URL.")
    host = parsed.hostname
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as error:
        raise ValueError("Headless evidence host could not be resolved.") from error
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ValueError("Headless evidence navigation blocked a non-public address.")
    return urllib.parse.urlunparse(parsed._replace(fragment=""))


class PlaywrightHeadlessBrowserProvider:
    """Bounded renderer backed by one long-lived Playwright worker thread.

    Playwright objects are thread-affine.  Previous code started/stopped a new
    Playwright runtime from each short-lived realization worker, which leaked
    pending connection tasks and produced ``TargetClosedError`` storms.  All
    browser lifecycle work now lives on one dedicated thread; each request gets
    a fresh isolated BrowserContext while Chromium itself is reused.
    """
    name = "playwright_headless"
    _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="maverick-evidence-browser")
    _playwright = None
    _browser = None
    _shutdown_registered = False

    def __init__(self, *, safe_url: Callable[[str], str] | None = None):
        self.safe_url = safe_url or _public_https_url
        if not self.__class__._shutdown_registered:
            atexit.register(self.__class__._shutdown)
            self.__class__._shutdown_registered = True

    @classmethod
    def _ensure_runtime(cls):
        # This method is called only on ``_executor``'s single worker thread.
        from playwright.sync_api import sync_playwright  # type: ignore
        if cls._playwright is None:
            cls._playwright = sync_playwright().start()
        browser = cls._browser
        if browser is None or not browser.is_connected():
            cls._browser = cls._playwright.chromium.launch(headless=True)
        return cls._playwright, cls._browser

    @classmethod
    def _capability_worker(cls) -> dict[str, Any]:
        try:
            playwright, browser = cls._ensure_runtime()
            executable = Path(playwright.chromium.executable_path)
            if not executable.exists():
                return {
                    "available": False,
                    "reason": "chromium_binary_missing",
                    "detail": "Run: python -m playwright install chromium",
                }
            return {
                "available": bool(browser and browser.is_connected()),
                "reason": "ready",
                "executable": str(executable),
            }
        except ModuleNotFoundError as error:
            return {"available": False, "reason": "python_package_missing", "detail": type(error).__name__}
        except Exception as error:
            return {"available": False, "reason": "playwright_start_failed", "detail": str(error)[:240]}

    @classmethod
    def _shutdown_worker(cls) -> None:
        browser, playwright = cls._browser, cls._playwright
        cls._browser = None
        cls._playwright = None
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
        try:
            if playwright is not None:
                playwright.stop()
        except Exception:
            pass

    @classmethod
    def _shutdown(cls) -> None:
        try:
            cls._executor.submit(cls._shutdown_worker).result(timeout=5.0)
        except Exception:
            pass
        try:
            cls._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    @classmethod
    def capability(cls) -> dict[str, Any]:
        try:
            return cls._executor.submit(cls._capability_worker).result(timeout=10.0)
        except FutureTimeoutError:
            return {"available": False, "reason": "playwright_start_timeout", "detail": "Browser worker did not initialize in time."}
        except Exception as error:
            return {"available": False, "reason": "playwright_start_failed", "detail": str(error)[:240]}

    @classmethod
    def _render_worker(cls, safe: str, timeout_seconds: float, max_bytes: int) -> FetchArtifact:
        root = _host(safe)
        started = time.monotonic()
        _, browser = cls._ensure_runtime()
        context = None
        try:
            context = browser.new_context(accept_downloads=False, java_script_enabled=True)
            page = context.new_page()

            def route_handler(route, request):
                target = request.url
                resource_type = request.resource_type
                if resource_type in {"image", "media", "font"}:
                    return route.abort()
                if urllib.parse.urlparse(target).scheme not in {"https", "data", "blob"}:
                    return route.abort()
                if resource_type in {"document", "script", "xhr", "fetch", "eventsource", "websocket"} and not _same_domain(target, root):
                    return route.abort()
                return route.continue_()

            page.route("**/*", route_handler)
            page.goto(safe, wait_until="domcontentloaded", timeout=int(timeout_seconds * 1000))
            page.wait_for_timeout(min(1000, max(100, int(timeout_seconds * 100))))
            final_url = page.url
            if not _same_domain(final_url, root):
                raise ValueError("Headless evidence navigation escaped the approved manufacturer domain.")
            dom = page.content().encode("utf-8")
            if len(dom) > max_bytes:
                raise ValueError("Rendered evidence DOM exceeds the configured size limit.")
            return FetchArtifact(
                url=safe,
                provider=cls.name,
                content=dom,
                content_type="text/html; rendered=1",
                final_url=final_url,
                rendered=True,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
        except Exception:
            # If Chromium itself died, throw away only the browser handle.  The
            # next bounded request will relaunch it on this same worker thread.
            try:
                if cls._browser is not None and not cls._browser.is_connected():
                    cls._browser = None
            except Exception:
                cls._browser = None
            raise
        finally:
            try:
                if context is not None:
                    context.close()
            except Exception:
                pass

    def render(self, url: str, *, timeout_seconds: float, max_bytes: int) -> FetchArtifact:
        safe = self.safe_url(url)
        timeout_seconds = max(0.5, min(float(timeout_seconds), 20.0))
        capability = self.capability()
        if capability.get("available") is not True:
            raise BrowserUnavailableError(
                f"Headless browser unavailable ({capability.get('reason')}): {capability.get('detail') or ''}".strip()
            )
        future = self.__class__._executor.submit(
            self.__class__._render_worker,
            safe,
            timeout_seconds,
            max_bytes,
        )
        try:
            # Give Playwright a small cleanup margin beyond its own navigation
            # timeout without allowing browser work to escape the bounded caller.
            return future.result(timeout=timeout_seconds + 3.0)
        except FutureTimeoutError as error:
            future.cancel()
            raise ResearchDeadlineExceeded("Headless evidence rendering exceeded its bounded timeout.") from error


class ApprovedReferenceCorpusProvider:
    """Expose already-approved part references as discovery seeds, never snippets."""
    name = "approved_reference_corpus"

    def discover(self, *, identity: str, manufacturer: str, domain: str, material: Mapping[str, Any], documentation: Mapping[str, Any], deadline_monotonic: float | None = None) -> Sequence[ResearchHit]:
        collections = [
            material.get("reference_evidence"), material.get("approved_reference_evidence"),
            material.get("reference_architecture_evidence"),
        ]
        hits: list[ResearchHit] = []
        for collection in collections:
            for item in collection if isinstance(collection, list) else []:
                if not isinstance(item, Mapping):
                    continue
                if item.get("approved") is not True and item.get("reference_approved") is not True:
                    continue
                for key in ("manufacturer_product_url", "official_product_url", "datasheet_url", "source_url"):
                    url = _text(item.get(key))
                    if url:
                        hits.append(ResearchHit(url=url, provider=self.name, discovery_kind="approved_reference"))
        return hits


class HardwareEvidenceResearchService:
    """Goal-directed search → fetch → parse research service.

    The service intentionally does not create EvidenceRecords or claim canonical
    authority.  It surfaces manufacturer candidates/documents to the production
    evidence pipeline, which retains all identity/authority/promotion gates.
    """

    def __init__(
        self,
        *,
        local_cache_provider: DiscoveryProvider | None = None,
        approved_reference_provider: DiscoveryProvider | None = None,
        manufacturer_discovery_provider: DiscoveryProvider | None = None,
        distributor_providers: Sequence[DiscoveryProvider] = (),
        general_search_provider: SearchProvider | None = None,
        direct_fetch_provider: FetchProvider | None = None,
        browser_provider: BrowserProvider | None = None,
        html_parser: DocumentParser | None = None,
        pdf_parser: DocumentParser | None = None,
        authority_resolver: Callable[[str, str, str], str] | None = None,
        search_mode: str | SearchMode = SearchMode.AUTO.value,
        fetch_timeout_seconds: float = 6.0,
        pdf_fetch_timeout_seconds: float = 20.0,
        browser_timeout_seconds: float = 8.0,
        max_document_bytes: int = 12 * 1024 * 1024,
        evidence_document_store: EvidenceDocumentStore | None = None,
    ):
        self.local_cache_provider = local_cache_provider
        self.approved_reference_provider = approved_reference_provider or ApprovedReferenceCorpusProvider()
        self.manufacturer_discovery_provider = manufacturer_discovery_provider
        self.distributor_providers = list(distributor_providers)
        self.general_search_provider = general_search_provider
        self.direct_fetch_provider = direct_fetch_provider
        self.browser_provider = browser_provider
        self.html_parser = html_parser or HtmlEvidenceParser()
        self.pdf_parser = pdf_parser or PdfEvidenceParser()
        self.authority_resolver = authority_resolver or (lambda manufacturer, url, provider: SourceAuthorityTier.DISCOVERY_ONLY.value)
        self.search_mode = self._mode(search_mode)
        self.fetch_timeout_seconds = max(1.0, min(float(fetch_timeout_seconds), 30.0))
        self.pdf_fetch_timeout_seconds = max(self.fetch_timeout_seconds, min(float(pdf_fetch_timeout_seconds), 45.0))
        self.browser_timeout_seconds = max(1.0, min(float(browser_timeout_seconds), 20.0))
        self.max_document_bytes = max(256 * 1024, min(int(max_document_bytes), 24 * 1024 * 1024))
        self.evidence_document_store = evidence_document_store or get_evidence_document_store()
        self._artifact_cache: dict[str, FetchArtifact] = {}

    @staticmethod
    def _mode(value: str | SearchMode) -> SearchMode:
        try:
            return SearchMode(_text(value).casefold())
        except ValueError:
            return SearchMode.AUTO

    def cached_artifact(self, url: str) -> FetchArtifact | None:
        return self._artifact_cache.get(_text(url))

    @staticmethod
    def _remaining_deadline_seconds(deadline_monotonic: float | None) -> float | None:
        if deadline_monotonic is None:
            return None
        return max(0.0, float(deadline_monotonic) - time.monotonic())

    @classmethod
    def _check_deadline(cls, deadline_monotonic: float | None, operation: str) -> None:
        remaining = cls._remaining_deadline_seconds(deadline_monotonic)
        if remaining is not None and remaining <= 0.0:
            raise ResearchDeadlineExceeded(f"Hardware evidence deadline reached before {operation}.")

    @classmethod
    def _bounded_timeout(cls, configured: float, deadline_monotonic: float | None, *, minimum: float = 0.25) -> float:
        remaining = cls._remaining_deadline_seconds(deadline_monotonic)
        if remaining is None:
            return max(minimum, float(configured))
        if remaining <= minimum:
            raise ResearchDeadlineExceeded("Hardware evidence deadline reached before starting another network operation.")
        return max(minimum, min(float(configured), remaining))

    @classmethod
    def _provider_wall_timeout(cls, deadline_monotonic: float | None) -> float:
        """Return a hard wall-clock cap for one discovery/search provider.

        Provider adapters are asked to honor ``deadline_monotonic``, but live
        evidence logs have shown individual search/discovery callbacks running
        20-29 seconds past their reserved research slice.  A provider timeout is
        not evidence authority, so it is safe to quarantine one late discovery
        call and continue with the next bounded lane.  Direct document fetches
        keep their existing transport-specific timeouts.
        """
        try:
            configured = float(os.getenv("HARDWARE_EVIDENCE_PROVIDER_CALL_MAX_SECONDS", "8"))
        except (TypeError, ValueError):
            configured = 8.0
        configured = max(0.5, min(configured, 15.0))
        remaining = cls._remaining_deadline_seconds(deadline_monotonic)
        if remaining is None:
            return configured
        if remaining <= 0.25:
            raise ResearchDeadlineExceeded("Hardware evidence deadline reached before provider dispatch.")
        return max(0.25, min(configured, remaining))

    @classmethod
    def _run_provider_with_wall_timeout(
        cls,
        callback: Callable[[], Sequence[ResearchHit]],
        *,
        deadline_monotonic: float | None,
        operation: str,
    ) -> Sequence[ResearchHit]:
        timeout = cls._provider_wall_timeout(deadline_monotonic)
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="maverick-evidence-provider")
        future = executor.submit(callback)
        try:
            return future.result(timeout=timeout)
        except FutureTimeoutError as error:
            future.cancel()
            raise ResearchDeadlineExceeded(
                f"Hardware evidence provider {operation} exceeded its {timeout:.1f}s wall-clock slice."
            ) from error
        finally:
            # A non-cooperative network callback may finish later; never wait for
            # it here and never let its late return mutate the current proof pass.
            executor.shutdown(wait=False, cancel_futures=True)

    def _discover_with_deadline(
        self,
        provider: DiscoveryProvider,
        *,
        identity: str,
        manufacturer: str,
        domain: str,
        material: Mapping[str, Any],
        documentation: Mapping[str, Any],
        deadline_monotonic: float | None,
    ) -> Sequence[ResearchHit]:
        self._check_deadline(deadline_monotonic, getattr(provider, "name", "discovery provider"))
        def invoke() -> Sequence[ResearchHit]:
            try:
                return provider.discover(
                    identity=identity, manufacturer=manufacturer, domain=domain,
                    material=material, documentation=documentation,
                    deadline_monotonic=deadline_monotonic,
                )
            except TypeError as error:
                if "deadline_monotonic" not in str(error):
                    raise
                return provider.discover(
                    identity=identity, manufacturer=manufacturer, domain=domain,
                    material=material, documentation=documentation,
                )

        # Cache/reference providers are local and deterministic; do not pay a
        # thread hop for them. Network-backed discovery is hard-bounded so a
        # callback that ignores the soft deadline cannot consume the fetch tail.
        if provider in (self.local_cache_provider, self.approved_reference_provider):
            return invoke()
        return self._run_provider_with_wall_timeout(
            invoke,
            deadline_monotonic=deadline_monotonic,
            operation=getattr(provider, "name", "discovery provider"),
        )

    def _search_with_deadline(
        self,
        provider: SearchProvider,
        query: str,
        *,
        max_results: int,
        deadline_monotonic: float | None,
    ) -> Sequence[ResearchHit]:
        self._check_deadline(deadline_monotonic, getattr(provider, "name", "search provider"))
        def invoke() -> Sequence[ResearchHit]:
            try:
                return provider.search(query, max_results=max_results, deadline_monotonic=deadline_monotonic)
            except TypeError as error:
                if "deadline_monotonic" not in str(error):
                    raise
                return provider.search(query, max_results=max_results)

        return self._run_provider_with_wall_timeout(
            invoke,
            deadline_monotonic=deadline_monotonic,
            operation=getattr(provider, "name", "search provider"),
        )

    def _add_hits(self, target: list[ResearchHit], raw: Iterable[ResearchHit], *, manufacturer: str) -> None:
        seen = {item.url for item in target}
        for item in raw:
            url = _text(item.url)
            if not url or url in seen or urllib.parse.urlparse(url).scheme not in {"http", "https"}:
                continue
            tier = _text(self.authority_resolver(manufacturer, url, item.provider)) or item.authority_tier
            target.append(ResearchHit(
                url=url, provider=item.provider, query=item.query, title=item.title,
                snippet=item.snippet, authority_tier=tier, discovery_kind=item.discovery_kind,
            ))
            seen.add(url)

    @staticmethod
    def _needs_browser(artifact: FetchArtifact, parsed: ParsedDocument) -> bool:
        if parsed.document_type != "html" or artifact.rendered:
            return False
        source = artifact.content[:200000].decode("utf-8", errors="ignore").casefold()
        meaningful = len(re.sub(r"\s+", "", parsed.text))
        source_url = artifact.final_url or artifact.url
        if get_manufacturer_adapter_for_url(source_url).preferred_fetch_strategy(source_url) == "browser_first":
            return True
        dynamic_markers = any(item in source for item in (
            "__next_data__", "data-reactroot", "ng-version", "id=\"app\"", "id=\"root\"",
            "enable javascript", "javascript is required", "please enable javascript",
        ))
        return meaningful < 180 and (dynamic_markers or source.count("<script") >= 4)

    def _render_parse(
        self,
        url: str,
        *,
        timings: dict[str, int],
        deadline_monotonic: float | None,
    ) -> ParsedDocument:
        if self.browser_provider is None:
            raise BrowserUnavailableError("Headless browser fallback is disabled.")
        browser_timeout = self._bounded_timeout(self.browser_timeout_seconds, deadline_monotonic)
        browser_started = time.monotonic()
        try:
            rendered = self.browser_provider.render(
                url, timeout_seconds=browser_timeout, max_bytes=min(self.max_document_bytes, 4 * 1024 * 1024),
            )
        finally:
            timings["browser_time_ms"] = int(timings.get("browser_time_ms") or 0) + max(0, int((time.monotonic() - browser_started) * 1000))
        self._artifact_cache[url] = rendered
        self._check_deadline(deadline_monotonic, "browser document parsing")
        parse_started = time.monotonic()
        try:
            return self.html_parser.parse(rendered)
        except Exception as error:
            raise RuntimeError(f"document parse failed after browser rendering ({type(error).__name__})") from error
        finally:
            timings["parsing_time_ms"] = int(timings.get("parsing_time_ms") or 0) + max(0, int((time.monotonic() - parse_started) * 1000))

    def _fetch_parse(
        self,
        url: str,
        *,
        manufacturer: str,
        timings_ms: dict[str, int] | None = None,
        deadline_monotonic: float | None = None,
    ) -> ParsedDocument | None:
        if not self.direct_fetch_provider:
            return None
        self._check_deadline(deadline_monotonic, "direct evidence fetch")
        timings = timings_ms if timings_ms is not None else {}
        path_hint = urllib.parse.urlparse(url).path.casefold()
        document_timeout = self.pdf_fetch_timeout_seconds if (path_hint.endswith(".pdf") or "datasheet" in path_hint or "manual" in path_hint) else self.fetch_timeout_seconds
        timeout = self._bounded_timeout(document_timeout, deadline_monotonic)
        started = time.monotonic()
        browser_first = get_manufacturer_adapter_for_url(url).preferred_fetch_strategy(url) == "browser_first"
        if browser_first and self.browser_provider is not None:
            return self._render_parse(url, timings=timings, deadline_monotonic=deadline_monotonic)
        try:
            artifact = self.direct_fetch_provider.fetch(
                url, timeout_seconds=timeout, max_bytes=self.max_document_bytes,
            )
        except urllib.error.HTTPError as error:
            # Public manufacturer HTML sometimes rejects urllib while rendering
            # successfully in a real browser. A browser is a retrieval fallback,
            # never an authority upgrade. PDF endpoints are not rendered because
            # Chromium would expose a viewer shell rather than document bytes.
            path = urllib.parse.urlparse(url).path.casefold()
            if error.code in {403, 429} and not path.endswith(".pdf"):
                return self._render_parse(url, timings=timings, deadline_monotonic=deadline_monotonic)
            raise
        finally:
            timings["fetch_time_ms"] = int(timings.get("fetch_time_ms") or 0) + max(0, int((time.monotonic() - started) * 1000))
        self._artifact_cache[url] = artifact
        self._check_deadline(deadline_monotonic, "document parsing")
        ctype = artifact.content_type.casefold()
        path = urllib.parse.urlparse(artifact.final_url or artifact.url).path.casefold()
        is_pdf = path.endswith(".pdf") or "application/pdf" in ctype or artifact.content.startswith(b"%PDF")
        try:
            parse_started = time.monotonic()
            try:
                parsed = self.pdf_parser.parse(artifact) if is_pdf else self.html_parser.parse(artifact)
            finally:
                timings["parsing_time_ms"] = int(timings.get("parsing_time_ms") or 0) + max(0, int((time.monotonic() - parse_started) * 1000))
        except Exception as error:
            raise RuntimeError(f"document parse failed ({type(error).__name__})") from error
        if self._needs_browser(artifact, parsed):
            if is_pdf:
                return parsed
            return self._render_parse(url, timings=timings, deadline_monotonic=deadline_monotonic)
        return parsed

    @staticmethod
    def _typed_identity(
        material: Mapping[str, Any],
        documentation: Mapping[str, Any],
    ) -> PartIdentity | None:
        """Project already-known identity fields into the typed identity model.

        This is a compatibility projection only. Source research must not invent
        or repair product identity in order to discover URLs.
        """
        merged = dict(material)
        merged["documentation"] = dict(documentation)
        # Explicit documentation fields are often stronger/more current than the
        # material compatibility projection, so mirror them at the top level for
        # the conservative adapter without synthesizing any new identifier.
        for key in (
            "manufacturer", "mpn", "manufacturer_product_number", "product_code",
            "product_family", "variant_attributes", "ordering_code", "catalog_sku",
            "identity_mode", "identity_binding_status", "identity_authority",
        ):
            if documentation.get(key) not in (None, "", [], {}):
                merged[key] = documentation.get(key)
        return part_identity_from_legacy(merged)

    @staticmethod
    def _identity_label(identity: PartIdentity | None, material: Mapping[str, Any], documentation: Mapping[str, Any]) -> str:
        if identity is not None:
            for value in (
                identity.mpn,
                identity.manufacturer_product_number,
                identity.ordering_code,
                identity.catalog_sku,
                identity.display_name,
                identity.product_family,
            ):
                if _text(value):
                    return _text(value)
        return _text(
            documentation.get("mpn") or material.get("mpn") or material.get("product_code")
            or material.get("exact_part") or material.get("name")
        )

    def _hit_source(
        self,
        hit: ResearchHit,
        *,
        identity: PartIdentity,
        manufacturer: str,
        domain: str,
    ) -> EvidenceSource | None:
        url = normalize_source_url(hit.url)
        if not url:
            return None
        provider_token = _text(hit.provider).casefold()
        tier = _text(hit.authority_tier)
        manufacturer_hosted = bool(
            tier == SourceAuthorityTier.MANUFACTURER_TECHNICAL.value
            or (domain and _same_domain(url, domain))
        )
        if manufacturer_hosted:
            authority = SourceAuthority.MANUFACTURER
        elif provider_token in {"nexar/octopart", "octopart", "nexar"}:
            authority = SourceAuthority.TRUSTED_CATALOG
        elif tier == SourceAuthorityTier.AUTHORIZED_DISTRIBUTOR.value or provider_token in {"digikey", "mouser"}:
            authority = SourceAuthority.AUTHORIZED_DISTRIBUTOR
        else:
            authority = SourceAuthority.THIRD_PARTY

        kind = _text(hit.discovery_kind).casefold()
        if kind in {"verified_local_cache", "cache", "cache_rehydration"} or "cache" in provider_token:
            discovery_method = SourceDiscoveryMethod.CACHE_REHYDRATION.value
        elif kind in {"approved_reference", "approved_reference_corpus"}:
            discovery_method = SourceDiscoveryMethod.APPROVED_REFERENCE.value
        elif kind in {"manufacturer_site", "manufacturer_native_discovery"}:
            discovery_method = SourceDiscoveryMethod.MANUFACTURER_SITE.value
        elif kind in {"linked_document", "manufacturer_html_link"}:
            discovery_method = SourceDiscoveryMethod.MANUFACTURER_LINK.value
        elif kind in {"authorized_distributor"} or authority is SourceAuthority.AUTHORIZED_DISTRIBUTOR:
            discovery_method = SourceDiscoveryMethod.AUTHORIZED_DISTRIBUTOR.value
        elif authority is SourceAuthority.TRUSTED_CATALOG:
            discovery_method = SourceDiscoveryMethod.TRUSTED_CATALOG.value
        elif kind in {"general_web_search", "search"} or provider_token in {"general_web", "duckduckgo", "brave", "auto"}:
            discovery_method = SourceDiscoveryMethod.GENERAL_WEB.value
        elif kind in {"known_authoritative_url", "manufacturer_url_hypothesis"}:
            discovery_method = SourceDiscoveryMethod.LEGACY_POINTER.value
        else:
            discovery_method = SourceDiscoveryMethod.UNKNOWN.value

        source_type = infer_source_type(
            url,
            title=hit.title,
            authority=authority,
            provider=hit.provider,
        )
        record = {
            "source_url": url,
            "source_type": source_type.value,
            "authority": authority.value,
            "manufacturer": manufacturer,
            "domain_trusted": bool(authority is SourceAuthority.MANUFACTURER and manufacturer_hosted),
            "authority_verified": bool(authority is SourceAuthority.MANUFACTURER and manufacturer_hosted),
            "expected_claims": list(expected_claims_for(source_type.value)),
            "discovery_method": discovery_method,
            "source_provider": hit.provider,
            "title": hit.title,
        }
        return source_from_legacy(record, identity=identity, default_manufacturer=manufacturer)

    def discover_sources(
        self,
        material: Mapping[str, Any],
        documentation: Mapping[str, Any],
        *,
        manufacturer_domain: str = "",
        search_mode: str | SearchMode | None = None,
        max_results: int = 24,
        deadline_monotonic: float | None = None,
    ) -> SourceDiscoveryResult:
        """Discover and rank source locations without fetching document bytes."""
        manufacturer = _text(documentation.get("manufacturer") or material.get("manufacturer"))
        domain = _text(manufacturer_domain or material.get("manufacturer_domain")).casefold().strip(".")
        mode = self._mode(search_mode or self.search_mode)
        identity = self._typed_identity(material, documentation)
        identity_text = self._identity_label(identity, material, documentation)
        result = SourceDiscoveryResult(
            manufacturer=manufacturer,
            identity=identity_text,
            search_mode=mode.value,
            manufacturer_domain=domain,
            timings_ms={"provider_time_ms": 0, "fetch_time_ms": 0, "browser_time_ms": 0, "parsing_time_ms": 0, "llm_time_ms": 0},
        )
        if identity is None:
            result.attempts.append({"stage": "identity", "status": "missing"})
            return result

        raw_hits: list[ResearchHit] = []

        # Manufacturer adapters contribute only generic family/orderable URL
        # hypotheses.  They are ranked/fetched/bound through the same evidence
        # gates as every other discovery result and never promote authority by
        # construction alone.
        for candidate in source_candidates_for(identity, manufacturer):
            if domain and not _same_domain(candidate.url, domain):
                continue
            raw_hits.append(ResearchHit(
                url=candidate.url,
                provider="manufacturer_adapter",
                title=candidate.rationale,
                authority_tier=SourceAuthorityTier.MANUFACTURER_TECHNICAL.value,
                discovery_kind="manufacturer_native_discovery",
            ))

        def deadline_open(stage: str) -> bool:
            remaining = self._remaining_deadline_seconds(deadline_monotonic)
            if remaining is None or remaining > 0.25:
                return True
            marker = {
                "stage": stage,
                "status": "budget_exhausted",
                "retryable": True,
                "terminal_failure_reason": "FETCH_TIMEOUT",
                "HTTP_status_error": "ResearchDeadlineExceeded",
            }
            if not result.attempts or result.attempts[-1] != marker:
                result.attempts.append(marker)
            return False

        def record_hits(hits: Sequence[ResearchHit], *, provider_name: str) -> None:
            raw_hits.extend(hits)
            self._add_hits(result.hits, hits, manufacturer=manufacturer)
            result.attempts.append({"stage": provider_name, "status": "ok"})

        # Cache/reference sources are seeds, never a reason to skip fresh native
        # manufacturer discovery. This is what prevents a stale cached URL from
        # remaining the de-facto source forever.
        for provider in (self.local_cache_provider, self.approved_reference_provider):
            if provider is None or not deadline_open(provider.name):
                continue
            started = time.monotonic()
            try:
                hits = self._discover_with_deadline(
                    provider,
                    identity=identity_text,
                    manufacturer=manufacturer,
                    domain=domain,
                    material=material,
                    documentation=documentation,
                    deadline_monotonic=deadline_monotonic,
                )
                record_hits(hits, provider_name=provider.name)
            except Exception as error:
                result.attempts.append({"stage": provider.name, "status": "error", **_safe_error_fields(error)})
            finally:
                result.timings_ms["provider_time_ms"] += max(0, int((time.monotonic() - started) * 1000))

        if self.manufacturer_discovery_provider is not None and domain and deadline_open("manufacturer_site_discovery"):
            started = time.monotonic()
            try:
                hits = self._discover_with_deadline(
                    self.manufacturer_discovery_provider,
                    identity=identity_text,
                    manufacturer=manufacturer,
                    domain=domain,
                    material=material,
                    documentation=documentation,
                    deadline_monotonic=deadline_monotonic,
                )
                record_hits(hits, provider_name=self.manufacturer_discovery_provider.name)
            except Exception as error:
                result.attempts.append({"stage": self.manufacturer_discovery_provider.name, "status": "error", **_safe_error_fields(error)})
            finally:
                result.timings_ms["provider_time_ms"] += max(0, int((time.monotonic() - started) * 1000))

        typed_hits = [
            source
            for hit in raw_hits
            if (source := self._hit_source(hit, identity=identity, manufacturer=manufacturer, domain=domain)) is not None
        ]
        has_manufacturer_source = any(item.authority is SourceAuthority.MANUFACTURER for item in typed_hits)

        # Distributor/catalog discovery remains secondary. It can coexist with
        # manufacturer sources, but AUTO avoids paying those network costs when a
        # fresh manufacturer source set is already available.
        if mode is SearchMode.EXTERNAL or not has_manufacturer_source:
            for provider in self.distributor_providers:
                if not deadline_open(provider.name):
                    break
                started = time.monotonic()
                try:
                    hits = self._discover_with_deadline(
                        provider,
                        identity=identity_text,
                        manufacturer=manufacturer,
                        domain=domain,
                        material=material,
                        documentation=documentation,
                        deadline_monotonic=deadline_monotonic,
                    )
                    record_hits(hits, provider_name=provider.name)
                except Exception as error:
                    result.attempts.append({"stage": provider.name, "status": "error", **_safe_error_fields(error)})
                finally:
                    result.timings_ms["provider_time_ms"] += max(0, int((time.monotonic() - started) * 1000))

        # General web search is discovery-only. In AUTO it is a fallback when no
        # manufacturer URL was discovered; EXTERNAL deliberately runs it.
        if self.general_search_provider is not None and mode in {SearchMode.AUTO, SearchMode.EXTERNAL}:
            current_typed = [
                source
                for hit in raw_hits
                if (source := self._hit_source(hit, identity=identity, manufacturer=manufacturer, domain=domain)) is not None
            ]
            should_search = mode is SearchMode.EXTERNAL or not any(item.authority is SourceAuthority.MANUFACTURER for item in current_typed)
            if should_search:
                for query in goal_directed_queries(identity_text, manufacturer, domain):
                    if not deadline_open("general_web_search"):
                        break
                    started = time.monotonic()
                    try:
                        hits = self._search_with_deadline(
                            self.general_search_provider,
                            query,
                            max_results=min(12, max_results),
                            deadline_monotonic=deadline_monotonic,
                        )
                        # Preserve the query in compatibility diagnostics.
                        raw_hits.extend(hits)
                        self._add_hits(result.hits, hits, manufacturer=manufacturer)
                        result.attempts.append({"stage": "general_web_search", "status": "ok", "query": query[:240]})
                    except Exception as error:
                        result.attempts.append({"stage": "general_web_search", "status": "error", "query": query[:240], **_safe_error_fields(error)})
                    finally:
                        result.timings_ms["provider_time_ms"] += max(0, int((time.monotonic() - started) * 1000))
                    if mode is SearchMode.AUTO:
                        break

        seed_records: list[Mapping[str, Any]] = []
        for item in material.get("official_source_candidates") or []:
            if isinstance(item, Mapping):
                seed_records.append(dict(item))
        prior_research = material.get("hardware_evidence_research") if isinstance(material.get("hardware_evidence_research"), Mapping) else {}
        for item in prior_research.get("sources") or []:
            if isinstance(item, Mapping):
                seed_records.append(dict(item))
        for key, hinted_type in (("datasheet_url", "manufacturer_datasheet"), ("manufacturer_product_url", "manufacturer_product_page")):
            url = _text(documentation.get(key) or material.get(key))
            if not url:
                continue
            tier = _text(self.authority_resolver(manufacturer, url, "legacy_pointer"))
            seed_records.append({
                "source_url": url,
                "source_type": hinted_type,
                "manufacturer": manufacturer,
                "authority": "manufacturer" if tier == SourceAuthorityTier.MANUFACTURER_TECHNICAL.value else "third_party",
                "domain_trusted": tier == SourceAuthorityTier.MANUFACTURER_TECHNICAL.value,
                "discovery_method": SourceDiscoveryMethod.LEGACY_POINTER.value,
                "fetch_status": "not_fetched",
            })

        hit_sources = [
            source
            for hit in raw_hits
            if (source := self._hit_source(hit, identity=identity, manufacturer=manufacturer, domain=domain)) is not None
        ]
        resolver = SourceResolver()
        result.sources = resolver.resolve(
            identity,
            context={"manufacturer_domain": domain},
            seed_sources=[*seed_records, *hit_sources],
        )[: max(1, int(max_results or 24))]
        return result

    @staticmethod
    def _fetch_failure_status(error: BaseException) -> SourceAttemptStatus:
        if isinstance(error, ResearchDeadlineExceeded) or isinstance(error, TimeoutError):
            return SourceAttemptStatus.TIMEOUT
        if isinstance(error, urllib.error.HTTPError):
            if error.code in {401, 403, 429}:
                return SourceAttemptStatus.FORBIDDEN
            if error.code in {404, 410}:
                return SourceAttemptStatus.NOT_FOUND
        category = _text(_safe_error_fields(error).get("terminal_failure_reason")).upper()
        if "TIMEOUT" in category:
            return SourceAttemptStatus.TIMEOUT
        if category in {"FETCH_FORBIDDEN", "FORBIDDEN"}:
            return SourceAttemptStatus.FORBIDDEN
        if category in {"FETCH_NOT_FOUND", "NOT_FOUND"}:
            return SourceAttemptStatus.NOT_FOUND
        return SourceAttemptStatus.EXHAUSTED

    @staticmethod
    def _parser_descriptor(parser: DocumentParser) -> str:
        name = _text(getattr(parser, "name", "document_parser")) or "document_parser"
        version = _text(getattr(parser, "version", "1")) or "1"
        return f"{name}:{version}"

    def _fetch_artifact_only(
        self,
        source: EvidenceSource,
        *,
        deadline_monotonic: float | None = None,
        force_browser: bool = False,
    ) -> tuple[FetchArtifact, str]:
        """FETCH stage only. No parser or identity matcher is invoked here."""
        if self.direct_fetch_provider is None and self.browser_provider is None:
            raise RuntimeError("No evidence fetch provider is configured.")
        url = source.url
        self._check_deadline(deadline_monotonic, "evidence fetch")
        path_hint = urllib.parse.urlparse(url).path.casefold()
        document_timeout = (
            self.pdf_fetch_timeout_seconds
            if (path_hint.endswith(".pdf") or "datasheet" in path_hint or "manual" in path_hint)
            else self.fetch_timeout_seconds
        )
        browser_first = force_browser or (
            get_manufacturer_adapter_for_url(url).preferred_fetch_strategy(url) == "browser_first"
        )
        if browser_first:
            if self.browser_provider is None:
                raise BrowserUnavailableError("Headless browser fallback is disabled.")
            timeout = self._bounded_timeout(self.browser_timeout_seconds, deadline_monotonic)
            artifact = self.browser_provider.render(
                url,
                timeout_seconds=timeout,
                max_bytes=min(self.max_document_bytes, 4 * 1024 * 1024),
            )
            self._artifact_cache[url] = artifact
            return artifact, getattr(self.browser_provider, "name", "browser")

        if self.direct_fetch_provider is None:
            raise RuntimeError("No direct evidence fetch provider is configured.")
        timeout = self._bounded_timeout(document_timeout, deadline_monotonic)
        try:
            artifact = self.direct_fetch_provider.fetch(
                url,
                timeout_seconds=timeout,
                max_bytes=self.max_document_bytes,
            )
            provider_name = getattr(self.direct_fetch_provider, "name", "direct_fetch")
        except urllib.error.HTTPError as error:
            if error.code not in {403, 429} or path_hint.endswith(".pdf") or self.browser_provider is None:
                raise
            timeout = self._bounded_timeout(self.browser_timeout_seconds, deadline_monotonic)
            artifact = self.browser_provider.render(
                url,
                timeout_seconds=timeout,
                max_bytes=min(self.max_document_bytes, 4 * 1024 * 1024),
            )
            provider_name = getattr(self.browser_provider, "name", "browser")
        self._artifact_cache[url] = artifact
        return artifact, provider_name

    @staticmethod
    def _artifact_is_pdf(artifact: FetchArtifact) -> bool:
        ctype = _text(artifact.content_type).casefold()
        path = urllib.parse.urlparse(artifact.final_url or artifact.url).path.casefold()
        return bool(path.endswith(".pdf") or "application/pdf" in ctype or artifact.content.startswith(b"%PDF"))

    def fetch_evidence_source(
        self,
        source: EvidenceSource,
        *,
        manufacturer: str = "",
        deadline_monotonic: float | None = None,
        force_browser: bool = False,
    ) -> SourceFetchResult:
        """FETCH one source and persist immutable raw bytes before any parsing."""
        before_attempt_count = len(source.attempts)
        try:
            artifact, provider_name = self._fetch_artifact_only(
                source,
                deadline_monotonic=deadline_monotonic,
                force_browser=force_browser,
            )
            fetched = with_source_attempt(
                source,
                SourceAttemptStatus.FETCHED,
                operation="fetch_browser" if artifact.rendered else "fetch",
                provider=provider_name,
            )
            fetch_attempt = fetched.attempts[-1]
            parser = self.pdf_parser if self._artifact_is_pdf(artifact) else self.html_parser
            evidence_document = self.evidence_document_store.ingest(
                source,
                artifact.content,
                source_attempt_id=fetch_attempt.attempt_id,
                mime_type=_text(artifact.content_type),
                parser_version=self._parser_descriptor(parser),
                rendered=bool(artifact.rendered),
                metadata={
                    "fetch_provider": provider_name,
                    "final_url": _text(artifact.final_url or artifact.url),
                    "elapsed_ms": int(artifact.elapsed_ms or 0),
                },
            )
            return SourceFetchResult(
                source=fetched,
                attempts=fetched.attempts[before_attempt_count:],
                evidence_document=evidence_document,
                evidence_documents=(evidence_document,),
            )
        except Exception as error:
            status = self._fetch_failure_status(error)
            failed = with_source_attempt(
                source,
                status,
                operation="fetch",
                provider=(getattr(self.browser_provider, "name", "") if force_browser else getattr(self.direct_fetch_provider, "name", "")),
                error_type=type(error).__name__,
                error_message=str(error),
            )
            return SourceFetchResult(source=failed, attempts=failed.attempts[before_attempt_count:])

    def parse_evidence_document(
        self,
        fetch_result: SourceFetchResult,
        *,
        deadline_monotonic: float | None = None,
    ) -> SourceFetchResult:
        """PARSE an existing immutable document. This method performs no network I/O."""
        document = fetch_result.evidence_document
        if document is None:
            return fetch_result
        before_attempt_count = len(fetch_result.source.attempts)
        try:
            self._check_deadline(deadline_monotonic, "evidence document parsing")
            raw = self.evidence_document_store.read_raw(document)
            artifact = FetchArtifact(
                url=document.source_url,
                provider=_text(thaw_value(document.metadata).get("fetch_provider") if isinstance(thaw_value(document.metadata), Mapping) else "evidence_document_store"),
                content=raw,
                content_type=document.media_type,
                final_url=_text(thaw_value(document.metadata).get("final_url") if isinstance(thaw_value(document.metadata), Mapping) else document.source_url) or document.source_url,
                rendered=bool(document.rendered),
            )
            parser = self.pdf_parser if self._artifact_is_pdf(artifact) else self.html_parser
            parsed = parser.parse(artifact)
            if _text(parsed.document_hash).casefold() != _text(document.content_hash).casefold():
                raise ValueError("Parsed document hash does not match the immutable EvidenceDocument snapshot.")
            parsed.metadata = dict(parsed.metadata or {})
            parsed.metadata.setdefault("evidence_document_id", document.document_id)
            parsed.metadata.setdefault("source_attempt_id", document.source_attempt_id)
            parsed.metadata.setdefault("parser_version", document.parser_version)
            parsed.metadata.setdefault("raw_storage_reference", document.raw_storage_reference)
            parsed_source = with_source_attempt(
                fetch_result.source,
                SourceAttemptStatus.PARSED,
                operation="parse",
                provider=getattr(parser, "name", "document_parser"),
            )
            return SourceFetchResult(
                source=parsed_source,
                attempts=(*fetch_result.attempts, *parsed_source.attempts[before_attempt_count:]),
                evidence_document=document,
                evidence_documents=fetch_result.evidence_documents or (document,),
                document=parsed,
                discovered_sources=fetch_result.discovered_sources,
            )
        except Exception as error:
            failed = with_source_attempt(
                fetch_result.source,
                SourceAttemptStatus.EXHAUSTED,
                operation="parse",
                provider=_text(document.parser_version).split(":", 1)[0],
                error_type=type(error).__name__,
                error_message=str(error),
            )
            return SourceFetchResult(
                source=failed,
                attempts=(*fetch_result.attempts, *failed.attempts[before_attempt_count:]),
                evidence_document=document,
                evidence_documents=fetch_result.evidence_documents or (document,),
            )

    def fetch_source(
        self,
        source: EvidenceSource,
        *,
        manufacturer: str = "",
        deadline_monotonic: float | None = None,
    ) -> SourceFetchResult:
        """Compatibility orchestration: FETCH -> immutable snapshot -> PARSE.

        Identity binding, fact extraction, and proof are intentionally absent.
        Callers migrating incrementally may use :meth:`fetch_evidence_source` and
        :meth:`parse_evidence_document` separately.
        """
        fetched = self.fetch_evidence_source(
            source,
            manufacturer=_text(manufacturer or source.manufacturer or source.publisher),
            deadline_monotonic=deadline_monotonic,
        )
        if fetched.evidence_document is None:
            return fetched
        parsed = self.parse_evidence_document(fetched, deadline_monotonic=deadline_monotonic)
        if parsed.document is None:
            return parsed

        # Browser fallback is another FETCH, not a parser side effect. Preserve the
        # static snapshot and create a second immutable snapshot for rendered bytes.
        evidence_documents = list(parsed.evidence_documents or (fetched.evidence_document,))
        if not fetched.evidence_document.rendered:
            try:
                raw = self.evidence_document_store.read_raw(fetched.evidence_document)
                metadata = thaw_value(fetched.evidence_document.metadata)
                artifact = FetchArtifact(
                    url=fetched.evidence_document.source_url,
                    provider=_text(metadata.get("fetch_provider") if isinstance(metadata, Mapping) else "evidence_document_store"),
                    content=raw,
                    content_type=fetched.evidence_document.media_type,
                    final_url=_text(metadata.get("final_url") if isinstance(metadata, Mapping) else fetched.evidence_document.source_url) or fetched.evidence_document.source_url,
                    rendered=False,
                )
                needs_browser = self._needs_browser(artifact, parsed.document)
            except Exception:
                needs_browser = False
            if needs_browser and self.browser_provider is not None:
                rendered_fetch = self.fetch_evidence_source(
                    parsed.source,
                    manufacturer=_text(manufacturer or source.manufacturer or source.publisher),
                    deadline_monotonic=deadline_monotonic,
                    force_browser=True,
                )
                if rendered_fetch.evidence_document is not None:
                    evidence_documents.append(rendered_fetch.evidence_document)
                    rendered_parse = self.parse_evidence_document(rendered_fetch, deadline_monotonic=deadline_monotonic)
                    if rendered_parse.document is not None:
                        parsed = rendered_parse

        document = parsed.document
        linked_sources: list[EvidenceSource] = []
        if document is not None and document.document_type == "html" and source.authority is SourceAuthority.MANUFACTURER:
            source_host = _host(source.url)
            for link in document.links:
                url = _text(link.get("url"))
                label = _text(link.get("label"))
                if not url or not source_host or not _same_domain(url, source_host):
                    continue
                if not (
                    urllib.parse.urlparse(url).path.casefold().endswith(".pdf")
                    or re.search(r"datasheet|manual|technical|document|download|spec|ordering", f"{url} {label}", re.I)
                ):
                    continue
                linked_type = infer_source_type(
                    url,
                    title=label,
                    authority=SourceAuthority.MANUFACTURER,
                    provider="manufacturer_html_link",
                )
                linked = source_from_legacy({
                    "source_url": url,
                    "source_type": linked_type.value,
                    "authority": "manufacturer",
                    "manufacturer": source.manufacturer or source.publisher,
                    "domain_trusted": True,
                    "expected_claims": list(expected_claims_for(linked_type.value)),
                    "discovery_method": SourceDiscoveryMethod.MANUFACTURER_LINK.value,
                    "source_provider": "manufacturer_html_link",
                    "fetch_status": "not_fetched",
                }, default_manufacturer=source.manufacturer or source.publisher)
                if linked is not None:
                    linked_sources.append(linked)
        return SourceFetchResult(
            source=parsed.source,
            attempts=parsed.attempts,
            evidence_document=parsed.evidence_document,
            evidence_documents=tuple(dict.fromkeys(evidence_documents)),
            document=document,
            discovered_sources=tuple(rank_sources(None, linked_sources)),
        )

    def research(
        self,
        material: Mapping[str, Any],
        documentation: Mapping[str, Any],
        *,
        manufacturer_domain: str = "",
        search_mode: str | SearchMode | None = None,
        max_results: int = 24,
        deadline_monotonic: float | None = None,
    ) -> ResearchResult:
        manufacturer = _text(documentation.get("manufacturer") or material.get("manufacturer"))
        identity = _text(
            documentation.get("mpn") or material.get("mpn") or material.get("product_code")
            or material.get("exact_part") or material.get("name")
        )
        domain = _text(manufacturer_domain or material.get("manufacturer_domain")).casefold().strip(".")
        mode = self._mode(search_mode or self.search_mode)
        result = ResearchResult(manufacturer=manufacturer, identity=identity, search_mode=mode.value, manufacturer_domain=domain)
        result.timings_ms = {
            "provider_time_ms": 0,
            "fetch_time_ms": 0,
            "browser_time_ms": 0,
            "parsing_time_ms": 0,
            "llm_time_ms": 0,
        }
        # In AUTO mode reserve a small tail of each component deadline for the
        # public-search fallback. Previously manufacturer crawling/fetches and
        # distributor providers could consume the entire per-part budget before
        # general search was even attempted, making the fallback mostly nominal.
        general_search_reserve_seconds = 0.0
        if deadline_monotonic is not None and mode == SearchMode.AUTO and self.general_search_provider is not None:
            try:
                configured_reserve = float(os.getenv("SCHEMATIC_EVIDENCE_GENERAL_SEARCH_RESERVE_SECONDS", "6"))
            except (TypeError, ValueError):
                configured_reserve = 6.0
            initial_remaining = max(0.0, float(deadline_monotonic) - time.monotonic())
            general_search_reserve_seconds = max(0.0, min(configured_reserve, max(0.0, initial_remaining * 0.35)))
        pre_search_deadline = deadline_monotonic
        if deadline_monotonic is not None and general_search_reserve_seconds > 0.0:
            pre_search_deadline = max(
                time.monotonic() + 0.25,
                float(deadline_monotonic) - general_search_reserve_seconds,
            )
        if not identity:
            result.attempts.append({"stage": "identity", "status": "missing"})
            return result

        def deadline_open(stage: str) -> bool:
            remaining = self._remaining_deadline_seconds(deadline_monotonic)
            if remaining is None or remaining > 0.25:
                return True
            marker = {
                "stage": stage,
                "status": "budget_exhausted",
                "retryable": True,
                "terminal_failure_reason": "FETCH_TIMEOUT",
                "HTTP_status_error": "ResearchDeadlineExceeded",
            }
            if not result.attempts or result.attempts[-1] != marker:
                result.attempts.append(marker)
            return False

        if not deadline_open("hardware_evidence_research"):
            return result
        for provider in (self.local_cache_provider, self.approved_reference_provider):
            if provider is None:
                continue
            if not deadline_open(provider.name):
                break
            provider_started = time.monotonic()
            try:
                self._add_hits(
                    result.hits,
                    self._discover_with_deadline(
                        provider, identity=identity, manufacturer=manufacturer, domain=domain,
                        material=material, documentation=documentation, deadline_monotonic=deadline_monotonic,
                    ),
                    manufacturer=manufacturer,
                )
                result.attempts.append({"stage": provider.name, "status": "ok"})
            except Exception as error:
                result.attempts.append({"stage": provider.name, "status": "error", **_safe_error_fields(error)})
            finally:
                result.timings_ms["provider_time_ms"] += max(0, int((time.monotonic() - provider_started) * 1000))

        documents: list[ParsedDocument] = []
        fetch_seen: set[str] = set()
        linked_hits: list[ResearchHit] = []

        def inspect_official_hits(*, fetch_deadline: float | None = None) -> None:
            # Search hits are only discovery. Fetch/parse only URLs whose host has
            # already been established as the manufacturer's domain.
            official_candidates = [
                item for item in result.hits
                if item.authority_tier == SourceAuthorityTier.MANUFACTURER_TECHNICAL.value
                or (domain and _same_domain(item.url, domain))
            ]
            for hit in official_candidates[:max_results]:
                if hit.url in fetch_seen:
                    continue
                fetch_seen.add(hit.url)
                try:
                    effective_deadline = deadline_monotonic if fetch_deadline is None else fetch_deadline
                    self._check_deadline(effective_deadline, "official source fetch")
                    parsed = self._fetch_parse(
                        hit.url, manufacturer=manufacturer, timings_ms=result.timings_ms,
                        deadline_monotonic=effective_deadline,
                    )
                    if parsed is None:
                        continue
                    documents.append(parsed)
                    result.attempts.append({
                        "stage": "fetch_parse", "status": "ok", "provider": hit.provider,
                        "url": hit.url, "document_type": parsed.document_type, "rendered": parsed.rendered,
                    })
                    if parsed.document_type == "html":
                        for link in parsed.links:
                            url = _text(link.get("url"))
                            label = _text(link.get("label"))
                            if not url or not domain or not _same_domain(url, domain):
                                continue
                            if not (
                                urllib.parse.urlparse(url).path.casefold().endswith(".pdf")
                                or re.search(r"datasheet|manual|technical|document|download|spec", f"{url} {label}", re.I)
                            ):
                                continue
                            linked_hits.append(ResearchHit(
                                url=url, provider="manufacturer_html_link", title=label,
                                authority_tier=SourceAuthorityTier.MANUFACTURER_TECHNICAL.value,
                                discovery_kind="linked_document",
                            ))
                except Exception as error:
                    result.attempts.append({
                        "stage": "fetch_parse", "status": "error", "provider": hit.provider,
                        "url": hit.url, **_safe_error_fields(error),
                    })

        def document_matches_identity(document: ParsedDocument) -> bool:
            terms = list(dict.fromkeys(_identity_terms(identity)))
            if not terms:
                return False
            metadata_text = " ".join(
                _text(value)
                for key, value in document.metadata.items()
                if key in {"product_name", "mpn", "sku", "manufacturer", "family", "model"}
            )
            corpus = f"{document.text} {metadata_text}".casefold()
            compact = re.sub(r"[^a-z0-9]+", "", corpus)
            exact = re.sub(r"[^a-z0-9]+", "", identity.casefold())
            if exact and len(exact) >= 4 and exact in compact:
                return True
            matched = sum(1 for term in terms if term in corpus)
            return matched >= min(2, len(terms))

        def has_identity_match() -> bool:
            return any(document_matches_identity(document) for document in documents)

        # Fast path: verified cache/reference/known authoritative URLs are fetched
        # before crawling a site or querying any external discovery provider.
        inspect_official_hits(fetch_deadline=pre_search_deadline)

        if (
            not has_identity_match()
            and self.manufacturer_discovery_provider is not None
            and domain
            and deadline_open("manufacturer_site_discovery")
        ):
            provider_started = time.monotonic()
            try:
                self._add_hits(
                    result.hits,
                    self._discover_with_deadline(
                        self.manufacturer_discovery_provider,
                        identity=identity, manufacturer=manufacturer, domain=domain,
                        material=material, documentation=documentation,
                        deadline_monotonic=pre_search_deadline,
                    ),
                    manufacturer=manufacturer,
                )
                result.attempts.append({"stage": self.manufacturer_discovery_provider.name, "status": "ok"})
            except Exception as error:
                result.attempts.append({"stage": self.manufacturer_discovery_provider.name, "status": "error", **_safe_error_fields(error)})
            finally:
                result.timings_ms["provider_time_ms"] += max(0, int((time.monotonic() - provider_started) * 1000))
            inspect_official_hits(fetch_deadline=pre_search_deadline)

        # Give public search one bounded, goal-directed turn before distributor
        # discovery. Search results remain discovery-only and still must resolve
        # to manufacturer-hosted content before promotion. This ordering ensures
        # a slow native/distributor provider cannot starve the fallback lane.
        attempted_search_queries: set[str] = set()

        def run_general_search(*, max_queries: int | None = None) -> None:
            if self.general_search_provider is None:
                return
            ran = 0
            for query in goal_directed_queries(identity, manufacturer, domain):
                if query in attempted_search_queries:
                    continue
                if max_queries is not None and ran >= max_queries:
                    break
                if not deadline_open("general_web_search"):
                    break
                attempted_search_queries.add(query)
                ran += 1
                provider_started = time.monotonic()
                try:
                    self._add_hits(
                        result.hits,
                        self._search_with_deadline(
                            self.general_search_provider, query, max_results=min(12, max_results),
                            deadline_monotonic=deadline_monotonic,
                        ),
                        manufacturer=manufacturer,
                    )
                    result.attempts.append({"stage": "general_web_search", "status": "ok", "query": query[:240]})
                except Exception as error:
                    result.attempts.append({
                        "stage": "general_web_search", "status": "error", "query": query[:240],
                        **_safe_error_fields(error),
                    })
                finally:
                    result.timings_ms["provider_time_ms"] += max(0, int((time.monotonic() - provider_started) * 1000))
                inspect_official_hits()
                if has_identity_match():
                    break

        if mode == SearchMode.AUTO and not has_identity_match() and self.general_search_provider is not None:
            run_general_search(max_queries=1)

        # Distributor/component databases are secondary discovery/corroboration.
        # Query them only when native manufacturer research did not already bind
        # the requested identity, and never treat their own pages as final
        # manufacturer authority.
        if not has_identity_match():
            for provider in self.distributor_providers:
                if not deadline_open(provider.name):
                    break
                provider_started = time.monotonic()
                try:
                    self._add_hits(
                        result.hits,
                        self._discover_with_deadline(
                            provider, identity=identity, manufacturer=manufacturer, domain=domain,
                            material=material, documentation=documentation,
                            deadline_monotonic=deadline_monotonic,
                        ),
                        manufacturer=manufacturer,
                    )
                    result.attempts.append({"stage": provider.name, "status": "ok"})
                except Exception as error:
                    result.attempts.append({"stage": provider.name, "status": "error", **_safe_error_fields(error)})
                finally:
                    result.timings_ms["provider_time_ms"] += max(0, int((time.monotonic() - provider_started) * 1000))
            inspect_official_hits()

        # Finish the goal-directed search set if the early bounded search did not
        # find an identity-bound manufacturer document. EXTERNAL mode runs the
        # complete search lane directly; AUTO resumes after its early one-query
        # fairness turn.
        should_external = mode == SearchMode.EXTERNAL or (mode == SearchMode.AUTO and not has_identity_match())
        if should_external and self.general_search_provider is not None:
            run_general_search()

        self._add_hits(result.hits, linked_hits, manufacturer=manufacturer)
        # Fetch a small bounded set of manufacturer-hosted linked PDFs so the
        # research service itself supports HTML → technical-document traversal.
        for hit in linked_hits[:4]:
            if hit.url in fetch_seen:
                continue
            if not deadline_open("linked_manufacturer_document_fetch"):
                break
            fetch_seen.add(hit.url)
            try:
                parsed = self._fetch_parse(
                    hit.url, manufacturer=manufacturer, timings_ms=result.timings_ms,
                    deadline_monotonic=deadline_monotonic,
                )
                if parsed:
                    documents.append(parsed)
                    result.attempts.append({
                        "stage": "linked_document_fetch", "status": "ok", "url": hit.url,
                        "document_type": parsed.document_type,
                    })
            except Exception as error:
                result.attempts.append({
                    "stage": "linked_document_fetch", "status": "error", "url": hit.url,
                    **_safe_error_fields(error),
                })

        result.documents = documents
        ranked_html = sorted(
            (doc for doc in documents if doc.document_type == "html" and (not domain or _same_domain(doc.url, domain)) and document_matches_identity(doc)),
            key=lambda doc: -_score_candidate(doc.url, doc.text, identity, is_pdf=False),
        )
        ranked_pdf = sorted(
            (doc for doc in documents if doc.document_type == "pdf" and (not domain or _same_domain(doc.url, domain)) and document_matches_identity(doc)),
            key=lambda doc: -_score_candidate(doc.url, doc.text, identity, is_pdf=True),
        )
        if ranked_html and _score_candidate(ranked_html[0].url, ranked_html[0].text, identity, is_pdf=False) > 0:
            result.manufacturer_product_url = ranked_html[0].url
        if ranked_pdf and _score_candidate(ranked_pdf[0].url, ranked_pdf[0].text, identity, is_pdf=True) > 0:
            result.datasheet_url = ranked_pdf[0].url
        return result
