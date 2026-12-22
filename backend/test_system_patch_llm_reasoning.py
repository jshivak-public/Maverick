from __future__ import annotations

import json

import system_patch as system_patch_module
from test_system_patch import rover_architecture


def test_hybrid_change_preview_invokes_llm_and_keeps_patch_schema_grounded(monkeypatch):
    calls = {"count": 0}

    def fake_llm(*args, **kwargs):
        calls["count"] += 1
        context = json.loads(kwargs["user_prompt"])
        assert context["request"]["target_requirement_ids"] == ["req_payload"]
        assert context["deterministic_seed"]["changes"]
        return json.dumps({
            "changes": [
                {
                    "id": "llm_mount_envelope",
                    "domain": "mechanical",
                    "target_ids": ["mechanical_chassis"],
                    "impact_type": "rating_recheck",
                    "field": "specifications.motor_mount_envelope_status",
                    "before": None,
                    "after": "recheck_required",
                    "summary": "Recheck the motor-mount envelope after drivetrain selection.",
                    "rationale": "A higher payload may require a physically larger motor or gearbox, while the exact selection is unresolved.",
                    "caused_by": ["req_payload"],
                    "preserves": ["req_runtime"],
                    "confidence": 0.84,
                    "requires_user_decision": False,
                    "verification_required": True,
                    "artifact_impacts": ["mechanical_specification", "bom"],
                },
                {
                    "id": "invented_target",
                    "domain": "electrical",
                    "target_ids": ["component_that_does_not_exist"],
                    "impact_type": "required_change",
                    "summary": "Invent a component.",
                    "rationale": "This must be rejected because its target is not in the project.",
                    "caused_by": ["req_payload"],
                    "preserves": [],
                    "confidence": 1,
                    "requires_user_decision": False,
                    "verification_required": False,
                    "artifact_impacts": ["schematic"],
                },
            ],
            "unresolved_questions": ["Confirm the selected motor and gearbox mounting envelope."],
            "warnings": ["The budget may be at risk after drivetrain selection."],
            "confidence": 0.86,
            "risk_level": "high",
        })

    monkeypatch.setattr(system_patch_module, "call_llm_json", fake_llm)
    result = system_patch_module.preview_requirement_change(
        rover_architecture(),
        "Increase the payload from 20 pounds to 40 pounds while keeping the two-hour runtime.",
        current_revision=12,
        reasoning_mode="hybrid_llm",
    )

    assert calls["count"] == 1
    assert result["ok"] is True
    assert result["impact_analysis"]["reasoning"]["source"] == "hybrid_llm"
    ids = {item["id"] for item in result["impact_analysis"]["changes"]}
    assert "llm_mount_envelope" in ids
    assert "invented_target" not in ids
    assert result["patch_validation"]["valid"] is True


def test_hybrid_change_preview_falls_back_without_blocking_patch(monkeypatch):
    monkeypatch.setattr(
        system_patch_module,
        "call_llm_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("provider unavailable")),
    )
    result = system_patch_module.preview_requirement_change(
        rover_architecture(),
        "Make it carry 40 pounds without losing battery life.",
        current_revision=12,
        reasoning_mode="hybrid_llm",
    )
    assert result["ok"] is True
    assert result["impact_analysis"]["reasoning"]["source"] == "deterministic_fallback"
    assert result["patch_validation"]["valid"] is True
