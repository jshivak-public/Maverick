"""Offline acceptance tests for Maverick's generic hardware knowledge pipeline.

The commercial parts in this file/reference JSON are regression fixtures only.
Production code must not know them.  The fake provider is deliberately data-driven:
there are no MPN-specific branches, so the same backend path is exercised for every
hardware class.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from hardware_knowledge.adapters import part_identity_to_legacy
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
    SourceAuthority,
)
from hardware_knowledge.part_resolver import (
    GenericPartResolver,
    PartResolverStatus,
    ResolverStage,
)
from hardware_knowledge.store import SQLiteHardwareKnowledgeStore


_CATALOG_PATH = Path(__file__).parent / "tests" / "reference_data" / "hardware_knowledge_acceptance_catalog.json"
_CATALOG = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))["fixtures"]
_BY_ROLE = {row["role"]: row for row in _CATALOG}


def _identity(row: dict) -> PartIdentity:
    mode = IdentityMode(row["identity_mode"])
    common = dict(
        mode=mode,
        manufacturer=row["manufacturer"],
        canonical_manufacturer=row["manufacturer"],
        binding_status=IdentityBindingStatus.EXACT_BOUND,
        authority=IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE,
        display_name=row["identifier"],
    )
    if mode is IdentityMode.EXACT_MPN:
        return PartIdentity(mpn=row["identifier"], **common)
    if mode is IdentityMode.ORDERING_TABLE:
        return PartIdentity(product_family=row["family"], ordering_code=row["identifier"], **common)
    raise AssertionError(f"Unsupported fixture identity mode: {mode}")


def _requirement(row: dict, *, strict_current: float | None = None) -> ComponentRequirement:
    constraints = []
    if row["class"] == "power_semiconductor":
        constraints.append(HardConstraint(
            constraint_id=f"{row['fixture_id']}_current",
            field="continuous_current_a",
            operator=ConstraintOperator.GTE,
            expected=100.0,
            unit="A",
        ))
    if strict_current is not None:
        constraints.append(HardConstraint(
            constraint_id=f"{row['fixture_id']}_strict_current",
            field="min_output_current_a",
            operator=ConstraintOperator.GTE,
            expected=strict_current,
            unit="A",
        ))
    return ComponentRequirement(
        requirement_id=f"req_{row['fixture_id']}{'_strict' if strict_current is not None else ''}",
        component_id=f"component_{row['fixture_id']}",
        role=row["role"],
        taxonomy=row["taxonomy"],
        description=f"Acceptance fixture for generic {row['class']} resolution",
        hard_constraints=tuple(constraints),
    )


class OfflineCatalogBackend:
    """Deterministic provider simulator with no product-specific control flow."""

    def __init__(self, *, forbid_external_work: bool = False):
        self.forbid_external_work = forbid_external_work
        self.calls: list[str] = []

    def _external(self, operation: str) -> None:
        self.calls.append(operation)
        if self.forbid_external_work:
            raise AssertionError(f"warm run performed unnecessary external operation: {operation}")

    @staticmethod
    def _row(requirement: ComponentRequirement) -> dict:
        return _BY_ROLE[requirement.role]

    def discover_candidates(self, requirement, context):
        self._external("discover_candidates")
        row = self._row(requirement)
        identity = _identity(row)
        return [{
            "id": f"candidate_{row['fixture_id']}",
            "component_id": requirement.component_id,
            **part_identity_to_legacy(identity),
            "resolver_discovery_authority": "MANUFACTURER_EXACT_ORDERABLE",
            "resolver_discovery_method": "offline_manufacturer_fixture",
        }]

    def anchor_identity(self, requirement, candidate, record, context):
        self._external("anchor_identity")
        return _identity(self._row(requirement))

    def discover_sources(self, requirement, candidate, record, context):
        self._external("discover_sources")
        row = self._row(requirement)
        return [EvidenceSource(
            source_id=f"source_{row['fixture_id']}",
            uri=row["official_source"],
            source_type="manufacturer_datasheet",
            authority=SourceAuthority.MANUFACTURER,
            manufacturer=row["manufacturer"],
            publisher=row["manufacturer"],
            discovery_method="offline_official_fixture",
            identity_scope="exact_or_ordering_table",
            ranking=100,
            authority_verified=True,
            trust_basis="official_manufacturer_fixture",
        )]

    def fetch_source(self, requirement, candidate, record, source, context):
        self._external("fetch_source")
        row = self._row(requirement)
        output = deepcopy(dict(record))
        payload = json.dumps({"identity": row["identifier"], "facts": row["facts"]}, sort_keys=True).encode()
        digest = hashlib.sha256(payload).hexdigest()
        document = EvidenceDocument(
            document_id=f"document_{row['fixture_id']}_{digest[:12]}",
            source_id=source.source_id,
            content_hash=digest,
            locator=source.url,
            source_url=source.url,
            media_type="application/pdf",
            source_authority=SourceAuthority.MANUFACTURER,
            manufacturer=row["manufacturer"],
            source_type=source.source_type,
            raw_storage_reference=f"fixture://{row['fixture_id']}/{digest}",
            parser_version="acceptance-fixture-v1",
        )
        output.setdefault("source_attempts", []).append({
            "attempt_id": f"attempt_{row['fixture_id']}",
            "source_id": source.source_id,
            "status": "FETCHED",
            "provider": "offline_acceptance_fixture",
            "operation": "fetch",
        })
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
        self._external("bind_evidence")
        output = deepcopy(dict(record))
        for evidence in output.get("evidence_records") or []:
            if evidence.get("source_url") == source.url:
                evidence["identity_binding"] = "exact_product"
        return output

    def extract_facts(self, requirement, candidate, record, predicates, context):
        self._external("extract_facts")
        row = self._row(requirement)
        output = deepcopy(dict(record))
        bound = [item for item in output.get("evidence_records") or [] if item.get("identity_binding") == "exact_product"]
        assert bound, "facts may only be extracted after identity binding"
        document_id = bound[-1]["evidence_document_id"]
        facts = list(output.get("fact_claims") or [])
        existing = {item.get("predicate") or item.get("fact_type") for item in facts}
        for predicate in predicates:
            spec = row["facts"].get(predicate)
            if spec is None or predicate in existing:
                continue
            facts.append(fact_claim_to_dict(FactClaim(
                fact_id=f"fact_{row['fixture_id']}_{predicate}",
                subject_id=candidate.candidate_id,
                predicate=predicate,
                value=spec["value"],
                unit=spec.get("unit", ""),
                evidence_document_id=document_id,
                source_authority=SourceAuthority.MANUFACTURER,
                extraction_method=FactMethod.DETERMINISTIC_EXTRACTION,
                confidence=1.0,
                text_anchor=f"offline acceptance fixture: {predicate}",
                version="acceptance-fixture-v1",
            )))
        output["fact_claims"] = facts
        return output


def _store(tmp_path: Path) -> SQLiteHardwareKnowledgeStore:
    return SQLiteHardwareKnowledgeStore(tmp_path / "hardware_knowledge.sqlite3", object_root=tmp_path / "objects")


def test_acceptance_products_are_absent_from_production_python():
    """Prove the exact cold-fixture products do not leak into production code."""
    backend_root = Path(__file__).parent
    production = []
    for path in backend_root.rglob("*.py"):
        if path.name.startswith("test_") or "tests" in path.parts:
            continue
        production.append(path.read_text(encoding="utf-8", errors="ignore"))
    corpus = "\n".join(production)
    for row in _CATALOG:
        assert row["identifier"] not in corpus, f"acceptance MPN leaked into production: {row['identifier']}"


@pytest.mark.parametrize("row", _CATALOG, ids=lambda row: row["fixture_id"])
def test_cold_requirement_runs_full_pipeline_and_persists(row, tmp_path):
    store = _store(tmp_path)
    backend = OfflineCatalogBackend()
    result = GenericPartResolver(store=store, backend=backend).resolve(_requirement(row))

    assert result.status is PartResolverStatus.VERIFIED
    assert result.verified_part is not None
    assert result.candidate is not None and result.candidate.identity is not None
    assert result.candidate.identity.exact_identifier == row["identifier"]
    stages = {event.stage for event in result.events}
    assert {
        ResolverStage.CACHE_LOOKUP,
        ResolverStage.DISCOVERY,
        ResolverStage.IDENTITY,
        ResolverStage.SOURCE_RESOLUTION,
        ResolverStage.EVIDENCE_FETCH,
        ResolverStage.FACT_EXTRACTION,
        ResolverStage.PROOF,
        ResolverStage.PERSIST,
        ResolverStage.VERIFIED,
    }.issubset(stages)
    assert backend.calls[:5] == [
        "discover_candidates", "anchor_identity", "discover_sources", "fetch_source", "bind_evidence"
    ]
    assert "extract_facts" in backend.calls

    identity = result.candidate.identity
    assert store.find_candidate_identities(row["identifier"])
    assert store.find_evidence_sources(identity)
    assert store.query_part_facts(identity)
    assert store.find_verified_identities(row["identifier"])


def test_cold_then_warm_all_classes_use_durable_knowledge_only(tmp_path):
    store = _store(tmp_path)
    cold_backend = OfflineCatalogBackend()
    resolver = GenericPartResolver(store=store, backend=cold_backend)
    cold = [resolver.resolve(_requirement(row)) for row in _CATALOG]
    assert all(item.status is PartResolverStatus.VERIFIED for item in cold)
    assert "fetch_source" in cold_backend.calls

    warm_backend = OfflineCatalogBackend(forbid_external_work=True)
    warm_resolver = GenericPartResolver(store=store, backend=warm_backend)
    warm = [warm_resolver.resolve(_requirement(row)) for row in _CATALOG]
    assert all(item.status is PartResolverStatus.VERIFIED for item in warm)
    assert warm_backend.calls == []
    for result in warm:
        assert any(event.stage is ResolverStage.PROOF for event in result.events)
        assert result.events[-1].stage is ResolverStage.VERIFIED
        assert result.events[-1].status == "cache_hit"


def test_cached_facts_are_reproved_and_stricter_requirement_fails_without_refetch(tmp_path):
    row = next(item for item in _CATALOG if item["class"] == "regulator")
    store = _store(tmp_path)
    cold = GenericPartResolver(store=store, backend=OfflineCatalogBackend()).resolve(_requirement(row))
    assert cold.status is PartResolverStatus.VERIFIED
    identity = cold.candidate.identity
    assert identity is not None

    strict = _requirement(row, strict_current=2.5)
    strict = ComponentRequirement(
        requirement_id=strict.requirement_id,
        component_id=strict.component_id,
        role=strict.role,
        taxonomy=strict.taxonomy,
        description=strict.description,
        hard_constraints=strict.hard_constraints,
        preferred_candidates=(PreferredCandidate("same_cached_part", identity=identity, locked=True),),
    )
    backend = OfflineCatalogBackend(forbid_external_work=True)
    result = GenericPartResolver(store=store, backend=backend).resolve(
        strict,
        context={"cache_only": True, "restrict_cache_to_preferred": True},
    )

    assert backend.calls == []
    assert result.status is PartResolverStatus.REJECTED
    assert result.reason == "cached_candidate_incompatible"
    assert result.proof is not None and result.proof.status is ProofStatus.FAIL
    assert "continuous_current_a" in result.proof.failed_fact_predicates
    assert store.query_part_facts(identity, predicates=["continuous_current_a"])[0].value == 2.0
