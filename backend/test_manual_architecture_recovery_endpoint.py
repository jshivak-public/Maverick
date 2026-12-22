from __future__ import annotations

from flask import Flask

import auditor


def test_manual_recovery_endpoint_returns_approval_gated_snapshot(monkeypatch):
    issue = {
        "issue_id": "POWER.MISSING_RETURN:logic_supply",
        "rule_id": "POWER.MISSING_RETURN",
        "code": "POWER.MISSING_RETURN",
        "severity": "structural_blocker",
        "blocking": True,
        "subject_id": "logic_supply",
        "message": "Logic supply has no return path.",
        "is_root_cause_representative": True,
    }
    architecture = {
        "architecture_revision": 4,
        "components": [{"id": "logic_supply", "label": "Logic supply"}],
        "connections": [],
    }
    operation = {
        "operation_id": "manual_recovery_4",
        "operation": "replace_architecture_snapshot",
        "proposal_source": "architecture_recovery",
        "approval_required": True,
        "issue_category": "requires_user_decision",
        "expected_design_revision": 4,
        "candidate_architecture": {"architecture_revision": 4, "components": [], "connections": []},
        "candidate_digest": "digest",
        "base_fingerprint": "fingerprint",
    }

    monkeypatch.setattr(auditor, "collect_evidence_records", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(auditor, "attachment_evidence_records", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(auditor, "attachment_context", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(auditor, "audit_architecture", lambda *_args, **_kwargs: {
        "architecture": architecture,
        "issues": [issue],
    })
    monkeypatch.setattr(auditor, "propose_architecture_recovery_option", lambda *_args, **_kwargs: {
        "message": "Validator-proven recovery reduces blockers from 1 to 0.",
        "options": [{
            "id": "recover",
            "label": "Recover architecture",
            "recommended": True,
            "operation": operation,
            "candidate_summary": {
                "before_structural_blockers": 1,
                "after_structural_blockers": 0,
            },
        }],
        "rejected_reasons": [],
    })

    app = Flask(__name__)
    app.register_blueprint(auditor.auditor_bp, url_prefix="/api")
    response = app.test_client().post("/api/auditor/recover-architecture", json={
        "architecture": architecture,
        "design_revision": 4,
    })

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["ok"] is True
    assert payload["status"] == "awaiting_user_approval"
    assert payload["manual_recovery"] is True
    assert payload["decision_request"]["title"] == "Architecture recovery required"
    assert payload["decision_request"]["options"][0]["operation"]["operation"] == "replace_architecture_snapshot"


def test_manual_recovery_promotes_zero_blocker_deterministic_refresh(monkeypatch):
    stale_issue = {
        "issue_id": "POWER.MISSING_RETURN:logic_supply",
        "rule_id": "POWER.MISSING_RETURN",
        "code": "POWER.MISSING_RETURN",
        "severity": "structural_blocker",
        "blocking": True,
        "subject_id": "logic_supply",
        "message": "Stale blocker from the pre-repair graph.",
    }
    source = {
        "architecture_revision": 4,
        "components": [
            {"id": "source", "label": "Source"},
            {"id": "logic_supply", "label": "Logic supply"},
        ],
        "connections": [{"id": "power", "from": "source", "to": "logic_supply"}],
        "structural_blockers": [stale_issue],
    }
    refreshed = {
        **source,
        "connections": [
            {"id": "power", "from": "source", "to": "logic_supply"},
            {"id": "return", "from": "logic_supply", "to": "source"},
        ],
        "structural_blockers": [],
    }
    released = {
        **refreshed,
        "commit_allowed": True,
        "buildable": True,
        "downstream_generation_allowed": True,
        "recovery_state": "CANONICAL_READY",
        "resolution_ledger": [],
    }

    monkeypatch.setattr(auditor, "collect_evidence_records", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(auditor, "attachment_evidence_records", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(auditor, "audit_architecture", lambda *_args, **_kwargs: {
        "architecture": refreshed,
        "issues": [],
        "validation": {"issues": [], "issue_counts": {"structural_blockers": 0}},
    })
    monkeypatch.setattr(
        auditor,
        "_release_zero_blocker_recovery_architecture",
        lambda *_args, **_kwargs: (released, []),
    )

    app = Flask(__name__)
    app.register_blueprint(auditor.auditor_bp, url_prefix="/api")
    response = app.test_client().post("/api/auditor/recover-architecture", json={
        "architecture": source,
        "design_revision": 4,
    })

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["ok"] is True
    assert payload["status"] == "recovered_zero_blockers"
    assert payload["canonical_ready"] is True
    assert payload["architecture"]["structural_blockers"] == []
    assert payload["architecture"]["commit_allowed"] is True
    assert payload["architecture"]["recovery_state"] == "CANONICAL_READY"
