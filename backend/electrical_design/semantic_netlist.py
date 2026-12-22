"""Canonical semantic-netlist synthesis for Electrical Realization.

Authority boundary:
- architecture/interface records describe logical intent only;
- SelectedPart identifies the physical implementation;
- CircuitBlock/CircuitComponent describe local implementation topology;
- this module is the only layer that turns those records into physical
  connectivity (SemanticNet);
- renderers consume SemanticNet and may not repair or reinterpret topology.

The synthesis pass is intentionally conservative. It can emit a partial
netlist while exact support-part terminals are still unresolved, but such a
netlist is noncanonical and cannot make ``wiring_ready`` true.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, is_dataclass
import hashlib
import json
import re
import time
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple

from .models import (
    ElectricalRequirements,
    PhysicalTerminalStatus,
    SemanticNet,
    SemanticNetlistStatus,
    Traceability,
    to_primitive,
)
from .prerequisites import STAGE_PREREQUISITES, part_is_authoritative, semantic_intent_prerequisites, terminal_is_authoritative

_VERIFIED = {
    PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value,
    PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
    PhysicalTerminalStatus.USER_VERIFIED.value,
}

_PHASES = {
    "power_source_protection": 10,
    "power_conversion": 20,
    "controllers": 30,
    "communication": 40,
    "sensors": 50,
    "drivers": 60,
    "loads": 70,
    "connectors_service": 80,
    "functional": 90,
}


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).lower()).strip("_")


def _list(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _mapping(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def _unique(values: Iterable[Any]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        item = _text(value)
        if item and item not in seen:
            seen.add(item)
            output.append(item)
    return output


def _stable_id(prefix: str, *values: Any) -> str:
    raw = "|".join(_text(value) for value in values)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}:{digest}"


def _trace(
    architecture_revision_id: str,
    *,
    component_ids: Sequence[str] = (),
    interface_ids: Sequence[str] = (),
    requirement_ids: Sequence[str] = (),
    evidence_ids: Sequence[str] = (),
) -> Traceability:
    return Traceability(
        architecture_revision_id=architecture_revision_id,
        architecture_component_ids=_unique(component_ids),
        architecture_interface_ids=_unique(interface_ids),
        requirement_ids=_unique(requirement_ids),
        evidence_ids=_unique(evidence_ids),
    )


def _part_by_component(revision: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for raw in _list(revision.get("selected_parts")):
        if not isinstance(raw, Mapping):
            continue
        component_id = _text(raw.get("component_id"))
        if component_id:
            result[component_id] = dict(raw)
    return result


def _physical_by_id(revision: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        _text(item.get("id")): dict(item)
        for item in _list(revision.get("physical_terminals"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }


def _physical_by_component(revision: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for raw in _list(revision.get("physical_terminals")):
        if not isinstance(raw, Mapping):
            continue
        component_id = _text(raw.get("component_id"))
        if component_id:
            result.setdefault(component_id, []).append(dict(raw))
    return result


def _circuit_terminal_by_id(revision: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        _text(item.get("id")): dict(item)
        for item in _list(revision.get("circuit_terminals"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }


def _circuit_component_by_id(revision: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        _text(item.get("id")): dict(item)
        for item in _list(revision.get("circuit_components"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }


def _block_by_id(revision: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        _text(item.get("id")): dict(item)
        for item in _list(revision.get("circuit_blocks"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }


def _role_by_component(revision: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        _text(item.get("component_id")): dict(item)
        for item in _list(revision.get("implementation_roles"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }


def _part_is_evidenced(part: Mapping[str, Any]) -> bool:
    if not _text(part.get("manufacturer")) or not _text(part.get("mpn")):
        return False
    status = _token(part.get("selection_status"))
    if status not in {_token(item) for item in _VERIFIED}:
        return False
    return bool(_unique(_list(part.get("evidence_ids"))) or _text(part.get("datasheet_url")) or _mapping(part.get("evidence")))


def _terminal_physical_identity(terminal: Mapping[str, Any]) -> str:
    return _text(
        terminal.get("physical_pin_number")
        or terminal.get("pad_number")
        or terminal.get("pin_name")
        or terminal.get("terminal")
    )


def _terminal_is_verified(terminal: Mapping[str, Any]) -> bool:
    # Physical connectivity may only consume catalog terminals whose provenance
    # survived the evidence-authority boundary.  Endpoint allocation can be
    # deterministic, but the underlying terminal itself may not be a logical
    # placeholder with a copied status string.
    return terminal_is_authoritative(terminal)


def _endpoint_from_interface(
    endpoint: Mapping[str, Any],
    *,
    part_by_component: Mapping[str, Mapping[str, Any]],
    physical_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    component_id = _text(endpoint.get("component_id"))
    part = _mapping(part_by_component.get(component_id))
    terminal_id = _text(endpoint.get("physical_terminal_id"))
    terminal = _mapping(physical_by_id.get(terminal_id))
    terminal_status = _text(endpoint.get("physical_terminal_status") or terminal.get("status") or PhysicalTerminalStatus.UNRESOLVED.value)
    physical_identity = _terminal_physical_identity(terminal) or _text(endpoint.get("physical_terminal"))
    return {
        "part_id": _text(part.get("id")),
        "component_id": component_id,
        "circuit_component_id": "",
        "physical_terminal_id": terminal_id,
        "circuit_terminal_id": "",
        "physical_pin_number": _text(terminal.get("physical_pin_number") or endpoint.get("physical_pin_number")),
        "pad_number": _text(terminal.get("pad_number") or endpoint.get("pad_number")),
        "pin_name": _text(terminal.get("pin_name") or physical_identity),
        "logical_role": _text(endpoint.get("logical_role")),
        "direction": _text(endpoint.get("direction")),
        "voltage_domain": _text(endpoint.get("voltage_domain") or terminal.get("logic_domain") or terminal.get("power_domain")),
        "physical_terminal_status": terminal_status,
        "evidence_ids": _unique([
            endpoint.get("evidence_id"),
            terminal.get("evidence_id"),
            *_list(terminal.get("evidence_ids")),
            *_list(part.get("evidence_ids")),
        ]),
        "resolved": bool(
            _text(part.get("id"))
            and terminal_id
            and physical_identity
            and _token(terminal_status) in {_token(item) for item in _VERIFIED}
            and _terminal_is_verified(terminal)
        ),
    }


def _support_endpoint(
    circuit_component: Mapping[str, Any],
    circuit_terminal_id: str,
    *,
    part_by_component: Mapping[str, Mapping[str, Any]],
    circuit_terminal_by_id: Mapping[str, Mapping[str, Any]],
    physical_by_id: Mapping[str, Mapping[str, Any]],
    physical_by_component: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    circuit_component_id = _text(circuit_component.get("id"))
    selected_part = _mapping(part_by_component.get(circuit_component_id))
    circuit_terminal = _mapping(circuit_terminal_by_id.get(circuit_terminal_id))
    terminal_id = _text(circuit_terminal.get("physical_terminal_id"))
    terminal = _mapping(physical_by_id.get(terminal_id))

    # No role/name guessing is allowed. A support CircuitTerminal can bind to a
    # PhysicalTerminal only when an upstream part/pin-resolution pass populated
    # the explicit physical_terminal_id. A lone matching pin name is not enough.
    if not terminal_id:
        explicit_ids = _unique(_list(circuit_component.get("physical_terminal_ids")))
        if len(explicit_ids) == 1 and len(_list(circuit_component.get("circuit_terminal_ids"))) == 1:
            terminal_id = explicit_ids[0]
            terminal = _mapping(physical_by_id.get(terminal_id))

    physical_identity = _terminal_physical_identity(terminal)
    status = _text(terminal.get("status") or circuit_terminal.get("physical_terminal_status") or PhysicalTerminalStatus.UNRESOLVED.value)
    return {
        "part_id": _text(selected_part.get("id") or circuit_component.get("selected_part_id")),
        "component_id": _text(circuit_component.get("owner_component_id")),
        "circuit_component_id": circuit_component_id,
        "physical_terminal_id": terminal_id,
        "circuit_terminal_id": circuit_terminal_id,
        "physical_pin_number": _text(terminal.get("physical_pin_number")),
        "pad_number": _text(terminal.get("pad_number")),
        "pin_name": _text(terminal.get("pin_name") or circuit_terminal.get("name")),
        "logical_role": _text(circuit_terminal.get("name")),
        "direction": _text(circuit_terminal.get("direction")),
        "voltage_domain": _text(terminal.get("logic_domain") or terminal.get("power_domain")),
        "physical_terminal_status": status,
        "evidence_ids": _unique([
            terminal.get("evidence_id"),
            *_list(terminal.get("evidence_ids")),
            *_list(circuit_component.get("evidence_ids")),
            *_list(selected_part.get("evidence_ids")),
        ]),
        "resolved": bool(
            _text(selected_part.get("id") or circuit_component.get("selected_part_id"))
            and terminal_id
            and physical_identity
            and _token(status) in {_token(item) for item in _VERIFIED}
        ),
    }


def _endpoint_key(endpoint: Mapping[str, Any]) -> str:
    terminal_id = _text(endpoint.get("physical_terminal_id"))
    if terminal_id:
        return f"physical:{terminal_id}"
    circuit_terminal_id = _text(endpoint.get("circuit_terminal_id"))
    if circuit_terminal_id:
        return f"circuit:{circuit_terminal_id}"
    return _stable_id(
        "endpoint",
        endpoint.get("part_id"),
        endpoint.get("component_id"),
        endpoint.get("logical_role"),
    )


def _role_tokens(*values: Any) -> set[str]:
    tokens: set[str] = set()
    for value in values:
        token = _token(value)
        if token:
            tokens.add(token)
            tokens.update(part for part in token.split("_") if part)
    aliases = {
        "ground": "gnd",
        "return": "gnd",
        "vss": "gnd",
        "supply": "power",
        "vdd": "power",
        "vcc": "power",
        "vin": "power",
        "vout": "power",
        "tx": "uart_tx",
        "rx": "uart_rx",
    }
    tokens.update(aliases[item] for item in list(tokens) if item in aliases)
    return tokens


def _endpoint_roles(endpoint: Mapping[str, Any], intent: Mapping[str, Any]) -> set[str]:
    return _role_tokens(
        endpoint.get("logical_role"),
        endpoint.get("pin_name"),
        intent.get("protocol"),
        _mapping(intent.get("metadata")).get("signal_role"),
    )


def _series_support_applies(
    component: Mapping[str, Any],
    block: Mapping[str, Any],
    intent: Mapping[str, Any],
) -> bool:
    interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
    if interface_id and interface_id in _unique(_list(block.get("architecture_interface_ids"))):
        return True
    contracts = [dict(item) for item in _list(component.get("connection_requirements")) if isinstance(item, Mapping)]
    if any(_text(item.get("architecture_interface_id")) == interface_id for item in contracts if _text(item.get("architecture_interface_id"))):
        return True

    owner = _text(block.get("owner_component_id") or component.get("owner_component_id"))
    source = _mapping(intent.get("source"))
    target = _mapping(intent.get("target"))
    if owner not in {_text(source.get("component_id")), _text(target.get("component_id"))}:
        return False

    metadata = _mapping(component.get("metadata"))
    explicit_roles = _role_tokens(*_list(metadata.get("series_target_logical_roles")))
    endpoint = target if _text(target.get("component_id")) == owner else source
    endpoint_roles = _role_tokens(endpoint.get("logical_role"), intent.get("protocol"))
    if explicit_roles:
        return bool(explicit_roles & endpoint_roles)

    # Conservative generic match for documented role-specific series support.
    # This is not a value/topology guess: the CircuitComponent already states
    # that the part is a required series element; this only associates that
    # explicit support requirement with the matching logical interface.
    key_roles = _role_tokens(metadata.get("requirement_key"), component.get("role"))
    ignored = {"resistor", "series", "support", "mosfet", "component", "input", "output"}
    key_roles -= ignored
    return bool(key_roles & endpoint_roles)


def _signal_semantics(intent: Mapping[str, Any]) -> tuple[str, str]:
    protocol = _token(intent.get("protocol"))
    source = _mapping(intent.get("source"))
    target = _mapping(intent.get("target"))
    roles = _role_tokens(source.get("logical_role"), target.get("logical_role"))
    if protocol in {"i2c", "i_2_c", "smbus", "open_drain", "open_collector", "one_wire", "1_wire"}:
        return ("I2C" if protocol in {"i2c", "i_2_c", "smbus"} else "DIGITAL", "open_drain")
    if protocol.startswith("can"):
        return "CAN", "differential"
    if protocol in {"rs485", "rs_485"}:
        return "RS485", "differential"
    if protocol.startswith("usb"):
        if roles & {"vbus", "power", "gnd"}:
            return "POWER", "power"
        return "USB", "differential"
    if protocol in {"spi", "qspi", "ospi"}:
        return "SPI", "digital"
    if protocol in {"uart", "usart", "serial"}:
        return "UART", "digital"
    if roles & {"gnd", "ground", "return"}:
        return "GND", "return"
    if roles & {"power", "vdd", "vcc", "vin", "vout", "vbat", "supply"}:
        return "POWER", "power"
    if roles & {"adc", "analog"} or "analog" in protocol:
        return "ANALOG", "analog"
    if roles & {"pwm", "gpio", "enable", "en", "dir", "reset", "boot", "cs"}:
        return "CONTROL", "digital"
    return (_text(intent.get("protocol")) or "SIGNAL").upper(), "signal"


def _dependency_phase(
    net_class: str,
    signal_type: str,
    endpoints: Sequence[Mapping[str, Any]],
    *,
    role_by_component: Mapping[str, Mapping[str, Any]],
    block_kinds: Sequence[str],
) -> tuple[str, int]:
    classes = {_token(net_class), _token(signal_type), *(_token(item) for item in block_kinds)}
    if classes & {"gnd", "power", "battery", "fuse", "connector_protection", "reverse_polarity_protection", "tvs"}:
        return "power_source_protection", _PHASES["power_source_protection"]
    if classes & {"regulator", "regulated_power", "buck", "boost", "ldo", "power_conversion"}:
        return "power_conversion", _PHASES["power_conversion"]
    implementations = {
        _token(_mapping(role_by_component.get(_text(endpoint.get("component_id")))).get("implementation_class"))
        for endpoint in endpoints
    }
    endpoint_roles = _role_tokens(*(endpoint.get("logical_role") for endpoint in endpoints))
    if classes & {"i2c", "can", "rs485", "usb", "spi", "uart", "open_drain_interface"}:
        return "communication", _PHASES["communication"]
    if endpoint_roles & {"sensor", "adc", "analog"}:
        return "sensors", _PHASES["sensors"]
    if endpoint_roles & {"motor", "driver", "gate", "relay", "solenoid", "pwm"}:
        return "drivers", _PHASES["drivers"]
    if implementations & {"external_device"}:
        return "loads", _PHASES["loads"]
    if implementations & {"connector"}:
        return "connectors_service", _PHASES["connectors_service"]
    if implementations & {"bare_ic", "prebuilt_module", "board_module"}:
        return "controllers", _PHASES["controllers"]
    return "functional", _PHASES["functional"]


class _NodeGraph:
    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.parent: dict[str, str] = {}
        self.endpoint_node: dict[str, str] = {}

    def add_node(self, node_id: str, *, metadata: Mapping[str, Any] | None = None) -> str:
        if node_id not in self.nodes:
            self.nodes[node_id] = {
                "id": node_id,
                "endpoints": {},
                "architecture_intent_ids": set(),
                "architecture_interface_ids": set(),
                "circuit_block_ids": set(),
                "calculation_ids": set(),
                "evidence_ids": set(),
                "protocols": set(),
                "logical_roles": set(),
                "metadata": dict(metadata or {}),
            }
            self.parent[node_id] = node_id
        return node_id

    def find(self, node_id: str) -> str:
        root = self.parent[node_id]
        if root != node_id:
            self.parent[node_id] = self.find(root)
        return self.parent[node_id]

    def union(self, left: str, right: str) -> str:
        left = self.find(left)
        right = self.find(right)
        if left == right:
            return left
        keep, merge = sorted([left, right])
        self.parent[merge] = keep
        return keep

    def add_endpoint(self, node_id: str, endpoint: Mapping[str, Any]) -> str:
        node_id = self.find(node_id)
        key = _endpoint_key(endpoint)
        previous = self.endpoint_node.get(key)
        if previous and previous in self.parent:
            node_id = self.union(node_id, previous)
        self.endpoint_node[key] = node_id
        root = self.find(node_id)
        self.nodes[root]["endpoints"][key] = deepcopy(dict(endpoint))
        return root

    def add_context(
        self,
        node_id: str,
        *,
        intent_id: str = "",
        interface_id: str = "",
        block_ids: Sequence[str] = (),
        calculation_ids: Sequence[str] = (),
        evidence_ids: Sequence[str] = (),
        protocol: str = "",
        logical_roles: Sequence[str] = (),
    ) -> None:
        root = self.find(node_id)
        node = self.nodes[root]
        if intent_id:
            node["architecture_intent_ids"].add(intent_id)
        if interface_id:
            node["architecture_interface_ids"].add(interface_id)
        node["circuit_block_ids"].update(_unique(block_ids))
        node["calculation_ids"].update(_unique(calculation_ids))
        node["evidence_ids"].update(_unique(evidence_ids))
        if protocol:
            node["protocols"].add(protocol)
        node["logical_roles"].update(_unique(logical_roles))

    def materialized(self) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        for node_id in list(self.nodes):
            root = self.find(node_id)
            source = self.nodes[node_id]
            group = groups.setdefault(root, {
                "id": root,
                "endpoints": {},
                "architecture_intent_ids": set(),
                "architecture_interface_ids": set(),
                "circuit_block_ids": set(),
                "calculation_ids": set(),
                "evidence_ids": set(),
                "protocols": set(),
                "logical_roles": set(),
                "metadata": {},
            })
            group["endpoints"].update(source["endpoints"])
            for key in ("architecture_intent_ids", "architecture_interface_ids", "circuit_block_ids", "calculation_ids", "evidence_ids", "protocols", "logical_roles"):
                group[key].update(source[key])
            group["metadata"].update(source.get("metadata") or {})
        return list(groups.values())


def _candidate_target_nodes(
    contract: Mapping[str, Any],
    *,
    intent_nodes: Mapping[str, Sequence[str]],
    intent_by_id: Mapping[str, Mapping[str, Any]],
    endpoint_node_by_terminal_id: Mapping[str, str],
    component_role_nodes: Mapping[Tuple[str, str], Sequence[str]],
) -> list[str]:
    explicit = [
        endpoint_node_by_terminal_id.get(_text(terminal_id), "")
        for terminal_id in _list(contract.get("target_terminal_ids"))
        if _text(terminal_id)
    ]
    explicit = _unique(explicit)
    if explicit:
        return explicit

    interface_id = _text(contract.get("architecture_interface_id"))
    roles = _role_tokens(*_list(contract.get("target_logical_roles")))
    candidates: list[str] = []
    if interface_id:
        for node_id in intent_nodes.get(interface_id, []):
            intent = _mapping(intent_by_id.get(interface_id))
            endpoint_roles = _role_tokens(
                _mapping(intent.get("source")).get("logical_role"),
                _mapping(intent.get("target")).get("logical_role"),
                intent.get("protocol"),
            )
            if not roles or roles & endpoint_roles:
                candidates.append(node_id)
        return _unique(candidates)

    owner = _text(contract.get("target_component_id"))
    if owner and roles:
        for role in roles:
            candidates.extend(component_role_nodes.get((owner, role), []))
        # Generic aliases make GND/POWER contracts usable without pin-name text.
        if "gnd" in roles or "ground" in roles or "return" in roles:
            candidates.extend(component_role_nodes.get((owner, "gnd"), []))
        if "power" in roles or roles & {"vdd", "vcc", "vin", "vout", "supply", "bus_supply", "logic_supply", "bias_rail"}:
            candidates.extend(component_role_nodes.get((owner, "power"), []))
    return _unique(candidates)


def synthesize_semantic_netlist(
    revision: Mapping[str, Any],
    *,
    components: Sequence[Mapping[str, Any]] = (),
    eligible_interface_ids: Sequence[str] | None = None,
    cancellation_check: Any | None = None,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """Compile Electrical Realization records into canonical SemanticNet nodes.

    The function never reads architecture ``connections`` directly. Its only
    architecture input is the already-normalized InterfaceIntent collection.
    """
    body = deepcopy(dict(revision))

    def ensure_running(stage: str) -> None:
        if deadline_monotonic is not None and time.monotonic() >= float(deadline_monotonic):
            raise TimeoutError(f"Semantic netlist synthesis deadline exceeded during {stage}.")
        if callable(cancellation_check) and cancellation_check():
            raise RuntimeError(f"Semantic netlist synthesis cancelled during {stage}.")

    ensure_running("initialization")
    architecture_revision_id = _text(body.get("architecture_revision_id"))
    part_by_component = _part_by_component(body)
    physical_by_id = _physical_by_id(body)
    physical_by_component = _physical_by_component(body)
    circuit_terminal_by_id = _circuit_terminal_by_id(body)
    circuit_component_by_id = _circuit_component_by_id(body)
    block_by_id = _block_by_id(body)
    role_by_component = _role_by_component(body)

    all_intents = [dict(item) for item in _list(body.get("interface_intents")) if isinstance(item, Mapping)]
    requested_interface_ids = {_text(value) for value in _list(eligible_interface_ids) if _text(value)}
    scoped = bool(requested_interface_ids)
    intents = [
        item for item in all_intents
        if not scoped or _text(item.get("architecture_interface_id") or item.get("id")) in requested_interface_ids
    ]
    intent_by_id = {
        _text(item.get("architecture_interface_id") or item.get("id")): item
        for item in all_intents
        if _text(item.get("architecture_interface_id") or item.get("id"))
    }
    prior_semantic_nets = [dict(item) for item in _list(body.get("semantic_nets")) if isinstance(item, Mapping)]
    prior_draft_intents = [dict(item) for item in _list(body.get("semantic_netlist_drafts")) if isinstance(item, Mapping)]

    def record_interfaces(record: Mapping[str, Any]) -> set[str]:
        values = {_text(value) for value in _list(record.get("architecture_interface_ids")) if _text(value)}
        single = _text(record.get("architecture_interface_id"))
        if single:
            values.add(single)
        return values

    preserved_semantic_nets = [
        item for item in prior_semantic_nets
        if scoped and record_interfaces(item).isdisjoint(requested_interface_ids)
    ]
    preserved_drafts = [
        item for item in prior_draft_intents
        if scoped and record_interfaces(item).isdisjoint(requested_interface_ids)
    ]
    raw_supports = [dict(item) for item in _list(body.get("circuit_components")) if isinstance(item, Mapping) and item.get("required") is not False]
    support_obligations = [dict(item) for item in _list(body.get("support_obligations")) if isinstance(item, Mapping)]
    authoritative_support_block_ids = {
        _text(block_id)
        for obligation in support_obligations
        if _token(obligation.get("status")) in {"resolved", "verified"}
        for block_id in _list(obligation.get("circuit_block_ids"))
        if _text(block_id)
    }
    # Legacy fixtures/revisions without first-class obligations retain their
    # existing behavior. New revisions only expose authoritative support blocks
    # to physical-net synthesis. Provisional/pending support remains nonphysical.
    supports = [
        item for item in raw_supports
        if not support_obligations or _text(item.get("circuit_block_id")) in authoritative_support_block_ids
    ]
    supports_by_block: dict[str, list[dict[str, Any]]] = {}
    for support in supports:
        supports_by_block.setdefault(_text(support.get("circuit_block_id")), []).append(support)

    graph = _NodeGraph()
    findings: list[dict[str, Any]] = []
    for raw_finding in _list(body.get("findings")):
        if not isinstance(raw_finding, Mapping):
            continue
        finding = dict(raw_finding)
        if not _text(finding.get("code")).startswith("SEMANTIC_NETLIST."):
            findings.append(finding)
            continue
        if not scoped:
            continue
        finding_interfaces = set()
        subject_id = _text(finding.get("subject_id"))
        if subject_id in intent_by_id:
            finding_interfaces.add(subject_id)
        metadata = _mapping(finding.get("metadata"))
        finding_interfaces.update(_text(value) for value in _list(metadata.get("architecture_interface_ids")) if _text(value))
        if finding_interfaces and not finding_interfaces.isdisjoint(requested_interface_ids):
            continue
        findings.append(finding)
    intent_nodes: dict[str, list[str]] = {}
    endpoint_node_by_terminal_id: dict[str, str] = {}
    component_role_nodes: dict[Tuple[str, str], list[str]] = {}
    support_contract_bindings: dict[str, set[int]] = { _text(item.get("id")): set() for item in supports }
    series_used: set[str] = set()
    intent_coverage: set[str] = set()
    deferred_intents: set[str] = set()
    draft_intents: list[dict[str, Any]] = []

    def register_endpoint_roles(node_id: str, endpoint: Mapping[str, Any], intent: Mapping[str, Any]) -> None:
        component_id = _text(endpoint.get("component_id"))
        for role in _endpoint_roles(endpoint, intent):
            component_role_nodes.setdefault((component_id, role), []).append(node_id)
        terminal_id = _text(endpoint.get("physical_terminal_id"))
        if terminal_id:
            endpoint_node_by_terminal_id[terminal_id] = node_id
        # Normalize broad power/return aliases from verified terminal type too.
        terminal = _mapping(physical_by_id.get(terminal_id))
        electrical_type = _token(terminal.get("electrical_type"))
        if electrical_type in {"ground", "return", "power_return"}:
            component_role_nodes.setdefault((component_id, "gnd"), []).append(node_id)
        if electrical_type in {"power", "power_in", "power_out", "supply"}:
            component_role_nodes.setdefault((component_id, "power"), []).append(node_id)

    for intent in intents:
        ensure_running("interface intent compilation")
        interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
        if not interface_id:
            continue
        intent_id = _text(intent.get("id")) or interface_id
        prerequisite = semantic_intent_prerequisites(body, intent)
        if not prerequisite.get("satisfied"):
            deferred_intents.add(interface_id)
            draft_intents.append({
                "id": _stable_id("logical_net_intent", interface_id),
                "architecture_interface_id": interface_id,
                "status": "pending_dependency",
                "physical": False,
                "protocol": _text(intent.get("protocol")),
                "source": deepcopy(_mapping(intent.get("source"))),
                "target": deepcopy(_mapping(intent.get("target"))),
                "missing_prerequisites": _unique(_list(prerequisite.get("missing"))),
            })
            findings.append({
                "id": _stable_id("finding", "semantic_netlist_pending", interface_id),
                "code": "SEMANTIC_NETLIST.PENDING_DEPENDENCY",
                "severity": "pending_dependency",
                "classification": "pending_dependency",
                "subject_type": "interface_intent",
                "subject_id": interface_id,
                "message": "Logical connectivity remains draft intent until authoritative physical endpoints and required support synthesis are available.",
                "traceability": deepcopy(intent.get("traceability") or {}),
                "metadata": {"missing_prerequisites": _unique(_list(prerequisite.get("missing")))},
            })
            continue
        source = _endpoint_from_interface(_mapping(intent.get("source")), part_by_component=part_by_component, physical_by_id=physical_by_id)
        target = _endpoint_from_interface(_mapping(intent.get("target")), part_by_component=part_by_component, physical_by_id=physical_by_id)
        net_class, signal_type = _signal_semantics(intent)

        relevant_series: list[tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]] = []
        for block_id, block in block_by_id.items():
            for support in supports_by_block.get(block_id, []):
                contracts = [dict(item) for item in _list(support.get("connection_requirements")) if isinstance(item, Mapping)]
                series_contracts = [item for item in contracts if _token(item.get("relationship")) == "series"]
                if len(series_contracts) >= 2 and _series_support_applies(support, block, intent):
                    relevant_series.append((block, support, series_contracts[:2]))
        relevant_series.sort(key=lambda item: (_text(item[0].get("kind")), _text(item[1].get("id"))))

        path_endpoints: list[dict[str, Any]] = [source]
        path_support: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for block, support, contracts in relevant_series:
            first = _support_endpoint(
                support,
                _text(contracts[0].get("circuit_terminal_id")),
                part_by_component=part_by_component,
                circuit_terminal_by_id=circuit_terminal_by_id,
                physical_by_id=physical_by_id,
                physical_by_component=physical_by_component,
            )
            second = _support_endpoint(
                support,
                _text(contracts[1].get("circuit_terminal_id")),
                part_by_component=part_by_component,
                circuit_terminal_by_id=circuit_terminal_by_id,
                physical_by_id=physical_by_id,
                physical_by_component=physical_by_component,
            )
            path_endpoints.extend([first, second])
            path_support.extend([(block, support), (block, support)])
            series_used.add(_text(support.get("id")))
            support_contract_bindings.setdefault(_text(support.get("id")), set()).update({0, 1})
        path_endpoints.append(target)

        # A series element splits one logical interface into multiple physical
        # nets. With no series support, the two interface endpoints share one net.
        segment_pairs: list[tuple[dict[str, Any], dict[str, Any], list[str]]] = []
        if relevant_series:
            cursor = source
            for block, support, contracts in relevant_series:
                first = _support_endpoint(support, _text(contracts[0].get("circuit_terminal_id")), part_by_component=part_by_component, circuit_terminal_by_id=circuit_terminal_by_id, physical_by_id=physical_by_id, physical_by_component=physical_by_component)
                second = _support_endpoint(support, _text(contracts[1].get("circuit_terminal_id")), part_by_component=part_by_component, circuit_terminal_by_id=circuit_terminal_by_id, physical_by_id=physical_by_id, physical_by_component=physical_by_component)
                segment_pairs.append((cursor, first, [_text(block.get("id"))]))
                cursor = second
            segment_pairs.append((cursor, target, [_text(relevant_series[-1][0].get("id"))]))
        else:
            segment_pairs.append((source, target, []))

        local_nodes: list[str] = []
        for segment_index, (left, right, block_ids) in enumerate(segment_pairs, start=1):
            node_id = graph.add_node(_stable_id("semantic_node", interface_id, segment_index))
            node_id = graph.add_endpoint(node_id, left)
            node_id = graph.add_endpoint(node_id, right)
            graph.add_context(
                node_id,
                intent_id=intent_id,
                interface_id=interface_id,
                block_ids=block_ids,
                evidence_ids=_unique([*_list(intent.get("evidence_ids")), *_list(left.get("evidence_ids")), *_list(right.get("evidence_ids"))]),
                protocol=_text(intent.get("protocol")),
                logical_roles=[_text(_mapping(intent.get("source")).get("logical_role")), _text(_mapping(intent.get("target")).get("logical_role"))],
            )
            local_nodes.append(node_id)
            register_endpoint_roles(node_id, left, intent)
            register_endpoint_roles(node_id, right, intent)
        intent_nodes[interface_id] = _unique(local_nodes)
        intent_coverage.add(interface_id)

        if not source.get("part_id") or not target.get("part_id"):
            findings.append({
                "id": _stable_id("finding", "semantic_netlist_missing_part", interface_id),
                "code": "SEMANTIC_NETLIST.SELECTED_PART_MISSING",
                "severity": "blocker",
                "subject_type": "interface_intent",
                "subject_id": interface_id,
                "message": "A logical interface cannot become canonical physical connectivity until both endpoints map to SelectedPart records.",
                "traceability": deepcopy(intent.get("traceability") or {}),
            })

    # Bind non-series support endpoints to the nodes explicitly named by their
    # connection contracts. This adds parallel/bias/clamp topology without ever
    # replaying the original architecture edge.
    for support in supports:
        ensure_running("support binding")
        support_id = _text(support.get("id"))
        if support_id in series_used:
            continue
        block_id = _text(support.get("circuit_block_id"))
        block = _mapping(block_by_id.get(block_id))
        contracts = [dict(item) for item in _list(support.get("connection_requirements")) if isinstance(item, Mapping)]
        for contract_index, contract in enumerate(contracts):
            circuit_terminal_id = _text(contract.get("circuit_terminal_id"))
            if not circuit_terminal_id:
                continue
            targets = _candidate_target_nodes(
                contract,
                intent_nodes=intent_nodes,
                intent_by_id=intent_by_id,
                endpoint_node_by_terminal_id=endpoint_node_by_terminal_id,
                component_role_nodes=component_role_nodes,
            )
            if len(targets) != 1:
                findings.append({
                    "id": _stable_id("finding", "support_binding", support_id, contract_index, ",".join(sorted(targets))),
                    "code": "SEMANTIC_NETLIST.SUPPORT_TARGET_UNRESOLVED" if not targets else "SEMANTIC_NETLIST.SUPPORT_TARGET_AMBIGUOUS",
                    "severity": "blocker",
                    "subject_type": "circuit_component",
                    "subject_id": support_id,
                    "message": (
                        f"Support component {_text(support.get('role') or support_id)} has no uniquely resolved semantic target for terminal contract {contract_index + 1}."
                    ),
                    "traceability": deepcopy(support.get("traceability") or {}),
                    "metadata": {"contract": deepcopy(contract), "candidate_node_ids": sorted(targets)},
                })
                continue
            endpoint = _support_endpoint(
                support,
                circuit_terminal_id,
                part_by_component=part_by_component,
                circuit_terminal_by_id=circuit_terminal_by_id,
                physical_by_id=physical_by_id,
                physical_by_component=physical_by_component,
            )
            node_id = graph.add_endpoint(targets[0], endpoint)
            graph.add_context(
                node_id,
                block_ids=[block_id],
                calculation_ids=_list(support.get("calculation_ids")),
                evidence_ids=_list(support.get("evidence_ids")),
                logical_roles=[_text(contract.get("terminal_role")), *_list(contract.get("target_logical_roles"))],
            )
            support_contract_bindings.setdefault(support_id, set()).add(contract_index)

    materialized_nodes = graph.materialized()
    semantic_nets: list[dict[str, Any]] = [deepcopy(item) for item in preserved_semantic_nets]
    net_ids_by_circuit_component: dict[str, list[str]] = {}
    net_ids_by_block: dict[str, list[str]] = {}
    for prior_net in preserved_semantic_nets:
        prior_net_id = _text(prior_net.get("id"))
        for endpoint in _list(prior_net.get("endpoints")):
            if not isinstance(endpoint, Mapping):
                continue
            support_id = _text(endpoint.get("circuit_component_id"))
            if support_id and prior_net_id:
                net_ids_by_circuit_component.setdefault(support_id, []).append(prior_net_id)
        for block_id in _list(prior_net.get("circuit_block_ids")):
            if _text(block_id) and prior_net_id:
                net_ids_by_block.setdefault(_text(block_id), []).append(prior_net_id)
    unresolved_endpoint_ids: list[str] = []

    for index, node in enumerate(materialized_nodes, start=1):
        ensure_running("semantic node materialization")
        endpoints = sorted(
            [dict(item) for item in node["endpoints"].values()],
            key=lambda item: (
                _text(item.get("part_id")),
                _text(item.get("physical_terminal_id")),
                _text(item.get("circuit_terminal_id")),
            ),
        )
        if not endpoints:
            continue
        unresolved = [endpoint for endpoint in endpoints if endpoint.get("resolved") is not True]
        if len(endpoints) < 2 or unresolved:
            architecture_interface_ids = sorted(node["architecture_interface_ids"])
            unresolved_endpoint_ids.extend(_endpoint_key(endpoint) for endpoint in unresolved)
            for interface_id in architecture_interface_ids:
                deferred_intents.add(interface_id)
                if not any(_text(item.get("architecture_interface_id")) == interface_id for item in draft_intents):
                    intent = _mapping(intent_by_id.get(interface_id))
                    draft_intents.append({
                        "id": _stable_id("logical_net_intent", interface_id),
                        "architecture_interface_id": interface_id,
                        "status": "pending_dependency",
                        "physical": False,
                        "protocol": _text(intent.get("protocol")),
                        "source": deepcopy(_mapping(intent.get("source"))),
                        "target": deepcopy(_mapping(intent.get("target"))),
                        "missing_prerequisites": ["physical_endpoints"],
                    })
            findings.append({
                "id": _stable_id("finding", "semantic_node_pending", ",".join(architecture_interface_ids), ",".join(sorted(_endpoint_key(item) for item in unresolved))),
                "code": "SEMANTIC_NETLIST.PENDING_DEPENDENCY",
                "severity": "pending_dependency",
                "classification": "pending_dependency",
                "subject_type": "interface_intent",
                "subject_id": architecture_interface_ids[0] if len(architecture_interface_ids) == 1 else ",".join(architecture_interface_ids),
                "message": "Physical SemanticNet compilation is pending because every required endpoint is not yet authoritative.",
                "metadata": {"unresolved_endpoint_ids": sorted(_endpoint_key(item) for item in unresolved)},
            })
            continue
        protocols = sorted(node["protocols"])
        protocol = protocols[0] if len(protocols) == 1 else ("mixed" if protocols else "")
        logical_roles = sorted(node["logical_roles"])
        if protocol:
            pseudo_intent = {"protocol": protocol, "source": {"logical_role": logical_roles[0] if logical_roles else ""}, "target": {"logical_role": logical_roles[-1] if logical_roles else ""}}
            net_class, signal_type = _signal_semantics(pseudo_intent)
        else:
            roles = _role_tokens(*logical_roles)
            if roles & {"gnd", "ground", "return"}:
                net_class, signal_type = "GND", "return"
            elif roles & {"power", "vdd", "vcc", "vin", "vout", "supply"}:
                net_class, signal_type = "POWER", "power"
            else:
                net_class, signal_type = "SIGNAL", "signal"
        voltage_domains = _unique(endpoint.get("voltage_domain") for endpoint in endpoints)
        block_ids = sorted(node["circuit_block_ids"])
        block_kinds = [_text(_mapping(block_by_id.get(block_id)).get("kind")) for block_id in block_ids]
        phase, order = _dependency_phase(net_class, signal_type, endpoints, role_by_component=role_by_component, block_kinds=block_kinds)
        architecture_intent_ids = sorted(node["architecture_intent_ids"])
        architecture_interface_ids = sorted(node["architecture_interface_ids"])
        evidence_ids = _unique([*node["evidence_ids"], *(eid for endpoint in endpoints for eid in _list(endpoint.get("evidence_ids")))])
        all_resolved = all(endpoint.get("resolved") is True for endpoint in endpoints)
        part_ids = _unique(endpoint.get("part_id") for endpoint in endpoints)
        exact_parts_ready = all(part_is_authoritative(_mapping(next((part for part in _list(body.get("selected_parts")) if isinstance(part, Mapping) and _text(part.get("id")) == part_id), {}))) for part_id in part_ids)
        realization_status = "resolved" if all_resolved and exact_parts_ready and len(endpoints) >= 2 else "partial"
        net_id = _stable_id("semantic_net", ",".join(architecture_interface_ids), ",".join(_endpoint_key(endpoint) for endpoint in endpoints))
        name_basis = "_".join(_unique([protocol, *logical_roles])) or f"NET_{index}"
        net = to_primitive(SemanticNet(
            id=net_id,
            name=name_basis,
            net_class=net_class,
            voltage_domain=voltage_domains[0] if len(voltage_domains) == 1 else ("mixed" if voltage_domains else ""),
            signal_type=signal_type,
            endpoints=endpoints,
            physical_pin_numbers=_unique(endpoint.get("physical_pin_number") or endpoint.get("pad_number") or endpoint.get("pin_name") for endpoint in endpoints if endpoint.get("resolved")),
            part_ids=part_ids,
            circuit_block_ids=block_ids,
            architecture_intent_ids=architecture_intent_ids,
            calculation_ids=sorted(node["calculation_ids"]),
            evidence_ids=evidence_ids,
            architecture_interface_ids=architecture_interface_ids,
            protocol=protocol,
            logical_roles=logical_roles,
            endpoint_component_ids=_unique(endpoint.get("component_id") for endpoint in endpoints),
            dependency_phase=phase,
            dependency_order=order,
            realization_status=realization_status,
            physical_net_id=net_id if realization_status == "resolved" else "",
            traceability=_trace(
                architecture_revision_id,
                component_ids=_unique(endpoint.get("component_id") for endpoint in endpoints),
                interface_ids=architecture_interface_ids,
                evidence_ids=evidence_ids,
            ),
            metadata={
                "canonical_connectivity_authority": "semantic_netlist",
                "endpoint_count": len(endpoints),
                "physical_terminal_authority": all(
                    _terminal_is_verified(_mapping(physical_by_id.get(_text(endpoint.get("physical_terminal_id")))))
                    for endpoint in endpoints
                    if _text(endpoint.get("physical_terminal_id"))
                ),
                "signal_directions": _unique(endpoint.get("direction") for endpoint in endpoints),
                "power_domains": voltage_domains,
                "provenance": {
                    "evidence_ids": evidence_ids,
                    "architecture_interface_ids": architecture_interface_ids,
                    "circuit_block_ids": block_ids,
                },
            },
        ))
        semantic_nets.append(net)
        for endpoint in endpoints:
            circuit_component_id = _text(endpoint.get("circuit_component_id"))
            if circuit_component_id:
                net_ids_by_circuit_component.setdefault(circuit_component_id, []).append(net_id)
            if endpoint.get("resolved") is not True:
                # Defensive invariant only: unresolved endpoints are filtered before
                # SemanticNet creation and remain logical draft intent instead.
                unresolved_endpoint_ids.append(_endpoint_key(endpoint))
        for block_id in block_ids:
            net_ids_by_block.setdefault(block_id, []).append(net_id)
        if len(endpoints) < 2:
            findings.append({
                "id": _stable_id("finding", "singleton_net", net_id),
                "code": "SEMANTIC_NETLIST.INCOMPLETE_NET",
                "severity": "blocker",
                "subject_type": "semantic_net",
                "subject_id": net_id,
                "message": "A canonical physical net requires at least two resolved electrical endpoints.",
                "traceability": deepcopy(net.get("traceability") or {}),
            })

    if preserved_drafts:
        existing_draft_ids = {_text(item.get("architecture_interface_id") or item.get("id")) for item in draft_intents}
        draft_intents.extend(
            deepcopy(item) for item in preserved_drafts
            if _text(item.get("architecture_interface_id") or item.get("id")) not in existing_draft_ids
        )
    semantic_nets.sort(key=lambda item: (int(item.get("dependency_order") or 90), _text(item.get("name")), _text(item.get("id"))))

    updated_components: list[dict[str, Any]] = []
    for raw in _list(body.get("circuit_components")):
        if not isinstance(raw, Mapping):
            continue
        component = deepcopy(dict(raw))
        component_id = _text(component.get("id"))
        net_ids = _unique(net_ids_by_circuit_component.get(component_id, []))
        contracts = [item for item in _list(component.get("connection_requirements")) if isinstance(item, Mapping) and item.get("required") is not False]
        bound_count = len(support_contract_bindings.get(component_id, set()))
        prior_ids = _unique(_list(component.get("semantic_net_ids")))
        untouched_prior_ids = [net_id for net_id in prior_ids if net_id in {_text(item.get("id")) for item in preserved_semantic_nets}]
        component["semantic_net_ids"] = net_ids
        if scoped and untouched_prior_ids and set(prior_ids).issubset(set(untouched_prior_ids)):
            component["connectivity_status"] = _text(component.get("connectivity_status")) or "semantic_netlist_bound"
            bound_count = len(contracts) if component["connectivity_status"] == "semantic_netlist_bound" else bound_count
        else:
            component["connectivity_status"] = "semantic_netlist_bound" if contracts and bound_count == len(contracts) and net_ids else "pending_semantic_netlist"
        updated_components.append(component)
        if component.get("required") is not False and (not net_ids or (contracts and bound_count < len(contracts))):
            findings.append({
                "id": _stable_id("finding", "support_disconnected", component_id),
                "code": "SEMANTIC_NETLIST.SUPPORT_DISCONNECTED",
                "severity": "blocker",
                "subject_type": "circuit_component",
                "subject_id": component_id,
                "message": "A required support component is present but not fully connected by canonical SemanticNet records.",
                "traceability": deepcopy(component.get("traceability") or {}),
                "metadata": {"bound_contract_count": bound_count, "required_contract_count": len(contracts), "semantic_net_ids": net_ids},
            })
    body["circuit_components"] = updated_components

    updated_blocks: list[dict[str, Any]] = []
    for raw in _list(body.get("circuit_blocks")):
        if not isinstance(raw, Mapping):
            continue
        block = deepcopy(dict(raw))
        block_id = _text(block.get("id"))
        block["semantic_net_ids"] = _unique(net_ids_by_block.get(block_id, []))
        updated_blocks.append(block)
    body["circuit_blocks"] = updated_blocks

    # Close the support-netlist obligation only after actual SemanticNet binding,
    # not merely because a support component declared a connection contract.
    updated_requirements: list[dict[str, Any]] = []
    component_by_id = {_text(item.get("id")): item for item in updated_components}
    for raw in _list(body.get("electrical_requirements")):
        if not isinstance(raw, Mapping):
            continue
        requirement = deepcopy(dict(raw))
        if _text(requirement.get("kind")) == "support_component_semantic_netlist":
            component = _mapping(component_by_id.get(_text(requirement.get("subject_id"))))
            requirement["status"] = (
                PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value
                if _text(component.get("connectivity_status")) == "semantic_netlist_bound"
                else PhysicalTerminalStatus.UNRESOLVED.value
            )
            metadata = _mapping(requirement.get("metadata"))
            metadata["semantic_net_ids"] = _unique(_list(component.get("semantic_net_ids")))
            requirement["metadata"] = metadata
        updated_requirements.append(requirement)
    body["electrical_requirements"] = updated_requirements

    for prior_net in preserved_semantic_nets:
        intent_coverage.update(record_interfaces(prior_net))
    for prior_draft in preserved_drafts:
        deferred_intents.update(record_interfaces(prior_draft))
    all_intent_ids = set(intent_by_id)
    uncovered_intents = sorted(all_intent_ids - intent_coverage - deferred_intents)
    for interface_id in uncovered_intents:
        intent = _mapping(intent_by_id.get(interface_id))
        findings.append({
            "id": _stable_id("finding", "intent_uncompiled", interface_id),
            "code": "SEMANTIC_NETLIST.INTENT_UNCOMPILED",
            "severity": "blocker",
            "subject_type": "interface_intent",
            "subject_id": interface_id,
            "message": "Logical interface intent has not been compiled into any SemanticNet path.",
            "traceability": deepcopy(intent.get("traceability") or {}),
        })

    # Required mechanical-only architecture components are intentionally absent.
    # No finding is created for them because they have no electrical realization.
    # Normalize causal dependencies before calculating user-facing blocker counts.
    # Missing part/pin prerequisites remain represented in detail, but their
    # semantic consequences are pending_dependency rather than independent
    # blocker roots.
    from .findings import normalize_electrical_findings
    normalization_view = deepcopy(body)
    normalization_view["semantic_nets"] = semantic_nets
    normalization_view["circuit_components"] = updated_components
    normalization_view["circuit_blocks"] = updated_blocks
    normalization_view["findings"] = findings
    findings = normalize_electrical_findings(normalization_view)
    blocking = [
        item for item in findings
        if _text(item.get("code")).startswith("SEMANTIC_NETLIST.")
        and _token(item.get("classification")) == "blocker"
        and item.get("is_root_cause_representative") is True
    ]
    semantic_pending = [
        item for item in findings
        if _text(item.get("code")).startswith("SEMANTIC_NETLIST.")
        and _token(item.get("classification")) == "pending_dependency"
    ]
    required_support = [item for item in updated_components if item.get("required") is not False]
    support_netlist_ready = all(_text(item.get("connectivity_status")) == "semantic_netlist_bound" for item in required_support) if required_support else True
    physical_complete = not draft_intents and not unresolved_endpoint_ids and all(_text(net.get("realization_status")) == "resolved" for net in semantic_nets)
    semantic_ready = bool(semantic_nets or not intents) and not blocking and physical_complete and not uncovered_intents and not deferred_intents and support_netlist_ready
    if semantic_ready:
        status = SemanticNetlistStatus.NETLIST_RESOLVED.value
    elif semantic_nets:
        status = SemanticNetlistStatus.NETLIST_PARTIAL.value
    else:
        status = SemanticNetlistStatus.NETLIST_UNRESOLVED.value

    terminal_ready = bool(body.get("terminal_wiring_ready") if "terminal_wiring_ready" in body else body.get("wiring_ready"))
    support_ready = body.get("support_ready") is True
    body["semantic_nets"] = semantic_nets
    body["semantic_netlist_drafts"] = sorted(draft_intents, key=lambda item: _text(item.get("architecture_interface_id")))
    body["findings"] = findings
    body["support_netlist_ready"] = support_netlist_ready
    body["semantic_netlist_status"] = status
    body["semantic_netlist_ready"] = semantic_ready
    body["wiring_ready"] = bool(terminal_ready and support_ready and semantic_ready)
    resolved_interface_ids = sorted({
        _text(interface_id)
        for net in semantic_nets
        if _text(net.get("realization_status")) == "resolved"
        for interface_id in _list(net.get("architecture_interface_ids"))
        if _text(interface_id)
    })
    body["semantic_netlist_summary"] = {
        "declared_prerequisites": list(STAGE_PREREQUISITES["semantic_netlist"]),
        "semantic_net_count": len(semantic_nets),
        "resolved_net_count": sum(1 for item in semantic_nets if _text(item.get("realization_status")) == "resolved"),
        "resolved_interface_ids": resolved_interface_ids,
        "partial_net_count": 0,
        "draft_intent_count": len(draft_intents),
        "pending_interface_ids": sorted(deferred_intents),
        "unresolved_endpoint_ids": sorted(set(unresolved_endpoint_ids)),
        "uncovered_interface_ids": uncovered_intents,
        "required_support_component_count": len(required_support),
        "support_netlist_ready": support_netlist_ready,
        "blocking_finding_count": len(blocking),
        "pending_dependency_count": len(semantic_pending),
        "dependency_order": list(_PHASES),
        "connectivity_authority": "semantic_netlist",
        "targeted_interface_ids": sorted(requested_interface_ids),
        "targeted_interface_count": len(requested_interface_ids),
    }
    return body


def validate_semantic_netlist(revision: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Deterministic integrity checks for an already synthesized netlist."""
    findings: list[dict[str, Any]] = []
    seen_terminal_net: dict[str, str] = {}
    physical_by_id = _physical_by_id(revision)
    selected_by_id = {
        _text(item.get("id")): dict(item)
        for item in _list(revision.get("selected_parts"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    net_ids = {_text(item.get("id")) for item in _list(revision.get("semantic_nets")) if isinstance(item, Mapping) and _text(item.get("id"))}
    for raw in _list(revision.get("semantic_nets")):
        if not isinstance(raw, Mapping):
            continue
        net = dict(raw)
        net_id = _text(net.get("id"))
        endpoints = [dict(item) for item in _list(net.get("endpoints")) if isinstance(item, Mapping)]
        for endpoint in endpoints:
            terminal_id = _text(endpoint.get("physical_terminal_id"))
            physical_identity = _text(
                endpoint.get("physical_pin_number")
                or endpoint.get("pad_number")
                or endpoint.get("pin_name")
            )
            status = _token(endpoint.get("physical_terminal_status"))
            catalog_terminal = _mapping(physical_by_id.get(terminal_id))
            catalog_identity = _terminal_physical_identity(catalog_terminal)
            catalog_status = _token(catalog_terminal.get("status"))
            part_id = _text(endpoint.get("part_id"))
            selected = _mapping(selected_by_id.get(part_id))
            expected_component_id = _text(selected.get("component_id"))
            terminal_owner_ok = bool(
                catalog_terminal
                and (
                    _text(catalog_terminal.get("part_id")) == part_id
                    or (expected_component_id and _text(catalog_terminal.get("component_id")) == expected_component_id)
                )
            )
            if (
                not terminal_id
                or not physical_identity
                or endpoint.get("resolved") is not True
                or status not in {_token(item) for item in _VERIFIED}
                or not catalog_terminal
                or not catalog_identity
                or catalog_status not in {_token(item) for item in _VERIFIED}
                or not _terminal_is_verified(catalog_terminal)
                or not terminal_owner_ok
                or physical_identity != catalog_identity
            ):
                findings.append({
                    "code": "SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT",
                    "severity": "blocker",
                    "subject_type": "semantic_net_endpoint",
                    # Match the synthesis identity exactly. Validation is a
                    # second assertion of the same integrity defect, not a new
                    # user-facing issue.
                    "subject_id": f"{net_id}:{_endpoint_key(endpoint)}",
                    "message": "SemanticNet endpoint is not backed by the matching resolved evidence-supported PhysicalTerminal catalog record.",
                })
                continue
            previous = seen_terminal_net.get(terminal_id)
            if previous and previous != net_id:
                findings.append({
                    "code": "SEMANTIC_NETLIST.PHYSICAL_TERMINAL_SPLIT_ACROSS_NETS",
                    "severity": "blocker",
                    "subject_id": terminal_id,
                    "message": f"Physical terminal {terminal_id} belongs to both {previous} and {net_id}; those nodes must be one semantic net or the topology is invalid.",
                })
            else:
                seen_terminal_net[terminal_id] = net_id
    for component in _list(revision.get("circuit_components")):
        if not isinstance(component, Mapping) or component.get("required") is False:
            continue
        for net_id in _list(component.get("semantic_net_ids")):
            if _text(net_id) and _text(net_id) not in net_ids:
                findings.append({
                    "code": "SEMANTIC_NETLIST.DANGLING_COMPONENT_NET_REFERENCE",
                    "severity": "blocker",
                    "subject_id": _text(component.get("id")),
                    "message": f"Circuit component references missing SemanticNet {_text(net_id)}.",
                })
    return findings


__all__ = ["synthesize_semantic_netlist", "validate_semantic_netlist"]
