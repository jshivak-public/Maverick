from __future__ import annotations

import electrical_design.manufacturer_registry as registry_module
import electrical_design.native_evidence as native_module
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.native_evidence import NativeEvidenceStore
from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module


def test_native_store_reuses_verified_identity_without_granting_cached_authority(tmp_path):
    store = NativeEvidenceStore(tmp_path / "native-index.json")
    verified = store.remember_verified({
        "manufacturer": "Acme Instruments",
        "mpn": "X200-A",
        "exact_part": "Acme X200-A",
        "manufacturer_domain": "acme.example",
        "manufacturer_domain_trusted": True,
        "manufacturer_product_url": "https://acme.example/products/x200-a",
        "datasheet_url": "https://acme.example/docs/x200-a.pdf",
        "evidence_ids": ["ev:1"],
        "evidence_records": [{
            "evidence_id": "ev:1",
            "authority": "manufacturer",
            "verified_domain": True,
            "identity_binding": "exact_product",
            "content_hash": "sha256:x200",
            "source_url": "https://acme.example/products/x200-a",
        }],
    })
    assert verified is not None
    assert verified["trust_level"] == "manufacturer_verified"

    loaded = NativeEvidenceStore(tmp_path / "native-index.json")
    records = loaded.lookup("X200-A", manufacturer="Acme Instruments")
    assert len(records) == 1
    candidate = loaded.candidate(records[0])
    assert candidate["source_provider"] == "maverick_native_evidence"
    assert candidate["manufacturer_product_url"].endswith("/products/x200-a")
    # Reuse accelerates discovery but still requires normal source revalidation.
    assert candidate["manufacturer_domain_trusted"] is False


def test_native_store_rejects_unverified_manufacturer_record(tmp_path):
    store = NativeEvidenceStore(tmp_path / "native-index.json")
    assert store.remember_verified({
        "manufacturer": "Acme",
        "mpn": "X200",
        "manufacturer_product_url": "https://acme.invalid/x200",
    }) is None
    assert store.lookup("X200") == []


def test_native_sitemap_discovery_finds_product_without_public_search(monkeypatch):
    module = _load_schematic_evidence_module()
    monkeypatch.setattr(module, "ELECTRICAL_PART_NATIVE_DISCOVERY", True)
    monkeypatch.setattr(module, "ELECTRICAL_PART_NATIVE_CRAWL_MAX_PAGES", 4)
    monkeypatch.setattr(module, "ELECTRICAL_PART_NATIVE_SITEMAP_MAX_URLS", 100)
    public_calls = []
    monkeypatch.setattr(module, "_web_search_urls", lambda *args, **kwargs: public_calls.append(args[0]) or [])

    sitemap = b"""<?xml version='1.0'?><urlset>
      <url><loc>https://acme.example/about</loc></url>
      <url><loc>https://acme.example/products/x200-control-module</loc></url>
      <url><loc>https://acme.example/docs/x200-datasheet.pdf</loc></url>
    </urlset>"""
    homepage = b'<html><body><a href="/products">Products</a></body></html>'
    products = b'<html><body><a href="/products/x200-control-module">Acme X200 Control Module</a></body></html>'

    def fake_http(url, **kwargs):
        if url.endswith("/robots.txt"):
            return b"Sitemap: https://acme.example/sitemap.xml", {"Content-Type": "text/plain"}
        if url.endswith("/sitemap.xml") or url.endswith("/sitemap_index.xml"):
            return sitemap, {"Content-Type": "application/xml"}
        if url == "https://acme.example/":
            return homepage, {"Content-Type": "text/html"}
        if url == "https://acme.example/products":
            return products, {"Content-Type": "text/html"}
        raise OSError(url)

    monkeypatch.setattr(module, "_http_bytes", fake_http)
    urls = module._native_manufacturer_site_urls("acme.example", "Acme X200 Control Module", max_results=8)
    assert "https://acme.example/products/x200-control-module" in urls
    assert public_calls == []


def test_hypothesized_domain_is_verified_via_native_site_not_search_engine(tmp_path, monkeypatch):
    module = _load_schematic_evidence_module()
    registry = ManufacturerRegistry(tmp_path / "manufacturer_registry.json")
    monkeypatch.setattr(registry_module, "_DEFAULT_REGISTRY", registry)
    # The separately loaded schematic module imported the function, not registry singleton itself.
    monkeypatch.setattr(module, "get_manufacturer_registry", lambda: registry)
    monkeypatch.setattr(module, "ELECTRICAL_PART_NATIVE_DISCOVERY", True)
    monkeypatch.setenv("ELECTRICAL_PART_WEB_SEARCH_PROVIDER", "off")

    homepage = b"<html><head><title>Acme Instruments</title></head><body>Acme Instruments hardware</body></html>"
    product = b"<html><body><h1>Acme X200 Control Module</h1>Official product documentation</body></html>"
    sitemap = b"<urlset><url><loc>https://acme.example/products/x200-control-module</loc></url></urlset>"

    def fake_http(url, **kwargs):
        if url == "https://acme.example/":
            return homepage, {"Content-Type": "text/html"}
        if url.endswith("/robots.txt"):
            return b"Sitemap: https://acme.example/sitemap.xml", {"Content-Type": "text/plain"}
        if url.endswith("/sitemap.xml") or url.endswith("/sitemap_index.xml"):
            return sitemap, {"Content-Type": "application/xml"}
        if url == "https://acme.example/products/x200-control-module":
            return product, {"Content-Type": "text/html"}
        raise OSError(url)

    monkeypatch.setattr(module, "_http_bytes", fake_http)
    domain, product_url = module._verify_hypothesized_official_domain(
        "Acme Instruments",
        "Acme X200 Control Module",
        "acme.example",
        allow_public_search=False,
    )
    assert domain == "acme.example"
    assert product_url == "https://acme.example/products/x200-control-module"
    assert registry.is_domain_trusted("Acme Instruments", product_url)


def test_lookup_part_candidates_uses_native_identity_before_live_distributors(tmp_path, monkeypatch):
    module = _load_schematic_evidence_module()
    store = NativeEvidenceStore(tmp_path / "native-index.json")
    store.remember_verified({
        "manufacturer": "Acme Instruments",
        "mpn": "X200-A",
        "exact_part": "Acme X200-A",
        "manufacturer_domain": "acme.example",
        "manufacturer_domain_trusted": True,
        "manufacturer_product_url": "https://acme.example/products/x200-a",
        "evidence_records": [{
            "evidence_id": "ev:x200",
            "authority": "manufacturer",
            "verified_domain": True,
            "identity_binding": "exact_product",
            "content_hash": "sha256:x200",
            "source_url": "https://acme.example/products/x200-a",
        }],
    })
    monkeypatch.setattr(module, "get_native_evidence_store", lambda: store)
    monkeypatch.setattr(module, "_digikey_lookup", lambda query: None)
    monkeypatch.setattr(module, "_mouser_lookup", lambda query: None)

    candidates = module.lookup_part_candidates("X200-A")
    assert len(candidates) == 1
    assert candidates[0]["mpn"] == "X200-A"
    assert candidates[0]["source_provider"] == "maverick_native_evidence"


def test_native_store_bootstraps_only_verified_legacy_part_cache(tmp_path, monkeypatch):
    legacy = tmp_path / "electrical_parts"
    legacy.mkdir()
    (legacy / "verified.json").write_text(__import__("json").dumps({
        "record": {
            "manufacturer": "STMicroelectronics",
            "mpn": "STM32G0B1CBT6",
            "exact_part": "STM32G0B1CBT6",
            "manufacturer_domain_trusted": True,
            "manufacturer_domain": "st.com",
            "datasheet_url": "https://www.st.com/resource/en/datasheet/stm32g0b1ce.pdf",
            "evidence_records": [{
                "evidence_id": "ev:stm32",
                "authority": "manufacturer",
                "verified_domain": True,
                "identity_binding": "product_family_variant",
                "content_hash": "sha256:stm32",
                "source_url": "https://www.st.com/resource/en/datasheet/stm32g0b1ce.pdf",
            }],
        }
    }), encoding="utf-8")
    (legacy / "proposal.json").write_text(__import__("json").dumps({
        "record": {
            "manufacturer": "GuessCo",
            "exact_part": "Guess 123",
            "source_kind": "model",
            "official_domain_hypothesis": "guess.example",
        }
    }), encoding="utf-8")
    monkeypatch.setattr(native_module, "LEGACY_PART_CACHE_ROOT", legacy)

    store = NativeEvidenceStore(tmp_path / "native" / "index.json", bootstrap_legacy=True)
    assert store.lookup("STM32G0B1CBT6")[0]["manufacturer"] == "STMicroelectronics"
    assert store.lookup("Guess 123") == []


def test_nexar_is_disabled_by_default_even_when_credentials_exist(monkeypatch):
    module = _load_schematic_evidence_module()
    monkeypatch.delenv("ELECTRICAL_PART_ENABLE_NEXAR", raising=False)
    monkeypatch.setenv("NEXAR_ACCESS_TOKEN", "would-be-billable-token")
    calls = []
    monkeypatch.setattr(module, "_http_json", lambda *args, **kwargs: calls.append(args) or {})
    assert module._nexar_lookup("STM32G0B1CBT6") is None
    assert calls == []
