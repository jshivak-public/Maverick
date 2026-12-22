from __future__ import annotations

from pathlib import Path
import hashlib
import shutil

from electrical_design.authoritative_evidence_cache import AuthoritativeEvidenceCache
from electrical_design.implementation_proof import evaluate_component_proof
from hardware_knowledge.adapters import evidence_document_to_legacy, part_identity_to_legacy
from hardware_knowledge.evidence_ingestion import (
    EvidenceDocumentStore,
    binding_from_match,
    evidence_identity_binding_to_dict,
)
from hardware_knowledge.facts import fact_claim_to_dict
from hardware_knowledge.models import (
    EvidenceSource,
    FactClaim,
    FactMethod,
    IdentityAuthority,
    IdentityBindingStatus,
    IdentityMode,
    PartIdentity,
    SourceAttempt,
    SourceAttemptStatus,
    SourceAuthority,
)
from hardware_knowledge.sources import EvidenceSourceType, SourceDiscoveryMethod, source_id_for_url
from hardware_knowledge.store import DEFAULT_KNOWLEDGE_ROOT, SQLiteHardwareKnowledgeStore


def identity() -> PartIdentity:
    return PartIdentity(
        mode=IdentityMode.MANUFACTURER_PRODUCT_NUMBER,
        manufacturer="Acme Motion",
        canonical_manufacturer="Acme Motion",
        manufacturer_product_number="30902063",
        aliases=("ESC-30A",),
        binding_status=IdentityBindingStatus.EXACT_BOUND,
        authority=IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE,
    )


def source() -> EvidenceSource:
    url = "https://docs.acme.example/products/30902063.pdf"
    return EvidenceSource(
        source_id=source_id_for_url(url),
        uri=url,
        source_type=EvidenceSourceType.MANUFACTURER_DATASHEET.value,
        authority=SourceAuthority.MANUFACTURER,
        manufacturer="Acme Motion",
        publisher="Acme Motion",
        expected_claims=("identity", "continuous_current_a"),
        discovery_method=SourceDiscoveryMethod.MANUFACTURER_SITE.value,
        identity_scope="exact_product",
        ranking=900,
        authority_verified=True,
        trust_basis="verified_manufacturer_domain",
    )


def populated_store(tmp_path: Path):
    root = tmp_path / ".maverick_knowledge"
    store = SQLiteHardwareKnowledgeStore(root / "knowledge.sqlite3", object_root=root / "objects")
    part = identity()
    src = source()
    store.store_identity(part, aliases=("30902063", "Thirty Amp ESC"))
    store.store_evidence_source(src, identity=part)
    raw = b"manufacturer datasheet: continuous current 30 A"
    digest = hashlib.sha256(raw).hexdigest()
    from hardware_knowledge.models import EvidenceDocument
    document = EvidenceDocument(
        document_id="document-30902063-r1",
        source_id=src.source_id,
        content_hash=digest,
        locator=src.url,
        source_url=src.url,
        source_authority=SourceAuthority.MANUFACTURER,
        manufacturer="Acme Motion",
        source_type=src.source_type,
        retrieved_at="2026-08-27T12:00:00+00:00",
        media_type="application/pdf",
        raw_storage_reference=f"maverick-evidence://sha256/{digest}",
        parser_version="test-parser:1",
        source_attempt_id="fetch-1",
    )
    store.store_evidence_document(document, identity=part, raw_content=raw)
    fact = FactClaim(
        fact_id="fact-current-30a",
        subject_id=part.canonical_key,
        predicate="continuous_current_a",
        value=30.0,
        unit="A",
        evidence_document_id=document.document_id,
        source_authority=SourceAuthority.MANUFACTURER,
        extraction_method=FactMethod.DETERMINISTIC_EXTRACTION,
        confidence=1.0,
        timestamp=document.retrieved_at,
        version="test-parser:1",
    )
    store.store_fact_claim(fact, identity=part)
    return store, part, src, document, fact, raw


def test_default_durable_root_is_not_disposable_cache() -> None:
    assert ".maverick_knowledge" in DEFAULT_KNOWLEDGE_ROOT.parts
    assert ".maverick_cache" not in DEFAULT_KNOWLEDGE_ROOT.parts


def test_cold_store_is_empty(tmp_path: Path) -> None:
    store = SQLiteHardwareKnowledgeStore(tmp_path / "knowledge.sqlite3", object_root=tmp_path / "objects")
    assert store.find_candidate_identities() == ()
    assert store.find_verified_identities() == ()
    assert store.load_fact_claims() == ()
    store.close()


def test_write_part_evidence_facts_restart_and_alias_lookup(tmp_path: Path) -> None:
    store, part, src, document, fact, raw = populated_store(tmp_path)
    store.store_verified_part_snapshot(
        {"requirement_id": "build-a", "identity": part_identity_to_legacy(part), "result": "PASS"},
        identity=part,
        requirement_id="build-a",
    )
    store.close()

    root = tmp_path / ".maverick_knowledge"
    restarted = SQLiteHardwareKnowledgeStore(root / "knowledge.sqlite3", object_root=root / "objects")
    assert restarted.find_candidate_identities("Thirty Amp ESC")[0].canonical_key == part.canonical_key
    assert restarted.find_verified_identities("30902063")[0].canonical_key == part.canonical_key
    assert restarted.find_evidence_sources(part)[0].url == src.url
    assert restarted.load_evidence_document(document.document_id) == document
    assert restarted.read_evidence_bytes(document.document_id) == raw
    loaded = restarted.query_part_facts(part, predicates=("continuous_current_a",))
    assert loaded == (fact,)
    restarted.close()


def test_source_failure_history_is_durable_and_source_scoped(tmp_path: Path) -> None:
    store, part, src, *_ = populated_store(tmp_path)
    timeout = SourceAttempt(
        attempt_id="attempt-timeout",
        source_id=src.source_id,
        status=SourceAttemptStatus.TIMEOUT,
        provider="static_http",
        operation="fetch",
        error_type="TimeoutError",
        error_message="source timed out",
    )
    store.store_source_attempt(timeout)
    store.close()

    root = tmp_path / ".maverick_knowledge"
    restarted = SQLiteHardwareKnowledgeStore(root / "knowledge.sqlite3", object_root=root / "objects")
    history = restarted.source_failure_history(identity=part)
    assert len(history) == 1
    assert history[0].attempt_id == "attempt-timeout"
    assert history[0].status is SourceAttemptStatus.TIMEOUT
    restarted.close()


def test_same_stored_facts_are_re_evaluated_for_different_requirements(tmp_path: Path) -> None:
    store, part, _src, document, fact, _raw = populated_store(tmp_path)
    snapshot = store.legacy_snapshot_for_identity(part)
    assert snapshot is not None

    base = {
        **snapshot,
        "component_id": "esc",
        "component_class": "ESC",
        "evidence_identity_bindings": [
            {"document_id": document.document_id, "status": "COMPATIBLE"}
        ],
        "fact_claims": [fact_claim_to_dict(fact)],
    }
    easy = {
        **base,
        "component_requirement": {
            "requirement_id": "esc-easy",
            "component_id": "esc",
            "role": "motor_controller",
            "taxonomy": "ESC",
            "hard_constraints": [
                {"constraint_id": "current", "field": "continuous_current_a", "operator": "GTE", "expected": 20, "unit": "A"}
            ],
        },
    }
    demanding = {
        **base,
        "component_requirement": {
            "requirement_id": "esc-demanding",
            "component_id": "esc",
            "role": "motor_controller",
            "taxonomy": "ESC",
            "hard_constraints": [
                {"constraint_id": "current", "field": "continuous_current_a", "operator": "GTE", "expected": 40, "unit": "A"}
            ],
        },
    }

    assert evaluate_component_proof(easy)["check_statuses"]["constraint:current"] == "PASS"
    assert evaluate_component_proof(demanding)["check_statuses"]["constraint:current"] == "FAIL"
    # No build-specific verdict was needed to reuse the 30 A manufacturer fact.
    assert store.query_part_facts(part, predicates=("continuous_current_a",)) == (fact,)
    store.close()


def test_disposable_cache_and_workspace_delete_do_not_touch_durable_knowledge(tmp_path: Path) -> None:
    store, part, _src, document, fact, raw = populated_store(tmp_path)
    store.close()

    disposable_cache = tmp_path / ".maverick_cache"
    workspace = tmp_path / "workspace" / "design-123"
    disposable_cache.mkdir()
    workspace.mkdir(parents=True)
    (disposable_cache / "http.json").write_text("throwaway", encoding="utf-8")
    (workspace / "state.json").write_text("throwaway", encoding="utf-8")
    shutil.rmtree(disposable_cache)
    shutil.rmtree(tmp_path / "workspace")

    root = tmp_path / ".maverick_knowledge"
    restarted = SQLiteHardwareKnowledgeStore(root / "knowledge.sqlite3", object_root=root / "objects")
    assert restarted.query_part_facts(part) == (fact,)
    assert restarted.read_evidence_bytes(document.document_id) == raw
    restarted.close()


def test_authoritative_cache_migrates_without_turning_snapshot_into_universal_truth(tmp_path: Path) -> None:
    legacy_objects = EvidenceDocumentStore(tmp_path / ".maverick_cache" / "evidence_documents")
    part = identity()
    src = source()
    document = legacy_objects.ingest(
        src,
        b"legacy promoted content; continuous current 30 A",
        source_attempt_id="legacy-fetch",
        mime_type="application/pdf",
        parser_version="legacy-parser:1",
    )
    binding = binding_from_match(
        document,
        src,
        part,
        {"accepted": True, "binding": "exact_product", "matched_identity": "30902063"},
    )
    record = evidence_document_to_legacy(
        document,
        base={
            "evidence_id": "legacy-evidence",
            "source_type": src.source_type,
            "authority": "manufacturer",
            "manufacturer": "Acme Motion",
            "product_code": "30902063",
            "exact_product": "30902063",
            "identity_binding": "exact_product",
            "verified_domain": True,
            "document_authorship_verified": True,
        },
    )
    record["evidence_binding"] = evidence_identity_binding_to_dict(binding)
    current_fact = FactClaim(
        fact_id="legacy-current",
        subject_id=part.canonical_key,
        predicate="continuous_current_a",
        value=30.0,
        unit="A",
        evidence_document_id=document.document_id,
        source_authority=SourceAuthority.MANUFACTURER,
        extraction_method=FactMethod.IMPORTED,
    )
    candidate = {
        **part_identity_to_legacy(part),
        "manufacturer": "Acme Motion",
        "product_code": "30902063",
        "exact_part": "30902063",
        "evidence_records": [record],
        "evidence": {"evidence_records": [record], "fact_claims": [fact_claim_to_dict(current_fact)]},
        "fact_claims": [fact_claim_to_dict(current_fact)],
    }

    cache_path = tmp_path / ".maverick_cache" / "authoritative_evidence" / "index.json"
    cache = AuthoritativeEvidenceCache(cache_path)
    assert cache.remember_verified(candidate) is not None

    root = tmp_path / ".maverick_knowledge"
    durable = SQLiteHardwareKnowledgeStore(root / "knowledge.sqlite3", object_root=root / "objects")
    # Constructing the compatibility cache with a durable store automatically
    # migrates existing locally learned records.
    AuthoritativeEvidenceCache(cache_path, knowledge_store=durable)
    assert durable.query_part_facts(part, predicates=("continuous_current_a",))[0].value == 30.0
    assert durable.read_evidence_bytes(document.document_id) == legacy_objects.read_raw(document)

    # The cache and original legacy object store can disappear. Durable lookup
    # still reconstructs the evidence/facts needed for a new build; it does not
    # reuse the old build's PASS as a universal proof result.
    shutil.rmtree(tmp_path / ".maverick_cache")
    cache_after_clear = AuthoritativeEvidenceCache(cache_path, knowledge_store=durable)
    restored = cache_after_clear.lookup_exact(candidate)
    assert restored is not None
    assert restored["hardware_knowledge_store"]["durable"] is True
    assert restored["evidence"]["fact_claims"][0]["predicate"] == "continuous_current_a"
    applied = cache_after_clear.apply_to_candidate(candidate, restored)
    assert applied["manufacturer_product_number"] == "30902063"
    assert not applied["documentation"].get("mpn")
    assert "result" not in restored
    durable.close()


def test_proof_snapshots_are_contextual_history_not_fact_replacement(tmp_path: Path) -> None:
    store, part, *_ = populated_store(tmp_path)
    first = store.store_proof_snapshot(part, {"status": "PASS", "requirement": "current>=20"}, requirement_id="build-a", status="PASS")
    second = store.store_proof_snapshot(part, {"status": "FAIL", "requirement": "current>=40"}, requirement_id="build-b", status="FAIL")
    assert first != second
    assert len(store.query_part_facts(part)) == 1
    store.close()


def test_component_identity_association_survives_restart_and_requirement_rewording(tmp_path: Path) -> None:
    root = tmp_path / ".maverick_knowledge"
    store = SQLiteHardwareKnowledgeStore(root / "knowledge.sqlite3", object_root=root / "objects")
    selected = PartIdentity(
        mode=IdentityMode.MANUFACTURER_PRODUCT_NUMBER,
        manufacturer="Northstar Components",
        canonical_manufacturer="Northstar Components",
        manufacturer_product_number="NC-1234",
        binding_status=IdentityBindingStatus.EXACT_BOUND,
        authority=IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE,
    )
    store.store_component_identity_association(
        requirement_id="req-before-rewording",
        component_id="component-stable-42",
        identity=selected,
        status="VERIFIED",
    )
    store.close()

    restarted = SQLiteHardwareKnowledgeStore(root / "knowledge.sqlite3", object_root=root / "objects")
    restored = restarted.find_component_identity_association(
        requirement_id="req-after-rewording",
        component_id="component-stable-42",
    )
    assert restored is not None
    assert restored.manufacturer == "Northstar Components"
    assert restored.manufacturer_product_number == "NC-1234"
    restarted.close()
