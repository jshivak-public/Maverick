from __future__ import annotations

from architecture.pattern_compiler import compile_pattern_architecture, deterministic_pattern_selection
from electrical_design.hardware_evidence_research import FetchArtifact, HardwareEvidenceResearchService, ParsedDocument
from electrical_design.part_resolution import _looks_like_synthetic_model_identity
from electrical_design.selection_contract import normalize_selection_constraints


DRONE = (
    "Design a 5-inch analog FPV drone under 800 grams with a 4S LiPo battery, "
    "four brushless motors, a 4-in-1 BLHeli_32 ESC, ExpressLRS and analog video."
)


def test_fpv_4s_compiler_keeps_cnhl_as_unanchored_preferred_candidate_not_material_truth():
    selection = deterministic_pattern_selection(DRONE)
    assert selection["power"]["exact_source"] == "4S LiPo rechargeable battery pack"
    preferred = selection["power"]["source_preferred_candidates"][0]
    assert preferred["identity"]["manufacturer"] == "CNHL"
    assert preferred["identity"]["manufacturer_product_number"] == "2001004BK"
    assert preferred["identity"]["identity_binding_status"] == "UNANCHORED"
    raw = compile_pattern_architecture(DRONE, selection)
    requirement = next(item for item in raw["architecture"]["component_requirements"] if item["component_id"] == "operating_source")
    assert requirement["preferred_candidates"][0]["identity"]["manufacturer_product_number"] == "2001004BK"


def test_fpv_high_current_default_does_not_invent_series_input_protection():
    selection = deterministic_pattern_selection(DRONE)
    raw = compile_pattern_architecture(DRONE, selection)
    component_ids = {item["id"] for item in raw["architecture"]["components"]}
    assert "input_protection" not in component_ids
    assert "input_protection__mosfet" not in component_ids
    assert "input_protection__diode" not in component_ids
    assert "input_protection__fuse" not in component_ids


def test_standard_3v3_reset_supervisor_is_reference_preference_until_evidence_binds_orderable():
    selection = deterministic_pattern_selection(DRONE)
    raw = compile_pattern_architecture(DRONE, selection)
    material = next(item for item in raw["architecture"]["materials"] if item["id"] == "voltage_reset_supervisor")
    assert material["manufacturer"] == ""
    assert material["mpn"] == ""
    assert material["exact_part"].endswith("MCP130T-315I/TT")
    requirement = next(item for item in raw["architecture"]["component_requirements"] if item["component_id"] == "voltage_reset_supervisor")
    assert requirement["preferred_candidates"][0]["label"].endswith("MCP130T-315I/TT")
    component = next(item for item in raw["architecture"]["components"] if item["id"] == "voltage_reset_supervisor")
    assert component["implementation_requirement"]["requires_product_selection"] is False


def test_open_drain_requirement_is_preserved_as_hard_selection_constraint():
    constraints = normalize_selection_constraints({
        "part_search_query": "open-drain voltage reset supervisor for a 3.3 V nominal management rail"
    })
    assert constraints["output_topology"] == "open_drain"


def test_nonexistent_emax_eco_ii_2550kv_is_rejected_when_model_only():
    assert _looks_like_synthetic_model_identity({
        "source_kind": "model",
        "manufacturer": "EMAX",
        "mpn": "ECOII-2207-2550KV",
        "exact_part": "ECOII-2207-2550KV",
    }) is True
    assert _looks_like_synthetic_model_identity({
        "source_kind": "model",
        "manufacturer": "EMAX",
        "mpn": "ECOII-2207-2400KV",
        "exact_part": "ECOII-2207-2400KV",
    }) is False


def test_tmotor_store_product_page_is_browser_preferred():
    url = "https://store.tmotor.com/product/v2207-v2-fpv-motor.html"
    artifact = FetchArtifact(
        url=url,
        provider="direct_http",
        content=("<html><body>" + "navigation " * 800 + "</body></html>").encode(),
        content_type="text/html",
    )
    parsed = ParsedDocument(url=url, document_type="html", text="navigation " * 800, document_hash="shell")
    assert HardwareEvidenceResearchService._needs_browser(artifact, parsed) is True


def test_manufacturer_adapters_replace_exact_live_part_source_routes():
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module
    module = _load_schematic_evidence_module()

    # Product-specific CNHL source injection was a live-blocker workaround and is gone.
    cnhl = module._canonical_known_source_override(
        {"manufacturer": "CNHL", "mpn": "2001004BK", "exact_part": "2001004BK"},
        {"manufacturer": "CNHL", "mpn": "2001004BK"},
    )
    assert cnhl.get("manufacturer_product_url", "") == ""

    # Microchip source construction is now family-generic.
    mcp = module._canonical_known_source_override(
        {"manufacturer": "Microchip Technology", "mpn": "MCP130T-315I/TT"},
        {"manufacturer": "Microchip Technology", "mpn": "MCP130T-315I/TT"},
    )
    assert mcp["manufacturer_product_url"] == "https://www.microchip.com/en-us/product/MCP130"

    # The old one-device diode PDF route is not synthesized anymore.
    diode = module._canonical_known_source_override(
        {"manufacturer": "Diodes Incorporated", "mpn": "1N5822-T"},
        {"manufacturer": "Diodes Incorporated", "mpn": "1N5822-T"},
    )
    assert diode.get("datasheet_url", "") == ""

