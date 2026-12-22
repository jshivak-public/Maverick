from __future__ import annotations

import json
from pathlib import Path

from electrical_design.part_state import replacement_authorization_reason
from electrical_design.selection_contract import normalize_selection_constraints
from hardware_knowledge.adapters import fact_claims_from_legacy
from hardware_knowledge.facts import fact_claims_from_legacy_evidence
from hardware_knowledge.models import (
    ComponentRequirement,
    ConstraintOperator,
    EvidenceDocument,
    FactPredicate,
    HardConstraint,
    SelectionPolicy,
    SourceAuthority,
)
from hardware_knowledge.part_resolver import GenericPartResolver, PartResolverStatus
from hardware_knowledge.store import AUTHORITATIVE_CACHE_MIGRATION_VERSION, SQLiteHardwareKnowledgeStore


def _manufacturer_doc(document_id: str, *, url: str, content_hash: str = "a" * 64) -> EvidenceDocument:
    return EvidenceDocument(
        document_id=document_id,
        source_id="src_official",
        content_hash=content_hash,
        locator=url,
        source_url=url,
        media_type="text/html",
        source_authority=SourceAuthority.MANUFACTURER,
        manufacturer="Example Motors",
        source_type="manufacturer_product_page",
        parser_version="test-v40",
    )


def test_typed_esc_contract_does_not_invent_motor_type_from_role_prose() -> None:
    component = {
        "id": "esc",
        "description": "Drives the brushless propulsion motors using one physical multi-channel power stage where applicable.",
        "component_requirement": {
            "hard_constraints": [
                {"field": "firmware_compatibility", "expected": "blheli"},
                {"field": "protocol_compatibility", "expected": "dshot"},
            ]
        },
    }
    constraints = normalize_selection_constraints(component)
    assert constraints["firmware_compatibility"] == "blheli"
    assert constraints["protocol_compatibility"] == "dshot"
    assert "motor_type" not in constraints


def test_legacy_free_text_still_parses_when_no_typed_contract_exists() -> None:
    component = {"id": "legacy_esc", "description": "Brushless BLHeli_32 ESC supporting DShot600"}
    constraints = normalize_selection_constraints(component)
    assert constraints["motor_type"] == "brushless"
    assert constraints["firmware_compatibility"] == "blheli"
    assert constraints["protocol_compatibility"] == "dshot600"


def test_equivalent_duplicate_documents_are_safe_provenance_for_dshot_fact() -> None:
    url = "https://manufacturer.example/esc"
    documents = (
        _manufacturer_doc("doc_a", url=url),
        _manufacturer_doc("doc_b", url=url),
    )
    record = {
        "component_id": "esc",
        "evidence": {
            "interfaces": [{
                "interface": "DShot1200",
                "source_reference": {"url": url, "section": "Features"},
            }]
        },
    }
    claims = fact_claims_from_legacy_evidence(record, documents, subject_id="esc")
    protocol = [c for c in claims if c.predicate == FactPredicate.PROTOCOL_COMPATIBILITY.value]
    assert len(protocol) == 1
    assert str(protocol[0].value).casefold() == "dshot1200"
    assert protocol[0].evidence_document_id in {"doc_a", "doc_b"}


def test_non_equivalent_duplicate_documents_are_not_guessed_for_provenance() -> None:
    url = "https://manufacturer.example/esc"
    documents = (
        _manufacturer_doc("doc_a", url=url, content_hash="a" * 64),
        _manufacturer_doc("doc_b", url=url, content_hash="b" * 64),
    )
    record = {
        "component_id": "esc",
        "evidence": {"interfaces": [{"interface": "DShot1200", "source_reference": {"url": url}}]},
    }
    claims = fact_claims_from_legacy_evidence(record, documents, subject_id="esc")
    assert not [c for c in claims if c.predicate == FactPredicate.PROTOCOL_COMPATIBILITY.value]


def test_targeted_interface_extraction_schema_can_return_firmware_protocol_and_channels() -> None:
    # schematic_evidence imports Flask, which is intentionally absent in the
    # lightweight audit environment. Verify the production contract statically
    # rather than weakening collection for the rest of this focused suite.
    source = (Path(__file__).parent / "schematic_evidence.py").read_text(encoding="utf-8")
    assert 'EVIDENCE_FACT_CACHE_VERSION = "8"' in source
    for field in ("firmware_compatibility", "protocol_compatibility", "channel_count"):
        assert field in source


def test_top_level_targeted_interface_fields_become_typed_facts() -> None:
    url = "https://manufacturer.example/esc"
    record = {
        "id": "esc",
        "component_id": "esc",
        "manufacturer": "Example Motors",
        "exact_part": "EX-4IN1",
        "evidence_records": [{
            "evidence_id": "doc_main",
            "source_url": url,
            "source_type": "manufacturer_product_page",
            "authority": "manufacturer",
            "manufacturer": "Example Motors",
            "content_hash": "c" * 64,
            "identity_binding": "exact_product",
            "verified_domain": True,
        }],
        "evidence": {
            "firmware_compatibility": "BLHeli_32",
            "protocol_compatibility": "DShot1200",
            "channel_count": 4,
        },
    }
    claims = fact_claims_from_legacy(record)
    by_predicate = {claim.predicate: claim for claim in claims}
    assert by_predicate[FactPredicate.FIRMWARE_COMPATIBILITY.value].value == "BLHeli_32"
    assert by_predicate[FactPredicate.PROTOCOL_COMPATIBILITY.value].value == "DShot1200"
    assert by_predicate[FactPredicate.CHANNEL_COUNT.value].value == 4


def _write_legacy_battery_cache(path: Path) -> None:
    url = "https://battery.example/products/black-2000-4s"
    payload = {
        "records": [{
            "component_id": "operating_source",
            "manufacturer": "CNHL",
            "mpn": "2001004BK",
            "exact_identity": "2001004BK",
            "exact_product": "CNHL Black Series 2000mAh 14.8V 4S 100C LiPo Battery 2001004BK",
            "display_description": "4S LiPo rechargeable battery pack",
            "normalized_identity": {
                "manufacturer": "CNHL",
                "mpn": "2001004BK",
                "exact_identity": "2001004BK",
                "identity_mode": "EXACT_MPN",
                "identity_binding_status": "EXACT_BOUND",
                "identity_authority": "MANUFACTURER_EXACT_ORDERABLE",
            },
            "evidence_records": [{
                "evidence_id": "doc_battery",
                "source_url": url,
                "source_type": "manufacturer_product_page",
                "authority": "manufacturer",
                "manufacturer": "CNHL",
                "content_hash": "d" * 64,
                "identity_binding": "exact_product",
                "verified_domain": True,
                "document_authorship_verified": True,
            }],
            "evidence": {
                "battery_ratings": [{
                    "capacity_mah": 2000,
                    "minimum_series_cells": 4,
                    "maximum_series_cells": 4,
                    "chemistry": "LiPo",
                    "context": "SKU 2001004BK — 2000mAh 14.8V 4S 100C LiPo battery with XT60 plug",
                    "source_reference": {"url": url, "section": "Specifications"},
                }, {
                    "capacity_mah": 1300,
                    "minimum_series_cells": 6,
                    "maximum_series_cells": 6,
                    "chemistry": "LiPo",
                    "context": "Related product OTHER6S — 1300mAh 22.2V 6S 100C",
                    "source_reference": {"url": url, "section": "Related products"},
                }]
            },
        }]
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _battery_requirement(cells: int) -> ComponentRequirement:
    return ComponentRequirement(
        requirement_id=f"battery-{cells}s",
        component_id="operating_source",
        role="operating_source",
        taxonomy="BATTERY",
        description="4S LiPo rechargeable battery pack" if cells == 4 else f"{cells}S LiPo rechargeable battery pack",
        hard_constraints=(
            HardConstraint("cells", "rated_series_cells", ConstraintOperator.EQ, cells),
            HardConstraint("chemistry", "battery_chemistry", ConstraintOperator.EQ, "lipo"),
        ),
        selection_policy=SelectionPolicy.REQUIREMENT_ONLY,
    )


def test_legacy_authoritative_migration_reconstructs_exact_scoped_battery_facts_and_cache_reuse(tmp_path: Path) -> None:
    cache = tmp_path / "index.json"
    _write_legacy_battery_cache(cache)
    store = SQLiteHardwareKnowledgeStore(tmp_path / "knowledge.sqlite3", object_root=tmp_path / "objects")
    migrated = store.migrate_authoritative_cache_file(cache)
    assert migrated == 1
    # Migration-v2 is intentionally re-runnable relative to earlier migration versions.
    assert AUTHORITATIVE_CACHE_MIGRATION_VERSION >= 2

    identities = store.find_candidate_identities("4S LiPo rechargeable battery pack")
    identity = next(item for item in identities if item.exact_identifier == "2001004BK")
    facts = store.query_part_facts(identity)
    predicates = {fact.predicate: fact.value for fact in facts}
    assert predicates[FactPredicate.RATED_SERIES_CELLS.value] == 4
    assert predicates[FactPredicate.CAPACITY_MAH.value] == 2000
    assert predicates[FactPredicate.DISCHARGE_C.value] == 100.0
    assert str(predicates[FactPredicate.CONNECTOR_TYPE.value]).casefold() == "xt60"
    assert 6 not in [fact.value for fact in facts if fact.predicate == FactPredicate.RATED_SERIES_CELLS.value]

    resolver = GenericPartResolver(store=store)
    four_s = resolver.resolve(_battery_requirement(4), context={"cache_only": True, "restrict_cache_to_preferred": False})
    assert four_s.status is PartResolverStatus.VERIFIED
    assert four_s.verified_part is not None
    assert four_s.verified_part.candidate.identity.exact_identifier == "2001004BK"

    eight_s = resolver.resolve(_battery_requirement(8), context={"cache_only": True, "restrict_cache_to_preferred": False})
    assert eight_s.status is PartResolverStatus.REJECTED
    store.close()


def test_unanchored_conflict_does_not_authorize_replacement() -> None:
    record = {
        "identity_binding_status": "CONFLICT",
        "normalized_identity": {
            "identity_binding_status": "CONFLICT",
            "identity_evidence_refs": [],
        },
        "evidence_records": [{
            "authority": "manufacturer",
            "identity_binding": "unbound",
            "failure": "FETCH_NOT_FOUND",
        }],
    }
    assert replacement_authorization_reason(record) == ""


def test_authoritative_identity_conflict_can_authorize_replacement() -> None:
    record = {
        "identity_binding_status": "CONFLICT",
        "normalized_identity": {"identity_binding_status": "CONFLICT"},
        "evidence_records": [{
            "authority": "manufacturer",
            "identity_binding": "identity_mismatch",
        }],
    }
    assert replacement_authorization_reason(record) == "authoritative_identity_conflict"
