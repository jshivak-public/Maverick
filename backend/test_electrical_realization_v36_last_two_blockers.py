from __future__ import annotations

from architecture.pattern_compiler import deterministic_pattern_selection
from electrical_design.hardware_evidence_research import (
    FetchArtifact,
    HardwareEvidenceResearchService,
    ParsedDocument,
)
from product_identity import match_manufacturer_document, normalize_part_identity


def test_littelfuse_0154001_drt_binds_from_official_154_ordering_scheme():
    material = {
        "manufacturer": "Littelfuse",
        "mpn": "0154001.DRT",
        "exact_part": "0154001.DRT",
        "orderable_variant": "0154001.DRT",
    }
    official_text = """
    Littelfuse 154/154T/154L/154TL Series Surface Mount Fuses
    Ordering Information
    With Slo-Blo Fuse Installed
    Catalog Number 154001.0T  Ampere Rating (A) 1  Amp Code 1.0  Fuse Furnished 454001.0
    Part Numbering System
    0154 001. D R T L
    D = 1500 pieces
    R = Tape and Reel
    T = Time-Lag
    """
    result = match_manufacturer_document(
        normalize_part_identity(material),
        material=material,
        documentation={"manufacturer": "Littelfuse", "product_family": "154 Series"},
        pages=[{"page": 1, "text": official_text}],
    )
    assert result["accepted"] is True
    assert result["binding"] in {"exact_product", "product_family_variant"}
    assert result["orderable_variant"] == "0154001.DRT"


def test_littelfuse_exact_sku_no_longer_injects_a_product_specific_source():
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module

    module = _load_schematic_evidence_module()
    material = {"manufacturer": "Littelfuse", "mpn": "0154001.DRT", "exact_part": "0154001.DRT"}
    overridden = module._canonical_known_source_override(material, {"manufacturer": "Littelfuse"})
    assert overridden.get("datasheet_url", "") == ""
    assert overridden.get("manufacturer_product_url", "") == ""

def test_tmotor_exact_motor_no_longer_injects_a_product_specific_source():
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module

    module = _load_schematic_evidence_module()
    overridden = module._canonical_known_source_override(
        {"manufacturer": "T-MOTOR", "mpn": "V2207V2-1750KV", "exact_part": "V2207V2-1750KV"},
        {"manufacturer": "T-MOTOR", "mpn": "V2207V2-1750KV"},
    )
    assert overridden.get("manufacturer_product_url", "") == ""

def test_t_hobby_product_page_uses_browser_even_when_static_shell_has_lots_of_nav_text():
    url = "https://www.t-hobby.com/products/fpv-brushless-motor-v2207-v2"
    artifact = FetchArtifact(
        url=url,
        provider="direct_http",
        content=("<html><body>" + "navigation " * 800 + "</body></html>").encode(),
        content_type="text/html",
    )
    parsed = ParsedDocument(
        url=url,
        document_type="html",
        text="navigation " * 800,
        document_hash="static-shell",
    )
    assert HardwareEvidenceResearchService._needs_browser(artifact, parsed) is True


def test_four_s_drone_baseline_uses_tmotor_2550kv_not_1750kv():
    selection = deterministic_pattern_selection(
        "Design a 5-inch analog FPV drone with a 4S LiPo battery, four brushless motors, and a 4-in-1 ESC."
    )
    motor = next(item for item in selection["blocks"] if item["id"] == "motor_bank")
    assert selection["power"]["input_voltage_v"] == 14.8
    assert motor["exact_part"] == "T-Motor V2207V2-2550KV brushless motor"


def test_six_s_drone_baseline_keeps_lower_kv_tmotor_variant():
    selection = deterministic_pattern_selection(
        "Design a 5-inch analog FPV drone with a 6S LiPo battery, four brushless motors, and a 4-in-1 ESC."
    )
    motor = next(item for item in selection["blocks"] if item["id"] == "motor_bank")
    assert round(selection["power"]["input_voltage_v"], 1) == 22.2
    assert motor["exact_part"] == "T-Motor V2207V2-1750KV brushless motor"
