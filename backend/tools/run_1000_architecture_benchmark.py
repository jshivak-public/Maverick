#!/usr/bin/env python3
"""CLI for the rerunnable 1,000-case Maverick architecture benchmark."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from architecture_benchmark.manifest import build_manifest, write_manifest
from architecture_benchmark.runner import ArchitectureBenchmarkRunner
from architecture_benchmark.taxonomy import taxonomy_document


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--output-dir", default=str(BACKEND / "architecture_benchmark" / "reports" / "latest"))
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument(
        "--smoke-per-level",
        type=int,
        default=0,
        help="Run a stratified smoke sample with N deterministic cases from each complexity level.",
    )
    parser.add_argument("--batch-size", type=int, default=25)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--requests-per-minute", type=float, default=0.0)
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--inject-fault-rate", type=int, default=5)
    parser.add_argument(
        "--repair-mode",
        choices=["canonical_only", "electronic_engine"],
        default="canonical_only",
        help="Use fast canonical scoring for the full corpus or the slower production electronic repair engine.",
    )
    args = parser.parse_args()

    output = Path(args.output_dir)
    output.mkdir(parents=True, exist_ok=True)
    manifest = write_manifest(output / "architecture_benchmark_1000_manifest.json")
    selected_manifest = manifest
    if args.smoke_per_level > 0:
        selected_manifest = []
        for level in range(1, 8):
            selected_manifest.extend(
                [case for case in manifest if int(case["complexity_level"]) == level][: args.smoke_per_level]
            )
    (output / "architecture_taxonomy.json").write_text(json.dumps(taxonomy_document(), indent=2), encoding="utf-8")
    runner = ArchitectureBenchmarkRunner(
        output,
        mode=args.mode,
        batch_size=args.batch_size,
        workers=args.workers,
        retries=args.retries,
        requests_per_minute=args.requests_per_minute,
        use_cache=not args.no_cache,
        inject_fault_rate=args.inject_fault_rate,
        repair_mode=args.repair_mode,
    )
    result = runner.run(selected_manifest, limit=args.limit)
    print(json.dumps(result["summary"], indent=2))
    return 0 if result["summary"]["error_count"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
