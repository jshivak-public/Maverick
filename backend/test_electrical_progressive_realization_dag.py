from __future__ import annotations

from copy import deepcopy

from electrical_design.analysis import analyze_electrical_design
from electrical_design.compatibility import review_and_repair_compatibility
from electrical_design.readiness import build_progressive_realization_readiness
from electrical_design.realization import (
    build_electrical_design_revision,
    collect_realization_components,
    refresh_electrical_design_revision,
)
from electrical_design.recovery import (
    COMPLETE_REVIEWABLE,
    WAITING_FOR_EXTERNAL_EVIDENCE,
    ElectricalRealizationRecoveryContext,
    converge_electrical_realization,
    next_realization_action,
    next_realization_work_item,
    progressive_realization_work_queue,
)
from electrical_design.semantic_netlist import synthesize_semantic_netlist
from electrical_design.support_synthesis import synthesize_circuit_blocks
from electrical_design.terminal_resolution import resolve_revision_terminals
from schematic_generation_state import deterministic_release_ready, schematic_progress_summary


def _selection(index: int, *, ready: bool) -> dict:
    mpn = f"MOD-{index:02d}"
    url = f"https://acme.example/products/{mpn.lower()}"
    record = {
        "evidence_id": f"evidence:{mpn}",
        "authority": "manufacturer",
        "verified_domain": True,
        "source_url": url,
        "content_hash": f"sha256:{index:064x}",
        "identity_binding": "exact_product",
        "extracted_fact_types": [
            "manufacturer",
            "product_model",
            "voltage_rating",
            "electrical_interface",
        ],
    }
    selection = {
        "manufacturer": "Acme Hardware",
        "mpn": mpn,
        "exact_part": mpn,
        "implementation_level": "external_device",
        "source_kind": "manufacturer",
        "manufacturer_product_url": url,
        "official_product_url": url,
        "manufacturer_domain_trusted": True,
        "selection_reason": "deterministic progressive-realization fixture",
        "part_resolution_state": "OFFICIAL_DOCUMENT_FOUND" if ready else "IDENTITY_SELECTED",
        "resolution_wait_state": "" if ready else "waiting_for_external_evidence",
    }
    if ready:
        selection.update(
            {
                "evidence_records": [record],
                "evidence_ids": [record["evidence_id"]],
                "evidence": {
                    "evidence_records": [deepcopy(record)],
                    "evidence_ids": [record["evidence_id"]],
                },
                "specifications": {
                    "supply_voltage_min_v": 3.0,
                    "supply_voltage_max_v": 5.5,
                },
                "interfaces": ["CONTROL"],
            }
        )
    return selection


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


def _architecture(*, ready_count: int) -> dict:
    components = []
    for index in range(10):
        ready = index < ready_count
        selection = _selection(index, ready=ready)
        component = {
            "id": f"c{index}",
            "name": f"Peripheral {index}",
            "type": "peripheral",
            "component_form": "external_device",
            "part_selection": selection,
        }
        if ready:
            evidence_id = f"evidence:MOD-{index:02d}"
            component["verified_physical_terminals"] = [
                _terminal("OUT", 1, evidence_id),
                _terminal("IN", 2, evidence_id),
            ]
        components.append(component)

    connections = []
    # Three independent ready subgraphs. c6 is intentionally isolated but ready.
    for source_index, target_index in ((0, 1), (2, 3), (4, 5)):
        connections.append(
            {
                "id": f"ready-{source_index}-{target_index}",
                "from_component_id": f"c{source_index}",
                "to_component_id": f"c{target_index}",
                "protocol": "CONTROL",
                "source_signal_role": "OUT",
                "target_signal_role": "IN",
            }
        )

    # Each evidence-pending component owns one unresolved dependency island.
    for ready_index, pending_index in ((0, 7), (2, 8), (4, 9)):
        connections.append(
            {
                "id": f"pending-{pending_index}",
                "from_component_id": f"c{pending_index}",
                "to_component_id": f"c{ready_index}",
                "protocol": "CONTROL",
                "source_signal_role": "OUT",
                "target_signal_role": "IN",
            }
        )

    return {
        "project_id": "progressive-realization-10",
        "system_revision_id": "arch:progressive:1",
        "components": components,
        "connections": connections,
    }


def _apply_action(design: dict, architecture: dict, action: str) -> dict:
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
        raise AssertionError(f"unexpected deterministic action: {action}")
    return refresh_electrical_design_revision(design, source=architecture)


def _component_readiness(design: dict) -> dict[str, dict]:
    return {
        item["component_id"]: item
        for item in design["realization_readiness"]["component_readiness"]
    }


def test_seven_of_ten_ready_components_advance_without_global_part_gate() -> None:
    architecture = _architecture(ready_count=7)
    design = build_electrical_design_revision(architecture, advance_downstream=False)

    readiness = design["realization_readiness"]
    assert readiness["identity_ready_component_count"] == 10
    assert readiness["schematic_ready_component_count"] == 7
    assert readiness["bom_verified_component_count"] == 7
    assert readiness["canonical_release_ready"] is False
    assert readiness["pending_external_evidence_component_ids"] == ["c7", "c8", "c9"]

    by_component = _component_readiness(design)
    assert by_component["c0"]["schematic_contract_ready"] is True
    assert by_component["c0"]["physical_terminals_ready"] is False
    assert by_component["c7"]["identity_ready"] is True
    assert by_component["c7"]["schematic_contract_ready"] is False
    assert by_component["c7"]["waiting_for_external_evidence"] is True

    actions = []
    for expected in (
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
    ):
        action = next_realization_action(design)
        actions.append(action)
        assert action == expected
        queue = progressive_realization_work_queue(design)
        assert queue and queue[0]["action"] == expected
        design = _apply_action(design, architecture, action)

    assert actions == [
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
    ]
    assert design["terminal_resolution_summary"]["physically_hydrated_component_ids"] == [
        "c0", "c1", "c2", "c3", "c4", "c5", "c6"
    ]
    assert design["terminal_resolution_summary"]["skipped_pending_evidence_component_ids"] == [
        "c7", "c8", "c9"
    ]
    assert design["support_synthesis_summary"]["advanced_component_ids"] == [
        "c0", "c1", "c2", "c3", "c4", "c5", "c6"
    ]
    assert design["support_synthesis_summary"]["pending_component_ids"] == ["c7", "c8", "c9"]
    assert design["semantic_netlist_summary"]["resolved_interface_ids"] == [
        "ready-0-1", "ready-2-3", "ready-4-5"
    ]
    assert design["semantic_netlist_summary"]["pending_interface_ids"] == [
        "pending-7", "pending-8", "pending-9"
    ]
    assert design["semantic_netlist_status"] == "netlist_partial"

    # Prompt 7 reserves ERC time too: run deterministic checks on the grounded
    # partial subgraph before waiting on the three external-evidence holes.
    assert next_realization_action(design) == "review_implementation_compatibility"
    design = _apply_action(design, architecture, "review_implementation_compatibility")
    assert next_realization_action(design) == "run_local_erc"
    design = _apply_action(design, architecture, "run_local_erc")
    assert design["electrical_analysis_summary"]["deterministic"] is True
    assert next_realization_action(design) == "waiting_for_external_evidence"

    summary = schematic_progress_summary(design)
    assert summary["schematic_ready_components"] == {
        "completed": 7,
        "total": 10,
        "component_ids": ["c0", "c1", "c2", "c3", "c4", "c5", "c6"],
    }
    assert summary["bom_verified_components"]["completed"] == 7
    assert summary["physically_hydrated_components"]["completed"] == 7
    assert summary["pending_external_evidence_components"] == ["c7", "c8", "c9"]
    assert [island["component_ids"] for island in summary["unresolved_dependency_islands"]] == [
        ["c7"], ["c8"], ["c9"]
    ]
    # Downstream pending checks remain dependency consequences, not dozens of
    # independent release failures.
    assert summary["release_blocker_count"] == 3
    assert all(item["artifact_release_blocking"] for item in summary["release_blockers"])
    assert all(item["progress_blocking"] for item in summary["release_blockers"])
    assert all(item["verification_required"] for item in summary["release_blockers"])
    assert summary["canonical_release_ready"] is False
    assert deterministic_release_ready(design) is False


def test_remaining_three_resolve_and_strict_canonical_gate_becomes_possible() -> None:
    partial_architecture = _architecture(ready_count=7)
    design = build_electrical_design_revision(partial_architecture, advance_downstream=False)
    for expected in (
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
    ):
        assert next_realization_action(design) == expected
        design = _apply_action(design, partial_architecture, expected)
    assert deterministic_release_ready(design) is False

    resolved_architecture = _architecture(ready_count=10)
    design = build_electrical_design_revision(
        resolved_architecture,
        existing_revision=design,
        advance_downstream=False,
    )

    action_history = []
    for expected in (
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
        "review_implementation_compatibility",
        "run_local_erc",
    ):
        action = next_realization_action(design)
        action_history.append(action)
        assert action == expected
        design = _apply_action(design, resolved_architecture, action)

    assert action_history == [
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
        "review_implementation_compatibility",
        "run_local_erc",
    ]
    assert design["semantic_netlist_status"] == "netlist_resolved"
    assert design["semantic_netlist_summary"]["resolved_net_count"] == 6
    assert design["semantic_netlist_summary"]["pending_interface_ids"] == []
    assert design["complete_reviewable"] is True
    assert all(gate["status"] == "pass" for gate in design["deterministic_gates"])

    # canonical_release_ready is a mirror of the pre-existing strict global gate,
    # not an alternate progressive promotion path.
    assert deterministic_release_ready(design) is True
    assert design["canonical_release_ready"] is True
    summary = schematic_progress_summary(design)
    assert summary["canonical_release_ready"] is True
    assert summary["release_blockers"] == []


def test_dependency_dag_links_component_support_block_interface_and_artifacts() -> None:
    architecture = _architecture(ready_count=7)
    design = build_electrical_design_revision(architecture, advance_downstream=False)
    design = _apply_action(design, architecture, "hydrate_physical_terminals")

    # Add the same shapes emitted by production support synthesis so this test is
    # focused on the DAG contract independent of what support kinds this neutral
    # CONTROL fixture happens to require.
    design = deepcopy(design)
    design["circuit_blocks"] = [
        {"id": "block:ready-0-1", "status": "resolved", "architecture_interface_ids": ["ready-0-1"]}
    ]
    design["support_obligations"] = [
        {
            "id": "obligation:ready-0-1",
            "subject_type": "interface",
            "subject_id": "ready-0-1",
            "component_ids": ["c0", "c1"],
            "architecture_interface_ids": ["ready-0-1"],
            "circuit_block_ids": ["block:ready-0-1"],
            "status": "resolved",
        }
    ]
    readiness = build_progressive_realization_readiness(design)
    dag = readiness["dependency_dag"]
    node_types = {node["node_type"] for node in dag["nodes"]}
    assert {"identity", "schematic_contract", "physical_terminals", "bom_verification"} <= node_types
    assert {"support_obligation", "circuit_block", "semantic_net", "downstream_artifact", "canonical_release"} <= node_types

    edges = {(edge["from"], edge["to"]) for edge in dag["edges"]}
    assert ("component:c0:physical_terminals", "support:interface:ready-0-1") in edges
    assert ("support:interface:ready-0-1", "circuit_block:block:ready-0-1") in edges
    assert ("circuit_block:block:ready-0-1", "interface:ready-0-1:semantic_net") in edges
    assert ("interface:ready-0-1:semantic_net", "artifact:progressive_semantic_netlist") in edges
    assert ("artifact:progressive_semantic_netlist", "artifact:canonical_schematic_release") in edges



def test_production_convergence_loop_exhausts_ready_subgraphs_before_external_wait() -> None:
    architecture = _architecture(ready_count=7)
    current = build_electrical_design_revision(architecture, advance_downstream=False)
    action_history: list[str] = []

    def advance_once(action: str, context: ElectricalRealizationRecoveryContext):
        nonlocal current
        action_history.append(action)
        current = _apply_action(current, architecture, action)
        return current, {"operation_performed": True, "action": action}

    def gate_check():
        return deterministic_release_ready(current), current, []

    result, blockers, context = converge_electrical_realization(
        initial_design=current,
        advance_once=advance_once,
        gate_check=gate_check,
        context=ElectricalRealizationRecoveryContext(max_iterations=12, max_global_operations=12),
    )

    assert blockers == []
    assert context.stop_category == WAITING_FOR_EXTERNAL_EVIDENCE
    assert action_history == [
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
        "review_implementation_compatibility",
        "run_local_erc",
    ]
    assert result["semantic_netlist_summary"]["resolved_net_count"] == 3
    assert result["realization_readiness"]["physically_hydrated_component_count"] == 7

    # Resolve only the three dependency holes, then run the same production
    # convergence loop to the unchanged strict canonical gate.
    architecture = _architecture(ready_count=10)
    current = build_electrical_design_revision(
        architecture,
        existing_revision=result,
        advance_downstream=False,
    )
    second_actions: list[str] = []

    def advance_second(action: str, context: ElectricalRealizationRecoveryContext):
        nonlocal current
        second_actions.append(action)
        current = _apply_action(current, architecture, action)
        return current, {"operation_performed": True, "action": action}

    result, blockers, context = converge_electrical_realization(
        initial_design=current,
        advance_once=advance_second,
        gate_check=gate_check,
        context=ElectricalRealizationRecoveryContext(max_iterations=12, max_global_operations=12),
    )

    assert blockers == []
    assert context.stop_category == COMPLETE_REVIEWABLE
    assert second_actions == [
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
        "review_implementation_compatibility",
        "run_local_erc",
    ]
    assert deterministic_release_ready(result) is True
    assert result["canonical_release_ready"] is True


def test_offboard_schematic_contract_can_advance_before_bom_verification() -> None:
    evidence = {
        "evidence_id": "approved:board-x",
        "authority": "approved_reference",
        "source_url": "https://reference.example/board-x",
        "content_hash": "sha256:" + "3" * 64,
        "identity_binding": "exact_product",
    }
    architecture = {
        "project_id": "offboard-contract-before-bom",
        "system_revision_id": "arch:offboard:1",
        "components": [
            {
                "id": "module",
                "name": "Approved off-board module",
                "type": "module",
                "component_form": "prebuilt_module",
                "part_selection": {
                    "manufacturer": "Acme Hardware",
                    "mpn": "BOARD-X",
                    "exact_part": "BOARD-X",
                    "implementation_level": "prebuilt_module",
                    "source_kind": "approved_reference",
                    "evidence_ids": [evidence["evidence_id"]],
                    "evidence_records": [evidence],
                    "evidence": {
                        "evidence_ids": [evidence["evidence_id"]],
                        "evidence_records": [deepcopy(evidence)],
                    },
                },
            }
        ],
        "connections": [],
    }

    design = build_electrical_design_revision(architecture, advance_downstream=False)
    readiness = design["realization_readiness"]
    assert readiness["schematic_ready_component_ids"] == ["module"]
    assert readiness["bom_verified_component_ids"] == []
    assert readiness["component_readiness"][0]["schematic_contract_ready"] is True
    assert readiness["component_readiness"][0]["bom_verification_ready"] is False
    assert deterministic_release_ready(design) is False

    # Procurement/full-document verification remains open, but the approved
    # black-box electrical contract is sufficient for local downstream work.
    assert next_realization_action(design) == "synthesize_support_circuits"
    design = _apply_action(design, architecture, "synthesize_support_circuits")
    assert design["support_synthesis_summary"]["advanced_component_ids"] == ["module"]
    assert design["support_synthesis_summary"]["pending_component_ids"] == []
    assert design["bom_verification_ready"] is False
    assert design["canonical_release_ready"] is False


def test_pcb_mounted_ic_remains_strictly_blocked_on_physical_terminal_authority() -> None:
    url = "https://manufacturer.example/stm32x.pdf"
    evidence = {
        "evidence_id": "manufacturer:stm32x",
        "authority": "manufacturer",
        "verified_domain": True,
        "source_url": url,
        "content_hash": "sha256:" + "4" * 64,
        "identity_binding": "exact_product",
    }
    architecture = {
        "project_id": "strict-pcb-terminal-authority",
        "system_revision_id": "arch:pcb:1",
        "components": [
            {
                "id": "u1",
                "name": "PCB MCU",
                "type": "microcontroller",
                "component_form": "bare_ic",
                "part_selection": {
                    "manufacturer": "ST",
                    "mpn": "STM32X",
                    "exact_part": "STM32X",
                    "implementation_level": "bare_ic",
                    "source_kind": "manufacturer",
                    "datasheet_url": url,
                    "manufacturer_product_url": url,
                    "official_product_url": url,
                    "manufacturer_domain_trusted": True,
                    "evidence_ids": [evidence["evidence_id"]],
                    "evidence_records": [evidence],
                    "evidence": {
                        "evidence_ids": [evidence["evidence_id"]],
                        "evidence_records": [deepcopy(evidence)],
                    },
                },
            }
        ],
        "connections": [],
    }

    design = build_electrical_design_revision(architecture, advance_downstream=False)
    state = design["realization_readiness"]["component_readiness"][0]
    assert state["identity_ready"] is True
    assert state["schematic_contract_ready"] is True
    assert state["bom_verification_ready"] is True
    assert state["physical_terminals_ready"] is False
    assert next_realization_action(design) == "hydrate_physical_terminals"

    design = _apply_action(design, architecture, "hydrate_physical_terminals")
    assert design["physical_terminals_ready"] is False
    assert design["terminal_resolution_status"] == "terminals_unresolved"
    assert deterministic_release_ready(design) is False


def test_exhausted_provider_for_pending_island_does_not_freeze_ready_subgraphs() -> None:
    architecture = _architecture(ready_count=7)
    current = build_electrical_design_revision(architecture, advance_downstream=False)
    actions: list[str] = []
    context = ElectricalRealizationRecoveryContext(
        max_iterations=12,
        max_global_operations=12,
        max_provider_failures=1,
    )
    # Simulate a previously exhausted public-evidence provider for the unresolved
    # dependency island. Deterministic work on the seven ready components must
    # still run before the convergence loop reports the external wait.
    context.provider_failures.append(
        {
            "operation": "resolve_evidence",
            "component_id": "",
            "error_type": "TimeoutError",
            "error": "provider exhausted",
        }
    )

    def advance_once(action: str, _context: ElectricalRealizationRecoveryContext):
        nonlocal current
        actions.append(action)
        current = _apply_action(current, architecture, action)
        return current, {"operation_performed": True, "action": action}

    def gate_check():
        return deterministic_release_ready(current), current, []

    result, _, context = converge_electrical_realization(
        initial_design=current,
        advance_once=advance_once,
        gate_check=gate_check,
        context=context,
    )

    assert actions == [
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
        "review_implementation_compatibility",
        "run_local_erc",
    ]
    assert result["semantic_netlist_summary"]["resolved_net_count"] == 3
    assert context.stop_category == WAITING_FOR_EXTERNAL_EVIDENCE
