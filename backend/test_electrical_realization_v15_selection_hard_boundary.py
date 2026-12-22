from __future__ import annotations

import time

from electrical_design.part_resolution import PartResolutionService
from electrical_design.proof_work_queue import SELECT_EXACT_PRODUCT


class _SleepingDiscoveryProvider:
    def __init__(self, deadline: float):
        self.deadline_monotonic = deadline
        self.cancellation_check = lambda: False
        self.calls = 0

    def propose_product_candidates(self, query, **kwargs):
        self.calls += 1
        time.sleep(5.0)
        return [{
            "manufacturer": "LateCo",
            "mpn": "LATE-ESC-1",
            "exact_part": "LateCo LATE-ESC-1",
            "source_kind": "model_discovery",
        }]


def test_discovery_provider_has_hard_wall_clock_boundary():
    provider = _SleepingDiscoveryProvider(time.monotonic() + 0.45)
    service = PartResolutionService(provider=provider)
    started = time.monotonic()
    values = service._provider_values(
        "propose_product_candidates",
        component={"id": "esc"},
        constraints={},
        query="4-in-1 ESC",
        operation="propose_product_candidates",
        source={},
    )
    elapsed = time.monotonic() - started

    assert values == []
    assert provider.calls == 1
    assert elapsed < 1.5
    assert service.provider_failures
    assert service.provider_failures[-1]["error_type"] == "TimeoutError"


def test_select_exact_product_returns_checkpoint_when_discovery_ignores_deadline(monkeypatch):
    # Give the part resolver enough admission budget to enter selection, while the
    # provider itself deliberately ignores cooperative cancellation/deadlines.
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MIN_VIABLE_PART_SECONDS", "1")
    provider = _SleepingDiscoveryProvider(time.monotonic() + 2.0)
    service = PartResolutionService(provider=provider)
    source = {
        "project_id": "v15-selection-timeout",
        "system_revision_id": "v15-selection-timeout:architecture:1",
        "components": [{
            "id": "esc",
            "label": "4-channel 4-in-1 electronic speed controller",
            "type": "Driver",
            "component_form": "prebuilt_module",
            "part_search_query": "BLHeli_32-compatible 4-in-1 ESC",
        }],
        "connections": [],
    }

    started = time.monotonic()
    revision = service.resolve(
        source,
        allow_provider_search=True,
        eligible_component_ids=["esc"],
        proof_task_by_component={"esc": SELECT_EXACT_PRODUCT},
    )
    elapsed = time.monotonic() - started

    assert elapsed < 4.0
    selected = next(item for item in revision["selected_parts"] if item.get("component_id") == "esc")
    # A late untrusted discovery row is never promoted after the hard boundary.
    assert not selected.get("mpn")
    assert selected.get("part_resolution_state") in {"UNRESOLVED_ROLE", "IDENTITY_PROPOSED"}
    assert service.provider_failures
