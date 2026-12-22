from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from ._utils import as_list, clean_id, stable_id, text, unique_strings


def normalize_decision(item: Mapping[str, Any] | str, index: int = 0) -> dict:
    source = dict(item) if isinstance(item, Mapping) else {"summary": text(item)}
    decision_id = clean_id(source.get("id"), stable_id("decision", {"index": index, "summary": source.get("summary") or source.get("decision")}))
    record = deepcopy(source)
    record.update({
        "id": decision_id,
        "summary": text(record.get("summary") or record.get("decision") or record.get("label")),
        "rationale": text(record.get("rationale") or record.get("reason")),
        "status": clean_id(record.get("status"), "accepted"),
        "requirement_ids": unique_strings(record.get("requirement_ids")),
        "affected_ids": unique_strings(record.get("affected_ids") or record.get("component_ids")),
        "source": clean_id(record.get("source"), "system_model"),
    })
    return record


def decisions_from_architecture(architecture: Mapping[str, Any], existing: list[Mapping[str, Any]] | None = None) -> list[dict]:
    source = as_list(architecture.get("decisions"))
    if not source and existing:
        source = list(existing)
    return [normalize_decision(item, index) for index, item in enumerate(source) if isinstance(item, (Mapping, str))]
