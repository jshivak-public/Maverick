from __future__ import annotations

import json
from unittest.mock import Mock

from flask import Flask

import chatbot_backend
from architecture import service


def _app():
    app = Flask(__name__)
    app.register_blueprint(chatbot_backend.chatbot_bp, url_prefix="/api")
    return app


def _reference(revision):
    return {
        "design_intent_revision_id": revision["revision_id"],
        "design_intent_content_hash": revision["content_hash"],
        "design_intent_schema_version": revision["schema_version"],
        "design_intent_revision": revision,
    }


def _extract(client, monkeypatch, requirements, *, previous=None, latest="Build a field rover."):
    monkeypatch.setattr(
        chatbot_backend,
        "extract_requirements_from_chat",
        lambda *_args, **_kwargs: requirements,
    )
    payload = {
        "latest_message": latest,
        "conversation": [{"id": "message_1", "role": "user", "content": latest}],
        "source_message_ids": ["message_1"],
        "project_id": "boundary_project",
        "existing_requirements": [],
    }
    if previous is not None:
        payload["previous_design_intent_revision"] = previous
    response = client.post("/api/idea/requirements/extract", json=payload)
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def test_extraction_commits_and_merges_without_promoting_inference(monkeypatch):
    client = _app().test_client()
    first = _extract(client, monkeypatch, [
        {
            "id": "req_field_rover",
            "statement": "The project must be a field rover.",
            "subject": "functional_capability",
            "operator": "supports",
            "value": "field rover",
            "unit": "none",
            "inference_kind": "explicit",
        },
        {
            "id": "req_outdoor_inference",
            "statement": "The rover must tolerate outdoor operation.",
            "subject": "operating_environment",
            "operator": "includes",
            "value": "outdoor",
            "unit": "none",
            "inference_kind": "implied",
            "inferred": True,
            "inference_reason": "Field operation entails outdoor exposure.",
            "confidence": 0.78,
        },
    ])
    revision = first["design_intent_revision"]
    assert revision["coverage_report"]["valid"] is True
    assert {item["id"] for item in revision["explicit_requirements"]} == {"req_field_rover"}
    inferred = next(item for item in revision["derived_obligations"] if item["id"] == "obl_req_outdoor_inference")
    assert inferred["derived_from_requirement_ids"] == ["req_field_rover"]

    second = _extract(client, monkeypatch, [{
        "id": "req_cost_limit",
        "statement": "Project cost must not exceed 500 USD.",
        "subject": "project_cost",
        "operator": "<=",
        "value": 500,
        "unit": "USD",
        "inference_kind": "explicit",
    }], previous=revision, latest="Keep the project at or below $500.")
    merged = second["design_intent_revision"]
    assert {item["id"] for item in merged["explicit_requirements"]} == {
        "req_field_rover", "req_cost_limit",
    }
    assert any(item["id"] == "obl_req_outdoor_inference" for item in merged["derived_obligations"])
    assert merged["revision_id"] != revision["revision_id"]


def test_first_revision_blocks_legacy_requirements_without_current_user_review(monkeypatch):
    client = _app().test_client()
    monkeypatch.setattr(
        chatbot_backend,
        "extract_requirements_from_chat",
        lambda *_args, **_kwargs: [{
            "id": "req_current_request",
            "statement": "The current request is for a field rover.",
            "subject": "functional_capability",
            "operator": "supports",
            "value": "field rover",
            "unit": "none",
            "inference_kind": "explicit",
        }],
    )
    response = client.post("/api/idea/requirements/extract", json={
        "latest_message": "Create a field rover.",
        "conversation": [{"id": "message_current", "role": "user", "content": "Create a field rover."}],
        "source_message_ids": ["message_current"],
        "project_id": "legacy_review_block_project",
        "existing_requirements": [{
            "id": "REQ_LEGACY_WIFI",
            "statement": "The product must include Wi-Fi telemetry.",
            "subject": "communication",
            "operator": "supports",
            "value": "Wi-Fi telemetry",
            "unit": "none",
            # These legacy claims are deliberately strong; none is evidence
            # that the current user accepted the requirement.
            "source": "user",
            "status": "accepted",
            "verification_status": "verified",
            "confidence": 1.0,
        }],
    })

    assert response.status_code == 422
    payload = response.get_json()
    assert payload["ok"] is False
    assert payload["review_required"] is True
    assert payload["error_code"] == "legacy_design_intent_review_required"
    assert payload["pending_existing_requirement_ids"] == ["req_legacy_wifi"]
    assert payload["pending_existing_requirements"] == [{
        "id": "req_legacy_wifi",
        "statement": "The product must include Wi-Fi telemetry.",
        "subject": "communication",
        "priority": "required",
    }]
    assert "accepted_existing_requirement_ids" in payload["error"]
    assert "design_intent_revision" not in payload


def test_current_user_can_explicitly_accept_legacy_requirements_into_first_revision(monkeypatch):
    client = _app().test_client()
    monkeypatch.setattr(
        chatbot_backend,
        "extract_requirements_from_chat",
        lambda *_args, **_kwargs: [{
            "id": "req_current_rover",
            "statement": "The current request is for a field rover.",
            "subject": "functional_capability",
            "operator": "supports",
            "value": "field rover",
            "unit": "none",
            "inference_kind": "explicit",
        }],
    )
    response = client.post("/api/idea/requirements/extract", json={
        "latest_message": "I reviewed req_legacy_wifi and still want it. Create the field rover.",
        "conversation": [{
            "id": "message_accept_legacy",
            "role": "user",
            "content": "I reviewed req_legacy_wifi and still want it. Create the field rover.",
        }],
        "source_message_ids": ["message_accept_legacy"],
        "project_id": "legacy_review_accept_project",
        "accepted_existing_requirement_ids": ["REQ_LEGACY_WIFI"],
        "existing_requirements": [{
            "id": "REQ_LEGACY_WIFI",
            "statement": "The product must include Wi-Fi telemetry.",
            "subject": "communication",
            "operator": "supports",
            "value": "Wi-Fi telemetry",
            "unit": "none",
            "source": "user",
            "status": "accepted",
            "verification_status": "verified",
            "confidence": 1.0,
            "evidence": [{"kind": "legacy_record", "status": "verified"}],
        }],
    })

    assert response.status_code == 200, response.get_data(as_text=True)
    revision = response.get_json()["design_intent_revision"]
    assert revision["coverage_report"]["valid"] is True
    explicit = {item["id"]: item for item in revision["explicit_requirements"]}
    assert set(explicit) == {"req_legacy_wifi", "req_current_rover"}
    accepted = explicit["req_legacy_wifi"]
    assert accepted["status"] == "accepted"
    assert accepted["provenance"] == "user_confirmed_legacy_requirement"
    assert accepted["verification_status"] == "user_confirmed"
    assert accepted["source_message_ids"] == ["message_accept_legacy"]
    acceptance = next(item for item in accepted["evidence"] if item.get("kind") == "user_acceptance")
    assert acceptance["status"] == "user_confirmed"
    assert acceptance["verified"] is False


def test_committed_revision_merge_does_not_reimport_legacy_projection_requirements(monkeypatch):
    client = _app().test_client()
    first = _extract(client, monkeypatch, [{
        "id": "req_committed_rover",
        "statement": "The project must be a rover.",
        "subject": "functional_capability",
        "operator": "supports",
        "value": "rover",
        "unit": "none",
        "inference_kind": "explicit",
    }])
    previous = first["design_intent_revision"]
    monkeypatch.setattr(
        chatbot_backend,
        "extract_requirements_from_chat",
        lambda *_args, **_kwargs: [{
            "id": "req_committed_budget",
            "statement": "Project cost must not exceed 500 USD.",
            "subject": "project_cost",
            "operator": "<=",
            "value": 500,
            "unit": "USD",
            "inference_kind": "explicit",
        }],
    )
    response = client.post("/api/idea/requirements/extract", json={
        "latest_message": "Keep the committed rover under $500.",
        "conversation": [{
            "id": "message_committed_budget",
            "role": "user",
            "content": "Keep the committed rover under $500.",
        }],
        "source_message_ids": ["message_committed_budget"],
        "project_id": "boundary_project",
        "previous_design_intent_revision": previous,
        # This is a compatibility projection, not a second intent authority.
        "existing_requirements": [{
            "id": "req_stale_projection_wifi",
            "statement": "The product must include Wi-Fi.",
            "source": "user",
            "status": "accepted",
        }],
    })

    assert response.status_code == 200, response.get_data(as_text=True)
    revision = response.get_json()["design_intent_revision"]
    assert {item["id"] for item in revision["explicit_requirements"]} == {
        "req_committed_rover", "req_committed_budget",
    }


def test_idea_chat_uses_revision_as_authority_and_latest_question_only_as_focus(monkeypatch):
    client = _app().test_client()
    extracted = _extract(client, monkeypatch, [{
        "id": "req_rover",
        "statement": "The project must be a rover.",
        "subject": "functional_capability",
        "operator": "supports",
        "value": "rover",
        "unit": "none",
        "inference_kind": "explicit",
    }])
    revision = extracted["design_intent_revision"]
    model = Mock(return_value="The committed revision requires a rover.")
    monkeypatch.setattr(chatbot_backend, "call_llm_text", model)
    response = client.post("/api/idea/chat/stream", json={
        **_reference(revision),
        "messages": [{"role": "user", "content": "Which requirements are committed?"}],
    })
    assert response.status_code == 200
    packets = [json.loads(line) for line in response.get_data(as_text=True).splitlines() if line.strip()]
    final = next(item for item in packets if item.get("type") == "final")["data"]
    assert final["design_intent_revision_id"] == revision["revision_id"]
    assert "No unpersisted assumption is authoritative" in final["message"]
    prompt = model.call_args.kwargs["user_prompt"]
    assert "Which requirements are committed?" in prompt
    assert revision["revision_id"] in prompt
    assert "not design authority" in prompt


def test_http_generation_boundaries_reject_missing_and_mismatched_references(monkeypatch):
    client = _app().test_client()
    service_call = Mock(return_value={"architecture": {}})
    monkeypatch.setattr(chatbot_backend.architecture_service, "ask_llm_for_architecture", service_call)

    missing = client.post("/api/architecture/chat", json={
        "messages": [{"role": "user", "content": "Build it."}],
    })
    assert missing.status_code == 400
    assert missing.get_json()["error_code"] == "design_intent_reference_invalid"
    assert service_call.call_count == 0

    stream_missing = client.post("/api/architecture/chat/stream", json={
        "messages": [{"role": "user", "content": "Build it."}],
    })
    assert stream_missing.status_code == 400
    assert stream_missing.get_json()["error_code"] == "design_intent_reference_invalid"

    revision = chatbot_backend.commit_design_intent_revision(
        chatbot_backend.create_design_intent_revision(
            "mismatch_project",
            ["message_mismatch"],
            [{
                "id": "req_mismatch",
                "statement": "The project must provide a status indicator.",
                "subject": "functional_capability",
                "operator": "supports",
                "value": "status indicator",
                "unit": "none",
                "source_message_ids": ["message_mismatch"],
            }],
        )
    )
    mismatch_payload = {
        **_reference(revision),
        "design_intent_content_hash": "0" * 64,
        "messages": [{"role": "user", "content": "Build it."}],
    }
    mismatched = client.post("/api/architecture/chat", json=mismatch_payload)
    assert mismatched.status_code == 409
    assert "does not match" in mismatched.get_json()["error"].lower()
    assert service_call.call_count == 0


def test_service_uses_design_intent_contract_and_skips_independent_planning(monkeypatch):
    revision = chatbot_backend.commit_design_intent_revision(
        chatbot_backend.create_design_intent_revision(
            "service_boundary_project",
            ["message_service"],
            [{
                "id": "req_service_rover",
                "statement": "The project must be a rover.",
                "subject": "functional_capability",
                "operator": "supports",
                "value": "rover",
                "unit": "none",
                "source_message_ids": ["message_service"],
            }],
        )
    )
    planner = Mock(side_effect=AssertionError("independent planning must not run"))
    generation = Mock(return_value=json.dumps({
        "mode": "architecture",
        "message": "generated",
        "questions": [],
        "architecture": {
            "title": "Rover",
            "summary": "Model-authored rover",
            "materials": [],
            "components": [{"id": "controller", "label": "Controller", "type": "Controller"}],
            "connections": [],
            "workflow_steps": [],
            "safety_notes": [],
            "next_steps": [],
            "validation_requirements": [],
        },
    }))
    monkeypatch.setattr(service, "plan_architecture_requirements", planner)
    monkeypatch.setattr(service, "generate_architecture_candidate_text", generation)
    monkeypatch.setattr(service, "validate_and_gate_architecture", lambda result, _messages: (result, []))
    monkeypatch.setattr(service, "run_architecture_closure_cycles", lambda result, _messages, **_kwargs: (result, [], []))
    monkeypatch.setattr(service, "architecture_result_is_fundamentally_incomplete", lambda _result: False)
    monkeypatch.setattr(service, "apply_candidate_release_contract", lambda result, **_kwargs: result)
    monkeypatch.setattr(service, "ENABLE_ARCHITECTURE_QUALITY_GATE", False)
    monkeypatch.setattr(service, "ENABLE_VALIDATION_REPAIR", False)

    progress_messages = []
    result = service.ask_llm_for_architecture(
        [{"role": "user", "content": "This free chat must not become a second authority."}],
        {"nodes": [], "edges": []},
        progress=lambda message, **_metadata: progress_messages.append(str(message)),
        design_intent_revision=revision,
    )
    assert planner.call_count == 0
    assert generation.call_count == 1
    generation_prompt = generation.call_args.args[0]
    assert revision["revision_id"] in generation_prompt
    assert "This free chat must not become a second authority" in generation_prompt
    assert "non-authoritative" in generation_prompt
    assert result["design_intent_revision_id"] == revision["revision_id"]
    assert result["architecture"]["design_intent_content_hash"] == revision["content_hash"]
    authority_log = next(
        message for message in progress_messages
        if message.startswith("Locked DesignIntentRevision ")
    )
    assert revision["revision_id"] in authority_log
    assert revision["content_hash"] in authority_log
    assert revision["schema_version"] in authority_log
