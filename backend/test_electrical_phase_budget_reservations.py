from __future__ import annotations

from copy import deepcopy

from electrical_design.analysis import analyze_electrical_design
from electrical_design.compatibility import review_and_repair_compatibility
from electrical_design.realization import (
    build_electrical_design_revision,
    collect_realization_components,
    refresh_electrical_design_revision,
)
from electrical_design.recovery import (
    AUTOMATIC_RECOVERY_EXHAUSTED,
    WAITING_FOR_EXTERNAL_EVIDENCE,
    ElectricalRealizationRecoveryContext,
    converge_electrical_realization,
    termination_for_context,
)
from electrical_design.semantic_netlist import synthesize_semantic_netlist
from electrical_design.support_synthesis import synthesize_circuit_blocks
from electrical_design.terminal_resolution import resolve_revision_terminals
from schematic_generation_state import deterministic_release_ready


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += float(seconds)


def _terminal(role: str, number: int, evidence_id: str) -> dict:
    return {
        "physical_pin_number": str(number),
        "pin_name": role,
        "logical_roles": [role, f"CONTROL_{role}"],
        "alternate_functions": [role, f"CONTROL_{role}"],
        "electrical_type": "signal",
        "direction": "bidirectional",
        "status": "document_supported",
        "authority": "manufacturer_datasheet",
        "evidence_id": evidence_id,
    }


def _ready_component(index: int, *, source_kind: str) -> dict:
    mpn = f"MOD-{index}"
    url = f"https://acme.example/products/{mpn.lower()}"
    evidence_id = f"evidence:{mpn}"
    record = {
        "evidence_id": evidence_id,
        "authority": "manufacturer",
        "verified_domain": True,
        "source_url": url,
        "content_hash": f"sha256:{index + 1:064x}",
        "identity_binding": "exact_product",
        "extracted_fact_types": [
            "manufacturer",
            "product_model",
            "voltage_rating",
            "electrical_interface",
        ],
    }
    return {
        "id": f"c{index}",
        "name": mpn,
        "type": "peripheral",
        "component_form": "external_device",
        "part_selection": {
            "manufacturer": "Acme Hardware",
            "mpn": mpn,
            "exact_part": mpn,
            "implementation_level": "external_device",
            "source_kind": "manufacturer",
            "source_provider": source_kind,
            "manufacturer_product_url": url,
            "manufacturer_domain_trusted": True,
            "part_resolution_state": "OFFICIAL_DOCUMENT_FOUND",
            "evidence_records": [record],
            "evidence_ids": [evidence_id],
            "evidence": {
                "evidence_records": [deepcopy(record)],
                "evidence_ids": [evidence_id],
            },
            "specifications": {
                "supply_voltage_min_v": 3.0,
                "supply_voltage_max_v": 5.5,
            },
            "interfaces": ["CONTROL"],
        },
        "verified_physical_terminals": [
            _terminal("OUT", 1, evidence_id),
            _terminal("IN", 2, evidence_id),
        ],
    }


def _initial_architecture() -> dict:
    return {
        "project_id": "phase-budget-fixture",
        "system_revision_id": "arch:budget:initial",
        "components": [
            {
                "id": f"c{index}",
                "name": f"Generic module {index}",
                "type": "peripheral",
                "component_form": "external_device",
                "implementation_requirement": f"Select module {index}",
            }
            for index in range(4)
        ],
        "connections": [],
    }


def _researched_architecture() -> dict:
    components = [
        _ready_component(0, source_kind="verified_cache"),
        _ready_component(1, source_kind="verified_cache"),
        _ready_component(2, source_kind="browser_fallback"),
        {
            "id": "c3",
            "name": "Slow unresolved module",
            "type": "peripheral",
            "component_form": "external_device",
            "part_selection": {
                "manufacturer": "Acme Hardware",
                "mpn": "SLOW-3",
                "exact_part": "SLOW-3",
                "implementation_level": "external_device",
                "manufacturer_domain_trusted": True,
                "part_resolution_state": "IDENTITY_SELECTED",
            },
        },
    ]
    return {
        "project_id": "phase-budget-fixture",
        "system_revision_id": "arch:budget:researched",
        "components": components,
        "connections": [
            {
                "id": "ready-0-1",
                "from_component_id": "c0",
                "to_component_id": "c1",
                "protocol": "CONTROL",
                "source_signal_role": "OUT",
                "target_signal_role": "IN",
            },
            {
                "id": "ready-1-2",
                "from_component_id": "c1",
                "to_component_id": "c2",
                "protocol": "CONTROL",
                "source_signal_role": "OUT",
                "target_signal_role": "IN",
            },
        ],
    }


def _advance_downstream(design: dict, architecture: dict, action: str) -> dict:
    components = collect_realization_components(architecture)
    if action == "hydrate_physical_terminals":
        design = resolve_revision_terminals(
            design,
            components=components,
            allow_provider_resolution=False,
        )
    elif action == "synthesize_support_circuits":
        design = synthesize_circuit_blocks(design, components=components)
    elif action == "rebuild_local_semantic_netlist":
        design = synthesize_semantic_netlist(design, components=components)
    elif action == "review_implementation_compatibility":
        design = review_and_repair_compatibility(design, components=components, allow_repair=False)
    elif action == "run_local_erc":
        design = analyze_electrical_design(design)
    else:
        raise AssertionError(f"unexpected downstream action: {action}")
    return refresh_electrical_design_revision(design, source=architecture)


def test_slow_research_cannot_consume_downstream_phase_reservations() -> None:
    clock = FakeClock()
    context = ElectricalRealizationRecoveryContext(
        max_global_operations=20,
        max_elapsed_seconds=100,
        adaptive_phase_borrowing=False,
        phase_budget_seconds={
            "part_selection_evidence": 32,
            "targeted_unresolved_retry": 13,
            "compatibility_review": 5,
            "physical_terminals": 12,
            "support_synthesis": 10,
            "semantic_netlist": 8,
            "erc_repair": 10,
            "schematic_compilation": 10,
        },
        clock=clock,
    )
    initial_architecture = _initial_architecture()
    researched_architecture = _researched_architecture()
    current = build_electrical_design_revision(initial_architecture, advance_downstream=False)
    actions: list[str] = []
    provider_story: list[dict] = []

    def advance_once(action: str, ctx: ElectricalRealizationRecoveryContext):
        nonlocal current
        actions.append(action)
        if action == "resolve_primary_parts":
            # Two verified-cache hits are effectively instant. One manufacturer
            # page needs a bounded headless-browser fallback. A fourth component
            # has a slow official source but only receives the remainder of the
            # part/evidence slice; it exits with identity preserved and proof pending.
            provider_story.extend([
                {"component_id": "c0", "lane": "verified_cache", "seconds": 0},
                {"component_id": "c1", "lane": "verified_cache", "seconds": 0},
                {"component_id": "c2", "lane": "browser_fallback", "seconds": 6},
                {"component_id": "c3", "lane": "slow_manufacturer", "seconds": 24},
            ])
            clock.advance(30)
            current = build_electrical_design_revision(researched_architecture, advance_downstream=False)
            return current, {
                "operation_performed": True,
                "provider_story": deepcopy(provider_story),
                "component_research_timings": {
                    "c0": {"total_component_research_time_ms": 0},
                    "c1": {"total_component_research_time_ms": 0},
                    "c2": {"total_component_research_time_ms": 6000, "browser_time_ms": 6000},
                    "c3": {"total_component_research_time_ms": 24000, "provider_time_ms": 24000},
                },
            }
        if action == "resolve_evidence":
            # The unresolved exact identity gets its own retry reservation rather
            # than borrowing terminal/support/netlist/ERC time.
            assert round(ctx.phase_available_seconds("targeted_unresolved_retry"), 3) == 13.0
            clock.advance(13)
            summary = dict(current["part_resolution_summary"])
            summary["waiting_for_external_evidence_component_ids"] = ["c3"]
            current["part_resolution_summary"] = summary
            selected = []
            for item in current["selected_parts"]:
                row = deepcopy(item)
                if row.get("component_id") == "c3":
                    row["resolution_wait_state"] = "waiting_for_external_evidence"
                selected.append(row)
            current["selected_parts"] = selected
            return current, {
                "operation_performed": True,
                "provider_failures": [{
                    "operation": "resolve_evidence",
                    "component_id": "c3",
                    "retry_exhausted": True,
                    "error_type": "TimeoutError",
                    "error": "slow manufacturer source exceeded targeted retry reservation",
                }],
            }
        clock.advance(1)
        current = _advance_downstream(current, researched_architecture, action)
        return current, {"operation_performed": True, "action": action}

    def gate_check():
        return deterministic_release_ready(current), current, []

    result, _, finished = converge_electrical_realization(
        initial_design=current,
        advance_once=advance_once,
        gate_check=gate_check,
        context=context,
    )

    assert finished.stop_category == WAITING_FOR_EXTERNAL_EVIDENCE
    assert actions[:6] == [
        "resolve_primary_parts",
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
        "review_implementation_compatibility",
        "run_local_erc",
    ]
    assert actions[-1] == "resolve_evidence"
    assert result["part_resolution_summary"]["waiting_for_external_evidence_component_ids"] == ["c3"]
    assert result["electrical_analysis_summary"]["deterministic"] is True
    assert deterministic_release_ready(result) is False

    phase = finished.phase_budget_snapshot()
    assert phase["elapsed_seconds"]["part_selection_evidence"] == 30.0
    assert phase["elapsed_seconds"]["targeted_unresolved_retry"] == 13.0
    assert phase["elapsed_seconds"]["physical_terminals"] == 1.0
    assert phase["elapsed_seconds"]["support_synthesis"] == 1.0
    assert phase["elapsed_seconds"]["semantic_netlist"] == 1.0
    assert phase["elapsed_seconds"]["compatibility_review"] == 1.0
    assert phase["elapsed_seconds"]["erc_repair"] == 1.0
    assert phase["remaining_seconds"]["schematic_compilation"] == 10.0
    assert finished.elapsed_seconds == 48.0
    assert provider_story[0]["lane"] == "verified_cache"
    assert provider_story[1]["lane"] == "verified_cache"
    assert provider_story[2]["lane"] == "browser_fallback"
    assert provider_story[3]["lane"] == "slow_manufacturer"


def test_phase_deadline_preserves_future_reservations_with_fake_clock() -> None:
    clock = FakeClock()
    context = ElectricalRealizationRecoveryContext(
        max_elapsed_seconds=100, clock=clock, adaptive_phase_borrowing=False,
    )

    assert context.begin_action("resolve_primary_parts") == 52.0
    clock.advance(52)
    context.finish_action("resolve_primary_parts")

    assert context.action_budget_available("resolve_primary_parts") is False
    assert context.phase_remaining_seconds("physical_terminals") == 6.0
    assert context.phase_remaining_seconds("support_synthesis") == 5.0
    assert context.phase_remaining_seconds("semantic_netlist") == 4.0
    assert context.phase_remaining_seconds("erc_repair") == 6.0
    assert context.phase_remaining_seconds("schematic_compilation") == 5.0
    # Strict mode preserves the complete configured slices of earlier future phases.
    assert context.deadline_for_action("hydrate_physical_terminals") == 58.0


def test_exhausted_evidence_slice_returns_precise_partial_state() -> None:
    clock = FakeClock()
    context = ElectricalRealizationRecoveryContext(
        max_elapsed_seconds=100, clock=clock, adaptive_phase_borrowing=False,
    )
    design = build_electrical_design_revision(_initial_architecture(), advance_downstream=False)

    context.begin_action("resolve_primary_parts")
    clock.advance(52)
    context.finish_action("resolve_primary_parts")

    stop = termination_for_context(design, [], context)
    # Exhausting a phase reservation is not proof that external evidence is
    # unavailable. It is a bounded automatic-recovery stop unless the unresolved
    # ledger explicitly says every remaining part is waiting on external evidence.
    assert stop == (
        AUTOMATIC_RECOVERY_EXHAUSTED,
        "part_selection_evidence_phase_budget_exhausted",
    )
    assert context.phase_budget_exhaustions[-1]["phase"] == "part_selection_evidence"
    assert context.failure_classifications[-1]["kind"] == "PHASE_BUDGET_EXHAUSTED"
    assert context.remaining_seconds == 48.0
    assert context.phase_remaining_seconds("physical_terminals") == 6.0
    assert context.phase_remaining_seconds("schematic_compilation") == 5.0


def test_adaptive_phase_borrowing_uses_future_slack_but_preserves_minimum_floors() -> None:
    clock = FakeClock()
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=100, clock=clock)

    # Default soft target is 52 seconds, but evidence may borrow target slack
    # while the future minimum floors remain protected.
    first_deadline = context.begin_action("resolve_primary_parts")
    assert first_deadline > 52.0
    assert first_deadline < 100.0
    protected_floor = context.downstream_reserved_seconds("part_selection_evidence")
    assert round(first_deadline + protected_floor, 6) == 100.0

    clock.advance(60)
    context.finish_action("resolve_primary_parts")
    snapshot = context.phase_budget_snapshot()
    assert snapshot["borrowed_seconds"]["part_selection_evidence"] == 8.0
    assert context.remaining_seconds == 40.0
    assert context.action_budget_available("targeted_unresolved_retry") is True
