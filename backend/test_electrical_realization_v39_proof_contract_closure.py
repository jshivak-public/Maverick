from __future__ import annotations

from electrical_design.evidence_adapter import _next_fetch_source, _rehydrate_official_sources
from electrical_design.part_resolution import _existing_candidate, evaluate_hard_constraints
from electrical_design.proof_work_queue import EXTRACT_RATINGS, build_proof_work_queue
from electrical_design.realization import classify_component
from electrical_design.implementation_proof import build_implementation_proof
from product_identity import match_manufacturer_document, normalize_part_identity


def _manufacturer_record(url: str, *, binding: str = "exact_product") -> dict:
    return {
        "evidence_id": "manufacturer-test-record",
        "authority": "manufacturer",
        "manufacturer": "CNHL",
        "source_url": url,
        "verified_domain": True,
        "identity_binding": binding,
        "content_hash": "abc123",
        "promoted_proof_fields": ["official_manufacturer_documentation", "evidence"],
    }


def test_hobbywing_numeric_product_number_survives_architecture_normalization_and_is_module() -> None:
    component = {
        "id": "esc",
        "label": "4-channel 4-in-1 electronic speed controller",
        "type": "Driver",
        "manufacturer": "Hobbywing",
        "mpn": "30902063",
        "exact_part": "Hobbywing XRotor Micro 60A 4in1 BLHeli_32 DShot1200 30902063",
    }
    role = classify_component(component)
    assert role["implementation_class"] == "prebuilt_module"
    candidate = _existing_candidate(component, role["implementation_class"])
    assert candidate is not None
    assert candidate["mpn"] == "30902063"
    assert candidate["orderable_variant"] == "30902063"


def test_unbranded_numeric_requirement_is_not_promoted_as_mpn() -> None:
    component = {
        "id": "generic",
        "label": "generic device",
        "mpn": "30902063",
        "exact_part": "generic 30902063",
    }
    assert _existing_candidate(component, "prebuilt_module") is None


def test_bound_battery_with_unknown_capacity_constraints_schedules_rating_extraction() -> None:
    url = "https://chinahobbyline.com/products/cnhl-2001004bk"
    selected = {
        "component_id": "operating_source",
        "implementation_level": "prebuilt_module",
        "manufacturer": "CNHL",
        "mpn": "2001004BK",
        "exact_part": "CNHL Black Series 2000mAh 14.8V 4S 100C LiPo Battery 2001004BK",
        "manufacturer_product_url": url,
        "hard_constraint_pass": None,
        "hard_constraint_count": 5,
        "unverified_constraints": ["series_cells", "chemistry", "min_capacity_mah", "max_capacity_mah", "min_discharge_c"],
        "evidence": {
            "document_hash": "abc123",
            "evidence_records": [_manufacturer_record(url)],
        },
    }
    selected["implementation_proof"] = build_implementation_proof(selected)
    queue = build_proof_work_queue({"id": "operating_source"}, selected, include_downstream=False)
    assert queue
    assert queue[0]["task_type"] == EXTRACT_RATINGS


def test_fresh_canonical_source_outranks_stale_cached_source_without_product_routes() -> None:
    candidate = {
        "manufacturer": "Acme Semiconductor",
        "mpn": "ACM1234",
        "exact_part": "ACM1234",
        "official_source_candidates": [
            {
                "source_url": "https://stale.example.invalid/old-source",
                "source_type": "manufacturer_product_page",
                "authority": "manufacturer",
                "domain_trusted": True,
                "discovery_method": "cache_rehydration",
                "source_ranking": 999999,
                "fetch_status": "not_fetched",
            },
            {
                "source_url": "https://acme.example/products/ACM1234",
                "source_type": "manufacturer_product_page",
                "authority": "manufacturer",
                "manufacturer": "Acme Semiconductor",
                "domain_trusted": True,
                "discovery_method": "manufacturer_site",
                "fetch_status": "not_fetched",
            },
        ],
    }
    hydrated = _rehydrate_official_sources(candidate)
    assert _next_fetch_source(hydrated) == "https://acme.example/products/ACM1234"


def test_microchip_ordering_table_binds_exact_mcp130_orderable() -> None:
    material = {
        "manufacturer": "Microchip Technology",
        "mpn": "MCP130T-315I/TT",
        "exact_part": "Microchip Technology MCP130T-315I/TT",
    }
    identity = normalize_part_identity(material, display_query=material["exact_part"])
    result = match_manufacturer_document(
        identity,
        material=material,
        documentation={"manufacturer": "Microchip Technology"},
        pages=[{"page": 12, "text": "ORDERING INFORMATION MCP130T-315I/TT SOT-23 Open Drain Reset Supervisor PL"}],
    )
    assert result["accepted"] is True
    assert result["binding"] in {"exact_product", "product_family_variant"}


def test_tmotor_selected_2550kv_is_promoted_as_authoritative_motor_rating() -> None:
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module

    module = _load_schematic_evidence_module()
    material = {
        "id": "motor_bank",
        "name": "4 brushless motors",
        "canonical_role": "brushless motor",
        "implementation_level": "external_device",
        "manufacturer": "T-MOTOR",
        "mpn": "V2207V2-2550KV",
        "exact_part": "T-MOTOR V2207 V2 2550KV",
    }
    evidence = module._deterministic_evidence(
        material,
        [{
            "page": 1,
            "text": (
                "V2207 V2 FPV Motor 1750KV 1950KV 2550KV\n"
                "2550KV Rated Voltage(Lipo) 4S\n"
                "Configuration | 12N14P\n"
                "Lead | 20#150mm\n"
                "Peak Current(60s) | 38.6A\n"
            ),
        }],
        "tmotor-v2207-v39",
        "https://store.tmotor.com/product/v2207-v2-fpv-motor.html",
    )
    assert any(float(item.get("motor_kv") or 0) == 2550 for item in evidence["motor_ratings"])
    result = evaluate_hard_constraints(
        {**material, "evidence": evidence},
        {"motor_kv": 2550},
    )
    assert result["hard_constraint_pass"] is True
    assert result["unverified_constraints"] == []
