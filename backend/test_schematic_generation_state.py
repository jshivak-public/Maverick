from schematic_generation_state import (
    candidate_stream_payload,
    deterministic_release_ready,
    progressive_schematic_status,
    schematic_progress_summary,
    schematic_release_blockers,
    schematic_verification_blockers,
)


def gates(status="pass"):
    ids = [
        "part_resolution_gate",
        "pin_resolution_gate",
        "support_network_gate",
        "power_gate",
        "logic_gate",
        "netlist_integrity_gate",
        "electrical_calculation_gate",
    ]
    return [{"gate_id": gate_id, "status": status} for gate_id in ids]


def release_ready_design():
    return {
        "parts_ready": True,
        "part_resolution_status": "parts_resolved",
        "terminal_resolution_status": "terminals_resolved",
        "terminal_wiring_ready": True,
        "support_ready": True,
        "support_synthesis_status": "support_resolved",
        "semantic_netlist_ready": True,
        "semantic_netlist_status": "netlist_resolved",
        "wiring_ready": True,
        "complete_reviewable": True,
        "erc_status": "pass",
        "deterministic_gates": gates(),
    }


def test_progressive_stages_follow_actual_realization_prerequisite():
    assert progressive_schematic_status({}) == "electrical_realization"
    assert progressive_schematic_status({
        "parts_ready": True,
        "part_resolution_status": "parts_resolved",
        "terminal_resolution_status": "terminals_unresolved",
    }) == "pins_resolving"
    assert progressive_schematic_status({
        "parts_ready": True,
        "part_resolution_status": "parts_resolved",
        "terminal_resolution_status": "terminals_resolved",
        "terminal_wiring_ready": True,
        "support_ready": False,
        "support_synthesis_status": "support_provisional",
    }) == "support_synthesis"
    assert progressive_schematic_status({
        "parts_ready": True,
        "part_resolution_status": "parts_resolved",
        "terminal_resolution_status": "terminals_resolved",
        "terminal_wiring_ready": True,
        "support_ready": True,
        "support_synthesis_status": "support_resolved",
        "semantic_netlist_ready": False,
        "semantic_netlist_status": "netlist_partial",
    }, has_renderable_projection=True) == "wiring_partial"


def test_renderable_candidate_with_blocker_stays_noncanonical():
    design = release_ready_design()
    design["complete_reviewable"] = False
    design["erc_status"] = "blocked"
    design["deterministic_gates"][-1]["status"] = "fail"
    payload = candidate_stream_payload(
        {"parts": [{"id": "mcu"}], "nets": [{"id": "vcc"}]},
        design,
        blockers=[{"code": "ERC.OVERVOLTAGE", "severity": "blocker", "message": "Input exceeds maximum."}],
        status="electrically_blocked",
    )
    assert payload["schematic_plan"]["parts"]
    assert payload["working_candidate"] is True
    assert payload["canonical"] is False
    assert payload["working_candidate"] is True
    assert payload["generation_status"] == "partial"
    assert payload["can_commit"] is False
    assert payload["status"] == "electrically_blocked"
    assert payload["progress"]["blockers"] >= 1


def test_canonical_release_requires_all_non_overridable_gates():
    design = release_ready_design()
    assert deterministic_release_ready(design) is True
    design["deterministic_gates"][3]["status"] = "verification_required"
    assert deterministic_release_ready(design) is False
    design["deterministic_gates"][3]["status"] = "fail"
    assert deterministic_release_ready(design) is False
    design["deterministic_gates"][3]["status"] = "pass"
    design["complete_reviewable"] = False
    assert deterministic_release_ready(design) is False


def test_progress_summary_matches_realization_counts():
    design = release_ready_design()
    design.update({
        "part_resolution_summary": {"required_component_count": 14, "resolved_component_count": 12},
        "terminal_resolution_summary": {
            "resolved_endpoint_count": 38,
            "unresolved_endpoint_ids": ["u1:a", "u2:b", "u3:c"],
            "decision_endpoint_ids": ["u4:d"],
        },
        "support_synthesis_summary": {
            "required_support_component_count": 19,
            "unresolved_component_ids": ["c18"],
            "provisional_component_ids": ["c19"],
        },
    })
    design["deterministic_gates"][-1]["status"] = "verification_required"
    design["complete_reviewable"] = False
    summary = schematic_progress_summary(design, status="reviewing")
    assert summary["primary_parts"] == {"completed": 12, "total": 14}
    assert summary["pins_verified"] == {"completed": 38, "total": 42}
    assert summary["support_circuits"] == {"completed": 17, "total": 19}
    assert summary["electrical_gates"] == {
        "completed": 6,
        "total": 7,
        "applicable": 7,
        "pending": 0,
        "declared": 7,
    }
    assert summary["physical_netlist_authoritative"] is True
    assert summary["verification"] >= 1
    assert summary["maverick_continuing_automatically"] is True



def test_pending_support_obligations_count_as_pending_work_without_materialized_circuits():
    design = release_ready_design()
    design.update({
        "support_ready": False,
        "support_synthesis_status": "support_pending_dependency",
        "support_obligations": [
            {"id": "support:source", "status": "not_applicable"},
            {"id": "support:mcu", "status": "pending_dependency"},
            {"id": "support:bus", "status": "verified"},
        ],
        "support_synthesis_summary": {"required_support_component_count": 0},
    })
    design["complete_reviewable"] = False
    summary = schematic_progress_summary(design)
    assert summary["support_circuits"] == {"completed": 1, "total": 2}
    assert summary["blockers"] == 0


def test_review_ready_is_only_canonical_stage():
    design = release_ready_design()
    assert progressive_schematic_status(design) == "complete_reviewable"
    payload = candidate_stream_payload({"parts": [{"id": "mcu"}], "nets": [{"id": "vcc"}]}, design)
    # Streaming candidate packets are never canonical promotion packets even if
    # they happen to represent a release-ready snapshot.
    assert payload["status"] == "complete_reviewable"
    assert payload["canonical"] is False
    assert payload["working_candidate"] is True
    assert payload["generation_status"] == "partial"
    assert payload["can_commit"] is False


def test_pending_gates_are_not_counted_as_applicable_failures():
    design = release_ready_design()
    design.update({
        "complete_reviewable": False,
        "semantic_netlist_ready": False,
        "semantic_netlist_status": "netlist_pending_dependency",
        "wiring_ready": False,
        "deterministic_gates": [
            {"gate_id": "part_resolution_gate", "status": "pass"},
            {"gate_id": "pin_resolution_gate", "status": "pending"},
            {"gate_id": "support_network_gate", "status": "pending"},
            {"gate_id": "power_gate", "status": "pending"},
        ],
    })
    summary = schematic_progress_summary(design)
    assert summary["electrical_gates"] == {
        "completed": 1,
        "total": 1,
        "applicable": 1,
        "pending": 3,
        "declared": 4,
    }
    assert summary["physical_netlist_authoritative"] is False
    assert summary["blocking_roots"] == 0


def test_candidate_payload_exposes_root_blockers_separately_from_pending_dependencies():
    design = release_ready_design()
    design.update({
        "complete_reviewable": False,
        "findings": [
            {
                "code": "ERC.OVERVOLTAGE",
                "classification": "blocker",
                "severity": "blocker",
                "is_root_cause_representative": True,
                "subject_type": "component",
                "subject_id": "mcu",
                "message": "MCU supply exceeds maximum.",
            },
            {
                "code": "PHYSICAL_TERMINAL.CATALOG_PENDING",
                "classification": "pending_dependency",
                "severity": "pending_dependency",
                "is_root_cause_representative": False,
                "subject_id": "mcu:pin:1",
                "dependency_root_id": "ERC.OVERVOLTAGE:mcu",
                "message": "Terminal check waits on the MCU identity.",
            },
        ],
    })
    payload = candidate_stream_payload(
        {"parts": [{"id": "mcu"}], "nets": []},
        design,
        status="parts_resolving",
    )
    assert len(payload["root_blockers"]) == 1
    assert payload["root_blockers"][0]["code"] == "ERC.OVERVOLTAGE"
    assert payload["progress"]["blocking_roots"] == 1
    assert payload["progress"]["pending_dependencies"] == 1


def test_stream_candidate_compacts_compiled_architecture_to_resume_checkpoint():
    design = release_ready_design()
    architecture = {
        "title": "Drone",
        "architecture_revision": 7,
        "components": [{"id": f"c{index}", "description": "x" * 1000} for index in range(20)],
        "connections": [{"id": f"e{index}"} for index in range(40)],
        "materials": [{"id": "m0"}],
        "electrical_design": {"electrical_design_revision_id": "ed:7", "part_resolution_status": "parts_resolved"},
    }
    payload = candidate_stream_payload(
        {"parts": [{"id": "mcu"}], "nets": []},
        design,
        compiled_architecture=architecture,
    )
    checkpoint = payload["compiled_architecture"]
    assert checkpoint["title"] == "Drone"
    assert checkpoint["architecture_revision"] == 7
    assert checkpoint["electrical_design"]["electrical_design_revision_id"] == "ed:7"
    assert "components" not in checkpoint
    assert "connections" not in checkpoint
    assert "materials" not in checkpoint


def test_release_blockers_keep_verification_blocked_roots_visible():
    design = release_ready_design()
    design["complete_reviewable"] = False
    findings = [
        {
            "id": "esc:proof",
            "code": "ERC.OVERCURRENT",
            "classification": "blocker",
            "severity": "blocker",
            "subject_type": "component",
            "subject_id": "esc",
            "artifact_release_blocking": True,
            "is_root_cause_representative": True,
            "message": "ESC protocol proof is incomplete.",
        },
        {
            "id": "motor:evidence",
            "code": "PHYSICAL_TERMINAL.CATALOG_EVIDENCE_REQUIRED",
            "classification": "verification_required",
            "severity": "verification_required",
            "subject_type": "component",
            "subject_id": "motor_bank",
            "verification_required": True,
            "artifact_release_blocking": True,
            "is_root_cause_representative": True,
            "message": "Motor rating evidence is incomplete.",
        },
        {
            "id": "motor:pin",
            "code": "PHYSICAL_TERMINAL.WAITING",
            "classification": "pending_dependency",
            "severity": "pending_dependency",
            "subject_id": "motor_bank:pin",
            "artifact_release_blocking": False,
            "is_root_cause_representative": False,
        },
    ]
    release = schematic_release_blockers(design, findings=findings)
    verification = schematic_verification_blockers(design, findings=findings)
    assert {item["subject_id"] for item in release} == {"esc", "motor_bank"}
    assert [item["subject_id"] for item in verification] == ["motor_bank"]


def test_progress_exposes_fail_closed_verified_projection_coverage():
    design = release_ready_design()
    design["complete_reviewable"] = False
    design["part_resolution_summary"] = {
        "required_component_count": 3,
        "required_component_ids": ["mcu", "sensor", "motor"],
    }
    design["realization_readiness"] = {
        "required_component_count": 3,
        "component_readiness": [
            {"component_id": "mcu"},
            {"component_id": "sensor"},
            {"component_id": "motor"},
        ],
        "bom_verified_component_ids": ["mcu", "sensor"],
        "physically_hydrated_component_ids": ["mcu", "motor"],
        "canonical_release_ready": False,
    }
    summary = schematic_progress_summary(design, status="wiring_partial")
    assert summary["verification_coverage"] == {
        "verified": 1,
        "total": 3,
        "component_ids": ["mcu"],
        "unverified_component_ids": ["motor", "sensor"],
    }
    assert summary["canonical_release_ready"] is False


def test_candidate_payload_exposes_release_and_verification_blockers_separately():
    design = release_ready_design()
    design["complete_reviewable"] = False
    findings = [{
        "id": "battery:evidence",
        "code": "PHYSICAL_TERMINAL.CATALOG_EVIDENCE_REQUIRED",
        "classification": "verification_required",
        "severity": "verification_required",
        "subject_type": "component",
        "subject_id": "operating_source",
        "verification_required": True,
        "artifact_release_blocking": True,
        "is_root_cause_representative": True,
        "message": "Battery evidence missing.",
    }]
    payload = candidate_stream_payload({"parts": [{"id": "battery"}], "nets": []}, design, blockers=findings)
    assert payload["root_blockers"] == []
    assert len(payload["release_blockers"]) == 1
    assert len(payload["verification_blockers"]) == 1
    assert payload["progress"]["release_blocker_count"] == 1
    assert payload["progress"]["verification_blocker_count"] == 1
