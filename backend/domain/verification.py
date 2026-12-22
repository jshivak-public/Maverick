from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from ._utils import as_list, clean_id, stable_id, text, unique_strings


def normalize_verification_item(item: Mapping[str, Any] | str, index: int = 0, *, default_kind: str = "verification") -> dict:
    source = dict(item) if isinstance(item, Mapping) else {"description": text(item)}
    description = text(source.get("description") or source.get("message") or source.get("requirement") or source.get("label"))
    item_id = clean_id(source.get("id") or source.get("issue_id") or source.get("code"), stable_id("verification", {"index": index, "description": description, "kind": default_kind}))
    record = deepcopy(source)
    record.update({
        "id": item_id,
        "kind": clean_id(record.get("kind") or record.get("type") or default_kind, default_kind),
        "description": description or item_id.replace("_", " ").title(),
        "status": clean_id(record.get("status") or record.get("verification_status"), "open"),
        "severity": clean_id(record.get("severity"), "verification"),
        "requirement_ids": unique_strings(record.get("requirement_ids")),
        "subject_ids": unique_strings(record.get("subject_ids") or record.get("component_ids")),
        "evidence_ids": unique_strings(record.get("evidence_ids")),
        "source": clean_id(record.get("source"), "system_model"),
    })
    return record


def verification_from_architecture(architecture: Mapping[str, Any], existing: list[Mapping[str, Any]] | None = None) -> list[dict]:
    output: list[dict] = []
    seen: set[str] = set()
    collections = (
        ("verification_items", "verification"),
        ("validation_requirements", "validation_requirement"),
        ("build_time_tests", "build_time_test"),
    )
    for key, kind in collections:
        for item in as_list(architecture.get(key)):
            if not isinstance(item, (Mapping, str)):
                continue
            normalized = normalize_verification_item(item, len(output), default_kind=kind)
            if normalized["id"] in seen:
                continue
            seen.add(normalized["id"])
            output.append(normalized)
    if not output and existing:
        for item in existing:
            normalized = normalize_verification_item(item, len(output))
            if normalized["id"] not in seen:
                seen.add(normalized["id"])
                output.append(normalized)
    return output
