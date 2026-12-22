from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from ._utils import as_dict, as_list, clean_id, stable_id, text
from .requirements import normalize_requirement


def normalize_parameter(item: Mapping[str, Any], index: int = 0) -> dict:
    record = deepcopy(dict(item))
    parameter_id = clean_id(record.get("id"), f"parameter_{index + 1}")
    record.update({
        "id": parameter_id,
        "name": text(record.get("name") or record.get("label") or parameter_id),
        "value": deepcopy(record.get("value")),
        "unit": text(record.get("unit")),
        "source": clean_id(record.get("source"), "system_model"),
        "owner_id": text(record.get("owner_id") or record.get("requirement_id") or record.get("component_id") or record.get("node_id")),
        "status": clean_id(record.get("status") or record.get("verification_status"), "unverified"),
    })
    return record


def parameters_from_sources(requirements: list[Mapping[str, Any]], system_map: Mapping[str, Any], architecture: Mapping[str, Any]) -> list[dict]:
    output: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(owner_id: str, key: str, value: Any, source: str, status: str = "unverified") -> None:
        signature = (owner_id, key)
        if not owner_id or not key or signature in seen:
            return
        seen.add(signature)
        unit = ""
        normalized_value = deepcopy(value)
        if isinstance(value, Mapping) and "value" in value:
            normalized_value = deepcopy(value.get("value"))
            unit = text(value.get("unit"))
        output.append(normalize_parameter({
            "id": stable_id("parameter", {"owner": owner_id, "name": key}),
            "name": key,
            "value": normalized_value,
            "unit": unit,
            "source": source,
            "owner_id": owner_id,
            "status": status,
        }, len(output)))

    for index, requirement in enumerate(requirements):
        normalized = normalize_requirement(requirement, index)
        add(
            text(normalized.get("id")),
            text(normalized.get("subject")) or "requirement_value",
            {"value": deepcopy(normalized.get("value")), "unit": normalized.get("unit")},
            "requirement",
            text(normalized.get("status")) or "unverified",
        )
    for node in as_list(system_map.get("nodes")):
        if not isinstance(node, Mapping):
            continue
        for key, value in as_dict(node.get("specifications")).items():
            add(text(node.get("id")), clean_id(key, "value"), value, "system_map", text(node.get("verification_status")) or "unverified")
    for collection_name in ("parameters", "calculations"):
        for item in as_list(architecture.get(collection_name)):
            if isinstance(item, Mapping):
                normalized = normalize_parameter(item, len(output))
                signature = (text(normalized.get("owner_id")), text(normalized.get("name")))
                if signature not in seen:
                    seen.add(signature)
                    output.append(normalized)
    return output
