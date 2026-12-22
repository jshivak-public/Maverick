from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys

import pytest

from electrical_design.authoritative_evidence_cache import AuthoritativeEvidenceCache
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService
import electrical_design.terminal_resolution as terminal_resolution_module
from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.part_state import merge_strongest_valid_state, reconcile_part_resolution_state, state_at_least
from test_hardware_evidence_research_promotion import _load_schematic_evidence_module


class _NoopNativeStore:
    def remember_verified(self, candidate, **kwargs):
        return None

    def remember_discovery(self, candidate, **kwargs):
        return None


class _ExplodingResearch:
    def research(self, *args, **kwargs):
        raise AssertionError("fresh authoritative cache must resolve before public/provider research")

    def cached_artifact(self, *args, **kwargs):
        raise AssertionError("fresh authoritative cache must not fetch cached research artifacts")


def _module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, revalidate_after_seconds: int = 3600):
    module = _load_schematic_evidence_module()
    registry = ManufacturerRegistry(tmp_path / "manufacturer_registry.json")
    registry.register_verified("Acme Semiconductor", "acme.example", trust_basis="verified_official_domain")
    cache = AuthoritativeEvidenceCache(
        tmp_path / "authoritative_evidence.json",
        revalidate_after_seconds=revalidate_after_seconds,
    )
    monkeypatch.setattr(module, "get_manufacturer_registry", lambda: registry)
    monkeypatch.setattr(module, "get_authoritative_evidence_cache", lambda: cache)
    monkeypatch.setattr(module, "get_native_evidence_store", lambda: _NoopNativeStore())
    monkeypatch.setattr(module, "_allow_distributor_evidence_lookup", lambda material: False)
    module.RESULT_CACHE = tmp_path / "results"
    module.DOCUMENT_CACHE = tmp_path / "documents"
    module.FACT_CACHE = tmp_path / "facts"
    for path in (module.RESULT_CACHE, module.DOCUMENT_CACHE, module.FACT_CACHE):
        path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SCHEMATIC_EVIDENCE_LLM_EXTRACTION", "0")
    return module, cache


def _pdf_material(mpn: str = "ACM32G0B1CBT6"):
    return {
        "id": "U1",
        "name": mpn,
        "manufacturer": "Acme Semiconductor",
        "mpn": mpn,
        "exact_part": mpn,
        "product_family": "ACM32G0B1",
        "implementation_level": "bare_ic",
        "package": "LQFP48",
        "documentation": {
            "manufacturer": "Acme Semiconductor",
            "mpn": mpn,
            "datasheet_url": "https://acme.example/docs/acm32g0b1-family.pdf",
        },
    }


def _family_pages(mpn: str = "ACM32G0B1CBT6"):
    return [{
        "page": 1,
        "text": (
            "Acme Semiconductor ACM32G0B1 family datasheet\n"
            "Ordering information\n"
            f"{mpn} LQFP48 48-pin orderable device\n"
            "Recommended operating supply 1.7 V to 3.6 V\n"
        ),
    }]


def test_exact_orderable_mpn_family_datasheet_flows_to_durable_evidence_record(tmp_path, monkeypatch):
    module, cache = _module(tmp_path, monkeypatch)
    material = _pdf_material()
    monkeypatch.setattr(module, "_manufacturer_documentation_lookup", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "_download_datasheet", lambda url: (tmp_path / "family.pdf", "sha256-family-v1"))
    monkeypatch.setattr(module, "_extract_pdf_pages", lambda path: _family_pages())

    resolved = module._resolve_single_material(material, allow_official_web_override=True, evidence_scope="identity_document")

    record = next(item for item in resolved["evidence_records"] if item.get("authority") == "manufacturer")
    assert record["identity_binding"] == "product_family_variant"
    assert record["mpn"] == "ACM32G0B1CBT6"
    assert record["product_family"] == "ACM32G0B1"
    assert record["family_relationship"]["proven"] is True
    assert record["family_relationship"]["orderable_variant"] == "ACM32G0B1CBT6"
    assert record["content_hash"] == "sha256-family-v1"
    assert "official_manufacturer_documentation" in record["promoted_proof_fields"]
    assert resolved["mpn"] == "ACM32G0B1CBT6"
    assert resolved["orderable_variant"] == "ACM32G0B1CBT6"
    cached = cache.lookup_exact(resolved)
    assert cached is not None
    assert cached["exact_identity"] == "ACM32G0B1CBT6"
    assert cached["family_relationship"]["proven"] is True


def test_unrelated_family_variant_is_rejected_and_not_cached(tmp_path, monkeypatch):
    module, cache = _module(tmp_path, monkeypatch)
    material = _pdf_material("ACM32G0B1CBT6")
    monkeypatch.setattr(module, "_manufacturer_documentation_lookup", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "_download_datasheet", lambda url: (tmp_path / "wrong.pdf", "sha256-wrong-family"))
    monkeypatch.setattr(
        module,
        "_extract_pdf_pages",
        lambda path: [{"page": 1, "text": "Acme Semiconductor ACM32G0B0 family datasheet\nOrdering ACM32G0B0CBT6 LQFP48"}],
    )

    resolved = module._resolve_single_material(material, allow_official_web_override=True, evidence_scope="identity_document")

    assert not [item for item in resolved.get("evidence_records", []) if item.get("authority") == "manufacturer"]
    assert resolved["evidence_resolution"]["status"] == "partial"
    assert cache.lookup_exact(material) is None
    diagnostics = resolved.get("evidence_attempt_diagnostics", [])
    assert any(item.get("terminal_failure_reason") == "IDENTITY_BINDING_FAILED" for item in diagnostics)


def test_official_manufacturer_html_page_is_hashed_promoted_and_cached(tmp_path, monkeypatch):
    module, cache = _module(tmp_path, monkeypatch)
    url = "https://acme.example/products/flight-module-x2"
    material = {
        "id": "MOD1",
        "name": "Flight Module X2",
        "exact_part": "Flight Module X2",
        "manufacturer": "Acme Semiconductor",
        "implementation_level": "external_device",
        "documentation": {
            "manufacturer": "Acme Semiconductor",
            "manufacturer_product_url": url,
        },
    }
    pages = [{
        "page": 1,
        "text": "Acme Semiconductor Flight Module X2\nSupply 5 V\nInterfaces UART and PWM\nConnector: GND, 5V, TX, RX",
    }]
    monkeypatch.setattr(module, "_manufacturer_documentation_lookup", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "_official_product_page_evidence_pages", lambda candidate_url: (deepcopy(pages), "html-x2-hash"))

    resolved = module._resolve_single_material(material, allow_official_web_override=True, evidence_scope="identity_document")

    record = next(item for item in resolved["evidence_records"] if item.get("authority") == "manufacturer")
    assert record["source_type"] == "manufacturer_product_page"
    assert record["source_url"] == url
    assert record["content_hash"] == "html-x2-hash"
    assert record["verified_domain"] is True
    assert record["identity_binding"] == "exact_product"
    assert resolved["evidence_resolution"]["status"] == "resolved"
    assert cache.lookup_exact(resolved) is not None


def test_official_document_and_working_facts_survive_later_network_outage(tmp_path, monkeypatch):
    module, cache = _module(tmp_path, monkeypatch, revalidate_after_seconds=0)
    url = "https://acme.example/products/flight-module-x2"
    material = {
        "id": "MOD1",
        "name": "Flight Module X2",
        "exact_part": "Flight Module X2",
        "manufacturer": "Acme Semiconductor",
        "implementation_level": "external_device",
        "documentation": {"manufacturer": "Acme Semiconductor", "manufacturer_product_url": url},
    }
    pages = [{
        "page": 1,
        "text": "Acme Semiconductor Flight Module X2\nSupply 5 V\nInterfaces UART and PWM\nConnector: GND, 5V, TX, RX",
    }]
    monkeypatch.setattr(module, "_manufacturer_documentation_lookup", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "_official_product_page_evidence_pages", lambda candidate_url: (deepcopy(pages), "html-x2-v1"))
    first = module._resolve_single_material(material, allow_official_web_override=True, evidence_scope="identity_document")
    first_record = next(item for item in first["evidence_records"] if item.get("authority") == "manufacturer")

    def outage(url):
        raise TimeoutError("manufacturer site timed out")

    monkeypatch.setattr(module, "_official_product_page_evidence_pages", outage)
    # The stale cache is reused first; revalidation then fails.  Existing proof
    # must remain authoritative and the cache must stay stale instead of being
    # silently renewed by the failed refresh.
    second = module._resolve_single_material(
        {"id": "MOD1", "exact_part": "Flight Module X2", "manufacturer": "Acme Semiconductor", "implementation_level": "external_device"},
        allow_official_web_override=True,
        evidence_scope="identity_document",
    )

    second_record = next(item for item in second["evidence_records"] if item.get("authority") == "manufacturer")
    assert second_record["evidence_id"] == first_record["evidence_id"]
    assert second_record["content_hash"] == "html-x2-v1"
    assert second["evidence_resolution"]["status"] == "resolved"
    assert second["authoritative_evidence_cache"]["cache_hit"] is True
    assert second["authoritative_evidence_cache"]["stale"] is True
    assert any(item.get("terminal_failure_reason") == "FETCH_TIMEOUT" for item in second.get("evidence_attempt_diagnostics", []))
    assert cache.lookup_exact(second)["stale"] is True


def test_strong_durable_state_cannot_regress_when_retry_times_out():
    prior = {
        "component_id": "U1",
        "manufacturer": "Acme Semiconductor",
        "mpn": "ACM32G0B1CBT6",
        "exact_part": "ACM32G0B1CBT6",
        "proof_state": "OFFICIAL_DOCUMENT_FOUND",
        "last_durable_proof_state": "OFFICIAL_DOCUMENT_FOUND",
        "part_resolution_state": "OFFICIAL_DOCUMENT_FOUND",
        "manufacturer_domain_trusted": True,
        "documentation": {"manufacturer": "Acme Semiconductor", "mpn": "ACM32G0B1CBT6", "datasheet_url": "https://acme.example/acm.pdf"},
        "evidence_records": [{
            "evidence_id": "manufacturer-evidence-1",
            "authority": "manufacturer",
            "manufacturer": "Acme Semiconductor",
            "mpn": "ACM32G0B1CBT6",
            "identity_binding": "exact_product",
            "verified_domain": True,
            "source_url": "https://acme.example/acm.pdf",
            "content_hash": "hash-1",
        }],
    }
    retry = {
        "component_id": "U1",
        "manufacturer": "Acme Semiconductor",
        "mpn": "ACM32G0B1CBT6",
        "exact_part": "ACM32G0B1CBT6",
        "evidence_attempt_diagnostics": [{"terminal_failure_reason": "FETCH_TIMEOUT", "retryable": True}],
    }
    merged = reconcile_part_resolution_state(retry, prior_record=prior, current_strategy="official_documentation_retrieval")
    assert merge_strongest_valid_state("OFFICIAL_DOCUMENT_FOUND", "IDENTITY_SELECTED") == "OFFICIAL_DOCUMENT_FOUND"
    assert merged["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"
    assert merged["last_durable_proof_state"] == "OFFICIAL_DOCUMENT_FOUND"


def test_fresh_cached_exact_part_resolves_without_public_lookup(tmp_path, monkeypatch):
    module, cache = _module(tmp_path, monkeypatch, revalidate_after_seconds=3600)
    url = "https://acme.example/products/flight-module-x2"
    material = {
        "id": "MOD1",
        "exact_part": "Flight Module X2",
        "manufacturer": "Acme Semiconductor",
        "implementation_level": "external_device",
        "documentation": {"manufacturer": "Acme Semiconductor", "manufacturer_product_url": url},
    }
    pages = [{"page": 1, "text": "Acme Semiconductor Flight Module X2\nSupply 5 V\nInterface UART"}]
    monkeypatch.setattr(module, "_manufacturer_documentation_lookup", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "_official_product_page_evidence_pages", lambda candidate_url: (deepcopy(pages), "html-x2-cache"))
    first = module._resolve_single_material(material, allow_official_web_override=True, evidence_scope="identity_document")
    assert cache.lookup_exact(first) is not None

    monkeypatch.setattr(module, "_hardware_evidence_research_service", lambda: _ExplodingResearch())
    monkeypatch.setattr(module, "_manufacturer_documentation_lookup", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("public lookup should not run")))
    monkeypatch.setattr(module, "_official_product_page_evidence_pages", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("fresh cached source should not refetch")))
    second = module._resolve_single_material(
        {"id": "MOD1", "exact_part": "Flight Module X2", "manufacturer": "Acme Semiconductor", "implementation_level": "external_device"},
        allow_official_web_override=True,
        evidence_scope="identity_document",
    )
    assert second["evidence_resolution"]["status"] == "resolved"
    assert second["authoritative_evidence_cache"]["cache_hit"] is True
    assert next(item for item in second["evidence_records"] if item.get("authority") == "manufacturer")["content_hash"] == "html-x2-cache"


def test_same_family_different_mpn_never_reuses_incompatible_terminal_cache(tmp_path):
    cache = AuthoritativeEvidenceCache(tmp_path / "authoritative.json", revalidate_after_seconds=3600)
    candidate_a = {
        "manufacturer": "Acme Semiconductor",
        "mpn": "ACM32G0B1CBT6",
        "exact_part": "ACM32G0B1CBT6",
        "product_family": "ACM32G0B1",
        "orderable_variant": "ACM32G0B1CBT6",
        "package": "LQFP48",
        "family_relationship": {
            "proven": True,
            "manufacturer": "Acme Semiconductor",
            "product_family": "ACM32G0B1",
            "orderable_variant": "ACM32G0B1CBT6",
            "mpn": "ACM32G0B1CBT6",
            "evidence_id": "ev-a",
            "content_hash": "family-hash",
        },
        "evidence_records": [{
            "evidence_id": "ev-a",
            "authority": "manufacturer",
            "manufacturer": "Acme Semiconductor",
            "mpn": "ACM32G0B1CBT6",
            "product_family": "ACM32G0B1",
            "orderable_variant": "ACM32G0B1CBT6",
            "identity_binding": "product_family_variant",
            "verified_domain": True,
            "source_url": "https://acme.example/family.pdf",
            "content_hash": "family-hash",
            "family_relationship": {
                "proven": True,
                "product_family": "ACM32G0B1",
                "orderable_variant": "ACM32G0B1CBT6",
                "mpn": "ACM32G0B1CBT6",
                "evidence_id": "ev-a",
                "content_hash": "family-hash",
            },
        }],
        "evidence": {
            "evidence_records": [],
            "package_pins": [{"pin": "1", "name": "VDD_A_ONLY"}],
        },
        "verified_physical_terminals": [{"physical_pin_number": "1", "pin_name": "VDD_A_ONLY"}],
    }
    assert cache.remember_verified(candidate_a) is not None
    assert cache.lookup_exact(candidate_a) is not None

    sibling = {
        "manufacturer": "Acme Semiconductor",
        "mpn": "ACM32G0B1KBT6",
        "exact_part": "ACM32G0B1KBT6",
        "product_family": "ACM32G0B1",
        "orderable_variant": "ACM32G0B1KBT6",
        "package": "LQFP32",
    }
    assert cache.lookup_exact(sibling) is None


def test_promoted_evidence_updates_durable_selected_part_in_production_orchestration(tmp_path, monkeypatch):
    module, _cache = _module(tmp_path, monkeypatch)
    url = "https://acme.example/docs/acm32g0b1.pdf"
    monkeypatch.setattr(module, "_manufacturer_documentation_lookup", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "_download_datasheet", lambda candidate_url: (tmp_path / "mcu.pdf", "mcu-hash-v1"))
    monkeypatch.setattr(
        module,
        "_extract_pdf_pages",
        lambda path: [{
            "page": 1,
            "text": (
                "Acme Semiconductor ACM32G0B1CBT6 Datasheet\n"
                "Recommended supply 1.8 V to 3.6 V\n"
                "42 PA9 USART1_TX alternate function\n"
                "43 PA10 USART1_RX alternate function"
            ),
        }],
    )
    previous = sys.modules.get("schematic_evidence")
    sys.modules["schematic_evidence"] = module
    try:
        service = PartResolutionService(
            provider=ExistingEvidenceProvider(),
            cache=NormalizedPartEvidenceCache(tmp_path / "part_cache"),
        )
        source = {
            "project_id": "evidence-durable-promotion",
            "system_revision_id": "evidence-durable-promotion:architecture:1",
            "components": [{
                "id": "mcu",
                "type": "IC",
                "component_form": "bare_ic",
                "manufacturer": "Acme Semiconductor",
                "mpn": "ACM32G0B1CBT6",
                "exact_part": "ACM32G0B1CBT6",
                "datasheet_url": url,
            }],
            "connections": [],
        }
        revision = service.resolve(source)
    finally:
        if previous is None:
            sys.modules.pop("schematic_evidence", None)
        else:
            sys.modules["schematic_evidence"] = previous

    assert revision["part_resolution_summary"]["resolved_component_ids"] == ["mcu"]
    selected = revision["selected_parts"][0]
    assert state_at_least(selected["proof_state"], "OFFICIAL_DOCUMENT_FOUND")
    record = next(item for item in selected["evidence_records"] if item.get("authority") == "manufacturer")
    assert record["content_hash"] == "mcu-hash-v1"
    assert "official_manufacturer_documentation" in record["promoted_proof_fields"]
    assert selected["authoritative_evidence_cache"]["cache_key"].startswith("authoritative_evidence:")
    assert selected["implementation_proof"]["checks"]["datasheet_or_official_documentation"] == "pass"

    # The dedicated terminal stage runs after document promotion. Its complete,
    # verified catalog augments the same exact-identity cache without refreshing
    # the source-document freshness clock.
    before_terminal_cache = _cache.lookup_exact(selected)
    assert before_terminal_cache is not None
    monkeypatch.setattr(terminal_resolution_module, "get_authoritative_evidence_cache", lambda: _cache)
    terminal_revision = terminal_resolution_module.resolve_revision_terminals(
        revision,
        components=source["components"],
        allow_provider_resolution=False,
    )
    terminal_selected = terminal_revision["selected_parts"][0]
    assert terminal_selected["verified_physical_terminals"]
    after_terminal_cache = _cache.lookup_exact(terminal_selected)
    assert after_terminal_cache is not None
    assert after_terminal_cache["verified_physical_terminals"]
    assert after_terminal_cache["cached_at"] == before_terminal_cache["cached_at"]
    assert after_terminal_cache["revalidate_after"] == before_terminal_cache["revalidate_after"]
