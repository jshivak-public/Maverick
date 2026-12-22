from electrical_design.part_resolution import (
    _normalize_candidate,
    _looks_like_generated_commercial_spec_identity,
)
from electrical_design.selection_contract import exact_identity_record


def test_unbranded_battery_spec_label_is_not_exact_identity():
    assert _looks_like_generated_commercial_spec_identity("1500mAh-4S-100C-Black") is True
    candidate = _normalize_candidate(
        {
            "exact_part": "1500mAh-4S-100C-Black",
            "source_kind": "model",
            "source_provider": "candidate_discovery",
            "candidate_discovery_unverified": True,
        },
        fallback_level="external_device",
        default_source="model",
    )
    assert candidate["exact_part"] == ""
    assert exact_identity_record(candidate) == {}


def test_name_only_identity_without_manufacturer_is_not_concrete():
    assert exact_identity_record({"exact_part": "1500mAh-4S-100C-Black"}) == {}


def test_f55a_family_code_is_demoted_when_specific_variant_name_exists():
    candidate = _normalize_candidate(
        {
            "manufacturer": "T-MOTOR",
            "mpn": "F55A",
            "product_code": "F55A",
            "exact_part": "T-MOTOR F55A Pro II 55A 3-6S 4-in-1 ESC",
            "source_kind": "model",
            "source_provider": "candidate_discovery",
            "candidate_discovery_unverified": True,
        },
        fallback_level="prebuilt_module",
        default_source="model",
    )
    assert candidate["mpn"] == ""
    assert candidate["product_code"] == ""
    assert candidate["discovery_family_code_hint"] == "F55A"
    record = exact_identity_record(candidate)
    assert record["manufacturer"] == "T-MOTOR"
    assert record["exact_part"] == "T-MOTOR F55A Pro II 55A 3-6S 4-in-1 ESC"


def test_bare_f55a_model_family_token_is_not_exact_product():
    candidate = _normalize_candidate(
        {
            "manufacturer": "T-MOTOR",
            "mpn": "F55A",
            "exact_part": "F55A",
            "source_kind": "model",
            "source_provider": "candidate_discovery",
            "candidate_discovery_unverified": True,
        },
        fallback_level="prebuilt_module",
        default_source="model",
    )
    assert candidate["mpn"] == ""
    assert exact_identity_record(candidate) == {}


def test_real_manufacturer_or_distributor_code_is_not_demoted():
    candidate = _normalize_candidate(
        {
            "manufacturer": "CNHL",
            "mpn": "1501004BK",
            "exact_part": "CNHL Black Series 1500mAh 4S 100C LiPo Battery",
            "source_kind": "distributor",
        },
        fallback_level="external_device",
        default_source="distributor",
    )
    assert candidate["mpn"] == "1501004BK"
    assert exact_identity_record(candidate)["mpn"] == "1501004BK"


def test_tmotor_revision_names_do_not_create_exact_source_urls_in_generic_adapter():
    import pytest
    pytest.importorskip("flask")
    from schematic_evidence import _canonical_known_source_override

    pro2 = _canonical_known_source_override(
        {"manufacturer": "T-MOTOR", "exact_part": "T-MOTOR F55A Pro II 55A 3-6S 4-in-1 ESC"},
        {"manufacturer": "T-MOTOR"},
    )
    pro3 = _canonical_known_source_override(
        {"manufacturer": "T-MOTOR", "exact_part": "T-MOTOR F55A PRO III 3-8S 4in1 ESC"},
        {"manufacturer": "T-MOTOR"},
    )
    assert pro2.get("manufacturer_product_url", "") == ""
    assert pro3.get("manufacturer_product_url", "") == ""

