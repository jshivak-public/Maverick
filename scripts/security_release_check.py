#!/usr/bin/env python3
"""Static release guard for the private Maverick demo."""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_PARTS = {"node_modules", ".git", "dist", "build", "__pycache__", ".pytest_cache"}
TEXT_SUFFIXES = {".py", ".js", ".jsx", ".mjs", ".json", ".html", ".md", ".css"}


def files():
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(part in EXCLUDED_PARTS for part in path.parts):
            continue
        if path.suffix.lower() in TEXT_SUFFIXES or path.name in {"Procfile", ".gitignore"}:
            yield path


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def python_env_condition_issues(path: Path, text: str):
    issues = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return issues

    def contains_getenv(node):
        return any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Attribute)
            and isinstance(child.func.value, ast.Name)
            and child.func.value.id == "os"
            and child.func.attr == "getenv"
            for child in ast.walk(node)
        )

    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.IfExp, ast.While)) and contains_getenv(node.test):
            # Explicit comparisons / membership checks are fine. Bare string
            # truthiness and bool(os.getenv(...)) are not.
            if not isinstance(node.test, (ast.Compare,)):
                issues.append(f"{rel(path)}:{node.lineno}: environment string used as a dynamic boolean condition")
    return issues



def _literal_strings(node):
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [item.value for item in node.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)]
    return []


def canonical_contract_from_source():
    path = ROOT / "backend" / "api_contract.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            is_contract = any(isinstance(target, ast.Name) and target.id == "API_ROUTE_SPECS" for target in node.targets)
            value = node.value
        elif isinstance(node, ast.AnnAssign):
            is_contract = isinstance(node.target, ast.Name) and node.target.id == "API_ROUTE_SPECS"
            value = node.value
        else:
            continue
        if not is_contract:
            continue
        if not isinstance(value, ast.Dict):
            break
        contract = {}
        for key_node, value_node in zip(value.keys, value.values):
            if not isinstance(key_node, ast.Constant) or not isinstance(key_node.value, str):
                continue
            if not isinstance(value_node, ast.Call) or not isinstance(value_node.func, ast.Name) or value_node.func.id != "_spec":
                continue
            methods = {arg.value.upper() for arg in value_node.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)}
            contract[key_node.value] = methods
        return contract
    raise RuntimeError("Could not parse API_ROUTE_SPECS from backend/api_contract.py")


def registered_routes_from_source():
    routes = {}
    problems = []
    backend = ROOT / "backend"
    for path in backend.rglob("*.py"):
        name = path.name.lower()
        if name.startswith("test_") or ".test." in name or "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                    continue
                owner_node = decorator.func.value
                if not isinstance(owner_node, ast.Name):
                    continue
                owner = owner_node.id
                verb = decorator.func.attr.lower()
                if owner != "app" and not owner.endswith("_bp"):
                    continue
                if verb not in {"route", "get", "post", "put", "patch", "delete"}:
                    continue
                if not decorator.args or not isinstance(decorator.args[0], ast.Constant) or not isinstance(decorator.args[0].value, str):
                    problems.append(f"{rel(path)}:{node.lineno}: route path must be a string literal")
                    continue
                declared = decorator.args[0].value
                if owner.endswith("_bp"):
                    if declared.startswith("/api"):
                        problems.append(f"{rel(path)}:{node.lineno}: blueprint route duplicates the global /api prefix")
                    full_path = "/api" + declared
                else:
                    full_path = declared
                if not full_path.startswith("/") or full_path.endswith("/") or "//" in full_path or "<path:" in full_path:
                    problems.append(f"{rel(path)}:{node.lineno}: loose backend URL rule: {full_path}")
                if re.search(r"<(?!(?:safeid):)", full_path):
                    problems.append(f"{rel(path)}:{node.lineno}: route identifiers must use <safeid:...>: {full_path}")
                if verb == "route":
                    methods = {"GET"}
                    for keyword in decorator.keywords:
                        if keyword.arg == "methods":
                            methods = {value.upper() for value in _literal_strings(keyword.value)}
                else:
                    methods = {verb.upper()}
                methods -= {"HEAD", "OPTIONS"}
                for method in methods:
                    key = (full_path, method)
                    if key in routes:
                        problems.append(f"{rel(path)}:{node.lineno}: duplicate backend route {method} {full_path}")
                    routes[key] = rel(path)
    return routes, problems


def api_surface_issues():
    issues = []
    try:
        contract = canonical_contract_from_source()
        actual, problems = registered_routes_from_source()
    except (OSError, SyntaxError, RuntimeError) as error:
        return [f"API surface audit failed: {error}"]
    issues.extend(problems)
    actual_api = {(path, method) for path, method in actual if path.startswith("/api/")}
    expected = {(path, method) for path, methods in contract.items() for method in methods}
    for path, method in sorted(actual_api - expected):
        issues.append(f"backend route missing from canonical API contract: {method} {path}")
    for path, method in sorted(expected - actual_api):
        issues.append(f"canonical API contract has no registered route: {method} {path}")
    non_api = {(path, method) for path, method in actual if not path.startswith("/api/")}
    allowed_non_api = {("/health", "GET")}
    for path, method in sorted(non_api - allowed_non_api):
        issues.append(f"unexpected non-API backend route: {method} {path}")
    return issues

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    issues = []

    forbidden_files = [
        ROOT / "backend" / ".env",
        ROOT / ".env",
        ROOT / "backend" / "app_test.py",
    ]
    for path in forbidden_files:
        if path.exists():
            issues.append(f"forbidden release file present: {rel(path)}")

    issues.extend(api_surface_issues())

    patterns = [
        (re.compile(r"dangerouslySetInnerHTML|\binnerHTML\s*=|insertAdjacentHTML|document\.write\s*\("), "stored-XSS-capable DOM sink"),
        (re.compile(r"\beval\s*\(|new\s+Function\s*\("), "dynamic code execution"),
        (re.compile(r"origins\s*[:=][^\n]*[\"']\*[\"']|Access-Control-Allow-Origin[^\n]*\*"), "wildcard CORS"),
        (re.compile(r"CORS\s*\(\s*app\s*\)"), "unscoped CORS registration"),
        (re.compile(r"@\w+_bp\.(?:route|get|post|put|patch|delete)\(\s*[\"']/api/"), "blueprint embeds the global /api prefix"),
        (re.compile(r"@\w+_bp\.(?:route|get|post|put|patch|delete)\([^\n]*<path:"), "broad Flask path converter"),
        (re.compile(r"@\w+_bp\.(?:route|get|post|put|patch|delete)\([^\n]*<(?!(?:safeid):)"), "unbounded Flask route identifier"),
    ]

    for path in files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        name = rel(path)
        is_test = Path(name).name.lower().startswith("test_") or ".test." in name.lower()
        is_vendor = name.startswith("src/vendor/")
        is_checker = name == "scripts/security_release_check.py"
        if not is_test and not is_vendor and not is_checker:
            for pattern, label in patterns:
                for match in pattern.finditer(text):
                    line = text.count("\n", 0, match.start()) + 1
                    issues.append(f"{name}:{line}: {label}")
            if path.suffix == ".py":
                issues.extend(python_env_condition_issues(path, text))
        if name.startswith("src/") and re.search(r"AZURE_OPENAI_API_KEY|DIGIKEY_CLIENT_SECRET|MOUSER_API_KEY", text):
            issues.append(f"{name}: server credential name leaked into frontend source")
        if name.startswith("src/") and name != "src/apiConfig.js" and not is_vendor and re.search(r"\bfetch\s*\(", text):
            issues.append(f"{name}: direct fetch bypasses the authenticated API client")

    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    for section in ("dependencies", "devDependencies"):
        for dependency, version in package.get(section, {}).items():
            if version in {"latest", "*"}:
                issues.append(f"package.json: {dependency} is not pinned")

    main_source = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    if "Flask(__name__, static_folder=None)" not in main_source:
        issues.append("backend/main.py: implicit Flask static route is not disabled")
    if "audit_registered_routes(app)" not in main_source:
        issues.append("backend/main.py: canonical API route audit is not enabled")

    api_config = (ROOT / "src" / "apiConfig.js").read_text(encoding="utf-8")
    if "credentials: \"include\"" not in api_config or "X-CSRF-Token" not in api_config:
        issues.append("src/apiConfig.js: cookie session or CSRF forwarding is missing")

    if issues:
        print("Security release check failed:")
        for issue in sorted(set(issues)):
            print(f"- {issue}")
        return 1
    print("Security release check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
