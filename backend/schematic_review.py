"""Compact final schematic review/recovery contracts.

The circuit reviewer receives only canonical Electrical Realization semantics.
Rendered geometry is reviewed deterministically elsewhere.  This module has no
Flask/provider dependency so payload, recovery, receipt, and regression logic can
be exercised in focused tests.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from typing import Any, Iterable, Mapping, Sequence

RECOVERY_TIERS = (
    "deterministic_repair",
    "bounded_local_circuit_patch",
    "regenerate_circuit_block",
    "try_alternate_selected_part",
    "rerun_local_electrical_realization",
    "architecture_redesign",
    "user_decision",
)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return _text(value).lower().replace("-", "_").replace(" ", "_")


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _unique(values: Iterable[Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        value = _text(raw)
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _stable_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def stable_hash(value: Any) -> str:
    return hashlib.sha256(_stable_json(value).encode("utf-8")).hexdigest()


def _trace_ids(record: Mapping[str, Any]) -> list[str]:
    trace = _dict(record.get("traceability"))
    return _unique([
        *_list(record.get("evidence_ids")),
        record.get("evidence_id"),
        *_list(trace.get("evidence_ids")),
    ])


def _compact_selected_part(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: deepcopy(raw.get(key))
        for key in (
            "id", "component_id", "manufacturer", "mpn", "part_type",
            "implementation_level", "package", "symbol_id", "footprint_id",
            "datasheet_url", "datasheet_revision", "lifecycle_status",
            "availability_status", "source_confidence", "selection_reason",
            "hard_constraint_pass", "rejection_reasons", "selection_status",
        )
        if raw.get(key) not in (None, "", [], {})
    } | {"evidence_ids": _trace_ids(raw)}


def _compact_terminal(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: deepcopy(raw.get(key))
        for key in (
            "id", "part_id", "component_id", "physical_pin_number", "pad_number",
            "pin_name", "terminal", "alternate_functions", "electrical_type",
            "direction", "power_domain", "logic_domain", "absolute_max",
            "recommended_operating_range", "status", "confidence", "source",
            "required", "nc",
        )
        if raw.get(key) not in (None, "", [], {})
    } | {"evidence_ids": _trace_ids(raw)}


def _compact_endpoint(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: deepcopy(raw.get(key))
        for key in (
            "part_id", "component_id", "physical_terminal_id", "physical_pin_number",
            "pad_number", "pin_name", "logical_role", "direction",
            "physical_terminal_status", "resolved",
        )
        if raw.get(key) not in (None, "", [], {})
    } | {"evidence_ids": _trace_ids(raw)}


def _compact_net(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": _text(raw.get("id")),
        "name": _text(raw.get("name")),
        "net_class": _text(raw.get("net_class")),
        "voltage_domain": deepcopy(raw.get("voltage_domain")),
        "signal_type": _text(raw.get("signal_type")),
        "differential_pair_id": _text(raw.get("differential_pair_id")),
        "open_drain": raw.get("open_drain") is True,
        "endpoints": [_compact_endpoint(item) for item in _list(raw.get("endpoints")) if isinstance(item, Mapping)],
        "circuit_block_ids": _unique(_list(raw.get("circuit_block_ids"))),
        "architecture_intent_ids": _unique([*_list(raw.get("architecture_intent_ids")), *_list(raw.get("architecture_interface_ids"))]),
        "calculation_ids": _unique(_list(raw.get("calculation_ids"))),
        "evidence_ids": _trace_ids(raw),
        "realization_status": _text(raw.get("realization_status")),
    }


def _compact_support(raw: Mapping[str, Any]) -> dict[str, Any]:
    metadata = _dict(raw.get("metadata"))
    return {
        key: deepcopy(raw.get(key))
        for key in (
            "id", "role", "kind", "circuit_block_id", "owner_component_id",
            "selected_part_id", "value", "unit", "status", "required",
            "provisional", "reason_required", "placement_constraint",
            "semantic_net_ids", "connectivity_status",
        )
        if raw.get(key) not in (None, "", [], {})
    } | {
        "requirement_key": _text(metadata.get("requirement_key")),
        "source_authority": _text(metadata.get("source_authority") or raw.get("source_authority")),
        "evidence_ids": _trace_ids(raw),
        "calculation_ids": _unique([*_list(raw.get("calculation_ids")), *_list(metadata.get("calculation_ids"))]),
    }


def _compact_calculation(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: deepcopy(raw.get(key))
        for key in (
            "calculation_id", "rule_id", "equation", "typed_inputs", "units",
            "assumptions", "result", "limit", "margin", "status",
            "affected_parts", "affected_nets", "deterministic", "overridable",
        )
        if raw.get(key) not in (None, "", [], {})
    } | {"evidence_ids": _trace_ids(raw)}


def _compact_finding(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: deepcopy(raw.get(key))
        for key in (
            "id", "canonical_finding_id", "code", "rule_id", "severity", "classification",
            "subject_type", "subject_id", "message", "root_cause_id", "parent_finding_id",
            "dependency_root_id", "related_issue_count", "is_root_cause_representative",
            "affected_part_ids", "affected_terminal_ids", "affected_net_ids",
            "affected_circuit_block_ids", "metadata",
        )
        if raw.get(key) not in (None, "", [], {})
    } | {"evidence_ids": _trace_ids(raw)}


def _evidence_summaries(design: Mapping[str, Any]) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for raw in _list(design.get("datasheet_facts")):
        if not isinstance(raw, Mapping):
            continue
        summaries.append({
            "id": _text(raw.get("id")),
            "component_id": _text(raw.get("component_id")),
            "fact_key": _text(raw.get("fact_key")),
            "value": deepcopy(raw.get("value")),
            "unit": _text(raw.get("unit")),
            "status": _text(raw.get("status")),
            "source_authority": _text(raw.get("source_authority")),
            "evidence_ids": _trace_ids(raw),
        })
    summaries.sort(key=lambda item: (item["component_id"], item["fact_key"], item["id"]))
    return summaries


def compact_electrical_review_payload(
    electrical_design: Mapping[str, Any] | None,
    *,
    deterministic_findings: Sequence[Mapping[str, Any]] | None = None,
    permitted_repair_operations: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return the *only* state an independent circuit reviewer is allowed to see."""
    design = _dict(electrical_design)
    nets = [_compact_net(item) for item in _list(design.get("semantic_nets")) if isinstance(item, Mapping)]
    findings = [
        _compact_finding(item)
        for item in (list(deterministic_findings) if deterministic_findings is not None else _list(design.get("findings")))
        if isinstance(item, Mapping)
    ]
    parts = [_compact_selected_part(item) for item in _list(design.get("selected_parts")) if isinstance(item, Mapping)]
    terminals = [_compact_terminal(item) for item in _list(design.get("physical_terminals")) if isinstance(item, Mapping)]
    supports = [_compact_support(item) for item in _list(design.get("circuit_components")) if isinstance(item, Mapping)]
    calculations = [_compact_calculation(item) for item in _list(design.get("calculation_records")) if isinstance(item, Mapping)]
    operations = [deepcopy(dict(item)) for item in list(permitted_repair_operations or []) if isinstance(item, Mapping)]
    payload = {
        "selected_parts": sorted(parts, key=lambda item: (_text(item.get("component_id")), _text(item.get("id")))),
        "physical_pin_facts": sorted(terminals, key=lambda item: (_text(item.get("part_id")), _text(item.get("physical_pin_number")), _text(item.get("id")))),
        "semantic_nets": sorted(nets, key=lambda item: item["id"]),
        "net_classes": sorted(_unique(item.get("net_class") for item in nets if item.get("net_class"))),
        "voltage_domains": sorted(_unique(item.get("voltage_domain") for item in nets if _text(item.get("voltage_domain")))),
        "support_components": sorted(supports, key=lambda item: (_text(item.get("circuit_block_id")), _text(item.get("id")))),
        "calculation_results": sorted(calculations, key=lambda item: (_text(item.get("rule_id")), _text(item.get("calculation_id")))),
        "deterministic_findings": sorted(findings, key=lambda item: (_text(item.get("severity")), _text(item.get("code") or item.get("rule_id")), _text(item.get("subject_id")))),
        "evidence_summaries": _evidence_summaries(design),
        "permitted_repair_operations": operations,
    }
    return payload


def review_payload_diagnostics(payload: Mapping[str, Any], *, duration_ms: float = 0.0, repair_count: int = 0) -> dict[str, Any]:
    encoded = _stable_json(payload)
    evidence_ids = {
        evidence_id
        for section in ("selected_parts", "physical_pin_facts", "semantic_nets", "support_components", "calculation_results", "deterministic_findings", "evidence_summaries")
        for record in _list(payload.get(section))
        if isinstance(record, Mapping)
        for evidence_id in _list(record.get("evidence_ids"))
        if _text(evidence_id)
    }
    return {
        "prompt_size": {
            "characters": len(encoded),
            "bytes": len(encoded.encode("utf-8")),
            "estimated_tokens": int(math.ceil(len(encoded) / 4.0)),
        },
        "net_count": len(_list(payload.get("semantic_nets"))),
        "part_count": len(_list(payload.get("selected_parts"))),
        "evidence_count": max(len(evidence_ids), len(_list(payload.get("evidence_summaries")))),
        "review_duration_ms": round(float(duration_ms or 0.0), 3),
        "repair_count": max(0, int(repair_count or 0)),
    }


def final_review_release_allowed(
    electrical_design: Mapping[str, Any] | None,
    *,
    render_issues: Sequence[Mapping[str, Any]] = (),
    reviewer_status: str = "approved",
) -> bool:
    design = _dict(electrical_design)
    gates = [item for item in _list(design.get("deterministic_gates")) if isinstance(item, Mapping)]
    render_blocked = any(
        _token(item.get("severity")) in {"blocker", "error", "structural_blocker", "structural_blockers"}
        or item.get("blocking") is True
        for item in render_issues
        if isinstance(item, Mapping)
    )
    return bool(
        design.get("complete_reviewable") is True
        and gates
        and all(_token(item.get("status")) == "pass" for item in gates)
        and not render_blocked
        and _token(reviewer_status) in {"approved", "pass"}
    )


def _issue_code(issue: Mapping[str, Any]) -> str:
    return _text(issue.get("code") or issue.get("rule_id") or issue.get("issue_id")).upper()


def _issue_scope(issue: Mapping[str, Any]) -> str:
    return _token(issue.get("scope") or _dict(issue.get("metadata")).get("scope"))


def recovery_tier_for_issue(issue: Mapping[str, Any]) -> str:
    """Route implementation defects locally; architecture redesign is last resort."""
    code = _issue_code(issue)
    scope = _issue_scope(issue)
    metadata = _dict(issue.get("metadata"))
    proposed = _list(issue.get("proposed_operations")) or _list(issue.get("proposed_operation_ids"))
    if proposed or _token(issue.get("repairability")) == "deterministic":
        return "deterministic_repair"
    if code.startswith("SCHEMATIC.") or scope in {"render", "renderer", "schematic_render"}:
        return "bounded_local_circuit_patch"
    if code.startswith("SUPPORT.") or _text(issue.get("circuit_block_id")):
        return "regenerate_circuit_block"
    if code.startswith(("PART.", "ERC.OVERVOLTAGE", "ERC.INSUFFICIENT_CURRENT", "ERC.REGULATOR_DROPOUT", "ERC.MOTOR_DRIVER_CURRENT", "ERC.CONNECTOR_CURRENT_RATING")):
        return "try_alternate_selected_part"
    if code.startswith(("PHYSICAL_TERMINAL.", "SEMANTIC_NETLIST.", "ERC.")) or scope in {"electrical_realization", "circuit", "netlist"}:
        return "rerun_local_electrical_realization"
    if metadata.get("architecture_infeasible") is True or scope in {"architecture", "architecture_infeasible"} or code.startswith("ARCHITECTURE."):
        return "architecture_redesign"
    return "user_decision"


def build_recovery_plan(issues: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    order = {name: index for index, name in enumerate(RECOVERY_TIERS)}
    rows = []
    for issue in issues:
        if not isinstance(issue, Mapping):
            continue
        tier = recovery_tier_for_issue(issue)
        rows.append({
            "issue_id": _text(issue.get("issue_id") or issue.get("id")),
            "rule_id": _issue_code(issue),
            "subject_id": _text(issue.get("subject_id") or issue.get("subjectId")),
            "circuit_block_id": _text(issue.get("circuit_block_id") or _dict(issue.get("metadata")).get("circuit_block_id")),
            "recovery_tier": tier,
            "architecture_redesign_allowed": tier == "architecture_redesign",
        })
    rows.sort(key=lambda row: (order[row["recovery_tier"]], row["rule_id"], row["subject_id"]))
    active_tier = rows[0]["recovery_tier"] if rows else ""
    for row in rows:
        row["active"] = row["recovery_tier"] == active_tier
        row["deferred_until_prior_tiers_clear"] = bool(active_tier and row["recovery_tier"] != active_tier)
    return rows


def semantic_netlist_hash(electrical_design: Mapping[str, Any] | None) -> str:
    design = _dict(electrical_design)
    canonical = [_compact_net(item) for item in _list(design.get("semantic_nets")) if isinstance(item, Mapping)]
    return stable_hash(sorted(canonical, key=lambda item: item["id"]))


def build_generation_receipt(
    *,
    architecture_revision_id: Any,
    electrical_design: Mapping[str, Any] | None,
    review_status: str,
    release_status: str,
    render_hash: str = "",
) -> dict[str, Any]:
    design = _dict(electrical_design)
    selected = [item for item in _list(design.get("selected_parts")) if isinstance(item, Mapping)]
    roles = [item for item in _list(design.get("implementation_roles")) if isinstance(item, Mapping) and item.get("included_in_electrical_realization") is not False and _token(item.get("implementation_class")) != "mechanical_only"]
    selected_components = {_text(item.get("component_id")) for item in selected if _text(item.get("manufacturer")) and _text(item.get("mpn"))}
    terminals = [item for item in _list(design.get("physical_terminals")) if isinstance(item, Mapping)]
    verified_statuses = {"document_supported", "deterministically_verified", "user_verified"}
    verified_pins = sum(1 for item in terminals if _token(item.get("status")) in verified_statuses and _text(item.get("physical_pin_number") or item.get("pad_number")))
    terminal_summary = _dict(design.get("terminal_resolution_summary"))
    unresolved_pins = len(_unique([*_list(terminal_summary.get("unresolved_endpoint_ids")), *_list(terminal_summary.get("decision_endpoint_ids"))]))
    if not unresolved_pins:
        unresolved_pins = sum(1 for item in terminals if item.get("required") is True and _token(item.get("status")) not in verified_statuses)
    support_summary = _dict(design.get("support_synthesis_summary"))
    findings = [dict(item) for item in _list(design.get("findings")) if isinstance(item, Mapping)]
    blockers = [
        item for item in findings
        if (
            _token(item.get("classification") or item.get("severity")) == "blocker"
            and (item.get("is_root_cause_representative") is True or not item.get("classification"))
        )
    ]
    pending = [item for item in findings if _token(item.get("classification") or item.get("severity")) == "pending_dependency"]
    verification = [item for item in findings if _token(item.get("classification") or item.get("severity")) in {"verification", "verification_required", "warning"}]
    advisories = [item for item in findings if _token(item.get("classification") or item.get("severity")) == "advisory"]
    return {
        "architecture_revision_id": _text(architecture_revision_id or design.get("architecture_revision_id")),
        "electrical_revision_id": _text(design.get("electrical_design_revision_id")),
        "selected_part_count": len(selected_components),
        "unresolved_part_count": max(0, len(roles) - len(selected_components)),
        "verified_pin_count": verified_pins,
        "unresolved_pin_count": unresolved_pins,
        "support_obligations": {
            "required": int(support_summary.get("required_support_component_count") or 0),
            "unresolved": len(_unique([*_list(support_summary.get("unresolved_component_ids")), *_list(support_summary.get("provisional_component_ids"))])),
        },
        "calculation_summary": deepcopy(_dict(design.get("electrical_analysis_summary"))),
        "deterministic_blockers": [_compact_finding(item) for item in blockers],
        "pending_dependencies": [_compact_finding(item) for item in pending],
        "verification_items": [_compact_finding(item) for item in verification],
        "advisories": [_compact_finding(item) for item in advisories],
        "review_status": _text(review_status),
        "netlist_hash": semantic_netlist_hash(design),
        "render_hash": _text(render_hash),
        "release_status": _text(release_status),
    }


__all__ = [
    "RECOVERY_TIERS",
    "build_generation_receipt",
    "build_recovery_plan",
    "compact_electrical_review_payload",
    "final_review_release_allowed",
    "recovery_tier_for_issue",
    "review_payload_diagnostics",
    "semantic_netlist_hash",
    "stable_hash",
]
