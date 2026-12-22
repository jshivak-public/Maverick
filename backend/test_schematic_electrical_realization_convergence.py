from __future__ import annotations

from copy import deepcopy
import json

import pytest

import schematic_generation


PASS_GATES = [
    {"gate_id": gate_id, "status": "pass", "description": gate_id}
    for gate_id in (
        "parts",
        "terminals",
        "support",
        "semantic_netlist",
        "power",
        "logic",
        "calculations",
    )
]


def _architecture():
    return {
        "title": "Convergence fixture",
        "architecture_revision_id": "arch:test:1",
        "components": [
            {"id": "src", "label": "Source", "type": "Power Source", "layer": "power", "pins": ["P", "N"]},
            {"id": "load", "label": "Load", "type": "Controller", "layer": "compute", "pins": ["VIN", "GND"]},
        ],
        "connections": [
            {"id": "power", "from": "src", "to": "load", "from_pin": "P", "to_pin": "VIN", "kind": "power", "label": "VCC"},
            {"id": "return", "from": "src", "to": "load", "from_pin": "N", "to_pin": "GND", "kind": "power", "label": "GND"},
        ],
    }


def _design(
    *,
    revision: int,
    parts_done: int,
    parts_total: int = 5,
    pins_done: int = 0,
    pins_total: int = 12,
    support_done: int = 0,
    support_total: int = 1,
    release: bool = False,
):
    parts_ready = parts_done >= parts_total
    pins_ready = pins_done >= pins_total
    support_ready = support_done >= support_total
    gates = deepcopy(PASS_GATES) if release else [
        {"gate_id": "parts", "status": "pass" if parts_ready else "verification_required", "description": "parts"},
        {"gate_id": "terminals", "status": "pass" if pins_ready else "verification_required", "description": "terminals"},
        {"gate_id": "support", "status": "pass" if support_ready else "verification_required", "description": "support"},
        {"gate_id": "semantic_netlist", "status": "pass" if release else "verification_required", "description": "netlist"},
        {"gate_id": "power", "status": "pass" if release else "verification_required", "description": "power"},
        {"gate_id": "logic", "status": "pass" if release else "verification_required", "description": "logic"},
        {"gate_id": "calculations", "status": "pass" if release else "verification_required", "description": "calculations"},
    ]
    findings = []
    if not parts_ready:
        findings.append({"code": "PART.EXACT_SELECTION_REQUIRED", "severity": "verification", "subject_id": "parts", "message": "Resolve exact parts."})
    elif not pins_ready:
        findings.append({"code": "PHYSICAL_TERMINAL.CATALOG_REQUIRED", "severity": "verification", "subject_id": "pins", "message": "Resolve pins."})
    elif not support_ready:
        findings.append({"code": "SUPPORT.MISSING_COMPONENT", "severity": "blocker", "subject_id": "support", "circuit_block_id": "block:power", "message": "Support incomplete."})
    elif not release:
        findings.append({"code": "ERC.CALCULATION_REQUIRED", "severity": "verification", "subject_id": "erc", "circuit_block_id": "block:power", "message": "ERC incomplete."})
    return {
        "electrical_design_revision_id": f"edr:{revision}",
        "content_hash": f"hash:{revision}:{parts_done}:{pins_done}:{support_done}:{int(release)}",
        "part_resolution_status": "parts_resolved" if parts_ready else "parts_unresolved",
        "parts_ready": parts_ready,
        "part_resolution_summary": {
            "required_component_count": parts_total,
            "resolved_component_count": parts_done,
            "unresolved_component_ids": [f"part:{i}" for i in range(parts_done, parts_total)],
            "evidence_incomplete_component_ids": [],
        },
        "terminal_resolution_status": "terminals_resolved" if pins_ready else "terminals_unresolved",
        "terminal_wiring_ready": pins_ready,
        "terminal_resolution_summary": {
            "resolved_endpoint_count": pins_done,
            "unresolved_endpoint_ids": [f"endpoint:{i}" for i in range(pins_done, pins_total)],
            "decision_endpoint_ids": [],
            "physical_terminal_count": pins_done,
        },
        "support_synthesis_status": "support_resolved" if support_ready else "support_unresolved",
        "support_ready": support_ready,
        "support_synthesis_summary": {
            "required_support_component_count": support_total,
            "unresolved_component_ids": [] if support_ready else ["support:1"],
            "provisional_component_ids": [],
        },
        "semantic_netlist_status": "netlist_resolved" if release else "netlist_partial",
        "semantic_netlist_ready": release,
        "semantic_netlist_summary": {"resolved_net_count": 2 if release else 0},
        "wiring_ready": release,
        "erc_status": "pass" if release else "verification_required",
        "complete_reviewable": release,
        "deterministic_gates": gates,
        "findings": findings,
        "selected_parts": [],
        "physical_terminals": [],
        "semantic_nets": [],
    }


def _logical_plan():
    return {
        "schema_version": "1.0",
        "generation_mode": "logical_projection",
        "parts": [
            {"id": "src", "source_component_ids": ["src"], "symbol_type": "blank_ic"},
            {"id": "load", "source_component_ids": ["load"], "symbol_type": "blank_ic"},
        ],
        "nets": [{
            "id": "logical_vcc",
            "label": "VCC",
            "net_class": "POWER",
            "endpoints": [{"part_id": "src", "pin": "P"}, {"part_id": "load", "pin": "VIN"}],
        }],
        "diagnostics": {},
    }


def _erc_blocked_design(*, revision: int = 1):
    design = _design(
        revision=revision,
        parts_done=5,
        pins_done=12,
        support_done=1,
        release=True,
    )
    design["complete_reviewable"] = False
    design["erc_status"] = "blocked"
    design["electrical_analysis_summary"] = {
        "status": "blocked",
        "deterministic": True,
        "complete_reviewable": False,
    }
    design["deterministic_gates"] = deepcopy(PASS_GATES)
    design["deterministic_gates"][-1]["status"] = "fail"
    design["findings"] = [{
        "id": "finding:erc:overvoltage",
        "code": "ERC.OVERVOLTAGE",
        "severity": "blocker",
        "classification": "blocker",
        "subject_id": "rail:3v3",
        "root_cause_id": "erc:rail:3v3",
        "is_root_cause_representative": True,
        "circuit_block_id": "block:power",
        "message": "Authoritative rail voltage exceeds the selected part rating.",
    }]
    return design


def _compiled_plan(architecture):
    return {
        "schema_version": "1.0",
        "generation_mode": "deterministic_architecture_compiler",
        "parts": deepcopy(_logical_plan()["parts"]),
        "nets": deepcopy(_logical_plan()["nets"]),
        "diagnostics": {},
        "compiled_architecture": deepcopy(architecture),
        "architecture_change_proposals": [],
    }


class FakeDeterministicRealizationProvider:
    """Deterministic endpoint-test provider returning one revision per advance."""

    def __init__(self, states, *, failure_iterations=(), no_op_iterations=()):
        self.states = [deepcopy(state) for state in states]
        self.failure_iterations = set(failure_iterations)
        self.no_op_iterations = set(no_op_iterations)
        self.calls = []
        self.work_items = []

    def advance(self, architecture, action, context):
        call_index = len(self.calls) + 1
        self.calls.append(action)
        if call_index in self.no_op_iterations:
            current = deepcopy(architecture["electrical_design"])
            return current, {
                "action": action,
                "operation_performed": False,
                "provider_failures": [],
            }
        if call_index in self.failure_iterations:
            current = deepcopy(architecture["electrical_design"])
            return current, {
                "action": action,
                "operation_performed": True,
                "provider_failures": [{"operation": action, "error": "transient fake provider failure"}],
            }
        state = deepcopy(self.states[min(call_index - 1, len(self.states) - 1)])
        schematic_generation._sync_electrical_design_into_architecture(architecture, state)
        completed_stages = {
            "hydrate_physical_terminals": [
                {"stage_id": "terminal_allocation", "message": "Allocating required terminals"},
                {"stage_id": "support_synthesis", "message": "Synthesizing support circuits"},
                {"stage_id": "semantic_netlist", "message": "Compiling physical netlist"},
                {"stage_id": "electrical_checks", "message": "Running electrical checks"},
            ],
            "synthesize_support_circuits": [
                {"stage_id": "semantic_netlist", "message": "Compiling physical netlist"},
                {"stage_id": "electrical_checks", "message": "Running electrical checks"},
            ],
            "repair_circuit_block": [
                {"stage_id": "semantic_netlist", "message": "Compiling physical netlist"},
                {"stage_id": "electrical_checks", "message": "Running electrical checks"},
            ],
            "rebuild_local_semantic_netlist": [
                {"stage_id": "electrical_checks", "message": "Running electrical checks"},
            ],
        }.get(action, [])
        return state, {
            "action": action,
            "operation_performed": True,
            "provider_failures": [],
            "completed_stages": completed_stages,
        }


def _install_endpoint_fakes(monkeypatch, provider, initial_design, *, compile_counter=None):
    monkeypatch.setattr(
        schematic_generation,
        "downstream_conversion_projection",
        lambda source, allow_working_architecture=False: (deepcopy(source), "canonical_architecture"),
    )
    monkeypatch.setattr(schematic_generation, "recover_missing_connection_components", lambda architecture: (architecture, []))
    monkeypatch.setattr(schematic_generation, "_logical_projection_schematic_plan", lambda architecture, electrical_design: deepcopy(_logical_plan()))
    monkeypatch.setattr(schematic_generation, "architecture_blockers_for_schematic", lambda architecture: [])
    monkeypatch.setattr(schematic_generation, "electrical_design_matches_architecture", lambda design, architecture: True)

    def fake_advance(
        architecture,
        *,
        action="resolve_primary_parts",
        work_item=None,
        context=None,
        provider=None,
        cancellation_check=None,
        deadline_monotonic=None,
    ):
        provider_fixture.work_items.append(deepcopy(work_item or {}))
        return provider_fixture.advance(architecture, action, context)

    provider_fixture = provider
    monkeypatch.setattr(schematic_generation, "_advance_electrical_realization", fake_advance)

    import schematic_compiler

    def compile_fake(architecture, user_request):
        if compile_counter is not None:
            compile_counter["calls"] += 1
        return _compiled_plan(architecture)

    monkeypatch.setattr(schematic_compiler, "compile_architecture_schematic", compile_fake)
    monkeypatch.setattr(schematic_compiler, "compiler_issues", lambda plan, architecture: [])
    monkeypatch.setenv("SCHEMATIC_COMPILER_INDEPENDENT_REVIEW", "false")
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_ITERATIONS", "8")
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_IDENTICAL_STATES", "2")
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_PROVIDER_FAILURES", "3")
    architecture = _architecture()
    architecture["electrical_design"] = deepcopy(initial_design)
    return architecture


def _post(monkeypatch, architecture):
    class FakeRequest:
        @staticmethod
        def get_json(silent=True):
            return {"architecture": deepcopy(architecture), "user_request": "Create schematic"}

    monkeypatch.setattr(schematic_generation, "request", FakeRequest())
    monkeypatch.setattr(schematic_generation, "stream_with_context", lambda function: function)
    response = schematic_generation.schematic_generate_stream()
    if hasattr(response, "get_data"):
        raw = response.get_data(as_text=True)
    else:
        raw = "".join(response.iterable)
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def test_endpoint_converges_across_four_incomplete_realization_iterations(monkeypatch):
    # Required behavioral sequence:
    # 1) 2/5 parts, 2) 5/5 parts + 0/12 pins, 3) 12/12 pins + support
    # incomplete, 4) support + ERC release gates pass.
    initial = _design(revision=0, parts_done=0)
    provider = FakeDeterministicRealizationProvider([
        _design(revision=1, parts_done=2),
        _design(revision=2, parts_done=5, pins_done=0),
        _design(revision=3, parts_done=5, pins_done=12, support_done=0),
        _design(revision=4, parts_done=5, pins_done=12, support_done=1, release=True),
    ])
    architecture = _install_endpoint_fakes(monkeypatch, provider, initial)

    packets = _post(monkeypatch, architecture)
    final = next(packet for packet in reversed(packets) if packet.get("type") == "final")
    candidates = [packet["data"] for packet in packets if packet.get("type") == "candidate"]

    assert len(provider.calls) == 4
    assert final["data"]["status"] == "complete_reviewable"
    assert final["data"]["can_commit"] is True
    assert final["data"]["canonical"] is True
    assert any(packet.get("type") == "progress" and packet.get("event", {}).get("message", "").startswith("Selecting primary parts") for packet in packets)
    assert any(packet.get("type") == "progress" and packet.get("event", {}).get("message", "").startswith("Resolving physical terminals") for packet in packets)
    for completed_message in (
        "Allocating required terminals",
        "Synthesizing support circuits",
        "Compiling physical netlist",
        "Running electrical checks",
        "Re-checking electrical realization",
        "Electrical realization complete",
    ):
        assert any(
            packet.get("type") == "progress"
            and packet.get("event", {}).get("message") == completed_message
            for packet in packets
        )
    assert all(candidate.get("schematic_plan") for candidate in candidates)
    assert all(candidate.get("canonical") is False and candidate.get("can_commit") is False for candidate in candidates)
    # The stream must not stop after the first incomplete pass.
    recovery_candidates = [candidate for candidate in candidates if candidate.get("electrical_realization_recovery")]
    assert len(recovery_candidates) == 4
    assert recovery_candidates[0]["progress"]["primary_parts"] == {"completed": 2, "total": 5}
    assert recovery_candidates[1]["progress"]["primary_parts"] == {"completed": 5, "total": 5}
    assert recovery_candidates[1]["progress"]["pins_verified"] == {"completed": 0, "total": 12}
    assert recovery_candidates[2]["progress"]["pins_verified"] == {"completed": 12, "total": 12}


def test_fresh_endpoint_bootstraps_required_part_ledger_before_network_scheduler(monkeypatch):
    """Production starts from architecture, not a prebuilt ElectricalDesignRevision.

    This is the regression that the older convergence fixtures missed.  The
    first provider-backed operation must already know N required implementations
    and carry a non-empty one-component target scope; 0/0 must never collapse
    into an unscoped all-component evidence pass.
    """
    provider = FakeDeterministicRealizationProvider([
        _design(
            revision=1,
            parts_done=2,
            parts_total=2,
            pins_done=12,
            support_done=1,
            release=True,
        ),
    ])
    architecture = _install_endpoint_fakes(
        monkeypatch,
        provider,
        _design(revision=0, parts_done=0, parts_total=2),
    )
    architecture.pop("electrical_design", None)

    packets = _post(monkeypatch, architecture)
    final = next(packet["data"] for packet in reversed(packets) if packet.get("type") == "final")
    progress_messages = [
        packet.get("event", {}).get("message", "")
        for packet in packets
        if packet.get("type") == "progress"
    ]

    assert final["status"] == "complete_reviewable"
    assert provider.calls == ["resolve_primary_parts"]
    assert provider.work_items
    assert provider.work_items[0]["action"] == "resolve_primary_parts"
    assert len(provider.work_items[0].get("component_ids") or []) == 1
    assert provider.work_items[0]["component_ids"][0] in {"load", "src"}
    assert any(message.startswith("Selecting primary parts — 0/2") for message in progress_messages)
    assert not any("primary parts — 0/0" in message.casefold() for message in progress_messages)


def test_provider_failure_is_retried_and_can_then_succeed(monkeypatch):
    initial = _design(revision=0, parts_done=0)
    provider = FakeDeterministicRealizationProvider(
        [_design(revision=1, parts_done=5, pins_done=12, support_done=1, release=True)],
        failure_iterations={1},
    )
    # Because the fake's first call fails without consuming a successful state,
    # provide release on the second call too.
    provider.states.append(_design(revision=2, parts_done=5, pins_done=12, support_done=1, release=True))
    architecture = _install_endpoint_fakes(monkeypatch, provider, initial)

    packets = _post(monkeypatch, architecture)
    final = next(packet for packet in reversed(packets) if packet.get("type") == "final")

    assert len(provider.calls) == 2
    assert final["data"]["can_commit"] is True
    recovery_candidate = next(
        packet["data"] for packet in packets
        if packet.get("type") == "candidate"
        and packet["data"].get("electrical_realization_recovery")
        and packet["data"]["electrical_realization_recovery"]["provider_failures"]
    )
    assert recovery_candidate["electrical_realization_recovery"]["provider_failures"][0]["error"] == "transient fake provider failure"


def test_external_evidence_failures_use_bounded_provider_retry_lane(monkeypatch):
    initial = _design(revision=0, parts_done=0)
    provider = FakeDeterministicRealizationProvider(
        [deepcopy(initial), deepcopy(initial), deepcopy(initial)],
        failure_iterations={1, 2, 3},
    )
    architecture = _install_endpoint_fakes(monkeypatch, provider, initial)
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_PROVIDER_FAILURES", "3")

    packets = _post(monkeypatch, architecture)
    final = next(packet for packet in reversed(packets) if packet.get("type") == "final")["data"]

    assert len(provider.calls) == 3
    assert final["automatic_stop"]["category"] == "WAITING_FOR_EXTERNAL_EVIDENCE"
    assert final["automatic_stop"]["reason"] == "provider_failures_exhausted"
    assert final["automatic_stop"]["retry_metadata"]["retryable"] is True
    assert final["canonical"] is False
    assert final["can_commit"] is False


def test_stalled_realization_terminates_safely_and_never_compiles_or_promotes(monkeypatch):
    initial = _design(revision=0, parts_done=2)
    stalled = deepcopy(initial)
    compile_counter = {"calls": 0}
    provider = FakeDeterministicRealizationProvider([stalled, stalled, stalled, stalled])
    architecture = _install_endpoint_fakes(monkeypatch, provider, initial, compile_counter=compile_counter)

    packets = _post(monkeypatch, architecture)
    final = next(packet for packet in reversed(packets) if packet.get("type") == "final")
    candidates = [packet["data"] for packet in packets if packet.get("type") == "candidate"]

    assert len(provider.calls) >= 2
    assert len(provider.calls) < 8
    assert compile_counter["calls"] == 0
    assert final["data"]["can_commit"] is False
    assert final["data"]["canonical"] is False
    assert final["data"]["working_candidate"] is True
    assert final["data"]["schematic_plan"]["nets"]
    assert final["data"]["automatic_stop"]["category"] == "AUTOMATIC_RECOVERY_EXHAUSTED"
    assert final["data"]["automatic_stop"]["reason"] in {
        "identical_meaningful_revision_repeated",
        "identical_real_action_state_repeated",
        "no_measurable_progress_after_real_actions",
    }
    assert final["data"]["automatic_stop"]["actual_actions_attempted"]
    assert final["data"]["automatic_stop"]["remaining_actionable_root_causes"]
    assert all(candidate.get("canonical") is False and candidate.get("can_commit") is False for candidate in candidates)


def test_working_candidate_stays_visible_and_previous_canonical_is_not_replaced(monkeypatch):
    initial = _design(revision=0, parts_done=2)
    provider = FakeDeterministicRealizationProvider([deepcopy(initial), deepcopy(initial), deepcopy(initial)])
    architecture = _install_endpoint_fakes(monkeypatch, provider, initial)

    packets = _post(monkeypatch, architecture)
    candidates = [packet["data"] for packet in packets if packet.get("type") == "candidate"]
    final = next(packet for packet in reversed(packets) if packet.get("type") == "final")["data"]

    assert len(candidates) >= 3  # initial projection + repeated recovery snapshots
    assert all(candidate["schematic_plan"]["nets"] == _logical_plan()["nets"] for candidate in candidates)
    assert final["schematic_plan"]["nets"] == _logical_plan()["nets"]
    assert final["canonical"] is False
    assert final["can_commit"] is False
    assert "previous canonical schematic is preserved" in final["message"]


def test_user_decision_stops_without_automatic_retry(monkeypatch):
    initial = _design(revision=0, parts_done=5, pins_done=0)
    initial["terminal_resolution_status"] = "design_decision_required"
    initial["terminal_resolution_summary"]["decision_endpoint_ids"] = ["uart:source"]
    initial["findings"] = [{
        "code": "PHYSICAL_TERMINAL.DESIGN_DECISION_REQUIRED",
        "severity": "verification",
        "subject_id": "uart:source",
        "message": "Multiple documented pins are valid.",
    }]
    provider = FakeDeterministicRealizationProvider([_design(revision=1, parts_done=5, pins_done=12, support_done=1, release=True)])
    architecture = _install_endpoint_fakes(monkeypatch, provider, initial)

    packets = _post(monkeypatch, architecture)
    final = next(packet for packet in reversed(packets) if packet.get("type") == "final")["data"]

    assert provider.calls == []
    assert final["automatic_stop"]["category"] == "WAITING_FOR_USER_DECISION"
    assert final["can_commit"] is False


def test_zero_root_terminal_stage_still_advances_to_completion(monkeypatch):
    """Stage incompleteness must drive recovery even when causal roots are zero."""
    initial = _design(revision=0, parts_done=5, pins_done=0)
    initial["findings"] = []
    initial["deterministic_gates"] = []
    provider = FakeDeterministicRealizationProvider([
        _design(revision=1, parts_done=5, pins_done=12, support_done=1, release=True),
    ])
    architecture = _install_endpoint_fakes(monkeypatch, provider, initial)

    packets = _post(monkeypatch, architecture)
    final = next(packet["data"] for packet in reversed(packets) if packet.get("type") == "final")

    assert provider.calls == ["hydrate_physical_terminals"]
    assert final["status"] == "complete_reviewable"
    assert final["canonical"] is True and final["can_commit"] is True
    initial_candidate = next(packet["data"] for packet in packets if packet.get("type") == "candidate")
    assert initial_candidate["root_blockers"] == []
    assert initial_candidate["progress"]["active_realization_stage"]["stage"] == "PHYSICAL_TERMINALS"


def test_no_op_observation_does_not_consume_recovery_attempt_budget(monkeypatch):
    initial = _design(revision=0, parts_done=5, pins_done=0)
    initial["findings"] = []
    initial["deterministic_gates"] = []
    provider = FakeDeterministicRealizationProvider(
        [deepcopy(initial), _design(revision=2, parts_done=5, pins_done=12, support_done=1, release=True)],
        no_op_iterations={1},
    )
    architecture = _install_endpoint_fakes(monkeypatch, provider, initial)

    packets = _post(monkeypatch, architecture)
    final = next(packet["data"] for packet in reversed(packets) if packet.get("type") == "final")
    recovery = next(
        packet["data"]["electrical_realization_recovery"]
        for packet in reversed(packets)
        if packet.get("type") == "candidate"
        and packet.get("data", {}).get("electrical_realization_recovery")
    )

    assert provider.calls == ["hydrate_physical_terminals", "hydrate_physical_terminals"]
    assert recovery["iteration_count"] == 1
    assert recovery["no_op_count"] == 1
    assert recovery["state_observation_count"] >= 3
    assert final["canonical"] is True and final["can_commit"] is True


def test_repeated_no_op_executor_state_is_internal_error_without_spending_attempt_budget(monkeypatch):
    initial = _design(revision=0, parts_done=5, pins_done=0)
    initial["findings"] = []
    initial["deterministic_gates"] = []
    provider = FakeDeterministicRealizationProvider(
        [deepcopy(initial), deepcopy(initial), deepcopy(initial)],
        no_op_iterations={1, 2, 3},
    )
    architecture = _install_endpoint_fakes(monkeypatch, provider, initial)

    packets = _post(monkeypatch, architecture)
    final = next(packet["data"] for packet in reversed(packets) if packet.get("type") == "final")
    recovery = final["electrical_realization_recovery"]

    assert final["canonical"] is False and final["working_candidate"] is True
    assert final["schematic_plan"]["nets"]
    assert final["automatic_stop"]["category"] == "INTERNAL_REALIZATION_ERROR"
    assert final["automatic_stop"]["reason"] == "orchestration_failed_to_attempt_resolution"
    assert recovery["iteration_count"] == 0
    assert recovery["no_op_count"] >= 3
    assert len(provider.calls) >= 3


def test_completed_analysis_with_electrical_root_enters_erc_repair_stage(monkeypatch):
    initial = _erc_blocked_design(revision=0)
    provider = FakeDeterministicRealizationProvider([
        _design(revision=1, parts_done=5, pins_done=12, support_done=1, release=True),
    ])
    architecture = _install_endpoint_fakes(monkeypatch, provider, initial)

    packets = _post(monkeypatch, architecture)
    final = next(packet["data"] for packet in reversed(packets) if packet.get("type") == "final")

    assert provider.calls == ["repair_electrical_blockers"]
    assert final["canonical"] is True and final["can_commit"] is True
    assert any(
        packet.get("type") == "progress"
        and packet.get("event", {}).get("message") == "Repairing 1 electrical root"
        for packet in packets
    )


def test_network_advance_rejects_empty_scope_before_any_provider_work():
    from electrical_design.realization import build_electrical_design_revision

    class BombProvider:
        def __init__(self):
            self.calls = 0

        def begin_realization_step(self, **_kwargs):
            self.calls += 1
            raise AssertionError("provider setup must not run for an unscoped network action")

    architecture = _architecture()
    design = build_electrical_design_revision(architecture, advance_downstream=False)
    schematic_generation._sync_electrical_design_into_architecture(architecture, design)
    provider = BombProvider()

    returned, diagnostics = schematic_generation._advance_electrical_realization(
        architecture,
        action="resolve_evidence",
        work_item={"action": "resolve_evidence", "stage": "PART_EVIDENCE", "component_ids": []},
        provider=provider,
    )

    assert provider.calls == 0
    assert returned["electrical_design_revision_id"] == design["electrical_design_revision_id"]
    assert diagnostics["operation_performed"] is False
    assert diagnostics["scope_error"] == "missing_target_component_ids"
    assert diagnostics["internal_errors"][0]["error_type"] == "RealizationWorkScopeError"
