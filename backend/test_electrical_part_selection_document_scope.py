from __future__ import annotations

from pathlib import Path

import electrical_design.manufacturer_registry as registry_module
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.part_resolution import _existing_candidate, _specific_architecture_identity
from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module


def test_blheli_compatibility_phrase_is_search_descriptor_not_exact_product():
    component = {
        "id": "esc",
        "label": "4-channel 4-in-1 electronic speed controller",
        "exact_part": "BLHeli_32-compatible 4-in-1 ESC rated for the selected battery and motor current",
        "implementation_class": "prebuilt_module",
    }

    assert _specific_architecture_identity(component) == ""
    assert _existing_candidate(component, "prebuilt_module") is None


def test_identity_document_scope_promotes_official_document_without_running_detail_llm(tmp_path, monkeypatch):
    registry = ManufacturerRegistry(tmp_path / "registry.json")
    registry.register_verified("Acme Instruments", "acme.example", trust_basis="verified_official_domain", persist=False)
    registry_module._DEFAULT_REGISTRY = registry
    module = _load_schematic_evidence_module()
    monkeypatch.setattr(module, "get_manufacturer_registry", lambda: registry)
    monkeypatch.setenv("SCHEMATIC_EVIDENCE_LLM_EXTRACTION", "1")

    official_url = "https://acme.example/docs/X200.pdf"
    monkeypatch.setattr(
        module,
        "_manufacturer_documentation_lookup",
        lambda *args, **kwargs: {"datasheet_url": official_url, "manufacturer_product_url": ""},
    )
    monkeypatch.setattr(module, "_download_datasheet", lambda _url: (Path(tmp_path / "x200.pdf"), "sha256:x200"))
    monkeypatch.setattr(
        module,
        "_extract_pdf_pages",
        lambda _path: [{"page": 1, "text": "Acme Instruments X200 Datasheet\nX200\nSupply 3.0 V to 3.6 V"}],
    )

    def forbidden_llm(*args, **kwargs):
        raise AssertionError("PART_SELECTION identity-document proof must not run detailed evidence LLM extraction")

    monkeypatch.setattr(module, "_llm_extract_evidence", forbidden_llm)
    resolved = module._resolve_single_material(
        {
            "id": "u1",
            "implementation_level": "bare_ic",
            "manufacturer": "Acme Instruments",
            "mpn": "X200",
            "exact_part": "X200",
            "documentation": {"manufacturer": "Acme Instruments", "mpn": "X200"},
        },
        allow_official_web_override=True,
        evidence_scope="identity_document",
    )

    assert resolved["documentation"]["datasheet_url"] == official_url
    assert resolved["evidence"]["evidence_records"]
    assert resolved["evidence_resolution"]["status"] == "resolved"


def test_trusted_direct_url_hypothesis_bypasses_public_site_search(tmp_path, monkeypatch):
    registry = ManufacturerRegistry(tmp_path / "registry.json")
    registry.register_verified("Acme Instruments", "acme.example", trust_basis="verified_official_domain", persist=False)
    registry_module._DEFAULT_REGISTRY = registry
    module = _load_schematic_evidence_module()
    monkeypatch.setattr(module, "get_manufacturer_registry", lambda: registry)
    monkeypatch.setattr(module, "MANUFACTURER_WEB_FALLBACK", True)

    product_url = "https://acme.example/products/x200"
    monkeypatch.setattr(module, "_verified_official_html_page", lambda *args, **kwargs: True)
    monkeypatch.setattr(module, "_native_manufacturer_site_urls", lambda *args, **kwargs: [])

    def forbidden_search(*args, **kwargs):
        raise AssertionError("validated native URL hypothesis should avoid public site search")

    def fetch_hypothesis(url, **kwargs):
        assert url == product_url
        return (
            b"<html><body><h1>Acme Instruments X200</h1><p>Official X200 product page. 3.3 V I2C.</p></body></html>",
            {"Content-Type": "text/html"},
        )

    monkeypatch.setattr(module, "_web_search_urls", forbidden_search)
    monkeypatch.setattr(module, "_http_bytes", fetch_hypothesis)
    found = module._manufacturer_documentation_lookup(
        {
            "manufacturer": "Acme Instruments",
            "exact_part": "X200",
            "mpn": "X200",
            "official_domain_hypothesis": "acme.example",
            "official_product_url_hypothesis": product_url,
        },
        {"manufacturer": "Acme Instruments", "mpn": "X200"},
        [],
        allow_web_override=True,
    )

    assert found == {"datasheet_url": "", "manufacturer_product_url": product_url}



def test_existing_evidence_provider_uses_identity_document_scope_for_part_resolution(monkeypatch):
    from electrical_design.evidence_adapter import ExistingEvidenceProvider
    import sys

    module = _load_schematic_evidence_module()
    observed = []

    def fake_resolve(material, **kwargs):
        observed.append(kwargs.get("evidence_scope"))
        return {
            **dict(material),
            "documentation": dict(material.get("documentation") or {}),
            "evidence": {},
            "evidence_records": [],
            "evidence_resolution": {},
        }

    monkeypatch.setattr(module, "resolve_part_evidence", fake_resolve)
    monkeypatch.setitem(sys.modules, "schematic_evidence", module)
    provider = ExistingEvidenceProvider()
    candidate = {
        "component_id": "u1",
        "implementation_level": "bare_ic",
        "manufacturer": "Acme",
        "mpn": "X200",
        "exact_part": "X200",
    }

    provider.resolve_evidence(candidate, force=False)
    provider.resolve_evidence(candidate, force=True)

    assert observed == ["identity_document", "identity_document"]


def test_existing_evidence_provider_uses_identity_electrical_scope_for_external_device(monkeypatch):
    from electrical_design.evidence_adapter import ExistingEvidenceProvider
    import sys

    module = _load_schematic_evidence_module()
    observed = []

    def fake_resolve(material, **kwargs):
        observed.append(kwargs.get("evidence_scope"))
        return {
            **dict(material),
            "documentation": dict(material.get("documentation") or {}),
            "evidence": {},
            "evidence_records": [],
            "evidence_resolution": {},
        }

    monkeypatch.setattr(module, "resolve_part_evidence", fake_resolve)
    monkeypatch.setitem(sys.modules, "schematic_evidence", module)
    provider = ExistingEvidenceProvider()
    candidate = {
        "component_id": "motor_bank",
        "implementation_level": "external_device",
        "manufacturer": "T-Motor",
        "mpn": "V2207V2-1750KV",
        "exact_part": "V2207V2-1750KV",
    }

    provider.resolve_evidence(candidate, force=False)
    provider.resolve_evidence(candidate, force=True)

    assert observed == ["identity_electrical", "identity_electrical"]

def test_saved_generic_battery_descriptors_are_not_treated_as_exact_products():
    from electrical_design.part_resolution import _specific_architecture_identity

    for descriptor in (
        "4S LiPo protected rechargeable battery pack",
        "14.8V 2200mAh Li-Polymer Battery Pack (PCM)",
    ):
        component = {
            "id": "operating_source",
            "label": descriptor,
            "exact_part": descriptor,
            "implementation_level": "external_device",
        }
        assert _specific_architecture_identity(component) == ""

