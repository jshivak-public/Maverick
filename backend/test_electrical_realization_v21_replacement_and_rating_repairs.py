from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from electrical_design.implementation_proof import build_implementation_proof
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import (
    PartResolutionService,
    _looks_like_synthetic_model_identity,
    evaluate_hard_constraints,
)
from electrical_design.realization import build_electrical_design_revision
from electrical_design.recovery import ElectricalRealizationRecoveryContext, progressive_realization_work_queue


class EvidenceHeavyReplacementProvider:
    """Return one replacement while the old exact part has stronger stale evidence."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def search_compatible_candidates(self, *_args, **_kwargs):
        self.calls.append("SELECT_COMPATIBLE_REPLACEMENT")
        return [{
            "manufacturer": "NewMotorCo",
            "mpn": "NM2207-1750KV",
            "exact_part": "NM2207-1750KV",
            "part_type": "Motor",
            "implementation_level": "external_device",
            "source_kind": "model",
            "source_provider": "candidate_discovery",
            "specifications": {"motor_kv": 1750},
        }]

    # These should not run inside one scheduled replacement DAG node.
    def resolve_evidence(self, candidate, *, force=False, escalation=""):
        self.calls.append("RESOLVE_EVIDENCE")
        return deepcopy(dict(candidate))

    def search_candidates(self, *_args, **_kwargs):
        self.calls.append("SEARCH_CANDIDATES")
        return []

    def propose_product_candidates(self, *_args, **_kwargs):
        self.calls.append("PROPOSE_PRODUCT_CANDIDATES")
        return []

    def search_manufacturer_candidates(self, *_args, **_kwargs):
        self.calls.append("SEARCH_MANUFACTURER_CANDIDATES")
        return []

    def normalize_identity(self, *_args, **_kwargs):
        self.calls.append("NORMALIZE_IDENTITY")
        return []


def test_scheduled_replacement_checkpoints_new_identity_even_when_old_identity_has_stronger_evidence(tmp_path: Path) -> None:
    source = {
        "project_id": "v21_replacement_checkpoint",
        "components": [{
            "id": "motor",
            "type": "Motor",
            "manufacturer": "OldMotorCo",
            "mpn": "OLD2207-1750KV",
            "exact_part": "OLD2207-1750KV",
            "allow_replacement": True,
            "replacement_requested_by_user": True,
            "implementation_level": "external_device",
            "motor_kv": 1750,
        }],
        "connections": [],
    }
    revision = build_electrical_design_revision(source, advance_downstream=False)
    old = revision["selected_parts"][0]
    old.update({
        "manufacturer_domain_trusted": True,
        "manufacturer_product_url": "https://oldmotor.example/OLD2207-1750KV",
        "evidence_records": [{
            "evidence_id": "old_ev",
            "authority": "manufacturer",
            "manufacturer": "OldMotorCo",
            "mpn": "OLD2207-1750KV",
            "source_url": "https://oldmotor.example/OLD2207-1750KV",
            "content_hash": "oldhash",
            "identity_binding": "exact_product",
            "verified_domain": True,
        }],
        "part_resolution_state": "REPLACEMENT_REQUIRED",
        "proof_state": "REPLACEMENT_REQUIRED",
        "maverick_replaceable_identity": True,
    })
    old["implementation_proof"] = build_implementation_proof(old)
    revision["selected_parts"] = [old]

    provider = EvidenceHeavyReplacementProvider()
    service = PartResolutionService(provider=provider, cache=NormalizedPartEvidenceCache(tmp_path / "parts"))
    result = service.resolve(
        source,
        existing_revision=revision,
        allow_provider_search=True,
        eligible_component_ids=["motor"],
        proof_task_by_component={"motor": "SELECT_COMPATIBLE_REPLACEMENT"},
    )

    assert provider.calls == ["SELECT_COMPATIBLE_REPLACEMENT"]
    selected = result["selected_parts"][0]
    assert selected["mpn"] == "NM2207-1750KV"
    assert selected["replacement_of_identity"] == "OLD2207-1750KV"
    part_tasks = [
        item["task_type"] for item in selected.get("proof_work_queue", [])
        if item.get("phase") == "part_resolution"
    ]
    assert part_tasks
    assert part_tasks[0] != "SELECT_COMPATIBLE_REPLACEMENT"


def _replacement_design() -> dict:
    return {
        "parts_ready": False,
        "schematic_parts_ready": False,
        "part_resolution_summary": {
            "required_component_ids": ["motor"],
            "unresolved_component_ids": ["motor"],
            "schematic_evidence_incomplete_component_ids": [],
            "replacement_required_component_ids": ["motor"],
        },
        "selected_parts": [{
            "component_id": "motor",
            "implementation_level": "external_device",
            "manufacturer": "OldMotorCo",
            "mpn": "OLD2207-1750KV",
            "exact_part": "OLD2207-1750KV",
            "selected_exact_identity": {"manufacturer": "OldMotorCo", "mpn": "OLD2207-1750KV"},
            "part_resolution_state": "REPLACEMENT_REQUIRED",
            "proof_state": "REPLACEMENT_REQUIRED",
            "maverick_replaceable_identity": True,
        }],
    }


def test_direct_proof_execution_ledger_caps_replacement_even_when_state_history_is_not_yet_written() -> None:
    context = ElectricalRealizationRecoveryContext(max_elapsed_seconds=600, max_global_operations=71)
    diagnostics = {
        "target_component_ids": ["motor"],
        "proof_task_by_component": {"motor": "SELECT_COMPATIBLE_REPLACEMENT"},
    }
    # record_action happens before post-operation gate/checkpoint record_state in
    # production.  The scheduler must still know these two real executions happened.
    assert context.record_action("resolve_primary_parts", diagnostics=diagnostics)
    assert context.record_action("resolve_primary_parts", diagnostics=diagnostics)
    assert context.proof_task_execution_count(
        "resolve_primary_parts", "motor", "SELECT_COMPATIBLE_REPLACEMENT"
    ) == 2

    queue = progressive_realization_work_queue(_replacement_design(), context)
    network = [item for item in queue if item.get("action") in {"resolve_primary_parts", "resolve_evidence"}]
    assert network
    assert network[0]["action"] == "resolve_evidence"
    assert network[0]["component_ids"] == ["motor"]
    assert network[0]["proof_task_by_component"] == {"motor": "VERIFY_MANUFACTURER"}


def test_unanchored_lip_capacity_code_is_not_a_real_exact_product() -> None:
    assert _looks_like_synthetic_model_identity({
        "source_kind": "model",
        "manufacturer": "LIP-1440",
        "mpn": "LIP-1440",
        "exact_part": "LIP-1440",
    }) is True
    # The same text from a real distributor record is not rejected by this
    # source-scoped synthetic-identity guard.
    assert _looks_like_synthetic_model_identity({
        "source_kind": "distributor",
        "manufacturer": "Example Battery Co",
        "mpn": "LIP-1440",
        "exact_part": "LIP-1440",
    }) is False


def test_logic_level_rating_facts_satisfy_verified_ratings_dimension() -> None:
    record = {
        "manufacturer": "ModuleCo",
        "mpn": "MOD-1",
        "exact_part": "MOD-1",
        "implementation_level": "external_device",
        "manufacturer_domain_trusted": True,
        "manufacturer_product_url": "https://module.example/mod-1",
        "interfaces": ["UART"],
        "evidence": {
            "logic_levels": [{"signal": "CTRL", "high_v": 3.3}],
            "evidence_records": [{
                "evidence_id": "ev1",
                "authority": "manufacturer",
                "manufacturer": "ModuleCo",
                "mpn": "MOD-1",
                "source_url": "https://module.example/mod-1",
                "content_hash": "hash1",
                "identity_binding": "exact_product",
                "verified_domain": True,
            }],
        },
    }
    proof = build_implementation_proof(record)
    assert "verified_ratings" not in proof["missing"]


def test_recommended_supply_operating_limits_feed_hard_constraint_validation() -> None:
    result = evaluate_hard_constraints(
        {
            "evidence": {
                "recommended_operating_limits": [{
                    "parameter": "VDD supply voltage",
                    "minimum_v": 2.7,
                    "maximum_v": 5.5,
                }]
            }
        },
        {"supply_voltage_v": 3.3},
    )
    assert result["hard_constraint_pass"] is True
    assert result["unverified_constraints"] == []


def test_deterministic_evidence_extracts_single_labelled_input_voltage() -> None:
    pytest.importorskip("flask")
    import schematic_evidence

    evidence = schematic_evidence._deterministic_evidence(
        {"implementation_level": "external_device", "manufacturer": "VIFLY", "exact_part": "Finder V2"},
        [{"page": 1, "text": "VIFLY Finder V2\nInput Voltage: 5V\nControl: PWM\n"}],
        "hash",
        "https://vifly.example/finder-v2",
    )
    assert evidence["supply_ranges"]
    assert evidence["supply_ranges"][0]["minimum_v"] == 5.0
    assert evidence["supply_ranges"][0]["maximum_v"] == 5.0


def test_deterministic_evidence_extracts_compact_voltage_range() -> None:
    pytest.importorskip("flask")
    import schematic_evidence

    evidence = schematic_evidence._deterministic_evidence(
        {"implementation_level": "external_device", "manufacturer": "RushFPV", "exact_part": "Tank Solo"},
        [{"page": 1, "text": "TANK SOLO VTX\nInput Voltage: 7-36V\n"}],
        "hash",
        "https://rush.example/tank-solo",
    )
    assert evidence["supply_ranges"][0]["minimum_v"] == 7.0
    assert evidence["supply_ranges"][0]["maximum_v"] == 36.0
