"""Refresh Maverick's approved reference-document cache.

Usage:
    python backend/tools/build_reference_index.py
    python backend/tools/build_reference_index.py --reference rp2040_hardware_design
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from architecture.reference_retrieval import refresh_reference_index  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", default="")
    parser.add_argument("--cache-dir", default="")
    parser.add_argument("--reference", action="append", default=[])
    args = parser.parse_args()
    results = refresh_reference_index(
        manifest_path=args.manifest or None,
        cache_dir=args.cache_dir or None,
        reference_ids=args.reference or None,
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))
    failures = [item for item in results if item.get("status") == "failed"]
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
