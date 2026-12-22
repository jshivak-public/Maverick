from __future__ import annotations

from copy import deepcopy

from electrical_design.compatibility import review_and_repair_compatibility
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService
from test_electrical_compatibility_repair import _intent, _part, _revision
from test_electrical_proof_work_queue_recovery import ProofQueueProvider, _exact_source
from test_electrical_selection_requirements import SelectionProvider, _official_module
from test_full_architecture_electrical_schematic_convergence import (
    OnePassEvidenceProvider,
    _five_part_architecture,
    _install_route,
    _post,
)


def test_full_production_contract_selection_retry_repair_to_complete_reviewable(monkeypatch, tmp_path):
    """Cross every production contract from requirement selection through final compile.

    External providers are deterministic fakes. Product selection, proof retry,
    compatibility repair, downstream realization, release gating, and compiler
    invocation are production implementations.
    """
    import schematic_compiler

    # 1) Canonical requirement -> concrete exact product -> evidence verification.
    requirement = "4S LiPo protected rechargeable battery pack"
    selected_identity = "TA-R4S-1800-75"
    selection_provider = SelectionProvider(
        candidates={"battery": [{
            "manufacturer": "Tattu",
            "exact_part": "Tattu R-Line 4S 1800mAh 75C",
            "product_code": selected_identity,
            "implementation_level": "prebuilt_module",
            "specifications": {"series_cells": 4, "chemistry": "lipo", "capacity_mah": 1800},
        }]},
        evidence={selected_identity: _official_module(selected_identity, "Tattu")},
    )
    selection_architecture = {
        "project_id": "pipeline-selection",
        "components": [{
            "id": "battery",
            "type": "Battery Pack",
            "component_form": "prebuilt_module",
            "exact_part": requirement,
            "selection_constraints": {"min_capacity_mah": 1500},
        }],
        "connections": [],
    }
    selected_revision = PartResolutionService(
        provider=selection_provider,
        cache=NormalizedPartEvidenceCache(tmp_path / "selection_cache"),
    ).resolve(selection_architecture)
    battery = next(item for item in selected_revision["selected_parts"] if item["component_id"] == "battery")
    assert battery["selected_exact_identity"]["product_code"] == selected_identity
    assert requirement not in selection_provider.resolve_calls
    assert selection_provider.resolve_calls == [selected_identity]

    # 2) Exact identity with official document -> unresolved-only ratings/interface retry.
    retry_provider = ProofQueueProvider()
    monkeypatch.setenv("ELECTRICAL_PROOF_TASKS_PER_COMPONENT_PASS", "1")
    first = PartResolutionService(
        provider=retry_provider,
        cache=NormalizedPartEvidenceCache(tmp_path / "retry_cache"),
    ).resolve(_exact_source())
    discovery_before = len(retry_provider.discovery_calls)
    monkeypatch.setenv("ELECTRICAL_PROOF_TASKS_PER_COMPONENT_PASS", "6")
    second = PartResolutionService(
        provider=retry_provider,
        cache=NormalizedPartEvidenceCache(tmp_path / "retry_cache"),
    ).resolve(_exact_source(), existing_revision=first)
    actions = second["part_resolution_summary"]["proof_action_history_this_attempt"]
    assert [item["task_type"] for item in actions] == ["EXTRACT_RATINGS", "EXTRACT_INTERFACE"]
    assert len(retry_provider.discovery_calls) == discovery_before

    # 3) Concrete implementations -> deterministic localized compatibility repair.
    mcu = _part("mcu", "MCU", part_type="microcontroller", ratings={"logic_voltage_v": 3.3})
    module = _part("module", "UART-MOD", part_type="module", ratings={"logic_voltage_v": 3.3})
    compatibility_revision = _revision([
        mcu, module,
    ], [_intent(
        "uart", "mcu", "module", "uart",
        source_role="UART_TX", target_role="UART_RX",
        source_direction="input", target_direction="output",
        source_voltage="3.3V", target_voltage="3.3V",
    )])
    repaired = review_and_repair_compatibility(
        compatibility_revision, allow_repair=True, constrained_repair_budget=1
    )
    repairs = repaired["compatibility_review_summary"]["repairs_this_attempt"]
    assert len(repairs) == 1
    assert repairs[0]["repair_kind"] == "deterministic_endpoint_direction"
    assert repaired["interface_intents"][0]["source"]["direction"] == "output"
    assert repaired["interface_intents"][0]["target"]["direction"] == "input"

    # 4) Same production stream orchestration used by /api/schematic/generate/stream:
    # evidence -> terminals -> support -> semantic netlist -> compatibility -> ERC
    # -> strict release gate -> actual deterministic compiler exactly once.
    architecture = _five_part_architecture("PIPE10")
    provider = OnePassEvidenceProvider("PIPE10")
    fake_counter = {"calls": 0}
    _install_route(monkeypatch, tmp_path, provider, fake_counter)
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_OPERATIONS", "12")

    actual_compile = schematic_compiler.compile_architecture_schematic
    actual_issues = schematic_compiler.compiler_issues
    compile_counter = {"calls": 0}

    def compile_spy(architecture, user_request):
        compile_counter["calls"] += 1
        return actual_compile(architecture, user_request)

    monkeypatch.setattr(schematic_compiler, "compile_architecture_schematic", compile_spy)
    monkeypatch.setattr(schematic_compiler, "compiler_issues", actual_issues)

    packets = _post(monkeypatch, architecture)
    final = next(packet["data"] for packet in reversed(packets) if packet.get("type") == "final")
    realization = final["compiled_architecture"]["electrical_design"]

    assert final["status"] == "complete_reviewable"
    assert final["canonical"] is True
    assert final["can_commit"] is True
    assert realization["terminal_resolution_status"] == "terminals_resolved"
    assert realization["support_synthesis_status"] == "support_resolved"
    assert realization["semantic_netlist_status"] == "netlist_resolved"
    assert realization["erc_status"] in {"pass", "complete_reviewable"}
    assert realization["complete_reviewable"] is True
    assert compile_counter["calls"] == 1

    candidates = [packet["data"] for packet in packets if packet.get("type") == "candidate"]
    assert candidates
    assert all(candidate.get("canonical") is False and candidate.get("can_commit") is False for candidate in candidates)
