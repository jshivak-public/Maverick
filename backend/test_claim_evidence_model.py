from domain.evidence import (
    evidence_summary,
    normalize_claim_evidence,
    normalize_evidence_collection,
)


def test_document_claim_is_not_treated_as_verified():
    claim = normalize_claim_evidence({
        "id": "receiver_supply",
        "claim": "Receiver supply supports 5 V input",
        "source": {
            "source_type": "manufacturer_datasheet",
            "title": "Receiver datasheet",
            "document_hash": "abc123",
            "page": 3,
            "section": "Electrical characteristics",
        },
        "extraction": {"method": "model_extracted"},
    })
    assert claim["authority_state"] == "document_supported"
    assert claim["confidence"]["level"] in {"medium", "low"}
    assert claim["confidence"]["score"] <= 0.75


def test_exact_table_parse_is_deterministically_checked():
    claim = normalize_claim_evidence({
        "id": "receiver_supply",
        "claim": "Receiver supply supports 5 V input",
        "source": {
            "source_type": "manufacturer_datasheet",
            "title": "Receiver datasheet",
            "document_hash": "abc123",
            "page": 3,
        },
        "extraction": {"method": "model_extracted"},
        "verification": {
            "method": "table_parse",
            "status": "passed",
            "normalized_value": {"minimum": 4.5, "maximum": 5.5},
            "unit": "V",
        },
        "restrictions": [{"type": "hardware_revision", "value": "X"}],
        "confidence": 0.99,
    })
    assert claim["authority_state"] == "deterministically_checked"
    assert claim["confidence"]["score"] == 0.9
    assert claim["restrictions"][0]["value"] == "X"


def test_conflict_downgrades_authority_and_confidence():
    claim = normalize_claim_evidence({
        "id": "receiver_supply",
        "claim": "Receiver supply supports 5 V input",
        "source": {"source_type": "manufacturer_datasheet", "document_hash": "abc"},
        "verification": {"method": "table_parse", "status": "passed"},
        "conflicts": [{"evidence_id": "other", "description": "Revision Y lists 3.3 V only."}],
        "confidence": 1.0,
    })
    assert claim["authority_state"] == "conflicting_evidence"
    assert claim["confidence"]["score"] <= 0.25


def test_evidence_summary_keeps_authority_classes_separate():
    records = normalize_evidence_collection([
        {"id": "a", "claim": "A"},
        {"id": "b", "claim": "B", "source": {"source_type": "manufacturer_datasheet", "document_hash": "b"}},
        {"id": "c", "claim": "C", "source": {"source_type": "test_report", "document_hash": "c"}, "verification": {"method": "physical_test", "status": "passed", "test_id": "test-1"}},
    ])
    summary = evidence_summary(records)
    assert summary["counts"]["proposed"] == 1
    assert summary["counts"]["document_supported"] == 1
    assert summary["counts"]["test_verified"] == 1
    assert summary["unresolved"] == 1


def test_system_model_projects_parsed_material_facts_into_claims():
    from domain.system_model import migrate_architecture_to_system_model

    architecture = {
        "title": "Evidence demo",
        "architecture_revision": 2,
        "requirements": [],
        "components": [{"id": "receiver", "name": "Receiver", "kind": "receiver"}],
        "connections": [],
        "materials": [{
            "id": "receiver",
            "name": "Receiver",
            "documentation": {
                "manufacturer": "Example Corp",
                "mpn": "RX-5V",
                "datasheet_url": "https://example.com/rx-5v.pdf",
            },
            "evidence": {
                "document_hash": "datasheet-hash",
                "extraction_method": "deterministic_pdf+llm",
                "extracted_at": "2026-07-30T00:00:00Z",
                "supply_ranges": [{"minimum_v": 4.5, "maximum_v": 5.5}],
                "source_references": [{"document": "RX-5V datasheet", "page": 3, "section": "Electrical characteristics"}],
            },
        }],
    }
    model, _ = migrate_architecture_to_system_model(architecture)
    claim = next(item for item in model["evidence"] if "supply supports" in item["claim"])
    assert claim["authority_state"] == "deterministically_checked"
    assert claim["source"]["page"] == 3
    assert claim["verification"]["unit"] == "V"
    assert model["evidence_summary"]["counts"]["deterministically_checked"] >= 1


def test_system_model_rejects_unproven_test_verified_claim():
    from domain.system_model import validate_system_model

    result = validate_system_model({
        "project_id": "project",
        "revision": 1,
        "system_revision_id": "sysrev_1",
        "requirements": [], "functions": [], "subsystems": [], "components": [],
        "software_elements": [], "interfaces": [], "parameters": [], "relationships": [],
        "decisions": [],
        "evidence": [{
            "id": "claim_1",
            "claim": "Receiver survives vibration",
            "authority_state": "test_verified",
            "source": {"title": "Test report"},
            "verification": {"method": "physical_test", "status": "not_checked"},
        }],
        "verification_items": [],
        "system_revisions": [{"system_revision_id": "sysrev_1"}],
        "artifact_manifests": {}, "artifact_revision_history": [],
        "artifact_dependency_graph": {}, "artifact_dispositions": [],
        "change_propagation_graph": {}, "revision_history": [], "evidence_summary": {},
    })
    assert any(item["code"] == "SYSTEM_MODEL.EVIDENCE_VERIFICATION_MISSING" for item in result["issues"])
