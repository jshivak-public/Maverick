from __future__ import annotations

from copy import deepcopy

import pytest

import electrical_design.manufacturer_registry as registry_module
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService
from electrical_design.selection_contract import expand_composite_requirement_source, exact_identity_record


class SelectionProvider:
    """Deterministic provider that separates candidate discovery from evidence."""

    def __init__(self, *, candidates=None, evidence=None, replacements=None):
        self.candidates = deepcopy(candidates or {})
        self.evidence = deepcopy(evidence or {})
        self.replacements = deepcopy(replacements or {})
        self.calls: list[tuple[str, str, str]] = []
        self.resolve_calls: list[str] = []

    def _component_values(self, mapping, component):
        return deepcopy(mapping.get((component or {}).get("id", ""), []))

    def normalize_identity(self, query, *, component=None, **_kwargs):
        self.calls.append(("normalize_identity", query, (component or {}).get("id", "")))
        return []

    def search_manufacturer_candidates(self, query, *, component=None, **_kwargs):
        self.calls.append(("search_manufacturer_candidates", query, (component or {}).get("id", "")))
        return []

    def propose_product_candidates(self, query, *, component=None, **_kwargs):
        self.calls.append(("propose_product_candidates", query, (component or {}).get("id", "")))
        values = self._component_values(self.candidates, component)
        for value in values:
            value.setdefault("source_kind", "model")
            value.setdefault("source_provider", "candidate_discovery")
        return values

    def search_candidates(self, query, *, component=None, **_kwargs):
        self.calls.append(("search_candidates", query, (component or {}).get("id", "")))
        return []

    def search_compatible_candidates(self, query, *, component=None, **_kwargs):
        self.calls.append(("search_compatible_candidates", query, (component or {}).get("id", "")))
        return self._component_values(self.replacements, component)

    def resolve_evidence(self, candidate, *, force=False):
        result = deepcopy(dict(candidate))
        identity = str(result.get("mpn") or result.get("product_code") or result.get("exact_part") or "")
        self.resolve_calls.append(identity)
        override = self.evidence.get(identity)
        if isinstance(override, dict):
            result.update(deepcopy(override))
        return result


@pytest.fixture(autouse=True)
def isolated_manufacturer_registry(tmp_path, monkeypatch):
    registry = ManufacturerRegistry(tmp_path / "manufacturer_registry.json")
    monkeypatch.setattr(registry_module, "_DEFAULT_REGISTRY", registry)
    yield registry
    monkeypatch.setattr(registry_module, "_DEFAULT_REGISTRY", None)


def _service(tmp_path, provider):
    return PartResolutionService(
        provider=provider,
        cache=NormalizedPartEvidenceCache(tmp_path / "part_cache"),
    )


def _part(result, component_id):
    return next(item for item in result["selected_parts"] if item["component_id"] == component_id)


def _official_module(identity, manufacturer, *, ratings=None, interfaces=None):
    slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in identity).strip("-")
    evidence_id = f"official:{slug}"
    url = f"https://manufacturer.example/products/{slug}"
    evidence = {
        "evidence_ids": [evidence_id],
        "external_pads": [{"name": "POWER"}, {"name": "GND"}],
        "interfaces": list(interfaces or ["power"]),
        "ratings": deepcopy(ratings or {"nominal_voltage_v": 14.8}),
    }
    return {
        "manufacturer": manufacturer,
        "manufacturer_product_url": url,
        "manufacturer_domain_trusted": True,
        "source_kind": "manufacturer",
        "source_provider": "official_manufacturer",
        "evidence_ids": [evidence_id],
        "evidence": evidence,
        "interfaces": list(interfaces or ["power"]),
        "ratings": deepcopy(ratings or {"nominal_voltage_v": 14.8}),
    }


def _official_ic(mpn):
    return {
        "manufacturer": "STMicroelectronics",
        "mpn": mpn,
        "exact_part": mpn,
        "implementation_level": "bare_ic",
        "datasheet_url": f"https://www.st.com/resource/en/datasheet/{mpn.lower()}.pdf",
        "evidence_ids": [f"datasheet:{mpn}"],
    }


def test_generic_battery_requirement_selects_real_product_before_evidence(tmp_path):
    requirement = "4S LiPo protected rechargeable battery pack"
    bad = {
        "manufacturer": "BadCell",
        "exact_part": "BadCell 3S 1800 Pack",
        "product_code": "BC-3S-1800",
        "implementation_level": "prebuilt_module",
        "specifications": {"series_cells": 3, "chemistry": "lipo", "capacity_mah": 1800},
    }
    good = {
        "manufacturer": "Tattu",
        "exact_part": "Tattu R-Line 4S 1800mAh 75C",
        "product_code": "TA-R4S-1800-75",
        "implementation_level": "prebuilt_module",
        "specifications": {"series_cells": 4, "chemistry": "lipo", "capacity_mah": 1800},
    }
    provider = SelectionProvider(
        candidates={"battery": [bad, good]},
        evidence={"TA-R4S-1800-75": _official_module("TA-R4S-1800-75", "Tattu")},
    )
    source = {
        "project_id": "battery-selection",
        "components": [{
            "id": "battery",
            "type": "Battery Pack",
            "component_form": "prebuilt_module",
            "exact_part": requirement,  # legacy architecture shape: requirement prose in exact_part
            "selection_constraints": {"min_capacity_mah": 1500},
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "battery")

    assert part["implementation_requirement"]["description"] == requirement
    assert part["implementation_requirement"]["requires_product_selection"] is True
    assert part["selection_constraints"]["series_cells"] == 4
    assert part["selection_constraints"]["chemistry"] == "lipo"
    assert part["selected_exact_identity"]["product_code"] == "TA-R4S-1800-75"
    assert part["candidate_identity"]["kind"] == "candidate_identity"
    assert part["maverick_replaceable_identity"] is True
    assert requirement not in provider.resolve_calls
    assert "BC-3S-1800" not in provider.resolve_calls
    assert provider.resolve_calls == ["TA-R4S-1800-75"]


def test_generic_blheli_esc_requirement_is_filtered_then_verified(tmp_path):
    requirement = "BLHeli-compatible ESC"
    bad = {
        "manufacturer": "LegacyESC",
        "exact_part": "LegacyESC 35A",
        "product_code": "LE-35",
        "implementation_level": "prebuilt_module",
        "specifications": {"firmware_compatibility": "SimonK", "max_current_a": 35},
    }
    good = {
        "manufacturer": "SpeedyBee",
        "exact_part": "SpeedyBee BLS 50A ESC",
        "product_code": "SB-BLS50",
        "implementation_level": "prebuilt_module",
        "specifications": {"firmware_compatibility": "BLHeli_S", "max_current_a": 50},
    }
    provider = SelectionProvider(
        candidates={"esc": [bad, good]},
        evidence={"SB-BLS50": _official_module("SB-BLS50", "SpeedyBee")},
    )
    source = {
        "project_id": "esc-selection",
        "components": [{
            "id": "esc",
            "type": "Electronic Speed Controller",
            "component_form": "prebuilt_module",
            "implementation_requirement": requirement,
            "part_search_query": requirement,
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "esc")

    assert part["selection_constraints"]["firmware_compatibility"] == "blheli"
    assert part["selected_exact_identity"]["product_code"] == "SB-BLS50"
    assert requirement not in provider.resolve_calls
    assert provider.resolve_calls == ["SB-BLS50"]


def test_generic_motor_requirement_rejects_current_incompatible_candidate(tmp_path):
    requirement = "brushless motor 2300KV satisfying 35A requirement"
    bad = {
        "manufacturer": "MotorCo",
        "exact_part": "MotorCo 2300KV Lite",
        "product_code": "MC-2300-L",
        "implementation_level": "external_device",
        "specifications": {"motor_type": "brushless", "motor_kv": 2300, "max_current_a": 20},
    }
    good = {
        "manufacturer": "T-Motor",
        "exact_part": "T-Motor F60 Pro 2300KV",
        "product_code": "TM-F60P-2300",
        "implementation_level": "external_device",
        "specifications": {"motor_type": "brushless", "motor_kv": 2300, "max_current_a": 45},
    }
    provider = SelectionProvider(
        candidates={"motor": [bad, good]},
        evidence={"TM-F60P-2300": _official_module(
            "TM-F60P-2300", "T-Motor",
            ratings={"motor_kv": 2300, "max_current_a": 45},
            interfaces=["three_phase_motor"],
        )},
    )
    source = {
        "project_id": "motor-selection",
        "components": [{
            "id": "motor",
            "type": "Brushless Motor",
            "component_form": "external_device",
            "implementation_requirement": requirement,
            "part_search_query": requirement,
            "selection_constraints": {"min_output_current_a": 35},
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "motor")

    assert part["selection_constraints"]["motor_kv"] == 2300
    assert part["selection_constraints"]["motor_type"] == "brushless"
    assert part["selected_exact_identity"]["product_code"] == "TM-F60P-2300"
    assert requirement not in provider.resolve_calls
    assert "MC-2300-L" not in provider.resolve_calls
    assert provider.resolve_calls == ["TM-F60P-2300"]


def test_exact_stm32_remains_exact_and_does_not_enter_product_selection(tmp_path):
    mpn = "STM32G0B1CBT6"
    provider = SelectionProvider()
    source = {
        "project_id": "exact-stm32",
        "components": [{
            "id": "mcu",
            "type": "Microcontroller",
            "component_form": "bare_ic",
            **_official_ic(mpn),
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "mcu")

    assert part["selected_exact_identity"]["mpn"] == mpn
    assert part["implementation_requirement"]["requires_product_selection"] is False
    assert "product_selection" not in part["resolution_diagnostics"]["strategies_attempted"]
    assert provider.resolve_calls == []


def test_user_locked_exact_part_is_preserved_when_undocumented(tmp_path):
    identity = "LockedVendor LOCK-100"
    provider = SelectionProvider(
        replacements={"locked": [{
            "manufacturer": "ReplacementVendor",
            "exact_part": "ReplacementVendor RV-200",
            "product_code": "RV-200",
            "implementation_level": "prebuilt_module",
        }]},
    )
    source = {
        "project_id": "locked-part",
        "components": [{
            "id": "locked",
            "type": "External Module",
            "component_form": "prebuilt_module",
            "manufacturer": "LockedVendor",
            "exact_part": identity,
            "product_code": "LOCK-100",
            "part_selection_locked": True,
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "locked")

    assert part["selected_exact_identity"]["product_code"] == "LOCK-100"
    assert part["user_locked_identity"] is True
    assert part["maverick_replaceable_identity"] is False
    assert not part.get("replacement_of_identity")
    assert not any(call[0] == "search_compatible_candidates" for call in provider.calls)
    assert result["part_resolution_status"] != "parts_resolved"


def test_maverick_proposed_exact_part_can_transition_to_verified_replacement(tmp_path):
    original = "Acme CAM-X1"
    replacement = {
        "manufacturer": "VerifiedCam",
        "exact_part": "VerifiedCam CAM-X2",
        "product_code": "CAM-X2",
        "implementation_level": "prebuilt_module",
    }
    provider = SelectionProvider(
        replacements={"camera": [replacement]},
        evidence={"CAM-X2": _official_module("CAM-X2", "VerifiedCam")},
    )
    source = {
        "project_id": "replaceable-part",
        "components": [{
            "id": "camera",
            "type": "Camera Module",
            "component_form": "prebuilt_module",
            "manufacturer": "Acme",
            "exact_part": original,
            "product_code": "CAM-X1",
            "allow_replacement": True,
            "replacement_requested_by_user": True,
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "camera")

    assert part["selected_exact_identity"]["product_code"] == "CAM-X2"
    assert part["user_locked_identity"] is False
    assert part["maverick_replaceable_identity"] is True
    assert part["replacement_of_identity"] == "CAM-X1"
    assert "CAM-X2" in provider.resolve_calls


def test_composite_protection_requirement_is_split_before_part_resolution(tmp_path):
    source = {
        "project_id": "composite-protection",
        "components": [{
            "id": "protection",
            "type": "Protection Chain",
            "component_form": "discrete_component",
            "exact_part": "fuse + diode + TVS",
        }],
        "connections": [
            {"id": "vin-protect", "from": "vin", "to": "protection"},
            {"id": "protect-load", "from": "protection", "to": "load"},
        ],
    }
    expanded = expand_composite_requirement_source(source)
    provider = SelectionProvider()
    result = _service(tmp_path, provider).resolve(source)

    component_ids = {part["component_id"] for part in result["selected_parts"]}
    assert "protection" not in component_ids
    assert {"protection__fuse", "protection__diode", "protection__tvs"}.issubset(component_ids)
    for component_id in ("protection__fuse", "protection__diode", "protection__tvs"):
        part = _part(result, component_id)
        assert part["selected_exact_identity"] == {}
        assert part["exact_part"] == ""
        assert part["implementation_requirement"]["requires_product_selection"] is True

    split = result["part_resolution_summary"]["composite_requirement_splits"][0]
    assert split["split_component_ids"] == ["protection__fuse", "protection__diode", "protection__tvs"]
    assert len(split["derived_connection_ids"]) == 2
    expanded_connections = expanded["connections"]
    assert any(item["id"].startswith("protection__series__") for item in expanded_connections)
    assert any(item["id"].startswith("protection__shunt__") for item in expanded_connections)
    assert "fuse + diode + TVS" not in provider.resolve_calls


def test_commercial_battery_candidate_discovery_uses_public_web_hints(monkeypatch):
    import json
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module
    evidence = _load_schematic_evidence_module()

    captured = {}
    monkeypatch.setattr(
        evidence,
        "_web_search_urls",
        lambda query, max_results=8, **kwargs: [
            "https://www.tattu.com/tattu-r-line-version-5-0-2200mah-4s-150c-lipo-battery-pack.html"
        ],
    )

    def fake_llm_json(*, user_prompt, **kwargs):
        captured.update(json.loads(user_prompt))
        return {
            "candidates": [{
                "manufacturer": "Tattu",
                "exact_part": "Tattu R-Line Version 5.0 2200mAh 4S 150C LiPo Battery",
                "mpn_or_product_code": "TATTU-RLINE-V5-2200-4S-150C",
                "official_domain_hypothesis": "tattu.com",
                "official_product_url_hypothesis": "https://www.tattu.com/tattu-r-line-version-5-0-2200mah-4s-150c-lipo-battery-pack.html",
                "reason": "Concrete 4S 2200mAh product indicated by discovery URL.",
            }]
        }

    monkeypatch.setattr(evidence, "call_llm_json", fake_llm_json)
    values = evidence.propose_product_candidates(
        "4S LiPo protected rechargeable battery pack",
        component={"id": "battery", "implementation_class": "external_device"},
        constraints={"series_cells": 4, "chemistry": "lipo", "min_capacity_mah": 2200},
        source={},
    )

    assert captured["public_web_discovery_urls"]
    assert "4s" in captured["public_web_discovery_urls"][0].casefold()
    assert values[0]["manufacturer"] == "Tattu"
    assert values[0]["product_code"] == "TATTU-RLINE-V5-2200-4S-150C"
    assert values[0]["candidate_discovery_unverified"] is True


def test_digit_bearing_generic_esc_name_does_not_become_exact_identity():
    component = {
        "id": "esc",
        "name": "4-channel 4-in-1 electronic speed controller",
        "label": "4-channel 4-in-1 electronic speed controller",
        "part_search_query": "BLHeli_32-compatible 4-in-1 ESC rated for 4S",
        "implementation_requirement": {
            "kind": "implementation_requirement",
            "description": "BLHeli_32-compatible 4-in-1 ESC rated for 4S",
            "requires_product_selection": True,
        },
    }
    assert exact_identity_record(component) == {}


def test_generic_display_label_without_search_query_does_not_become_exact_architecture_identity():
    # Older compact/checkpoint payloads may lose part_search_query.  The display
    # label still must not become a physical product identity unless it is
    # manufacturer-qualified or supplied through a concrete identity field.
    from electrical_design.part_resolution import _specific_architecture_identity

    component = {
        "id": "esc",
        "name": "4-channel 4-in-1 electronic speed controller",
        "label": "4-channel 4-in-1 electronic speed controller",
        "implementation_class": "prebuilt_module",
    }
    assert _specific_architecture_identity(component) == ""


def test_manufacturer_qualified_product_name_can_still_be_used_as_architecture_identity():
    from electrical_design.part_resolution import _specific_architecture_identity

    component = {
        "id": "camera",
        "manufacturer": "RunCam",
        "product_name": "RunCam Phoenix 2",
        "name": "Analog FPV camera",
        "implementation_class": "prebuilt_module",
    }
    assert _specific_architecture_identity(component) == "RunCam Phoenix 2"
