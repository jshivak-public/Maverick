from __future__ import annotations

from electrical_design.part_resolution import evaluate_hard_constraints, extract_hard_constraints
from electrical_design.selection_contract import normalize_selection_constraints
from hardware_knowledge.adapters import fact_claims_from_legacy
from hardware_knowledge.evidence_scope import scope_battery_ratings
from hardware_knowledge.models import FactPredicate
from product_identity import _extract_orderable_code


def _esc_with_stale_legacy_motor_type():
    return {
        "id": "esc",
        "description": "Drives the brushless propulsion motors using one physical multi-channel power stage where applicable.",
        # Stale compatibility projections from an older architecture revision.
        "motor_type": "brushless",
        "selection_constraints": {"motor_type": "brushless"},
        "hard_constraints": {"motor_type": "brushless"},
        "component_requirement": {
            "hard_constraints": [
                {"field": "firmware_compatibility", "expected": "blheli"},
                {"field": "protocol_compatibility", "expected": "dshot"},
            ]
        },
    }


def test_typed_contract_owns_hard_constraint_surface_even_with_stale_legacy_fields():
    component = _esc_with_stale_legacy_motor_type()
    assert normalize_selection_constraints(component) == {
        "firmware_compatibility": "blheli",
        "protocol_compatibility": "dshot",
    }
    assert extract_hard_constraints(component) == {
        "firmware_compatibility": "blheli",
        "protocol_compatibility": "dshot",
    }


def _battery_rows():
    return [
        {
            "capacity_mah": 1300,
            "minimum_series_cells": 4,
            "maximum_series_cells": 4,
            "chemistry": "LiPo",
            "continuous_discharge_c": 100,
            "context": "Black Series 1300mAh 14.8V 4S 100C LiPo battery with XT60",
        },
        {
            "capacity_mah": 1300,
            "minimum_series_cells": 8,
            "maximum_series_cells": 8,
            "chemistry": "LiPo",
            "continuous_discharge_c": 100,
            "context": "Recommended product 1300mAh 29.6V 8S 100C LiPo",
        },
        {
            "capacity_mah": 5000,
            "minimum_series_cells": 4,
            "maximum_series_cells": 4,
            "chemistry": "LiPo",
            "continuous_discharge_c": 60,
            "context": "Related product 5000mAh 14.8V 4S 60C LiPo",
        },
    ]


def test_product_page_battery_rows_are_scoped_to_selected_capacity_and_series():
    selected = {"exact_part": "CNHL Black Series 1300mAh 14.8V 4S 100C LiPo Battery with XT60 Plug"}
    scoped = scope_battery_ratings(selected, _battery_rows())
    assert len(scoped) == 1
    assert scoped[0]["minimum_series_cells"] == 4
    assert scoped[0]["capacity_mah"] == 1300

    evaluation = evaluate_hard_constraints(
        {**selected, "evidence": {"battery_ratings": _battery_rows()}},
        {"series_cells": 4, "capacity_mah": 1300, "min_discharge_c": 100},
    )
    assert evaluation["hard_constraint_pass"] is True
    assert evaluation["rejection_reasons"] == []
    assert evaluation["facts"]["series_cells"] == 4


def test_ambiguous_heterogeneous_battery_page_fails_closed_without_identity_selectors():
    scoped = scope_battery_ratings({"exact_part": "Rechargeable battery pack"}, _battery_rows())
    assert scoped == []
    evaluation = evaluate_hard_constraints(
        {"exact_part": "Rechargeable battery pack", "evidence": {"battery_ratings": _battery_rows()}},
        {"series_cells": 4},
    )
    assert evaluation["hard_constraint_pass"] is None
    assert "series_cells" in evaluation["unverified_constraints"]


def test_connector_family_token_is_never_promoted_to_finished_product_mpn():
    assert _extract_orderable_code(
        "CNHL Black Series 1300mAh 14.8V 4S 100C LiPo Battery with XT60 Plug",
        "CNHL",
    ) == ""


def test_scoped_battery_rows_are_the_only_rows_persisted_as_typed_facts():
    url = "https://battery.example/product/black-1300-4s"
    record = {
        "id": "battery",
        "exact_part": "Black Series 1300mAh 14.8V 4S 100C LiPo",
        "evidence_records": [{
            "evidence_id": "doc_battery",
            "source_url": url,
            "source_type": "manufacturer_product_page",
            "authority": "manufacturer",
            "manufacturer": "Example Battery",
            "content_hash": "d" * 64,
            "identity_binding": "exact_product",
            "verified_domain": True,
        }],
        "evidence": {
            "battery_ratings": [
                {**row, "source_reference": {"url": url, "section": "Product page"}}
                for row in _battery_rows()
            ]
        },
    }
    claims = fact_claims_from_legacy(record)
    cells = [claim.value for claim in claims if claim.predicate == FactPredicate.RATED_SERIES_CELLS.value]
    capacities = [claim.value for claim in claims if claim.predicate == FactPredicate.CAPACITY_MAH.value]
    assert cells == [4]
    assert capacities == [1300]


def test_deterministic_evidence_source_contains_protocol_firmware_and_channel_extraction():
    from pathlib import Path
    source = (Path(__file__).parent / "schematic_evidence.py").read_text(encoding="utf-8")
    assert 'EVIDENCE_FACT_CACHE_VERSION = "8"' in source
    assert 'dshot_match = re.search' in source
    assert 'blheli_match = re.search' in source
    assert 'channel_match = re.search' in source
    assert 'battery_ratings = scope_battery_ratings(material, battery_ratings)' in source
