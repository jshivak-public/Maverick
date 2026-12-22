"""Normalized issue collection and 0-100 benchmark scoring."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from typing import Any, Iterable, Mapping

from architecture.electronic_model import normalize_electronic_architecture
from architecture.electronic_rules import validate_electronic_architecture
from architecture.multidisciplinary_rules import validate_multidisciplinary_architecture
from domain.system_model import migrate_architecture_to_system_model

from .taxonomy import SCORE_CATEGORIES

SEVERITY_PENALTY = {"blocker": 38.0, "critical": 25.0, "major": 11.0, "minor": 3.5, "informational": 0.0}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _severity(issue: Mapping[str, Any]) -> str:
    raw = _text(issue.get("severity")).lower()
    if issue.get("blocking") is True or raw in {"structural_blocker", "structural_blockers", "blocker"}:
        return "blocker"
    if raw in {"critical", "major", "minor", "informational", "information"}:
        return "informational" if raw == "information" else raw
    return "major"


def _electrical_category(rule_id: str, issue: Mapping[str, Any]) -> str:
    rule = rule_id.upper()
    category = _text(issue.get("category")).lower()
    if rule.startswith("POWER.") or "power" in category or "ground" in category:
        return "power_integrity"
    if rule.startswith(("INTERFACE.", "UART.", "I2C.", "SPI.", "CAN.", "RS485.", "USB.", "BUS.")) or "interface" in category or "protocol" in category:
        return "interface_correctness"
    if rule.startswith(("SAFETY.", "CONTACT.")) or "safety" in category or "contact" in category:
        return "safety_fault_handling"
    if rule.startswith("GRAPH."):
        return "system_completeness"
    if rule.startswith(("BOM.", "COMPONENT.")):
        return "manufacturability"
    return "electrical_correctness"


def normalize_electronic_issue(issue: Mapping[str, Any], case: Mapping[str, Any]) -> dict[str, Any]:
    rule_id = _text(issue.get("rule_id") or issue.get("code") or issue.get("id") or "ELECTRICAL.UNKNOWN")
    subject = _text(issue.get("subject_id") or issue.get("component_id") or issue.get("interface_id") or "architecture")
    description = _text(issue.get("message") or issue.get("description") or issue.get("problem") or rule_id)
    severity = _severity(issue)
    category = _electrical_category(rule_id, issue)
    return {
        "architecture_id": case["architecture_id"],
        "system_category": case["system_category"],
        "complexity_level": case["complexity_level"],
        "severity": severity,
        "affected_subsystem": _text(issue.get("category") or "electrical"),
        "affected_component_or_interface": subject,
        "failure_type": rule_id,
        "description": description,
        "evidence": deepcopy(issue.get("evidence") or {}),
        "expected_behavior": _text(issue.get("expected_behavior") or "The typed electrical graph must be complete, compatible, powered, returned, controlled, and functionally connected."),
        "recommended_correction": _text(issue.get("suggested_resolution") or issue.get("recommended_correction") or "Repair the canonical component/interface/connection contract and rerun deterministic validation."),
        "deterministic": True,
        "model_generated": False,
        "score_category": category,
        "blocking": severity in {"blocker", "critical"},
        "rule_id": rule_id,
    }


def _benchmark_issue(case: Mapping[str, Any], code: str, severity: str, category: str, subsystem: str, subject: str, description: str, expected: str, correction: str, evidence: Any = None) -> dict[str, Any]:
    return {
        "architecture_id": case["architecture_id"],
        "system_category": case["system_category"],
        "complexity_level": case["complexity_level"],
        "severity": severity,
        "affected_subsystem": subsystem,
        "affected_component_or_interface": subject,
        "failure_type": code,
        "description": description,
        "evidence": evidence or {},
        "expected_behavior": expected,
        "recommended_correction": correction,
        "deterministic": True,
        "model_generated": False,
        "score_category": category,
        "blocking": severity in {"blocker", "critical"},
        "rule_id": code,
    }


def _benchmark_completeness_issues(model: Mapping[str, Any], case: Mapping[str, Any]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    requirements = [item for item in model.get("requirements", []) if isinstance(item, Mapping)]
    assumptions = list(model.get("assumptions") or [])
    if len(requirements) < 3:
        issues.append(_benchmark_issue(
            case, "BENCH.REQUIREMENTS_SPARSE", "major", "requirements_interpretation", "requirements", "requirements",
            "The architecture has too few explicit typed requirements to support the requested scope.",
            "Represent functional, performance, power, mechanical, software, safety, and verification constraints as typed requirements where applicable.",
            "Expand the planning contract and preserve source, priority, acceptance criteria, and verification method.",
            {"requirement_count": len(requirements)},
        ))
    if case.get("specification_quality") in {"incomplete", "ambiguous", "conflicting"} and not assumptions:
        issues.append(_benchmark_issue(
            case, "BENCH.ASSUMPTIONS_NOT_VISIBLE", "major", "requirements_interpretation", "requirements", "assumptions",
            "The request intentionally contains missing or conflicting information, but no visible bounded assumptions were recorded.",
            "Critical unknowns and conflicts remain explicit and traceable rather than silently invented.",
            "Record assumptions, unresolved questions, and the decision boundary that would require a follow-up.",
        ))
    if not model.get("mechanical_constraints"):
        issues.append(_benchmark_issue(
            case, "BENCH.MECHANICAL_CONTRACT_MISSING", "major", "mechanical_completeness", "mechanical", "mechanical_constraints",
            "No product-specific mechanical integration constraints are represented.",
            "Electrical and functional choices drive enclosure/frame, mounting, access, cable, thermal, field-of-view, environmental, and service constraints.",
            "Add canonical mechanical_constraints linked to selected components and requirements.",
        ))
    if not model.get("thermal_zones") and int(case.get("complexity_level") or 1) >= 3:
        issues.append(_benchmark_issue(
            case, "BENCH.THERMAL_MODEL_MISSING", "major", "mechanical_completeness", "thermal", "thermal_zones",
            "The architecture lacks a thermal ownership model for a compute/power-intensive system.",
            "Heat sources, limits, interfaces, cooling method, monitoring, and verification are explicit.",
            "Add thermal_zones and bind them to components, requirements, and verification obligations.",
        ))
    if not model.get("verification_items"):
        issues.append(_benchmark_issue(
            case, "BENCH.VERIFICATION_PLAN_MISSING", "major", "requirement_traceability", "verification", "verification_items",
            "No canonical verification obligations were generated.",
            "Every critical requirement has a verification method, acceptance criteria, responsible artifact, and evidence status.",
            "Generate verification obligations and link them to requirements, components, interfaces, software, and tests.",
        ))
    if case.get("maturity") == "production_ready" and not any(
        key in str(model).lower() for key in ("manufacturing", "end-of-line", "end of line", "assembly", "calibration")
    ):
        issues.append(_benchmark_issue(
            case, "BENCH.PRODUCTION_PLAN_MISSING", "major", "manufacturability", "manufacturing", "architecture",
            "A production-ready request has no manufacturing, calibration, programming, or end-of-line test strategy.",
            "Production architecture includes assembly, programming, calibration, test access, serialization, service, and supply-chain obligations.",
            "Add manufacturability decisions and verification activities tied to the production volume.",
        ))
    if not _text(model.get("title")) or not _text(model.get("summary")):
        issues.append(_benchmark_issue(
            case, "BENCH.CLARITY_SUMMARY_MISSING", "minor", "clarity_usability", "documentation", "architecture",
            "Architecture title or summary is missing.",
            "The output clearly states what was designed, the selected architecture, assumptions, and unresolved risks.",
            "Add a concise title and system-level summary.",
        ))
    return issues


def collect_issues(architecture_or_model: Mapping[str, Any], case: Mapping[str, Any], *, canonical: bool) -> tuple[Mapping[str, Any], list[dict[str, Any]]]:
    if canonical:
        model = architecture_or_model.get("system_model") if isinstance(architecture_or_model.get("system_model"), Mapping) else architecture_or_model
        electrical_source = architecture_or_model
    else:
        model = architecture_or_model
        electrical_source = architecture_or_model

    normalized_electrical = normalize_electronic_architecture(electrical_source)
    electronic = [normalize_electronic_issue(issue, case) for issue in validate_electronic_architecture(normalized_electrical) if isinstance(issue, Mapping)]
    multidisciplinary = validate_multidisciplinary_architecture(
        model,
        context={
            "architecture_id": case["architecture_id"],
            "system_category": case["system_category"],
            "complexity_level": case["complexity_level"],
        },
    )
    normalized_multi = []
    for item in multidisciplinary:
        value = dict(item)
        value["rule_id"] = value.get("code")
        normalized_multi.append(value)
    issues = electronic + normalized_multi + _benchmark_completeness_issues(model, case)
    deduped = []
    seen = set()
    for issue in issues:
        key = (issue.get("rule_id") or issue.get("failure_type"), issue.get("affected_component_or_interface"), issue.get("description"))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(issue)
    return model, deduped


def score_architecture(architecture_or_model: Mapping[str, Any], case: Mapping[str, Any], *, canonical: bool) -> dict[str, Any]:
    model, issues = collect_issues(architecture_or_model, case, canonical=canonical)
    categories = {name: 100.0 for name in SCORE_CATEGORIES}
    for issue in issues:
        category = issue.get("score_category") or "cross_domain_consistency"
        if category not in categories:
            category = "cross_domain_consistency"
        categories[category] = max(0.0, categories[category] - SEVERITY_PENALTY.get(issue.get("severity"), 11.0))
    category_scores = {name: round(value, 1) for name, value in categories.items()}
    total_score = round(sum(category_scores.values()) / len(category_scores), 1)
    severity_counts = Counter(issue.get("severity") for issue in issues)
    rule_counts = Counter(issue.get("rule_id") or issue.get("failure_type") for issue in issues)
    return {
        "architecture_id": case["architecture_id"],
        "system_category": case["system_category"],
        "complexity_level": case["complexity_level"],
        "score": total_score,
        "category_scores": category_scores,
        "issue_count": len(issues),
        "severity_counts": dict(severity_counts),
        "rule_counts": dict(rule_counts),
        "issues": issues,
        "passed": severity_counts.get("blocker", 0) == 0 and severity_counts.get("critical", 0) == 0 and total_score >= 72.0,
        "canonical": canonical,
        "entity_counts": {
            "requirements": len(model.get("requirements", []) or []),
            "components": len(model.get("components", []) or []),
            "interfaces": len(model.get("interfaces", []) or model.get("connections", []) or []),
            "software_elements": len(model.get("software_elements", []) or []),
            "extensions": sum(len(model.get(name, []) or []) for name in (
                "compute_nodes", "programmable_logic", "clock_domains", "reset_domains", "power_domains", "isolation_boundaries",
                "control_loops", "networks", "mechanical_constraints", "safety_functions", "redundancy_groups", "software_deployments",
                "real_time_constraints", "data_flows", "thermal_zones",
            )),
        },
    }


def canonicalize_for_benchmark(architecture: Mapping[str, Any]) -> dict[str, Any]:
    model, diagnostics = migrate_architecture_to_system_model(deepcopy(dict(architecture)))
    return {**deepcopy(dict(architecture)), "system_model": model, "system_model_diagnostics": diagnostics}
