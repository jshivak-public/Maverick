#!/usr/bin/env python3
"""Replay RAW LLM OUTPUT records through Maverick's production quality path.

Usage:
    python tools/replay_raw_architecture_log.py path/to/backend-log.txt

The tool extracts one-line JSON objects printed after ``RAW LLM OUTPUT:``,
infers the closest supported generic prompt from the architecture title, then
runs normalization, the deterministic intent contract, graph validation, and
the final design gate.  It is intended for building a real stochastic-output
regression corpus without making new model calls.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from architecture.quality_gate import evaluate_candidate_quality  # noqa: E402
from architecture.service import (  # noqa: E402
    apply_design_gate,
    collect_architecture_issues,
    normalize_architecture_response,
)


def extract_raw_outputs(text: str) -> List[Dict[str, Any]]:
    lines = text.splitlines()
    outputs: List[Dict[str, Any]] = []
    for index, line in enumerate(lines):
        if line.strip() != "RAW LLM OUTPUT:":
            continue
        cursor = index + 1
        while cursor < len(lines) and not lines[cursor].strip():
            cursor += 1
        if cursor >= len(lines):
            continue
        try:
            value = json.loads(lines[cursor])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            outputs.append(value)
    return outputs


def infer_prompt(result: Dict[str, Any]) -> str:
    architecture = result.get("architecture") or {}
    title = str(architecture.get("title") or architecture.get("summary") or "")
    lowered = title.lower()
    if any(term in lowered for term in ("drone", "quadcopter", "multirotor")):
        return "build me a drone"
    if "bluetooth" in lowered and "speaker" in lowered:
        return "make me a bluetooth speaker that is charged with usbc"
    if "line" in lowered and any(term in lowered for term in ("robot", "follow")):
        return "build me a line-following robot"
    if "can" in lowered and any(term in lowered for term in ("logger", "data log")):
        return "build me a CAN bus data logger for a car"
    return title or "build me a hardware project"


def replay(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    report: List[Dict[str, Any]] = []
    for index, raw in enumerate(records):
        prompt = infer_prompt(raw)
        normalized = normalize_architecture_response(raw)
        issues = collect_architecture_issues(normalized, [])
        quality = evaluate_candidate_quality(normalized, user_prompt=prompt, issues=issues)
        gated = apply_design_gate(
            normalized,
            issues,
            messages=[{"role": "user", "content": prompt}],
        )
        architecture = gated.get("architecture") or {}
        blockers = architecture.get("structural_blockers") or []
        report.append({
            "index": index,
            "title": (raw.get("architecture") or {}).get("title"),
            "inferred_prompt": prompt,
            "quality_score": quality.get("score"),
            "complete": quality.get("complete"),
            "retry_recommended": quality.get("retry_recommended"),
            "quality_failure_codes": [item.get("code") for item in quality.get("failures") or []],
            "design_status": architecture.get("design_status"),
            "structural_blocker_count": len(blockers),
            "structural_blocker_codes": [item.get("code") for item in blockers if isinstance(item, dict)],
            "component_count": len(architecture.get("components") or []),
            "connection_count": len(architecture.get("connections") or []),
        })
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("log_file", type=Path)
    parser.add_argument("--json", dest="json_path", type=Path)
    args = parser.parse_args()
    records = extract_raw_outputs(args.log_file.read_text(encoding="utf-8", errors="replace"))
    report = replay(records)
    payload = {"raw_output_count": len(records), "results": report}
    rendered = json.dumps(payload, indent=2)
    print(rendered)
    if args.json_path:
        args.json_path.write_text(rendered + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
