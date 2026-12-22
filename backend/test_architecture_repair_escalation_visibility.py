from copy import deepcopy

from architecture.llm_patch import apply_repair_patch
from architecture.repair_guard import (
    next_repair_tier_after_rejection,
    route_repair_strategy,
)
from architecture.service import (
    architecture_zero_blocker_failure_result,
    infer_unambiguous_mechanical_load_edges,
    validate_role_paths,
)


def _fpv_mechanical_architecture():
    return {
        "title": "5-inch FPV quadcopter",
        "components": [
            {
                "id": "motor_bank",
                "label": "4x 2207 brushless motor bank",
                "type": "Driver",
                "canonical_role": "driver",
                "quantity": 4,
                "typed_interfaces": [],
                "interfaces": [],
            },
            {
                "id": "propeller_set",
                "label": "5-inch tri-blade propeller set",
                "type": "Mechanical Load",
                "canonical_role": "mechanical_load",
                "quantity": 4,
                "typed_interfaces": [],
                "interfaces": [],
            },
        ],
        "connections": [],
        "materials": [],
        "workflow_steps": [
            {
                "id": "install_propulsion",
                "component_ids": ["motor_bank", "propeller_set"],
            }
        ],
    }


def test_deterministic_closure_connects_driver_typed_physical_motor_bank_to_propellers():
    architecture = infer_unambiguous_mechanical_load_edges(
        deepcopy(_fpv_mechanical_architecture())
    )
    edge = next(
        item
        for item in architecture["connections"]
        if item.get("wire_kind") == "mechanical"
    )
    assert edge["from"] == "motor_bank"
    assert edge["to"] == "propeller_set"
    assert edge["aggregate_member_count"] == 4
    assert edge["aggregate_load_quantity"] == 4
    assert edge["compatibility_status"] == "unverified"


def test_missing_propeller_path_is_a_typed_routable_finding():
    issues = validate_role_paths(_fpv_mechanical_architecture())
    issue = next(
        item
        for item in issues
        if isinstance(item, dict) and item.get("code") == "MECHANICAL.PATH_MISSING"
    )
    assert issue["subject_id"] == "propeller_set"
    assert issue["repairability"] == "deterministic"
    assert issue["evidence"][0]["candidate_actuator_ids"] == ["motor_bank"]
    assert route_repair_strategy(issue) == "deterministic"


def test_bounded_patch_can_add_only_an_existing_actuator_load_relation():
    result = {"mode": "architecture", "architecture": _fpv_mechanical_architecture()}
    patched = apply_repair_patch(
        result,
        {
            "operations": [
                {
                    "op": "add_mechanical_connection",
                    "from_component_id": "motor_bank",
                    "to_component_id": "propeller_set",
                    "rule_id": "MECHANICAL.PATH_MISSING",
                    "confidence": 0.93,
                    "evidence": ["existing motor and propeller identities", "matching quantity"],
                    "changed_buildability": True,
                }
            ]
        },
    )
    architecture = patched["architecture"]
    mechanical = [
        item for item in architecture["connections"]
        if item.get("wire_kind") == "mechanical"
    ]
    assert len(mechanical) == 1
    assert mechanical[0]["from"] == "motor_bank"
    assert mechanical[0]["to"] == "propeller_set"
    assert mechanical[0]["compatibility_status"] == "unverified"
    assert architecture["rejected_repair_operations"] == []
    assert len(architecture["repair_log"]) == 1


def test_noop_repair_promotes_through_the_recovery_ladder():
    assert next_repair_tier_after_rejection(
        "repair_did_not_remove_a_root_cause",
        current_tier="constrained_llm",
    ) == "topology_regeneration"
    assert next_repair_tier_after_rejection(
        "repair_did_not_remove_a_root_cause",
        current_tier="topology_regeneration",
    ) == "alternate_reference_regeneration"
    assert next_repair_tier_after_rejection(
        "repair_did_not_remove_a_root_cause",
        current_tier="alternate_reference_regeneration",
    ) == "full_isolated_regeneration"
    assert next_repair_tier_after_rejection(
        "repair_did_not_remove_a_root_cause",
        current_tier="full_isolated_regeneration",
    ) == "requires_user_decision"


def test_exhausted_recovery_preserves_visible_uncommitted_candidate():
    candidate = {
        "mode": "architecture",
        "architecture": {
            **_fpv_mechanical_architecture(),
            "structural_blockers": [
                {
                    "rule_id": "MECHANICAL.PATH_MISSING",
                    "severity": "structural_blocker",
                    "blocking": True,
                    "subject_id": "propeller_set",
                }
            ],
            "verification_items": [],
        },
    }
    result = architecture_zero_blocker_failure_result(
        candidate,
        candidate["architecture"]["structural_blockers"],
        generation_attempts=[
            {"tier": "deterministic_closure", "accepted": False},
            {"tier": "constrained_llm", "accepted": False},
            {"tier": "topology_regeneration", "accepted": False},
            {"tier": "alternate_reference_regeneration", "accepted": False},
            {"tier": "full_isolated_regeneration", "accepted": False},
        ],
    )
    architecture = result["architecture"]
    assert len(architecture["components"]) == 2
    assert architecture["workspace_display_allowed"] is True
    assert architecture["commit_allowed"] is False
    assert architecture["downstream_generation_allowed"] is False
    assert architecture["active_revision_replacement_allowed"] is False
    assert architecture["candidate_preservation_policy"]["repair_can_resume_from_candidate"] is True
    assert result["failure_type"] == "repair_exhausted"
    assert result["design_status"] == "working_architecture"
