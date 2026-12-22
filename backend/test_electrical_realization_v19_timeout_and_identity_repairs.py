from __future__ import annotations

import time

import pytest
from electrical_design.part_resolution import _looks_like_synthetic_model_identity
from electrical_design.recovery import build_realization_action_timeout_diagnostics
from electrical_design.selection_contract import physical_role_mismatch_reason


def _protection_component(role: str) -> dict:
    return {
        "id": f"input_protection__{role}",
        "role": f"reverse polarity {role}" if role == "diode" else role,
        "implementation_requirement": {"description": role},
    }


def test_timeout_diagnostics_preserve_exact_proof_task_scope() -> None:
    diagnostics = build_realization_action_timeout_diagnostics(
        "resolve_evidence",
        {
            "stage": "PART_EVIDENCE",
            "component_ids": ["operating_source"],
            "proof_task_by_component": {"operating_source": "VERIFY_MANUFACTURER"},
            "replacement_required_component_ids": [],
        },
    )
    assert diagnostics["target_component_ids"] == ["operating_source"]
    assert diagnostics["proof_task_by_component"] == {"operating_source": "VERIFY_MANUFACTURER"}
    assert diagnostics["stage"] == "PART_EVIDENCE"


def test_broad_pmic_distributor_metadata_cannot_satisfy_diode_role() -> None:
    candidate = {
        "provider": "DigiKey",
        "source_kind": "distributor",
        "manufacturer": "Diodes Incorporated",
        "mpn": "AP2202K-5.0TRG1",
        "exact_part": "AP2202K-5.0TRG1",
        "category": "Integrated Circuits (ICs) - Power Management (PMIC)",
    }
    reason = physical_role_mismatch_reason(_protection_component("diode"), candidate)
    assert "PHYSICAL_ROLE_CATEGORY_UNVERIFIED" in reason or "PHYSICAL_ROLE_CATEGORY_MISMATCH" in reason


def test_positive_fuse_category_remains_selectable() -> None:
    candidate = {
        "provider": "DigiKey",
        "source_kind": "distributor",
        "manufacturer": "Littelfuse Inc.",
        "mpn": "0218005.MXP",
        "exact_part": "0218005.MXP",
        "category": "Fuses",
        "description": "5 A cartridge fuse",
    }
    assert physical_role_mismatch_reason(_protection_component("fuse"), candidate) == ""


def test_unanchored_model_battery_dimension_code_is_not_exact_product() -> None:
    synthetic = {
        "source_kind": "model",
        "manufacturer": "LP8043120-4S1P",
        "mpn": "LP8043120-4S1P",
        "exact_part": "LP8043120-4S1P",
    }
    assert _looks_like_synthetic_model_identity(synthetic) is True

    externally_anchored = {
        **synthetic,
        "source_kind": "distributor",
        "provider": "DigiKey",
        "product_url": "https://example.invalid/product/LP8043120-4S1P",
    }
    assert _looks_like_synthetic_model_identity(externally_anchored) is False


def test_production_distributor_callback_propagates_request_deadline(monkeypatch) -> None:
    schematic_evidence = pytest.importorskip("schematic_evidence")
    captured = []

    def fake_digikey(identity: str, *, deadline_monotonic=None):
        captured.append((identity, deadline_monotonic))
        return {
            "manufacturer": "Vendor",
            "mpn": identity,
            "manufacturer_product_url": "https://vendor.invalid/product",
        }

    monkeypatch.setattr(schematic_evidence, "_digikey_lookup", fake_digikey)
    monkeypatch.setattr(schematic_evidence, "_mouser_lookup", lambda *args, **kwargs: None)
    monkeypatch.setattr(schematic_evidence, "_nexar_lookup", lambda *args, **kwargs: None)
    schematic_evidence._reset_hardware_evidence_research_service_for_tests()
    try:
        service = schematic_evidence._hardware_evidence_research_service()
        deadline = time.monotonic() + 5.0
        hits = service.distributor_providers[0].discover(
            identity="PART-1",
            manufacturer="Vendor",
            domain="vendor.invalid",
            material={},
            documentation={},
            deadline_monotonic=deadline,
        )
        assert hits
        assert captured == [("PART-1", deadline)]
    finally:
        schematic_evidence._reset_hardware_evidence_research_service_for_tests()


def test_native_manufacturer_callback_propagates_request_deadline(monkeypatch) -> None:
    schematic_evidence = pytest.importorskip("schematic_evidence")
    captured = []

    def fake_native(domain, identity, *, max_results=24, deadline_monotonic=None):
        captured.append((domain, identity, deadline_monotonic))
        return [f"https://{domain}/products/{identity}"]

    monkeypatch.setattr(schematic_evidence, "_native_manufacturer_site_urls", fake_native)
    schematic_evidence._reset_hardware_evidence_research_service_for_tests()
    try:
        service = schematic_evidence._hardware_evidence_research_service()
        deadline = time.monotonic() + 5.0
        hits = service.manufacturer_discovery_provider.discover(
            identity="PART-2",
            manufacturer="Vendor",
            domain="vendor.invalid",
            material={},
            documentation={},
            deadline_monotonic=deadline,
        )
        assert hits
        assert captured == [("vendor.invalid", "PART-2", deadline)]
    finally:
        schematic_evidence._reset_hardware_evidence_research_service_for_tests()


def test_expired_research_deadline_does_not_start_fresh_legacy_crawl(monkeypatch) -> None:
    schematic_evidence = pytest.importorskip("schematic_evidence")

    class FailingResearchService:
        def research(self, *args, **kwargs):
            raise RuntimeError("provider exhausted at request deadline")

    monkeypatch.setattr(schematic_evidence, "MANUFACTURER_WEB_FALLBACK", True)
    monkeypatch.setattr(schematic_evidence, "_hardware_evidence_research_service", lambda: FailingResearchService())

    def forbidden_fallback(*args, **kwargs):
        raise AssertionError("legacy discovery must not start after the request deadline")

    monkeypatch.setattr(schematic_evidence, "_native_manufacturer_site_urls", forbidden_fallback)

    result = schematic_evidence._manufacturer_documentation_lookup(
        {
            "manufacturer": "STMicroelectronics",
            "exact_part": "STM32G0B1CBT6",
            "product_code": "STM32G0B1CBT6",
        },
        {
            "manufacturer": "STMicroelectronics",
            "mpn": "STM32G0B1CBT6",
        },
        [],
        allow_web_override=True,
        deadline_monotonic=time.monotonic() - 0.01,
    )
    assert result is None
