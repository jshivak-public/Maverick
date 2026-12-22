"""Typed hardware knowledge domain for Maverick.

This package is intentionally additive.  The production electrical runtime is
still dict-based; use :mod:`hardware_knowledge.adapters` at that boundary while
migration proceeds incrementally.
"""
from .models import (
    CandidatePart,
    ComponentRequirement,
    ConstraintOperator,
    EvidenceDocument,
    EvidenceIdentityBinding,
    EvidenceIdentityBindingStatus,
    EvidenceSource,
    FactClaim,
    FactMethod,
    FactPredicate,
    HardConstraint,
    IdentityAuthority,
    IdentityBindingStatus,
    IdentityMode,
    PartIdentity,
    PreferredCandidate,
    ProofClaim,
    ProofMethod,
    ProofRequirement,
    ProofResult,
    ProofStatus,
    SelectionPolicy,
    SoftConstraint,
    SourceAttempt,
    SourceAttemptStatus,
    SourceAuthority,
    VerifiedPart,
    freeze_value,
    thaw_value,
)

__all__ = [
    "CandidatePart",
    "ComponentRequirement",
    "ConstraintOperator",
    "EvidenceDocument",
    "EvidenceIdentityBinding",
    "EvidenceIdentityBindingStatus",
    "EvidenceSource",
    "FactClaim",
    "FactMethod",
    "FactPredicate",
    "HardConstraint",
    "IdentityAuthority",
    "IdentityBindingStatus",
    "IdentityMode",
    "PartIdentity",
    "PreferredCandidate",
    "ProofClaim",
    "ProofMethod",
    "ProofRequirement",
    "ProofResult",
    "ProofStatus",
    "SelectionPolicy",
    "SoftConstraint",
    "SourceAttempt",
    "SourceAttemptStatus",
    "SourceAuthority",
    "VerifiedPart",
    "freeze_value",
    "thaw_value",
]

from .identity import (
    IdentityMergeResult,
    family_compatible,
    merge_part_identities,
    same_exact_identity,
    same_manufacturer,
)

__all__ += [
    "IdentityMergeResult",
    "family_compatible",
    "merge_part_identities",
    "same_exact_identity",
    "same_manufacturer",
]

from .source_resolver import (
    CallbackSourceDiscoveryAdapter,
    SourceDiscoveryAdapter,
    SourceResolver,
)
from .sources import (
    EvidenceSourceType,
    SourceDiscoveryMethod,
    SourceIdentityScope,
    canonical_attempt_status,
    compute_source_ranking,
    expected_claims_for,
    identity_scope_for,
    infer_source_type,
    legacy_status,
    merge_same_source,
    next_source_for_fetch,
    normalize_source_url,
    rank_sources,
    source_from_legacy,
    source_id_for_url,
    source_to_legacy,
    with_source_attempt,
)

__all__ += [
    "CallbackSourceDiscoveryAdapter",
    "EvidenceSourceType",
    "SourceDiscoveryAdapter",
    "SourceDiscoveryMethod",
    "SourceIdentityScope",
    "SourceResolver",
    "canonical_attempt_status",
    "compute_source_ranking",
    "expected_claims_for",
    "identity_scope_for",
    "infer_source_type",
    "legacy_status",
    "merge_same_source",
    "next_source_for_fetch",
    "normalize_source_url",
    "rank_sources",
    "source_from_legacy",
    "source_id_for_url",
    "source_to_legacy",
    "with_source_attempt",
]

from .evidence_ingestion import (
    EvidenceDocumentStore,
    binding_allows_authoritative_promotion,
    binding_from_match,
    content_hash_bytes,
    evidence_document_from_dict,
    evidence_document_to_dict,
    evidence_identity_binding_from_dict,
    evidence_identity_binding_to_dict,
    get_evidence_document_store,
    reset_evidence_document_store_for_tests,
    source_scope_compatible,
)

__all__ += [
    "EvidenceDocumentStore",
    "binding_allows_authoritative_promotion",
    "binding_from_match",
    "content_hash_bytes",
    "evidence_document_from_dict",
    "evidence_document_to_dict",
    "evidence_identity_binding_from_dict",
    "evidence_identity_binding_to_dict",
    "get_evidence_document_store",
    "reset_evidence_document_store_for_tests",
    "source_scope_compatible",
]

from .facts import (
    FactExtractionRequest,
    build_fact_extraction_request,
    canonical_predicate,
    fact_claim_from_dict,
    fact_claim_to_dict,
    fact_claims_from_legacy_evidence,
    predicates_for_constraint,
    required_predicates_for_requirement,
)

__all__ += [
    "FactExtractionRequest",
    "build_fact_extraction_request",
    "canonical_predicate",
    "fact_claim_from_dict",
    "fact_claim_to_dict",
    "fact_claims_from_legacy_evidence",
    "predicates_for_constraint",
    "required_predicates_for_requirement",
]

from .proof_contracts import (
    ComponentProofClass,
    FactRequirement,
    PROOF_CONTRACTS,
    ProofContract,
    ProofGate,
    ProofGateContract,
    classify_component,
    proof_contract_for,
)

__all__ += [
    "ComponentProofClass",
    "FactRequirement",
    "PROOF_CONTRACTS",
    "ProofContract",
    "ProofGate",
    "ProofGateContract",
    "classify_component",
    "proof_contract_for",
]

from .store import (
    DEFAULT_KNOWLEDGE_DB,
    DEFAULT_KNOWLEDGE_ROOT,
    DEFAULT_OBJECT_ROOT,
    HardwareKnowledgeStore,
    SQLiteHardwareKnowledgeStore,
    get_hardware_knowledge_store,
    reset_hardware_knowledge_store_for_tests,
)

__all__ += [
    "DEFAULT_KNOWLEDGE_DB",
    "DEFAULT_KNOWLEDGE_ROOT",
    "DEFAULT_OBJECT_ROOT",
    "HardwareKnowledgeStore",
    "SQLiteHardwareKnowledgeStore",
    "get_hardware_knowledge_store",
    "reset_hardware_knowledge_store_for_tests",
]

from .part_resolver import (
    DeterministicProofEngine,
    GenericPartResolver,
    NullPartResolverBackend,
    PartResolverBackend,
    PartResolverResult,
    PartResolverStatus,
    ProofEvaluation,
    ResolverCandidate,
    ResolverEvent,
    ResolverStage,
)

__all__ += [
    "DeterministicProofEngine",
    "GenericPartResolver",
    "NullPartResolverBackend",
    "PartResolverBackend",
    "PartResolverResult",
    "PartResolverStatus",
    "ProofEvaluation",
    "ResolverCandidate",
    "ResolverEvent",
    "ResolverStage",
]
