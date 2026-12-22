import pytest

from product_identity import normalize_part_identity
from electrical_design.selection_contract import exact_identity_record
from electrical_design.evidence_adapter import _rehydrate_official_sources
from electrical_design.implementation_proof import _has_ratings
from electrical_design.authoritative_evidence_cache import _fact_surfaces
from electrical_design.manufacturer_registry import get_manufacturer_registry


def test_xrotor_configuration_token_does_not_become_mpn_or_orderable_variant():
    candidate = {
        "manufacturer": "Hobbywing",
        "exact_part": "XRotor Micro 60A 4in1",
        "product_code": "4in1",
        "source_kind": "model",
        "source_provider": "candidate_discovery",
        "candidate_discovery_unverified": True,
    }
    normalized = normalize_part_identity(candidate)
    assert normalized["mpn"] == ""
    assert normalized["orderable_variant"] == ""
    record = exact_identity_record(candidate)
    assert record["manufacturer"] == "Hobbywing"
    assert record["exact_part"] == "XRotor Micro 60A 4in1"
    assert record["mpn"] == ""
    assert record["product_code"] == ""
    assert record["orderable_variant"] == ""


def test_source_exclusion_survives_rehydration_and_clears_top_level_pointer():
    failed = "https://www.st.com/resource/en/datasheet/example.pdf"
    alternate = "https://www.st.com/en/example/example.html"
    candidate = {
        "manufacturer": "STMicroelectronics",
        "exact_part": "EXAMPLE123",
        "datasheet_url": failed,
        "documentation": {"datasheet_url": failed, "manufacturer_product_url": alternate},
        "proof_task_excluded_source_urls": [failed],
        "official_source_candidates": [
            {"source_url": failed, "source_type": "pdf", "domain_trusted": True, "fetch_status": "fetch_failed"},
            {"source_url": alternate, "source_type": "html", "domain_trusted": True},
        ],
    }
    result = _rehydrate_official_sources(candidate)
    assert failed not in {item.get("source_url") for item in result["official_source_candidates"]}
    assert result.get("datasheet_url", "") == ""
    assert result["documentation"].get("datasheet_url", "") == ""
    assert result["documentation"]["manufacturer_product_url"] == alternate


def test_promoted_verified_ratings_on_bound_manufacturer_record_close_rating_proof():
    candidate = {
        "evidence": {
            "evidence_records": [{
                "authority": "manufacturer",
                "identity_binding": "exact_product",
                "content_hash": "abc123",
                "promoted_proof_fields": ["official_manufacturer_documentation", "evidence", "verified_ratings"],
            }]
        }
    }
    assert _has_ratings(candidate) is True


def test_authoritative_cache_fact_surface_preserves_battery_ratings():
    fact = {"capacity_mah": 80.0, "energy_wh": 0.3, "chemistry": "LiPo"}
    surfaces = _fact_surfaces({"evidence": {"battery_ratings": [fact]}})
    assert surfaces["battery_ratings"] == [fact]


def test_new_finished_device_manufacturer_roots_are_trusted():
    registry = get_manufacturer_registry()
    assert registry.is_domain_trusted("Hobbywing", "https://support.hobbywingdirect.com/hc/en-us/articles/example")
    assert registry.is_domain_trusted("Spektrum", "https://www.spektrumrc.com/product/example")
    assert registry.is_domain_trusted("EMAX", "https://www.emax-usa.com/example")


def test_only_manufacturer_generic_routes_are_deterministic_in_source_override():
    pytest.importorskip("flask")
    from schematic_evidence import _canonical_known_source_override

    supervisor = _canonical_known_source_override(
        {"manufacturer": "STMicroelectronics", "mpn": "STM809SWX6F", "exact_part": "STM809SWX6F"},
        {"manufacturer": "STMicroelectronics", "mpn": "STM809SWX6F"},
    )
    assert supervisor["manufacturer_product_url"].endswith("/stm809.html")

    for material in (
        {"manufacturer": "Hobbywing", "mpn": "30902063"},
        {"manufacturer": "Spektrum", "mpn": "SPMX22004S30"},
        {"manufacturer": "T-MOTOR", "mpn": "V2207V2-1750KV"},
        {"manufacturer": "EMAX", "mpn": "ECOII-2207-1750KV"},
    ):
        routed = _canonical_known_source_override(material, {"manufacturer": material["manufacturer"]})
        assert routed.get("manufacturer_product_url", "") == ""

