from __future__ import annotations

import electrical_design.manufacturer_registry as registry_module
from electrical_design.manufacturer_registry import ManufacturerRegistry
import schematic_evidence


def test_verified_official_domain_can_differ_from_brand_token(tmp_path, monkeypatch):
    registry = ManufacturerRegistry(tmp_path / "manufacturer_registry.json")
    monkeypatch.setattr(registry_module, "_DEFAULT_REGISTRY", registry)
    monkeypatch.setattr(schematic_evidence, "MANUFACTURER_WEB_FALLBACK", True)

    search_html = b'<a class="result__url" href="https://www.chinahobbyline.com/products/cnhl-black-series">result</a>'
    product_html = b"<html><body>CNHL Black Series 4S 2200mAh 100C LiPo battery official product</body></html>"

    def fake_http(url, **_kwargs):
        if "duckduckgo.com" in url:
            return search_html, {"Content-Type": "text/html"}
        if "chinahobbyline.com" in url:
            return product_html, {"Content-Type": "text/html"}
        raise AssertionError(url)

    monkeypatch.setattr(schematic_evidence, "_http_bytes", fake_http)
    domain = schematic_evidence._discover_verified_official_domain(
        "CNHL",
        "CNHL Black Series 4S 2200mAh 100C LiPo",
        allow_web_override=True,
    )
    # CNHL is already a verified built-in manufacturer root, so native discovery
    # correctly short-circuits without paying for or depending on a search engine.
    assert domain == "chinahobbyline.com"
    assert registry.is_domain_trusted("CNHL", "https://www.chinahobbyline.com/products/cnhl-black-series")
