"""Normalized exact-part evidence cache.

The legacy manufacturer+MPN API is preserved for bare IC/terminal catalogs, but
commercial modules/boards and external devices may be cached by a stable exact
product identity when no conventional distributor MPN exists.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from .implementation_proof import build_implementation_proof, implementation_identity
from .manufacturer_registry import get_manufacturer_registry, manufacturer_identity_is_sane
from .selection_contract import looks_like_implementation_requirement


DEFAULT_CACHE_ROOT = Path(__file__).resolve().parent.parent / ".maverick_cache" / "electrical_parts"


def _text(value: Any) -> str:
    return str(value or "").strip()



def _record_is_safe(record: Mapping[str, Any]) -> bool:
    identity = implementation_identity(record)
    manufacturer = _text(record.get("manufacturer"))
    if not identity or looks_like_implementation_requirement(identity):
        return False
    if manufacturer and not manufacturer_identity_is_sane(manufacturer):
        return False
    if record.get("manufacturer_domain_trusted") is True and manufacturer:
        registry = get_manufacturer_registry()
        urls = [
            record.get("manufacturer_product_url"),
            record.get("official_product_url"),
            record.get("datasheet_url"),
        ]
        if not any(registry.is_domain_trusted(manufacturer, url) for url in urls if _text(url)):
            return False
    # Reject stale cache records whose implementation proof claims a verified
    # external electrical interface while the normalized record contains no
    # interface/terminal/logic fact at all.  Older evidence extraction treated
    # ordinary English "can" as CAN bus and produced exactly this poisoned VIFLY
    # Finder state.  Current extraction no longer does so; prevent legacy cache
    # files from re-promoting that impossible proof result indefinitely.
    proof = record.get("implementation_proof") if isinstance(record.get("implementation_proof"), Mapping) else {}
    checks = proof.get("checks") if isinstance(proof.get("checks"), Mapping) else {}
    if _text(checks.get("verified_electrical_interface")).casefold() == "pass":
        interface_fact_fields = (
            "interfaces", "external_pads", "external_connectors",
            "external_terminal_labels", "connector_terminals",
            "pigtail_terminals", "logic_levels", "package_pins",
        )
        if not any(record.get(field) not in (None, "", [], {}) for field in interface_fact_fields):
            return False
    return True


def _record_quality(record: Mapping[str, Any]) -> tuple[int, int, int, int]:
    """Monotonic cache quality; cached evidence must never downgrade a candidate."""
    proof = build_implementation_proof(record)
    evidence = record.get("evidence") if isinstance(record.get("evidence"), Mapping) else {}
    evidence_ids = record.get("evidence_ids") if isinstance(record.get("evidence_ids"), list) else []
    evidence_count = len([item for item in evidence_ids if _text(item)])
    if isinstance(evidence, Mapping):
        nested = evidence.get("evidence_ids") if isinstance(evidence.get("evidence_ids"), list) else []
        evidence_count += len([item for item in nested if _text(item)])
    authoritative_doc = int(bool(
        record.get("datasheet_url")
        or (record.get("manufacturer_domain_trusted") is True and (record.get("manufacturer_product_url") or record.get("official_product_url")))
    ))
    revisioned = int(bool(_text(record.get("evidence_revision") or record.get("datasheet_revision"))))
    return (int(proof.get("complete") is True), authoritative_doc, revisioned, evidence_count)

def _identity(manufacturer: Any, mpn: Any, evidence_revision: Any) -> dict[str, str]:
    return {
        "manufacturer": _text(manufacturer).casefold(),
        "mpn": _text(mpn).casefold(),
        "evidence_revision": _text(evidence_revision).casefold() or "unversioned",
    }


def _implementation_identity(record: Mapping[str, Any]) -> dict[str, str]:
    return {
        "manufacturer": _text(record.get("manufacturer")).casefold(),
        "product_identity": implementation_identity(record).casefold(),
        "implementation_level": _text(record.get("implementation_level") or record.get("implementation_class") or record.get("module_classification")).casefold(),
    }


def _identity_index_key(manufacturer: Any, mpn: Any) -> str:
    payload = json.dumps({
        "manufacturer": _text(manufacturer).casefold(),
        "mpn": _text(mpn).casefold(),
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest() if _text(manufacturer) and _text(mpn) else ""


def _implementation_index_key(record: Mapping[str, Any]) -> str:
    identity = _implementation_identity(record)
    if not identity["product_identity"]:
        return ""
    payload = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def stable_part_cache_key(manufacturer: Any, mpn: Any, evidence_revision: Any) -> str:
    identity = _identity(manufacturer, mpn, evidence_revision)
    if not identity["manufacturer"] or not identity["mpn"]:
        return ""
    payload = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def stable_implementation_cache_key(record: Mapping[str, Any], evidence_revision: Any = "") -> str:
    identity = _implementation_identity(record)
    if not identity["product_identity"]:
        return ""
    payload = json.dumps({**identity, "evidence_revision": _text(evidence_revision or record.get("evidence_revision") or record.get("datasheet_revision")).casefold() or "unversioned"}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class NormalizedPartEvidenceCache:
    """Cache normalized part records by conventional or exact-product identity."""

    def __init__(self, root: str | Path | None = None):
        self.root = Path(root) if root is not None else DEFAULT_CACHE_ROOT

    def _read_record_path(self, path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        record = value.get("record") if isinstance(value, Mapping) else None
        if not isinstance(record, Mapping) or not _record_is_safe(record):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        return deepcopy(dict(record))

    def get(self, manufacturer: Any, mpn: Any, evidence_revision: Any) -> dict[str, Any] | None:
        key = stable_part_cache_key(manufacturer, mpn, evidence_revision)
        if not key:
            return None
        path = self.root / f"{key}.json"
        if not path.is_file():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(value, Mapping):
            return None
        record = value.get("record")
        if not isinstance(record, Mapping) or not _record_is_safe(record):
            # Legacy manufacturer+MPN reads used to bypass the newer safety
            # gate, allowing poisoned cached identities to re-enter terminal
            # resolution even after implementation-key reads were hardened.
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        return deepcopy(dict(value))

    def put(self, record: Mapping[str, Any]) -> str:
        if not _record_is_safe(record):
            return ""
        manufacturer = _text(record.get("manufacturer"))
        mpn = _text(record.get("mpn"))
        revision = _text(record.get("evidence_revision") or record.get("datasheet_revision"))
        implementation_key = stable_implementation_cache_key(record, revision)
        legacy_key = stable_part_cache_key(manufacturer, mpn, revision)
        if not implementation_key and not legacy_key:
            return ""
        self.root.mkdir(parents=True, exist_ok=True)
        previous_legacy = self.get_latest_record(manufacturer, mpn) if manufacturer and mpn else None
        previous_implementation = self.get_latest_for_candidate(record) if implementation_key else None
        payload = {
            "cache_schema_version": 2,
            "identity": _identity(manufacturer, mpn, revision),
            "implementation_identity": _implementation_identity(record),
            "record": deepcopy(dict(record)),
        }
        written_key = implementation_key or legacy_key
        for key in dict.fromkeys([implementation_key, legacy_key]):
            if not key:
                continue
            path = self.root / f"{key}.json"
            existing = self._read_record_path(path)
            if existing is not None and _record_quality(existing) > _record_quality(record):
                continue
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            temp.replace(path)
        index_key = _identity_index_key(manufacturer, mpn)
        if index_key and (previous_legacy is None or _record_quality(record) >= _record_quality(previous_legacy)):
            index_path = self.root / f"identity_{index_key}.json"
            index_temp = index_path.with_suffix(".tmp")
            index_temp.write_text(json.dumps({"evidence_revision": revision or "unversioned", "cache_key": legacy_key}, indent=2), encoding="utf-8")
            index_temp.replace(index_path)
        implementation_index_key = _implementation_index_key(record)
        if implementation_index_key and (previous_implementation is None or _record_quality(record) >= _record_quality(previous_implementation)):
            index_path = self.root / f"implementation_{implementation_index_key}.json"
            temp = index_path.with_suffix(".tmp")
            temp.write_text(json.dumps({"evidence_revision": revision or "unversioned", "cache_key": implementation_key}, indent=2), encoding="utf-8")
            temp.replace(index_path)
        return written_key

    def get_latest_record(self, manufacturer: Any, mpn: Any) -> dict[str, Any] | None:
        index_key = _identity_index_key(manufacturer, mpn)
        if not index_key:
            return None
        index_path = self.root / f"identity_{index_key}.json"
        if not index_path.is_file():
            return None
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return self.get_record(manufacturer, mpn, index.get("evidence_revision"))

    def get_record(self, manufacturer: Any, mpn: Any, evidence_revision: Any) -> dict[str, Any] | None:
        cached = self.get(manufacturer, mpn, evidence_revision)
        record = cached.get("record") if isinstance(cached, Mapping) else None
        return deepcopy(dict(record)) if isinstance(record, Mapping) else None

    def get_for_candidate(self, candidate: Mapping[str, Any], evidence_revision: Any = "") -> dict[str, Any] | None:
        revision = _text(evidence_revision or candidate.get("evidence_revision") or candidate.get("datasheet_revision"))
        if _text(candidate.get("manufacturer")) and _text(candidate.get("mpn")):
            legacy = self.get_record(candidate.get("manufacturer"), candidate.get("mpn"), revision) if revision else self.get_latest_record(candidate.get("manufacturer"), candidate.get("mpn"))
            if legacy:
                return legacy
        key = stable_implementation_cache_key(candidate, revision)
        return self._read_record_path(self.root / f"{key}.json") if key else None

    def get_latest_for_candidate(self, candidate: Mapping[str, Any]) -> dict[str, Any] | None:
        index_key = _implementation_index_key(candidate)
        if not index_key:
            return None
        index_path = self.root / f"implementation_{index_key}.json"
        if not index_path.is_file():
            return None
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        key = stable_implementation_cache_key(candidate, index.get("evidence_revision"))
        return self._read_record_path(self.root / f"{key}.json") if key else None


__all__ = [
    "DEFAULT_CACHE_ROOT",
    "NormalizedPartEvidenceCache",
    "stable_part_cache_key",
    "stable_implementation_cache_key",
]
