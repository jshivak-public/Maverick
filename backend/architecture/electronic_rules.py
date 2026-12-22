"""Capability-driven invariant registry for electronic architecture graphs.

Rules consume only the normalized graph.  They do not trust model-supplied
validation statuses, and they never turn a workflow instruction into evidence
that a physical measurement passed.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .capabilities import (
    component_identity_text,
    component_text,
    infer_capabilities,
    is_safety_control_component,
    normalize_category,
    slug,
    token,
)
from .electronic_model import extract_signal_roles, infer_protocol
from .semantic_contracts import classify_energy_source_contract, is_root_operating_energy_source
from .interface_semantics import (
    component_requires_driver_path,
    normalize_component_role,
    validate_architecture_interface_semantics,
)
from .validate import deduplicate_issues, make_issue
from .implementation_identity import COMPOSITE_RULE_ID, find_composite_implementation_identities


IssueList = List[Dict[str, Any]]
Applicability = Callable[[Mapping[str, Any]], bool]
EvidenceCollector = Callable[[Mapping[str, Any]], Any]
Validator = Callable[[Mapping[str, Any]], IssueList]


@dataclass(frozen=True)
class ElectronicRule:
    """One registered invariant with inspectable execution metadata."""

    rule_id: str
    description: str
    severity: str
    repairability: str
    applies: Applicability
    evidence: EvidenceCollector
    validator: Validator

    def as_dict(self) -> Dict[str, Any]:
        return {
            "id": self.rule_id,
            "description": self.description,
            "severity": self.severity,
            "repairability": self.repairability,
            "applicability": self.applies.__name__,
            "evidence": self.evidence.__name__,
            "validator": self.validator.__name__,
        }


def _issue(
    rule_id: str,
    severity: str,
    category: str,
    subject_type: str,
    subject_id: str,
    message: str,
    *,
    required_fields: Optional[Sequence[str]] = None,
    evidence: Optional[Sequence[Any]] = None,
    repairability: str = "not_repairable",
    affected_ids: Optional[Sequence[str]] = None,
    connection_ids: Optional[Sequence[str]] = None,
    interface_ids: Optional[Sequence[str]] = None,
    net_ids: Optional[Sequence[str]] = None,
    suggested_resolution: str = "",
) -> Dict[str, Any]:
    item = make_issue(
        rule_id,
        severity,
        category,
        subject_type,
        subject_id,
        message,
        required_fields=list(required_fields or []),
        evidence=list(evidence or []),
        rule_id=rule_id,
        code=rule_id,
        repairability=repairability,
        affected_ids=list(affected_ids or []),
        connection_ids=list(connection_ids or []),
        interface_ids=list(interface_ids or []),
        net_ids=list(net_ids or []),
        suggested_resolution=suggested_resolution,
    )
    # Rule IDs are public API.  Legacy issue normalization slugifies its `id`,
    # so restore the stable dotted identifier for engine-produced issues.
    item["id"] = rule_id
    item["rule_id"] = rule_id
    item["code"] = rule_id
    # The resolver registry owns executable repairability. Do not restore the
    # validator's legacy hint after normalize_issue() has canonicalized it.
    # This keeps detection/evidence validator-owned without allowing a rule to
    # advertise a machine repair mode that has no registered path.
    from .blocker_resolvers import canonicalize_structural_finding

    return canonicalize_structural_finding(item)


def _components(architecture: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    return [item for item in architecture.get("components") or [] if isinstance(item, Mapping)]


def _connections(architecture: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    return [item for item in architecture.get("connections") or [] if isinstance(item, Mapping)]


def _component_map(architecture: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    return {str(item.get("id")): item for item in _components(architecture)}


def _caps(component: Mapping[str, Any]) -> Set[str]:
    return set(component.get("capabilities") or [])


def _source_caps(component: Mapping[str, Any]) -> Set[str]:
    """Return capabilities used only for operating-source classification.

    Source identity must survive an omitted model token (for example a plainly
    named battery without ``provides_power``), while the rest of the validator
    continues to consume the canonical normalized capability set.
    """
    return set(infer_capabilities(component))


def _is_charging_only(component: Mapping[str, Any]) -> bool:
    """Return whether a component is active only while the product is charging.

    Charging hardware is still represented and validated, but it must not be
    mistaken for a live operating load/driver while the robot is executing its
    mission.  Missing dock/charger details therefore remain visible as
    verification work instead of multiplying unrelated structural blockers.
    """
    caps = _source_caps(component)
    if caps & {"charging_only", "battery_charger"}:
        return True
    identity = component_text(component)
    return bool(re.search(
        r"\b(?:onboard|on-board)?\s*(?:lifepo4\s+)?charger\b|"
        r"\b(?:dock|docking|charge|charging)\s+(?:connector|contacts?|inlet|port|interface)\b",
        identity,
        flags=re.IGNORECASE,
    ))


def _is_energy_source(component: Mapping[str, Any]) -> bool:
    """Return whether the canonical contract admits a root operating source.

    Generated ``provides_power`` metadata is never sufficient by itself. The
    normalized contract requires a source role, a physical power-output
    interface, and a compatible voltage domain, with hard exclusions applied
    before this validator executes.
    """
    if _is_charging_only(component):
        return False
    return is_root_operating_energy_source(component)


def _graph_energy_source(architecture: Mapping[str, Any], component: Mapping[str, Any]) -> bool:
    """Return whether a node is a canonical root source for operating power.

    Regulator outputs are valid downstream providers but are not independent
    root energy sources. External powered hosts qualify only when their exported
    rail is explicitly represented and verified by the source contract.
    """
    if _is_charging_only(component):
        return False
    contract = component.get("energy_source_contract")
    if not isinstance(contract, Mapping):
        contract = classify_energy_source_contract(component)
    return bool(contract.get("root_operating_source"))


def _live_required(component: Mapping[str, Any]) -> bool:
    return bool(component.get("live", True)) and not bool(component.get("optional"))


def _self_powered_or_external(component: Mapping[str, Any]) -> bool:
    caps = _caps(component)
    requirements = component.get("power_requirements") or {}
    return bool(
        component.get("self_powered") is True
        or requirements.get("self_powered") is True
        or caps & {"self_powered", "external_interface"}
        or token(component.get("selected_status")) in {
            "external", "external device", "external interface", "user owned", "user-owned",
        }
    )


def _is_internal_subcomponent(
    architecture: Mapping[str, Any],
    component: Mapping[str, Any],
) -> bool:
    """Return whether a graph node is a functional block inside another part.

    This is intentionally domain-agnostic.  It relies on structured host/part
    identity plus explicit internal/onboard evidence, never a product name.
    """
    if component.get("internal_subcomponent") is True or component.get("embedded") is True:
        return True
    if component.get("host_component_id"):
        return True

    component_id = str(component.get("id") or "")
    part_id = str(
        component.get("physical_part_id")
        or component.get("part_id")
        or component.get("bom_part_id")
        or ""
    )
    if not component_id or not part_id:
        return False
    peers = [
        peer for peer in _components(architecture)
        if str(peer.get("id") or "") != component_id
        and str(
            peer.get("physical_part_id")
            or peer.get("part_id")
            or peer.get("bom_part_id")
            or ""
        ) == part_id
    ]
    if not peers:
        return False

    evidence = component_text(component)
    if re.search(
        r"\b(?:integrated|internal|on[ -]?board|embedded|same (?:pcb|board|module)|"
        r"all[ -]?in[ -]?one|aio)\b",
        evidence,
        flags=re.IGNORECASE,
    ):
        return True

    peer_ids = {str(peer.get("id") or "") for peer in peers}
    for connection in _incident(architecture, component_id):
        if _peer(connection, component_id) not in peer_ids:
            continue
        if connection.get("internal") is True or token(connection.get("connection_scope")) == "internal":
            return True
        text = " ".join(str(connection.get(key) or "") for key in (
            "label", "interface", "wire", "description",
        ))
        if re.search(r"\b(?:internal|on[ -]?board|pcb (?:trace|plane|copper)|same board)\b", text, flags=re.IGNORECASE):
            return True
    return False


def _endpoint(connection: Mapping[str, Any], source: bool) -> str:
    return str(
        connection.get("source_component_id" if source else "target_component_id")
        or connection.get("from" if source else "to")
        or ""
    )


def _endpoint_pin(connection: Mapping[str, Any], source: bool) -> str:
    return str(
        connection.get("source_pin" if source else "target_pin")
        or connection.get("from_pin" if source else "to_pin")
        or ""
    )


def _peer(connection: Mapping[str, Any], component_id: str) -> str:
    source = _endpoint(connection, True)
    target = _endpoint(connection, False)
    return target if source == component_id else source if target == component_id else ""


def _incident(architecture: Mapping[str, Any], component_id: str) -> List[Mapping[str, Any]]:
    return [
        connection for connection in _connections(architecture)
        if component_id in {_endpoint(connection, True), _endpoint(connection, False)}
    ]


def _is_electrical(connection: Mapping[str, Any]) -> bool:
    relationship_type = re.sub(
        r"[^a-z0-9]+", "_",
        str(connection.get("relationship_type") or "").strip().lower(),
    ).strip("_")
    if relationship_type in {
        "mechanical_mount", "thermal_interface", "thermal_path", "airflow",
        "containment", "spatial_constraint", "software_dependency",
    }:
        return False
    return connection.get("classification") not in {
        "mechanical", "thermal", "fluid", "support", "airflow",
        "containment", "spatial", "software",
    }


def _is_positive(connection: Mapping[str, Any]) -> bool:
    conductors = {token(value).replace(" ", "_") for value in connection.get("power_conductors") or []}
    if conductors:
        return bool(conductors & {"positive", "ac_line", "ac_hot"})
    classification = connection.get("classification") or connection.get("connection_kind")
    roles = set(connection.get("signal_roles") or [])
    polarity = token(connection.get("polarity"))
    if classification in {"ground", "ac_return"} or polarity in {"return", "ground", "negative", "ac_return"}:
        return False
    if "GROUND" in roles and classification not in {"positive_power", "ac_power"}:
        return False
    return classification in {"positive_power", "ac_power"} or polarity in {"positive", "ac_line", "ac_hot"} or (
        "POSITIVE" in roles and classification not in {"ground", "ac_return", "data", "control", "signal", "mechanical", "rf"}
    )


def _is_return(connection: Mapping[str, Any]) -> bool:
    conductors = {token(value).replace(" ", "_") for value in connection.get("power_conductors") or []}
    if conductors:
        return bool(conductors & {"return", "ac_return", "ac_common", "ac_neutral"})
    classification = connection.get("classification") or connection.get("connection_kind")
    polarity = token(connection.get("polarity"))
    if classification in {"ground", "ac_return"} or polarity in {"return", "ground", "negative", "ac_return"}:
        return True
    return (
        "GROUND" in set(connection.get("signal_roles") or [])
        and classification not in {"data", "control", "signal", "mechanical", "rf", "ac_power"}
    )


def _adjacency(
    architecture: Mapping[str, Any],
    predicate: Callable[[Mapping[str, Any]], bool],
) -> Dict[str, Set[str]]:
    graph: Dict[str, Set[str]] = {}
    for connection in _connections(architecture):
        if not predicate(connection):
            continue
        source, target = _endpoint(connection, True), _endpoint(connection, False)
        if not source or not target:
            continue
        graph.setdefault(source, set()).add(target)
        graph.setdefault(target, set()).add(source)
    return graph


def _reachable(graph: Mapping[str, Set[str]], starts: Iterable[str]) -> Set[str]:
    seen = {value for value in starts if value}
    pending = list(seen)
    while pending:
        current = pending.pop()
        for neighbor in graph.get(current, set()):
            if neighbor not in seen:
                seen.add(neighbor)
                pending.append(neighbor)
    return seen


def _source_reachability(
    graph: Mapping[str, Set[str]],
    source_ids: Iterable[str],
) -> Dict[str, Set[str]]:
    """Return the real source identities that can reach every graph node.

    Tracking source provenance per branch prevents a multi-domain design from
    being validated against an unrelated battery or supply elsewhere in the
    architecture.
    """
    result: Dict[str, Set[str]] = {}
    for source_id in (value for value in source_ids if value):
        for node_id in _reachable(graph, [source_id]):
            result.setdefault(node_id, set()).add(source_id)
    return result


def _all(_: Mapping[str, Any]) -> bool:
    return True


def _graph_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "component_ids": [component.get("id") for component in _components(architecture)],
        "connection_ids": [connection.get("id") for connection in _connections(architecture)],
        "net_ids": [net.get("id") for net in architecture.get("nets") or []],
    }


def validate_graph_integrity(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    components = _component_map(architecture)
    interface_owners = {
        str(interface.get("id")): str(component.get("id"))
        for component in _components(architecture)
        for interface in component.get("typed_interfaces") or []
        if interface.get("id")
    }
    interfaces = {
        str(interface.get("id")): interface
        for component in _components(architecture)
        for interface in component.get("typed_interfaces") or []
        if interface.get("id")
    }
    for connection in _connections(architecture):
        # Mechanical, fluid, and support relationships remain part of the
        # canonical multidisciplinary model, but they do not require both
        # endpoints to exist in the reduced electrical validation graph.
        if not _is_electrical(connection):
            continue
        connection_id = str(connection.get("id") or "connection")
        source, target = _endpoint(connection, True), _endpoint(connection, False)
        target_net = str(connection.get("target_net_id") or "")
        missing = []
        if source not in components:
            missing.append("source_component_id")
        if target not in components and not target_net:
            missing.append("target_component_id")
        if missing:
            issues.append(_issue(
                "GRAPH.MISSING_ENDPOINT", "structural_blocker", "graph_topology",
                "connection", connection_id,
                f"Connection {connection_id} references a missing electrical endpoint.",
                required_fields=missing,
                evidence=[{"source": source, "target": target, "target_net_id": target_net}],
                repairability="deterministic",
                affected_ids=[value for value in (source, target) if value],
                connection_ids=[connection_id],
            ))
            continue
        for source_side in (True, False):
            component_id = source if source_side else target
            if not component_id or component_id not in components:
                continue
            key = "source_interface_id" if source_side else "target_interface_id"
            interface_id = str(connection.get(key) or "")
            typed = components[component_id].get("typed_interfaces") or []
            if not typed:
                issues.append(_issue(
                    "GRAPH.COMPONENT_INTERFACE_MISSING", "structural_blocker", "graph_topology",
                    "component", component_id,
                    f"{components[component_id].get('label') or component_id} has no typed electrical interface for connection {connection_id}.",
                    required_fields=["typed_interfaces"],
                    evidence=[{"connection_id": connection_id, "endpoint": "source" if source_side else "target"}],
                    repairability="deterministic",
                    affected_ids=[component_id],
                    connection_ids=[connection_id],
                ))
            elif not interface_id or interface_owners.get(interface_id) != component_id:
                issues.append(_issue(
                    "GRAPH.INVALID_INTERFACE_ENDPOINT", "structural_blocker", "graph_topology",
                    "connection", connection_id,
                    f"Connection {connection_id} does not terminate on a valid interface owned by {component_id}.",
                    required_fields=[key],
                    evidence=[{"component_id": component_id, "interface_id": interface_id}],
                    repairability="deterministic",
                    affected_ids=[component_id],
                    connection_ids=[connection_id],
                    interface_ids=[interface_id] if interface_id else [],
                ))
        source_interface_id = str(connection.get("source_interface_id") or "")
        target_interface_id = str(connection.get("target_interface_id") or "")
        endpoint_kinds = {
            str(interfaces.get(source_interface_id, {}).get("interface_kind") or ""),
            str(interfaces.get(target_interface_id, {}).get("interface_kind") or ""),
        }
        classification = str(connection.get("classification") or "")
        if "mechanical" in endpoint_kinds and classification != "mechanical":
            source_interface = interfaces.get(source_interface_id, {})
            target_interface = interfaces.get(target_interface_id, {})
            mechanical_interfaces = [
                interface for interface in (source_interface, target_interface)
                if interface.get("interface_kind") == "mechanical"
            ]
            authoritative = bool(mechanical_interfaces) and all(
                _interface_evidence_is_authoritative(interface)
                for interface in mechanical_interfaces
            )
            subject_id = target if target_interface.get("interface_kind") == "mechanical" else source
            issues.append(_issue(
                (
                    "MECHANICAL.ELECTRICAL_MISMATCH"
                    if authoritative
                    else "MECHANICAL.INTERFACE_CLASSIFICATION_UNCERTAIN"
                ),
                "structural_blocker" if authoritative else "verification",
                "graph_topology",
                "component", subject_id,
                (
                    f"Connection {connection_id} uses an electrical classification on a mechanical interface."
                    if authoritative
                    else f"Connection {connection_id} was mapped to a low-confidence mechanical interface; confirm the component's electrical terminal and mechanical output separately."
                ),
                required_fields=["mechanical_connection_classification"],
                evidence=[{
                    "classification": classification,
                    "interface_kinds": sorted(endpoint_kinds),
                    "authoritative_endpoint_evidence": authoritative,
                }],
                repairability="deterministic" if authoritative else "needs_lookup",
                affected_ids=[source, target], connection_ids=[connection_id],
                interface_ids=[value for value in (source_interface_id, target_interface_id) if value],
            ))
    for component in _components(architecture):
        component_id = str(component.get("id"))
        caps = _caps(component)
        if not _live_required(component) or "provides_power" in caps:
            continue
        if component.get("mechanical_only") or _self_powered_or_external(component):
            continue
        # Passive interconnects, probes, bias/termination parts, and support
        # hardware are allowed to remain outside the operating graph.  Required
        # electrical passives are checked separately by the BOM/graph coverage
        # invariant, which has the context to distinguish a required capacitor
        # from an optional cable or mechanical holder.
        if caps & {"passive", "assembly_support", "bench_tool"} or _is_charging_only(component):
            continue
        if not any(_is_electrical(edge) for edge in _incident(architecture, component_id)):
            issues.append(_issue(
                "GRAPH.ISOLATED_LIVE_COMPONENT", "structural_blocker", "graph_topology",
                "component", component_id,
                f"Required live component {component.get('label') or component_id} is electrically isolated.",
                required_fields=["connections"],
                evidence=[{"capabilities": component.get("capabilities") or []}],
                repairability="constrained_llm",
                affected_ids=[component_id],
            ))
    return issues


def _power_applicable(architecture: Mapping[str, Any]) -> bool:
    return any(
        _live_required(component)
        and not _self_powered_or_external(component)
        and not _is_charging_only(component)
        and _caps(component) & {"provides_power", "requires_positive_supply", "requires_return"}
        for component in _components(architecture)
    )


def _power_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "sources": [component.get("id") for component in _components(architecture) if _graph_energy_source(architecture, component)],
        "consumers": [component.get("id") for component in _components(architecture) if "requires_positive_supply" in _caps(component)],
        "positive_edges": [connection.get("id") for connection in _connections(architecture) if _is_positive(connection)],
        "return_edges": [connection.get("id") for connection in _connections(architecture) if _is_return(connection)],
    }


def _motor_transfer_edge(
    architecture: Mapping[str, Any],
    connection: Mapping[str, Any],
    source_component_id: str,
) -> bool:
    """Return whether an edge carries a floating/reversible load output.

    The LLM may insert a safety brake/contact block between an H-bridge and the
    motor.  Such a path is still a valid driver output path even though the
    driver's immediate peer is not the actuator.
    """
    if _endpoint(connection, True) != source_component_id:
        return False
    components = _component_map(architecture)
    source = components.get(source_component_id, {})
    source_interface_id = str(
        connection.get("source_interface_id")
        or connection.get("from_interface_id")
        or ""
    )
    source_interface = next((
        interface for interface in source.get("typed_interfaces") or []
        if str(interface.get("id") or "") == source_interface_id
    ), {})
    role = token(source_interface.get("interface_role"))
    source_pin = str(connection.get("source_pin") or connection.get("from_pin") or "")
    target_pin = str(connection.get("target_pin") or connection.get("to_pin") or "")
    pin_text = re.sub(r"[_ -]+", "", f"{source_pin} {target_pin}".lower())
    edge_text = " ".join(str(connection.get(key) or "") for key in (
        "label", "interface", "description", "reason", "wire",
    ))
    if role in {"load output", "load_output", "motor output", "motor_output", "actuator output"}:
        return True
    paired_pins = bool(
        re.search(r"m\d+[ab].*m\d+[ab]", pin_text)
        or re.search(r"outa.*outb|out1.*out2|ao1.*ao2|bo1.*bo2", pin_text)
        or re.search(r"m\+.*m-", pin_text)
    )
    semantic = bool(re.search(
        r"\b(?:h[ -]?bridge|motor output|paired motor|motor conductors?|"
        r"motor phase|phase output|three[ -]?phase|3[ -]?phase|esc output|"
        r"dynamic brake|brake output|traction output|reversible drive)\b",
        edge_text,
        flags=re.IGNORECASE,
    ))
    supply_only = bool(re.search(
        r"\b(?:driver supply|battery supply|positive supply|ground return|logic supply)\b",
        edge_text,
        flags=re.IGNORECASE,
    ))
    return (paired_pins or semantic) and not supply_only


def _driver_output_load_ids(architecture: Mapping[str, Any], driver_id: str) -> Set[str]:
    """Trace a driver output through bounded safety/pass-through blocks."""
    components = _component_map(architecture)
    result: Set[str] = set()
    queue: List[Tuple[str, int]] = []
    visited: Set[str] = {driver_id}
    for edge in _incident(architecture, driver_id):
        if not _motor_transfer_edge(architecture, edge, driver_id):
            continue
        peer_id = _peer(edge, driver_id)
        if peer_id:
            queue.append((peer_id, 1))

    while queue:
        component_id, depth = queue.pop(0)
        if component_id in visited or depth > 4:
            continue
        visited.add(component_id)
        component = components.get(component_id, {})
        caps = _caps(component)
        if component_requires_driver_path(component):
            result.add(component_id)
            continue
        pass_through = bool(
            caps & {"safety_control", "power_switching", "connector"}
            or is_safety_control_component(component)
            or re.search(
                r"\b(?:brake assembly|safety assembly|interlock|contactor|"
                r"motor switch|traction switch|power switching)\b",
                component_text(component),
                flags=re.IGNORECASE,
            )
        )
        if not pass_through:
            continue
        for edge in _incident(architecture, component_id):
            if not _motor_transfer_edge(architecture, edge, component_id):
                continue
            peer_id = _peer(edge, component_id)
            if peer_id and peer_id not in visited:
                queue.append((peer_id, depth + 1))
    return result


def _load_is_supplied_by_driver_outputs(architecture: Mapping[str, Any], component: Mapping[str, Any]) -> bool:
    """Return whether a load receives operating energy through driver outputs.

    Brushless motors use three phase conductors and H-bridge-driven brushed
    motors use a floating two-terminal output.  Neither should be required to
    expose a separate source-positive/system-ground pair.  The driver rules
    independently verify that a real driver, control path, and load path exist.
    """
    component_id = str(component.get("id") or "")
    if any(
        component_id in _driver_output_load_ids(architecture, str(driver.get("id") or ""))
        for driver in _components(architecture)
        if _is_physical_load_driver(driver)
    ):
        return True
    if not component_requires_driver_path(component):
        return False
    component_map = _component_map(architecture)
    for edge in _incident(architecture, component_id):
        peer = component_map.get(_peer(edge, component_id), {})
        edge_blob = " ".join(str(value or "") for value in (
            edge.get("label"), edge.get("interface"), edge.get("description"),
            edge.get("source_pin"), edge.get("target_pin"),
            edge.get("from_pin"), edge.get("to_pin"), edge.get("member_wires"),
        ))
        output_evidence = bool(re.search(
            r"\b(?:three[ -]?phase|3[ -]?phase|motor phase|phase output|phase [abc]|"
            r"m[1-8](?:\b|[_ -])|ao[12]|bo[12]|out[12ab]|left motor|right motor|"
            r"speaker output|btl|bridge output|esc output)\b",
            edge_blob,
            flags=re.IGNORECASE,
        ))
        if not output_evidence:
            peer_text = component_text(peer)
            load_text = component_text(component)
            output_evidence = bool(
                re.search(r"\b(?:esc|electronic speed controller|three[ -]?phase driver|4[ -]?in[ -]?1)\b", peer_text, flags=re.IGNORECASE)
                and re.search(r"\b(?:brushless|bldc|three[ -]?phase motor)\b", load_text, flags=re.IGNORECASE)
                and not re.search(r"\b(?:logic|command|telemetry|uart|dshot input|control input)\b", edge_blob, flags=re.IGNORECASE)
            )
        # A flight-control/AIO assembly may contain the ESC power stage while
        # retaining the canonical controller role.  That should not make the
        # controller itself a generic load driver, but its explicit phase
        # conductors still supply the motor and exempt that motor from a
        # fictitious separate positive/system-ground pair.
        integrated_phase_driver = bool(
            output_evidence
            and re.search(
                r"\b(?:4[ -]?in[ -]?1\s+esc|integrated\s+esc|aio\b.*\besc|"
                r"flight\s+controller\b.*\besc|esc\b.*\bflight\s+controller)\b",
                component_text(peer),
                flags=re.IGNORECASE,
            )
        )
        driver_evidence = bool(
            _is_physical_load_driver(peer) or integrated_phase_driver
        )
        if driver_evidence and output_evidence:
            return True
    return False


def _low_side_switch_positive_via_load(
    architecture: Mapping[str, Any],
    component: Mapping[str, Any],
    positive_sources_by_node: Mapping[str, Set[str]],
) -> bool:
    """Recognize a low-side switch energized through its documented load.

    A MOSFET contactor/relay driver does not receive a separate positive rail:
    current arrives from the source through the coil at DRAIN and returns at
    SOURCE. Requiring a direct positive wire to the MOSFET creates a false
    blocker and can encourage an unsafe drain-to-positive short.
    """
    component_id = str(component.get("id") or "")
    blob = component_text(component)
    if not re.search(r"\b(?:mosfet|low[- ]?side|transistor|open[- ]?drain)\b", blob, flags=re.IGNORECASE):
        return False
    component_map = _component_map(architecture)
    for edge in _incident(architecture, component_id):
        from_id = str(edge.get("from") or edge.get("source") or "")
        component_pin = str(
            edge.get("from_pin") if from_id == component_id else edge.get("to_pin")
            or edge.get("source_pin") if from_id == component_id else edge.get("target_pin")
            or ""
        )
        # The compact expression above is intentionally followed by explicit
        # fallbacks because architecture variants use both endpoint schemas.
        if from_id == component_id:
            component_pin = str(edge.get("from_pin") or edge.get("source_pin") or "")
        else:
            component_pin = str(edge.get("to_pin") or edge.get("target_pin") or "")
        if token(component_pin) not in {"drain", "collector", "sw", "switch", "out"} and not re.search(
            r"\b(?:coil[- _]?neg|load[- _]?neg|switched return)\b",
            " ".join(str(edge.get(key) or "") for key in ("label", "interface", "description")),
            flags=re.IGNORECASE,
        ):
            continue
        peer_id = _peer(edge, component_id)
        peer = component_map.get(peer_id, {})
        if not re.search(r"\b(?:coil|contactor|relay|solenoid|inductive load)\b", component_text(peer), flags=re.IGNORECASE):
            continue
        if positive_sources_by_node.get(peer_id):
            return True
    return False


def validate_power_paths(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    live_components = [component for component in _components(architecture) if _live_required(component)]
    sources = [component for component in live_components if _graph_energy_source(architecture, component)]
    consumers = [
        component for component in live_components
        if not _self_powered_or_external(component)
        and not _is_charging_only(component)
        and not (_caps(component) & {"passive", "dry_contact"})
        and not _is_internal_subcomponent(architecture, component)
        and (
            "requires_positive_supply" in _caps(component) or "requires_return" in _caps(component)
        )
    ]
    source_ids = {str(component.get("id")) for component in sources}
    if consumers and not source_ids:
        consumer_ids = [str(component.get("id")) for component in consumers]
        root_issue = _issue(
            "POWER.NO_SOURCE", "structural_blocker", "power_path", "architecture", "architecture",
            "The live electrical graph has power-consuming components but no real operating energy source.",
            required_fields=["power_source", "positive_supply_tree", "return_reference_tree"],
            evidence=[{
                "consumer_ids": consumer_ids,
                "suppressed_derivative_rule_ids": ["POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"],
                "suppressed_derivative_count": 2 * len(consumer_ids),
                "reason": "Per-load supply findings are downstream symptoms until an operating source exists.",
            }],
            repairability="constrained_llm",
            affected_ids=consumer_ids,
            suggested_resolution=(
                "Restore or select one real operating energy source, bind its positive and return terminals, "
                "then re-run the power-tree compiler before evaluating individual loads."
            ),
        )
        root_issue.update({
            "root_cause_id": "power_operating_source_missing",
            "root_cause_family": "power_tree",
            "related_issue_count": 1 + 2 * len(consumer_ids),
            "suppressed_derivative_count": 2 * len(consumer_ids),
            "is_root_cause_representative": True,
        })
        issues.append(root_issue)
        # Do not multiply one missing source into two structural blockers for
        # every downstream load.  The source repair transaction is atomic;
        # individual positive/return validation becomes meaningful only after
        # that transaction succeeds and the graph is revalidated.
        return issues
    positive_sources_by_node = _source_reachability(
        _adjacency(architecture, _is_positive), source_ids
    )
    return_sources_by_node = _source_reachability(
        _adjacency(architecture, _is_return), source_ids
    )
    for component in consumers:
        component_id = str(component.get("id"))
        requirements = component.get("power_requirements") or {}
        driver_supplied_load = _load_is_supplied_by_driver_outputs(architecture, component)
        low_side_positive_path = _low_side_switch_positive_via_load(
            architecture, component, positive_sources_by_node
        )
        positive_sources = positive_sources_by_node.get(component_id, set())
        return_sources = return_sources_by_node.get(component_id, set())
        # Driver-output loads receive energy through a phase pair, an H-bridge,
        # or a BTL output. They do not have a separate source-positive and
        # system-ground pair, so the ordinary power-tree invariant is inapplicable.
        if (
            requirements.get("requires_positive_supply")
            and not driver_supplied_load
            and not low_side_positive_path
            and not positive_sources
        ):
            issues.append(_issue(
                "POWER.MISSING_POSITIVE", "structural_blocker", "power_path",
                "component", component_id,
                f"{component.get('label') or component_id} has no positive-supply path from a real source.",
                required_fields=["positive_supply_connection"],
                evidence=[{"available_source_ids": sorted(source_ids)}],
                repairability="constrained_llm",
                affected_ids=[component_id, *sorted(source_ids)],
            ))
        if requirements.get("requires_return") and not driver_supplied_load and not return_sources:
            issues.append(_issue(
                "POWER.MISSING_RETURN", "structural_blocker", "power_path",
                "component", component_id,
                f"{component.get('label') or component_id} has no ground/return path to a real source reference.",
                required_fields=["return_connection"],
                evidence=[{"available_source_ids": sorted(source_ids)}],
                repairability="constrained_llm",
                affected_ids=[component_id, *sorted(source_ids)],
            ))
        if (
            not driver_supplied_load
            and not low_side_positive_path
            and requirements.get("requires_positive_supply")
            and requirements.get("requires_return")
            and positive_sources
            and return_sources
            and not (positive_sources & return_sources)
        ):
            issues.append(_issue(
                "POWER.SOURCE_REFERENCE_MISMATCH", "structural_blocker", "power_path",
                "component", component_id,
                f"{component.get('label') or component_id} receives positive power and return from different source domains.",
                required_fields=["matching_positive_and_return_source"],
                evidence=[{
                    "positive_source_ids": sorted(positive_sources),
                    "return_source_ids": sorted(return_sources),
                }],
                repairability="constrained_llm",
                affected_ids=[component_id, *sorted(positive_sources | return_sources)],
            ))
    return issues


def validate_source_semantics(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    consumers = [component for component in _components(architecture) if _live_required(component) and "consumes_power" in _caps(component)]
    for component in _components(architecture):
        text = component_text(component)
        identity_text = component_identity_text(component)
        component_id = str(component.get("id"))
        original_type = token(component.get("type") or component.get("category"))
        holder_only = (component.get("fixture_metadata") or {}).get("holder_only") is True
        if holder_only or (
            re.search(r"\b(?:battery|cell) holder\b", identity_text) and "power source" in original_type
        ):
            issues.append(_issue(
                "SOURCE.HOLDER_WITHOUT_BATTERY",
                "structural_blocker" if consumers and not any(_is_energy_source(item) for item in _components(architecture)) else "verification",
                "source_semantics", "component", component_id,
                f"{component.get('label') or component_id} is a holder, not an energy source; include an actual battery if it powers the design.",
                required_fields=["energy_source"],
                evidence=[{"original_type": component.get("type"), "capabilities": component.get("capabilities")}],
                repairability="constrained_llm",
                affected_ids=[component_id],
            ))
        if "battery_charger" in _caps(component):
            invalid_edges = []
            for edge in _incident(architecture, component_id):
                peer = _peer(edge, component_id)
                peer_text = component_text(_component_map(architecture).get(peer, {}))
                if _is_positive(edge) and _endpoint(edge, True) == component_id and not re.search(r"\b(?:battery|cell|storage)\b", peer_text):
                    invalid_edges.append(str(edge.get("id")))
            if invalid_edges:
                issues.append(_issue(
                    "POWER.CHARGER_IN_OPERATING_PATH", "structural_blocker", "source_semantics",
                    "component", component_id,
                    f"{component.get('label') or component_id} is a charger incorrectly used as the live operating source for a non-battery load.",
                    required_fields=["operating_power_source", "charging_path"],
                    evidence=[{"connection_ids": invalid_edges}],
                    repairability="constrained_llm",
                    affected_ids=[component_id],
                    connection_ids=invalid_edges,
                ))
    return issues


def _bom_applicable(architecture: Mapping[str, Any]) -> bool:
    return bool(architecture.get("materials"))


def _bom_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "material_ids": [
            material.get("id") for material in architecture.get("materials") or []
            if isinstance(material, Mapping)
        ]
    }


def validate_bom_choices(architecture: Mapping[str, Any]) -> IssueList:
    """Keep unresolved part choices as verification unless topology is impossible."""
    issues: IssueList = []
    for material in architecture.get("materials") or []:
        if not isinstance(material, Mapping) or material.get("required") is False:
            continue
        alternatives = material.get("alternatives") or []
        if isinstance(alternatives, str):
            alternatives = [alternatives]
        alternatives = [value for value in alternatives if str(value or "").strip()]
        status = token(material.get("selected_status"))
        exact_part = str(material.get("exact_part") or "").strip()
        choice_text = bool(re.search(r"\b(?:or|either|choose)\b|\s/\s", exact_part, flags=re.IGNORECASE))
        unresolved = bool(alternatives) and (
            status in {"", "uncertain", "unresolved", "alternative", "needs selection"}
            or not exact_part
            or choice_text
        )
        if not unresolved:
            continue
        topology_incompatible = bool(
            material.get("alternatives_require_different_topologies") is True
            or material.get("mutually_exclusive_topology") is True
            or token(material.get("topology_compatibility")) in {"incompatible", "mutually exclusive"}
        )
        safe_generic_graph = bool(
            material.get("safe_generic_graph") is True
            or material.get("generic_topology_valid") is True
        )
        severity = "structural_blocker" if topology_incompatible and not safe_generic_graph else "verification"
        material_id = str(material.get("id") or material.get("name") or "material")
        issues.append(_issue(
            "BOM.UNRESOLVED_CHOICE", severity, "bom_selection", "material", material_id,
            (
                f"Resolve the required BOM choice for {material.get('name') or material_id}; "
                + ("the alternatives require incompatible electrical topologies." if severity == "structural_blocker" else "the generic graph remains valid pending exact-part selection.")
            ),
            required_fields=["exact_part"],
            evidence=[{"alternatives": alternatives, "topology_incompatible": topology_incompatible, "safe_generic_graph": safe_generic_graph}],
            repairability="needs_lookup",
            affected_ids=[material_id],
        ))
    return issues


_MULTIDOMAIN_RELATION_ALIASES = {
    "thermal": "thermal_interface",
    "thermal_path": "thermal_interface",
    "heat_path": "thermal_interface",
    "mechanical": "mechanical_mount",
    "mount": "mechanical_mount",
    "air_flow": "airflow",
    "spatial": "spatial_constraint",
}


def _multidomain_relation_type(connection: Mapping[str, Any]) -> str:
    raw = (
        connection.get("relationship_type")
        or connection.get("classification")
        or connection.get("connection_kind")
        or connection.get("kind")
        or ""
    )
    value = re.sub(r"[^a-z0-9]+", "_", str(raw).strip().lower()).strip("_")
    return _MULTIDOMAIN_RELATION_ALIASES.get(value, value)


def _canonical_role_value(component: Mapping[str, Any]) -> str:
    role = normalize_component_role(component)
    return str(getattr(role, "value", role or ""))


def _multidomain_applicable(architecture: Mapping[str, Any]) -> bool:
    return any(
        _canonical_role_value(component) in {"thermal_support", "mechanical_support"}
        for component in _components(architecture)
    )


def _multidomain_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        str(component.get("id") or ""): {
            "canonical_role": _canonical_role_value(component),
            "relationship_types": sorted({
                _multidomain_relation_type(connection)
                for connection in _incident(architecture, str(component.get("id") or ""))
            }),
        }
        for component in _components(architecture)
        if _canonical_role_value(component) in {"thermal_support", "mechanical_support"}
    }


def validate_multidomain_connectivity(architecture: Mapping[str, Any]) -> IssueList:
    """Prove physical support using typed non-electrical relationships.

    Electrical isolation checks cannot establish that a heatsink touches its
    heat source or that a bracket is retained.  These role-aware invariants
    keep passive thermal/mechanical nodes out of false-isolation findings while
    rejecting loose support items that exist only in the BOM.
    """
    issues: IssueList = []
    for component in _components(architecture):
        if not _live_required(component):
            continue
        component_id = str(component.get("id") or "component")
        role = _canonical_role_value(component)
        if role not in {"thermal_support", "mechanical_support"}:
            continue
        incident = _incident(architecture, component_id)
        relation_types = {_multidomain_relation_type(connection) for connection in incident}
        capabilities = _caps(component)
        identity = component_identity_text(component).lower()

        if role == "thermal_support":
            if not relation_types.intersection({"thermal_interface", "airflow"}):
                issues.append(_issue(
                    "THERMAL.INTERFACE_MISSING", "structural_blocker", "multidomain_connectivity",
                    "component", component_id,
                    f"Thermal-support component {component_id} has no typed thermal_interface or airflow path to the equipment it cools.",
                    required_fields=["relationship_type=thermal_interface|airflow"],
                    evidence=[{"relationship_types": sorted(relation_types)}],
                    repairability="topology_regeneration", affected_ids=[component_id],
                ))
            retained_assembly = bool(
                capabilities.intersection({"heatsink", "cooling_fan", "thermal_management"})
                or re.search(r"\b(?:heatsink|heat sink|cooler|cooling assembly|fan)\b", identity)
            )
            if retained_assembly and "mechanical_mount" not in relation_types:
                issues.append(_issue(
                    "MECHANICAL.MOUNT_MISSING", "structural_blocker", "multidomain_connectivity",
                    "component", component_id,
                    f"Retained thermal assembly {component_id} has no typed mechanical_mount relationship.",
                    required_fields=["relationship_type=mechanical_mount"],
                    evidence=[{"relationship_types": sorted(relation_types)}],
                    repairability="topology_regeneration", affected_ids=[component_id],
                ))

            active_fan = bool(
                "cooling_fan" in capabilities
                or re.search(r"\b(?:active fan|cooling fan|blower)\b", identity)
            )
            if active_fan:
                has_positive = any(_is_positive(connection) for connection in incident)
                has_return = any(_is_return(connection) for connection in incident)
                if not has_positive or not has_return:
                    issues.append(_issue(
                        "THERMAL.FAN_POWER_PATH_MISSING", "structural_blocker", "multidomain_connectivity",
                        "component", component_id,
                        f"Active cooling component {component_id} requires both positive power and return paths.",
                        required_fields=["positive_power", "return_path"],
                        evidence=[{"positive_path": has_positive, "return_path": has_return}],
                        repairability="constrained_llm", affected_ids=[component_id],
                    ))
                typed_interfaces = [
                    interface for interface in component.get("typed_interfaces") or []
                    if isinstance(interface, Mapping)
                ]
                for semantic, label in (("pwm", "PWM control"), ("tach", "tachometer feedback")):
                    interface_ids = {
                        str(interface.get("id") or "") for interface in typed_interfaces
                        if semantic in " ".join(str(interface.get(key) or "").lower() for key in (
                            "id", "name", "pin", "role", "function", "signal_role",
                        ))
                    }
                    if not interface_ids:
                        continue
                    connected = any(
                        str(connection.get("source_interface_id") or "") in interface_ids
                        or str(connection.get("target_interface_id") or "") in interface_ids
                        for connection in incident
                    )
                    if not connected:
                        issues.append(_issue(
                            "THERMAL.FAN_SERVICE_MISSING", "structural_blocker", "multidomain_connectivity",
                            "component", component_id,
                            f"Active cooling component {component_id} declares {label} but has no connected service path.",
                            required_fields=sorted(interface_ids),
                            evidence=[{"semantic": semantic, "interface_ids": sorted(interface_ids)}],
                            repairability="constrained_llm", affected_ids=[component_id],
                            interface_ids=sorted(interface_ids),
                        ))

        if role == "mechanical_support" and not relation_types.intersection({
            "mechanical_mount", "containment", "spatial_constraint",
        }):
            issues.append(_issue(
                "MECHANICAL.SUPPORT_ISOLATED", "structural_blocker", "multidomain_connectivity",
                "component", component_id,
                f"Mechanical-support component {component_id} has no mount, containment, or spatial relationship.",
                required_fields=["mechanical_mount|containment|spatial_constraint"],
                evidence=[{"relationship_types": sorted(relation_types)}],
                repairability="topology_regeneration", affected_ids=[component_id],
            ))
    return issues


def _safety_chain_applicable(architecture: Mapping[str, Any]) -> bool:
    return any(
        isinstance(item, Mapping) and item.get("hardware_independent") is True
        for item in architecture.get("safety_functions") or []
    )


def _safety_chain_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "safety_function_ids": [
            item.get("id") for item in architecture.get("safety_functions") or []
            if isinstance(item, Mapping) and item.get("hardware_independent") is True
        ],
        "safety_connection_ids": [
            item.get("id") for item in _connections(architecture)
            if _multidomain_relation_type(item) == "safety_dependency"
            or str(item.get("classification") or "").lower() == "safety"
        ],
    }


def validate_safety_chains(architecture: Mapping[str, Any]) -> IssueList:
    """Validate hardware-independent detector -> logic -> actuation chains."""
    issues: IssueList = []
    components = _component_map(architecture)
    connections = _connections(architecture)

    def safety_chain_edge(edge: Mapping[str, Any]) -> bool:
        """Keep the safety relation distinct from its electrical transport.

        A GPIO-carried shutdown is electrically a control conductor, while its
        cross-domain relationship remains a safety dependency.  Both facts are
        authoritative and the chain validator must consume the relationship
        instead of requiring an electrically misleading ``safety`` class.
        """
        return bool(
            edge.get("safety_chain_relation") is True
            or _multidomain_relation_type(edge) == "safety_dependency"
            or str(edge.get("classification") or "").lower() == "safety"
        )

    for safety_function in architecture.get("safety_functions") or []:
        if not isinstance(safety_function, Mapping) or safety_function.get("hardware_independent") is not True:
            continue
        function_id = str(safety_function.get("id") or "safety_function")
        detector_ids = {
            str(value) for value in safety_function.get("detection_component_ids") or [] if str(value or "")
        }
        logic_ids = {
            str(value) for value in safety_function.get("logic_component_ids") or [] if str(value or "")
        }
        actuation_ids = {
            str(value) for value in safety_function.get("actuation_component_ids") or [] if str(value or "")
        }
        missing_ids = sorted((detector_ids | logic_ids | actuation_ids) - set(components))
        if missing_ids or not detector_ids or not logic_ids or not actuation_ids:
            issues.append(_issue(
                "SAFETY.CHAIN_ENDPOINT_MISSING", "structural_blocker", "safety_chain",
                "safety_function", function_id,
                f"Hardware-independent safety function {function_id} does not reference complete live detector, logic, and actuation components.",
                required_fields=["detection_component_ids", "logic_component_ids", "actuation_component_ids"],
                evidence=[{"missing_component_ids": missing_ids}],
                repairability="topology_regeneration", affected_ids=[function_id, *missing_ids],
            ))
            continue

        detector_to_logic = [
            edge for edge in connections
            if _endpoint(edge, True) in detector_ids and _endpoint(edge, False) in logic_ids
            and safety_chain_edge(edge)
        ]
        logic_to_actuation = [
            edge for edge in connections
            if _endpoint(edge, True) in logic_ids and _endpoint(edge, False) in actuation_ids
            and safety_chain_edge(edge)
        ]
        if not detector_to_logic or not logic_to_actuation:
            issues.append(_issue(
                "SAFETY.CHAIN_PATH_MISSING", "structural_blocker", "safety_chain",
                "safety_function", function_id,
                f"Safety function {function_id} lacks a live detector-to-hardware-logic-to-actuation path.",
                required_fields=["detector->hardware_logic", "hardware_logic->actuation"],
                evidence=[{
                    "detector_to_logic_connection_ids": [edge.get("id") for edge in detector_to_logic],
                    "logic_to_actuation_connection_ids": [edge.get("id") for edge in logic_to_actuation],
                }],
                repairability="topology_regeneration", affected_ids=[function_id],
            ))

        bypass_edges = []
        for edge in connections:
            if _endpoint(edge, False) not in actuation_ids or _endpoint(edge, True) in logic_ids:
                continue
            if not safety_chain_edge(edge):
                continue
            endpoint_text = re.sub(r"[^a-z0-9]+", " ", " ".join(str(edge.get(key) or "").lower() for key in (
                "target_interface_id", "target_pin", "to_pin", "label", "interface",
            )))
            if re.search(r"\b(?:enable|shutdown|disable|safe[_ -]?off|gate)\b", endpoint_text):
                bypass_edges.append(edge)
        if bypass_edges:
            issues.append(_issue(
                "SAFETY.SOFTWARE_BYPASS", "structural_blocker", "safety_chain",
                "safety_function", function_id,
                f"Safety function {function_id} has a path that can drive its actuation enable without passing through the independent hardware logic.",
                evidence=[{"bypass_connection_ids": [edge.get("id") for edge in bypass_edges]}],
                repairability="topology_regeneration", affected_ids=[function_id],
                connection_ids=[str(edge.get("id") or "") for edge in bypass_edges],
            ))

        polarity_ok = True
        for logic_id in logic_ids:
            logic = components.get(logic_id) or {}
            if logic.get("software_bypass_possible") is not False:
                polarity_ok = False
            if str(logic.get("default_state") or "").lower() not in {"disabled", "low", "off", "safe"}:
                polarity_ok = False
            if str(logic.get("wire_break_state") or "").lower() not in {"disabled", "low", "off", "safe"}:
                polarity_ok = False
            outputs = [
                interface for interface in logic.get("typed_interfaces") or []
                if isinstance(interface, Mapping)
                and str(interface.get("direction") or "").lower() == "output"
                and "enable" in " ".join(str(interface.get(key) or "").lower() for key in ("id", "pin", "role", "interface_role"))
            ]
            if not outputs or any(
                str(interface.get("default_state") or interface.get("inactive_state") or "").lower()
                not in {"disabled", "low", "off", "safe"}
                for interface in outputs
            ):
                polarity_ok = False
        if not polarity_ok:
            issues.append(_issue(
                "SAFETY.FAIL_SAFE_POLARITY_UNDEFINED", "structural_blocker", "safety_chain",
                "safety_function", function_id,
                f"Safety function {function_id} does not prove fail-low defaults, wire-break behavior, and non-bypassable hardware logic.",
                required_fields=["default_state=disabled", "wire_break_state=disabled", "software_bypass_possible=false"],
                repairability="constrained_llm", affected_ids=[function_id, *sorted(logic_ids)],
            ))

        safe_state = str(safety_function.get("safe_state") or "").lower()
        detector_manual_reset = any(
            (components.get(identifier) or {}).get("manual_reset_required") is True
            for identifier in detector_ids
        )
        if not detector_manual_reset and not re.search(r"\b(?:manual|deliberate|explicit)\b.{0,30}\b(?:reset|re-?arm|restart)\b", safe_state):
            issues.append(_issue(
                "SAFETY.MANUAL_REARM_MISSING", "structural_blocker", "safety_chain",
                "safety_function", function_id,
                f"Safety function {function_id} does not define a deliberate re-arm policy after emergency stop or latched fault.",
                required_fields=["manual_reset_required|explicit_rearm_policy"],
                repairability="requires_user_decision", affected_ids=[function_id],
            ))
    return issues


def _graph_coverage_applicable(architecture: Mapping[str, Any]) -> bool:
    return bool(architecture.get("materials"))


def _graph_coverage_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "material_ids": [
            material.get("id") for material in architecture.get("materials") or []
            if isinstance(material, Mapping)
        ],
        "component_part_ids": [
            component.get("part_id") for component in _components(architecture)
            if component.get("part_id")
        ],
    }


def _required_electrical_material(material: Mapping[str, Any]) -> Tuple[bool, bool]:
    """Return (must_render, across_net) for graph-critical BOM passives."""
    if material.get("required") is False:
        return False, False
    if token(material.get("selected_status")) in {"optional", "alternative", "rejected", "external"}:
        return False, False
    category = token(material.get("category") or material.get("type"))
    if category in {"support", "tool", "external tool", "wiring", "mechanical structure"}:
        return False, False
    text = token(" ".join(str(material.get(key) or "") for key in (
        "name", "exact_part", "category", "why", "notes", "role",
    )))
    # Holders, sockets, clips, cases, and mounting accessories support a live
    # fuse/cell/passive but are not themselves conductive protection elements.
    if re.search(r"\b(?:fuse holder|battery holder|cell holder|socket|clip|case|mount|bracket|retainer)\b", text):
        return False, False
    # Temporary first-power/bench protection belongs in the workflow and BOM,
    # not in the normal operating graph. A permanent inline fuse or breaker is
    # still graph-critical and is handled below.
    temporary_test_protection = bool(
        re.search(r"\b(?:temporary|first[ -]?power|first power[ -]?up|bench test|test lead|smoke stopper)\b", text)
        and re.search(r"\b(?:remove before|do not fly|not (?:in|part of) the operating path|tool only|test item only|temporary test)\b", text)
    )
    if temporary_test_protection:
        return False, False
    across_net = bool(re.search(
        r"\b(?:bulk|decoupling|bypass|input|filter|snubber|adc filter|analog filter)\s+capacitor\b|"
        r"\b(?:bulk capacitance|low[ -]?esr(?: electrolytic)?(?: capacitor)?|esc input capacitor|"
        r"input bulk capacitor|transient suppression capacitor)\b|"
        r"\b(?:capacitor|tvs diode|flyback diode|freewheel diode|snubber|termination resistor|pull[ -]?(?:up|down) resistor)\b",
        text,
    ))
    inline = bool(re.search(
        r"\b(?:fuse|polyfuse|circuit breaker|current limiting resistor|shunt resistor|series diode|"
        r"series resistor|voltage divider|resistor divider|divider resistor|analog protection resistor|adc scaling resistor)\b",
        text,
    ))
    electrically_required = bool(re.search(
        r"\b(?:directly across|across .*?(?:vbat|supply|rail|ground)|required|must|protection|"
        r"voltage spike|transient|decoupl|filter|limits? current|termination|pull[ -]?up)\b",
        text,
    ))
    return bool((across_net or inline) and electrically_required), across_net


def validate_required_material_graph_coverage(architecture: Mapping[str, Any]) -> IssueList:
    """Require graph-critical protection/passive BOM items in the live graph."""
    issues: IssueList = []
    component_map = _component_map(architecture)
    components_by_material: Dict[str, List[Mapping[str, Any]]] = {}
    for component in _components(architecture):
        for field in ("part_id", "bom_part_id", "source_material_id", "_source_material_id"):
            material_id = str(component.get(field) or "")
            if material_id:
                components_by_material.setdefault(material_id, []).append(component)

    for material in architecture.get("materials") or []:
        if not isinstance(material, Mapping):
            continue
        must_render, across_net = _required_electrical_material(material)
        if not must_render:
            continue
        material_id = str(material.get("id") or material.get("name") or "material")
        represented = components_by_material.get(material_id) or []
        if not represented:
            issues.append(_issue(
                "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING",
                "structural_blocker",
                "graph_completeness",
                "material",
                material_id,
                f"Required electrical protection/passive {material.get('name') or material_id} is in the BOM/workflow but absent from the live graph.",
                required_fields=["component", "connections"],
                evidence=[{
                    "exact_part": material.get("exact_part"),
                    "why": material.get("why"),
                    "notes": material.get("notes"),
                }],
                repairability="deterministic",
                affected_ids=[material_id],
                suggested_resolution=(
                    "Add the part as a live component and connect both terminals to the intended nets."
                    if across_net else
                    "Add the part as a live inline component in the protected current path."
                ),
            ))
            continue

        for component in represented:
            component_id = str(component.get("id") or material_id)
            electrical_edges = [
                edge for edge in _incident(architecture, component_id)
                if _is_electrical(edge)
            ]
            across_declared = component.get("across_nets") or material.get("across_nets")
            across_complete = bool(
                isinstance(across_declared, (list, tuple))
                and len([value for value in across_declared if value not in (None, "")]) >= 2
            )
            required_edges = 2 if across_net else 1
            if len(electrical_edges) < required_edges and not across_complete:
                issues.append(_issue(
                    "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED",
                    "structural_blocker",
                    "graph_completeness",
                    "component",
                    component_id,
                    f"Required electrical protection/passive {component.get('label') or component_id} is not connected across/in the required operating nets.",
                    required_fields=["connections"],
                    evidence=[{
                        "material_id": material_id,
                        "connection_ids": [edge.get("id") for edge in electrical_edges],
                        "across_net": across_net,
                    }],
                    repairability="deterministic",
                    affected_ids=[component_id, material_id],
                    connection_ids=[str(edge.get("id")) for edge in electrical_edges],
                ))
    return issues


def _number(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _nested(mapping: Mapping[str, Any], *path: str) -> Any:
    value: Any = mapping
    for key in path:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value


def _first_number(component: Mapping[str, Any], paths: Sequence[Any]) -> Optional[float]:
    for path in paths:
        value = _nested(component, *path) if isinstance(path, tuple) else component.get(path)
        parsed = _number(value)
        if parsed is not None:
            return parsed
    return None


def _amp_values(text: Any) -> List[float]:
    values = []
    for match in re.finditer(r"(?<![a-z0-9])(\d+(?:\.\d+)?)\s*(ma|a)\b", str(text or ""), flags=re.IGNORECASE):
        value = float(match.group(1))
        values.append(value / 1000.0 if match.group(2).lower() == "ma" else value)
    return values


def _capacity(component: Mapping[str, Any], peak: bool = False) -> Optional[float]:
    paths = (
        ("peak_rating_a", "peak_current_a", "surge_current_a", ("normalized_specs", "power", "current", "peak_a"))
        if peak else
        ("continuous_rating_a", "rated_current_a", "current_capacity_a", "output_current_a", "fuse_rating_a", ("normalized_specs", "power", "current", "continuous_a"))
    )
    value = _first_number(component, paths)
    if value is not None:
        return value
    caps = _caps(component)
    if not caps & {"provides_power", "power_conversion", "overcurrent_protection", "driver"}:
        return None
    values = _amp_values(" ".join(str(component.get(key) or "") for key in ("label", "name", "voltage", "role", "notes")))
    return min(values) if values else None


def _load_demand(component: Mapping[str, Any], peak: bool = False) -> Optional[float]:
    requirements = component.get("current_requirements") or {}
    paths = (
        ("peak_current_a", "inrush_current_a", "stall_current_a", ("current_requirements", "peak_a"), ("current_requirements", "stall_a"))
        if peak else
        ("known_current_a", "load_current_a", "current_a", "continuous_current_a", ("current_requirements", "continuous_a"), ("current_requirements", "typical_a"))
    )
    value = _first_number(component, paths)
    if value is not None:
        quantity = _number(component.get("active_quantity") or component.get("quantity") or 1) or 1
        return value * max(quantity, 1)
    if _caps(component) & {"driver", "power_conversion", "overcurrent_protection", "provides_power"}:
        return None
    text = " ".join(str(component.get(key) or "") for key in ("label", "name", "role", "notes"))
    if not re.search(r"\b(?:load|draw|consume|current|stall|inrush|motor|heater|solenoid|pump)\b", text, flags=re.IGNORECASE):
        return None
    values = _amp_values(text)
    return max(values) if values else None


def _capacity_applicable(architecture: Mapping[str, Any]) -> bool:
    return any(_is_positive(connection) for connection in _connections(architecture))


def _capacity_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        str(component.get("id")): {
            "capacity_a": _capacity(component),
            "load_a": _load_demand(component),
            "peak_capacity_a": _capacity(component, peak=True),
            "peak_load_a": _load_demand(component, peak=True),
        }
        for component in _components(architecture)
    }


def _has_provisional_capacity_budget(architecture: Mapping[str, Any], source_id: str) -> bool:
    budget = architecture.get("power_budget") or {}
    if not isinstance(budget, Mapping):
        return False
    status = token(budget.get("status"))
    if status not in {"provisional sized", "estimated", "requirement sized"}:
        return False
    if str(budget.get("source_id") or "") not in {"", str(source_id)}:
        return False
    return bool(
        _number(budget.get("continuous_current_target_a")) is not None
        and _number(budget.get("peak_current_target_a")) is not None
        and (budget.get("options") or budget.get("basis"))
    )


def validate_power_capacity(architecture: Mapping[str, Any]) -> IssueList:
    """Compare summed parallel demand to the weakest relevant series rating."""
    issues: IssueList = []
    components = _component_map(architecture)
    graph = _adjacency(architecture, _is_positive)
    sources = [component for component in _components(architecture) if _live_required(component) and _is_energy_source(component)]
    seen_domains: Set[frozenset] = set()
    for source in sources:
        source_id = str(source.get("id"))
        reachable = _reachable(graph, [source_id])
        domain = frozenset(reachable)
        if domain in seen_domains:
            continue
        seen_domains.add(domain)
        capacity_rows = [
            (component_id, _capacity(components[component_id]))
            for component_id in reachable if component_id in components and _capacity(components[component_id]) is not None
        ]
        load_rows = [
            (component_id, _load_demand(components[component_id]))
            for component_id in reachable
            if component_id in components
            and _live_required(components[component_id])
            and "consumes_power" in _caps(components[component_id])
            and _load_demand(components[component_id]) is not None
        ]
        unknown_loads = [
            component_id for component_id in reachable
            if component_id in components
            and _live_required(components[component_id])
            and "consumes_power" in _caps(components[component_id])
            and not _caps(components[component_id]) & {"driver", "power_conversion"}
            and _load_demand(components[component_id]) is None
        ]
        if capacity_rows and load_rows:
            weakest_id, weakest = min(capacity_rows, key=lambda row: row[1])
            demand = sum(value for _, value in load_rows)
            if demand > weakest + 1e-9:
                weakest_caps = _caps(components.get(weakest_id, {}))
                rule_id = (
                    "POWER.SERIES_CAPACITY"
                    if weakest_caps & {"overcurrent_protection", "power_distribution"}
                    else "POWER.PARALLEL_LOAD_EXCEEDED"
                    if len(load_rows) > 1
                    else "POWER.SERIES_CAPACITY"
                )
                issues.append(_issue(
                    rule_id, "structural_blocker", "power_budget", "component", weakest_id,
                    f"Connected load demand ({demand:.3g} A) exceeds the weakest series path rating ({weakest:.3g} A at {weakest_id}).",
                    required_fields=["continuous_current_a", "continuous_rating_a"],
                    evidence=[{"loads": load_rows, "series_capacities": capacity_rows, "weakest_a": weakest}],
                    repairability="not_repairable",
                    affected_ids=[weakest_id, *(component_id for component_id, _ in load_rows)],
                ))
        if reachable and (not capacity_rows or unknown_loads):
            # A first-pass design may already contain a conservative,
            # requirement-derived sizing envelope and explicit alternatives.
            # In that case the auditor should present those options rather than
            # emitting a generic "confirm the battery" verification card. Hard
            # over-current violations still use the measured/declared ratings
            # above and are never suppressed by this provisional budget.
            if not _has_provisional_capacity_budget(architecture, source_id):
                issues.append(_issue(
                    "POWER.CAPACITY_UNKNOWN", "verification", "power_budget", "component", source_id,
                    f"Confirm the source/series ratings and connected load currents for the rail supplied by {source.get('label') or source_id}.",
                    required_fields=["continuous_rating_a", "load_current_a"],
                    evidence=[{"known_capacities": capacity_rows, "known_loads": load_rows, "unknown_load_ids": unknown_loads}],
                    repairability="needs_lookup",
                    affected_ids=[source_id, *unknown_loads],
                ))
        peak_capacities = [
            (component_id, _capacity(components[component_id], peak=True))
            for component_id in reachable if component_id in components and _capacity(components[component_id], peak=True) is not None
        ]
        peak_loads = [
            (component_id, _load_demand(components[component_id], peak=True))
            for component_id in reachable if component_id in components and _load_demand(components[component_id], peak=True) is not None
        ]
        if peak_capacities and peak_loads:
            weakest_peak_id, weakest_peak = min(peak_capacities, key=lambda row: row[1])
            peak_demand = sum(value for _, value in peak_loads)
            if peak_demand > weakest_peak + 1e-9:
                issues.append(_issue(
                    "POWER.PEAK_CAPACITY_EXCEEDED", "structural_blocker", "power_budget",
                    "component", weakest_peak_id,
                    f"Known combined startup/stall demand ({peak_demand:.3g} A) exceeds the weakest peak path rating ({weakest_peak:.3g} A).",
                    required_fields=["peak_current_a", "peak_rating_a"],
                    evidence=[{"loads": peak_loads, "series_capacities": peak_capacities}],
                    repairability="not_repairable",
                    affected_ids=[weakest_peak_id, *(component_id for component_id, _ in peak_loads)],
                ))
    return issues


def _voltage_numbers(value: Any) -> List[float]:
    text = str(value or "")
    values: List[float] = []
    for match in re.finditer(
        r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*v\b",
        text, flags=re.IGNORECASE,
    ):
        values.extend((float(match.group(1)), float(match.group(2))))
    values.extend(
        float(match.group(1))
        for match in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s*v\b", text, flags=re.IGNORECASE)
    )
    return list(dict.fromkeys(values))


def _value_voltage_range(value: Any) -> Optional[Tuple[float, float]]:
    if isinstance(value, str) and re.search(
        r"\b(?:rated|rating|withstand|working voltage|up to|maximum|max|standoff|stand[ -]?off|reverse voltage|repetitive peak|peak inverse|piv|blocking voltage|fuse application)\b",
        value,
        flags=re.IGNORECASE,
    ):
        rating_values = _voltage_numbers(value)
        if rating_values:
            return (0.0, max(rating_values))
    if isinstance(value, (int, float)):
        parsed = float(value)
        return (parsed, parsed)
    if isinstance(value, Mapping):
        nominal = _number(value.get("nominal_v") if value.get("nominal_v") is not None else value.get("voltage_v"))
        minimum = _number(value.get("min_v") if value.get("min_v") is not None else value.get("minimum_v"))
        maximum = _number(value.get("max_v") if value.get("max_v") is not None else value.get("maximum_v"))

        # When a domain supplies both nominal and min/max values, compatibility
        # must use the accepted range.  Treating nominal as an exact value turns
        # valid inputs such as a 4S battery feeding a 3-6S ESC into false
        # POWER.VOLTAGE_INCOMPATIBLE blockers.
        if minimum is not None or maximum is not None:
            lower = minimum if minimum is not None else nominal
            upper = maximum if maximum is not None else nominal
            if lower is None:
                lower = upper
            if upper is None:
                upper = lower
            return (min(lower, upper), max(lower, upper))
        if nominal is not None:
            return (nominal, nominal)
    values = _voltage_numbers(value)
    return (min(values), max(values)) if values else None


def _voltage_range(component: Mapping[str, Any], output: bool = False, logic: bool = False) -> Optional[Tuple[float, float]]:
    requirements = component.get("power_requirements") or {}
    if logic:
        exact = _first_number(component, ("logic_voltage_v", ("protocol_metadata", "logic_voltage_v")))
        if exact is not None:
            return (exact, exact)
        logic_values: List[float] = []
        for domain in component.get("voltage_domains") or []:
            if isinstance(domain, Mapping) and token(domain.get("kind")) == "logic":
                value = _number(domain.get("nominal_v"))
                if value is not None:
                    logic_values.append(value)
                else:
                    logic_values.extend(_voltage_numbers(domain))
        if logic_values:
            return (min(logic_values), max(logic_values))
        text = " ".join(str(component.get(key) or "") for key in ("logic_level", "voltage", "label", "notes"))
        values = _voltage_numbers(text)
        if "logic" in text.lower() and values:
            return (values[-1], values[-1])
        # A component's supply voltage is not evidence of its logic-I/O level.
        return None
    prefix = "output" if output else "input"
    exact = _first_number(component, (f"{prefix}_voltage_v", ("power_requirements", f"{prefix}_voltage_v")))
    minimum = _first_number(component, (f"{prefix}_voltage_min_v", ("power_requirements", f"{prefix}_voltage_min_v")))
    maximum = _first_number(component, (f"{prefix}_voltage_max_v", ("power_requirements", f"{prefix}_voltage_max_v")))
    # A declared min/max acceptance range is stronger evidence than a nominal
    # voltage.  Use it first so multi-cell domains are not collapsed to the
    # nominal or maximum point during compatibility checks.
    if minimum is not None or maximum is not None:
        lower = minimum if minimum is not None else exact
        upper = maximum if maximum is not None else exact
        if lower is None:
            lower = upper
        if upper is None:
            upper = lower
        return (min(lower, upper), max(lower, upper))
    if exact is not None:
        return (exact, exact)
    caps = _caps(component)
    component_voltage_text = str(component.get("voltage") or "")
    protection_rating = bool(
        "passive" in caps
        and (
            caps & {"overcurrent_protection", "reverse_polarity_protection"}
            or re.search(
                r"\b(?:tvs|transient suppress|surge suppress|protection diode|flyback diode|fuse|breaker)\b",
                component_text(component),
                flags=re.IGNORECASE,
            )
        )
    )
    if (
        "passive" in caps
        and (
            protection_rating
            or re.search(
                r"\b(?:rated|rating|withstand|working voltage|up to|maximum|max|standoff|stand[ -]?off|reverse voltage|repetitive peak|peak inverse|piv|blocking voltage|fuse application)\b",
                component_voltage_text,
                flags=re.IGNORECASE,
            )
        )
    ):
        rating_values = _voltage_numbers(component_voltage_text)
        if rating_values:
            return (0.0, max(rating_values))

    component_voltage_text = str(component.get("voltage") or "")
    if "power_conversion" in caps:
        input_range = re.search(
            r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*v\s*(?:input|in|vin)\b",
            component_voltage_text, flags=re.IGNORECASE,
        )
        output_value = re.search(
            r"(?<![\d.])(\d+(?:\.\d+)?)\s*v(?:\s+\d+(?:\.\d+)?\s*a)?\s*(?:output|out|vout)\b",
            component_voltage_text, flags=re.IGNORECASE,
        )
        if not output and input_range:
            low, high = float(input_range.group(1)), float(input_range.group(2))
            return (min(low, high), max(low, high))
        if output and output_value:
            value = float(output_value.group(1))
            return (value, value)

    values = []
    for domain in component.get("voltage_domains") or []:
        parsed = _value_voltage_range(domain)
        if parsed:
            values.extend(parsed)
    if not values:
        values = _voltage_numbers(component.get("voltage"))
    caps = _caps(component)
    if "power_conversion" in caps and not output:
        # A converter's advertised rail (for example "19 V regulator" or
        # "5 V buck") is normally its OUTPUT, not its accepted input range.
        # When the model omits explicit VIN min/max data, returning that one
        # output value as the input domain creates false battery -> converter
        # incompatibilities such as 25.6-29.2 V versus 19 V.  Unknown VIN
        # acceptance is a verification obligation, never proof of a blocker.
        has_explicit_output = any(
            value not in (None, "", [], {})
            for value in (
                component.get("output_voltage_v"),
                component.get("output_voltage_min_v"),
                component.get("output_voltage_max_v"),
                requirements.get("output_voltage_v") if isinstance(requirements, Mapping) else None,
                requirements.get("output_voltage_min_v") if isinstance(requirements, Mapping) else None,
                requirements.get("output_voltage_max_v") if isinstance(requirements, Mapping) else None,
            )
        )
        if has_explicit_output and not any(
            value not in (None, "", [], {})
            for value in (
                component.get("input_voltage_v"),
                component.get("input_voltage_min_v"),
                component.get("input_voltage_max_v"),
                requirements.get("input_voltage_v") if isinstance(requirements, Mapping) else None,
                requirements.get("input_voltage_min_v") if isinstance(requirements, Mapping) else None,
                requirements.get("input_voltage_max_v") if isinstance(requirements, Mapping) else None,
            )
        ):
            return None
    if not values:
        return None
    if "power_conversion" in caps and len(values) > 1:
        value = values[-1] if output else values[0]
        return (value, value)
    if logic and len(values) > 1:
        return (values[-1], values[-1])
    return (min(values), max(values))


def _interface_voltage_range(component: Mapping[str, Any], interface_id: str) -> Optional[Tuple[float, float]]:
    if not interface_id:
        return None
    interface = next((
        item for item in component.get("typed_interfaces") or []
        if str(item.get("id") or "") == str(interface_id)
    ), None)
    if not interface:
        return None

    name_text = token(" ".join(str(interface.get(key) or "") for key in ("name", "pin")))
    roles = set(interface.get("signal_roles") or [])
    if (
        interface.get("kind") == "ground"
        or "GROUND" in roles
        or re.search(r"\b(?:gnd|ground|return|vss|0v)\b", name_text)
    ):
        return (0.0, 0.0)

    # ``voltage_rating_domain`` is a component withstand ceiling, not an
    # operating rail requirement.  Use only the explicit operating domain for
    # compatibility.  The rating is checked independently below so a 50 V
    # capacitor is valid on 24 VAC while a 16 V capacitor is still rejected.
    parsed = _value_voltage_range(
        interface.get("operating_voltage_domain")
        if interface.get("operating_voltage_domain") not in (None, "")
        else interface.get("voltage_domain")
    )
    if (
        "passive" in _caps(component)
        and interface.get("voltage_rating_domain") not in (None, "")
        and interface.get("operating_voltage_domain") in (None, "")
    ):
        parsed = None
    if re.search(r"\b3v3\b|\b3\.3v\b", name_text):
        return (3.3, 3.3)
    if re.search(r"\b5v\b", name_text):
        return (5.0, 5.0)
    if re.search(r"\b12v\b", name_text):
        return (12.0, 12.0)
    # Board silkscreens often abbreviate a 3.3 V supply pin as "3V".  When
    # the component's declared operating domain is explicitly 3.3 V, prefer
    # that evidence over a literal 3.0 V interpretation of the pin label.
    if re.search(r"(?:^|\b)3v(?:$|\b)", name_text):
        component_range = _voltage_range(component, output=False)
        if component_range and component_range[0] <= 3.3 <= component_range[1]:
            return (3.3, 3.3)
    return parsed


def _passive_voltage_rating_range(
    component: Mapping[str, Any],
    interface_id: str = "",
) -> Optional[Tuple[float, float]]:
    """Return a passive component's withstand/rating range, never its rail."""
    if "passive" not in _caps(component):
        return None
    interface = _interface_record(component, interface_id) if interface_id else None
    candidates: List[Any] = []
    if isinstance(interface, Mapping):
        candidates.extend([
            interface.get("voltage_rating_domain"),
            interface.get("rated_voltage_domain"),
            interface.get("voltage_rating_v"),
            interface.get("rated_voltage_v"),
        ])
    candidates.extend([
        component.get("voltage_rating_domain"),
        component.get("rated_voltage_domain"),
        component.get("voltage_rating_v"),
        component.get("rated_voltage_v"),
        component.get("maximum_voltage_v"),
        component.get("max_voltage_rating_v"),
    ])
    for candidate in candidates:
        parsed = _value_voltage_range(candidate)
        if parsed:
            return parsed

    text = " ".join(str(component.get(key) or "") for key in (
        "voltage", "label", "name", "exact_part", "description", "role",
    ))
    # For passive parts, a lone voltage on a selected capacitor/TVS/resistor
    # description is conventionally a rating.  Explicit operating/nominal rail
    # language is excluded so a real domain declaration is not reinterpreted.
    values = _voltage_numbers(text)
    if values and (
        re.search(
            r"\b(?:rated|rating|withstand|working voltage|maximum|max|up to|standoff|stand[ -]?off|"
            r"reverse voltage|repetitive peak|peak inverse|piv|blocking voltage|capacitor|tvs|mov|varistor)\b",
            text,
            flags=re.IGNORECASE,
        )
        and not re.search(r"\b(?:operating|nominal rail|supply rail|input domain|output domain)\b", text, flags=re.IGNORECASE)
    ):
        return (0.0, max(values))
    return None


def _interface_record(component: Mapping[str, Any], interface_id: str) -> Optional[Mapping[str, Any]]:
    if not interface_id:
        return None
    return next((
        item for item in component.get("typed_interfaces") or []
        if str(item.get("id") or "") == str(interface_id)
    ), None)


def _interface_evidence_is_authoritative(interface: Optional[Mapping[str, Any]]) -> bool:
    """Return True only for endpoint facts strong enough to create a blocker.

    Free-form/string interfaces and deterministic placeholders are useful for
    routing, but they must not turn an ambiguous model response into a hard
    electrical contradiction.  Explicit typed or fixture/datasheet interfaces
    with high confidence remain blocker-grade evidence.
    """
    if not isinstance(interface, Mapping):
        return False
    try:
        confidence = float(interface.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    source_of_truth = token(interface.get("source_of_truth"))
    provenance = token(interface.get("source"))
    non_authoritative_markers = {
        "inferred", "legacy", "placeholder", "normalization", "normalized",
    }
    if any(marker in source_of_truth for marker in non_authoritative_markers):
        return False
    if any(marker in provenance for marker in non_authoritative_markers):
        return False
    return confidence >= 0.9


def _interface_family_group(interface: Optional[Mapping[str, Any]]) -> str:
    if not isinstance(interface, Mapping):
        return ""
    value = token(
        interface.get("family")
        or interface.get("interface_kind")
        or interface.get("kind")
    )
    if value in {"signal", "data", "control", "information", "digital", "analog"}:
        return "information"
    if value in {
        "power", "resource", "power input", "power output", "power source",
        "ground", "return",
    }:
        return "power"
    if value in {"mechanical", "spatial"}:
        return "mechanical"
    if value == "thermal":
        return "thermal"
    return value


def _connection_interfaces(
    architecture: Mapping[str, Any], connection: Mapping[str, Any],
) -> Tuple[Optional[Mapping[str, Any]], Optional[Mapping[str, Any]]]:
    components = _component_map(architecture)
    source = components.get(_endpoint(connection, True), {})
    target = components.get(_endpoint(connection, False), {})
    source_interface_id = str(
        connection.get("source_interface_id")
        or connection.get("from_interface_id") or ""
    )
    target_interface_id = str(
        connection.get("target_interface_id")
        or connection.get("to_interface_id") or ""
    )
    return (
        _interface_record(source, source_interface_id),
        _interface_record(target, target_interface_id),
    )


def _incompatible_status_is_authoritative(
    architecture: Mapping[str, Any], connection: Mapping[str, Any],
) -> bool:
    """Distinguish a proven endpoint conflict from adapter inference.

    A directly supplied ``incompatible`` status remains blocker-grade for
    backward compatibility.  Once compatibility evidence has been attached by
    preprocessing, the evidence and exact endpoints must prove the mismatch;
    generic family classification (notably a ``safety`` connection between two
    control endpoints) is only a verification item.
    """
    if token(connection.get("compatibility_status") or "") != "incompatible":
        return False
    raw_evidence = connection.get("compatibility_evidence")
    if not raw_evidence:
        return True
    evidence_text = token(" ".join(str(item or "") for item in raw_evidence))
    source_interface, target_interface = _connection_interfaces(
        architecture, connection,
    )
    endpoints_authoritative = bool(
        _interface_evidence_is_authoritative(source_interface)
        and _interface_evidence_is_authoritative(target_interface)
    )
    reason_text = token(connection.get("reason") or "")
    derived_text = f"{evidence_text} {reason_text}"
    # Compatibility normalization is intentionally idempotent. On a repeated
    # pass, its previously inferred ``incompatible`` status is seen as an
    # explicit input and the evidence string becomes "model explicitly...".
    # The retained canonical reason still identifies the inference. Re-evaluate
    # that reason against endpoint authority so legacy ambiguity cannot be
    # promoted merely because the graph was normalized twice.
    if "interface family mismatch" in reason_text:
        source_family = _interface_family_group(source_interface)
        target_family = _interface_family_group(target_interface)
        return bool(
            endpoints_authoritative
            and source_family and target_family
            and source_family != target_family
        )
    if "constraint conflict" in reason_text:
        return endpoints_authoritative
    if "directions are reversed" in reason_text or "direction conflict" in reason_text:
        return endpoints_authoritative
    if "model explicitly marked the connection incompatible" in evidence_text:
        return True
    if not endpoints_authoritative:
        return False
    if "constraint conflict" in derived_text:
        return True
    if "directions are reversed" in derived_text or "direction conflict" in derived_text:
        return True
    if "interface family mismatch" in derived_text:
        source_family = _interface_family_group(source_interface)
        target_family = _interface_family_group(target_interface)
        return bool(
            source_family and target_family and source_family != target_family
        )
    return False


def _component_voltage_evidence_is_authoritative(component: Mapping[str, Any], *, output: bool, logic: bool = False) -> bool:
    if logic:
        return any(
            value not in (None, "")
            for value in (
                component.get("logic_voltage_v"),
                (component.get("protocol_metadata") or {}).get("logic_voltage_v")
                if isinstance(component.get("protocol_metadata"), Mapping) else None,
            )
        )

    prefix = "output" if output else "input"
    requirements = component.get("power_requirements") or {}
    explicit_values = [
        component.get(f"{prefix}_voltage_v"),
        component.get(f"{prefix}_voltage_min_v"),
        component.get(f"{prefix}_voltage_max_v"),
    ]
    if isinstance(requirements, Mapping):
        explicit_values.extend([
            requirements.get(f"{prefix}_voltage_v"),
            requirements.get(f"{prefix}_voltage_min_v"),
            requirements.get(f"{prefix}_voltage_max_v"),
        ])
    normalized_power = ((component.get("normalized_specs") or {}).get("power") or {})
    if isinstance(normalized_power, Mapping):
        explicit_values.append(normalized_power.get(f"{prefix}_voltage"))
    return any(value not in (None, "", [], {}) for value in explicit_values)


def _voltage_endpoint_is_authoritative(
    component: Mapping[str, Any],
    interface_id: str,
    *,
    output: bool,
    logic: bool = False,
) -> bool:
    interface = _interface_record(component, interface_id)
    if interface is not None and (
        (
            interface.get("operating_voltage_domain") not in (None, "")
            or (
                interface.get("voltage_domain") not in (None, "")
                and interface.get("voltage_rating_domain") in (None, "")
            )
        )
        or (logic and interface.get("logic_level") not in (None, ""))
    ):
        return _interface_evidence_is_authoritative(interface)
    return _component_voltage_evidence_is_authoritative(component, output=output, logic=logic)


def _interface_logic_voltage_range(component: Mapping[str, Any], interface_id: str) -> Optional[Tuple[float, float]]:
    if not interface_id:
        return None
    interface = next((
        item for item in component.get("typed_interfaces") or []
        if str(item.get("id") or "") == str(interface_id)
    ), None)
    if not interface:
        return None
    for value in (
        interface.get("logic_voltage_v"),
        interface.get("logic_level"),
        (interface.get("provided_properties") or {}).get("logic_level") if isinstance(interface.get("provided_properties"), Mapping) else None,
        (interface.get("required_properties") or {}).get("logic_level") if isinstance(interface.get("required_properties"), Mapping) else None,
    ):
        parsed = _value_voltage_range(value)
        if parsed:
            return parsed
    # Analog endpoints are information-domain interfaces too. Falling back to
    # the component-level voltage for an inline 48 V current monitor turns its
    # 0-3 V AOUT pin into a fictitious 48 V logic output.
    if interface.get("interface_kind") in {"data", "control", "signal", "analog"}:
        return _value_voltage_range(interface.get("voltage_domain"))
    return None


def _ranges_overlap(left: Tuple[float, float], right: Tuple[float, float], tolerance: float = 0.05) -> bool:
    left_min, left_max = min(left), max(left)
    right_min, right_max = min(right), max(right)
    slack = max(left_max, right_max) * tolerance
    return left_max + slack >= right_min and right_max + slack >= left_min


def _voltage_applicable(architecture: Mapping[str, Any]) -> bool:
    return any(
        _is_positive(connection)
        or connection.get("protocol")
        or connection.get("classification") in {"data", "control", "signal"}
        for connection in _connections(architecture)
    )


def _voltage_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        str(component.get("id")): {
            "input": _voltage_range(component, output=False),
            "output": _voltage_range(component, output=True),
            "logic": _voltage_range(component, logic=True),
        }
        for component in _components(architecture)
    }



def _driver_output_load_connection(
    connection: Mapping[str, Any],
    source: Mapping[str, Any],
    target: Mapping[str, Any],
) -> bool:
    """Return True for a reversible driver-output conductor feeding a load.

    H-bridge/BTL outputs are floating switched nodes. Comparing a driver's
    unrelated 3.3 V logic domain against a 24 V motor nominal voltage is not a
    valid fixed-rail compatibility test.
    """
    source_caps = _caps(source)
    target_caps = _caps(target)
    source_text = component_text(source)
    target_text = component_text(target)
    driver = bool(
        source_caps & {"driver", "audio_amplifier"}
        or re.search(r"\b(?:motor driver|h[ -]?bridge|smartdrive|sabertooth|amplifier)\b", source_text, flags=re.IGNORECASE)
    )
    load = bool(
        target_caps & {"actuator", "inductive_load", "audio_load"}
        or re.search(r"\b(?:motor|gearmotor|speaker|solenoid|actuator)\b", target_text, flags=re.IGNORECASE)
    )
    if not (driver and load):
        return False

    source_interface_id = str(connection.get("source_interface_id") or connection.get("from_interface_id") or "")
    target_interface_id = str(connection.get("target_interface_id") or connection.get("to_interface_id") or "")
    source_interface = next((
        interface for interface in source.get("typed_interfaces") or []
        if isinstance(interface, Mapping) and str(interface.get("id") or "") == source_interface_id
    ), {})
    target_interface = next((
        interface for interface in target.get("typed_interfaces") or []
        if isinstance(interface, Mapping) and str(interface.get("id") or "") == target_interface_id
    ), {})
    blob = " ".join(str(value or "") for value in (
        connection.get("id"), connection.get("display_label"), connection.get("label"),
        connection.get("interface"), connection.get("description"), connection.get("reason"),
        connection.get("source_pin"), connection.get("target_pin"),
        connection.get("from_pin"), connection.get("to_pin"),
        source_interface_id, source_interface.get("name"), source_interface.get("pin"),
        source_interface.get("interface_role"), source_interface.get("current_role"),
        target_interface_id, target_interface.get("name"), target_interface.get("pin"),
        target_interface.get("interface_role"), target_interface.get("current_role"),
    ))
    return bool(re.search(
        r"\b(?:h[ -]?bridge|motor output|driver channel|load output|bridge output|"
        r"m[1-8][ _-]?(?:a|b|c)|(?:a|b)o[12]|out[12ab])\b",
        blob,
        flags=re.IGNORECASE,
    ))


def validate_voltage_compatibility(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    components = _component_map(architecture)
    for connection in _connections(architecture):
        source_id, target_id = _endpoint(connection, True), _endpoint(connection, False)
        if source_id not in components or target_id not in components:
            continue
        source, target = components[source_id], components[target_id]
        connection_id = str(connection.get("id"))
        driver_output_load = _driver_output_load_connection(connection, source, target)
        if _is_positive(connection) and not driver_output_load:
            source_range = _interface_voltage_range(
                source, str(connection.get("source_interface_id") or connection.get("from_interface_id") or "")
            ) or _voltage_range(source, output=True)
            target_range = _interface_voltage_range(
                target, str(connection.get("target_interface_id") or connection.get("to_interface_id") or "")
            ) or _voltage_range(target, output=False)
            source_interface_id = str(connection.get("source_interface_id") or connection.get("from_interface_id") or "")
            target_interface_id = str(connection.get("target_interface_id") or connection.get("to_interface_id") or "")

            # Check passive withstand ratings separately from the operating
            # domain.  This closes the semantic hole that produced false
            # 24 V -> 50 V incompatibilities while still blocking a genuinely
            # under-rated capacitor, fuse, MOV, or resistor network.
            rating_checks = (
                (source, source_id, source_interface_id, target_range),
                (target, target_id, target_interface_id, source_range),
            )
            for rated_component, rated_id, rated_interface_id, operating_range in rating_checks:
                rating_range = _passive_voltage_rating_range(rated_component, rated_interface_id)
                if not rating_range or not operating_range:
                    continue
                rating_max = float(rating_range[1])
                operating_max = max(abs(float(operating_range[0])), abs(float(operating_range[1])))
                if rating_max + max(0.25, operating_max * 0.02) < operating_max:
                    issues.append(_issue(
                        "POWER.COMPONENT_VOLTAGE_RATING_INSUFFICIENT",
                        "structural_blocker",
                        "voltage_domain",
                        "component",
                        rated_id,
                        f"Passive component {rated_component.get('label') or rated_id} is rated only to {rating_max:g} V but is placed on a {operating_max:g} V operating domain.",
                        required_fields=["voltage_rating_v", "operating_voltage_v"],
                        evidence=[{
                            "connection_id": connection_id,
                            "rating": rating_range,
                            "operating_domain": operating_range,
                            "interface_id": rated_interface_id,
                        }],
                        repairability="not_repairable",
                        affected_ids=[rated_id, source_id, target_id],
                        connection_ids=[connection_id],
                    ))
            if source_range and target_range and not _ranges_overlap(source_range, target_range):
                source_zero_reference = max(abs(float(source_range[0])), abs(float(source_range[1]))) < 1e-9
                target_zero_reference = max(abs(float(target_range[0])), abs(float(target_range[1]))) < 1e-9
                if source_zero_reference or target_zero_reference:
                    issues.append(_issue(
                        "POWER.POSITIVE_ENDPOINT_BOUND_TO_REFERENCE", "verification", "voltage_domain",
                        "connection", connection_id,
                        f"Positive-power connection {connection_id} is bound to a 0 V/ground endpoint on "
                        f"{'the source' if source_zero_reference else 'the target'} side; confirm or rebind the exact terminal before building.",
                        required_fields=["source_interface_id", "target_interface_id", "terminal_polarity"],
                        evidence=[{
                            "source": source_range,
                            "target": target_range,
                            "source_interface_id": source_interface_id,
                            "target_interface_id": target_interface_id,
                        }],
                        repairability="deterministic_or_confirmation",
                        affected_ids=[source_id, target_id],
                        connection_ids=[connection_id],
                    ))
                    continue
                authoritative = (
                    _voltage_endpoint_is_authoritative(
                        source, source_interface_id, output=True
                    )
                    and _voltage_endpoint_is_authoritative(
                        target, target_interface_id, output=False
                    )
                )
                source_mid = (float(source_range[0]) + float(source_range[1])) / 2.0
                target_mid = (float(target_range[0]) + float(target_range[1])) / 2.0
                nearby_nominal_points = bool(
                    source_mid > 0
                    and abs(source_mid - target_mid) / source_mid <= 0.12
                    and abs(float(source_range[1]) - float(source_range[0])) <= 0.15
                    and abs(float(target_range[1]) - float(target_range[0])) <= 0.15
                )
                # Point values such as ``25.6 V nominal`` and ``24 V nominal``
                # are not acceptance ranges.  A close mismatch therefore asks
                # for the real min/max input rating instead of declaring the
                # architecture unbuildable.  Large mismatches and non-overlap
                # between explicit ranges remain structural blockers.
                if nearby_nominal_points:
                    authoritative = False
                severity = "structural_blocker" if authoritative else "verification"
                rule_id = (
                    "POWER.VOLTAGE_INCOMPATIBLE"
                    if authoritative
                    else "POWER.VOLTAGE_CONFLICT_UNCERTAIN"
                )
                message = (
                    f"Power connection {connection_id} joins incompatible voltage domains {source_range} V and {target_range} V."
                    if authoritative
                    else f"The inferred voltage domains on power connection {connection_id} appear inconsistent ({source_range} V versus {target_range} V); confirm the exact terminal input/output ratings before building."
                )
                issues.append(_issue(
                    rule_id, severity, "voltage_domain",
                    "connection", connection_id, message,
                    required_fields=["output_voltage_v", "input_voltage_v"],
                    evidence=[{
                        "source": source_range,
                        "target": target_range,
                        "authoritative_endpoint_evidence": authoritative,
                    }],
                    repairability="not_repairable" if authoritative else "needs_lookup",
                    affected_ids=[source_id, target_id], connection_ids=[connection_id],
                ))
            elif bool(source_range) != bool(target_range):
                issues.append(_issue(
                    "POWER.VOLTAGE_UNKNOWN", "verification", "voltage_domain",
                    "connection", connection_id,
                    f"Confirm both voltage domains on power connection {connection_id}.",
                    required_fields=["output_voltage_v", "input_voltage_v"],
                    evidence=[{"source": source_range, "target": target_range}],
                    repairability="needs_lookup",
                    affected_ids=[source_id, target_id], connection_ids=[connection_id],
                ))
        roles = {str(role).strip().upper() for role in connection.get("signal_roles") or []}
        power_bearing_signal = bool(
            connection.get("power_conductors")
            or connection.get("composite_power_transport")
            or (
                token(connection.get("protocol")) == "usb"
                and "VBUS" in roles
            )
        )
        if (
            connection.get("classification") in {"data", "control", "signal"}
            and connection.get("protocol") != "rf"
            and not power_bearing_signal
        ):
            source_logic = _interface_logic_voltage_range(
                source, str(connection.get("source_interface_id") or connection.get("from_interface_id") or "")
            ) or _voltage_range(source, logic=True)
            target_logic = _interface_logic_voltage_range(
                target, str(connection.get("target_interface_id") or connection.get("to_interface_id") or "")
            ) or _voltage_range(target, logic=True)
            shifted = bool(_caps(source) & {"level_shifter"} or _caps(target) & {"level_shifter"})
            if source_logic and target_logic and not shifted and not _ranges_overlap(source_logic, target_logic, tolerance=0.1):
                source_interface_id = str(connection.get("source_interface_id") or connection.get("from_interface_id") or "")
                target_interface_id = str(connection.get("target_interface_id") or connection.get("to_interface_id") or "")
                authoritative = (
                    _voltage_endpoint_is_authoritative(
                        source, source_interface_id, output=True, logic=True
                    )
                    and _voltage_endpoint_is_authoritative(
                        target, target_interface_id, output=False, logic=True
                    )
                )
                severity = "structural_blocker" if authoritative else "verification"
                rule_id = (
                    "LOGIC.VOLTAGE_INCOMPATIBLE"
                    if authoritative
                    else "LOGIC.VOLTAGE_CONFLICT_UNCERTAIN"
                )
                issues.append(_issue(
                    rule_id, severity, "logic_compatibility",
                    "connection", connection_id,
                    (
                        f"Signal connection {connection_id} crosses incompatible logic domains {source_logic} V and {target_logic} V without level shifting."
                        if authoritative
                        else f"The inferred logic levels on connection {connection_id} may be incompatible ({source_logic} V versus {target_logic} V); confirm exact I/O levels or add level shifting."
                    ),
                    required_fields=["logic_voltage_v", "level_shifter"],
                    evidence=[{
                        "source": source_logic,
                        "target": target_logic,
                        "authoritative_endpoint_evidence": authoritative,
                    }],
                    repairability="not_repairable" if authoritative else "needs_lookup",
                    affected_ids=[source_id, target_id], connection_ids=[connection_id],
                ))
            elif bool(source_logic) != bool(target_logic):
                issues.append(_issue(
                    "LOGIC.VOLTAGE_UNKNOWN", "verification", "logic_compatibility",
                    "connection", connection_id,
                    f"Confirm logic-level compatibility for connection {connection_id}.",
                    required_fields=["logic_voltage_v"],
                    evidence=[{"source": source_logic, "target": target_logic}],
                    repairability="needs_lookup",
                    affected_ids=[source_id, target_id], connection_ids=[connection_id],
                ))
    return issues


def _signal_semantics_applicable(architecture: Mapping[str, Any]) -> bool:
    return bool(_connections(architecture))


def _signal_semantics_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "connection_ids": [
            connection.get("id") for connection in _connections(architecture)
        ],
        "typed_interface_ids": [
            interface.get("id")
            for component in _components(architecture)
            for interface in component.get("typed_interfaces") or []
            if isinstance(interface, Mapping)
        ],
    }


def validate_signal_semantics(architecture: Mapping[str, Any]) -> IssueList:
    """Validate canonical endpoint contracts, including unknown evidence.

    Endpoint facts with confidence below 0.9 remain verification items; only
    sufficiently authoritative electrical evidence can create a structural
    incompatibility blocker.
    """
    return validate_architecture_interface_semantics(
        architecture,
        include_unknown=True,
    )


def _driver_applicable(architecture: Mapping[str, Any]) -> bool:
    return any(
        _live_required(component)
        and "driver" in _caps(component)
        and not _is_charging_only(component)
        and not ("passive" in _caps(component) and "audio_amplifier" not in _caps(component))
        for component in _components(architecture)
    )


def _driver_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        str(component.get("id")): [connection.get("id") for connection in _incident(architecture, str(component.get("id")))]
        for component in _components(architecture) if "driver" in _caps(component)
    }


def _is_physical_load_driver(component: Mapping[str, Any]) -> bool:
    """Return true only for a component that actually drives a physical load.

    Controllers frequently mention a motor driver in their role or description
    (for example "commands motor driver").  That prose must not turn the
    controller itself into a load driver and create DRIVER.MISSING_OUTPUT.
    Structured category/flags and narrow physical-driver identities are the
    authority here.
    """
    if is_safety_control_component(component) or _is_charging_only(component):
        return False
    caps = _caps(component)
    category = normalize_category(component)
    identity = component_identity_text(component)
    if "passive" in caps or category == "passive" or re.search(
        r"\b(?:capacitor|resistor|inductor|ferrite bead|tvs diode|varistor|flyback diode|rectifier diode|fuse|polyfuse)\b",
        identity,
    ):
        return False
    identity_label = " ".join(
        str(component.get(key) or "")
        for key in ("id", "label", "name", "part_id", "exact_part")
    ).lower()
    # Contactors, high-current disconnects, and power relays are series power
    # switches with a separate coil circuit.  They are not motor/load drivers,
    # even when an LLM labels them ``Driver``.  A true relay/contactor *driver*
    # remains covered by the explicit driver identities below.
    if (
        re.search(
            r"\b(?:contactor|main relay|traction relay|motor relay|battery relay|"
            r"emergency[ -]?stop disconnect|e[ -]?stop disconnect|high[ -]?current disconnect|power switch)\b",
            identity_label,
        )
        and not re.search(r"\b(?:relay driver|contactor driver|coil driver)\b", identity_label)
    ):
        return False
    controller_identity = bool(re.search(
        r"\b(?:controller|microcontroller|mcu|processor|computer|esp32|arduino|raspberry pi|watchdog)\b",
        identity_label,
    ))
    explicit_driver_identity = bool(re.search(
        r"\b(?:motor driver|dual motor driver|h[ -]?bridge|mosfet driver|gate driver|led driver|relay driver|solenoid driver|electronic speed controller|esc|power stage|amplifier)\b",
        identity_label,
    ))
    if controller_identity and not explicit_driver_identity:
        return False
    if "audio_amplifier" in caps:
        return True
    if component.get("driver") is True or category == "driver":
        return explicit_driver_identity or not controller_identity
    explicit_caps = {
        slug(value, "")
        for value in (component.get("capabilities") or component.get("electrical_capabilities") or [])
        if not isinstance(value, Mapping)
    }
    if "driver" in explicit_caps and "controller" not in caps:
        return True
    return bool(
        "driver" in caps
        and "controller" not in caps
        and re.search(
            r"\b(?:motor driver|load driver|h[ -]?bridge|mosfet driver|gate driver|led driver|relay driver|solenoid driver|esc|electronic speed controller)\b",
            identity,
        )
    )


def _interface_contract_applicable(architecture: Mapping[str, Any]) -> bool:
    return any(_is_electrical(connection) for connection in _connections(architecture))


def _interface_contract_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "connection_ids": [
            connection.get("id") for connection in _connections(architecture)
            if _is_electrical(connection)
        ]
    }


def _transport_profile(component: Mapping[str, Any], connection: Mapping[str, Any], *, driver: bool) -> str:
    text = " ".join([
        component_text(component),
        _connection_text(connection),
        str(component.get("active_protocols") or ""),
        str(component.get("operating_protocol") or ""),
        str(component.get("selected_protocol") or ""),
        str(component.get("typed_interfaces") or ""),
    ]).lower()
    if re.search(r"\b(?:dynamixel|smart servo|serial servo|ttl half[ -]?duplex|rs[- ]?485 servo|can servo|servo bus)\b", text):
        return "smart_serial_actuator" if not driver else "smart_serial_driver"
    if driver and re.search(r"\b(?:h[ -]?bridge|brushed motor driver|dual motor controller|dual motor driver|motor[12] output|m[12] output)\b", text):
        return "brushed_dc_driver"
    if not driver and re.search(r"\b(?:brushed dc|dc gear ?motor|gearmotor|two[ -]?wire motor|motor[+/-]|m[12][+/-])\b", text):
        return "brushed_dc_actuator"
    if driver and re.search(r"\b(?:electronic speed controller|\besc\b|three[ -]?phase driver|bldc driver)\b", text):
        return "three_phase_driver"
    if not driver and re.search(r"\b(?:bldc|brushless dc|three[ -]?phase motor)\b", text):
        return "three_phase_actuator"
    if driver and re.search(r"\b(?:servo controller|pwm servo driver|pca9685)\b", text):
        return "pwm_servo_driver"
    if not driver and re.search(r"\b(?:hobby servo|rc servo|pwm servo)\b", text):
        return "pwm_servo_actuator"
    return ""


def _transport_family(profile: str) -> str:
    if profile.startswith("smart_serial"):
        return "smart_serial"
    if profile.startswith("brushed_dc"):
        return "brushed_dc"
    if profile.startswith("three_phase"):
        return "three_phase"
    if profile.startswith("pwm_servo"):
        return "pwm_servo"
    return ""


_PHYSICAL_ACTUATOR_IDENTITY_RE = re.compile(
    r"\b(?:"
    r"brushed(?:\s+dc)?\s+(?:gear\s*)?motor|dc\s+gear\s*motor|gear\s*motor|gearmotor|"
    r"brushless(?:\s+dc)?\s+motor|bldc\s+motor|stepper\s+motor|linear\s+actuator|"
    r"hobby\s+servo|rc\s+servo|smart\s+servo|serial\s+servo|solenoid|"
    r"traction\s+motor|drive\s+motor|wheel\s+motor|pump|heater|speaker|"
    r"relay\s+coil|led\s+load|impeller|spindle"
    r")\b",
    re.IGNORECASE,
)

_NON_ACTUATOR_IDENTITY_RE = re.compile(
    r"\b(?:"
    r"microcontroller|\bmcu\b|processor|computer|safety\s+controller|motor\s+controller|"
    r"motion\s+controller|flight\s+controller|system\s+controller|control\s+board|"
    r"motor\s+driver|dual\s+motor\s+driver|h[ -]?bridge|gate\s+driver|power\s+stage|"
    r"sensor|transceiver|converter|regulator|distribution|fuse|contactor"
    r")\b",
    re.IGNORECASE,
)


def _is_canonical_physical_actuator(component: Mapping[str, Any]) -> bool:
    """Return whether the canonical role requires a driver/power stage.

    Role classification is centralized in :mod:`interface_semantics`, which
    prevents free-form references to a neighboring motor from turning an MCU,
    encoder, ADC/monitor input, or communication bridge into a physical load.
    """
    return component_requires_driver_path(component)


def _driver_actuator_endpoints(
    architecture: Mapping[str, Any], connection: Mapping[str, Any]
) -> Tuple[Mapping[str, Any], Mapping[str, Any]] | None:
    components = _component_map(architecture)
    source = components.get(_endpoint(connection, True), {})
    target = components.get(_endpoint(connection, False), {})
    for driver, actuator in ((source, target), (target, source)):
        if not driver or not actuator:
            continue
        if not _is_physical_load_driver(driver):
            continue
        if _is_canonical_physical_actuator(actuator):
            return driver, actuator
    return None


def validate_interface_compatibility_contracts(architecture: Mapping[str, Any]) -> IssueList:
    """Turn incompatible model edges into atomic, repairable graph blockers.

    The legacy validator emitted prose strings after the typed engine.  That
    allowed a numerical quality score to soft-release architectures containing
    impossible driver/load combinations.  This rule makes endpoint
    compatibility part of the canonical graph and gives the repair agent an
    explicit transaction: replace one side or insert the correct interface
    stage, then regenerate all affected edges together.
    """
    issues: IssueList = []
    for connection in _connections(architecture):
        if not _is_electrical(connection):
            continue
        connection_id = str(connection.get("id") or "connection")
        status = token(connection.get("compatibility_status") or "")
        incompatible_authoritative = _incompatible_status_is_authoritative(
            architecture, connection,
        )
        pair = _driver_actuator_endpoints(architecture, connection)
        if pair:
            driver, actuator = pair
            driver_profile = _transport_profile(driver, connection, driver=True)
            actuator_profile = _transport_profile(actuator, connection, driver=False)
            driver_family = _transport_family(driver_profile)
            actuator_family = _transport_family(actuator_profile)
            mismatch = bool(driver_family and actuator_family and driver_family != actuator_family)
            if mismatch or (status == "incompatible" and incompatible_authoritative):
                driver_id = str(driver.get("id") or "driver")
                actuator_id = str(actuator.get("id") or "actuator")
                issue = _issue(
                    "ACTUATOR.DRIVER_PROTOCOL_MISMATCH",
                    "structural_blocker", "interface_compatibility", "component", driver_id,
                    (
                        f"{driver.get('label') or driver_id} and {actuator.get('label') or actuator_id} "
                        "do not share a compatible physical drive interface."
                    ),
                    required_fields=[
                        "selected_actuator_interface", "selected_driver_output_interface",
                        "atomic_driver_actuator_selection",
                    ],
                    evidence=[{
                        "connection_id": connection_id,
                        "driver_profile": driver_profile or "unresolved",
                        "actuator_profile": actuator_profile or "unresolved",
                        "compatibility_status": status or "unverified",
                        "model_reason": connection.get("reason") or "",
                    }],
                    repairability="constrained_llm",
                    affected_ids=[driver_id, actuator_id],
                    connection_ids=[connection_id],
                    suggested_resolution=(
                        "Perform one atomic selection transaction: either choose an actuator compatible with the existing "
                        "driver output, or replace the driver/interface stage with the bus, transceiver, controller and "
                        "power topology required by the selected actuator. Regenerate power, control, output and BOM links together."
                    ),
                )
                issue.update({
                    "root_cause_id": f"actuator_driver_contract_{driver_id}",
                    "root_cause_family": "actuator_driver_contract",
                    "repair_group_title": f"Driver/actuator selection for {driver.get('label') or driver_id}",
                })
                issues.append(issue)
                continue

        if status == "incompatible":
            source_id = _endpoint(connection, True)
            target_id = _endpoint(connection, False)
            severity = (
                "structural_blocker"
                if incompatible_authoritative else "verification"
            )
            issue = _issue(
                "INTERFACE.INCOMPATIBLE_ENDPOINTS",
                severity, "interface_compatibility", "connection", connection_id,
                (
                    f"Connection {connection.get('label') or connection_id} terminates on incompatible endpoint contracts."
                    if incompatible_authoritative
                    else f"Connection {connection.get('label') or connection_id} was classified as incompatible by inferred or incomplete endpoint evidence; verify the exact endpoint contracts."
                ),
                required_fields=["compatible_endpoint_kinds", "compatible_directions", "compatible_constraint_dimensions"],
                evidence=[{
                    "source_component_id": source_id,
                    "target_component_id": target_id,
                    "source_interface_id": connection.get("source_interface_id") or connection.get("from_interface_id"),
                    "target_interface_id": connection.get("target_interface_id") or connection.get("to_interface_id"),
                    "reason": connection.get("reason") or "",
                }],
                repairability=(
                    "constrained_llm" if incompatible_authoritative
                    else "needs_lookup"
                ),
                affected_ids=[value for value in (source_id, target_id) if value],
                connection_ids=[connection_id],
                suggested_resolution=(
                    "Replace or reconfigure one endpoint, or insert the required conversion/driver/transceiver stage; "
                    "then regenerate this connection from the selected interfaces instead of relabeling it."
                ),
            )
            issue.update({
                "root_cause_id": f"interface_contract_{connection_id}",
                "root_cause_family": "interface_contract",
            })
            issues.append(issue)
    return issues


def _is_passive_contact_rule_component(component: Mapping[str, Any]) -> bool:
    identity = component_text(component)
    pins = re.sub(r"[^A-Z0-9]+", " ", str(component.get("pins") or "").upper())
    # Contactors and powered relays own coil and LINE/LOAD paths. A description
    # such as "controlled by NC E-stop" refers to the upstream switch, not to a
    # passive-contact identity for the contactor itself.
    if re.search(r"\b(?:contactor|power relay|motor relay|traction relay|main relay)\b", identity, re.I) and re.search(
        r"\b(?:COIL|A1|A2|LINE|LOAD)\b", pins,
    ):
        return False
    caps = _caps(component)
    if caps & {"safety_control", "power_switching", "driver"}:
        return False
    return bool(
        "dry_contact" in _caps(component)
        or re.search(
            r"\b(?:dry contact|bumper switch|limit switch|micro ?switch|reed switch|"
            r"push ?button|manual buttons?|momentary buttons?|button bank|zone button|cancel button|"
            r"toggle switch|selector switch|key switch|emergency[ -]?stop|e[ -]?stop|estop|relay contact)\b",
            identity, re.I,
        )
    )


def _passive_contact_applicable(architecture: Mapping[str, Any]) -> bool:
    return any(_is_passive_contact_rule_component(component) for component in _components(architecture))


def _passive_contact_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "component_ids": [
            component.get("id") for component in _components(architecture)
            if _is_passive_contact_rule_component(component)
        ]
    }


def _contact_role_from_text(value: Any) -> str:
    normalized = re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())
    if normalized in {"COM", "COMMON", "C"} or normalized.endswith("COM"):
        return "COM"
    if normalized in {"NC", "NORMALLYCLOSED"} or normalized.endswith("NC"):
        return "NC"
    if normalized in {"NO", "NORMALLYOPEN"} or normalized.endswith("NO"):
        return "NO"
    return ""


def validate_passive_contact_paths(architecture: Mapping[str, Any]) -> IssueList:
    """Validate a dry contact as one closure/reference transaction.

    A passive switch is not a powered sensor.  Its complete operating contract
    is one NO/NC sense path plus COM/reference (or an explicitly documented
    two-wire safety loop).  This yields one useful root cause instead of false
    positive-supply and interface-direction errors.
    """
    issues: IssueList = []
    for component in _components(architecture):
        component_id = str(component.get("id") or "")
        identity = component_text(component)
        if not _is_passive_contact_rule_component(component):
            continue
        if not _live_required(component):
            continue
        incident = [edge for edge in _incident(architecture, component_id) if _is_electrical(edge)]
        switched_edges: List[Mapping[str, Any]] = []
        common_edges: List[Mapping[str, Any]] = []
        safety_loop_edges: List[Mapping[str, Any]] = []
        for edge in incident:
            source_side = _endpoint(edge, True) == component_id
            endpoint_pin = _endpoint_pin(edge, source_side)
            role = _contact_role_from_text(endpoint_pin)
            blob = _connection_text(edge)
            if not role:
                if re.search(r"\bNC\b|normally[ -]?closed", blob, re.I):
                    role = "NC"
                elif re.search(r"\bNO\b|normally[ -]?open", blob, re.I):
                    role = "NO"
                elif re.search(r"\bCOM(?:MON)?\b", blob, re.I):
                    role = "COM"
            if role in {"NC", "NO"}:
                switched_edges.append(edge)
            if role == "COM" or re.search(r"\b(?:contact return|common reference|logic ground|gnd_logic)\b", blob, re.I):
                common_edges.append(edge)
            if re.search(r"\b(?:safety loop|safety chain|dual channel|category [0-4]|pl[ -]?[a-e]|sil[ -]?[1-4])\b", blob, re.I):
                safety_loop_edges.append(edge)

        if switched_edges and (common_edges or safety_loop_edges):
            continue
        missing = []
        if not switched_edges:
            missing.append("no_or_nc_sense_connection")
        if not common_edges and not safety_loop_edges:
            missing.append("common_reference_or_documented_safety_loop")
        issue = _issue(
            "CONTACT.MISSING_REFERENCE", "structural_blocker", "contact_path", "component", component_id,
            f"Passive contact {component.get('label') or component_id} does not form a complete closure/reference circuit.",
            required_fields=missing,
            evidence=[{
                "incident_connection_ids": [edge.get("id") for edge in incident],
                "switched_terminal_connection_ids": [edge.get("id") for edge in switched_edges],
                "common_reference_connection_ids": [edge.get("id") for edge in common_edges],
                "safety_loop_connection_ids": [edge.get("id") for edge in safety_loop_edges],
            }],
            repairability="constrained_llm",
            affected_ids=[component_id],
            connection_ids=[str(edge.get("id") or "") for edge in incident],
            suggested_resolution=(
                "Choose one complete contact topology atomically: for a discrete input, connect NO/NC to the input and COM "
                "to the documented controller reference with the required pull-up/pull-down; for a safety chain, connect both "
                "contact conductors through the dedicated safety loop. Do not add a fictional positive supply to a passive contact."
            ),
        )
        issue.update({
            "root_cause_id": f"passive_contact_contract_{component_id}",
            "root_cause_family": "passive_contact_contract",
            "repair_group_title": f"Passive-contact integration for {component.get('label') or component_id}",
        })
        issues.append(issue)
    return issues


def validate_driver_paths(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    components = _component_map(architecture)
    for driver in _components(architecture):
        if (
            not _live_required(driver)
            or not _is_physical_load_driver(driver)
            or ("passive" in _caps(driver) and "audio_amplifier" not in _caps(driver))
        ):
            continue
        driver_id = str(driver.get("id"))
        edges = _incident(architecture, driver_id)
        issue_start = len(issues)
        incompatible_actuator_connection_ids = [
            str(edge.get("id") or "")
            for edge in edges
            if token(edge.get("compatibility_status") or "") == "incompatible"
            and _incompatible_status_is_authoritative(architecture, edge)
            and _driver_actuator_endpoints(architecture, edge)
        ]
        interface_roles = {
            token(interface.get("interface_role"))
            for interface in driver.get("typed_interfaces") or []
        }
        low_side = "switched return" in component_text(driver) or bool(interface_roles & {"switched_return", "ground_reference"})
        positive_inputs = [
            edge for edge in edges
            if _is_positive(edge) and _endpoint(edge, False) == driver_id
        ]
        return_edges = [edge for edge in edges if _is_return(edge)]
        has_power = bool(positive_inputs) and (low_side or bool(return_edges))
        control_edges = []
        output_edges = []
        for edge in edges:
            # An explicitly incompatible edge is evidence of a selection
            # failure, not proof that the driver's control/output path exists.
            if (
                token(edge.get("compatibility_status") or "") == "incompatible"
                and _incompatible_status_is_authoritative(architecture, edge)
            ):
                continue
            peer_id = _peer(edge, driver_id)
            peer = components.get(peer_id, {})
            classification = edge.get("classification")
            roles = set(edge.get("signal_roles") or [])
            if (
                classification in {"control", "data", "signal"}
                or edge.get("protocol") in {"pwm", "analog", "audio", "uart", "spi", "i2c"}
                or roles & {"PWM", "CONTROL", "AUDIO"}
            ) and ("controller" in _caps(peer) or "audio_source" in _caps(peer) or _endpoint(edge, False) == driver_id):
                control_edges.append(edge)
            peer_caps = _caps(peer)
            gate_driver_output = bool(
                "gate_driver" in _caps(driver)
                and peer_caps & {"power_switching", "controlled_power_stage", "mosfet_inverter"}
                and token(edge.get("protocol")) in {"gate drive", "gate_drive"}
                and _endpoint(edge, True) == driver_id
            )
            external_output_terminal = bool(
                {"connector", "external_interface"}.issubset(peer_caps)
                and (
                    classification in {"control", "switched_power", "positive_power", "signal", "data"}
                    or token(edge.get("protocol")) in {"relay contact", "relay_contact", "switched dc", "switched_dc"}
                )
            )
            if (
                component_requires_driver_path(peer)
                or gate_driver_output
                or external_output_terminal
            ) and (
                _is_positive(edge)
                or classification in {"control", "switched_power", "signal", "data"}
                or roles & {"MOTOR_OUTPUT", "AUDIO"}
            ):
                output_edges.append(edge)
        if not has_power:
            issues.append(_issue(
                "DRIVER.MISSING_POWER", "structural_blocker", "driver_path", "component", driver_id,
                f"Driver {driver.get('label') or driver_id} has no represented operating power/reference path.",
                required_fields=["driver_power_input", "return_connection"],
                evidence=[{"interface_roles": sorted(interface_roles)}],
                repairability="constrained_llm", affected_ids=[driver_id],
            ))
        if not control_edges and "control_input_optional" not in _caps(driver):
            issues.append(_issue(
                "DRIVER.MISSING_CONTROL", "structural_blocker", "driver_path", "component", driver_id,
                f"Driver {driver.get('label') or driver_id} has no controller/source input.",
                required_fields=["control_input_connection"],
                evidence=[{"incident_connection_ids": [edge.get("id") for edge in edges]}],
                repairability="constrained_llm", affected_ids=[driver_id],
            ))
        downstream_load_ids = _driver_output_load_ids(architecture, driver_id)
        if not output_edges and not downstream_load_ids:
            issues.append(_issue(
                "DRIVER.MISSING_OUTPUT", "structural_blocker", "driver_path", "component", driver_id,
                f"Driver {driver.get('label') or driver_id} has no output connection to its load.",
                required_fields=["load_output_connection"],
                evidence=[{"incident_connection_ids": [edge.get("id") for edge in edges]}],
                repairability="constrained_llm", affected_ids=[driver_id],
            ))
        if incompatible_actuator_connection_ids:
            for issue in issues[issue_start:]:
                issue.update({
                    "root_cause_id": f"actuator_driver_contract_{driver_id}",
                    "root_cause_family": "actuator_driver_contract",
                    "repair_group_title": f"Driver/actuator selection for {driver.get('label') or driver_id}",
                })
                issue.setdefault("connection_ids", [])
                issue["connection_ids"] = list(dict.fromkeys(
                    list(issue.get("connection_ids") or []) + incompatible_actuator_connection_ids
                ))

    return issues


def _component_protocols(component: Mapping[str, Any]) -> Set[str]:
    # A part may support several transports while the assembled design selects
    # exactly one operating interface. Respect that explicit selection before
    # broad capability text or unselected typed interfaces can enroll the part
    # in multiple completeness validators.
    selected_values = component.get("active_protocols") or []
    if isinstance(selected_values, str):
        selected_values = [selected_values]
    selected_values = list(selected_values) + [
        component.get("operating_protocol"),
        component.get("selected_protocol"),
        component.get("active_protocol"),
    ]
    selected = {
        infer_protocol(value) or slug(value, "")
        for value in selected_values
        if value not in (None, "")
    }
    selected.discard("")
    if selected:
        return selected

    protocols = {
        str(interface.get("protocol"))
        for interface in component.get("typed_interfaces") or []
        if interface.get("protocol")
        and interface.get("active") is not False
        and interface.get("selection_status") != "supported_not_selected"
    }
    inferred = infer_protocol(
        component.get("interfaces"), component.get("pins"), component.get("protocol"),
        component.get("protocols"), component.get("role"),
    )
    if inferred:
        protocols.add(inferred)
    raw = component.get("protocols") or []
    if isinstance(raw, str):
        raw = [raw]
    protocols.update(slug(value, "") for value in raw if value)
    return {value for value in protocols if value}


def _uart_declares_operating_link(component: Mapping[str, Any]) -> bool:
    """Return true only when UART is represented as an operating interface.

    Product descriptions and legacy interface strings often mention UART even
    when the selected architecture uses USB, an integrated adapter, or another
    transport.  A broad unconnected ``UART`` label is not enough evidence to
    create a structural TX/RX obligation.  Separate TX/RX roles, an explicit
    duplex mode, or a required UART flag are enough.
    """
    modes = {
        token(value)
        for value in (
            component.get("uart_mode"), component.get("link_mode"),
            component.get("duplex"), component.get("communication_mode"),
        )
        if value not in (None, "")
    }
    if modes & {"full duplex", "full_duplex", "full-duplex", "bidirectional", "two way", "two-way"}:
        return True
    if component.get("uart_required") is True or component.get("serial_required") is True:
        return True
    roles: Set[str] = set()
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, Mapping) or interface.get("protocol") != "uart":
            continue
        if interface.get("optional") is True or interface.get("required_for_operation") is False:
            continue
        roles.update(interface.get("signal_roles") or [])
        roles.update(extract_signal_roles(
            interface.get("name"), interface.get("pin"), interface.get("signal_role"),
            protocol="uart",
        ))
    return bool(roles & {"TX", "RX"})


def _protocol_participants(architecture: Mapping[str, Any], protocol: str) -> List[Mapping[str, Any]]:
    connected_protocols_by_component: Dict[str, Set[str]] = {}
    for connection in _connections(architecture):
        edge_protocol = str(connection.get("protocol") or "")
        if not edge_protocol:
            continue
        for endpoint in (_endpoint(connection, True), _endpoint(connection, False)):
            if endpoint:
                connected_protocols_by_component.setdefault(endpoint, set()).add(edge_protocol)

    connected_ids = {
        endpoint
        for connection in _connections(architecture)
        if connection.get("protocol") == protocol
        for endpoint in (_endpoint(connection, True), _endpoint(connection, False))
        if endpoint
    }
    participants = []
    for component in _components(architecture):
        component_id = str(component.get("id"))
        if not _live_required(component):
            continue
        if protocol not in {"rf", "wifi", "ble", "lora", "zigbee"} and _is_internal_subcomponent(architecture, component):
            continue
        caps = _caps(component)
        if caps & {"bus_biasing", "i2c_pullups", "bus_termination"}:
            continue
        # Power converters/distribution nodes can be connected to clocked or
        # managed peripherals without themselves becoming protocol devices.
        # Only an explicit typed interface for this protocol may enroll a pure
        # power component in a protocol-completeness validator.
        pure_power = bool(caps & {"regulator", "power_source", "power_distribution"}) and not bool(
            caps & {"protocol_host", "protocol_device", "communication_controller", "physical_transceiver"}
        )
        if pure_power and not any(
            str(interface.get("protocol") or "") == protocol
            for interface in component.get("typed_interfaces") or []
            if isinstance(interface, Mapping)
        ):
            continue
        # Bias/lock/termination resistors and other passive helpers may carry a
        # protocol-named net but are not protocol endpoints that must expose
        # every conductor (for example a CAN TXD pull-up does not need CANH/L).
        if (
            "passive" in caps
            and not caps & {"physical_transceiver", "communication_controller", "protocol_host", "connector"}
        ):
            continue
        protocol_interfaces = [
            interface for interface in component.get("typed_interfaces") or []
            if interface.get("protocol") == protocol
        ]
        declared_protocols = _component_protocols(component)
        declared = protocol in declared_protocols
        connected = component_id in connected_ids
        other_connected_protocols = connected_protocols_by_component.get(component_id, set()) - {protocol}
        if (
            not connected
            and other_connected_protocols
            and len(declared_protocols | other_connected_protocols) > 1
            and component.get("multi_protocol_required") is not True
            and component.get("redundant_protocols") is not True
        ):
            # One represented transport is already active. Treat unconnected
            # alternatives as supported capabilities unless redundancy was
            # explicitly requested; otherwise one IMU can be blocked by both
            # I2C and UART obligations at the same time.
            continue

        # An FPV monitor or diversity receiver may carry an *analog video
        # payload over RF* without exposing a wired analog input.  Broad text
        # such as "analog FPV monitor" previously enrolled that device in the
        # direct analog-conductor rule and produced ANALOG.MISSING_SIGNAL even
        # though its represented operating input was 5.8 GHz/SMA.  Camera and
        # VTX boards with real CVBS/composite pins still participate normally.
        if protocol == "analog" and declared and not connected:
            identity = component_text(component)
            rf_video_endpoint = bool(re.search(
                r"\b(?:fpv monitor|diversity (?:monitor|receiver)|5(?:\.|\s*)8\s*ghz|"
                r"rf receiver|sma receiver|wireless video receiver)\b",
                identity,
            ))
            direct_analog_interface = bool(re.search(
                r"\b(?:cvbs|composite video|analog (?:input|output)|video (?:in|input|out|output)|"
                r"cam(?:era)? input)\b",
                identity,
            ))
            if rf_video_endpoint and not direct_analog_interface:
                continue

        optional_only = bool(protocol_interfaces) and all(
            interface.get("optional") is True
            or interface.get("required") is False
            or interface.get("required_for_operation") is False
            for interface in protocol_interfaces
        )
        if optional_only and not connected:
            continue
        if protocol == "uart" and not connected and not _uart_declares_operating_link(component):
            # Do not turn a product capability or broad legacy "UART" label into
            # a build blocker when the actual operating path uses USB or another
            # represented transport.
            continue
        if protocol == "usb" and not connected:
            # A legacy board interface named only "USB"/"USB-C" is normally
            # a configuration/programming port.  Do not require D+/D-/VBUS/GND
            # unless the architecture actually connects USB or explicitly
            # marks USB data as required for normal operation.
            explicitly_required_usb = bool(
                component.get("usb_data") is True
                or component.get("usb_required") is True
                or any(
                    interface.get("protocol") == "usb"
                    and interface.get("required") is True
                    and interface.get("required_for_operation") is True
                    and interface.get("optional") is not True
                    and "legacy" not in token(interface.get("source") or "")
                    and any(
                        marker in token(
                            interface.get("source_of_truth")
                            or interface.get("source")
                            or ""
                        )
                        for marker in ("explicit", "datasheet", "manual", "verified", "user")
                    )
                    for interface in protocol_interfaces
                )
            )
            if not explicitly_required_usb:
                continue
        if declared or connected:
            participants.append(component)
    if protocol == "usb":
        participants = [
            component for component in participants
            if component.get("usb_role") not in {"power_only", "charging_only"}
            and (
                component.get("usb_data") is True
                or any(
                    interface.get("protocol") == "usb"
                    and (
                        interface.get("interface_kind") in {"data", "control"}
                        or set(interface.get("signal_roles") or []) & {"D+", "D-", "CC"}
                    )
                    for interface in component.get("typed_interfaces") or []
                )
            )
        ]
    return participants


def _protocol_edges(architecture: Mapping[str, Any], protocol: str, component_id: str = "") -> List[Mapping[str, Any]]:
    accepted_protocols = {protocol}
    if protocol == "pwm":
        accepted_protocols.update({"dshot", "oneshot", "multishot"})
    elif protocol == "uart":
        # Persisted projects and older canonical revisions may retain the
        # protocol-family name instead of the normalized transport. CRSF is
        # electrically a crossed asynchronous serial link, so it must be
        # evaluated by the UART invariants rather than appearing unconnected.
        accepted_protocols.update({"crsf", "crossfire", "crossfire_serial", "crossfire_shot"})
    edges = [
        connection for connection in _connections(architecture)
        if connection.get("protocol") in accepted_protocols
    ]
    if component_id:
        edges = [edge for edge in edges if component_id in {_endpoint(edge, True), _endpoint(edge, False)}]
    return edges


def _connected_roles(architecture: Mapping[str, Any], protocol: str, component_id: str) -> Set[str]:
    """Return protocol roles observed on one component's side of each edge.

    Global edge roles are derived from both endpoints.  Using them unchanged
    makes one TX->RX conductor look like a complete bidirectional UART at both
    devices.  Endpoint-local pins and interfaces are authoritative; only
    symmetric bus roles fall back to the edge-wide role set.
    """
    roles: Set[str] = set()
    edges = _protocol_edges(architecture, protocol, component_id)
    components = _component_map(architecture)
    component = components.get(component_id, {})
    interfaces = {
        str(interface.get("id") or ""): interface
        for interface in component.get("typed_interfaces") or []
        if interface.get("id")
    }
    asymmetric_roles = {"TX", "RX", "TXCAN", "RXCAN", "MOSI", "MISO"}
    for edge in edges:
        source_side = _endpoint(edge, True) == component_id
        pin = (
            edge.get("source_pin" if source_side else "target_pin")
            or edge.get("from_pin" if source_side else "to_pin")
            or edge.get("source_terminal" if source_side else "target_terminal")
            or edge.get("from_terminal" if source_side else "to_terminal")
        )
        endpoint_role = (
            edge.get("source_signal_role" if source_side else "target_signal_role")
            or edge.get("from_signal_role" if source_side else "to_signal_role")
        )
        interface_id = str(
            edge.get("source_interface_id" if source_side else "target_interface_id")
            or edge.get("from_interface_id" if source_side else "to_interface_id")
            or ""
        )
        interface = interfaces.get(interface_id, {})
        local_roles = set(extract_signal_roles(
            pin, endpoint_role, interface.get("signal_role"),
            interface.get("signal_roles"), interface.get("pins"),
            interface.get("name"), interface.get("pin"),
            protocol=protocol,
        ))
        # Endpoint-local typed roles are authoritative for asymmetric UART
        # direction. Names such as RX_TX / RX_RX describe receiver-owned pins
        # and contain both lexical tokens, so raw text alone can make one wire
        # look bidirectional. Preserve non-direction roles, but replace TX/RX
        # with the explicit normalized interface/endpoint declaration whenever
        # one exists. This is generic to UART endpoints and does not depend on
        # any component ID or product family.
        if protocol == "uart":
            explicit_uart_roles = set(extract_signal_roles(
                endpoint_role, interface.get("signal_role"),
                interface.get("signal_roles"), protocol="uart",
            )) & {"TX", "RX"}
            if explicit_uart_roles:
                local_roles.difference_update({"TX", "RX"})
                local_roles.update(explicit_uart_roles)

        # Some saved canonical revisions retain only the opposite endpoint's
        # physical terminal after projection. For an explicit UART/CRSF edge,
        # a known peer TX establishes this endpoint as RX (and vice versa).
        # This is deliberately limited to a single unambiguous peer role so a
        # real TX-to-TX or RX-to-RX wiring error is never hidden.
        transparent_translator = bool(
            "level_shifter" in _caps(component)
            or re.search(
                r"\b(?:level shifter|level translator|logic translator|voltage translator|txb\s*0*10\d{2}|txs\s*0*10\d{2})\b",
                component_text(component),
            )
        )
        if protocol == "uart" and not transparent_translator and not (local_roles & asymmetric_roles):
            peer_pin = (
                edge.get("target_pin" if source_side else "source_pin")
                or edge.get("to_pin" if source_side else "from_pin")
                or edge.get("target_terminal" if source_side else "source_terminal")
                or edge.get("to_terminal" if source_side else "from_terminal")
            )
            peer_role = (
                edge.get("target_signal_role" if source_side else "source_signal_role")
                or edge.get("to_signal_role" if source_side else "from_signal_role")
            )
            peer_roles = set(extract_signal_roles(peer_pin, peer_role, protocol="uart"))
            if peer_roles == {"TX"}:
                local_roles.add("RX")
            elif peer_roles == {"RX"}:
                local_roles.add("TX")

        roles.update(local_roles)
        edge_roles = set(edge.get("signal_roles") or [])
        roles.update(edge_roles - asymmetric_roles)
        # A canonical SPI relationship may intentionally represent the whole
        # bus as one composite edge while retaining SCK as the visual anchor
        # pin. In that case ``signal_roles`` / ``member_wires`` are the
        # authoritative conductor inventory. Do not discard MOSI/MISO merely
        # because those asymmetric roles are not repeated in the anchor pin.
        # Limiting this to an explicit composite bundle avoids treating a
        # malformed one-conductor SPI edge as a complete bus.
        if protocol == "spi" and (
            edge.get("composite_protocol_bundle") is True
            or len(set(edge.get("member_wires") or [])) > 1
            or len(edge_roles) > 1
        ):
            roles.update(edge_roles)
            roles.update(extract_signal_roles(edge.get("member_wires"), protocol="spi"))
        if not pin and not endpoint_role and not interface:
            roles.update(edge_roles)
    if protocol == "pwm" and edges:
        # DShot/OneShot/MultiShot are digital motor-control protocols.  They
        # satisfy the driver's control-path requirement even when the model did
        # not spell the generic signal role as literal PWM.
        roles.add("PWM")
    return roles


def _protocol_evidence(protocol: str) -> EvidenceCollector:
    def collect(architecture: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "participant_ids": [component.get("id") for component in _protocol_participants(architecture, protocol)],
            "connection_ids": [edge.get("id") for edge in _protocol_edges(architecture, protocol)],
        }
    collect.__name__ = f"{protocol}_evidence"
    return collect


def _protocol_applicable(protocol: str) -> Applicability:
    def applies(architecture: Mapping[str, Any]) -> bool:
        return bool(_protocol_participants(architecture, protocol) or _protocol_edges(architecture, protocol))
    applies.__name__ = f"{protocol}_applicable"
    return applies


def _protocol_hosts(participants: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    hosts = [component for component in participants if "protocol_host" in _caps(component)]
    if hosts:
        return hosts
    directed = []
    for component in participants:
        interfaces = component.get("typed_interfaces") or []
        if any(interface.get("direction") == "output" for interface in interfaces):
            directed.append(component)
    return directed[:1]


def validate_spi(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    participants = _protocol_participants(architecture, "spi")
    host_ids = {str(component.get("id")) for component in _protocol_hosts(participants)}
    devices = [component for component in participants if str(component.get("id")) not in host_ids]
    for device in devices:
        device_id = str(device.get("id"))
        roles = _connected_roles(architecture, "spi", device_id)
        requirements = device.get("spi_required_signals") or device.get("required_signals")
        if isinstance(requirements, str):
            requirements = [requirements]
        if not requirements:
            interface_directions = {
                token(interface.get("direction"))
                for interface in device.get("typed_interfaces") or []
                if interface.get("protocol") == "spi"
            }
            requirements = ["SCK", "CS"]
            if interface_directions != {"output"}:
                requirements.append("MOSI")
            if interface_directions != {"input"}:
                requirements.append("MISO")
            if re.search(r"\b(?:micro\s*sd|sd card|storage)\b", component_text(device)):
                requirements = ["SCK", "MOSI", "MISO", "CS"]
        for signal in dict.fromkeys(str(value).upper() for value in requirements):
            if signal not in roles:
                issues.append(_issue(
                    f"SPI.MISSING_{signal}", "structural_blocker", "protocol_spi",
                    "component", device_id,
                    f"SPI device {device.get('label') or device_id} has no connected {signal} signal.",
                    required_fields=[signal.lower() + "_connection"],
                    evidence=[{"connected_signals": sorted(roles), "host_ids": sorted(host_ids)}],
                    repairability="constrained_llm",
                    affected_ids=[device_id, *sorted(host_ids)],
                    connection_ids=[str(edge.get("id")) for edge in _protocol_edges(architecture, "spi", device_id)],
                ))
    chip_selects: Dict[Tuple[str, str], List[str]] = {}
    for device in devices:
        device_id = str(device.get("id"))
        for edge in _protocol_edges(architecture, "spi", device_id):
            if "CS" not in set(edge.get("signal_roles") or []):
                continue
            bus = str(edge.get("bus_id") or "spi_default")
            cs_value = str(edge.get("chip_select_id") or edge.get("cs_id") or "")
            if not cs_value and set(edge.get("signal_roles") or []) == {"CS"}:
                host_side = _endpoint(edge, True) in host_ids
                host_pin = str(edge.get("source_pin" if host_side else "target_pin") or "")
                net_id = str(edge.get("net_id") or "")
                host_interface = str(
                    edge.get("source_interface_id" if host_side else "target_interface_id") or ""
                )
                # A distinct CS net is stronger evidence than a generic
                # normalization placeholder such as ``unspecified data
                # interface``.  Explicit duplicate-CS mutations still share
                # the same net and therefore remain blockers.
                cs_value = (
                    host_pin
                    or (net_id if net_id and net_id != bus else "")
                    or host_interface
                )
            if cs_value:
                chip_selects.setdefault((bus, token(cs_value)), []).append(device_id)
    for (bus, cs_value), device_ids in chip_selects.items():
        unique_devices = list(dict.fromkeys(device_ids))
        if len(unique_devices) > 1:
            issues.append(_issue(
                "SPI.DUPLICATE_CS", "structural_blocker", "protocol_spi", "bus", bus,
                f"SPI bus {bus} assigns chip-select {cs_value} to multiple independently selected devices.",
                required_fields=["unique_chip_select"],
                evidence=[{"chip_select": cs_value, "device_ids": unique_devices}],
                repairability="constrained_llm", affected_ids=unique_devices, net_ids=[bus],
            ))
    return issues


def validate_i2c(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    participants = _protocol_participants(architecture, "i2c")
    host_ids = {str(component.get("id")) for component in _protocol_hosts(participants)}
    devices = [component for component in participants if str(component.get("id")) not in host_ids]
    for device in devices:
        device_id = str(device.get("id"))
        roles = _connected_roles(architecture, "i2c", device_id)
        for signal in ("SDA", "SCL"):
            if signal not in roles:
                issues.append(_issue(
                    f"I2C.MISSING_{signal}", "structural_blocker", "protocol_i2c",
                    "component", device_id,
                    f"I2C device {device.get('label') or device_id} has no connected {signal} line.",
                    required_fields=[signal.lower() + "_connection"],
                    evidence=[{"connected_signals": sorted(roles), "host_ids": sorted(host_ids)}],
                    repairability="constrained_llm", affected_ids=[device_id, *sorted(host_ids)],
                ))
    provider_ids = []
    explicit_missing = architecture.get("i2c_pullups_provided") is False
    for component in _components(architecture):
        text = component_text(component)
        interfaces = component.get("typed_interfaces") or []
        provides = component.get("pullups_provided") is True or bool(re.search(r"\bpull[ -]?ups?\b", text))
        provides = provides or any(
            any("pullup" in token(value) or "pull up" in token(value) for value in (interface.get("support_requirements") or []))
            for interface in interfaces
        )
        if provides:
            provider_ids.append(str(component.get("id")))
        explicit_missing = explicit_missing or component.get("pullups_provided") is False
    if participants and not provider_ids:
        severity = "structural_blocker" if explicit_missing or architecture.get("i2c_pullups_required") is True else "verification"
        issues.append(_issue(
            "I2C.MISSING_PULLUPS" if severity == "structural_blocker" else "I2C.PULLUPS_UNKNOWN",
            severity, "protocol_i2c", "bus", "i2c_bus",
            "The I2C bus has no confirmed SDA/SCL pull-up provision.",
            required_fields=["pullup_resistors_or_module_pullups"],
            evidence=[{"participant_ids": [component.get("id") for component in participants]}],
            repairability="needs_lookup" if severity == "verification" else "constrained_llm",
            affected_ids=[str(component.get("id")) for component in participants],
        ))
    addresses: Dict[Tuple[str, str], List[str]] = {}
    for component in devices:
        address = component.get("i2c_address") or (component.get("protocol_metadata") or {}).get("i2c_address")
        if address in (None, ""):
            continue
        component_id = str(component.get("id"))
        buses = {
            str(edge.get("bus_id") or "i2c_default")
            for edge in _protocol_edges(architecture, "i2c", component_id)
        } or {"i2c_default"}
        for bus in buses:
            addresses.setdefault((bus, str(address).lower()), []).append(component_id)
    for (bus, address), device_ids in addresses.items():
        if len(set(device_ids)) > 1:
            issues.append(_issue(
                "I2C.ADDRESS_COLLISION", "structural_blocker", "protocol_i2c", "bus", bus,
                f"I2C address {address} is assigned to multiple devices on bus {bus}.",
                required_fields=["unique_i2c_address_or_mux"],
                evidence=[{"device_ids": list(dict.fromkeys(device_ids)), "address": address}],
                repairability="constrained_llm", affected_ids=list(dict.fromkeys(device_ids)), net_ids=[bus],
            ))
    return issues


def _uart_allows_single_direction(
    component: Mapping[str, Any],
    edges: Sequence[Mapping[str, Any]],
) -> bool:
    """Return whether structured evidence declares a non-full-duplex UART link."""
    component_modes = {
        token(value)
        for value in (
            component.get("uart_mode"), component.get("link_mode"),
            component.get("duplex"), component.get("communication_mode"),
        )
        if value not in (None, "")
    }
    # An explicit canonical full-duplex contract cannot be weakened by one
    # incomplete edge that happens to be labeled simplex. This preserves real
    # crossed-TX/RX validation for verified camera UARTs and CRSF/ExpressLRS.
    if component_modes & {"full duplex", "full_duplex", "full-duplex", "bidirectional", "two way", "two-way"}:
        return False
    modes = set(component_modes)
    modes.update(token(edge.get("link_mode")) for edge in edges if edge.get("link_mode"))
    structured_intent = token(" ".join(
        str(value or "")
        for value in (
            component.get("description"), component.get("role"), component.get("notes"),
            *(component.get("assumptions") or []), *(component.get("constraints") or []),
        )
    ))
    if re.search(r"\b(?:simplex|one[ -]?way|unidirectional|tx[ -]?only|transmit[ -]?only|rx[ -]?only|receive[ -]?only)\b", structured_intent):
        return True
    simplex_modes = {
        "simplex", "simplex tx", "simplex_tx", "simplex rx", "simplex_rx",
        "single wire", "single_wire", "one wire", "half duplex", "half_duplex",
        "tx only", "rx only", "transmit only", "receive only",
    }
    if modes & simplex_modes:
        return True
    if edges and all(
        token(edge.get("classification") or edge.get("connection_kind")) == "control"
        for edge in edges
    ):
        return True
    protocol_interfaces = [
        interface for interface in component.get("typed_interfaces") or []
        if interface.get("protocol") == "uart"
    ]
    if protocol_interfaces:
        declared_roles: Set[str] = set()
        for interface in protocol_interfaces:
            declared_roles.update(
                set(interface.get("signal_roles") or [])
                or set(extract_signal_roles(
                    interface.get("signal_role"), interface.get("name"),
                    interface.get("pin"), interface.get("id"), protocol="uart",
                ))
            )
        # A component with separate TX and RX interfaces is conventional
        # full-duplex UART, not two independent simplex declarations.  Only a
        # component whose entire UART surface exposes one direction may be
        # inferred simplex from interface structure alone.
        declared_roles &= {"TX", "RX"}
        directions = {
            token(interface.get("direction"))
            for interface in protocol_interfaces
            if token(interface.get("direction"))
        }
        if declared_roles in ({"TX"}, {"RX"}) and all(
            token(interface.get("direction")) in {"input", "output"}
            for interface in protocol_interfaces
        ):
            return True
        if directions in ({"input"}, {"output"}):
            return True
    return False


def _transparent_uart_translator_complete(
    architecture: Mapping[str, Any],
    component: Mapping[str, Any],
) -> bool:
    """Return true when a transparent level translator bridges both UART directions.

    Translator channel terminals such as A1/B1 do not intrinsically mean TX or
    RX.  Their role is established by the peer connected to each side.  Treat a
    full-duplex translator as complete when two distinct physical channels each
    bridge one TX endpoint to one RX endpoint.
    """
    component_id = str(component.get("id") or "")
    if not component_id:
        return False
    if "level_shifter" not in _caps(component) and not re.search(
        r"\b(?:level shifter|level translator|logic translator|voltage translator|txb\s*0*10\d{2}|txs\s*0*10\d{2})\b",
        component_text(component),
    ):
        return False

    channel_roles: Dict[str, Set[str]] = {}
    for edge in _protocol_edges(architecture, "uart", component_id):
        source_side = _endpoint(edge, True) == component_id
        local_pin = str(
            edge.get("source_pin" if source_side else "target_pin")
            or edge.get("from_pin" if source_side else "to_pin")
            or edge.get("source_terminal" if source_side else "target_terminal")
            or edge.get("from_terminal" if source_side else "to_terminal")
            or ""
        )
        normalized_pin = re.sub(r"[^A-Z0-9]+", "", local_pin.upper())
        match = re.fullmatch(r"(?:A|B|LV|HV|L|H|LOW|HIGH)([1-8])", normalized_pin)
        if not match:
            continue
        channel = match.group(1)
        peer_pin = (
            edge.get("target_pin" if source_side else "source_pin")
            or edge.get("to_pin" if source_side else "from_pin")
            or edge.get("target_terminal" if source_side else "source_terminal")
            or edge.get("to_terminal" if source_side else "from_terminal")
        )
        peer_role = (
            edge.get("target_signal_role" if source_side else "source_signal_role")
            or edge.get("to_signal_role" if source_side else "from_signal_role")
        )
        peer_roles = set(extract_signal_roles(peer_pin, peer_role, protocol="uart"))
        channel_roles.setdefault(channel, set()).update(peer_roles & {"TX", "RX"})

    complete_channels = [
        channel for channel, roles in channel_roles.items()
        if {"TX", "RX"}.issubset(roles)
    ]
    return len(complete_channels) >= 2


def validate_uart(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    participants = _protocol_participants(architecture, "uart")
    for edge in _protocol_edges(architecture, "uart"):
        source_roles = set(extract_signal_roles(
            edge.get("source_pin"), edge.get("from_pin"),
            edge.get("source_terminal"), edge.get("from_terminal"),
            edge.get("source_signal_role"), edge.get("from_signal_role"), protocol="uart"
        ))
        target_roles = set(extract_signal_roles(
            edge.get("target_pin"), edge.get("to_pin"),
            edge.get("target_terminal"), edge.get("to_terminal"),
            edge.get("target_signal_role"), edge.get("to_signal_role"), protocol="uart"
        ))
        # Bundled bidirectional UART/CRSF links are commonly emitted as
        # ``TX/RX -> RX/TX`` on one edge.  Both endpoints then legitimately
        # contain both roles.  Block only an unambiguous single TX-to-TX or
        # single RX-to-RX conductor.
        if (source_roles == {"TX"} and target_roles == {"TX"}) or (source_roles == {"RX"} and target_roles == {"RX"}):
            connection_id = str(edge.get("id"))
            issues.append(_issue(
                "UART.TX_TO_TX", "structural_blocker", "protocol_uart", "connection", connection_id,
                f"UART connection {connection_id} wires like-direction pins instead of crossing TX to RX.",
                required_fields=["tx_to_rx_connection"],
                evidence=[{"source_roles": sorted(source_roles), "target_roles": sorted(target_roles)}],
                repairability="constrained_llm",
                affected_ids=[_endpoint(edge, True), _endpoint(edge, False)], connection_ids=[connection_id],
            ))
    host_ids = {str(component.get("id")) for component in _protocol_hosts(participants)}
    for device in participants:
        device_id = str(device.get("id"))
        if device_id in host_ids:
            continue
        device_edges = _protocol_edges(architecture, "uart", device_id)
        roles = _connected_roles(architecture, "uart", device_id)
        if _uart_allows_single_direction(device, device_edges):
            continue
        if _transparent_uart_translator_complete(architecture, device):
            continue
        if not {"TX", "RX"}.issubset(roles):
            issues.append(_issue(
                "UART.MISSING_TX_RX", "structural_blocker", "protocol_uart", "component", device_id,
                f"Full-duplex UART device {device.get('label') or device_id} lacks a complete crossed TX/RX link.",
                required_fields=["tx_connection", "rx_connection"],
                evidence=[{
                    "connected_signals": sorted(roles),
                    "link_modes": sorted({str(edge.get('link_mode') or '') for edge in device_edges if edge.get('link_mode')}),
                }],
                repairability="constrained_llm", affected_ids=[device_id, *sorted(host_ids)],
            ))
    return issues


def _can_controller_is_hardware_receive_only(
    architecture: Mapping[str, Any],
    controller: Mapping[str, Any],
    linked: Sequence[Tuple[Mapping[str, Any], str]],
) -> bool:
    """Return true when CAN transmit is deliberately hardware-inhibited.

    A passive logger may legitimately connect only transceiver RXD to the MCU
    while tying TXD recessive through a resistor.  Requiring a controller TXCAN
    wire in that topology would defeat the receive-only safety design.
    """
    architecture_text = token(" ".join([
        str(architecture.get("title") or ""),
        str(architecture.get("summary") or ""),
        " ".join(str(value or "") for value in architecture.get("assumptions") or []),
        component_text(controller),
    ]))
    if not re.search(r"\b(?:receive[ -]?only|read[ -]?only|passive logger|listen[ -]?only|transmit inhibit|txd.*recessive)\b", architecture_text):
        return False
    component_map = _component_map(architecture)
    transceiver_ids = {peer_id for _, peer_id in linked}
    for transceiver_id in transceiver_ids:
        for edge in _protocol_edges(architecture, "can", transceiver_id):
            roles = set(edge.get("signal_roles") or []) | set(extract_signal_roles(
                edge.get("source_pin"), edge.get("target_pin"), edge.get("member_wires"), protocol="can"
            ))
            if "TXCAN" not in roles:
                continue
            peer_id = _peer(edge, transceiver_id)
            peer = component_map.get(peer_id, {})
            peer_caps = _caps(peer)
            peer_text = component_text(peer)
            if (
                "passive" in peer_caps
                or re.search(r"\b(?:pull[ -]?up|recessive|lock resistor|transmit inhibit)\b", peer_text)
            ):
                return True
    return False


def validate_can(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    participants = _protocol_participants(architecture, "can")
    controllers = [
        component for component in participants
        if _caps(component) & {"communication_controller", "protocol_host"}
        and "physical_transceiver" not in _caps(component)
    ]
    transceivers = [component for component in participants if "physical_transceiver" in _caps(component)]
    component_map = _component_map(architecture)
    for controller in controllers:
        controller_id = str(controller.get("id"))
        if "physical_transceiver" in _caps(controller):
            continue
        linked = []
        # Prefer explicit CAN protocol edges, but also accept an incident TWAI
        # TX/RX edge whose normalized signal role proves it is the controller-
        # transceiver link.  Some model responses omit protocol="can" while
        # still naming GPIOx TWAI_TX/TWAI_RX and TXD/RXD correctly.
        candidate_edges = list(_protocol_edges(architecture, "can", controller_id))
        seen_edge_ids = {str(edge.get("id") or "") for edge in candidate_edges}
        for edge in _incident(architecture, controller_id):
            roles = set(edge.get("signal_roles") or []) | set(extract_signal_roles(
                edge.get("source_pin"), edge.get("target_pin"), edge.get("member_wires"),
                edge.get("label"), edge.get("interface"), protocol="can",
            ))
            if roles & {"TXCAN", "RXCAN"} and str(edge.get("id") or "") not in seen_edge_ids:
                candidate_edges.append(edge)
                seen_edge_ids.add(str(edge.get("id") or ""))
        for edge in candidate_edges:
            peer_id = _peer(edge, controller_id)
            if "physical_transceiver" in _caps(component_map.get(peer_id, {})):
                linked.append((edge, peer_id))
        if not linked:
            issues.append(_issue(
                "CAN.MISSING_CONTROLLER_TRANSCEIVER", "structural_blocker", "protocol_can",
                "component", controller_id,
                f"CAN controller {controller.get('label') or controller_id} is not connected to a physical CAN transceiver.",
                required_fields=["can_transceiver_connection"],
                evidence=[{"transceiver_ids": [item.get("id") for item in transceivers]}],
                repairability="constrained_llm", affected_ids=[controller_id],
            ))
            continue
        roles = {
            role
            for edge, _ in linked
            for role in (
                set(edge.get("signal_roles") or [])
                | set(extract_signal_roles(
                    edge.get("source_pin"), edge.get("target_pin"), edge.get("member_wires"),
                    edge.get("label"), edge.get("interface"), protocol="can",
                ))
            )
        }
        receive_only = _can_controller_is_hardware_receive_only(architecture, controller, linked)
        for signal, rule_id in (("TXCAN", "CAN.MISSING_TX"), ("RXCAN", "CAN.MISSING_RX")):
            if signal == "TXCAN" and receive_only:
                continue
            if signal not in roles:
                issues.append(_issue(
                    rule_id, "structural_blocker", "protocol_can", "component", controller_id,
                    f"CAN controller/transceiver link for {controller.get('label') or controller_id} lacks {signal}.",
                    required_fields=[signal.lower() + "_connection"],
                    evidence=[{"connected_signals": sorted(roles)}],
                    repairability="constrained_llm",
                    affected_ids=[controller_id, *(peer for _, peer in linked)],
                    connection_ids=[str(edge.get("id")) for edge, _ in linked],
                ))
    for transceiver in transceivers:
        transceiver_id = str(transceiver.get("id"))
        roles = _connected_roles(architecture, "can", transceiver_id)
        for signal in ("CANH", "CANL"):
            if signal not in roles:
                issues.append(_issue(
                    f"CAN.MISSING_{signal}", "structural_blocker", "protocol_can",
                    "component", transceiver_id,
                    f"CAN transceiver {transceiver.get('label') or transceiver_id} does not connect {signal} to the physical bus/connector.",
                    required_fields=[signal.lower() + "_connection"],
                    evidence=[{"connected_signals": sorted(roles)}],
                    repairability="constrained_llm", affected_ids=[transceiver_id],
                ))
    return issues


def validate_rs485(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    participants = _protocol_participants(architecture, "rs485")
    transceivers = [
        component for component in participants
        if "physical_transceiver" in _caps(component) or "transceiver" in component_text(component)
    ]
    for transceiver in transceivers:
        component_id = str(transceiver.get("id"))
        roles = _connected_roles(architecture, "rs485", component_id)
        if not {"A", "B"}.issubset(roles):
            issues.append(_issue(
                "RS485.MISSING_PAIR", "structural_blocker", "protocol_rs485", "component", component_id,
                f"RS-485 transceiver {transceiver.get('label') or component_id} lacks a complete A/B differential pair.",
                required_fields=["a_connection", "b_connection"],
                evidence=[{"connected_signals": sorted(roles)}],
                repairability="constrained_llm", affected_ids=[component_id],
            ))
        requires_direction = transceiver.get("requires_direction_control") is True or any(
            role in {"DE", "RE"}
            for interface in transceiver.get("typed_interfaces") or []
            for role in interface.get("signal_roles") or []
        )
        if requires_direction and not roles & {"DE", "RE"}:
            issues.append(_issue(
                "RS485.MISSING_DIRECTION_CONTROL", "structural_blocker", "protocol_rs485",
                "component", component_id,
                f"RS-485 transceiver {transceiver.get('label') or component_id} requires driver/receiver direction control.",
                required_fields=["direction_control_connection"],
                evidence=[{"connected_signals": sorted(roles)}],
                repairability="constrained_llm", affected_ids=[component_id],
            ))
    return issues


def _composite_usb_edge_roles(connection: Mapping[str, Any]) -> Set[str]:
    """Return the conductor quartet for an explicitly declared USB cable.

    A host/device USB cable is a standardized multi-conductor interconnect.
    Treating prose such as ``USB serial and power`` as UART or as a positive-
    only edge creates false USB and return-path blockers. This helper is
    intentionally strict and does not apply to data-only or self-powered links.
    """
    text = token(" ".join(str(connection.get(key) or "") for key in (
        "protocol", "label", "interface", "description", "wire",
        "from_pin", "to_pin", "source_pin", "target_pin", "member_wires",
    )))
    if not re.search(r"\busb\b", text):
        return set()
    if re.search(r"\b(?:data[ -]?only|no[ -]?vbus|self[ -]?powered usb)\b", text):
        return set()
    explicit_bundle = re.search(
        r"\b(?:usb host|usb device|host[ -]?device|composite usb|usb composite|"
        r"usb[ -]?[ac]|micro[ -]?usb|micro[ -]?b|usb cable|serial and power|"
        r"data and power|power and data|supplies .{0,40} carries)\b",
        text,
    )
    return {"VBUS", "GROUND", "D+", "D-"} if explicit_bundle else set()


def validate_usb(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    participants = _protocol_participants(architecture, "usb")
    for component in participants:
        component_id = str(component.get("id"))
        roles = _connected_roles(architecture, "usb", component_id)
        # VBUS/GND conductors are power edges and therefore may intentionally
        # have protocol="".  They still satisfy the USB endpoint contract.
        for edge in _incident(architecture, component_id):
            roles.update(extract_signal_roles(
                edge.get("source_pin"), edge.get("target_pin"),
                edge.get("label"), edge.get("interface"), edge.get("member_wires"),
                protocol="usb",
            ))
            roles.update(_composite_usb_edge_roles(edge))
        required = {"GROUND", "D+", "D-"}
        if component.get("usb_data_only") is not True and component.get("self_powered") is not True:
            required.add("VBUS")
        for signal in sorted(required - roles):
            suffix = {"D+": "DPLUS", "D-": "DMINUS", "GROUND": "GND"}.get(signal, signal)
            issues.append(_issue(
                f"USB.MISSING_{suffix}", "structural_blocker", "protocol_usb", "component", component_id,
                f"USB endpoint {component.get('label') or component_id} has no connected {signal} conductor.",
                required_fields=[slug(signal) + "_connection"],
                evidence=[{"connected_signals": sorted(roles)}],
                repairability="constrained_llm", affected_ids=[component_id],
            ))
        if re.search(r"\busb[ -]?c\b|\btype[ -]?c\b", component_text(component)) and "CC" not in roles:
            identity = component_text(component)
            caps = _caps(component)
            bare_type_c = bool(re.search(
                r"\b(?:bare receptacle|usb[ -]?c receptacle breakout|type[ -]?c breakout|custom pcb|"
                r"sink controller|source controller|pd controller|cc resistor)\b",
                identity,
            ))
            # Finished products and passive off-the-shelf cables contain their
            # CC implementation internally.  A bare receptacle never gets that
            # exemption merely because normalization also labeled it external.
            cc_implicit = bool(
                component.get("usb_cc_implicit") is True
                or (not bare_type_c and caps & {"external_interface", "self_powered"})
                or (
                    not bare_type_c
                    and caps & {"connector", "passive"}
                    and re.search(r"\b(?:cable|cord|adapter|dongle|plug|male|female)\b", identity)
                )
                or (not bare_type_c and re.search(r"\b(?:iphone|phone|tablet|laptop|computer|finished device|wall adapter|power bank)\b", identity))
            )
            if bare_type_c and not cc_implicit:
                issues.append(_issue(
                    "USB.MISSING_CC", "structural_blocker", "protocol_usb", "component", component_id,
                    f"USB-C endpoint {component.get('label') or component_id} has no represented CC configuration.",
                    required_fields=["cc_configuration"],
                    evidence=[{"connected_signals": sorted(roles)}],
                    repairability="constrained_llm", affected_ids=[component_id],
                ))
            elif not cc_implicit:
                issues.append(_issue(
                    "USB.CC_CONFIGURATION_UNVERIFIED", "verification", "protocol_usb", "component", component_id,
                    f"Confirm the USB-C CC/power-role implementation for {component.get('label') or component_id}.",
                    required_fields=["cc_configuration_or_standard_device_evidence"],
                    evidence=[{"connected_signals": sorted(roles)}],
                    repairability="needs_lookup", affected_ids=[component_id],
                ))
    return issues


def _control_analog_applicable(architecture: Mapping[str, Any]) -> bool:
    return any(
        protocol in {"pwm", "dshot", "oneshot", "multishot", "analog"}
        for component in _components(architecture) for protocol in _component_protocols(component)
    ) or any(
        connection.get("protocol") in {"pwm", "dshot", "oneshot", "multishot", "analog"}
        for connection in _connections(architecture)
    )


def _control_analog_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        protocol: _protocol_evidence(protocol)(architecture)
        for protocol in ("pwm", "analog")
    }


def validate_control_and_analog(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    for component in _protocol_participants(architecture, "pwm"):
        if "driver" not in _caps(component):
            continue
        component_id = str(component.get("id"))
        if "PWM" not in _connected_roles(architecture, "pwm", component_id):
            issues.append(_issue(
                "PWM.MISSING_CONTROL", "structural_blocker", "protocol_pwm", "component", component_id,
                f"PWM-controlled driver {component.get('label') or component_id} has no connected PWM control signal.",
                required_fields=["pwm_connection"], repairability="constrained_llm", affected_ids=[component_id],
            ))
    participants = _protocol_participants(architecture, "analog")
    hosts = {str(component.get("id")) for component in _protocol_hosts(participants)}
    for component in participants:
        component_id = str(component.get("id"))
        if component_id in hosts:
            continue
        if "passive" in _caps(component):
            continue
        if "ANALOG" not in _connected_roles(architecture, "analog", component_id):
            issues.append(_issue(
                "ANALOG.MISSING_SIGNAL", "structural_blocker", "protocol_analog", "component", component_id,
                f"Analog source {component.get('label') or component_id} has no represented signal path to an analog input.",
                required_fields=["analog_signal_connection"], repairability="constrained_llm",
                affected_ids=[component_id, *sorted(hosts)],
            ))
        if component.get("output_range_v") is None and component.get("analog_output_range_v") is None:
            issues.append(_issue(
                "ANALOG.RANGE_UNKNOWN", "verification", "protocol_analog", "component", component_id,
                f"Confirm the analog output range and receiving input range for {component.get('label') or component_id}.",
                required_fields=["output_range_v", "input_range_v"], repairability="needs_lookup",
                affected_ids=[component_id],
            ))
    return issues


def _domain_applicable(architecture: Mapping[str, Any]) -> bool:
    text = " ".join(component_text(component) for component in _components(architecture))
    return bool(
        re.search(r"\b(?:audio|speaker|microphone|led|wireless|rf|antenna|termination resistor)\b", text)
        or any(
            component.get("requires_current_limiting") is True
            or _caps(component) & {"audio_source", "audio_amplifier", "rf_transceiver", "antenna", "led_current_limiting"}
            for component in _components(architecture)
        )
    )


def _domain_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "components": {str(component.get("id")): sorted(_caps(component)) for component in _components(architecture)},
        "connections": {str(edge.get("id")): edge.get("classification") for edge in _connections(architecture)},
    }


def validate_domain_paths(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    components = _components(architecture)
    component_map = _component_map(architecture)
    audio_sources = [component for component in components if _live_required(component) and "audio_source" in _caps(component)]
    amplifiers = [component for component in components if _live_required(component) and "audio_amplifier" in _caps(component)]
    speakers = [component for component in components if _live_required(component) and "actuator" in _caps(component) and re.search(r"\b(?:speaker|headphone|transducer)\b", component_text(component))]
    if amplifiers:
        audio_graph = _adjacency(
            architecture,
            lambda edge: edge.get("protocol") in {"audio", "analog_audio"}
            or "AUDIO" in set(edge.get("signal_roles") or []),
        )
        for amplifier in amplifiers:
            amplifier_id = str(amplifier.get("id"))
            peers = {_peer(edge, amplifier_id) for edge in _incident(architecture, amplifier_id)}
            audio_reachable = _reachable(audio_graph, [amplifier_id])
            if audio_sources and not any(str(source.get("id")) in audio_reachable for source in audio_sources):
                issues.append(_issue(
                    "AUDIO.MISSING_SOURCE", "structural_blocker", "audio_path", "component", amplifier_id,
                    f"Audio amplifier {amplifier.get('label') or amplifier_id} has no connected audio source/input stage.",
                    required_fields=["audio_input_connection"], repairability="constrained_llm",
                    affected_ids=[amplifier_id],
                ))
            if speakers and not any(str(speaker.get("id")) in peers for speaker in speakers):
                issues.append(_issue(
                    "AUDIO.MISSING_LOAD", "structural_blocker", "audio_path", "component", amplifier_id,
                    f"Audio amplifier {amplifier.get('label') or amplifier_id} has no output connection to a speaker/headphone load.",
                    required_fields=["audio_output_connection"], repairability="constrained_llm",
                    affected_ids=[amplifier_id],
                ))
    for component in components:
        component_id = str(component.get("id"))
        text = component_text(component)
        if _live_required(component) and re.search(r"\bled\b", text) and component.get("requires_current_limiting") is True:
            peers = [component_map.get(_peer(edge, component_id), {}) for edge in _incident(architecture, component_id)]
            if not any("led_current_limiting" in _caps(peer) for peer in peers) and "led_current_limiting" not in _caps(component):
                issues.append(_issue(
                    "LED.MISSING_CURRENT_LIMITING", "structural_blocker", "led_path", "component", component_id,
                    f"LED load {component.get('label') or component_id} requires current limiting but none is represented.",
                    required_fields=["current_limiting"], repairability="constrained_llm", affected_ids=[component_id],
                ))
    for edge in _connections(architecture):
        source, target = component_map.get(_endpoint(edge, True), {}), component_map.get(_endpoint(edge, False), {})
        air_link = (
            edge.get("signal_role") == "air_link"
            or edge.get("bus_id") == "wireless_link"
            or "rf_transceiver" in _caps(source)
            or "rf_transceiver" in _caps(target)
        )
        if air_link and edge.get("conductive") is True:
            issues.append(_issue(
                "RF.CONDUCTIVE_AIR_LINK", "structural_blocker", "rf_path", "connection", str(edge.get("id")),
                f"RF link {edge.get('id')} is represented as an electrical wire rather than a logical air link.",
                required_fields=["rf_connection_classification"], repairability="deterministic",
                affected_ids=[_endpoint(edge, True), _endpoint(edge, False)], connection_ids=[str(edge.get("id"))],
            ))
    for component in components:
        if "passive" not in _caps(component) or not re.search(r"\b(?:termination|resistor)\b", component_text(component)):
            continue
        component_id = str(component.get("id"))
        across = component.get("across_nets") or []
        incident_nets = {
            str(edge.get("net_id")) for edge in _incident(architecture, component_id) if edge.get("net_id")
        }
        if across and len(set(across)) != 2 or (not across and len(incident_nets & {"CANH", "CANL", "canh", "canl"}) == 1):
            issues.append(_issue(
                "PASSIVE.ACROSS_NET_INCOMPLETE", "structural_blocker", "passive_topology",
                "component", component_id,
                f"Two-terminal passive {component.get('label') or component_id} does not span two explicit endpoint nets.",
                required_fields=["across_nets"], evidence=[{"incident_nets": sorted(incident_nets), "across_nets": across}],
                repairability="deterministic", affected_ids=[component_id], net_ids=sorted(incident_nets),
            ))
    return issues


def _workflow_applicable(architecture: Mapping[str, Any]) -> bool:
    return bool(
        architecture.get("workflow_steps")
        or architecture.get("validation_requirements")
        or architecture.get("build_time_tests")
    )


def _workflow_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "workflow_steps": architecture.get("workflow_steps") or [],
        "validation_requirements": architecture.get("validation_requirements") or [],
        "build_time_tests": architecture.get("build_time_tests") or [],
    }


_PHYSICAL_TEST_PATTERN = re.compile(
    r"\b(?:measure|measurement|test|continuity|calibrat|probe|meter|oscilloscope|record(?:ed)? voltage|verify voltage|check current|smoke test|first power)\b",
    flags=re.IGNORECASE,
)


def _test_text(item: Any) -> str:
    if isinstance(item, Mapping):
        return " ".join(str(item.get(key) or "") for key in ("id", "title", "action", "description", "requirement", "test", "notes"))
    return str(item or "")


def _has_recorded_test_evidence(item: Mapping[str, Any]) -> bool:
    return bool(
        item.get("measurement_value") not in (None, "")
        or item.get("measured_value") not in (None, "")
        or item.get("recorded_result") not in (None, "")
        or item.get("completed_by_user") is True and item.get("evidence")
    )


def validate_workflow_tests(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    seen: Set[Tuple[str, str]] = set()
    collections = (
        ("workflow_steps", "BUILD_TEST.PENDING"),
        ("build_time_tests", "BUILD_TEST.PENDING"),
        ("validation_requirements", "WORKFLOW.TEST_UNVERIFIED"),
    )
    for collection, rule_id in collections:
        for index, raw in enumerate(architecture.get(collection) or []):
            item = dict(raw) if isinstance(raw, Mapping) else {"description": str(raw)}
            text = _test_text(item)
            if not _PHYSICAL_TEST_PATTERN.search(text):
                continue
            if _has_recorded_test_evidence(item):
                continue
            subject_id = str(item.get("id") or f"{collection}_{index + 1}")
            semantic_parts = list(dict.fromkeys(
                str(item.get(field) or "").strip()
                for field in ("title", "action", "description", "requirement", "test", "notes")
                if str(item.get(field) or "").strip()
            ))
            semantic_text = " ".join(semantic_parts)
            key = (rule_id, slug(semantic_text or text))
            if key in seen:
                continue
            seen.add(key)
            issues.append(_issue(
                rule_id, "build_time_test", "build_time_test", "workflow_step", subject_id,
                f"Pending build-time action: {text.strip()}",
                required_fields=["recorded_measurement_or_result"],
                evidence=[{"declared_status": item.get("status"), "recorded_evidence": item.get("evidence")}],
                repairability="needs_build_test",
                affected_ids=[str(value) for value in (item.get("component_ids") or [])],
            ))
    return issues


def _support_applicable(architecture: Mapping[str, Any]) -> bool:
    return any(component.get("support_only") or component.get("tool") for component in _components(architecture)) or any(
        record.get("rule") == "REPAIR.REMOVE_SUPPORT_EDGE" for record in architecture.get("repair_log") or []
    )


def _support_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "support_component_ids": [component.get("id") for component in _components(architecture) if component.get("support_only") or component.get("tool")],
        "support_connection_ids": [edge.get("id") for edge in architecture.get("support_connections") or []],
    }


def validate_support_semantics(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    for component in _components(architecture):
        if not (component.get("support_only") or component.get("tool")):
            continue
        component_id = str(component.get("id"))
        issues.append(_issue(
            "LIVE_GRAPH.SUPPORT_COMPONENT", "informational", "support", "component", component_id,
            f"{component.get('label') or component_id} is retained for BOM/workflow context but excluded from the live electrical graph.",
            evidence=[{"capabilities": component.get("capabilities") or []}],
            repairability="deterministic", affected_ids=[component_id],
        ))
    removed = [record for record in architecture.get("repair_log") or [] if record.get("rule") == "REPAIR.REMOVE_SUPPORT_EDGE"]
    if removed:
        issues.append(_issue(
            "TOOL_IN_LIVE_GRAPH", "informational", "support", "architecture", "architecture",
            "Tool/support connections were removed from the permanent operating graph.",
            evidence=removed, repairability="deterministic",
            connection_ids=[str(record.get("subject_id")) for record in removed],
        ))
    return issues


def _part_verification_applicable(architecture: Mapping[str, Any]) -> bool:
    return bool(architecture.get("materials") or architecture.get("components"))


def _part_verification_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "material_ids": [material.get("id") for material in architecture.get("materials") or []],
        "component_ids": [component.get("id") for component in _components(architecture)],
    }


def validate_part_facts(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    material_by_id = {
        str(material.get("id")): material for material in architecture.get("materials") or [] if isinstance(material, Mapping)
    }
    for component in _components(architecture):
        if not _live_required(component):
            continue
        component_id = str(component.get("id"))
        material = material_by_id.get(str(component.get("part_id")), {})
        uncertainties = list(component.get("uncertainties") or component.get("uncertainty") or [])
        required_fields = list(component.get("verification_required_fields") or [])
        selected_identity = component.get("exact_part") or material.get("exact_part")
        generic_identity = not selected_identity and bool(required_fields or uncertainties or component.get("exact_part_required"))
        if generic_identity:
            issues.append(_issue(
                "VERIFICATION.PART_FACT_UNKNOWN", "verification", "component_verification",
                "component", component_id,
                f"Confirm the exact selected-part facts required for {component.get('label') or component_id}.",
                required_fields=required_fields or ["exact_part", "pinout", "ratings"],
                evidence=uncertainties,
                repairability="needs_lookup", affected_ids=[component_id],
            ))
    return issues


def _safety_applicable(architecture: Mapping[str, Any]) -> bool:
    return any(
        _caps(component) & {"inductive_load", "battery_charger"}
        or re.search(r"\b(?:mains|automotive|vehicle battery|heater)\b", component_text(component))
        for component in _components(architecture)
    )


def _safety_evidence(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {str(component.get("id")): component_text(component) for component in _components(architecture)}


def _connection_text(connection: Mapping[str, Any]) -> str:
    return " ".join(
        str(connection.get(key) or "")
        for key in (
            "id", "label", "interface", "description", "wire", "wire_kind",
            "kind", "connection_kind", "classification", "from_pin", "to_pin",
        )
    ).lower()


def _inductive_suppression_is_integrated(
    architecture: Mapping[str, Any],
    component: Mapping[str, Any],
) -> bool:
    component_id = str(component.get("id") or "")
    text = component_text(component)
    if re.search(r"\b(?:brushless|bldc|three[ -]?phase)\b", text):
        # BLDC phase suppression/commutation is part of the ESC or motor driver;
        # a discrete flyback diode across the motor is not the correct remedy.
        return any(
            _endpoint(connection, False) == component_id
            and re.search(
                r"\b(?:esc|electronic speed controller|motor driver|h[ -]?bridge|three[ -]?phase driver)\b",
                component_text(next((item for item in _components(architecture) if str(item.get("id")) == _endpoint(connection, True)), {}))
                + " " + _connection_text(connection),
            )
            for connection in _connections(architecture)
        )
    return any(
        _endpoint(connection, False) == component_id
        and (
            "driver" in _caps(next((item for item in _components(architecture) if str(item.get("id")) == _endpoint(connection, True)), {}))
            or re.search(
                r"\b(?:motor driver|relay driver|solenoid driver|h[ -]?bridge|integrated clamp|flyback|freewheel|snubber)\b",
                component_text(next((item for item in _components(architecture) if str(item.get("id")) == _endpoint(connection, True)), {}))
                + " " + _connection_text(connection),
            )
        )
        for connection in _connections(architecture)
    )


def validate_contextual_safety(architecture: Mapping[str, Any]) -> IssueList:
    issues: IssueList = []
    all_text = " ".join(component_text(component) for component in _components(architecture))
    for component in _components(architecture):
        component_id = str(component.get("id"))
        if (
            "inductive_load" in _caps(component)
            and not _inductive_suppression_is_integrated(architecture, component)
            and not re.search(r"\b(?:flyback|freewheel|snubber|integrated clamp|avalanche rated)\b", all_text)
        ):
            issues.append(_issue(
                "SAFETY.FLYBACK_UNCONFIRMED", "advisory", "safety", "component", component_id,
                f"Confirm an appropriate flyback/suppression strategy for inductive load {component.get('label') or component_id}.",
                required_fields=["inductive_suppression"], repairability="needs_lookup", affected_ids=[component_id],
            ))
    if re.search(r"\b(?:mains|120v ac|230v ac|line voltage)\b", all_text) and not re.search(r"\b(?:isolat|transformer|opto|creepage|clearance)\b", all_text):
        issues.append(_issue(
            "SAFETY.MAINS_ISOLATION_UNCONFIRMED", "verification", "safety", "architecture", "architecture",
            "Mains-powered architecture lacks confirmed isolation, creepage, clearance, and protective-earth evidence.",
            required_fields=["isolation_strategy", "creepage_clearance", "protective_earth"],
            repairability="needs_lookup",
        ))
    if re.search(r"\b(?:automotive|vehicle battery|obd)\b", all_text) and not re.search(r"\b(?:tvs|transient protection|load dump)\b", all_text):
        issues.append(_issue(
            "SAFETY.AUTOMOTIVE_TRANSIENT_ADVISORY", "advisory", "safety", "architecture", "architecture",
            "Consider automotive load-dump/transient protection appropriate to the installation context.",
            required_fields=["transient_protection_strategy"], repairability="needs_lookup",
        ))

    # A panel E-stop in the main traction conductor is not proven suitable by
    # an AC contact rating or by the downstream fuse value.  Require explicit
    # DC operational-switching evidence, or a topology where the E-stop only
    # interrupts a contactor/relay coil.  This is an approval gate, not an
    # invented claim that a particular unverified switch is unsafe.
    components = _component_map(architecture)
    contactor_ids = {
        component_id for component_id, component in components.items()
        if re.search(r"\b(?:contactor|power relay|traction relay)\b", component_text(component))
    }
    materials = {
        str(item.get("id") or ""): item
        for item in architecture.get("materials") or []
        if isinstance(item, Mapping) and item.get("id")
    }
    for component_id, component in components.items():
        if not re.search(r"\b(?:e[ -]?stop|emergency[ -]?stop)\b", component_text(component)):
            continue
        incident = [
            connection for connection in _connections(architecture)
            if component_id in {_endpoint(connection, True), _endpoint(connection, False)}
        ]
        controls_coil = any(
            ({_endpoint(connection, True), _endpoint(connection, False)} & contactor_ids)
            and re.search(r"\b(?:coil|a1|a2|control)\b", _connection_text(connection))
            for connection in incident
        )
        carries_main_power = any(
            token(connection.get("wire_kind") or connection.get("kind")) in {"power", "resource"}
            and not re.search(r"\b(?:coil|logic|signal|control)\b", _connection_text(connection))
            for connection in incident
        )
        material = materials.get(str(component.get("part_id") or ""), {})
        rating_text = " ".join([
            component_text(component),
            component_text(material) if material else "",
            str(component.get("dc_operational_switching_rating_a") or ""),
            str(component.get("dc_voltage_rating_v") or ""),
        ])
        dc_current_evidence = bool(re.search(
            r"\b(?:dc|vdc)\b.{0,40}\b\d+(?:\.\d+)?\s*a\b|"
            r"\b\d+(?:\.\d+)?\s*a\b.{0,40}\b(?:dc|vdc)\b",
            rating_text,
            flags=re.IGNORECASE,
        ))
        if carries_main_power and not controls_coil and not dc_current_evidence:
            issues.append(_issue(
                "SAFETY.ESTOP_DC_SWITCHING_UNVERIFIED", "verification", "safety", "component", component_id,
                f"Emergency-stop device {component.get('label') or component_id} is in the main DC power path without documented DC operational-switching evidence or a rated contactor-coil topology.",
                required_fields=[
                    "dc_operational_switching_rating_a", "dc_voltage_rating_v",
                    "contactor_or_direct_switching_decision",
                ],
                repairability="needs_lookup", affected_ids=[component_id],
            ))

    # Cost requirements need a purchase-time acceptance record.  Estimated
    # prose totals are useful planning evidence but are not procurement proof.
    requirement_records: List[Mapping[str, Any]] = []
    for value in architecture.get("requirements") or []:
        if isinstance(value, Mapping):
            requirement_records.append(value)
    system_model = architecture.get("system_model") or {}
    for value in system_model.get("requirements") or [] if isinstance(system_model, Mapping) else []:
        if isinstance(value, Mapping):
            requirement_records.append(value)
    planning_contract = architecture.get("planning_contract") or {}
    for value in planning_contract.get("requirements") or [] if isinstance(planning_contract, Mapping) else []:
        if isinstance(value, Mapping):
            requirement_records.append(value)
    system_map = architecture.get("system_map") or {}
    for value in system_map.get("nodes") or [] if isinstance(system_map, Mapping) else []:
        if isinstance(value, Mapping) and token(value.get("domain")) == "requirements":
            requirement_records.append(value)
    has_cost_requirement = any(
        token(requirement.get("subject")) == "project cost"
        or re.search(r"\b(?:budget|cost|usd|under \$|less than \$)\b", " ".join([
            str(requirement.get("label") or ""), str(requirement.get("description") or ""),
            str(requirement.get("summary") or ""), str(requirement.get("kind") or ""),
            str(requirement.get("specifications") or ""),
        ]), flags=re.IGNORECASE)
        for requirement in requirement_records
    )
    priced_materials = [
        material for material in architecture.get("materials") or []
        if isinstance(material, Mapping)
        and any(material.get(field) not in (None, "") for field in ("unit_price", "unit_price_usd", "estimated_price_usd", "price_usd"))
    ]
    procurement_evidence = architecture.get("procurement_evidence") or architecture.get("cost_evidence")
    if has_cost_requirement and not procurement_evidence and not priced_materials:
        issues.append(_issue(
            "COST.PROCUREMENT_VALIDATION_REQUIRED", "verification", "cost", "architecture", "architecture",
            "The project cost requirement lacks a priced, quantity-aware procurement record including shipping, taxes, and required consumables.",
            required_fields=["selected_item_prices", "quantities", "shipping_taxes_consumables", "total_vs_budget"],
            repairability="needs_lookup",
        ))
    return issues



def _implementation_identity_applicable(architecture: Mapping[str, Any]) -> bool:
    return bool(architecture.get("materials") or architecture.get("bom_items") or architecture.get("components"))


def _implementation_identity_evidence(architecture: Mapping[str, Any]) -> Any:
    return find_composite_implementation_identities(architecture)


def validate_composite_implementation_identity(architecture: Mapping[str, Any]) -> IssueList:
    """Block canonical release when one exact-part field names multiple products."""
    issues: IssueList = []
    for finding in find_composite_implementation_identities(architecture):
        analysis = finding.get("analysis") if isinstance(finding.get("analysis"), Mapping) else {}
        subject_id = str(finding.get("subject_id") or "architecture")
        split_safe = bool(analysis.get("split_safe"))
        issues.append(_issue(
            COMPOSITE_RULE_ID,
            "structural_blocker",
            "implementation_identity",
            str(finding.get("subject_type") or "component"),
            subject_id,
            str(finding.get("message") or "One exact-part field names multiple physical implementations."),
            required_fields=["one_exact_physical_implementation_per_component"],
            evidence=[dict(analysis)],
            repairability="deterministic" if split_safe else "topology_regeneration",
            affected_ids=[subject_id],
            suggested_resolution=(
                "Preserve the proven exact product and split the second generic hardware role into its own unresolved component/BOM item."
                if split_safe
                else "Split the composite identity into separate physical components without inventing unresolved exact products."
            ),
        ))
    return issues


RULE_REGISTRY: Tuple[ElectronicRule, ...] = (
    ElectronicRule(COMPOSITE_RULE_ID, "Each exact-part identity names at most one physical commercial implementation.", "structural_blocker", "deterministic", _implementation_identity_applicable, _implementation_identity_evidence, validate_composite_implementation_identity),
    ElectronicRule("GRAPH.INTEGRITY", "Every live connection has owned component/interface endpoints.", "structural_blocker", "deterministic", _all, _graph_evidence, validate_graph_integrity),
    ElectronicRule("MULTIDOMAIN.CONNECTIVITY", "Thermal and mechanical support is attached through typed physical relationships.", "structural_blocker", "topology_regeneration", _multidomain_applicable, _multidomain_evidence, validate_multidomain_connectivity),
    ElectronicRule("SAFETY.CHAIN", "Hardware-independent safety chains traverse fail-safe logic without a software bypass.", "structural_blocker", "topology_regeneration", _safety_chain_applicable, _safety_chain_evidence, validate_safety_chains),
    ElectronicRule("GRAPH.REQUIRED_MATERIAL_COVERAGE", "Required graph-critical protection/passive BOM items appear in the live graph.", "structural_blocker", "constrained_llm", _graph_coverage_applicable, _graph_coverage_evidence, validate_required_material_graph_coverage),
    ElectronicRule("BOM.UNRESOLVED_CHOICE", "Required unresolved BOM choices remain verification unless they invalidate topology.", "verification", "needs_lookup", _bom_applicable, _bom_evidence, validate_bom_choices),
    ElectronicRule("SOURCE.SEMANTICS", "Only real operating sources may energize the graph.", "structural_blocker", "constrained_llm", _power_applicable, _power_evidence, validate_source_semantics),
    ElectronicRule("POWER.PATHS", "Every active consumer has positive and return paths to a real source.", "structural_blocker", "constrained_llm", _power_applicable, _power_evidence, validate_power_paths),
    ElectronicRule("POWER.CAPACITY", "Parallel demand is summed and series capacity is the weakest element.", "structural_blocker", "needs_lookup", _capacity_applicable, _capacity_evidence, validate_power_capacity),
    ElectronicRule("VOLTAGE.COMPATIBILITY", "Power and logic domains must overlap or use a conversion stage.", "structural_blocker", "needs_lookup", _voltage_applicable, _voltage_evidence, validate_voltage_compatibility),
    ElectronicRule("SIGNAL.SEMANTICS", "Digital thresholds, open-drain pull-ups/tolerance, and analog ranges are compatible at the selected endpoints.", "structural_blocker", "needs_lookup", _signal_semantics_applicable, _signal_semantics_evidence, validate_signal_semantics),
    ElectronicRule("INTERFACE.COMPATIBILITY", "Selected endpoint contracts and driver/load transports must be physically compatible.", "structural_blocker", "constrained_llm", _interface_contract_applicable, _interface_contract_evidence, validate_interface_compatibility_contracts),
    ElectronicRule("CONTACT.PATH", "Passive NO/NC contacts require one complete sense/reference or safety-loop path.", "structural_blocker", "constrained_llm", _passive_contact_applicable, _passive_contact_evidence, validate_passive_contact_paths),
    ElectronicRule("DRIVER.PATH", "Drivers require distinct power/reference, control, and load-output paths.", "structural_blocker", "constrained_llm", _driver_applicable, _driver_evidence, validate_driver_paths),
    ElectronicRule("PROTOCOL.SPI", "SPI buses provide required clock/data/select conductors.", "structural_blocker", "constrained_llm", _protocol_applicable("spi"), _protocol_evidence("spi"), validate_spi),
    ElectronicRule("PROTOCOL.I2C", "I2C buses provide SDA, SCL, addressing, reference, and pull-ups.", "structural_blocker", "needs_lookup", _protocol_applicable("i2c"), _protocol_evidence("i2c"), validate_i2c),
    ElectronicRule("PROTOCOL.UART", "UART links cross TX/RX and retain a common reference.", "structural_blocker", "constrained_llm", _protocol_applicable("uart"), _protocol_evidence("uart"), validate_uart),
    ElectronicRule("PROTOCOL.CAN", "CAN controllers, transceivers, and CANH/CANL form a complete physical path.", "structural_blocker", "constrained_llm", _protocol_applicable("can"), _protocol_evidence("can"), validate_can),
    ElectronicRule("PROTOCOL.RS485", "RS-485 links include a transceiver, A/B pair, and required direction control.", "structural_blocker", "constrained_llm", _protocol_applicable("rs485"), _protocol_evidence("rs485"), validate_rs485),
    ElectronicRule("PROTOCOL.USB", "USB endpoints expose the connector-required conductors and roles.", "structural_blocker", "constrained_llm", _protocol_applicable("usb"), _protocol_evidence("usb"), validate_usb),
    ElectronicRule("PROTOCOL.CONTROL_ANALOG", "PWM and analog sources reach compatible driver/input endpoints.", "structural_blocker", "needs_lookup", _control_analog_applicable, _control_analog_evidence, validate_control_and_analog),
    ElectronicRule("DOMAIN.PATHS", "Audio, LED, RF, and two-terminal passive paths retain domain semantics.", "structural_blocker", "constrained_llm", _domain_applicable, _domain_evidence, validate_domain_paths),
    ElectronicRule("WORKFLOW.PHYSICAL_TEST", "Physical measurements remain pending until recorded evidence exists.", "build_time_test", "needs_build_test", _workflow_applicable, _workflow_evidence, validate_workflow_tests),
    ElectronicRule("LIVE_GRAPH.SUPPORT", "Tools/support stay outside the operating graph.", "informational", "deterministic", _support_applicable, _support_evidence, validate_support_semantics),
    ElectronicRule("VERIFICATION.PART_FACTS", "Unknown exact-part facts remain verification items.", "verification", "needs_lookup", _part_verification_applicable, _part_verification_evidence, validate_part_facts),
    ElectronicRule("SAFETY.CONTEXT", "Context-sensitive safety evidence is reviewed without inventing facts.", "verification", "needs_lookup", _safety_applicable, _safety_evidence, validate_contextual_safety),
)


def rule_registry_metadata() -> List[Dict[str, Any]]:
    return [rule.as_dict() for rule in RULE_REGISTRY]


def validate_electronic_architecture(architecture: Mapping[str, Any]) -> IssueList:
    """Run applicable registered invariants and deduplicate root causes."""
    issues: IssueList = []
    for rule in RULE_REGISTRY:
        if rule.applies(architecture):
            issues.extend(rule.validator(architecture))
    deduplicated = deduplicate_issues(issues)
    # `deduplicate_issues` normalizes the identifier; reassert each exact public
    # rule ID from the preserved `rule_id` field.
    for issue in deduplicated:
        if issue.get("rule_id"):
            issue["id"] = issue["rule_id"]
            issue["code"] = issue["rule_id"]
    return deduplicated
