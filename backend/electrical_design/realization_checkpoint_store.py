"""Durable server-side checkpoints for long Electrical Realization jobs.

The frontend may keep a lightweight checkpoint identifier, but the complete
ElectricalDesignRevision stays server-side.  A checkpoint is valid only for the
exact canonical architecture fingerprint that produced it; matching a small
integer ``architecture_revision`` is never sufficient authority to resume.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Mapping


def _text(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _stable_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def architecture_fingerprint(architecture: Mapping[str, Any]) -> str:
    source = _dict(architecture)
    canonical = _dict(source.get("system_model")) or source
    components = []
    for raw in _list(canonical.get("components") or source.get("components")):
        if not isinstance(raw, Mapping):
            continue
        item = _dict(raw)
        components.append({
            "id": _text(item.get("id")),
            "type": _text(item.get("type") or item.get("component_type")),
            "exact_part": _text(item.get("exact_part") or item.get("mpn")),
            "part_search_query": _text(item.get("part_search_query") or item.get("implementation_requirement")),
            "implementation_class": _text(item.get("implementation_class")),
        })
    connections = []
    for raw in _list(canonical.get("interfaces") or source.get("connections") or canonical.get("connections")):
        if not isinstance(raw, Mapping):
            continue
        item = _dict(raw)
        src = _dict(item.get("source"))
        dst = _dict(item.get("target"))
        connections.append({
            "id": _text(item.get("id") or item.get("architecture_interface_id")),
            "from": _text(item.get("from_component_id") or src.get("component_id")),
            "to": _text(item.get("to_component_id") or dst.get("component_id")),
            "protocol": _text(item.get("protocol") or item.get("interface")),
            "source_role": _text(item.get("source_signal_role") or src.get("logical_role")),
            "target_role": _text(item.get("target_signal_role") or dst.get("logical_role")),
        })
    materials = []
    for raw in _list(canonical.get("materials") or source.get("materials")):
        if not isinstance(raw, Mapping):
            continue
        item = _dict(raw)
        materials.append({
            "id": _text(item.get("id")),
            "component_id": _text(item.get("component_id")),
            "exact_part": _text(item.get("exact_part") or item.get("mpn")),
            "part_search_query": _text(item.get("part_search_query")),
        })
    identity = {
        "project_id": _text(canonical.get("project_id") or source.get("project_id")),
        "system_revision_id": _text(canonical.get("system_revision_id") or source.get("system_revision_id")),
        "architecture_revision_id": _text(canonical.get("architecture_revision_id") or source.get("architecture_revision_id")),
        "components": sorted(components, key=lambda item: (item["id"], item["type"], item["exact_part"])),
        "connections": sorted(connections, key=lambda item: (item["id"], item["from"], item["to"])),
        "materials": sorted(materials, key=lambda item: (item["id"], item["component_id"])),
    }
    return f"archfp:{_stable_hash(identity)}"


def expected_architecture_revision_id(architecture: Mapping[str, Any]) -> str:
    source = _dict(architecture)
    canonical = _dict(source.get("system_model")) or source
    project_id = _text(canonical.get("project_id") or source.get("project_id") or "project")
    revision = int(canonical.get("revision") or source.get("architecture_revision") or source.get("system_revision") or 1)
    return _text(canonical.get("system_revision_id") or source.get("system_revision_id")) or f"{project_id}:architecture_revision:{revision}"


def electrical_design_matches_architecture(design: Mapping[str, Any] | None, architecture: Mapping[str, Any]) -> bool:
    """Return True only for an ElectricalDesign bound to this exact architecture.

    A small integer revision (or a derived ``project:architecture_revision:1``
    token) is not sufficient resume authority because independently generated
    canonical architectures can share that value.  Physical realization state
    is reusable only when the design carries the exact canonical architecture
    fingerprint written by the server-side checkpoint store.
    """
    body = _dict(design)
    if not body:
        return False
    expected_fingerprint = architecture_fingerprint(architecture)
    actual_fingerprint = _text(body.get("architecture_fingerprint"))
    if not expected_fingerprint or not actual_fingerprint:
        return False
    if actual_fingerprint != expected_fingerprint:
        return False
    expected_revision = expected_architecture_revision_id(architecture)
    actual_revision = _text(body.get("architecture_revision_id"))
    return bool(expected_revision and actual_revision and expected_revision == actual_revision)


def _checkpoint_root() -> Path:
    configured = _text(os.getenv("MAVERICK_REALIZATION_CHECKPOINT_DIR"))
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parent.parent / ".maverick_cache" / "realization_jobs"


def _workspace_token(workspace_id: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_.-]+", "_", _text(workspace_id) or "default")[:80]
    return value or "default"


def _checkpoint_path(workspace_id: str, fingerprint: str) -> Path:
    token = _workspace_token(workspace_id)
    suffix = fingerprint.split(":")[-1][:24]
    return _checkpoint_root() / token / f"{suffix}.json"


def save_realization_checkpoint(
    *,
    workspace_id: str,
    request_id: str,
    architecture: Mapping[str, Any],
    electrical_design: Mapping[str, Any],
) -> dict[str, Any]:
    fingerprint = architecture_fingerprint(architecture)
    path = _checkpoint_path(workspace_id, fingerprint)
    path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint_id = f"realization:{_workspace_token(workspace_id)}:{fingerprint.split(':')[-1][:24]}"
    record = {
        "version": 1,
        "checkpoint_id": checkpoint_id,
        "workspace_id": _text(workspace_id) or "default",
        "request_id": _text(request_id),
        "architecture_fingerprint": fingerprint,
        "system_revision_id": _text(_dict(architecture.get("system_model")).get("system_revision_id") or architecture.get("system_revision_id")),
        "architecture_revision_id": expected_architecture_revision_id(architecture),
        "updated_at": time.time(),
        "electrical_design": {
            **deepcopy(dict(electrical_design)),
            "architecture_fingerprint": fingerprint,
            "architecture_revision_id": expected_architecture_revision_id(architecture),
        },
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)
    return {
        "checkpoint_id": checkpoint_id,
        "architecture_fingerprint": fingerprint,
        "updated_at": record["updated_at"],
    }


def load_realization_checkpoint(
    *,
    workspace_id: str,
    architecture: Mapping[str, Any],
    checkpoint_id: str = "",
    max_age_seconds: float = 12 * 60 * 60,
) -> dict[str, Any] | None:
    fingerprint = architecture_fingerprint(architecture)
    path = _checkpoint_path(workspace_id, fingerprint)
    if not path.exists():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(record, Mapping) or int(record.get("version") or 0) != 1:
        return None
    if _text(record.get("architecture_fingerprint")) != fingerprint:
        return None
    if checkpoint_id and _text(record.get("checkpoint_id")) != _text(checkpoint_id):
        return None
    updated_at = float(record.get("updated_at") or 0.0)
    if not updated_at or time.time() - updated_at > max(60.0, float(max_age_seconds)):
        return None
    design = _dict(record.get("electrical_design"))
    if not electrical_design_matches_architecture(design, architecture):
        return None
    return deepcopy(dict(record))


def clear_realization_checkpoint(*, workspace_id: str, architecture: Mapping[str, Any]) -> None:
    path = _checkpoint_path(workspace_id, architecture_fingerprint(architecture))
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass


__all__ = [
    "architecture_fingerprint",
    "clear_realization_checkpoint",
    "electrical_design_matches_architecture",
    "expected_architecture_revision_id",
    "load_realization_checkpoint",
    "save_realization_checkpoint",
]
