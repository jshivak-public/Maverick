from __future__ import annotations

from electrical_design.part_state import replacement_authorization_reason
from electrical_design.proof_work_queue import (
    EXTRACT_RATINGS,
    FETCH_DOCUMENT,
    SELECT_COMPATIBLE_REPLACEMENT,
    build_proof_work_queue,
    external_evidence_wait_eligible,
)
from electrical_design.recovery import ElectricalRealizationRecoveryContext, guard_network_proof_dispatch
from electrical_design.realization import derive_part_resolution_status
from hardware_knowledge.identity import merge_part_identities
from hardware_knowledge.models import (
    IdentityAuthority,
    IdentityBindingStatus,
    IdentityMode,
    PartIdentity,
)


def _part(*, status: str = "UNKNOWN", missing: list[str] | None = None) -> dict:
    return {
        "component_id": "esc_1",
        "manufacturer": "Example Controls",
        "manufacturer_product_number": "30902063",
        "product_code": "30902063",
        "exact_part": "30902063",
        "identity_mode": "MANUFACTURER_PRODUCT_NUMBER",
        "identity_binding_status": "EXACT_BOUND",
        "identity_authority": "MANUFACTURER_EXACT_ORDERABLE",
        "selected_exact_identity": {
            "manufacturer": "Example Controls",
            "product_code": "30902063",
            "exact_part": "30902063",
            "identity_mode": "MANUFACTURER_PRODUCT_NUMBER",
        },
        "implementation_level": "external_device",
        "maverick_replaceable_identity": True,
        "implementation_proof": {
            "status": status,
            "complete": status == "PASS",
            "missing_fact_predicates": list(missing or []),
            "authoritative_fact_count": 0,
            "check_statuses": {},
        },
    }


def _history(action: str, component_id: str, task: str, count: int = 2) -> list[dict]:
    return [
        {
            "action": action,
            "target_component_ids": [component_id],
            "proof_task_by_component": {component_id: task},
            "progress": {"measurable_progress": False},
        }
        for _ in range(count)
    ]


def _guard(part: dict, *, task: str, action: str = "resolve_evidence") -> dict:
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=600.0)
    context.action_history = _history(action, part["component_id"], task)
    return guard_network_proof_dispatch(
        {"selected_parts": [part]},
        context,
        {
            "action": action,
            "stage": "PART_EVIDENCE" if action == "resolve_evidence" else "PART_SELECTION",
            "component_ids": [part["component_id"]],
            "proof_task_by_component": {part["component_id"]: task},
        },
        max_same_task_executions=2,
    )


def test_source_timeout_does_not_trigger_replacement_and_untried_source_survives() -> None:
    part = _part(missing=["peak_current_a"])
    part["official_source_candidates"] = [
        {
            "source_url": "https://example.invalid/a.pdf",
            "authority": "MANUFACTURER",
            "source_type": "manufacturer_datasheet",
            "source_status": "TIMEOUT",
            "domain_trusted": True,
        },
        {
            "source_url": "https://example.invalid/b.pdf",
            "authority": "MANUFACTURER",
            "source_type": "manufacturer_datasheet",
            "source_status": "UNTRIED",
            "domain_trusted": True,
        },
    ]

    guarded = _guard(part, task=FETCH_DOCUMENT)

    assert guarded["action"] == "resolve_evidence"
    assert guarded["proof_task_by_component"]["esc_1"] == FETCH_DOCUMENT
    assert guarded.get("dispatch_guard_bypass_reason") == "untried_authoritative_source"
    assert SELECT_COMPATIBLE_REPLACEMENT not in guarded["proof_task_by_component"].values()
    assert external_evidence_wait_eligible(part, exhausted=True) is False


def test_missing_rating_is_unknown_and_does_not_authorize_replacement() -> None:
    part = _part(missing=["peak_current_a"])
    part["proof_task_failed"] = "extractor_returned_nothing"

    guarded = _guard(part, task=EXTRACT_RATINGS)

    assert replacement_authorization_reason(part) == ""
    assert SELECT_COMPATIBLE_REPLACEMENT not in guarded.get("proof_task_by_component", {}).values()


def test_authoritative_insufficient_current_does_trigger_replacement() -> None:
    part = _part(status="FAIL")
    part["implementation_proof"].update(
        {
            "authoritative_fact_count": 2,
            "check_statuses": {"constraint:continuous_current_a": "FAIL"},
        }
    )

    guarded = _guard(part, task=EXTRACT_RATINGS)

    assert replacement_authorization_reason(part) == "authoritative_hard_constraint_fail"
    assert guarded["action"] == "resolve_primary_parts"
    assert guarded["proof_task_by_component"]["esc_1"] == SELECT_COMPATIBLE_REPLACEMENT


def test_lower_authority_conflicting_manufacturer_cannot_mutate_selected_identity() -> None:
    selected = PartIdentity(
        mode=IdentityMode.MANUFACTURER_PRODUCT_NUMBER,
        manufacturer="Example Controls",
        canonical_manufacturer="Example Controls",
        manufacturer_product_number="30902063",
        binding_status=IdentityBindingStatus.EXACT_BOUND,
        authority=IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE,
        identity_evidence_refs=("doc_manufacturer",),
    )
    conflicting = PartIdentity(
        mode=IdentityMode.MANUFACTURER_PRODUCT_NUMBER,
        manufacturer="Other Controls",
        canonical_manufacturer="Other Controls",
        manufacturer_product_number="30902063",
        binding_status=IdentityBindingStatus.UNANCHORED,
        authority=IdentityAuthority.GENERAL_WEB_RESULT,
    )

    merged = merge_part_identities(selected, conflicting)

    assert merged.identity.manufacturer == "Example Controls"
    assert merged.identity.manufacturer_product_number == "30902063"
    assert merged.accepted_incoming is False
    assert merged.conflict is True


def test_proof_queue_requests_only_the_unresolved_fact() -> None:
    part = _part(missing=["peak_current_a"])
    part.update(
        {
            "manufacturer_domain_trusted": True,
            "datasheet_url": "https://example.invalid/esc.pdf",
            "evidence": {"document_hash": "abc123"},
            "evidence_records": [
                {
                    "source_url": "https://example.invalid/esc.pdf",
                    "authority": "manufacturer",
                    "identity_binding": "exact_product",
                    "content_hash": "abc123",
                    "evidence_document_id": "doc_esc",
                    "document_authorship_verified": True,
                }
            ],
        }
    )
    component = {
        "id": "esc_1",
        "type": "electronic_speed_controller",
        "component_class": "ESC",
        "quantity": 1,
    }

    queue = build_proof_work_queue(component, part, include_downstream=False)

    assert queue and queue[0]["task_type"] == EXTRACT_RATINGS
    assert queue[0].get("requested_fact_predicates") == ["peak_current_a"]
    assert queue[0].get("requires_discovery") is False
    assert queue[0].get("reuse_existing_evidence") is True


def test_reference_locked_identity_cannot_loop_into_replacement() -> None:
    part = _part(status="FAIL")
    part["reference_locked_identity"] = True
    part["source_kind"] = "reference_design"
    part["implementation_proof"].update(
        {
            "authoritative_fact_count": 2,
            "check_statuses": {"constraint:continuous_current_a": "FAIL"},
        }
    )

    guarded = _guard(part, task=EXTRACT_RATINGS)

    assert replacement_authorization_reason(part) == ""
    assert SELECT_COMPATIBLE_REPLACEMENT not in guarded.get("proof_task_by_component", {}).values()
    assert guarded["action"] != "resolve_primary_parts"


def test_waiting_external_evidence_is_suppressed_while_authoritative_source_is_untried() -> None:
    part = _part(missing=["peak_current_a"])
    part["resolution_wait_state"] = "waiting_for_external_evidence"
    part["official_source_candidates"] = [
        {
            "source_url": "https://example.invalid/alternate.pdf",
            "authority": "MANUFACTURER",
            "source_type": "manufacturer_datasheet",
            "source_status": "UNTRIED",
            "domain_trusted": True,
        }
    ]
    roles = [
        {
            "component_id": "esc_1",
            "implementation_class": "external_device",
            "included_in_electrical_realization": True,
        }
    ]

    _, _, summary = derive_part_resolution_status([part], roles)

    assert external_evidence_wait_eligible(part, exhausted=True) is False
    assert "esc_1" not in summary["waiting_for_external_evidence_component_ids"]
