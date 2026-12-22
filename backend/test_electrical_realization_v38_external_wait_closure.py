from __future__ import annotations

import types
from pathlib import Path
import fitz

from architecture.pattern_compiler import compile_pattern_architecture, deterministic_pattern_selection
from electrical_design.evidence_adapter import ExistingEvidenceProvider, _failed_or_exhausted_source_urls
from electrical_design.part_resolution import evaluate_hard_constraints
from evidence_contract import extract_battery_ratings

DRONE = (
    "Design a 5-inch analog FPV drone under 800 grams with a 4S LiPo battery, "
    "four brushless motors, a 4-in-1 BLHeli_32 ESC, ExpressLRS and analog video."
)

def test_alternate_source_exclusions_only_remove_failed_sources(monkeypatch) -> None:
    provider = ExistingEvidenceProvider()
    stale = "https://www.t-hobby.com/products/stale-v2207"
    canonical = "https://store.tmotor.com/product/v2207-v2-fpv-motor.html"
    seed = {
        "component_id": "motor_bank", "implementation_level": "external_device",
        "manufacturer": "T-MOTOR", "mpn": "V2207V2-2550KV", "exact_part": "V2207V2-2550KV",
        "maverick_replaceable_identity": True,
        "official_source_candidates": [
            {"source_url": stale, "source_type": "html", "domain_trusted": True, "fetch_status": "fetch_failed", "failure": "IDENTITY_BINDING_FAILED"},
            {"source_url": canonical, "source_type": "html", "domain_trusted": True, "fetch_status": "not_fetched", "failure": ""},
        ],
    }
    assert _failed_or_exhausted_source_urls(seed) == [stale]
    captured = {}
    def fake_resolve(self, candidate, **kwargs):
        captured.update(candidate); return dict(candidate)
    monkeypatch.setattr(provider, "resolve_evidence", types.MethodType(fake_resolve, provider))
    provider._attempt_alternate_manufacturer_source_recovery(seed)
    assert captured["proof_task_excluded_source_urls"] == [stale]
    assert canonical not in captured["proof_task_excluded_source_urls"]

def test_cnhl_battery_page_ratings_satisfy_4s_hard_constraints() -> None:
    ratings = extract_battery_ratings("""
    CNHL Black Series 2000mAh 14.8V 4S 100C LiPo Battery
    Stock Number 2001004BK
    Capacity: 2000mAh
    Voltage: 14.8V / 4S1P
    Discharge Rate: 100C Continual / 200C Burst
    Chemistry: LiPo
    Plug: XT60
    """, page=1)
    result = evaluate_hard_constraints(
        {"manufacturer": "CNHL", "mpn": "2001004BK", "exact_part": "2001004BK", "evidence": {"battery_ratings": ratings}},
        {"series_cells": 4, "chemistry": "LiPo", "min_capacity_mah": 1800, "max_capacity_mah": 2200, "min_discharge_c": 100},
    )
    assert result["hard_constraint_pass"] is True
    assert result["rejection_reasons"] == []
    assert result["unverified_constraints"] == []

def test_default_4s_fpv_compiles_reference_candidates_without_promoting_unverified_identity() -> None:
    raw = compile_pattern_architecture(DRONE, deterministic_pattern_selection(DRONE))
    requirements = {item["component_id"]: item for item in raw["architecture"]["component_requirements"]}
    components = {item["id"]: item for item in raw["architecture"]["components"]}
    source_identity = requirements["operating_source"]["preferred_candidates"][0]["identity"]
    esc_identity = requirements["esc"]["preferred_candidates"][0]["identity"]
    motor_identity = requirements["motor_bank"]["preferred_candidates"][0]["identity"]
    supervisor = requirements["voltage_reset_supervisor"]["preferred_candidates"][0]
    assert source_identity["manufacturer_product_number"] == "2001004BK" and source_identity["identity_binding_status"] == "UNANCHORED"
    assert esc_identity["manufacturer_product_number"] == "30902063" and esc_identity["identity_binding_status"] == "UNANCHORED"
    assert motor_identity["product_family"] == "V2207 V2" and motor_identity["variant_attributes"] == {"kv": 2550}
    assert supervisor["label"].endswith("MCP130T-315I/TT") and "identity" not in supervisor
    assert "input_protection" not in components

def test_explicit_reverse_polarity_request_still_synthesizes_protection_stage() -> None:
    prompt = DRONE + " Add reverse polarity protection and TVS input protection."
    raw = compile_pattern_architecture(prompt, deterministic_pattern_selection(prompt))
    protection = next(item for item in raw["architecture"]["components"] if item["id"] == "input_protection")
    assert protection["implementation_requirement"]["physical_roles"] == ["mosfet", "tvs"]

def test_pdf_page_selector_keeps_ordering_information_page(tmp_path: Path) -> None:
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module
    module = _load_schematic_evidence_module()
    path = tmp_path / "ordering-table.pdf"
    doc = fitz.open()
    for page_number in range(1, 9):
        page = doc.new_page()
        text = "ORDERING INFORMATION\nMicrochip MCP130 Family\nMCP130T-315I/TT SOT-23 Open Drain Reset Supervisor" if page_number == 6 else f"General overview page {page_number}"
        page.insert_text((72, 72), text)
    doc.save(path); doc.close()
    pages = module._extract_pdf_pages(path)
    selected = {item["page"]: item["text"] for item in pages}
    assert 6 in selected and "MCP130T-315I/TT" in selected[6]

def test_hobbywing_exact_sku_does_not_live_in_generic_source_override():
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module
    module = _load_schematic_evidence_module()
    routed = module._canonical_known_source_override(
        {"manufacturer": "Hobbywing", "mpn": "30902063", "exact_part": "30902063"},
        {"manufacturer": "Hobbywing", "mpn": "30902063"},
    )
    assert routed.get("manufacturer_product_url", "") == ""

