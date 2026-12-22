from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from electrical_design.models import ImplementationClass
from electrical_design.part_resolution import (
    _distributor_search_allowed,
    evaluate_hard_constraints,
)
import schematic_evidence
from electrical_design.manufacturer_registry import ManufacturerRegistry


def test_packaged_external_device_and_prebuilt_module_are_wiring_compatible():
    candidate = {
        "implementation_level": ImplementationClass.PREBUILT_MODULE.value,
        "exact_part": "Example packaged buzzer",
    }
    result = evaluate_hard_constraints(
        candidate,
        {"implementation_type": ImplementationClass.EXTERNAL_DEVICE.value},
    )
    assert not any("implementation type" in reason for reason in result["rejection_reasons"])


def test_finished_modules_do_not_fall_back_to_distributors_when_product_discovery_exists(monkeypatch):
    monkeypatch.delenv("ELECTRICAL_PART_DISTRIBUTOR_SEARCH_FOR_MODULES", raising=False)
    assert _distributor_search_allowed(
        {"id": "camera"},
        ImplementationClass.PREBUILT_MODULE.value,
        "Example Camera 2",
        role_confidence=0.5,
        discovery_available=True,
    ) is False
    assert schematic_evidence._allow_distributor_evidence_lookup({
        "implementation_level": ImplementationClass.PREBUILT_MODULE.value,
    }) is False


def test_official_domain_hypothesis_requires_brand_and_product_corroboration(monkeypatch, tmp_path):
    registry = ManufacturerRegistry(cache_path=tmp_path / "manufacturer_registry.json")
    monkeypatch.setattr(schematic_evidence, "get_manufacturer_registry", lambda: registry)

    def fake_http(url, **kwargs):
        if url == "https://vendor.example/":
            return b"<html><body>ExampleBrand official hardware</body></html>", {"Content-Type": "text/html"}
        if "duckduckgo.com" in url:
            return b'<a href="https://vendor.example/products/phoenix-2">product</a>', {"Content-Type": "text/html"}
        if url == "https://vendor.example/products/phoenix-2":
            return b"<html><body>ExampleBrand Phoenix 2 analog camera</body></html>", {"Content-Type": "text/html"}
        raise AssertionError(url)

    monkeypatch.setattr(schematic_evidence, "_http_bytes", fake_http)
    domain, product_url = schematic_evidence._verify_hypothesized_official_domain(
        "ExampleBrand",
        "Phoenix 2 analog camera",
        "vendor.example",
    )
    assert domain == "vendor.example"
    assert product_url == "https://vendor.example/products/phoenix-2"
    assert registry.is_domain_trusted("ExampleBrand", product_url)


def test_product_search_variants_strip_numeric_specs_without_erasing_product_family():
    variants = schematic_evidence._official_identity_search_variants(
        "Brand Black Series 1500mAh 14.8V 4S 100C LiPo Battery with XT60 Plug"
    )
    assert variants[0].startswith("Brand Black Series")
    assert any("1500mAh" not in item and "14.8V" not in item for item in variants[1:])
