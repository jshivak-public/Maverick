from chatbot_backend import _normalize_extracted_requirements, _requirement_identity


def test_normalizes_implied_chat_requirement_as_proposed_user_derived():
    result = _normalize_extracted_requirements([
        {
            "title": "Outdoor operation",
            "statement": "The product must operate outdoors.",
            "subject": "operating_environment",
            "operator": "includes",
            "value": "outdoor",
            "unit": "none",
            "inference_kind": "implied",
            "inference_reason": "The user requested open-field operation.",
            "confidence": 0.78,
        }
    ])
    assert len(result) == 1
    requirement = result[0]
    assert requirement["status"] == "proposed"
    assert requirement["source"] == "user"
    assert requirement["provenance"] == "user_derived"
    assert requirement["inferred"] is True
    assert requirement["confidence"] < 0.9


def test_deduplicates_against_existing_typed_requirement():
    existing = [{
        "statement": "Operate for two hours",
        "subject": "operating_runtime",
        "operator": ">=",
        "value": 2,
        "unit": "hour",
    }]
    result = _normalize_extracted_requirements([
        {
            "statement": "Two hour operating runtime",
            "subject": "operating_runtime",
            "operator": ">=",
            "value": 2,
            "unit": "hour",
            "inference_kind": "explicit",
        }
    ], existing)
    assert result == []
    assert _requirement_identity(existing[0]) == "operating_runtime|>=|2|hour"


def test_requirement_extraction_route_returns_committed_revision(monkeypatch):
    from flask import Flask
    import chatbot_backend

    expected = [{
        "id": "req_chat_test",
        "title": "Outdoor operation",
        "statement": "The product must operate outdoors.",
        "subject": "operating_environment",
        "operator": "includes",
        "value": "outdoor",
        "unit": "none",
        "status": "proposed",
        "source": "user",
        "provenance": "user_derived",
        "inferred": False,
        "inference_kind": "explicit",
    }]
    monkeypatch.setattr(chatbot_backend, "extract_requirements_from_chat", lambda *_args, **_kwargs: expected)
    app = Flask(__name__)
    app.register_blueprint(chatbot_backend.chatbot_bp)

    response = app.test_client().post("/api/idea/requirements/extract", json={
        "latest_message": "Build it for open-field use.",
        "conversation": [{"id": "message_1", "role": "user", "content": "Build it for open-field use."}],
        "source_message_ids": ["message_1"],
        "existing_requirements": [],
        "project_id": "chat_test_project",
    })

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["ok"] is True
    assert payload["requirements"] == expected
    assert payload["design_intent_revision"]["coverage_report"]["valid"] is True
    assert payload["design_intent_revision"]["explicit_requirements"][0]["id"] == "req_chat_test"

