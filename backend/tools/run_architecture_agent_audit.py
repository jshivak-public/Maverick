"""Audit the architecture agent against all 75 canonical single-fault cases.

This measures whether the expected validator issue is detected, whether every
"automatically repairable" issue receives a deterministic operation, whether
that operation actually removes the selected issue in the transactional dry-run,
and whether evidence/decision blockers return a concrete first-turn path.
No external LLM call is required for this audit.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from architecture_test_fixtures.catalog import ARCHETYPE_SPECS  # noqa: E402
from architecture_test_fixtures.mutations import compile_mutation  # noqa: E402
from auditor import _operation_effectiveness_preview, audit_architecture  # noqa: E402
from chatbot_backend import apply_design_gate, normalize_architecture_response  # noqa: E402
from main import app  # noqa: E402


def _production(raw: dict) -> dict:
    return apply_design_gate(normalize_architecture_response({
        "mode": "architecture",
        "message": "Architecture agent audit fixture.",
        "questions": [],
        "architecture": raw,
    }), [])["architecture"]


def _chat_probe(architecture: dict, issue: dict, revision: int, message: str) -> dict:
    response = app.test_client().post("/api/auditor/chat", json={
        "architecture": architecture,
        "design_revision": revision,
        "message": message,
        "selected_issue": issue,
        "selected_issue_id": issue.get("issue_id"),
        "issues": [issue],
        "messages": [],
    })
    body = response.get_json() or {}
    return {
        "status_code": response.status_code,
        "ok": body.get("ok"),
        "operation": (body.get("operation") or {}).get("operation"),
        "proposal_source": body.get("proposal_source"),
        "proposal_effective": (body.get("proposal_preview") or {}).get("effective"),
        "resolution_status": (body.get("resolution_path") or {}).get("status"),
        "required_fields": (body.get("resolution_path") or {}).get("required_fields") or [],
        "message": body.get("message"),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--json",
        dest="json_path",
        default=str(BACKEND_DIR / "audit_reports" / "architecture_agent_audit.json"),
    )
    args = parser.parse_args()

    rows: list[dict[str, Any]] = []
    probe_cases: dict[str, tuple[dict, dict]] = {}
    for spec in ARCHETYPE_SPECS:
        mutation = compile_mutation(spec)
        architecture = _production(mutation.architecture)
        audit = audit_architecture(architecture, design_revision=1)
        matches = [
            issue for issue in audit.get("issues", [])
            if issue.get("rule_id") == mutation.expectation.rule_id
        ]
        issue = matches[0] if matches else None
        operation = (issue.get("proposed_operations") or [None])[0] if issue else None
        preview = None
        if issue and operation:
            preview = _operation_effectiveness_preview(
                audit["architecture"],
                operation,
                issue,
                revision=1,
                evidence_records=[],
            )
        row = {
            "title": spec.name,
            "mutation": spec.mutation,
            "expected_rule": mutation.expectation.rule_id,
            "issue_detected": bool(issue),
            "category": issue.get("category") if issue else None,
            "required_fields": issue.get("required_fields") if issue else [],
            "proposed_operation": operation.get("operation") if operation else None,
            "proposal_effective": preview.get("effective") if preview else None,
            "proposal_reason": preview.get("reason") if preview else None,
        }
        rows.append(row)
        if issue:
            if spec.name == "USB environmental sensor":
                probe_cases["deterministic"] = (architecture, issue)
            elif spec.name == "Temperature data logger":
                probe_cases["lookup"] = (architecture, issue)
            elif spec.name == "Shared SPI display and storage system":
                probe_cases["decision"] = (architecture, issue)

    category_counts = Counter(row["category"] for row in rows)
    proposed = [row for row in rows if row["proposed_operation"]]
    auto_rows = [row for row in rows if row["category"] == "automatically_repairable"]
    non_auto_rows = [row for row in rows if row["category"] in {"repairable_after_lookup", "requires_user_decision", "requires_physical_test"}]

    first_turn_probes = {
        "deterministic_repair": _chat_probe(*probe_cases["deterministic"], revision=1, message="What should I do about this?"),
        "evidence_path": _chat_probe(*probe_cases["lookup"], revision=1, message="Resolve this issue."),
        "decision_path": _chat_probe(*probe_cases["decision"], revision=1, message="Resolve this issue."),
    }

    summary = {
        "cases": len(rows),
        "expected_issues_detected": sum(row["issue_detected"] for row in rows),
        "category_counts": dict(category_counts),
        "deterministic_proposals": len(proposed),
        "effective_deterministic_proposals": sum(row["proposal_effective"] is True for row in proposed),
        "automatically_repairable_cases": len(auto_rows),
        "automatic_cases_with_proposal": sum(bool(row["proposed_operation"]) for row in auto_rows),
        "input_gated_cases": len(non_auto_rows),
        "input_gated_cases_with_required_fields": sum(bool(row["required_fields"]) for row in non_auto_rows),
    }
    summary["pass"] = bool(
        summary["cases"] == 75
        and summary["expected_issues_detected"] == 75
        and summary["deterministic_proposals"] == summary["effective_deterministic_proposals"]
        and summary["automatically_repairable_cases"] == summary["automatic_cases_with_proposal"]
        and summary["input_gated_cases"] == summary["input_gated_cases_with_required_fields"]
        and first_turn_probes["deterministic_repair"]["proposal_effective"] is True
        and first_turn_probes["evidence_path"]["resolution_status"] == "needs_evidence"
        and first_turn_probes["decision_path"]["resolution_status"] == "needs_decision"
    )

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scope": "75 production-normalized single-fault architectures plus representative first-turn chat probes; no external LLM calls.",
        "summary": summary,
        "first_turn_probes": first_turn_probes,
        "results": rows,
    }
    destination = Path(args.json_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(json.dumps(first_turn_probes, indent=2))
    print(f"Report: {destination}")
    return 0 if summary["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
