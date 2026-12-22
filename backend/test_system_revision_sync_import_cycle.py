from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path


def _run_import_order(*module_names: str) -> None:
    backend_dir = Path(__file__).resolve().parent
    code = "; ".join(f"importlib.import_module({name!r})" for name in module_names)
    completed = subprocess.run(
        [sys.executable, "-c", f"import importlib; {code}"],
        cwd=backend_dir,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def test_schematic_patch_and_system_revision_sync_import_in_either_order():
    _run_import_order("schematic_patch", "system_revision_sync")
    _run_import_order("system_revision_sync", "schematic_patch")
