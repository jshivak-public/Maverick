from hardware_knowledge.adapters import (
    candidate_part_from_legacy,
    candidate_part_to_legacy,
    component_requirement_from_legacy,
    evidence_documents_from_legacy,
    fact_claims_from_legacy,
    part_identity_from_legacy,
    part_identity_to_legacy,
    proof_results_from_legacy,
    source_attempts_from_legacy,
    verified_part_from_legacy,
)
from hardware_knowledge.models import IdentityMode, ProofStatus, SourceAttemptStatus


def test_numeric_manufacturer_product_code_is_not_rejected_as_a_spec_number():
    identity = part_identity_from_legacy({
        "manufacturer": "Example Motion",
        "product_code": "30902063",
        "exact_part": "Example Motion 30902063 controller",
    })
    assert identity is not None
    assert identity.mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER
    assert identity.identifier == "30902063"


def test_family_variant_round_trip_does_not_fabricate_mpn():
    legacy = {
        "manufacturer": "Example Motors",
        "product_family": "V2207 V2",
        "orderable_variant": "1750KV",
        "exact_part": "V2207 V2 1750KV",
    }
    identity = part_identity_from_legacy(legacy)
    assert identity is not None
    assert identity.mode is IdentityMode.FAMILY_VARIANT
    rebuilt = part_identity_to_legacy(identity)
    assert rebuilt["product_family"] == "V2207 V2"
    assert rebuilt["orderable_variant"] == "1750KV"
    assert "mpn" not in rebuilt


def test_manufacturer_product_name_without_mpn_remains_product_name():
    identity = part_identity_from_legacy({
        "manufacturer": "Example Boards",
        "exact_part": "Nano Control Board",
    })
    assert identity is not None
    assert identity.mode is IdentityMode.MANUFACTURER_PRODUCT_NAME
    rebuilt = part_identity_to_legacy(identity)
    assert rebuilt["exact_part"] == "Nano Control Board"
    assert "mpn" not in rebuilt
    assert "product_code" not in rebuilt


def test_explicit_mpn_remains_exact_mpn():
    identity = part_identity_from_legacy({
        "manufacturer": "Example Semiconductor",
        "manufacturer_part_number": "ABC-123-QFN",
    })
    assert identity is not None
    assert identity.mode is IdentityMode.EXACT_MPN
    assert identity.identifier == "ABC-123-QFN"


def test_component_requirement_adapter_uses_legacy_constraints_and_preserves_soft_proof_and_preferences():
    requirement = component_requirement_from_legacy({
        "id": "sensor_1",
        "type": "sensor",
        "implementation_requirement": "5 V digital sensor",
        "selection_constraints": {"min_supply_v": 4.5, "protocol_compatibility": "i2c"},
        "soft_constraints": {"target_cost_usd": 8.0},
        "proof_requirements": [{
            "proof_type": "verified_supply_range",
            "required_fact_types": ["part.ratings.supply_voltage"],
        }],
        "part_candidates": [{
            "manufacturer": "Example Sensors",
            "product_family": "Sense",
            "orderable_variant": "A1",
        }],
    })
    hard_fields = {item.field for item in requirement.hard_constraints}
    assert "min_supply_v" in hard_fields
    assert "protocol_compatibility" in hard_fields
    assert requirement.soft_constraints[0].field == "target_cost_usd"
    assert requirement.proof_requirements[0].proof_type == "verified_supply_range"
    assert requirement.preferred_candidates[0].identity is not None


def _verified_bare_part():
    return {
        "id": "part_1",
        "component_id": "mcu_1",
        "manufacturer": "Example Semiconductor",
        "mpn": "EXM32-001",
        "exact_part": "EXM32-001",
        "implementation_level": "bare_ic",
        "datasheet_url": "https://example.test/EXM32-001.pdf",
        "manufacturer_domain_trusted": True,
        "evidence_records": [{
            "evidence_id": "evidence_1",
            "source_type": "manufacturer_datasheet",
            "source_url": "https://example.test/EXM32-001.pdf",
            "authority": "manufacturer",
            "manufacturer": "Example Semiconductor",
            "mpn": "EXM32-001",
            "identity_binding": "exact_product",
            "verified_domain": True,
            "content_hash": "abc123",
            "document_title": "EXM32-001 Datasheet",
        }],
    }


def test_promoted_evidence_record_becomes_immutable_document_and_provenance_facts():
    legacy = _verified_bare_part()
    documents = evidence_documents_from_legacy(legacy)
    facts = fact_claims_from_legacy(legacy)
    assert len(documents) == 1
    assert documents[0].content_hash == "abc123"
    assert facts
    assert all(fact.evidence_document_ids == (documents[0].document_id,) for fact in facts)
    assert {fact.fact_type for fact in facts} >= {"evidence.document", "identity.manufacturer", "identity.binding"}


def test_discovered_identity_is_not_automatically_authoritative_or_verified():
    legacy = {
        "id": "candidate_1",
        "component_id": "sensor_1",
        "manufacturer": "Example Sensors",
        "product_code": "SENSE-42",
        "source_kind": "model",
        "implementation_proof": {
            "required": ["exact_product_identity"],
            "checks": {"exact_product_identity": "pass"},
            "complete": True,
        },
    }
    candidate = candidate_part_from_legacy(legacy)
    assert candidate.identity is not None
    assert candidate.evidence_document_ids == ()
    assert verified_part_from_legacy(legacy) is None


def test_legacy_verified_part_promotes_only_when_passes_have_document_backed_facts():
    legacy = _verified_bare_part()
    verified = verified_part_from_legacy(legacy)
    assert verified is not None
    assert verified.candidate.identity is not None
    assert all(result.status is ProofStatus.PASS for result in verified.proof_results)


def test_legacy_pass_without_relevant_fact_is_downgraded_to_unknown():
    legacy = _verified_bare_part()
    legacy["implementation_proof"] = {
        "required": ["verified_ratings"],
        "checks": {"verified_ratings": "pass"},
        "complete": True,
    }
    candidate = candidate_part_from_legacy(legacy)
    results = proof_results_from_legacy(legacy, candidate=candidate)
    assert len(results) == 1
    assert results[0].status is ProofStatus.UNKNOWN
    assert verified_part_from_legacy(legacy) is None


def test_source_attempt_adapter_keeps_timeout_distinct():
    attempts = source_attempts_from_legacy({
        "component_id": "sensor_1",
        "evidence_attempt_diagnostics": [{
            "operation": "FETCH_DOCUMENT",
            "status": "error",
            "error_type": "TimeoutError",
            "error": "deadline reached",
        }],
    })
    assert len(attempts) == 1
    assert attempts[0].status is SourceAttemptStatus.TIMEOUT


def test_candidate_round_trip_preserves_unknown_legacy_fields():
    legacy = _verified_bare_part()
    legacy["future_runtime_field"] = {"keep": True}
    candidate = candidate_part_from_legacy(legacy)
    rebuilt = candidate_part_to_legacy(candidate, base=legacy)
    assert rebuilt["future_runtime_field"] == {"keep": True}
    assert rebuilt["mpn"] == "EXM32-001"
