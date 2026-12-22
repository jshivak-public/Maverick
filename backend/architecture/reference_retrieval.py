"""Curated reference-architecture retrieval for production synthesis.

The production generator must not crawl arbitrary search results or copy a
schematic merely because it is public.  This module provides a reproducible,
source-controlled reference layer:

* only records in the curated manifest are eligible;
* live HTTP refresh is optional and restricted to approved HTTPS domains;
* fetched text is cached with a content hash and provenance;
* retrieval ranks topology-bearing references against the locked intent;
* generation receives compact topology contracts, not unbounded web pages.

The manifest can be expanded without changing architecture code.  A periodic
indexing job may refresh approved documents, while request-time generation uses
the local manifest/cache and therefore remains fast and reproducible.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import urlparse
from urllib.request import Request, urlopen


REFERENCE_INDEX_VERSION = "reference_architecture_index_v1"
DEFAULT_MANIFEST_PATH = Path(__file__).with_name("reference_sources.json")
DEFAULT_CACHE_DIR = Path(__file__).with_name(".reference_cache")
DEFAULT_MAX_DOCUMENT_BYTES = 6 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 12
DEFAULT_RESULT_LIMIT = 6

SOURCE_TRUST = {
    "manufacturer_reference_design": 1.00,
    "manufacturer_application_note": 0.97,
    "manufacturer_datasheet": 0.95,
    "standards_guidance": 0.95,
    "certified_open_source_hardware": 0.90,
    "open_source_hardware": 0.84,
    "maintained_engineering_repository": 0.78,
    "curated_pattern": 0.76,
    "engineering_publication": 0.68,
    "community_discovery": 0.50,
}

_LICENSE_BLOCKLIST = {
    "unknown_redistribution",
    "proprietary_copy_prohibited",
    "unlicensed_copy",
}

_TOKEN_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "build", "by", "create",
    "design", "for", "from", "in", "include", "into", "is", "it", "of",
    "on", "or", "should", "system", "that", "the", "this", "to", "use",
    "using", "with", "without", "must", "needs", "need", "select",
}


class ReferenceRetrievalError(RuntimeError):
    pass


class _VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self.parts: list[str] = []
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip += 1
        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg"} and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        text = re.sub(r"\s+", " ", str(data or "")).strip()
        if not text:
            return
        if self._in_title and not self.title:
            self.title = text[:300]
        self.parts.append(text)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return bool(default)
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _tokens(value: Any) -> set[str]:
    raw = " ".join(_flatten_text(value)).lower()
    tokens = {
        token for token in re.findall(r"[a-z0-9][a-z0-9+_.-]{1,40}", raw)
        if token not in _TOKEN_STOPWORDS
    }
    expansions: set[str] = set()
    aliases = {
        "mcu": {"microcontroller", "embedded"},
        "microcontroller": {"mcu", "embedded"},
        "fpv": {"drone", "quadcopter", "camera", "vtx"},
        "quadcopter": {"drone", "fpv"},
        "uart": {"serial"},
        "serial": {"uart"},
        "esc": {"motor", "driver", "propulsion"},
        "i2c": {"sda", "scl", "sensor_bus"},
        "usb-c": {"usb", "type-c", "cc"},
        "type-c": {"usb", "usb-c", "cc"},
        "elrs": {"expresslrs", "receiver", "crsf"},
        "expresslrs": {"elrs", "receiver", "crsf"},
    }
    for token in list(tokens):
        expansions.update(aliases.get(token, set()))
    return tokens | expansions


def _flatten_text(value: Any) -> list[str]:
    values: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in {"cache_hit", "cache_key", "content"}:
                continue
            values.extend(_flatten_text(item))
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            values.extend(_flatten_text(item))
    elif value not in (None, ""):
        values.append(str(value))
    return values


def _manifest_path(path: str | os.PathLike[str] | None = None) -> Path:
    configured = _text(path or os.getenv("ARCHITECTURE_REFERENCE_MANIFEST"))
    return Path(configured).expanduser().resolve() if configured else DEFAULT_MANIFEST_PATH


def _cache_dir(path: str | os.PathLike[str] | None = None) -> Path:
    configured = _text(path or os.getenv("ARCHITECTURE_REFERENCE_CACHE_DIR"))
    return Path(configured).expanduser().resolve() if configured else DEFAULT_CACHE_DIR


def load_reference_manifest(path: str | os.PathLike[str] | None = None) -> list[dict]:
    manifest_path = _manifest_path(path)
    if not manifest_path.exists():
        return []
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReferenceRetrievalError(f"Invalid reference manifest {manifest_path}: {exc}") from exc
    records = payload.get("references") if isinstance(payload, Mapping) else payload
    if not isinstance(records, list):
        raise ReferenceRetrievalError("Reference manifest must contain a references array.")
    normalized: list[dict] = []
    seen: set[str] = set()
    for raw in records:
        if not isinstance(raw, Mapping):
            continue
        record = normalize_reference_record(raw)
        reference_id = record.get("reference_id")
        if not reference_id or reference_id in seen:
            continue
        seen.add(reference_id)
        normalized.append(record)
    return normalized


def normalize_reference_record(raw: Mapping[str, Any]) -> dict:
    source_type = _text(raw.get("source_type")).lower() or "community_discovery"
    trust = raw.get("trust_score")
    try:
        trust_score = float(trust) if trust is not None else SOURCE_TRUST.get(source_type, 0.45)
    except (TypeError, ValueError):
        trust_score = SOURCE_TRUST.get(source_type, 0.45)
    trust_score = max(0.0, min(1.0, trust_score))
    record = {
        "reference_id": re.sub(r"[^a-z0-9_.-]+", "_", _text(raw.get("reference_id") or raw.get("id")).lower()).strip("_"),
        "title": _text(raw.get("title") or raw.get("name"))[:300],
        "publisher": _text(raw.get("publisher"))[:160],
        "source_type": source_type,
        "source_url": _text(raw.get("source_url") or raw.get("url"))[:2000],
        "license": _text(raw.get("license") or "reference_only")[:160],
        "approved": raw.get("approved") is True,
        "trust_score": trust_score,
        "summary": _text(raw.get("summary") or raw.get("description"))[:5000],
        "tags": sorted({_text(value).lower() for value in _list(raw.get("tags")) if _text(value)}),
        "domains": sorted({_text(value).lower() for value in _list(raw.get("domains")) if _text(value)}),
        "requirements_supported": deepcopy(_list(raw.get("requirements_supported"))),
        "topology_patterns": deepcopy(_list(raw.get("topology_patterns"))),
        "safety_rules": deepcopy(_list(raw.get("safety_rules"))),
        "support_component_rules": deepcopy(_list(raw.get("support_component_rules"))),
        "known_limitations": deepcopy(_list(raw.get("known_limitations"))),
        "required_corroboration": raw.get("required_corroboration") is not False,
        "retrieval_notes": _text(raw.get("retrieval_notes"))[:1600],
    }
    return record


def _approved_domain(record: Mapping[str, Any]) -> str:
    parsed = urlparse(_text(record.get("source_url")))
    return (parsed.hostname or "").lower().rstrip(".")


def _host_is_private(hostname: str) -> bool:
    if not hostname:
        return True
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".local"):
        return True
    try:
        for info in socket.getaddrinfo(hostname, None):
            address = info[4][0]
            ip = ipaddress.ip_address(address)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return True
    except (socket.gaierror, ValueError):
        return True
    return False


def validate_reference_url(record: Mapping[str, Any]) -> tuple[bool, str]:
    url = _text(record.get("source_url"))
    if not url:
        return False, "missing_url"
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return False, "https_required"
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname or _host_is_private(hostname):
        return False, "private_or_invalid_host"
    configured = {
        value.strip().lower().rstrip(".")
        for value in _text(os.getenv("ARCHITECTURE_REFERENCE_ALLOWED_DOMAINS")).split(",")
        if value.strip()
    }
    record_domains = {value.lower().rstrip(".") for value in _list(record.get("domains")) if _text(value)}
    allowed = configured | record_domains
    if allowed and not any(hostname == domain or hostname.endswith("." + domain) for domain in allowed):
        return False, "domain_not_approved"
    return True, ""


def _cache_file(reference_id: str, cache_dir: Path) -> Path:
    safe_id = re.sub(r"[^a-z0-9_.-]+", "_", reference_id.lower()).strip("_") or "reference"
    return cache_dir / f"{safe_id}.json"


def _read_cached_snapshot(reference_id: str, cache_dir: Path) -> dict:
    path = _cache_file(reference_id, cache_dir)
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _extract_pdf_text(content: bytes, max_chars: int) -> str:
    try:
        import fitz  # PyMuPDF
    except Exception:
        return ""
    try:
        document = fitz.open(stream=content, filetype="pdf")
        chunks: list[str] = []
        for page in document:
            chunks.append(page.get_text("text"))
            if sum(len(item) for item in chunks) >= max_chars:
                break
        return re.sub(r"\s+", " ", " ".join(chunks))[:max_chars].strip()
    except Exception:
        return ""


def _extract_document_text(content: bytes, content_type: str, max_chars: int) -> tuple[str, str]:
    content_type = content_type.lower()
    if "pdf" in content_type or content.startswith(b"%PDF"):
        return _extract_pdf_text(content, max_chars), ""
    decoded = content.decode("utf-8", errors="replace")
    parser = _VisibleTextParser()
    try:
        parser.feed(decoded)
    except Exception:
        pass
    visible = re.sub(r"\s+", " ", " ".join(parser.parts)).strip()
    return visible[:max_chars], parser.title


def refresh_reference_record(
    record: Mapping[str, Any],
    *,
    cache_dir: str | os.PathLike[str] | None = None,
    max_bytes: int = DEFAULT_MAX_DOCUMENT_BYTES,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    max_text_chars: int = 120_000,
) -> dict:
    normalized = normalize_reference_record(record)
    valid, reason = validate_reference_url(normalized)
    if not valid:
        return {"status": "skipped", "reason": reason, "reference": normalized}
    cache_path = _cache_dir(cache_dir)
    cache_path.mkdir(parents=True, exist_ok=True)
    request = Request(
        normalized["source_url"],
        headers={
            "User-Agent": "MaverickReferenceIndexer/1.0 (+curated engineering reference retrieval)",
            "Accept": "text/html,application/pdf,text/plain;q=0.9,*/*;q=0.1",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=max(1, int(timeout_seconds))) as response:
            content_type = _text(response.headers.get("Content-Type"))
            length_header = _text(response.headers.get("Content-Length"))
            if length_header and int(length_header) > max_bytes:
                raise ReferenceRetrievalError("Reference document exceeds configured byte limit.")
            content = response.read(max_bytes + 1)
            final_url = response.geturl()
            if len(content) > max_bytes:
                raise ReferenceRetrievalError("Reference document exceeds configured byte limit.")
    except Exception as exc:
        return {"status": "failed", "reason": type(exc).__name__, "message": str(exc), "reference": normalized}

    text, discovered_title = _extract_document_text(content, content_type, max_text_chars)
    digest = sha256(content).hexdigest()
    snapshot = {
        "index_version": REFERENCE_INDEX_VERSION,
        "reference_id": normalized["reference_id"],
        "source_url": normalized["source_url"],
        "final_url": final_url,
        "publisher": normalized.get("publisher"),
        "title": discovered_title or normalized.get("title"),
        "content_type": content_type,
        "retrieved_at": _utc_now(),
        "content_sha256": digest,
        "text": text,
        "text_length": len(text),
    }
    _cache_file(normalized["reference_id"], cache_path).write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"status": "refreshed", "reference": normalized, "snapshot": snapshot}


def refresh_reference_index(
    *,
    manifest_path: str | os.PathLike[str] | None = None,
    cache_dir: str | os.PathLike[str] | None = None,
    reference_ids: Sequence[str] | None = None,
) -> list[dict]:
    selected_ids = {_text(value) for value in (reference_ids or []) if _text(value)}
    results: list[dict] = []
    for record in load_reference_manifest(manifest_path):
        if not record.get("approved"):
            continue
        if selected_ids and record["reference_id"] not in selected_ids:
            continue
        results.append(refresh_reference_record(record, cache_dir=cache_dir))
    return results


def _reference_search_blob(record: Mapping[str, Any], snapshot: Mapping[str, Any]) -> str:
    topology = json.dumps(record.get("topology_patterns") or [], ensure_ascii=False)
    requirements = json.dumps(record.get("requirements_supported") or [], ensure_ascii=False)
    support = json.dumps(record.get("support_component_rules") or [], ensure_ascii=False)
    cached_text = _text(snapshot.get("text"))[:30_000]
    return " ".join([
        _text(record.get("title")), _text(record.get("publisher")), _text(record.get("summary")),
        " ".join(_list(record.get("tags"))), " ".join(_list(record.get("domains"))),
        topology, requirements, support, cached_text,
    ])


def _score_reference(query_tokens: set[str], record: Mapping[str, Any], snapshot: Mapping[str, Any]) -> tuple[float, dict]:
    search_tokens = _tokens(_reference_search_blob(record, snapshot))
    overlap = query_tokens & search_tokens
    coverage = len(overlap) / max(1, len(query_tokens))
    tag_tokens = _tokens(record.get("tags"))
    tag_overlap = len(query_tokens & tag_tokens) / max(1, len(tag_tokens)) if tag_tokens else 0.0
    topology_bonus = 0.10 if record.get("topology_patterns") else 0.0
    support_bonus = 0.05 if record.get("support_component_rules") else 0.0
    cache_bonus = 0.04 if snapshot.get("content_sha256") else 0.0
    trust = float(record.get("trust_score") or 0.0)
    score = (coverage * 0.56) + (tag_overlap * 0.15) + (trust * 0.19) + topology_bonus + support_bonus + cache_bonus
    if not overlap and query_tokens:
        score *= 0.35
    return score, {
        "query_overlap": sorted(overlap)[:32],
        "coverage": round(coverage, 4),
        "tag_overlap": round(tag_overlap, 4),
        "trust_score": trust,
        "cached": bool(snapshot.get("content_sha256")),
    }


def retrieve_reference_architectures(
    user_prompt: str,
    planning_context: Mapping[str, Any] | None = None,
    *,
    limit: int = DEFAULT_RESULT_LIMIT,
    manifest_path: str | os.PathLike[str] | None = None,
    cache_dir: str | os.PathLike[str] | None = None,
    exclude_reference_ids: Iterable[str] | None = None,
    live_refresh: bool | None = None,
) -> dict:
    """Retrieve a compact, provenance-preserving reference set.

    Request-time live refresh is disabled by default.  Enable it explicitly only
    for approved manifest URLs; the normal production path uses the periodically
    refreshed local cache.
    """
    records = load_reference_manifest(manifest_path)
    excluded = {_text(value) for value in (exclude_reference_ids or []) if _text(value)}
    cache_path = _cache_dir(cache_dir)
    refresh = _env_bool("ENABLE_LIVE_ARCHITECTURE_REFERENCE_REFRESH", False) if live_refresh is None else bool(live_refresh)
    query_payload = {"prompt": _text(user_prompt), "planning_context": planning_context or {}}
    query_tokens = _tokens(query_payload)
    candidates: list[dict] = []
    refresh_results: list[dict] = []

    for record in records:
        if not record.get("approved") or record.get("reference_id") in excluded:
            continue
        if _text(record.get("license")).lower() in _LICENSE_BLOCKLIST:
            continue
        snapshot = _read_cached_snapshot(record["reference_id"], cache_path)
        if refresh and record.get("source_url"):
            refreshed = refresh_reference_record(record, cache_dir=cache_path)
            refresh_results.append({
                "reference_id": record["reference_id"],
                "status": refreshed.get("status"),
                "reason": refreshed.get("reason"),
            })
            if refreshed.get("snapshot"):
                snapshot = refreshed["snapshot"]
        score, diagnostics = _score_reference(query_tokens, record, snapshot)
        # Trust alone must not make an unrelated document look relevant. A
        # common-system grounding decision requires at least one semantic/token
        # match to the locked request or planning contract.
        if query_tokens and not diagnostics.get("query_overlap"):
            continue
        if score <= 0.08:
            continue
        candidates.append({
            **deepcopy(record),
            "retrieval_score": round(score, 6),
            "match_diagnostics": diagnostics,
            "cached_evidence": {
                "retrieved_at": snapshot.get("retrieved_at"),
                "content_sha256": snapshot.get("content_sha256"),
                "content_type": snapshot.get("content_type"),
                "text_excerpt": _text(snapshot.get("text"))[:2400],
            } if snapshot else {},
        })

    candidates.sort(key=lambda item: (
        float(item.get("retrieval_score") or 0),
        float(item.get("trust_score") or 0),
        1 if item.get("topology_patterns") else 0,
    ), reverse=True)
    selected = candidates[: max(1, min(int(limit or DEFAULT_RESULT_LIMIT), 12))]
    evidence_backed_count = sum(
        1 for item in selected
        if (item.get("cached_evidence") or {}).get("content_sha256")
        and (item.get("cached_evidence") or {}).get("text_excerpt")
    )
    manifest_only_count = max(0, len(selected) - evidence_backed_count)
    high_authority_count = sum(
        1 for item in selected
        if float(item.get("trust_score") or 0) >= 0.84
        and item.get("source_type") not in {"community_discovery", "engineering_publication"}
    )
    strong_curated_count = sum(
        1 for item in selected
        if item.get("source_type") == "curated_pattern"
        and float(item.get("retrieval_score") or 0) >= 0.60
        and item.get("topology_patterns")
    )
    topology_reference_count = sum(1 for item in selected if item.get("topology_patterns"))
    return {
        "index_version": REFERENCE_INDEX_VERSION,
        "query_fingerprint": sha256(json.dumps(query_payload, sort_keys=True, default=str).encode("utf-8")).hexdigest(),
        "retrieved_at": _utc_now(),
        "reference_count": len(selected),
        "high_authority_count": high_authority_count,
        "evidence_backed_count": evidence_backed_count,
        "manifest_only_count": manifest_only_count,
        "topology_reference_count": topology_reference_count,
        "grounded": bool(
            selected
            and topology_reference_count
            and (high_authority_count or strong_curated_count)
        ),
        "references": selected,
        "refresh_results": refresh_results,
        "policy": {
            "curated_manifest_only": True,
            "live_refresh_enabled": refresh,
            "arbitrary_search_results_allowed": False,
            "copy_source_files_into_output": False,
            "require_deterministic_validation": True,
            "source_document_cache_required_for_production": True,
        },
    }


def compact_reference_context(bundle: Mapping[str, Any] | None, *, max_chars: int = 18_000) -> str:
    bundle = bundle if isinstance(bundle, Mapping) else {}
    compact_refs: list[dict] = []
    for item in _list(bundle.get("references")):
        if not isinstance(item, Mapping):
            continue
        compact_refs.append({
            "reference_id": item.get("reference_id"),
            "title": item.get("title"),
            "publisher": item.get("publisher"),
            "source_type": item.get("source_type"),
            "source_url": item.get("source_url"),
            "license": item.get("license"),
            "trust_score": item.get("trust_score"),
            "retrieval_score": item.get("retrieval_score"),
            "summary": item.get("summary"),
            "requirements_supported": item.get("requirements_supported") or [],
            "topology_patterns": item.get("topology_patterns") or [],
            "safety_rules": item.get("safety_rules") or [],
            "support_component_rules": item.get("support_component_rules") or [],
            "known_limitations": item.get("known_limitations") or [],
            "required_corroboration": item.get("required_corroboration") is not False,
            "evidence_excerpt": ((item.get("cached_evidence") or {}).get("text_excerpt") or "")[:1200],
            "evidence_hash": (item.get("cached_evidence") or {}).get("content_sha256"),
        })
    compact = {
        "index_version": bundle.get("index_version"),
        "query_fingerprint": bundle.get("query_fingerprint"),
        "grounded": bool(bundle.get("grounded")),
        "high_authority_count": int(bundle.get("high_authority_count") or 0),
        "evidence_backed_count": int(bundle.get("evidence_backed_count") or 0),
        "manifest_only_count": int(bundle.get("manifest_only_count") or 0),
        "references": compact_refs,
        "rules": [
            "Use references as constrained topology evidence, not as unquestioned truth.",
            "Do not copy unverified supplier pin numbers or ratings from summaries.",
            "Corroborate community references with manufacturer or standards evidence.",
            "Preserve reference IDs on derived components, connections, support parts, and decisions.",
            "Novel topology is proposed only when no retrieved pattern covers the requirement and remains subject to deterministic validation.",
        ],
    }
    raw = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if len(raw) <= max_chars:
        return raw
    for item in compact_refs:
        item["evidence_excerpt"] = ""
        item["summary"] = _text(item.get("summary"))[:600]
        item["topology_patterns"] = _list(item.get("topology_patterns"))[:3]
    raw = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    return raw[:max_chars]


def stamp_reference_provenance(architecture: Mapping[str, Any] | None, bundle: Mapping[str, Any] | None) -> dict:
    output = deepcopy(dict(architecture or {}))
    bundle = bundle if isinstance(bundle, Mapping) else {}
    references: list[dict] = []
    for item in _list(bundle.get("references")):
        if not isinstance(item, Mapping):
            continue
        references.append({
            "reference_id": item.get("reference_id"),
            "title": item.get("title"),
            "publisher": item.get("publisher"),
            "source_type": item.get("source_type"),
            "source_url": item.get("source_url"),
            "license": item.get("license"),
            "trust_score": item.get("trust_score"),
            "retrieval_score": item.get("retrieval_score"),
            "evidence_hash": (item.get("cached_evidence") or {}).get("content_sha256"),
            "retrieved_at": (item.get("cached_evidence") or {}).get("retrieved_at"),
        })
    output["reference_retrieval"] = {
        "index_version": bundle.get("index_version"),
        "query_fingerprint": bundle.get("query_fingerprint"),
        "grounded": bool(bundle.get("grounded")),
        "reference_count": len(references),
        "high_authority_count": int(bundle.get("high_authority_count") or 0),
        "evidence_backed_count": int(bundle.get("evidence_backed_count") or 0),
        "manifest_only_count": int(bundle.get("manifest_only_count") or 0),
        "references": references,
        "policy": deepcopy(bundle.get("policy") or {}),
    }
    output["reference_ids"] = [item["reference_id"] for item in references if item.get("reference_id")]
    return output
