"""Dependency-aware electrical finding normalization.

Electrical Realization is progressive: an unresolved prerequisite may make many
later checks impossible to evaluate.  This module preserves those downstream
observations without misreporting every consequence as an independent blocker.

The canonical blocker count is therefore the number of root blocker findings,
not the total number of findings carried by a revision.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import re
from typing import Any, Iterable, Mapping, Sequence

from .implementation_proof import build_implementation_proof, build_schematic_readiness_proof, implementation_identity

BLOCKER = "blocker"
VERIFICATION_REQUIRED = "verification_required"
PENDING_DEPENDENCY = "pending_dependency"
ADVISORY = "advisory"

_DEPENDENCY_ROOT_CODES = {
    "PART_RESOLUTION.EVIDENCE_REQUIRED",
    "PART_RESOLUTION.WAITING_FOR_USER_DECISION",
    "PART_RESOLUTION.WAITING_FOR_EXTERNAL_EVIDENCE",
    "PHYSICAL_TERMINAL.CATALOG_EVIDENCE_REQUIRED",
    "PHYSICAL_TERMINAL.DESIGN_DECISION_REQUIRED",
    "SUPPORT.PROVISIONAL_VALUE",
}

_PART_WAIT_USER = "waiting_for_user_decision"
_PART_WAIT_EXTERNAL = "waiting_for_external_evidence"
_PART_WAIT_TOKENS = {_PART_WAIT_USER, _PART_WAIT_EXTERNAL}

_STAGE_ORDER = {
    "part_resolution": 10,
    "physical_terminal_resolution": 20,
    "support_synthesis": 30,
    "semantic_netlist": 40,
    "erc": 50,
    "render_validation": 60,
    "other": 90,
}


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).lower()).strip("_")


def _list(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple, set)) else []


def _mapping(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def _unique(values: Iterable[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        item = _text(value)
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _stable_id(prefix: str, *parts: Any) -> str:
    raw = "|".join(_text(part) for part in parts)
    return f"{prefix}:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:20]}"


def finding_stage(code: Any) -> str:
    value = _text(code).upper()
    if value.startswith("PART_RESOLUTION.") or value.startswith("ELECTRICAL_REALIZATION.EXACT_PART"):
        return "part_resolution"
    if value.startswith("COMPAT.") or value.startswith("COMPATIBILITY."):
        return "compatibility_review"
    if value.startswith("PHYSICAL_TERMINAL.") or value.startswith("ELECTRICAL_REALIZATION.PHYSICAL_PIN"):
        return "physical_terminal_resolution"
    if value.startswith("SUPPORT.") or value.startswith("ELECTRICAL_REALIZATION.SUPPORT"):
        return "support_synthesis"
    if value.startswith("SEMANTIC_NETLIST."):
        return "semantic_netlist"
    if value.startswith("ERC."):
        return "erc"
    if value.startswith("RENDER.") or value.startswith("SCHEMATIC_RENDER."):
        return "render_validation"
    return "other"


def _classification(finding: Mapping[str, Any]) -> str:
    explicit = _token(finding.get("classification"))
    if explicit in {BLOCKER, VERIFICATION_REQUIRED, PENDING_DEPENDENCY, ADVISORY}:
        return explicit
    severity = _token(finding.get("severity"))
    if severity in {"blocker", "error", "structural_blocker", "structural_blockers", "blocking"} or finding.get("blocking") is True:
        return BLOCKER
    if severity in {"pending", "pending_dependency", "not_evaluated", "not_evaluated_yet"}:
        return PENDING_DEPENDENCY
    if severity in {"verification", "verification_required", "warning", "readiness_obligation", "needs_review", "needs_definition"}:
        return VERIFICATION_REQUIRED
    return ADVISORY


def canonical_finding_identity(finding: Mapping[str, Any]) -> str:
    """Stable semantic identity; deliberately excludes human-readable message text."""
    code = _text(finding.get("code") or finding.get("rule_id") or "ELECTRICAL.FINDING")
    subject_id = _text(
        finding.get("subject_id")
        or finding.get("entity_id")
        or finding.get("terminal_id")
        or finding.get("net_id")
        or finding.get("part_id")
    )
    root = _text(finding.get("root_cause_id"))
    dependency = _text(finding.get("dependency_root_id"))
    return _stable_id("electrical_finding", code, subject_id, root, dependency)


def _indexes(revision: Mapping[str, Any]) -> dict[str, Any]:
    selected = [dict(item) for item in _list(revision.get("selected_parts")) if isinstance(item, Mapping)]
    terminals = [dict(item) for item in _list(revision.get("physical_terminals")) if isinstance(item, Mapping)]
    nets = [dict(item) for item in _list(revision.get("semantic_nets")) if isinstance(item, Mapping)]
    intents = [dict(item) for item in _list(revision.get("interface_intents")) if isinstance(item, Mapping)]
    blocks = [dict(item) for item in _list(revision.get("circuit_blocks")) if isinstance(item, Mapping)]
    circuit_components = [dict(item) for item in _list(revision.get("circuit_components")) if isinstance(item, Mapping)]
    return {
        "selected_by_id": {_text(item.get("id")): item for item in selected if _text(item.get("id"))},
        "selected_by_component": {_text(item.get("component_id")): item for item in selected if _text(item.get("component_id"))},
        "terminal_by_id": {_text(item.get("id")): item for item in terminals if _text(item.get("id"))},
        "net_by_id": {_text(item.get("id")): item for item in nets if _text(item.get("id"))},
        "intent_by_id": {
            key: item
            for item in intents
            for key in [_text(item.get("architecture_interface_id") or item.get("id"))]
            if key
        },
        "block_by_id": {_text(item.get("id")): item for item in blocks if _text(item.get("id"))},
        "circuit_component_by_id": {_text(item.get("id")): item for item in circuit_components if _text(item.get("id"))},
    }


def _net_components(net: Mapping[str, Any]) -> list[str]:
    return _unique(
        endpoint.get("component_id")
        for endpoint in _list(net.get("endpoints"))
        if isinstance(endpoint, Mapping)
    )


def _scope(finding: Mapping[str, Any], revision: Mapping[str, Any], indexes: Mapping[str, Any]) -> dict[str, list[str]]:
    metadata = _mapping(finding.get("metadata"))
    trace = _mapping(finding.get("traceability"))
    code = _text(finding.get("code") or finding.get("rule_id"))
    subject_type = _token(finding.get("subject_type") or finding.get("entity_type"))
    subject_id = _text(finding.get("subject_id") or finding.get("entity_id"))

    part_ids = _unique([
        *_list(finding.get("affected_part_ids")),
        *_list(metadata.get("affected_parts")),
        finding.get("part_id"),
    ])
    terminal_ids = _unique([
        *_list(finding.get("affected_terminal_ids")),
        *_list(metadata.get("affected_terminals")),
        finding.get("terminal_id"),
    ])
    net_ids = _unique([
        *_list(finding.get("affected_net_ids")),
        *_list(metadata.get("affected_nets")),
        finding.get("net_id"),
    ])
    block_ids = _unique([
        *_list(finding.get("affected_circuit_block_ids")),
        *_list(metadata.get("affected_circuit_blocks")),
        finding.get("circuit_block_id"),
    ])
    component_ids = _unique([
        *_list(finding.get("affected_component_ids")),
        *_list(trace.get("architecture_component_ids")),
        *_list(metadata.get("affected_components")),
    ])

    if subject_type in {"component", "architecture_component"} and subject_id:
        component_ids = _unique([*component_ids, subject_id])
    if subject_type in {"physical_terminal", "terminal"} and subject_id:
        terminal_ids = _unique([*terminal_ids, subject_id])
    if subject_type in {"semantic_net", "net"} and subject_id:
        net_ids = _unique([*net_ids, subject_id])
    if subject_type in {"circuit_component"} and subject_id:
        circuit_component = _mapping(indexes["circuit_component_by_id"].get(subject_id))
        block_ids = _unique([*block_ids, circuit_component.get("circuit_block_id")])
        component_ids = _unique([*component_ids, circuit_component.get("owner_component_id")])
    if subject_type in {"circuit_block"} and subject_id:
        block_ids = _unique([*block_ids, subject_id])

    # Endpoint subjects are commonly "<interface>:source" or "<net>:<endpoint>".
    # Recover their owners from canonical records rather than parsing messages.
    if subject_type in {"interface_endpoint", "interface_intent"} or code.startswith("PHYSICAL_TERMINAL."):
        interface_id = subject_id.split(":source", 1)[0].split(":target", 1)[0]
        intent = _mapping(indexes["intent_by_id"].get(interface_id))
        component_ids = _unique([
            *component_ids,
            _mapping(intent.get("source")).get("component_id"),
            _mapping(intent.get("target")).get("component_id"),
        ])

    for terminal_id in list(terminal_ids):
        terminal = _mapping(indexes["terminal_by_id"].get(terminal_id))
        component_ids = _unique([*component_ids, terminal.get("component_id")])
        part_ids = _unique([*part_ids, terminal.get("part_id")])

    for part_id in list(part_ids):
        selected = _mapping(indexes["selected_by_id"].get(part_id))
        component_ids = _unique([*component_ids, selected.get("component_id")])

    # Add any net that is a prefix of a semantic endpoint subject.
    if code.startswith("SEMANTIC_NETLIST.") and subject_id:
        for net_id in indexes["net_by_id"]:
            if subject_id == net_id or subject_id.startswith(net_id + ":"):
                net_ids = _unique([*net_ids, net_id])
                break
    for net_id in list(net_ids):
        net = _mapping(indexes["net_by_id"].get(net_id))
        component_ids = _unique([*component_ids, *_net_components(net)])
        block_ids = _unique([*block_ids, *_list(net.get("circuit_block_ids"))])
        terminal_ids = _unique([
            *terminal_ids,
            *(
                endpoint.get("physical_terminal_id")
                for endpoint in _list(net.get("endpoints"))
                if isinstance(endpoint, Mapping)
            ),
        ])
        part_ids = _unique([
            *part_ids,
            *(
                endpoint.get("part_id")
                for endpoint in _list(net.get("endpoints"))
                if isinstance(endpoint, Mapping)
            ),
        ])

    for block_id in list(block_ids):
        block = _mapping(indexes["block_by_id"].get(block_id))
        component_ids = _unique([*component_ids, block.get("owner_component_id")])

    return {
        "component_ids": component_ids,
        "part_ids": part_ids,
        "terminal_ids": terminal_ids,
        "net_ids": net_ids,
        "block_ids": block_ids,
    }


def _scopes_overlap(left: Mapping[str, Sequence[str]], right: Mapping[str, Sequence[str]]) -> bool:
    for key in ("component_ids", "part_ids", "terminal_ids", "net_ids", "block_ids"):
        if set(left.get(key) or ()) & set(right.get(key) or ()):
            return True
    return False


def _part_wait_state(part: Mapping[str, Any], component_id: str, summary: Mapping[str, Any]) -> str:
    """Return only an explicit legal wait state; never infer a wait from missing evidence."""
    user_wait_ids = {
        _text(value) for value in _list(summary.get("waiting_for_user_decision_component_ids")) if _text(value)
    }
    external_wait_ids = {
        _text(value) for value in _list(summary.get("waiting_for_external_evidence_component_ids")) if _text(value)
    }
    if component_id in user_wait_ids:
        return _PART_WAIT_USER
    if component_id in external_wait_ids:
        return _PART_WAIT_EXTERNAL
    for key in ("part_resolution_state", "resolution_state", "resolution_wait_state", "selection_wait_state"):
        state = _token(part.get(key))
        if state in _PART_WAIT_TOKENS:
            return state
    return ""


def _unresolved_reason(part: Mapping[str, Any], proof: Mapping[str, Any], *, evidence_incomplete: bool) -> str:
    if evidence_incomplete:
        missing = _unique(_list(proof.get("missing")))
        if missing:
            return "Required implementation evidence is incomplete: " + ", ".join(missing)
    rejection_reasons = _unique(_list(part.get("rejection_reasons")))
    if rejection_reasons:
        return "; ".join(rejection_reasons)
    unverified = _unique(_list(part.get("unverified_constraints")))
    if unverified:
        return "Required constraints remain unverified: " + ", ".join(unverified)
    if _text(part.get("evidence_resolution_error")):
        return _text(part.get("evidence_resolution_error"))
    if _text(part.get("selection_reason")):
        return _text(part.get("selection_reason"))
    if not _text(proof.get("identity") or implementation_identity(part)):
        return "No exact physical implementation identity has been resolved."
    return "Exact physical implementation resolution is incomplete."


def _part_root_id(part: Mapping[str, Any], component_id: str) -> str:
    # SelectedPart IDs are canonical when available. The architecture component ID
    # is the stable fallback for a required role that has not produced a part yet.
    stable_part_id = _text(part.get("id")) or component_id
    return f"part_resolution:{stable_part_id}"


def _part_root_record(
    *,
    component_id: str,
    role: Mapping[str, Any],
    part: Mapping[str, Any],
    proof: Mapping[str, Any],
    wait_state: str = "",
    evidence_incomplete: bool = False,
) -> dict[str, Any]:
    root_cause_id = _part_root_id(part, component_id)
    implementation_level = _text(
        role.get("implementation_class")
        or part.get("implementation_level")
        or part.get("implementation_class")
    )
    attempted_identity = _text(proof.get("identity") or implementation_identity(part))
    reason = _unresolved_reason(part, proof, evidence_incomplete=evidence_incomplete)
    waiting = wait_state in _PART_WAIT_TOKENS
    if wait_state == _PART_WAIT_USER:
        code = "PART_RESOLUTION.WAITING_FOR_USER_DECISION"
        message = "Exact physical implementation resolution is waiting for an explicit user engineering decision."
    elif wait_state == _PART_WAIT_EXTERNAL:
        code = "PART_RESOLUTION.WAITING_FOR_EXTERNAL_EVIDENCE"
        message = "Exact physical implementation resolution is waiting for explicitly unavailable external evidence."
    else:
        code = "PART_RESOLUTION.UNRESOLVED"
        subject_label = attempted_identity or component_id or "required component"
        message = (
            f"{subject_label}: exact physical implementation is unresolved. "
            f"{reason or 'Maverick must resolve authoritative product evidence before physical-pin wiring.'}"
        )
    return {
        "id": root_cause_id,
        "canonical_finding_id": root_cause_id,
        "code": code,
        "severity": VERIFICATION_REQUIRED if waiting else BLOCKER,
        "classification": VERIFICATION_REQUIRED if waiting else BLOCKER,
        "subject_type": "component",
        "subject_id": component_id,
        "architecture_component_id": component_id,
        "part_id": _text(part.get("id")),
        "implementation_level": implementation_level,
        "attempted_identity": attempted_identity,
        "reason_unresolved": reason,
        "message": message,
        "root_cause_id": root_cause_id,
        "parent_finding_id": "",
        "dependency_root_id": "",
        "related_issue_count": 0,
        "is_root_cause_representative": True,
        "affected_part_ids": _unique([part.get("id")]),
        "affected_terminal_ids": [],
        "affected_net_ids": [],
        "affected_circuit_block_ids": [],
        "affected_component_ids": [component_id],
        "affected_dependent_counts": {
            "physical_terminal_count": 0,
            "semantic_net_count": 0,
            "support_check_count": 0,
            "erc_check_count": 0,
            "other_count": 0,
            "total": 0,
        },
        "repairability": "waiting_for_user_decision" if wait_state == _PART_WAIT_USER else (
            "waiting_for_external_evidence" if wait_state == _PART_WAIT_EXTERNAL else "automatic_evidence_resolution"
        ),
        "blocking": not waiting,
        "dependency_stage": "part_resolution",
        "metadata": {
            "unresolved_prerequisite": "exact_part_resolution",
            "wait_state": wait_state,
            "proof_missing": _unique(_list(proof.get("missing"))),
            "resolution_diagnostics": deepcopy(_mapping(part.get("resolution_diagnostics"))),
        },
    }


def _unresolved_part_roots(revision: Mapping[str, Any], indexes: Mapping[str, Any]) -> list[dict[str, Any]]:
    roles = {
        _text(item.get("component_id")): dict(item)
        for item in _list(revision.get("implementation_roles"))
        if isinstance(item, Mapping)
        and _text(item.get("component_id"))
        and item.get("included_in_electrical_realization") is not False
        and _token(item.get("implementation_class")) != "mechanical_only"
    }
    selected_by_component = indexes["selected_by_component"]
    summary = _mapping(revision.get("part_resolution_summary"))
    unresolved_ids = {_text(item) for item in _list(summary.get("unresolved_component_ids")) if _text(item)}
    evidence_incomplete_ids = {_text(item) for item in _list(summary.get("evidence_incomplete_component_ids")) if _text(item)}
    schematic_evidence_incomplete_ids = {
        _text(item) for item in _list(summary.get("schematic_evidence_incomplete_component_ids")) if _text(item)
    } if "schematic_evidence_incomplete_component_ids" in summary else set(evidence_incomplete_ids)
    required_summary_ids = {_text(item) for item in _list(summary.get("required_component_ids")) if _text(item)}
    schematic_ready_summary_ids = {
        _text(item) for item in _list(summary.get("schematic_ready_component_ids")) if _text(item)
    } if "schematic_ready_component_ids" in summary else {
        _text(item) for item in _list(summary.get("resolved_component_ids")) if _text(item)
    }
    summary_required_count = int(summary.get("required_component_count") or 0)
    summary_schematic_ready_count = int(
        summary.get("schematic_ready_component_count")
        if "schematic_ready_component_count" in summary
        else summary.get("resolved_component_count")
        or 0
    )
    summary_incomplete_ids = (
        required_summary_ids - schematic_ready_summary_ids
        if required_summary_ids and summary_required_count > summary_schematic_ready_count
        else set()
    )

    # Summary IDs are retained as a fail-closed compatibility path in case a
    # serialized/progressive revision temporarily omits implementation_roles.
    candidate_ids = sorted(set(roles) | unresolved_ids | schematic_evidence_incomplete_ids | required_summary_ids)
    roots: list[dict[str, Any]] = []
    for component_id in candidate_ids:
        role = _mapping(roles.get(component_id))
        part = _mapping(selected_by_component.get(component_id))
        part_level = _token(part.get("implementation_level") or part.get("implementation_class"))
        if role and (_token(role.get("implementation_class")) == "mechanical_only" or role.get("included_in_electrical_realization") is False):
            continue
        if not role and part_level == "mechanical_only":
            continue
        proof_input = dict(part)
        if role and not _text(proof_input.get("implementation_level") or proof_input.get("implementation_class")):
            proof_input["implementation_level"] = _text(role.get("implementation_class"))
        proof = _mapping(part.get("implementation_proof")) or build_implementation_proof(proof_input)
        selection_status = _token(part.get("selection_status"))
        explicitly_unresolved = (
            component_id in unresolved_ids
            or component_id in summary_incomplete_ids
            or not part
            or selection_status in {"unresolved", "unselected", "missing", "failed"}
        )
        evidence_incomplete = (
            component_id in schematic_evidence_incomplete_ids
            or (
                "schematic_evidence_incomplete_component_ids" not in summary
                and selection_status in {"proposed", "evidence_incomplete"}
            )
        )

        # SelectedPart proof is the authority for whether a *schematic-blocking*
        # part root exists. A stale summary from an earlier recovery action must
        # never resurrect a resolved component. Full BOM proof may remain open,
        # but when the narrower schematic-readiness proof is complete that gap is
        # emitted separately as PART_RESOLUTION.BOM_EVIDENCE_INCOMPLETE rather
        # than blocking physical realization.
        schematic_proof = build_schematic_readiness_proof(proof_input)
        try:
            hard_count = max(0, int(part.get("hard_constraint_count") or 0))
        except (TypeError, ValueError):
            hard_count = 0
        hard_ok = bool(not hard_count or part.get("hard_constraint_pass") is True)
        current_schematic_ready = bool(
            part
            and hard_ok
            and (proof.get("complete") is True or schematic_proof.get("complete") is True)
            and selection_status not in {"unresolved", "unselected", "missing", "failed"}
            and _token(part.get("part_resolution_state")) not in {"replacement_required", _PART_WAIT_USER, _PART_WAIT_EXTERNAL}
        )
        if current_schematic_ready:
            continue

        # Legacy document-supported records without a resolution summary are
        # treated as resolved. New production revisions record incomplete proof
        # explicitly in part_resolution_summary or selection_status=proposed.
        if not explicitly_unresolved and not evidence_incomplete:
            continue
        wait_state = _part_wait_state(part, component_id, summary)
        roots.append(_part_root_record(
            component_id=component_id,
            role=role,
            part=part,
            proof=proof,
            wait_state=wait_state,
            evidence_incomplete=evidence_incomplete,
        ))
    return roots


def _bom_evidence_verification_records(revision: Mapping[str, Any], indexes: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Expose procurement/BOM proof gaps without blocking schematic wiring.

    These records exist only for parts whose narrower authoritative electrical
    contract is already schematic-ready. They therefore remain verification
    items and never become dependency roots for physical-terminal/netlist work.
    """
    summary = _mapping(revision.get("part_resolution_summary"))
    component_ids = [
        _text(item) for item in _list(summary.get("bom_evidence_incomplete_component_ids"))
        if _text(item)
    ]
    selected_by_component = indexes["selected_by_component"]
    output: list[dict[str, Any]] = []
    for component_id in component_ids:
        part = _mapping(selected_by_component.get(component_id))
        full_proof = _mapping(part.get("implementation_proof")) or build_implementation_proof(part)
        schematic_proof = build_schematic_readiness_proof(part)
        if schematic_proof.get("complete") is not True:
            continue
        identity = _text(full_proof.get("identity") or implementation_identity(part) or component_id)
        missing = _unique(_list(full_proof.get("missing")))
        finding_id = f"part_bom_verification:{_text(part.get('id')) or component_id}"
        output.append({
            "id": finding_id,
            "canonical_finding_id": finding_id,
            "code": "PART_RESOLUTION.BOM_EVIDENCE_INCOMPLETE",
            "severity": VERIFICATION_REQUIRED,
            "classification": VERIFICATION_REQUIRED,
            "subject_type": "component",
            "subject_id": component_id,
            "architecture_component_id": component_id,
            "part_id": _text(part.get("id")),
            "message": (
                f"{identity}: authoritative electrical evidence is sufficient for schematic realization, "
                f"but full BOM/procurement verification remains incomplete"
                + (f": {', '.join(missing)}" if missing else ".")
            ),
            "reason_unresolved": "Full implementation/BOM evidence remains incomplete.",
            "blocking": False,
            "repairability": "automatic_evidence_resolution",
            "dependency_stage": "part_resolution",
            "is_root_cause_representative": False,
            "affected_component_ids": [component_id],
            "affected_part_ids": _unique([part.get("id")]),
            "metadata": {
                "proof_missing": missing,
                "schematic_ready": True,
                "artifact_scope": "bom_verification",
            },
        })
    return output


def _merge_duplicate(existing: dict[str, Any], candidate: Mapping[str, Any]) -> dict[str, Any]:
    merged = deepcopy(existing)
    for field in (
        "affected_part_ids",
        "affected_terminal_ids",
        "affected_net_ids",
        "affected_circuit_block_ids",
        "affected_component_ids",
        "evidence_ids",
        "requirement_ids",
    ):
        merged[field] = _unique([*_list(merged.get(field)), *_list(candidate.get(field))])
    if not _text(merged.get("message")) and _text(candidate.get("message")):
        merged["message"] = _text(candidate.get("message"))
    merged_metadata = _mapping(merged.get("metadata"))
    candidate_metadata = _mapping(candidate.get("metadata"))
    if candidate_metadata:
        merged_metadata.update(deepcopy(candidate_metadata))
        merged["metadata"] = merged_metadata
    return merged


def normalize_electrical_findings(
    revision: Mapping[str, Any],
    findings: Sequence[Mapping[str, Any]] | None = None,
    *,
    include_part_roots: bool = True,
) -> list[dict[str, Any]]:
    """Return deterministic, dependency-aware, canonical electrical findings."""
    indexes = _indexes(revision)
    source = [dict(item) for item in (findings if findings is not None else _list(revision.get("findings"))) if isinstance(item, Mapping)]
    if include_part_roots:
        # PART_RESOLUTION roots are derived state. ``normalize_revision_findings``
        # persists normalized findings back into the revision, so carrying old
        # derived part roots forward and then synthesizing new ones can retain
        # stale unresolved roots after a part becomes ready (and can duplicate
        # the same physical part in the UI). Drop prior derived part-resolution
        # rows and regenerate them from the current SelectedPart/summary state.
        derived_part_codes = {
            "PART_RESOLUTION.UNRESOLVED",
            "PART_RESOLUTION.WAITING_FOR_USER_DECISION",
            "PART_RESOLUTION.WAITING_FOR_EXTERNAL_EVIDENCE",
            "PART_RESOLUTION.BOM_EVIDENCE_INCOMPLETE",
        }
        source = [
            item for item in source
            if _text(item.get("code") or item.get("rule_id")) not in derived_part_codes
        ]
        source = [*_unresolved_part_roots(revision, indexes), *_bom_evidence_verification_records(revision, indexes), *source]

    prepared: list[dict[str, Any]] = []
    for raw in source:
        item = deepcopy(raw)
        item["classification"] = _classification(item)
        item["dependency_stage"] = finding_stage(item.get("code") or item.get("rule_id"))
        scope = _scope(item, revision, indexes)
        item["affected_part_ids"] = scope["part_ids"]
        item["affected_terminal_ids"] = scope["terminal_ids"]
        item["affected_net_ids"] = scope["net_ids"]
        item["affected_circuit_block_ids"] = scope["block_ids"]
        item["affected_component_ids"] = scope["component_ids"]
        item.setdefault("related_issue_count", 0)
        item.setdefault("is_root_cause_representative", False)
        item.setdefault("parent_finding_id", "")
        item.setdefault("dependency_root_id", "")
        item.setdefault("root_cause_id", "")
        item["canonical_finding_id"] = canonical_finding_identity(item)
        if not _text(item.get("id")):
            item["id"] = item["canonical_finding_id"]
        prepared.append(item)

    # Canonical identity deduplication happens before causal promotion.  This is
    # semantic deduplication by rule+subject identity, never message matching.
    deduped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for item in prepared:
        key = (
            _text(item.get("code") or item.get("rule_id")),
            _text(item.get("subject_id") or item.get("entity_id")),
            _text(item.get("root_cause_id")),
            _text(item.get("dependency_root_id")),
        )
        if key in deduped:
            deduped[key] = _merge_duplicate(deduped[key], item)
        else:
            deduped[key] = item
    ordered = sorted(
        deduped.values(),
        key=lambda item: (
            _STAGE_ORDER.get(_text(item.get("dependency_stage")), 90),
            _text(item.get("code")),
            _text(item.get("subject_id")),
            _text(item.get("id")),
        ),
    )

    root_records: list[tuple[dict[str, Any], dict[str, list[str]], int]] = []
    result: list[dict[str, Any]] = []
    for item in ordered:
        stage = _text(item.get("dependency_stage")) or "other"
        stage_rank = _STAGE_ORDER.get(stage, 90)
        scope = {
            "component_ids": _list(item.get("affected_component_ids")),
            "part_ids": _list(item.get("affected_part_ids")),
            "terminal_ids": _list(item.get("affected_terminal_ids")),
            "net_ids": _list(item.get("affected_net_ids")),
            "block_ids": _list(item.get("affected_circuit_block_ids")),
        }
        classification = _classification(item)

        upstream: dict[str, Any] | None = None
        for root, root_scope, root_rank in root_records:
            same_stage_exact_part_dependency = (
                root_rank == stage_rank
                and _text(root.get("code")) == "PART_RESOLUTION.UNRESOLVED"
                and _text(item.get("code")).startswith("ELECTRICAL_REALIZATION.EXACT_PART")
            )
            if root_rank > stage_rank or (root_rank == stage_rank and not same_stage_exact_part_dependency):
                continue
            if _scopes_overlap(scope, root_scope):
                upstream = root
                break

        # Explicitly unresolved exact-part roots are already roots and must not
        # be re-parented by other findings at the same stage.
        is_part_root = _text(item.get("code")) == "PART_RESOLUTION.UNRESOLVED"
        if upstream is not None and not is_part_root:
            root_id = _text(upstream.get("root_cause_id") or upstream.get("id"))
            item["underlying_classification"] = classification
            item["classification"] = PENDING_DEPENDENCY
            item["severity"] = PENDING_DEPENDENCY
            item["blocking"] = False
            item["root_cause_id"] = root_id
            item["dependency_root_id"] = root_id
            item["parent_finding_id"] = _text(upstream.get("id"))
            item["is_root_cause_representative"] = False
        elif classification == BLOCKER:
            root_id = _text(item.get("root_cause_id")) or _stable_id(
                "root",
                item.get("code") or item.get("rule_id"),
                item.get("subject_id") or item.get("entity_id"),
            )
            item["classification"] = BLOCKER
            item["severity"] = BLOCKER
            item["blocking"] = True
            item["root_cause_id"] = root_id
            item["dependency_root_id"] = ""
            item["parent_finding_id"] = ""
            item["is_root_cause_representative"] = True
            root_records.append((item, scope, stage_rank))
        elif classification == PENDING_DEPENDENCY:
            item["severity"] = PENDING_DEPENDENCY
            item["blocking"] = False
            item["is_root_cause_representative"] = False
        elif classification == VERIFICATION_REQUIRED:
            item["severity"] = VERIFICATION_REQUIRED
            item["blocking"] = False
            if _text(item.get("code")) in _DEPENDENCY_ROOT_CODES:
                root_id = _text(item.get("root_cause_id")) or _stable_id(
                    "root", item.get("code"), item.get("subject_id") or item.get("entity_id")
                )
                item["root_cause_id"] = root_id
                item["is_root_cause_representative"] = True
                root_records.append((item, scope, stage_rank))
            else:
                item["is_root_cause_representative"] = False
        else:
            item["classification"] = ADVISORY
            item["severity"] = ADVISORY
            item["blocking"] = False
            item["is_root_cause_representative"] = False

        # Recompute the canonical identity after causal attribution so two
        # instances of the same rule/subject/root collapse deterministically.
        item["canonical_finding_id"] = canonical_finding_identity(item)
        result.append(item)

    # A final causal-identity merge handles synthesis+validator repeats that are
    # discovered in separate phases but refer to the same semantic defect.
    causal: dict[str, dict[str, Any]] = {}
    for item in result:
        key = _text(item.get("canonical_finding_id"))
        if key in causal:
            causal[key] = _merge_duplicate(causal[key], item)
        else:
            causal[key] = item
    result = list(causal.values())

    # Fail closed if progress says required primary parts remain unresolved but a
    # malformed/legacy revision lost the component-level identities needed to
    # synthesize their normal roots. New revisions carry required/resolved IDs,
    # so this fallback should be unreachable during healthy production flow.
    summary = _mapping(revision.get("part_resolution_summary"))
    required_count = int(summary.get("required_component_count") or 0)
    resolved_count = int(
        summary.get("schematic_ready_component_count")
        if "schematic_ready_component_count" in summary
        else summary.get("resolved_component_count")
        or 0
    )
    # Cross-check the serialized summary against the current SelectedPart proof
    # before raising the fail-closed unattributed root. Local realization refreshes
    # may arrive with an older progress summary; the current durable parts are the
    # stronger authority for whether a schematic-blocking implementation gap still
    # exists.
    current_required_ids = {
        _text(item.get("component_id"))
        for item in _list(revision.get("implementation_roles"))
        if isinstance(item, Mapping)
        and _text(item.get("component_id"))
        and item.get("included_in_electrical_realization") is not False
        and _token(item.get("implementation_class")) != "mechanical_only"
    }
    current_ready_ids: set[str] = set()
    for component_id in current_required_ids:
        part = _mapping(indexes["selected_by_component"].get(component_id))
        if not part:
            continue
        proof_input = dict(part)
        role = next((item for item in _list(revision.get("implementation_roles")) if isinstance(item, Mapping) and _text(item.get("component_id")) == component_id), {})
        if not _text(proof_input.get("implementation_level") or proof_input.get("implementation_class")):
            proof_input["implementation_level"] = _text(_mapping(role).get("implementation_class"))
        full_proof = _mapping(part.get("implementation_proof")) or build_implementation_proof(proof_input)
        schematic_proof = build_schematic_readiness_proof(proof_input)
        try:
            hard_count = max(0, int(part.get("hard_constraint_count") or 0))
        except (TypeError, ValueError):
            hard_count = 0
        hard_ok = bool(not hard_count or part.get("hard_constraint_pass") is True)
        if hard_ok and (full_proof.get("complete") is True or schematic_proof.get("complete") is True):
            current_ready_ids.add(component_id)
    current_parts_complete = bool(current_required_ids and current_required_ids <= current_ready_ids)

    if required_count > resolved_count and not current_parts_complete:
        blocker_part_roots = [
            item for item in result
            if _text(item.get("code")) == "PART_RESOLUTION.UNRESOLVED"
            and _classification(item) == BLOCKER
            and item.get("is_root_cause_representative") is True
        ]
        waiting_part_roots = [
            item for item in result
            if _text(item.get("code")) in {
                "PART_RESOLUTION.WAITING_FOR_USER_DECISION",
                "PART_RESOLUTION.WAITING_FOR_EXTERNAL_EVIDENCE",
            }
            and item.get("is_root_cause_representative") is True
        ]
        if not blocker_part_roots and not waiting_part_roots:
            missing_count = max(1, required_count - resolved_count)
            fallback = _part_root_record(
                component_id="electrical_realization:unattributed_required_parts",
                role={"implementation_class": "electrical"},
                part={},
                proof={"identity": "", "missing": ["required_component_identity"]},
                evidence_incomplete=False,
            )
            fallback["message"] = (
                f"{missing_count} required primary electrical implementation(s) remain unresolved, "
                "but their component identities were absent from the realization summary."
            )
            fallback["reason_unresolved"] = "Part-resolution progress and causal findings are inconsistent."
            fallback["metadata"]["invariant_violation"] = "required_parts_unresolved_without_actionable_root"
            fallback["metadata"]["unattributed_required_part_count"] = missing_count
            fallback["canonical_finding_id"] = canonical_finding_identity(fallback)
            result.append(fallback)

    child_counts: dict[str, int] = {}
    dependent_counts: dict[str, dict[str, int]] = {}
    for item in result:
        dependency_root_id = _text(item.get("dependency_root_id"))
        if not dependency_root_id:
            continue
        child_counts[dependency_root_id] = child_counts.get(dependency_root_id, 0) + 1
        counts = dependent_counts.setdefault(dependency_root_id, {
            "physical_terminal_count": 0,
            "semantic_net_count": 0,
            "support_check_count": 0,
            "erc_check_count": 0,
            "other_count": 0,
            "total": 0,
        })
        stage = finding_stage(item.get("code") or item.get("rule_id"))
        if stage == "physical_terminal_resolution":
            counts["physical_terminal_count"] += 1
        elif stage == "semantic_netlist":
            counts["semantic_net_count"] += 1
        elif stage == "support_synthesis":
            counts["support_check_count"] += 1
        elif stage == "erc":
            counts["erc_check_count"] += 1
        else:
            counts["other_count"] += 1
        counts["total"] += 1
    for item in result:
        if item.get("is_root_cause_representative") is True:
            root_id = _text(item.get("root_cause_id"))
            item["related_issue_count"] = child_counts.get(root_id, 0)
            if _text(item.get("code")).startswith("PART_RESOLUTION."):
                item["affected_dependent_counts"] = deepcopy(dependent_counts.get(root_id, {
                    "physical_terminal_count": 0,
                    "semantic_net_count": 0,
                    "support_check_count": 0,
                    "erc_check_count": 0,
                    "other_count": 0,
                    "total": 0,
                }))

    # Preserve the legacy `blocking` bit for compatibility, but expose the
    # actual semantics explicitly. A pending dependency can block release of the
    # affected artifact without being an independent causal circuit failure; a
    # WAITING_FOR_EXTERNAL_EVIDENCE root blocks progress in only its dependency
    # island while other ready subgraphs remain executable.
    wait_codes = {
        "PART_RESOLUTION.WAITING_FOR_EXTERNAL_EVIDENCE",
        "PART_RESOLUTION.WAITING_FOR_USER_DECISION",
    }
    for item in result:
        classification = _classification(item)
        code = _text(item.get("code"))
        root = item.get("is_root_cause_representative") is True
        progress_blocking = bool(
            classification == BLOCKER
            or (classification == VERIFICATION_REQUIRED and root and code in wait_codes)
        )
        artifact_release_blocking = classification in {BLOCKER, PENDING_DEPENDENCY, VERIFICATION_REQUIRED}
        item["progress_blocking"] = progress_blocking
        item["artifact_release_blocking"] = artifact_release_blocking
        item["verification_required"] = classification == VERIFICATION_REQUIRED
        item["advisory"] = classification == ADVISORY
        item["blocking_semantics"] = {
            "progress_blocking": progress_blocking,
            "artifact_release_blocking": artifact_release_blocking,
            "verification_required": classification == VERIFICATION_REQUIRED,
            "advisory": classification == ADVISORY,
            "dependency_only": classification == PENDING_DEPENDENCY,
        }

    return sorted(
        result,
        key=lambda item: (
            0 if item.get("is_root_cause_representative") is True else 1,
            _STAGE_ORDER.get(_text(item.get("dependency_stage")), 90),
            _text(item.get("classification")),
            _text(item.get("code")),
            _text(item.get("subject_id")),
            _text(item.get("canonical_finding_id")),
        ),
    )


def electrical_finding_summary(findings: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    records = [dict(item) for item in findings if isinstance(item, Mapping)]
    blocking_roots = [item for item in records if _classification(item) == BLOCKER and item.get("is_root_cause_representative") is True]
    pending = [item for item in records if _classification(item) == PENDING_DEPENDENCY]
    verification = [item for item in records if _classification(item) == VERIFICATION_REQUIRED]
    advisory = [item for item in records if _classification(item) == ADVISORY]
    progress_blocking_roots = [
        item for item in records
        if item.get("progress_blocking") is True and item.get("is_root_cause_representative") is True
    ]
    artifact_release_blocking = [item for item in records if item.get("artifact_release_blocking") is True]
    return {
        "blocking_root_count": len(blocking_roots),
        "progress_blocking_root_count": len(progress_blocking_roots),
        "artifact_release_blocking_count": len(artifact_release_blocking),
        "pending_dependency_count": len(pending),
        "verification_item_count": len(verification),
        "advisory_count": len(advisory),
        "total_finding_count": len(records),
        "blocking_root_ids": _unique(item.get("root_cause_id") or item.get("id") for item in blocking_roots),
        "pending_dependency_ids": _unique(item.get("id") for item in pending),
        "verification_item_ids": _unique(item.get("id") for item in verification),
        "advisory_ids": _unique(item.get("id") for item in advisory),
    }


def normalize_revision_findings(revision: Mapping[str, Any]) -> dict[str, Any]:
    body = deepcopy(dict(revision))
    normalized = normalize_electrical_findings(body)
    body["findings"] = normalized
    body["finding_summary"] = electrical_finding_summary(normalized)
    return body


__all__ = [
    "ADVISORY",
    "BLOCKER",
    "PENDING_DEPENDENCY",
    "VERIFICATION_REQUIRED",
    "canonical_finding_identity",
    "electrical_finding_summary",
    "finding_stage",
    "normalize_electrical_findings",
    "normalize_revision_findings",
]
