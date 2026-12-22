"""Canonical structural-blocker resolution registry.

Validators own detection and evidence.  This module owns the independent
question "what is Maverick actually allowed to do about this blocker?".  A
structural finding may advertise an automatic repairability only when its rule
ID is registered here with a callable resolver and a concrete execution path.

Deterministic resolvers are deliberately conservative: they mutate only when
the existing graph already makes the missing relationship unambiguous.  When
that proof is absent they return an explicit promotion instead of guessing.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import re
from typing import Any, Callable, Dict, Mapping, MutableMapping, Optional, Sequence

from .capabilities import component_identity_text, infer_capabilities, slug, token


MACHINE_REPAIRABILITIES = frozenset({
    "deterministic",
    "constrained_llm",
    "topology_regeneration",
})

VALID_REPAIR_TIERS = frozenset({
    "deterministic",
    "constrained_llm",
    "topology_regeneration",
    "alternate_reference_regeneration",
    "full_isolated_regeneration",
    "needs_lookup",
    "requires_user_decision",
    "compiler_defect",
    "not_repairable",
})


@dataclass(frozen=True)
class ResolutionOutcome:
    """Result of one registered resolver invocation."""

    status: str
    architecture: Mapping[str, Any]
    changed: bool = False
    next_tier: str = ""
    reason: str = ""


Resolver = Callable[[Mapping[str, Any], Mapping[str, Any]], ResolutionOutcome]


@dataclass(frozen=True)
class BlockerResolverSpec:
    rule_id: str
    default_repairability: str
    resolver: Resolver
    fallback_tier: str
    safe_for_automatic_execution: bool
    requires_evidence: bool
    requires_user_decision: bool
    affected_scope: str
    execution_path: str

    def as_dict(self) -> Dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "default_repairability": self.default_repairability,
            "resolver": self.resolver.__name__,
            "fallback_tier": self.fallback_tier,
            "safe_for_automatic_execution": self.safe_for_automatic_execution,
            "requires_evidence": self.requires_evidence,
            "requires_user_decision": self.requires_user_decision,
            "affected_scope": self.affected_scope,
            "execution_path": self.execution_path,
        }


def _fingerprint(architecture: Mapping[str, Any]) -> str:
    try:
        from .electronic_model import graph_fingerprint

        return str(graph_fingerprint(architecture) or "")
    except Exception:
        return json.dumps(architecture, sort_keys=True, default=str, separators=(",", ":"))


def _outcome_from_mutation(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    fallback_tier: str,
    no_change_reason: str,
) -> ResolutionOutcome:
    changed = _fingerprint(before) != _fingerprint(after)
    return ResolutionOutcome(
        status="applied" if changed else "promoted",
        architecture=after,
        changed=changed,
        next_tier="" if changed else fallback_tier,
        reason="deterministic_graph_mutation_applied" if changed else no_change_reason,
    )


def _requested_tier_resolver(tier: str, reason: str) -> Resolver:
    def resolver(architecture: Mapping[str, Any], finding: Mapping[str, Any]) -> ResolutionOutcome:
        return ResolutionOutcome(
            status="promoted",
            architecture=deepcopy(dict(architecture or {})),
            changed=False,
            next_tier=tier,
            reason=reason,
        )

    resolver.__name__ = f"request_{tier}"
    return resolver


resolve_via_constrained_llm = _requested_tier_resolver(
    "constrained_llm", "registered_constrained_patch_required"
)
resolve_via_topology_regeneration = _requested_tier_resolver(
    "topology_regeneration", "registered_subsystem_regeneration_required"
)
resolve_via_external_evidence = _requested_tier_resolver(
    "needs_lookup", "external_evidence_required"
)
resolve_via_user_decision = _requested_tier_resolver(
    "requires_user_decision", "user_decision_required"
)
resolve_as_compiler_defect = _requested_tier_resolver(
    "compiler_defect", "compiler_or_registry_defect_requires_engineering_fix"
)
resolve_not_automatable = _requested_tier_resolver(
    "not_repairable", "automatic_repair_not_permitted"
)


def resolve_graph_endpoint_contract(
    architecture: Mapping[str, Any], finding: Mapping[str, Any]
) -> ResolutionOutcome:
    from .electronic_repair import (
        repair_connection_component_endpoints,
        repair_connection_interface_endpoints,
    )

    before = deepcopy(dict(architecture or {}))
    result = deepcopy(before)
    repair_connection_component_endpoints(result)
    repair_connection_interface_endpoints(result)
    return _outcome_from_mutation(
        before,
        result,
        fallback_tier="constrained_llm",
        no_change_reason="endpoint_ownership_not_unambiguous",
    )


def _voltage_values(value: Any) -> list[float]:
    values: list[float] = []
    if isinstance(value, Mapping):
        for key in ("nominal_v", "voltage_v", "min_v", "max_v", "minimum_v", "maximum_v"):
            try:
                if value.get(key) not in (None, ""):
                    values.append(float(value[key]))
            except (TypeError, ValueError):
                pass
        for nested in ("range", "operating_range", "input_range", "output_range"):
            values.extend(_voltage_values(value.get(nested)))
        return values
    if isinstance(value, (list, tuple, set)):
        for item in value:
            values.extend(_voltage_values(item))
        return values
    for match in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s*v\b", str(value or ""), flags=re.IGNORECASE):
        try:
            values.append(float(match.group(1)))
        except ValueError:
            pass
    return values


def _component_has_voltage_contract(component: Mapping[str, Any], *, output: bool = False) -> bool:
    values: list[float] = []
    for key in (
        "voltage", "voltage_v", "operating_voltage", "operating_voltage_v",
        "input_voltage", "input_voltage_v", "output_voltage", "output_voltage_v",
        "voltage_domain", "power_domain",
    ):
        values.extend(_voltage_values(component.get(key)))
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, Mapping):
            continue
        kind = token(interface.get("kind") or interface.get("interface_kind"))
        direction = token(interface.get("direction"))
        relevant = (
            output and (kind in {"power source", "power_source", "power output", "power_output"} or direction == "output")
        ) or (
            not output and (kind in {"power input", "power_input"} or direction == "input")
        )
        if relevant:
            values.extend(_voltage_values(interface.get("voltage_domain")))
            values.extend(_voltage_values(interface.get("voltage")))
    return bool(values)


def resolve_power_harness_contract(
    architecture: Mapping[str, Any], finding: Mapping[str, Any]
) -> ResolutionOutcome:
    """Complete only an already-provable positive/return harness.

    The underlying power-tree repair refuses incompatible domains.  If it cannot
    act and either side lacks a voltage contract, explicitly promote to evidence
    lookup instead of allowing a constrained model patch to invent a rail.
    """

    from .electronic_repair import (
        repair_missing_companion_power_returns,
        repair_missing_operating_returns,
        repair_positive_power_endpoint_bindings,
        repair_unique_compatible_power_tree,
        repair_unique_root_common_returns,
    )
    from .peripheral_defaults import repair_unambiguous_peripheral_harnesses
    from .semantic_contracts import classify_energy_source_contract

    before = deepcopy(dict(architecture or {}))
    result = repair_unambiguous_peripheral_harnesses(before)
    repair_positive_power_endpoint_bindings(result)
    repair_unique_compatible_power_tree(result)
    repair_missing_companion_power_returns(result)
    repair_missing_operating_returns(result)
    repair_unique_root_common_returns(result)

    changed = _fingerprint(architecture) != _fingerprint(result)
    if changed:
        return ResolutionOutcome(
            status="applied",
            architecture=result,
            changed=True,
            reason="unambiguous_compatible_power_and_return_harness_completed",
        )

    subject_id = str(finding.get("subject_id") or finding.get("component_id") or "")
    target = next((
        item for item in result.get("components") or []
        if isinstance(item, Mapping) and str(item.get("id") or "") == subject_id
    ), {})
    source_candidates = []
    for component in result.get("components") or []:
        if not isinstance(component, Mapping) or str(component.get("id") or "") == subject_id:
            continue
        contract = classify_energy_source_contract(component)
        if contract.get("is_energy_source"):
            source_candidates.append(component)

    if target and not _component_has_voltage_contract(target, output=False):
        next_tier = "needs_lookup"
        reason = "target_voltage_domain_unknown"
    elif source_candidates and any(not _component_has_voltage_contract(item, output=True) for item in source_candidates):
        next_tier = "needs_lookup"
        reason = "candidate_source_voltage_domain_unknown"
    else:
        next_tier = "constrained_llm"
        reason = "compatible_power_provider_or_return_pair_not_unique"
    return ResolutionOutcome(
        status="promoted",
        architecture=result,
        changed=False,
        next_tier=next_tier,
        reason=reason,
    )



def _explicit_battery_series_contract(architecture: Mapping[str, Any]) -> tuple[int, float, float, float] | None:
    """Return (cells, min, nominal, max) from explicit architecture intent.

    This intentionally searches only battery-context phrases such as ``4S
    LiPo``/``LiPo 4S`` so unrelated durations cannot become cell counts.
    """

    context = json.dumps({
        "planning_contract": architecture.get("planning_contract"),
        "requirements": architecture.get("requirements"),
        "canonical_requirements": architecture.get("canonical_requirements"),
        "requirement_traceability": architecture.get("requirement_traceability"),
        "design_intent": architecture.get("design_intent"),
        "compiler_source_prompt": architecture.get("compiler_source_prompt"),
        "title": architecture.get("title"),
        "summary": architecture.get("summary"),
    }, default=str).lower()
    chemistry = r"(?:li[- ]?po|lipo|lithium[- ]?polymer|li[- ]?ion|lithium[- ]?ion|lithium|lifepo4|lfp)"
    battery_context = rf"(?:{chemistry}|battery|pack|cells?)"
    matches: list[int] = []
    for pattern in (
        rf"\b(\d{{1,2}})\s*s\b(?=\s*(?:{battery_context}))",
        rf"\b(?:{battery_context})\s+(\d{{1,2}})\s*s\b",
        rf"\b(\d{{1,2}})[- ]series\s+(?:{battery_context})\b",
    ):
        for match in re.finditer(pattern, context):
            value = int(match.group(1))
            if 1 <= value <= 24:
                matches.append(value)
    unique = sorted(set(matches))
    if len(unique) != 1:
        return None
    cells = unique[0]
    if re.search(r"\b(?:lifepo4|lfp)\b", context):
        minimum_cell, nominal_cell, full_cell = 2.5, 3.2, 3.65
    else:
        minimum_cell, nominal_cell, full_cell = 3.0, 3.7, 4.2
    return (
        cells,
        round(cells * minimum_cell, 2),
        round(cells * nominal_cell, 2),
        round(cells * full_cell, 2),
    )


def _set_compiler_power_interface_domain(
    component: MutableMapping[str, Any],
    *,
    interface_id: str,
    nominal: float,
    minimum: float,
    maximum: float,
    output: bool,
) -> bool:
    changed = False
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, MutableMapping):
            continue
        if interface_id and str(interface.get("id") or "") != interface_id:
            continue
        source = str(interface.get("source") or "").strip().lower()
        if source not in {"", "pattern_compiler", "deterministic", "model"}:
            continue
        if interface.get("evidence") or interface.get("evidence_ids"):
            continue
        kind = token(interface.get("interface_kind") or interface.get("kind"))
        direction = token(interface.get("direction"))
        if output:
            relevant = kind in {"power source", "power_source", "power output", "power_output"} or direction == "output"
        else:
            relevant = kind in {"power input", "power_input"} or direction == "input"
        if not relevant:
            continue
        domain = {"min_v": minimum, "nominal_v": nominal, "max_v": maximum}
        if interface.get("operating_voltage_domain") != domain:
            interface["voltage_domain"] = deepcopy(domain)
            interface["operating_voltage_domain"] = deepcopy(domain)
            range_key = "power_output_range_v" if output else "power_input_range_v"
            interface[range_key] = [minimum, maximum]
            prop_key = "provided_properties" if output else "required_properties"
            props = interface.get(prop_key) if isinstance(interface.get(prop_key), MutableMapping) else {}
            props["voltage_v"] = nominal
            props["voltage_min_v"] = minimum
            props["voltage_max_v"] = maximum
            interface[prop_key] = props
            changed = True
        break
    return changed


def resolve_power_voltage_domain_contract(
    architecture: Mapping[str, Any], finding: Mapping[str, Any]
) -> ResolutionOutcome:
    """Repair contradictory *derived* pack/driver voltage metadata only.

    A verified datasheet mismatch is a real topology problem.  This resolver
    acts only when the locked architecture intent explicitly declares one
    battery series count and the conflicting endpoints are compiler/model
    generated without evidence.  It therefore fixes cases such as a ``4S
    LiPo`` request compiled as a 3.7 V one-cell source feeding a generic ESC
    floor of 7.4 V, without rewriting authoritative supplier facts.
    """

    before = deepcopy(dict(architecture or {}))
    result = deepcopy(before)
    contract = _explicit_battery_series_contract(result)
    if not contract:
        return ResolutionOutcome(
            status="promoted", architecture=result, changed=False,
            next_tier="topology_regeneration",
            reason="no_single_explicit_battery_series_contract",
        )
    cells, minimum, nominal, maximum = contract
    connection_id = str(finding.get("subject_id") or "")
    connection = next((
        item for item in result.get("connections") or []
        if isinstance(item, Mapping) and str(item.get("id") or "") == connection_id
    ), None)
    components = {
        str(item.get("id") or ""): item
        for item in result.get("components") or []
        if isinstance(item, MutableMapping) and str(item.get("id") or "")
    }
    affected_ids = [str(value or "") for value in finding.get("affected_ids") or [] if str(value or "")]
    source_id = str(connection.get("from") or connection.get("source") or "") if isinstance(connection, Mapping) else ""
    target_id = str(connection.get("to") or connection.get("target") or "") if isinstance(connection, Mapping) else ""
    if not source_id and affected_ids:
        source_id = affected_ids[0]
    if not target_id and len(affected_ids) > 1:
        target_id = affected_ids[1]
    source = components.get(source_id)
    target = components.get(target_id)
    if not isinstance(source, MutableMapping) or not isinstance(target, MutableMapping):
        return ResolutionOutcome(
            status="promoted", architecture=result, changed=False,
            next_tier="topology_regeneration", reason="voltage_endpoint_component_missing",
        )
    source_identity = component_identity_text(source).lower()
    if not re.search(r"\b(?:battery|lipo|li[- ]?po|li-ion|lithium|pack)\b", source_identity):
        return ResolutionOutcome(
            status="promoted", architecture=result, changed=False,
            next_tier="topology_regeneration", reason="source_is_not_explicit_battery",
        )

    source_interface_id = str(connection.get("from_interface_id") or connection.get("source_interface_id") or "") if isinstance(connection, Mapping) else ""
    target_interface_id = str(connection.get("to_interface_id") or connection.get("target_interface_id") or "") if isinstance(connection, Mapping) else ""
    changed = _set_compiler_power_interface_domain(
        source, interface_id=source_interface_id, nominal=nominal, minimum=minimum, maximum=maximum, output=True
    )
    source["voltage"] = f"{nominal:g} V nominal, {maximum:g} V fully charged ({cells}S pack)"
    source["pack_series_cells"] = cells
    source["pack_nominal_voltage_v"] = nominal
    source["pack_min_voltage_v"] = minimum
    source["pack_max_voltage_v"] = maximum

    target_identity = " ".join(str(value or "") for value in (
        component_identity_text(target), target.get("exact_part"), target.get("material_evidence"),
        target.get("description"), target.get("role"), target.get("label"),
    )).lower()
    target_caps = {token(value) for value in infer_capabilities(target)}
    generic_selected_battery_target = bool(
        (
            re.search(r"\b(?:esc|electronic speed controller|motor driver)\b", target_identity)
            and re.search(r"\b(?:selected battery|battery and motor current|application[- ]rated|compatible)\b", target_identity)
        )
        or target_caps & {"power distribution", "power_distribution", "protection", "power conversion", "power_conversion"}
        or re.search(r"\b(?:input protection|power distribution|buck|boost|converter|regulator)\b", target_identity)
    )
    if generic_selected_battery_target:
        target_changed = _set_compiler_power_interface_domain(
            target, interface_id=target_interface_id, nominal=nominal, minimum=minimum, maximum=maximum, output=False
        )
        if target_changed:
            target["voltage"] = f"{minimum:g}-{maximum:g} V operating on selected {cells}S battery"
            changed = True

    if changed and _fingerprint(before) != _fingerprint(result):
        return ResolutionOutcome(
            status="applied", architecture=result, changed=True,
            reason="series_battery_pack_domain_recomputed_from_locked_intent",
        )
    return ResolutionOutcome(
        status="promoted", architecture=result, changed=False,
        next_tier="topology_regeneration",
        reason="conflicting_voltage_domains_are_not_safe_derived_metadata",
    )

def resolve_required_protection_contract(
    architecture: Mapping[str, Any], finding: Mapping[str, Any]
) -> ResolutionOutcome:
    from .electronic_repair import (
        repair_required_across_net_protection_contracts,
        repair_required_bulk_capacitor_contracts,
        repair_required_snubber_contracts,
        split_explicit_across_net_passives,
        synthesize_required_protection_material_components,
    )

    before = deepcopy(dict(architecture or {}))
    result = deepcopy(before)
    synthesize_required_protection_material_components(result)
    repair_required_bulk_capacitor_contracts(result)
    repair_required_snubber_contracts(result)
    repair_required_across_net_protection_contracts(result)
    split_explicit_across_net_passives(result)
    return _outcome_from_mutation(
        before,
        result,
        fallback_tier="constrained_llm",
        no_change_reason="required_protection_placement_or_owning_nets_ambiguous",
    )


def _ensure_mechanical_interface(
    component: MutableMapping[str, Any], *, direction: str, suffix: str, name: str
) -> str:
    interfaces = component.setdefault("typed_interfaces", [])
    for interface in interfaces:
        if not isinstance(interface, Mapping):
            continue
        if token(interface.get("kind") or interface.get("interface_kind")) == "mechanical" and token(interface.get("direction")) in {direction, "bidirectional", "structural"}:
            return str(interface.get("id") or interface.get("name") or suffix)
    interface_id = slug(f"{component.get('id')}_{suffix}", suffix)
    interfaces.append({
        "id": interface_id,
        "name": name,
        "kind": "mechanical",
        "interface_kind": "mechanical",
        "direction": direction,
        "verification_status": "requires_confirmation",
    })
    return interface_id


def _mechanical_actuator_candidates(architecture: Mapping[str, Any], load_id: str) -> list[MutableMapping[str, Any]]:
    candidates: list[MutableMapping[str, Any]] = []
    for component in architecture.get("components") or []:
        if not isinstance(component, MutableMapping) or str(component.get("id") or "") == load_id:
            continue
        caps = set(infer_capabilities(component))
        identity = token(component_identity_text(component))
        if "actuator" in caps or re.search(r"\b(?:motor|servo|linear actuator|stepper|bldc)\b", identity):
            if not re.search(r"\b(?:motor driver|h bridge|h-bridge|esc|electronic speed controller|gate driver)\b", identity):
                candidates.append(component)
    return candidates


def resolve_mechanical_path_contract(
    architecture: Mapping[str, Any], finding: Mapping[str, Any]
) -> ResolutionOutcome:
    before = deepcopy(dict(architecture or {}))
    result = deepcopy(before)
    components = {
        str(item.get("id") or ""): item
        for item in result.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    load_id = str(finding.get("subject_id") or finding.get("component_id") or "")
    load = components.get(load_id)
    if load is None:
        return ResolutionOutcome("promoted", result, False, "topology_regeneration", "mechanical_load_not_found")

    evidence_ids: list[str] = []
    for evidence in finding.get("evidence") or []:
        if isinstance(evidence, Mapping):
            evidence_ids.extend(str(value) for value in evidence.get("candidate_actuator_ids") or [] if str(value))
    candidates = [components[value] for value in dict.fromkeys(evidence_ids) if value in components]
    if not candidates:
        candidates = _mechanical_actuator_candidates(result, load_id)

    selected: list[MutableMapping[str, Any]] = []
    if len(candidates) == 1:
        selected = candidates
    elif len(candidates) > 1:
        try:
            load_quantity = int(float(load.get("quantity") or 1))
        except (TypeError, ValueError):
            load_quantity = 1
        identities = [
            re.sub(r"\b(?:motor|actuator)[ _-]*[1-9]\d*\b", "motor", token(component_identity_text(item)))
            for item in candidates
        ]
        if load_quantity == len(candidates) and len(set(identities)) == 1:
            selected = candidates
    if not selected:
        return ResolutionOutcome(
            "promoted", result, False, "topology_regeneration", "actuator_to_mechanical_load_pairing_ambiguous"
        )

    connections = result.setdefault("connections", [])
    used = {str(item.get("id") or "") for item in connections if isinstance(item, Mapping)}
    load_if = _ensure_mechanical_interface(
        load, direction="input", suffix="mechanical_coupling", name="Mechanical load coupling"
    )
    added = 0
    for actuator in selected:
        actuator_id = str(actuator.get("id") or "")
        if any(
            isinstance(edge, Mapping)
            and {actuator_id, load_id} == {
                str(edge.get("from") or edge.get("source_component_id") or ""),
                str(edge.get("to") or edge.get("target_component_id") or ""),
            }
            and token(edge.get("wire_kind") or edge.get("kind")) == "mechanical"
            for edge in connections
        ):
            continue
        actuator_if = _ensure_mechanical_interface(
            actuator, direction="output", suffix="mechanical_output", name="Mechanical output/shaft"
        )
        base_id = slug(f"repair_mechanical_{actuator_id}_to_{load_id}", "mechanical_coupling")
        edge_id = base_id
        suffix = 2
        while edge_id in used:
            edge_id = f"{base_id}_{suffix}"
            suffix += 1
        used.add(edge_id)
        connections.append({
            "id": edge_id,
            "from": actuator_id,
            "to": load_id,
            "source_component_id": actuator_id,
            "target_component_id": load_id,
            "from_component_id": actuator_id,
            "to_component_id": load_id,
            "from_interface_id": actuator_if,
            "to_interface_id": load_if,
            "source_interface_id": actuator_if,
            "target_interface_id": load_if,
            "from_pin": "MECHANICAL_OUTPUT",
            "to_pin": "LOAD_COUPLING",
            "source_pin": "MECHANICAL_OUTPUT",
            "target_pin": "LOAD_COUPLING",
            "label": "MECHANICAL_COUPLING",
            "interface": "Mechanical attachment/coupling",
            "wire_kind": "mechanical",
            "kind": "mechanical",
            "primary_kind": "mechanical",
            "direction": "output",
            "compatibility_status": "unverified",
            "verification_status": "requires_confirmation",
            "inferred": True,
            "reason": "Registered deterministic resolver paired the only unambiguous actuator/load relationship.",
            "verification_obligations": [
                "Verify shaft/coupling geometry, load rating, fasteners, clearance, alignment, and rotation direction."
            ],
        })
        added += 1
    if added:
        return ResolutionOutcome("applied", result, True, reason="unambiguous_mechanical_path_completed")
    return ResolutionOutcome("promoted", result, False, "topology_regeneration", "mechanical_path_still_unresolved")


def resolve_uart_contract(
    architecture: Mapping[str, Any], finding: Mapping[str, Any]
) -> ResolutionOutcome:
    from .electronic_repair import (
        repair_input_only_receiver_uart_mode,
        repair_obvious_simplex_uart_modes,
        repair_uart_crossed_pairs,
    )

    before = deepcopy(dict(architecture or {}))
    result = deepcopy(before)
    repair_obvious_simplex_uart_modes(result)
    repair_uart_crossed_pairs(result)
    repair_input_only_receiver_uart_mode(result)
    return _outcome_from_mutation(
        before,
        result,
        fallback_tier="constrained_llm",
        no_change_reason="uart_endpoint_or_port_ownership_ambiguous",
    )


def _control_interface(component: Mapping[str, Any], *, sink: bool) -> list[Mapping[str, Any]]:
    output: list[Mapping[str, Any]] = []
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, Mapping):
            continue
        direction = token(interface.get("direction"))
        if sink and direction not in {"input", "bidirectional"}:
            continue
        if not sink and direction not in {"output", "bidirectional"}:
            continue
        kind = token(interface.get("kind") or interface.get("interface_kind"))
        protocol = token(interface.get("protocol"))
        roles = {str(value).upper() for value in interface.get("signal_roles") or []}
        identity = token(" ".join(str(interface.get(key) or "") for key in ("id", "name", "label", "pin", "role")))
        if (
            kind in {"control", "data", "signal", "digital"}
            or protocol in {"pwm", "uart", "can", "spi", "i2c", "gpio"}
            or roles & {"CONTROL", "ENABLE", "PWM", "TX", "RX", "COMMAND"}
            or re.search(r"\b(?:control|enable|pwm|command|uart|rx|tx|gpio)\b", identity)
        ):
            output.append(interface)
    return output


def _compatible_control_pair(source: Mapping[str, Any], sink: Mapping[str, Any]) -> bool:
    source_protocol = token(source.get("protocol"))
    sink_protocol = token(sink.get("protocol"))
    if source_protocol and sink_protocol and source_protocol != sink_protocol:
        return False
    if source_protocol == "uart" or sink_protocol == "uart":
        source_roles = {str(value).upper() for value in source.get("signal_roles") or []}
        sink_roles = {str(value).upper() for value in sink.get("signal_roles") or []}
        if source_roles and sink_roles:
            return bool("TX" in source_roles and "RX" in sink_roles)
    return True


def resolve_driver_missing_control(
    architecture: Mapping[str, Any], finding: Mapping[str, Any]
) -> ResolutionOutcome:
    before = deepcopy(dict(architecture or {}))
    result = deepcopy(before)
    components = {
        str(item.get("id") or ""): item
        for item in result.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    driver_id = str(finding.get("subject_id") or finding.get("component_id") or "")
    driver = components.get(driver_id)
    if driver is None:
        return ResolutionOutcome("promoted", result, False, "constrained_llm", "driver_not_found")

    controllers: list[MutableMapping[str, Any]] = []
    for component_id, component in components.items():
        if component_id == driver_id:
            continue
        caps = set(infer_capabilities(component))
        identity = token(component_identity_text(component))
        if caps & {"controller", "compute", "protocol_host"} or re.search(r"\b(?:controller|mcu|microcontroller|flight controller|processor|computer)\b", identity):
            controllers.append(component)
    sink_interfaces = _control_interface(driver, sink=True)
    candidate_pairs: list[tuple[MutableMapping[str, Any], Mapping[str, Any], Mapping[str, Any]]] = []
    for controller in controllers:
        for source_if in _control_interface(controller, sink=False):
            for sink_if in sink_interfaces:
                if _compatible_control_pair(source_if, sink_if):
                    candidate_pairs.append((controller, source_if, sink_if))
    # Collapse duplicate semantic aliases of the exact same typed endpoint pair.
    unique: dict[tuple[str, str, str], tuple[MutableMapping[str, Any], Mapping[str, Any], Mapping[str, Any]]] = {}
    for controller, source_if, sink_if in candidate_pairs:
        key = (
            str(controller.get("id") or ""),
            str(source_if.get("id") or source_if.get("pin") or source_if.get("name") or ""),
            str(sink_if.get("id") or sink_if.get("pin") or sink_if.get("name") or ""),
        )
        unique[key] = (controller, source_if, sink_if)
    candidate_pairs = list(unique.values())
    if len(candidate_pairs) != 1:
        return ResolutionOutcome(
            "promoted", result, False, "constrained_llm", "driver_control_controller_or_interface_not_unique"
        )

    controller, source_if, sink_if = candidate_pairs[0]
    controller_id = str(controller.get("id") or "")
    if any(
        isinstance(edge, Mapping)
        and {controller_id, driver_id} == {
            str(edge.get("from") or edge.get("source_component_id") or ""),
            str(edge.get("to") or edge.get("target_component_id") or ""),
        }
        and token(edge.get("classification") or edge.get("kind")) in {"control", "data", "signal"}
        for edge in result.get("connections") or []
    ):
        return ResolutionOutcome("promoted", result, False, "constrained_llm", "existing_control_relationship_not_validator_complete")

    protocol = token(source_if.get("protocol") or sink_if.get("protocol"))
    source_pin = str(source_if.get("pin") or source_if.get("name") or "CONTROL_OUT")
    target_pin = str(sink_if.get("pin") or sink_if.get("name") or "CONTROL_IN")
    base_id = slug(f"repair_{controller_id}_to_{driver_id}_control", "driver_control")
    used = {str(edge.get("id") or "") for edge in result.get("connections") or [] if isinstance(edge, Mapping)}
    edge_id = base_id
    suffix = 2
    while edge_id in used:
        edge_id = f"{base_id}_{suffix}"
        suffix += 1
    result.setdefault("connections", []).append({
        "id": edge_id,
        "from": controller_id,
        "to": driver_id,
        "source_component_id": controller_id,
        "target_component_id": driver_id,
        "from_component_id": controller_id,
        "to_component_id": driver_id,
        "source_interface_id": str(source_if.get("id") or ""),
        "target_interface_id": str(sink_if.get("id") or ""),
        "from_interface_id": str(source_if.get("id") or ""),
        "to_interface_id": str(sink_if.get("id") or ""),
        "source_pin": source_pin,
        "target_pin": target_pin,
        "from_pin": source_pin,
        "to_pin": target_pin,
        "protocol": protocol,
        "classification": "control",
        "connection_kind": "control",
        "kind": "control",
        "primary_kind": "control",
        "wire_kind": "data",
        "signal_role": "CONTROL",
        "signal_roles": ["CONTROL"],
        "compatibility_status": "unverified",
        "verification_status": "requires_confirmation",
        "reason": "Registered deterministic resolver connected the only compatible controller output to the only driver control input.",
        "inferred": True,
    })
    return ResolutionOutcome("applied", result, True, reason="unambiguous_driver_control_completed")


def resolve_mechanical_electrical_mismatch(
    architecture: Mapping[str, Any], finding: Mapping[str, Any]
) -> ResolutionOutcome:
    from .electronic_repair import reclassify_mechanical_only_connections, synthesize_explicit_mechanical_interfaces

    before = deepcopy(dict(architecture or {}))
    result = deepcopy(before)
    reclassify_mechanical_only_connections(result)
    synthesize_explicit_mechanical_interfaces(result)
    return _outcome_from_mutation(
        before,
        result,
        fallback_tier="constrained_llm",
        no_change_reason="mechanical_electrical_classification_not_unambiguous",
    )


def resolve_rf_air_link(
    architecture: Mapping[str, Any], finding: Mapping[str, Any]
) -> ResolutionOutcome:
    from .electronic_repair import repair_explicit_rf_antenna_links, repair_over_air_rf_relationships

    before = deepcopy(dict(architecture or {}))
    result = deepcopy(before)
    repair_explicit_rf_antenna_links(result)
    repair_over_air_rf_relationships(result)
    return _outcome_from_mutation(
        before,
        result,
        fallback_tier="constrained_llm",
        no_change_reason="rf_air_link_endpoints_not_unambiguous",
    )


def _spec(
    rule_id: str,
    repairability: str,
    resolver: Resolver,
    *,
    fallback: str,
    safe: bool = True,
    evidence: bool = False,
    user: bool = False,
    scope: str = "affected_subsystem",
    execution_path: str = "",
) -> BlockerResolverSpec:
    return BlockerResolverSpec(
        rule_id=rule_id,
        default_repairability=repairability,
        resolver=resolver,
        fallback_tier=fallback,
        safe_for_automatic_execution=safe,
        requires_evidence=evidence,
        requires_user_decision=user,
        affected_scope=scope,
        execution_path=execution_path or repairability,
    )


# The registry names concrete finding codes, not validator functions.  Validators
# remain the single source of truth for detection/evidence; this table only owns
def resolve_composite_implementation_identity(
    architecture: Mapping[str, Any], finding: Mapping[str, Any]
) -> ResolutionOutcome:
    """Split only an already-proven exact product + unambiguous generic role."""
    from .implementation_identity import repair_composite_implementation_identities

    before = deepcopy(dict(architecture or {}))
    repaired, repairs = repair_composite_implementation_identities(before, finding=finding)
    changed = _fingerprint(before) != _fingerprint(repaired)
    if changed:
        return ResolutionOutcome(
            "applied", repaired, True, "",
            "composite_exact_part_split_into_individual_physical_components",
        )
    reason = "composite_identity_requires_topology_regeneration"
    if repairs:
        reason = str(repairs[-1].get("reason") or reason)
    return ResolutionOutcome("promoted", repaired, False, "topology_regeneration", reason)


# resolution policy and callable execution paths.
BLOCKER_RESOLVERS: Dict[str, BlockerResolverSpec] = {}


def _register_many(rule_ids: Sequence[str], **kwargs: Any) -> None:
    for rule_id in rule_ids:
        BLOCKER_RESOLVERS[rule_id] = _spec(rule_id, **kwargs)


_register_many(
    ["ARCHITECTURE.COMPOSITE_IMPLEMENTATION_IDENTITY"],
    repairability="deterministic",
    resolver=resolve_composite_implementation_identity,
    fallback="topology_regeneration",
    scope="component_and_bom_identity",
    execution_path="registered_deterministic_resolver",
)


_register_many(
    [
        "GRAPH.MISSING_ENDPOINT",
        "GRAPH.COMPONENT_INTERFACE_MISSING",
        "GRAPH.INVALID_INTERFACE_ENDPOINT",
    ],
    repairability="deterministic",
    resolver=resolve_graph_endpoint_contract,
    fallback="constrained_llm",
    scope="connection",
    execution_path="registered_deterministic_resolver",
)
_register_many(
    ["MECHANICAL.ELECTRICAL_MISMATCH"],
    repairability="deterministic",
    resolver=resolve_mechanical_electrical_mismatch,
    fallback="constrained_llm",
    scope="connection",
    execution_path="registered_deterministic_resolver",
)
_register_many(
    ["POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"],
    repairability="deterministic",
    resolver=resolve_power_harness_contract,
    fallback="constrained_llm",
    scope="component_power_domain",
    execution_path="registered_deterministic_resolver",
)
_register_many(
    ["GRAPH.REQUIRED_PROTECTIVE_PART_MISSING", "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED", "PASSIVE.ACROSS_NET_INCOMPLETE"],
    repairability="deterministic",
    resolver=resolve_required_protection_contract,
    fallback="constrained_llm",
    scope="owning_power_or_signal_domain",
    execution_path="registered_deterministic_resolver",
)
_register_many(
    ["MECHANICAL.PATH_MISSING"],
    repairability="deterministic",
    resolver=resolve_mechanical_path_contract,
    fallback="topology_regeneration",
    scope="mechanical_subsystem",
    execution_path="registered_deterministic_resolver",
)
_register_many(
    ["UART.TX_TO_TX", "UART.MISSING_TX_RX"],
    repairability="deterministic",
    resolver=resolve_uart_contract,
    fallback="constrained_llm",
    scope="uart_link",
    execution_path="registered_deterministic_resolver",
)
_register_many(
    ["DRIVER.MISSING_CONTROL"],
    repairability="deterministic",
    resolver=resolve_driver_missing_control,
    fallback="constrained_llm",
    scope="driver_subsystem",
    execution_path="registered_deterministic_resolver",
)
_register_many(
    ["RF.CONDUCTIVE_AIR_LINK"],
    repairability="deterministic",
    resolver=resolve_rf_air_link,
    fallback="constrained_llm",
    scope="rf_link",
    execution_path="registered_deterministic_resolver",
)

_CONSTRAINED_CODES = [
    "GRAPH.ISOLATED_LIVE_COMPONENT",
    "POWER.NO_SOURCE",
    "POWER.SOURCE_REFERENCE_MISMATCH",
    "SOURCE.HOLDER_WITHOUT_BATTERY",
    "POWER.CHARGER_IN_OPERATING_PATH",
    "THERMAL.FAN_POWER_PATH_MISSING",
    "THERMAL.FAN_SERVICE_MISSING",
    "SAFETY.FAIL_SAFE_POLARITY_UNDEFINED",
    "ACTUATOR.DRIVER_PROTOCOL_MISMATCH",
    "INTERFACE.INCOMPATIBLE_ENDPOINTS",
    "CONTACT.MISSING_REFERENCE",
    "DRIVER.MISSING_POWER",
    "DRIVER.MISSING_OUTPUT",
    "SPI.MISSING_SCK",
    "SPI.MISSING_MOSI",
    "SPI.MISSING_MISO",
    "SPI.MISSING_CS",
    "SPI.DUPLICATE_CS",
    "I2C.MISSING_SDA",
    "I2C.MISSING_SCL",
    "I2C.MISSING_PULLUPS",
    "I2C.ADDRESS_COLLISION",
    "CAN.MISSING_CONTROLLER_TRANSCEIVER",
    "CAN.MISSING_TX",
    "CAN.MISSING_RX",
    "CAN.MISSING_CANH",
    "CAN.MISSING_CANL",
    "RS485.MISSING_PAIR",
    "RS485.MISSING_DIRECTION_CONTROL",
    "USB.MISSING_VBUS",
    "USB.MISSING_GND",
    "USB.MISSING_DPLUS",
    "USB.MISSING_DMINUS",
    "USB.MISSING_CC",
    "PWM.MISSING_CONTROL",
    "ANALOG.MISSING_SIGNAL",
    "AUDIO.MISSING_SOURCE",
    "AUDIO.MISSING_LOAD",
    "LED.MISSING_CURRENT_LIMITING",
]
_register_many(
    _CONSTRAINED_CODES,
    repairability="constrained_llm",
    resolver=resolve_via_constrained_llm,
    fallback="topology_regeneration",
    scope="affected_subsystem",
    execution_path="constrained_patch",
)

_TOPOLOGY_CODES = [
    "THERMAL.INTERFACE_MISSING",
    "MECHANICAL.MOUNT_MISSING",
    "MECHANICAL.SUPPORT_ISOLATED",
    "SAFETY.CHAIN_ENDPOINT_MISSING",
    "SAFETY.CHAIN_PATH_MISSING",
    "SAFETY.SOFTWARE_BYPASS",
    "CAN.MISSING_CONTROLLER",
    "CAN.MISSING_TRANSCEIVER",
    "CAN.MISSING_TERMINATION",
    "TRANSPORT.INCOMPLETE_TOPOLOGY",
    "COMPILER.UNSUPPORTED_GENERIC_FALLBACK",
    "COMPILER.BOM_LINK_MISSING",
    "COMPILER.DUPLICATE_FUNCTIONAL_BLOCK",
    "COMPILER.PROVISIONAL_PHYSICAL_COMPONENT",
    "COMPILER.GENERIC_PHYSICAL_IDENTITY",
    "COMPILER.DUPLICATE_BOM_IDENTITY",
    "COMPILER.TRACEABILITY_EDGE_MISSING",
    "COMPILER.PROHIBITED_FUNCTION_PRESENT",
    "COMPILER.REQUIRED_FUNCTION_MISSING",
    "COMPILER.THERMAL_CONTRACT_MISSING",
    "COMPILER.REQUIRED_CALCULATION_MISSING",
    "COMPILER.ACTUATOR_CLASS_MISMATCH",
    "COMPILER.MOTOR_BUS_VOLTAGE_MISMATCH",
    "COMPILER.REQUIRED_INTERFACE_CONTRACT_MISSING",
    "COMPILER.INTERPROCESSOR_PROTOCOL_INCOMPLETE",
    "COMPILER.HARDWARE_SAFETY_CHAIN_INCOMPLETE",
    "COMPILER.THERMAL_MECHANICAL_RELATION_MISSING",
    "COMPILER.PROVISIONAL_COMPONENT_PRESENT",
    "COMPILER.REQUIRED_PARTITION_MISSING",
    "COMPILER.ROBOT_CHANNEL_COUNT_INCOMPLETE",
    "COMPILER.REQUIRED_POWER_DOMAIN_MISSING",
    "COMPILER.CAN_TOPOLOGY_INCOMPLETE",
    "COMPILER.USB_TOPOLOGY_INCOMPLETE",
    "COMPILER.UART_TOPOLOGY_INCOMPLETE",
    "COMPILER.UNSUPPORTED_TRANSPORT_DECISION",
    "LOGIC.VOLTAGE_INCOMPATIBLE",
]
_register_many(
    ["POWER.VOLTAGE_INCOMPATIBLE"],
    repairability="deterministic",
    resolver=resolve_power_voltage_domain_contract,
    fallback="topology_regeneration",
    scope="affected_power_path",
    execution_path="registered_deterministic_resolver",
)

_register_many(
    _TOPOLOGY_CODES,
    repairability="topology_regeneration",
    resolver=resolve_via_topology_regeneration,
    fallback="alternate_reference_regeneration",
    scope="affected_subsystem",
    execution_path="subsystem_regeneration",
)

_NEEDS_EVIDENCE_CODES = [
    "POWER.PARALLEL_LOAD_EXCEEDED",
    "POWER.SERIES_CAPACITY",
    "POWER.PEAK_CAPACITY_EXCEEDED",
    "POWER.COMPONENT_VOLTAGE_RATING_INSUFFICIENT",
]
_register_many(
    _NEEDS_EVIDENCE_CODES,
    repairability="not_repairable",
    resolver=resolve_not_automatable,
    fallback="needs_lookup",
    safe=False,
    evidence=True,
    scope="affected_electrical_domain",
    execution_path="external_evidence_or_design_change",
)
_register_many(
    [
        "SAFETY.MANUAL_REARM_MISSING",
        "INTENT.UNRESOLVED_BLOCKING_DECISION",
        "INTENT.MATERIALLY_CONSEQUENTIAL_AMBIGUITY",
        "REQUIREMENT.USER_CONFIRMATION_REQUIRED",
    ],
    repairability="requires_user_decision",
    resolver=resolve_via_user_decision,
    fallback="requires_user_decision",
    safe=False,
    user=True,
    scope="safety_function",
    execution_path="user_decision",
)
_register_many(
    [
        "COMPILER.UNRELATED_FUNCTION_PRESENT",
        "COMPILER.TRACEABILITY_MISSING",
        "COMPILER.INTERNAL_CONTRACT_DEFECT",
    ],
    repairability="compiler_defect",
    resolver=resolve_as_compiler_defect,
    fallback="compiler_defect",
    safe=False,
    scope="compiler",
    execution_path="compiler_fix",
)


def get_blocker_resolver(rule_id: Any) -> Optional[BlockerResolverSpec]:
    return BLOCKER_RESOLVERS.get(str(rule_id or "").strip().upper())


def blocker_resolution_registry_metadata() -> list[Dict[str, Any]]:
    return [BLOCKER_RESOLVERS[key].as_dict() for key in sorted(BLOCKER_RESOLVERS)]


def _is_structural(finding: Mapping[str, Any]) -> bool:
    severity = token(finding.get("severity") or finding.get("severity_class"))
    return bool(
        finding.get("blocking") is True
        or finding.get("blocks_buildability") is True
        or severity in {"structural blocker", "structural_blocker", "blocker", "critical"}
    )


def _finding_code(finding: Mapping[str, Any]) -> str:
    return str(finding.get("rule_id") or finding.get("code") or finding.get("id") or "").strip().upper()


def canonicalize_structural_finding(finding: Mapping[str, Any]) -> Dict[str, Any]:
    """Attach/repair the canonical resolution contract on one finding.

    Unknown structural rules are *not* granted a generic model repair.  If an
    upstream validator/model claimed a machine mode for an unregistered code,
    the claim is demoted to ``not_repairable`` and marked as a registry defect.
    """

    item = dict(finding or {})
    if not _is_structural(item):
        return item
    code = _finding_code(item)
    spec = get_blocker_resolver(code)
    explicit = token(item.get("repair_strategy") or item.get("repairability")).replace(" ", "_")
    if spec is None:
        if explicit in MACHINE_REPAIRABILITIES:
            item["repairability"] = "not_repairable"
            item["repair_strategy"] = "not_repairable"
            item["resolution_contract_error"] = "unregistered_machine_repairability_demoted"
            item["declared_repairability"] = explicit
        elif explicit in VALID_REPAIR_TIERS:
            item["repairability"] = explicit
            item["repair_strategy"] = explicit
        else:
            item["repairability"] = "not_repairable"
            item["repair_strategy"] = "not_repairable"
        item["resolver_registered"] = False
        item["safe_for_automatic_execution"] = False
        return item

    promoted_from = token(item.get("repair_promoted_from")).replace(" ", "_")
    requested = explicit
    allowed_promotions = {
        spec.fallback_tier,
        "needs_lookup",
        "requires_user_decision",
        "topology_regeneration",
        "alternate_reference_regeneration",
        "full_isolated_regeneration",
        "compiler_defect",
        "not_repairable",
    }
    if promoted_from == spec.default_repairability and requested in allowed_promotions:
        repairability = requested
    else:
        repairability = spec.default_repairability
    item.update({
        "repairability": repairability,
        "repair_strategy": repairability,
        "resolver_registered": True,
        "resolver_name": spec.resolver.__name__,
        "resolver_fallback_tier": spec.fallback_tier,
        "safe_for_automatic_execution": spec.safe_for_automatic_execution,
        "requires_external_evidence": bool(spec.requires_evidence or repairability == "needs_lookup"),
        "requires_user_confirmation": bool(spec.requires_user_decision or repairability == "requires_user_decision"),
        "affected_scope": item.get("affected_scope") or spec.affected_scope,
        "resolver_execution_path": spec.execution_path,
    })
    return item


def repair_strategy_for_finding(finding: Mapping[str, Any]) -> str:
    item = canonicalize_structural_finding(finding)
    if not _is_structural(item):
        explicit = token(item.get("repair_strategy") or item.get("repairability")).replace(" ", "_")
        return explicit if explicit in VALID_REPAIR_TIERS else "not_repairable"
    return str(item.get("repair_strategy") or item.get("repairability") or "not_repairable")


def finding_resolution_key(finding: Mapping[str, Any]) -> tuple[str, str]:
    return (
        _finding_code(finding),
        str(
            finding.get("subject_id")
            or finding.get("component_id")
            or finding.get("connection_id")
            or finding.get("interface_id")
            or "architecture"
        ),
    )


def apply_registered_deterministic_resolvers(
    architecture: Mapping[str, Any],
    findings: Sequence[Mapping[str, Any]],
) -> tuple[Dict[str, Any], Dict[tuple[str, str], ResolutionOutcome]]:
    """Invoke every remaining registered deterministic root at most once.

    The caller revalidates after this pass.  If the same root survives, it must
    be explicitly promoted with :func:`promote_unresolved_deterministic_findings`.
    """

    working = deepcopy(dict(architecture or {}))
    outcomes: Dict[tuple[str, str], ResolutionOutcome] = {}
    for raw in findings:
        if not isinstance(raw, Mapping):
            continue
        finding = canonicalize_structural_finding(raw)
        if repair_strategy_for_finding(finding) != "deterministic":
            continue
        key = finding_resolution_key(finding)
        if key in outcomes:
            continue
        spec = get_blocker_resolver(key[0])
        if spec is None or not callable(spec.resolver):
            outcomes[key] = ResolutionOutcome(
                "promoted", working, False, "compiler_defect", "deterministic_resolver_missing"
            )
            continue
        outcome = spec.resolver(working, finding)
        if isinstance(outcome.architecture, Mapping):
            working = deepcopy(dict(outcome.architecture))
        outcomes[key] = ResolutionOutcome(
            status=outcome.status,
            architecture=deepcopy(working),
            changed=bool(outcome.changed),
            next_tier=outcome.next_tier,
            reason=outcome.reason,
        )
    return working, outcomes


def promote_unresolved_deterministic_findings(
    findings: Sequence[Mapping[str, Any]],
    outcomes: Mapping[tuple[str, str], ResolutionOutcome],
) -> list[Dict[str, Any]]:
    """Make deterministic failure explicit after revalidation.

    A deterministic blocker can never leave this function still labelled
    deterministic after its registered resolver failed to close it.
    """

    promoted: list[Dict[str, Any]] = []
    for raw in findings:
        if not isinstance(raw, Mapping):
            promoted.append(dict(raw))
            continue
        item = canonicalize_structural_finding(raw)
        if repair_strategy_for_finding(item) != "deterministic":
            promoted.append(item)
            continue
        key = finding_resolution_key(item)
        spec = get_blocker_resolver(key[0])
        outcome = outcomes.get(key)
        next_tier = (
            (outcome.next_tier if outcome else "")
            or (spec.fallback_tier if spec else "compiler_defect")
            or "compiler_defect"
        )
        item["repair_promoted_from"] = "deterministic"
        item["repairability"] = next_tier
        item["repair_strategy"] = next_tier
        item["repair_promotion_reason"] = (
            "deterministic_resolver_mutated_graph_but_root_survived_revalidation"
            if outcome and outcome.changed
            else outcome.reason if outcome and outcome.reason
            else "deterministic_resolver_did_not_close_finding"
        )
        promoted.append(canonicalize_structural_finding(item))
    return promoted


__all__ = [
    "BLOCKER_RESOLVERS",
    "BlockerResolverSpec",
    "MACHINE_REPAIRABILITIES",
    "ResolutionOutcome",
    "VALID_REPAIR_TIERS",
    "apply_registered_deterministic_resolvers",
    "blocker_resolution_registry_metadata",
    "canonicalize_structural_finding",
    "finding_resolution_key",
    "get_blocker_resolver",
    "promote_unresolved_deterministic_findings",
    "repair_strategy_for_finding",
]
