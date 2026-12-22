"""Acceptance regressions for durable schematic part verification.

These tests are deliberately product/vendor agnostic and use deterministic offline
fixtures only.  They encode failures observed in repeated schematic realization
runs without changing production behavior to make the tests pass.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path

from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService
from electrical_design.part_state import proof_state_rank, reconcile_part_resolution_state
from hardware_knowledge.adapters import part_identity_to_legacy
from hardware_knowledge.identity import same_exact_identity
from hardware_knowledge.evidence_ingestion import evidence_document_to_dict
from hardware_knowledge.facts import fact_claim_to_dict, fact_claims_from_legacy_evidence
from hardware_knowledge.models import (
    ComponentRequirement,
    EvidenceDocument,
    EvidenceSource,
    FactClaim,
    FactMethod,
    IdentityAuthority,
    IdentityBindingStatus,
    IdentityMode,
    PartIdentity,
    PreferredCandidate,
    SourceAttemptStatus,
    SourceAuthority,
)
from hardware_knowledge.part_resolver import GenericPartResolver, PartResolverStatus, ResolverStage
from hardware_knowledge.store import SQLiteHardwareKnowledgeStore, persist_legacy_authoritative_candidate


def _store(tmp_path: Path, name: str = "knowledge") -> SQLiteHardwareKnowledgeStore:
    return SQLiteHardwareKnowledgeStore(
        tmp_path / f"{name}.sqlite3",
        object_root=tmp_path / f"{name}_objects",
    )


def _identity(code: str, *, manufacturer: str = "Northstar Components") -> PartIdentity:
    return PartIdentity(
        mode=IdentityMode.EXACT_MPN,
        manufacturer=manufacturer,
        canonical_manufacturer=manufacturer,
        mpn=code,
        display_name=f"{manufacturer} {code}",
        binding_status=IdentityBindingStatus.EXACT_BOUND,
        authority=IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE,
    )


def _source(identity: PartIdentity, suffix: str = "datasheet") -> EvidenceSource:
    url = f"https://docs.northstar.example/{identity.mpn}/{suffix}.pdf"
    return EvidenceSource(
        source_id=f"source-{identity.mpn}-{suffix}",
        uri=url,
        source_type="manufacturer_datasheet",
        authority=SourceAuthority.MANUFACTURER,
        manufacturer=identity.manufacturer,
        publisher=identity.manufacturer,
        expected_claims=("electrical_ratings", "package", "interfaces"),
        discovery_method="offline_fixture",
        identity_scope="exact_product",
        ranking=100,
        status=SourceAttemptStatus.UNTRIED,
        authority_verified=True,
        trust_basis="deterministic_offline_fixture",
    )


def _document(source: EvidenceSource, *, text: str = "offline manufacturer evidence") -> EvidenceDocument:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return EvidenceDocument(
        document_id=f"doc-{source.source_id}-{digest[:12]}",
        source_id=source.source_id,
        content_hash=digest,
        locator=source.url,
        source_url=source.url,
        source_authority=SourceAuthority.MANUFACTURER,
        manufacturer=source.manufacturer,
        source_type=source.source_type,
        retrieved_at="2026-08-28T12:00:00+00:00",
        media_type="application/pdf",
        raw_storage_reference=f"memory://{digest}",
        parser_version="acceptance-fixture-v1",
        source_attempt_id=f"attempt-{source.source_id}",
    )


def _fact(identity: PartIdentity, document: EvidenceDocument, predicate: str, value, *, unit: str = "", fact_id: str = "") -> FactClaim:
    return FactClaim(
        fact_id=fact_id or f"fact-{identity.mpn}-{predicate}",
        subject_id=identity.canonical_key,
        predicate=predicate,
        value=value,
        unit=unit,
        evidence_document_id=document.document_id,
        source_authority=SourceAuthority.MANUFACTURER,
        extraction_method=FactMethod.DETERMINISTIC_EXTRACTION,
        confidence=1.0,
        timestamp=document.retrieved_at,
        version="acceptance-fixture-v1",
    )


class _OfflineResolverBackend:
    """Deterministic backend used by cold/warm resolver acceptance tests."""

    def __init__(self, identity_by_requirement: dict[str, PartIdentity], *, explode_on_live_work: bool = False):
        self.identity_by_requirement = dict(identity_by_requirement)
        self.explode_on_live_work = explode_on_live_work
        self.discovery_calls = 0
        self.source_calls = 0
        self.fetch_calls = 0
        self.extract_calls = 0
        self.anchor_calls = 0

    def _for(self, requirement: ComponentRequirement) -> PartIdentity:
        return self.identity_by_requirement[requirement.requirement_id]

    def _live(self, kind: str) -> None:
        if self.explode_on_live_work:
            raise AssertionError(f"warm-store resolver performed unnecessary live {kind} work")

    def discover_candidates(self, requirement, context):
        self.discovery_calls += 1
        self._live("candidate discovery")
        identity = self._for(requirement)
        return [{
            "id": f"candidate-{requirement.component_id}",
            **part_identity_to_legacy(identity),
            "resolver_discovery_method": "offline_fixture",
            "resolver_discovery_authority": identity.authority.name,
            "implementation_level": "bare_ic" if requirement.taxonomy in {"microcontroller", "regulator", "sensor"} else "prebuilt_module",
        }]

    def anchor_identity(self, requirement, candidate, record, context):
        self.anchor_calls += 1
        return candidate.identity or self._for(requirement)

    def discover_sources(self, requirement, candidate, record, context):
        self.source_calls += 1
        self._live("source discovery")
        return [_source(self._for(requirement))]

    def fetch_source(self, requirement, candidate, record, source, context):
        self.fetch_calls += 1
        self._live("evidence fetch")
        identity = self._for(requirement)
        doc = _document(source, text=f"{identity.mpn} authoritative technical data")
        output = deepcopy(dict(record))
        output.setdefault("evidence_records", []).append({
            "evidence_id": doc.document_id,
            "evidence_document_id": doc.document_id,
            "source_url": doc.source_url,
            "authority": "manufacturer",
            "manufacturer": identity.manufacturer,
            "verified_domain": True,
            "document_authorship_verified": True,
            "content_hash": doc.content_hash,
            "evidence_document": evidence_document_to_dict(doc),
        })
        return output

    def bind_evidence(self, requirement, candidate, record, source, context):
        output = deepcopy(dict(record))
        for row in output.get("evidence_records") or []:
            if row.get("source_url") == source.url:
                row["identity_binding"] = "exact_product"
        return output

    def extract_facts(self, requirement, candidate, record, predicates, context):
        self.extract_calls += 1
        self._live("fact extraction")
        identity = self._for(requirement)
        output = deepcopy(dict(record))
        row = next(item for item in output.get("evidence_records") or [] if item.get("identity_binding") == "exact_product")
        payload = row["evidence_document"]
        doc = EvidenceDocument(
            document_id=payload["document_id"],
            source_id=payload["source_id"],
            content_hash=payload["content_hash"],
            locator=payload["source_url"],
            source_url=payload["source_url"],
            source_authority=payload["source_authority"],
            manufacturer=payload["manufacturer"],
            source_type=payload["source_type"],
            raw_storage_reference=payload["raw_storage_reference"],
            parser_version=payload["parser_version"],
            source_attempt_id=payload["source_attempt_id"],
            media_type=payload["mime_type"],
        )
        values = {
            "supply_voltage_min_v": (1.8, "V"),
            "supply_voltage_max_v": (5.5, "V"),
            "continuous_current_a": (2.0, "A"),
            "package": ("QFN-32", ""),
            "pin_function": ({"pin": "1", "function": "VDD"}, ""),
            "terminal_type": ("pin", ""),
            "connector_type": ("board_header", ""),
            "protocol_compatibility": ("UART", ""),
            "uart_supported": (True, ""),
            "spi_supported": (True, ""),
            "pin_count": (32, "pins"),
        }
        facts = list(output.get("fact_claims") or [])
        existing = {item.get("predicate") for item in facts if isinstance(item, dict)}
        for predicate in predicates:
            if predicate not in values or predicate in existing:
                continue
            value, unit = values[predicate]
            facts.append(fact_claim_to_dict(_fact(identity, doc, predicate, value, unit=unit)))
        output["fact_claims"] = facts
        return output


# 1. Reuse exact physical identity without commercial-name text matching.
def test_verified_identity_reused_when_new_requirement_description_does_not_match_product_name(tmp_path):
    store = _store(tmp_path)
    identity = _identity("NS-TVS-58A")
    cold_requirement = ComponentRequirement(
        requirement_id="req-protection-cold",
        component_id="protection-cold",
        role="input_transient_protection",
        taxonomy="protection_device",
        description="Clamp fast transients on the incoming power rail.",
    )
    cold_backend = _OfflineResolverBackend({cold_requirement.requirement_id: identity})
    cold = GenericPartResolver(store=store, backend=cold_backend).resolve(cold_requirement)
    assert cold.status is PartResolverStatus.VERIFIED

    warm_requirement = ComponentRequirement(
        requirement_id="req-protection-warm",
        component_id="protection-warm",
        role="input_transient_protection",
        taxonomy="protection_device",
        description="Absorb surge energy before it reaches downstream electronics.",
    )
    assert identity.mpn.casefold() not in warm_requirement.description.casefold()
    assert identity.display_name.casefold() not in warm_requirement.description.casefold()
    warm_backend = _OfflineResolverBackend({warm_requirement.requirement_id: identity}, explode_on_live_work=True)
    warm = GenericPartResolver(store=store, backend=warm_backend).resolve(warm_requirement, context={"cache_only": True})

    assert warm.status is PartResolverStatus.VERIFIED
    assert warm.verified_part is not None
    assert same_exact_identity(warm.verified_part.candidate.identity, identity)
    assert warm_backend.discovery_calls == warm_backend.source_calls == warm_backend.fetch_calls == warm_backend.extract_calls == 0


# 2. Exact manufacturer + MPN must be attempted before semantic rediscovery.
def test_preselected_exact_manufacturer_mpn_is_tried_before_semantic_rediscovery(tmp_path):
    identity = _identity("NS-SEN-104", manufacturer="Northstar Sensing")
    requirement = ComponentRequirement(
        requirement_id="req-selected-sensor",
        component_id="sensor-1",
        role="temperature_sensor",
        taxonomy="sensor",
        description="Measure local board temperature.",
        preferred_candidates=(PreferredCandidate(
            candidate_id="selected-exact",
            identity=identity,
            label="selected exact sensor",
            locked=True,
        ),),
    )

    class OrderedBackend:
        def __init__(self):
            self.calls: list[str] = []

        def discover_candidates(self, requirement, context):
            self.calls.append("semantic_rediscovery")
            return []

        def anchor_identity(self, requirement, candidate, record, context):
            self.calls.append(f"try_exact:{candidate.identity.manufacturer}:{candidate.identity.mpn}")
            return candidate.identity

        def discover_sources(self, *args, **kwargs):
            return []

        def fetch_source(self, *args, **kwargs):
            return {}

        def bind_evidence(self, *args, **kwargs):
            return {}

        def extract_facts(self, requirement, candidate, record, predicates, context):
            return deepcopy(dict(record))

    backend = OrderedBackend()
    GenericPartResolver(store=_store(tmp_path, "preferred"), backend=backend, max_targeted_recovery_rounds=1).resolve(requirement)

    assert backend.calls, "resolver performed neither exact reuse nor discovery"
    assert backend.calls[0].startswith("try_exact:"), backend.calls


# 3. Durable proof state is monotonic absent explicit invalidation.
def test_unchanged_identity_and_requirement_do_not_regress_durable_proof_state_without_invalidation():
    prior = {
        "component_id": "regulator-1",
        "manufacturer": "Northstar Power",
        "mpn": "NSR-3300Q",
        "exact_part": "NSR-3300Q",
        "proof_state": "RATINGS_VERIFIED",
        "last_durable_proof_state": "RATINGS_VERIFIED",
        "part_resolution_state": "RATINGS_VERIFIED",
        "state_architecture_revision_id": "arch:1",
    }
    sparse_retry = {
        "component_id": "regulator-1",
        "manufacturer": "Northstar Power",
        "mpn": "NSR-3300Q",
        "exact_part": "NSR-3300Q",
    }
    preserved = reconcile_part_resolution_state(
        sparse_retry,
        prior_record=prior,
        architecture_revision_id="arch:1",
        current_strategy="retry_same_proof_task",
    )
    assert preserved["proof_state"] == "RATINGS_VERIFIED"

    invalidated = reconcile_part_resolution_state(
        {**sparse_retry, "hard_constraint_pass": False},
        prior_record=prior,
        architecture_revision_id="arch:1",
        current_strategy="authoritative_recheck",
        invalidations=({
            "kind": "authoritative_hard_constraint_invalidation",
            "reason": "Authoritative supply voltage evidence contradicts the requirement.",
        },),
    )
    assert proof_state_rank(invalidated["proof_state"]) < proof_state_rank("RATINGS_VERIFIED")
    assert invalidated["resolution_invalidations"]


# 4. Repeating the same no-progress proof fingerprint becomes parked/exhausted.
def test_repeated_identical_proof_task_is_parked_instead_of_executed_forever(tmp_path):
    class NoProgressProvider:
        def __init__(self):
            self.calls: list[str] = []

        def resolve_evidence(self, candidate, *, force=False, escalation=""):
            self.calls.append(escalation)
            return deepcopy(dict(candidate))

    provider = NoProgressProvider()
    source = {
        "project_id": "generic-proof-parking",
        "components": [{
            "id": "module-1",
            "type": "External Device",
            "component_form": "external_device",
            "manufacturer": "Northstar Modules",
            "exact_part": "Control Module A1",
            "identity_lock": "user",
        }],
        "connections": [],
    }

    def service():
        return PartResolutionService(provider=provider, cache=NormalizedPartEvidenceCache(tmp_path / "parts"))

    first = service().resolve(source, allow_provider_search=False)
    second = service().resolve(source, existing_revision=first, allow_provider_search=False)
    calls_after_second = len(provider.calls)
    third = service().resolve(source, existing_revision=second, allow_provider_search=False)

    part = next(item for item in third["selected_parts"] if item["component_id"] == "module-1")
    assert provider.calls[:2] == ["", "alternate_evidence_lane"]
    assert len(provider.calls) == calls_after_second
    assert part["proof_action_history"][-1]["status"] == "skipped_duplicate"
    assert part["proof_action_history"][-1]["escalation"] == "external_wait"


# 5. Facts inherit exact-product document scope; anchors need not repeat the MPN.
def test_fact_from_exact_product_bound_manufacturer_document_inherits_product_scope_without_mpn_anchor(tmp_path):
    store = _store(tmp_path, "scope")
    identity = _identity("NSP-5A-Q")
    source = _source(identity)
    document = _document(source, text="Electrical characteristics table for the selected product")
    record = {
        "component_id": "power-switch",
        "evidence": {
            "current_ratings": [{
                "parameter": "Continuous output current",
                "value": 5.0,
                "unit": "A",
                "text_anchor": "Continuous output current, TA = 25 C: 5.0 A",
            }],
        },
    }
    claims = fact_claims_from_legacy_evidence(record, [document], subject_id=identity.canonical_key)
    claim = next(item for item in claims if item.predicate == "continuous_current_a")
    assert identity.mpn.casefold() not in claim.text_anchor.casefold()

    store.store_identity(identity)
    store.store_evidence_source(source, identity=identity)
    store.store_evidence_document(document, identity=identity)
    store.store_fact_claim(claim, identity=identity)

    assert store.query_part_facts(identity, predicates=("continuous_current_a",)) == (claim,)
    snapshot = store.legacy_snapshot_for_identity(identity)
    assert snapshot is not None
    assert snapshot["evidence_records"][0]["identity_binding"] == "exact_product"


# 6. Manufacturer family documentation + deterministic orderable variant is exact.
def test_family_documentation_plus_orderable_variant_binds_exact_physical_implementation(tmp_path):
    store = _store(tmp_path, "family")
    source_url = "https://docs.northstar.example/nx-family.pdf"
    raw = b"NX family ordering table: NX-REG-33-Q1 is the QFN 3.3 V orderable variant"
    digest = hashlib.sha256(raw).hexdigest()
    document = EvidenceDocument(
        document_id="doc-nx-family",
        source_id="source-nx-family",
        content_hash=digest,
        locator=source_url,
        source_url=source_url,
        source_authority=SourceAuthority.MANUFACTURER,
        manufacturer="Northstar Power",
        source_type="manufacturer_datasheet",
        retrieved_at="2026-08-28T12:00:00+00:00",
        media_type="application/pdf",
        raw_storage_reference=f"memory://{digest}",
        parser_version="acceptance-fixture-v1",
    )
    candidate = {
        "component_id": "regulator-family",
        "manufacturer": "Northstar Power",
        "product_family": "NX-REG Family",
        "orderable_variant": "NX-REG-33-Q1",
        "exact_part": "NX-REG-33-Q1",
        "family_relationship": {
            "proven": True,
            "manufacturer": "Northstar Power",
            "product_family": "NX-REG Family",
            "orderable_variant": "NX-REG-33-Q1",
            "evidence_id": document.document_id,
            "content_hash": document.content_hash,
        },
        "evidence_records": [{
            "evidence_id": document.document_id,
            "evidence_document_id": document.document_id,
            "source_url": source_url,
            "authority": "manufacturer",
            "verified_domain": True,
            "document_authorship_verified": True,
            "content_hash": document.content_hash,
            "identity_binding": "product_family_variant",
            "family_relationship": {
                "proven": True,
                "product_family": "NX-REG Family",
                "orderable_variant": "NX-REG-33-Q1",
            },
            "evidence_document": evidence_document_to_dict(document),
        }],
    }

    identity = persist_legacy_authoritative_candidate(store, candidate)
    assert identity is not None
    assert identity.mode is IdentityMode.FAMILY_VARIANT
    assert identity.binding_status is IdentityBindingStatus.EXACT_BOUND
    assert identity.authority >= IdentityAuthority.MANUFACTURER_FAMILY_VARIANT
    assert identity.variant_mapping["variant"] == "NX-REG-33-Q1"
    assert same_exact_identity(store.find_candidate_identities("NX-REG-33-Q1")[0], identity)


# 7. A product-class-inconsistent identifier must not be selected/promoted.
def test_product_class_inconsistent_identifier_is_not_promoted_as_exact_mpn(tmp_path):
    class WrongClassProvider:
        def normalize_identity(self, *args, **kwargs):
            return []

        def search_manufacturer_candidates(self, *args, **kwargs):
            return []

        def propose_product_candidates(self, *args, **kwargs):
            return []

        def search_candidates(self, *args, **kwargs):
            return [{
                "manufacturer": "Northstar Logic",
                "mpn": "MCU-123Q",
                "exact_part": "MCU-123Q",
                "category": "microcontroller",
                "description": "32-bit microcontroller integrated circuit",
                "implementation_level": "bare_ic",
                "source_kind": "distributor",
            }]

        def search_compatible_candidates(self, *args, **kwargs):
            return []

        def resolve_evidence(self, candidate, **kwargs):
            return deepcopy(dict(candidate))

        def resolve_rating_evidence(self, candidate, **kwargs):
            return deepcopy(dict(candidate))

        def resolve_interface_evidence(self, candidate, **kwargs):
            return deepcopy(dict(candidate))

    source = {
        "project_id": "wrong-class-generic",
        "components": [{
            "id": "connector-1",
            "type": "Connector",
            "component_form": "connector",
            "part_search_query": "board-to-board connector",
            "implementation_requirement": "board-to-board connector",
        }],
        "connections": [],
    }
    result = PartResolutionService(
        provider=WrongClassProvider(),
        cache=NormalizedPartEvidenceCache(tmp_path / "wrong_class_cache"),
    ).resolve(source)
    part = next(item for item in result["selected_parts"] if item["component_id"] == "connector-1")

    assert part["mpn"] == ""
    assert part["selected_exact_identity"] == {}
    assert part["selection_status"] == "unresolved"
    assert "implementation type bare_ic does not match required connector" in part["selection_reason"]


# 8. Physically impossible facts may be observed transiently but not become durable knowledge.
def test_physically_implausible_typed_fact_is_not_persisted_as_durable_knowledge(tmp_path):
    store = _store(tmp_path, "plausibility")
    identity = _identity("NS-CON-08")
    source = _source(identity)
    document = _document(source)
    store.store_identity(identity)
    store.store_evidence_source(source, identity=identity)
    store.store_evidence_document(document, identity=identity)

    impossible = _fact(identity, document, "pin_count", -8, unit="pins", fact_id="fact-impossible-negative-pin-count")
    try:
        store.store_fact_claim(impossible, identity=identity)
    except ValueError:
        pass

    assert store.query_part_facts(identity, predicates=("pin_count",)) == ()


# 9. Semantic duplicate claims must be idempotent even if extractor IDs differ.
def test_semantically_duplicate_fact_claims_do_not_multiply_in_hardware_knowledge_store(tmp_path):
    store = _store(tmp_path, "dedupe")
    identity = _identity("NS-SW-12")
    source = _source(identity)
    document = _document(source)
    store.store_identity(identity)
    store.store_evidence_document(document, identity=identity)

    first = _fact(identity, document, "continuous_current_a", 12.0, unit="A", fact_id="extractor-a-fact")
    duplicate = _fact(identity, document, "continuous_current_a", 12.0, unit="A", fact_id="extractor-b-fact")
    store.store_fact_claim(first, identity=identity)
    store.store_fact_claim(duplicate, identity=identity)

    claims = store.query_part_facts(identity, predicates=("continuous_current_a",))
    assert len(claims) == 1
    assert claims[0].value == first.value


# 10. Cold-store resolution does live work; warm-store proof reuses durable knowledge.
def test_cold_then_warm_store_re_evaluates_multiple_hardware_classes_without_live_evidence_work(tmp_path):
    store = _store(tmp_path, "cold_warm")
    specs = [
        ("mcu", "microcontroller", "system_controller", "NS-MCU-32Q"),
        ("regulator", "regulator", "logic_rail_regulator", "NS-REG-5A"),
        ("sensor", "sensor", "board_temperature_sensor", "NS-SEN-T1"),
        ("radio", "radio_module", "wireless_telemetry", "NS-RAD-U2"),
        ("protection", "protection_device", "input_transient_protection", "NS-TVS-58A"),
    ]
    requirements: list[ComponentRequirement] = []
    identities: dict[str, PartIdentity] = {}
    for component_id, taxonomy, role, code in specs:
        requirement = ComponentRequirement(
            requirement_id=f"req-{component_id}",
            component_id=component_id,
            role=role,
            taxonomy=taxonomy,
            description=f"Implement the {role.replace('_', ' ')} function from architecture requirements.",
        )
        requirements.append(requirement)
        identities[requirement.requirement_id] = _identity(code)

    cold_backend = _OfflineResolverBackend(identities)
    cold_results = [GenericPartResolver(store=store, backend=cold_backend).resolve(requirement) for requirement in requirements]
    assert all(result.status is PartResolverStatus.VERIFIED for result in cold_results)
    assert cold_backend.discovery_calls == len(requirements)
    assert cold_backend.fetch_calls == len(requirements)
    assert cold_backend.extract_calls >= len(requirements)
    for identity in identities.values():
        assert store.query_part_facts(identity)

    warm_backend = _OfflineResolverBackend(identities, explode_on_live_work=True)
    warm_results = [GenericPartResolver(store=store, backend=warm_backend).resolve(requirement) for requirement in requirements]
    assert all(result.status is PartResolverStatus.VERIFIED for result in warm_results)
    assert all(any(event.stage is ResolverStage.PROOF for event in result.events) for result in warm_results)
    assert warm_backend.discovery_calls == 0
    assert warm_backend.source_calls == 0
    assert warm_backend.fetch_calls == 0
    assert warm_backend.extract_calls == 0
