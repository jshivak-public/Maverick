from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from electrical_design.proof_work_queue import EXTRACT_RATINGS, build_proof_work_queue
from hardware_knowledge.adapters import candidate_part_from_legacy, candidate_part_to_legacy, component_requirement_to_legacy, fact_claims_from_legacy
from hardware_knowledge.facts import build_fact_extraction_request, fact_claim_from_dict
from hardware_knowledge.models import (
    ComponentRequirement,
    ConstraintOperator,
    FactMethod,
    FactPredicate,
    HardConstraint,
    ProofClaim,
    ProofMethod,
    ProofResult,
    ProofStatus,
    SourceAuthority,
)


def _record(*, evidence=None, specs=None, extra=None):
    evidence_record = {
        "evidence_id": "doc_main",
        "evidence_document_id": "doc_main",
        "source_type": "manufacturer_datasheet",
        "source_url": "https://manufacturer.example/device.pdf",
        "authority": "manufacturer",
        "manufacturer": "Example Devices",
        "content_hash": "abc123",
        "identity_binding": "exact_product",
        "verified_domain": True,
        "retrieval_timestamp": "2026-08-27T12:00:00+00:00",
        "parser_version": "parser-v7",
    }
    payload = {
        "id": "part_1",
        "component_id": "component_1",
        "manufacturer": "Example Devices",
        "mpn": "EX-100",
        "exact_part": "EX-100",
        "evidence_records": [evidence_record],
        "evidence": {
            "evidence_records": [evidence_record],
            **(evidence or {}),
        },
    }
    if specs:
        payload["specifications"] = dict(specs)
    if extra:
        payload.update(extra)
    return payload


def _by_predicate(record):
    claims = fact_claims_from_legacy(record)
    return claims, {claim.predicate: claim for claim in claims}


def test_battery_legacy_ratings_become_atomic_typed_facts():
    claims, facts = _by_predicate(_record(evidence={
        "battery_ratings": [{
            "capacity_mah": 2200,
            "continuous_discharge_c": 60,
            "minimum_series_cells": 4,
            "maximum_series_cells": 4,
            "chemistry": "LiPo",
            "page": 2,
            "section": "Specifications",
            "context": "4S 2200mAh LiPo, continuous discharge 60C",
        }]
    }))
    assert facts[FactPredicate.CAPACITY_MAH.value].value == 2200
    assert facts[FactPredicate.CAPACITY_MAH.value].unit == "mAh"
    assert facts[FactPredicate.DISCHARGE_C.value].value == 60
    assert facts[FactPredicate.RATED_SERIES_CELLS.value].value == 4
    assert facts[FactPredicate.BATTERY_CHEMISTRY.value].value == "LiPo"
    assert all(claim.evidence_document_id == "doc_main" for claim in claims)


def test_motor_facts_are_typed_and_provenance_backed():
    _, facts = _by_predicate(_record(evidence={
        "motor_ratings": [{
            "motor_kv": 2550,
            "peak_current_a": 42,
            "mass_g": 31.5,
            "page": 4,
            "section": "Motor data",
            "context": "KV 2550; peak current 42A; weight 31.5g",
        }]
    }))
    assert facts[FactPredicate.MOTOR_KV.value].value == 2550
    assert facts[FactPredicate.PEAK_CURRENT_A.value].value == 42
    assert facts[FactPredicate.MASS_G.value].value == 31.5
    assert facts[FactPredicate.PEAK_CURRENT_A.value].page == 4
    assert facts[FactPredicate.PEAK_CURRENT_A.value].text_anchor.startswith("KV 2550")


def test_esc_or_module_maps_supply_current_and_interface_facts():
    _, facts = _by_predicate(_record(evidence={
        "supply_ranges": [{"minimum_v": 12, "maximum_v": 25.2, "page": 1, "context": "Input 12-25.2V"}],
        "current_ratings": [{"value": 45, "unit": "A", "context": "Continuous output current 45A", "page": 1}],
        "interfaces": ["UART", "CAN"],
    }))
    assert facts[FactPredicate.SUPPLY_VOLTAGE_MIN_V.value].value == 12
    assert facts[FactPredicate.SUPPLY_VOLTAGE_MAX_V.value].value == 25.2
    assert facts[FactPredicate.CONTINUOUS_CURRENT_A.value].value == 45
    assert facts[FactPredicate.UART_SUPPORTED.value].value is True
    assert facts[FactPredicate.CAN_SUPPORTED.value].value is True


def test_mcu_maps_package_pins_and_bus_capabilities_without_inventing_uart_count():
    _, facts = _by_predicate(_record(
        evidence={
            "package_pins": [
                {"number": "1", "name": "VDD", "function": "Supply", "page": 8},
                {"number": "2", "name": "PA0", "function": "GPIO/ADC", "page": 8},
            ],
            "interfaces": [{"interface": "UART", "count": 3}, "SPI", "CAN"],
        },
        extra={"package": "LQFP-64"},
    ))
    assert facts[FactPredicate.PACKAGE.value].value == "LQFP-64"
    assert facts[FactPredicate.PIN_COUNT.value].value == 2
    assert facts[FactPredicate.UART_COUNT.value].value == 3
    assert facts[FactPredicate.SPI_SUPPORTED.value].value is True
    assert facts[FactPredicate.CAN_SUPPORTED.value].value is True
    pin_functions = [claim for claim in fact_claims_from_legacy(_record(evidence={
        "package_pins": [{"number": "1", "name": "VDD", "function": "Supply", "page": 8}]
    })) if claim.predicate == FactPredicate.PIN_FUNCTION.value]
    assert pin_functions


def test_regulator_maps_voltage_output_current_and_topology():
    _, facts = _by_predicate(_record(
        evidence={
            "supply_ranges": [{"minimum_v": 4.5, "maximum_v": 18.0, "context": "VIN 4.5 to 18V"}],
            "current_ratings": [{"value": 2.0, "unit": "A", "context": "Rated output current 2A"}],
        },
        specs={"topology": "buck"},
    ))
    assert facts[FactPredicate.SUPPLY_VOLTAGE_MIN_V.value].value == 4.5
    assert facts[FactPredicate.CONTINUOUS_CURRENT_A.value].value == 2.0
    assert facts[FactPredicate.TOPOLOGY.value].value == "buck"


def test_sensor_maps_logic_voltage_and_i2c_capability():
    _, facts = _by_predicate(_record(evidence={
        "logic_levels": [{"minimum_v": 1.8, "maximum_v": 3.6, "page": 12, "context": "Digital I/O 1.8-3.6V"}],
        "interfaces": ["I2C"],
    }))
    assert facts[FactPredicate.LOGIC_VOLTAGE_MIN_V.value].value == 1.8
    assert facts[FactPredicate.LOGIC_VOLTAGE_MAX_V.value].value == 3.6
    assert facts[FactPredicate.I2C_SUPPORTED.value].value is True


def test_connector_and_passive_surfaces_map_terminal_connector_and_package_facts():
    _, facts = _by_predicate(_record(
        evidence={
            "connector_terminals": [{
                "label": "1", "function": "VBAT", "terminal_type": "crimp",
                "connector_type": "2-pin locking", "page": 3,
            }],
        },
        extra={"package": "0603", "lifecycle_status": "active"},
    ))
    assert facts[FactPredicate.TERMINAL_TYPE.value].value == "crimp"
    assert facts[FactPredicate.CONNECTOR_TYPE.value].value == "2-pin locking"
    assert facts[FactPredicate.PACKAGE.value].value == "0603"
    assert facts[FactPredicate.LIFECYCLE_STATUS.value].value == "active"


def test_fact_provenance_preserves_authority_anchor_timestamp_and_version_and_is_frozen():
    claims, facts = _by_predicate(_record(evidence={
        "supply_ranges": [{
            "minimum_v": 3.0, "maximum_v": 5.5, "page": 17,
            "section": "Recommended operating conditions",
            "context": "VDD operating range 3.0 V to 5.5 V",
        }]
    }))
    claim = facts[FactPredicate.SUPPLY_VOLTAGE_MIN_V.value]
    assert claim.source_authority is SourceAuthority.MANUFACTURER
    assert claim.evidence_document_id == "doc_main"
    assert claim.page == 17
    assert claim.section == "Recommended operating conditions"
    assert claim.timestamp == "2026-08-27T12:00:00+00:00"
    assert claim.version == "parser-v7"
    with pytest.raises(FrozenInstanceError):
        claim.value = 99  # type: ignore[misc]
    assert all(len(item.evidence_document_ids) == 1 for item in claims)


def test_llm_may_extract_fact_but_cannot_turn_it_into_pass():
    legacy = _record(evidence={
        "fact_claims": [{
            "fact_id": "fact_llm_peak",
            "subject_id": "component_1",
            "predicate": "peak_current_a",
            "value": 40,
            "unit": "A",
            "evidence_document_id": "doc_main",
            "source_authority": "MANUFACTURER",
            "extraction_method": "LLM_EXTRACTION",
            "confidence": 0.91,
        }]
    })
    fact = next(item for item in fact_claims_from_legacy(legacy) if item.fact_id == "fact_llm_peak")
    assert fact.extraction_method is FactMethod.LLM_EXTRACTION
    proof = ProofClaim(
        claim_id="proof_peak",
        proof_requirement_id="peak_current",
        subject_id="component_1",
        predicate="peak_current_requirement",
        fact_claim_ids=(fact.fact_id,),
        evaluation_method=ProofMethod.LLM,
    )
    with pytest.raises(ValueError, match="LLM-generated"):
        ProofResult(claim=proof, status=ProofStatus.PASS)


def _motor_requirement():
    return ComponentRequirement(
        requirement_id="req_motor",
        component_id="motor",
        role="propulsion_motor",
        taxonomy="brushless_dc_motor",
        hard_constraints=(
            HardConstraint("c_cells", "series_cells", ConstraintOperator.CONTAINS, 4, unit="cells"),
            HardConstraint("c_kv", "motor_kv", ConstraintOperator.GTE, 2300, unit="KV"),
            HardConstraint("c_peak", "peak_current_a", ConstraintOperator.GTE, 35, unit="A"),
        ),
    )


def test_demand_driven_request_targets_only_unknown_peak_current_and_reuses_documents():
    request = build_fact_extraction_request(
        _motor_requirement(),
        subject_id="motor_candidate",
        proof_work_queue=({"task_type": EXTRACT_RATINGS},),
        unresolved_fields=("peak_current_a",),
        evidence_document_ids=("doc_main",),
    )
    assert request is not None
    assert request.predicates == (FactPredicate.PEAK_CURRENT_A.value,)
    assert request.evidence_document_ids == ("doc_main",)
    assert request.reuse_existing_documents is True
    assert request.allow_source_discovery is False


def test_proof_work_queue_carries_demand_driven_fact_request_without_rediscovery():
    requirement = _motor_requirement()
    component = component_requirement_to_legacy(requirement, base={
        "id": "motor",
        "type": "Motor",
        "component_form": "external_device",
    })
    evidence_record = {
        "evidence_id": "doc_main",
        "evidence_document_id": "doc_main",
        "authority": "manufacturer",
        "manufacturer": "Example Motors",
        "source_url": "https://manufacturer.example/motor.pdf",
        "content_hash": "hash1",
        "identity_binding": "exact_product",
        "verified_domain": True,
    }
    selected = {
        "component_id": "motor",
        "manufacturer": "Example Motors",
        "mpn": "MTR-1",
        "exact_part": "MTR-1",
        "implementation_level": "external_device",
        "manufacturer_domain_trusted": True,
        "datasheet_url": "https://manufacturer.example/motor.pdf",
        "evidence_records": [evidence_record],
        "evidence": {"evidence_records": [evidence_record], "document_hash": "hash1"},
        "unverified_constraints": ["peak_current_a"],
        "implementation_proof": {
            "required": ["verified_ratings"],
            "checks": {"verified_ratings": "unknown"},
            "missing": ["verified_ratings"],
            "complete": False,
        },
    }
    queue = build_proof_work_queue(component, selected, include_downstream=False)
    task = next(item for item in queue if item["task_type"] == EXTRACT_RATINGS)
    assert task["requested_fact_predicates"] == [FactPredicate.PEAK_CURRENT_A.value]
    assert task["fact_extraction_request"]["evidence_document_ids"] == ["doc_main"]
    assert task["fact_extraction_request"]["allow_source_discovery"] is False
    assert task["requires_discovery"] is False


def test_free_form_prose_is_not_silently_reinterpreted_as_typed_fact():
    claim = fact_claim_from_dict({
        "fact_id": "bad",
        "subject_id": "component_1",
        "predicate": "this voltage seems fine",
        "value": True,
        "evidence_document_id": "doc_main",
    })
    assert claim is None


def test_typed_fact_claims_round_trip_through_legacy_candidate_payload():
    original = _record(evidence={
        "supply_ranges": [{"minimum_v": 3.3, "maximum_v": 5.0, "context": "Supply 3.3-5.0V"}]
    })
    candidate = candidate_part_from_legacy(original)
    serialized = candidate_part_to_legacy(candidate, base=original)
    assert serialized["fact_claims"]
    assert serialized["evidence"]["fact_claims"] == serialized["fact_claims"]
    assert any(item["predicate"] == FactPredicate.SUPPLY_VOLTAGE_MIN_V.value for item in serialized["fact_claims"])


def test_evidence_normalizer_preserves_typed_fact_claims_separately_from_free_form_claims():
    from evidence_contract import normalize_evidence

    fact = {
        "fact_id": "fact_1",
        "subject_id": "component_1",
        "predicate": "supply_voltage_min_v",
        "value": 3.3,
        "unit": "V",
        "evidence_document_id": "doc_main",
        "source_authority": "MANUFACTURER",
        "extraction_method": "DETERMINISTIC_EXTRACTION",
    }
    normalized = normalize_evidence({"fact_claims": [fact], "claims": [{"statement": "legacy prose"}]})
    assert normalized["fact_claims"] == [fact]
    assert normalized["claims"] == [{"statement": "legacy prose"}]
