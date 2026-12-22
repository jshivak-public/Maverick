"""Run 100 unique architecture payloads through Maverick's production backend.

The suite contains all 75 canonical hardware archetypes plus 25 distinct
commissioning variants. Every case traverses the same response normalization,
design gate, electronic validation, and architecture auditor used by the app.
It intentionally does not call a paid/external LLM; this is a deterministic
backend integration audit that can be rerun in CI.

Usage:
    python backend/tools/run_100_architecture_audit.py
    python backend/tools/run_100_architecture_audit.py --json /tmp/report.json
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from architecture_test_fixtures.catalog import ARCHETYPE_SPECS  # noqa: E402
from architecture_test_fixtures.motifs import compile_archetype  # noqa: E402
from auditor import audit_architecture, execute_operation  # noqa: E402
from chatbot_backend import apply_design_gate, normalize_architecture_response  # noqa: E402


def _fingerprint(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _rule_ids(issues: Any) -> list[str]:
    return [
        str(item.get("rule_id") or item.get("id") or "")
        for item in issues or []
        if isinstance(item, dict)
    ]


def _commissioning_variant(raw: dict, index: int) -> dict:
    """Create a distinct but benign project variant without hiding live faults."""
    architecture = deepcopy(raw)
    base_id = str(architecture.get("id") or f"architecture_{index}")
    variant_id = f"{base_id}_commissioning_{index + 1:02d}"
    architecture["id"] = variant_id
    architecture["title"] = f"{architecture.get('title') or base_id} — commissioning variant {index + 1:02d}"
    architecture["summary"] = (
        f"{architecture.get('summary') or ''} Includes an optional, non-live commissioning fixture "
        "that must not create electrical build blockers."
    ).strip()
    architecture["prompt_fixture"] = f"Design {architecture['title']}."

    fixture_id = f"commissioning_fixture_{index + 1:02d}"
    architecture.setdefault("components", []).append({
        "id": fixture_id,
        "part_id": f"part_{fixture_id}",
        "label": f"Optional commissioning fixture {index + 1:02d}",
        "name": f"Optional commissioning fixture {index + 1:02d}",
        "type": "Test Equipment",
        "category": "Test Equipment",
        "role": "External tool used only during commissioning; not part of the live design.",
        "required": False,
        "optional": True,
        "active": False,
        "live": False,
        "passive": False,
        "support_only": True,
        "tool_only": True,
        "mechanical_only": False,
        "self_powered": True,
        "render_in_graph": False,
        "capabilities": ["support_only", "tool_only", "self_powered"],
        "interfaces": [],
        "typed_interfaces": [],
        "pins": [],
        "verification_status": "verified",
        "uncertainties": [],
        "constraints": [],
    })
    architecture.setdefault("materials", []).append({
        "id": f"part_{fixture_id}",
        "name": f"Optional commissioning fixture {index + 1:02d}",
        "category": "Test Equipment",
        "quantity": 1,
        "required": False,
        "selected_status": "optional",
        "why": "Used only to exercise support-tool normalization and filtering.",
        "verification_status": "verified",
    })
    return architecture


def _cases() -> list[dict]:
    cases = [compile_archetype(spec) for spec in ARCHETYPE_SPECS]
    cases.extend(
        _commissioning_variant(compile_archetype(spec), index)
        for index, spec in enumerate(ARCHETYPE_SPECS[:25])
    )
    if len(cases) != 100:
        raise AssertionError(f"expected 100 cases, got {len(cases)}")
    return cases


def _run_case(index: int, raw: dict) -> dict:
    envelope = {
        "mode": "architecture",
        "message": "Deterministic 100-case architecture backend audit.",
        "questions": [],
        "architecture": deepcopy(raw),
    }
    normalized = normalize_architecture_response(envelope)
    gated = apply_design_gate(normalized, [])
    architecture = gated["architecture"]
    audit = audit_architecture(
        architecture,
        design_revision=int(architecture.get("architecture_revision") or 1),
    )
    blockers = architecture.get("structural_blockers") or []
    audit_blockers = [
        issue for issue in audit.get("issues", [])
        if issue.get("blocking") is True or issue.get("severity") in {"structural_blocker", "structural_blockers"}
    ]
    return {
        "case_number": index + 1,
        "input_id": raw.get("id"),
        "title": raw.get("title"),
        "domain": raw.get("domain"),
        "input_fingerprint": _fingerprint(raw),
        "output_fingerprint": _fingerprint({
            "title": architecture.get("title"),
            "components": architecture.get("components"),
            "connections": architecture.get("connections"),
        }),
        "component_count": len(architecture.get("components") or []),
        "connection_count": len(architecture.get("connections") or []),
        "design_status": architecture.get("design_status"),
        "structural_blocker_count": len(blockers),
        "structural_blocker_rules": _rule_ids(blockers),
        "uart_blocker_count": sum(1 for rule in _rule_ids(blockers) if rule == "UART.MISSING_TX_RX"),
        "auditor_issue_count": len(audit.get("issues") or []),
        "auditor_blocker_count": len(audit_blockers),
        "auditor_proposal_count": sum(
            len(issue.get("proposed_operations") or [])
            for issue in audit.get("issues") or []
            if isinstance(issue, dict)
        ),
    }


def _uart_fault_probe() -> dict:
    raw = {
        "title": "Explicit incomplete UART probe",
        "components": [
            {"id": "host", "label": "Host", "type": "Controller", "interfaces": ["UART TX", "UART RX"], "pins": ["TX", "RX"]},
            {"id": "device", "label": "Peripheral", "type": "Communication", "interfaces": ["UART TX", "UART RX"], "pins": ["TX", "RX"]},
            {"id": "supply", "label": "5 V supply", "type": "Power Source", "voltage": "5V", "pins": ["5V", "GND"]},
        ],
        "connections": [
            {"id": "host_pos", "from": "supply", "to": "host", "label": "5V", "wire_kind": "power", "from_pin": "5V", "to_pin": "5V"},
            {"id": "host_ret", "from": "supply", "to": "host", "label": "GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
            {"id": "device_pos", "from": "supply", "to": "device", "label": "5V", "wire_kind": "power", "from_pin": "5V", "to_pin": "5V"},
            {"id": "device_ret", "from": "supply", "to": "device", "label": "GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
            {"id": "one_uart_wire", "from": "host", "to": "device", "protocol": "UART", "label": "Host TX to device RX", "wire_kind": "data", "from_pin": "TX", "to_pin": "RX"},
        ],
    }
    architecture = apply_design_gate(normalize_architecture_response({
        "mode": "architecture", "message": "UART fault probe", "questions": [], "architecture": raw,
    }), [])["architecture"]
    audit = audit_architecture(architecture, design_revision=1)
    issue = next(item for item in audit["issues"] if item.get("rule_id") == "UART.MISSING_TX_RX")
    operation = (issue.get("proposed_operations") or [None])[0]
    result = execute_operation(
        audit["architecture"],
        operation,
        design_revision=1,
        issue_category=issue.get("category"),
        user_approved=True,
        target_issue=issue,
        require_issue_resolution=True,
    ) if operation else {"committed": False, "validation_after": {"issues": []}}
    return {
        "blocker_detected": True,
        "proposal_operation": operation.get("operation") if operation else None,
        "connections_proposed": len(operation.get("connections") or []) if operation else 0,
        "dry_run_committed": bool(result.get("committed")),
        "blocker_removed": "UART.MISSING_TX_RX" not in _rule_ids((result.get("validation_after") or {}).get("issues")),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--json",
        dest="json_path",
        default=str(BACKEND_DIR / "audit_reports" / "architecture_100_audit.json"),
    )
    args = parser.parse_args()

    raw_cases = _cases()
    results: list[dict] = []
    errors: list[dict] = []
    for index, raw in enumerate(raw_cases):
        try:
            results.append(_run_case(index, raw))
        except Exception as error:  # pragma: no cover - diagnostic CLI
            errors.append({
                "case_number": index + 1,
                "title": raw.get("title"),
                "error": f"{type(error).__name__}: {error}",
            })

    input_fingerprints = {item["input_fingerprint"] for item in results}
    titles = {str(item.get("title") or "") for item in results}
    blocker_cases = [item for item in results if item["structural_blocker_count"]]
    uart_blocker_cases = [item for item in results if item["uart_blocker_count"]]
    summary = {
        "requested_cases": 100,
        "completed_cases": len(results),
        "unique_input_fingerprints": len(input_fingerprints),
        "unique_titles": len(titles),
        "exceptions": len(errors),
        "cases_with_structural_blockers": len(blocker_cases),
        "cases_with_uart_blockers": len(uart_blocker_cases),
        "total_auditor_issues": sum(item["auditor_issue_count"] for item in results),
        "total_auditor_proposals": sum(item["auditor_proposal_count"] for item in results),
        "pass": (
            len(results) == 100
            and len(input_fingerprints) == 100
            and len(titles) == 100
            and not errors
            and not blocker_cases
            and not uart_blocker_cases
        ),
    }
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scope": "Deterministic production backend integration audit; no external LLM calls.",
        "corpus": "75 canonical archetypes plus 25 distinct commissioning variants.",
        "summary": summary,
        "uart_fault_probe": _uart_fault_probe(),
        "errors": errors,
        "blocker_cases": blocker_cases,
        "uart_blocker_cases": uart_blocker_cases,
        "results": results,
    }

    destination = Path(args.json_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(json.dumps(summary, indent=2))
    print("UART fault probe:", json.dumps(report["uart_fault_probe"], sort_keys=True))
    print(f"Report: {destination}")
    return 0 if summary["pass"] and report["uart_fault_probe"]["blocker_removed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
