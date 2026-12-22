"""Generic staged hardware PartResolver.

This service is the migration target for the oversized legacy
``electrical_design.part_resolution`` module.  It orchestrates typed domain
objects and delegates provider-specific work through a narrow backend protocol.
It intentionally does *not* implement vendor/product exceptions.

Pipeline::

    ComponentRequirement
      -> durable knowledge lookup
      -> candidate discovery/ranking
      -> authoritative identity anchoring
      -> source resolution
      -> immutable evidence ingestion / binding
      -> demand-driven FactClaim extraction
      -> deterministic proof
      -> durable persistence
      -> VerifiedPart / BLOCKED / REJECTED

Legacy dicts are accepted only at backend/adapter boundaries so the runtime can
migrate one stage at a time without a risky rewrite.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
import re
from typing import Any, Protocol

from .adapters import (
    candidate_part_from_legacy,
    candidate_part_to_legacy,
    component_requirement_to_legacy,
    evidence_documents_from_legacy,
    evidence_sources_from_legacy,
    fact_claims_from_legacy,
    part_identity_to_legacy,
    source_attempts_from_legacy,
)
from .identity import merge_part_identities, same_exact_identity, same_manufacturer
from .models import (
    CandidatePart,
    ComponentRequirement,
    EvidenceDocument,
    EvidenceSource,
    FactClaim,
    FactPredicate,
    IdentityAuthority,
    IdentityBindingStatus,
    PartIdentity,
    ProofClaim,
    ProofMethod,
    ProofResult,
    ProofStatus,
    SourceAttempt,
    VerifiedPart,
)
from .source_resolver import SourceResolver
from .store import HardwareKnowledgeStore, get_hardware_knowledge_store


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).casefold()).strip("_")


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set, frozenset)):
        return list(value)
    return [value]


def _stable_id(prefix: str, *parts: Any) -> str:
    payload = json.dumps([_text(item) for item in parts], sort_keys=True, separators=(",", ":"))
    return f"{prefix}_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ResolverStage(str, Enum):
    CACHE_LOOKUP = "CACHE_LOOKUP"
    DISCOVERY = "DISCOVERY"
    IDENTITY = "IDENTITY"
    SOURCE_RESOLUTION = "SOURCE_RESOLUTION"
    EVIDENCE_FETCH = "EVIDENCE_FETCH"
    FACT_EXTRACTION = "FACT_EXTRACTION"
    PROOF = "PROOF"
    PERSIST = "PERSIST"
    VERIFIED = "VERIFIED"
    BLOCKED = "BLOCKED"
    REJECTED = "REJECTED"


class PartResolverStatus(str, Enum):
    VERIFIED = "VERIFIED"
    BLOCKED = "BLOCKED"
    REJECTED = "REJECTED"


@dataclass(frozen=True, slots=True)
class ResolverEvent:
    stage: ResolverStage
    status: str
    requirement_id: str
    candidate_id: str = ""
    identity_key: str = ""
    source_id: str = ""
    message: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProofEvaluation:
    status: ProofStatus
    snapshot: Mapping[str, Any]
    missing_fact_predicates: tuple[str, ...] = ()
    failed_fact_predicates: tuple[str, ...] = ()
    proof_results: tuple[ProofResult, ...] = ()


@dataclass(frozen=True, slots=True)
class PartResolverResult:
    status: PartResolverStatus
    requirement: ComponentRequirement
    verified_part: VerifiedPart | None = None
    candidate: CandidatePart | None = None
    proof: ProofEvaluation | None = None
    reason: str = ""
    events: tuple[ResolverEvent, ...] = ()
    rejected_candidate_ids: tuple[str, ...] = ()
    legacy_record: Mapping[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ResolverCandidate:
    candidate: CandidatePart
    record: dict[str, Any]
    discovery_method: str = ""
    discovery_authority: IdentityAuthority = IdentityAuthority.UNKNOWN
    preferred_rank: int = 9999


class PartResolverBackend(Protocol):
    """Provider bridge used by :class:`GenericPartResolver`.

    Production wraps Maverick's current evidence/provider stack. Tests and future
    provider implementations can implement this protocol directly.  Backend
    methods may return legacy mappings during migration; the resolver immediately
    reprojects them into typed domain objects.
    """

    def discover_candidates(
        self,
        requirement: ComponentRequirement,
        context: Mapping[str, Any],
    ) -> Sequence[CandidatePart | Mapping[str, Any]]:
        ...

    def anchor_identity(
        self,
        requirement: ComponentRequirement,
        candidate: CandidatePart,
        record: Mapping[str, Any],
        context: Mapping[str, Any],
    ) -> PartIdentity | Mapping[str, Any] | None:
        ...

    def discover_sources(
        self,
        requirement: ComponentRequirement,
        candidate: CandidatePart,
        record: Mapping[str, Any],
        context: Mapping[str, Any],
    ) -> Sequence[EvidenceSource | Mapping[str, Any]]:
        ...

    def fetch_source(
        self,
        requirement: ComponentRequirement,
        candidate: CandidatePart,
        record: Mapping[str, Any],
        source: EvidenceSource,
        context: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        ...

    def bind_evidence(
        self,
        requirement: ComponentRequirement,
        candidate: CandidatePart,
        record: Mapping[str, Any],
        source: EvidenceSource,
        context: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        ...

    def extract_facts(
        self,
        requirement: ComponentRequirement,
        candidate: CandidatePart,
        record: Mapping[str, Any],
        predicates: Sequence[str],
        context: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        ...


class NullPartResolverBackend:
    def discover_candidates(self, requirement, context):
        return ()

    def anchor_identity(self, requirement, candidate, record, context):
        return candidate.identity

    def discover_sources(self, requirement, candidate, record, context):
        return ()

    def fetch_source(self, requirement, candidate, record, source, context):
        return deepcopy(dict(record))

    def bind_evidence(self, requirement, candidate, record, source, context):
        return deepcopy(dict(record))

    def extract_facts(self, requirement, candidate, record, predicates, context):
        return deepcopy(dict(record))


class DeterministicProofEngine:
    """Adapter over Maverick's current deterministic component proof engine."""

    def evaluate(
        self,
        requirement: ComponentRequirement,
        candidate: CandidatePart,
        record: Mapping[str, Any],
    ) -> ProofEvaluation:
        # Lazy import keeps hardware_knowledge usable without importing the
        # electrical runtime at module import time.
        from electrical_design.implementation_proof import evaluate_component_proof

        proof_record = component_requirement_to_legacy(requirement, base=record)
        proof_record = candidate_part_to_legacy(candidate, base=proof_record)
        proof_record["component_id"] = requirement.component_id
        proof_record["id"] = candidate.candidate_id
        proof = evaluate_component_proof(proof_record)
        try:
            status = ProofStatus(_text(proof.get("status") or "UNKNOWN").upper())
        except ValueError:
            status = ProofStatus.UNKNOWN
        fact_by_id = {item.fact_id: item for item in candidate.fact_claims}
        results: list[ProofResult] = []
        for raw in _list(proof.get("proof_results")):
            if not isinstance(raw, Mapping):
                continue
            try:
                result_status = ProofStatus(_text(raw.get("status") or "UNKNOWN").upper())
            except ValueError:
                result_status = ProofStatus.UNKNOWN
            fact_ids = tuple(
                item for item in (_text(value) for value in _list(raw.get("fact_claim_ids")))
                if item and item in fact_by_id
            )
            if not fact_ids:
                continue
            claim = ProofClaim(
                claim_id=_text(raw.get("claim_id")) or _stable_id("proof_claim", candidate.candidate_id, raw.get("proof_requirement_id"), *fact_ids),
                proof_requirement_id=_text(raw.get("proof_requirement_id")) or _text(raw.get("predicate")) or "deterministic_requirement",
                subject_id=candidate.candidate_id,
                predicate=_text(raw.get("predicate")) or "deterministic_requirement",
                fact_claim_ids=fact_ids,
                evaluation_method=ProofMethod.DETERMINISTIC_RULE,
            )
            results.append(ProofResult(
                claim=claim,
                status=result_status,
                reason=_text(raw.get("reason")) or "Deterministic typed proof evaluation.",
                evaluated_at=_text(raw.get("evaluated_at")),
            ))
        return ProofEvaluation(
            status=status,
            snapshot=deepcopy(dict(proof)),
            missing_fact_predicates=tuple(dict.fromkeys(
                _text(item) for item in _list(proof.get("missing_fact_predicates")) if _text(item)
            )),
            failed_fact_predicates=tuple(dict.fromkeys(
                _text(item) for item in _list(proof.get("failed_fact_predicates")) if _text(item)
            )),
            proof_results=tuple(results),
        )


class GenericPartResolver:
    """Resolve one :class:`ComponentRequirement` through typed staged services."""

    def __init__(
        self,
        *,
        store: HardwareKnowledgeStore | None = None,
        backend: PartResolverBackend | None = None,
        proof_engine: DeterministicProofEngine | None = None,
        source_resolver: SourceResolver | None = None,
        observer: Callable[[ResolverEvent], None] | None = None,
        max_candidates: int = 12,
        max_sources_per_candidate: int = 8,
        max_targeted_recovery_rounds: int = 3,
    ) -> None:
        self.store = store if store is not None else get_hardware_knowledge_store()
        self.backend = backend if backend is not None else NullPartResolverBackend()
        self.proof_engine = proof_engine if proof_engine is not None else DeterministicProofEngine()
        self.source_resolver = source_resolver if source_resolver is not None else SourceResolver()
        self.observer = observer
        self.max_candidates = max(1, int(max_candidates))
        self.max_sources_per_candidate = max(1, int(max_sources_per_candidate))
        self.max_targeted_recovery_rounds = max(1, int(max_targeted_recovery_rounds))

    def _event(
        self,
        events: list[ResolverEvent],
        stage: ResolverStage,
        status: str,
        requirement: ComponentRequirement,
        *,
        candidate: CandidatePart | None = None,
        identity: PartIdentity | None = None,
        source: EvidenceSource | None = None,
        message: str = "",
        **metadata: Any,
    ) -> None:
        event = ResolverEvent(
            stage=stage,
            status=status,
            requirement_id=requirement.requirement_id,
            candidate_id=candidate.candidate_id if candidate else "",
            identity_key=identity.canonical_key if identity else "",
            source_id=source.source_id if source else "",
            message=message,
            metadata=deepcopy(metadata),
        )
        events.append(event)
        if self.observer is not None:
            self.observer(event)

    @staticmethod
    def _identity_anchored(identity: PartIdentity | None) -> bool:
        if identity is None or identity.binding_status is IdentityBindingStatus.CONFLICT:
            return False
        if identity.binding_status is IdentityBindingStatus.EXACT_BOUND:
            minimum = (
                IdentityAuthority.MANUFACTURER_FAMILY_VARIANT
                if identity.mode.value == "FAMILY_VARIANT"
                else IdentityAuthority.AUTHORIZED_DISTRIBUTOR_EXACT
            )
            return identity.authority >= minimum
        if identity.mode.value == "FAMILY_VARIANT" and identity.binding_status is IdentityBindingStatus.FAMILY_BOUND:
            return identity.authority >= IdentityAuthority.MANUFACTURER_FAMILY_VARIANT
        return False

    @staticmethod
    def _locked_identity(requirement: ComponentRequirement) -> PartIdentity | None:
        locked = [item.identity for item in requirement.preferred_candidates if item.locked and item.identity is not None]
        return locked[0] if locked else None

    def _identity_allowed(self, requirement: ComponentRequirement, identity: PartIdentity) -> tuple[bool, str]:
        if identity.binding_status is IdentityBindingStatus.CONFLICT:
            return False, "identity_conflict"
        locked = self._locked_identity(requirement)
        if locked is not None:
            if not same_manufacturer(locked, identity):
                return False, "locked_manufacturer_conflict"
            if locked.has_exact_expression and identity.has_exact_expression and not same_exact_identity(locked, identity):
                return False, "locked_exact_identity_conflict"
        return True, ""

    def _associated_identity(self, requirement: ComponentRequirement) -> PartIdentity | None:
        finder = getattr(self.store, "find_component_identity_association", None)
        if not callable(finder):
            return None
        try:
            identity = finder(
                requirement_id=requirement.requirement_id,
                component_id=requirement.component_id,
            )
        except Exception:
            return None
        if not isinstance(identity, PartIdentity):
            return None
        if not identity.is_exact_bound or not self._identity_anchored(identity):
            return None
        return identity

    def _associate_identity(
        self,
        requirement: ComponentRequirement,
        identity: PartIdentity,
        *,
        status: str,
    ) -> None:
        if not identity.is_exact_bound or not self._identity_anchored(identity):
            return
        writer = getattr(self.store, "store_component_identity_association", None)
        if not callable(writer):
            return
        writer(
            requirement_id=requirement.requirement_id,
            component_id=requirement.component_id,
            identity=identity,
            status=status,
        )

    def _continuity_candidate(self, requirement: ComponentRequirement) -> ResolverCandidate | None:
        identity = self._associated_identity(requirement)
        if identity is None:
            return None
        durable = self._candidate_from_store(requirement, identity)
        if durable is not None:
            durable.discovery_method = "component_identity_association"
            durable.preferred_rank = -1
            return durable
        record = component_requirement_to_legacy(requirement)
        record["id"] = _stable_id("candidate", requirement.requirement_id, "continuity", identity.canonical_key)
        record.update(part_identity_to_legacy(identity))
        candidate = CandidatePart(
            candidate_id=record["id"],
            requirement_id=requirement.requirement_id,
            identity=identity,
            display_name=identity.display_name or identity.exact_identifier,
        )
        return ResolverCandidate(
            candidate=candidate,
            record=record,
            discovery_method="component_identity_association",
            discovery_authority=identity.authority,
            preferred_rank=-1,
        )

    def _cache_queries(self, requirement: ComponentRequirement) -> tuple[str, ...]:
        values: list[str] = []
        for preferred in requirement.preferred_candidates:
            identity = preferred.identity
            if identity is not None:
                values.extend([
                    identity.exact_identifier,
                    identity.product_family,
                    identity.display_name,
                ])
            values.append(preferred.label)
        values.extend([requirement.description, requirement.taxonomy, requirement.role])
        output: list[str] = []
        for value in values:
            text = _text(value)
            if text and text not in output:
                output.append(text)
        # Do not fall back to an unscoped scan of every stored identity. A global
        # cache scan lets an electrically similar but semantically unrelated part
        # inherit a new requirement's role/class during reprojection. Reuse is
        # instead indexed by exact/preferred identity plus persisted generic
        # requirement semantics (role/taxonomy/description).
        return tuple(output)

    def _candidate_from_store(self, requirement: ComponentRequirement, identity: PartIdentity) -> ResolverCandidate | None:
        snapshot = self.store.legacy_snapshot_for_identity(identity) or {}
        facts = self.store.query_part_facts(identity)
        if not snapshot and not facts:
            return None
        record = component_requirement_to_legacy(requirement, base=snapshot)
        record.update(part_identity_to_legacy(identity))
        record["component_id"] = requirement.component_id
        record["id"] = _stable_id("candidate", requirement.requirement_id, identity.canonical_key)
        if facts:
            from .facts import fact_claim_to_dict
            serialized = [fact_claim_to_dict(item) for item in facts]
            record["fact_claims"] = serialized
            evidence = _mapping(record.get("evidence"))
            evidence["fact_claims"] = deepcopy(serialized)
            record["evidence"] = evidence
        try:
            candidate = candidate_part_from_legacy(record, requirement_id=requirement.requirement_id)
        except ValueError:
            return None
        return ResolverCandidate(
            candidate=candidate,
            record=record,
            discovery_method="hardware_knowledge_store",
            discovery_authority=identity.authority,
        )

    def _cached_candidates(self, requirement: ComponentRequirement) -> list[ResolverCandidate]:
        seen: set[str] = set()
        output: list[ResolverCandidate] = []
        for query in self._cache_queries(requirement):
            for identity in self.store.find_candidate_identities(query, limit=self.max_candidates * 3):
                if identity.canonical_key in seen:
                    continue
                seen.add(identity.canonical_key)
                item = self._candidate_from_store(requirement, identity)
                if item is not None:
                    output.append(item)
                if len(output) >= self.max_candidates * 3:
                    return output
        if output:
            return output

        # Compatibility for a genuinely single-part local store: older callers
        # may have persisted evidence before requirement-semantic aliases existed.
        # Never perform this unscoped fallback when multiple commercial identities
        # exist, because that would let an unrelated part be retyped as the new
        # requirement during proof reprojection.
        global_identities = self.store.find_candidate_identities("", limit=2)
        if not requirement.preferred_candidates and len(global_identities) == 1:
            item = self._candidate_from_store(requirement, global_identities[0])
            if item is not None:
                output.append(item)
        return output

    def _preferred_candidates(self, requirement: ComponentRequirement) -> list[ResolverCandidate]:
        output: list[ResolverCandidate] = []
        for index, preferred in enumerate(requirement.preferred_candidates):
            record = component_requirement_to_legacy(requirement)
            record["id"] = preferred.candidate_id
            if preferred.identity is not None:
                record.update(part_identity_to_legacy(preferred.identity))
            if preferred.label:
                record.setdefault("exact_part", preferred.label)
            candidate = CandidatePart(
                candidate_id=preferred.candidate_id,
                requirement_id=requirement.requirement_id,
                identity=preferred.identity,
                display_name=preferred.label or (preferred.identity.display_name if preferred.identity else ""),
            )
            output.append(ResolverCandidate(
                candidate=candidate,
                record=record,
                discovery_method="preferred_candidate",
                discovery_authority=preferred.identity.authority if preferred.identity else IdentityAuthority.UNKNOWN,
                preferred_rank=index,
            ))
        return output

    def _normalize_discovered(
        self,
        requirement: ComponentRequirement,
        raw: CandidatePart | Mapping[str, Any],
        *,
        index: int,
    ) -> ResolverCandidate | None:
        if isinstance(raw, CandidatePart):
            record = candidate_part_to_legacy(raw, base=component_requirement_to_legacy(requirement))
            authority = raw.identity.authority if raw.identity is not None else IdentityAuthority.UNKNOWN
            return ResolverCandidate(raw, record, "provider", authority, 9999)
        if not isinstance(raw, Mapping):
            return None
        record = component_requirement_to_legacy(requirement, base=raw)
        record.setdefault("id", _text(raw.get("candidate_id")) or _stable_id("candidate", requirement.requirement_id, index, raw.get("exact_part"), raw.get("mpn"), raw.get("product_code")))
        try:
            candidate = candidate_part_from_legacy(record, requirement_id=requirement.requirement_id)
        except ValueError:
            return None
        authority_raw = raw.get("resolver_discovery_authority") or raw.get("identity_authority")
        if isinstance(authority_raw, IdentityAuthority):
            authority = authority_raw
        else:
            try:
                authority = IdentityAuthority[_text(authority_raw).upper()] if _text(authority_raw) else (candidate.identity.authority if candidate.identity else IdentityAuthority.UNKNOWN)
            except KeyError:
                try:
                    authority = IdentityAuthority(int(authority_raw))
                except (TypeError, ValueError):
                    authority = candidate.identity.authority if candidate.identity else IdentityAuthority.UNKNOWN
        return ResolverCandidate(
            candidate=candidate,
            record=record,
            discovery_method=_text(raw.get("resolver_discovery_method") or raw.get("source_kind") or raw.get("selection_source") or "provider"),
            discovery_authority=authority,
        )

    def _rank_candidates(self, requirement: ComponentRequirement, candidates: Sequence[ResolverCandidate]) -> list[ResolverCandidate]:
        preferred_identities = [item.identity for item in requirement.preferred_candidates if item.identity is not None]

        def preferred_match(item: ResolverCandidate) -> int:
            identity = item.candidate.identity
            if item.preferred_rank < 9999:
                return item.preferred_rank
            if identity is None:
                return 9999
            for index, preferred in enumerate(preferred_identities):
                if same_exact_identity(preferred, identity):
                    return index
            return 9999

        return sorted(candidates, key=lambda item: (
            preferred_match(item),
            -int(item.candidate.identity.authority if item.candidate.identity else item.discovery_authority),
            -int(item.discovery_authority),
            _token(item.discovery_method) == "model",
            _token(item.candidate.display_name),
            item.candidate.candidate_id,
        ))[: self.max_candidates]

    def _refresh_candidate(self, requirement: ComponentRequirement, item: ResolverCandidate, record: Mapping[str, Any]) -> ResolverCandidate:
        merged = component_requirement_to_legacy(requirement, base=record)
        merged.setdefault("id", item.candidate.candidate_id)
        try:
            candidate = candidate_part_from_legacy(merged, requirement_id=requirement.requirement_id)
        except ValueError:
            candidate = item.candidate
        return ResolverCandidate(
            candidate=candidate,
            record=merged,
            discovery_method=item.discovery_method,
            discovery_authority=item.discovery_authority,
            preferred_rank=item.preferred_rank,
        )

    def _anchor(self, requirement: ComponentRequirement, item: ResolverCandidate, context: Mapping[str, Any]) -> ResolverCandidate | None:
        identity = item.candidate.identity
        try:
            anchored = self.backend.anchor_identity(requirement, item.candidate, item.record, context)
        except Exception:
            anchored = None
        if isinstance(anchored, Mapping):
            refreshed = self._refresh_candidate(requirement, item, anchored)
            identity = refreshed.candidate.identity
            item = refreshed
        elif isinstance(anchored, PartIdentity):
            if identity is not None:
                merge = merge_part_identities(identity, anchored)
                identity = merge.identity
            else:
                identity = anchored
            record = deepcopy(item.record)
            record.update(part_identity_to_legacy(identity))
            item = self._refresh_candidate(requirement, item, record)
        if identity is None:
            return None
        allowed, _ = self._identity_allowed(requirement, identity)
        if not allowed or not self._identity_anchored(identity):
            return None
        if item.candidate.identity != identity:
            record = deepcopy(item.record)
            record.update(part_identity_to_legacy(identity))
            item = self._refresh_candidate(requirement, item, record)
        return item

    def _persist_record(self, requirement: ComponentRequirement, item: ResolverCandidate) -> ResolverCandidate:
        identity = item.candidate.identity
        if identity is None:
            return item
        aliases = [
            item.candidate.display_name,
            *_list(item.record.get("identity_aliases")),
            requirement.role,
            requirement.taxonomy,
            requirement.description,
        ]
        self.store.store_identity(identity, aliases=[_text(value) for value in aliases if _text(value)])
        for source in evidence_sources_from_legacy(item.record):
            self.store.store_evidence_source(source, identity=identity)
        for attempt in source_attempts_from_legacy(item.record):
            self.store.store_source_attempt(attempt)
        for document in evidence_documents_from_legacy(item.record):
            self.store.store_evidence_document(document, identity=identity)
        typed_predicates = {predicate.value for predicate in FactPredicate}
        for claim in fact_claims_from_legacy(item.record):
            # Legacy compatibility adapters also expose synthetic presence claims
            # (for example ``evidence_document``). Those are transient migration
            # projections, not reusable engineering facts, and their payload can
            # evolve while retaining the same compatibility ID. Persist only the
            # canonical typed hardware predicates that future requirements can
            # deterministically re-evaluate.
            if claim.predicate not in typed_predicates:
                continue
            if self.store.load_evidence_document(claim.evidence_document_id) is not None:
                self.store.store_fact_claim(claim, identity=identity)

        # Rebuild from the durable store so later proof does not depend solely on
        # transient provider dictionaries. Preserve the current requirement
        # contract and any provider diagnostics while overlaying durable evidence.
        snapshot = self.store.legacy_snapshot_for_identity(identity) or {}
        merged = deepcopy(item.record)
        for key, value in snapshot.items():
            if key in {"evidence_records", "evidence_documents", "fact_claims", "official_source_candidates", "evidence"}:
                if value:
                    merged[key] = deepcopy(value)
            elif key not in merged or merged.get(key) in (None, "", [], {}):
                merged[key] = deepcopy(value)
        merged.update(part_identity_to_legacy(identity))
        return self._refresh_candidate(requirement, item, merged)

    def _evaluate(self, requirement: ComponentRequirement, item: ResolverCandidate) -> ProofEvaluation:
        # Merge the durable snapshot into the live record before each proof pass.
        record = deepcopy(item.record)
        if item.candidate.identity is not None:
            snapshot = self.store.legacy_snapshot_for_identity(item.candidate.identity) or {}
            merged = deepcopy(snapshot)
            merged.update(record)
            # Preserve durable evidence/facts even when provider record is sparse.
            for key in ("evidence_records", "evidence_documents", "fact_claims", "official_source_candidates"):
                if snapshot.get(key) and not record.get(key):
                    merged[key] = deepcopy(snapshot[key])
            record = merged
        item = self._refresh_candidate(requirement, item, record)
        return self.proof_engine.evaluate(requirement, item.candidate, item.record)

    def _verified_part(self, requirement: ComponentRequirement, item: ResolverCandidate, proof: ProofEvaluation) -> VerifiedPart | None:
        passed = [result for result in proof.proof_results if result.status is ProofStatus.PASS]
        if not passed and proof.status is ProofStatus.PASS and item.candidate.fact_claims:
            # Gate-level PASS can include identity checks that are not FactClaims.
            # Create one deterministic gate snapshot backed by every authoritative
            # fact used by the candidate; the identity itself remains separately
            # typed/bound on CandidatePart.
            ids = tuple(dict.fromkeys(fact.fact_id for fact in item.candidate.fact_claims))
            if ids:
                claim = ProofClaim(
                    claim_id=_stable_id("proof_claim", item.candidate.candidate_id, "bom_verification_ready", *ids),
                    proof_requirement_id="bom_verification_ready",
                    subject_id=item.candidate.candidate_id,
                    predicate="bom_verification_ready",
                    fact_claim_ids=ids,
                    evaluation_method=ProofMethod.DETERMINISTIC_RULE,
                )
                passed = [ProofResult(
                    claim=claim,
                    status=ProofStatus.PASS,
                    reason="Deterministic BOM verification gate passed from authoritative facts.",
                    evaluated_at=_utc_now(),
                )]
        if not passed:
            return None
        required = tuple(dict.fromkeys(result.claim.proof_requirement_id for result in passed))
        try:
            return VerifiedPart(
                verified_part_id=_stable_id("verified_part", requirement.requirement_id, item.candidate.candidate_id, *required),
                candidate=item.candidate,
                required_proof_requirement_ids=required,
                proof_results=tuple(passed),
                verified_at=_utc_now(),
            )
        except ValueError:
            return None

    def _process_live_candidate(
        self,
        requirement: ComponentRequirement,
        item: ResolverCandidate,
        ctx: Mapping[str, Any],
        events: list[ResolverEvent],
        rejected: list[str],
    ) -> tuple[PartResolverResult | None, tuple[ResolverCandidate, ProofEvaluation] | None]:
        # A continuity identity was already authoritatively anchored on a prior
        # run. Reusing that durable binding must not require a live re-anchor.
        if (
            item.discovery_method == "component_identity_association"
            and item.candidate.identity is not None
            and self._identity_anchored(item.candidate.identity)
        ):
            anchored = item
        else:
            anchored = self._anchor(requirement, item, ctx)
        if anchored is None or anchored.candidate.identity is None:
            rejected.append(item.candidate.candidate_id)
            self._event(
                events, ResolverStage.REJECTED, "identity_unanchored", requirement,
                candidate=item.candidate,
                message="Candidate identity could not be authoritatively anchored.",
            )
            return None, None

        item = anchored
        identity = item.candidate.identity
        allowed, reason = self._identity_allowed(requirement, identity)
        if not allowed:
            rejected.append(item.candidate.candidate_id)
            self._event(
                events, ResolverStage.REJECTED, "identity_conflict", requirement,
                candidate=item.candidate, identity=identity, message=reason,
            )
            return None, None

        self.store.store_identity(
            identity,
            aliases=[
                value for value in (
                    item.candidate.display_name, requirement.role,
                    requirement.taxonomy, requirement.description,
                )
                if _text(value)
            ],
        )
        if item.discovery_method in {"preferred_candidate", "component_identity_association"}:
            self._associate_identity(requirement, identity, status="SELECTED")
        self._event(
            events, ResolverStage.IDENTITY, "anchored", requirement,
            candidate=item.candidate, identity=identity,
            message="Candidate identity authoritatively anchored.",
        )

        # Reproject all durable documents/facts into the *current* requirement
        # before any new evidence work. This deliberately ignores prior PASS
        # conclusions and reruns deterministic proof every time.
        durable = self._candidate_from_store(requirement, identity)
        if durable is not None:
            merged = deepcopy(durable.record)
            merged.update(item.record)
            for key in ("evidence_records", "evidence_documents", "fact_claims", "official_source_candidates", "evidence"):
                if durable.record.get(key) and not item.record.get(key):
                    merged[key] = deepcopy(durable.record[key])
            item = self._refresh_candidate(requirement, item, merged)
        proof = self._evaluate(requirement, item)
        self._event(
            events, ResolverStage.PROOF, proof.status.value, requirement,
            candidate=item.candidate, identity=identity,
            message="Deterministic proof after identity anchoring.",
            missing=list(proof.missing_fact_predicates),
        )
        self.store.store_proof_snapshot(
            identity, proof.snapshot, requirement_id=requirement.requirement_id,
            status=proof.status.value,
        )
        if proof.status is ProofStatus.PASS:
            verified = self._verified_part(requirement, item, proof)
            if verified is not None:
                self.store.store_verified_part_snapshot(
                    verified, identity=identity, requirement_id=requirement.requirement_id,
                )
                self._associate_identity(requirement, identity, status="VERIFIED")
                self._event(
                    events, ResolverStage.VERIFIED, "verified", requirement,
                    candidate=item.candidate, identity=identity,
                )
                return PartResolverResult(
                    PartResolverStatus.VERIFIED, requirement, verified,
                    item.candidate, proof, events=tuple(events),
                    rejected_candidate_ids=tuple(rejected),
                    legacy_record=deepcopy(item.record),
                ), None
        if proof.status is ProofStatus.FAIL:
            rejected.append(item.candidate.candidate_id)
            self._event(
                events, ResolverStage.REJECTED, "proof_fail", requirement,
                candidate=item.candidate, identity=identity,
                failed=list(proof.failed_fact_predicates),
            )
            return None, None

        # Resolve source lanes only after durable reprojection remains UNKNOWN.
        stored_sources = self.store.find_evidence_sources(identity)
        try:
            backend_sources = self.backend.discover_sources(
                requirement, item.candidate, item.record, ctx
            )
        except Exception as error:
            backend_sources = ()
            self._event(
                events, ResolverStage.SOURCE_RESOLUTION, "error", requirement,
                candidate=item.candidate, identity=identity, message=str(error),
                error_type=type(error).__name__,
            )
        sources = self.source_resolver.resolve(
            identity, context=ctx, seed_sources=[*stored_sources, *backend_sources]
        )
        for source in sources:
            self.store.store_evidence_source(source, identity=identity)
        self._event(
            events, ResolverStage.SOURCE_RESOLUTION, "completed", requirement,
            candidate=item.candidate, identity=identity, source_count=len(sources),
        )

        source_attempts = 0
        recovery_rounds = 0
        exhausted_urls: set[str] = set()
        last_unknown: tuple[ResolverCandidate, ProofEvaluation] | None = (item, proof)
        while recovery_rounds < self.max_targeted_recovery_rounds:
            recovery_rounds += 1
            proof = self._evaluate(requirement, item)
            self.store.store_proof_snapshot(
                identity, proof.snapshot, requirement_id=requirement.requirement_id,
                status=proof.status.value,
            )
            if proof.status is ProofStatus.PASS:
                verified = self._verified_part(requirement, item, proof)
                if verified is not None:
                    self.store.store_verified_part_snapshot(
                        verified, identity=identity, requirement_id=requirement.requirement_id,
                    )
                    self._associate_identity(requirement, identity, status="VERIFIED")
                    self._event(
                        events, ResolverStage.PERSIST, "completed", requirement,
                        candidate=item.candidate, identity=identity,
                        message="Identity, evidence, facts, and proof persisted.",
                    )
                    self._event(
                        events, ResolverStage.VERIFIED, "verified", requirement,
                        candidate=item.candidate, identity=identity,
                    )
                    return PartResolverResult(
                        PartResolverStatus.VERIFIED, requirement, verified,
                        item.candidate, proof, events=tuple(events),
                        rejected_candidate_ids=tuple(rejected),
                        legacy_record=deepcopy(item.record),
                    ), None
            if proof.status is ProofStatus.FAIL:
                rejected.append(item.candidate.candidate_id)
                self._event(
                    events, ResolverStage.REJECTED, "proof_fail", requirement,
                    candidate=item.candidate, identity=identity,
                    failed=list(proof.failed_fact_predicates),
                )
                return None, None

            last_unknown = (item, proof)
            missing = tuple(proof.missing_fact_predicates)

            source = self.source_resolver.next_for_fetch(
                sources, excluded_urls=exhausted_urls
            )
            if source is not None and source_attempts < self.max_sources_per_candidate:
                source_attempts += 1
                try:
                    fetched_record = self.backend.fetch_source(
                        requirement, item.candidate, item.record, source, ctx
                    )
                except Exception as error:
                    fetched_record = deepcopy(item.record)
                    fetched_record.setdefault("source_attempts", []).append({
                        "attempt_id": _stable_id(
                            "source_attempt", source.source_id, source_attempts,
                            type(error).__name__,
                        ),
                        "source_id": source.source_id,
                        "status": "TIMEOUT" if isinstance(error, TimeoutError) else "FAILED",
                        "error_type": type(error).__name__,
                        "error_message": str(error),
                    })
                item = self._refresh_candidate(requirement, item, fetched_record)
                exhausted_urls.add(source.url)
                for attempt in source_attempts_from_legacy(item.record):
                    self.store.store_source_attempt(attempt)
                documents = evidence_documents_from_legacy(item.record)
                for document in documents:
                    self.store.store_evidence_document(document, identity=identity)
                self._event(
                    events, ResolverStage.EVIDENCE_FETCH,
                    "completed" if documents else "no_document", requirement,
                    candidate=item.candidate, identity=identity, source=source,
                    document_count=len(documents),
                )
                if not documents:
                    continue

                try:
                    bound_record = self.backend.bind_evidence(
                        requirement, item.candidate, item.record, source, ctx
                    )
                except Exception:
                    bound_record = item.record
                item = self._refresh_candidate(requirement, item, bound_record)
                item = self._persist_record(requirement, item)
                self._event(
                    events, ResolverStage.PERSIST, "evidence", requirement,
                    candidate=item.candidate, identity=identity, source=source,
                )

            proof = self._evaluate(requirement, item)
            missing = tuple(proof.missing_fact_predicates)
            if missing:
                try:
                    extracted_record = self.backend.extract_facts(
                        requirement, item.candidate, item.record, missing, ctx
                    )
                except Exception as error:
                    extracted_record = item.record
                    self._event(
                        events, ResolverStage.FACT_EXTRACTION, "error", requirement,
                        candidate=item.candidate, identity=identity,
                        message=str(error), requested=list(missing),
                    )
                before_ids = {fact.fact_id for fact in item.candidate.fact_claims}
                item = self._refresh_candidate(requirement, item, extracted_record)
                item = self._persist_record(requirement, item)
                after_ids = {fact.fact_id for fact in item.candidate.fact_claims}
                self._event(
                    events, ResolverStage.FACT_EXTRACTION, "completed", requirement,
                    candidate=item.candidate, identity=identity, requested=list(missing),
                    new_fact_count=len(after_ids - before_ids),
                )

            proof = self._evaluate(requirement, item)
            self._event(
                events, ResolverStage.PROOF, proof.status.value, requirement,
                candidate=item.candidate, identity=identity,
                missing=list(proof.missing_fact_predicates),
                failed=list(proof.failed_fact_predicates),
            )
            self.store.store_proof_snapshot(
                identity, proof.snapshot, requirement_id=requirement.requirement_id,
                status=proof.status.value,
            )
            if proof.status is ProofStatus.PASS:
                verified = self._verified_part(requirement, item, proof)
                if verified is not None:
                    self.store.store_verified_part_snapshot(
                        verified, identity=identity, requirement_id=requirement.requirement_id,
                    )
                    self._associate_identity(requirement, identity, status="VERIFIED")
                    self._event(
                        events, ResolverStage.PERSIST, "completed", requirement,
                        candidate=item.candidate, identity=identity,
                    )
                    self._event(
                        events, ResolverStage.VERIFIED, "verified", requirement,
                        candidate=item.candidate, identity=identity,
                    )
                    return PartResolverResult(
                        PartResolverStatus.VERIFIED, requirement, verified,
                        item.candidate, proof, events=tuple(events),
                        rejected_candidate_ids=tuple(rejected),
                        legacy_record=deepcopy(item.record),
                    ), None
            if proof.status is ProofStatus.FAIL:
                rejected.append(item.candidate.candidate_id)
                self._event(
                    events, ResolverStage.REJECTED, "proof_fail", requirement,
                    candidate=item.candidate, identity=identity,
                    failed=list(proof.failed_fact_predicates),
                )
                return None, None

            last_unknown = (item, proof)
            if (
                self.source_resolver.next_for_fetch(
                    sources, excluded_urls=exhausted_urls
                ) is None
                and not proof.missing_fact_predicates
            ):
                break

        return None, last_unknown

    def resolve(
        self,
        requirement: ComponentRequirement,
        *,
        context: Mapping[str, Any] | None = None,
    ) -> PartResolverResult:
        if not isinstance(requirement, ComponentRequirement):
            raise TypeError("GenericPartResolver.resolve requires ComponentRequirement")
        ctx = dict(context or {})
        events: list[ResolverEvent] = []
        rejected: list[str] = []
        saw_unknown = False
        last_unknown: tuple[ResolverCandidate, ProofEvaluation] | None = None
        last_cached_fail: tuple[ResolverCandidate, ProofEvaluation] | None = None
        failed_identity_keys: set[str] = set()

        # 1. Exact continuity is a first-class durable lookup keyed by the
        # architecture component, not by textual similarity. Then consider the
        # broader semantic cache.
        continuity = self._continuity_candidate(requirement)
        cached = self._rank_candidates(requirement, self._cached_candidates(requirement))
        if continuity is not None:
            continuity_key = continuity.candidate.identity.canonical_key if continuity.candidate.identity else ""
            cached = [
                item for item in cached
                if item.candidate.identity is None
                or item.candidate.identity.canonical_key != continuity_key
            ]
            cached.insert(0, continuity)

        if ctx.get("restrict_cache_to_preferred"):
            preferred_identities = tuple(
                preferred.identity
                for preferred in requirement.preferred_candidates
                if preferred.identity is not None
            )
            associated = continuity.candidate.identity if continuity is not None else None
            cached = [
                item for item in cached
                if item.candidate.identity is not None
                and (
                    associated is not None
                    and same_exact_identity(item.candidate.identity, associated)
                    or any(
                        same_exact_identity(item.candidate.identity, preferred)
                        for preferred in preferred_identities
                    )
                )
            ]

        self._event(
            events, ResolverStage.CACHE_LOOKUP, "completed", requirement,
            message="Durable hardware knowledge lookup completed.",
            candidate_count=len(cached),
            continuity_hit=continuity is not None,
        )

        for item in cached:
            identity = item.candidate.identity
            if identity is None:
                continue
            allowed, reason = self._identity_allowed(requirement, identity)
            if not allowed:
                rejected.append(item.candidate.candidate_id)
                failed_identity_keys.add(identity.canonical_key)
                self._event(
                    events, ResolverStage.REJECTED, "identity_conflict", requirement,
                    candidate=item.candidate, identity=identity, message=reason,
                )
                continue
            proof = self._evaluate(requirement, item)
            self._event(
                events, ResolverStage.PROOF, proof.status.value, requirement,
                candidate=item.candidate, identity=identity,
                message="Re-evaluated durable facts against current requirement.",
                missing=list(proof.missing_fact_predicates),
            )
            self.store.store_proof_snapshot(
                identity, proof.snapshot, requirement_id=requirement.requirement_id,
                status=proof.status.value,
            )
            if proof.status is ProofStatus.PASS:
                verified = self._verified_part(requirement, item, proof)
                if verified is not None:
                    self.store.store_verified_part_snapshot(
                        verified, identity=identity, requirement_id=requirement.requirement_id,
                    )
                    self._associate_identity(requirement, identity, status="VERIFIED")
                    self._event(
                        events, ResolverStage.VERIFIED, "cache_hit", requirement,
                        candidate=item.candidate, identity=identity,
                        message="Verified from durable facts without refetch.",
                    )
                    return PartResolverResult(
                        PartResolverStatus.VERIFIED, requirement, verified,
                        item.candidate, proof, events=tuple(events),
                        rejected_candidate_ids=tuple(rejected),
                        legacy_record=deepcopy(item.record),
                    )
            elif proof.status is ProofStatus.FAIL:
                rejected.append(item.candidate.candidate_id)
                failed_identity_keys.add(identity.canonical_key)
                last_cached_fail = (item, proof)
                self._event(
                    events, ResolverStage.REJECTED, "proof_fail", requirement,
                    candidate=item.candidate, identity=identity,
                    message="Cached candidate contradicted current requirement.",
                    failed=list(proof.failed_fact_predicates),
                )
            else:
                saw_unknown = True
                last_unknown = (item, proof)

        if ctx.get("cache_only") is True:
            if last_cached_fail is not None:
                item, proof = last_cached_fail
                return PartResolverResult(
                    PartResolverStatus.REJECTED, requirement,
                    candidate=item.candidate, proof=proof,
                    reason="cached_candidate_incompatible", events=tuple(events),
                    rejected_candidate_ids=tuple(dict.fromkeys(rejected)),
                    legacy_record=deepcopy(item.record),
                )
            self._event(
                events, ResolverStage.BLOCKED, "cache_miss", requirement,
                message="No durable cached candidate passed current requirement.",
            )
            return PartResolverResult(
                PartResolverStatus.BLOCKED, requirement,
                candidate=last_unknown[0].candidate if last_unknown else None,
                proof=last_unknown[1] if last_unknown else None,
                reason="cache_miss", events=tuple(events),
                rejected_candidate_ids=tuple(rejected),
                legacy_record=deepcopy(last_unknown[0].record) if last_unknown else {},
            )

        # 2. A previous/explicit exact selection gets a full resolution attempt
        # before semantic external rediscovery. This is the key identity
        # continuity ordering guarantee.
        priority: list[ResolverCandidate] = []
        if continuity is not None:
            identity = continuity.candidate.identity
            if identity is not None and identity.canonical_key not in failed_identity_keys:
                priority.append(continuity)
        priority.extend(self._preferred_candidates(requirement))

        deduped_priority: list[ResolverCandidate] = []
        seen_priority_ids: set[str] = set()
        seen_priority_identity_keys: set[str] = set()
        for item in priority:
            identity = item.candidate.identity
            identity_key = identity.canonical_key if identity is not None else ""
            if identity_key and identity_key in failed_identity_keys:
                continue
            if item.candidate.candidate_id in seen_priority_ids:
                continue
            if identity_key and identity_key in seen_priority_identity_keys:
                continue
            seen_priority_ids.add(item.candidate.candidate_id)
            if identity_key:
                seen_priority_identity_keys.add(identity_key)
            deduped_priority.append(item)

        processed_identity_keys: set[str] = set()
        for item in self._rank_candidates(requirement, deduped_priority):
            identity = item.candidate.identity
            if identity is not None:
                processed_identity_keys.add(identity.canonical_key)
            result, unknown = self._process_live_candidate(
                requirement, item, ctx, events, rejected
            )
            if result is not None:
                return result
            if unknown is not None:
                saw_unknown = True
                last_unknown = unknown

        # 3. Only after exact continuity/preference and semantic durable cache are
        # exhausted do we ask external discovery for new candidates.
        try:
            raw_discovered = self.backend.discover_candidates(requirement, ctx)
        except Exception as error:
            raw_discovered = ()
            self._event(
                events, ResolverStage.DISCOVERY, "error", requirement,
                message=str(error), error_type=type(error).__name__,
            )
        discovered: list[ResolverCandidate] = []
        for index, raw in enumerate(raw_discovered):
            item = self._normalize_discovered(requirement, raw, index=index)
            if item is None:
                continue
            identity = item.candidate.identity
            if identity is not None and identity.canonical_key in processed_identity_keys:
                continue
            discovered.append(item)
        candidates = self._rank_candidates(requirement, discovered)
        self._event(
            events, ResolverStage.DISCOVERY, "completed", requirement,
            message="Candidate discovery completed.", candidate_count=len(candidates),
        )

        for item in candidates:
            result, unknown = self._process_live_candidate(
                requirement, item, ctx, events, rejected
            )
            if result is not None:
                return result
            if unknown is not None:
                saw_unknown = True
                last_unknown = unknown

        if saw_unknown and last_unknown is not None:
            item, proof = last_unknown
            self._event(
                events, ResolverStage.BLOCKED, "bounded_unknown_exhausted", requirement,
                candidate=item.candidate, identity=item.candidate.identity,
                message="Bounded targeted evidence work exhausted with proof still UNKNOWN.",
                missing=list(proof.missing_fact_predicates),
            )
            return PartResolverResult(
                PartResolverStatus.BLOCKED, requirement,
                candidate=item.candidate, proof=proof,
                reason="bounded_targeted_evidence_exhausted", events=tuple(events),
                rejected_candidate_ids=tuple(dict.fromkeys(rejected)),
                legacy_record=deepcopy(item.record),
            )

        self._event(
            events, ResolverStage.REJECTED, "candidate_set_exhausted", requirement,
            message="All discovered candidates were rejected by identity or deterministic proof.",
        )
        return PartResolverResult(
            PartResolverStatus.REJECTED, requirement,
            reason="candidate_set_exhausted", events=tuple(events),
            rejected_candidate_ids=tuple(dict.fromkeys(rejected)),
        )


__all__ = [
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
