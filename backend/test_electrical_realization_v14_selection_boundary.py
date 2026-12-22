from __future__ import annotations

from copy import deepcopy

from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService
from electrical_design.proof_work_queue import SELECT_EXACT_PRODUCT, SELECT_COMPATIBLE_REPLACEMENT


class SelectionBoundaryProvider:
    def __init__(self):
        self.evidence_calls = []
        self.discovery_calls = []

    def resolve_evidence(self, candidate, *, force=False, escalation="", proof_task=""):
        self.evidence_calls.append((candidate.get("component_id"), proof_task))
        raise AssertionError("selection DAG node must not execute evidence proof")

    def normalize_identity(self, query, **kwargs):
        self.discovery_calls.append(("normalize_identity", query))
        return []

    def search_manufacturer_candidates(self, query, **kwargs):
        self.discovery_calls.append(("search_manufacturer_candidates", query))
        return []

    def propose_product_candidates(self, query, **kwargs):
        self.discovery_calls.append(("propose_product_candidates", query))
        return []

    def search_candidates(self, query, **kwargs):
        self.discovery_calls.append(("search_candidates", query))
        return []

    def search_compatible_candidates(self, query, **kwargs):
        self.discovery_calls.append(("search_compatible_candidates", query))
        return [{
            "manufacturer": "SpeedyBee",
            "exact_part": "SpeedyBee BLHeli32 55A 4-in-1 ESC",
            "mpn": "SB-55A-4IN1",
            "source_kind": "manufacturer_discovery",
            "manufacturer_product_url": "https://www.speedybee.com/example-esc",
        }]


def _service(tmp_path, provider):
    return PartResolutionService(
        provider=provider,
        cache=NormalizedPartEvidenceCache(tmp_path / "parts"),
    )


def _selected(revision, component_id="esc"):
    return next(item for item in revision["selected_parts"] if item.get("component_id") == component_id)


def test_select_exact_product_checkpoints_identity_without_running_evidence(tmp_path):
    provider = SelectionBoundaryProvider()
    source = {
        "project_id": "v14-select-only",
        "system_revision_id": "v14-select-only:architecture:1",
        "components": [{
            "id": "esc",
            "type": "Electronic Speed Controller",
            "component_form": "prebuilt_module",
            "implementation_requirement": {"requires_product_selection": True},
            "part_search_query": "4 channel 4 in 1 ESC",
            "part_candidates": [{
                "manufacturer": "SpeedyBee",
                "exact_part": "SpeedyBee BLHeli32 55A 4-in-1 ESC",
                "mpn": "SB-55A-4IN1",
                "manufacturer_product_url": "https://www.speedybee.com/example-esc",
            }],
        }],
        "connections": [],
    }

    revision = _service(tmp_path, provider).resolve(
        source,
        allow_provider_search=False,
        eligible_component_ids=["esc"],
        proof_task_by_component={"esc": SELECT_EXACT_PRODUCT},
    )

    part = _selected(revision)
    assert provider.evidence_calls == []
    assert part.get("manufacturer") == "SpeedyBee"
    assert part.get("mpn") == "SB-55A-4IN1"
    queue = part.get("proof_work_queue") or []
    assert queue
    assert queue[0]["task_type"] != SELECT_EXACT_PRODUCT


def test_select_compatible_replacement_does_not_verify_candidate_in_same_action(tmp_path):
    provider = SelectionBoundaryProvider()
    source = {
        "project_id": "v14-replacement-only",
        "system_revision_id": "v14-replacement-only:architecture:1",
        "components": [{
            "id": "esc",
            "type": "Electronic Speed Controller",
            "component_form": "prebuilt_module",
            "manufacturer": "OldCo",
            "exact_part": "OLD-ESC-1",
            "allow_compatible_alternative": True,
            "part_search_query": "4 channel 4 in 1 ESC",
        }],
        "connections": [],
    }
    existing = {
        "architecture_revision_id": "v14-replacement-only:architecture:1",
        "selected_parts": [{
            "component_id": "esc",
            "implementation_level": "external_device",
            "manufacturer": "OldCo",
            "exact_part": "OLD-ESC-1",
            "mpn": "OLD-ESC-1",
            "part_resolution_state": "REPLACEMENT_REQUIRED",
            "proof_state": "REPLACEMENT_REQUIRED",
            "maverick_replaceable_identity": True,
            "resolution_diagnostics": {"final_unresolved_reason": "authoritative hard constraint mismatch"},
        }],
    }

    revision = _service(tmp_path, provider).resolve(
        source,
        existing_revision=deepcopy(existing),
        eligible_component_ids=["esc"],
        proof_task_by_component={"esc": SELECT_COMPATIBLE_REPLACEMENT},
    )

    assert provider.evidence_calls == []
