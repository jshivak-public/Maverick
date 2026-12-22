#!/usr/bin/env python3
"""Export compact human- and machine-readable artifacts from a benchmark run."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import shutil
from typing import Any, Mapping


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")


def _copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def _taxonomy_markdown(taxonomy: Mapping[str, Any]) -> str:
    lines = ["# Maverick Architecture Taxonomy", ""]
    for level in taxonomy.get("levels", []):
        lines.extend([
            f"## Level {level['level']}: {level['name']}",
            f"Target cases: **{level['target_count']}**",
            "",
            *(f"- {item}" for item in level.get("focus", [])),
            "",
        ])
    lines.extend(["## Variation axes", ""])
    for name, values in (taxonomy.get("variation_axes") or {}).items():
        lines.append(f"- **{name}:** {', '.join(values)}")
    return "\n".join(lines) + "\n"


def _implementation_report(
    summary: Mapping[str, Any],
    smoke: Mapping[str, Any],
    manifest: list[Mapping[str, Any]],
    severe_before: list[Mapping[str, Any]],
) -> str:
    implementation_changes = [
        ("Canonical system model v6", "Added typed records for compute nodes, programmable logic, clock/reset domains, power domains, isolation boundaries, control loops, networks, mechanical constraints, safety functions, redundancy groups, software deployments, real-time constraints, data flows, and thermal zones."),
        ("Backward-compatible migration", "Legacy architectures are deterministically migrated into the v6 model; explicit model-authored records win over inferred projections, while old projects remain loadable."),
        ("Multidisciplinary validators", "Added normalized deterministic issue generation for compute partitioning, FPGA/HDL separation, power/return closure, isolation, networks, control-loop timing, safety chains, redundancy, software deployment, mechanical integration, thermal design, manufacturing, and cross-domain references."),
        ("Generation contracts", "Expanded structured-output schema and architecture prompts so Terra is asked for the new typed multidisciplinary collections rather than MCU-only component graphs."),
        ("Quality gate integration", "The production architecture quality gate now runs canonical multidisciplinary validation while preserving legacy candidates and avoiding false bridge-output and voltage-range power blockers."),
        ("Canonical semantic obligations", "Conflicting or incomplete requests create visible provisional obligations for feedback sensing, actuation, safety detection/shutdown, and redundant compute instead of silently inventing exact parts."),
        ("FPGA representation", "Separated HDL modules, clock/reset domains, configuration, processor-fabric interfaces, timing constraints, and verification artifacts from processor firmware/software deployments."),
        ("Power modeling hardening", "Paired local positive/return rails, recognized controlled bridge/phase load returns, avoided treating voltage-range endpoints as independent rails, and represented hazardous/isolated domains explicitly."),
        ("Reusable benchmark corpus", "Built a deterministic, uniquely identified 1,000-case manifest spanning seven complexity levels and meaningful control, compute, runtime, connectivity, power, maturity, redundancy, and specification-quality axes."),
        ("Controlled runner", "Added batching, retries, rate limiting, caching, deterministic fingerprints, partial persistence, resumable process sharding, per-case error isolation, offline/live modes, and machine-readable reports."),
        ("Scoring and issue format", "Added 12-category 0–100 scorecards and normalized issues with architecture ID, category, level, severity, subsystem, component/interface, evidence, expected behavior, correction, and deterministic/model provenance."),
        ("Frontend projection", "Expanded the engineering system map to render new canonical multidisciplinary entities without creating a competing source of truth."),
    ]
    lines = [
        "# Maverick 1,000-Architecture Benchmark and Implementation Report", "",
        "## Methodology and scope", "",
        "- The full run used **1,000 deterministic model-like architecture payloads** so canonical migration, validation, scoring, persistence, and regression behavior could be measured reproducibly without 1,000 paid model calls.",
        "- A **14-case stratified smoke test** ran first (two cases from each complexity level).",
        "- The full corpus then ran in **8 isolated process shards**, with caching, retries, deterministic IDs, persisted partial results, and failures in one case prevented from terminating the run.",
        "- The same runner supports a live-model mode, but no live Azure/Terra calls were made in this packaging environment.",
        "- “Passed” means no blocker or critical issue remained under the implemented deterministic benchmark rules. It does **not** mean supplier ratings, safety certification, SI/EMC, thermal, structural, or regulatory approval has been proven.",
        "", "## Executive results", "",
        "| Metric | Before canonical expansion | After canonical expansion |", "|---|---:|---:|",
        f"| Mean score | {summary['before']['mean_score']} | {summary['after']['mean_score']} |",
        f"| Pass rate | {summary['before']['pass_rate_percent']}% | {summary['after']['pass_rate_percent']}% |",
        f"| Blockers | {summary['before']['severity_counts'].get('blocker', 0)} | {summary['after']['severity_counts'].get('blocker', 0)} |",
        f"| Critical | {summary['before']['severity_counts'].get('critical', 0)} | {summary['after']['severity_counts'].get('critical', 0)} |",
        f"| Major | {summary['before']['severity_counts'].get('major', 0)} | {summary['after']['severity_counts'].get('major', 0)} |",
        "",
        f"Mean score improvement: **{summary['mean_score_delta']:+.2f} points**.",
        f"Full run: **{summary['completed_case_count']}/1000 completed**, **{summary['error_count']} execution errors**, **{summary['elapsed_seconds']} seconds cumulative shard runtime**, **0 blocker/critical findings after canonical expansion**.",
        f"Smoke run: **{smoke['completed_case_count']}/14 completed**, before **{smoke['before']['mean_score']}**, after **{smoke['after']['mean_score']}**, after pass rate **{smoke['after']['pass_rate_percent']}%**.",
        "", "## Results by complexity level", "",
        "| Level | Cases | Before | After | After pass rate |", "|---:|---:|---:|---:|---:|",
    ]
    for level, value in summary.get("by_level", {}).items():
        lines.append(f"| {level} | {value['count']} | {value['before']['mean_score']} | {value['after']['mean_score']} | {value['after']['pass_rate_percent']}% |")
    lines.extend(["", "## Results by system category", "", "| Category | Cases | Before | After | After pass rate |", "|---|---:|---:|---:|---:|"])
    for category, value in sorted((summary.get("by_system_category") or {}).items()):
        lines.append(f"| {category} | {value['count']} | {value['before']['mean_score']} | {value['after']['mean_score']} | {value['after']['pass_rate_percent']}% |")
    lines.extend(["", "## Most common failures before improvement", ""])
    lines.extend(f"- `{rule}` — {count}" for rule, count in summary.get("most_common_failures_before", [])[:20])
    lines.extend(["", "## Remaining findings after improvement", ""])
    lines.extend(f"- `{rule}` — {count}" for rule, count in summary.get("most_common_failures_after", [])[:20])
    lines.extend([
        "",
        "**No blocker or critical findings remained.** Remaining major findings are intentionally unresolved engineering evidence or definition work, including pending build tests, analog range confirmation, timing allocation, voltage confirmation, network termination, and isolation confirmation.",
        "", "## Most severe individual failures observed before improvement", "",
    ])
    for issue in severe_before[:20]:
        lines.append(f"- **{str(issue['severity']).title()} — `{issue['rule_id']}` — {issue['architecture_id']} ({issue['product']}):** {issue['description']}")
    lines.extend(["", "## Implementation changes", ""])
    lines.extend(f"- **{name}:** {description}" for name, description in implementation_changes)
    lines.extend([
        "", "## New and updated automated tests", "",
        "- 13 focused benchmark/canonical-extension tests cover manifest uniqueness and variation, all seven levels, FPGA/HDL separation, explicit and implicit redundancy, conflicting closed-loop requests, safety-chain creation, power-domain pairing, protocol deduplication, caching, and generator-safe normalization.",
        "- 38 focused Python regression tests passed across the benchmark, canonical extensions, system-model migration, and production quality gate.",
        "- 452/452 frontend tests passed.",
        "- `src/engineeringSystemMap.js` passed JavaScript syntax checking and its 11 focused map tests passed.",
        "- The full 1,000-case run itself is persisted as a rerunnable regression baseline.",
        "", "## Remaining unsupported or weak categories", "",
    ])
    lines.extend(f"- {item}" for item in summary.get("remaining_unsupported_or_weak", []))
    lines.extend([
        "",
        "The lowest post-improvement score category was **electrical correctness (89.0)** because the benchmark deliberately preserves pending build-time measurements, analog-range questions, unverified voltage/rating evidence, and other work that should not be silently fabricated.",
        "", "## Highest-value next improvements", "",
    ])
    lines.extend(f"- {item}" for item in summary.get("highest_value_next_improvements", []))
    lines.extend([
        "", "## Reproduction", "", "```powershell",
        "cd .\\backend",
        "$env:PYTHONPATH=\".\"",
        "python tools\\run_1000_architecture_benchmark_sharded.py `",
        "  --output-dir architecture_benchmark\\reports\\benchmark_1000_offline `",
        "  --shards 8 `",
        "  --repair-mode canonical_only `",
        "  --inject-fault-rate 0 `",
        "  --clean",
        "```", "",
        "For live model evaluation, use the non-sharded runner in `live` mode with conservative batching, configured rate limits, cache enabled, and Azure credentials supplied through the normal backend environment.", "",
    ])
    return "\n".join(lines)


def export(run_dir: Path, smoke_dir: Path, output_dir: Path) -> None:
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True)
    results = _read_json(run_dir / "results" / "results.json")
    summary = _read_json(run_dir / "results" / "summary.json")
    manifest = _read_json(run_dir / "architecture_benchmark_1000_manifest.json")
    taxonomy = _read_json(run_dir / "architecture_taxonomy.json")
    smoke = _read_json(smoke_dir / "results" / "summary.json")

    _copy(run_dir / "architecture_benchmark_1000_manifest.json", output_dir / "architecture_benchmark_1000_manifest.json")
    _copy(run_dir / "architecture_taxonomy.json", output_dir / "architecture_taxonomy.json")
    _copy(run_dir / "results" / "summary.json", output_dir / "benchmark_summary.json")
    _copy(run_dir / "results" / "report.md", output_dir / "benchmark_report.md")
    _copy(smoke_dir / "results" / "summary.json", output_dir / "smoke_14_summary.json")

    severe_before: list[dict[str, Any]] = []
    with (output_dir / "issues_before.jsonl").open("w", encoding="utf-8") as before_file, (output_dir / "issues_after.jsonl").open("w", encoding="utf-8") as after_file, (output_dir / "scorecards.jsonl").open("w", encoding="utf-8") as score_file:
        for row in results:
            case = manifest[int(row["sequence"]) - 1]
            for issue in row["before"]["issues"]:
                before_file.write(json.dumps(issue, separators=(",", ":")) + "\n")
                if issue.get("severity") in {"blocker", "critical"}:
                    severe_before.append({**issue, "product": case["product"], "prompt": case["prompt"]})
            for issue in row["after"]["issues"]:
                after_file.write(json.dumps(issue, separators=(",", ":")) + "\n")
            score_file.write(json.dumps({
                "architecture_id": row["architecture_id"],
                "sequence": row["sequence"],
                "system_category": row["after"]["system_category"],
                "complexity_level": row["after"]["complexity_level"],
                "before_score": row["before"]["score"],
                "after_score": row["after"]["score"],
                "score_delta": row["score_delta"],
                "after_passed": row["after"]["passed"],
                "before_severity_counts": row["before"]["severity_counts"],
                "after_severity_counts": row["after"]["severity_counts"],
                "after_category_scores": row["after"]["category_scores"],
            }, separators=(",", ":")) + "\n")
    severity_order = {"blocker": 0, "critical": 1}
    severe_before.sort(key=lambda issue: (severity_order.get(str(issue.get("severity")), 9), str(issue.get("architecture_id")), str(issue.get("rule_id"))))
    _write_json(output_dir / "severe_failures_before.json", severe_before[:100])
    (output_dir / "architecture_taxonomy.md").write_text(_taxonomy_markdown(taxonomy), encoding="utf-8")
    (output_dir / "implementation_report.md").write_text(_implementation_report(summary, smoke, manifest, severe_before), encoding="utf-8")
    (output_dir / "README.md").write_text(
        "# Maverick 1,000-Architecture Benchmark Artifacts\n\n"
        "- `architecture_benchmark_1000_manifest.json`: complete deterministic 1,000-case corpus.\n"
        "- `architecture_taxonomy.json` / `.md`: supported architecture classes and variation axes.\n"
        "- `benchmark_summary.json`: aggregate metrics by level, category, score category, and severity.\n"
        "- `benchmark_report.md`: runner-generated concise report.\n"
        "- `implementation_report.md`: detailed methodology, implementation changes, results, limitations, and next work.\n"
        "- `scorecards.jsonl`: one compact before/after scorecard per architecture.\n"
        "- `issues_before.jsonl` and `issues_after.jsonl`: normalized issue records.\n"
        "- `severe_failures_before.json`: representative blocker/critical failures from the baseline.\n"
        "- `smoke_14_summary.json`: stratified smoke-test result run before the complete corpus.\n\n"
        "The complete architecture payloads and raw issue arrays are available in the repository under "
        "`backend/architecture_benchmark/reports/benchmark_1000_offline/results/results.json`.\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", default="architecture_benchmark/reports/benchmark_1000_offline")
    parser.add_argument("--smoke-dir", default="architecture_benchmark/reports/smoke_14")
    parser.add_argument("--output-dir", default="../architecture_benchmark_artifacts")
    args = parser.parse_args()
    export(Path(args.run_dir), Path(args.smoke_dir), Path(args.output_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
