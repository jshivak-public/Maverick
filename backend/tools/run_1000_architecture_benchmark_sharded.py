#!/usr/bin/env python3
"""Process-isolated full-corpus runner for the 1,000-case offline benchmark.

The normal runner already supports batches, retries, caching, and case isolation.
This wrapper adds process-level sharding so expensive legacy validators cannot
serialize or deadlock the complete corpus. Shard results are merged into the
same report format as a normal run.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
from pathlib import Path
import shutil
import sys
import time
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from architecture_benchmark.manifest import build_manifest, write_manifest
from architecture_benchmark.runner import ArchitectureBenchmarkRunner, render_report, summarize_results
from architecture_benchmark.taxonomy import taxonomy_document


def _run_shard(
    shard_index: int,
    cases: list[dict[str, Any]],
    shard_dir: str,
    repair_mode: str,
    inject_fault_rate: int,
    retries: int,
) -> dict[str, Any]:
    runner = ArchitectureBenchmarkRunner(
        shard_dir,
        mode="offline",
        batch_size=25,
        workers=1,
        retries=retries,
        use_cache=True,
        inject_fault_rate=inject_fault_rate,
        repair_mode=repair_mode,
    )
    result = runner.run(cases)
    return {
        "shard_index": shard_index,
        "case_count": len(cases),
        "error_count": result["summary"]["error_count"],
        "results_path": str(Path(shard_dir) / "results" / "results.json"),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--shards", type=int, default=8)
    parser.add_argument("--repair-mode", choices=["canonical_only", "electronic_engine"], default="canonical_only")
    parser.add_argument("--inject-fault-rate", type=int, default=0)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--clean", action="store_true")
    args = parser.parse_args()

    output = Path(args.output_dir)
    if args.clean and output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True, exist_ok=True)
    start_meta_path = output / ".benchmark_start.json"
    if args.clean or not start_meta_path.exists():
        start_meta_path.write_text(json.dumps({"started_at_epoch": time.time()}, indent=2), encoding="utf-8")
    try:
        cumulative_started = float(json.loads(start_meta_path.read_text(encoding="utf-8"))["started_at_epoch"])
    except Exception:
        cumulative_started = time.time()
        start_meta_path.write_text(json.dumps({"started_at_epoch": cumulative_started}, indent=2), encoding="utf-8")
    manifest = write_manifest(output / "architecture_benchmark_1000_manifest.json")
    (output / "architecture_taxonomy.json").write_text(json.dumps(taxonomy_document(), indent=2), encoding="utf-8")
    shard_count = max(1, int(args.shards))
    shards = [[case for case in manifest if (int(case["sequence"]) - 1) % shard_count == index] for index in range(shard_count)]

    started = time.time()
    shard_summaries: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=shard_count) as pool:
        futures = {
            pool.submit(
                _run_shard,
                index,
                cases,
                str(output / "shards" / f"shard_{index:02d}"),
                args.repair_mode,
                args.inject_fault_rate,
                args.retries,
            ): index
            for index, cases in enumerate(shards)
        }
        for future in as_completed(futures):
            shard_summaries.append(future.result())

    results: list[dict[str, Any]] = []
    for shard in sorted(shard_summaries, key=lambda item: item["shard_index"]):
        results.extend(json.loads(Path(shard["results_path"]).read_text(encoding="utf-8")))
    results.sort(key=lambda item: int(item.get("sequence") or 0))
    summary = summarize_results(
        results,
        manifest,
        mode="offline",
        elapsed_seconds=time.time() - cumulative_started,
        repair_mode=args.repair_mode,
    )
    summary["current_invocation_elapsed_seconds"] = round(time.time() - started, 2)
    summary["shard_count"] = shard_count
    summary["shards"] = shard_summaries
    results_dir = output / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    (results_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (results_dir / "report.md").write_text(render_report(summary), encoding="utf-8")
    print(json.dumps({
        "completed_case_count": summary["completed_case_count"],
        "error_count": summary["error_count"],
        "elapsed_seconds": summary["elapsed_seconds"],
        "before_mean": summary["before"]["mean_score"],
        "after_mean": summary["after"]["mean_score"],
        "after_pass_rate_percent": summary["after"]["pass_rate_percent"],
    }, indent=2))
    return 0 if summary["error_count"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
