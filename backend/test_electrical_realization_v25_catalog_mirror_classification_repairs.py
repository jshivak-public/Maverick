from __future__ import annotations

import sys
import types

from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.part_resolution import _infer_implementation_level


def test_concrete_stm32_overrides_conservative_prebuilt_module_fallback() -> None:
    component = {
        "id": "primary_controller",
        "canonical_role": "primary_controller",
        "type": "microcontroller",
        "implementation_level": "prebuilt_module",
        "manufacturer": "STMicroelectronics",
        "mpn": "STM32G0B1CBT6",
    }
    candidate = {
        "implementation_level": "prebuilt_module",
        "manufacturer": "STMicroelectronics",
        "mpn": "STM32G0B1CBT6",
        "exact_part": "STM32G0B1CBT6",
    }
    assert _infer_implementation_level(candidate, "prebuilt_module", component=component) == "bare_ic"


def test_concrete_voltage_supervisor_overrides_generic_module_fallback() -> None:
    component = {
        "id": "voltage_reset_supervisor",
        "canonical_role": "voltage_reset_supervisor",
        "type": "voltage supervisor",
        "implementation_level": "prebuilt_module",
    }
    candidate = {
        "implementation_level": "prebuilt_module",
        "manufacturer": "Texas Instruments",
        "mpn": "TPS3839G33DBZR",
        "exact_part": "TPS3839G33DBZR",
    }
    assert _infer_implementation_level(candidate, "prebuilt_module", component=component) == "bare_ic"


def test_assembled_controller_module_is_not_reclassified_as_bare_ic() -> None:
    component = {
        "id": "esc",
        "canonical_role": "motor_controller",
        "type": "esc",
        "is_module": True,
        "implementation_level": "prebuilt_module",
    }
    candidate = {
        "implementation_level": "prebuilt_module",
        "manufacturer": "SpeedyBee",
        "mpn": "F405-BLS-50A",
        "exact_part": "F405 BLS 50A 4-in-1 ESC module",
    }
    assert _infer_implementation_level(candidate, "prebuilt_module", component=component) == "prebuilt_module"


def test_catalog_standard_replacement_uses_distributor_lane_before_model(monkeypatch) -> None:
    calls = {"catalog": 0, "model": 0}

    def fake_lookup(query, *, deadline_monotonic=None, cancellation_check=None):
        calls["catalog"] += 1
        return [{
            "manufacturer": "Diodes Incorporated",
            "mpn": "SS34-13-F",
            "exact_part": "SS34-13-F",
            "source_kind": "distributor",
            "source_provider": "DigiKey",
            "datasheet_url": "https://example.invalid/ss34.pdf",
        }]

    def fake_model(*args, **kwargs):
        calls["model"] += 1
        return [{"manufacturer": "ModelCo", "mpn": "MODEL-1", "source_kind": "model"}]

    fake_module = types.SimpleNamespace(
        lookup_part_candidates=fake_lookup,
        propose_product_candidates=fake_model,
    )
    monkeypatch.setitem(sys.modules, "schematic_evidence", fake_module)

    provider = ExistingEvidenceProvider()
    values = provider.search_compatible_candidates(
        "reverse polarity diode",
        component={
            "id": "input_protection__diode",
            "implementation_level": "discrete_component",
            "canonical_role": "reverse_polarity_diode",
        },
    )

    assert calls == {"catalog": 1, "model": 0}
    assert values[0]["mpn"] == "SS34-13-F"


def test_finished_module_replacement_stays_off_distributor_catalog(monkeypatch) -> None:
    calls = {"catalog": 0, "model": 0}

    def fake_lookup(*args, **kwargs):
        calls["catalog"] += 1
        return [{"manufacturer": "WrongLane", "mpn": "CATALOG-ESC"}]

    def fake_model(*args, **kwargs):
        calls["model"] += 1
        return [{"manufacturer": "Holybro", "mpn": "TEKKO32-F4-45A", "source_kind": "model"}]

    fake_module = types.SimpleNamespace(
        lookup_part_candidates=fake_lookup,
        propose_product_candidates=fake_model,
    )
    monkeypatch.setitem(sys.modules, "schematic_evidence", fake_module)

    provider = ExistingEvidenceProvider()
    values = provider.search_compatible_candidates(
        "4-in-1 ESC",
        component={
            "id": "esc",
            "implementation_level": "prebuilt_module",
            "canonical_role": "motor_controller",
            "type": "esc",
        },
    )

    assert calls == {"catalog": 0, "model": 1}
    assert values[0]["manufacturer"] == "Holybro"


def test_exhausted_first_party_source_gets_one_authorized_mirror_recovery(monkeypatch) -> None:
    provider = ExistingEvidenceProvider()
    calls = []

    def fake_resolve(self, candidate, *, force=False, evidence_scope_override="", targeted_evidence_types=None, escalation=""):
        calls.append(dict(candidate))
        result = dict(candidate)
        result["evidence_records"] = [{
            "evidence_id": "manufacturer_mirror_test",
            "authority": "manufacturer",
            "source_type": "manufacturer_datasheet_mirror",
            "source_url": "https://authorized-mirror.invalid/test.pdf",
            "content_hash": "abc123",
            "identity_binding": "exact_product",
        }]
        result["evidence"] = {"document_hash": "abc123", "evidence_records": result["evidence_records"]}
        return result

    monkeypatch.setattr(provider, "resolve_evidence", types.MethodType(fake_resolve, provider))

    candidate = {
        "component_id": "mcu_test_v25_unique",
        "implementation_level": "bare_ic",
        "manufacturer": "Example Semiconductor",
        "mpn": "EXM1234A",
        "exact_part": "EXM1234A",
        "official_source_candidates": [{
            "source_url": "https://example-semiconductor.invalid/exm1234a",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "fetch_failed",
            "failure": "PROVIDER_EXHAUSTED",
        }],
    }

    result = provider.fetch_official_document_evidence(candidate)

    assert len(calls) == 1
    assert calls[0]["proof_task_authorized_mirror_only"] is True
    assert calls[0]["datasheet_url"] == ""
    assert result["authorized_mirror_recovery_attempted"] is True
    assert result.get("proof_terminal_escalation") != "waiting_for_external_evidence"


def test_finished_module_does_not_enter_authorized_mirror_recovery(monkeypatch) -> None:
    provider = ExistingEvidenceProvider()

    def fail_if_called(*args, **kwargs):
        raise AssertionError("finished module must not use catalog mirror recovery")

    monkeypatch.setattr(provider, "resolve_evidence", fail_if_called)
    candidate = {
        "component_id": "camera_test_v25_unique",
        "implementation_level": "external_device",
        "manufacturer": "Example Camera",
        "mpn": "CAM-1234",
        "exact_part": "CAM-1234",
        "official_source_candidates": [{
            "source_url": "https://camera.invalid/cam-1234",
            "source_type": "html",
            "domain_trusted": True,
            "fetch_status": "fetch_failed",
            "failure": "FETCH_NOT_FOUND",
        }],
    }

    result = provider.fetch_official_document_evidence(candidate)
    assert result["proof_terminal_escalation"] == "waiting_for_external_evidence"
