from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import types

import pytest

import electrical_design.manufacturer_registry as registry_module
from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.implementation_proof import build_implementation_proof
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService
from electrical_design.realization import build_electrical_design_revision
from electrical_design.terminal_resolution import resolve_revision_terminals

from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module


MANUFACTURER = "Acme Instruments"
DOMAIN = "acme.example"


def _register_official(tmp_path: Path) -> ManufacturerRegistry:
    registry = ManufacturerRegistry(tmp_path / "manufacturer_registry.json")
    registry.register_verified(MANUFACTURER, DOMAIN, trust_basis="verified_official_domain")
    registry_module._DEFAULT_REGISTRY = registry
    return registry


def _module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _register_official(tmp_path)
    module = _load_schematic_evidence_module()
    module.MANUFACTURER_WEB_FALLBACK = False
    module.RESULT_CACHE = tmp_path / "results"
    module.DOCUMENT_CACHE = tmp_path / "documents"
    module.FACT_CACHE = tmp_path / "facts"
    for path in (module.RESULT_CACHE, module.DOCUMENT_CACHE, module.FACT_CACHE):
        path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SCHEMATIC_EVIDENCE_LLM_EXTRACTION", "0")
    return module


def _candidate_from_resolved(resolved: dict) -> dict:
    resolution = resolved.get("evidence_resolution") or {}
    documentation = resolved.get("documentation") or {}
    return {
        **deepcopy(resolved),
        "manufacturer": documentation.get("manufacturer") or resolved.get("manufacturer"),
        "implementation_level": resolved.get("implementation_level") or resolved.get("component_form") or "prebuilt_module",
        "datasheet_url": documentation.get("datasheet_url", ""),
        "manufacturer_product_url": documentation.get("manufacturer_product_url", ""),
        "official_product_url": documentation.get("manufacturer_product_url", ""),
        "manufacturer_domain_trusted": resolution.get("manufacturer_domain_trusted") is True,
        "manufacturer_domain": resolution.get("manufacturer_domain", ""),
        "manufacturer_trust_basis": resolution.get("manufacturer_trust_basis", ""),
        "evidence_revision": resolution.get("evidence_revision", ""),
        "evidence_records": deepcopy(resolved.get("evidence_records") or []),
    }


def _official_record(*, identity: str = "SignalBridge X200", source_url: str = "https://acme.example/products/signalbridge-x200") -> dict:
    return {
        "evidence_id": "manufacturer_evidence_test_x200",
        "source_type": "manufacturer_product_page",
        "source_url": source_url,
        "source_domain": DOMAIN,
        "authority": "manufacturer",
        "manufacturer": MANUFACTURER,
        "product_family": "SignalBridge",
        "exact_product": identity,
        "mpn": "X200",
        "document_title": f"{identity} official documentation",
        "verified_domain": True,
        "identity_binding": "exact_product",
        "extracted_fact_types": ["electrical_ratings", "electrical_interfaces"],
        "retrieval_timestamp": "2026-08-09T20:00:00+00:00",
        "content_hash": "sha256:x200-official",
    }


def test_a_exact_commercial_module_trusted_official_html_promotes_manufacturer_evidence(tmp_path, monkeypatch):
    module = _module(tmp_path, monkeypatch)
    url = "https://acme.example/products/signalbridge-x200"
    html = b"<html><body><h1>SignalBridge X200</h1><p>Input 9 V to 24 V. Max current 1.5 A. UART interface. Dimensions 30 mm x 20 mm.</p></body></html>"
    module._http_bytes = lambda *args, **kwargs: (html, {"Content-Type": "text/html"})

    resolved = module._resolve_single_material({
        "id": "bridge",
        "type": "Communication Module",
        "component_form": "prebuilt_module",
        "implementation_level": "prebuilt_module",
        "manufacturer": MANUFACTURER,
        "exact_part": "SignalBridge X200",
        "product_code": "X200",
        "manufacturer_product_url": url,
    })

    records = resolved["evidence"]["evidence_records"]
    assert len(records) == 1
    assert records[0]["authority"] == "manufacturer"
    assert records[0]["verified_domain"] is True
    assert records[0]["identity_binding"] == "exact_product"
    assert records[0]["source_type"] == "manufacturer_product_page"
    assert records[0]["source_url"] == url
    assert resolved["evidence"]["supply_ranges"]
    assert resolved["evidence"]["current_ratings"]
    assert resolved["evidence"]["mechanical_dimensions"]
    assert {"electrical_ratings", "mechanical_dimensions"}.issubset(set(records[0]["extracted_fact_types"]))
    proof = build_implementation_proof(_candidate_from_resolved(resolved))
    assert proof["checks"]["official_manufacturer_documentation"] == "pass"
    assert proof["checks"]["evidence"] == "pass"
    assert proof["complete"] is True


def test_b_exact_module_official_pdf_manual_promotes_manufacturer_evidence(tmp_path, monkeypatch):
    module = _module(tmp_path, monkeypatch)
    url = "https://acme.example/manuals/powercontrol-m42-manual.pdf"
    module._download_datasheet = lambda _url: (tmp_path / "manual.pdf", "sha256:m42-manual")
    module._extract_pdf_pages = lambda _path: [{
        "page": 1,
        "text": "PowerControl M42 User Manual\nInput 10 V to 30 V\nCAN interface",
    }]

    resolved = module._resolve_single_material({
        "id": "power_module",
        "type": "Power Controller Module",
        "component_form": "board_module",
        "implementation_level": "board_module",
        "manufacturer": MANUFACTURER,
        "exact_part": "PowerControl M42",
        "product_code": "M42",
        "datasheet_url": url,
    })

    record = resolved["evidence"]["evidence_records"][0]
    assert record["source_type"] in {"manufacturer_manual", "manufacturer_datasheet"}
    assert record["source_url"] == url
    assert record["content_hash"] == "sha256:m42-manual"
    proof = build_implementation_proof(_candidate_from_resolved(resolved))
    assert proof["checks"]["official_manufacturer_documentation"] == "pass"
    assert proof["complete"] is True


def test_c_retailer_page_with_correct_product_is_not_manufacturer_evidence(tmp_path, monkeypatch):
    module = _module(tmp_path, monkeypatch)
    retailer = "https://retailer.example/products/signalbridge-x200"
    module._http_bytes = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("untrusted retailer must not be fetched as official evidence"))

    resolved = module._resolve_single_material({
        "id": "bridge",
        "type": "Communication Module",
        "component_form": "prebuilt_module",
        "implementation_level": "prebuilt_module",
        "manufacturer": MANUFACTURER,
        "exact_part": "SignalBridge X200",
        "product_code": "X200",
        "manufacturer_product_url": retailer,
    })

    assert resolved["evidence_resolution"]["manufacturer_domain_trusted"] is False
    assert resolved["evidence"]["evidence_records"] == []
    proof = build_implementation_proof(_candidate_from_resolved(resolved))
    assert proof["checks"]["official_manufacturer_documentation"] == "pending"
    assert proof["complete"] is False


def test_d_trusted_same_manufacturer_wrong_product_page_is_rejected(tmp_path, monkeypatch):
    module = _module(tmp_path, monkeypatch)
    url = "https://acme.example/products/signalbridge-x300"
    html = b"<html><body><h1>SignalBridge X300</h1><p>Input 12 V to 48 V. Ethernet interface.</p></body></html>"
    module._http_bytes = lambda *args, **kwargs: (html, {"Content-Type": "text/html"})

    resolved = module._resolve_single_material({
        "id": "bridge",
        "type": "Communication Module",
        "component_form": "prebuilt_module",
        "implementation_level": "prebuilt_module",
        "manufacturer": MANUFACTURER,
        "exact_part": "SignalBridge X200",
        "product_code": "X200",
        "manufacturer_product_url": url,
    })

    assert resolved["evidence_resolution"]["manufacturer_domain_trusted"] is True
    assert resolved["evidence"]["evidence_records"] == []
    assert resolved["evidence"].get("supply_ranges") == []
    assert any("did not identify the selected product" in warning for warning in resolved["evidence_resolution"]["warnings"])
    proof = build_implementation_proof(_candidate_from_resolved(resolved))
    assert proof["checks"]["official_manufacturer_documentation"] == "pending"


def test_e_official_page_ratings_persist_while_physical_terminals_remain_unresolved(tmp_path, monkeypatch):
    module = _module(tmp_path, monkeypatch)
    url = "https://acme.example/products/signalbridge-x200"
    html = b"<html><body><h1>SignalBridge X200</h1><p>Recommended input 9 V to 24 V. UART interface.</p></body></html>"
    module._http_bytes = lambda *args, **kwargs: (html, {"Content-Type": "text/html"})
    resolved = module._resolve_single_material({
        "id": "bridge",
        "type": "Communication Module",
        "component_form": "prebuilt_module",
        "implementation_level": "prebuilt_module",
        "manufacturer": MANUFACTURER,
        "exact_part": "SignalBridge X200",
        "product_code": "X200",
        "manufacturer_product_url": url,
    })
    candidate = _candidate_from_resolved(resolved)
    candidate["hard_constraint_count"] = 0
    candidate["hard_constraint_pass"] = True
    candidate["selection_status"] = "document_supported"

    source = {
        "project_id": "generic-module-test",
        "revision": 1,
        "components": [{
            "id": "bridge",
            "type": "Communication Module",
            "component_form": "prebuilt_module",
            "manufacturer": MANUFACTURER,
            "exact_part": "SignalBridge X200",
            "product_code": "X200",
        }],
        "connections": [],
    }
    revision = build_electrical_design_revision(source, part_selection_overrides={"bridge": candidate}, advance_downstream=False)
    selected = revision["selected_parts"][0]
    assert revision["part_resolution_status"] == "parts_resolved"
    assert selected["implementation_proof"]["checks"]["official_manufacturer_documentation"] == "pass"
    assert selected["evidence"]["supply_ranges"]
    assert selected["evidence"]["evidence_records"]

    terminal_revision = resolve_revision_terminals(
        revision,
        components=source["components"],
        allow_provider_resolution=False,
    )
    assert terminal_revision["terminal_resolution_status"] == "terminals_unresolved"
    assert terminal_revision["selected_parts"][0]["evidence"]["supply_ranges"]


class _TimeoutProvider:
    def resolve_evidence(self, candidate, *, force=False):
        raise TimeoutError("deterministic provider timeout")


def test_f_later_provider_timeout_cannot_erase_previously_verified_official_evidence(tmp_path):
    _register_official(tmp_path)
    record = _official_record()
    candidate = {
        "component_id": "bridge",
        "manufacturer": MANUFACTURER,
        "exact_part": "SignalBridge X200",
        "product_code": "X200",
        "implementation_level": "prebuilt_module",
        "manufacturer_product_url": record["source_url"],
        "manufacturer_domain_trusted": True,
        "evidence_records": [record],
        "evidence_ids": [record["evidence_id"]],
        "evidence": {
            "evidence_records": [record],
            "document_hash": record["content_hash"],
            "extraction_method": "official_product_page",
            "supply_ranges": [{"minimum_v": 9.0, "maximum_v": 24.0}],
        },
    }
    service = PartResolutionService(provider=_TimeoutProvider(), cache=NormalizedPartEvidenceCache(tmp_path / "part_cache"))
    refreshed = service._resolve_evidence(candidate, force=True)
    assert refreshed["evidence_records"][0]["evidence_id"] == record["evidence_id"]
    assert refreshed["evidence"]["supply_ranges"] == [{"minimum_v": 9.0, "maximum_v": 24.0}]
    assert build_implementation_proof(refreshed)["checks"]["official_manufacturer_documentation"] == "pass"


def test_g_evidence_records_survive_electrical_design_revision_rebuild(tmp_path):
    _register_official(tmp_path)
    record = _official_record()
    candidate = {
        "manufacturer": MANUFACTURER,
        "exact_part": "SignalBridge X200",
        "product_code": "X200",
        "implementation_level": "prebuilt_module",
        "selection_status": "document_supported",
        "manufacturer_product_url": record["source_url"],
        "official_product_url": record["source_url"],
        "manufacturer_domain": DOMAIN,
        "manufacturer_domain_trusted": True,
        "manufacturer_trust_basis": "verified_official_domain",
        "hard_constraint_count": 0,
        "hard_constraint_pass": True,
        "evidence_ids": [record["evidence_id"]],
        "evidence_records": [record],
        "evidence": {
            "evidence_records": [record],
            "document_hash": record["content_hash"],
            "extraction_method": "official_product_page",
            "supply_ranges": [{"minimum_v": 9.0, "maximum_v": 24.0}],
        },
    }
    source = {
        "project_id": "revision-rebuild",
        "revision": 1,
        "components": [{"id": "bridge", "type": "Communication Module", "component_form": "prebuilt_module"}],
        "connections": [],
    }
    first = build_electrical_design_revision(source, part_selection_overrides={"bridge": candidate}, advance_downstream=False)
    first_part = first["selected_parts"][0]
    second = build_electrical_design_revision(
        source,
        existing_revision=first,
        part_selection_overrides={"bridge": first_part},
        advance_downstream=False,
    )
    second_part = second["selected_parts"][0]
    assert second_part["evidence_records"] == first_part["evidence_records"]
    assert second_part["evidence"]["evidence_records"] == first_part["evidence"]["evidence_records"]
    assert second_part["implementation_proof"]["checks"]["official_manufacturer_documentation"] == "pass"
    assert second["part_resolution_status"] == "parts_resolved"


def test_h_same_official_page_is_not_reextracted_when_resolution_cache_is_complete(tmp_path, monkeypatch):
    module = _module(tmp_path, monkeypatch)
    url = "https://acme.example/products/signalbridge-x200"
    html = b"<html><body><h1>SignalBridge X200</h1><p>Input 9 V to 24 V. UART interface.</p></body></html>"
    calls = {"count": 0}

    def fake_http(*args, **kwargs):
        calls["count"] += 1
        return html, {"Content-Type": "text/html"}

    module._http_bytes = fake_http
    material = {
        "id": "bridge",
        "type": "Communication Module",
        "component_form": "prebuilt_module",
        "implementation_level": "prebuilt_module",
        "manufacturer": MANUFACTURER,
        "exact_part": "SignalBridge X200",
        "product_code": "X200",
        "manufacturer_product_url": url,
    }
    first = module.resolve_material_evidence([material], cache_namespace="official-cache-test")
    first_calls = calls["count"]
    second = module.resolve_material_evidence([material], cache_namespace="official-cache-test")

    assert first_calls == 1
    assert second["cache_hit"] is True
    assert calls["count"] == first_calls
    assert second["materials"][0]["evidence"]["evidence_records"][0]["source_url"] == url


def test_adapter_preserves_promoted_evidence_records_and_ids(monkeypatch):
    record = _official_record()
    resolved = {
        "documentation": {
            "manufacturer": MANUFACTURER,
            "mpn": "X200",
            "manufacturer_product_url": record["source_url"],
            "datasheet_url": "",
        },
        "evidence": {
            "evidence_records": [record],
            "document_hash": record["content_hash"],
            "extraction_method": "official_product_page",
            "supply_ranges": [{"minimum_v": 9.0, "maximum_v": 24.0}],
        },
        "evidence_records": [record],
        "evidence_resolution": {
            "manufacturer_domain": DOMAIN,
            "manufacturer_domain_trusted": True,
            "manufacturer_trust_basis": "verified_official_domain",
            "evidence_revision": record["content_hash"],
        },
    }
    fake = types.ModuleType("schematic_evidence")
    fake.resolve_part_evidence = lambda *args, **kwargs: deepcopy(resolved)
    monkeypatch.setitem(sys.modules, "schematic_evidence", fake)

    candidate = ExistingEvidenceProvider().resolve_evidence({
        "component_id": "bridge",
        "manufacturer": MANUFACTURER,
        "exact_part": "SignalBridge X200",
        "product_code": "X200",
        "implementation_level": "prebuilt_module",
        "manufacturer_product_url": record["source_url"],
    })
    assert candidate["evidence_records"][0]["evidence_id"] == record["evidence_id"]
    assert record["evidence_id"] in candidate["evidence_ids"]
    assert candidate["manufacturer_domain_trusted"] is True
    assert build_implementation_proof(candidate)["checks"]["official_manufacturer_documentation"] == "pass"
