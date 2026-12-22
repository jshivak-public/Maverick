from __future__ import annotations

from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.part_state import derive_part_proof_state
from electrical_design.proof_work_queue import build_proof_work_queue
from electrical_design.recovery import ElectricalRealizationRecoveryContext, next_realization_work_item
from electrical_design.selection_contract import concrete_exact_identity_record


def _bound_external_part(component_id: str = "motor") -> dict:
    return {
        "component_id": component_id,
        "implementation_level": "external_device",
        "manufacturer": "Acme Motors",
        "mpn": "M2207-1750",
        "exact_part": "M2207-1750",
        # Deliberately stale/coarse labels: fact-derived routing must ignore them.
        "proof_state": "IDENTITY_SELECTED",
        "part_resolution_state": "IDENTITY_SELECTED",
        "evidence_records": [{
            "evidence_id": "acme:m2207",
            "authority": "manufacturer",
            "manufacturer": "Acme Motors",
            "source_url": "https://acme.example/m2207.pdf",
            "content_hash": "sha256:m2207",
            "identity_binding": "exact_product",
            "verified_domain": True,
            "extracted_fact_types": ["manufacturer", "product_model"],
        }],
        "evidence": {
            "evidence_records": [{
                "evidence_id": "acme:m2207",
                "authority": "manufacturer",
                "manufacturer": "Acme Motors",
                "source_url": "https://acme.example/m2207.pdf",
                "content_hash": "sha256:m2207",
                "identity_binding": "exact_product",
                "verified_domain": True,
                "extracted_fact_types": ["manufacturer", "product_model"],
            }],
        },
    }


def test_generic_esc_role_cannot_skip_exact_product_selection() -> None:
    part = {
        "component_id": "esc",
        "implementation_level": "external_device",
        "exact_part": "4-channel 4-in-1 electronic speed controller",
        "stable_identity": "4-channel",
        "implementation_requirement": {"requires_product_selection": True},
    }
    assert concrete_exact_identity_record(part) == {}
    queue = build_proof_work_queue({"id": "esc", "implementation_level": "external_device"}, part, include_downstream=False)
    assert [item["task_type"] for item in queue] == ["SELECT_EXACT_PRODUCT"]


def test_discrete_protection_role_requires_orderable_identity_before_manufacturer_proof() -> None:
    part = {
        "component_id": "input_protection__diode",
        "implementation_level": "discrete_component",
        "manufacturer": "Example Semiconductor",
        "exact_part": "reverse polarity diode",
        "manufacturer_domain_trusted": True,
    }
    assert concrete_exact_identity_record(part) == {}
    queue = build_proof_work_queue(
        {"id": "input_protection__diode", "implementation_level": "discrete_component"},
        part,
        include_downstream=False,
    )
    assert queue[0]["task_type"] == "SELECT_EXACT_PRODUCT"


def test_bound_document_routes_missing_motor_proof_to_extraction_not_manufacturer_search() -> None:
    part = _bound_external_part()
    queue = build_proof_work_queue({"id": "motor", "implementation_level": "external_device"}, part, include_downstream=False)
    tasks = [item["task_type"] for item in queue]
    assert tasks[0] == "EXTRACT_RATINGS"
    assert "VERIFY_MANUFACTURER" not in tasks
    assert derive_part_proof_state(part) == "OFFICIAL_DOCUMENT_FOUND"


def test_fetched_but_unbound_document_routes_to_bind_and_extraction_reports_bind_prerequisite() -> None:
    part = _bound_external_part("buzzer")
    for record in part["evidence_records"]:
        record.pop("identity_binding", None)
    for record in part["evidence"]["evidence_records"]:
        record.pop("identity_binding", None)
    queue = build_proof_work_queue({"id": "buzzer", "implementation_level": "external_device"}, part, include_downstream=False)
    assert queue[0]["task_type"] == "BIND_DOCUMENT_IDENTITY"

    provider = ExistingEvidenceProvider()
    result = provider.resolve_rating_evidence(part)
    assert result["proof_prerequisite_missing"] == "BIND_DOCUMENT_IDENTITY"
    assert result["proof_prerequisite_for"] == "EXTRACT_RATINGS"


def test_stale_replacement_state_with_bound_document_stays_on_evidence_dag() -> None:
    part = _bound_external_part("motor")
    part["part_resolution_state"] = "REPLACEMENT_REQUIRED"
    part["proof_state"] = "REPLACEMENT_REQUIRED"
    design = {
        "electrical_design_revision_id": "edr:v11",
        "parts_ready": False,
        "schematic_parts_ready": False,
        "part_resolution_status": "evidence_incomplete",
        "part_resolution_summary": {
            "required_component_count": 1,
            "resolved_component_count": 0,
            "required_component_ids": ["motor"],
            "resolved_component_ids": [],
            "unresolved_component_ids": [],
            "evidence_incomplete_component_ids": ["motor"],
            "schematic_evidence_incomplete_component_ids": ["motor"],
            "schematic_ready_component_ids": [],
        },
        "selected_parts": [part],
        "terminal_resolution_status": "terminals_unresolved",
        "terminal_resolution_summary": {},
        "support_synthesis_status": "support_unresolved",
        "support_synthesis_summary": {},
        "semantic_netlist_status": "netlist_partial",
        "semantic_netlist_summary": {},
        "erc_status": "pending",
        "findings": [],
    }
    context = ElectricalRealizationRecoveryContext(max_global_operations=10, max_elapsed_seconds=600)
    item = next_realization_work_item(design, context, [])
    assert item["action"] == "resolve_evidence"
    assert item["component_ids"] == ["motor"]
    assert item["proof_task_by_component"]["motor"] == "EXTRACT_RATINGS"


