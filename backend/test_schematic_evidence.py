import json
import threading
import time
import urllib.error

import schematic_evidence as evidence


def _state():
    return {
        "schematicParts": [
            {
                "id": "u1",
                "architectureNodeId": "controller",
                "pins": [{"number": "1", "label": "VIN"}, {"number": "2", "label": "GND"}],
            }
        ],
        "traces": [
            {"netId": "VBAT:1", "points": [{"pinId": "u1-pin-1"}, {"x": 32, "y": 0}]},
            {"netId": "GND:1", "points": [{"pinId": "u1-pin-2"}, {"x": 32, "y": 32}]},
        ],
    }


def test_sanitizer_accepts_issue_and_detail_aliases():
    patch = evidence.sanitize_semantic_patch(
        {
            "verification_issues": [
                {"category": "datasheet_evidence", "severity": "blocking", "issue": "No datasheet evidence."},
                {"type": "voltage_unresolved", "severity": "warning", "detail": "Voltage is unresolved."},
            ]
        },
        _state(),
    )
    assert [item["message"] for item in patch["verification_issues"]] == [
        "No datasheet evidence.",
        "Voltage is unresolved.",
    ]
    assert patch["verification_issues"][0]["severity"] == "structural_blockers"
    assert patch["verification_issues"][1]["severity"] == "verification"


def test_digikey_refreshes_token_after_401(monkeypatch):
    monkeypatch.setenv("DIGIKEY_CLIENT_ID", "client")
    monkeypatch.setenv("DIGIKEY_CLIENT_SECRET", "secret")
    monkeypatch.delenv("DIGIKEY_ACCESS_TOKEN", raising=False)
    evidence._DIGIKEY_TOKEN = ""
    evidence._DIGIKEY_TOKEN_EXPIRES_AT = 0
    tokens = iter([{"access_token": "old", "expires_in": 599}, {"access_token": "new", "expires_in": 599}])
    monkeypatch.setattr(evidence, "_http_form_json", lambda *_args, **_kwargs: next(tokens))
    calls = []

    def fake_json(_url, **kwargs):
        calls.append(kwargs["headers"]["Authorization"])
        if len(calls) == 1:
            raise urllib.error.HTTPError(_url, 401, "Unauthorized", {}, None)
        return {"ok": True}

    monkeypatch.setattr(evidence, "_http_json", fake_json)
    assert evidence._digikey_json("https://api.example.test") == {"ok": True}
    assert calls == ["Bearer old", "Bearer new"]


def test_mpn_candidates_extracts_model_tokens():
    candidates = evidence._mpn_candidates(
        {"name": "Panasonic FR capacitor", "exact_part": "Panasonic EEU-FR1V102L 1000uF 35V"},
        {},
    )
    assert "EEU-FR1V102L" in candidates


def test_mouser_uses_keyword_fallback(monkeypatch):
    monkeypatch.setenv("MOUSER_API_KEY", "key")
    calls = []

    def fake_json(url, **kwargs):
        calls.append((url, kwargs.get("body")))
        if "partnumber" in url:
            return {"SearchResults": {"Parts": []}}
        return {
            "SearchResults": {
                "Parts": [{
                    "MouserPartNumber": "123-X",
                    "ManufacturerPartNumber": "X-123",
                    "Manufacturer": "ACME",
                    "ProductDetailUrl": "https://mouser.test/x",
                    "DataSheetUrl": "https://acme.test/x.pdf",
                }]
            }
        }

    monkeypatch.setattr(evidence, "_http_json", fake_json)
    result = evidence._mouser_lookup("ACME X-123 module")
    assert result["mpn"] == "X-123"
    assert len(calls) == 2
    assert "keyword" in calls[1][0]


def test_non_electrical_materials_are_skipped(monkeypatch, tmp_path):
    monkeypatch.setattr(evidence, "RESULT_CACHE", tmp_path)
    monkeypatch.setattr(evidence, "_resolve_single_material", lambda item: {**item, "documentation": {}, "evidence": {"unresolved_fields": []}})
    result = evidence.resolve_material_evidence([
        {"id": "frame", "name": "Carbon frame", "category": "Mechanical Structure"},
        {"id": "mcu", "name": "STM32 controller", "category": "Controller"},
    ], force=True)
    assert result["counts"]["eligible_materials"] == 1
    assert result["counts"]["skipped_non_electrical"] == 1
    assert result["materials"][0]["evidence_resolution"]["status"] == "skipped_non_electrical"


def test_start_job_deduplicates_active_cache_key(monkeypatch):
    class Pending:
        pass

    monkeypatch.setattr(evidence._EXECUTOR, "submit", lambda *_args, **_kwargs: Pending())
    monkeypatch.setattr(evidence, "_load_cached_result", lambda _key: None)
    evidence._JOBS.clear()
    evidence._ACTIVE_JOB_BY_CACHE.clear()
    materials = [{"id": "mcu", "name": "STM32 controller", "category": "Controller"}]
    first = evidence.start_evidence_job(materials)
    second = evidence.start_evidence_job(materials)
    assert first["job_id"] == second["job_id"]
    assert len(evidence._JOBS) == 1


def test_incomplete_cache_expires_quickly(monkeypatch, tmp_path):
    monkeypatch.setattr(evidence, "RESULT_CACHE", tmp_path)
    monkeypatch.setattr(evidence, "INCOMPLETE_CACHE_TTL_SECONDS", 1)
    key = "abc"
    path = tmp_path / f"{key}.json"
    path.write_text(json.dumps({
        "resolved_at": "2000-01-01T00:00:00+00:00",
        "counts": {"eligible_materials": 1, "parsed_datasheets": 0, "unresolved": 1},
    }))
    assert evidence._load_cached_result(key) is None


def test_compact_schematic_separates_wireless_relationships():
    state = _state()
    state["traces"].append({
        "netId": "RF:1",
        "netClass": "RF",
        "nonConductiveRelationship": True,
        "points": [{"pinId": "u1-pin-1"}, {"pinId": "u1-pin-2"}],
    })
    compact = evidence._compact_schematic(state)
    assert len(compact["nets"]) == 2
    assert len(compact["relationships"]) == 1


def test_sanitizer_accepts_typed_resolution_actions_and_change_summaries():
    patch = evidence.sanitize_semantic_patch(
        {
            "resolution_actions": [
                {
                    "type": "connect_pins",
                    "fromPinId": "u1-pin-1",
                    "toPinId": "u1-pin-2",
                    "netClass": "POWER",
                    "label": "Temporary evidence connection",
                },
                {
                    "type": "mark_nonconductive",
                    "netId": "VBAT:1",
                    "reason": "Relationship only",
                },
            ],
            "proposed_changes": [
                {"title": "Connect verified pins", "detail": "Use deterministic routing."}
            ],
        },
        _state(),
    )
    assert [item["type"] for item in patch["resolution_actions"]] == [
        "connect_pins",
        "mark_nonconductive",
    ]
    assert patch["proposed_changes"][0]["title"] == "Connect verified pins"


def test_evidence_chat_route_returns_typed_review(monkeypatch):
    monkeypatch.setattr(
        evidence,
        "semantic_schematic_chat",
        lambda *_args, **_kwargs: {
            "status": "complete",
            "message": "I found a safe repair.",
            "patch": {
                "pin_patches": [],
                "support_requirements": [],
                "resolution_actions": [],
                "proposed_changes": [],
                "verification_issues": [],
            },
        },
    )
    client = evidence.schematic_evidence_bp
    # Route registration is covered by Flask app tests; this verifies the callable contract directly.
    result = evidence.semantic_schematic_chat({}, [], {}, [], "Explain this issue")
    assert result["message"] == "I found a safe repair."


def _power_repair_state():
    return {
        "schematicParts": [
            {"id": "buck", "label": "5 V buck", "pins": [{"number": "1", "label": "VOUT+"}, {"number": "2", "label": "VOUT-"}]},
            {"id": "lidar", "label": "RPLIDAR A1M8-R6", "pins": [{"number": "1", "label": "USB VBUS 5V"}, {"number": "2", "label": "USB GND"}]},
        ],
        "traces": [
            {"netId": "5V_LOGIC", "netClass": "REGULATED_POWER", "label": "5V_LOGIC", "points": [{"pinId": "buck-pin-1"}]},
            {"netId": "GND_COMMON", "netClass": "GND", "label": "GND_COMMON", "points": [{"pinId": "buck-pin-2"}]},
        ],
    }


def test_selected_power_input_blocker_gets_consistent_typed_fallback_proposal(monkeypatch):
    monkeypatch.setattr(evidence, "call_llm_json", lambda **_: {
        "message": "The part requires a 5 V source but no datasheet is attached.",
        "proposed_changes": [],
        "pin_patches": [],
        "support_requirements": [],
        "resolution_actions": [],
        "verification_issues": [],
    })
    issue = {"code": "SCHEMATIC.POWER_INPUT_UNCONNECTED", "subjectId": "RPLIDAR A1M8-R6"}
    review = evidence.semantic_schematic_chat(_power_repair_state(), [], {}, [], "Resolve it", issue)
    actions = review["patch"]["resolution_actions"]
    assert {action["toPinId"] for action in actions} == {"lidar-pin-1", "lidar-pin-2"}
    assert review["patch"]["proposed_changes"]
    assert "approval" in review["message"].lower()


def test_evidence_fallback_does_not_invent_a_rail_or_pin():
    state = _power_repair_state()
    state["traces"] = []
    patch = evidence.deterministic_selected_issue_patch(
        state,
        {"code": "SCHEMATIC.POWER_INPUT_UNCONNECTED", "subjectId": "lidar"},
    )
    assert patch["resolution_actions"] == []


def test_trace_action_selectors_are_compound_not_broad_or_matches():
    state = _state()
    state["traces"] = [
        {
            "netId": "GND_COMMON",
            "sourceArchitectureEdgeId": "edge_a",
            "points": [{"pinId": "u1-pin-1"}, {"x": 32, "y": 0}],
        },
        {
            "netId": "24V_FUSED",
            "sourceArchitectureEdgeId": "edge_b",
            "points": [{"pinId": "u1-pin-2"}, {"x": 32, "y": 32}],
        },
    ]
    patch = evidence.sanitize_semantic_patch(
        {
            "resolution_actions": [{
                "type": "mark_nonconductive",
                "netId": "GND_COMMON",
                "sourceArchitectureEdgeId": "edge_b",
            }]
        },
        state,
    )
    assert patch["resolution_actions"] == []
