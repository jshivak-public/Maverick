"""Golden FPV acceptance tests over fresh architecture + official evidence snapshots.

All product data is test/reference data. Production resolution remains vendor/product
independent; the backend below is a data-driven stand-in for browser/evidence extraction.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from architecture.pattern_compiler import compile_pattern_architecture, deterministic_pattern_selection
from hardware_knowledge.adapters import part_identity_to_legacy, component_requirement_from_legacy, component_requirement_to_legacy
from hardware_knowledge.evidence_ingestion import evidence_document_to_dict
from hardware_knowledge.facts import fact_claim_to_dict
from hardware_knowledge.models import (
    ComponentRequirement, EvidenceDocument, EvidenceSource, FactClaim, FactMethod,
    IdentityAuthority, IdentityBindingStatus, IdentityMode, PartIdentity,
    ProofStatus, SourceAuthority,
)
from hardware_knowledge.part_resolver import GenericPartResolver, PartResolverStatus, ResolverStage
from hardware_knowledge.proof_contracts import ComponentProofClass, classify_component
from hardware_knowledge.store import SQLiteHardwareKnowledgeStore

PROMPT = "Design a 5-inch analog FPV drone under 800 grams with a 4S LiPo battery, four brushless motors, a 4-in-1 BLHeli_32 ESC, ExpressLRS and analog video."
DATA = json.loads((Path(__file__).parent / "tests/reference_data/fpv_golden_official_evidence.json").read_text())['fixtures']
ROWS = {r['component_id']: r for r in DATA}


def fresh_requirements():
    root = compile_pattern_architecture(PROMPT, deterministic_pattern_selection(PROMPT))
    architecture = root.get('architecture', root)
    return architecture, {r['component_id']: component_requirement_from_legacy({'id': r['component_id'], 'component_requirement': r}) for r in architecture['component_requirements']}


def identity(row):
    common = dict(manufacturer=row['manufacturer'], canonical_manufacturer=row['manufacturer'],
                  binding_status=IdentityBindingStatus.EXACT_BOUND,
                  authority=IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE,
                  display_name=row['identifier'])
    mode = IdentityMode(row['identity_mode'])
    if mode is IdentityMode.EXACT_MPN:
        return PartIdentity(mode=mode, mpn=row['identifier'], **common)
    if mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER:
        return PartIdentity(mode=mode, manufacturer_product_number=row['identifier'], **common)
    if mode is IdentityMode.ORDERING_TABLE:
        return PartIdentity(mode=mode, product_family=row['family'], ordering_code=row['identifier'], **common)
    if mode is IdentityMode.FAMILY_VARIANT:
        return PartIdentity(mode=mode, product_family=row['family'], variant_attributes=row['variant_attributes'], **common)
    raise AssertionError(mode)


class SnapshotBackend:
    def __init__(self, forbid_external=False):
        self.forbid_external = forbid_external
        self.calls = []
    def hit(self, name):
        self.calls.append(name)
        if self.forbid_external:
            raise AssertionError(f'warm FPV run performed external work: {name}')
    def discover_candidates(self, requirement, context):
        self.hit('discover_candidates'); row=ROWS[requirement.component_id]; ident=identity(row)
        return [{'id':f"candidate_{requirement.component_id}", 'component_id':requirement.component_id,
                 **part_identity_to_legacy(ident), 'resolver_discovery_authority':'MANUFACTURER_EXACT_ORDERABLE'}]
    def anchor_identity(self, requirement, candidate, record, context):
        self.hit('anchor_identity'); return identity(ROWS[requirement.component_id])
    def discover_sources(self, requirement, candidate, record, context):
        self.hit('discover_sources'); row=ROWS[requirement.component_id]
        return [EvidenceSource(source_id=f"source_{requirement.component_id}", uri=row['official_source'],
            source_type='manufacturer_datasheet_or_product_page', authority=SourceAuthority.MANUFACTURER,
            manufacturer=row['manufacturer'], publisher=row['manufacturer'], discovery_method='official_snapshot',
            identity_scope='exact_or_family_variant', ranking=100, authority_verified=True,
            trust_basis='official_manufacturer_snapshot')]
    def fetch_source(self, requirement, candidate, record, source, context):
        self.hit('fetch_source'); row=ROWS[requirement.component_id]; out=deepcopy(dict(record))
        payload=json.dumps(row,sort_keys=True).encode(); digest=hashlib.sha256(payload).hexdigest()
        doc=EvidenceDocument(document_id=f"doc_{requirement.component_id}_{digest[:12]}", source_id=source.source_id,
            content_hash=digest, locator=source.url, source_url=source.url, media_type='text/html',
            source_authority=SourceAuthority.MANUFACTURER, manufacturer=row['manufacturer'],
            source_type=source.source_type, raw_storage_reference=f"snapshot://{digest}", parser_version='fpv-golden-v1')
        out.setdefault('evidence_records',[]).append({'evidence_id':doc.document_id,'evidence_document_id':doc.document_id,
            'source_url':source.url,'authority':'manufacturer','verified_domain':True,'document_authorship_verified':True,
            'content_hash':digest,'evidence_document':evidence_document_to_dict(doc)})
        return out
    def bind_evidence(self, requirement, candidate, record, source, context):
        self.hit('bind_evidence'); out=deepcopy(dict(record))
        for e in out.get('evidence_records',[]): e['identity_binding']='exact_product' if requirement.component_id!='motor_bank' else 'product_family_variant'
        return out
    def extract_facts(self, requirement, candidate, record, predicates, context):
        self.hit('extract_facts'); row=ROWS[requirement.component_id]; out=deepcopy(dict(record)); facts=list(out.get('fact_claims') or [])
        doc=out['evidence_records'][-1]['evidence_document_id']; existing={f.get('predicate') for f in facts}
        for pred in predicates:
            spec=row['facts'].get(pred)
            if spec is None or pred in existing: continue
            facts.append(fact_claim_to_dict(FactClaim(fact_id=f"fact_{requirement.component_id}_{pred}",
                subject_id=candidate.candidate_id,predicate=pred,value=spec['value'],unit=spec.get('unit',''),
                evidence_document_id=doc,source_authority=SourceAuthority.MANUFACTURER,
                extraction_method=FactMethod.DETERMINISTIC_EXTRACTION,confidence=1.0,
                text_anchor=spec.get('derivation') or f"official snapshot {pred}",version='fpv-golden-v1')))
        out['fact_claims']=facts; return out


def store(tmp_path):
    return SQLiteHardwareKnowledgeStore(tmp_path/'fpv.sqlite3', object_root=tmp_path/'objects')


def test_fresh_fpv_architecture_classifies_generic_controller_as_mcu():
    _, reqs=fresh_requirements()
    assert classify_component(component_requirement_to_legacy(reqs['compute'])) is ComponentProofClass.MCU
    assert classify_component(component_requirement_to_legacy(reqs['voltage_reset_supervisor'])) is ComponentProofClass.IC
    assert classify_component(component_requirement_to_legacy(reqs['motor_bank'])) is ComponentProofClass.MOTOR
    assert classify_component(component_requirement_to_legacy(reqs['esc'])) is ComponentProofClass.ESC


def test_fpv_official_snapshot_regression_and_warm_cache(tmp_path):
    _, reqs=fresh_requirements(); db=store(tmp_path); cold_backend=SnapshotBackend(); resolver=GenericPartResolver(store=db,backend=cold_backend)
    results={cid:resolver.resolve(reqs[cid]) for cid in ROWS}
    assert results['compute'].status is PartResolverStatus.VERIFIED
    assert results['voltage_reset_supervisor'].status is PartResolverStatus.VERIFIED
    assert results['motor_bank'].status is PartResolverStatus.VERIFIED
    esc=results['esc']
    assert esc.status is PartResolverStatus.BLOCKED and esc.proof is not None and esc.proof.status is ProofStatus.UNKNOWN
    assert set(ROWS['esc']['expected_unknown']).issubset(set(esc.proof.missing_fact_predicates))
    assert esc.candidate and esc.candidate.identity and esc.candidate.identity.exact_identifier == '30902063'
    assert all(any(e.stage is ResolverStage.PERSIST for e in r.events) for r in results.values())

    # Verified facts/identities are warm-cache reusable; the exact ESC remains unresolved
    # because its official snapshot lacks the architecture-required 3.3 V threshold.
    warm=SnapshotBackend(forbid_external=True); warm_resolver=GenericPartResolver(store=db,backend=warm)
    for cid in ('compute','voltage_reset_supervisor','motor_bank'):
        rerun=warm_resolver.resolve(reqs[cid]); assert rerun.status is PartResolverStatus.VERIFIED
        assert rerun.events[-1].status == 'cache_hit'
    assert warm.calls == []


def test_fpv_product_identity_modes_are_preserved(tmp_path):
    _, reqs=fresh_requirements(); db=store(tmp_path); resolver=GenericPartResolver(store=db,backend=SnapshotBackend())
    expected={'compute':IdentityMode.EXACT_MPN,'voltage_reset_supervisor':IdentityMode.ORDERING_TABLE,
              'motor_bank':IdentityMode.FAMILY_VARIANT,'esc':IdentityMode.MANUFACTURER_PRODUCT_NUMBER}
    for cid,mode in expected.items():
        result=resolver.resolve(reqs[cid]); assert result.candidate and result.candidate.identity
        assert result.candidate.identity.mode is mode
        assert result.candidate.identity.binding_status is IdentityBindingStatus.EXACT_BOUND
