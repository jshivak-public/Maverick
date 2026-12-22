"""Structured, secret-safe diagnostics for electrical evidence attempts."""
from __future__ import annotations

from copy import deepcopy
import re
import socket
import time
import urllib.error
import urllib.parse
from typing import Any, Iterable, Mapping, Sequence

EVIDENCE_FAILURE_CATEGORIES = {
    "IDENTITY_NOT_SELECTED",
    "MANUFACTURER_UNKNOWN",
    "SEARCH_NO_RESULTS",
    "OFFICIAL_SOURCE_NOT_FOUND",
    "FETCH_TIMEOUT",
    "FETCH_FORBIDDEN",
    "FETCH_NOT_FOUND",
    "DYNAMIC_PAGE_REQUIRED",
    "BROWSER_UNAVAILABLE",
    "DOCUMENT_PARSE_FAILED",
    "IDENTITY_BINDING_FAILED",
    "EVIDENCE_RECORD_REJECTED",
    "FACT_EXTRACTION_INCOMPLETE",
    "INTERFACE_FACTS_MISSING",
    "RATING_FACTS_MISSING",
    "TERMINAL_FACTS_MISSING",
    "PRODUCT_SELECTION_REQUIRED",
    "SOURCE_AUTHORITY_INSUFFICIENT",
    "PROVIDER_EXHAUSTED",
}

_DIAGNOSTIC_FIELDS = (
    "component_id", "selected_identity", "manufacturer", "required_proof_field",
    "action_attempted", "provider", "query", "candidate_url", "source_domain",
    "expected_authority", "HTTP_status_error", "fetch_success", "document_type",
    "parse_success", "document_hash_created", "extracted_fact_count",
    "identity_binding_result", "EvidenceRecord_created", "EvidenceRecord_rejection_reason",
    "proof_field_promoted", "retryable", "terminal_failure_reason", "elapsed_ms",
)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).lower()).strip("_")


def _list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def safe_candidate_url(value: Any) -> str:
    """Return a diagnostic URL with credentials/query/fragment removed."""
    raw = _text(value)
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


def source_domain(value: Any) -> str:
    url = safe_candidate_url(value)
    if not url:
        return ""
    return (urllib.parse.urlparse(url).hostname or "").casefold().strip(".")


def new_evidence_attempt_diagnostic(**values: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "component_id": "",
        "selected_identity": "",
        "manufacturer": "",
        "required_proof_field": "",
        "action_attempted": "",
        "provider": "",
        "query": "",
        "candidate_url": "",
        "source_domain": "",
        "expected_authority": "manufacturer",
        "HTTP_status_error": "",
        "fetch_success": None,
        "document_type": "",
        "parse_success": None,
        "document_hash_created": False,
        "extracted_fact_count": 0,
        "identity_binding_result": "",
        "EvidenceRecord_created": False,
        "EvidenceRecord_rejection_reason": "",
        "proof_field_promoted": False,
        "retryable": False,
        "terminal_failure_reason": "",
        "elapsed_ms": 0,
    }
    for key in _DIAGNOSTIC_FIELDS:
        if key in values:
            record[key] = deepcopy(values[key])
    record["component_id"] = _text(record["component_id"])
    record["selected_identity"] = _text(record["selected_identity"])
    record["manufacturer"] = _text(record["manufacturer"])
    record["required_proof_field"] = _text(record["required_proof_field"])
    record["action_attempted"] = _text(record["action_attempted"])
    record["provider"] = _text(record["provider"])
    record["query"] = _text(record["query"])[:300]
    record["candidate_url"] = safe_candidate_url(record["candidate_url"])
    record["source_domain"] = _text(record["source_domain"]) or source_domain(record["candidate_url"])
    record["expected_authority"] = _text(record["expected_authority"]) or "manufacturer"
    record["HTTP_status_error"] = _text(record["HTTP_status_error"])[:300]
    record["document_type"] = _text(record["document_type"])
    record["identity_binding_result"] = _text(record["identity_binding_result"])
    record["EvidenceRecord_rejection_reason"] = _text(record["EvidenceRecord_rejection_reason"])[:500]
    failure = _text(record["terminal_failure_reason"]).upper()
    record["terminal_failure_reason"] = failure if failure in EVIDENCE_FAILURE_CATEGORIES else failure
    try:
        record["extracted_fact_count"] = max(0, int(record["extracted_fact_count"] or 0))
    except (TypeError, ValueError):
        record["extracted_fact_count"] = 0
    try:
        record["elapsed_ms"] = max(0, int(record["elapsed_ms"] or 0))
    except (TypeError, ValueError):
        record["elapsed_ms"] = 0
    for key in ("document_hash_created", "EvidenceRecord_created", "proof_field_promoted", "retryable"):
        record[key] = bool(record[key])
    if record["fetch_success"] is not None:
        record["fetch_success"] = bool(record["fetch_success"])
    if record["parse_success"] is not None:
        record["parse_success"] = bool(record["parse_success"])
    return record


def error_diagnostic_details(error: BaseException) -> tuple[str, bool, str]:
    """Map fetch/provider exceptions to a public diagnostic, retryability, category."""
    if isinstance(error, urllib.error.HTTPError):
        status = int(getattr(error, "code", 0) or 0)
        if status == 403:
            return "HTTP 403", False, "FETCH_FORBIDDEN"
        if status == 404:
            return "HTTP 404", False, "FETCH_NOT_FOUND"
        if status in {408, 425, 429, 500, 502, 503, 504}:
            return f"HTTP {status}", True, "FETCH_TIMEOUT" if status in {408, 504} else "PROVIDER_EXHAUSTED"
        return f"HTTP {status}" if status else type(error).__name__, status >= 500, "PROVIDER_EXHAUSTED"
    reason = getattr(error, "reason", None)
    timeout_like = isinstance(error, (TimeoutError, socket.timeout)) or isinstance(reason, (TimeoutError, socket.timeout))
    text = _text(error).casefold()
    if timeout_like or "timed out" in text or "timeout" in text or "deadline" in text:
        return type(error).__name__, True, "FETCH_TIMEOUT"
    if "403" in text or "forbidden" in text:
        return "HTTP 403", False, "FETCH_FORBIDDEN"
    if "404" in text or "not found" in text:
        return "HTTP 404", False, "FETCH_NOT_FOUND"
    if "headless browser unavailable" in text or "chromium_binary_missing" in text or "python_package_missing" in text:
        return type(error).__name__, False, "BROWSER_UNAVAILABLE"
    if "javascript" in text or "dynamic page" in text or "enable js" in text:
        return type(error).__name__, False, "DYNAMIC_PAGE_REQUIRED"
    if "not a pdf" in text or "cannot open" in text or "parse" in text and "document" in text:
        return type(error).__name__, False, "DOCUMENT_PARSE_FAILED"
    return type(error).__name__, True, "PROVIDER_EXHAUSTED"


def count_extracted_facts(record: Mapping[str, Any]) -> int:
    count = 0
    evidence = record.get("evidence") if isinstance(record.get("evidence"), Mapping) else record
    for key in (
        "ratings", "key_ratings", "specifications", "electrical_characteristics", "verified_ratings",
        "interfaces", "package_pins", "pinout", "external_pads", "external_connectors",
        "external_terminal_labels", "connector_terminals", "pigtail_terminals", "verified_physical_terminals",
    ):
        value = evidence.get(key) if isinstance(evidence, Mapping) else None
        if isinstance(value, Mapping):
            count += len(value)
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            count += len(value)
    return count


def _proof_task_tokens_for_field(required_field: Any) -> set[str]:
    field = _token(required_field)
    if field in {"exact_product_identity", "stable_product_identity", "stable_identity"}:
        return {"select_exact_product", "product_selection", "candidate_discovery", "propose_product_candidates", "search_candidates"}
    if field == "manufacturer":
        return {"verify_manufacturer", "manufacturer_verification", "search_manufacturer_candidates"}
    if field in {"datasheet_or_official_documentation", "official_manufacturer_documentation", "authoritative_device_documentation", "authoritative_electrical_source"}:
        return {"find_official_document", "fetch_document", "bind_document_identity", "official_documentation_retrieval", "authoritative_source_discovery"}
    if field in {"verified_electrical_interface", "concrete_interface_contract", "interfaces", "interface_facts"}:
        return {"extract_interface", "resolve_interface_evidence", "interface_evidence_retrieval"}
    if field in {"verified_ratings", "ratings", "rating_facts"}:
        return {"extract_ratings", "resolve_rating_evidence", "rating_evidence_retrieval"}
    if "terminal" in field or "pin" in field or "connector" in field:
        return {"extract_terminals", "resolve_terminal_evidence", "terminal_evidence_retrieval", "hydrate_physical_terminals"}
    if field == "evidence":
        return {
            "find_official_document", "fetch_document", "bind_document_identity", "official_documentation_retrieval",
            "resolve_evidence", "authoritative_source_discovery", "extract_interface", "extract_ratings",
        }
    return set()


def _diagnostic_relevant_to_field(required_field: Any, raw: Mapping[str, Any]) -> bool:
    field = _token(required_field)
    raw_field = _token(raw.get("required_proof_field"))
    if raw_field:
        if raw_field == field:
            return True
        document_fields = {
            "evidence", "datasheet_or_official_documentation", "official_manufacturer_documentation",
            "authoritative_device_documentation", "authoritative_electrical_source",
        }
        if raw_field in document_fields and field in document_fields:
            return True
        interface_fields = {"verified_electrical_interface", "concrete_interface_contract", "interfaces", "interface_facts"}
        if raw_field in interface_fields and field in interface_fields:
            return True
        rating_fields = {"verified_ratings", "ratings", "rating_facts"}
        if raw_field in rating_fields and field in rating_fields:
            return True
        terminalish = lambda value: any(token in value for token in ("terminal", "pin", "connector"))
        if terminalish(raw_field) and terminalish(field):
            return True
        return False
    tokens = {
        _token(raw.get("proof_task")),
        _token(raw.get("operation")),
        _token(raw.get("action_attempted")),
        _token(raw.get("provider_method")),
    }
    tokens.discard("")
    allowed = _proof_task_tokens_for_field(field)
    if tokens & allowed:
        return True
    category = _text(raw.get("terminal_failure_reason")).upper()
    document_fields = {
        "evidence", "datasheet_or_official_documentation", "official_manufacturer_documentation",
        "authoritative_device_documentation", "authoritative_electrical_source",
    }
    if field in document_fields and category in {
        "SEARCH_NO_RESULTS", "OFFICIAL_SOURCE_NOT_FOUND", "FETCH_TIMEOUT", "FETCH_FORBIDDEN",
        "FETCH_NOT_FOUND", "DYNAMIC_PAGE_REQUIRED", "BROWSER_UNAVAILABLE", "DOCUMENT_PARSE_FAILED",
        "IDENTITY_BINDING_FAILED", "EVIDENCE_RECORD_REJECTED", "SOURCE_AUTHORITY_INSUFFICIENT",
    }:
        return True
    # Generic resolve_evidence is relevant to the broad evidence/document proof
    # only when a concrete official candidate URL already exists. It must not
    # turn a product-selection or rating-extraction gap into FETCH_TIMEOUT.
    if field in {"evidence", "official_manufacturer_documentation", "authoritative_electrical_source"} and "resolve_evidence" in tokens:
        return True
    return False


def _category_from_relevant_error(required_field: Any, errors: Sequence[Mapping[str, Any]]) -> str:
    for raw in reversed(list(errors or [])):
        if not _diagnostic_relevant_to_field(required_field, raw):
            continue
        category = _text(raw.get("terminal_failure_reason")).upper()
        if category in EVIDENCE_FAILURE_CATEGORIES:
            return category
        error_text = _text(raw.get("error") or raw.get("HTTP_status_error"))
        if error_text:
            _, _, inferred = error_diagnostic_details(RuntimeError(error_text))
            if inferred != "PROVIDER_EXHAUSTED" or raw.get("retry_exhausted") is True:
                return inferred
    return ""


def category_for_missing_proof(required_field: Any, candidate: Mapping[str, Any], *, provider_errors: Sequence[Mapping[str, Any]] = ()) -> str:
    field = _token(required_field)
    identity = _text(candidate.get("mpn") or candidate.get("product_code") or candidate.get("exact_part"))
    manufacturer = _text(candidate.get("manufacturer"))

    # Structural proof gaps outrank unrelated network errors. A battery that has
    # no selected product is PRODUCT_SELECTION_REQUIRED even if a prior URL fetch
    # elsewhere timed out.
    if not identity:
        return "PRODUCT_SELECTION_REQUIRED" if field in {"exact_product_identity", "stable_product_identity", "stable_identity", "evidence"} else "IDENTITY_NOT_SELECTED"
    if field == "manufacturer" and not manufacturer:
        return "MANUFACTURER_UNKNOWN"

    attempts = [item for item in _list(candidate.get("evidence_attempt_diagnostics")) if isinstance(item, Mapping)]
    category = _category_from_relevant_error(field, attempts)
    if category:
        return category
    category = _category_from_relevant_error(field, provider_errors)
    if category:
        return category

    if field in {"verified_electrical_interface", "concrete_interface_contract", "interfaces", "interface_facts"}:
        return "INTERFACE_FACTS_MISSING"
    if field in {"verified_ratings", "ratings", "rating_facts"}:
        return "RATING_FACTS_MISSING"
    if "terminal" in field or "pin" in field or "connector" in field:
        return "TERMINAL_FACTS_MISSING"
    if field in {"datasheet_or_official_documentation", "official_manufacturer_documentation", "authoritative_device_documentation", "authoritative_electrical_source"}:
        documentation = candidate.get("documentation") if isinstance(candidate.get("documentation"), Mapping) else {}
        url = _text(candidate.get("datasheet_url") or candidate.get("manufacturer_product_url") or documentation.get("datasheet_url") or documentation.get("manufacturer_product_url"))
        if url and candidate.get("manufacturer_domain_trusted") is not True:
            return "SOURCE_AUTHORITY_INSUFFICIENT"
        return "OFFICIAL_SOURCE_NOT_FOUND"
    if field == "evidence":
        return "EVIDENCE_RECORD_REJECTED" if candidate.get("evidence_records") else "OFFICIAL_SOURCE_NOT_FOUND"
    return "FACT_EXTRACTION_INCOMPLETE"


def proof_failure_diagnostics(candidate: Mapping[str, Any], *, component_id: str = "", provider_errors: Sequence[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:
    proof = candidate.get("implementation_proof") if isinstance(candidate.get("implementation_proof"), Mapping) else {}
    missing = [_text(item) for item in _list(proof.get("missing")) if _text(item)]
    identity = _text(candidate.get("mpn") or candidate.get("product_code") or candidate.get("exact_part"))
    manufacturer = _text(candidate.get("manufacturer"))
    attempts = [new_evidence_attempt_diagnostic(**dict(item)) for item in _list(candidate.get("evidence_attempt_diagnostics")) if isinstance(item, Mapping)]
    output: list[dict[str, Any]] = []
    for field in missing:
        related = [item for item in attempts if _diagnostic_relevant_to_field(field, item)]
        if related:
            item = deepcopy(related[-1])
            item["required_proof_field"] = field
            if not _text(item.get("terminal_failure_reason")):
                item["terminal_failure_reason"] = category_for_missing_proof(field, candidate, provider_errors=provider_errors)
        else:
            relevant_errors = [item for item in provider_errors if isinstance(item, Mapping) and _diagnostic_relevant_to_field(field, item)]
            latest_error = dict(relevant_errors[-1]) if relevant_errors else {}
            failure_category = category_for_missing_proof(field, candidate, provider_errors=provider_errors)
            item = new_evidence_attempt_diagnostic(
                component_id=component_id or candidate.get("component_id"),
                selected_identity=identity,
                manufacturer=manufacturer,
                required_proof_field=field,
                action_attempted=_text(latest_error.get("proof_task") or latest_error.get("operation")) or "proof_evaluation",
                provider=_text(candidate.get("source_provider")),
                query=_text(latest_error.get("query")) or identity,
                candidate_url=_text(candidate.get("datasheet_url") or candidate.get("manufacturer_product_url")),
                expected_authority="manufacturer",
                HTTP_status_error=_text(latest_error.get("HTTP_status_error")),
                fetch_success=False if failure_category in {"FETCH_TIMEOUT", "FETCH_FORBIDDEN", "FETCH_NOT_FOUND"} else None,
                extracted_fact_count=count_extracted_facts(candidate),
                retryable=latest_error.get("retryable") is True,
                terminal_failure_reason=failure_category,
            )
        output.append(new_evidence_attempt_diagnostic(**item))
    return output


def concise_evidence_diagnostic(label: str, diagnostics: Sequence[Mapping[str, Any]]) -> str:
    if not diagnostics:
        return ""
    item = diagnostics[-1]
    category = _text(item.get("terminal_failure_reason"))
    action = _text(item.get("action_attempted"))
    url = _text(item.get("candidate_url"))
    doc = _text(item.get("document_type"))
    if category == "PRODUCT_SELECTION_REQUIRED":
        return f"{label} — no exact product selected yet → product selection required"
    if category == "FETCH_TIMEOUT":
        source = "official document" if url else action or "evidence fetch"
        return f"{label} — {source} found → fetch timeout → fallback/retry eligible"
    if category == "FETCH_FORBIDDEN":
        return f"{label} — official {doc or 'source'} found → HTTP 403 → alternate official/mirror lane eligible"
    if category == "FETCH_NOT_FOUND":
        return f"{label} — candidate official source returned HTTP 404"
    if category == "BROWSER_UNAVAILABLE":
        return f"{label} — dynamic official source requires browser fallback, but Playwright/Chromium is unavailable"
    if category in {"INTERFACE_FACTS_MISSING", "RATING_FACTS_MISSING", "FACT_EXTRACTION_INCOMPLETE"}:
        return f"{label} — official document accepted → missing {_text(item.get('required_proof_field')) or 'fact'} extraction"
    if category == "IDENTITY_BINDING_FAILED":
        return f"{label} — document parsed → selected identity binding failed"
    if category == "EVIDENCE_RECORD_REJECTED":
        return f"{label} — document parsed → EvidenceRecord rejected"
    if category == "OFFICIAL_SOURCE_NOT_FOUND":
        return f"{label} — no authoritative manufacturer source found"
    return f"{label} — {category or action or 'evidence unresolved'}"


__all__ = [
    "EVIDENCE_FAILURE_CATEGORIES", "category_for_missing_proof", "concise_evidence_diagnostic",
    "count_extracted_facts", "error_diagnostic_details", "new_evidence_attempt_diagnostic",
    "proof_failure_diagnostics", "safe_candidate_url", "source_domain",
]
