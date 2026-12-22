from __future__ import annotations

from pathlib import Path

import pytest

import electrical_design.manufacturer_registry as registry_module
from electrical_design.implementation_proof import build_implementation_proof
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.part_resolution import _existing_candidate, _normalize_candidate
from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module


def _module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    registry = ManufacturerRegistry(tmp_path / "registry.json")
    registry.register_verified("Acme Instruments", "acme.example", trust_basis="verified_official_domain", persist=False)
    registry_module._DEFAULT_REGISTRY = registry
    module = _load_schematic_evidence_module()
    monkeypatch.setattr(module, "get_manufacturer_registry", lambda: registry)
    module.RESULT_CACHE = tmp_path / "results"
    module.DOCUMENT_CACHE = tmp_path / "documents"
    module.FACT_CACHE = tmp_path / "facts"
    for path in (module.RESULT_CACHE, module.DOCUMENT_CACHE, module.FACT_CACHE):
        path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SCHEMATIC_EVIDENCE_LLM_EXTRACTION", "0")
    return module


def _proof_candidate(resolved: dict) -> dict:
    documentation = resolved.get("documentation") or {}
    resolution = resolved.get("evidence_resolution") or {}
    return {
        **resolved,
        "manufacturer": documentation.get("manufacturer") or resolved.get("manufacturer"),
        "mpn": documentation.get("mpn") or resolved.get("mpn"),
        "datasheet_url": documentation.get("datasheet_url") or "",
        "manufacturer_product_url": documentation.get("manufacturer_product_url") or "",
        "manufacturer_domain_trusted": resolution.get("manufacturer_domain_trusted") is True,
        "evidence_revision": resolution.get("evidence_revision") or "",
        "evidence_records": list(resolved.get("evidence_records") or []),
    }


def test_authorized_distributor_mirror_can_prove_manufacturer_authored_datasheet(tmp_path, monkeypatch):
    module = _module(tmp_path, monkeypatch)
    mirror_url = "https://media.digikey.com/pdf/Data%20Sheets/Acme/X200.pdf"

    # Public manufacturer search is intentionally unavailable. The resolver must
    # still make progress through the authorized distributor mirror lane.
    monkeypatch.setattr(module, "_manufacturer_documentation_lookup", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "_digikey_lookup", lambda query: {
        "provider": "DigiKey",
        "source_authority_verified": True,
        "manufacturer": "Acme Instruments",
        "mpn": "X200",
        "datasheet_url": mirror_url,
        "product_url": "https://www.digikey.example/x200",
    })
    monkeypatch.setattr(module, "_mouser_lookup", lambda query: None)
    monkeypatch.setattr(module, "_download_datasheet", lambda url: (tmp_path / "x200.pdf", "sha256:x200"))
    monkeypatch.setattr(module, "_extract_pdf_pages", lambda path: [{
        "page": 1,
        "text": "Acme Instruments X200 Datasheet\nX200\nRecommended supply 3.0 V to 3.6 V",
    }])

    resolved = module._resolve_single_material({
        "id": "u1",
        "implementation_level": "bare_ic",
        "manufacturer": "Acme Instruments",
        "mpn": "X200",
        "exact_part": "X200",
        "defer_public_manufacturer_search": True,
    }, allow_official_web_override=True, evidence_scope="identity_document")

    records = resolved["evidence"]["evidence_records"]
    assert len(records) == 1
    record = records[0]
    assert record["authority"] == "manufacturer"
    assert record["verified_domain"] is False
    assert record["document_authorship_verified"] is True
    assert record["retrieval_via"] == "DigiKey"
    assert record["identity_binding"] in {"exact_product", "product_family_variant"}
    assert resolved["evidence_resolution"]["status"] == "resolved"
    proof = build_implementation_proof(_proof_candidate(resolved))
    assert proof["checks"]["datasheet_or_official_documentation"] == "pass"
    assert proof["checks"]["evidence"] == "pass"
    assert proof["complete"] is True


def test_distributor_mirror_wrong_manufacturer_is_not_promoted(tmp_path, monkeypatch):
    module = _module(tmp_path, monkeypatch)
    mirror_url = "https://media.digikey.com/pdf/Data%20Sheets/Other/X200.pdf"
    monkeypatch.setattr(module, "_manufacturer_documentation_lookup", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "_digikey_lookup", lambda query: {
        "provider": "DigiKey",
        "source_authority_verified": True,
        "manufacturer": "Acme Instruments",
        "mpn": "X200",
        "datasheet_url": mirror_url,
    })
    monkeypatch.setattr(module, "_mouser_lookup", lambda query: None)
    monkeypatch.setattr(module, "_download_datasheet", lambda url: (tmp_path / "x200.pdf", "sha256:wrong"))
    monkeypatch.setattr(module, "_extract_pdf_pages", lambda path: [{
        "page": 1,
        "text": "Other Semiconductor Corporation X200 Datasheet\nX200",
    }])

    resolved = module._resolve_single_material({
        "id": "u1",
        "implementation_level": "bare_ic",
        "manufacturer": "Acme Instruments",
        "mpn": "X200",
        "exact_part": "X200",
        "defer_public_manufacturer_search": True,
    }, allow_official_web_override=True, evidence_scope="identity_document")

    assert resolved["evidence"]["evidence_records"] == []
    assert build_implementation_proof(_proof_candidate(resolved))["complete"] is False


def test_architecture_compatibility_descriptor_cannot_reenter_as_product_code():
    component = {
        "id": "esc",
        "type": "Driver",
        "exact_part": "BLHeli_32-compatible",
        "model_number": "BLHeli_32-compatible",
    }
    assert _existing_candidate(component, "prebuilt_module") is None

    normalized = _normalize_candidate({
        "source_kind": "architecture",
        "exact_part": "BLHeli_32-compatible",
        "product_code": "BLHeli_32-compatible",
    }, fallback_level="prebuilt_module", default_source="architecture")
    assert normalized["exact_part"] == ""
    assert normalized["product_code"] == ""
    assert normalized["implementation_proof"]["identity"] == ""


def test_blocked_manufacturer_pdf_triggers_late_distributor_mirror_lookup(tmp_path, monkeypatch):
    module = _module(tmp_path, monkeypatch)
    direct_url = "https://acme.example/datasheets/X200.pdf"
    mirror_url = "https://media.digikey.com/pdf/Data%20Sheets/Acme/X200.pdf"
    calls = {"digikey": 0}

    # A trusted manufacturer URL is already present, so the early distributor
    # discovery branch would normally be skipped. Simulate the vendor blocking
    # automated PDF retrieval and require the late evidence fallback to run.
    monkeypatch.setattr(module, "_manufacturer_documentation_lookup", lambda *args, **kwargs: None)

    def digikey(query):
        calls["digikey"] += 1
        return {
            "provider": "DigiKey",
            "source_authority_verified": True,
            "manufacturer": "Acme Instruments",
            "mpn": "X200",
            "datasheet_url": mirror_url,
            "product_url": "https://www.digikey.example/x200",
        }

    monkeypatch.setattr(module, "_digikey_lookup", digikey)
    monkeypatch.setattr(module, "_mouser_lookup", lambda query: None)

    def download(url):
        if url == direct_url:
            raise RuntimeError("HTTP Error 403: Forbidden")
        assert url == mirror_url
        return tmp_path / "x200.pdf", "sha256:x200-late"

    monkeypatch.setattr(module, "_download_datasheet", download)
    monkeypatch.setattr(module, "_extract_pdf_pages", lambda path: [{
        "page": 1,
        "text": "Acme Instruments X200 Datasheet\nX200\nRecommended supply 3.0 V to 3.6 V",
    }])

    resolved = module._resolve_single_material({
        "id": "u1",
        "implementation_level": "bare_ic",
        "manufacturer": "Acme Instruments",
        "mpn": "X200",
        "exact_part": "X200",
        "documentation": {
            "manufacturer": "Acme Instruments",
            "mpn": "X200",
            "datasheet_url": direct_url,
            "manufacturer_product_url": "https://acme.example/products/X200",
        },
        "defer_public_manufacturer_search": True,
    }, allow_official_web_override=True, evidence_scope="identity_document")

    records = resolved["evidence"]["evidence_records"]
    assert calls["digikey"] >= 1
    assert any(record.get("document_authorship_verified") is True for record in records)
    assert resolved["evidence_resolution"]["status"] == "resolved"
    assert build_implementation_proof(_proof_candidate(resolved))["complete"] is True
