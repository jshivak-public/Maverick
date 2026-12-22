from __future__ import annotations

from copy import deepcopy

from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService


class NullProvider:
    def search_candidates(self, *_args, **_kwargs):
        return []

    def resolve_evidence(self, candidate, *, force=False):
        return dict(candidate)


class EvidenceProvider:
    def __init__(self, search=None):
        self.search = search or []
        self.resolved = []
        self.search_calls = 0

    def search_candidates(self, *_args, **_kwargs):
        self.search_calls += 1
        return deepcopy(self.search)

    def resolve_evidence(self, candidate, *, force=False):
        result = deepcopy(dict(candidate))
        identity = result.get("mpn") or result.get("product_code") or result.get("exact_part") or "part"
        self.resolved.append(identity)
        if result.get("no_datasheet"):
            result["evidence_ids"] = ["evidence_identity_only"]
            return result
        if not result.get("datasheet_url"):
            result["datasheet_url"] = f"https://manufacturer.example/{identity}.pdf"
        result["evidence_ids"] = list(dict.fromkeys([*result.get("evidence_ids", []), f"datasheet:{identity}"]))
        result.setdefault("evidence_revision", f"sha256:{identity}:revA")
        return result


def _service(tmp_path, provider=None):
    return PartResolutionService(
        provider=provider or NullProvider(),
        cache=NormalizedPartEvidenceCache(tmp_path / "parts"),
    )


def _part(realization, component_id):
    return next(item for item in realization["selected_parts"] if item["component_id"] == component_id)


def _requirements(realization, component_id):
    return [item for item in realization["electrical_requirements"] if item.get("subject_id") == component_id]


def test_generic_mcu_searches_but_rejects_wrong_implementation_level(tmp_path):
    provider = EvidenceProvider(search=[{
        "manufacturer": "Should Not Be Auto-Selected",
        "mpn": "FIRST-DISTRIBUTOR-HIT",
        "part_type": "ic",
    }])
    source = {
        "project_id": "generic_mcu",
        "components": [{"id": "controller", "type": "Microcontroller", "label": "STM32F405 board"}],
        "connections": [],
    }
    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "controller")

    assert provider.search_calls == 1
    assert part["manufacturer"] == ""
    assert part["mpn"] == ""
    assert part["selection_status"] == "unresolved"
    assert any("implementation type bare_ic does not match required board_module" in reason for reason in part["rejection_reasons"])
    assert result["part_resolution_status"] == "parts_unresolved"
    assert result["wiring_ready"] is False


def test_exact_module_with_known_identity_resolves_as_module_without_distributor_mpn(tmp_path):
    provider = EvidenceProvider()
    source = {
        "project_id": "module",
        "components": [{
            "id": "sensor",
            "type": "Sensor",
            "component_form": "prebuilt_module",
            "manufacturer": "Adafruit",
            "product_code": "SENSE-100",
            "product_name": "Adafruit Sense 100 Breakout",
            "manufacturer_product_url": "https://www.adafruit.com/product/100",
            "evidence": {
                "evidence_ids": ["official_product:100"],
                "external_pads": [
                    {"name": "VIN", "pin_number": "1"},
                    {"name": "GND", "pin_number": "2"},
                    {"name": "SDA", "pin_number": "3"},
                    {"name": "SCL", "pin_number": "4"},
                ],
            },
        }],
        "connections": [],
    }
    result = _service(tmp_path, provider).resolve(source, allow_provider_search=False)
    part = _part(result, "sensor")
    role = next(item for item in result["implementation_roles"] if item["component_id"] == "sensor")

    assert role["implementation_class"] in {"prebuilt_module", "board_module"}
    assert role["requires_internal_circuit_synthesis"] is False
    assert part["mpn"] == ""
    assert part["product_code"] == "SENSE-100"
    assert part["manufacturer_domain_trusted"] is True
    assert part["evidence_ids"]
    assert part["selection_status"] == "document_supported"
    assert result["part_resolution_status"] == "parts_resolved"
    assert result["parts_ready"] is True
    # Part resolution intentionally stops at the part/evidence authority
    # boundary. Terminal hydration is advanced by the realization convergence
    # engine on a later production iteration.
    assert result["wiring_ready"] is False
    assert result["terminal_resolution_status"] != "terminals_resolved"


def test_bare_ic_candidate_resolves_as_bare_ic(tmp_path):
    provider = EvidenceProvider()
    source = {
        "project_id": "bare_ic",
        "components": [{
            "id": "mcu",
            "type": "Microcontroller",
            "part_candidates": [{
                "manufacturer": "Acme Semiconductor",
                "mpn": "ACM32F405RGT6",
                "exact_part": "ACM32F405RGT6",
                "part_type": "ic",
                "package": "LQFP64",
                "source_kind": "manufacturer",
            }],
        }],
        "connections": [],
    }
    result = _service(tmp_path, provider).resolve(source, allow_provider_search=False)
    part = _part(result, "mcu")
    role = next(item for item in result["implementation_roles"] if item["component_id"] == "mcu")

    assert part["implementation_level"] == "bare_ic"
    assert role["implementation_class"] == "bare_ic"
    assert role["requires_internal_circuit_synthesis"] is True
    assert "support_circuit" in {item["kind"] for item in _requirements(result, "mcu")}


def test_candidate_failing_voltage_range_is_rejected(tmp_path):
    provider = EvidenceProvider(search=[{
        "manufacturer": "Acme Power",
        "mpn": "LOWV-1",
        "part_type": "ic",
        "source_kind": "distributor",
        "specifications": {"supply_voltage_min_v": 1.8, "supply_voltage_max_v": 3.6},
    }])
    source = {
        "project_id": "voltage_reject",
        "components": [{
            "id": "reg",
            "type": "Regulator",
            "electrical_constraints": {"supply_voltage_v": 5.0},
        }],
        "connections": [],
    }
    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "reg")

    assert part["mpn"] == ""
    assert part["hard_constraint_pass"] is False
    assert any("outside candidate range" in reason for reason in part["rejection_reasons"])
    assert provider.resolved == []
    assert result["wiring_ready"] is False


def test_candidate_failing_current_requirement_is_rejected(tmp_path):
    provider = EvidenceProvider(search=[{
        "manufacturer": "Acme Drivers",
        "mpn": "DRV-1A",
        "part_type": "ic",
        "source_kind": "distributor",
        "specifications": {"max_output_current_a": 1.0},
    }])
    source = {
        "project_id": "current_reject",
        "components": [{
            "id": "driver",
            "type": "Motor Driver",
            "electrical_constraints": {"min_output_current_a": 2.5},
        }],
        "connections": [],
    }
    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "driver")

    assert part["mpn"] == ""
    assert part["hard_constraint_pass"] is False
    assert any("below required" in reason for reason in part["rejection_reasons"])
    assert result["part_resolution_status"] == "parts_unresolved"


def test_selected_part_traces_back_to_architecture_role(tmp_path):
    provider = EvidenceProvider()
    source = {
        "project_id": "trace",
        "revision": 7,
        "system_revision_id": "trace:system_revision:7:abc",
        "components": [{
            "id": "adc_role",
            "type": "ADC",
            "requirement_ids": ["req_precision"],
            "part_candidates": [{
                "manufacturer": "Acme Analog",
                "mpn": "ADC-16-1",
                "part_type": "ic",
                "source_kind": "manufacturer",
            }],
        }],
        "connections": [],
    }
    result = _service(tmp_path, provider).resolve(source, allow_provider_search=False)
    part = _part(result, "adc_role")

    assert part["traceability"]["architecture_revision_id"] == source["system_revision_id"]
    assert part["traceability"]["architecture_component_ids"] == ["adc_role"]
    assert part["traceability"]["requirement_ids"] == ["req_precision"]
    assert part["evidence_ids"]


def test_unknown_lifecycle_is_verification_obligation_not_invented(tmp_path):
    provider = EvidenceProvider()
    source = {
        "project_id": "lifecycle",
        "components": [{
            "id": "transceiver",
            "type": "Transceiver",
            "component_form": "bare_ic",
            "manufacturer": "Acme RF",
            "mpn": "RF-1000",
            "lifecycle_status": "active_or_unverified",
        }],
        "connections": [],
    }
    result = _service(tmp_path, provider).resolve(source, allow_provider_search=False)
    part = _part(result, "transceiver")
    lifecycle = next(item for item in _requirements(result, "transceiver") if item["kind"] == "lifecycle_status")

    assert part["lifecycle_status"] == ""
    assert lifecycle["status"] == "unresolved"
    assert lifecycle["metadata"]["lifecycle_status"] == ""
    # Lifecycle/procurement verification remains open, but electrical identity
    # can still be ready for the later pin-resolution stage.
    assert result["part_resolution_status"] == "parts_resolved"


def test_unavailable_datasheet_prevents_fully_resolved_status(tmp_path):
    provider = EvidenceProvider()
    source = {
        "project_id": "no_datasheet",
        "components": [{
            "id": "charger",
            "type": "Battery Charger",
            "part_candidates": [{
                "manufacturer": "Acme Power",
                "mpn": "CHG-42",
                "part_type": "ic",
                "source_kind": "manufacturer",
                "no_datasheet": True,
            }],
        }],
        "connections": [],
    }
    result = _service(tmp_path, provider).resolve(source, allow_provider_search=False)
    part = _part(result, "charger")

    assert part["mpn"] == "CHG-42"
    assert part["datasheet_url"] == ""
    assert part["selection_status"] == "proposed"
    assert result["part_resolution_status"] == "evidence_incomplete"
    assert result["wiring_ready"] is False


def test_mechanical_only_component_is_ignored_by_part_selection(tmp_path):
    source = {
        "project_id": "mechanical",
        "components": [{
            "id": "propeller",
            "type": "Mechanical",
            "domain": "mechanical",
            "layer": "mechanical",
            "label": "Propeller",
        }],
        "connections": [],
    }
    result = _service(tmp_path).resolve(source)

    assert result["selected_parts"] == []
    assert result["part_resolution_attempt"]["candidate_audit"] == []
    assert result["part_resolution_summary"]["mechanical_only_ignored_count"] == 1


def test_normalized_part_cache_is_revision_keyed(tmp_path):
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    rev_a = {
        "manufacturer": "Acme",
        "mpn": "PART-1",
        "evidence_revision": "rev-a",
        "datasheet_url": "https://manufacturer.example/PART-1-a.pdf",
    }
    rev_b = {
        "manufacturer": "Acme",
        "mpn": "PART-1",
        "evidence_revision": "rev-b",
        "datasheet_url": "https://manufacturer.example/PART-1-b.pdf",
    }
    cache.put(rev_a)
    cache.put(rev_b)

    assert cache.get_record("Acme", "PART-1", "rev-a")["datasheet_url"].endswith("-a.pdf")
    assert cache.get_record("Acme", "PART-1", "rev-b")["datasheet_url"].endswith("-b.pdf")
    assert cache.get_latest_record("Acme", "PART-1")["evidence_revision"] == "rev-b"


def test_targeted_part_resolution_preserves_non_target_durable_part_state(tmp_path):
    source = {
        "project_id": "target_scope",
        "components": [
            {
                "id": "a",
                "type": "Module",
                "component_form": "prebuilt_module",
                "part_candidates": [{
                    "manufacturer": "Acme Devices",
                    "mpn": "MOD-A",
                    "part_type": "module",
                    "source_kind": "manufacturer",
                    "no_datasheet": True,
                }],
            },
            {
                "id": "b",
                "type": "Module",
                "component_form": "prebuilt_module",
                "part_candidates": [{
                    "manufacturer": "Acme Devices",
                    "mpn": "MOD-B",
                    "part_type": "module",
                    "source_kind": "manufacturer",
                }],
            },
        ],
        "connections": [],
    }
    first_provider = EvidenceProvider()
    first = _service(tmp_path / "first", first_provider).resolve(source, allow_provider_search=False)
    prior_b = deepcopy(_part(first, "b"))
    assert prior_b["mpn"] == "MOD-B"
    assert prior_b.get("evidence_ids")

    retry_provider = EvidenceProvider()
    retried = _service(tmp_path / "retry", retry_provider).resolve(
        source,
        existing_revision=first,
        allow_provider_search=False,
        eligible_component_ids=["a"],
    )

    assert retry_provider.resolved == ["MOD-A"]
    retried_b = _part(retried, "b")
    assert retried_b["mpn"] == prior_b["mpn"]
    assert retried_b.get("evidence_ids") == prior_b.get("evidence_ids")
