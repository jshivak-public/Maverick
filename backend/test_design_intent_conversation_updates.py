from __future__ import annotations

from flask import Flask

import chatbot_backend


def _app():
    app = Flask(__name__)
    app.register_blueprint(chatbot_backend.chatbot_bp, url_prefix="/api")
    return app


def _post(client, monkeypatch, extraction, *, previous=None, latest="Build the system."):
    monkeypatch.setattr(chatbot_backend, "extract_requirements_from_chat", lambda *_args, **_kwargs: extraction)
    payload = {
        "latest_message": latest,
        "conversation": [{"id": "message_latest", "role": "user", "content": latest}],
        "source_message_ids": ["message_latest"],
        "project_id": "conversation_update_project",
        "existing_requirements": [],
    }
    if previous:
        payload["previous_design_intent_revision"] = previous
    response = client.post("/api/idea/requirements/extract", json=payload)
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def test_typed_delta_preserves_non_requirement_user_authority(monkeypatch):
    client = _app().test_client()
    result = _post(client, monkeypatch, {
        "requirements": [{
            "id": "req_mobile_robot",
            "statement": "The product must be a mobile indoor robot.",
            "subject": "functional_capability",
            "operator": "supports",
            "value": "mobile indoor robot",
            "unit": "none",
            "inference_kind": "explicit",
        }],
        "constraints": [{"id": "constraint_indoor", "statement": "Operation is limited to indoor environments."}],
        "prohibitions": [{"id": "prohibition_wireless_safety", "statement": "Motion safety must not depend on wireless connectivity."}],
        "preferences": [{"id": "preference_usb", "statement": "Prefer USB for nearby processor-to-MCU communication."}],
        "assumptions": [{
            "id": "assumption_ambient",
            "statement": "Use a 25 C nominal indoor ambient for preliminary thermal sizing.",
            "reason": "The user explicitly authorized this preliminary assumption.",
            "confidence": 1.0,
            "status": "accepted",
        }],
        "unresolved_decisions": [{
            "id": "unresolved_wheel_type",
            "question": "Choose skid-steer or independently steered wheels during mechanical design.",
            "reason": "The user intentionally deferred the drivetrain geometry.",
            "options": ["skid_steer", "independent_steering"],
            "blocking": False,
        }],
        "verification_obligations": [{
            "id": "verify_safe_stop",
            "statement": "Verify that loss of the Linux process causes a safe stop.",
            "method": "fault_injection",
            "acceptance_criteria": {"description": "All motor commands reach zero after the defined timeout."},
            "requirement_ids": ["req_mobile_robot"],
            "status": "required",
        }],
        "operations": [],
    })

    revision = result["design_intent_revision"]
    assert revision["coverage_report"]["valid"] is True
    assert [item["id"] for item in revision["constraints"]] == ["constraint_indoor"]
    assert [item["id"] for item in revision["prohibitions"]] == ["prohibition_wireless_safety"]
    assert [item["id"] for item in revision["preferences"]] == ["preference_usb"]
    assert [item["id"] for item in revision["assumptions"]] == ["assumption_ambient"]
    assert [item["id"] for item in revision["unresolved_decisions"]] == ["unresolved_wheel_type"]
    assert any(item["id"] == "verify_safe_stop" for item in revision["verification_obligations"])
    assert result["design_intent_delta"]["prohibitions"][0]["id"] == "prohibition_wireless_safety"


def test_explicit_retraction_removes_authority_and_cascades_derived_records(monkeypatch):
    client = _app().test_client()
    first = _post(client, monkeypatch, {
        "requirements": [
            {
                "id": "req_rover",
                "statement": "The product must be a rover.",
                "subject": "functional_capability",
                "operator": "supports",
                "value": "rover",
                "unit": "none",
                "inference_kind": "explicit",
            },
            {
                "id": "req_wifi",
                "statement": "The rover must provide Wi-Fi telemetry.",
                "subject": "communication",
                "operator": "supports",
                "value": "Wi-Fi telemetry",
                "unit": "none",
                "inference_kind": "explicit",
            },
        ],
        "operations": [],
    })
    previous = first["design_intent_revision"]

    second = _post(client, monkeypatch, {
        "requirements": [],
        "operations": [{
            "operation": "remove",
            "target_type": "explicit_requirement",
            "target_id": "req_wifi",
            "reason": "The user explicitly removed Wi-Fi telemetry.",
        }],
    }, previous=previous, latest="Remove the Wi-Fi telemetry requirement.")

    revision = second["design_intent_revision"]
    assert {item["id"] for item in revision["explicit_requirements"]} == {"req_rover"}
    assert all("req_wifi" not in item.get("derived_from_requirement_ids", []) for item in revision["derived_obligations"])
    assert any(
        item["source_id"] == "message_latest"
        and item["target_id"] == "req_wifi"
        and item["relation"] == "remove"
        for item in revision["source_traceability"]
    )
    assert revision["coverage_report"]["valid"] is True


def test_supersede_operation_replaces_prior_numeric_requirement(monkeypatch):
    client = _app().test_client()
    first = _post(client, monkeypatch, {
        "requirements": [{
            "id": "req_budget",
            "statement": "Project cost must not exceed 500 USD.",
            "subject": "project_cost",
            "operator": "<=",
            "value": 500,
            "unit": "USD",
            "inference_kind": "explicit",
        }],
        "operations": [],
    })

    second = _post(client, monkeypatch, {
        "requirements": [],
        "operations": [{
            "operation": "supersede",
            "target_type": "explicit_requirement",
            "target_id": "req_budget",
            "reason": "The user raised the budget ceiling.",
            "replacement": {
                "id": "req_budget_750",
                "statement": "Project cost must not exceed 750 USD.",
                "subject": "project_cost",
                "operator": "<=",
                "value": 750,
                "unit": "USD",
                "inference_kind": "explicit",
            },
        }],
    }, previous=first["design_intent_revision"], latest="Actually raise the maximum project cost to $750.")

    revision = second["design_intent_revision"]
    assert {item["id"] for item in revision["explicit_requirements"]} == {"req_budget_750"}
    replacement = revision["explicit_requirements"][0]
    assert replacement["value"] == 750
    assert replacement["source_message_ids"] == ["message_latest"]
    assert revision["coverage_report"]["valid"] is True


def test_extractor_can_return_full_delta_without_breaking_requirements_only_callers(monkeypatch):
    monkeypatch.setattr(chatbot_backend, "call_llm_json", lambda **_kwargs: """{
      "requirements": [{
        "id": "req_no_cloud",
        "statement": "The product must operate locally.",
        "subject": "functional_capability",
        "operator": "supports",
        "value": "local operation",
        "unit": "none",
        "inference_kind": "explicit"
      }],
      "prohibitions": [{"id": "prohibition_cloud", "statement": "Do not use cloud connectivity."}],
      "operations": []
    }""")

    requirements_only = chatbot_backend.extract_requirements_from_chat("Operate locally without cloud connectivity.")
    assert [item["id"] for item in requirements_only] == ["req_no_cloud"]

    full_delta = chatbot_backend.extract_requirements_from_chat(
        "Operate locally without cloud connectivity.",
        return_design_intent=True,
    )
    assert [item["id"] for item in full_delta["requirements"]] == ["req_no_cloud"]
    assert [item["id"] for item in full_delta["prohibitions"]] == ["prohibition_cloud"]
