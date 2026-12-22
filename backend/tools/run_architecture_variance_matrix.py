"""Stress the production architecture path against benign LLM response drift.

This is intentionally separate from the normal fast pytest suite.  It creates
multiple semantically equivalent response shapes for all 75 canonical hardware
archetypes, then runs every variant through the same normalize -> repair ->
validate -> design-gate path used by the HTTP backend.

Usage from backend/:
    python tools/run_architecture_variance_matrix.py
    python tools/run_architecture_variance_matrix.py --workers 12 --json report.json
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from copy import deepcopy
import json
from pathlib import Path
import random
import re
import sys
from typing import Callable

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from architecture_test_fixtures.catalog import ARCHETYPE_SPECS  # noqa: E402
from architecture_test_fixtures.motifs import compile_archetype  # noqa: E402
from chatbot_backend import apply_design_gate, normalize_architecture_response  # noqa: E402

NONBLOCKING_STATUSES = {
    "needs_verification",
    "ready_for_build_checks",
    "buildable_draft",
}


def _slug(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")


def _shuffled(architecture: dict) -> dict:
    result = deepcopy(architecture)
    rng = random.Random(41)
    for field in ("components", "connections", "materials", "workflow_steps"):
        rng.shuffle(result.get(field, []))
    return result


def _string_interfaces(architecture: dict) -> dict:
    result = deepcopy(architecture)
    for component in result.get("components", []):
        typed = component.pop("typed_interfaces", []) or []
        component["interfaces"] = [
            item.get("name") or item.get("id")
            for item in typed
            if isinstance(item, dict)
        ] or component.get("interfaces", [])
    return result


def _pin_only_connections(architecture: dict) -> dict:
    result = deepcopy(architecture)
    for connection in result.get("connections", []):
        for field in (
            "source_interface_id",
            "target_interface_id",
            "from_interface_id",
            "to_interface_id",
        ):
            connection.pop(field, None)
    return result


def _short_interface_hints(architecture: dict) -> dict:
    result = deepcopy(architecture)
    interfaces_by_component = {
        component["id"]: {
            item["id"]: item
            for item in component.get("typed_interfaces", [])
            if isinstance(item, dict) and item.get("id")
        }
        for component in result.get("components", [])
    }
    for connection in result.get("connections", []):
        source = connection.get("source_component_id") or connection.get("from")
        target = connection.get("target_component_id") or connection.get("to")
        source_id = connection.get("source_interface_id") or connection.get("from_interface_id")
        target_id = connection.get("target_interface_id") or connection.get("to_interface_id")
        source_interface = interfaces_by_component.get(source, {}).get(source_id)
        target_interface = interfaces_by_component.get(target, {}).get(target_id)
        if source_interface:
            connection["from_interface_id"] = _slug(
                source_interface.get("name") or source_interface.get("id")
            )
            connection.pop("source_interface_id", None)
        if target_interface:
            connection["to_interface_id"] = _slug(
                target_interface.get("name") or target_interface.get("id")
            )
            connection.pop("target_interface_id", None)
    return result


def _quantity_strings(architecture: dict) -> dict:
    result = deepcopy(architecture)
    for material in result.get("materials", []):
        quantity = material.get("quantity")
        if isinstance(quantity, (int, float)):
            material["quantity"] = str(int(quantity))
    return result


def _legacy_endpoints(architecture: dict) -> dict:
    result = deepcopy(architecture)
    for connection in result.get("connections", []):
        source = connection.pop("source_component_id", connection.pop("from", None))
        target = connection.pop("target_component_id", connection.pop("to", None))
        if source is not None:
            connection["source"] = source
        if target is not None:
            connection["target"] = target
        if "source_interface_id" in connection:
            connection["from_interface_id"] = connection.pop("source_interface_id")
        if "target_interface_id" in connection:
            connection["to_interface_id"] = connection.pop("target_interface_id")
    return result


def _sparse_metadata(architecture: dict) -> dict:
    """Evidence-degrading variant: useful to ensure safety blockers survive."""
    result = deepcopy(architecture)
    for component in result.get("components", []):
        for field in (
            "capabilities",
            "power_requirements",
            "current_requirements",
            "fixture_metadata",
            "voltage_domains",
            "active",
            "live",
            "passive",
            "required",
            "support_only",
            "tool_only",
            "mechanical_only",
            "self_powered",
            "electrical_role",
        ):
            component.pop(field, None)
    return result


SAFE_VARIANTS: dict[str, Callable[[dict], dict]] = {
    "shuffled": _shuffled,
    "string_interfaces": _string_interfaces,
    "pin_only_connections": _pin_only_connections,
    "short_interface_hints": _short_interface_hints,
    "quantity_strings": _quantity_strings,
    "legacy_endpoints": _legacy_endpoints,
}

DEGRADED_VARIANTS: dict[str, Callable[[dict], dict]] = {
    "sparse_metadata": _sparse_metadata,
    "sparse_pin_only": lambda value: _pin_only_connections(_sparse_metadata(_string_interfaces(value))),
    "sparse_short_hints": lambda value: _short_interface_hints(_sparse_metadata(value)),
}

ALL_VARIANTS = {**SAFE_VARIANTS, **DEGRADED_VARIANTS}


def _run_case(job: tuple[str, str]) -> dict:
    slug, variant_name = job
    spec = next(item for item in ARCHETYPE_SPECS if item.slug == slug)
    raw = ALL_VARIANTS[variant_name](compile_archetype(spec))
    envelope = {
        "mode": "architecture",
        "message": "Architecture variance matrix fixture.",
        "questions": [],
        "architecture": raw,
    }
    architecture = apply_design_gate(
        normalize_architecture_response(envelope), []
    )["architecture"]
    blockers = architecture.get("structural_blockers") or []
    return {
        "slug": slug,
        "variant": variant_name,
        "safe_variant": variant_name in SAFE_VARIANTS,
        "status": architecture.get("design_status"),
        "blocker_rules": [
            str(issue.get("rule_id") or issue.get("id") or "")
            if isinstance(issue, dict)
            else str(issue)
            for issue in blockers
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--json", dest="json_path")
    args = parser.parse_args()

    jobs = [
        (spec.slug, variant_name)
        for spec in ARCHETYPE_SPECS
        for variant_name in ALL_VARIANTS
    ]
    results: list[dict] = []
    with ProcessPoolExecutor(max_workers=max(1, args.workers)) as executor:
        futures = {executor.submit(_run_case, job): job for job in jobs}
        for future in as_completed(futures):
            slug, variant_name = futures[future]
            try:
                results.append(future.result())
            except Exception as error:  # pragma: no cover - diagnostic CLI
                results.append({
                    "slug": slug,
                    "variant": variant_name,
                    "safe_variant": variant_name in SAFE_VARIANTS,
                    "status": "exception",
                    "blocker_rules": [],
                    "error": repr(error),
                })

    results.sort(key=lambda item: (item["variant"], item["slug"]))
    safe_failures = [
        item for item in results
        if item["safe_variant"]
        and (item.get("blocker_rules") or item.get("status") not in NONBLOCKING_STATUSES)
    ]
    degraded_blockers = [
        item for item in results
        if not item["safe_variant"] and item.get("blocker_rules")
    ]
    summary = {
        "archetypes": len(ARCHETYPE_SPECS),
        "safe_variants": len(SAFE_VARIANTS),
        "degraded_variants": len(DEGRADED_VARIANTS),
        "total_cases": len(results),
        "safe_cases": len(ARCHETYPE_SPECS) * len(SAFE_VARIANTS),
        "safe_failures": len(safe_failures),
        "degraded_cases_with_safety_blockers": len(degraded_blockers),
    }
    payload = {
        "summary": summary,
        "safe_failures": safe_failures,
        "degraded_blockers": degraded_blockers,
        "results": results,
    }
    print(json.dumps(summary, indent=2))
    if safe_failures:
        print("Safe-variant failures:")
        print(json.dumps(safe_failures[:50], indent=2))
    if degraded_blockers:
        print("Evidence-degrading variants that correctly remained blocked:")
        print(json.dumps(degraded_blockers[:50], indent=2))
    if args.json_path:
        Path(args.json_path).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 1 if safe_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
