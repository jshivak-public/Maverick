from copy import deepcopy

from architecture import service
from architecture.release_contract import apply_candidate_release_contract


def _clear_candidate():
    return {
        "mode": "architecture",
        "architecture": {
            "title": "Clear candidate",
            "synthesis_mode": "model_authored",
            "topology_author": "maverick_generation_model",
            "components": [
                {"id": "battery", "label": "Battery", "type": "Power Source", "pins": ["VBAT", "GND"]},
                {"id": "load", "label": "Load", "type": "Controller", "pins": ["VIN", "GND"]},
            ],
            "connections": [
                {"id": "pwr", "from": "battery", "to": "load", "from_pin": "VBAT", "to_pin": "VIN", "wire_kind": "power", "label": "VBAT"},
                {"id": "ret", "from": "battery", "to": "load", "from_pin": "GND", "to_pin": "GND", "wire_kind": "power", "label": "GND"},
            ],
            "materials": [],
            "workflow_steps": [],
            "validation_requirements": [],
            "structural_blockers": [],
        },
    }


def test_final_release_reconciliation_replaces_stale_historical_issues(monkeypatch):
    candidate = _clear_candidate()
    stale = [{
        "id": "old_blocker",
        "rule_id": "POWER.MISSING_RETURN",
        "severity": "structural_blocker",
        "blocking": True,
        "subject_id": "load",
        "message": "Historical blocker from the previous graph.",
    }]

    def authoritative_gate(result, _messages=None, **_kwargs):
        gated = deepcopy(result)
        gated["architecture"]["structural_blockers"] = []
        gated["architecture"]["electronic_gate_applied"] = True
        return gated, []

    monkeypatch.setattr(service, "validate_and_gate_architecture", authoritative_gate)
    reconciled, blockers = service.reconcile_final_release_authority(
        candidate,
        historical_issues=stale,
        messages=[{"role": "user", "content": "Build it."}],
    )

    assert blockers == []
    assert reconciled["architecture"]["structural_blockers"] == []


def test_released_candidate_cannot_retain_working_recovery_ledger():
    candidate = _clear_candidate()
    candidate["architecture"].update({
        "resolution_ledger": [{
            "rule_id": "POWER.MISSING_RETURN",
            "blocking": True,
            "resolution_status": "unresolved",
        }],
        "recovery_exhausted": True,
        "recovery_state": "AUTOMATED_REPAIR_EXHAUSTED",
    })

    released = apply_candidate_release_contract(candidate, base_revision=1)
    architecture = released["architecture"]

    assert architecture["commit_allowed"] is True
    assert architecture["structural_blockers"] == []
    assert architecture["resolution_ledger"] == []
    assert architecture["recovery_exhausted"] is False
    assert architecture["recovery_state"] == "CANONICAL_READY"


def test_model_authored_authoritative_preprocess_is_idempotent_for_required_bulk_passive():
    architecture = {
        "synthesis_mode": "model_authored",
        "topology_author": "maverick_generation_model",
        "components": [
            {"id": "battery", "label": "4S battery", "type": "Power Source", "pins": ["VBAT", "GND"]},
            {"id": "esc", "label": "4-in-1 ESC", "type": "Driver", "pins": ["VBAT", "GND"]},
        ],
        "connections": [
            {"id": "battery_esc_vbat", "from": "battery", "to": "esc", "from_pin": "VBAT", "to_pin": "VBAT", "wire_kind": "power", "label": "VBAT"},
            {"id": "battery_esc_gnd", "from": "battery", "to": "esc", "from_pin": "GND", "to_pin": "GND", "wire_kind": "power", "label": "GND"},
        ],
        "materials": [{
            "id": "esc_bulk_cap",
            "name": "Low-ESR ESC input bulk capacitor",
            "exact_part": "1000 uF 35 V low-ESR electrolytic capacitor",
            "required": True,
            "why": "Limits battery lead voltage transients.",
            "notes": "Install across VBAT and GND at the ESC input.",
        }],
    }

    first = service.apply_authoritative_deterministic_architecture_repairs(architecture)
    second = service.apply_authoritative_deterministic_architecture_repairs(first)

    first_ids = sorted(str(item.get("id")) for item in first.get("components", []))
    second_ids = sorted(str(item.get("id")) for item in second.get("components", []))
    first_edges = sorted(str(item.get("id")) for item in first.get("connections", []))
    second_edges = sorted(str(item.get("id")) for item in second.get("connections", []))

    assert first_ids == second_ids
    assert first_edges == second_edges
    assert any("cap" in item_id.lower() for item_id in first_ids)
