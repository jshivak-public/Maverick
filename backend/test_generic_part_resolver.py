from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path

import pytest

from hardware_knowledge.evidence_ingestion import evidence_document_to_dict
from hardware_knowledge.facts import fact_claim_to_dict
from hardware_knowledge.models import (
    ComponentRequirement,
    ConstraintOperator,
    EvidenceDocument,
    EvidenceSource,
    FactClaim,
    FactMethod,
    HardConstraint,
    IdentityAuthority,
    IdentityBindingStatus,
    IdentityMode,
    PartIdentity,
    PreferredCandidate,
    ProofStatus,
    SourceAttemptStatus,
    SourceAuthority,
)
from hardware_knowledge.part_resolver import (
    GenericPartResolver,
    PartResolverStatus,
    ResolverStage,
)
from hardware_knowledge.store import SQLiteHardwareKnowledgeStore
from hardware_knowledge.adapters import part_identity_to_legacy


def _identity(code: str, *, manufacturer: str = "Example Components", authority=IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE, binding=IdentityBindingStatus.EXACT_BOUND) -> PartIdentity:
    return PartIdentity(
        mode=IdentityMode.MANUFACTURER_PRODUCT_NUMBER,
        manufacturer=manufacturer,
        canonical_manufacturer=manufacturer,
        manufacturer_product_number=code,
        binding_status=binding,
        authority=authority,
        display_name=code,
    )


def _source(source_id: str, url: str, *, ranking: int = 100, source_type: str = "manufacturer_datasheet") -> EvidenceSource:
    return EvidenceSource(
        source_id=source_id,
        uri=url,
        source_type=source_type,
        authority=SourceAuthority.MANUFACTURER,
        manufacturer="Example Components",
        expected_claims=("electrical_ratings", "package"),
        discovery_method="manufacturer_site",
        identity_scope="exact_product",
        ranking=ranking,
        status=SourceAttemptStatus.UNTRIED,
        authority_verified=True,
    )


def _document(source: EvidenceSource, suffix: str = "") -> EvidenceDocument:
    raw = f"evidence:{source.source_id}:{suffix}".encode()
    digest = hashlib.sha256(raw).hexdigest()
    return EvidenceDocument(
        document_id=f"doc_{source.source_id}_{digest[:10]}",
        source_id=source.source_id,
        content_hash=digest,
        locator=source.url,
        source_url=source.url,
        source_authority=SourceAuthority.MANUFACTURER,
        manufacturer=source.manufacturer,
        source_type=source.source_type,
        raw_storage_reference=f"memory://{digest}",
        parser_version="test-parser-v1",
        rendered=False,
        source_attempt_id=f"attempt_{source.source_id}",
        media_type="application/pdf",
    )


def _fact(candidate_id: str, document: EvidenceDocument, predicate: str, value, *, unit: str = "") -> FactClaim:
    return FactClaim(
        fact_id=f"fact_{candidate_id}_{predicate}_{str(value).replace(' ', '_')}",
        subject_id=candidate_id,
        predicate=predicate,
        value=value,
        unit=unit,
        evidence_document_id=document.document_id,
        source_authority=SourceAuthority.MANUFACTURER,
        extraction_method=FactMethod.DETERMINISTIC_EXTRACTION,
        confidence=1.0,
        version="test-v1",
    )


def _requirement(*, package: str | None = None) -> ComponentRequirement:
    hard = ()
    if package is not None:
        hard = (
            HardConstraint(
                constraint_id="required_package",
                field="package",
                operator=ConstraintOperator.EQ,
                expected=package,
            ),
        )
    return ComponentRequirement(
        requirement_id="req_passive",
        component_id="R_MAIN",
        role="bias_resistor",
        taxonomy="passive",
        hard_constraints=hard,
    )


def _record_with_fact(identity: PartIdentity, *, candidate_id: str, package: str) -> dict:
    source = _source(f"source_{candidate_id}", f"https://manufacturer.example/{candidate_id}.pdf")
    document = _document(source, package)
    fact = _fact(candidate_id, document, "package", package)
    record = {
        "id": candidate_id,
        "component_id": "R_MAIN",
        **part_identity_to_legacy(identity),
        "resolver_discovery_authority": identity.authority.name,
        "resolver_discovery_method": "manufacturer",
        "evidence_records": [
            {
                "evidence_id": document.document_id,
                "evidence_document_id": document.document_id,
                "source_url": document.source_url,
                "authority": "manufacturer",
                "verified_domain": True,
                "document_authorship_verified": True,
                "content_hash": document.content_hash,
                "identity_binding": "exact_product",
                "evidence_document": evidence_document_to_dict(document),
            }
        ],
        "fact_claims": [fact_claim_to_dict(fact)],
    }
    return record


class FakeBackend:
    def __init__(self, *, candidates=(), sources=None, package_by_source=None, timeout_sources=()):
        self.candidates = list(candidates)
        self.sources = dict(sources or {})
        self.package_by_source = dict(package_by_source or {})
        self.timeout_sources = set(timeout_sources)
        self.discovery_calls = 0
        self.source_calls = 0
        self.fetch_calls: list[str] = []
        self.extract_calls: list[tuple[str, ...]] = []
        self.bind_calls: list[str] = []

    def discover_candidates(self, requirement, context):
        self.discovery_calls += 1
        return deepcopy(self.candidates)

    def anchor_identity(self, requirement, candidate, record, context):
        return candidate.identity

    def discover_sources(self, requirement, candidate, record, context):
        self.source_calls += 1
        return list(self.sources.get(candidate.candidate_id, ()))

    def fetch_source(self, requirement, candidate, record, source, context):
        self.fetch_calls.append(source.source_id)
        output = deepcopy(dict(record))
        attempts = list(output.get("source_attempts") or [])
        if source.source_id in self.timeout_sources:
            attempts.append({
                "attempt_id": f"attempt_{source.source_id}",
                "source_id": source.source_id,
                "status": "TIMEOUT",
                "provider": "fake",
                "operation": "fetch",
            })
            output["source_attempts"] = attempts
            return output
        document = _document(source)
        attempts.append({
            "attempt_id": f"attempt_{source.source_id}",
            "source_id": source.source_id,
            "status": "FETCHED",
            "provider": "fake",
            "operation": "fetch",
        })
        output["source_attempts"] = attempts
        output.setdefault("evidence_records", []).append({
            "evidence_id": document.document_id,
            "evidence_document_id": document.document_id,
            "source_url": source.url,
            "authority": "manufacturer",
            "verified_domain": True,
            "document_authorship_verified": True,
            "content_hash": document.content_hash,
            "evidence_document": evidence_document_to_dict(document),
        })
        return output

    def bind_evidence(self, requirement, candidate, record, source, context):
        self.bind_calls.append(source.source_id)
        output = deepcopy(dict(record))
        for row in output.get("evidence_records") or []:
            if row.get("source_url") == source.url:
                row["identity_binding"] = "exact_product"
        return output

    def extract_facts(self, requirement, candidate, record, predicates, context):
        requested = tuple(predicates)
        self.extract_calls.append(requested)
        output = deepcopy(dict(record))
        docs = [row for row in output.get("evidence_records") or [] if row.get("identity_binding") == "exact_product"]
        if not docs:
            return output
        document_payload = docs[-1]["evidence_document"]
        document = EvidenceDocument(
            document_id=document_payload["document_id"],
            source_id=document_payload["source_id"],
            content_hash=document_payload["content_hash"],
            locator=document_payload["source_url"],
            source_url=document_payload["source_url"],
            source_authority=document_payload["source_authority"],
            manufacturer=document_payload["manufacturer"],
            source_type=document_payload["source_type"],
            raw_storage_reference=document_payload["raw_storage_reference"],
            parser_version=document_payload["parser_version"],
            rendered=document_payload["rendered"],
            source_attempt_id=document_payload["source_attempt_id"],
            media_type=document_payload["mime_type"],
        )
        facts = list(output.get("fact_claims") or [])
        for predicate in requested:
            if predicate == "package":
                value = self.package_by_source.get(document.source_id, "0805")
                facts.append(fact_claim_to_dict(_fact(candidate.candidate_id, document, "package", value)))
        output["fact_claims"] = facts
        return output


def _store(tmp_path: Path) -> SQLiteHardwareKnowledgeStore:
    return SQLiteHardwareKnowledgeStore(tmp_path / "knowledge.sqlite3", object_root=tmp_path / "objects")


def test_fully_cached_component_verifies_without_discovery_or_refetch(tmp_path):
    store = _store(tmp_path)
    identity = _identity("CACHE-100")
    source = _source("cached_source", "https://manufacturer.example/cache.pdf")
    document = _document(source)
    fact = _fact("cached_candidate", document, "package", "0805")
    store.store_identity(identity, aliases=["CACHE-100"])
    store.store_evidence_source(source, identity=identity)
    store.store_evidence_document(document, identity=identity)
    store.store_fact_claim(fact, identity=identity)

    backend = FakeBackend()
    result = GenericPartResolver(store=store, backend=backend).resolve(_requirement(package="0805"))

    assert result.status is PartResolverStatus.VERIFIED
    assert result.verified_part is not None
    assert backend.discovery_calls == 0
    assert backend.fetch_calls == []
    stages = [event.stage for event in result.events]
    assert ResolverStage.CACHE_LOOKUP in stages
    assert ResolverStage.PROOF in stages
    assert stages[-1] is ResolverStage.VERIFIED


def test_new_unseen_component_flows_discovery_to_persisted_verified_part(tmp_path):
    store = _store(tmp_path)
    identity = _identity("NEW-200", authority=IdentityAuthority.AUTHORIZED_DISTRIBUTOR_EXACT)
    candidate = {"id": "candidate_new", **part_identity_to_legacy(identity)}
    source = _source("source_new", "https://manufacturer.example/new.pdf")
    backend = FakeBackend(
        candidates=[candidate],
        sources={"candidate_new": [source]},
        package_by_source={"source_new": "0805"},
    )

    result = GenericPartResolver(store=store, backend=backend).resolve(_requirement(package="0805"))

    assert result.status is PartResolverStatus.VERIFIED
    assert result.verified_part is not None
    assert store.query_part_facts(identity, predicates=["package"])
    assert store.find_evidence_sources(identity)
    assert backend.fetch_calls == ["source_new"]
    stages = {event.stage for event in result.events}
    assert {ResolverStage.DISCOVERY, ResolverStage.IDENTITY, ResolverStage.SOURCE_RESOLUTION,
            ResolverStage.EVIDENCE_FETCH, ResolverStage.FACT_EXTRACTION, ResolverStage.PROOF,
            ResolverStage.PERSIST, ResolverStage.VERIFIED}.issubset(stages)


def test_first_candidate_fail_then_second_candidate_pass(tmp_path):
    store = _store(tmp_path)
    first = _record_with_fact(_identity("FIRST-FAIL"), candidate_id="candidate_first", package="0603")
    second = _record_with_fact(_identity("SECOND-PASS"), candidate_id="candidate_second", package="0805")
    backend = FakeBackend(candidates=[first, second])

    result = GenericPartResolver(store=store, backend=backend).resolve(_requirement(package="0805"))

    assert result.status is PartResolverStatus.VERIFIED
    assert result.verified_part is not None
    assert result.verified_part.candidate.identity.manufacturer_product_number == "SECOND-PASS"
    assert "candidate_first" in result.rejected_candidate_ids
    assert any(event.stage is ResolverStage.REJECTED and event.candidate_id == "candidate_first" for event in result.events)


def test_source_timeout_leaves_alternate_source_eligible_and_second_source_passes(tmp_path):
    store = _store(tmp_path)
    identity = _identity("ALT-300")
    candidate = {"id": "candidate_alt", **part_identity_to_legacy(identity)}
    source_a = _source("source_timeout", "https://manufacturer.example/timeout", ranking=200, source_type="manufacturer_product_page")
    source_b = _source("source_good", "https://manufacturer.example/good.pdf", ranking=100)
    backend = FakeBackend(
        candidates=[candidate],
        sources={"candidate_alt": [source_a, source_b]},
        package_by_source={"source_good": "0805"},
        timeout_sources={"source_timeout"},
    )

    result = GenericPartResolver(store=store, backend=backend, max_targeted_recovery_rounds=3).resolve(_requirement(package="0805"))

    assert result.status is PartResolverStatus.VERIFIED
    assert backend.fetch_calls == ["source_timeout", "source_good"]
    failures = store.source_failure_history(source_id="source_timeout")
    assert any(item.status is SourceAttemptStatus.TIMEOUT for item in failures)


def test_unknown_fact_requests_only_missing_predicate(tmp_path):
    store = _store(tmp_path)
    identity = _identity("TARGET-400")
    candidate = {"id": "candidate_target", **part_identity_to_legacy(identity)}
    source = _source("source_target", "https://manufacturer.example/target.pdf")
    backend = FakeBackend(
        candidates=[candidate],
        sources={"candidate_target": [source]},
        package_by_source={"source_target": "0805"},
    )

    result = GenericPartResolver(store=store, backend=backend).resolve(_requirement(package="0805"))

    assert result.status is PartResolverStatus.VERIFIED
    assert backend.extract_calls
    assert backend.extract_calls[-1] == ("package",)


def test_identity_conflict_is_rejected_before_source_resolution(tmp_path):
    store = _store(tmp_path)
    conflicting = _identity(
        "CONFLICT-500",
        manufacturer="Other Manufacturer",
        authority=IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE,
        binding=IdentityBindingStatus.CONFLICT,
    )
    backend = FakeBackend(candidates=[{"id": "conflicting", **part_identity_to_legacy(conflicting)}])

    result = GenericPartResolver(store=store, backend=backend).resolve(_requirement(package="0805"))

    assert result.status is PartResolverStatus.REJECTED
    assert backend.source_calls == 0
    assert backend.fetch_calls == []
    assert any(event.stage is ResolverStage.REJECTED and event.candidate_id == "conflicting" for event in result.events)



def test_legacy_cache_bridge_does_not_substitute_unrelated_durable_candidate(tmp_path):
    store = _store(tmp_path)
    cached_identity = _identity("CACHED-OTHER")
    source = _source("cached_other_source", "https://manufacturer.example/cached-other.pdf")
    document = _document(source)
    store.store_identity(cached_identity, aliases=["CACHED-OTHER"])
    store.store_evidence_source(source, identity=cached_identity)
    store.store_evidence_document(document, identity=cached_identity)
    store.store_fact_claim(_fact("cached_other", document, "package", "0805"), identity=cached_identity)

    preferred_identity = _identity("PREFERRED-EXACT")
    requirement = ComponentRequirement(
        requirement_id="req_bridge",
        component_id="R_BRIDGE",
        role="bias_resistor",
        taxonomy="passive",
        hard_constraints=(
            HardConstraint(
                constraint_id="required_package",
                field="package",
                operator=ConstraintOperator.EQ,
                expected="0805",
            ),
        ),
        preferred_candidates=(
            PreferredCandidate(
                candidate_id="preferred_exact",
                identity=preferred_identity,
                label="PREFERRED-EXACT",
            ),
        ),
    )

    result = GenericPartResolver(store=store, backend=FakeBackend()).resolve(
        requirement,
        context={"cache_only": True, "restrict_cache_to_preferred": True},
    )

    assert result.status is PartResolverStatus.BLOCKED
    assert result.verified_part is None
    assert result.reason == "cache_miss"

def test_generic_resolver_needs_no_product_specific_exception(tmp_path):
    store = _store(tmp_path)
    identity = _identity("ARBITRARY-XYZ-77", manufacturer="Unseen Hardware Maker")
    record = _record_with_fact(identity, candidate_id="arbitrary_candidate", package="0805")
    backend = FakeBackend(candidates=[record])

    result = GenericPartResolver(store=store, backend=backend).resolve(_requirement(package="0805"))

    assert result.status is PartResolverStatus.VERIFIED
    assert result.verified_part.candidate.identity.canonical_manufacturer == "Unseen Hardware Maker"


def _continuity_requirement(*, requirement_id: str, description: str, package: str) -> ComponentRequirement:
    return ComponentRequirement(
        requirement_id=requirement_id,
        component_id="U_CONTINUITY",
        role="bias_resistor",
        taxonomy="passive",
        description=description,
        hard_constraints=(
            HardConstraint(
                constraint_id=f"{requirement_id}_package",
                field="package",
                operator=ConstraintOperator.EQ,
                expected=package,
            ),
        ),
    )


def _persist_package_fact(store, identity: PartIdentity, *, candidate_id: str, package: str, alias: str = "") -> None:
    source = _source(f"source_{candidate_id}", f"https://manufacturer.example/{candidate_id}.pdf")
    document = _document(source, package)
    fact = _fact(candidate_id, document, "package", package)
    store.store_identity(identity, aliases=[alias] if alias else ())
    store.store_evidence_source(source, identity=identity)
    store.store_evidence_document(document, identity=identity)
    store.store_fact_claim(fact, identity=identity)


def test_warm_cache_component_identity_continuity_outranks_semantically_similar_cached_part(tmp_path):
    store = _store(tmp_path)
    selected = _identity("CONT-100")
    source = _source("source_continuity", "https://manufacturer.example/continuity.pdf")
    cold_backend = FakeBackend(
        candidates=[{"id": "selected_cold", **part_identity_to_legacy(selected)}],
        sources={"selected_cold": [source]},
        package_by_source={"source_continuity": "0805"},
    )
    cold_requirement = _continuity_requirement(
        requirement_id="req_continuity_old",
        description="Provide a robust board-side interface for the controller.",
        package="0805",
    )
    cold = GenericPartResolver(store=store, backend=cold_backend).resolve(cold_requirement)
    assert cold.status is PartResolverStatus.VERIFIED
    assert cold.candidate.identity is not None
    assert cold.candidate.identity.manufacturer_product_number == "CONT-100"

    # This part is deliberately a better text-cache match for the new prose and
    # is also provable. Identity continuity must still win without relying on
    # commercial-name/description textual overlap.
    decoy = _identity("DECOY-200")
    new_description = "Translate the external service header into local logic."
    _persist_package_fact(
        store, decoy, candidate_id="decoy_cached", package="0805", alias=new_description
    )

    warm_requirement = _continuity_requirement(
        requirement_id="req_continuity_new",
        description=new_description,
        package="0805",
    )
    warm_backend = FakeBackend()
    warm = GenericPartResolver(store=store, backend=warm_backend).resolve(warm_requirement)

    assert warm.status is PartResolverStatus.VERIFIED
    assert warm.candidate.identity is not None
    assert warm.candidate.identity.manufacturer_product_number == "CONT-100"
    assert warm_backend.discovery_calls == 0
    assert warm_backend.source_calls == 0
    proof_index = next(i for i, event in enumerate(warm.events) if event.stage is ResolverStage.PROOF)
    assert all(event.stage is not ResolverStage.DISCOVERY for event in warm.events[: proof_index + 1])


def test_changed_requirement_can_reject_continuity_identity_then_discover_replacement(tmp_path):
    store = _store(tmp_path)
    selected = _identity("CONT-OLD")
    _persist_package_fact(store, selected, candidate_id="old_cached", package="0805")
    store.store_component_identity_association(
        requirement_id="req_before_change",
        component_id="U_CONTINUITY",
        identity=selected,
        status="VERIFIED",
    )

    replacement = _identity("CONT-NEW")
    backend = FakeBackend(
        candidates=[_record_with_fact(replacement, candidate_id="replacement", package="0603")]
    )
    changed = _continuity_requirement(
        requirement_id="req_after_change",
        description="Use a smaller footprint for the revised board envelope.",
        package="0603",
    )
    result = GenericPartResolver(store=store, backend=backend).resolve(changed)

    assert result.status is PartResolverStatus.VERIFIED
    assert result.candidate.identity is not None
    assert result.candidate.identity.manufacturer_product_number == "CONT-NEW"
    assert backend.discovery_calls == 1
    old_fail_index = next(
        i for i, event in enumerate(result.events)
        if event.stage is ResolverStage.REJECTED
        and event.status == "proof_fail"
        and event.identity_key == selected.canonical_key
    )
    discovery_index = next(i for i, event in enumerate(result.events) if event.stage is ResolverStage.DISCOVERY)
    assert old_fail_index < discovery_index
    associated = store.find_component_identity_association(
        requirement_id=changed.requirement_id,
        component_id=changed.component_id,
    )
    assert associated is not None
    assert associated.manufacturer_product_number == "CONT-NEW"
