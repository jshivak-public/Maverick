from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from ._utils import as_list, clean_id, text, unique_strings

ELECTRICAL_DOMAINS = {"electrical", "electronic", "electronics", "hardware"}


def normalize_component(item: Mapping[str, Any], index: int = 0, *, default_domain: str = "electrical") -> dict:
    record = deepcopy(dict(item))
    explicit_fields = set(record.get("_legacy_explicit_fields") or record.keys())
    component_id = clean_id(record.get("id"), f"component_{index + 1}")
    explicit_domain = record.get("domain") or record.get("discipline")
    layer = clean_id(record.get("layer"), "")
    if explicit_domain:
        domain = clean_id(explicit_domain, default_domain)
    elif layer in {"mechanical", "physical"}:
        domain = "mechanical"
    elif layer in {"software", "firmware"}:
        domain = "software"
    else:
        # Compute, sensor, actuator, communication, and power layers are all
        # electrical implementation domains unless explicitly stated otherwise.
        domain = clean_id(default_domain, "electrical")
    if domain in {"electronic", "electronics", "hardware", "compute", "sensor", "actuator", "communication", "power"}:
        domain = "electrical"
    record.update({
        "id": component_id,
        "domain": domain,
        "kind": clean_id(record.get("kind") or record.get("category") or record.get("type"), "component"),
        "label": text(record.get("label") or record.get("name") or record.get("exact_part") or component_id),
        "requirement_ids": unique_strings(record.get("requirement_ids")),
        "function_ids": unique_strings(record.get("function_ids")),
        "subsystem_ids": unique_strings(record.get("subsystem_ids")),
        "source_artifact": clean_id(record.get("source_artifact"), "electrical_architecture" if domain == "electrical" else "system_model"),
        "_legacy_explicit_fields": sorted(field for field in explicit_fields if not str(field).startswith("_")),
    })
    return record


def components_from_architecture(architecture: Mapping[str, Any]) -> list[dict]:
    return [
        normalize_component(item, index, default_domain="electrical")
        for index, item in enumerate(as_list(architecture.get("components")))
        if isinstance(item, Mapping)
    ]


def project_electrical_components(components: list[Mapping[str, Any]]) -> list[dict]:
    output: list[dict] = []
    for component in components:
        # The legacy architecture payload is a multidisciplinary compatibility
        # projection even though this helper predates the canonical system
        # model. Preserve mechanical components so old projects, physical
        # relationships, and stable component IDs round-trip unchanged.
        projected = deepcopy(dict(component))
        explicit_fields = set(projected.pop("_legacy_explicit_fields", []))
        canonical_bom_item_id = text(projected.get("bom_item_id"))
        if canonical_bom_item_id and not text(projected.get("part_id") or projected.get("bom_part_id") or projected.get("_source_material_id")):
            # Compatibility projections must preserve the canonical component-to-BOM
            # identity. Dropping this field made every canonical component appear
            # structurally unlinked when the legacy validator/auditor consumed it.
            projected["part_id"] = canonical_bom_item_id
            explicit_fields.add("part_id")
        projected.pop("source_artifact", None)
        for canonical_field in (
            "domain", "kind", "function_ids", "subsystem_ids",
            "selection_status", "selection_rationale", "key_ratings",
            "confidence", "provenance", "bom_item_id", "schematic_element_id",
            "firmware_module_ids", "physical_item_id", "revision_state",
        ):
            if canonical_field not in explicit_fields:
                projected.pop(canonical_field, None)
        output.append(projected)
    return output
