from __future__ import annotations

from copy import deepcopy
import urllib.error

from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService


def _manufacturer_record(url: str, *, identity: str = "ACME123", facts=None):
    return {
        "evidence_id": "evidence:official:1",
        "authority": "manufacturer",
        "source_url": url,
        "content_hash": "a" * 64,
        "verified_domain": True,
        "identity_binding": "exact_product",
        "extracted_fact_types": list(facts or []),
    }


def _attempt(category: str = "", **overrides):
    value = {
        "component_id": "part",
        "selected_identity": "ACME123",
        "manufacturer": "Acme",
        "required_proof_field": "official_manufacturer_documentation",
        "action_attempted": "fetch_parse_bind_promote_official_pdf",
        "provider": "manufacturer",
        "query": "ACME123",
        "candidate_url": "https://acme.example/docs/ACME123.pdf?token=SECRET",
        "source_domain": "acme.example",
        "expected_authority": "manufacturer",
        "HTTP_status_error": "",
        "fetch_success": True,
        "document_type": "pdf",
        "parse_success": True,
        "document_hash_created": True,
        "extracted_fact_count": 3,
        "identity_binding_result": "exact_product",
        "EvidenceRecord_created": True,
        "EvidenceRecord_rejection_reason": "",
        "proof_field_promoted": True,
        "retryable": False,
        "terminal_failure_reason": category,
        "elapsed_ms": 12,
    }
    value.update(overrides)
    return value


class DiagnosticProvider:
    def __init__(self, evidence_result=None, *, manufacturer_candidates=None):
        self.evidence_result = evidence_result
        self.manufacturer_candidates = deepcopy(manufacturer_candidates or [])

    def normalize_identity(self, query, *, component=None, **_kwargs):
        return []

    def search_manufacturer_candidates(self, query, *, component=None, **_kwargs):
        return deepcopy(self.manufacturer_candidates)

    def propose_product_candidates(self, *args, **kwargs):
        return []

    def search_candidates(self, *args, **kwargs):
        return []

    def resolve_evidence(self, candidate, *, force=False):
        result = deepcopy(dict(candidate))
        if isinstance(self.evidence_result, BaseException):
            raise self.evidence_result
        if callable(self.evidence_result):
            return self.evidence_result(result)
        if isinstance(self.evidence_result, dict):
            result.update(deepcopy(self.evidence_result))
        return result


def _source(component):
    return {
        "project_id": "diagnostic-regression",
        "system_revision_id": "diagnostic-regression:architecture:1",
        "components": [component],
        "connections": [],
    }


def _run(tmp_path, component, provider):
    service = PartResolutionService(
        provider=provider,
        cache=NormalizedPartEvidenceCache(tmp_path / "part-cache"),
    )
    result = service.resolve(_source(component), allow_provider_search=True)
    selected = next(item for item in result["selected_parts"] if item["component_id"] == component["id"])
    summary_rows = result["part_resolution_summary"].get("evidence_diagnostics") or []
    return result, selected, summary_rows


def _bare_component():
    return {
        "id": "part",
        "label": "ACME123 MCU",
        "type": "IC",
        "component_form": "bare_ic",
        "implementation_class": "bare_ic",
        "manufacturer": "Acme",
        "mpn": "ACME123",
        "exact_part": "ACME123",
        "datasheet_url": "https://acme.example/docs/ACME123.pdf",
    }


def _failure_categories(result):
    unresolved = result["part_resolution_attempt"]["unresolved_parts"]
    assert len(unresolved) == 1
    return unresolved[0]["failure_categories"], unresolved[0]["evidence_attempt_diagnostics"]


def test_exact_mpn_url_successful_evidence_promotion(tmp_path):
    url = "https://acme.example/docs/ACME123.pdf"
    provider = DiagnosticProvider({
        "manufacturer_domain_trusted": True,
        "evidence_records": [_manufacturer_record(url)],
        "evidence": {"evidence_records": [_manufacturer_record(url)]},
        "evidence_attempt_diagnostics": [_attempt("", candidate_url=url)],
    })
    result, selected, summary = _run(tmp_path, _bare_component(), provider)

    assert result["part_resolution_status"] == "parts_resolved"
    assert selected["implementation_proof"]["complete"] is True
    assert selected["evidence_attempt_diagnostics"][-1]["EvidenceRecord_created"] is True
    assert selected["evidence_attempt_diagnostics"][-1]["proof_field_promoted"] is True
    assert summary == []


def test_pdf_timeout_has_fetch_timeout_diagnosis(tmp_path):
    provider = DiagnosticProvider(TimeoutError("manufacturer PDF fetch timed out"))
    result, _, _ = _run(tmp_path, _bare_component(), provider)
    categories, attempts = _failure_categories(result)
    assert "FETCH_TIMEOUT" in categories
    assert attempts[0]["retryable"] is True
    assert attempts[0]["fetch_success"] is False


def test_http_403_has_forbidden_diagnosis(tmp_path):
    error = urllib.error.HTTPError(
        "https://acme.example/docs/ACME123.pdf", 403, "Forbidden", {}, None
    )
    provider = DiagnosticProvider(error)
    result, _, _ = _run(tmp_path, _bare_component(), provider)
    categories, attempts = _failure_categories(result)
    assert "FETCH_FORBIDDEN" in categories
    assert attempts[0]["HTTP_status_error"] == "HTTP 403"
    assert attempts[0]["fetch_success"] is False


def test_html_parse_success_identity_binding_failure(tmp_path):
    component = _bare_component()
    component.pop("datasheet_url")
    component["manufacturer_product_url"] = "https://acme.example/products/ACME123"
    provider = DiagnosticProvider({
        "manufacturer_domain_trusted": True,
        "evidence_attempt_diagnostics": [_attempt(
            "IDENTITY_BINDING_FAILED", action_attempted="fetch_parse_bind_promote_official_html",
            candidate_url=component["manufacturer_product_url"], document_type="html",
            fetch_success=True, parse_success=True, document_hash_created=True,
            identity_binding_result="", EvidenceRecord_created=False,
            EvidenceRecord_rejection_reason="page identifies sibling ACME124", proof_field_promoted=False,
        )],
    })
    result, _, _ = _run(tmp_path, component, provider)
    categories, attempts = _failure_categories(result)
    assert "IDENTITY_BINDING_FAILED" in categories
    assert attempts[0]["parse_success"] is True
    assert attempts[0]["EvidenceRecord_created"] is False


def test_evidence_record_rejection_is_distinct(tmp_path):
    provider = DiagnosticProvider({
        "manufacturer_domain_trusted": True,
        "evidence_attempt_diagnostics": [_attempt(
            "EVIDENCE_RECORD_REJECTED", EvidenceRecord_created=False,
            EvidenceRecord_rejection_reason="authority contract rejected promotion",
            proof_field_promoted=False,
        )],
    })
    result, _, _ = _run(tmp_path, _bare_component(), provider)
    categories, attempts = _failure_categories(result)
    assert "EVIDENCE_RECORD_REJECTED" in categories
    assert attempts[0]["EvidenceRecord_rejection_reason"] == "authority contract rejected promotion"


def test_official_document_found_but_ratings_missing(tmp_path):
    url = "https://acme.example/products/Module-X"
    component = {
        "id": "part",
        "label": "Module-X external device",
        "type": "External Device",
        "component_form": "external_device",
        "implementation_class": "external_device",
        "manufacturer": "Acme",
        "exact_part": "Module-X",
        "manufacturer_product_url": url,
    }
    record = _manufacturer_record(url, identity="Module-X", facts=["electrical_interfaces"])
    provider = DiagnosticProvider({
        "manufacturer_domain_trusted": True,
        "evidence_records": [record],
        "evidence": {"evidence_records": [record], "interfaces": ["UART"]},
        "interfaces": ["UART"],
        "evidence_attempt_diagnostics": [_attempt(
            "RATING_FACTS_MISSING", selected_identity="Module-X", candidate_url=url,
            document_type="html", required_proof_field="verified_ratings",
            extracted_fact_count=1, EvidenceRecord_created=True, proof_field_promoted=False,
        )],
    })
    result, selected, _ = _run(tmp_path, component, provider)
    categories, _ = _failure_categories(result)
    assert selected["implementation_proof"]["missing"] == ["verified_ratings"]
    assert categories == ["RATING_FACTS_MISSING"]


def test_generic_product_requirement_requires_selection(tmp_path):
    component = {
        "id": "battery",
        "label": "4S LiPo requirement",
        "type": "Battery",
        "component_form": "external_device",
        "implementation_class": "external_device",
        "selection_constraints": {"nominal_voltage": "14.8 V", "chemistry": "LiPo"},
    }
    result, _, rows = _run(tmp_path, component, DiagnosticProvider())
    categories, attempts = _failure_categories(result)
    assert categories == ["PRODUCT_SELECTION_REQUIRED"]
    assert attempts[0]["required_proof_field"] == "exact_product_identity"
    assert rows[0]["failure_categories"] == ["PRODUCT_SELECTION_REQUIRED"]


def test_no_authoritative_source_found_is_not_provider_unavailable(tmp_path):
    provider = DiagnosticProvider({
        "evidence_attempt_diagnostics": [_attempt(
            "OFFICIAL_SOURCE_NOT_FOUND", fetch_success=None, parse_success=None,
            document_hash_created=False, EvidenceRecord_created=False, proof_field_promoted=False,
            action_attempted="official_manufacturer_documentation_lookup", candidate_url="",
        )],
    })
    result, _, rows = _run(tmp_path, _bare_component(), provider)
    categories, _ = _failure_categories(result)
    assert "OFFICIAL_SOURCE_NOT_FOUND" in categories
    assert "provider unavailable" not in rows[0]["final_unresolved_reason"].lower()


def test_diagnostic_url_strips_query_credentials_and_does_not_emit_headers(tmp_path):
    provider = DiagnosticProvider({
        "evidence_attempt_diagnostics": [_attempt(
            "FETCH_FORBIDDEN",
            candidate_url="https://user:pass@acme.example/docs/ACME123.pdf?token=TOPSECRET#frag",
            HTTP_status_error="HTTP 403",
            fetch_success=False,
        )],
    })
    result, _, _ = _run(tmp_path, _bare_component(), provider)
    _, attempts = _failure_categories(result)
    diagnostic = attempts[0]
    assert diagnostic["candidate_url"] == "https://acme.example/docs/ACME123.pdf"
    assert "TOPSECRET" not in repr(diagnostic)
    assert "pass" not in diagnostic["candidate_url"]
    assert not any("header" in key.lower() or "cookie" in key.lower() for key in diagnostic)
