from __future__ import annotations

from copy import deepcopy

from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import (
    PartResolutionService,
    _specific_architecture_identity,
)


class SearchProvider:
    def __init__(self, candidate=None):
        self.candidate = deepcopy(candidate) if candidate else None
        self.calls = []

    def propose_product_candidates(self, query, *, component=None, **_kwargs):
        self.calls.append(("propose_product_candidates", query, (component or {}).get("id")))
        return []

    def search_candidates(self, query, *, component=None, **_kwargs):
        self.calls.append(("search_candidates", query, (component or {}).get("id")))
        return [deepcopy(self.candidate)] if self.candidate else []

    def resolve_evidence(self, candidate, *, force=False):
        self.calls.append(("resolve_evidence", candidate.get("component_id"), force))
        return deepcopy(dict(candidate))


class ExplodingProvider(SearchProvider):
    def propose_product_candidates(self, *args, **kwargs):
        raise AssertionError("resolved parts must not be rediscovered")

    def search_candidates(self, *args, **kwargs):
        raise AssertionError("resolved parts must not be rediscovered")

    def resolve_evidence(self, *args, **kwargs):
        raise AssertionError("resolved parts must not be force-refreshed in a bulk unresolved-part pass")


def _service(tmp_path, provider):
    return PartResolutionService(
        provider=provider,
        cache=NormalizedPartEvidenceCache(tmp_path / "part-cache"),
    )


def _part(result, component_id):
    return next(item for item in result["selected_parts"] if item["component_id"] == component_id)


def _complete_ic(mpn="ACME-1234"):
    return {
        "manufacturer": "Texas Instruments",
        "mpn": mpn,
        "exact_part": mpn,
        "part_type": "ic",
        "implementation_level": "bare_ic",
        "datasheet_url": f"https://www.ti.com/lit/ds/{mpn.lower()}.pdf",
        "evidence_ids": [f"datasheet:{mpn}"],
    }


def test_resolved_part_is_monotonic_across_force_evidence_pass(tmp_path):
    source = {
        "project_id": "monotonic",
        "system_revision_id": "monotonic:architecture:1",
        "components": [{"id": "mcu", "type": "IC", "component_form": "bare_ic"}],
        "connections": [],
    }
    first_provider = SearchProvider(_complete_ic())
    first = _service(tmp_path, first_provider).resolve(source)
    assert first["part_resolution_summary"]["resolved_component_count"] == 1
    assert _part(first, "mcu")["implementation_proof"]["complete"] is True

    second = _service(tmp_path, ExplodingProvider()).resolve(
        source,
        existing_revision=first,
        force=True,
    )
    assert second["part_resolution_summary"]["resolved_component_count"] == 1
    part = _part(second, "mcu")
    assert part["implementation_proof"]["complete"] is True
    assert part["resolution_diagnostics"]["retained_resolved"] is True


def test_engineering_specs_are_not_locked_as_exact_product_identity():
    for value in ("2400KV", "2.4GHz", "5V", "4S", "2200mAh", "100C", "30x30mm"):
        component = {"id": "x", "type": "External Device", "model": value}
        assert _specific_architecture_identity(component) == "", value

    assert _specific_architecture_identity({
        "id": "motor", "type": "Motor", "exact_part": "ECOII-2207-2400KV"
    }) == "ECOII-2207-2400KV"
    assert _specific_architecture_identity({
        "id": "gps", "type": "GPS", "model": "M10-5883"
    }) == "M10-5883"
    assert _specific_architecture_identity({
        "id": "battery", "type": "Battery", "exact_part": "CNHL Black Series 4S 2200mAh 100C LiPo"
    }) == "CNHL Black Series 4S 2200mAh 100C LiPo"


def test_module_resolution_does_not_fall_through_to_distributor_catalog_by_default(tmp_path):
    provider = SearchProvider()
    source = {
        "project_id": "module-no-distributor",
        "components": [{
            "id": "camera",
            "type": "Camera Module",
            "component_form": "board_module",
            "label": "Analog FPV camera module",
        }],
        "connections": [],
    }
    result = _service(tmp_path, provider).resolve(source)
    assert result["part_resolution_summary"]["resolved_component_count"] == 0
    operations = [call[0] for call in provider.calls]
    assert "propose_product_candidates" in operations
    assert "search_candidates" not in operations
