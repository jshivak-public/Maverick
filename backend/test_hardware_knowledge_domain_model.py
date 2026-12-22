from dataclasses import FrozenInstanceError

import pytest

from hardware_knowledge.models import (
    CandidatePart,
    ConstraintOperator,
    EvidenceDocument,
    FactClaim,
    FactMethod,
    IdentityMode,
    PartIdentity,
    ProofClaim,
    ProofMethod,
    ProofResult,
    ProofStatus,
    VerifiedPart,
)


def _document() -> EvidenceDocument:
    return EvidenceDocument(
        document_id="doc_1",
        source_id="source_1",
        content_hash="sha256:abc",
        locator="https://example.test/device.pdf",
        title="Device datasheet",
        metadata={"page_count": 10, "tags": ["ratings", "pinout"]},
    )


def _fact() -> FactClaim:
    return FactClaim(
        claim_id="fact_supply",
        subject_id="candidate_1",
        fact_type="part.ratings.supply_voltage",
        value={"minimum_v": 3.0, "maximum_v": 5.5},
        evidence_document_ids=("doc_1",),
        method=FactMethod.DETERMINISTIC_EXTRACTION,
    )


def test_identity_modes_support_mpn_numeric_product_number_and_family_variant():
    mpn = PartIdentity(
        mode=IdentityMode.EXACT_MPN,
        manufacturer="Example Semiconductor",
        identifier="ABC-123",
    )
    numeric = PartIdentity(
        mode=IdentityMode.MANUFACTURER_PRODUCT_NUMBER,
        manufacturer="Example Robotics",
        identifier="30902063",
    )
    family = PartIdentity(
        mode=IdentityMode.FAMILY_VARIANT,
        manufacturer="Example Motors",
        family="V-Series",
        variant="1750KV",
    )

    assert mpn.identifier == "ABC-123"
    assert numeric.identifier == "30902063"
    assert numeric.mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER
    assert family.identifier == ""
    assert family.family == "V-Series"
    assert family.variant == "1750KV"


def test_ordering_table_and_catalog_sku_are_first_class_identity_modes():
    ordering = PartIdentity(
        mode=IdentityMode.ORDERING_TABLE,
        manufacturer="Example Devices",
        family="X100",
        variant="QFN-32",
        identifier="X100-Q32",
    )
    sku = PartIdentity(
        mode=IdentityMode.CATALOG_SKU,
        identifier="CAT-000042",
    )
    assert ordering.mode is IdentityMode.ORDERING_TABLE
    assert sku.mode is IdentityMode.CATALOG_SKU


def test_family_variant_does_not_require_or_fabricate_an_mpn():
    identity = PartIdentity(
        mode=IdentityMode.FAMILY_VARIANT,
        manufacturer="Example",
        family="Family A",
        variant="Variant B",
    )
    assert identity.identifier == ""


def test_evidence_document_is_frozen_and_deep_metadata_is_immutable_data():
    document = _document()
    with pytest.raises(FrozenInstanceError):
        document.title = "Mutated"  # type: ignore[misc]
    assert isinstance(document.metadata, tuple)


def test_fact_claim_requires_evidence_document_provenance():
    with pytest.raises(ValueError, match="provenance"):
        FactClaim(
            claim_id="fact_1",
            subject_id="candidate_1",
            fact_type="rating.voltage",
            value=5,
            evidence_document_ids=(),
        )


def test_proof_claim_requires_fact_provenance():
    with pytest.raises(ValueError, match="provenance"):
        ProofClaim(
            claim_id="proof_1",
            proof_requirement_id="supply_ok",
            subject_id="candidate_1",
            predicate="supply voltage is compatible",
            fact_claim_ids=(),
            evaluation_method=ProofMethod.DETERMINISTIC_RULE,
        )


def test_llm_proof_claim_can_never_directly_create_pass():
    claim = ProofClaim(
        claim_id="proof_1",
        proof_requirement_id="supply_ok",
        subject_id="candidate_1",
        predicate="supply voltage is compatible",
        fact_claim_ids=("fact_supply",),
        evaluation_method=ProofMethod.LLM,
        operator=ConstraintOperator.COMPATIBLE_WITH,
    )
    with pytest.raises(ValueError, match="LLM-generated"):
        ProofResult(claim=claim, status=ProofStatus.PASS)

    assert ProofResult(claim=claim, status=ProofStatus.UNKNOWN).status is ProofStatus.UNKNOWN
    assert ProofResult(claim=claim, status=ProofStatus.FAIL).status is ProofStatus.FAIL


def test_unknown_and_fail_are_distinct_semantics():
    assert ProofStatus.UNKNOWN is not ProofStatus.FAIL
    assert ProofStatus.UNKNOWN.value == "UNKNOWN"
    assert ProofStatus.FAIL.value == "FAIL"


def test_candidate_is_not_verified_part_and_identity_alone_does_not_verify_it():
    candidate = CandidatePart(
        candidate_id="candidate_1",
        requirement_id="req_1",
        identity=PartIdentity(
            mode=IdentityMode.MANUFACTURER_PRODUCT_NAME,
            manufacturer="Example",
            display_name="Example Sensor",
        ),
    )
    assert not isinstance(candidate, VerifiedPart)
    with pytest.raises(ValueError, match="proof"):
        VerifiedPart(
            verified_part_id="verified_1",
            candidate=candidate,
            required_proof_requirement_ids=("identity",),
            proof_results=(),
        )


def test_candidate_rejects_fact_provenance_to_unattached_document():
    fact = _fact()
    with pytest.raises(ValueError, match="not attached"):
        CandidatePart(
            candidate_id="candidate_1",
            requirement_id="req_1",
            identity=PartIdentity(mode=IdentityMode.EXACT_MPN, identifier="ABC-123"),
            evidence_document_ids=(),
            fact_claims=(fact,),
        )


def test_verified_part_requires_all_required_proofs_to_pass():
    fact = _fact()
    candidate = CandidatePart(
        candidate_id="candidate_1",
        requirement_id="req_1",
        identity=PartIdentity(mode=IdentityMode.EXACT_MPN, manufacturer="Example", identifier="ABC-123"),
        evidence_document_ids=("doc_1",),
        fact_claims=(fact,),
    )
    claim = ProofClaim(
        claim_id="proof_supply",
        proof_requirement_id="supply_ok",
        subject_id="candidate_1",
        predicate="candidate supply range satisfies requirement",
        fact_claim_ids=(fact.claim_id,),
        evaluation_method=ProofMethod.DETERMINISTIC_RULE,
    )

    verified = VerifiedPart(
        verified_part_id="verified_1",
        candidate=candidate,
        required_proof_requirement_ids=("supply_ok",),
        proof_results=(ProofResult(claim=claim, status=ProofStatus.PASS),),
    )
    assert verified.candidate is candidate

    with pytest.raises(ValueError, match="FAIL or UNKNOWN"):
        VerifiedPart(
            verified_part_id="verified_2",
            candidate=candidate,
            required_proof_requirement_ids=("supply_ok",),
            proof_results=(ProofResult(claim=claim, status=ProofStatus.UNKNOWN),),
        )
