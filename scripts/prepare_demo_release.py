#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE_DIRS = {".git", "node_modules", "dist", "build", "__pycache__", ".pytest_cache", ".maverick_cache", "uploads", "audit_reports"}
EXCLUDE_FILES = {".env", ".DS_Store", "Thumbs.db"}


def excluded(path: Path) -> bool:
    relative = path.relative_to(ROOT)
    return any(part in EXCLUDE_DIRS for part in relative.parts) or path.name in EXCLUDE_FILES or path.suffix in {".pyc", ".pyo"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="maverick-private-demo-release.zip")
    args = parser.parse_args()
    subprocess.run(["python", str(ROOT / "scripts" / "security_release_check.py"), "--strict"], check=True, cwd=ROOT)
    output = (ROOT / args.output).resolve() if not Path(args.output).is_absolute() else Path(args.output)
    with tempfile.TemporaryDirectory(prefix="maverick-release-") as temp:
        target = Path(temp) / "maverick2"
        target.mkdir()
        for source in ROOT.rglob("*"):
            if source == output or excluded(source):
                continue
            destination = target / source.relative_to(ROOT)
            if source.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
            elif source.is_file():
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for source in target.rglob("*"):
                if source.is_file():
                    archive.write(source, source.relative_to(target.parent))
    print(output)


if __name__ == "__main__":
    main()
