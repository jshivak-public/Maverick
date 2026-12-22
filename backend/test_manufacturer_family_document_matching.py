from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

import electrical_design.manufacturer_registry as registry_module
from electrical_design.implementation_proof import build_implementation_proof
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService
from product_identity import match_manufacturer_document, normalize_part_identity
from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module


def _pages(text: str):
    return [{"page": 1, "text": text}]


def test_normalized_identity_does_not_treat_description_as_mpn():
    identity = normalize_part_identity(
        {"manufacturer": "Texas Instruments", "implementation_level": "bare_ic"},
        display_query="Texas Instruments TPS3431SDRBR plus management-rail-compatible open-drain reset supervisor",
    )
    assert identity["manufacturer"] == "Texas Instruments"
    assert identity["mpn"] == "TPS3431SDRBR"
    assert identity["exact_product"] == "TPS3431SDRBR"
    assert identity["display_description"].startswith("Texas Instruments TPS3431SDRBR")


def test_tps3431_orderable_variant_matches_official_family_datasheet():
    identity = normalize_part_identity({"manufacturer": "Texas Instruments", "mpn": "TPS3431SDRBR"})
    result = match_manufacturer_document(
        identity,
        material={"manufacturer": "Texas Instruments", "mpn": "TPS3431SDRBR"},
        documentation={"manufacturer": "Texas Instruments", "product_family": "TPS3431"},
        pages=_pages(
            "TPS3431 Programmable Watchdog Timer Family\n"
            "Ordering Information\nTPS3431SDRBR VSON 8-pin tape and reel\n"
        ),
    )
    assert result["accepted"] is True
    assert result["binding"] == "product_family_variant"
    assert result["product_family"] == "TPS3431"
    assert result["orderable_variant"] == "TPS3431SDRBR"


def test_max_m10s_orderable_variant_matches_official_family_datasheet():
    identity = normalize_part_identity({"manufacturer": "u-blox", "mpn": "MAX-M10S-00B"})
    result = match_manufacturer_document(
        identity,
        material={"manufacturer": "u-blox", "mpn": "MAX-M10S-00B"},
        documentation={"manufacturer": "u-blox", "product_family": "MAX-M10S"},
        pages=_pages(
            "MAX-M10S GNSS Module Integration Manual\n"
            "Ordering codes and variants\nMAX-M10S-00B LGA 24-pin\n"
        ),
    )
    assert result["accepted"] is True
    assert result["binding"] == "product_family_variant"
    assert result["product_family"] == "MAX-M10S"
    assert result["orderable_variant"] == "MAX-M10S-00B"


def test_wrong_family_same_manufacturer_is_rejected():
    identity = normalize_part_identity({"manufacturer": "Texas Instruments", "mpn": "TPS3431SDRBR"})
    result = match_manufacturer_document(
        identity,
        material={"manufacturer": "Texas Instruments", "mpn": "TPS3431SDRBR"},
        documentation={"manufacturer": "Texas Instruments", "product_family": "TPS3430"},
        pages=_pages("TPS3430 Family Datasheet\nOrdering Information TPS3430DRCR VSON 10-pin"),
    )
    assert result["accepted"] is False
    assert result["reason"] in {"family_without_orderable_variant_proof", "selected_product_not_identified"}


def test_similar_text_different_manufacturer_is_rejected():
    identity = normalize_part_identity({"manufacturer": "Texas Instruments", "mpn": "TPS3431SDRBR"})
    result = match_manufacturer_document(
        identity,
        material={"manufacturer": "Texas Instruments", "mpn": "TPS3431SDRBR"},
        documentation={"manufacturer": "Acme Semiconductor", "product_family": "TPS3431"},
        pages=_pages("TPS3431 family documentation\nOrdering Information TPS3431SDRBR VSON 8-pin"),
    )
    assert result["accepted"] is False
    assert result["reason"] == "manufacturer_mismatch"


def test_exact_variant_with_incompatible_package_or_pinout_is_rejected():
    identity = normalize_part_identity({
        "manufacturer": "Texas Instruments",
        "mpn": "TPS3431SDRBR",
        "package": "SOIC",
    })
    result = match_manufacturer_document(
        identity,
        material={"manufacturer": "Texas Instruments", "mpn": "TPS3431SDRBR", "package": "SOIC", "pin_count": 14},
        documentation={
            "manufacturer": "Texas Instruments",
            "product_family": "TPS3431",
            "orderable_variants": [{"mpn": "TPS3431SDRBR", "package": "VSON", "pin_count": 8}],
        },
        pages=_pages("TPS3431 Family Datasheet\nTPS3431SDRBR VSON 8-pin"),
    )
    assert result["accepted"] is False
    assert result["reason"] == "variant_incompatible"
    assert "mismatch" in result["incompatibility"]


def test_family_document_exact_orderable_part_table_is_strongest_match():
    identity = normalize_part_identity({"manufacturer": "Texas Instruments", "mpn": "TPS3431SDRBR"})
    result = match_manufacturer_document(
        identity,
        material={"manufacturer": "Texas Instruments", "mpn": "TPS3431SDRBR"},
        documentation={
            "manufacturer": "Texas Instruments",
            "product_family": "TPS3431",
            "orderable_variants": [
                {"mpn": "TPS3431SDRBR", "package": "VSON", "pin_count": 8, "table_context": True},
                {"mpn": "TPS3431SDRBT", "package": "VSON", "pin_count": 8, "table_context": True},
            ],
        },
        pages=_pages("TPS3431 Family Datasheet\nOrdering Information TPS3431SDRBR VSON 8-pin"),
    )
    assert result["accepted"] is True
    assert result["binding"] == "product_family_variant"
    assert result["match_strength"] == "exact_orderable_table"


def test_family_document_without_variant_membership_evidence_remains_unresolved():
    identity = normalize_part_identity({"manufacturer": "Texas Instruments", "mpn": "TPS3431SDRBR"})
    result = match_manufacturer_document(
        identity,
        material={"manufacturer": "Texas Instruments", "mpn": "TPS3431SDRBR"},
        documentation={"manufacturer": "Texas Instruments", "product_family": "TPS3431"},
        pages=_pages("TPS3431 Family Datasheet\nElectrical Characteristics\nSupply 1.8 V to 6.5 V"),
    )
    assert result["accepted"] is False
    assert result["reason"] == "family_without_orderable_variant_proof"


def test_promoted_family_evidence_retains_exact_mpn_and_provenance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    registry = ManufacturerRegistry(tmp_path / "manufacturer_registry.json")
    registry.register_verified("Texas Instruments", "ti.com", trust_basis="verified_official_domain")
    registry_module._DEFAULT_REGISTRY = registry
    module = _load_schematic_evidence_module()
    monkeypatch.setenv("SCHEMATIC_EVIDENCE_LLM_EXTRACTION", "0")

    material = {
        "id": "watchdog",
        "manufacturer": "Texas Instruments",
        "mpn": "TPS3431SDRBR",
        "exact_part": "TPS3431SDRBR",
        "implementation_level": "bare_ic",
        "package": "VSON",
        "pin_count": 8,
    }
    documentation = {
        "manufacturer": "Texas Instruments",
        "mpn": "TPS3431SDRBR",
        "product_family": "TPS3431",
        "datasheet_url": "https://www.ti.com/lit/ds/symlink/tps3431.pdf",
    }
    evidence = {
        "document_hash": "sha256:tps3431",
        "supply_ranges": [{"minimum_v": 1.8, "maximum_v": 6.5}],
        "evidence_records": [],
    }
    promoted, record = module._promote_official_evidence_record(
        material,
        documentation,
        evidence,
        pages=_pages("TPS3431 Family Datasheet\nOrdering Information TPS3431SDRBR VSON 8-pin"),
        source_url=documentation["datasheet_url"],
        content_hash="sha256:tps3431",
    )
    assert record is not None
    assert record["identity_binding"] == "product_family_variant"
    assert record["mpn"] == "TPS3431SDRBR"
    assert record["product_family"] == "TPS3431"
    assert record["family_relationship"]["proven"] is True
    assert record["family_relationship"]["evidence_id"] == record["evidence_id"]
    assert promoted["normalized_identity"]["mpn"] == "TPS3431SDRBR"
    assert promoted["normalized_identity"]["product_family"] == "TPS3431"

    proof_candidate = {
        **material,
        "datasheet_url": documentation["datasheet_url"],
        "manufacturer_domain_trusted": True,
        "evidence": promoted,
        "evidence_records": promoted["evidence_records"],
        "normalized_identity": promoted["normalized_identity"],
        "family_relationship": promoted["family_relationship"],
        "evidence_ids": [record["evidence_id"]],
    }
    proof = build_implementation_proof(proof_candidate)
    assert proof["checks"]["datasheet_or_official_documentation"] == "pass"
    assert proof["checks"]["evidence"] == "pass"
    assert proof_candidate["mpn"] == "TPS3431SDRBR"


class _NeverCalledProvider:
    def __init__(self):
        self.calls = 0

    def resolve_evidence(self, candidate, *, force=False):
        self.calls += 1
        raise AssertionError("cached proven family relationship should avoid re-resolution")


def test_proven_family_relationship_is_reused_from_part_cache(tmp_path: Path):
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    record = {
        "component_id": "watchdog",
        "manufacturer": "Texas Instruments",
        "mpn": "TPS3431SDRBR",
        "exact_part": "TPS3431SDRBR",
        "product_family": "TPS3431",
        "orderable_variant": "TPS3431SDRBR",
        "implementation_level": "bare_ic",
        "datasheet_url": "https://www.ti.com/lit/ds/symlink/tps3431.pdf",
        "manufacturer_domain_trusted": True,
        "evidence_revision": "sha256:tps3431",
        "normalized_identity": {
            "manufacturer": "Texas Instruments",
            "exact_product": "TPS3431SDRBR",
            "mpn": "TPS3431SDRBR",
            "model": "",
            "product_family": "TPS3431",
            "package_variant": "",
            "orderable_variant": "TPS3431SDRBR",
            "implementation_level": "bare_ic",
            "user_locked_identity": False,
            "display_description": "",
            "family_relationship": {
                "proven": True,
                "manufacturer": "Texas Instruments",
                "product_family": "TPS3431",
                "orderable_variant": "TPS3431SDRBR",
                "evidence_id": "family-proof-1",
                "content_hash": "sha256:tps3431",
            },
        },
        "family_relationship": {
            "proven": True,
            "manufacturer": "Texas Instruments",
            "product_family": "TPS3431",
            "orderable_variant": "TPS3431SDRBR",
            "evidence_id": "family-proof-1",
            "content_hash": "sha256:tps3431",
        },
        "evidence_ids": ["family-proof-1"],
        "evidence_records": [{
            "evidence_id": "family-proof-1",
            "source_type": "manufacturer_datasheet",
            "source_url": "https://www.ti.com/lit/ds/symlink/tps3431.pdf",
            "source_domain": "ti.com",
            "authority": "manufacturer",
            "manufacturer": "Texas Instruments",
            "product_family": "TPS3431",
            "exact_product": "TPS3431SDRBR",
            "mpn": "TPS3431SDRBR",
            "orderable_variant": "TPS3431SDRBR",
            "verified_domain": True,
            "identity_binding": "product_family_variant",
            "identity_match_strength": "exact_orderable_table",
            "family_relationship": {"proven": True, "product_family": "TPS3431", "orderable_variant": "TPS3431SDRBR", "evidence_id": "family-proof-1", "content_hash": "sha256:tps3431"},
            "content_hash": "sha256:tps3431",
        }],
        "evidence": {
            "document_hash": "sha256:tps3431",
            "evidence_records": [{
                "evidence_id": "family-proof-1",
                "source_type": "manufacturer_datasheet",
                "source_url": "https://www.ti.com/lit/ds/symlink/tps3431.pdf",
                "source_domain": "ti.com",
                "authority": "manufacturer",
                "manufacturer": "Texas Instruments",
                "product_family": "TPS3431",
                "exact_product": "TPS3431SDRBR",
                "mpn": "TPS3431SDRBR",
                "verified_domain": True,
                "identity_binding": "product_family_variant",
                "content_hash": "sha256:tps3431",
            }],
        },
    }
    cache.put(record)
    provider = _NeverCalledProvider()
    service = PartResolutionService(provider=provider, cache=cache)
    candidate = {
        "component_id": "watchdog",
        "manufacturer": "Texas Instruments",
        "mpn": "TPS3431SDRBR",
        "exact_part": "TPS3431SDRBR",
        "implementation_level": "bare_ic",
    }
    resolved = service._resolve_evidence(candidate, force=False)
    assert provider.calls == 0
    assert resolved["mpn"] == "TPS3431SDRBR"
    assert resolved["product_family"] == "TPS3431"
    assert resolved["family_relationship"]["proven"] is True


def test_family_datasheet_flows_through_full_evidence_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    registry = ManufacturerRegistry(tmp_path / "manufacturer_registry.json")
    registry.register_verified("Texas Instruments", "ti.com", trust_basis="verified_official_domain")
    registry_module._DEFAULT_REGISTRY = registry
    module = _load_schematic_evidence_module()
    module.MANUFACTURER_WEB_FALLBACK = False
    module.RESULT_CACHE = tmp_path / "results"
    module.DOCUMENT_CACHE = tmp_path / "documents"
    module.FACT_CACHE = tmp_path / "facts"
    for path in (module.RESULT_CACHE, module.DOCUMENT_CACHE, module.FACT_CACHE):
        path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SCHEMATIC_EVIDENCE_LLM_EXTRACTION", "0")
    url = "https://www.ti.com/lit/ds/symlink/tps3431.pdf"
    module._download_datasheet = lambda _url: (tmp_path / "tps3431.pdf", "sha256:tps3431-full")
    module._extract_pdf_pages = lambda _path: _pages(
        "TPS3431 Programmable Watchdog Timer Family\n"
        "Ordering Information TPS3431SDRBR VSON 8-pin\n"
        "Recommended supply 1.8 V to 6.5 V\n"
    )

    resolved = module._resolve_single_material({
        "id": "watchdog",
        "type": "watchdog supervisor",
        "component_form": "bare_ic",
        "implementation_level": "bare_ic",
        "manufacturer": "Texas Instruments",
        "mpn": "TPS3431SDRBR",
        "exact_part": "TPS3431SDRBR",
        "package": "VSON",
        "pin_count": 8,
        "datasheet_url": url,
    })
    record = resolved["evidence_records"][0]
    assert record["identity_binding"] == "product_family_variant"
    assert record["mpn"] == "TPS3431SDRBR"
    assert record["product_family"] == "TPS3431"
    assert resolved["normalized_identity"]["mpn"] == "TPS3431SDRBR"
    assert resolved["normalized_identity"]["product_family"] == "TPS3431"
    assert resolved["family_relationship"]["content_hash"] == "sha256:tps3431-full"


def test_variant_specific_interface_or_channel_difference_is_rejected():
    identity = normalize_part_identity({"manufacturer": "Acme Semiconductor", "mpn": "SENSE100-4CH"})
    result = match_manufacturer_document(
        identity,
        material={
            "manufacturer": "Acme Semiconductor",
            "mpn": "SENSE100-4CH",
            "channel_count": 4,
            "interface": "SPI",
        },
        documentation={
            "manufacturer": "Acme Semiconductor",
            "product_family": "SENSE100",
            "orderable_variants": [{
                "mpn": "SENSE100-4CH",
                "channel_count": 2,
                "interface": "I2C",
            }],
        },
        pages=_pages("SENSE100 family\nOrdering Information SENSE100-4CH"),
    )
    assert result["accepted"] is False
    assert result["reason"] == "variant_incompatible"
    assert "mismatch" in result["incompatibility"]
