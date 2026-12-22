from __future__ import annotations

from electrical_design.models import ImplementationClass
from electrical_design.part_resolution import _distributor_search_allowed, evaluate_hard_constraints


def test_external_device_requirement_accepts_prebuilt_module_candidate():
    result = evaluate_hard_constraints(
        {"implementation_level": ImplementationClass.PREBUILT_MODULE.value, "exact_part": "Packaged buzzer"},
        {"implementation_type": ImplementationClass.EXTERNAL_DEVICE.value},
    )
    assert not any("implementation type" in reason for reason in result["rejection_reasons"])


def test_packaged_device_skips_distributor_when_candidate_discovery_exists(monkeypatch):
    monkeypatch.delenv("ELECTRICAL_PART_DISTRIBUTOR_SEARCH_FOR_MODULES", raising=False)
    assert _distributor_search_allowed(
        {"id": "camera"},
        ImplementationClass.PREBUILT_MODULE.value,
        "RunCam Phoenix 2",
        role_confidence=0.5,
        discovery_available=True,
    ) is False


def test_packaged_device_retains_distributor_compatibility_fallback_without_discovery(monkeypatch):
    monkeypatch.delenv("ELECTRICAL_PART_DISTRIBUTOR_SEARCH_FOR_MODULES", raising=False)
    assert _distributor_search_allowed(
        {"id": "legacy_module"},
        ImplementationClass.BOARD_MODULE.value,
        "",
        role_confidence=0.2,
        discovery_available=False,
    ) is True


def test_verified_finished_hardware_manufacturer_roots_are_registered(tmp_path):
    from electrical_design.manufacturer_registry import ManufacturerRegistry

    registry = ManufacturerRegistry(cache_path=tmp_path / "registry.json")
    assert registry.is_domain_trusted("RunCam", "https://shop.runcam.com/runcam-phoenix-2/")
    assert registry.is_domain_trusted("CNHL", "https://chinahobbyline.com/collections/cnhl-black-series-lipo-batteries")
    assert registry.is_domain_trusted("JHEMCU", "https://www.jhemcu.com/e_productshow/example")
