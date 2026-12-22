from __future__ import annotations

from copy import deepcopy
import json

import pytest

from architecture.design_intent import (
    DESIGN_INTENT_REVISION_SCHEMA,
    DESIGN_INTENT_SCHEMA_VERSION,
    DesignIntentError,
    DesignIntentReferenceError,
    commit_design_intent_revision,
    create_design_intent_revision,
    design_intent_to_model_contract,
    get_design_intent_revision,
    model_contract_to_design_intent_revision,
    normalize_design_intent_revision,
    resolve_design_intent_reference,
    validate_design_intent_coverage,
)


def test_creation_is_json_safe_deterministic_content_addressed_and_immutable():
    kwargs = {
        "project_id": "Project Alpha",
        "source_message_ids": ["msg-2", "msg-1", "msg-1"],
        "explicit_requirements": [
            {
                "id": "req_runtime",
                "statement": "Operate continuously for at least two hours.",
                "subject": "operating_runtime",
                "operator": ">=",
                "value": 2,
                "unit": "hour",
                "category": "performance",
                "verification_method": "runtime_test",
            }
        ],
        "assumptions": [{"statement": "Nominal ambient is 25 C.", "confidence": "high"}],
    }
    first = create_design_intent_revision(**kwargs)
    second = create_design_intent_revision(**kwargs)

    assert first == second
    assert first["schema_version"] == DESIGN_INTENT_SCHEMA_VERSION
    assert len(first["content_hash"]) == 64
    assert first["revision_id"].endswith(first["content_hash"][:16])
    assert json.loads(json.dumps(first)) == first
    assert set(DESIGN_INTENT_REVISION_SCHEMA["required"]) <= set(first)
    assert first["coverage_report"]["valid"] is True

    committed = commit_design_intent_revision(first)
    committed["explicit_requirements"][0]["statement"] = "mutated"
    fetched = get_design_intent_revision(first["revision_id"])
    assert fetched["explicit_requirements"][0]["statement"] != "mutated"

    from_mapping = create_design_intent_revision({
        "project_id": "mapping-form",
        "source_message_ids": ["msg-mapping"],
        "explicit_requirements": [{"statement": "Provide a local status output."}],
    })
    assert from_mapping["project_id"] == "mapping-form"
    assert from_mapping["coverage_report"]["valid"] is True


def test_explicit_requirements_remain_separate_from_general_derived_obligations():
    revision = create_design_intent_revision(
        project_id="resilient-control",
        source_message_ids=["msg-control"],
        explicit_requirements=[{
            "id": "req_resilient_control",
            "statement": "Continue stable actuator control if the Linux host crashes, and define communication between the host processor and MCU.",
            "subject": "functional_capability",
            "operator": "supports",
            "value": "resilient closed-loop control",
        }],
    )

    assert [item["id"] for item in revision["explicit_requirements"]] == ["req_resilient_control"]
    obligations = {item["id"]: item for item in revision["derived_obligations"]}
    assert {
        "obl_real_time_controller_authority",
        "obl_local_feedback_control",
        "obl_command_heartbeat",
        "obl_command_freshness",
        "obl_command_timeout_behavior",
        "obl_deterministic_safe_state",
        "obl_startup_disabled",
        "obl_interprocessor_communication",
        "obl_bidirectional_command_status",
        "obl_transport_integrity",
        "obl_transport_sequence_freshness",
        "obl_transport_failure_behavior",
    } <= set(obligations)
    for obligation in obligations.values():
        assert obligation["derived_from_requirement_ids"] == ["req_resilient_control"]
        assert obligation["reason"]
        assert obligation["status"] in {"accepted", "assumed", "requires_confirmation"}
        assert 0 <= obligation["confidence"] <= 1


def test_foreign_key_references_normalize_with_their_target_ids():
    revision = create_design_intent_revision(
        project_id="reference-normalization",
        source_message_ids=["msg-case"],
        explicit_requirements=[{
            "id": "REQ-Transport",
            "statement": "Define a processor-to-controller communication link.",
        }],
        derived_obligations=[{
            "id": "OBL-Integrity",
            "statement": "Protect commands with integrity and freshness checks.",
            "derived_from_requirement_ids": ["REQ-Transport"],
            "reason": "The communication requirement must fail safely.",
        }],
    )

    assert revision["explicit_requirements"][0]["id"] == "req-transport"
    obligation = next(
        item for item in revision["derived_obligations"]
        if item["id"] == "obl-integrity"
    )
    assert obligation["derived_from_requirement_ids"] == ["req-transport"]
    assert revision["coverage_report"]["valid"] is True


def test_interprocessor_slot_does_not_invent_a_transport_and_explicit_choice_is_selected():
    unspecified = create_design_intent_revision(
        project_id="transport-slot",
        source_message_ids=["msg-link"],
        explicit_requirements=[{
            "id": "req_link",
            "statement": "Define a communication link between the Linux SBC and the microcontroller.",
        }],
    )
    slot = next(item for item in unspecified["architecture_decision_slots"] if item["id"] == "slot_interprocessor_transport")
    assert slot["allowed_options"] == ["can", "can_fd", "ethernet", "spi", "uart", "usb_cdc"]
    assert slot["requires_user_confirmation"] is False
    assert unspecified["selected_decisions"] == []
    assert unspecified["coverage_report"]["decision_slot_coverage"] == 1.0
    projected_unspecified = design_intent_to_model_contract(unspecified)
    assert projected_unspecified["architecture_decision_slots"] == unspecified["architecture_decision_slots"]

    explicit_uart = create_design_intent_revision(
        project_id="transport-uart",
        source_message_ids=["msg-uart"],
        explicit_requirements=[{
            "id": "req_uart",
            "statement": "Use a UART communication link between the host processor and MCU.",
        }],
    )
    decision = next(item for item in explicit_uart["selected_decisions"] if item["decision_slot_id"] == "slot_interprocessor_transport")
    assert decision["selected_option"] == "uart"
    assert decision["origin"] == "explicit_user_requirement"
    assert decision["satisfies_requirement_ids"] == ["req_uart"]


def test_repeated_independent_actuators_derive_channel_quantities_and_verification():
    revision = create_design_intent_revision(
        project_id="multi-axis",
        source_message_ids=["msg-axis"],
        explicit_requirements=[{
            "id": "req_axes",
            "statement": "Provide four independently controlled motors with closed-loop feedback.",
        }],
    )
    obligations = {item["id"]: item for item in revision["derived_obligations"]}
    assert obligations["obl_independent_control_channels"]["minimum_quantity"] == 4
    assert obligations["obl_independent_driver_channels"]["minimum_quantity"] == 4
    assert obligations["obl_independent_feedback_channels"]["minimum_quantity"] == 4
    roles = {item["role"] for item in revision["required_domain_roles"]}
    assert {"controller", "motor_driver", "actuator"} <= roles
    assert revision["coverage_report"]["verification_coverage"] == 1.0


def test_strict_reference_rejects_missing_stale_hash_schema_id_and_inline_mismatch():
    revision = commit_design_intent_revision(create_design_intent_revision(
        project_id="reference-check",
        source_message_ids=["msg-ref"],
        explicit_requirements=[{"id": "req_ref", "statement": "Provide a status indicator."}],
    ))
    reference = {
        "design_intent_revision_id": revision["revision_id"],
        "design_intent_content_hash": revision["content_hash"],
        "design_intent_schema_version": revision["schema_version"],
    }
    assert resolve_design_intent_reference(reference) == revision

    with pytest.raises(DesignIntentReferenceError):
        resolve_design_intent_reference({})
    with pytest.raises(DesignIntentReferenceError):
        resolve_design_intent_reference({**reference, "design_intent_content_hash": "0" * 64})
    with pytest.raises(DesignIntentReferenceError):
        resolve_design_intent_reference({**reference, "design_intent_schema_version": "0.9"})
    with pytest.raises(DesignIntentReferenceError):
        resolve_design_intent_reference({**reference, "design_intent_revision_id": "stale-revision"})

    other = create_design_intent_revision(
        project_id="inline-other",
        source_message_ids=["msg-other"],
        explicit_requirements=[{"statement": "Provide another function."}],
    )
    with pytest.raises(DesignIntentReferenceError):
        resolve_design_intent_reference({**reference, "design_intent_revision": other})


def test_committed_reference_ignores_presentation_only_inline_projection_fields():
    revision = commit_design_intent_revision(create_design_intent_revision(
        project_id="reference-ui-projection",
        source_message_ids=["msg-ui"],
        explicit_requirements=[{
            "id": "req_ui",
            "statement": "Provide a local status indicator.",
        }],
    ))
    projected = deepcopy(revision)
    projected["committed"] = True
    projected["immutable"] = True
    projected["commit_status"] = "committed"
    projected["explicit_requirements"][0].update({
        "requirement_type": "explicit",
        "evidence_ids": [],
        "evidence_state": "unverified",
        "confidence_state": "unverified",
    })

    resolved = resolve_design_intent_reference({
        "design_intent_revision_id": revision["revision_id"],
        "design_intent_content_hash": revision["content_hash"],
        "design_intent_schema_version": revision["schema_version"],
        "design_intent_revision": projected,
    })

    assert resolved == revision


def test_coverage_gate_rejects_unknown_derived_parent_and_blocking_decision():
    invalid = create_design_intent_revision(
        project_id="coverage-invalid",
        source_message_ids=["msg-invalid"],
        explicit_requirements=[{"id": "req_real", "statement": "Provide one measured output."}],
        derived_obligations=[{
            "id": "obl_orphan",
            "statement": "An orphaned implementation obligation.",
            "derived_from_requirement_ids": ["req_missing"],
            "reason": "Legacy broken reference.",
        }],
        unresolved_decisions=[{
            "id": "decision_safety_class",
            "question": "Which safety integrity class applies?",
            "reason": "The class changes the safety architecture.",
            "blocking": True,
        }],
    )
    report = validate_design_intent_coverage(invalid)
    assert report["valid"] is False
    assert report["derived_obligation_coverage"] < 1.0
    assert report["unresolved_blocking_decisions"] == ["decision_safety_class"]
    with pytest.raises(DesignIntentError):
        commit_design_intent_revision(invalid)


def test_legacy_model_contract_migrates_and_projects_without_collapsing_derived_authority():
    legacy = {
        "contract_id": "legacy_contract",
        "scope_summary": "A monitored control product.",
        "assumptions": ["The installation is indoors."],
        "requirements": [
            {
                "id": "req_command",
                "category": "functional",
                "subject": "functional_capability",
                "operator": "supports",
                "value": "commanded operation",
                "unit": "none",
                "tolerance": None,
                "priority": "required",
                "source": "user",
                "description": "Accept commands from the supervisory processor.",
                "verification_method": "functional_test",
                "acceptance_criteria": {},
                "required": True,
                "minimum_quantity": 1,
            },
            {
                "id": "req_timeout",
                "category": "safety",
                "subject": "safety_behavior",
                "operator": "supports",
                "value": "safe timeout",
                "unit": "none",
                "tolerance": None,
                "priority": "required",
                "source": "derived",
                "description": "Enter a safe state after command timeout.",
                "verification_method": "fault_injection_test",
                "acceptance_criteria": {},
                "required": True,
                "minimum_quantity": 1,
                "parent_requirement_ids": ["req_command"],
            },
        ],
        "relationships": [],
        "constraints": [{"id": "constraint_indoor", "description": "Indoor use only", "required": True}],
        "verification_targets": ["Verify command timeout behavior."],
        "open_questions": [],
    }
    revision = model_contract_to_design_intent_revision(
        legacy,
        project_id="legacy-migration",
        source_message_ids=["legacy-msg"],
    )
    assert {item["id"] for item in revision["explicit_requirements"]} == {"req_command"}
    command = revision["explicit_requirements"][0]
    assert command["status"] == "requires_confirmation"
    assert command["provenance"] == "legacy_model_contract_migration"
    assert command["verification_status"] == "unverified"
    assert command["evidence"] == []
    assert command["confidence"] <= 0.5
    assert command["acceptance_criteria"]["migration"]["verification_status"] == "unverified"
    timeout = next(item for item in revision["derived_obligations"] if item["id"] == "req_timeout")
    assert timeout["derived_from_requirement_ids"] == ["req_command"]
    assert timeout["status"] == "requires_confirmation"
    assert timeout["provenance"] == "legacy_model_contract_migration"
    assert timeout["verification_status"] == "unverified"
    assert timeout["confidence"] <= 0.5
    assert timeout["verification_required"] is True
    assert revision["assumptions"][0]["statement"] == "The installation is indoors."
    assert revision["assumptions"][0]["status"] == "requires_confirmation"
    assert revision["assumptions"][0]["confidence"] == 0.0
    assert all(item["status"] != "verified" for item in revision["verification_obligations"])
    assert all(item.get("verification_status") == "unverified" for item in revision["verification_obligations"])
    assert revision["coverage_report"]["valid"] is False
    assert revision["coverage_report"]["unresolved_blocking_decisions"] == ["confirm_legacy_contract_authority"]

    projected = design_intent_to_model_contract(revision)
    by_id = {item["id"]: item for item in projected["requirements"]}
    assert by_id["req_command"]["source"] == "user"
    assert by_id["req_command"]["acceptance_criteria"]["migration"]["verification_status"] == "unverified"
    assert by_id["req_timeout"]["source"] == "derived"
    assert by_id["req_timeout"]["parent_requirement_ids"] == ["req_command"]
    assert projected["design_intent_revision_id"] == revision["revision_id"]
    assert projected["design_intent_content_hash"] == revision["content_hash"]
    assert projected["explicit_requirements"] == revision["explicit_requirements"]
    assert projected["derived_obligations"] == revision["derived_obligations"]
    assert projected["verification_obligations"] == revision["verification_obligations"]
    assert projected["source_traceability"] == revision["source_traceability"]


def test_legacy_migration_cannot_commit_or_manufacture_new_authority():
    legacy = {
        "contract_id": "legacy_unreviewed",
        "requirements": [
            {
                "id": "req_resilient_control",
                "source": "user",
                "description": "Continue stable actuator control if the Linux host crashes.",
                "confidence": 0.99,
            },
            {
                "id": "orphan_derived_claim",
                "source": "derived",
                "description": "Use an unspecified redundant safety controller.",
                "confidence": 1.0,
            },
        ],
    }

    candidate = model_contract_to_design_intent_revision(legacy, project_id="legacy-unreviewed")
    explicit_by_id = {item["id"]: item for item in candidate["explicit_requirements"]}
    assert set(explicit_by_id) == {"req_resilient_control", "orphan_derived_claim"}
    assert candidate["derived_obligations"] == []
    assert all(item["status"] == "requires_confirmation" for item in explicit_by_id.values())
    assert all(item["verification_status"] == "unverified" for item in explicit_by_id.values())
    assert all(item["confidence"] <= 0.5 for item in explicit_by_id.values())
    assert candidate["coverage_report"]["valid"] is False
    assert normalize_design_intent_revision(candidate) == candidate

    with pytest.raises(DesignIntentError, match="remain unverified and require explicit source review"):
        model_contract_to_design_intent_revision(
            legacy,
            project_id="legacy-unreviewed-commit",
            commit=True,
        )


def test_inline_reference_can_atomically_commit_a_valid_unseen_revision():
    inline = create_design_intent_revision(
        project_id="inline-commit",
        source_message_ids=["msg-inline"],
        explicit_requirements=[{"id": "req_inline", "statement": "Provide a local control input."}],
    )
    resolved = resolve_design_intent_reference({
        "design_intent_revision_id": inline["revision_id"],
        "design_intent_content_hash": inline["content_hash"],
        "design_intent_schema_version": inline["schema_version"],
        "design_intent_revision": inline,
    })
    assert resolved == inline
    assert get_design_intent_revision(inline["revision_id"]) == inline


def test_normalization_rejects_tampered_preexisting_identity():
    revision = create_design_intent_revision(
        project_id="tamper-check",
        source_message_ids=["msg-tamper"],
        explicit_requirements=[{"id": "req_tamper", "statement": "Provide a sensor input."}],
    )
    tampered = deepcopy(revision)
    tampered["explicit_requirements"][0]["statement"] = "Silently changed intent."
    with pytest.raises(DesignIntentReferenceError):
        commit_design_intent_revision(tampered)
