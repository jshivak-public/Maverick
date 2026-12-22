from __future__ import annotations

import ast
import importlib
from pathlib import Path


def test_schematic_patch_exports_transactional_executor():
    module = importlib.import_module("schematic_patch")
    assert callable(getattr(module, "apply_patch", None))
    assert callable(getattr(module, "preview_patch", None))
    assert callable(getattr(module, "patch_program_from_auditor_operation", None))


def test_schematic_patch_is_not_system_patch_copy():
    module_path = Path(__file__).with_name("schematic_patch.py")
    source = module_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    imports = {
        alias.name
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }

    assert "apply_patch" in functions
    assert "apply_system_patch_transaction" not in functions
    assert "system_revision_sync" not in imports


def test_system_revision_sync_uses_lazy_schematic_patch_import():
    module_path = Path(__file__).with_name("system_revision_sync.py")
    source = module_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    top_level_imports = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            top_level_imports.append(node.module)
        elif isinstance(node, ast.Import):
            top_level_imports.extend(alias.name for alias in node.names)

    assert "schematic_patch" not in top_level_imports
    assert "from schematic_patch import apply_patch as apply_schematic_patch" in source
