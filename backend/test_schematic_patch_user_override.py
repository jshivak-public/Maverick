from copy import deepcopy

import schematic_patch as patch_module


def _state():
    return {
        "schematicRevision": 3,
        "architectureSourceRevision": 2,
        "schematicParts": [
            {
                "id": "u1",
                "label": "Controller",
                "pins": [{"number": "1", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"}],
            }
        ],
        "traces": [],
    }


def _program():
    return {
        "schema_version": "1.0",
        "command_type": "patch",
        "request_id": "unsafe-user-choice",
        "base_schematic_revision": 3,
        "base_architecture_revision": 2,
        "intent_summary": "Make an explicitly user-approved validation regression.",
        "affected_part_ids": ["u1"],
        "affected_net_ids": [],
        "operations": [{
            "operation_id": "rename-u1",
            "op": "update_part_property",
            "atomic_group_id": "g1",
            "reason": "Exercise explicit user override.",
            "expected_schematic_revision": 3,
            "architecture_source_revision": 2,
            "evidence_ids": [],
            "approval_required": True,
            "preconditions": [],
            "expected_result": {},
            "part_id": "u1",
            "property": "userLabel",
            "value": "Unsafe test",
        }],
    }


def test_structural_regression_requires_explicit_override_and_can_then_commit(monkeypatch):
    original = _state()

    def fake_validate(candidate, _source_graph=None):
        changed = any(part.get("userLabel") == "Unsafe test" for part in candidate.get("schematicParts", []))
        blocker_count = 1 if changed else 0
        return {
            "status": "needs_structural_fix" if changed else "structurally_complete",
            "counts": {"structural_blockers": blocker_count, "verification": 0},
            "issues": ([{"id": "test", "severity": "structural_blockers", "message": "Synthetic blocker"}] if changed else []),
        }

    monkeypatch.setattr(patch_module, "validate_schematic_state", fake_validate)
    preview = patch_module.preview_patch(original, _program(), 3, 2)
    assert preview["status"] == "unsafe_preview"
    assert preview["safe_to_apply"] is False

    blocked = patch_module.apply_patch(
        original,
        _program(),
        3,
        2,
        preview_fingerprint=preview["preview_fingerprint"],
        user_approved=True,
    )
    assert blocked["ok"] is False
    assert blocked["status"] == "unsafe_requires_user_override"
    assert original == _state()

    committed = patch_module.apply_patch(
        original,
        _program(),
        3,
        2,
        preview_fingerprint=preview["preview_fingerprint"],
        user_approved=True,
        allow_unsafe=True,
    )
    assert committed["ok"] is True
    assert committed["status"] == "committed_with_user_override"
    assert committed["user_override"] is True
    assert committed["schematic_revision_after"] == 4
    assert committed["history_record"]["user_override"] is True
    assert committed["schematic_state"]["userValidationOverrides"][-1]["structural_blocker_delta"] == 1
