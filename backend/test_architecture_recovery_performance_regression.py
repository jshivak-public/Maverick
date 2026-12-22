from __future__ import annotations

from copy import deepcopy
import time

from architecture.electronic_model import graph_fingerprint
from architecture.repair_guard import AUTOMATED_REPAIR_EXHAUSTED, RecoveryContext
from architecture import service


def _architecture(*, to_pin="RX", history_size=0):
    return {
        "components": [
            {
                "id": "fc",
                "label": "Flight controller",
                "component_type": "controller",
                "interfaces": [
                    {"id": "uart_tx", "signal": "TX", "direction": "output"},
                ],
            },
            {
                "id": "gps",
                "label": "GPS",
                "component_type": "sensor",
                "interfaces": [
                    {"id": "uart_rx", "signal": "RX", "direction": "input"},
                ],
            },
        ],
        "connections": [
            {
                "id": "uart_link",
                "from": "fc",
                "to": "gps",
                "from_pin": "TX",
                "to_pin": to_pin,
                "wire_kind": "data",
                "protocol": "uart",
            },
        ],
        "materials": [],
        "generation_repair_history": [
            {"attempt": index, "blob": "x" * 2000}
            for index in range(history_size)
        ],
        "display_graph": {"nodes": [{"id": "fc", "x": 1, "y": 2}]},
    }


def test_semantic_fingerprint_changes_when_connection_endpoint_changes_without_id_change():
    good = _architecture(to_pin="RX")
    bad = _architecture(to_pin="TX")
    assert good["connections"][0]["id"] == bad["connections"][0]["id"]
    assert graph_fingerprint(good) != graph_fingerprint(bad)


def test_semantic_fingerprint_ignores_recovery_and_render_history():
    lean = _architecture(history_size=0)
    noisy = _architecture(history_size=30)
    noisy["display_graph"] = {"nodes": [{"id": "fc", "x": 999, "y": 999}]}
    noisy["validation_elapsed_seconds"] = 45.0
    assert graph_fingerprint(lean) == graph_fingerprint(noisy)


def test_authoritative_validation_cache_reuses_same_semantic_graph(monkeypatch):
    calls = {"gate": 0}

    monkeypatch.setattr(service, "collect_pre_gate_architecture_issues", lambda _result: [])

    def fake_gate(result, _issues, messages=None):
        calls["gate"] += 1
        value = deepcopy(result)
        architecture = value["architecture"]
        architecture["structural_blockers"] = []
        return value

    monkeypatch.setattr(service, "apply_design_gate", fake_gate)
    cache = {}
    candidate = {"mode": "architecture", "architecture": _architecture(history_size=20)}

    first, first_blockers = service.validate_and_gate_architecture(
        candidate,
        [{"role": "user", "content": "Build it."}],
        validation_cache=cache,
    )
    second_candidate = deepcopy(candidate)
    second_candidate["architecture"]["generation_repair_history"].append({"attempt": 99, "blob": "y" * 5000})
    second, second_blockers = service.validate_and_gate_architecture(
        second_candidate,
        [{"role": "user", "content": "Build it."}],
        validation_cache=cache,
    )

    assert calls["gate"] == 1
    assert first_blockers == second_blockers == []
    assert second["architecture"]["validation_cache_hit"] is True


def test_validation_projection_does_not_send_recovery_history_into_gate(monkeypatch):
    observed = {}
    monkeypatch.setattr(service, "collect_pre_gate_architecture_issues", lambda _result: [])

    def fake_gate(result, _issues, messages=None):
        observed["has_history"] = "generation_repair_history" in result["architecture"]
        observed["has_display"] = "display_graph" in result["architecture"]
        value = deepcopy(result)
        value["architecture"]["structural_blockers"] = []
        return value

    monkeypatch.setattr(service, "apply_design_gate", fake_gate)
    candidate = {"mode": "architecture", "architecture": _architecture(history_size=50)}
    gated, _ = service.validate_and_gate_architecture(candidate, [])

    assert observed == {"has_history": False, "has_display": False}
    # Runtime history is restored after validation for diagnostics/UI.
    assert len(gated["architecture"]["generation_repair_history"]) == 50


def test_expired_architecture_recovery_deadline_stops_without_another_operation():
    blocker = {
        "id": "UART.MISSING_TX_RX",
        "code": "UART.MISSING_TX_RX",
        "rule_id": "UART.MISSING_TX_RX",
        "severity": "structural_blocker",
        "blocking": True,
        "repairability": "constrained_llm",
        "subject_id": "gps",
        "message": "UART link incomplete",
    }
    candidate = {
        "mode": "architecture",
        "architecture": {
            **_architecture(),
            "structural_blockers": [blocker],
        },
    }
    calls = []
    context = RecoveryContext(
        max_model_calls=10,
        max_regenerations=10,
        max_deterministic_iterations=10,
        max_seconds=0.01,
        started_monotonic=time.monotonic() - 1.0,
    )

    result, issues, history, returned = service.close_architecture_candidate(
        candidate,
        [],
        recovery_context=context,
        constrained_patch=lambda *_args: calls.append("patch"),
        initial_issues=[blocker],
        initial_already_gated=True,
    )

    assert calls == []
    assert returned.recovery_state == AUTOMATED_REPAIR_EXHAUSTED
    assert returned.stop_reason == "architecture_recovery_deadline_exhausted"
    assert any(item.get("status") == "time_budget_exhausted" for item in history)


def test_final_release_reuses_matching_authoritative_validation_report(monkeypatch):
    architecture = _architecture()
    fingerprint = graph_fingerprint(architecture)
    architecture["graph_fingerprint"] = fingerprint
    architecture["electronic_gate_applied"] = True
    architecture["structural_blockers"] = []
    architecture["validation_report"] = {
        "graph_fingerprint": fingerprint,
        "issues": [],
    }
    candidate = {"mode": "architecture", "architecture": architecture}

    def should_not_run(*_args, **_kwargs):
        raise AssertionError("final release should reuse exact-graph validation")

    monkeypatch.setattr(service, "validate_and_gate_architecture", should_not_run)
    reconciled, blockers = service.reconcile_final_release_authority(candidate, messages=[])
    assert blockers == []
    assert reconciled["architecture"]["final_release_validation_reused"] is True
