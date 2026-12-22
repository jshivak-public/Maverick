from __future__ import annotations

from copy import deepcopy

from architecture import service
from architecture.generation_policy import (
    compact_design_intent,
    normalize_architecture_operation,
    should_reuse_existing_architecture,
)
from architecture.repair_guard import route_repair_strategy


def _gated_result(*, blockers=None, changed=False, repair_count=0):
    return {
        "mode": "architecture",
        "architecture": {
            "components": [{"id": "controller", "label": "Controller"}],
            "connections": [],
            "materials": [],
            "structural_blockers": deepcopy(blockers or []),
            "electronic_gate_applied": True,
            "electronic_engine_changed_graph": changed,
            "electronic_engine_repair_count": repair_count,
            "synthesis_mode": "model_authored",
        },
    }


def test_revision_operation_reuses_current_architecture_without_canvas_keywords():
    current = {"title": "Revision 4", "components": [{"id": "battery"}]}
    assert normalize_architecture_operation(None, current_architecture=current) == "revise"
    assert should_reuse_existing_architecture("revise", current) is True
    assert should_reuse_existing_architecture("new", current) is False


def test_compact_design_intent_does_not_duplicate_legacy_requirements_alias():
    compact = compact_design_intent({
        "explicit_requirements": [{"id": "req_a", "statement": "Do A"}],
        "requirements": [{"id": "req_a", "description": "Do A"}],
        "constraints": [{"id": "constraint_a", "statement": "Under 1 kg"}],
        "internal_debug": {"huge": True},
    })
    assert compact["explicit_requirements"][0]["id"] == "req_a"
    assert "requirements" not in compact
    assert "internal_debug" not in compact


def test_prompt_includes_evidence_once_as_non_authoritative_and_is_compact():
    intent = {
        "explicit_requirements": [{"id": "req_motor", "statement": "Drive one motor."}],
        "derived_obligations": [],
        "constraints": [],
        "prohibitions": [],
        "verification_obligations": [],
        "required_domain_roles": [{"id": "role_motor", "statement": "motor"}],
    }
    prompt = service.build_architecture_prompt(
        [{"role": "user", "content": "Drive one motor using the attached module."}],
        {"nodes": [], "edges": []},
        planning_context=intent,
        advisory_messages=[{"role": "user", "content": "Drive one motor using the attached module."}],
        evidence_context="DATASHEET PAGE 4: optional diagnostic output",
        architecture_operation="new",
    )
    assert prompt.count("DATASHEET PAGE 4") == 1
    assert "non-authoritative" in prompt
    assert "single authoritative projection" in prompt
    # The pre-audit static prompt exceeded 45k chars before dynamic context.
    assert len(prompt) < 30000


def test_zero_blocker_gated_candidate_skips_revalidation(monkeypatch):
    result = _gated_result(blockers=[])

    def unexpected(*_args, **_kwargs):
        raise AssertionError("zero-blocker gated candidate was revalidated")

    monkeypatch.setattr(service, "validate_and_gate_architecture", unexpected)
    closed, issues, history = service.run_architecture_closure_cycles(
        result,
        [{"role": "user", "content": "Build it."}],
        initial_issues=[],
        initial_already_gated=True,
    )
    assert issues == []
    assert history[0]["status"] == "not_needed"
    assert closed["architecture"]["electronic_gate_applied"] is True


def test_unchanged_blocked_candidate_skips_redundant_closure(monkeypatch):
    blocker = {"code": "LOGIC.VOLTAGE_INCOMPATIBLE", "blocking": True, "severity": "structural_blocker"}
    result = _gated_result(blockers=[blocker], changed=False)

    def unexpected(*_args, **_kwargs):
        raise AssertionError("unchanged blocked candidate was revalidated")

    monkeypatch.setattr(service, "validate_and_gate_architecture", unexpected)
    _closed, issues, history = service.run_architecture_closure_cycles(
        result,
        [{"role": "user", "content": "Build it."}],
        initial_issues=[blocker],
        initial_already_gated=True,
    )
    assert issues == [blocker]
    assert history[0]["status"] == "fixed_point_blocked"


def test_deterministic_not_repairable_voltage_issue_routes_to_model_topology_repair():
    issue = {
        "code": "LOGIC.VOLTAGE_INCOMPATIBLE",
        "repairability": "not_repairable",
        "blocking": True,
        "severity": "structural_blocker",
    }
    assert route_repair_strategy(issue) == "topology_regeneration"


def test_model_authored_preprocess_does_not_invent_external_power_source():
    architecture = {
        "synthesis_mode": "model_authored",
        "topology_author": "maverick_generation_model",
        "materials": [{"id": "usb_c", "name": "USB-C receptacle", "category": "Connector", "quantity": 1}],
        "components": [{"id": "usb_c", "label": "USB-C receptacle", "type": "Connector", "part_id": "usb_c"}],
        "connections": [],
    }
    normalized = service.preprocess_architecture_for_validation(deepcopy(architecture))
    assert not any(item.get("id") == "external_usb_c_5v_supply" for item in normalized.get("components", []))
    assert normalized["normalization_authority"] == "representation_only"


def test_requirement_extraction_keeps_uploaded_evidence_out_of_latest_message(monkeypatch):
    import chatbot_backend

    captured = {}

    def fake_call(**kwargs):
        captured["prompt"] = kwargs["user_prompt"]
        return '{"requirements":[],"constraints":[],"prohibitions":[],"preferences":[],"assumptions":[],"unresolved_decisions":[],"architecture_decision_slots":[],"selected_decisions":[],"verification_obligations":[],"required_domain_roles":[],"operations":[]}'

    monkeypatch.setattr(chatbot_backend, "call_llm_json", fake_call)
    chatbot_backend.extract_requirements_from_chat(
        "Design a controller using the attached board.",
        evidence_context="PDF: Optional cloud telemetry is supported.",
        return_design_intent=True,
    )
    prompt = captured["prompt"]
    assert "Latest user message to analyze:\nDesign a controller using the attached board." in prompt
    assert "Uploaded/source evidence (non-authoritative):\nPDF: Optional cloud telemetry" in prompt
    assert "its prose is not itself a user-authored requirement" in prompt


def test_architecture_route_passes_evidence_separately_and_revision_operation(monkeypatch):
    from flask import Flask
    import chatbot_backend

    captured = {}
    monkeypatch.setattr(chatbot_backend, "attachment_context", lambda *_args, **_kwargs: "PDF PAGE 2 evidence")
    monkeypatch.setattr(chatbot_backend, "resolve_design_intent_reference", lambda _body: {"revision_id": "rev", "content_hash": "hash", "schema_version": "1.0"})

    def fake_ask(messages, canvas, **kwargs):
        captured["messages"] = messages
        captured["canvas"] = canvas
        captured.update(kwargs)
        return {"mode": "architecture", "architecture": {"components": [], "connections": []}}

    monkeypatch.setattr(chatbot_backend.architecture_service, "ask_llm_for_architecture", fake_ask)
    monkeypatch.setattr(chatbot_backend, "_attach_timing", lambda *_args, **_kwargs: None)
    app = Flask(__name__)
    app.register_blueprint(chatbot_backend.chatbot_bp, url_prefix="/api")
    response = app.test_client().post("/api/architecture/chat", json={
        "messages": [{"role": "user", "content": "Revise the battery."}],
        "canvas": {"nodes": [], "edges": []},
        "current_architecture": {"title": "Existing"},
        "architecture_operation": "revise",
        "attachments": [{"id": "file_a"}],
    })
    assert response.status_code == 200
    assert captured["messages"] == [{"role": "user", "content": "Revise the battery."}]
    assert captured["evidence_context"] == "PDF PAGE 2 evidence"
    assert captured["architecture_operation"] == "revise"


def test_unparented_inference_is_not_attached_to_all_historical_requirements():
    import chatbot_backend

    previous = chatbot_backend.commit_design_intent_revision(
        chatbot_backend.create_design_intent_revision(
            "parent_scope_project",
            ["m1"],
            [
                {"id": "req_power", "statement": "Use battery power.", "subject": "power", "source_message_ids": ["m1"]},
                {"id": "req_mass", "statement": "Stay under 2 kg.", "subject": "mass", "source_message_ids": ["m1"]},
            ],
        )
    )
    data = {
        "project_id": "parent_scope_project",
        "previous_design_intent_revision": previous,
        "source_message_ids": ["m2"],
    }
    extraction = {
        "requirements": [{
            "id": "req_inferred_unrelated",
            "statement": "Add cloud telemetry.",
            "subject": "communication",
            "inference_kind": "implied",
            "inference_reason": "Model speculation.",
        }],
    }
    revision = chatbot_backend._commit_extracted_design_intent(
        data,
        extraction,
        [{"id": "m2", "role": "user", "content": "What is the current status?"}],
        [],
    )
    assert all(item.get("id") != "obl_req_inferred_unrelated" for item in revision["derived_obligations"])


def test_design_intent_extraction_uses_dedicated_budget(monkeypatch):
    import chatbot_backend

    captured = {}

    def fake_call(**kwargs):
        captured.update(kwargs)
        return '{"requirements":[],"constraints":[],"prohibitions":[],"preferences":[],"assumptions":[],"unresolved_decisions":[],"architecture_decision_slots":[],"selected_decisions":[],"verification_obligations":[],"required_domain_roles":[],"operations":[]}'

    monkeypatch.setattr(chatbot_backend, "call_llm_json", fake_call)
    monkeypatch.setattr(chatbot_backend, "CHAT_DESIGN_INTENT_MAX_TOKENS", 11000)
    chatbot_backend.extract_requirements_from_chat(
        "Design a battery-powered controller.",
        return_design_intent=True,
    )
    assert captured["max_tokens"] == 11000
    assert captured["purpose"] == "chat_design_intent_extraction"


def test_truncated_retry_preserves_authority_and_does_not_cap_topology():
    prompt = service.build_truncated_json_retry_prompt(
        [{"role": "user", "content": "Design a complex robot."}],
        {"nodes": [], "edges": []},
        {"explicit_requirements": [{"id": "req_a", "statement": "Use two cameras."}]},
        authoritative_prompt="LOCKED DESIGN INTENT rev_123 with EXISTING ARCHITECTURE inventory",
    )
    assert "LOCKED DESIGN INTENT rev_123" in prompt
    assert "EXISTING ARCHITECTURE inventory" in prompt
    assert "Do not use fixed component/material/connection caps" in prompt
    assert "max 8 components" not in prompt
    assert "max 12 connections" not in prompt


def test_forward_compatible_evidence_and_traceability_are_not_stripped():
    parsed = {
        "mode": "architecture",
        "message": "ok",
        "questions": [],
        "architecture": {
            "title": "Controller",
            "summary": "summary",
            "difficulty": "Intermediate",
            "estimated_build_time": "2 days",
            "assumptions": [],
            "materials": [{
                "id": "mcu_part",
                "name": "MCU module",
                "category": "Controller",
                "quantity": 1,
                "required": True,
                "exact_part": "Proposed module",
                "why": "Control",
                "notes": "",
                "evidence": [{"source": "uploaded_datasheet"}],
                "traceability_paths": [{"requirement_id": "req_control"}],
            }],
            "components": [{
                "id": "mcu",
                "label": "MCU",
                "type": "Controller",
                "layer": "electrical",
                "role": "controller",
                "part_id": "mcu_part",
                "voltage": "3.3 V logic",
                "interfaces": [],
                "pins": [],
                "evidence_state": "proposed",
                "decision_ids": ["decision_mcu"],
                "traceability_paths": [{"requirement_id": "req_control"}],
            }],
            "connections": [],
            "workflow_steps": [],
            "validation_requirements": [],
            "safety_notes": [],
            "next_steps": [],
            "decisions": [{"id": "decision_mcu", "summary": "Select MCU architecture"}],
        },
    }
    stripped = service.strip_unsupported_schema_keys(deepcopy(parsed))
    assert stripped["architecture"]["materials"][0]["evidence"]
    assert stripped["architecture"]["components"][0]["decision_ids"] == ["decision_mcu"]
    assert service.validate_raw_architecture_schema(stripped) == []


def test_revision_prompt_preserves_existing_decisions_and_evidence():
    prompt = service.build_architecture_prompt(
        [{"role": "user", "content": "Increase runtime to four hours."}],
        {"nodes": [], "edges": []},
        planning_context={
            "explicit_requirements": [{"id": "req_runtime", "statement": "Runtime >= 4 hours."}],
            "derived_obligations": [],
            "constraints": [],
            "prohibitions": [],
            "verification_obligations": [],
            "required_domain_roles": [],
        },
        existing_architecture={
            "title": "Robot revision 2",
            "components": [{
                "id": "mcu",
                "label": "Motor MCU",
                "type": "Controller",
                "role": "controller",
                "part_id": "mcu_part",
                "verification_status": "document_supported",
                "evidence_ids": ["evidence_mcu"],
                "decision_ids": ["decision_mcu"],
            }],
            "materials": [{
                "id": "mcu_part",
                "name": "MCU module",
                "verification_status": "document_supported",
                "evidence_ids": ["evidence_mcu"],
            }],
            "connections": [],
            "decisions": [{
                "id": "decision_mcu",
                "summary": "Keep the real-time MCU",
                "rationale": "Preserves motor-loop isolation",
                "requirement_ids": ["req_safety"],
                "affected_ids": ["mcu"],
            }],
            "evidence": [{
                "id": "evidence_mcu",
                "claim": "MCU logic is 3.3 V",
                "status": "document_supported",
                "source_type": "datasheet",
            }],
        },
        architecture_operation="revise",
    )
    assert '"id":"decision_mcu"' in prompt
    assert '"id":"evidence_mcu"' in prompt
    assert '"verification_status":"document_supported"' in prompt
