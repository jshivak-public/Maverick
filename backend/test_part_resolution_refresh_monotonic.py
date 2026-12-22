from __future__ import annotations

from electrical_design.realization import refresh_electrical_design_revision


def test_refresh_recomputes_part_summary_from_current_selected_parts():
    part = {
        "id": "part:camera",
        "component_id": "camera",
        "implementation_level": "prebuilt_module",
        "manufacturer": "RunCam",
        "exact_part": "RunCam Phoenix 2",
        "selection_status": "document_supported",
        "source_kind": "manufacturer",
        "manufacturer_domain_trusted": True,
        "datasheet_url": "https://runcam.example/phoenix2",
        "evidence_ids": ["evidence:camera"],
        "evidence": {"document_hash": "sha256:camera"},
        "hard_constraint_pass": True,
    }
    revision = {
        "schema_version": "1.0",
        "project_id": "fixture",
        "architecture_revision": 1,
        "architecture_revision_id": "arch:fixture:1",
        "electrical_requirements": [],
        "implementation_roles": [{
            "component_id": "camera",
            "implementation_class": "prebuilt_module",
            "included_in_electrical_realization": True,
        }],
        "selected_parts": [part],
        "part_resolution_status": "parts_unresolved",
        "parts_ready": False,
        "part_resolution_summary": {
            "required_component_count": 1,
            "resolved_component_count": 0,
            "required_component_ids": ["camera"],
            "resolved_component_ids": [],
            "unresolved_component_ids": ["camera"],
            "evidence_incomplete_component_ids": ["camera"],
            "schematic_ready_component_count": 0,
            "schematic_ready_component_ids": [],
            "schematic_evidence_incomplete_component_ids": ["camera"],
            "candidate_audit": [{"component_id": "camera"}],
        },
        "physical_terminals": [],
        "support_obligations": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "circuit_terminals": [],
        "semantic_nets": [],
        "findings": [],
        "deterministic_gates": [],
        "terminal_resolution_status": "terminals_unresolved",
        "support_synthesis_status": "support_unresolved",
        "semantic_netlist_status": "netlist_partial",
        "erc_status": "pending",
        "complete_reviewable": False,
    }
    source = {
        "project_id": "fixture",
        "revision": 1,
        "system_revision_id": "arch:fixture:1",
        "components": [{"id": "camera", "type": "Analog FPV camera"}],
        "connections": [],
    }
    refreshed = refresh_electrical_design_revision(revision, source=source, existing_revision=revision)
    summary = refreshed["part_resolution_summary"]
    assert summary["resolved_component_count"] == 1
    assert summary["schematic_ready_component_count"] == 1
    assert summary["unresolved_component_ids"] == []
    assert refreshed["parts_ready"] is True
    assert refreshed["schematic_parts_ready"] is True
    assert summary["candidate_audit"] == [{"component_id": "camera"}]
