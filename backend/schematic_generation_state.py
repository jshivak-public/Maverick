"""Progressive schematic candidate status and deterministic release semantics.

This module deliberately contains no Flask or model-provider dependencies so both
streaming routes and focused tests share one authority model:

* a working candidate may be renderable while incomplete;
* only a deterministic complete-reviewable Electrical Realization may be released;
* downstream PCB/layout consumers must use a canonical released schematic.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping, Sequence

from electrical_design.findings import electrical_finding_summary, normalize_electrical_findings
from electrical_design.readiness import build_progressive_realization_readiness

PROGRESSIVE_SCHEMATIC_STATUSES = (
    "draft_projection",
    "electrical_realization",
    "parts_resolving",
    "pins_resolving",
    "support_synthesis",
    "wiring_partial",
    "electrically_blocked",
    "reviewing",
    "complete_reviewable",
)

_VERIFIED_TERMINAL_STATUSES = {
    "document_supported",
    "deterministically_verified",
    "user_verified",
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return _text(value).lower().replace("-", "_").replace(" ", "_")


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _severity(value: Any) -> str:
    return _token(value)


def deterministic_release_ready(electrical_design: Mapping[str, Any] | None) -> bool:
    """Non-overridable canonical schematic release gate."""
    design = _dict(electrical_design)
    if not design:
        return False
    gates = [item for item in _list(design.get("deterministic_gates")) if isinstance(item, Mapping)]
    if not gates:
        # Legacy electrical revisions may still be displayed, but new canonical
        # schematic promotion requires the deterministic gate contract.
        return False
    compatibility_ready = bool(
        design.get("compatibility_review_required") is not True
        or design.get("compatibility_review_ready") is True
    )
    return bool(
        design.get("complete_reviewable") is True
        and compatibility_ready
        and (design.get("schematic_parts_ready") is True or design.get("parts_ready") is True)
        and design.get("semantic_netlist_ready") is True
        and design.get("wiring_ready") is True
        and all(_token(item.get("status")) == "pass" for item in gates)
    )


def progressive_schematic_status(
    electrical_design: Mapping[str, Any] | None,
    *,
    has_renderable_projection: bool = False,
    reviewing: bool = False,
) -> str:
    design = _dict(electrical_design)
    if not design:
        return "draft_projection" if has_renderable_projection else "electrical_realization"

    gates = [item for item in _list(design.get("deterministic_gates")) if isinstance(item, Mapping)]

    if deterministic_release_ready(design):
        return "reviewing" if reviewing else "complete_reviewable"

    # Prerequisite-resolution stages take precedence over their corresponding
    # failed release gates. A failed part-resolution gate while parts are still
    # being resolved is progress, not a misleading claim that electrical law
    # has already condemned the circuit.
    part_status = _token(design.get("part_resolution_status"))
    schematic_parts_ready = design.get("schematic_parts_ready") is True or design.get("parts_ready") is True
    progressive = _dict(design.get("realization_readiness")) or build_progressive_realization_readiness(design)
    if not schematic_parts_ready:
        # Partial realization is a first-class state. The status reflects the
        # furthest materialized authoritative subgraph while unresolved parts
        # remain visible in the readiness payload below.
        if int(_dict(design.get("semantic_netlist_summary")).get("resolved_net_count") or 0) > 0:
            return "wiring_partial"
        if int(_dict(design.get("support_synthesis_summary")).get("circuit_block_count") or 0) > 0:
            return "support_synthesis"
        if int(progressive.get("physically_hydrated_component_count") or 0) > 0:
            return "support_synthesis"
        if int(progressive.get("schematic_ready_component_count") or 0) > 0:
            return "pins_resolving"
        return "parts_resolving"

    terminal_status = _token(design.get("terminal_resolution_status"))
    if terminal_status != "terminals_resolved" or design.get("terminal_wiring_ready") is False:
        return "pins_resolving"

    support_status = _token(design.get("support_synthesis_status"))
    if design.get("support_ready") is not True or support_status != "support_resolved":
        return "support_synthesis"

    semantic_status = _token(design.get("semantic_netlist_status"))
    if design.get("semantic_netlist_ready") is not True or semantic_status != "netlist_resolved" or design.get("wiring_ready") is not True:
        return "wiring_partial"

    if any(_token(item.get("status")) == "fail" for item in gates) or _token(design.get("erc_status")) == "blocked":
        return "electrically_blocked"

    # Connectivity is available but deterministic release evidence/calculations
    # still contain verification obligations.
    if reviewing:
        return "reviewing"
    return "wiring_partial"


def _primary_part_counts(design: Mapping[str, Any]) -> tuple[int, int]:
    summary = _dict(design.get("part_resolution_summary"))
    total = int(summary.get("required_component_count") or 0)
    resolved = int(
        summary.get("schematic_ready_component_count")
        if "schematic_ready_component_count" in summary
        else summary.get("resolved_component_count")
        or 0
    )
    if total <= 0:
        roles = [
            item for item in _list(design.get("implementation_roles"))
            if isinstance(item, Mapping)
            and item.get("included_in_electrical_realization") is not False
            and _token(item.get("implementation_class")) != "mechanical_only"
        ]
        total = len(roles)
        selected = {
            _text(item.get("component_id"))
            for item in _list(design.get("selected_parts"))
            if isinstance(item, Mapping) and _text(item.get("manufacturer")) and _text(item.get("mpn"))
        }
        resolved = sum(1 for item in roles if _text(item.get("component_id")) in selected)
    return max(0, resolved), max(0, total)


def _pin_counts(design: Mapping[str, Any]) -> tuple[int, int]:
    summary = _dict(design.get("terminal_resolution_summary"))
    resolved = int(summary.get("resolved_endpoint_count") or 0)
    unresolved = len({_text(value) for value in _list(summary.get("unresolved_endpoint_ids")) if _text(value)})
    decisions = len({_text(value) for value in _list(summary.get("decision_endpoint_ids")) if _text(value)})
    total = resolved + unresolved + decisions
    if total <= 0:
        terminals = [item for item in _list(design.get("physical_terminals")) if isinstance(item, Mapping) and item.get("required") is True]
        total = len(terminals)
        resolved = sum(1 for item in terminals if _token(item.get("status")) in _VERIFIED_TERMINAL_STATUSES)
    return max(0, resolved), max(0, total)


def _support_counts(design: Mapping[str, Any]) -> tuple[int, int]:
    obligations = [item for item in _list(design.get("support_obligations")) if isinstance(item, Mapping)]
    if obligations:
        applicable = [item for item in obligations if _token(item.get("status")) != "not_applicable"]
        completed = sum(1 for item in applicable if _token(item.get("status")) in {"resolved", "verified"})
        return max(0, completed), max(0, len(applicable))

    summary = _dict(design.get("support_synthesis_summary"))
    total = int(summary.get("required_support_component_count") or 0)
    unresolved_ids = {
        _text(value) for value in [
            *_list(summary.get("unresolved_component_ids")),
            *_list(summary.get("provisional_component_ids")),
        ] if _text(value)
    }
    if total <= 0:
        supports = [item for item in _list(design.get("circuit_components")) if isinstance(item, Mapping) and item.get("required") is not False]
        total = len(supports)
        resolved = sum(1 for item in supports if _token(item.get("status")) in {"resolved", "complete", "document_supported", "deterministically_verified"} and item.get("provisional") is not True)
        return max(0, resolved), max(0, total)
    return max(0, total - len(unresolved_ids)), max(0, total)


def _finding_category_counts(design: Mapping[str, Any], extra_blockers: Sequence[Mapping[str, Any]] | None = None) -> dict[str, int]:
    combined = [
        *[item for item in _list(design.get("findings")) if isinstance(item, Mapping)],
        *[dict(item) for item in list(extra_blockers or []) if isinstance(item, Mapping)],
    ]
    normalized = normalize_electrical_findings(design, combined)
    summary = electrical_finding_summary(normalized)
    return {
        "blocking_roots": int(summary.get("blocking_root_count") or 0),
        "pending_dependencies": int(summary.get("pending_dependency_count") or 0),
        "verification_items": int(summary.get("verification_item_count") or 0),
        "advisories": int(summary.get("advisory_count") or 0),
    }


def _normalized_finding_records(
    design: Mapping[str, Any],
    extra_findings: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    combined = [
        *[item for item in _list(design.get("findings")) if isinstance(item, Mapping)],
        *[dict(item) for item in list(extra_findings or []) if isinstance(item, Mapping)],
    ]
    return normalize_electrical_findings(design, combined)


def schematic_root_blockers(
    electrical_design: Mapping[str, Any] | None,
    *,
    findings: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return user-facing causal blocker roots only.

    Pending dependencies and verification-required findings remain present in
    the revision/progress model, but they are not promoted into a UI blocker
    list simply because realization has not reached their prerequisite stage.
    """
    design = _dict(electrical_design)
    normalized = _normalized_finding_records(design, findings)
    return [
        deepcopy(dict(item))
        for item in normalized
        if _token(item.get("classification") or item.get("severity")) == "blocker"
        and item.get("is_root_cause_representative") is True
    ]


def schematic_release_blockers(
    electrical_design: Mapping[str, Any] | None,
    *,
    findings: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return causal release blockers, never every downstream pending check."""
    design = _dict(electrical_design)
    normalized = _normalized_finding_records(design, findings)
    roots = [
        deepcopy(dict(item))
        for item in normalized
        if item.get("artifact_release_blocking") is True
        and item.get("is_root_cause_representative") is True
    ]
    # Deterministic gates summarize consequences of causal roots. When explicit
    # release-blocking roots exist, listing every pending/verification gate beside
    # them turns one unresolved dependency island into many apparent failures.
    # Gate-only rows are therefore a fail-closed fallback for revisions that do
    # not yet expose causal root findings.
    gates_for_fallback = [] if roots else _list(design.get("deterministic_gates"))
    for gate in gates_for_fallback:
        if not isinstance(gate, Mapping):
            continue
        if _token(gate.get("status")) in {"pass", "not_applicable"}:
            continue
        roots.append({
            "id": f"release_gate:{_text(gate.get('gate_id') or gate.get('id'))}",
            "code": "CANONICAL_RELEASE.DETERMINISTIC_GATE",
            "subject_type": "deterministic_gate",
            "subject_id": _text(gate.get("gate_id") or gate.get("id")),
            "message": _text(gate.get("message") or gate.get("reason") or "Deterministic release gate is not satisfied."),
            "progress_blocking": False,
            "artifact_release_blocking": True,
            "verification_required": _token(gate.get("status")) == "verification_required",
            "advisory": False,
            "is_root_cause_representative": True,
        })
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for item in roots:
        unique[(_text(item.get("code")), _text(item.get("subject_id")))] = item
    return [unique[key] for key in sorted(unique)]




def schematic_verification_blockers(
    electrical_design: Mapping[str, Any] | None,
    *,
    findings: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return release-blocking roots whose proof remains UNKNOWN.

    These are not hidden merely because automatic recovery has exhausted its
    current provider/source options. They remain canonical-release blockers and
    are surfaced separately from automatically actionable blocker roots so the
    UI can distinguish "Maverick can keep repairing this" from "the design
    is still unverified and needs more evidence/user input".
    """
    release = schematic_release_blockers(electrical_design, findings=findings)
    result: list[dict[str, Any]] = []
    for item in release:
        classification = _token(item.get("classification") or item.get("severity"))
        if (
            item.get("verification_required") is True
            or classification in {"verification", "verification_required", "warning"}
            or _token(item.get("state")) in {"waiting_for_external_evidence", "verification_blocked"}
        ):
            result.append(deepcopy(dict(item)))
    return result

def _finding_counts(design: Mapping[str, Any], extra_blockers: Sequence[Mapping[str, Any]] | None = None) -> tuple[int, int]:
    counts = _finding_category_counts(design, extra_blockers)
    return counts["blocking_roots"], counts["verification_items"]


def schematic_progress_summary(
    electrical_design: Mapping[str, Any] | None,
    *,
    blockers: Sequence[Mapping[str, Any]] | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    design = _dict(electrical_design)
    primary_done, primary_total = _primary_part_counts(design)
    pins_done, pins_total = _pin_counts(design)
    support_done, support_total = _support_counts(design)
    gates = [item for item in _list(design.get("deterministic_gates")) if isinstance(item, Mapping)]
    applicable_gates = [item for item in gates if _token(item.get("status")) not in {"pending", "not_applicable"}]
    gates_done = sum(1 for item in applicable_gates if _token(item.get("status")) == "pass")
    gates_pending = sum(1 for item in gates if _token(item.get("status")) == "pending")
    finding_counts = _finding_category_counts(design, blockers)
    blocker_count = finding_counts["blocking_roots"]
    # Verification-required gate state remains useful progress information, but
    # failed/pending gates are never counted as additional blocker roots.
    verification_gate_count = sum(1 for item in gates if _token(item.get("status")) == "verification_required")
    verification_count = finding_counts["verification_items"] + verification_gate_count
    current_status = status if status in PROGRESSIVE_SCHEMATIC_STATUSES else progressive_schematic_status(design)
    progressive_readiness = _dict(design.get("realization_readiness")) or build_progressive_realization_readiness(design)
    release_blockers = schematic_release_blockers(design, findings=blockers)
    verification_blockers = schematic_verification_blockers(design, findings=blockers)
    actionable_roots = schematic_root_blockers(design, findings=blockers)
    required_component_ids = {
        _text(item.get("component_id"))
        for item in _list(progressive_readiness.get("component_readiness"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }
    bom_verified_ids = {_text(value) for value in _list(progressive_readiness.get("bom_verified_component_ids")) if _text(value)}
    physically_verified_ids = {_text(value) for value in _list(progressive_readiness.get("physically_hydrated_component_ids")) if _text(value)}
    verified_component_ids = sorted(bom_verified_ids & physically_verified_ids)
    unverified_component_ids = sorted(required_component_ids - set(verified_component_ids))
    return {
        "status": current_status,
        "primary_parts": {"completed": primary_done, "total": primary_total},
        "identity_ready_components": {
            "completed": int(progressive_readiness.get("identity_ready_component_count") or 0),
            "total": int(progressive_readiness.get("required_component_count") or primary_total),
            "component_ids": deepcopy(_list(progressive_readiness.get("identity_ready_component_ids"))),
        },
        "schematic_ready_components": {
            "completed": int(progressive_readiness.get("schematic_ready_component_count") or 0),
            "total": int(progressive_readiness.get("required_component_count") or primary_total),
            "component_ids": deepcopy(_list(progressive_readiness.get("schematic_ready_component_ids"))),
        },
        "bom_verified_components": {
            "completed": int(progressive_readiness.get("bom_verified_component_count") or 0),
            "total": int(progressive_readiness.get("required_component_count") or primary_total),
            "component_ids": deepcopy(_list(progressive_readiness.get("bom_verified_component_ids"))),
        },
        "physically_hydrated_components": {
            "completed": int(progressive_readiness.get("physically_hydrated_component_count") or 0),
            "total": int(progressive_readiness.get("required_component_count") or primary_total),
            "component_ids": deepcopy(_list(progressive_readiness.get("physically_hydrated_component_ids"))),
        },
        "pending_external_evidence_components": deepcopy(_list(progressive_readiness.get("pending_external_evidence_component_ids"))),
        "unresolved_dependency_islands": deepcopy(_list(progressive_readiness.get("unresolved_dependency_islands"))),
        "release_blockers": release_blockers,
        "release_blocker_count": len(release_blockers),
        "verification_blockers": verification_blockers,
        "verification_blocker_count": len(verification_blockers),
        "automatic_actionable_roots": actionable_roots,
        "automatic_actionable_root_count": len(actionable_roots),
        "verification_coverage": {
            "verified": len(verified_component_ids),
            "total": len(required_component_ids) or int(progressive_readiness.get("required_component_count") or primary_total),
            "component_ids": verified_component_ids,
            "unverified_component_ids": unverified_component_ids,
        },
        "canonical_release_ready": bool(progressive_readiness.get("canonical_release_ready")),
        "pins_verified": {"completed": pins_done, "total": pins_total},
        "support_circuits": {"completed": support_done, "total": support_total},
        "electrical_gates": {
            "completed": gates_done,
            "total": len(applicable_gates),
            "applicable": len(applicable_gates),
            "pending": gates_pending,
            "declared": len(gates),
        },
        "physical_netlist_authoritative": bool(
            design.get("semantic_netlist_ready") is True
            and _token(design.get("semantic_netlist_status")) == "netlist_resolved"
        ),
        "automatic_realization_stalled": False,
        # Backward-compatible `blockers` now means causal blocker roots, not
        # every downstream consequence.
        "blockers": blocker_count,
        "blocking_roots": blocker_count,
        "pending_dependencies": finding_counts["pending_dependencies"],
        "verification": verification_count,
        "verification_items": verification_count,
        "advisories": finding_counts["advisories"],
        "maverick_continuing_automatically": current_status not in {"complete_reviewable"},
    }


def _candidate_architecture_checkpoint(architecture: Mapping[str, Any] | None) -> dict[str, Any] | None:
    source = _dict(architecture)
    if not source:
        return None
    # Intermediate stream packets only need enough architecture state to resume
    # Electrical Realization.  Shipping the complete architecture graph on every
    # recovery iteration caused large browser allocations and repeated React
    # conversions even when the renderable schematic had not changed.
    checkpoint: dict[str, Any] = {}
    for key in (
        "title", "name", "project_id", "system_revision_id",
        "current_system_revision_id", "architecture_revision", "revision",
    ):
        if key in source:
            checkpoint[key] = deepcopy(source.get(key))
    electrical_design = source.get("electrical_design")
    if isinstance(electrical_design, Mapping):
        checkpoint["electrical_design"] = deepcopy(dict(electrical_design))
    return checkpoint or None


def candidate_stream_payload(
    plan: Mapping[str, Any] | None,
    electrical_design: Mapping[str, Any] | None,
    *,
    blockers: Sequence[Mapping[str, Any]] | None = None,
    status: str | None = None,
    message: str = "",
    compiled_architecture: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    plan_dict = deepcopy(_dict(plan))
    has_renderable_projection = bool(_list(plan_dict.get("parts")) or _list(plan_dict.get("nets")))
    normalized_status = status if status in PROGRESSIVE_SCHEMATIC_STATUSES else progressive_schematic_status(
        electrical_design,
        has_renderable_projection=has_renderable_projection,
    )
    return {
        "status": normalized_status,
        # A stream candidate is never the release transaction itself. Even a
        # release-ready snapshot stays a working candidate until the final
        # promotion packet passes the canonical commit checks.
        "generation_status": "partial",
        "working_candidate": True,
        "canonical": False,
        "can_commit": False,
        "schematic_plan": plan_dict if has_renderable_projection else None,
        "message": message,
        "blockers": deepcopy(list(blockers or [])),
        "root_blockers": schematic_root_blockers(electrical_design, findings=blockers),
        "release_blockers": schematic_release_blockers(electrical_design, findings=blockers),
        "verification_blockers": schematic_verification_blockers(electrical_design, findings=blockers),
        "progress": schematic_progress_summary(electrical_design, blockers=blockers, status=normalized_status),
        "compiled_architecture": _candidate_architecture_checkpoint(compiled_architecture),
    }


__all__ = [
    "PROGRESSIVE_SCHEMATIC_STATUSES",
    "candidate_stream_payload",
    "deterministic_release_ready",
    "progressive_schematic_status",
    "schematic_progress_summary",
    "schematic_release_blockers",
    "schematic_root_blockers",
    "schematic_verification_blockers",
]
