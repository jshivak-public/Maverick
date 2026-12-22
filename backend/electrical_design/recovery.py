"""Bounded convergence orchestration for Electrical Realization.

The recovery loop is intentionally provider-agnostic.  Production supplies an
``advance_once`` callback that performs one targeted realization step; endpoint
and domain tests can supply deterministic fakes without weakening release gates.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
import os
import time
from typing import Any, Callable, Mapping, Sequence

from electrical_design.findings import finding_stage, normalize_electrical_findings
from electrical_design.analysis import semantic_analysis_signature
from electrical_design.readiness import build_progressive_realization_readiness
from electrical_design.part_state import (
    normalize_attempt_counters,
    proof_state_rank,
    replacement_authorization_reason,
    replacement_identity_locked,
)
from electrical_design.proof_work_queue import (
    build_proof_work_queue,
    external_evidence_wait_eligible,
    has_untried_authoritative_source,
)
from schematic_generation_state import deterministic_release_ready, schematic_progress_summary


REALIZATION_STAGES = (
    "PART_SELECTION",
    "PART_EVIDENCE",
    "PHYSICAL_TERMINALS",
    "SUPPORT_SYNTHESIS",
    "SEMANTIC_NETLIST",
    "COMPATIBILITY_REVIEW",
    "ELECTRICAL_ANALYSIS",
    "ERC_REPAIR",
    "COMPLETE_REVIEWABLE",
)

# Canonical terminal states for automatic Electrical Realization.  These are
# intentionally distinct from the lower-case per-stage status tokens above.
COMPLETE_REVIEWABLE = "COMPLETE_REVIEWABLE"
WAITING_FOR_EXTERNAL_EVIDENCE = "WAITING_FOR_EXTERNAL_EVIDENCE"
WAITING_FOR_USER_DECISION = "WAITING_FOR_USER_DECISION"
AUTOMATIC_RECOVERY_EXHAUSTED = "AUTOMATIC_RECOVERY_EXHAUSTED"
INTERNAL_REALIZATION_ERROR = "INTERNAL_REALIZATION_ERROR"

TERMINAL_STATES = {
    COMPLETE_REVIEWABLE,
    WAITING_FOR_EXTERNAL_EVIDENCE,
    WAITING_FOR_USER_DECISION,
    AUTOMATIC_RECOVERY_EXHAUSTED,
    INTERNAL_REALIZATION_ERROR,
}

RECOVERY_BUDGET_KEYS = (
    "part_discovery_attempts",
    "evidence_retrieval_attempts",
    "terminal_resolution_attempts",
    "part_replacement_attempts",
    "support_synthesis_attempts",
    "erc_repair_attempts",
)

REALIZATION_PHASES = (
    "part_selection_evidence",
    "targeted_unresolved_retry",
    "compatibility_review",
    "physical_terminals",
    "support_synthesis",
    "semantic_netlist",
    "erc_repair",
    "schematic_compilation",
)

_DEFAULT_PHASE_WEIGHTS = {
    # Soft target shares. Evidence may borrow future target slack while small
    # downstream minimum floors remain protected.
    "part_selection_evidence": 0.52,
    "targeted_unresolved_retry": 0.18,
    "compatibility_review": 0.04,
    "physical_terminals": 0.06,
    "support_synthesis": 0.05,
    "semantic_netlist": 0.04,
    "erc_repair": 0.06,
    "schematic_compilation": 0.05,
}

_DEFAULT_PHASE_MINIMUM_RESERVE_WEIGHTS = {
    "part_selection_evidence": 0.00,
    "targeted_unresolved_retry": 0.07,
    "compatibility_review": 0.025,
    "physical_terminals": 0.045,
    "support_synthesis": 0.035,
    "semantic_netlist": 0.025,
    "erc_repair": 0.04,
    "schematic_compilation": 0.035,
}

_ACTION_PHASE = {
    "resolve_primary_parts": "part_selection_evidence",
    "resolve_evidence": "targeted_unresolved_retry",
    "mark_external_evidence_wait": "targeted_unresolved_retry",
    "review_implementation_compatibility": "compatibility_review",
    "hydrate_physical_terminals": "physical_terminals",
    "synthesize_support_circuits": "support_synthesis",
    "repair_circuit_block": "support_synthesis",
    "rebuild_local_semantic_netlist": "semantic_netlist",
    "run_local_erc": "erc_repair",
    "repair_electrical_blockers": "erc_repair",
    "compile_schematic": "schematic_compilation",
}

_ACTION_BUDGET_KEY = {
    "resolve_primary_parts": "part_discovery_attempts",
    "resolve_evidence": "evidence_retrieval_attempts",
    "hydrate_physical_terminals": "terminal_resolution_attempts",
    "synthesize_support_circuits": "support_synthesis_attempts",
    "repair_circuit_block": "support_synthesis_attempts",
    "repair_electrical_blockers": "erc_repair_attempts",
}

_DETERMINISTIC_RETRY_ACTIONS = {
    "review_implementation_compatibility",
    "hydrate_physical_terminals",
    "synthesize_support_circuits",
    "repair_circuit_block",
    "rebuild_local_semantic_netlist",
    "run_local_erc",
    "repair_electrical_blockers",
}


def default_phase_budgets(total_seconds: float) -> dict[str, float]:
    """Return bounded phase slices whose sum is the request wall-clock budget."""
    total = max(0.001, float(total_seconds))
    budgets = {
        phase: round(total * float(_DEFAULT_PHASE_WEIGHTS[phase]), 6)
        for phase in REALIZATION_PHASES
    }
    # Avoid floating point drift stealing the compilation reservation.
    allocated = sum(budgets.values())
    budgets["schematic_compilation"] = max(
        0.0,
        budgets["schematic_compilation"] + (total - allocated),
    )
    return budgets


def default_phase_minimum_reserves(total_seconds: float) -> dict[str, float]:
    """Return minimum future-phase floors used by adaptive budget borrowing."""
    total = max(0.001, float(total_seconds))
    return {
        phase: round(total * float(_DEFAULT_PHASE_MINIMUM_RESERVE_WEIGHTS[phase]), 6)
        for phase in REALIZATION_PHASES
    }


def normalize_phase_minimum_reserves(
    total_seconds: float,
    requested: Mapping[str, Any] | None = None,
) -> dict[str, float]:
    defaults = default_phase_minimum_reserves(total_seconds)
    raw = _dict(requested)
    output: dict[str, float] = {}
    for phase in REALIZATION_PHASES:
        try:
            value = float(raw.get(phase, defaults[phase]))
        except (TypeError, ValueError):
            value = defaults[phase]
        output[phase] = max(0.0, value)
    total = max(1.0, float(total_seconds))
    allocated = sum(output.values())
    if allocated > total * 0.8 and allocated > 0:
        scale = (total * 0.8) / allocated
        output = {phase: value * scale for phase, value in output.items()}
    return output


def normalize_phase_budgets(
    total_seconds: float,
    requested: Mapping[str, Any] | None = None,
) -> dict[str, float]:
    """Normalize configurable phase budgets without allowing over-allocation.

    Explicit values are authoritative relative weights/maxima, but if their sum
    exceeds the request envelope every phase is scaled proportionally. This
    keeps downstream reservations real instead of silently expanding the global
    deadline.
    """
    defaults = default_phase_budgets(total_seconds)
    raw = _dict(requested)
    configured: dict[str, float] = {}
    for phase in REALIZATION_PHASES:
        try:
            value = float(raw.get(phase, defaults[phase]))
        except (TypeError, ValueError):
            value = defaults[phase]
        configured[phase] = max(0.0, value)
    total = max(1.0, float(total_seconds))
    allocated = sum(configured.values())
    if allocated > total and allocated > 0:
        scale = total / allocated
        configured = {phase: value * scale for phase, value in configured.items()}
    return configured

_STAGE_ACTION = {
    "PART_SELECTION": "resolve_primary_parts",
    "PART_EVIDENCE": "resolve_evidence",
    "COMPATIBILITY_REVIEW": "review_implementation_compatibility",
    "PHYSICAL_TERMINALS": "hydrate_physical_terminals",
    "SUPPORT_SYNTHESIS": "synthesize_support_circuits",
    "SEMANTIC_NETLIST": "rebuild_local_semantic_netlist",
    "ELECTRICAL_ANALYSIS": "run_local_erc",
    "ERC_REPAIR": "repair_electrical_blockers",
    "COMPLETE_REVIEWABLE": "complete_reviewable",
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return _text(value).lower().replace("-", "_").replace(" ", "_")


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _stable_hash(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _canonical_extra_finding(item: Mapping[str, Any]) -> bool:
    """Return whether an externally supplied finding still carries causality.

    The schematic gate projects canonical findings/gates into a flattened
    display list that intentionally drops root/dependency metadata. Feeding
    those projections back into recovery would recreate synthetic roots. Only
    extras that retain canonical causal metadata participate in recovery.
    """
    return bool(
        _text(item.get("classification"))
        or _text(item.get("root_cause_id"))
        or _text(item.get("dependency_root_id"))
        or item.get("is_root_cause_representative") is not None
    )


def unresolved_roots(design: Mapping[str, Any], blockers: Sequence[Mapping[str, Any]] = ()) -> list[dict[str, str]]:
    """Return stable causal root identities, de-duplicated by code + subject.

    Deterministic gate state is intentionally *not* synthesized into a root.
    Gates describe stage completion; they are not themselves repair causes. This
    distinction is what lets recovery continue when a stage is incomplete even
    if the current finding ledger temporarily contains zero blocker roots.
    """
    roots: dict[tuple[str, str], dict[str, str]] = {}
    circuit_block_ids = {
        _text(item.get("id"))
        for item in _list(design.get("circuit_blocks"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    circuit_component_to_block = {
        _text(item.get("id")): _text(item.get("circuit_block_id"))
        for item in _list(design.get("circuit_components"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    candidates = [
        *[item for item in _list(design.get("findings")) if isinstance(item, Mapping)],
        *[
            item for item in blockers
            if isinstance(item, Mapping) and _canonical_extra_finding(item)
        ],
    ]
    for item in candidates:
        severity = _token(item.get("severity"))
        classification = _token(item.get("classification"))
        code = _text(item.get("code") or item.get("rule_id"))
        if not code:
            continue
        if classification:
            if classification in {"pending_dependency", "advisory"}:
                continue
            if item.get("is_root_cause_representative") is not True:
                continue
        elif severity not in {"blocker", "error", "verification", "verification_required", "warning"} and item.get("blocking") is not True:
            continue
        subject = _text(item.get("subject_id") or item.get("part_id") or item.get("circuit_block_id"))
        block_id = _text(item.get("circuit_block_id") or _dict(item.get("metadata")).get("circuit_block_id"))
        if not block_id and subject in circuit_block_ids:
            block_id = subject
        if not block_id and subject in circuit_component_to_block:
            block_id = circuit_component_to_block[subject]
        roots[(code, subject)] = {
            "code": code,
            "subject_id": subject,
            "circuit_block_id": block_id,
            "root_id": _text(item.get("root_cause_id") or item.get("id")) or f"{code}:{subject}",
        }
    return [roots[key] for key in sorted(roots)]


def root_signature(design: Mapping[str, Any], blockers: Sequence[Mapping[str, Any]] = ()) -> str:
    roots = unresolved_roots(design, blockers)
    return _stable_hash([(item["code"], item["subject_id"]) for item in roots])


def realization_state_hash(design: Mapping[str, Any], blockers: Sequence[Mapping[str, Any]] = ()) -> str:
    progress = schematic_progress_summary(design, blockers=blockers)
    stages = realization_stage_snapshot(design, blockers)
    state = {
        "part_resolution_status": _text(design.get("part_resolution_status")),
        "terminal_resolution_status": _text(design.get("terminal_resolution_status")),
        "support_synthesis_status": _text(design.get("support_synthesis_status")),
        "semantic_netlist_status": _text(design.get("semantic_netlist_status")),
        "erc_status": _text(design.get("erc_status")),
        "parts_ready": design.get("parts_ready") is True,
        "wiring_ready": design.get("wiring_ready") is True,
        "support_ready": design.get("support_ready") is True,
        "semantic_netlist_ready": design.get("semantic_netlist_ready") is True,
        "progress": {
            key: progress.get(key)
            for key in ("primary_parts", "pins_verified", "support_circuits", "electrical_gates")
        },
        "stages": [
            {
                "stage": item.get("stage"),
                "status": item.get("status"),
                "required_count": item.get("required_count"),
                "resolved_count": item.get("resolved_count"),
                "unresolved_ids": item.get("unresolved_ids"),
                "blocking_root_ids": item.get("blocking_root_ids"),
            }
            for item in stages
        ],
        "root_signature": root_signature(design, blockers),
    }
    return _stable_hash(state)


def meaningful_revision_hash(design: Mapping[str, Any]) -> str:
    """Hash only realization-bearing electrical content.

    Revision ids, timestamps, retry diagnostics, cached documents, and renderer
    metadata are deliberately excluded.  This prevents a refresh-only revision
    from masquerading as engineering progress while still recognizing real part,
    terminal, support, netlist, gate, and finding changes.
    """
    body = _dict(design)

    def compact(records: Sequence[Any], keys: Sequence[str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for record in records:
            if not isinstance(record, Mapping):
                continue
            row = {key: record.get(key) for key in keys if record.get(key) not in (None, "", [], {})}
            if row:
                rows.append(row)
        return sorted(rows, key=lambda item: json.dumps(item, sort_keys=True, default=str))

    material = {
        "parts": compact(_list(body.get("selected_parts")), (
            "id", "component_id", "manufacturer", "mpn", "product_code", "exact_part",
            "implementation_level", "selection_status", "resolution_wait_state",
            "part_resolution_state", "proof_state", "schematic_ready", "bom_verification_ready",
        )),
        "terminals": compact(_list(body.get("physical_terminals")), (
            "id", "component_id", "connector_id", "terminal", "physical_pin_number",
            "pad_number", "pin_name", "status", "allocated_to", "exclusive",
        )),
        "support": compact(_list(body.get("support_obligations")), (
            "id", "subject_id", "status", "support_type", "circuit_block_id",
        )),
        "semantic_nets": compact(_list(body.get("semantic_nets")), (
            "id", "name", "label", "net_class", "status", "endpoints",
        )),
        "gates": compact(_list(body.get("deterministic_gates")), (
            "gate_id", "status", "code", "subject_id",
        )),
        "findings": compact(_list(body.get("findings")), (
            "id", "code", "severity", "classification", "subject_id", "root_cause_id",
            "dependency_root_id", "is_root_cause_representative",
        )),
        "statuses": {
            key: body.get(key)
            for key in (
                "part_resolution_status", "terminal_resolution_status",
                "support_synthesis_status", "semantic_netlist_status", "erc_status",
                "parts_ready", "support_ready", "semantic_netlist_ready", "wiring_ready",
                "complete_reviewable",
            )
        },
    }
    return _stable_hash(material)



def deterministic_action_input_signature(
    revision: Mapping[str, Any],
    action: str,
    work_item: Mapping[str, Any] | None = None,
) -> str:
    """Hash only the upstream engineering inputs for a deterministic action.

    This is intentionally action-specific. A support-synthesis result must not
    unlock a terminal-hydration retry, and an ERC result must not unlock itself.
    Only changes in the data that the action actually consumes produce a new
    signature. This prevents terminal/support/netlist/ERC ping-pong on unchanged
    inputs while still allowing genuine upstream progress to reopen the lane.
    """
    body = _dict(revision)
    scoped = _dict(work_item)
    action_name = _text(action)
    component_scope = set(_unique_text(_list(scoped.get("component_ids"))))
    interface_scope = set(_unique_text(_list(scoped.get("interface_ids"))))

    def compact(records: Sequence[Any], keys: Sequence[str], *, component_key: str = "component_id") -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for record in records:
            if not isinstance(record, Mapping):
                continue
            if component_scope and component_key and _text(record.get(component_key)) not in component_scope:
                continue
            row = {key: deepcopy(record.get(key)) for key in keys if record.get(key) not in (None, "", [], {})}
            if row:
                rows.append(row)
        return sorted(rows, key=lambda item: json.dumps(item, sort_keys=True, default=str))

    parts = compact(_list(body.get("selected_parts")), (
        "component_id", "manufacturer", "mpn", "product_code", "exact_part",
        "implementation_level", "part_resolution_state", "proof_state",
        "schematic_ready", "evidence_revision", "datasheet_revision", "evidence_ids",
        "specifications", "interfaces", "verified_ratings", "verified_electrical_interface",
    ))
    terminals = compact(_list(body.get("physical_terminals")), (
        "id", "component_id", "connector_id", "terminal", "physical_pin_number",
        "pad_number", "pin_name", "status", "direction", "electrical_type",
        "logical_roles", "alternate_functions", "evidence_id", "exclusive",
    ))

    intents: list[dict[str, Any]] = []
    for raw in _list(body.get("interface_intents")):
        if not isinstance(raw, Mapping):
            continue
        interface_id = _text(raw.get("architecture_interface_id") or raw.get("id"))
        if interface_scope and interface_id not in interface_scope:
            continue
        source = _dict(raw.get("source"))
        target = _dict(raw.get("target"))
        endpoint_components = {_text(source.get("component_id")), _text(target.get("component_id"))} - {""}
        if component_scope and not endpoint_components.intersection(component_scope):
            continue
        row = {
            "id": interface_id,
            "protocol": raw.get("protocol"),
            "interface_type": raw.get("interface_type"),
            "source": {
                key: source.get(key) for key in (
                    "component_id", "signal_role", "logical_role", "direction",
                    "physical_terminal_id", "physical_terminal", "physical_terminal_status",
                ) if source.get(key) not in (None, "", [], {})
            },
            "target": {
                key: target.get(key) for key in (
                    "component_id", "signal_role", "logical_role", "direction",
                    "physical_terminal_id", "physical_terminal", "physical_terminal_status",
                ) if target.get(key) not in (None, "", [], {})
            },
        }
        intents.append(row)
    intents.sort(key=lambda item: json.dumps(item, sort_keys=True, default=str))

    support = compact(_list(body.get("support_obligations")), (
        "id", "subject_id", "component_ids", "architecture_interface_ids",
        "status", "support_type", "circuit_block_id", "value", "selected_value",
    ), component_key="")
    circuit_components = compact(_list(body.get("circuit_components")), (
        "id", "component_id", "circuit_block_id", "kind", "value", "status",
    ))
    semantic_nets = compact(_list(body.get("semantic_nets")), (
        "id", "name", "label", "net_class", "status", "endpoints",
    ), component_key="")
    compatibility = {
        key: deepcopy(_dict(body.get("compatibility_review_summary")).get(key))
        for key in ("status", "unresolved_issue_count", "issues", "input_signature")
        if _dict(body.get("compatibility_review_summary")).get(key) not in (None, "", [], {})
    }
    findings = compact(_list(body.get("findings")), (
        "id", "code", "severity", "classification", "subject_id",
        "root_cause_id", "dependency_root_id", "circuit_block_id",
    ), component_key="")

    material: dict[str, Any] = {
        "action": action_name,
        "component_ids": sorted(component_scope),
        "interface_ids": sorted(interface_scope),
    }
    if action_name == "hydrate_physical_terminals":
        material.update({
            "parts": parts,
            # IMPORTANT: terminal retry identity is scope-local. Global part
            # resolution arrays change whenever an unrelated component advances
            # and must not reopen terminal hydration for already-processed parts.
            # The scoped SelectedPart rows above carry the target identity, proof
            # revision, ratings/interface facts and schematic-ready state that
            # terminal hydration actually consumes.
            # Logical interface demand is input; existing physical assignment is
            # deliberately stripped so terminal hydration cannot unlock itself.
            "logical_intents": [
                {
                    **{key: value for key, value in intent.items() if key not in {"source", "target"}},
                    "source": {key: value for key, value in _dict(intent.get("source")).items() if not key.startswith("physical_")},
                    "target": {key: value for key, value in _dict(intent.get("target")).items() if not key.startswith("physical_")},
                }
                for intent in intents
            ],
        })
    elif action_name in {"synthesize_support_circuits", "repair_circuit_block"}:
        material.update({"parts": parts, "terminals": terminals, "intents": intents})
        if action_name == "repair_circuit_block":
            material["findings"] = findings
    elif action_name == "rebuild_local_semantic_netlist":
        material.update({
            "terminals": terminals,
            "intents": intents,
            "support": support,
            "circuit_components": circuit_components,
        })
    elif action_name == "review_implementation_compatibility":
        material.update({
            "parts": parts,
            "terminals": terminals,
            "support": support,
            "semantic_nets": semantic_nets,
        })
    elif action_name == "run_local_erc":
        material.update({
            "terminals": terminals,
            "support": support,
            "semantic_nets": semantic_nets,
            "compatibility": compatibility,
        })
    elif action_name == "repair_electrical_blockers":
        material.update({
            "terminals": terminals,
            "support": support,
            "semantic_nets": semantic_nets,
            "compatibility": compatibility,
            "findings": findings,
        })
    else:
        material["meaningful_revision_hash"] = meaningful_revision_hash(body)
    return _stable_hash(material)


def network_proof_input_signature(
    revision: Mapping[str, Any],
    action: str,
    work_item: Mapping[str, Any] | None = None,
) -> str:
    """Hash the source/identity state consumed by one network proof node.

    Retry exhaustion must be scoped to the *same* identity + source set.  A newly
    selected exact product, a newly discovered first-party URL, or a newly bound
    manufacturer document is fresh evidence work and receives its own bounded
    retry budget.  Failure/status fields are intentionally excluded so retrying
    the same dead URL does not manufacture a new signature.
    """
    body = _dict(revision)
    scoped = _dict(work_item)
    component_scope = set(_unique_text(_list(scoped.get("component_ids"))))
    proof_tasks = _dict(scoped.get("proof_task_by_component"))

    rows: list[dict[str, Any]] = []
    for raw in _list(body.get("selected_parts")):
        if not isinstance(raw, Mapping):
            continue
        component_id = _text(raw.get("component_id"))
        if component_scope and component_id not in component_scope:
            continue
        evidence = _dict(raw.get("evidence"))
        source_rows: list[dict[str, Any]] = []
        for source in _list(raw.get("official_source_candidates")):
            if not isinstance(source, Mapping):
                continue
            url = _text(source.get("source_url"))
            if not url:
                continue
            source_rows.append({
                key: deepcopy(source.get(key))
                for key in ("source_url", "source_type", "authority", "domain_trusted", "identity_binding", "content_hash")
                if source.get(key) not in (None, "", [], {})
            })
        source_rows.sort(key=lambda item: json.dumps(item, sort_keys=True, default=str))

        evidence_rows: list[dict[str, Any]] = []
        for record in [*_list(raw.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
            if not isinstance(record, Mapping):
                continue
            evidence_rows.append({
                key: deepcopy(record.get(key))
                for key in ("authority", "source_url", "verified_domain", "identity_binding", "content_hash", "document_hash")
                if record.get(key) not in (None, "", [], {})
            })
        evidence_rows.sort(key=lambda item: json.dumps(item, sort_keys=True, default=str))

        rows.append({
            "component_id": component_id,
            "proof_task": _text(proof_tasks.get(component_id)),
            "manufacturer": _text(raw.get("manufacturer")),
            "mpn": _text(raw.get("mpn")),
            "product_code": _text(raw.get("product_code")),
            "exact_part": _text(raw.get("exact_part")),
            "selected_exact_identity": deepcopy(_dict(raw.get("selected_exact_identity"))),
            "implementation_level": _text(raw.get("implementation_level") or raw.get("implementation_class")),
            "evidence_revision": _text(raw.get("evidence_revision")),
            "datasheet_revision": _text(raw.get("datasheet_revision")),
            "official_sources": source_rows,
            "manufacturer_evidence": evidence_rows,
        })
    rows.sort(key=lambda item: item.get("component_id") or "")
    return _stable_hash({
        "action": _text(action),
        "components": rows,
    })


def realization_progress_metrics(
    design: Mapping[str, Any],
    blockers: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Return monotonic/causal metrics used to judge a real recovery action."""
    body = _dict(design)
    findings = _normalized_findings(body, blockers)
    part_summary = _dict(body.get("part_resolution_summary"))
    selected_parts = [
        item for item in _list(body.get("selected_parts")) if isinstance(item, Mapping)
    ]
    part_proof_progress_score = 0
    part_attempted_count = 0
    for item in selected_parts:
        state = _text(item.get("part_resolution_state") or item.get("proof_state"))
        part_proof_progress_score += max(0, proof_state_rank(state))
        attempts = normalize_attempt_counters(item.get("resolution_attempts"))
        diagnostics = _dict(item.get("resolution_diagnostics"))
        if any(int(value or 0) > 0 for value in attempts.values()) or int(diagnostics.get("attempt_number") or 0) > 0:
            part_attempted_count += 1
    terminal_summary = _dict(body.get("terminal_resolution_summary"))
    support_summary = _dict(body.get("support_synthesis_summary"))
    semantic_summary = _dict(body.get("semantic_netlist_summary"))

    support_obligations = [
        item for item in _list(body.get("support_obligations")) if isinstance(item, Mapping)
    ]
    support_required = len([
        item for item in support_obligations if _token(item.get("status")) != "not_applicable"
    ])
    support_closed = sum(
        1 for item in support_obligations
        if _token(item.get("status")) in {"resolved", "verified", "not_applicable"}
    )
    if not support_obligations:
        support_required = int(support_summary.get("required_support_component_count") or 0)
        support_unresolved = len(_unique_text([
            *_list(support_summary.get("unresolved_component_ids")),
            *_list(support_summary.get("provisional_component_ids")),
            *_list(support_summary.get("semantic_netlist_pending_component_ids")),
        ]))
        support_closed = max(0, support_required - support_unresolved)

    root_findings = [
        item for item in findings
        if _token(item.get("classification") or item.get("severity")) == "blocker"
        and item.get("is_root_cause_representative") is True
    ]
    pending_findings = [
        item for item in findings
        if _token(item.get("classification") or item.get("severity")) == "pending_dependency"
    ]
    gates = [item for item in _list(body.get("deterministic_gates")) if isinstance(item, Mapping)]
    gate_pass_count = sum(1 for item in gates if _token(item.get("status")) in {"pass", "passed", "complete"})
    stages = realization_stage_snapshot(body, blockers)
    completed_stage_count = sum(1 for item in stages if item.get("status") == "complete")
    active_stage = current_realization_stage(body, blockers) if stages else {}

    return {
        "resolved_part_count": int(part_summary.get("resolved_component_count") or 0),
        "part_proof_progress_score": int(part_proof_progress_score),
        "part_attempted_count": int(part_attempted_count),
        "required_part_count": int(part_summary.get("required_component_count") or 0),
        "resolved_terminal_count": int(terminal_summary.get("resolved_endpoint_count") or 0),
        "physical_terminal_count": int(terminal_summary.get("physical_terminal_count") or len(_list(body.get("physical_terminals")))),
        "support_obligations_closed": int(support_closed),
        "support_obligations_required": int(support_required),
        "semantic_net_count": int(semantic_summary.get("resolved_net_count") or len(_list(body.get("semantic_nets")))),
        "blocking_root_count": len(root_findings),
        "pending_dependency_count": len(pending_findings),
        "electrical_gate_pass_count": int(gate_pass_count),
        "electrical_gate_count": len(gates),
        "completed_stage_count": int(completed_stage_count),
        "active_stage": _text(active_stage.get("stage")),
        "content_hash": _text(body.get("content_hash")),
        "meaningful_revision_hash": meaningful_revision_hash(body),
    }


def compare_progress_metrics(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """Describe whether an attempted operation made measurable realization progress."""
    increases = {
        key: int(after.get(key) or 0) - int(before.get(key) or 0)
        for key in (
            "resolved_part_count", "part_proof_progress_score", "part_attempted_count",
            "resolved_terminal_count", "physical_terminal_count",
            "support_obligations_closed", "semantic_net_count", "electrical_gate_pass_count",
            "completed_stage_count",
        )
    }
    decreases = {
        key: int(before.get(key) or 0) - int(after.get(key) or 0)
        for key in ("blocking_root_count", "pending_dependency_count")
    }
    meaningful_hash_changed = bool(
        _text(before.get("meaningful_revision_hash"))
        and _text(after.get("meaningful_revision_hash"))
        and before.get("meaningful_revision_hash") != after.get("meaningful_revision_hash")
    )
    stage_advanced = int(after.get("completed_stage_count") or 0) > int(before.get("completed_stage_count") or 0)
    measurable = bool(
        any(value > 0 for value in increases.values())
        or any(value > 0 for value in decreases.values())
        or stage_advanced
        or meaningful_hash_changed
    )
    return {
        "measurable_progress": measurable,
        "increases": increases,
        "decreases": decreases,
        "stage_advanced": stage_advanced,
        "meaningful_revision_hash_changed": meaningful_hash_changed,
    }


def _progress_score(design: Mapping[str, Any], blockers: Sequence[Mapping[str, Any]] = ()) -> float:
    progress = schematic_progress_summary(design, blockers=blockers)
    stages = realization_stage_snapshot(design, blockers)

    def ratio(key: str) -> float:
        row = _dict(progress.get(key))
        total = int(row.get("total") or 0)
        completed = int(row.get("completed") or 0)
        if total <= 0:
            return 1.0 if completed > 0 else 0.0
        return min(1.0, max(0.0, completed / total))

    completed_stages = sum(1 for item in stages if item.get("status") == "complete")
    active_stage = next((item for item in stages if item.get("status") != "complete"), stages[-1] if stages else {})
    active_required = int(active_stage.get("required_count") or 0)
    active_resolved = int(active_stage.get("resolved_count") or 0)
    active_ratio = (
        min(1.0, max(0.0, active_resolved / active_required))
        if active_required > 0 else 0.0
    )
    # Stage completion is the primary progress metric. Legacy progress ratios
    # remain a small tie-breaker so partial movement within a stage is visible.
    semantic_ready = 1.0 if progress.get("physical_netlist_authoritative") is True else 0.0
    erc_executed = 1.0 if _token(design.get("erc_status")) not in {"", "verification_required", "pending", "blocked"} else 0.0
    return (
        completed_stages * 10000.0
        + active_ratio * 1000.0
        + ratio("primary_parts") * 100.0
        + ratio("pins_verified") * 10.0
        + ratio("support_circuits")
        + semantic_ready * 2.0
        + erc_executed
        + ratio("electrical_gates") * 0.1
        - float(progress.get("blockers") or 0) * 0.001
    )


def user_decision_requirements(design: Mapping[str, Any], blockers: Sequence[Mapping[str, Any]] = ()) -> list[dict[str, str]]:
    requirements: list[dict[str, str]] = []
    if _token(design.get("terminal_resolution_status")) == "design_decision_required":
        for endpoint_id in _list(_dict(design.get("terminal_resolution_summary")).get("decision_endpoint_ids")):
            if _text(endpoint_id):
                requirements.append({"code": "PHYSICAL_TERMINAL.DESIGN_DECISION_REQUIRED", "subject_id": _text(endpoint_id)})
    for item in [*unresolved_roots(design, blockers)]:
        code = item["code"].upper()
        if "DESIGN_DECISION_REQUIRED" in code or code.endswith(".USER_DECISION_REQUIRED"):
            requirements.append({"code": item["code"], "subject_id": item["subject_id"]})

    # A compatibility review that already evaluated this exact concrete input
    # and remains blocked has exhausted the bounded automatic repair opportunity
    # for that state. Do not spin the same review forever. Preserve the precise
    # issue as an explicit engineering decision/replacement requirement instead.
    compatibility_summary = _dict(design.get("compatibility_review_summary"))
    if (
        design.get("compatibility_review_required") is True
        and _token(compatibility_summary.get("status")) == "blocked"
        and _list(compatibility_summary.get("issues"))
    ):
        for issue in _list(compatibility_summary.get("issues")):
            if not isinstance(issue, Mapping):
                continue
            subject_id = _text(issue.get("subject_id") or issue.get("id"))
            if subject_id:
                requirements.append({
                    "code": "COMPATIBILITY.USER_DECISION_REQUIRED",
                    "subject_id": subject_id,
                })
    unique: dict[tuple[str, str], dict[str, str]] = {}
    for item in requirements:
        unique[(item["code"], item["subject_id"])] = item
    return [unique[key] for key in sorted(unique)]


def _unique_text(values: Sequence[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        item = _text(value)
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _normalized_findings(
    design: Mapping[str, Any],
    blockers: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    combined = [
        *[dict(item) for item in _list(design.get("findings")) if isinstance(item, Mapping)],
        *[
            dict(item) for item in blockers
            if isinstance(item, Mapping) and _canonical_extra_finding(item)
        ],
    ]
    return normalize_electrical_findings(design, combined)


def _finding_root_id(item: Mapping[str, Any]) -> str:
    return _text(item.get("root_cause_id") or item.get("id")) or (
        f"{_text(item.get('code') or item.get('rule_id'))}:{_text(item.get('subject_id'))}"
    )


def _stage_finding_stats(
    stage_name: str,
    findings: Sequence[Mapping[str, Any]],
    *,
    unresolved_ids: Sequence[str] = (),
) -> tuple[list[str], int]:
    stage_to_finding_stage = {
        "PART_SELECTION": "part_resolution",
        "PART_EVIDENCE": "part_resolution",
        "PHYSICAL_TERMINALS": "physical_terminal_resolution",
        "SUPPORT_SYNTHESIS": "support_synthesis",
        "SEMANTIC_NETLIST": "semantic_netlist",
        "COMPATIBILITY_REVIEW": "compatibility_review",
        "ELECTRICAL_ANALYSIS": "erc",
        "ERC_REPAIR": "erc",
    }
    target_stage = stage_to_finding_stage.get(stage_name, "")
    unresolved = set(_unique_text(list(unresolved_ids)))
    root_ids: list[str] = []
    for item in findings:
        classification = _token(item.get("classification") or item.get("severity"))
        if classification != "blocker" or item.get("is_root_cause_representative") is not True:
            continue
        if finding_stage(item.get("code") or item.get("rule_id")) != target_stage:
            continue
        subject = _text(item.get("architecture_component_id") or item.get("subject_id"))
        if unresolved and stage_name in {"PART_SELECTION", "PART_EVIDENCE"} and subject not in unresolved:
            continue
        root_ids.append(_finding_root_id(item))
    root_ids = _unique_text(root_ids)

    pending_count = 0
    for item in findings:
        if _token(item.get("classification") or item.get("severity")) != "pending_dependency":
            continue
        dependency_root_id = _text(item.get("dependency_root_id"))
        if root_ids and dependency_root_id in root_ids:
            pending_count += 1
            continue
        if target_stage and finding_stage(item.get("code") or item.get("rule_id")) == target_stage:
            pending_count += 1
    return root_ids, pending_count


def _stage_status(
    *,
    complete: bool,
    prerequisite_complete: bool = True,
    unresolved_ids: Sequence[str] = (),
    blocking_root_ids: Sequence[str] = (),
    wait_user_ids: Sequence[str] = (),
    wait_external_ids: Sequence[str] = (),
) -> str:
    if complete:
        return "complete"
    if not prerequisite_complete:
        return "pending_dependency"
    unresolved = set(_unique_text(list(unresolved_ids)))
    if unresolved and unresolved.issubset(set(_unique_text(list(wait_user_ids)))):
        return "waiting_for_user_decision"
    if unresolved and unresolved.issubset(set(_unique_text(list(wait_external_ids)))):
        return "waiting_for_external_evidence"
    if blocking_root_ids:
        return "blocked"
    return "in_progress"


def realization_stage_snapshot(
    design: Mapping[str, Any],
    blockers: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Return the canonical ordered Electrical Realization stage ledger.

    Stage completion, not finding existence, is the recovery control plane.
    Findings annotate *why* a stage is blocked; they never substitute for the
    stage's own completion state.
    """
    body = _dict(design)
    revision_initialized = bool(
        _text(body.get("electrical_design_revision_id"))
        or _dict(body.get("part_resolution_summary"))
        or _list(body.get("implementation_roles"))
        or _list(body.get("selected_parts"))
    )
    findings = _normalized_findings(body, blockers)
    part_summary = _dict(body.get("part_resolution_summary"))
    required_part_ids = _unique_text(_list(part_summary.get("required_component_ids")))
    required_part_count = int(part_summary.get("required_component_count") or len(required_part_ids))
    unresolved_selection = _unique_text(_list(part_summary.get("unresolved_component_ids")))
    evidence_incomplete = _unique_text(_list(part_summary.get("evidence_incomplete_component_ids")))
    wait_user_ids = _unique_text(_list(part_summary.get("waiting_for_user_decision_component_ids")))
    wait_external_ids = _unique_text(_list(part_summary.get("waiting_for_external_evidence_component_ids")))
    if required_part_count and not required_part_ids:
        required_part_ids = _unique_text([
            *_list(part_summary.get("resolved_component_ids")),
            *unresolved_selection,
            *evidence_incomplete,
        ])
    if not required_part_ids:
        readiness = build_progressive_realization_readiness(body)
        required_part_ids = _unique_text(
            _text(item.get("component_id"))
            for item in _list(readiness.get("component_readiness"))
            if isinstance(item, Mapping) and _text(item.get("component_id"))
        )
        required_part_count = max(required_part_count, len(required_part_ids))
    if (
        required_part_ids
        and "unresolved_component_ids" not in part_summary
        and body.get("parts_ready") is not True
    ):
        selected_identity_ids = set()
        for part in _list(body.get("selected_parts")):
            if not isinstance(part, Mapping):
                continue
            component_id = _text(part.get("component_id"))
            if not component_id:
                continue
            state_rank = proof_state_rank(_text(part.get("part_resolution_state") or part.get("proof_state")))
            if (
                _dict(part.get("selected_exact_identity"))
                or _text(part.get("mpn"))
                or _text(part.get("exact_part"))
                or state_rank >= proof_state_rank("IDENTITY_SELECTED")
            ):
                selected_identity_ids.add(component_id)
        unresolved_selection = sorted(set(required_part_ids) - selected_identity_ids)

    selection_resolved_count = max(0, required_part_count - len(unresolved_selection))
    # An absent ElectricalDesignRevision is not a valid zero-part completed
    # selection stage. Production must deterministically bootstrap the required
    # implementation ledger before network-backed selection/evidence scheduling.
    selection_complete = bool(
        revision_initialized
        and len(unresolved_selection) == 0
        and selection_resolved_count >= required_part_count
    )
    selection_roots, selection_pending = _stage_finding_stats(
        "PART_SELECTION", findings, unresolved_ids=unresolved_selection
    )
    selection = {
        "stage": "PART_SELECTION",
        "status": _stage_status(
            complete=selection_complete,
            unresolved_ids=unresolved_selection,
            blocking_root_ids=selection_roots,
            wait_user_ids=wait_user_ids,
            wait_external_ids=wait_external_ids,
        ),
        "required_count": required_part_count,
        "resolved_count": min(required_part_count, selection_resolved_count),
        "unresolved_ids": unresolved_selection,
        "pending_dependency_count": selection_pending,
        "blocking_root_ids": selection_roots,
        "next_action": _STAGE_ACTION["PART_SELECTION"],
    }

    schematic_evidence_incomplete = _unique_text(
        _list(part_summary.get("schematic_evidence_incomplete_component_ids"))
    )
    # New revisions distinguish full BOM/procurement verification from the
    # authoritative electrical contract needed to advance schematic wiring.
    # Legacy revisions fall back to the original evidence_incomplete list.
    evidence_unresolved = _unique_text([
        *unresolved_selection,
        *(schematic_evidence_incomplete if "schematic_evidence_incomplete_component_ids" in part_summary else evidence_incomplete),
    ])
    evidence_resolved_count = int(
        part_summary.get("schematic_ready_component_count")
        if "schematic_ready_component_count" in part_summary
        else part_summary.get("resolved_component_count")
        or 0
    )
    evidence_complete = bool(
        revision_initialized
        and (body.get("schematic_parts_ready") is True or body.get("parts_ready") is True)
        and not evidence_unresolved
    )
    evidence_roots, evidence_pending = _stage_finding_stats(
        "PART_EVIDENCE", findings, unresolved_ids=evidence_unresolved
    )
    evidence = {
        "stage": "PART_EVIDENCE",
        "status": _stage_status(
            complete=evidence_complete,
            prerequisite_complete=bool(
                revision_initialized
                and (selection_resolved_count > 0 or required_part_count == 0)
            ),
            unresolved_ids=evidence_unresolved,
            blocking_root_ids=evidence_roots,
            wait_user_ids=wait_user_ids,
            wait_external_ids=wait_external_ids,
        ),
        "required_count": required_part_count,
        "resolved_count": min(required_part_count, max(0, evidence_resolved_count)),
        "unresolved_ids": evidence_unresolved,
        "pending_dependency_count": evidence_pending,
        "blocking_root_ids": evidence_roots,
        "next_action": _STAGE_ACTION["PART_EVIDENCE"],
    }

    compatibility_summary = _dict(body.get("compatibility_review_summary"))
    compatibility_required = body.get("compatibility_review_required") is True
    compatibility_ready = bool((not compatibility_required) or body.get("compatibility_review_ready") is True)
    compatibility_unresolved = _unique_text(
        _text(item.get("subject_id") or item.get("id"))
        for item in _list(compatibility_summary.get("issues"))
        if isinstance(item, Mapping)
    )
    compatibility_roots, compatibility_pending = _stage_finding_stats(
        "COMPATIBILITY_REVIEW", findings, unresolved_ids=compatibility_unresolved
    )
    compatibility = {
        "stage": "COMPATIBILITY_REVIEW",
        "status": _stage_status(
            complete=compatibility_ready,
            prerequisite_complete=bool(selection_complete or selection_resolved_count > 0),
            unresolved_ids=compatibility_unresolved,
            blocking_root_ids=compatibility_roots,
            wait_user_ids=_unique_text(_list(compatibility_summary.get("user_locked_blocker_ids"))),
        ),
        "required_count": 1 if compatibility_required else 0,
        "resolved_count": 1 if compatibility_ready and compatibility_required else 0,
        "unresolved_ids": compatibility_unresolved,
        "pending_dependency_count": compatibility_pending,
        "blocking_root_ids": compatibility_roots,
        "next_action": _STAGE_ACTION["COMPATIBILITY_REVIEW"],
    }

    terminal_summary = _dict(body.get("terminal_resolution_summary"))
    terminal_unresolved = _unique_text([
        *_list(terminal_summary.get("unresolved_endpoint_ids")),
        *_list(terminal_summary.get("decision_endpoint_ids")),
    ])
    terminal_resolved_count = int(terminal_summary.get("resolved_endpoint_count") or 0)
    terminal_required_count = terminal_resolved_count + len(terminal_unresolved)
    if terminal_required_count <= 0:
        required_terminals = [
            item for item in _list(body.get("physical_terminals"))
            if isinstance(item, Mapping) and item.get("required") is True
        ]
        terminal_required_count = len(required_terminals)
        terminal_resolved_count = sum(
            1 for item in required_terminals
            if _token(item.get("status")) in {"document_supported", "deterministically_verified", "user_verified"}
        )
        terminal_unresolved = _unique_text(
            _text(item.get("id")) for item in required_terminals
            if _token(item.get("status")) not in {"document_supported", "deterministically_verified", "user_verified"}
        )
    terminal_complete = bool(
        evidence_complete
        and _token(body.get("terminal_resolution_status")) == "terminals_resolved"
        and body.get("terminal_wiring_ready") is not False
        and terminal_resolved_count >= terminal_required_count
        and not terminal_unresolved
    )
    terminal_roots, terminal_pending = _stage_finding_stats(
        "PHYSICAL_TERMINALS", findings, unresolved_ids=terminal_unresolved
    )
    terminal = {
        "stage": "PHYSICAL_TERMINALS",
        "status": _stage_status(
            complete=terminal_complete,
            prerequisite_complete=bool(evidence_resolved_count > 0 or required_part_count == 0),
            unresolved_ids=terminal_unresolved,
            blocking_root_ids=terminal_roots,
            wait_user_ids=_unique_text(_list(terminal_summary.get("decision_endpoint_ids"))),
        ),
        "required_count": terminal_required_count,
        "resolved_count": min(terminal_required_count, max(0, terminal_resolved_count)),
        "unresolved_ids": terminal_unresolved,
        "pending_dependency_count": terminal_pending,
        "blocking_root_ids": terminal_roots,
        "next_action": _STAGE_ACTION["PHYSICAL_TERMINALS"],
    }

    support_summary = _dict(body.get("support_synthesis_summary"))
    support_obligations = [
        item for item in _list(body.get("support_obligations"))
        if isinstance(item, Mapping) and _token(item.get("status")) != "not_applicable"
    ]
    if support_obligations:
        support_required_count = len(support_obligations)
        support_resolved_count = sum(
            1 for item in support_obligations if _token(item.get("status")) in {"resolved", "verified"}
        )
        support_unresolved = _unique_text(
            _text(item.get("id") or item.get("subject_id")) for item in support_obligations
            if _token(item.get("status")) not in {"resolved", "verified"}
        )
    else:
        support_required_count = int(support_summary.get("required_support_component_count") or 0)
        support_unresolved = _unique_text([
            *_list(support_summary.get("unresolved_component_ids")),
            *_list(support_summary.get("provisional_component_ids")),
            *_list(support_summary.get("semantic_netlist_pending_component_ids")),
        ])
        support_resolved_count = max(0, support_required_count - len(support_unresolved))
    support_complete = bool(
        terminal_complete
        and body.get("support_ready") is True
        and _token(body.get("support_synthesis_status")) == "support_resolved"
        and not support_unresolved
    )
    support_roots, support_pending = _stage_finding_stats(
        "SUPPORT_SYNTHESIS", findings, unresolved_ids=support_unresolved
    )
    support = {
        "stage": "SUPPORT_SYNTHESIS",
        "status": _stage_status(
            complete=support_complete,
            prerequisite_complete=bool(terminal_resolved_count > 0 or terminal_required_count == 0),
            unresolved_ids=support_unresolved,
            blocking_root_ids=support_roots,
        ),
        "required_count": support_required_count,
        "resolved_count": min(support_required_count, max(0, support_resolved_count)),
        "unresolved_ids": support_unresolved,
        "pending_dependency_count": support_pending,
        "blocking_root_ids": support_roots,
        "next_action": _STAGE_ACTION["SUPPORT_SYNTHESIS"],
    }

    semantic_summary = _dict(body.get("semantic_netlist_summary"))
    semantic_required_count = len([
        item for item in _list(body.get("interface_intents")) if isinstance(item, Mapping)
    ])
    semantic_resolved_count = int(semantic_summary.get("resolved_net_count") or 0)
    semantic_unresolved = _unique_text([
        *_list(semantic_summary.get("pending_interface_ids")),
        *_list(semantic_summary.get("uncovered_interface_ids")),
        *_list(semantic_summary.get("unresolved_endpoint_ids")),
    ])
    semantic_complete = bool(
        support_complete
        and body.get("semantic_netlist_ready") is True
        and _token(body.get("semantic_netlist_status")) == "netlist_resolved"
        and body.get("wiring_ready") is True
    )
    if not semantic_complete and support_complete and not semantic_unresolved:
        semantic_unresolved = ["semantic_netlist"]
    if semantic_required_count <= 0:
        semantic_required_count = max(
            semantic_resolved_count + len(_unique_text(_list(semantic_summary.get("pending_interface_ids")))),
            1 if support_complete and not semantic_complete else 0,
        )
    semantic_roots, semantic_pending = _stage_finding_stats(
        "SEMANTIC_NETLIST", findings, unresolved_ids=semantic_unresolved
    )
    semantic = {
        "stage": "SEMANTIC_NETLIST",
        "status": _stage_status(
            complete=semantic_complete,
            prerequisite_complete=bool(
                support_complete
                or int(support_summary.get("obligation_count") or 0) > 0
                or int(support_summary.get("circuit_block_count") or 0) > 0
            ),
            unresolved_ids=semantic_unresolved,
            blocking_root_ids=semantic_roots,
        ),
        "required_count": semantic_required_count,
        "resolved_count": min(semantic_required_count, max(0, semantic_resolved_count)),
        "unresolved_ids": semantic_unresolved,
        "pending_dependency_count": semantic_pending,
        "blocking_root_ids": semantic_roots,
        "next_action": _STAGE_ACTION["SEMANTIC_NETLIST"],
    }

    analysis_summary = _dict(body.get("electrical_analysis_summary"))
    analysis_status = _token(analysis_summary.get("status") or body.get("erc_status"))
    analysis_executed = bool(
        semantic_complete
        and (
            (
                analysis_summary.get("deterministic") is True
                and analysis_status not in {"", "pending", "not_started"}
            )
            or (
                _list(body.get("deterministic_gates"))
                and _token(body.get("erc_status")) in {"pass", "passed", "blocked", "complete_reviewable"}
            )
        )
    )
    analysis_unresolved = [] if analysis_executed else (["electrical_analysis"] if semantic_complete else [])
    analysis_roots, analysis_pending = _stage_finding_stats(
        "ELECTRICAL_ANALYSIS", findings, unresolved_ids=analysis_unresolved
    )
    analysis = {
        "stage": "ELECTRICAL_ANALYSIS",
        "status": _stage_status(
            complete=analysis_executed,
            prerequisite_complete=semantic_complete,
            unresolved_ids=analysis_unresolved,
            blocking_root_ids=analysis_roots,
        ),
        "required_count": 1,
        "resolved_count": 1 if analysis_executed else 0,
        "unresolved_ids": analysis_unresolved,
        "pending_dependency_count": analysis_pending,
        "blocking_root_ids": analysis_roots,
        "next_action": _STAGE_ACTION["ELECTRICAL_ANALYSIS"],
    }

    blocker_roots = [
        item for item in findings
        if _token(item.get("classification") or item.get("severity")) == "blocker"
        and item.get("is_root_cause_representative") is True
    ]
    erc_root_ids = _unique_text(_finding_root_id(item) for item in blocker_roots)
    erc_unresolved = _unique_text(
        _text(item.get("subject_id") or item.get("architecture_component_id") or _finding_root_id(item))
        for item in blocker_roots
    )
    erc_pending = sum(
        1 for item in findings
        if _token(item.get("classification") or item.get("severity")) == "pending_dependency"
        and _text(item.get("dependency_root_id")) in set(erc_root_ids)
    )
    repair_complete = bool(analysis_executed and not erc_root_ids)
    erc_repair = {
        "stage": "ERC_REPAIR",
        "status": _stage_status(
            complete=repair_complete,
            prerequisite_complete=analysis_executed,
            unresolved_ids=erc_unresolved,
            blocking_root_ids=erc_root_ids,
        ),
        "required_count": len(erc_root_ids),
        "resolved_count": 0,
        "unresolved_ids": erc_unresolved,
        "pending_dependency_count": erc_pending,
        "blocking_root_ids": erc_root_ids,
        "next_action": _STAGE_ACTION["ERC_REPAIR"],
    }

    release_complete = deterministic_release_ready(body)
    release_root_ids = _unique_text([*compatibility_roots, *erc_root_ids])
    complete_stage = {
        "stage": "COMPLETE_REVIEWABLE",
        "status": "complete" if release_complete else ("pending_dependency" if not repair_complete else "in_progress"),
        "required_count": 1,
        "resolved_count": 1 if release_complete else 0,
        "unresolved_ids": [] if release_complete else ["complete_reviewable"],
        "pending_dependency_count": sum(
            1 for item in findings
            if _token(item.get("classification") or item.get("severity")) == "pending_dependency"
        ),
        "blocking_root_ids": release_root_ids,
        "next_action": _STAGE_ACTION["COMPLETE_REVIEWABLE"],
    }
    return [selection, evidence, terminal, support, semantic, compatibility, analysis, erc_repair, complete_stage]


def build_realization_action_timeout_diagnostics(
    action: str,
    work_item: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Build bounded-timeout diagnostics from scheduler-owned scope only.

    The streaming orchestrator cannot reference locals created inside
    ``_advance_electrical_realization`` because the worker may time out before
    returning them. Deriving targets from the immutable scheduler work item keeps
    timeout handling deterministic and prevents a recovery timeout from becoming
    a NameError/internal orchestration failure.
    """
    scoped = _dict(work_item)
    return {
        "action": _text(action),
        "operation_performed": True,
        "action_timeout": {
            "operation": _text(action),
            "error_type": "RealizationActionTimeout",
            "message": f"Electrical Realization action '{_text(action)}' exceeded its hard execution deadline.",
        },
        "bounded_exhaustion": True,
        "target_component_ids": deepcopy(_unique_text(_list(scoped.get("component_ids")))),
        "target_interface_ids": deepcopy(_unique_text(_list(scoped.get("interface_ids")))),
        "proof_task_by_component": deepcopy(_dict(scoped.get("proof_task_by_component"))),
        "replacement_required_component_ids": deepcopy(_unique_text(_list(scoped.get("replacement_required_component_ids")))),
        "stage": _text(scoped.get("stage")),
        "input_signature": _text(scoped.get("input_signature")),
        "target_input_signatures": deepcopy(_dict(scoped.get("target_input_signatures"))),
        "checkpoint_promoted": False,
        "discard_reason": "bounded_action_timeout",
        "internal_errors": [],
    }


def _recent_action_made_no_progress(
    recovery_context: "ElectricalRealizationRecoveryContext | None",
    action: str,
) -> bool:
    if recovery_context is None or not recovery_context.action_history:
        return False
    last = _dict(recovery_context.action_history[-1])
    return bool(
        _text(last.get("action")) == action
        and _dict(last.get("progress")).get("measurable_progress") is not True
    )


def progressive_realization_work_queue(
    revision: Mapping[str, Any],
    recovery_context: "ElectricalRealizationRecoveryContext | None" = None,
    blockers: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Return dependency-aware work without imposing a global stage barrier.

    Deterministic downstream work for already-ready components is intentionally
    scheduled before another broad unresolved-part retry. This lets a 7/10-ready
    design hydrate terminals, synthesize support, and materialize independent
    SemanticNet subgraphs while the remaining three components stay explicit
    dependency holes. The final release gate remains global and unchanged.
    """
    body = _dict(revision)
    readiness = build_progressive_realization_readiness(body)
    summary = _dict(body.get("part_resolution_summary"))
    required_ids = set(_unique_text(_list(summary.get("required_component_ids"))))
    if not required_ids:
        required_ids = {
            _text(item.get("component_id"))
            for item in _list(readiness.get("component_readiness"))
            if isinstance(item, Mapping) and _text(item.get("component_id"))
        }
    schematic_ids = set(_unique_text(_list(readiness.get("schematic_ready_component_ids"))))
    physical_ids = set(_unique_text(_list(readiness.get("physically_hydrated_component_ids"))))
    unresolved_selection = set(_unique_text(_list(summary.get("unresolved_component_ids"))))
    schematic_evidence_incomplete = set(_unique_text(
        _list(summary.get("schematic_evidence_incomplete_component_ids"))
        if "schematic_evidence_incomplete_component_ids" in summary
        else _list(summary.get("evidence_incomplete_component_ids"))
    ))
    # A newly-created ElectricalDesignRevision can know the required components
    # before its first part-resolution summary has populated unresolved IDs.
    # Never let that transient empty summary collapse a scoped work item into an
    # unbounded "resolve every part" action. Derive the missing selection/evidence
    # sets from durable SelectedPart proof state/readiness instead.
    selected_identity_ids: set[str] = set()
    for part in _list(body.get("selected_parts")):
        if not isinstance(part, Mapping):
            continue
        component_id = _text(part.get("component_id"))
        if not component_id:
            continue
        state_rank = proof_state_rank(_text(part.get("part_resolution_state") or part.get("proof_state")))
        if (
            _dict(part.get("selected_exact_identity"))
            or _text(part.get("mpn"))
            or _text(part.get("exact_part"))
            or state_rank >= proof_state_rank("IDENTITY_SELECTED")
        ):
            selected_identity_ids.add(component_id)
    if (
        required_ids
        and "unresolved_component_ids" not in summary
        and body.get("parts_ready") is not True
    ):
        unresolved_selection = set(required_ids - selected_identity_ids)
    if (
        required_ids
        and "schematic_evidence_incomplete_component_ids" not in summary
        and "evidence_incomplete_component_ids" not in summary
        and body.get("schematic_parts_ready") is not True
    ):
        schematic_evidence_incomplete = set((selected_identity_ids | schematic_ids) - schematic_ids)
    waiting_external = set(_unique_text(_list(summary.get("waiting_for_external_evidence_component_ids"))))
    waiting_user = set(_unique_text(_list(summary.get("waiting_for_user_decision_component_ids"))))
    # Defense in depth: SelectedPart terminal wait state is durable authority even
    # if a legacy/stale part_resolution_summary has not projected it yet. This
    # prevents an already parked component from being re-enqueued while another
    # unresolved component is still actionable.
    for raw_part in _list(body.get("selected_parts")):
        if not isinstance(raw_part, Mapping):
            continue
        component_id = _text(raw_part.get("component_id"))
        explicit_wait = _token(
            raw_part.get("resolution_wait_state")
            or raw_part.get("selection_wait_state")
            or raw_part.get("proof_terminal_escalation")
        )
        if (
            component_id
            and explicit_wait == "waiting_for_external_evidence"
            and external_evidence_wait_eligible(raw_part, exhausted=True)
        ):
            waiting_external.add(component_id)
        elif component_id and explicit_wait == "waiting_for_user_decision":
            waiting_user.add(component_id)
    selected_part_snapshot = {
        _text(item.get("component_id")): _dict(item)
        for item in _list(body.get("selected_parts"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }
    waiting_external = {
        component_id for component_id in waiting_external
        if external_evidence_wait_eligible(
            _dict(selected_part_snapshot.get(component_id)), exhausted=True
        )
    }
    active_selection = unresolved_selection - waiting_external - waiting_user
    # Evidence retrieval requires an identity to prove. Some early revision
    # summaries conservatively list every unresolved role as schematic-evidence
    # incomplete; do not schedule those same components into both lanes. Product
    # selection owns overlapping targets until identity is selected, while
    # evidence remains free to advance independently selected components.
    active_evidence = (schematic_evidence_incomplete - waiting_external - waiting_user) - active_selection

    # REPLACEMENT_REQUIRED is product-selection work, not evidence extraction.
    # Routing it through resolve_evidence caused ESC replacement candidates to
    # spend full action deadlines inside the wrong lane with no proof-substage
    # telemetry. Move those exact scopes back to resolve_primary_parts while
    # preserving the replacement state on the SelectedPart.
    def replacement_fact_justified(part: Mapping[str, Any]) -> bool:
        return bool(replacement_authorization_reason(part))

    replacement_required_ids: set[str] = set()
    stale_replacement_ids: set[str] = set()
    for part in _list(body.get("selected_parts")):
        if not isinstance(part, Mapping):
            continue
        component_id = _text(part.get("component_id"))
        state = _text(part.get("part_resolution_state") or part.get("proof_state"))
        if component_id and _token(state) == "replacement_required":
            if replacement_fact_justified(part):
                replacement_required_ids.add(component_id)
            else:
                stale_replacement_ids.add(component_id)
    active_replacement = replacement_required_ids & (required_ids - waiting_external - waiting_user)
    if active_replacement:
        active_evidence -= active_replacement
        active_selection |= active_replacement

    # A stale REPLACEMENT_REQUIRED label is ambiguous: if durable proof has
    # already advanced to a source/hash/binding, continue evidence work; if it is
    # still only an unverified identity, route back through product selection.
    active_stale_replacement = stale_replacement_ids & (required_ids - waiting_external - waiting_user)
    if active_stale_replacement:
        selected_by_id = {
            _text(item.get("component_id")): item
            for item in _list(body.get("selected_parts"))
            if isinstance(item, Mapping) and _text(item.get("component_id"))
        }
        for component_id in active_stale_replacement:
            part = _dict(selected_by_id.get(component_id))
            component_stub = {
                "id": component_id,
                "type": _text(part.get("part_type") or part.get("implementation_level")),
                "component_form": _text(part.get("implementation_level")),
                "implementation_level": _text(part.get("implementation_level")),
            }
            queue = [
                _dict(item) for item in build_proof_work_queue(component_stub, part, include_downstream=False)
                if isinstance(item, Mapping) and _text(item.get("phase")) == "part_resolution"
            ]
            first_task = _text(queue[0].get("task_type")) if queue else ""
            if first_task in {"", "SELECT_EXACT_PRODUCT"}:
                active_evidence.discard(component_id)
                active_selection.add(component_id)
            else:
                active_selection.discard(component_id)
                active_evidence.add(component_id)

    # A stale legacy REPLACEMENT_REQUIRED label is not enough to authorize a new
    # replacement. If that old replacement lane already ran twice without
    # progress, preserve its bounded exhaustion rather than reopening work under
    # a new label. Otherwise the component remains in its fact-derived evidence/
    # selection lane below.
    if stale_replacement_ids and recovery_context is not None:
        for component_id in list(stale_replacement_ids):
            no_progress = 0
            for raw_history in recovery_context.action_history:
                history = _dict(raw_history)
                if _text(history.get("action")) != "resolve_primary_parts":
                    continue
                if component_id not in set(_unique_text(_list(history.get("target_component_ids")))):
                    continue
                if _text(_dict(history.get("proof_task_by_component")).get(component_id)) != "SELECT_COMPATIBLE_REPLACEMENT":
                    continue
                if _dict(history.get("progress")).get("measurable_progress") is not True:
                    no_progress += 1
            if no_progress >= 2:
                active_selection.discard(component_id)
                active_evidence.discard(component_id)
                part = _dict(selected_part_snapshot.get(component_id))
                if external_evidence_wait_eligible(part, exhausted=True):
                    waiting_external.add(component_id)
                elif component_id in selected_identity_ids:
                    active_evidence.add(component_id)
                else:
                    active_selection.add(component_id)

    queue: list[dict[str, Any]] = []

    terminal_gap_ids = sorted(schematic_ids - physical_ids)
    if terminal_gap_ids and not _recent_action_made_no_progress(recovery_context, "hydrate_physical_terminals"):
        queue.append({
            "action": "hydrate_physical_terminals",
            "stage": "PHYSICAL_TERMINALS",
            "component_ids": terminal_gap_ids,
            "reason": "Schematic-ready components still need authoritative physical terminals.",
            "deterministic_first": True,
        })

    support_summary = _dict(body.get("support_synthesis_summary"))
    support_advanced = set(_unique_text(_list(support_summary.get("advanced_component_ids"))))
    support_gap = physical_ids - support_advanced
    support_verification_ids = set(_unique_text(_list(support_summary.get("verification_required_component_ids"))))
    support_user_decision_ids = set(_unique_text(_list(support_summary.get("user_decision_component_ids"))))
    support_terminal_ids = support_verification_ids | support_user_decision_ids
    support_gap_ids = sorted(support_gap)
    support_actionable_gap_ids = sorted(support_gap - support_terminal_ids)
    support_attempted = bool(
        "obligation_count" in support_summary
        or "circuit_block_count" in support_summary
        or _list(body.get("support_obligations"))
    )
    if physical_ids and (support_actionable_gap_ids or not support_attempted) and not _recent_action_made_no_progress(recovery_context, "synthesize_support_circuits"):
        queue.append({
            "action": "synthesize_support_circuits",
            "stage": "SUPPORT_SYNTHESIS",
            "component_ids": support_actionable_gap_ids or sorted(physical_ids),
            "reason": "Physically hydrated components can advance support synthesis independently.",
            "deterministic_first": True,
        })

    semantic_summary = _dict(body.get("semantic_netlist_summary"))
    resolved_interface_ids = set(_unique_text(_list(semantic_summary.get("resolved_interface_ids"))))
    # Semantic compilation is progressive, but only across subgraphs whose own
    # support obligations are closed. A provisional pull-up/termination/decoupling
    # obligation is an upstream dependency, not a reason to repeatedly compile the
    # same incomplete physical net and then synthesize the same support again.
    support_blocked_interface_ids: set[str] = set()
    support_blocked_component_ids: set[str] = set()
    for obligation in _list(body.get("support_obligations")):
        if not isinstance(obligation, Mapping):
            continue
        if _token(obligation.get("status")) not in {"pending_dependency", "unresolved", "provisional"}:
            continue
        support_blocked_interface_ids.update(_unique_text(_list(obligation.get("architecture_interface_ids"))))
        support_blocked_component_ids.update(_unique_text(_list(obligation.get("component_ids"))))

    eligible_interface_ids: set[str] = set()
    for intent in _list(body.get("interface_intents")):
        if not isinstance(intent, Mapping):
            continue
        interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
        source = _dict(intent.get("source"))
        target = _dict(intent.get("target"))
        source_id = _text(source.get("component_id"))
        target_id = _text(target.get("component_id"))
        endpoint_statuses = {
            _token(source.get("physical_terminal_status")),
            _token(target.get("physical_terminal_status")),
        }
        if (
            interface_id
            and interface_id not in support_blocked_interface_ids
            and source_id not in support_blocked_component_ids
            and target_id not in support_blocked_component_ids
            and source_id in physical_ids
            and target_id in physical_ids
            and endpoint_statuses <= {"document_supported", "deterministically_verified", "user_verified"}
        ):
            eligible_interface_ids.add(interface_id)
    semantic_gap_ids = sorted(eligible_interface_ids - resolved_interface_ids)
    if (
        semantic_gap_ids
        and support_attempted
        and not _recent_action_made_no_progress(recovery_context, "rebuild_local_semantic_netlist")
    ):
        queue.append({
            "action": "rebuild_local_semantic_netlist",
            "stage": "SEMANTIC_NETLIST",
            "interface_ids": semantic_gap_ids,
            "reason": "Independent interfaces have authoritative endpoints and can be compiled now.",
            "deterministic_first": True,
        })

    # Deterministic compatibility review runs after the currently reachable
    # terminal/support/netlist work, immediately before ERC. This preserves the
    # progressive-realization ordering while guaranteeing every new production
    # revision is compatibility-reviewed before canonical release. Re-run only
    # when concrete implementation/downstream inputs have changed.
    from electrical_design.compatibility import compatibility_input_signature
    compatibility_required = body.get("compatibility_review_required") is True
    compatibility_summary = _dict(body.get("compatibility_review_summary"))
    compatibility_signature = compatibility_input_signature(body) if required_ids else ""
    compatibility_reviewed_signature = _text(compatibility_summary.get("input_signature"))
    selected_identity_ids = {
        _text(item.get("component_id"))
        for item in _list(body.get("selected_parts"))
        if isinstance(item, Mapping)
        and _text(item.get("component_id"))
        and (_dict(item.get("selected_exact_identity")) or _text(item.get("mpn")) or _text(item.get("exact_part")))
    }
    semantic_attempted_for_compat = bool(
        resolved_interface_ids
        or _list(semantic_summary.get("pending_interface_ids"))
        or body.get("semantic_netlist_ready") is True
        or (not _list(body.get("interface_intents")) and bool(selected_identity_ids))
    )
    if (
        compatibility_required
        and selected_identity_ids
        and semantic_attempted_for_compat
        and not semantic_gap_ids
        and compatibility_signature
        and compatibility_signature != compatibility_reviewed_signature
        and not _recent_action_made_no_progress(recovery_context, "review_implementation_compatibility")
    ):
        queue.append({
            "action": "review_implementation_compatibility",
            "stage": "COMPATIBILITY_REVIEW",
            "component_ids": sorted(selected_identity_ids),
            "reason": "Concrete selected implementations and their local physical subgraph require deterministic compatibility validation before ERC/release.",
            "deterministic_first": True,
        })

    # Deterministic ERC is useful on the grounded subgraph even when unrelated
    # dependency islands are still pending. The analysis remains explicitly
    # partial/verification-required until global prerequisites close, so this
    # cannot promote a canonical schematic early. Re-run only after the semantic
    # input signature changes.
    semantic_attempted = bool(
        resolved_interface_ids
        or (body.get("semantic_netlist_ready") is True and _list(body.get("semantic_nets")))
    )
    analysis_summary = _dict(body.get("electrical_analysis_summary"))
    current_semantic_signature = semantic_analysis_signature(body) if semantic_attempted else ""
    analyzed_signature = _text(analysis_summary.get("input_semantic_signature"))
    if (
        semantic_attempted
        and not semantic_gap_ids
        and current_semantic_signature
        and current_semantic_signature != analyzed_signature
        and not _recent_action_made_no_progress(recovery_context, "run_local_erc")
    ):
        queue.append({
            "action": "run_local_erc",
            "stage": "ELECTRICAL_ANALYSIS",
            "interface_ids": sorted(resolved_interface_ids),
            "reason": "Run deterministic ERC on the currently grounded semantic subgraph before another network retry.",
            "deterministic_first": True,
            "partial_allowed": True,
        })

    # Fairness across the two expensive network lanes is based on durable per-part
    # attempt state rather than a fixed selection-before-evidence priority. A
    # selection requirement must not starve untouched evidence work, and vice
    # versa. Ties intentionally favor evidence because those parts already have
    # an exact identity and can unlock terminals/support with one successful proof
    # pass; after every evidence target has had a turn, an untouched selection
    # target naturally wins by having the lower attempt count.
    selected_part_by_component = {
        _text(item.get("component_id")): item
        for item in _list(body.get("selected_parts"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }

    def proof_task_for_component(component_id: str, *, selection_lane: bool = False) -> str:
        part = _dict(selected_part_by_component.get(component_id))
        # Replacement history is diagnostic only.  A stale prior replacement
        # attempt can never become fresh scheduling authority; every turn must
        # re-establish a causal replacement authorization from durable state.
        replacement_state = _token(part.get("part_resolution_state") or part.get("proof_state")) == "replacement_required"

        # Recompute the first proof node from current durable facts on every
        # scheduler turn. ``proof_work_queue`` is useful diagnostics/checkpoint
        # metadata, but it is not scheduling authority: a stale queue written
        # before a manufacturer document was bound must not keep sending a motor
        # back to VERIFY_MANUFACTURER instead of EXTRACT_RATINGS.
        queue_items: list[dict[str, Any]] = []
        if part:
            component_stub = {
                "id": component_id,
                "type": _text(part.get("part_type") or part.get("implementation_level")),
                "component_form": _text(part.get("implementation_level")),
                "implementation_level": _text(part.get("implementation_level")),
            }
            queue_items = [
                dict(item) for item in build_proof_work_queue(component_stub, part, include_downstream=False)
                if isinstance(item, Mapping) and _text(item.get("phase")) == "part_resolution"
            ]
        first_task = _text(queue_items[0].get("task_type")) if queue_items else ""
        if replacement_state:
            if replacement_authorization_reason(part):
                return "SELECT_COMPATIBLE_REPLACEMENT"
            # Legacy/stale replacement state without a causal authorization is
            # merely an UNKNOWN proof checkpoint. Resume the exact missing proof
            # node; never turn it back into compatible-product discovery.
            if first_task:
                return first_task
            return "SELECT_EXACT_PRODUCT" if selection_lane else "RESOLVE_EVIDENCE"
        if component_id in replacement_required_ids and replacement_fact_justified(part):
            return "SELECT_COMPATIBLE_REPLACEMENT"
        if first_task:
            return first_task
        # A stale REPLACEMENT_REQUIRED flag without authoritative incompatibility
        # is not scheduling authority. Missing ratings, a provider timeout, or a
        # generic role must return to its causal proof node instead of replacing a
        # potentially valid exact part.
        if component_id in replacement_required_ids:
            # A stale replacement flag on a still-valid selected identity is an
            # UNKNOWN evidence problem, not permission to rediscover the product.
            if part and concrete_exact_identity_record(part):
                return "RESOLVE_EVIDENCE"
            return "SELECT_EXACT_PRODUCT"
        return "SELECT_EXACT_PRODUCT" if selection_lane else "RESOLVE_EVIDENCE"

    def proof_task_signature(action_name: str, component_id: str, task_type: str) -> str:
        return network_proof_input_signature(body, action_name, {
            "component_ids": [component_id],
            "proof_task_by_component": {component_id: task_type},
        })

    def proof_task_attempt_count(action_name: str, component_id: str, task_type: str) -> int:
        """Count executions of the same identity/source-scoped proof DAG node.

        Two attempts still bound a dead provider node, but a changed exact identity,
        newly discovered official source, or newly bound evidence revision receives
        a fresh bounded budget instead of being mistaken for the same retry.
        """
        if recovery_context is None or not task_type:
            return 0
        signature = proof_task_signature(action_name, component_id, task_type)
        count = recovery_context.proof_task_execution_count(
            action_name, component_id, task_type, signature
        )
        history_count = 0
        for raw_history in recovery_context.action_history:
            history = _dict(raw_history)
            if _text(history.get("action")) != action_name:
                continue
            if component_id not in set(_unique_text(_list(history.get("target_component_ids")))):
                continue
            if _text(_dict(history.get("proof_task_by_component")).get(component_id)) != task_type:
                continue
            history_signature = _text(
                _dict(history.get("target_input_signatures")).get(component_id)
                or history.get("input_signature")
            )
            if history_signature and history_signature != signature:
                continue
            history_count += 1
        return max(count, history_count)

    def proof_task_no_progress_count(action_name: str, component_id: str, task_type: str) -> int:
        if recovery_context is None or not task_type:
            return 0
        signature = proof_task_signature(action_name, component_id, task_type)
        count = 0
        for raw_history in recovery_context.action_history:
            history = _dict(raw_history)
            if _text(history.get("action")) != action_name:
                continue
            if component_id not in set(_unique_text(_list(history.get("target_component_ids")))):
                continue
            task_map = _dict(history.get("proof_task_by_component"))
            if _text(task_map.get(component_id)) != task_type:
                continue
            history_signature = _text(
                _dict(history.get("target_input_signatures")).get(component_id)
                or history.get("input_signature")
            )
            if history_signature and history_signature != signature:
                continue
            if _dict(history.get("progress")).get("measurable_progress") is not True:
                count += 1
        return count

    # Network proof tasks are retryable, but an identical scoped DAG node that
    # twice produced no measurable progress should not consume the rest of the
    # global envelope. Move only that component into the external-wait set until
    # its upstream/source signature changes on a future request.
    stalled_selection = {
        cid for cid in active_selection
        if (
            proof_task_no_progress_count(
                "resolve_primary_parts", cid, proof_task_for_component(cid, selection_lane=True)
            ) >= 2
            or proof_task_attempt_count(
                "resolve_primary_parts", cid, proof_task_for_component(cid, selection_lane=True)
            ) >= 2
        )
    }
    stalled_evidence = {
        cid for cid in active_evidence
        if (
            proof_task_no_progress_count(
                "resolve_evidence", cid, proof_task_for_component(cid)
            ) >= 2
            or proof_task_attempt_count(
                "resolve_evidence", cid, proof_task_for_component(cid)
            ) >= 2
        )
    }
    if stalled_selection or stalled_evidence:
        all_stalled = stalled_selection | stalled_evidence

        # Repeated UNKNOWN proof work never authorizes a product change.  A stalled
        # component enters the replacement lane only when its durable state already
        # carries a causal replacement authorization (authoritative incompatibility,
        # invalid selected identity, required availability failure, or user intent).
        stalled_replaceable: set[str] = set()
        for component_id in all_stalled:
            part = _dict(selected_part_by_component.get(component_id))
            stalled_task = proof_task_for_component(
                component_id, selection_lane=component_id in stalled_selection
            )
            if (
                part.get("maverick_replaceable_identity") is True
                and not replacement_identity_locked(part)
                and replacement_authorization_reason(part)
                # Two failed replacement executions are terminal for this run; do
                # not turn replacement exhaustion into an infinite replacement loop.
                and stalled_task != "SELECT_COMPATIBLE_REPLACEMENT"
            ):
                stalled_replaceable.add(component_id)

        stalled_unknown = all_stalled - stalled_replaceable
        stalled_wait = {
            component_id for component_id in stalled_unknown
            if external_evidence_wait_eligible(
                _dict(selected_part_by_component.get(component_id)), exhausted=True
            )
        }
        # A source-set change reopens bounded evidence work immediately. Do not
        # persist a wait while an authoritative sibling source remains UNTRIED.
        stalled_retryable = stalled_unknown - stalled_wait

        active_selection -= stalled_selection
        active_evidence -= stalled_evidence

        if stalled_replaceable:
            active_selection -= stalled_replaceable
            active_evidence -= stalled_replaceable
            queue.insert(0, {
                "action": "resolve_primary_parts",
                "stage": "PART_SELECTION",
                "component_ids": sorted(stalled_replaceable),
                "proof_task_by_component": {cid: "SELECT_COMPATIBLE_REPLACEMENT" for cid in sorted(stalled_replaceable)},
                "reason": "Authoritative deterministic state proves the selected identity requires compatible replacement.",
                "deterministic_first": False,
            })

        # Keep UNKNOWN work actionable when it cannot legitimately enter external
        # wait yet (most importantly, while an authoritative source is untried).
        for component_id in stalled_retryable:
            if component_id in selected_identity_ids:
                active_evidence.add(component_id)
            else:
                active_selection.add(component_id)

        if stalled_wait:
            # Do not enqueue a second terminal-wait mutation for a component that
            # is already durably parked. This is intentionally checked against the
            # SelectedPart itself rather than only the summary so one stale
            # projection cannot produce an identical-action loop.
            stalled_wait = {
                cid for cid in stalled_wait
                if _token(
                    _dict(selected_part_by_component.get(cid)).get("resolution_wait_state")
                    or _dict(selected_part_by_component.get(cid)).get("proof_terminal_escalation")
                ) != "waiting_for_external_evidence"
            }

        if stalled_wait:
            waiting_external |= stalled_wait

            # ``waiting_external`` above used to exist only in this scheduler frame.
            # If another unresolved component remained actionable, the run could spend
            # the rest of its 600 s envelope elsewhere and terminate before the local
            # wait set was ever reflected into SelectedPart/part_resolution_summary.
            # Persist exhausted proof nodes immediately with a cheap deterministic
            # action.  That makes the wait durable across later scheduler turns and
            # across checkpoint reloads, while any future upstream/source revision can
            # explicitly reopen the part.
            stalled_ids = sorted(stalled_wait)
            queue.insert(0, {
                "action": "mark_external_evidence_wait",
                "stage": "PART_EVIDENCE",
                "component_ids": stalled_ids,
                "proof_task_by_component": {
                    cid: proof_task_for_component(cid, selection_lane=cid in stalled_selection)
                    for cid in stalled_ids
                },
                "reason": "The same scoped proof DAG node exhausted its bounded retry count without establishing a new authoritative proof fact.",
                "deterministic_first": True,
            })

    def part_attempt_count(component_id: str) -> int:
        part = _dict(selected_part_by_component.get(component_id))
        diagnostics = _dict(part.get("resolution_diagnostics"))
        try:
            diagnostic_attempt = max(0, int(diagnostics.get("attempt_number") or 0))
        except (TypeError, ValueError):
            diagnostic_attempt = 0
        attempts = _dict(part.get("resolution_attempts"))
        counted_attempts = 0
        for value in attempts.values():
            try:
                counted_attempts += max(0, int(value or 0))
            except (TypeError, ValueError):
                continue
        return max(diagnostic_attempt, counted_attempts)

    def lane_operation_count(action: str) -> int:
        if recovery_context is None:
            return 0
        return sum(
            1
            for raw_history in recovery_context.action_history
            if _text(_dict(raw_history).get("action")) == action
        )

    # Use both durable per-part history and operations already spent in this
    # recovery envelope. Looking only at the minimum per-part attempt count lets a
    # large evidence lane keep a floor of zero as it rotates through untouched
    # components, starving a smaller product-selection lane for minutes. The
    # lane-level count makes the two expensive network lanes round-robin while
    # the per-component sorter still rotates within each lane.
    selection_attempt_floor = min((part_attempt_count(item) for item in active_selection), default=None)
    evidence_attempt_floor = min((part_attempt_count(item) for item in active_evidence), default=None)
    selection_lane_score = (
        None if selection_attempt_floor is None
        else selection_attempt_floor + lane_operation_count("resolve_primary_parts")
    )
    evidence_lane_score = (
        None if evidence_attempt_floor is None
        else evidence_attempt_floor + lane_operation_count("resolve_evidence")
    )
    selection_budget_exhausted = bool(
        active_selection
        and recovery_context is not None
        and not recovery_context.action_budget_available("resolve_primary_parts")
    )
    evidence_budget_exhausted = bool(
        active_evidence
        and recovery_context is not None
        and not recovery_context.action_budget_available("resolve_evidence")
    )
    urgent_replacement_ids = {
        cid for cid in active_selection.intersection(active_replacement)
        if proof_task_for_component(cid, selection_lane=True) == "SELECT_COMPATIBLE_REPLACEMENT"
        and proof_task_attempt_count("resolve_primary_parts", cid, "SELECT_COMPATIBLE_REPLACEMENT") < 2
    }

    if urgent_replacement_ids and not selection_budget_exhausted:
        # A deterministic rejection already proved that the current candidate
        # cannot satisfy the role/constraints. Do not spend another expensive
        # manufacturer-evidence round on unrelated parts before executing the
        # causal replacement operation.
        evidence_first = False
    elif selection_budget_exhausted:
        # Keep an exhausted globally-blocking selection lane visible so the
        # termination classifier can emit the precise phase-budget stop rather
        # than hiding it behind a secondary retry lane.
        evidence_first = False
    elif evidence_budget_exhausted:
        evidence_first = True
    else:
        evidence_first = bool(active_evidence) and (
            selection_lane_score is None
            or evidence_lane_score is not None and evidence_lane_score <= selection_lane_score
        )

    # Network-backed selection/evidence retries come *after* every currently
    # reachable deterministic downstream action.  This is the progressive
    # realization invariant: already-proven component islands should hydrate
    # terminals, synthesize support, build SemanticNets, and run compatibility/ERC
    # while unrelated parts are still waiting on the web.  Fairness below still
    # decides selection vs. evidence ordering once deterministic work drains.
    if evidence_first:
        evidence_ids = sorted(active_evidence)
        queue.append({
            "action": "resolve_evidence",
            "stage": "PART_EVIDENCE",
            "component_ids": evidence_ids,
            "proof_task_by_component": {cid: proof_task_for_component(cid) for cid in evidence_ids},
            "reason": "Selected identities still lack the authoritative schematic contract; schedule the least-attempted proof lane before repeating product selection after reachable deterministic work drains.",
            "deterministic_first": False,
        })
    elif active_selection:
        selection_ids = sorted(urgent_replacement_ids or active_selection)
        queue.append({
            "action": "resolve_primary_parts",
            "stage": "PART_SELECTION",
            "component_ids": selection_ids,
            "proof_task_by_component": {cid: proof_task_for_component(cid, selection_lane=True) for cid in selection_ids},
            "replacement_required_component_ids": sorted(active_replacement),
            "reason": "Required physical product identities or compatible replacements remain unresolved; schedule the least-attempted selection lane without starving evidence work after reachable deterministic work drains.",
            "deterministic_first": False,
        })
    elif waiting_user:
        queue.append({
            "action": "waiting_for_user_decision",
            "stage": "PART_SELECTION",
            "component_ids": sorted(waiting_user),
            "reason": "Only dependency islands requiring an explicit user decision remain after reachable local work.",
            "deterministic_first": False,
        })
    elif waiting_external:
        queue.append({
            "action": "waiting_for_external_evidence",
            "stage": "PART_EVIDENCE",
            "component_ids": sorted(waiting_external),
            "reason": "Only dependency islands waiting for external evidence remain after reachable local work.",
            "deterministic_first": False,
        })

    # If a deterministic downstream lane just made no progress, keep it available
    # after unresolved evidence work instead of suppressing it forever. This
    # avoids useless immediate repeats while allowing new evidence to unlock it.
    if terminal_gap_ids and not any(item["action"] == "hydrate_physical_terminals" for item in queue):
        queue.append({"action": "hydrate_physical_terminals", "stage": "PHYSICAL_TERMINALS", "component_ids": terminal_gap_ids, "deferred_retry": True})
    if physical_ids and (support_actionable_gap_ids or not support_attempted) and not any(item["action"] == "synthesize_support_circuits" for item in queue):
        queue.append({"action": "synthesize_support_circuits", "stage": "SUPPORT_SYNTHESIS", "component_ids": support_actionable_gap_ids or sorted(physical_ids), "deferred_retry": True})
    if semantic_gap_ids and support_attempted and not any(item["action"] == "rebuild_local_semantic_netlist" for item in queue):
        queue.append({"action": "rebuild_local_semantic_netlist", "stage": "SEMANTIC_NETLIST", "interface_ids": semantic_gap_ids, "deferred_retry": True})

    # A provisional/unresolved support obligation with a terminal disposition is
    # not another synthesis attempt.  Preserve the exact verification/decision
    # work item and stop only after all independently reachable deterministic
    # lanes have drained.  This prevents SUPPORT.PROVISIONAL_VALUE from becoming
    # an identical support-synthesis loop.
    if not queue and (support_verification_ids or support_user_decision_ids):
        queue.append({
            "action": "waiting_for_user_decision",
            "stage": "SUPPORT_SYNTHESIS",
            "component_ids": sorted(support_verification_ids | support_user_decision_ids),
            "verification_required_component_ids": sorted(support_verification_ids),
            "user_decision_component_ids": sorted(support_user_decision_ids),
            "reason": (
                "Support synthesis reached an explicit terminal verification/design-decision requirement; "
                "re-running the identical synthesis operation cannot add authority."
            ),
            "deterministic_first": False,
        })

    # A blocked compatibility review with an identical input signature is a
    # stable engineering incompatibility, not another useful review attempt.
    # After all independently reachable deterministic work above has drained,
    # surface the exact compatibility subjects as a user/constrained-repair wait
    # instead of falling back into an infinite COMPATIBILITY_REVIEW loop.
    if (
        not queue
        and compatibility_required
        and _token(compatibility_summary.get("status")) == "blocked"
        and compatibility_signature
        and compatibility_signature == compatibility_reviewed_signature
        and _list(compatibility_summary.get("issues"))
    ):
        queue.append({
            "action": "waiting_for_user_decision",
            "stage": "COMPATIBILITY_REVIEW",
            "component_ids": _unique_text(
                component_id
                for issue in _list(compatibility_summary.get("issues"))
                if isinstance(issue, Mapping)
                for component_id in _list(issue.get("component_ids"))
            ),
            "issue_ids": _unique_text(
                _text(issue.get("id"))
                for issue in _list(compatibility_summary.get("issues"))
                if isinstance(issue, Mapping)
            ),
            "reason": "Bounded compatibility repair is exhausted for the unchanged concrete implementation state; explicit repair/replacement confirmation is required.",
            "deterministic_first": False,
        })

    if not queue:
        for stage in realization_stage_snapshot(body, blockers):
            if stage["status"] != "complete":
                action = _STAGE_ACTION.get(stage["stage"], "run_local_erc")
                queue.append({
                    "action": action,
                    "stage": stage["stage"],
                    "reason": "Global release convergence requires this remaining stage.",
                })
                break
    return queue


def current_realization_stage(
    design: Mapping[str, Any],
    blockers: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    stages = realization_stage_snapshot(design, blockers)
    queue = progressive_realization_work_queue(design, blockers=blockers)
    if queue:
        target = _text(queue[0].get("stage"))
        for stage in stages:
            if _text(stage.get("stage")) == target:
                enriched = deepcopy(stage)
                enriched["progressive_work"] = deepcopy(queue[0])
                return enriched
    for stage in stages:
        if stage["status"] != "complete":
            return stage
    return stages[-1]


def external_evidence_requirements(
    design: Mapping[str, Any],
    blockers: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, str]]:
    requirements: list[dict[str, str]] = []
    summary = _dict(design.get("part_resolution_summary"))
    for component_id in _list(summary.get("waiting_for_external_evidence_component_ids")):
        if _text(component_id):
            requirements.append({
                "code": "PART_RESOLUTION.WAITING_FOR_EXTERNAL_EVIDENCE",
                "subject_id": _text(component_id),
            })
    for item in unresolved_roots(design, blockers):
        if "WAITING_FOR_EXTERNAL_EVIDENCE" in item["code"].upper():
            requirements.append({"code": item["code"], "subject_id": item["subject_id"]})
    unique: dict[tuple[str, str], dict[str, str]] = {}
    for item in requirements:
        unique[(item["code"], item["subject_id"])] = item
    return [unique[key] for key in sorted(unique)]


def next_realization_work_item(
    revision: Mapping[str, Any],
    recovery_context: "ElectricalRealizationRecoveryContext | None" = None,
    blockers: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Choose the next dependency-aware work item and preserve its target scope."""
    body = _dict(revision)
    revision_initialized = bool(
        _text(body.get("electrical_design_revision_id"))
        or _dict(body.get("part_resolution_summary"))
        or _list(body.get("implementation_roles"))
        or _list(body.get("selected_parts"))
    )
    if not revision_initialized:
        return {
            "action": "initialize_electrical_revision",
            "stage": "PART_SELECTION",
            "reason": "Create the deterministic ElectricalDesignRevision and required-part ledger before scheduling network-backed part work.",
            "scope_required": False,
        }

    if recovery_context is not None and not recovery_context.operation_budget_available():
        return {
            "action": "recovery_budget_exhausted",
            "stage": _text(current_realization_stage(revision, blockers).get("stage")),
            "reason": "The global Electrical Realization operation or wall-clock budget is exhausted.",
        }

    queue = progressive_realization_work_queue(revision, recovery_context, blockers)
    invalid_network_scope_seen = False
    deterministic_stalls: list[dict[str, Any]] = []
    exhausted_actions: list[dict[str, Any]] = []

    def prepare_item(raw: Mapping[str, Any]) -> dict[str, Any] | None:
        nonlocal invalid_network_scope_seen
        item = deepcopy(dict(raw))
        action = _text(item.get("action"))
        if action == "complete_reviewable" and not deterministic_release_ready(revision):
            action = "run_local_erc"
            item["action"] = action
        if action in {"waiting_for_user_decision", "waiting_for_external_evidence"}:
            return item

        # First apply hard operation/provider ceilings only. Wall-clock phase
        # eligibility is evaluated after all otherwise-reachable candidates are
        # known, so adaptive borrowing can preserve reserves only for phases that
        # can actually execute in the current state.
        if recovery_context is not None and not recovery_context.operation_budget_available(action):
            exhausted_actions.append({
                "action": action,
                "phase": recovery_context.phase_for_action(action),
                "budget_key": recovery_context.action_budget_key(action),
                "reason": "operation_budget_exhausted",
            })
            return None

        component_ids = _unique_text(_list(item.get("component_ids")))
        if action in {"resolve_primary_parts", "resolve_evidence"} and not component_ids:
            invalid_network_scope_seen = True
            return None

        if component_ids:
            selected_by_id = {
                _text(part.get("component_id")): part
                for part in _list(body.get("selected_parts"))
                if isinstance(part, Mapping) and _text(part.get("component_id"))
            }

            def attempt_score(component_id: str) -> tuple[int, int, str]:
                part = _dict(selected_by_id.get(component_id))
                diagnostics = _dict(part.get("resolution_diagnostics"))
                try:
                    diagnostic_attempt = max(0, int(diagnostics.get("attempt_number") or 0))
                except (TypeError, ValueError):
                    diagnostic_attempt = 0
                attempts = _dict(part.get("resolution_attempts"))
                counted_attempts = 0
                for value in attempts.values():
                    try:
                        counted_attempts += max(0, int(value or 0))
                    except (TypeError, ValueError):
                        continue
                recovery_penalty = 0
                if recovery_context is not None:
                    for raw_history in recovery_context.action_history:
                        history = _dict(raw_history)
                        if _text(history.get("action")) != action:
                            continue
                        if component_id not in set(_unique_text(_list(history.get("target_component_ids")))):
                            continue
                        if _dict(history.get("progress")).get("measurable_progress") is not True:
                            recovery_penalty += 1
                return (max(diagnostic_attempt, counted_attempts) + recovery_penalty, recovery_penalty, component_id)

            component_ids.sort(key=attempt_score)
            if action in _DETERMINISTIC_RETRY_ACTIONS and recovery_context is not None:
                fresh_component_ids: list[str] = []
                target_input_signatures: dict[str, str] = {}
                for component_id in component_ids:
                    singleton_item = deepcopy(item)
                    singleton_item["component_ids"] = [component_id]
                    singleton_item.pop("remaining_component_ids", None)
                    singleton_signature = deterministic_action_input_signature(revision, action, singleton_item)
                    target_input_signatures[component_id] = singleton_signature
                    if recovery_context.component_input_signature_made_no_progress(
                        action, component_id, singleton_signature
                    ):
                        deterministic_stalls.append({
                            "action": action,
                            "stage": _text(item.get("stage")),
                            "component_ids": [component_id],
                            "interface_ids": [],
                            "input_signature": singleton_signature,
                            "reason": "component_input_already_stalled",
                        })
                        continue
                    fresh_component_ids.append(component_id)
                component_ids = fresh_component_ids
                item["target_input_signatures"] = {
                    cid: target_input_signatures[cid] for cid in component_ids if cid in target_input_signatures
                }
                if not component_ids:
                    return None
            if action in {"resolve_primary_parts", "resolve_evidence"}:
                batch_size = max(1, min(8, int(os.getenv("SCHEMATIC_PART_RESOLUTION_BATCH_SIZE", "1"))))
                item["component_ids"] = component_ids[:batch_size]
                item["remaining_component_ids"] = component_ids[batch_size:]
            elif action == "hydrate_physical_terminals":
                batch_size = max(1, min(8, int(os.getenv("SCHEMATIC_TERMINAL_HYDRATION_BATCH_SIZE", "8"))))
                item["component_ids"] = component_ids[:batch_size]
                item["remaining_component_ids"] = component_ids[batch_size:]
            elif action == "synthesize_support_circuits":
                batch_size = max(1, min(16, int(os.getenv("SCHEMATIC_SUPPORT_SYNTHESIS_BATCH_SIZE", "8"))))
                item["component_ids"] = component_ids[:batch_size]
                item["remaining_component_ids"] = component_ids[batch_size:]

            if isinstance(item.get("proof_task_by_component"), Mapping):
                scoped_ids = set(_unique_text(_list(item.get("component_ids"))))
                item["proof_task_by_component"] = {
                    cid: task for cid, task in _dict(item.get("proof_task_by_component")).items()
                    if cid in scoped_ids and _text(task)
                }

            if action in {"resolve_primary_parts", "resolve_evidence"}:
                target_network_signatures: dict[str, str] = {}
                scoped_task_map = _dict(item.get("proof_task_by_component"))
                for component_id in _unique_text(_list(item.get("component_ids"))):
                    singleton = deepcopy(item)
                    singleton["component_ids"] = [component_id]
                    singleton["proof_task_by_component"] = {
                        component_id: _text(scoped_task_map.get(component_id))
                    }
                    singleton.pop("remaining_component_ids", None)
                    target_network_signatures[component_id] = network_proof_input_signature(
                        revision, action, singleton
                    )
                item["target_input_signatures"] = target_network_signatures
                item["input_signature"] = _stable_hash({
                    "action": action,
                    "target_input_signatures": target_network_signatures,
                })

        interface_ids = _unique_text(_list(item.get("interface_ids")))
        if interface_ids and action == "rebuild_local_semantic_netlist":
            batch_size = max(1, min(32, int(os.getenv("SCHEMATIC_SEMANTIC_NET_BATCH_SIZE", "16"))))
            item["interface_ids"] = interface_ids[:batch_size]
            item["remaining_interface_ids"] = interface_ids[batch_size:]

        if action in _DETERMINISTIC_RETRY_ACTIONS:
            if isinstance(item.get("target_input_signatures"), Mapping):
                scoped_ids = set(_unique_text(_list(item.get("component_ids"))))
                item["target_input_signatures"] = {
                    cid: sig for cid, sig in _dict(item.get("target_input_signatures")).items()
                    if cid in scoped_ids and _text(sig)
                }
            input_signature = deterministic_action_input_signature(revision, action, item)
            item["input_signature"] = input_signature
            if recovery_context is not None and recovery_context.input_signature_already_attempted(
                action,
                input_signature=input_signature,
                component_ids=_list(item.get("component_ids")),
                interface_ids=_list(item.get("interface_ids")),
            ):
                deterministic_stalls.append({
                    "action": action,
                    "stage": _text(item.get("stage")),
                    "component_ids": deepcopy(_list(item.get("component_ids"))),
                    "interface_ids": deepcopy(_list(item.get("interface_ids"))),
                    "input_signature": input_signature,
                })
                return None
        return item

    prepared_items: list[dict[str, Any]] = []
    for raw in queue:
        prepared = prepare_item(raw)
        if prepared is not None:
            prepared_items.append(prepared)

    if recovery_context is not None:
        reachable_phases = {
            recovery_context.phase_for_action(_text(item.get("action")))
            for item in prepared_items
            if recovery_context.phase_for_action(_text(item.get("action")))
        }
        recovery_context.set_reachable_phases(sorted(reachable_phases))

    # Queue order remains the authority: deterministic downstream work that is
    # reachable is considered before another provider retry. Only after the
    # currently reachable set is known do phase reservations participate.
    for prepared in prepared_items:
        action = _text(prepared.get("action"))
        if recovery_context is None or recovery_context.action_budget_available(action):
            return prepared
        exhausted_actions.append({
            "action": action,
            "phase": recovery_context.phase_for_action(action),
            "budget_key": recovery_context.action_budget_key(action),
            "reason": "phase_budget_exhausted",
        })

    if invalid_network_scope_seen:
        return {
            "action": "invalid_network_scope",
            "stage": "PART_SELECTION",
            "reason": "A network-backed realization work item was produced without any component target IDs.",
            "scope_required": True,
        }

    if exhausted_actions:
        if recovery_context is not None:
            for row in exhausted_actions:
                marker = {
                    "phase": row.get("phase"),
                    "action": row.get("action"),
                    "reason": _text(row.get("reason")) or "phase_or_operation_budget_exhausted",
                    "budget_key": row.get("budget_key"),
                }
                if marker not in recovery_context.phase_budget_exhaustions:
                    recovery_context.phase_budget_exhaustions.append(marker)
        return {
            "action": "phase_budget_exhausted",
            "stage": _text(current_realization_stage(revision, blockers).get("stage")),
            "reason": "No currently reachable realization action has remaining phase/operation budget.",
            "exhausted_actions": exhausted_actions,
        }

    if deterministic_stalls:
        return {
            "action": "deterministic_input_stalled",
            "stage": _text(deterministic_stalls[0].get("stage")),
            "reason": "The remaining deterministic work already produced no progress for the same target scope and unchanged engineering input signature.",
            "stalled_actions": deterministic_stalls,
        }

    stage = current_realization_stage(revision, blockers)
    if stage["status"] in {"waiting_for_user_decision", "waiting_for_external_evidence"}:
        return {"action": stage["status"], "stage": _text(stage.get("stage")), "reason": _text(stage.get("message"))}
    action = _STAGE_ACTION.get(stage["stage"], "run_local_erc")
    if action == "complete_reviewable" and not deterministic_release_ready(revision):
        action = "run_local_erc"
    fallback = {"action": action, "stage": _text(stage.get("stage")), "reason": _text(stage.get("message"))}
    if action in {"resolve_primary_parts", "resolve_evidence"}:
        component_ids = _unique_text(_list(stage.get("unresolved_ids")))
        if not component_ids:
            return {
                "action": "invalid_network_scope",
                "stage": _text(stage.get("stage")) or "PART_SELECTION",
                "reason": "A network-backed realization stage is incomplete but exposes no component target scope.",
                "scope_required": True,
            }
        batch_size = max(1, min(8, int(os.getenv("SCHEMATIC_PART_RESOLUTION_BATCH_SIZE", "1"))))
        fallback["component_ids"] = component_ids[:batch_size]
        fallback["remaining_component_ids"] = component_ids[batch_size:]
    prepared = prepare_item(fallback)
    if prepared is not None:
        return prepared
    if deterministic_stalls:
        return {
            "action": "deterministic_input_stalled",
            "stage": _text(stage.get("stage")),
            "reason": "The remaining deterministic work already produced no progress for unchanged inputs.",
            "stalled_actions": deterministic_stalls,
        }
    if exhausted_actions:
        return {
            "action": "phase_budget_exhausted",
            "stage": _text(stage.get("stage")),
            "reason": "The remaining realization action has no operation/phase budget.",
            "exhausted_actions": exhausted_actions,
        }
    return fallback


def next_realization_action(
    revision: Mapping[str, Any],
    recovery_context: "ElectricalRealizationRecoveryContext | None" = None,
    blockers: Sequence[Mapping[str, Any]] = (),
) -> str:
    """Backward-compatible action-only view of :func:`next_realization_work_item`."""
    return _text(next_realization_work_item(revision, recovery_context, blockers).get("action")) or "run_local_erc"


def next_recovery_action(design: Mapping[str, Any], blockers: Sequence[Mapping[str, Any]] = ()) -> str:
    """Backward-compatible alias for the canonical stage-driven selector."""
    return next_realization_action(design, blockers=blockers)


_ACTION_STAGE = {
    "resolve_primary_parts": ("part_resolution", "Selecting primary parts"),
    "resolve_evidence": ("evidence_resolution", "Resolving primary part evidence"),
    "mark_external_evidence_wait": ("evidence_resolution", "Recording bounded external-evidence waits"),
    "review_implementation_compatibility": ("compatibility_review", "Reviewing implementation compatibility"),
    "hydrate_physical_terminals": ("terminal_resolution", "Resolving physical terminals"),
    "synthesize_support_circuits": ("support_synthesis", "Synthesizing support circuits"),
    "repair_circuit_block": ("circuit_block_repair", "Repairing schematic"),
    "repair_electrical_blockers": ("erc_repair", "Repairing electrical roots"),
    "rebuild_local_semantic_netlist": ("semantic_netlist", "Compiling physical netlist"),
    "run_local_erc": ("electrical_checks", "Running electrical checks"),
}


def progress_stage_for_action(action: str) -> tuple[str, str]:
    return _ACTION_STAGE.get(action, ("electrical_realization", "Re-checking electrical realization"))


def progress_message_for_action(
    action: str,
    design: Mapping[str, Any],
    blockers: Sequence[Mapping[str, Any]] = (),
    *,
    stage_name: str = "",
) -> str:
    """Human-readable progress derived from the stage ledger, never root count."""
    stages = realization_stage_snapshot(design, blockers)
    stage = next(
        (item for item in stages if item.get("stage") == stage_name),
        current_realization_stage(design, blockers),
    )
    completed = int(stage.get("resolved_count") or 0)
    required = int(stage.get("required_count") or 0)
    if action == "resolve_primary_parts":
        return f"Selecting primary parts — {completed}/{required} verified"
    if action == "resolve_evidence":
        return f"Resolving evidence — {completed}/{required} verified"
    if action == "mark_external_evidence_wait":
        return "Recording bounded external-evidence waits"
    if action == "review_implementation_compatibility":
        summary = _dict(design.get("compatibility_review_summary"))
        issues = int(summary.get("unresolved_issue_count") or 0)
        return "Reviewing implementation compatibility" if not issues else f"Reviewing implementation compatibility — {issues} unresolved"
    if action == "hydrate_physical_terminals":
        return f"Resolving physical terminals — {completed}/{required}"
    if action == "synthesize_support_circuits":
        summary = _dict(design.get("support_synthesis_summary"))
        eligible = int(summary.get("eligible_obligation_count") or 0)
        closed = int(summary.get("closed_obligation_count") or completed or 0)
        materialized = int(summary.get("materialized_support_component_count") or len(_list(design.get("circuit_components"))))
        pending = int(summary.get("pending_dependency_obligation_count") or 0)
        if required:
            if pending or materialized:
                denominator = eligible if eligible > 0 else required
                return (
                    f"Synthesizing support circuits — {min(closed, denominator)}/{denominator} eligible closed"
                    f" · {materialized} materialized · {pending} dependency-pending"
                )
            return f"Synthesizing support circuits — {completed}/{required}"
        return "Synthesizing support circuits"
    if action == "rebuild_local_semantic_netlist":
        return "Compiling physical netlist"
    if action == "run_local_erc":
        return "Running electrical checks"
    if action in {"repair_circuit_block", "repair_electrical_blockers"}:
        root_count = len(stage.get("blocking_root_ids") or [])
        return f"Repairing {root_count} electrical root{'s' if root_count != 1 else ''}"
    return progress_stage_for_action(action)[1]


@dataclass
class ElectricalRealizationRecoveryContext:
    """Budgets and causal progress ledger for automatic realization recovery.

    ``operation_count`` (and its compatibility alias ``iteration_count``) only
    advances after a real provider/internal engineering operation. Pure state
    reads, draft streaming, readiness recomputation, and no-op loop spins are
    observations, not recovery attempts.
    """

    # Global bounded recovery envelope. ``max_iterations`` is retained as a
    # compatibility alias for older callers and maps to the global operation
    # budget when ``max_global_operations`` is not explicitly supplied.
    max_iterations: int = 8
    max_global_operations: int | None = None
    max_elapsed_seconds: float = 120.0
    max_provider_failures: int = 3
    max_identical_states: int = 2

    # Independent operation/provider budgets.
    max_part_discovery_attempts: int = 8
    max_evidence_retrieval_attempts: int = 8
    max_terminal_resolution_attempts: int = 8
    max_part_replacement_attempts: int = 4
    max_support_synthesis_attempts: int = 6
    max_erc_repair_attempts: int = 6

    # Wall-clock phase budgets are separate from operation counts. They protect
    # deterministic downstream work from slow provider research. ``clock`` is
    # injectable so orchestration tests can advance time deterministically.
    phase_budget_seconds: dict[str, float] = field(default_factory=dict)
    phase_minimum_reserve_seconds: dict[str, float] = field(default_factory=dict)
    adaptive_phase_borrowing: bool = True
    # Adaptive borrowing preserves only phases that are currently reachable plus
    # a small tail for newly-unlocked deterministic/compile work. Static future
    # phase floors previously stranded ~90s of a 600s run while evidence was the
    # only remaining blocker. ``None`` derives a safe bounded default.
    future_unlock_reserve_seconds: float | None = None
    # The future-unlock tail is soft and decays near the global deadline. Only
    # this tiny margin is never borrowable; it gives the worker/checkpoint stack
    # enough time to unwind and persist the last completed result.
    final_shutdown_reserve_seconds: float = 4.0
    clock: Callable[[], float] = field(default=time.monotonic, repr=False, compare=False)

    started_at: float | None = None
    operation_count: int = 0
    state_observation_count: int = 0
    no_op_count: int = 0
    consecutive_no_op_actions: int = 0
    part_discovery_attempts: int = 0
    evidence_retrieval_attempts: int = 0
    terminal_resolution_attempts: int = 0
    part_replacement_attempts: int = 0
    support_synthesis_attempts: int = 0
    erc_repair_attempts: int = 0

    # Legacy counters remain available in serialized diagnostics.
    part_resolution_attempts: int = 0
    evidence_attempts: int = 0
    local_repair_attempts: int = 0

    affected_circuit_blocks: list[str] = field(default_factory=list)
    unresolved_root_signatures: list[str] = field(default_factory=list)
    revision_hashes: list[str] = field(default_factory=list)
    repeated_state_hashes: list[str] = field(default_factory=list)
    repeated_revision_hashes: list[str] = field(default_factory=list)
    provider_failures: list[dict[str, Any]] = field(default_factory=list)
    internal_errors: list[dict[str, Any]] = field(default_factory=list)
    action_timeouts: list[dict[str, Any]] = field(default_factory=list)
    user_decision_requirements: list[dict[str, str]] = field(default_factory=list)
    external_evidence_requirements: list[dict[str, str]] = field(default_factory=list)
    state_hashes: list[str] = field(default_factory=list)
    progress_scores: list[float] = field(default_factory=list)
    iteration_history: list[dict[str, Any]] = field(default_factory=list)
    action_history: list[dict[str, Any]] = field(default_factory=list)
    # Direct execution ledger for scoped proof-DAG nodes.  ``action_history`` is
    # written only after the post-operation gate/checkpoint pass; a proof action
    # that mutates diagnostic/revision state can therefore be scheduled again
    # before history-based stall logic sees the prior execution.  Count the real
    # operation at dispatch accounting time so changing revision hashes cannot
    # buy an unlimited retry budget for the same component + proof task.
    proof_task_execution_counts: dict[str, int] = field(default_factory=dict)
    real_action_state_hashes: list[str] = field(default_factory=list)
    real_action_revision_hashes: list[str] = field(default_factory=list)
    consecutive_no_progress_actions: int = 0
    progress_event_count: int = 0
    failure_classifications: list[dict[str, Any]] = field(default_factory=list)
    stop_category: str = ""
    stop_reason: str = ""
    phase_elapsed_seconds: dict[str, float] = field(default_factory=dict)
    phase_action_counts: dict[str, int] = field(default_factory=dict)
    phase_budget_exhaustions: list[dict[str, Any]] = field(default_factory=list)
    budget_overflow_events: list[dict[str, Any]] = field(default_factory=list)
    _active_action: str = field(default="", init=False, repr=False)
    _active_phase: str = field(default="", init=False, repr=False)
    _active_action_started_at: float | None = field(default=None, init=False, repr=False)
    _reachable_phases: set[str] = field(default_factory=set, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.started_at is None:
            self.started_at = float(self.clock())
        else:
            self.started_at = float(self.started_at)
        if self.max_global_operations is None:
            self.max_global_operations = max(1, int(self.max_iterations))
        else:
            self.max_global_operations = max(1, int(self.max_global_operations))
        self.max_iterations = int(self.max_global_operations)
        for name in (
            "max_part_discovery_attempts",
            "max_evidence_retrieval_attempts",
            "max_terminal_resolution_attempts",
            "max_part_replacement_attempts",
            "max_support_synthesis_attempts",
            "max_erc_repair_attempts",
        ):
            setattr(self, name, max(1, int(getattr(self, name))))
        self.phase_budget_seconds = normalize_phase_budgets(
            self.max_elapsed_seconds,
            self.phase_budget_seconds,
        )
        self.phase_minimum_reserve_seconds = normalize_phase_minimum_reserves(
            self.max_elapsed_seconds,
            self.phase_minimum_reserve_seconds,
        )
        if self.future_unlock_reserve_seconds is None:
            total = max(0.0, float(self.max_elapsed_seconds))
            derived_tail = max(1.0, min(30.0, total * 0.05))
            self.future_unlock_reserve_seconds = min(total * 0.25, derived_tail)
        else:
            self.future_unlock_reserve_seconds = max(0.0, min(
                float(self.max_elapsed_seconds), float(self.future_unlock_reserve_seconds)
            ))
        self.final_shutdown_reserve_seconds = max(0.25, min(10.0, float(self.final_shutdown_reserve_seconds or 4.0)))
        self.phase_elapsed_seconds = {
            phase: max(0.0, float(self.phase_elapsed_seconds.get(phase) or 0.0))
            for phase in REALIZATION_PHASES
        }
        self.phase_action_counts = {
            phase: max(0, int(self.phase_action_counts.get(phase) or 0))
            for phase in REALIZATION_PHASES
        }

    @property
    def iteration_count(self) -> int:
        """Compatibility alias: one iteration == one real operation."""
        return self.operation_count

    @iteration_count.setter
    def iteration_count(self, value: int) -> None:
        self.operation_count = max(0, int(value))

    @property
    def elapsed_seconds(self) -> float:
        return max(0.0, float(self.clock()) - float(self.started_at or 0.0))

    @property
    def deadline_monotonic(self) -> float:
        """Absolute monotonic deadline shared by every nested provider call."""
        return float(self.started_at or 0.0) + max(0.0, float(self.max_elapsed_seconds))

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline_monotonic - float(self.clock()))

    @property
    def deadline_exceeded(self) -> bool:
        return self.remaining_seconds <= 0.0

    def phase_for_action(self, action: str) -> str:
        return _ACTION_PHASE.get(_text(action), "")

    def phase_remaining_seconds(self, phase: str) -> float:
        name = _text(phase)
        if name not in REALIZATION_PHASES:
            return 0.0
        budget = float(self.phase_budget_seconds.get(name) or 0.0)
        spent = float(self.phase_elapsed_seconds.get(name) or 0.0)
        if self._active_phase == name and self._active_action_started_at is not None:
            spent += max(0.0, float(self.clock()) - float(self._active_action_started_at))
        return max(0.0, budget - spent)

    def set_reachable_phases(self, phases: Sequence[str] = ()) -> None:
        self._reachable_phases = {
            _text(phase) for phase in phases if _text(phase) in REALIZATION_PHASES
        }

    def downstream_reserved_seconds(
        self,
        phase: str,
        protected_phases: Sequence[str] | None = None,
    ) -> float:
        """Return the future floor that cannot be borrowed by ``phase``.

        In adaptive mode only *currently reachable* later phases keep their
        minimum floor. A blocked support/ERC/compiler lane cannot strand time that
        the current root-cause evidence lane can still use. A small global tail is
        always preserved so new evidence can still unlock deterministic closure.
        Strict mode retains the legacy static reservation behavior.
        """
        name = _text(phase)
        if name not in REALIZATION_PHASES:
            return 0.0
        index = REALIZATION_PHASES.index(name)
        if not self.adaptive_phase_borrowing:
            protected = set(REALIZATION_PHASES[index + 1 :])
        else:
            raw = self._reachable_phases if protected_phases is None else set(protected_phases)
            protected = {_text(item) for item in raw if _text(item) in REALIZATION_PHASES}
        reachable_floor = sum(
            min(
                self.phase_remaining_seconds(item),
                max(0.0, float(self.phase_minimum_reserve_seconds.get(item) or 0.0)),
            )
            for item in REALIZATION_PHASES[index + 1 :]
            if item in protected
        )
        if not self.adaptive_phase_borrowing:
            return reachable_floor
        configured_tail = max(0.0, float(self.future_unlock_reserve_seconds or 0.0))
        shutdown_margin = max(0.25, float(self.final_shutdown_reserve_seconds or 4.0))
        # The future-unlock tail is a *soft* reserve. Keeping the full 30s tail
        # when only 24s remained stranded the end of real production runs. Decay
        # it with remaining request time so the current causal blocker can borrow
        # almost all of the tail while a small unwind/checkpoint margin survives.
        decayed_tail = min(configured_tail, max(shutdown_margin, self.remaining_seconds * 0.15))
        # Reachable downstream floors are also bounded by the same shutdown
        # margin near the deadline; queue ordering already gives actually
        # executable deterministic work priority over another provider retry.
        protected_floor = max(decayed_tail, reachable_floor)
        return min(protected_floor, max(shutdown_margin, self.remaining_seconds - shutdown_margin))

    def phase_target_remaining_seconds(self, phase: str) -> float:
        return self.phase_remaining_seconds(phase)

    def phase_available_seconds(
        self,
        phase: str,
        protected_phases: Sequence[str] | None = None,
    ) -> float:
        """Return time usable now while preserving reachable future work.

        Soft phase targets may be borrowed. In adaptive mode, reservations for
        currently unreachable phases are reclaimable; queue ordering guarantees
        reachable deterministic work is considered before another network retry.
        """
        name = _text(phase)
        if name not in REALIZATION_PHASES:
            return self.remaining_seconds
        future_floor = self.downstream_reserved_seconds(name, protected_phases)
        before_floor = max(0.0, self.remaining_seconds - future_floor)
        if not self.adaptive_phase_borrowing:
            return max(0.0, min(self.phase_remaining_seconds(name), before_floor))
        return before_floor

    def phase_borrowed_seconds(self, phase: str) -> float:
        name = _text(phase)
        if name not in REALIZATION_PHASES:
            return 0.0
        target = max(0.0, float(self.phase_budget_seconds.get(name) or 0.0))
        spent = max(0.0, float(self.phase_elapsed_seconds.get(name) or 0.0))
        if self._active_phase == name and self._active_action_started_at is not None:
            spent += max(0.0, float(self.clock()) - float(self._active_action_started_at))
        return max(0.0, spent - target)

    def action_budget_key(self, action: str) -> str:
        return _ACTION_BUDGET_KEY.get(_text(action), "")

    def operation_budget_available(self, action: str = "") -> bool:
        if self.operation_count >= int(self.max_global_operations or self.max_iterations):
            return False
        if self.deadline_exceeded:
            return False
        budget_key = self.action_budget_key(action)
        if budget_key:
            limits = self.budget_limits()
            usage = self.budget_usage()
            if int(usage.get(budget_key) or 0) >= int(limits.get(budget_key) or 0):
                return False
        return True

    def action_budget_available(self, action: str) -> bool:
        if not self.operation_budget_available(action):
            return False
        phase = self.phase_for_action(action)
        if not phase:
            return True
        return self.phase_available_seconds(phase) > 0.001

    def component_input_signature_made_no_progress(
        self,
        action: str,
        component_id: str,
        input_signature: str,
    ) -> bool:
        """Return True when this exact target/input already produced no progress.

        Batch-level signatures are insufficient: a newly ready VTX could reopen a
        batch containing GNSS/camera targets whose own upstream inputs never
        changed. v8 records singleton signatures for every target and suppresses
        only the individually stalled targets.
        """
        cid = _text(component_id)
        sig = _text(input_signature)
        if not cid or not sig:
            return False
        for raw_history in reversed(self.action_history):
            history = _dict(raw_history)
            if _text(history.get("action")) != _text(action):
                continue
            target_sigs = _dict(history.get("target_input_signatures"))
            if _text(target_sigs.get(cid)) != sig:
                continue
            target_progress = _dict(history.get("target_progress"))
            if cid in target_progress:
                return target_progress.get(cid) is not True
            # Backward compatibility for older history records: if no per-target
            # result exists, fall back to the batch-level progress signal.
            return _dict(history.get("progress")).get("measurable_progress") is not True
        return False

    def input_signature_already_attempted(
        self,
        action: str,
        *,
        input_signature: str,
        component_ids: Sequence[str] = (),
        interface_ids: Sequence[str] = (),
    ) -> bool:
        """True once an idempotent deterministic action processed these inputs.

        Deterministic realization actions are expected to consume the complete
        scheduler-owned scope in one pass. Re-running the same action over the
        same scope and same upstream signature can only churn derived state; a
        genuine upstream change produces a different signature and reopens it.
        """
        if not input_signature:
            return False
        wanted_components = set(_unique_text(component_ids))
        wanted_interfaces = set(_unique_text(interface_ids))
        for raw_history in reversed(self.action_history):
            history = _dict(raw_history)
            if _text(history.get("action")) != _text(action):
                continue
            if _text(history.get("input_signature")) != input_signature:
                continue
            history_components = set(_unique_text(_list(history.get("target_component_ids"))))
            history_interfaces = set(_unique_text(_list(history.get("target_interface_ids"))))
            if wanted_components and history_components != wanted_components:
                continue
            if wanted_interfaces and history_interfaces != wanted_interfaces:
                continue
            return True
        return False

    def repeated_no_progress_for_input(
        self,
        action: str,
        *,
        input_signature: str,
        component_ids: Sequence[str] = (),
        interface_ids: Sequence[str] = (),
    ) -> bool:
        if not input_signature:
            return False
        wanted_components = set(_unique_text(component_ids))
        wanted_interfaces = set(_unique_text(interface_ids))
        for raw_history in reversed(self.action_history):
            history = _dict(raw_history)
            if _text(history.get("action")) != _text(action):
                continue
            if _text(history.get("input_signature")) != input_signature:
                continue
            history_components = set(_unique_text(_list(history.get("target_component_ids"))))
            history_interfaces = set(_unique_text(_list(history.get("target_interface_ids"))))
            if wanted_components and history_components != wanted_components:
                continue
            if wanted_interfaces and history_interfaces != wanted_interfaces:
                continue
            return _dict(history.get("progress")).get("measurable_progress") is not True
        return False

    def deadline_for_action(self, action: str) -> float:
        phase = self.phase_for_action(action)
        if not phase:
            return self.deadline_monotonic
        return min(
            self.deadline_monotonic,
            float(self.clock()) + self.phase_available_seconds(phase),
        )

    def begin_action(self, action: str) -> float:
        """Start phase accounting and return the provider-safe action deadline."""
        if self._active_action:
            if self._active_action == _text(action):
                return self.deadline_for_action(action)
            self.finish_action(self._active_action)
        self._active_action = _text(action)
        self._active_phase = self.phase_for_action(action)
        self._active_action_started_at = float(self.clock())
        if self._active_phase:
            self.phase_action_counts[self._active_phase] = int(self.phase_action_counts.get(self._active_phase) or 0) + 1
        return self.deadline_for_action(action)

    def finish_action(self, action: str) -> None:
        if not self._active_action or self._active_action_started_at is None:
            return
        phase = self._active_phase
        elapsed = max(0.0, float(self.clock()) - float(self._active_action_started_at))
        if phase:
            self.phase_elapsed_seconds[phase] = float(self.phase_elapsed_seconds.get(phase) or 0.0) + elapsed
        self._active_action = ""
        self._active_phase = ""
        self._active_action_started_at = None

    def record_phase_elapsed(self, phase: str, seconds: float) -> None:
        """Record measured sub-phase work (for example compatibility review)."""
        name = _text(phase)
        if name not in REALIZATION_PHASES:
            return
        self.phase_elapsed_seconds[name] = float(self.phase_elapsed_seconds.get(name) or 0.0) + max(0.0, float(seconds or 0.0))

    def phase_budget_snapshot(self) -> dict[str, Any]:
        return {
            "limits_seconds": {phase: round(float(self.phase_budget_seconds.get(phase) or 0.0), 3) for phase in REALIZATION_PHASES},
            "minimum_reserve_seconds": {phase: round(float(self.phase_minimum_reserve_seconds.get(phase) or 0.0), 3) for phase in REALIZATION_PHASES},
            "adaptive_borrowing": bool(self.adaptive_phase_borrowing),
            "future_unlock_reserve_seconds": round(float(self.future_unlock_reserve_seconds or 0.0), 3),
            "final_shutdown_reserve_seconds": round(float(self.final_shutdown_reserve_seconds or 0.0), 3),
            "reachable_phases": sorted(self._reachable_phases),
            "elapsed_seconds": {phase: round(float(self.phase_elapsed_seconds.get(phase) or 0.0), 3) for phase in REALIZATION_PHASES},
            "borrowed_seconds": {phase: round(self.phase_borrowed_seconds(phase), 3) for phase in REALIZATION_PHASES},
            "remaining_seconds": {phase: round(self.phase_remaining_seconds(phase), 3) for phase in REALIZATION_PHASES},
            "available_seconds": {phase: round(self.phase_available_seconds(phase), 3) for phase in REALIZATION_PHASES},
            "action_counts": {phase: int(self.phase_action_counts.get(phase) or 0) for phase in REALIZATION_PHASES},
            "exhaustions": deepcopy(self.phase_budget_exhaustions[-20:]),
        }

    def budget_limits(self) -> dict[str, int]:
        return {
            "part_discovery_attempts": self.max_part_discovery_attempts,
            "evidence_retrieval_attempts": self.max_evidence_retrieval_attempts,
            "terminal_resolution_attempts": self.max_terminal_resolution_attempts,
            "part_replacement_attempts": self.max_part_replacement_attempts,
            "support_synthesis_attempts": self.max_support_synthesis_attempts,
            "erc_repair_attempts": self.max_erc_repair_attempts,
            "global_operations": int(self.max_global_operations or self.max_iterations),
        }

    def budget_usage(self) -> dict[str, int]:
        return {
            "part_discovery_attempts": self.part_discovery_attempts,
            "evidence_retrieval_attempts": self.evidence_retrieval_attempts,
            "terminal_resolution_attempts": self.terminal_resolution_attempts,
            "part_replacement_attempts": self.part_replacement_attempts,
            "support_synthesis_attempts": self.support_synthesis_attempts,
            "erc_repair_attempts": self.erc_repair_attempts,
            "global_operations": self.operation_count,
        }

    def budget_remaining(self) -> dict[str, int]:
        limits = self.budget_limits()
        usage = self.budget_usage()
        return {key: max(0, int(limits[key]) - int(usage.get(key) or 0)) for key in limits}

    def exhausted_budget_keys(self) -> list[str]:
        limits = self.budget_limits()
        usage = self.budget_usage()
        return [key for key in limits if int(usage.get(key) or 0) >= int(limits.get(key) or 0)]

    def _default_budget_usage(self, action: str) -> dict[str, int]:
        # Provider-granular diagnostics override these defaults. Internal actions
        # still consume one relevant unit so repeated synthesis/repair is bounded.
        if action == "resolve_primary_parts":
            return {"part_discovery_attempts": 1}
        if action == "resolve_evidence":
            return {"evidence_retrieval_attempts": 1}
        if action == "hydrate_physical_terminals":
            return {"terminal_resolution_attempts": 1}
        if action in {"synthesize_support_circuits", "repair_circuit_block"}:
            return {"support_synthesis_attempts": 1}
        if action == "repair_electrical_blockers":
            return {"erc_repair_attempts": 1}
        return {}

    def _normalized_budget_usage(self, action: str, diagnostics: Mapping[str, Any]) -> dict[str, int]:
        raw = _dict(diagnostics.get("budget_usage"))
        normalized = {
            key: max(0, int(raw.get(key) or 0))
            for key in RECOVERY_BUDGET_KEYS
            if raw.get(key) not in (None, "")
        }
        if not normalized:
            normalized = self._default_budget_usage(action)
        return normalized

    @staticmethod
    def _proof_task_execution_key(
        action: str, component_id: str, task_type: str, input_signature: str = ""
    ) -> str:
        parts = [_text(action), _text(component_id), _text(task_type)]
        if _text(input_signature):
            parts.append(_text(input_signature))
        return "|".join(parts)

    def proof_task_execution_count(
        self, action: str, component_id: str, task_type: str, input_signature: str = ""
    ) -> int:
        if not _text(action) or not _text(component_id) or not _text(task_type):
            return 0
        base = self._proof_task_execution_key(action, component_id, task_type)
        signature = _text(input_signature)
        if signature:
            signed = self._proof_task_execution_key(action, component_id, task_type, signature)
            try:
                # Include the legacy unsigned key for backwards-compatible tests /
                # checkpoints created before source-aware proof signatures existed.
                return max(
                    0,
                    int(self.proof_task_execution_counts.get(signed) or 0)
                    + int(self.proof_task_execution_counts.get(base) or 0),
                )
            except (TypeError, ValueError):
                return 0
        total = 0
        prefix = base + "|"
        for key, value in self.proof_task_execution_counts.items():
            if key != base and not key.startswith(prefix):
                continue
            try:
                total += max(0, int(value or 0))
            except (TypeError, ValueError):
                continue
        return total

    def record_action(
        self,
        action: str,
        *,
        performed: bool = True,
        diagnostics: Mapping[str, Any] | None = None,
    ) -> bool:
        """Record a *real* recovery operation and consume only its real budgets."""
        if not performed:
            self.no_op_count += 1
            self.consecutive_no_op_actions += 1
            return False
        diagnostics = _dict(diagnostics)
        for phase, seconds in _dict(diagnostics.get("phase_timing_seconds")).items():
            try:
                self.record_phase_elapsed(_text(phase), float(seconds or 0.0))
            except (TypeError, ValueError):
                continue
        self.consecutive_no_op_actions = 0
        max_global = int(self.max_global_operations or self.max_iterations)
        if self.operation_count >= max_global:
            event = {
                "kind": "GLOBAL_OPERATION_BUDGET_ENFORCED",
                "action": _text(action),
                "limit": max_global,
                "attempted_operation": self.operation_count + 1,
            }
            if event not in self.budget_overflow_events:
                self.budget_overflow_events.append(event)
            return False
        self.operation_count += 1
        proof_task_map = _dict(diagnostics.get("proof_task_by_component"))
        target_component_ids = _unique_text(_list(diagnostics.get("target_component_ids")))
        # Some callers provide only the proof-task mapping. Treat its keys as the
        # scoped component set; the operation is already known to have executed.
        target_input_signatures = _dict(diagnostics.get("target_input_signatures"))
        global_input_signature = _text(diagnostics.get("input_signature"))
        for component_id in sorted(set(target_component_ids).union(proof_task_map)):
            task_type = _text(proof_task_map.get(component_id))
            if not task_type:
                continue
            proof_signature = _text(target_input_signatures.get(component_id) or global_input_signature)
            key = self._proof_task_execution_key(action, component_id, task_type, proof_signature)
            current = 0
            try:
                current = max(0, int(self.proof_task_execution_counts.get(key) or 0))
            except (TypeError, ValueError):
                current = 0
            self.proof_task_execution_counts[key] = current + 1
        usage = self._normalized_budget_usage(action, diagnostics)
        limits = self.budget_limits()
        for key, amount in usage.items():
            current = int(getattr(self, key))
            limit = int(limits.get(key) or current + int(amount))
            remaining = max(0, limit - current)
            applied = min(max(0, int(amount)), remaining)
            if applied < int(amount):
                self.budget_overflow_events.append({
                    "kind": "ACTION_BUDGET_USAGE_CLAMPED",
                    "action": _text(action),
                    "budget_key": key,
                    "reported": int(amount),
                    "applied": applied,
                    "remaining_before": remaining,
                    "limit": limit,
                })
            setattr(self, key, current + applied)

        # Legacy aggregate counters intentionally describe actual operations.
        if action == "resolve_primary_parts":
            self.part_resolution_attempts += 1
        elif action == "resolve_evidence":
            self.evidence_attempts += 1
        if action in {
            "repair_circuit_block", "repair_electrical_blockers",
            "rebuild_local_semantic_netlist", "run_local_erc",
        }:
            self.local_repair_attempts += 1
        return True

    def record_state(
        self,
        design: Mapping[str, Any],
        blockers: Sequence[Mapping[str, Any]],
        *,
        action: str,
        diagnostics: Mapping[str, Any] | None = None,
        before_metrics: Mapping[str, Any] | None = None,
    ) -> None:
        """Observe state; only real actions participate in stall detection."""
        diagnostics = _dict(diagnostics)
        self.state_observation_count += 1
        state_hash = realization_state_hash(design, blockers)
        revision_hash = meaningful_revision_hash(design)
        signature = root_signature(design, blockers)
        score = _progress_score(design, blockers)
        operation_performed = bool(action != "initial" and diagnostics.get("operation_performed") is not False)
        after_metrics = realization_progress_metrics(design, blockers)
        progress = compare_progress_metrics(before_metrics or after_metrics, after_metrics)

        if state_hash in self.state_hashes:
            self.repeated_state_hashes.append(state_hash)
        if revision_hash in self.revision_hashes:
            self.repeated_revision_hashes.append(revision_hash)
        self.state_hashes.append(state_hash)
        self.revision_hashes.append(revision_hash)
        self.unresolved_root_signatures.append(signature)
        self.progress_scores.append(score)

        # Deduplicate duplicate diagnostics from one provider operation, but do
        # not deduplicate across later recovery actions. Repeated timeouts from
        # the same component are real bounded attempts; failures from unrelated
        # components are scoped separately by the exhaustion logic below.
        observed_failure_keys: set[tuple[Any, ...]] = set()
        for failure in _list(diagnostics.get("provider_failures")):
            if isinstance(failure, Mapping):
                safe_failure = _sanitize_provider_failure(failure)
                failure_key = (
                    _text(safe_failure.get("operation")),
                    _text(safe_failure.get("component_id")),
                    int(safe_failure.get("provider_attempt") or 0),
                    bool(safe_failure.get("retry_exhausted")),
                    _text(safe_failure.get("error_type")),
                    _text(safe_failure.get("error")),
                )
                if failure_key in observed_failure_keys:
                    continue
                observed_failure_keys.add(failure_key)
                self.provider_failures.append(safe_failure)
        timeout_diag = _dict(diagnostics.get("action_timeout"))
        if timeout_diag:
            self.action_timeouts.append({
                "operation": _text(timeout_diag.get("operation") or action),
                "error_type": _text(timeout_diag.get("error_type")) or "TimeoutError",
                "message": _text(timeout_diag.get("message"))[:500],
            })

        for error in _list(diagnostics.get("internal_errors")):
            if isinstance(error, Mapping):
                safe_error = {
                    "operation": _text(error.get("operation") or action),
                    "error_type": _text(error.get("error_type")),
                    "message": _text(error.get("message") or error.get("error"))[:500],
                }
                self.internal_errors.append({
                    key: value for key, value in safe_error.items() if value not in (None, "")
                })

        blocks = {
            item["circuit_block_id"]
            for item in unresolved_roots(design, blockers)
            if item.get("circuit_block_id")
        }
        for block_id in sorted(blocks):
            if block_id not in self.affected_circuit_blocks:
                self.affected_circuit_blocks.append(block_id)
        self.user_decision_requirements = user_decision_requirements(design, blockers)
        self.external_evidence_requirements = external_evidence_requirements(design, blockers)

        if operation_performed:
            if state_hash in self.real_action_state_hashes:
                self.repeated_state_hashes.append(state_hash)
            if revision_hash in self.real_action_revision_hashes:
                self.repeated_revision_hashes.append(revision_hash)
            self.real_action_state_hashes.append(state_hash)
            self.real_action_revision_hashes.append(revision_hash)
            if progress.get("measurable_progress") is True:
                self.consecutive_no_progress_actions = 0
                self.progress_event_count += 1
            else:
                self.consecutive_no_progress_actions += 1
            target_component_ids = sorted(_unique_text(_list(diagnostics.get("target_component_ids"))))
            target_interface_ids = sorted(_unique_text(_list(diagnostics.get("target_interface_ids"))))
            scope_signature = _stable_hash({
                "action": action,
                "component_ids": target_component_ids,
                "interface_ids": target_interface_ids,
            })
            self.action_history.append({
                "operation": self.operation_count,
                "action": action,
                "target_component_ids": target_component_ids,
                "target_interface_ids": target_interface_ids,
                "scope_signature": scope_signature,
                "input_signature": _text(diagnostics.get("input_signature")),
                "target_input_signatures": deepcopy(_dict(diagnostics.get("target_input_signatures"))),
                "target_progress": deepcopy(_dict(diagnostics.get("target_progress"))),
                "proof_task_by_component": deepcopy(_dict(diagnostics.get("proof_task_by_component"))),
                "checkpoint_promoted": diagnostics.get("checkpoint_promoted") is True,
                "discard_reason": _text(diagnostics.get("discard_reason")),
                "before_revision_hash": _text(diagnostics.get("before_revision_hash")),
                "after_revision_hash": _text(diagnostics.get("after_revision_hash")),
                "before": deepcopy(dict(before_metrics or {})),
                "after": deepcopy(after_metrics),
                "progress": deepcopy(progress),
                "budget_usage": self._normalized_budget_usage(action, diagnostics),
                "provider_failures": [
                    _sanitize_provider_failure(item)
                    for item in _list(diagnostics.get("provider_failures"))
                    if isinstance(item, Mapping)
                ],
            })

        self.iteration_history.append({
            "iteration": self.operation_count,
            "state_observation": self.state_observation_count,
            "action": action,
            "operation_performed": operation_performed,
            "revision_id": _text(design.get("electrical_design_revision_id")),
            "revision_hash": revision_hash,
            "state_hash": state_hash,
            "root_signature": signature,
            "progress_score": score,
            "progress": schematic_progress_summary(design, blockers=blockers),
            "progress_metrics": after_metrics,
            "progress_delta": progress if operation_performed else {},
            "provider_failure_count": len(self.provider_failures),
            "stage": current_realization_stage(design, blockers),
        })

    def actual_actions_attempted(self) -> list[dict[str, Any]]:
        return [
            {
                "operation": int(item.get("operation") or 0),
                "action": _text(item.get("action")),
                "measurable_progress": _dict(item.get("progress")).get("measurable_progress") is True,
                "budget_usage": deepcopy(_dict(item.get("budget_usage"))),
            }
            for item in self.action_history
        ]

    def repeat_evidence(self) -> dict[str, Any]:
        hashes = self.real_action_state_hashes
        oscillating = len(hashes) >= 3 and hashes[-1] == hashes[-3] and hashes[-1] != hashes[-2]
        identical = 0
        if hashes:
            current = hashes[-1]
            for value in reversed(hashes):
                if value != current:
                    break
                identical += 1
        return {
            "consecutive_no_progress_real_actions": self.consecutive_no_progress_actions,
            "consecutive_identical_real_action_states": identical,
            "oscillation_detected": oscillating,
            "repeated_state_hash_count": len(set(self.repeated_state_hashes)),
            "repeated_revision_hash_count": len(set(self.repeated_revision_hashes)),
        }

    def retry_metadata(
        self,
        design: Mapping[str, Any],
        blockers: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        stage = current_realization_stage(design, blockers)
        remaining_roots = unresolved_roots(design, blockers)
        terminal_state = self.stop_category if self.stop_category in TERMINAL_STATES else ""
        if terminal_state == WAITING_FOR_EXTERNAL_EVIDENCE:
            recommended = "retry_external_evidence_or_supply_authoritative_documentation"
            retryable = True
        elif terminal_state == WAITING_FOR_USER_DECISION:
            recommended = "resolve_localized_engineering_decision"
            retryable = False
        elif terminal_state == AUTOMATIC_RECOVERY_EXHAUSTED:
            recommended = "review_remaining_root_causes_before_manual_retry"
            retryable = False
        elif terminal_state == INTERNAL_REALIZATION_ERROR:
            recommended = "retry_after_internal_realization_orchestration_is_repaired"
            retryable = False
        elif terminal_state == COMPLETE_REVIEWABLE:
            recommended = "none"
            retryable = False
        else:
            recommended = next_realization_action(design, self, blockers)
            retryable = True
        return {
            "retryable": retryable,
            "failed_stage": _text(stage.get("stage")) if terminal_state != COMPLETE_REVIEWABLE else "",
            "remaining_root_ids": [item["root_id"] for item in remaining_roots],
            "provider_failures": deepcopy(self.provider_failures[-20:]),
            "recommended_next_action": recommended,
        }

    def to_dict(
        self,
        design: Mapping[str, Any] | None = None,
        blockers: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:
        body = _dict(design)
        remaining_roots = unresolved_roots(body, blockers) if body else []
        retry = self.retry_metadata(body, blockers) if body else {
            "retryable": False,
            "failed_stage": "",
            "remaining_root_ids": [],
            "provider_failures": deepcopy(self.provider_failures[-20:]),
            "recommended_next_action": "",
        }
        return {
            "terminal_state": self.stop_category if self.stop_category in TERMINAL_STATES else "",
            "operation_count": self.operation_count,
            "iteration_count": self.operation_count,
            "state_observation_count": self.state_observation_count,
            "no_op_count": self.no_op_count,
            "consecutive_no_op_actions": self.consecutive_no_op_actions,
            "part_discovery_attempts": self.part_discovery_attempts,
            "evidence_retrieval_attempts": self.evidence_retrieval_attempts,
            "terminal_resolution_attempts": self.terminal_resolution_attempts,
            "part_replacement_attempts": self.part_replacement_attempts,
            "support_synthesis_attempts": self.support_synthesis_attempts,
            "erc_repair_attempts": self.erc_repair_attempts,
            "part_resolution_attempts": self.part_resolution_attempts,
            "evidence_attempts": self.evidence_attempts,
            "local_repair_attempts": self.local_repair_attempts,
            "budget_limits": self.budget_limits(),
            "budget_usage": self.budget_usage(),
            "budget_remaining": self.budget_remaining(),
            "phase_budgets": self.phase_budget_snapshot(),
            "budget_overflow_events": deepcopy(self.budget_overflow_events[-20:]),
            "affected_circuit_blocks": list(self.affected_circuit_blocks),
            "unresolved_root_signatures": list(self.unresolved_root_signatures),
            "revision_hashes": list(self.revision_hashes),
            "repeated_state_hashes": list(self.repeated_state_hashes),
            "repeated_revision_hashes": list(self.repeated_revision_hashes),
            "provider_failures": list(self.provider_failures),
            "internal_errors": list(self.internal_errors),
            "action_timeouts": list(self.action_timeouts),
            "user_decision_requirements": list(self.user_decision_requirements),
            "external_evidence_requirements": list(self.external_evidence_requirements),
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "max_iterations": int(self.max_global_operations or self.max_iterations),
            "max_global_operations": int(self.max_global_operations or self.max_iterations),
            "stop_category": self.stop_category,
            "stop_reason": self.stop_reason,
            "actual_actions_attempted": self.actual_actions_attempted(),
            "remaining_actionable_root_causes": remaining_roots,
            "provider_exhaustion": _provider_exhaustion_summary(body, self),
            "unresolved_failure_classifications": _part_failure_classifications(body),
            "repeat_evidence": self.repeat_evidence(),
            "failure_classifications": deepcopy(self.failure_classifications),
            "retry_metadata": retry,
            "iteration_history": list(self.iteration_history),
            "action_history": list(self.action_history),
            "proof_task_execution_counts": dict(self.proof_task_execution_counts),
        }


def guard_network_proof_dispatch(
    design: Mapping[str, Any],
    context: ElectricalRealizationRecoveryContext | None,
    work_item: Mapping[str, Any],
    *,
    max_same_task_executions: int = 2,
) -> dict[str, Any]:
    """Hard-stop duplicate network proof nodes at the execution boundary.

    The scheduler already suppresses repeated proof work, but live provider
    actions can rewrite diagnostics/identity metadata and produce another queue
    snapshot before that suppression becomes durable.  The Aug-24 regression
    executed ``SELECT_COMPATIBLE_REPLACEMENT`` five times for one fuse despite a
    two-attempt policy.  This guard is intentionally independent of scheduler
    ranking: a third dispatch of the same ``component + proof_task + identity/source
    signature`` never reaches the network. A newly discovered source or replacement
    identity is fresh bounded work and is not suppressed by an older failed node.

    Exhausted replaceable identities get one bounded compatible-replacement lane
    when that lane itself has not already exhausted.  Everything else is turned
    into the cheap durable ``mark_external_evidence_wait`` action.  This does not
    weaken proof/release gates; it only prevents the same unresolved proof node
    from consuming the global realization envelope.
    """
    item = deepcopy(dict(work_item or {}))
    action = _text(item.get("action"))
    if context is None or action not in {"resolve_primary_parts", "resolve_evidence"}:
        return item

    component_ids = _unique_text(_list(item.get("component_ids")))
    task_map = _dict(item.get("proof_task_by_component"))
    if not component_ids or not task_map:
        return item

    current_target_signatures = _dict(item.get("target_input_signatures"))

    def signature_for(component_id: str, task_type: str, action_name: str = action) -> str:
        if action_name == action and _text(_dict(item.get("proof_task_by_component")).get(component_id)) == task_type:
            supplied = _text(current_target_signatures.get(component_id))
            if supplied:
                return supplied
        return network_proof_input_signature(design, action_name, {
            "component_ids": [component_id],
            "proof_task_by_component": {component_id: task_type},
        })

    def execution_count(component_id: str, task_type: str, action_name: str = action) -> int:
        signature = signature_for(component_id, task_type, action_name)
        direct = context.proof_task_execution_count(
            action_name, component_id, task_type, signature
        )
        history = 0
        for raw_history in context.action_history:
            entry = _dict(raw_history)
            if _text(entry.get("action")) != action_name:
                continue
            if component_id not in set(_unique_text(_list(entry.get("target_component_ids")))):
                continue
            if _text(_dict(entry.get("proof_task_by_component")).get(component_id)) != task_type:
                continue
            entry_signature = _text(
                _dict(entry.get("target_input_signatures")).get(component_id)
                or entry.get("input_signature")
            )
            if entry_signature and entry_signature != signature:
                continue
            history += 1
        return max(direct, history)

    selected_by_id = {
        _text(part.get("component_id")): part
        for part in _list(_dict(design).get("selected_parts"))
        if isinstance(part, Mapping) and _text(part.get("component_id"))
    }

    # A stale replacement task is not self-authorizing. If durable state no
    # longer carries a causal replacement reason, resume the selected identity's
    # smallest unresolved proof node (or exact-product selection when no identity
    # exists) instead of dispatching another compatible-product search.
    stale_replacement_tasks: dict[str, str] = {}
    for component_id in component_ids:
        if _text(task_map.get(component_id)) != "SELECT_COMPATIBLE_REPLACEMENT":
            continue
        part = _dict(selected_by_id.get(component_id))
        if replacement_authorization_reason(part):
            continue
        component_stub = {
            **deepcopy(part),
            "id": component_id,
            "component_id": component_id,
            "component_form": _text(part.get("implementation_level") or part.get("implementation_class")),
        }
        queue = [
            _dict(entry) for entry in build_proof_work_queue(component_stub, part, include_downstream=False)
            if isinstance(entry, Mapping) and _text(entry.get("phase")) == "part_resolution"
        ]
        next_task = _text(queue[0].get("task_type")) if queue else ""
        if not next_task or next_task == "SELECT_COMPATIBLE_REPLACEMENT":
            has_identity = bool(
                _dict(part.get("selected_exact_identity"))
                or _text(part.get("mpn"))
                or _text(part.get("manufacturer_product_number"))
                or _text(part.get("product_code"))
                or _text(part.get("exact_part"))
            )
            next_task = "VERIFY_MANUFACTURER" if has_identity else "SELECT_EXACT_PRODUCT"
        stale_replacement_tasks[component_id] = next_task

    if stale_replacement_tasks:
        evidence_ids = sorted(
            component_id for component_id, task in stale_replacement_tasks.items()
            if task not in {"SELECT_EXACT_PRODUCT", "SELECT_COMPATIBLE_REPLACEMENT"}
        )
        target_ids = evidence_ids or sorted(stale_replacement_tasks)
        next_action = "resolve_evidence" if evidence_ids else "resolve_primary_parts"
        return {
            **item,
            "action": next_action,
            "stage": "PART_EVIDENCE" if next_action == "resolve_evidence" else "PART_SELECTION",
            "component_ids": target_ids,
            "proof_task_by_component": {
                component_id: stale_replacement_tasks[component_id]
                for component_id in target_ids
            },
            "reason": "Stale compatible-replacement work lacked causal authorization; resumed the unresolved proof node for the selected identity.",
            "dispatch_guarded": True,
            "dispatch_guard_bypass_reason": "replacement_not_authorized",
        }

    # Product-selection exhaustion is not an external-evidence wait.  With no
    # valid selected identity there is nothing to bind evidence to, so the global
    # bounded selection budget/terminal classifier owns that outcome.

    exhausted_ids = [
        component_id
        for component_id in component_ids
        if _text(task_map.get(component_id))
        and execution_count(component_id, _text(task_map.get(component_id))) >= max(1, int(max_same_task_executions))
    ]
    if not exhausted_ids:
        return item

    replacement_ids: list[str] = []
    wait_ids: list[str] = []
    retry_ids: list[str] = []
    for component_id in exhausted_ids:
        task_type = _text(task_map.get(component_id))
        part = _dict(selected_by_id.get(component_id))
        replacement_attempts = execution_count(
            component_id, "SELECT_COMPATIBLE_REPLACEMENT", "resolve_primary_parts"
        )
        may_replace = bool(
            task_type != "SELECT_COMPATIBLE_REPLACEMENT"
            and part.get("maverick_replaceable_identity") is True
            and not replacement_identity_locked(part)
            and replacement_authorization_reason(part)
            and replacement_attempts < max(1, int(max_same_task_executions))
        )
        if may_replace:
            replacement_ids.append(component_id)
        elif external_evidence_wait_eligible(part, exhausted=True):
            wait_ids.append(component_id)
        else:
            # Most importantly, an UNTRIED source must survive this guard.  The
            # source-local resolver will select that sibling URL/provider on the
            # next call; the global action budget still bounds the overall run.
            retry_ids.append(component_id)

    if retry_ids:
        retry_set = set(retry_ids)
        return {
            **item,
            "component_ids": sorted(retry_ids),
            "proof_task_by_component": {
                component_id: _text(task_map.get(component_id))
                for component_id in sorted(retry_ids)
            },
            "reason": "Duplicate-task guard kept UNKNOWN proof actionable because external wait/replacement is not causally authorized.",
            "dispatch_guarded": True,
            "dispatch_guard_bypass_reason": (
                "untried_authoritative_source"
                if any(has_untried_authoritative_source(_dict(selected_by_id.get(cid))) for cid in retry_set)
                else "unknown_proof_not_terminal"
            ),
        }

    # Persist terminal waits first. Any replaceable component omitted from this
    # one returned action remains unresolved and is rescheduled on the next turn.
    if wait_ids:
        return {
            "action": "mark_external_evidence_wait",
            "stage": "PART_EVIDENCE",
            "component_ids": sorted(wait_ids),
            "proof_task_by_component": {
                component_id: _text(task_map.get(component_id)) for component_id in sorted(wait_ids)
            },
            "reason": "Dispatch guard prevented a third execution of the same identity/source-scoped network proof task.",
            "deterministic_first": True,
            "dispatch_guarded": True,
        }

    return {
        "action": "resolve_primary_parts",
        "stage": "PART_SELECTION",
        "component_ids": sorted(replacement_ids),
        "proof_task_by_component": {
            component_id: "SELECT_COMPATIBLE_REPLACEMENT" for component_id in sorted(replacement_ids)
        },
        "reason": "Authoritative deterministic state, not proof exhaustion, authorizes one bounded compatible-replacement lane.",
        "deterministic_first": False,
        "dispatch_guarded": True,
    }


def _provider_failure_kind(item: Mapping[str, Any]) -> str:
    text = " ".join((
        _text(item.get("error_type")), _text(item.get("error")), _text(item.get("status")),
    )).lower()
    if any(token in text for token in ("timeout", "timed out", "connection", "unavailable", "rate limit", "429", "503", "502")):
        return "API_PROVIDER_UNAVAILABLE"
    return "PROVIDER_ERROR"


def _sanitize_provider_failure(item: Mapping[str, Any]) -> dict[str, Any]:
    """Compact provider diagnostics without stack traces, documents, or secrets."""
    safe = {
        "failure_kind": _provider_failure_kind(item),
        "operation": _text(item.get("operation")),
        "component_id": _text(item.get("component_id")),
        "provider_attempt": item.get("provider_attempt"),
        "retry_exhausted": item.get("retry_exhausted") is True,
        "error_type": _text(item.get("error_type")),
        "error": _text(item.get("error"))[:500],
    }
    return {key: value for key, value in safe.items() if value not in (None, "", False)}


def _part_failure_classifications(design: Mapping[str, Any]) -> list[dict[str, Any]]:
    attempt = _dict(design.get("part_resolution_attempt"))
    rows: list[dict[str, Any]] = []
    for item in _list(attempt.get("unresolved_parts")):
        if not isinstance(item, Mapping):
            continue
        reason = _text(item.get("final_unresolved_reason"))
        reason_lower = reason.lower()
        wait_state = _token(item.get("resolution_wait_state"))
        if "no compatible" in reason_lower:
            kind = "NO_COMPATIBLE_CANDIDATE"
        elif wait_state == "waiting_for_external_evidence" or any(
            token in reason_lower for token in ("documentation", "datasheet", "manual", "evidence is incomplete", "could not be authoritatively verified")
        ):
            kind = "MANUFACTURER_DOCUMENT_UNAVAILABLE"
        elif _list(item.get("provider_errors")):
            kind = "API_PROVIDER_UNAVAILABLE"
        else:
            continue
        rows.append({
            "kind": kind,
            "part_id": _text(item.get("part_id")),
            "architecture_identity": _text(item.get("architecture_identity")),
            "reason": reason[:500],
        })
    return rows


def _provider_exhaustion_summary(
    design: Mapping[str, Any],
    context: ElectricalRealizationRecoveryContext,
) -> dict[str, Any]:
    # Every sanitized provider failure represents one bounded failed recovery
    # attempt. ``retry_exhausted`` is useful metadata when a provider exposes it,
    # but absence of that optional flag must not make timeout attempts invisible.
    exhausted_failures = list(context.provider_failures)
    by_component: dict[str, int] = {}
    global_failures = 0
    for item in exhausted_failures:
        component_id = _text(item.get("component_id"))
        if component_id:
            by_component[component_id] = by_component.get(component_id, 0) + 1
        else:
            global_failures += 1
    locally_exhausted_components = sorted(
        component_id
        for component_id, count in by_component.items()
        if count >= context.max_provider_failures
    )
    classifications = _part_failure_classifications(design)
    return {
        "exhausted": bool(
            global_failures >= context.max_provider_failures
            or locally_exhausted_components
        ),
        "failure_count": len(context.provider_failures),
        "exhausted_failure_count": len(exhausted_failures),
        "locally_exhausted_component_ids": locally_exhausted_components,
        "global_exhausted_failure_count": global_failures,
        "classifications": classifications,
    }


def _same_scope_tail(context: ElectricalRealizationRecoveryContext) -> list[dict[str, Any]]:
    """Return consecutive real actions operating on the same targeted workset.

    A sequence of different component batches may legitimately leave global
    readiness unchanged. Treating those distinct batches as one repeated stall
    caused recovery to stop after only a few of many unresolved components.
    """
    history = context.action_history
    if not history:
        return []
    last = _dict(history[-1])
    signature = _text(last.get("scope_signature")) or _stable_hash({
        "action": _text(last.get("action")),
        "component_ids": sorted(_unique_text(_list(last.get("target_component_ids")))),
        "interface_ids": sorted(_unique_text(_list(last.get("target_interface_ids")))),
    })
    tail: list[dict[str, Any]] = []
    for raw in reversed(history):
        item = _dict(raw)
        item_signature = _text(item.get("scope_signature")) or _stable_hash({
            "action": _text(item.get("action")),
            "component_ids": sorted(_unique_text(_list(item.get("target_component_ids")))),
            "interface_ids": sorted(_unique_text(_list(item.get("target_interface_ids")))),
        })
        if item_signature != signature:
            break
        tail.append(item)
    tail.reverse()
    return tail


def _oscillating(context: ElectricalRealizationRecoveryContext) -> bool:
    tail = _same_scope_tail(context)
    if len(tail) < 3 or len(context.real_action_state_hashes) < len(tail):
        return False
    hashes = context.real_action_state_hashes[-len(tail):]
    return len(hashes) >= 3 and hashes[-1] == hashes[-3] and hashes[-1] != hashes[-2]


def _identical_state_limit_reached(context: ElectricalRealizationRecoveryContext) -> bool:
    tail = _same_scope_tail(context)
    if len(tail) <= context.max_identical_states or len(context.real_action_state_hashes) < len(tail):
        return False
    hashes = context.real_action_state_hashes[-len(tail):]
    current = hashes[-1]
    consecutive = 0
    for value in reversed(hashes):
        if value != current:
            break
        consecutive += 1
    return consecutive > context.max_identical_states


def _identical_revision_limit_reached(context: ElectricalRealizationRecoveryContext) -> bool:
    tail = _same_scope_tail(context)
    if len(tail) <= context.max_identical_states or len(context.real_action_revision_hashes) < len(tail):
        return False
    hashes = context.real_action_revision_hashes[-len(tail):]
    current = hashes[-1]
    consecutive = 0
    for value in reversed(hashes):
        if value != current:
            break
        consecutive += 1
    return consecutive > context.max_identical_states


def _no_measurable_progress(context: ElectricalRealizationRecoveryContext) -> bool:
    tail = _same_scope_tail(context)
    return bool(
        len(tail) > context.max_identical_states
        and all(_dict(item.get("progress")).get("measurable_progress") is not True for item in tail)
    )


def _evidence_unavailable(design: Mapping[str, Any], context: ElectricalRealizationRecoveryContext) -> bool:
    part_status = _token(design.get("part_resolution_status"))
    evidence_blocked = part_status in {"parts_unresolved", "evidence_incomplete"}
    if not evidence_blocked:
        return False
    summary = _dict(design.get("part_resolution_summary"))
    unresolved_ids = set(_unique_text([
        *_list(summary.get("unresolved_component_ids")),
        *_list(summary.get("evidence_incomplete_component_ids")),
    ]))
    exhausted_counts: dict[str, int] = {}
    global_failures = 0
    for item in context.provider_failures:
        component_id = _text(item.get("component_id"))
        if component_id:
            exhausted_counts[component_id] = exhausted_counts.get(component_id, 0) + 1
        else:
            global_failures += 1
    if global_failures >= context.max_provider_failures:
        return True
    exhausted_components = {
        component_id
        for component_id, count in exhausted_counts.items()
        if count >= context.max_provider_failures
    }
    return bool(unresolved_ids and unresolved_ids.issubset(exhausted_components))


def _provider_retry_pending(design: Mapping[str, Any], context: ElectricalRealizationRecoveryContext) -> bool:
    part_status = _token(design.get("part_resolution_status"))
    evidence_blocked = part_status in {"parts_unresolved", "evidence_incomplete"}
    return bool(
        evidence_blocked
        and context.provider_failures
        and not _evidence_unavailable(design, context)
    )


def _actionable_blocker_roots(
    design: Mapping[str, Any],
    blockers: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    return [
        item for item in _normalized_findings(design, blockers)
        if _token(item.get("classification") or item.get("severity")) == "blocker"
        and item.get("is_root_cause_representative") is True
    ]


def _unresolved_primary_part_ids(design: Mapping[str, Any]) -> set[str]:
    """Return every primary component that still blocks schematic readiness.

    The part-resolution summary is the preferred authority, but bounded provider
    actions can time out before a freshly-built summary is promoted back into the
    request's working revision.  In that window the summary may contain an empty
    unresolved list even though ``parts_ready``/``schematic_parts_ready`` is false.
    Treating that transient projection as "zero unresolved roots" produced the
    misleading INTERNAL_REALIZATION_ERROR seen after three scoped web timeouts.

    Readiness is deterministic and cannot promote a part, so it is safe to use it
    only as a fallback *classification ledger*: required components that are not
    schematic-ready remain unresolved until an authoritative proof says otherwise.
    """
    body = _dict(design)
    summary = _dict(body.get("part_resolution_summary"))
    unresolved = set(_unique_text([
        *_list(summary.get("unresolved_component_ids")),
        *_list(summary.get("evidence_incomplete_component_ids")),
        *_list(summary.get("schematic_evidence_incomplete_component_ids")),
    ]))
    if unresolved:
        return unresolved

    if body.get("parts_ready") is True and body.get("schematic_parts_ready") is True:
        return set()

    readiness = build_progressive_realization_readiness(body)
    required_ids = set(_unique_text(_list(summary.get("required_component_ids"))))
    if not required_ids:
        required_ids = {
            _text(item.get("component_id"))
            for item in _list(readiness.get("component_readiness"))
            if isinstance(item, Mapping) and _text(item.get("component_id"))
        }
    schematic_ready_ids = set(_unique_text(_list(readiness.get("schematic_ready_component_ids"))))
    if required_ids and body.get("schematic_parts_ready") is not True:
        return required_ids - schematic_ready_ids
    return set()


def _part_wait_covers_all_unresolved(design: Mapping[str, Any], wait_key: str) -> bool:
    summary = _dict(design.get("part_resolution_summary"))
    unresolved = _unresolved_primary_part_ids(design)
    waiting = set(_unique_text(_list(summary.get(wait_key))))
    return bool(unresolved and unresolved.issubset(waiting))


def _all_unresolved_external_wait_eligible(design: Mapping[str, Any]) -> bool:
    unresolved = _unresolved_primary_part_ids(design)
    if not unresolved:
        return False
    parts = {
        _text(item.get("component_id")): _dict(item)
        for item in _list(_dict(design).get("selected_parts"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }
    return all(
        component_id in parts
        and external_evidence_wait_eligible(parts[component_id], exhausted=True)
        for component_id in unresolved
    )


def _stage_budget_key(stage_name: str) -> str:
    return {
        "PART_SELECTION": "part_discovery_attempts",
        "PART_EVIDENCE": "evidence_retrieval_attempts",
        "PHYSICAL_TERMINALS": "terminal_resolution_attempts",
        "SUPPORT_SYNTHESIS": "support_synthesis_attempts",
        "ERC_REPAIR": "erc_repair_attempts",
    }.get(stage_name, "")


def _record_failure_classification(
    context: ElectricalRealizationRecoveryContext,
    *,
    kind: str,
    stage: str,
    reason: str,
) -> None:
    row = {"kind": kind, "stage": stage, "reason": reason}
    if row not in context.failure_classifications:
        context.failure_classifications.append(row)


def _termination(
    design: Mapping[str, Any],
    blockers: Sequence[Mapping[str, Any]],
    context: ElectricalRealizationRecoveryContext,
) -> tuple[str, str] | None:
    if deterministic_release_ready(design):
        return (COMPLETE_REVIEWABLE, "all_release_gates_passed")

    # Classify the active stage from the same context-aware queue the scheduler
    # will actually execute. ``current_realization_stage`` intentionally has a
    # context-free fallback for display, but using that fallback for termination
    # can mislabel a PART_EVIDENCE timeout as PHYSICAL_TERMINALS (or another
    # downstream stage) and then report a false internal missing-root error.
    progressive_queue = progressive_realization_work_queue(design, context, blockers)
    stage = current_realization_stage(design, blockers)
    queued_stage_name = _text(_dict(progressive_queue[0]).get("stage")) if progressive_queue else ""
    stage_name = queued_stage_name or _text(stage.get("stage"))
    unresolved_stage = not deterministic_release_ready(design)
    actionable_roots = _actionable_blocker_roots(design, blockers)
    next_progressive_action = _text(_dict(progressive_queue[0]).get("action")) if progressive_queue else ""

    decisions = user_decision_requirements(design, blockers)
    if decisions:
        context.user_decision_requirements = decisions
        # A user-wait root is terminal only after every currently reachable
        # deterministic downstream task for other dependency islands has run.
        # The progressive queue is the authority for that distinction.
        targeted_progress = bool(progressive_queue and (
            _list(_dict(progressive_queue[0]).get("component_ids"))
            or _list(_dict(progressive_queue[0]).get("interface_ids"))
        ))
        if (
            next_progressive_action == "waiting_for_user_decision"
            or (next_progressive_action == "hydrate_physical_terminals" and not targeted_progress)
        ):
            return (WAITING_FOR_USER_DECISION, "genuine_engineering_decision_required")

    external_wait = external_evidence_requirements(design, blockers)
    if external_wait:
        context.external_evidence_requirements = external_wait
        for item in _part_failure_classifications(design):
            if item not in context.failure_classifications:
                context.failure_classifications.append(item)
        # Do not freeze ready subgraphs just because another island is waiting
        # on the network. Only stop once the queue itself says no reachable
        # terminal/support/netlist work remains.
        if next_progressive_action == "waiting_for_external_evidence":
            return (WAITING_FOR_EXTERNAL_EVIDENCE, "manufacturer_or_document_evidence_unavailable")

    # Global request budgets are absolute. Provider retry eligibility may affect
    # the *classification* of a stop, but it can never authorize operation N+1
    # after the global operation/wall-clock envelope is exhausted.
    global_exhausted = context.operation_count >= int(context.max_global_operations or context.max_iterations)
    elapsed_exhausted = context.elapsed_seconds >= context.max_elapsed_seconds
    if global_exhausted or elapsed_exhausted:
        if context.operation_count <= 0:
            _record_failure_classification(
                context,
                kind="INTERNAL_ORCHESTRATION_FAILED_TO_ATTEMPT_RESOLUTION",
                stage=stage_name,
                reason="The global recovery envelope elapsed before any realization operation was attempted.",
            )
            return (INTERNAL_REALIZATION_ERROR, "global_budget_elapsed_without_recovery_operation")
        unresolved_parts = _unresolved_primary_part_ids(design)
        if unresolved_parts and _part_wait_covers_all_unresolved(design, "waiting_for_external_evidence_component_ids"):
            return (WAITING_FOR_EXTERNAL_EVIDENCE, "global_budget_exhausted_waiting_for_external_evidence")
        if unresolved_parts and _part_wait_covers_all_unresolved(design, "waiting_for_user_decision_component_ids"):
            return (WAITING_FOR_USER_DECISION, "global_budget_exhausted_waiting_for_user_decision")
        reason = "global_operation_budget_exhausted" if global_exhausted else "global_wall_clock_budget_exhausted"
        if unresolved_parts:
            reason += "_with_unresolved_parts"
        return (AUTOMATIC_RECOVERY_EXHAUSTED, reason)

    deterministic_progress_actions = {
        "review_implementation_compatibility",
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
        "run_local_erc",
    }
    if _evidence_unavailable(design, context) and next_progressive_action not in deterministic_progress_actions:
        _record_failure_classification(
            context,
            kind="API_PROVIDER_UNAVAILABLE",
            stage=stage_name,
            reason="External provider retries were exhausted.",
        )
        if _all_unresolved_external_wait_eligible(design):
            return (WAITING_FOR_EXTERNAL_EVIDENCE, "provider_failures_exhausted")
        return (AUTOMATIC_RECOVERY_EXHAUSTED, "provider_failures_exhausted_without_external_wait_eligibility")
    if _provider_retry_pending(design, context):
        # Provider retry eligibility cannot bypass a depleted global/action/phase
        # budget. Only keep the loop alive when the scheduler can actually execute
        # the currently reachable work item.
        if not next_progressive_action or context.action_budget_available(next_progressive_action):
            return None

    # Preserve the pre-budget invariant: an expired global request that never
    # executed a recovery operation is an orchestration failure, not an
    # evidence/provider wait. Phase budgets only classify work that had usable
    # request time but exhausted its own reserved slice.
    if context.operation_count <= 0 and context.deadline_exceeded:
        _record_failure_classification(
            context,
            kind="INTERNAL_ORCHESTRATION_FAILED_TO_ATTEMPT_RESOLUTION",
            stage=stage_name,
            reason="The global recovery envelope elapsed before any realization operation was attempted.",
        )
        return (INTERNAL_REALIZATION_ERROR, "global_budget_elapsed_without_recovery_operation")

    # Wall-clock phase reservations are hard scheduling boundaries. An
    # unresolved provider lane that has spent its slice becomes an explicit
    # partial/wait state so terminal/support/netlist/ERC reservations remain
    # usable. Deterministic lanes use AUTO_EXHAUSTED rather than pretending a
    # network dependency exists.
    phase_exhausted_items = []
    for item in progressive_queue:
        action = _text(item.get("action"))
        phase = context.phase_for_action(action)
        if phase and not context.action_budget_available(action):
            phase_exhausted_items.append((phase, action))
    if phase_exhausted_items:
        still_available = any(
            _text(item.get("action")) not in {"waiting_for_user_decision", "waiting_for_external_evidence"}
            and context.action_budget_available(_text(item.get("action")))
            for item in progressive_queue
        )
        if not still_available:
            unresolved_parts = _unresolved_primary_part_ids(design)
            # Classify the causal unresolved root, not whichever deterministic
            # queue entry happens to sort first. With unresolved parts, terminal
            # exhaustion is downstream fallout rather than the root cause.
            if unresolved_parts:
                causal_candidates = [
                    pair for pair in phase_exhausted_items
                    if pair[1] in {"resolve_primary_parts", "resolve_evidence"}
                ]
                if causal_candidates:
                    phase, action = causal_candidates[0]
                else:
                    stage_token = _text(stage_name).casefold()
                    phase = "part_selection_evidence" if "selection" in stage_token else "targeted_unresolved_retry"
                    action = "resolve_primary_parts" if phase == "part_selection_evidence" else "resolve_evidence"
            else:
                phase, action = phase_exhausted_items[0]
            marker = {"phase": phase, "action": action, "reason": "phase_budget_exhausted"}
            if marker not in context.phase_budget_exhaustions:
                context.phase_budget_exhaustions.append(marker)
            _record_failure_classification(
                context,
                kind="PHASE_BUDGET_EXHAUSTED",
                stage=stage_name,
                reason=f"{phase} exhausted while preserving downstream phase reservations.",
            )
            if unresolved_parts and _part_wait_covers_all_unresolved(design, "waiting_for_external_evidence_component_ids"):
                return (WAITING_FOR_EXTERNAL_EVIDENCE, f"{phase}_phase_budget_exhausted_waiting_for_external_evidence")
            if unresolved_parts and _part_wait_covers_all_unresolved(design, "waiting_for_user_decision_component_ids"):
                return (WAITING_FOR_USER_DECISION, f"{phase}_phase_budget_exhausted_waiting_for_user_decision")
            return (AUTOMATIC_RECOVERY_EXHAUSTED, f"{phase}_phase_budget_exhausted")

    if context.action_timeouts:
        latest_timeout = context.action_timeouts[-1]
        timed_action = _text(latest_timeout.get("operation"))
        # An action deadline is a bounded *attempt* failure, not by itself a
        # terminal state for the whole 600s recovery envelope.  Keep rotating
        # through distinct targeted worksets while phase/global budgets remain.
        # Scope-aware stall detection, provider exhaustion, phase reservations,
        # and the global operation/wall-clock limits below remain the authorities
        # that can stop recovery.  This prevents a single 120s web stall from
        # producing operations=1/N AUTOMATIC_RECOVERY_EXHAUSTED.
        _record_failure_classification(
            context,
            kind="BOUNDED_ACTION_TIMEOUT",
            stage=stage_name,
            reason=f"{timed_action or 'realization'} exceeded its per-action deadline; recovery may continue on another bounded scope.",
        )

    if context.internal_errors:
        latest = context.internal_errors[-1]
        _record_failure_classification(
            context,
            kind="INTERNAL_REALIZATION_OPERATION_ERROR",
            stage=stage_name,
            reason=_text(latest.get("message")) or "An internal realization operation failed.",
        )
        return (INTERNAL_REALIZATION_ERROR, "internal_operation_failed")

    # A no-op returned for an actionable incomplete stage is an orchestration
    # defect. Re-reading the same state may never be turned into "budget
    # exhausted" because no recovery work was actually attempted.
    if (
        unresolved_stage
        and context.operation_count == 0
        and context.consecutive_no_op_actions > context.max_identical_states
    ):
        _record_failure_classification(
            context,
            kind="INTERNAL_ORCHESTRATION_FAILED_TO_ATTEMPT_RESOLUTION",
            stage=stage_name,
            reason="The recovery loop selected an action but the executor reported no operation.",
        )
        return (INTERNAL_REALIZATION_ERROR, "orchestration_failed_to_attempt_resolution")

    repeated_stall = (
        _oscillating(context)
        or _identical_revision_limit_reached(context)
        or _identical_state_limit_reached(context)
        or _no_measurable_progress(context)
    )
    if repeated_stall:
        # Global no-progress counters must not stop recovery merely because three
        # *different* bounded component scopes timed out. If the scheduler still
        # has an executable scope that has not itself exhausted the repeat limit,
        # rotate to it while wall-clock/global/phase budget remains. This is what
        # makes a 16-part design use the recovery envelope across components rather
        # than interpreting three unrelated website stalls as one repeated root.
        if (
            progressive_queue
            and not context.deadline_exceeded
            and context.operation_count < int(context.max_global_operations or context.max_iterations)
        ):
            scoped_item = next_realization_work_item(design, context, blockers)
            scoped_action = _text(scoped_item.get("action"))
            scoped_components = _unique_text(_list(scoped_item.get("component_ids")))
            scoped_interfaces = _unique_text(_list(scoped_item.get("interface_ids")))
            if (
                scoped_action not in {"", "waiting_for_user_decision", "waiting_for_external_evidence"}
                and context.action_budget_available(scoped_action)
                and (scoped_components or scoped_interfaces)
            ):
                matching_no_progress = 0
                saw_scoped_action_history = False
                wanted_components = set(scoped_components)
                wanted_interfaces = set(scoped_interfaces)
                for raw_history in context.action_history:
                    history = _dict(raw_history)
                    if _text(history.get("action")) != scoped_action:
                        continue
                    history_components = set(_unique_text(_list(history.get("target_component_ids"))))
                    history_interfaces = set(_unique_text(_list(history.get("target_interface_ids"))))
                    if history_components or history_interfaces:
                        saw_scoped_action_history = True
                    same_scope = (
                        (wanted_components and history_components == wanted_components)
                        or (wanted_interfaces and history_interfaces == wanted_interfaces)
                    )
                    if same_scope and _dict(history.get("progress")).get("measurable_progress") is not True:
                        matching_no_progress += 1
                if saw_scoped_action_history and matching_no_progress <= context.max_identical_states:
                    return None

        if actionable_roots:
            if _oscillating(context):
                return (AUTOMATIC_RECOVERY_EXHAUSTED, "a_b_a_oscillation_detected")
            if _identical_revision_limit_reached(context):
                return (AUTOMATIC_RECOVERY_EXHAUSTED, "identical_meaningful_revision_repeated")
            if _identical_state_limit_reached(context):
                return (AUTOMATIC_RECOVERY_EXHAUSTED, "identical_real_action_state_repeated")
            return (AUTOMATIC_RECOVERY_EXHAUSTED, "no_measurable_progress_after_real_actions")
        # Part-selection/evidence state has its own authoritative unresolved-ID
        # ledger. A normalization edge case that temporarily yields zero blocker
        # representatives must not turn known unresolved parts into an internal
        # orchestration failure after real recovery work was attempted.
        unresolved_parts = _unresolved_primary_part_ids(design)
        if unresolved_parts:
            if _part_wait_covers_all_unresolved(design, "waiting_for_external_evidence_component_ids"):
                return (WAITING_FOR_EXTERNAL_EVIDENCE, "all_unresolved_parts_waiting_for_external_evidence")
            if _part_wait_covers_all_unresolved(design, "waiting_for_user_decision_component_ids"):
                return (WAITING_FOR_USER_DECISION, "all_unresolved_parts_waiting_for_user_decision")
            return (AUTOMATIC_RECOVERY_EXHAUSTED, "unresolved_part_resolution_after_bounded_actions")
        _record_failure_classification(
            context,
            kind="INTERNAL_ORCHESTRATION_FAILED_TO_ESTABLISH_ROOT_CAUSE",
            stage=stage_name,
            reason="Required stage remained incomplete after real actions but no actionable root cause exists.",
        )
        return (INTERNAL_REALIZATION_ERROR, "incomplete_stage_without_actionable_root_cause")

    # Stage-specific budgets are separate from the global operation envelope.
    # Provider/evidence exhaustion is a wait state; internal repair exhaustion is
    # only AUTO_EXHAUSTED when a real actionable root remains.
    budget_key = _stage_budget_key(stage_name)
    if budget_key:
        limits = context.budget_limits()
        usage = context.budget_usage()
        if int(usage.get(budget_key) or 0) >= int(limits.get(budget_key) or 0):
            if budget_key in {"part_discovery_attempts", "evidence_retrieval_attempts", "terminal_resolution_attempts"} and context.provider_failures:
                _record_failure_classification(
                    context,
                    kind="API_PROVIDER_UNAVAILABLE",
                    stage=stage_name,
                    reason=f"{budget_key} exhausted with provider failures.",
                )
                if _all_unresolved_external_wait_eligible(design):
                    return (WAITING_FOR_EXTERNAL_EVIDENCE, f"{budget_key}_exhausted_with_provider_failures")
                return (AUTOMATIC_RECOVERY_EXHAUSTED, f"{budget_key}_exhausted_with_provider_failures_without_external_wait_eligibility")
            if actionable_roots:
                return (AUTOMATIC_RECOVERY_EXHAUSTED, f"{budget_key}_exhausted")
            unresolved_parts = _unresolved_primary_part_ids(design)
            if unresolved_parts:
                if _part_wait_covers_all_unresolved(design, "waiting_for_external_evidence_component_ids"):
                    return (WAITING_FOR_EXTERNAL_EVIDENCE, f"{budget_key}_exhausted_waiting_for_external_evidence")
                if _part_wait_covers_all_unresolved(design, "waiting_for_user_decision_component_ids"):
                    return (WAITING_FOR_USER_DECISION, f"{budget_key}_exhausted_waiting_for_user_decision")
                return (AUTOMATIC_RECOVERY_EXHAUSTED, f"{budget_key}_exhausted_with_unresolved_parts")
            _record_failure_classification(
                context,
                kind="INTERNAL_ORCHESTRATION_FAILED_TO_ESTABLISH_ROOT_CAUSE",
                stage=stage_name,
                reason=f"{budget_key} exhausted while the stage remained incomplete with zero actionable roots.",
            )
            return (INTERNAL_REALIZATION_ERROR, f"{budget_key}_exhausted_without_actionable_root")

    return None


def termination_for_context(
    design: Mapping[str, Any],
    blockers: Sequence[Mapping[str, Any]],
    context: ElectricalRealizationRecoveryContext,
) -> tuple[str, str] | None:
    """Public stop-decision wrapper used by streaming orchestration."""
    return _termination(design, blockers, context)


AdvanceOnce = Callable[[str, ElectricalRealizationRecoveryContext], tuple[dict[str, Any], dict[str, Any]]]
GateCheck = Callable[[], tuple[bool, dict[str, Any], list[dict[str, Any]]]]
IterationCallback = Callable[[str, dict[str, Any], list[dict[str, Any]], ElectricalRealizationRecoveryContext, dict[str, Any]], None]


def converge_electrical_realization(
    *,
    initial_design: Mapping[str, Any] | None,
    initial_blockers: Sequence[Mapping[str, Any]] = (),
    advance_once: AdvanceOnce,
    gate_check: GateCheck,
    on_iteration: IterationCallback | None = None,
    context: ElectricalRealizationRecoveryContext | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], ElectricalRealizationRecoveryContext]:
    """Advance Electrical Realization until one canonical terminal state."""
    ctx = context or ElectricalRealizationRecoveryContext()
    design = dict(initial_design or {})
    blockers = [dict(item) for item in initial_blockers if isinstance(item, Mapping)]

    # Initial state participates in repeat/oscillation detection but is not an
    # automatic attempt itself.
    ctx.record_state(design, blockers, action="initial", diagnostics={})
    initial_stop = _termination(design, blockers, ctx)
    if initial_stop is not None:
        ctx.stop_category, ctx.stop_reason = initial_stop
        return design, blockers, ctx

    while True:
        action = next_realization_action(design, ctx, blockers)
        # Waiting states are scheduler terminal states, not executable
        # engineering operations. The streaming endpoint already enforces this
        # contract; keep the reusable convergence helper consistent so test/live
        # orchestration can never dispatch a synthetic waiting action to a
        # provider or deterministic realization stage.
        if action == "waiting_for_external_evidence":
            ctx.stop_category = WAITING_FOR_EXTERNAL_EVIDENCE
            ctx.stop_reason = "manufacturer_or_document_evidence_unavailable"
            return design, blockers, ctx
        if action == "waiting_for_user_decision":
            ctx.stop_category = WAITING_FOR_USER_DECISION
            ctx.stop_reason = "genuine_engineering_decision_required"
            return design, blockers, ctx
        if action in {"phase_budget_exhausted", "recovery_budget_exhausted", "deterministic_input_stalled"}:
            stop = _termination(design, blockers, ctx)
            if stop is None:
                stop = (AUTOMATIC_RECOVERY_EXHAUSTED, action)
            ctx.stop_category, ctx.stop_reason = stop
            return design, blockers, ctx
        before_metrics = realization_progress_metrics(design, blockers)
        ctx.begin_action(action)
        try:
            advanced, diagnostics = advance_once(action, ctx)
        finally:
            ctx.finish_action(action)
        diagnostics = dict(diagnostics or {})
        operation_performed = diagnostics.get("operation_performed") is not False
        ctx.record_action(action, performed=operation_performed, diagnostics=diagnostics)

        if operation_performed:
            # Validation/gating is required after a real engineering operation.
            # A no-op observation must not spend provider/repair budget *or* run a
            # redundant release-gate validation over an unchanged revision.
            _, gated_design, gated_blockers = gate_check()
            design = dict(gated_design or advanced or {})
            blockers = [dict(item) for item in gated_blockers if isinstance(item, Mapping)]
        else:
            design = dict(advanced or design)
        ctx.record_state(
            design,
            blockers,
            action=action,
            diagnostics=diagnostics,
            before_metrics=before_metrics,
        )
        if on_iteration is not None:
            on_iteration(action, design, blockers, ctx, diagnostics)

        stop = _termination(design, blockers, ctx)
        if stop is not None:
            ctx.stop_category, ctx.stop_reason = stop
            return design, blockers, ctx


__all__ = [
    "AUTOMATIC_RECOVERY_EXHAUSTED",
    "COMPLETE_REVIEWABLE",
    "ElectricalRealizationRecoveryContext",
    "INTERNAL_REALIZATION_ERROR",
    "REALIZATION_STAGES",
    "TERMINAL_STATES",
    "WAITING_FOR_EXTERNAL_EVIDENCE",
    "WAITING_FOR_USER_DECISION",
    "compare_progress_metrics",
    "build_realization_action_timeout_diagnostics",
    "converge_electrical_realization",
    "current_realization_stage",
    "deterministic_action_input_signature",
    "external_evidence_requirements",
    "next_realization_action",
    "next_recovery_action",
    "progress_message_for_action",
    "progress_stage_for_action",
    "realization_stage_snapshot",
    "realization_state_hash",
    "realization_progress_metrics",
    "meaningful_revision_hash",
    "root_signature",
    "semantic_analysis_signature",
    "termination_for_context",
    "unresolved_roots",
    "user_decision_requirements",
    "progressive_realization_work_queue",
]
