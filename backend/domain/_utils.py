from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from collections.abc import Iterable as IterableABC
from typing import Any, Iterable, Mapping


def as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    if isinstance(value, IterableABC) and not isinstance(value, (str, bytes, bytearray, Mapping)):
        return list(value)
    return [value]


def as_dict(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def clean_id(value: Any, fallback: str = "item") -> str:
    token = re.sub(r"[^a-z0-9]+", "_", text(value).lower()).strip("_")
    return token or fallback


def unique_strings(value: Any) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()
    for item in as_list(value):
        rendered = text(item)
        if not rendered or rendered in seen:
            continue
        seen.add(rendered)
        output.append(rendered)
    return output


def stable_id(prefix: str, value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
    return f"{clean_id(prefix, 'item')}_{hashlib.sha256(encoded).hexdigest()[:12]}"


def merge_records(existing: Iterable[Mapping[str, Any]], incoming: Iterable[Mapping[str, Any]]) -> list[dict]:
    """Merge records by id while making the incoming representation authoritative."""
    output: list[dict] = []
    positions: dict[str, int] = {}
    for item in existing:
        record = deepcopy(dict(item))
        record_id = text(record.get("id"))
        if not record_id or record_id in positions:
            continue
        positions[record_id] = len(output)
        output.append(record)
    for item in incoming:
        record = deepcopy(dict(item))
        record_id = text(record.get("id"))
        if not record_id:
            continue
        if record_id in positions:
            prior = output[positions[record_id]]
            output[positions[record_id]] = {**prior, **record}
        else:
            positions[record_id] = len(output)
            output.append(record)
    return output
