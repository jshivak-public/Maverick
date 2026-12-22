from __future__ import annotations

from electrical_design.models import PartProofState
from electrical_design.part_state import reconcile_part_resolution_state
from electrical_design.realization import derive_part_resolution_status
from electrical_design.recovery import next_realization_work_item


def test_terminal_wait_precedes_replacement_required_in_derived_summary() -> None:
    selected = [{
        "component_id": "esc",
        "implementation_level": "external_device",
        "manufacturer": "SpeedyBee",
        "exact_part": "SpeedyBee 45A 4-in-1 ESC",
        "part_resolution_state": "REPLACEMENT_REQUIRED",
        "resolution_wait_state": "waiting_for_external_evidence",
        "proof_terminal_escalation": "waiting_for_external_evidence",
        "current_strategy": "compatible_replacement",
        "maverick_replaceable_identity": True,
    }]
    roles = [{
        "component_id": "esc",
        "implementation_class": "external_device",
        "included_in_electrical_realization": True,
    }]

    _status, _ready, summary = derive_part_resolution_status(selected, roles)

    assert summary["waiting_for_external_evidence_component_ids"] == ["esc"]
    assert "esc" in summary["evidence_incomplete_component_ids"]


def test_reconcile_terminal_wait_precedes_replacement_required_lifecycle_state() -> None:
    part = {
        "component_id": "esc",
        "implementation_level": "external_device",
        "manufacturer": "SpeedyBee",
        "exact_part": "SpeedyBee 45A 4-in-1 ESC",
        "part_resolution_state": "REPLACEMENT_REQUIRED",
        "resolution_wait_state": "waiting_for_external_evidence",
        "current_strategy": "compatible_replacement",
    }

    reconciled = reconcile_part_resolution_state(
        part,
        prior_record=part,
        architecture_revision_id="arch:1",
        wait_state="waiting_for_external_evidence",
        current_strategy="compatible_replacement",
    )

    assert reconciled["part_resolution_state"] == PartProofState.WAITING_FOR_EXTERNAL_EVIDENCE.value
    assert reconciled["resolution_wait_state"] == "waiting_for_external_evidence"


def test_scheduler_excludes_durable_wait_even_when_summary_is_stale() -> None:
    revision = {
        "electrical_design_revision_id": "ed:1",
        "implementation_roles": [
            {
                "component_id": "esc",
                "implementation_class": "external_device",
                "included_in_electrical_realization": True,
            },
            {
                "component_id": "diode",
                "implementation_class": "discrete_component",
                "included_in_electrical_realization": True,
            },
        ],
        "selected_parts": [
            {
                "component_id": "esc",
                "implementation_level": "external_device",
                "manufacturer": "SpeedyBee",
                "exact_part": "SpeedyBee 45A 4-in-1 ESC",
                "part_resolution_state": "REPLACEMENT_REQUIRED",
                "resolution_wait_state": "waiting_for_external_evidence",
                "proof_terminal_escalation": "waiting_for_external_evidence",
                "current_strategy": "compatible_replacement",
                "maverick_replaceable_identity": True,
            },
            {
                "component_id": "diode",
                "implementation_level": "discrete_component",
            },
        ],
        # Deliberately stale: the direct SelectedPart wait must still be honored.
        "part_resolution_summary": {
            "required_component_ids": ["esc", "diode"],
            "unresolved_component_ids": ["diode"],
            "schematic_evidence_incomplete_component_ids": ["esc", "diode"],
            "waiting_for_external_evidence_component_ids": [],
            "waiting_for_user_decision_component_ids": [],
        },
    }

    item = next_realization_work_item(revision)

    assert item["action"] == "resolve_primary_parts"
    assert item["component_ids"] == ["diode"]
    assert "esc" not in item.get("component_ids", [])
    assert item.get("proof_task_by_component", {}).get("diode") == "SELECT_EXACT_PRODUCT"
