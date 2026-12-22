from __future__ import annotations

from electrical_design.part_resolution import PartResolutionService, _query_for_component, _specific_architecture_identity
from electrical_design.proof_work_queue import SELECT_EXACT_PRODUCT
from electrical_design.selection_contract import concrete_exact_identity_record, looks_like_implementation_requirement


def _stale_requirement_part(component_id: str, text: str) -> dict:
    return {
        "component_id": component_id,
        "implementation_level": "discrete_component" if "protection" in component_id else "prebuilt_module",
        "exact_part": text,
        "product_code": text,
        "orderable_variant": text,
        "selected_exact_identity": {
            "kind": "selected_exact_identity",
            "product_code": text,
            "orderable_variant": text,
            "exact_part": text,
            "display_description": text,
        },
        "implementation_requirement": {
            "kind": "implementation_requirement",
            "description": text,
            "requires_product_selection": True,
        },
        "proof_state": "IDENTITY_SELECTED",
        "part_resolution_state": "IDENTITY_SELECTED",
    }


def test_configuration_only_and_generic_role_text_are_not_concrete_products() -> None:
    for text in (
        "4S1P",
        "4-channel 4-in-1 electronic speed controller",
        "Input fuse, reverse-polarity, and transient protection",
        "reverse polarity diode",
        "TVS transient voltage suppressor",
    ):
        assert looks_like_implementation_requirement(text) is True, text

    assert concrete_exact_identity_record(
        {
            "implementation_level": "external_device",
            "exact_part": "4S1P",
            "selected_exact_identity": {"exact_part": "4S1P"},
            "implementation_requirement": {"requires_product_selection": True},
        }
    ) == {}
    assert concrete_exact_identity_record(
        {
            "implementation_level": "prebuilt_module",
            "exact_part": "4-channel 4-in-1 electronic speed controller",
            "selected_exact_identity": {"exact_part": "4-channel 4-in-1 electronic speed controller"},
            "implementation_requirement": {"requires_product_selection": True},
        }
    ) == {}

    # Real orderable identities remain valid.
    assert concrete_exact_identity_record(
        {
            "implementation_level": "bare_ic",
            "manufacturer": "STMicroelectronics",
            "mpn": "STM32G0B1CBT6",
            "selected_exact_identity": {
                "manufacturer": "STMicroelectronics",
                "mpn": "STM32G0B1CBT6",
                "exact_part": "STM32G0B1CBT6",
            },
        }
    )["mpn"] == "STM32G0B1CBT6"


def test_requirement_component_uses_role_local_query_not_stale_parent_identity() -> None:
    component = {
        "id": "input_protection__diode",
        "label": "reverse polarity diode",
        "type": "Diode",
        "part_search_query": "reverse polarity diode",
        "implementation_requirement": {
            "kind": "implementation_requirement",
            "description": "reverse polarity diode",
            "physical_role": "diode",
            "requires_product_selection": True,
        },
    }
    assert _specific_architecture_identity(component) == ""
    assert _query_for_component(component) == "reverse polarity diode"


def test_stale_battery_topology_cannot_become_durable_product_identity() -> None:
    stale = _stale_requirement_part("operating_source", "4S1P")
    assert concrete_exact_identity_record(stale) == {}
    component = {
        "id": "operating_source",
        "label": "4S battery",
        "type": "Battery",
        "part_search_query": "4S LiPo protected rechargeable battery pack",
        "implementation_requirement": {
            "kind": "implementation_requirement",
            "description": "4S LiPo protected rechargeable battery pack",
            "physical_role": "battery",
            "requires_product_selection": True,
        },
        "exact_part": "4S1P",
    }
    assert _specific_architecture_identity(component) == ""
    assert _query_for_component(component) == "4S LiPo protected rechargeable battery pack"


class _SelectionProvider:
    def __init__(self) -> None:
        self.manufacturer_queries: list[str] = []
        self.proposal_queries: list[str] = []

    def search_manufacturer_candidates(self, query, **kwargs):
        self.manufacturer_queries.append(query)
        raise AssertionError("generic SELECT_EXACT_PRODUCT must not spend its first lane on manufacturer proof")

    def propose_product_candidates(self, query, **kwargs):
        self.proposal_queries.append(query)
        return [{
            "manufacturer": "Nexperia",
            "mpn": "PMEG4050EP,115",
            "exact_part": "Nexperia PMEG4050EP,115 Schottky diode",
            "source_kind": "model",
        }]


def test_stale_typed_requirement_checkpoint_is_scrubbed_before_selection() -> None:
    provider = _SelectionProvider()
    service = PartResolutionService(provider=provider)
    component = {
        "id": "input_protection__diode",
        "label": "reverse polarity diode",
        "type": "Diode",
        "category": "Power Distribution",
        "role": "diode",
        "part_search_query": "reverse polarity diode",
        "implementation_requirement": {
            "kind": "implementation_requirement",
            "description": "reverse polarity diode",
            "physical_role": "diode",
            "requires_product_selection": True,
            "source_component_id": "input_protection",
        },
    }
    stale = _stale_requirement_part(
        "input_protection__diode",
        "Input fuse, reverse-polarity, and transient protection",
    )
    existing = {
        "electrical_design_revision_id": "edr:v16-stale",
        "selected_parts": [stale],
    }
    source = {
        "project_id": "v16-selection-scrub",
        "system_revision_id": "arch:v16-selection-scrub",
        "components": [component],
        "connections": [],
    }

    revision = service.resolve(
        source,
        existing_revision=existing,
        allow_provider_search=True,
        eligible_component_ids=["input_protection__diode"],
        proof_task_by_component={"input_protection__diode": SELECT_EXACT_PRODUCT},
    )

    assert provider.manufacturer_queries == []
    assert provider.proposal_queries == ["reverse polarity diode"]
    selected = next(item for item in revision["selected_parts"] if item.get("component_id") == "input_protection__diode")
    assert selected.get("mpn") == "PMEG4050EP,115"
    assert selected.get("part_resolution_state") not in {"REPLACEMENT_REQUIRED", "WAITING_FOR_EXTERNAL_EVIDENCE"}
    assert selected.get("proof_work_queue", [{}])[0].get("task_type") == "VERIFY_MANUFACTURER"
