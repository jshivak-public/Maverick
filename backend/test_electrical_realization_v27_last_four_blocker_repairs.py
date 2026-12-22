from __future__ import annotations

import time
import types

import pytest

from evidence_contract import extract_battery_ratings, normalize_implementation_evidence
from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.part_state import _ratings_present
from product_identity import match_manufacturer_document


def _manufacturer_record(evidence_id: str, source_url: str) -> dict:
    return {
        "evidence_id": evidence_id,
        "authority": "manufacturer",
        "source_type": "manufacturer_datasheet_mirror",
        "source_url": source_url,
        "content_hash": f"hash-{evidence_id}",
        "identity_binding": "exact_product",
        "document_authorship_verified": True,
    }


def test_maxim_plus_t_orderable_suffix_can_bind_documented_base_code() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Analog Devices",
            "mpn": "MAX809TEXR+T",
            "orderable_variant": "MAX809TEXR+T",
        },
        documentation={"manufacturer": "Analog Devices", "product_family": "MAX809"},
        pages=[{
            "page": 6,
            "text": "Ordering Information\nMAX809TEXR 3 SC70\n+ denotes lead-free package. T = Tape and reel.",
        }],
    )
    assert result["accepted"] is True
    assert result["match_strength"] == "orderable_packaging_suffix"
    assert result["packaging_base_identity"] == "MAX809TEXR"


def test_plus_t_rule_does_not_strip_unrelated_electrical_suffix() -> None:
    result = match_manufacturer_document(
        {
            "manufacturer": "Analog Devices",
            "mpn": "MAX809TEXS+T",
            "orderable_variant": "MAX809TEXS+T",
        },
        documentation={"manufacturer": "Analog Devices", "product_family": "MAX809"},
        pages=[{"page": 6, "text": "MAX809TEXR 3 SC70\nMAX809TEUR 3 SOT23"}],
    )
    # +T itself is packaging-only, but the undocumented TEXS base must not be
    # fuzzily converted into TEXR/TEUR or accepted as a real orderable part.
    assert result["accepted"] is False


def test_catalog_fetch_timeout_tries_authorized_mirror_before_retrying_same_url(monkeypatch) -> None:
    provider = ExistingEvidenceProvider(deadline_monotonic=time.monotonic() + 30)
    calls: list[dict] = []

    def fake_resolve(self, candidate, *, force=False, evidence_scope_override="", targeted_evidence_types=None, escalation=""):
        calls.append({"candidate": dict(candidate), "escalation": escalation})
        result = dict(candidate)
        if candidate.get("proof_task_authorized_mirror_only") is True:
            record = _manufacturer_record("stm32-mirror-v27", "https://authorized.example/stm32.pdf")
            result["evidence_records"] = [record]
            result["evidence"] = {"document_hash": record["content_hash"], "evidence_records": [record]}
            return result
        result["official_source_candidates"] = [{
            "source_url": "https://semiconductor-v27.example/stm32.pdf",
            "source_type": "pdf",
            "domain_trusted": True,
            "fetch_status": "fetch_failed",
            "failure": "FETCH_TIMEOUT",
        }]
        return result

    monkeypatch.setattr(provider, "resolve_evidence", types.MethodType(fake_resolve, provider))
    candidate = {
        "component_id": "primary_controller",
        "implementation_level": "bare_ic",
        "manufacturer": "Example Semiconductor V27",
        "mpn": "EXM27STM32A",
        "exact_part": "EXM27STM32A",
        "datasheet_url": "https://semiconductor-v27.example/stm32.pdf",
        "documentation": {"manufacturer": "Example Semiconductor V27", "mpn": "EXM27STM32A", "datasheet_url": "https://semiconductor-v27.example/stm32.pdf"},
        "official_source_candidates": [{
            "source_url": "https://semiconductor-v27.example/stm32.pdf",
            "source_type": "pdf",
            "domain_trusted": True,
            "fetch_status": "not_fetched",
        }],
    }

    result = provider.fetch_official_document_evidence(candidate)

    assert len(calls) == 2
    assert calls[0]["candidate"]["proof_task_target_source_url"] == "https://semiconductor-v27.example/stm32.pdf"
    assert calls[1]["candidate"]["proof_task_authorized_mirror_only"] is True
    assert result["authorized_mirror_recovery_attempted"] is True
    assert result["evidence_records"][0]["evidence_id"] == "stm32-mirror-v27"


def test_finished_device_terminal_404_rotates_once_to_alternate_first_party_source(monkeypatch) -> None:
    provider = ExistingEvidenceProvider(deadline_monotonic=time.monotonic() + 30)
    calls: list[dict] = []

    def fake_resolve(self, candidate, *, force=False, evidence_scope_override="", targeted_evidence_types=None, escalation=""):
        calls.append({"candidate": dict(candidate), "escalation": escalation, "scope": evidence_scope_override})
        result = dict(candidate)
        if escalation == "alternate_official_source":
            record = _manufacturer_record("tmotor-alt-v27", "https://www.t-hobby.com/products/fpv-brushless-motor-v2207-v2")
            result["manufacturer_product_url"] = record["source_url"]
            result["official_product_url"] = record["source_url"]
            result["evidence_records"] = [record]
            result["evidence"] = {"document_hash": record["content_hash"], "evidence_records": [record]}
            return result
        result["official_source_candidates"] = [{
            "source_url": "https://tmotor.com/old-v2207",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "fetch_failed",
            "failure": "FETCH_NOT_FOUND",
        }]
        return result

    monkeypatch.setattr(provider, "resolve_evidence", types.MethodType(fake_resolve, provider))
    candidate = {
        "component_id": "motor_bank",
        "implementation_level": "external_device",
        "manufacturer": "T-MOTOR",
        "mpn": "V2207V2-1750KV",
        "exact_part": "V2207V2-1750KV",
        "manufacturer_product_url": "https://tmotor.com/old-v2207",
        "documentation": {"manufacturer": "T-MOTOR", "mpn": "V2207V2-1750KV", "manufacturer_product_url": "https://tmotor.com/old-v2207"},
        "official_source_candidates": [{
            "source_url": "https://tmotor.com/old-v2207",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "not_fetched",
        }],
    }

    result = provider.verify_manufacturer_evidence(candidate)

    assert len(calls) == 2
    assert calls[0]["escalation"] == ""
    assert calls[1]["escalation"] == "alternate_official_source"
    assert calls[1]["scope"] == "identity_electrical"
    assert calls[1]["candidate"]["manufacturer_product_url"] == ""
    assert result["alternate_manufacturer_source_recovery_attempted"] is True
    assert result["evidence_records"][0]["evidence_id"] == "tmotor-alt-v27"


def test_tmotor_registry_trusts_current_first_party_hobby_store_domains(tmp_path) -> None:
    registry = ManufacturerRegistry(cache_path=tmp_path / "manufacturer_registry.json")
    assert registry.is_domain_trusted("T-MOTOR", "https://www.t-hobby.com/products/fpv-brushless-motor-v2207-v2")
    assert registry.is_domain_trusted("T-Motor", "https://www.tmotorhobby.com/mobile/goods.php?id=1040")


def test_maxim_legacy_brand_normalizes_to_analog_devices_authority(tmp_path) -> None:
    registry = ManufacturerRegistry(cache_path=tmp_path / "manufacturer_registry.json")
    assert registry.canonical_name("Maxim Integrated") == "Analog Devices"
    assert registry.is_domain_trusted("Maxim Integrated", "https://www.analog.com/en/products/max809t.html")


def test_self_powered_buzzer_battery_capacity_counts_as_verified_rating_fact() -> None:
    ratings = []
    ratings.extend(extract_battery_ratings("Battery type: 80mAh LiPo", page=1))
    ratings.extend(extract_battery_ratings("Battery capacity: 0.3 Watt Hours", page=1))
    assert any(item.get("capacity_mah") == 80.0 for item in ratings)
    assert any(item.get("energy_wh") == 0.3 for item in ratings)
    evidence = normalize_implementation_evidence(
        {"implementation_level": "external_device"},
        {"battery_ratings": ratings},
    )
    assert evidence["battery_ratings"] == ratings
    assert _ratings_present({"evidence": evidence}) is True


def test_motor_lipo_series_count_is_preserved_as_source_grounded_battery_rating() -> None:
    ratings = extract_battery_ratings("Rated Voltage (LiPo): 5-6S", page=1)
    assert any(
        item.get("minimum_series_cells") == 5 and item.get("maximum_series_cells") == 6
        for item in ratings
    )


def test_chemistry_without_numeric_battery_fact_does_not_count_as_rating() -> None:
    assert extract_battery_ratings("Battery chemistry: LiPo", page=1) == []
