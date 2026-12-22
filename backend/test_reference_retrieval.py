from __future__ import annotations

import json

from architecture import service
from architecture.reference_retrieval import (
    compact_reference_context,
    load_reference_manifest,
    retrieve_reference_architectures,
    stamp_reference_provenance,
)


def test_curated_manifest_contains_only_explicitly_approved_records():
    records = load_reference_manifest()
    assert records
    assert all(record.get("approved") is True for record in records)
    assert len({record["reference_id"] for record in records}) == len(records)


def test_fpv_retrieval_returns_relevant_topology_and_support_patterns_without_live_web():
    bundle = retrieve_reference_architectures(
        "Design a 5-inch analog FPV quadcopter using a 4S battery, ELRS, camera, VTX, and 4-in-1 ESC.",
        {
            "requirements": [
                {"description": "Crossed CRSF UART receiver link"},
                {"description": "Analog video through the flight controller"},
                {"description": "Bulk input capacitance at the ESC"},
            ]
        },
        limit=6,
        live_refresh=False,
    )
    ids = {record["reference_id"] for record in bundle["references"]}
    assert bundle["grounded"] is True
    assert "curated_analog_fpv_video_chain" in ids
    assert "expresslrs_receiver_wiring" in ids
    assert "curated_high_current_esc_input" in ids
    assert bundle["policy"]["arbitrary_search_results_allowed"] is False
    assert bundle["refresh_results"] == []


def test_unrelated_trustworthy_documents_do_not_ground_an_unrelated_request():
    bundle = retrieve_reference_architectures(
        "Design an exotic quantum hamster teleporter with no known electrical design family.",
        {},
        live_refresh=False,
    )
    assert bundle["references"] == []
    assert bundle["grounded"] is False


def test_compact_context_and_provenance_preserve_reference_ids_without_copying_documents():
    bundle = retrieve_reference_architectures(
        "Analog FPV drone with ELRS and an ESC bulk capacitor",
        {},
        live_refresh=False,
    )
    compact = json.loads(compact_reference_context(bundle))
    stamped = stamp_reference_provenance({"title": "FPV"}, bundle)

    assert compact["references"]
    assert all("reference_id" in item for item in compact["references"])
    assert stamped["reference_ids"]
    assert stamped["reference_retrieval"]["policy"]["copy_source_files_into_output"] is False


def test_common_system_grounding_policy_distinguishes_mature_and_novel_requests():
    assert service.architecture_request_is_common_reference_domain("Design an STM32 motor controller over CAN") is True
    assert service.architecture_request_is_common_reference_domain("Design a novel conceptual art installation") is False


def test_common_reference_domain_fails_before_generation_when_no_approved_reference(monkeypatch):
    monkeypatch.setattr(service, "ARCHITECTURE_SYNTHESIS_MODE", "reference_constrained")
    monkeypatch.setattr(service, "ENABLE_REFERENCE_ARCHITECTURE_RETRIEVAL", True)
    monkeypatch.setattr(service, "REQUIRE_REFERENCE_GROUNDING_FOR_COMMON_SYSTEMS", True)
    monkeypatch.setattr(service, "ALLOW_UNGROUNDED_TOPOLOGY_CREATION", False)
    monkeypatch.setattr(service, "USE_PLANNING_PASS", False)
    monkeypatch.setattr(
        service,
        "plan_architecture_requirements",
        lambda *_args, **_kwargs: {
            "scope_summary": "STM32 motor controller over CAN",
            "requirements": [],
            "relationships": [],
            "constraints": [],
            "verification_targets": [],
            "open_questions": [],
        },
    )
    monkeypatch.setattr(
        service,
        "retrieve_reference_architectures",
        lambda *_args, **_kwargs: {
            "index_version": "test",
            "reference_count": 0,
            "high_authority_count": 0,
            "topology_reference_count": 0,
            "grounded": False,
            "references": [],
            "policy": {"curated_manifest_only": True},
        },
    )
    monkeypatch.setattr(
        service,
        "generate_architecture_candidate_text",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("ungrounded model generation must not run")),
    )

    result = service.ask_llm_for_architecture(
        [{"role": "user", "content": "Design an STM32 motor controller over CAN."}],
        {},
        progress=lambda *_args, **_kwargs: None,
    )

    assert result["failure_type"] == "generation_failed"
    assert result["generation_failure_reason"] == "approved_reference_grounding_required"
    assert result["architecture"]["components"] == []
    assert result["commit_allowed"] is False


def test_reference_bundle_is_bound_into_deterministic_compiler_contract(monkeypatch):
    class _Compiler:
        PATTERN_COMPILER_VERSION = "test_compiler"

        @staticmethod
        def pattern_compiler_supports(_prompt, _selection):
            return True

        @staticmethod
        def compile_pattern_architecture(_prompt, _selection, planning_contract=None):
            return {
                "mode": "architecture",
                "message": "compiled",
                "questions": [],
                "architecture": {
                    "title": "Compiled",
                    "summary": "Compiled from a selected pattern.",
                    "difficulty": "Intermediate",
                    "estimated_build_time": "1 day",
                    "assumptions": [],
                    "materials": [],
                    "components": [{"id": "controller"}],
                    "connections": [],
                    "workflow_steps": [],
                    "safety_notes": [],
                    "next_steps": [],
                    "validation_requirements": [],
                },
            }

    bundle = retrieve_reference_architectures(
        "Analog FPV drone with ELRS and ESC input bulk capacitor",
        {},
        live_refresh=False,
    )
    monkeypatch.setattr(service, "_pattern_compiler_api", lambda: _Compiler)
    monkeypatch.setattr(
        service,
        "plan_architecture_patterns",
        lambda *_args, **_kwargs: {"compute": {"pattern": "mcu"}, "power": {"pattern": "battery"}, "blocks": []},
    )

    candidate, selection = service.compile_architecture_candidate_from_patterns(
        "Analog FPV drone with ELRS and ESC input bulk capacitor",
        reference_bundle=bundle,
    )
    architecture = candidate["architecture"]
    assert selection["reference_ids"]
    assert selection["reference_topology_patterns"]
    assert architecture["reference_ids"] == selection["reference_ids"]
    assert architecture["reference_topology_contracts"] == selection["reference_topology_patterns"]
    assert architecture["topology_author"] == "deterministic_reference_pattern_compiler"
