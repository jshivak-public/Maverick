"""Standalone orchestration for Maverick's typed electrical projection.

The multidisciplinary system model is authoritative. This module validates and
repairs only its electrical projection and deliberately has no dependency on
:mod:`architecture.service`, so HTTP routes, fixtures, and artifact generators
share the same normalize/repair/validate/design-gate behavior.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, Iterable, Mapping, Optional

from .electronic_model import graph_fingerprint, normalize_electronic_architecture
from .peripheral_defaults import repair_unambiguous_peripheral_harnesses
from .electronic_repair import apply_deterministic_repairs
from .electronic_rules import rule_registry_metadata, validate_electronic_architecture
from .blocker_resolvers import (
    apply_registered_deterministic_resolvers,
    blocker_resolution_registry_metadata,
    finding_resolution_key,
    promote_unresolved_deterministic_findings,
    repair_strategy_for_finding,
)
from .validate import build_electronic_validation_report


ENGINE_VERSION = "1.0"


def _deduplicate_repairs(repairs: Iterable[Any]) -> list[Dict[str, Any]]:
    """Preserve ordered repair provenance without duplicating a repeated pass."""
    output: list[Dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for value in repairs:
        if not isinstance(value, Mapping):
            continue
        item = dict(value)
        key = (
            item.get("id"),
            item.get("rule"),
            item.get("subject_type"),
            item.get("subject_id"),
            item.get("field"),
            repr(item.get("original_value")),
            repr(item.get("repaired_value")),
        )
        if key in seen:
            continue
        seen.add(key)
        output.append(item)
    return output


def run_electronic_engine(
    architecture: Mapping[str, Any],
    *,
    additional_issues: Optional[Iterable[Any]] = None,
) -> Dict[str, Any]:
    """Normalize, deterministically repair, revalidate, and gate a graph.

    The returned envelope always contains ``architecture``, ``issues``, the
    five public issue buckets, ``status``/``design_status``, and repair
    provenance.  The architecture retains declared workflow/build-test data;
    report buckets live in the envelope so pending test declarations are not
    overwritten by their corresponding issue objects.
    """
    if not isinstance(architecture, Mapping):
        raise TypeError("architecture must be a mapping")

    source = deepcopy(dict(architecture))
    has_system_model = isinstance(source.get("system_model"), Mapping)
    if has_system_model:
        from domain.system_model import project_electrical_architecture

        source = project_electrical_architecture(source["system_model"], source)
    # Semantic normalization must precede harness completion. In particular,
    # analog/CVBS cameras are specialized before any generic serial repair can
    # invent a reverse UART conductor, and hard source exclusions are in place
    # before provider selection. The second normalization canonicalizes any
    # deterministic harness edges that were safely completed.
    normalized = normalize_electronic_architecture(source)
    normalized = normalize_electronic_architecture(
        repair_unambiguous_peripheral_harnesses(normalized)
    )
    input_fingerprint = graph_fingerprint(normalized)

    repaired = apply_deterministic_repairs(normalized)
    final_architecture = normalize_electronic_architecture(repaired)

    # Broad deterministic defaults run first for backward compatibility and
    # efficient batch closure. Any deterministic structural roots that survive
    # validation are then dispatched through the canonical per-blocker registry.
    # A root is attempted at most once in this engine invocation; after
    # revalidation, survivors are explicitly promoted to their registered
    # fallback tier instead of remaining falsely labelled deterministic.
    resolver_outcomes = {}
    for _ in range(8):
        pass_issues = validate_electronic_architecture(final_architecture)
        pending = [
            issue for issue in pass_issues
            if isinstance(issue, Mapping)
            and repair_strategy_for_finding(issue) == "deterministic"
            and finding_resolution_key(issue) not in resolver_outcomes
        ]
        if not pending:
            break
        before = graph_fingerprint(final_architecture)
        resolved, pass_outcomes = apply_registered_deterministic_resolvers(
            final_architecture, pending
        )
        resolver_outcomes.update(pass_outcomes)
        after = graph_fingerprint(resolved)
        if before == after:
            break
        final_architecture = normalize_electronic_architecture(resolved)

    final_architecture["repair_log"] = _deduplicate_repairs(
        final_architecture.get("repair_log") or []
    )
    final_architecture["electronic_engine_version"] = ENGINE_VERSION
    final_architecture["graph_fingerprint"] = graph_fingerprint(final_architecture)

    issues = validate_electronic_architecture(final_architecture)
    issues = promote_unresolved_deterministic_findings(issues, resolver_outcomes)
    if additional_issues:
        issues.extend(list(additional_issues))
    report = build_electronic_validation_report(issues)

    final_architecture["design_status"] = report["status"]
    final_architecture["validation_report"] = deepcopy(report)
    if has_system_model:
        # Deterministic electrical repairs are committed back into the same
        # system-model revision before downstream projections consume them.
        from domain.system_model import commit_system_model

        commit_system_model(
            final_architecture,
            revision=int(source["system_model"].get("revision") or 1),
        )

    result: Dict[str, Any] = {
        "architecture": final_architecture,
        "issues": report["issues"],
        "structural_blockers": report["structural_blockers"],
        "verification_items": report["verification_items"],
        "build_time_tests": report["build_time_tests"],
        "advisories": report["advisories"],
        "informational": report["informational"],
        # Explicit alias matching the product-language bucket name.
        "informational_items": report["informational"],
        "status": report["status"],
        "design_status": report["status"],
        "issue_counts": report["issue_counts"],
        "root_cause_groups": report.get("root_cause_groups", []),
        "root_cause_counts": report.get("root_cause_counts", {}),
        "repair_log": final_architecture["repair_log"],
        "input_graph_fingerprint": input_fingerprint,
        "graph_fingerprint": final_architecture["graph_fingerprint"],
        "engine_version": ENGINE_VERSION,
        "rules": rule_registry_metadata(),
        "blocker_resolvers": blocker_resolution_registry_metadata(),
        "registered_resolver_outcomes": {
            f"{rule_id}:{subject_id}": {
                "status": outcome.status,
                "changed": outcome.changed,
                "next_tier": outcome.next_tier,
                "reason": outcome.reason,
            }
            for (rule_id, subject_id), outcome in sorted(resolver_outcomes.items())
        },
        "pipeline": [
            "component_role_normalization",
            "domain_specialization",
            "interface_mode_normalization",
            "energy_source_classification",
            "deterministic_harness_repair",
            "deterministic_repair",
            "normalize_after_repair",
            "registered_structural_blocker_resolution",
            "revalidate_and_promote_unresolved_deterministic_roots",
            "validate",
            "design_gate",
        ],
    }
    return result


__all__ = ["ENGINE_VERSION", "run_electronic_engine"]
