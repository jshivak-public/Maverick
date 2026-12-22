"""Deterministic electrical-realization readiness scoring and progressive DAG state."""
from __future__ import annotations

from collections import defaultdict, deque
from copy import deepcopy
from typing import Any, Iterable, Mapping

from .implementation_proof import build_implementation_proof, build_schematic_readiness_proof, implementation_identity
from .models import ElectricalReadinessReport, PhysicalTerminalStatus, to_primitive


CLOSED_STATUSES = frozenset({
    PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value,
    PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
    PhysicalTerminalStatus.USER_VERIFIED.value,
    "not_applicable",
    "closed",
    "complete",
    "verified",
})

STATUS_CREDIT = {
    PhysicalTerminalStatus.UNRESOLVED.value: 0.0,
    PhysicalTerminalStatus.PROPOSED.value: 0.5,
    PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value: 0.85,
    PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value: 1.0,
    PhysicalTerminalStatus.USER_VERIFIED.value: 1.0,
    "not_applicable": 1.0,
    "closed": 1.0,
    "complete": 1.0,
    "verified": 1.0,
}

_VERIFIED_TERMINAL_STATUSES = {
    PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value,
    PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
    PhysicalTerminalStatus.USER_VERIFIED.value,
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return _text(value).lower().replace("-", "_").replace(" ", "_")


def _list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return []


def _mapping(value: Any) -> dict[str, Any]:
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


def obligation_is_closed(obligation: Mapping[str, Any]) -> bool:
    if obligation.get("required") is False:
        return True
    return _text(obligation.get("status")).lower() in CLOSED_STATUSES


def build_readiness_report(requirements: Iterable[Mapping[str, Any]]) -> dict:
    """Score a stable set of obligations with no model or network calls.

    Each required obligation has equal weight. Therefore closing an obligation
    cannot decrease readiness while the obligation set remains unchanged.
    """
    obligations = [dict(item) for item in requirements if isinstance(item, Mapping)]
    obligations.sort(key=lambda item: (_text(item.get("kind")), _text(item.get("subject_id")), _text(item.get("id"))))
    required = [item for item in obligations if item.get("required") is not False]
    closed = [item for item in required if obligation_is_closed(item)]
    total = len(required)
    earned = sum(STATUS_CREDIT.get(_text(item.get("status")).lower(), 0.0) for item in required)
    percent = 100 if total == 0 else int(round((earned * 100.0) / total))

    grouped: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "closed": 0, "open": 0})
    for item in required:
        kind = _text(item.get("kind")) or "unspecified"
        grouped[kind]["total"] += 1
        if obligation_is_closed(item):
            grouped[kind]["closed"] += 1
        else:
            grouped[kind]["open"] += 1

    report = ElectricalReadinessReport(
        readiness_percent=percent,
        total_obligations=total,
        closed_obligations=len(closed),
        open_obligations=max(0, total - len(closed)),
        by_kind={key: grouped[key] for key in sorted(grouped)},
        obligations=obligations,
    )
    return to_primitive(report)


def _required_component_ids(revision: Mapping[str, Any]) -> list[str]:
    summary = _mapping(revision.get("part_resolution_summary"))
    ids = _unique(_list(summary.get("required_component_ids")))
    if ids:
        return sorted(ids)
    return sorted(_unique(
        item.get("component_id")
        for item in _list(revision.get("implementation_roles"))
        if isinstance(item, Mapping)
        and item.get("included_in_electrical_realization") is not False
        and _token(item.get("implementation_class")) != "mechanical_only"
    ))


def _terminal_component_state(revision: Mapping[str, Any], component_id: str, implementation_class: str) -> bool:
    summary = _mapping(revision.get("terminal_resolution_summary"))
    explicit = set(_unique(_list(
        summary.get("physically_hydrated_component_ids")
        or summary.get("physical_terminals_ready_component_ids")
    )))
    if component_id in explicit:
        return True
    pending = set(_unique([
        *_list(summary.get("physical_pending_component_ids")),
        *_list(summary.get("skipped_pending_evidence_component_ids")),
    ]))
    if component_id in pending:
        return False

    intents = [
        item for item in _list(revision.get("interface_intents"))
        if isinstance(item, Mapping)
        and component_id in {
            _text(_mapping(item.get("source")).get("component_id")),
            _text(_mapping(item.get("target")).get("component_id")),
        }
    ]
    endpoints: list[dict[str, Any]] = []
    for intent in intents:
        for name in ("source", "target"):
            endpoint = _mapping(intent.get(name))
            if _text(endpoint.get("component_id")) == component_id:
                endpoints.append(endpoint)
    endpoints_ready = all(_token(item.get("physical_terminal_status")) in _VERIFIED_TERMINAL_STATUSES for item in endpoints)
    if endpoints and not endpoints_ready:
        return False

    terminals = [
        item for item in _list(revision.get("physical_terminals"))
        if isinstance(item, Mapping)
        and _text(item.get("component_id")) == component_id
        and _token(item.get("status") or item.get("verification_status")) in _VERIFIED_TERMINAL_STATUSES
    ]
    # PCB-mounted devices stay strict even if an architecture fixture happens to
    # contain no logical interface endpoint yet.
    if _token(implementation_class) in {"bare_ic", "discrete_component", "connector"}:
        return bool(terminals) and endpoints_ready
    # Off-board black boxes with no electrical connection do not need invented
    # internal pins; once they gain an interface, the external terminal contract
    # above becomes mandatory.
    return endpoints_ready and (bool(terminals) or not endpoints)


def _deterministic_release_ready_local(revision: Mapping[str, Any]) -> bool:
    gates = [item for item in _list(revision.get("deterministic_gates")) if isinstance(item, Mapping)]
    return bool(
        gates
        and revision.get("complete_reviewable") is True
        and (revision.get("schematic_parts_ready") is True or revision.get("parts_ready") is True)
        and revision.get("semantic_netlist_ready") is True
        and revision.get("wiring_ready") is True
        and all(_token(item.get("status")) == "pass" for item in gates)
    )


def _dependency_islands(
    revision: Mapping[str, Any],
    component_records: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    terminal_summary = _mapping(revision.get("terminal_resolution_summary"))
    terminal_stage_attempted = bool(
        "eligible_component_ids" in terminal_summary
        or "physical_pending_component_ids" in terminal_summary
        or "skipped_pending_evidence_component_ids" in terminal_summary
    )
    unresolved = {
        component_id
        for component_id, state in component_records.items()
        if not state.get("schematic_contract_ready")
        or (
            terminal_stage_attempted
            and state.get("schematic_contract_ready")
            and not state.get("physical_terminals_ready")
        )
    }
    adjacency: dict[str, set[str]] = {component_id: set() for component_id in unresolved}
    for intent in _list(revision.get("interface_intents")):
        if not isinstance(intent, Mapping):
            continue
        source_id = _text(_mapping(intent.get("source")).get("component_id"))
        target_id = _text(_mapping(intent.get("target")).get("component_id"))
        interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
        if source_id in unresolved and target_id in unresolved and source_id != target_id:
            adjacency[source_id].add(target_id)
            adjacency[target_id].add(source_id)

    islands: list[dict[str, Any]] = []
    seen: set[str] = set()
    for start in sorted(unresolved):
        if start in seen:
            continue
        queue: deque[str] = deque([start])
        component_ids: list[str] = []
        while queue:
            current = queue.popleft()
            if current in seen:
                continue
            seen.add(current)
            component_ids.append(current)
            queue.extend(sorted(adjacency.get(current, set()) - seen))
        component_set = set(component_ids)
        interface_ids = _unique(
            interface_id
            for intent in _list(revision.get("interface_intents"))
            if isinstance(intent, Mapping)
            for source_id, target_id, interface_id in [(
                _text(_mapping(intent.get("source")).get("component_id")),
                _text(_mapping(intent.get("target")).get("component_id")),
                _text(intent.get("architecture_interface_id") or intent.get("id")),
            )]
            if interface_id and (source_id in component_set or target_id in component_set)
        )
        missing: list[str] = []
        for component_id in component_ids:
            state = component_records[component_id]
            if not state.get("identity_ready"):
                missing.append("identity")
            if not state.get("schematic_contract_ready"):
                missing.append("schematic_contract")
            elif not state.get("physical_terminals_ready"):
                missing.append("physical_terminals")
        islands.append({
            "island_id": f"dependency_island:{'+'.join(sorted(component_ids))}",
            "component_ids": sorted(component_ids),
            "interface_ids": sorted(interface_ids),
            "missing_prerequisites": sorted(set(missing)),
            "status": "pending_dependency",
        })
    return islands


def build_progressive_realization_readiness(revision: Mapping[str, Any]) -> dict[str, Any]:
    """Return per-component readiness and a dependency DAG for partial progress.

    These states are deliberately orthogonal. An off-board module may have a
    schematic contract while BOM verification is still open; a PCB-mounted IC
    may have an identity and documentation but still lack authoritative package
    terminals. None of these partial states can satisfy the final release gate.
    """
    required_ids = _required_component_ids(revision)
    roles = {
        _text(item.get("component_id")): dict(item)
        for item in _list(revision.get("implementation_roles"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }
    parts = {
        _text(item.get("component_id")): dict(item)
        for item in _list(revision.get("selected_parts"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }
    summary = _mapping(revision.get("part_resolution_summary"))
    wait_external = set(_unique(_list(summary.get("waiting_for_external_evidence_component_ids"))))
    wait_user = set(_unique(_list(summary.get("waiting_for_user_decision_component_ids"))))

    component_records: dict[str, dict[str, Any]] = {}
    for component_id in required_ids:
        role = roles.get(component_id, {})
        part = parts.get(component_id, {})
        proof_input = dict(part)
        implementation_class = _text(role.get("implementation_class") or part.get("implementation_level") or part.get("implementation_class"))
        if implementation_class and not _text(proof_input.get("implementation_level") or proof_input.get("implementation_class")):
            proof_input["implementation_level"] = implementation_class
        full_proof = _mapping(part.get("implementation_proof")) or build_implementation_proof(proof_input)
        schematic_proof = build_schematic_readiness_proof(proof_input)
        hard_count = int(part.get("hard_constraint_count") or 0)
        hard_ok = not hard_count or part.get("hard_constraint_pass") is True
        proof_gates = _mapping(full_proof.get("gates"))
        typed_contract = _text(full_proof.get("proof_semantics_version")) == "component_contract_v1"
        if typed_contract:
            identity_gate = _mapping(proof_gates.get("identity_ready"))
            schematic_gate = _mapping(proof_gates.get("schematic_contract_ready"))
            physical_gate = _mapping(proof_gates.get("physical_terminals_ready"))
            bom_gate = _mapping(proof_gates.get("bom_verification_ready"))
            identity_ready = identity_gate.get("status") == "PASS"
            schematic_contract_ready = bool(schematic_gate.get("status") == "PASS" and hard_ok)
            bom_verification_ready = bool(bom_gate.get("status") == "PASS" and hard_ok)
            # Physical terminal hydration is proven by the dedicated terminal
            # resolver. The class contract may additionally detect a deterministic
            # contradiction; UNKNOWN terminal facts do not erase an already
            # document-supported terminal-resolution result.
            physical_terminals_ready = bool(
                schematic_contract_ready
                and physical_gate.get("status") != "FAIL"
                and _terminal_component_state(revision, component_id, implementation_class)
            )
        else:
            identity_ready = bool(_text(full_proof.get("identity") or implementation_identity(part)))
            schematic_contract_ready = bool((full_proof.get("complete") is True or schematic_proof.get("complete") is True) and hard_ok)
            bom_verification_ready = bool(full_proof.get("complete") is True and hard_ok)
            physical_terminals_ready = bool(
                schematic_contract_ready
                and _terminal_component_state(revision, component_id, implementation_class)
            )
        component_records[component_id] = {
            "component_id": component_id,
            "implementation_class": implementation_class,
            "identity_ready": identity_ready,
            "schematic_contract_ready": schematic_contract_ready,
            "physical_terminals_ready": physical_terminals_ready,
            "bom_verification_ready": bom_verification_ready,
            "canonical_release_ready": False,
            "waiting_for_external_evidence": component_id in wait_external,
            "waiting_for_user_decision": component_id in wait_user,
            "identity": _text(full_proof.get("identity") or implementation_identity(part)),
            "schematic_missing": _unique(_list(schematic_proof.get("missing"))),
            "bom_missing": _unique(_list(full_proof.get("missing"))),
        }

    canonical_release_ready = _deterministic_release_ready_local(revision)
    if canonical_release_ready:
        for state in component_records.values():
            state["canonical_release_ready"] = True

    identity_ids = sorted(component_id for component_id, item in component_records.items() if item["identity_ready"])
    schematic_ids = sorted(component_id for component_id, item in component_records.items() if item["schematic_contract_ready"])
    physical_ids = sorted(component_id for component_id, item in component_records.items() if item["physical_terminals_ready"])
    bom_ids = sorted(component_id for component_id, item in component_records.items() if item["bom_verification_ready"])
    pending_external_ids = sorted(component_id for component_id, item in component_records.items() if item["waiting_for_external_evidence"])
    islands = _dependency_islands(revision, component_records)

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []
    for component_id in required_ids:
        state = component_records[component_id]
        chain = [
            ("identity", state["identity_ready"]),
            ("schematic_contract", state["schematic_contract_ready"]),
            ("physical_terminals", state["physical_terminals_ready"]),
            ("bom_verification", state["bom_verification_ready"]),
        ]
        previous = ""
        for kind, ready in chain:
            node_id = f"component:{component_id}:{kind}"
            nodes.append({
                "node_id": node_id,
                "node_type": kind,
                "component_id": component_id,
                "status": "ready" if ready else "pending_dependency",
            })
            if previous:
                edges.append({"from": previous, "to": node_id})
            previous = node_id

    support_nodes_by_interface: dict[str, list[str]] = defaultdict(list)
    block_nodes_by_interface: dict[str, list[str]] = defaultdict(list)
    ready_support_node_ids: set[str] = set()
    emitted_block_node_ids: set[str] = set()
    for obligation in _list(revision.get("support_obligations")):
        if not isinstance(obligation, Mapping):
            continue
        subject_type = _token(obligation.get("subject_type")) or "support"
        subject_id = _text(obligation.get("subject_id") or obligation.get("id"))
        if not subject_id:
            continue
        node_id = f"support:{subject_type}:{subject_id}"
        status = _token(obligation.get("status"))
        ready = status in {"activated", "resolved", "verified", "not_applicable"}
        nodes.append({
            "node_id": node_id,
            "node_type": "support_obligation",
            "subject_type": subject_type,
            "subject_id": subject_id,
            "component_ids": _unique(_list(obligation.get("component_ids"))),
            "interface_ids": _unique(_list(obligation.get("architecture_interface_ids") or obligation.get("interface_ids"))),
            "status": "ready" if ready else "pending_dependency",
        })
        if ready:
            ready_support_node_ids.add(node_id)
        for component_id in _unique(_list(obligation.get("component_ids"))):
            if component_id in component_records:
                edges.append({"from": f"component:{component_id}:physical_terminals", "to": node_id})
        obligation_interface_ids = _unique(_list(obligation.get("architecture_interface_ids") or obligation.get("interface_ids")))
        for interface_id in obligation_interface_ids:
            support_nodes_by_interface[interface_id].append(node_id)
        for block_id in _unique(_list(obligation.get("circuit_block_ids") or obligation.get("block_ids"))):
            block_node_id = f"circuit_block:{block_id}"
            if block_node_id not in emitted_block_node_ids:
                block = next((item for item in _list(revision.get("circuit_blocks")) if isinstance(item, Mapping) and _text(item.get("id")) == block_id), {})
                block_ready = _token(_mapping(block).get("status")) not in {"", "unresolved", "pending_dependency", "blocked"}
                nodes.append({
                    "node_id": block_node_id,
                    "node_type": "circuit_block",
                    "circuit_block_id": block_id,
                    "status": "ready" if block_ready else "pending_dependency",
                })
                emitted_block_node_ids.add(block_node_id)
            edges.append({"from": node_id, "to": block_node_id})
            for interface_id in obligation_interface_ids:
                block_nodes_by_interface[interface_id].append(block_node_id)

    resolved_interface_ids = set(_unique(_list(_mapping(revision.get("semantic_netlist_summary")).get("resolved_interface_ids"))))
    semantic_node_ids: list[str] = []
    for intent in _list(revision.get("interface_intents")):
        if not isinstance(intent, Mapping):
            continue
        interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
        if not interface_id:
            continue
        source_id = _text(_mapping(intent.get("source")).get("component_id"))
        target_id = _text(_mapping(intent.get("target")).get("component_id"))
        ready = bool(
            source_id in component_records and target_id in component_records
            and component_records[source_id]["physical_terminals_ready"]
            and component_records[target_id]["physical_terminals_ready"]
            and interface_id in resolved_interface_ids
        )
        node_id = f"interface:{interface_id}:semantic_net"
        semantic_node_ids.append(node_id)
        nodes.append({
            "node_id": node_id,
            "node_type": "semantic_net",
            "interface_id": interface_id,
            "component_ids": _unique([source_id, target_id]),
            "status": "ready" if ready else "pending_dependency",
        })
        for component_id in _unique([source_id, target_id]):
            if component_id in component_records:
                edges.append({"from": f"component:{component_id}:physical_terminals", "to": node_id})
        for support_node_id in support_nodes_by_interface.get(interface_id, []):
            edges.append({"from": support_node_id, "to": node_id})
        for block_node_id in block_nodes_by_interface.get(interface_id, []):
            edges.append({"from": block_node_id, "to": node_id})

    physical_draft_ready = bool(physical_ids)
    support_draft_ready = bool(ready_support_node_ids) or (bool(physical_ids) and not _list(revision.get("support_obligations")))
    semantic_draft_ready = bool(resolved_interface_ids) or (not _list(revision.get("interface_intents")) and bool(physical_ids))
    nodes.extend([
        {
            "node_id": "artifact:progressive_physical_draft",
            "node_type": "downstream_artifact",
            "artifact": "physical_realization_draft",
            "status": "ready" if physical_draft_ready else "pending_dependency",
        },
        {
            "node_id": "artifact:progressive_support_draft",
            "node_type": "downstream_artifact",
            "artifact": "support_synthesis_draft",
            "status": "ready" if support_draft_ready else "pending_dependency",
        },
        {
            "node_id": "artifact:progressive_semantic_netlist",
            "node_type": "downstream_artifact",
            "artifact": "semantic_netlist_draft",
            "status": "ready" if semantic_draft_ready else "pending_dependency",
        },
    ])
    for component_id in physical_ids:
        edges.append({"from": f"component:{component_id}:physical_terminals", "to": "artifact:progressive_physical_draft"})
    edges.append({"from": "artifact:progressive_physical_draft", "to": "artifact:progressive_support_draft"})
    for support_node_id in sorted(ready_support_node_ids):
        edges.append({"from": support_node_id, "to": "artifact:progressive_support_draft"})
    edges.append({"from": "artifact:progressive_support_draft", "to": "artifact:progressive_semantic_netlist"})
    for semantic_node_id in semantic_node_ids:
        edges.append({"from": semantic_node_id, "to": "artifact:progressive_semantic_netlist"})

    nodes.append({
        "node_id": "artifact:canonical_schematic_release",
        "node_type": "canonical_release",
        "status": "ready" if canonical_release_ready else "blocked",
    })
    for component_id in required_ids:
        edges.append({"from": f"component:{component_id}:bom_verification", "to": "artifact:canonical_schematic_release"})
    edges.append({"from": "artifact:progressive_semantic_netlist", "to": "artifact:canonical_schematic_release"})

    return {
        "required_component_count": len(required_ids),
        "component_readiness": [deepcopy(component_records[key]) for key in sorted(component_records)],
        "identity_ready": len(identity_ids) == len(required_ids) and bool(required_ids),
        "identity_ready_component_count": len(identity_ids),
        "identity_ready_component_ids": identity_ids,
        "schematic_contract_ready": len(schematic_ids) == len(required_ids) and bool(required_ids),
        "schematic_ready_component_count": len(schematic_ids),
        "schematic_ready_component_ids": schematic_ids,
        "physical_terminals_ready": len(physical_ids) == len(required_ids) and bool(required_ids),
        "physically_hydrated_component_count": len(physical_ids),
        "physically_hydrated_component_ids": physical_ids,
        "bom_verification_ready": len(bom_ids) == len(required_ids) and bool(required_ids),
        "bom_verified_component_count": len(bom_ids),
        "bom_verified_component_ids": bom_ids,
        "pending_external_evidence_component_ids": pending_external_ids,
        "unresolved_dependency_islands": islands,
        "canonical_release_ready": canonical_release_ready,
        "dependency_dag": {
            "nodes": nodes,
            "edges": edges,
        },
    }


def apply_progressive_realization_readiness(revision: Mapping[str, Any]) -> dict[str, Any]:
    body = deepcopy(dict(revision))
    progressive = build_progressive_realization_readiness(body)
    body["realization_readiness"] = progressive
    body["identity_ready"] = progressive["identity_ready"]
    body["schematic_contract_ready"] = progressive["schematic_contract_ready"]
    body["physical_terminals_ready"] = progressive["physical_terminals_ready"]
    body["bom_verification_ready"] = progressive["bom_verification_ready"]
    body["canonical_release_ready"] = progressive["canonical_release_ready"]
    body["realization_dependency_graph"] = deepcopy(progressive["dependency_dag"])
    return body


__all__ = [
    "CLOSED_STATUSES",
    "STATUS_CREDIT",
    "apply_progressive_realization_readiness",
    "build_progressive_realization_readiness",
    "build_readiness_report",
    "obligation_is_closed",
]
