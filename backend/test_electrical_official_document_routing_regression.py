from __future__ import annotations

from pathlib import Path

import pytest

import electrical_design.manufacturer_registry as registry_module
from electrical_design.implementation_proof import build_implementation_proof
from electrical_design.manufacturer_registry import ManufacturerRegistry
from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module


def test_authorized_distributor_direct_manufacturer_datasheet_can_establish_unknown_vendor_domain(tmp_path):
    registry = ManufacturerRegistry(tmp_path / "registry.json")
    candidate = {
        "provider": "digikey",
        "source_authority_verified": True,
        "manufacturer": "Acme Instruments",
        "datasheet_url": "https://docs.acme-instruments.com/X200-datasheet.pdf",
    }

    established = registry.establish_from_distributor(candidate, persist=False)

    assert established is not None
    assert registry.is_domain_trusted("Acme Instruments", candidate["datasheet_url"]) is True


def test_authorized_distributor_mirror_never_becomes_manufacturer_domain(tmp_path):
    registry = ManufacturerRegistry(tmp_path / "registry.json")
    candidate = {
        "provider": "digikey",
        "source_authority_verified": True,
        "manufacturer": "Acme Instruments",
        "datasheet_url": "https://media.digikey.com/pdf/Data%20Sheets/Acme/X200.pdf",
    }

    assert registry.establish_from_distributor(candidate, persist=False) is None
    assert registry.lookup("Acme Instruments") is None


def test_official_document_lookup_skips_distributor_mirror_and_searches_trusted_manufacturer_domain(tmp_path, monkeypatch):
    registry = ManufacturerRegistry(tmp_path / "registry.json")
    registry.register_verified("Acme Instruments", "acme.example", trust_basis="verified_official_domain", persist=False)
    registry_module._DEFAULT_REGISTRY = registry
    module = _load_schematic_evidence_module()
    monkeypatch.setattr(module, "get_manufacturer_registry", lambda: registry)
    monkeypatch.setattr(module, "MANUFACTURER_WEB_FALLBACK", True)
    monkeypatch.setattr(module, "_http_bytes", lambda *args, **kwargs: (b"search", {"Content-Type": "text/html"}))
    monkeypatch.setattr(module, "_search_result_urls", lambda _html: ["https://acme.example/docs/X200-datasheet.pdf"])

    found = module._manufacturer_documentation_lookup(
        {"manufacturer": "Acme Instruments", "exact_part": "X200", "mpn": "X200"},
        {"manufacturer": "Acme Instruments", "mpn": "X200"},
        [{
            "manufacturer": "Acme Instruments",
            "datasheet_url": "https://media.digikey.com/acme/X200.pdf",
            "provider": "digikey",
            "source_authority_verified": True,
        }],
        allow_web_override=True,
    )

    assert found is not None
    # The generic source resolver may return a same-domain product-page hypothesis
    # before a concrete datasheet.  The important contract is that an authorized-
    # distributor mirror is never promoted as manufacturer documentation and the
    # returned source remains on the independently trusted manufacturer domain.
    returned = found.get("datasheet_url") or found.get("manufacturer_product_url") or ""
    assert returned.startswith("https://acme.example/")
    assert "digikey.com" not in returned


def test_existing_distributor_mirror_is_replaced_by_trusted_official_datasheet_before_evidence_promotion(tmp_path, monkeypatch):
    registry = ManufacturerRegistry(tmp_path / "registry.json")
    registry.register_verified("Acme Instruments", "acme.example", trust_basis="verified_official_domain", persist=False)
    registry_module._DEFAULT_REGISTRY = registry
    module = _load_schematic_evidence_module()
    monkeypatch.setattr(module, "get_manufacturer_registry", lambda: registry)
    monkeypatch.setattr(module, "MANUFACTURER_WEB_FALLBACK", True)
    monkeypatch.setenv("SCHEMATIC_EVIDENCE_LLM_EXTRACTION", "0")
    official_url = "https://acme.example/docs/X200-datasheet.pdf"
    mirror_url = "https://media.digikey.com/acme/X200.pdf"
    monkeypatch.setattr(
        module,
        "_manufacturer_documentation_lookup",
        lambda *args, **kwargs: {"datasheet_url": official_url, "manufacturer_product_url": ""},
    )
    monkeypatch.setattr(module, "_download_datasheet", lambda _url: (Path(tmp_path / "x200.pdf"), "sha256:x200"))
    monkeypatch.setattr(
        module,
        "_extract_pdf_pages",
        lambda _path: [{"page": 1, "text": "Acme Instruments X200 Datasheet\nX200\nInput 3.3 V"}],
    )

    resolved = module._resolve_single_material({
        "id": "u1",
        "implementation_level": "bare_ic",
        "manufacturer": "Acme Instruments",
        "mpn": "X200",
        "exact_part": "X200",
        "documentation": {
            "manufacturer": "Acme Instruments",
            "mpn": "X200",
            "datasheet_url": mirror_url,
        },
    }, allow_official_web_override=True)

    assert resolved["documentation"]["datasheet_url"] == official_url
    assert resolved["evidence_resolution"]["manufacturer_domain_trusted"] is True
    assert resolved["evidence"]["evidence_records"]
    candidate = {
        **resolved,
        "manufacturer": resolved["documentation"]["manufacturer"],
        "mpn": resolved["documentation"]["mpn"],
        "datasheet_url": resolved["documentation"]["datasheet_url"],
        "manufacturer_domain_trusted": True,
        "evidence_records": resolved["evidence_records"],
        "evidence_revision": resolved["evidence_resolution"]["evidence_revision"],
    }
    proof = build_implementation_proof(candidate)
    assert proof["checks"]["datasheet_or_official_documentation"] == "pass"
    assert proof["checks"]["evidence"] == "pass"
    assert proof["complete"] is True
