from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import types

try:
    import flask  # noqa: F401
except ModuleNotFoundError:
    flask = types.ModuleType("flask")

    class _Blueprint:
        def __init__(self, *_args, **_kwargs):
            pass

        def route(self, *_args, **_kwargs):
            return lambda fn: fn

    flask.Blueprint = _Blueprint
    flask.jsonify = lambda payload=None, **kwargs: payload if payload is not None else kwargs
    flask.request = types.SimpleNamespace(method="POST", get_json=lambda **_kwargs: {})
    sys.modules["flask"] = flask

try:
    import werkzeug.utils  # noqa: F401
except ModuleNotFoundError:
    werkzeug = types.ModuleType("werkzeug")
    werkzeug_utils = types.ModuleType("werkzeug.utils")
    werkzeug_utils.secure_filename = lambda value: str(value).replace("/", "_").replace("\\", "_")
    werkzeug.utils = werkzeug_utils
    sys.modules["werkzeug"] = werkzeug
    sys.modules["werkzeug.utils"] = werkzeug_utils

BACKEND = Path(__file__).resolve().parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import auditor
from architecture.service import validate_generic_build_readiness


def _rover_architecture():
    payload = json.loads((BACKEND / "fixtures" / "rover_154_architecture.json").read_text(encoding="utf-8"))
    return deepcopy(payload.get("architecture") or payload)


def test_selected_bom_item_with_reference_alternatives_is_not_a_service_blocker():
    architecture = _rover_architecture()
    material = next(item for item in architecture["materials"] if item["id"] == "wire_harness")
    material["selected_status"] = "selected"
    material["alternatives"] = ["Rejected alternate supplier kit"]

    issues = validate_generic_build_readiness({"architecture": architecture, "questions": []})

    assert not any("Unresolved BOM choice: wire_harness" in issue for issue in issues)


def test_frontend_does_not_echo_generated_service_validation_ids_into_chat():
    source = (BACKEND.parent / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "content: `Resolve ${issueCode} for ${subject}.`" not in source
    assert "Resolve ${issueDescription} for ${subject}" in source
    assert "The authoritative validator no longer reports the selected issue" not in source


def test_legacy_service_bom_card_applies_first_pass_selection_and_clears_stale_blocker(monkeypatch):
    architecture = _rover_architecture()
    material = next(item for item in architecture["materials"] if item["id"] == "wire_harness")
    material.update({
        "selected_status": "uncertain",
        "alternatives": ["Rejected alternate supplier kit"],
        "uncertainty": [{
            "field": "bom_item",
            "issue": "Selected material is unresolved and must be chosen before buildability is verified.",
        }],
        "verification_status": "uncertain",
    })
    legacy_issue = {
        "issue_id": "service_validation_1_unresolved_bom_choice_wire_harness_must_be_a_single_selected_item_before_buildability_is_verified",
        "rule_id": "service_validation_1_unresolved_bom_choice_wire_harness_must_be_a_single_selected_item_before_buildability_is_verified",
        "subject_id": "architecture",
        "subject_type": "architecture",
        "severity": "structural_blockers",
        "blocking": True,
        "message": "Unresolved BOM choice: wire_harness must be a single selected item before buildability is verified.",
    }
    payload = {
        "architecture": architecture,
        "issue": legacy_issue,
        "design_revision": 1,
        "existing_evidence": [],
        "attachments": [],
    }
    monkeypatch.setattr(auditor.request, "method", "POST", raising=False)
    monkeypatch.setattr(auditor.request, "get_json", lambda **_kwargs: payload, raising=False)

    response = auditor.auditor_propose_operation_endpoint()

    assert response["ok"] is True
    assert response.get("issue_resolved") is True
    assert response.get("operation") is None
    refreshed_material = next(
        item for item in response["audit_refresh"]["architecture"]["materials"]
        if item["id"] == "wire_harness"
    )
    assert refreshed_material["selected_status"] == "selected"
    assert refreshed_material["provisional_selection"] is True
    assert "provisional first-pass baseline" in response["reason"].lower()
    assert "no architecture edit is needed" not in response["reason"].lower()
    assert "no longer reports" not in str(response).lower()


def test_bom_material_patch_commits_and_clears_the_underlying_choice_state():
    architecture = _rover_architecture()
    material = next(item for item in architecture["materials"] if item["id"] == "wire_harness")
    material.update({
        "selected_status": "uncertain",
        "alternatives": ["Rejected alternate supplier kit"],
        "verification_status": "uncertain",
    })
    raw_issue = {
        "rule_id": "BOM.UNRESOLVED_CHOICE",
        "severity": "verification",
        "category": "bom_selection",
        "subject_type": "material",
        "subject_id": "wire_harness",
        "message": "Resolve the required BOM choice for wire_harness.",
        "required_fields": ["exact_part"],
        "repairability": "deterministic",
        "affected_ids": ["wire_harness"],
    }
    normalized = auditor.normalize_auditor_issue(raw_issue, architecture, 1, [], [])
    operation = auditor.propose_operation(normalized, architecture, 1)
    assert operation is not None

    result = auditor.execute_operation(
        architecture,
        operation,
        design_revision=1,
        issue_category=operation.get("issue_category") or normalized["category"],
        user_approved=True,
        target_issue=normalized,
        require_issue_resolution=True,
    )

    assert result["committed"] is True, result.get("reason")
    updated = next(item for item in result["architecture"]["materials"] if item["id"] == "wire_harness")
    assert updated["selected_status"] == "selected"
    assert auditor._target_issue_remains(result["validation_after"], normalized) is False
