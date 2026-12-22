"""Authoritative prerequisite contracts for Electrical Realization stages.

This module centralizes the conditions that make a downstream electrical stage
meaningfully evaluable.  Missing authority is represented as pending work, not
as a deterministic engineering failure.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Iterable, Mapping, Sequence

from .implementation_proof import build_schematic_readiness_proof
from .models import ImplementationClass, PhysicalTerminalStatus

_VERIFIED_SELECTION = {
    PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value,
    PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
    PhysicalTerminalStatus.USER_VERIFIED.value,
}
_VERIFIED_TERMINAL = set(_VERIFIED_SELECTION)

STAGE_PREREQUISITES: dict[str, tuple[str, ...]] = {
    "support_synthesis": ("selected_part", "physical_terminal_catalog"),
    "semantic_netlist": ("selected_part", "physical_endpoints", "support_synthesis"),
    "erc": ("semantic_netlist",),
}

ERC_RULE_PREREQUISITES: dict[str, tuple[str, ...]] = {
    "net_voltage": ("semantic_net", "terminal_voltage_limits"),
    "power_current": ("semantic_net", "source_load_current_facts"),
    "component_current": ("selected_part", "current_rating_facts"),
    "regulator": ("selected_part", "regulator_voltage_current_facts"),
    "voltage_drop_efficiency": ("selected_part", "electrical_parameter_facts"),
    "resistor_capacitor": ("selected_part", "component_value_facts"),
    "logic_interface": ("semantic_net", "logic_level_facts"),
    "open_drain_i2c": ("semantic_net", "open_drain_bus_facts"),
    "differential_fanout": ("semantic_net", "bus_topology_or_fanout_facts"),
    "analog": ("selected_part", "analog_parameter_facts"),
    "driver_protection": ("selected_part", "driver_load_or_protection_facts"),
    "returns": ("semantic_net",),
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
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        item = _text(value)
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _stable_id(prefix: str, *parts: Any) -> str:
    raw = "|".join(_text(item) for item in parts)
    return f"{prefix}:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]}"


def selected_parts_by_component(revision: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        _text(item.get("component_id")): dict(item)
        for item in _list(revision.get("selected_parts"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }


def roles_by_component(revision: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        _text(item.get("component_id")): dict(item)
        for item in _list(revision.get("implementation_roles"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }


def part_is_authoritative(part: Mapping[str, Any]) -> bool:
    """Return True only for a selected implementation with evidence authority.

    The part resolver may attach a class-specific implementation_proof.  When it
    exists it is authoritative and incomplete proof cannot be bypassed.  Legacy
    fully selected records remain valid when they have a stable identity,
    evidence, a closed selection status, and no failed hard constraint.
    """
    if not part or part.get("hard_constraint_pass") is False:
        return False
    proof = _mapping(part.get("implementation_proof"))
    if proof and proof.get("complete") is not True:
        return False
    status = _token(part.get("selection_status") or part.get("status"))
    if status not in {_token(item) for item in _VERIFIED_SELECTION}:
        return False
    identity = _text(
        part.get("mpn")
        or part.get("product_code")
        or part.get("manufacturer_product_number")
        or part.get("exact_part")
        or part.get("model")
        or part.get("stable_identity")
    )
    evidence = _mapping(part.get("evidence"))
    evidence_present = bool(
        _unique(_list(part.get("evidence_ids")))
        or _unique(_list(evidence.get("evidence_ids")))
        or _text(part.get("datasheet_url"))
        or _text(part.get("manufacturer_product_url"))
        or _text(part.get("official_product_url"))
        or _text(evidence.get("document_hash"))
    )
    return bool(identity and evidence_present)


def component_part_authority(revision: Mapping[str, Any], component_id: str) -> dict[str, Any]:
    part = _mapping(selected_parts_by_component(revision).get(component_id))
    ok = part_is_authoritative(part)
    return {
        "prerequisite": "selected_part",
        "satisfied": ok,
        "component_id": component_id,
        "part_id": _text(part.get("id")),
        "reason": "" if ok else "exact evidence-backed selected part is unresolved",
    }


def part_schematic_contract_is_authoritative(part: Mapping[str, Any]) -> bool:
    """Return True when the selected physical object is safe to realize schematically.

    This deliberately uses the narrower schematic contract rather than BOM/full
    implementation proof. Manufacturer/approved-source authority and identity
    binding remain mandatory, while procurement-only gaps may stay open.
    """
    if not part or part.get("hard_constraint_pass") is False:
        return False
    # The full selection status can remain provisional for BOM/procurement
    # reasons. The schematic proof itself is the narrower authority contract.
    proof = build_schematic_readiness_proof(part)
    return proof.get("complete") is True


def component_schematic_contract_authority(revision: Mapping[str, Any], component_id: str) -> dict[str, Any]:
    part = _mapping(selected_parts_by_component(revision).get(component_id))
    readiness = _mapping(revision.get("realization_readiness"))
    state = next((
        _mapping(item) for item in _list(readiness.get("component_readiness"))
        if isinstance(item, Mapping) and _text(item.get("component_id")) == component_id
    ), {})
    if state:
        # Production revisions carry the derived per-component contract and that
        # state is authoritative for progressive scheduling.
        ok = state.get("schematic_contract_ready") is True
    else:
        # Direct/legacy stage fixtures predate the progressive readiness payload.
        # Preserve their already-authoritative full-part contract while also
        # accepting the narrower schematic proof introduced by this pipeline.
        ok = part_schematic_contract_is_authoritative(part) or part_is_authoritative(part)
    return {
        "prerequisite": "selected_part",
        "satisfied": ok,
        "component_id": component_id,
        "part_id": _text(part.get("id")),
        "reason": "" if ok else "authoritative schematic electrical contract is unresolved",
    }


def terminal_is_authoritative(terminal: Mapping[str, Any]) -> bool:
    """Return True only for a real physical terminal with durable provenance.

    A logical endpoint label such as ``PA9``/``RX`` must never become canonical
    merely because a caller copied a verified-looking status onto it.  Canonical
    PhysicalTerminal records require both a physical identity and a provenance
    path back to accepted document/user authority.  Deterministic *allocation*
    of a verified catalog terminal remains allowed; the catalog record itself is
    still evidence-backed.
    """
    if not terminal:
        return False
    status = _token(terminal.get("status") or terminal.get("verification_status"))
    if status not in {_token(item) for item in _VERIFIED_TERMINAL}:
        return False
    identity = _text(
        terminal.get("physical_pin_number")
        or terminal.get("pad_number")
        or terminal.get("pin_name")
        or terminal.get("terminal")
    )
    if not identity:
        return False
    if terminal.get("nc") is True or _token(terminal.get("electrical_type")) in {"nc", "no_connect", "not_connected"}:
        return False
    if terminal.get("externally_accessible") is False or _token(terminal.get("accessibility")) == "internal":
        return False

    source = _mapping(terminal.get("source"))
    source_kind = _token(source.get("kind") or terminal.get("authority"))
    evidence_ids = _unique([
        terminal.get("evidence_id"),
        *_list(terminal.get("evidence_ids")),
        *_list(_mapping(terminal.get("traceability")).get("evidence_ids")),
    ])

    # Explicit user verification is its own authority lane.  It must be marked
    # as such rather than inferred from a generic status string.
    if status == _token(PhysicalTerminalStatus.USER_VERIFIED.value):
        return source_kind in {"user_verified", "connector_specification", "verified_physical_terminal"}

    # Document/deterministic catalog terminals must retain the evidence linkage
    # produced by terminal normalization.  The source kind identifies the accepted
    # evidence lane; evidence IDs prevent a logical placeholder from being upgraded
    # solely by setting ``status=document_supported``.  ``evidence_revision`` is
    # retained as a compatibility provenance key for normalized durable caches.
    accepted_document_sources = {
        "manufacturer_datasheet",
        "normalized_datasheet_evidence",
        "part_evidence_cache",
        "connector_specification",
        "manufacturer_product_page",
        "manufacturer_manual",
    }
    if source_kind not in accepted_document_sources:
        return False
    if not evidence_ids and not _text(source.get("evidence_revision")):
        return False
    return True


def terminals_by_component(revision: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for item in _list(revision.get("physical_terminals")):
        if not isinstance(item, Mapping):
            continue
        component_id = _text(item.get("component_id"))
        if component_id:
            result.setdefault(component_id, []).append(dict(item))
    return result


def _endpoint_catalog_authoritative(revision: Mapping[str, Any], endpoint: Mapping[str, Any]) -> bool:
    terminal_id = _text(endpoint.get("physical_terminal_id"))
    if not terminal_id:
        return False
    terminal = next(
        (dict(item) for item in _list(revision.get("physical_terminals")) if isinstance(item, Mapping) and _text(item.get("id")) == terminal_id),
        {},
    )
    return bool(
        endpoint.get("physical_terminal_status") in _VERIFIED_TERMINAL
        or _token(endpoint.get("physical_terminal_status")) in {_token(item) for item in _VERIFIED_TERMINAL}
    ) and terminal_is_authoritative(terminal)


def component_terminal_authority(revision: Mapping[str, Any], component_id: str) -> dict[str, Any]:
    """Evaluate whether the component has enough terminal authority for support work."""
    part_check = component_schematic_contract_authority(revision, component_id)
    if not part_check["satisfied"]:
        return {
            "prerequisite": "physical_terminal_catalog",
            "satisfied": False,
            "component_id": component_id,
            "reason": "terminal authority waits on selected part",
            "dependency": "selected_part",
        }

    roles = roles_by_component(revision)
    role = _mapping(roles.get(component_id))
    implementation = _token(role.get("implementation_class"))
    component_terminals = [item for item in terminals_by_component(revision).get(component_id, []) if terminal_is_authoritative(item)]

    relevant_endpoints: list[Mapping[str, Any]] = []
    for intent in _list(revision.get("interface_intents")):
        if not isinstance(intent, Mapping):
            continue
        for side in ("source", "target"):
            endpoint = _mapping(intent.get(side))
            if _text(endpoint.get("component_id")) == component_id:
                relevant_endpoints.append(endpoint)

    if relevant_endpoints and not all(_endpoint_catalog_authoritative(revision, endpoint) for endpoint in relevant_endpoints):
        return {
            "prerequisite": "physical_terminal_catalog",
            "satisfied": False,
            "component_id": component_id,
            "reason": "one or more required logical endpoints lack verified physical terminals",
        }

    # Internal synthesis for bare silicon/discretes is pin-specific.  It cannot
    # run until an authoritative package-terminal catalog exists even when the
    # architecture currently has no logical connection using that pin.
    requires_internal = role.get("requires_internal_circuit_synthesis") is True or implementation in {
        ImplementationClass.BARE_IC.value,
        ImplementationClass.DISCRETE_COMPONENT.value,
    }
    if requires_internal and not component_terminals:
        return {
            "prerequisite": "physical_terminal_catalog",
            "satisfied": False,
            "component_id": component_id,
            "reason": "verified physical terminal catalog is unavailable",
        }

    return {
        "prerequisite": "physical_terminal_catalog",
        "satisfied": True,
        "component_id": component_id,
        "terminal_ids": _unique(item.get("id") for item in component_terminals),
        "reason": "",
    }


def intent_physical_endpoint_authority(revision: Mapping[str, Any], intent: Mapping[str, Any]) -> dict[str, Any]:
    interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
    missing: list[str] = []
    component_ids: list[str] = []
    terminal_ids: list[str] = []
    for side in ("source", "target"):
        endpoint = _mapping(intent.get(side))
        component_id = _text(endpoint.get("component_id"))
        component_ids.append(component_id)
        part_check = component_schematic_contract_authority(revision, component_id)
        if not part_check["satisfied"]:
            missing.append(f"{side}.selected_part")
        if not _endpoint_catalog_authoritative(revision, endpoint):
            missing.append(f"{side}.physical_terminal")
        else:
            terminal_ids.append(_text(endpoint.get("physical_terminal_id")))
    return {
        "prerequisite": "physical_endpoints",
        "satisfied": not missing,
        "interface_id": interface_id,
        "component_ids": _unique(component_ids),
        "terminal_ids": _unique(terminal_ids),
        "missing": missing,
        "reason": "" if not missing else "authoritative physical endpoints are incomplete",
    }


def support_authority_for_intent(revision: Mapping[str, Any], intent: Mapping[str, Any]) -> dict[str, Any]:
    interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
    component_ids = _unique([
        _mapping(intent.get("source")).get("component_id"),
        _mapping(intent.get("target")).get("component_id"),
    ])
    relevant_obligations: list[dict[str, Any]] = []
    for raw in _list(revision.get("support_obligations")):
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        applies = interface_id in _unique(_list(item.get("architecture_interface_ids"))) or bool(
            set(component_ids) & set(_unique(_list(item.get("component_ids"))))
        )
        if applies:
            relevant_obligations.append(item)
    blocking_statuses = {"pending_dependency", "unresolved", "provisional"}
    unresolved = [item for item in relevant_obligations if _token(item.get("status")) in blocking_statuses]
    return {
        "prerequisite": "support_synthesis",
        "satisfied": not unresolved,
        "interface_id": interface_id,
        "obligation_ids": _unique(item.get("id") for item in relevant_obligations),
        "pending_obligation_ids": _unique(item.get("id") for item in unresolved),
        "reason": "" if not unresolved else "required support synthesis is not authoritative",
    }


def semantic_intent_prerequisites(revision: Mapping[str, Any], intent: Mapping[str, Any]) -> dict[str, Any]:
    endpoint = intent_physical_endpoint_authority(revision, intent)
    support = support_authority_for_intent(revision, intent)
    missing = []
    if not endpoint["satisfied"]:
        missing.append("physical_endpoints")
    if not support["satisfied"]:
        missing.append("support_synthesis")
    return {
        "stage": "semantic_netlist",
        "satisfied": not missing,
        "interface_id": _text(intent.get("architecture_interface_id") or intent.get("id")),
        "missing": missing,
        "checks": [endpoint, support],
    }


def resolved_semantic_net(net: Mapping[str, Any]) -> bool:
    endpoints = [dict(item) for item in _list(net.get("endpoints")) if isinstance(item, Mapping)]
    return bool(
        _text(net.get("id"))
        and _token(net.get("realization_status")) == "resolved"
        and _text(net.get("physical_net_id"))
        and bool(endpoints)
        and all(item.get("resolved") is True for item in endpoints)
    )


def semantic_netlist_authoritative(revision: Mapping[str, Any]) -> bool:
    if revision.get("semantic_netlist_ready") is not True:
        return False
    return all(resolved_semantic_net(item) for item in _list(revision.get("semantic_nets")) if isinstance(item, Mapping))



__all__ = [
    "ERC_RULE_PREREQUISITES",
    "STAGE_PREREQUISITES",
    "component_part_authority",
    "component_schematic_contract_authority",
    "component_terminal_authority",
    "intent_physical_endpoint_authority",
    "part_is_authoritative",
    "part_schematic_contract_is_authoritative",
    "resolved_semantic_net",
    "roles_by_component",
    "selected_parts_by_component",
    "semantic_intent_prerequisites",
    "semantic_netlist_authoritative",
    "support_authority_for_intent",
    "terminal_is_authoritative",
    "terminals_by_component",
]
