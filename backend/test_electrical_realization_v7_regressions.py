from __future__ import annotations

from copy import deepcopy

from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.part_resolution import (
    PartResolutionService,
    _candidate_has_external_identity_anchor,
    _looks_like_synthetic_model_identity,
)
from electrical_design.proof_work_queue import EXTRACT_RATINGS
from electrical_design.recovery import (
    ElectricalRealizationRecoveryContext,
    deterministic_action_input_signature,
)


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += float(seconds)


class NullCache:
    def get_for_candidate(self, *_args, **_kwargs):
        return None

    def get_latest_for_candidate(self, *_args, **_kwargs):
        return None

    def put(self, _candidate):
        return None


def test_reachability_aware_borrowing_reclaims_blocked_future_reserves() -> None:
    clock = FakeClock()
    context = ElectricalRealizationRecoveryContext(
        max_elapsed_seconds=600,
        max_global_operations=71,
        max_evidence_retrieval_attempts=80,
        clock=clock,
    )
    clock.advance(510.0)

    # With the old static future floors, targeted evidence was blocked here even
    # though 90 seconds remained. v8 makes the future-unlock tail soft: it decays
    # as the global deadline approaches instead of stranding a fixed 30 seconds.
    context.set_reachable_phases(["targeted_unresolved_retry"])
    assert context.remaining_seconds == 90.0
    assert context.future_unlock_reserve_seconds == 30.0
    assert context.phase_available_seconds("targeted_unresolved_retry") == 76.5
    assert context.action_budget_available("resolve_evidence") is True
    assert context.deadline_for_action("resolve_evidence") == 586.5

    # If downstream work is genuinely reachable, its reserve participates again.
    context.set_reachable_phases([
        "targeted_unresolved_retry",
        "compatibility_review",
        "physical_terminals",
        "support_synthesis",
        "semantic_netlist",
        "erc_repair",
        "schematic_compilation",
    ])
    assert context.phase_available_seconds("targeted_unresolved_retry") == 4.0
    # The part resolver's minimum-viable-attempt guard prevents this tiny tail
    # from starting a full network proof operation; the scheduler itself still
    # exposes the final bounded shutdown margin.
    assert context.action_budget_available("resolve_evidence") is True


def _signature_revision() -> dict:
    return {
        "selected_parts": [
            {
                "component_id": "a",
                "manufacturer": "Acme",
                "mpn": "A-1",
                "exact_part": "A-1",
                "part_resolution_state": "INTERFACE_VERIFIED",
                "schematic_ready": True,
                "evidence_revision": "evidence-a-1",
                "interfaces": ["UART"],
            },
            {
                "component_id": "b",
                "manufacturer": "Acme",
                "mpn": "B-1",
                "exact_part": "B-1",
                "part_resolution_state": "IDENTITY_SELECTED",
                "schematic_ready": False,
                "evidence_revision": "evidence-b-1",
            },
        ],
        "part_resolution_summary": {
            "required_component_ids": ["a", "b"],
            "schematic_ready_component_ids": ["a"],
            "schematic_evidence_incomplete_component_ids": ["b"],
        },
        "interface_intents": [
            {
                "architecture_interface_id": "uart-a",
                "protocol": "UART",
                "source": {"component_id": "a", "logical_role": "TX", "direction": "out"},
                "target": {"component_id": "peer", "logical_role": "RX", "direction": "in"},
            }
        ],
    }


def test_terminal_signature_ignores_unrelated_global_part_progress() -> None:
    revision = _signature_revision()
    item = {"action": "hydrate_physical_terminals", "component_ids": ["a"]}
    first = deterministic_action_input_signature(revision, "hydrate_physical_terminals", item)

    unrelated = deepcopy(revision)
    unrelated["part_resolution_summary"]["schematic_ready_component_ids"].append("b")
    unrelated["part_resolution_summary"]["schematic_evidence_incomplete_component_ids"] = []
    unrelated["selected_parts"][1]["evidence_revision"] = "evidence-b-2"
    second = deterministic_action_input_signature(unrelated, "hydrate_physical_terminals", item)
    assert second == first

    target_changed = deepcopy(revision)
    target_changed["selected_parts"][0]["evidence_revision"] = "evidence-a-2"
    third = deterministic_action_input_signature(target_changed, "hydrate_physical_terminals", item)
    assert third != first


def test_targeted_rating_extraction_does_not_force_web_revalidation() -> None:
    calls: list[bool] = []

    class Provider:
        def resolve_rating_evidence(self, candidate, *, force=False, escalation=""):
            calls.append(bool(force))
            result = deepcopy(candidate)
            result["ratings"] = {"supply_voltage_max_v": 5.5}
            return result

    service = PartResolutionService(provider=Provider(), cache=NullCache())
    candidate = {
        "component_id": "motor",
        "manufacturer": "Acme",
        "mpn": "MOTOR-1",
        "exact_part": "MOTOR-1",
        "implementation_level": "external_device",
        "source_kind": "manufacturer",
    }
    result = service._resolve_evidence(
        candidate,
        force=True,  # outer resolve_evidence action is forced
        proof_task=EXTRACT_RATINGS,
    )
    assert calls == [False]
    assert result["ratings"]["supply_voltage_max_v"] == 5.5


def test_generated_generic_sku_is_not_treated_as_grounded_exact_product() -> None:
    synthetic = {
        "manufacturer": "",
        "mpn": "LIPO-4S1P-2200",
        "exact_part": "LIPO-4S1P-2200",
        "source_kind": "model",
        "source_provider": "llm_candidate_discovery",
    }
    assert _candidate_has_external_identity_anchor(synthetic) is False
    assert _looks_like_synthetic_model_identity(synthetic) is True

    branded = {
        "manufacturer": "CNHL",
        "exact_part": "CNHL Black Series 4S 2200mAh 100C LiPo",
        "source_kind": "model",
    }
    assert _looks_like_synthetic_model_identity(branded) is False

    anchored = {
        **synthetic,
        "manufacturer": "Acme Battery",
        "manufacturer_product_url": "https://acme.example/products/lipo-4s1p-2200",
        "manufacturer_domain_trusted": True,
    }
    assert _candidate_has_external_identity_anchor(anchored) is True
    assert _looks_like_synthetic_model_identity(anchored) is False


def test_evidence_substage_telemetry_reports_exact_failure_stage(capsys) -> None:
    events: list[dict] = []
    provider = ExistingEvidenceProvider(progress_callback=lambda event: events.append(dict(event)))
    candidate = {"component_id": "esc", "evidence_attempt_diagnostics": []}
    resolved = {
        "evidence_attempt_diagnostics": [
            {
                "component_id": "esc",
                "action_attempted": "fetch_parse_bind_promote_official_pdf",
                "provider": "manufacturer",
                "source_domain": "example.com",
                "fetch_success": True,
                "parse_success": True,
                "identity_binding_result": "",
                "extracted_fact_count": 4,
                "proof_field_promoted": False,
                "terminal_failure_reason": "IDENTITY_BINDING_FAILED",
                "elapsed_ms": 1234,
            }
        ]
    }
    provider._emit_attempt_telemetry(candidate, resolved)
    output = capsys.readouterr().out
    assert "EVIDENCE SUBSTAGE component=esc" in output
    assert "failure=IDENTITY_BINDING_FAILED" in output
    assert "elapsed_ms=1234" in output
    assert events[-1]["stage"] == "evidence_substage"
    assert events[-1]["terminal_failure_reason"] == "IDENTITY_BINDING_FAILED"
