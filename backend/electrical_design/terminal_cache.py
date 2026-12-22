"""Normalized physical-terminal catalog cache.

The cache stores small JSON terminal catalogs only. Datasheet PDFs remain owned
by the existing evidence/document cache. Catalog identity is exact
manufacturer/MPN plus evidence revision so a pinout cannot silently drift when
source evidence changes.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping


DEFAULT_TERMINAL_CACHE_ROOT = Path(__file__).resolve().parent.parent / ".maverick_cache" / "electrical_terminals"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _identity(manufacturer: Any, mpn: Any, evidence_revision: Any) -> dict[str, str]:
    return {
        "manufacturer": _text(manufacturer).casefold(),
        "mpn": _text(mpn).casefold(),
        "evidence_revision": _text(evidence_revision).casefold() or "unversioned",
    }


def _identity_index_key(manufacturer: Any, mpn: Any) -> str:
    if not _text(manufacturer) or not _text(mpn):
        return ""
    payload = json.dumps({
        "manufacturer": _text(manufacturer).casefold(),
        "mpn": _text(mpn).casefold(),
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def stable_terminal_cache_key(manufacturer: Any, mpn: Any, evidence_revision: Any) -> str:
    identity = _identity(manufacturer, mpn, evidence_revision)
    if not identity["manufacturer"] or not identity["mpn"]:
        return ""
    payload = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class NormalizedPhysicalTerminalCache:
    """Cache normalized verified terminal catalogs by stable exact-part identity."""

    def __init__(self, root: str | Path | None = None):
        self.root = Path(root) if root is not None else DEFAULT_TERMINAL_CACHE_ROOT

    def get(self, manufacturer: Any, mpn: Any, evidence_revision: Any) -> dict[str, Any] | None:
        key = stable_terminal_cache_key(manufacturer, mpn, evidence_revision)
        if not key:
            return None
        path = self.root / f"{key}.json"
        if not path.is_file():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(value, dict) or int(value.get("cache_schema_version") or 0) != 2:
            # Schema v1 catalogs were implementation-agnostic and may contain
            # module-internal IC/package pins. They must be re-normalized from
            # evidence before they can regain physical-terminal authority.
            return None
        return deepcopy(value)

    def put(self, catalog: Mapping[str, Any]) -> str:
        identity = catalog.get("part_identity") if isinstance(catalog.get("part_identity"), Mapping) else {}
        manufacturer = _text(identity.get("manufacturer") or catalog.get("manufacturer"))
        mpn = _text(identity.get("mpn") or catalog.get("mpn"))
        revision = _text(identity.get("evidence_revision") or catalog.get("evidence_revision"))
        key = stable_terminal_cache_key(manufacturer, mpn, revision)
        if not key:
            return ""
        self.root.mkdir(parents=True, exist_ok=True)
        payload = {
            "cache_schema_version": 2,
            "part_identity": _identity(manufacturer, mpn, revision),
            "catalog": deepcopy(dict(catalog)),
        }
        path = self.root / f"{key}.json"
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        temp.replace(path)
        index_key = _identity_index_key(manufacturer, mpn)
        if index_key:
            index_path = self.root / f"identity_{index_key}.json"
            index_temp = index_path.with_suffix(".tmp")
            index_temp.write_text(json.dumps({"evidence_revision": revision or "unversioned", "cache_key": key}, indent=2), encoding="utf-8")
            index_temp.replace(index_path)
        return key

    def get_catalog(self, manufacturer: Any, mpn: Any, evidence_revision: Any) -> dict[str, Any] | None:
        cached = self.get(manufacturer, mpn, evidence_revision)
        catalog = cached.get("catalog") if isinstance(cached, Mapping) else None
        return deepcopy(dict(catalog)) if isinstance(catalog, Mapping) else None

    def get_latest_catalog(self, manufacturer: Any, mpn: Any) -> dict[str, Any] | None:
        index_key = _identity_index_key(manufacturer, mpn)
        if not index_key:
            return None
        path = self.root / f"identity_{index_key}.json"
        if not path.is_file():
            return None
        try:
            index = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return self.get_catalog(manufacturer, mpn, index.get("evidence_revision"))


__all__ = [
    "DEFAULT_TERMINAL_CACHE_ROOT",
    "NormalizedPhysicalTerminalCache",
    "stable_terminal_cache_key",
]
