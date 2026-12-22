"""Architecture-wide first-pass harness completion.

This module closes only unambiguous omissions whose physical endpoints are
already declared by the generated architecture.  It is deliberately product
agnostic: controllers, companion computers, sensors, communication modules,
displays, cameras, storage modules and self-contained powered accessories all
use the same protocol and power-terminal rules.

No branded part, terminal, rail, protocol, voltage or host is invented.  A
connection is synthesized only when one compatible host and one exact endpoint
mapping exist.  Ambiguous designs remain visible verification/blocker items.
"""

from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Optional, Sequence, Tuple


def _list(value: Any) -> List[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _text(*values: Any) -> str:
    return " ".join(str(value or "") for value in values).strip()


def _slug(value: Any, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")
    return cleaned or fallback


def _identity(component: Mapping[str, Any]) -> str:
    return _text(
        component.get("id"), component.get("label"), component.get("name"),
        component.get("type"), component.get("layer"), component.get("role"),
        component.get("description"), component.get("part_id"), component.get("voltage"),
        component.get("interfaces"), component.get("pins"),
        component.get("operating_protocol"), component.get("selected_protocol"),
        component.get("provisional_host_bus"), component.get("host_bus_mode"),
        component.get("capabilities"),
    ).lower()


def _split_declared_pin_value(value: Any) -> List[str]:
    text = str(value or "").strip()
    if not text:
        return []
    # Connector/protocol names are not terminal bundles.
    if re.fullmatch(r"USB[-/]?C", text, flags=re.I):
        return [text]
    top_level = [item.strip() for item in re.split(r"\s*(?:;|,|\n|\|)\s*", text) if item.strip()]
    if len(top_level) > 1:
        output: List[str] = []
        for item in top_level:
            output.extend(_split_declared_pin_value(item))
        return list(dict.fromkeys(output))
    if "/" in text and not re.search(r"https?://|\d+\.\d+\s*/", text, flags=re.I):
        items = [item.strip() for item in text.split("/") if item.strip()]
        if 1 < len(items) <= 16:
            first = re.fullmatch(r"(.*?)([A-Za-z+-])", items[0])
            if first and all(re.fullmatch(r"[A-Za-z+-]", item) for item in items[1:]):
                prefix = first.group(1)
                return list(dict.fromkeys([items[0], *[f"{prefix}{item}" for item in items[1:]]]))
            return list(dict.fromkeys(items))
    return [text]


def _pin_values(component: Mapping[str, Any]) -> List[str]:
    values: List[str] = []
    for value in _list(component.get("pins")):
        if isinstance(value, Mapping):
            candidate = value.get("pin") or value.get("name") or value.get("label")
        else:
            candidate = value
        for terminal in _split_declared_pin_value(candidate):
            if terminal and terminal not in values:
                values.append(terminal)
    for interface in _list(component.get("typed_interfaces")):
        if not isinstance(interface, Mapping):
            continue
        # A model-authored architecture may correctly declare the semantic
        # UART role while leaving the exact package/header pin unresolved.
        # Preserve that role as a logical terminal so bounded harness repair
        # can complete an already-selected transport without fabricating a
        # supplier pin number.
        candidate = (
            interface.get("pin")
            or interface.get("name")
            or interface.get("signal_role")
            or next(iter(_list(interface.get("signal_roles"))), "")
        )
        for terminal in _split_declared_pin_value(candidate):
            if terminal and terminal not in values:
                values.append(terminal)
    return values


def _normalized_pin(pin: Any) -> str:
    text = str(pin or "").upper().replace("+", " POS ").replace("-", " NEG ")
    return re.sub(r"[^A-Z0-9]+", "", text)


def _find_pin(component: Mapping[str, Any], patterns: Sequence[str], *, exclude: Sequence[str] = ()) -> str:
    exclusions = [re.compile(item, re.I) for item in exclude]
    for pin in _pin_values(component):
        if any(pattern.search(pin) for pattern in exclusions):
            continue
        if any(re.search(pattern, pin, re.I) for pattern in patterns):
            return pin
    return ""


def _endpoint(connection: Mapping[str, Any], *, source: bool) -> str:
    keys = ("from", "source_component_id") if source else ("to", "target_component_id")
    return str(next((connection.get(key) for key in keys if connection.get(key)), "") or "")


def _endpoint_pin(connection: Mapping[str, Any], *, source: bool) -> str:
    keys = ("from_pin", "source_pin") if source else ("to_pin", "target_pin")
    return str(next((connection.get(key) for key in keys if connection.get(key)), "") or "")


def _incident(connections: Iterable[Mapping[str, Any]], component_id: str) -> List[Mapping[str, Any]]:
    return [
        edge for edge in connections
        if component_id in {_endpoint(edge, source=True), _endpoint(edge, source=False)}
    ]


def _edge_between(
    connections: Iterable[Mapping[str, Any]], left: str, right: str, matcher: str = ""
) -> bool:
    pattern = re.compile(matcher, re.I) if matcher else None
    for edge in connections:
        if {_endpoint(edge, source=True), _endpoint(edge, source=False)} != {left, right}:
            continue
        if pattern is None:
            return True
        blob = _text(
            edge.get("id"), edge.get("label"), edge.get("interface"), edge.get("wire"),
            edge.get("description"), edge.get("protocol"), edge.get("from_pin"), edge.get("to_pin"),
        )
        if pattern.search(blob):
            return True
    return False


def _unique_id(existing: set[str], desired: str) -> str:
    base = _slug(desired, "connection")
    candidate = base
    ordinal = 2
    while candidate in existing:
        candidate = f"{base}_{ordinal}"
        ordinal += 1
    existing.add(candidate)
    return candidate


def _inherited_traceability_paths(
    entity_id: str,
    owner_id: str,
    *owners: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """Extend an existing causal path through a synthesized support entity."""
    for owner in owners:
        paths = [
            path for path in _list(owner.get("traceability_paths"))
            if isinstance(path, Mapping)
        ]
        if not paths:
            continue
        output: List[Dict[str, Any]] = []
        for path in paths:
            nodes = [str(value) for value in _list(path.get("path")) if str(value or "").strip()]
            tail = nodes[1:] if nodes and nodes[0] == owner_id else nodes
            output.append({
                **deepcopy(dict(path)),
                "path": [entity_id, owner_id, *tail],
            })
        return output
    return []


def _ensure_interface(
    component: MutableMapping[str, Any], *, pin: str, kind: str, direction: str,
    protocol: str = "", signal_role: str = "", voltage_domain: Any = "",
) -> MutableMapping[str, Any]:
    interfaces = component.setdefault("typed_interfaces", [])
    normalized = _normalized_pin(pin)
    for interface in interfaces:
        if not isinstance(interface, MutableMapping):
            continue
        if _normalized_pin(interface.get("pin") or interface.get("name")) != normalized:
            continue
        interface.update({
            "component_id": str(component.get("id") or ""),
            "pin": pin,
            "name": pin,
            "interface_kind": kind,
            "kind": kind,
            "direction": direction,
            "protocol": protocol,
            "signal_role": signal_role,
            "signal_roles": [signal_role] if signal_role else [],
            "voltage_domain": voltage_domain,
            "required": True,
            "optional": False,
            "required_for_operation": True,
            "source_of_truth": "declared_endpoint_first_pass_harness",
            "confidence": 0.97,
            "verification_status": "unverified",
        })
        interface.setdefault("traceability_paths", _inherited_traceability_paths(
            str(interface.get("id") or f"{component.get('id')}_{pin}"),
            str(component.get("id") or ""),
            component,
        ))
        return interface
    interface_id = f"{_slug(component.get('id'), 'component')}_{_slug(pin, 'pin')}"
    used = {str(item.get("id") or "") for item in interfaces if isinstance(item, Mapping)}
    base = interface_id
    ordinal = 2
    while interface_id in used:
        interface_id = f"{base}_{ordinal}"
        ordinal += 1
    interface: MutableMapping[str, Any] = {
        "id": interface_id,
        "component_id": str(component.get("id") or ""),
        "name": pin,
        "pin": pin,
        "interface_kind": kind,
        "kind": kind,
        "direction": direction,
        "protocol": protocol,
        "required": True,
        "optional": False,
        "required_for_operation": True,
        "bus_id": "",
        "net_id": "",
        "voltage_domain": voltage_domain,
        "logic_level": "",
        "current_role": "source" if kind == "power_source" else "sink" if kind == "power_input" else "none",
        "signal_role": signal_role,
        "signal_roles": [signal_role] if signal_role else [],
        "multiplicity": 1,
        "required_companion_interfaces": [],
        "confidence": 0.97,
        "source_of_truth": "declared_endpoint_first_pass_harness",
        "verification_status": "unverified",
        "traceability_paths": _inherited_traceability_paths(
            interface_id,
            str(component.get("id") or ""),
            component,
        ),
    }
    interfaces.append(interface)
    return interface


def _add_connection(
    connections: List[MutableMapping[str, Any]], used_ids: set[str], *, desired_id: str,
    source: Mapping[str, Any], target: Mapping[str, Any], source_pin: str, target_pin: str,
    label: str, interface: str, wire_kind: str, kind: str, protocol: str = "",
    link_mode: str = "", signal_roles: Optional[Sequence[str]] = None,
    source_interface_id: str = "", target_interface_id: str = "", confidence: float = 0.95,
    reason: str = "", assumptions: Optional[Sequence[str]] = None,
    compatibility_status: str = "unverified", description: str = "",
) -> MutableMapping[str, Any]:
    edge_id = _unique_id(used_ids, desired_id)
    source_id = str(source.get("id") or "")
    target_id = str(target.get("id") or "")
    edge: MutableMapping[str, Any] = {
        "id": edge_id,
        "from": source_id,
        "to": target_id,
        "source_component_id": source_id,
        "target_component_id": target_id,
        "label": label,
        "interface": interface,
        "wire_kind": wire_kind,
        "classification": "data" if wire_kind == "data" else "positive_power" if "GND" not in label.upper() else "ground",
        "connection_kind": "data" if wire_kind == "data" else "resource",
        "from_pin": source_pin,
        "to_pin": target_pin,
        "source_pin": source_pin,
        "target_pin": target_pin,
        "wire": label,
        "description": description or "Completed an omitted harness conductor using the architecture's declared physical endpoints.",
        "kind": kind,
        "direction": "output",
        "compatibility_status": compatibility_status,
        "reason": reason or "One compatible host and one exact endpoint mapping were declared; no part, rail, protocol or terminal was invented.",
        "assumptions": list(assumptions) if assumptions is not None else ["Verify terminal labels, rail capacity and selected-module pinout against current supplier documentation."],
        "confidence": confidence,
        "inferred": True,
        "repair_rule": "ARCHITECTURE.FIRST_PASS_HARNESS",
        "traceability_paths": _inherited_traceability_paths(
            edge_id,
            source_id or target_id,
            source,
            target,
        ),
    }
    if source_interface_id:
        edge["from_interface_id"] = edge["source_interface_id"] = source_interface_id
    if target_interface_id:
        edge["to_interface_id"] = edge["target_interface_id"] = target_interface_id
    if protocol:
        edge["protocol"] = protocol
    if link_mode:
        edge["link_mode"] = link_mode
    if signal_roles:
        edge["signal_roles"] = list(signal_roles)
    connections.append(edge)
    return edge


def _is_active_cooling_accessory(component: Mapping[str, Any]) -> bool:
    identity = _identity(component)
    if re.search(r"\b(?:passive heatsink|heat spreader|thermal pad only)\b", identity):
        return False
    return bool(re.search(
        r"\b(?:active cooler|cooling fan|processor fan|cpu fan|sbc fan|heatsink fan|blower fan|fan module)\b",
        identity,
    ))


def _is_host(component: Mapping[str, Any]) -> bool:
    kind = str(component.get("type") or "").strip().lower()
    identity = _identity(component)
    # Product-family names in an accessory label (for example an SBC active
    # cooler) must not promote that accessory into a second computer host.
    if _is_active_cooling_accessory(component):
        return False
    return kind in {"controller", "computer"} or bool(re.search(
        r"\b(?:microcontroller|controller board|flight controller|companion computer|single board computer|sbc|stm32|esp32|arduino|raspberry pi|jetson)\b",
        identity,
    ))


def _is_peripheral(component: Mapping[str, Any]) -> bool:
    if component.get("required") is False or component.get("optional") is True:
        return False
    kind = str(component.get("type") or "").strip().lower()
    identity = _identity(component)
    # An active compute cooler is an electrically powered host accessory even
    # when the model classifies it as Support.  Keep it in the live graph so
    # its fan-header supply/return and thermal ownership are explicit.
    if _is_active_cooling_accessory(component):
        return True
    if kind in {
        "power source", "power distribution", "regulator", "driver", "mechanical load",
        "mechanical structure", "tool", "support", "connector", "passive",
    }:
        return False
    if re.search(r"\b(?:battery|fuse|contactor|motor driver|h-?bridge|esc|gear ?motor|brushless motor|servo|heater|pump|solenoid|lamp|led strip)\b", identity):
        return False
    return kind in {"sensor", "communication", "display", "computer", "other", "actuator"} or bool(re.search(
        r"\b(?:sensor|receiver|transceiver|camera|imu|gps|gnss|module|display|storage|encoder|beeper|buzzer|radio|vtx|wifi|bluetooth)\b",
        identity,
    ))


def _used_pins(connections: Iterable[Mapping[str, Any]], component_id: str) -> set[str]:
    used: set[str] = set()
    for edge in connections:
        if _endpoint(edge, source=True) == component_id:
            used.add(_normalized_pin(_endpoint_pin(edge, source=True)))
        if _endpoint(edge, source=False) == component_id:
            used.add(_normalized_pin(_endpoint_pin(edge, source=False)))
    return used


def _uart_pairs(component: Mapping[str, Any], *, used: set[str]) -> List[Tuple[str, str, str]]:
    groups: Dict[str, Dict[str, str]] = {}
    for pin in _pin_values(component):
        compact = _normalized_pin(pin)
        match = (
            re.fullmatch(r"(?:UART|USART)?(?P<n>\d+)(?P<role>TX|RX)", compact)
            or re.fullmatch(r"(?P<role>TX|RX)(?P<n>\d+)", compact)
            or re.fullmatch(r"(?P<role>T|R)(?P<n>\d+)", compact)
        )
        if not match:
            continue
        role = "TX" if match.group("role") in {"TX", "T"} else "RX"
        groups.setdefault(match.group("n"), {})[role] = pin
    # Generic TX/RX pair without a number.
    tx = _find_pin(component, [r"^(?:UART_?)?TX$"])
    rx = _find_pin(component, [r"^(?:UART_?)?RX$"])
    if tx and rx:
        groups.setdefault("0", {}).update({"TX": tx, "RX": rx})
    output: List[Tuple[str, str, str]] = []
    for number in sorted(groups, key=lambda item: int(item)):
        tx = groups[number].get("TX", "")
        rx = groups[number].get("RX", "")
        if tx and rx and _normalized_pin(tx) not in used and _normalized_pin(rx) not in used:
            output.append((number, tx, rx))
    return output


def _allocate_semantic_uart_pair(
    host: MutableMapping[str, Any],
    connections: Sequence[Mapping[str, Any]],
) -> Tuple[str, str, str] | None:
    """Allocate one logical UART pair when topology is known but pad mapping is not.

    Architecture release needs a complete crossed transport, while the exact
    flight-controller header/pad can remain a schematic evidence obligation.
    This allocator never claims a supplier pin number: it creates a logical
    UARTn TX/RX pair marked ``requires_confirmation`` and only when the caller
    has already selected a unique host and a full-duplex UART peripheral.
    """
    host_id = str(host.get("id") or "")
    if not host_id:
        return None
    used = _used_pins(connections, host_id)
    declared_numbers = {number for number, _tx, _rx in _uart_pairs(host, used=set())}
    used_numbers: set[str] = set()
    for pin in used:
        match = re.search(r"(?:UART|USART)?(\d+)(?:TX|RX)$|(?:TX|RX)(\d+)$", pin)
        if match:
            used_numbers.add(next(value for value in match.groups() if value))
    for number in map(str, range(1, 17)):
        if number in declared_numbers or number in used_numbers:
            continue
        tx = f"UART{number}_TX"
        rx = f"UART{number}_RX"
        _append_semantic_pin(host, tx)
        _append_semantic_pin(host, rx)
        tx_if = _ensure_interface(host, pin=tx, kind="data", direction="output", protocol="uart", signal_role="TX")
        rx_if = _ensure_interface(host, pin=rx, kind="data", direction="input", protocol="uart", signal_role="RX")
        for interface in (tx_if, rx_if):
            interface.update({
                "confidence": 0.72,
                "verification_status": "requires_confirmation",
                "source_of_truth": "logical_uart_allocation",
                "inferred_terminal": True,
                "terminal_semantics": (
                    "Logical architecture UART allocation; verify the exact controller pad/header and availability before schematic release."
                ),
            })
        obligations = host.setdefault("verification_obligations", [])
        statement = f"Verify that the selected controller exposes an unused physical UART for logical UART{number}."
        if statement not in obligations:
            obligations.append(statement)
        return number, tx, rx
    return None


def _uart_pair_for_pin(component: Mapping[str, Any], pin: Any) -> Tuple[str, str, str] | None:
    """Return the complete UART pair containing ``pin`` when unambiguous."""
    normalized = _normalized_pin(pin)
    if not normalized:
        return None
    for pair in _uart_pairs(component, used=set()):
        _, tx, rx = pair
        if normalized in {_normalized_pin(tx), _normalized_pin(rx)}:
            return pair
    return None


def _uart_edge_local_role(edge: Mapping[str, Any], component_id: str) -> str:
    """Return TX/RX for one component endpoint when the edge is explicit."""
    source = _endpoint(edge, source=True) == component_id
    pin = _endpoint_pin(edge, source=source)
    values = [
        pin,
        edge.get("source_signal_role" if source else "target_signal_role"),
        edge.get("from_signal_role" if source else "to_signal_role"),
    ]
    roles: set[str] = set()
    for value in values:
        text = _normalized_pin(value)
        if re.search(r"(?:^|UART\d*|USART\d*|SERIAL\d*)TX$", text) or text == "TX":
            roles.add("TX")
        if re.search(r"(?:^|UART\d*|USART\d*|SERIAL\d*)RX$", text) or text == "RX":
            roles.add("RX")
    if len(roles) == 1:
        return next(iter(roles))
    return ""


def _uart_edges_between(
    connections: Iterable[MutableMapping[str, Any]],
    left: str,
    right: str,
) -> List[MutableMapping[str, Any]]:
    output: List[MutableMapping[str, Any]] = []
    for edge in connections:
        if {_endpoint(edge, source=True), _endpoint(edge, source=False)} != {left, right}:
            continue
        blob = _text(
            edge.get("protocol"), edge.get("interface"), edge.get("label"),
            edge.get("description"), edge.get("from_pin"), edge.get("to_pin"),
        ).lower()
        if re.search(r"\b(?:uart|serial|crsf|smartaudio|smart audio|tramp|tx|rx)\b", blob):
            output.append(edge)
    return output


def _normalize_one_wire_uart_control(
    peripheral: MutableMapping[str, Any],
    host: MutableMapping[str, Any],
    edges: Sequence[MutableMapping[str, Any]],
) -> bool:
    """Canonicalize SmartAudio/Tramp-style one-conductor control as simplex.

    The physical module may advertise "UART" in broad product prose, but the
    selected operating relationship is a single host-TX to device-control
    conductor.  Treating that as conventional full duplex creates a false
    TX/RX blocker and can cause repair to add a non-existent return channel.
    """
    identity = _identity(peripheral)
    peripheral_id = str(peripheral.get("id") or "")
    host_id = str(host.get("id") or "")
    control_edges = []
    for edge in edges:
        edge_text = _text(
            edge.get("label"), edge.get("interface"), edge.get("description"),
            edge.get("from_pin"), edge.get("to_pin"), edge.get("source_pin"),
            edge.get("target_pin"), edge.get("source_signal_role"),
            edge.get("target_signal_role"),
        ).lower()
        if re.search(r"\b(?:smartaudio|smart audio|tramp|control|ctrl|\bsa\b)\b", edge_text):
            control_edges.append(edge)
    if len(control_edges) != 1:
        return False
    named_one_wire = bool(re.search(
        r"\b(?:smartaudio|smart audio|tramp|one[ -]?wire serial control)\b",
        identity,
    ))
    # Analog VTX control is conventionally a single FC-TX conductor.  Models
    # sometimes label the selected edge only as ``CONTROL`` while also tagging
    # the component broadly as UART-capable.  Treat that exact one-edge VTX
    # topology as simplex unless the model actually exposed a conventional TX
    # and RX pair on the device.
    vtx_one_wire = bool(
        re.search(r"\b(?:vtx|video transmitter|video tx)\b", identity)
        and not (
            _find_pin(peripheral, [r"^(?:TX|TXD|UART_TX|SERIAL_TX)$"])
            and _find_pin(peripheral, [r"^(?:RX|RXD|UART_RX|SERIAL_RX)$"])
        )
    )
    if not (named_one_wire or vtx_one_wire):
        return False
    edge = control_edges[0]
    # Only canonicalize the physically meaningful host -> peripheral control
    # direction.  A reversed or ambiguous edge remains visible to validation.
    if _endpoint(edge, source=True) != host_id or _endpoint(edge, source=False) != peripheral_id:
        return False
    source_pin = _endpoint_pin(edge, source=True) or "UART_TX"
    target_pin = _endpoint_pin(edge, source=False) or "CONTROL"
    host_if = _ensure_interface(
        host, pin=source_pin, kind="control", direction="output",
        protocol="uart", signal_role="TX",
    )
    peripheral_if = _ensure_interface(
        peripheral, pin=target_pin, kind="control", direction="input",
        protocol="uart", signal_role="RX",
    )
    edge.update({
        "protocol": "uart",
        "link_mode": "simplex_tx",
        "classification": "control",
        "connection_kind": "control",
        "kind": "control",
        "wire_kind": "data",
        "source_signal_role": "TX",
        "target_signal_role": "RX",
        "signal_roles": ["TX", "RX", "CONTROL"],
        "from_interface_id": str(host_if.get("id") or ""),
        "source_interface_id": str(host_if.get("id") or ""),
        "to_interface_id": str(peripheral_if.get("id") or ""),
        "target_interface_id": str(peripheral_if.get("id") or ""),
        "repair_rule": edge.get("repair_rule") or "ARCHITECTURE.ONE_WIRE_UART_CONTROL",
        "compatibility_status": edge.get("compatibility_status") or "unverified",
    })
    peripheral["uart_mode"] = "simplex_rx"
    peripheral["link_mode"] = "simplex_rx"
    return True


_STANDARD_HOST_BUS_PATTERNS: Dict[str, Tuple[str, ...]] = {
    # These are architecture-level host dependencies.  A single logical edge
    # represents the selected module/socket relationship; pin-level lane,
    # impedance, connector and enumeration details stay visible verification
    # work for schematic release.
    "pcie": (
        r"\bpcie\b", r"\bpci express\b", r"\bm\.?2(?: key)?[ -]?[aemb]\b",
        r"\bkey[ -]?e\b", r"\bmini[ -]?pcie\b",
    ),
    "usb": (
        r"\busb(?:[ -]?(?:2|3)(?:\.\d)?)?\b", r"\busb[-/]?c\b",
        r"\btype[ -]?c\b", r"\bupstream usb\b", r"\bdownstream usb\b",
    ),
    "sdio": (r"\bsdio\b", r"\bsd i/o\b", r"\bsecure digital i/o\b"),
    "ethernet": (r"\bethernet\b", r"\brgmii\b", r"\brmii\b", r"\bmii\b"),
}


def _standard_host_buses(component: Mapping[str, Any]) -> set[str]:
    blob = _identity(component)
    output: set[str] = set()
    for explicit in (
        component.get("operating_protocol"), component.get("selected_protocol"),
        component.get("provisional_host_bus"), component.get("host_bus_mode"),
    ):
        value = str(explicit or "").strip().lower()
        if value in _STANDARD_HOST_BUS_PATTERNS:
            output.add(value)
    for interface in _list(component.get("typed_interfaces")):
        if not isinstance(interface, Mapping):
            continue
        protocol = str(interface.get("protocol") or "").strip().lower().replace("pci express", "pcie")
        if protocol in _STANDARD_HOST_BUS_PATTERNS:
            output.add(protocol)
    for capability in _list(component.get("capabilities")):
        value = str(capability.get("name") or capability.get("kind") or capability.get("id") or "") if isinstance(capability, Mapping) else str(capability or "")
        value = value.strip().lower().replace("pci express", "pcie")
        if value in _STANDARD_HOST_BUS_PATTERNS:
            output.add(value)
    for protocol, patterns in _STANDARD_HOST_BUS_PATTERNS.items():
        if any(re.search(pattern, blob, re.I) for pattern in patterns):
            output.add(protocol)
    return output


def _is_host_attached_module(component: Mapping[str, Any]) -> bool:
    """Identify an internal module that requires one compute-host boundary."""
    identity = _identity(component)
    if re.search(r"\b(?:external|access point|router|hotspot|base station|self[- ]?powered)\b", identity):
        return False
    capabilities = {
        str(value.get("name") or value.get("kind") or value.get("id") or "").strip().lower()
        if isinstance(value, Mapping) else str(value or "").strip().lower()
        for value in _list(component.get("capabilities"))
    }
    if capabilities & {"host_attached_module", "internal_module", "compute_peripheral"}:
        return True
    return bool(re.search(
        r"\b(?:wi[ -]?fi|wireless|bluetooth|cellular|lte|5g|modem|network adapter|"
        r"radio module|storage module|ssd|nvme|accelerator module|coprocessor module)\b",
        identity,
    ))


def _choose_provisional_host_bus(
    peripheral: MutableMapping[str, Any],
    hosts: Sequence[MutableMapping[str, Any]],
) -> MutableMapping[str, Any] | None:
    """Choose a conservative provisional host bus when one owner is unambiguous.

    USB is preferred because it makes the fewest assumptions about lane/keying
    details. The dependency remains explicitly unverified and therefore does
    not claim that an exact socket or selected module has been proven.
    """
    if not _is_host_attached_module(peripheral):
        return None
    explicit_host_id = str(
        peripheral.get("host_component_id")
        or peripheral.get("parent_component_id")
        or peripheral.get("compute_host_id")
        or ""
    )
    scored: List[Tuple[int, MutableMapping[str, Any]]] = []
    peripheral_buses = _standard_host_buses(peripheral)
    for host in hosts:
        host_id = str(host.get("id") or "")
        if explicit_host_id and host_id != explicit_host_id:
            continue
        identity = _identity(host)
        kind = str(host.get("type") or host.get("category") or "").strip().lower()
        score = 0
        if kind == "computer":
            score += 100
        if re.search(r"\b(?:companion computer|single board computer|sbc|processor module|compute module|jetson|raspberry pi)\b", identity):
            score += 90
        if kind == "controller" or re.search(r"\b(?:microcontroller|mcu|stm32|esp32|arduino|controller board)\b", identity):
            score += 35
        if explicit_host_id and host_id == explicit_host_id:
            score += 200
        score += 20 * len(peripheral_buses & _standard_host_buses(host))
        if score > 0:
            scored.append((score, host))
    scored.sort(key=lambda item: (-item[0], str(item[1].get("id") or "")))
    if not scored or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    host = scored[0][1]
    host_buses = _standard_host_buses(host)
    protocol = next((value for value in ("usb", "pcie", "sdio", "ethernet") if value in host_buses), "usb")
    peripheral["host_component_id"] = str(host.get("id") or "")
    peripheral["provisional_host_bus"] = protocol
    peripheral["operating_protocol"] = protocol
    peripheral["host_bus_selection_status"] = "requires_confirmation"
    assumptions = peripheral.setdefault("assumptions", [])
    if not isinstance(assumptions, list):
        assumptions = [assumptions]
        peripheral["assumptions"] = assumptions
    statement = (
        f"Provisional {protocol.upper()} host attachment selected because this required internal module has one canonical compute owner; "
        "verify the exact socket, connector, voltage, driver, and antenna/regulatory support before schematic release."
    )
    if statement not in assumptions:
        assumptions.append(statement)
    return host


def _protocols(component: Mapping[str, Any]) -> set[str]:
    blob = _identity(component)
    analog_camera_contract = component.get("domain_specialization") == "analog_video_camera"
    verified_camera_uart = bool(
        (component.get("analog_video_contract") or {}).get("full_duplex_uart_verified")
    )
    pins = {_normalized_pin(pin) for pin in _pin_values(component)}
    protocols: set[str] = set(_standard_host_buses(component))
    if (
        not analog_camera_contract or verified_camera_uart
    ) and (
        _uart_pairs(component, used=set())
        or ({"TX", "RX"} <= pins)
        or re.search(r"\b(?:uart|usart)\s*\d*\b|\b(?:serial|crsf|smartaudio|smart audio|tramp)\b", blob)
    ):
        protocols.add("uart")
    if {"SDA", "SCL"} <= pins or re.search(r"\bi2c\s*\d*\b", blob):
        protocols.add("i2c")
    if ("SCLK" in pins or "SCK" in pins) and ("MOSI" in pins or "MISO" in pins) or re.search(r"\bspi\s*\d*\b", blob):
        protocols.add("spi")
    if re.search(r"\b(?:analog|cvbs|video)\b", blob) or pins & {"VIDEO", "VIDEOOUT", "VIDEOIN", "CVBS", "AOUT", "ANALOGOUT"}:
        protocols.add("analog")
    return protocols


def _candidate_hosts(peripheral: Mapping[str, Any], hosts: Sequence[MutableMapping[str, Any]], connections: Sequence[Mapping[str, Any]]) -> List[MutableMapping[str, Any]]:
    peripheral_id = str(peripheral.get("id") or "")
    # An existing non-mechanical relationship is stronger evidence than a
    # protocol label.  Model output often names a CRSF/video/control edge but
    # omits TX/RX or supply metadata on the component itself.  When exactly one
    # controller is already connected, use that host rather than discarding the
    # repair because the protocol parser could not recognize the prose.
    connected_hosts: List[MutableMapping[str, Any]] = []
    for host in hosts:
        host_id = str(host.get("id") or "")
        for edge in connections:
            if {_endpoint(edge, source=True), _endpoint(edge, source=False)} != {peripheral_id, host_id}:
                continue
            blob = _text(
                edge.get("kind"), edge.get("wire_kind"), edge.get("classification"),
                edge.get("interface"), edge.get("label"), edge.get("description"),
            ).lower()
            if not re.search(r"\b(?:mechanical|mount|structural|wireless|over[- ]?air)\b", blob):
                connected_hosts.append(host)
                break
    if len(connected_hosts) == 1:
        return connected_hosts

    protocols = _protocols(peripheral)
    candidates: List[MutableMapping[str, Any]] = []
    for host in hosts:
        host_protocols = _protocols(host)
        if protocols & host_protocols:
            candidates.append(host)
            continue
        # A named one-wire control endpoint can be paired even without a generic protocol label.
        if _find_pin(peripheral, [r"^(?:EN|ENABLE|CTRL|CONTROL|SIGNAL|BEEP|BUZZ|SA|SMARTAUDIO|TRAMP)$"]) and _find_pin(
            host, [r"^(?:EN|ENABLE|CTRL|CONTROL|SIGNAL|BEEP|BUZZ|BUZ-|BUZZER|TX\d+|UART\d+_TX)$"]
        ):
            candidates.append(host)
    # Prefer an already-connected host if there is exactly one; otherwise only
    # return a unique compatible host. This avoids silently choosing between two controllers.
    connected = [
        host for host in candidates
        if _edge_between(connections, peripheral_id, str(host.get("id") or ""))
    ]
    if len(connected) == 1:
        return connected
    if candidates:
        return candidates

    # A removable/network/storage module with a declared host bus may still be
    # omitted from the compute board's generated interface list.  When the
    # architecture contains exactly one computer-class owner, represent that
    # dependency provisionally instead of leaving the required module isolated.
    # This does not certify the slot/connector: _ensure_standard_host_bus marks
    # any synthesized host endpoint as requiring confirmation.
    if _standard_host_buses(peripheral):
        explicit_host_id = str(
            peripheral.get("host_component_id")
            or peripheral.get("parent_component_id")
            or peripheral.get("compute_host_id")
            or ""
        )
        if explicit_host_id:
            explicit = [host for host in hosts if str(host.get("id") or "") == explicit_host_id]
            if len(explicit) == 1:
                return explicit
        computers = [
            host for host in hosts
            if str(host.get("type") or "").strip().lower() == "computer"
            or re.search(r"\b(?:companion computer|single board computer|sbc|processor module|compute module)\b", _identity(host))
        ]
        if len(computers) == 1:
            return computers

    provisional_host = _choose_provisional_host_bus(peripheral, hosts)
    if provisional_host is not None:
        return [provisional_host]
    return candidates


def _host_score(
    peripheral: Mapping[str, Any],
    host: Mapping[str, Any],
    connections: Sequence[Mapping[str, Any]],
) -> int:
    """Rank a controller for an otherwise orphaned peripheral.

    This is deliberately architecture-level reasoning, not a hidden claim
    about an exact MCU pin.  A unique winner lets Maverick materialize a
    provisional operating bundle and keep exact pin allocation as a visible
    verification item instead of leaving the entire component isolated.
    """
    peripheral_identity = _identity(peripheral)
    host_identity = _identity(host)
    score = 0
    peripheral_protocols = _protocols(peripheral)
    host_protocols = _protocols(host)
    score += 5 * len(peripheral_protocols & host_protocols)

    if _is_active_cooling_accessory(peripheral):
        if re.search(r"\b(?:computer|processor|single board computer|sbc|raspberry pi|jetson|beaglebone)\b", host_identity):
            score += 10
        # Product-family overlap is strong ownership evidence, while the final
        # electrical pin and fan-control mode remain unverified.
        for family in ("raspberry pi", "jetson", "beaglebone", "orange pi", "rock pi"):
            if family in peripheral_identity and family in host_identity:
                score += 12

    if re.search(r"\b(?:imu|inertial|ultrasonic|sonar|range sensor|distance sensor)\b", peripheral_identity):
        if re.search(r"\b(?:stm32|esp32|arduino|microcontroller|real[- ]?time|safety controller)\b", host_identity):
            score += 8
        if re.search(r"\b(?:jetson|raspberry pi|companion computer|single board computer|sbc)\b", host_identity):
            score += 2

    pins = {_normalized_pin(pin) for pin in _pin_values(host)}
    if re.search(r"\b(?:ultrasonic|sonar)\b", peripheral_identity):
        if any(re.fullmatch(r"(?:GPIO|PA|PB|PC|PD|PE|PF)\d+", pin) for pin in pins):
            score += 5
        if pins & {"TRIG", "ECHO", "TRIGGER"}:
            score += 4
    if re.search(r"\b(?:imu|inertial)\b", peripheral_identity):
        if {"SDA", "SCL"} <= pins or any(pin.endswith("SDA") for pin in pins) and any(pin.endswith("SCL") for pin in pins):
            score += 6

    host_id = str(host.get("id") or "")
    for edge in connections:
        if host_id not in {_endpoint(edge, source=True), _endpoint(edge, source=False)}:
            continue
        other = _endpoint(edge, source=False) if _endpoint(edge, source=True) == host_id else _endpoint(edge, source=True)
        if other and other != str(peripheral.get("id") or ""):
            score += 1
    return score


def _preferred_host(
    peripheral: Mapping[str, Any],
    hosts: Sequence[MutableMapping[str, Any]],
    connections: Sequence[Mapping[str, Any]],
) -> MutableMapping[str, Any] | None:
    candidates = _candidate_hosts(peripheral, hosts, connections)
    if len(candidates) == 1:
        return candidates[0]

    peripheral_identity = _identity(peripheral)
    # Keep the broad conservative contract for ordinary radios/displays/etc.
    # The scored fallback also covers required internal host-attached modules.
    # A unique computer-class winner may own a provisional USB/PCIe/SDIO link;
    # exact connector and lane evidence remains a verification item.
    host_attached = _is_host_attached_module(peripheral)
    if not host_attached and not _is_active_cooling_accessory(peripheral) and not re.search(r"\b(?:imu|inertial|ultrasonic|sonar|range sensor|distance sensor)\b", peripheral_identity):
        return None

    # Do not resolve a genuine multi-controller UART/I2C/SPI ambiguity merely
    # because one controller happens to have more unrelated graph edges.  That
    # degree heuristic is useful for a single compute owner of USB/PCIe/SDIO
    # modules, but it is not evidence that a serial radio belongs to one of two
    # equally compatible MCUs. Existing peripheral-host edges and explicit host
    # IDs were already handled above.
    explicit_host_id = str(
        peripheral.get("host_component_id")
        or peripheral.get("parent_component_id")
        or peripheral.get("compute_host_id")
        or ""
    )
    if len(candidates) > 1 and not explicit_host_id and not _standard_host_buses(peripheral):
        return None

    pool = list(candidates or hosts)
    if host_attached:
        provisional = _choose_provisional_host_bus(peripheral, pool)
        if provisional is not None:
            return provisional
    ranked = sorted(
        ((_host_score(peripheral, host, connections), host) for host in pool),
        key=lambda item: item[0],
        reverse=True,
    )
    if not ranked or ranked[0][0] <= 0:
        return None
    # Require a unique design-level winner. Exact physical pin assignment is
    # still marked unverified on any semantic endpoints synthesized below.
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
        return None
    return ranked[0][1]


def _ensure_uart(
    peripheral: MutableMapping[str, Any], host: MutableMapping[str, Any],
    connections: List[MutableMapping[str, Any]], used_ids: set[str],
) -> bool:
    peripheral_id = str(peripheral.get("id") or "")
    host_id = str(host.get("id") or "")
    existing_edges = _uart_edges_between(connections, peripheral_id, host_id)
    if _normalize_one_wire_uart_control(peripheral, host, existing_edges):
        return True

    p_tx = _find_pin(peripheral, [r"^(?:TX|TXD|UART_TX|SERIAL_TX|CRSF_TX)$"])
    p_rx = _find_pin(peripheral, [r"^(?:RX|RXD|UART_RX|SERIAL_RX|CRSF_RX)$"])

    identity = _identity(peripheral)
    explicit_mode = _text(
        peripheral.get("uart_mode"), peripheral.get("link_mode"),
        peripheral.get("duplex"), peripheral.get("communication_mode"),
    ).lower()
    explicitly_simplex = bool(re.search(
        r"\b(?:simplex|one[ -]?way|unidirectional|tx[ -]?only|rx[ -]?only|single[ -]?wire|half[ -]?duplex)\b",
        explicit_mode,
    ))
    explicitly_full_duplex = bool(
        re.search(r"\b(?:full[ -]?duplex|bidirectional|crsf|expresslrs)\b", f"{identity} {explicit_mode}")
        or (p_tx and p_rx and not explicitly_simplex)
        # GNSS modules are commonly emitted with one missing logical endpoint
        # even when the selected architecture declares a normal UART control/
        # telemetry relationship. Complete the logical pair and leave exact
        # physical pad availability as a verification obligation.
        or (bool(p_tx or p_rx) and re.search(r"\b(?:gps|gnss|navigation receiver)\b", identity))
    )

    # Recover the host UART pair already selected by the model.  This matters
    # when one conductor exists: the ordinary "unused pair" search correctly
    # excludes that UART, but the missing companion must use the same pair.
    pair_candidates: List[Tuple[str, str, str]] = []
    for edge in existing_edges:
        host_is_source = _endpoint(edge, source=True) == host_id
        host_pin = _endpoint_pin(edge, source=host_is_source)
        pair = _uart_pair_for_pin(host, host_pin)
        if pair and pair not in pair_candidates:
            pair_candidates.append(pair)
    pair = pair_candidates[0] if len(pair_candidates) == 1 else None
    if pair is None:
        pair = next(iter(_uart_pairs(host, used=_used_pins(connections, host_id))), None)
    if not pair and explicitly_full_duplex:
        pair = _allocate_semantic_uart_pair(host, connections)
    if not pair:
        # An existing explicit simplex conductor is already a complete link.
        return bool(existing_edges and explicitly_simplex)
    number, h_tx, h_rx = pair

    device_tx_edge: MutableMapping[str, Any] | None = None
    device_rx_edge: MutableMapping[str, Any] | None = None
    for edge in existing_edges:
        peripheral_role = _uart_edge_local_role(edge, peripheral_id)
        host_role = _uart_edge_local_role(edge, host_id)
        if peripheral_role == "TX" and host_role in {"", "RX"}:
            device_tx_edge = edge
        elif peripheral_role == "RX" and host_role in {"", "TX"}:
            device_rx_edge = edge
        elif host_role == "RX" and peripheral_role == "":
            device_tx_edge = edge
        elif host_role == "TX" and peripheral_role == "":
            device_rx_edge = edge

    # A CRSF/ExpressLRS or explicitly full-duplex device must expose both
    # logical endpoints.  Adding semantic terminals here does not claim a
    # supplier pad number; it merely preserves the already-selected protocol
    # contract so the missing conductor can be completed transactionally.
    if explicitly_full_duplex:
        if not p_tx:
            _append_semantic_pin(peripheral, "CRSF_TX" if re.search(r"\b(?:crsf|expresslrs)\b", identity) else "UART_TX")
            p_tx = _find_pin(peripheral, [r"^(?:TX|TXD|UART_TX|SERIAL_TX|CRSF_TX)$"])
        if not p_rx:
            _append_semantic_pin(peripheral, "CRSF_RX" if re.search(r"\b(?:crsf|expresslrs)\b", identity) else "UART_RX")
            p_rx = _find_pin(peripheral, [r"^(?:RX|RXD|UART_RX|SERIAL_RX|CRSF_RX)$"])

    added = False
    if p_tx and device_tx_edge is None:
        p_if = _ensure_interface(peripheral, pin=p_tx, kind="data", direction="output", protocol="uart", signal_role="TX")
        h_if = _ensure_interface(host, pin=h_rx, kind="data", direction="input", protocol="uart", signal_role="RX")
        _add_connection(
            connections, used_ids, desired_id=f"{peripheral_id}_tx_to_{host_id}_rx{number}",
            source=peripheral, target=host, source_pin=p_tx, target_pin=h_rx,
            label="UART_DEVICE_TX_TO_HOST_RX", interface=f"UART{number}", wire_kind="data", kind="data",
            protocol="uart", link_mode="full_duplex" if p_rx else "simplex_tx", signal_roles=["TX", "RX"],
            source_interface_id=str(p_if.get("id") or ""), target_interface_id=str(h_if.get("id") or ""),
        )
        added = True
    elif device_tx_edge is not None:
        device_tx_edge.update({
            "protocol": "uart",
            "link_mode": "full_duplex" if explicitly_full_duplex or p_rx else "simplex_tx",
            "source_signal_role": "TX" if _endpoint(device_tx_edge, source=True) == peripheral_id else "RX",
            "target_signal_role": "RX" if _endpoint(device_tx_edge, source=False) == host_id else "TX",
            "signal_roles": ["TX", "RX"],
        })

    if p_rx and device_rx_edge is None and not explicitly_simplex:
        h_if = _ensure_interface(host, pin=h_tx, kind="data", direction="output", protocol="uart", signal_role="TX")
        p_if = _ensure_interface(peripheral, pin=p_rx, kind="data", direction="input", protocol="uart", signal_role="RX")
        _add_connection(
            connections, used_ids, desired_id=f"{host_id}_tx{number}_to_{peripheral_id}_rx",
            source=host, target=peripheral, source_pin=h_tx, target_pin=p_rx,
            label="UART_HOST_TX_TO_DEVICE_RX", interface=f"UART{number}", wire_kind="data", kind="data",
            protocol="uart", link_mode="full_duplex" if p_tx else "simplex_tx", signal_roles=["TX", "RX"],
            source_interface_id=str(h_if.get("id") or ""), target_interface_id=str(p_if.get("id") or ""),
        )
        added = True
    elif device_rx_edge is not None:
        device_rx_edge.update({
            "protocol": "uart",
            "link_mode": "full_duplex" if explicitly_full_duplex or p_tx else "simplex_tx",
            "source_signal_role": "TX" if _endpoint(device_rx_edge, source=True) == host_id else "RX",
            "target_signal_role": "RX" if _endpoint(device_rx_edge, source=False) == peripheral_id else "TX",
            "signal_roles": ["TX", "RX"],
        })

    # If the device exposes only one direction, make that intent explicit so
    # validation does not mistake a valid telemetry/control link for an
    # incomplete full-duplex bus.
    if (p_tx and not p_rx) or (p_rx and not p_tx) or explicitly_simplex:
        peripheral["uart_mode"] = peripheral.get("uart_mode") or ("simplex_tx" if p_tx else "simplex_rx")
        peripheral["link_mode"] = peripheral.get("link_mode") or peripheral["uart_mode"]

    return added or bool(existing_edges)


def _ensure_i2c(
    peripheral: MutableMapping[str, Any], host: MutableMapping[str, Any],
    connections: List[MutableMapping[str, Any]], used_ids: set[str],
) -> bool:
    peripheral_id = str(peripheral.get("id") or "")
    host_id = str(host.get("id") or "")
    p_sda = _find_pin(peripheral, [r"^SDA$"])
    p_scl = _find_pin(peripheral, [r"^SCL$"])
    h_sda = _find_pin(host, [r"^(?:I2C\d*_)?SDA$"])
    h_scl = _find_pin(host, [r"^(?:I2C\d*_)?SCL$"])
    if not all((p_sda, p_scl, h_sda, h_scl)):
        return False
    added = False
    for role, source_pin, target_pin in (("SDA", h_sda, p_sda), ("SCL", h_scl, p_scl)):
        if _edge_between(connections, peripheral_id, host_id, rf"\b{role}\b"):
            continue
        h_if = _ensure_interface(host, pin=source_pin, kind="data", direction="bidirectional", protocol="i2c", signal_role=role)
        p_if = _ensure_interface(peripheral, pin=target_pin, kind="data", direction="bidirectional", protocol="i2c", signal_role=role)
        _add_connection(
            connections, used_ids, desired_id=f"{host_id}_to_{peripheral_id}_i2c_{role.lower()}",
            source=host, target=peripheral, source_pin=source_pin, target_pin=target_pin,
            label=f"I2C_{role}", interface="I2C bus", wire_kind="data", kind="data", protocol="i2c",
            link_mode="shared_bus", signal_roles=[role], source_interface_id=str(h_if.get("id") or ""),
            target_interface_id=str(p_if.get("id") or ""), confidence=0.97,
        )
        added = True
    return added


def _ensure_spi(
    peripheral: MutableMapping[str, Any], host: MutableMapping[str, Any],
    connections: List[MutableMapping[str, Any]], used_ids: set[str],
) -> bool:
    peripheral_id = str(peripheral.get("id") or "")
    host_id = str(host.get("id") or "")
    p_clock = _find_pin(peripheral, [r"^(?:SCLK|SCK|CLK)$"])
    p_mosi = _find_pin(peripheral, [r"^(?:MOSI|SDI|DIN)$"])
    p_miso = _find_pin(peripheral, [r"^(?:MISO|SDO|DOUT)$"])
    p_cs = _find_pin(peripheral, [r"^(?:CS|CSN|NSS|SS)$"])
    h_clock = _find_pin(host, [r"^(?:SPI\d*_)?(?:SCLK|SCK|CLK)$"])
    h_mosi = _find_pin(host, [r"^(?:SPI\d*_)?(?:MOSI|SDO|DOUT)$"])
    h_miso = _find_pin(host, [r"^(?:SPI\d*_)?(?:MISO|SDI|DIN)$"])
    used_host = _used_pins(connections, host_id)
    h_cs = _find_pin(
        host,
        [r"^(?:SPI\d*_)?(?:CS|CSN|NSS|SS)\d*$"],
        exclude=[rf"^{re.escape(pin)}$" for pin in used_host if pin],
    )
    required = [("SCLK", h_clock, p_clock, "output", "input"), ("MOSI", h_mosi, p_mosi, "output", "input")]
    optional = [("MISO", p_miso, h_miso, "output", "input"), ("CS", h_cs, p_cs, "output", "input")]
    if any(not source or not target for _, source, target, _, _ in required):
        return False
    if p_cs and not h_cs:
        return False
    added = False
    for role, source_pin, target_pin, source_direction, target_direction in [*required, *optional]:
        if not source_pin or not target_pin:
            continue
        source_component, target_component = (peripheral, host) if role == "MISO" else (host, peripheral)
        role_matcher = r"\b(?:SCLK|SCK)\b" if role == "SCLK" else rf"\b{role}\b"
        if _edge_between(connections, peripheral_id, host_id, role_matcher):
            continue
        source_if = _ensure_interface(source_component, pin=source_pin, kind="data", direction=source_direction, protocol="spi", signal_role=role)
        target_if = _ensure_interface(target_component, pin=target_pin, kind="data", direction=target_direction, protocol="spi", signal_role=role)
        _add_connection(
            connections, used_ids, desired_id=f"{source_component.get('id')}_to_{target_component.get('id')}_spi_{role.lower()}",
            source=source_component, target=target_component, source_pin=source_pin, target_pin=target_pin,
            label=f"SPI_{role}", interface="SPI bus", wire_kind="data", kind="data", protocol="spi",
            link_mode="full_duplex", signal_roles=[role], source_interface_id=str(source_if.get("id") or ""),
            target_interface_id=str(target_if.get("id") or ""), confidence=0.96,
        )
        added = True
    return added


def _ensure_analog(
    peripheral: MutableMapping[str, Any], host: MutableMapping[str, Any],
    connections: List[MutableMapping[str, Any]], used_ids: set[str],
) -> bool:
    peripheral_id = str(peripheral.get("id") or "")
    host_id = str(host.get("id") or "")
    if _edge_between(connections, peripheral_id, host_id, r"\b(?:analog|video|cvbs|adc|aout)\b"):
        return True
    p_out = _find_pin(peripheral, [r"^(?:VIDEO|VIDEO_OUT|CVBS|CVBS_OUT|AOUT|ANALOG_OUT|SIGNAL_OUT|OUT)$"])
    h_in = _find_pin(host, [r"^(?:CAM|CAM_IN|VIDEO_IN|CVBS_IN|ADC\d*|ANALOG_IN|AIN\d*)$"])
    if p_out and h_in:
        p_if = _ensure_interface(peripheral, pin=p_out, kind="data", direction="output", protocol="analog", signal_role="ANALOG")
        h_if = _ensure_interface(host, pin=h_in, kind="data", direction="input", protocol="analog", signal_role="ANALOG")
        _add_connection(
            connections, used_ids, desired_id=f"{peripheral_id}_analog_to_{host_id}", source=peripheral,
            target=host, source_pin=p_out, target_pin=h_in, label="ANALOG_SIGNAL_TO_HOST",
            interface="analog signal", wire_kind="data", kind="data", protocol="analog",
            source_interface_id=str(p_if.get("id") or ""), target_interface_id=str(h_if.get("id") or ""),
        )
        return True
    h_out = _find_pin(host, [r"^(?:VTX|VTX_OUT|VIDEO_OUT|CVBS_OUT|DAC\d*|ANALOG_OUT|AOUT)$"])
    p_in = _find_pin(peripheral, [r"^(?:VIDEO_IN|CVBS_IN|AIN|ANALOG_IN|SIGNAL_IN|IN)$"])
    if h_out and p_in:
        h_if = _ensure_interface(host, pin=h_out, kind="data", direction="output", protocol="analog", signal_role="ANALOG")
        p_if = _ensure_interface(peripheral, pin=p_in, kind="data", direction="input", protocol="analog", signal_role="ANALOG")
        _add_connection(
            connections, used_ids, desired_id=f"{host_id}_analog_to_{peripheral_id}", source=host,
            target=peripheral, source_pin=h_out, target_pin=p_in, label="ANALOG_SIGNAL_FROM_HOST",
            interface="analog signal", wire_kind="data", kind="data", protocol="analog",
            source_interface_id=str(h_if.get("id") or ""), target_interface_id=str(p_if.get("id") or ""),
        )
        return True
    return False


def _ensure_control(
    peripheral: MutableMapping[str, Any], host: MutableMapping[str, Any],
    connections: List[MutableMapping[str, Any]], used_ids: set[str],
) -> bool:
    peripheral_id = str(peripheral.get("id") or "")
    host_id = str(host.get("id") or "")
    if _edge_between(connections, peripheral_id, host_id, r"\b(?:enable|control|signal|beep|buzzer|smartaudio|tramp)\b"):
        return True
    p_control = _find_pin(peripheral, [r"^(?:EN|ENABLE|CTRL|CONTROL|SIGNAL|BEEP|BUZZ|SA|SMARTAUDIO|SMART_AUDIO|TRAMP)$"])
    if not p_control:
        return False
    smart_serial = bool(re.search(r"^(?:SA|SMARTAUDIO|SMART_AUDIO|TRAMP)$", p_control, re.I))
    if smart_serial:
        pair = next(iter(_uart_pairs(host, used=_used_pins(connections, host_id))), None)
        h_control = pair[1] if pair else _find_pin(host, [r"^(?:TX\d+|UART\d+_TX|USART\d+_TX)$"])
        protocol = "uart"
    else:
        identity = _identity(peripheral)
        patterns = [r"^(?:BUZ-|BUZZER|BEEP)$"] if re.search(r"\b(?:beeper|buzzer)\b", identity) else [r"^(?:EN|ENABLE|CTRL|CONTROL|SIGNAL|GPIO\d*)$"]
        h_control = _find_pin(host, patterns)
        protocol = "gpio"
    if not h_control:
        return False
    h_if = _ensure_interface(host, pin=h_control, kind="control", direction="output", protocol=protocol, signal_role="TX" if protocol == "uart" else "CONTROL")
    p_if = _ensure_interface(peripheral, pin=p_control, kind="control", direction="input", protocol=protocol, signal_role="RX" if protocol == "uart" else "CONTROL")
    _add_connection(
        connections, used_ids, desired_id=f"{host_id}_control_to_{peripheral_id}", source=host,
        target=peripheral, source_pin=h_control, target_pin=p_control, label="MODULE_CONTROL",
        interface=f"{protocol} control", wire_kind="data", kind="control", protocol=protocol,
        link_mode="simplex_tx", signal_roles=["TX", "RX"] if protocol == "uart" else ["CONTROL"],
        source_interface_id=str(h_if.get("id") or ""), target_interface_id=str(p_if.get("id") or ""),
    )
    return True


def _ensure_semantic_sensor_control(
    peripheral: MutableMapping[str, Any], host: MutableMapping[str, Any],
    connections: List[MutableMapping[str, Any]], used_ids: set[str],
) -> bool:
    """Materialize a provisional control bundle for an orphaned sensor bank.

    Generated system architecture often names an array (for example, four
    ultrasonic sensors) without allocating every MCU GPIO.  Leaving the array
    electrically isolated is less useful than representing the required
    trigger/measurement relationship and carrying exact GPIO allocation as an
    explicit verification obligation.
    """
    identity = _identity(peripheral)
    if not re.search(r"\b(?:ultrasonic|sonar)\b", identity):
        return False

    peripheral_id = str(peripheral.get("id") or "")
    host_id = str(host.get("id") or "")
    incident = _incident(connections, peripheral_id)
    if any(
        str(edge.get("wire_kind") or edge.get("classification") or "").lower() in {"data", "signal", "control"}
        for edge in incident
    ):
        return True

    h_trigger = _find_pin(host, [r"^(?:TRIG|TRIGGER|ULTRASONIC_TRIG|GPIO\d*|P[A-F]\d+)$"])
    h_echo = _find_pin(
        host,
        [r"^(?:ECHO|ULTRASONIC_ECHO|GPIO\d*|P[A-F]\d+)$"],
        exclude=[rf"^{re.escape(h_trigger)}$" if h_trigger else r"a^"],
    )
    semantic_host = False
    if not h_trigger:
        h_trigger = "ULTRASONIC_TRIGGER_BUS"
        _append_semantic_pin(host, h_trigger)
        semantic_host = True
    if not h_echo:
        h_echo = "ULTRASONIC_ECHO_BUS"
        _append_semantic_pin(host, h_echo)
        semantic_host = True

    p_trigger = _find_pin(peripheral, [r"^(?:TRIG|TRIGGER|TRIG_BUS|TRIGGER_BUS)$"])
    p_echo = _find_pin(peripheral, [r"^(?:ECHO|ECHO_BUS|RETURN_PULSE)$"])
    if not p_trigger:
        p_trigger = "TRIGGER_BUS"
        _append_semantic_pin(peripheral, p_trigger)
    if not p_echo:
        p_echo = "ECHO_BUS"
        _append_semantic_pin(peripheral, p_echo)

    h_trigger_if = _ensure_interface(
        host, pin=h_trigger, kind="control", direction="output", protocol="gpio", signal_role="TRIGGER"
    )
    p_trigger_if = _ensure_interface(
        peripheral, pin=p_trigger, kind="control", direction="input", protocol="gpio", signal_role="TRIGGER"
    )
    p_echo_if = _ensure_interface(
        peripheral, pin=p_echo, kind="data", direction="output", protocol="gpio", signal_role="ECHO"
    )
    h_echo_if = _ensure_interface(
        host, pin=h_echo, kind="data", direction="input", protocol="gpio", signal_role="ECHO"
    )
    for interface in (h_trigger_if, p_trigger_if, p_echo_if, h_echo_if):
        interface.update({
            "confidence": 0.78,
            "source_of_truth": "provisional_peripheral_integration_bundle",
            "verification_status": "requires_confirmation",
            "inferred_terminal": semantic_host or str(interface.get("component_id")) == peripheral_id,
            "terminal_semantics": "Logical architecture bus; allocate exact controller GPIOs and per-sensor fanout before schematic release.",
        })

    common = {
        "compatibility_status": "uncertain",
        "confidence": 0.78,
        "reason": (
            "The required ultrasonic array otherwise has no operating relationship. "
            "A unique real-time controller is available, so Maverick represents the required trigger/echo bundle "
            "without claiming exact GPIO allocation."
        ),
        "assumptions": [
            "Allocate one trigger/echo pair per sensor or a documented multiplexed interface before schematic release.",
            "Verify controller logic thresholds and add level shifting when the selected sensor requires it.",
        ],
        "description": "Provisional ultrasonic trigger/echo integration; exact physical pins remain a verification item.",
    }
    _add_connection(
        connections, used_ids, desired_id=f"{host_id}_to_{peripheral_id}_trigger_bundle",
        source=host, target=peripheral, source_pin=h_trigger, target_pin=p_trigger,
        label="ULTRASONIC_TRIGGER_BUNDLE", interface="GPIO trigger bundle", wire_kind="data", kind="control",
        protocol="gpio", link_mode="multiplexed_or_parallel", signal_roles=["TRIGGER"],
        source_interface_id=str(h_trigger_if.get("id") or ""), target_interface_id=str(p_trigger_if.get("id") or ""),
        **common,
    )
    _add_connection(
        connections, used_ids, desired_id=f"{peripheral_id}_to_{host_id}_echo_bundle",
        source=peripheral, target=host, source_pin=p_echo, target_pin=h_echo,
        label="ULTRASONIC_ECHO_BUNDLE", interface="GPIO echo bundle", wire_kind="data", kind="data",
        protocol="gpio", link_mode="multiplexed_or_parallel", signal_roles=["ECHO"],
        source_interface_id=str(p_echo_if.get("id") or ""), target_interface_id=str(h_echo_if.get("id") or ""),
        **common,
    )
    return True


def _voltage_range(component: Mapping[str, Any]) -> Tuple[float, float] | None:
    requirements = component.get("power_requirements") if isinstance(component.get("power_requirements"), Mapping) else {}
    exact = component.get("input_voltage_v")
    if exact in (None, ""):
        exact = requirements.get("input_voltage_v")
    minimum = component.get("input_voltage_min_v")
    if minimum in (None, ""):
        minimum = requirements.get("input_voltage_min_v")
    maximum = component.get("input_voltage_max_v")
    if maximum in (None, ""):
        maximum = requirements.get("input_voltage_max_v")
    try:
        exact_f = float(exact) if exact not in (None, "") else None
        minimum_f = float(minimum) if minimum not in (None, "") else None
        maximum_f = float(maximum) if maximum not in (None, "") else None
    except (TypeError, ValueError):
        exact_f = minimum_f = maximum_f = None
    if minimum_f is not None or maximum_f is not None:
        low = minimum_f if minimum_f is not None else exact_f
        high = maximum_f if maximum_f is not None else exact_f
        if low is not None and high is not None:
            return min(low, high), max(low, high)
    if exact_f is not None:
        return exact_f, exact_f

    typed_values: List[float] = []
    for interface in _list(component.get("typed_interfaces")):
        if not isinstance(interface, Mapping):
            continue
        kind = str(interface.get("interface_kind") or interface.get("kind") or "").lower()
        direction = str(interface.get("direction") or "").lower()
        if kind != "power_input" and direction not in {"input", "sink"}:
            continue
        domain = interface.get("voltage_domain")
        if isinstance(domain, Mapping):
            for key in ("min_v", "minimum_v", "nominal_v", "voltage_v", "max_v", "maximum_v"):
                try:
                    if domain.get(key) not in (None, ""):
                        typed_values.append(float(domain.get(key)))
                except (TypeError, ValueError):
                    pass
        else:
            try:
                if domain not in (None, ""):
                    typed_values.append(float(domain))
            except (TypeError, ValueError):
                pass
    if typed_values:
        return min(typed_values), max(typed_values)

    text = _text(component.get("voltage"), component.get("role"), component.get("description"))
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|to|–|—)\s*(\d+(?:\.\d+)?)\s*v", text, re.I)
    if match:
        return float(match.group(1)), float(match.group(2))
    values = [float(item) for item in re.findall(r"\b(\d+(?:\.\d+)?)\s*v\b", text, re.I)]
    if len(set(values)) == 1:
        return values[0], values[0]
    pin_values = [value for pin in _power_pins(component) if (value := _pin_voltage(pin)) is not None]
    if len(set(pin_values)) == 1:
        return pin_values[0], pin_values[0]
    return None


def _pin_voltage(pin: str) -> float | None:
    """Parse common rail labels without collapsing decimal punctuation.

    Normalizing ``3.3V_OUT`` first produces ``33VOUT`` and previously turned a
    3.3 V rail into a fictitious 33 V source.  Parse the raw label first, then
    accept the compact electronics spelling ``3V3`` as a separate form.
    """
    raw = str(pin or "").strip().upper()
    raw = re.sub(r"(?:[_ -]?(?:OUT|OUTPUT|IN|INPUT|POS|NEG|PLUS|MINUS))+$", "", raw)
    raw = raw.strip(" _-")
    decimal_dot = re.fullmatch(r"(?P<major>\d+)\.(?P<minor>\d+)\s*V", raw)
    if decimal_dot:
        return float(f"{decimal_dot.group('major')}.{decimal_dot.group('minor')}")
    compact_decimal = re.fullmatch(r"(?P<major>\d+)V(?P<minor>\d+)", re.sub(r"[^A-Z0-9]", "", raw))
    if compact_decimal:
        return float(f"{compact_decimal.group('major')}.{compact_decimal.group('minor')}")
    integer = re.fullmatch(r"(?P<major>\d+(?:\.\d+)?)\s*V", raw)
    if integer:
        return float(integer.group("major"))
    return None


def _power_pins(component: Mapping[str, Any]) -> List[str]:
    output: List[str] = []
    for pin in _pin_values(component):
        normalized = _normalized_pin(pin)
        if re.fullmatch(r"(?:3V3|3\.3V|4V5|5V|9V|12V|24V|VIN\+?|VCC|VDD|VBAT|BAT\+|POWER|PWR)(?:[_ -]?(?:OUT|OUTPUT))?", str(pin), re.I) or normalized in {
            "3V3", "3V3OUT", "4V5", "4V5OUT", "5V", "5VOUT", "9V", "9VOUT", "12V", "12VOUT", "24V", "24VOUT",
            "VIN", "VINPOS", "VCC", "VDD", "VBAT", "BAT", "BATPOS", "POWER", "PWR",
        }:
            output.append(pin)
    return output




def _source_power_pins(component: Mapping[str, Any]) -> List[str]:
    """Return only terminals the owning component can actually source.

    A bare 5V/VCC pin on a controller or sensor is commonly its own operating
    input.  The old first-pass harness compiler treated every numeric rail pin
    on the data host as an output, which could turn a controller's 5 V input
    into a fictitious supply for every attached sensor.  Prefer typed output
    evidence and use component identity only for real sources/converters.
    """
    typed_outputs: List[str] = []
    for interface in _list(component.get("typed_interfaces")):
        if not isinstance(interface, Mapping):
            continue
        kind = str(interface.get("interface_kind") or "").strip().lower()
        direction = str(interface.get("direction") or "").strip().lower()
        role = str(interface.get("interface_role") or interface.get("current_role") or "").strip().lower()
        if kind == "power_source" or direction == "output" and role in {
            "regulated_output", "positive_output", "power_output", "load_output", "source",
        }:
            pin = str(interface.get("pin") or interface.get("name") or "").strip()
            if pin:
                typed_outputs.append(pin)
    if typed_outputs:
        return list(dict.fromkeys(typed_outputs))

    identity = _identity(component)
    real_provider = bool(re.search(
        r"\b(?:battery|cell pack|power supply|wall adapter|power bank|"
        r"regulator|converter|buck|boost|bec|power distribution|fused distribution)\b",
        identity,
        re.I,
    ))
    if not real_provider:
        # Some controller/development boards explicitly advertise a regulated
        # auxiliary output (for example, "12 V input; 5 V output"). That is
        # stronger than a bare 5V pin and remains safe to use as a source.
        identity = _identity(component)
        declared_outputs = {
            float(match.group(1))
            for match in re.finditer(r"\b(\d+(?:\.\d+)?)\s*v\s*(?:regulated\s+)?output\b", identity, re.I)
        }
        if not declared_outputs:
            return []
        explicit: List[str] = []
        for pin in _power_pins(component):
            value = _pin_voltage(pin)
            if value is not None and any(abs(value - declared) <= 0.15 for declared in declared_outputs):
                explicit.append(pin)
        return list(dict.fromkeys(explicit))
    return [
        pin for pin in _power_pins(component)
        if _normalized_pin(pin) not in {"VIN", "VINPOS", "VCC", "VDD", "POWER", "PWR"}
        and not re.search(r"(?:IN|INPUT)$", _normalized_pin(pin))
    ]

def _append_semantic_pin(component: MutableMapping[str, Any], pin: str) -> None:
    """Add a logical terminal without claiming an exact supplier pad name."""
    pins = component.setdefault("pins", [])
    if not isinstance(pins, list):
        pins = [pins]
        component["pins"] = pins
    if not any(_normalized_pin(item.get("pin") if isinstance(item, Mapping) else item) == _normalized_pin(pin) for item in pins):
        pins.append(pin)


def _bus_pin_patterns(protocol: str) -> Tuple[str, ...]:
    # Patterns operate on _normalized_pin(), so punctuation/spacing and common
    # connector spellings do not create false missing-endpoint repairs.
    return {
        "pcie": (
            r"^(?:PCIE|PCIEXPRESS|M2|M2KEYA|M2KEYE|M2KEYB|M2KEYM|KEYA|KEYE|KEYB|KEYM|MINIPCIE|HOSTPCIEPORT|PCIEDEVICEPORT)$",
        ),
        "usb": (
            r"^(?:USB|USB2|USB20|USB3|USB30|USB31|USB32|USBC|USBHOST|USBDEVICE|HOSTUSBPORT|USBDEVICEPORT)$",
        ),
        "sdio": (r"^(?:SDIO|HOSTSDIOPORT|SDIODEVICEPORT)$",),
        "ethernet": (r"^(?:ETHERNET|ETH|RGMII|RMII|MII|HOSTETHERNETPORT|ETHERNETDEVICEPORT)$",),
    }.get(protocol, ())


def _find_standard_bus_pin(component: Mapping[str, Any], protocol: str) -> str:
    patterns = [re.compile(pattern, re.I) for pattern in _bus_pin_patterns(protocol)]
    for pin in _pin_values(component):
        normalized = _normalized_pin(pin)
        if any(pattern.search(normalized) for pattern in patterns):
            return pin
    return ""


def _ensure_standard_host_bus(
    peripheral: MutableMapping[str, Any], host: MutableMapping[str, Any],
    connections: List[MutableMapping[str, Any]], used_ids: set[str],
) -> bool:
    """Represent a required module-to-compute dependency as one canonical bus.

    This is intentionally generic across Wi-Fi, storage, accelerator, modem and
    other host-attached modules.  It never invents lane counts or certifies a
    connector.  Exact declared endpoints are reused; otherwise a logical port
    is synthesized and marked for confirmation.  The dependency is therefore
    available to graph, power and packaging validators without turning an
    omitted host-interface label into an isolated live component.
    """
    peripheral_id = str(peripheral.get("id") or "")
    host_id = str(host.get("id") or "")
    shared = _standard_host_buses(peripheral) & _standard_host_buses(host)
    peripheral_buses = _standard_host_buses(peripheral)
    if shared:
        protocols = sorted(shared)
    elif len(peripheral_buses) == 1:
        # Exactly one module-side transport and one unique computer owner is a
        # safe architecture dependency, but not proof of slot compatibility.
        protocols = sorted(peripheral_buses)
    else:
        return False

    # Some modules expose two independent functions (for example a radio over
    # PCIe and a companion function over USB). Preserve each declared bus.
    added = False
    for protocol in protocols:
        if _edge_between(
            connections, peripheral_id, host_id,
            rf"\b(?:{re.escape(protocol)}|host[ -]?bus|m\.?2|pci express)\b",
        ):
            added = True
            continue

        peripheral_pin = _find_standard_bus_pin(peripheral, protocol)
        host_pin = _find_standard_bus_pin(host, protocol)
        peripheral_semantic = not peripheral_pin
        host_semantic = not host_pin
        if peripheral_semantic:
            peripheral_pin = f"{protocol.upper()}_DEVICE_PORT"
            _append_semantic_pin(peripheral, peripheral_pin)
        if host_semantic:
            host_pin = f"HOST_{protocol.upper()}_PORT"
            _append_semantic_pin(host, host_pin)

        host_if = _ensure_interface(
            host, pin=host_pin, kind="data", direction="bidirectional",
            protocol=protocol, signal_role="HOST",
        )
        device_if = _ensure_interface(
            peripheral, pin=peripheral_pin, kind="data", direction="bidirectional",
            protocol=protocol, signal_role="DEVICE",
        )
        semantic = host_semantic or peripheral_semantic
        for interface, is_semantic in ((host_if, host_semantic), (device_if, peripheral_semantic)):
            if is_semantic:
                interface.update({
                    "inferred_terminal": True,
                    "terminal_semantics": (
                        f"Logical {protocol.upper()} architecture endpoint; verify the exact socket, keying, "
                        "lane/function mapping, voltage domain and selected-part support before schematic release."
                    ),
                    "verification_status": "requires_confirmation",
                    "source_of_truth": "provisional_host_module_integration",
                    "confidence": 0.76,
                })

        _add_connection(
            connections, used_ids,
            desired_id=f"{host_id}_to_{peripheral_id}_{protocol}_host_bus",
            source=host, target=peripheral,
            source_pin=host_pin, target_pin=peripheral_pin,
            label=f"{protocol.upper()}_HOST_MODULE_LINK",
            interface=f"{protocol.upper()} host-device bus",
            wire_kind="data", kind="data", protocol=protocol,
            link_mode="host_device", signal_roles=["HOST", "DEVICE"],
            source_interface_id=str(host_if.get("id") or ""),
            target_interface_id=str(device_if.get("id") or ""),
            confidence=0.76 if semantic else 0.94,
            reason=(
                "A required host-attached module and one canonical compute owner are present. "
                "Maverick materializes their selected architecture bus without claiming connector-level proof."
            ),
            assumptions=[
                "Verify the selected host exposes the required bus/socket and supports the module's exact keying and functions.",
                "Verify lane/function allocation, firmware/driver support, connector retention and antenna/regulatory requirements.",
            ],
            compatibility_status="uncertain" if semantic else "unverified",
            description=(
                "Canonical host-module dependency. Exact connector, lane/function and enumeration details remain verification items."
            ),
        )
        peripheral["host_component_id"] = host_id
        peripheral["operating_protocol"] = protocol if len(protocols) == 1 else peripheral.get("operating_protocol") or "multi_bus"
        added = True
    return added


def _compatible_source_power_pins(host: Mapping[str, Any], voltage_range: Tuple[float, float] | None) -> List[str]:
    if not voltage_range:
        return []
    output: List[str] = []
    for pin in _source_power_pins(host):
        value = _pin_voltage(pin)
        if value is None or not (voltage_range[0] <= value <= voltage_range[1]):
            continue
        normalized = _normalized_pin(pin)
        # Raw battery/VBAT is not treated as a regulated peripheral rail unless
        # the peripheral explicitly requests that same voltage.
        if normalized in {"VBAT", "BAT", "BAT+"} and voltage_range[1] <= 12.0:
            continue
        output.append(pin)
    return list(dict.fromkeys(output))


def _select_power_mapping(host: Mapping[str, Any], peripheral: Mapping[str, Any]) -> Tuple[str, str] | None:
    target_pins = _power_pins(peripheral)
    source_pins = _source_power_pins(host)
    if not target_pins or not source_pins:
        return None
    component_range = _voltage_range(peripheral)
    candidates: List[Tuple[str, str]] = []
    for target in target_pins:
        target_v = _pin_voltage(target)
        for source in source_pins:
            source_v = _pin_voltage(source)
            if source_v is None:
                continue
            if target_v is not None and abs(target_v - source_v) <= 0.15:
                candidates.append((source, target))
            elif target_v is None and component_range and component_range[0] <= source_v <= component_range[1]:
                candidates.append((source, target))
    unique = list(dict.fromkeys(candidates))
    if len(unique) == 1:
        return unique[0]
    # A generic VCC/VDD/VIN input may be paired with the only regulated host
    # rail that falls inside the peripheral's declared voltage range.
    if component_range:
        compatible_sources = [
            source for source in source_pins
            if (value := _pin_voltage(source)) is not None
            and component_range[0] <= value <= component_range[1]
        ]
        generic_targets = [
            target for target in target_pins
            if _normalized_pin(target) in {"VIN", "VINPOS", "VCC", "VDD", "POWER", "PWR"}
        ]
        if len(compatible_sources) == 1 and len(generic_targets) == 1:
            return compatible_sources[0], generic_targets[0]
    return None


def _output_voltage_range(component: Mapping[str, Any], pin: str = "") -> Tuple[float, float] | None:
    normalized_pin = _normalized_pin(pin)
    for interface in _list(component.get("typed_interfaces")):
        if not isinstance(interface, Mapping):
            continue
        interface_pin = str(interface.get("pin") or interface.get("name") or "")
        if pin and _normalized_pin(interface_pin) != normalized_pin:
            continue
        kind = str(interface.get("interface_kind") or interface.get("kind") or "").lower()
        direction = str(interface.get("direction") or "").lower()
        if kind != "power_source" and direction not in {"output", "source"}:
            continue
        domain = interface.get("voltage_domain")
        if isinstance(domain, Mapping):
            values: List[float] = []
            for key in ("min_v", "minimum_v", "nominal_v", "voltage_v", "max_v", "maximum_v"):
                try:
                    if domain.get(key) not in (None, ""):
                        values.append(float(domain.get(key)))
                except (TypeError, ValueError):
                    pass
            if values:
                return min(values), max(values)
        else:
            try:
                if domain not in (None, ""):
                    value = float(domain)
                    return value, value
            except (TypeError, ValueError):
                pass

    pin_voltage = _pin_voltage(pin)
    if pin_voltage is not None:
        return pin_voltage, pin_voltage

    requirements = component.get("power_requirements") if isinstance(component.get("power_requirements"), Mapping) else {}
    exact = component.get("output_voltage_v")
    if exact in (None, ""):
        exact = requirements.get("output_voltage_v")
    minimum = component.get("output_voltage_min_v")
    if minimum in (None, ""):
        minimum = requirements.get("output_voltage_min_v")
    maximum = component.get("output_voltage_max_v")
    if maximum in (None, ""):
        maximum = requirements.get("output_voltage_max_v")
    try:
        exact_f = float(exact) if exact not in (None, "") else None
        minimum_f = float(minimum) if minimum not in (None, "") else None
        maximum_f = float(maximum) if maximum not in (None, "") else None
    except (TypeError, ValueError):
        exact_f = minimum_f = maximum_f = None
    if minimum_f is not None or maximum_f is not None:
        low = minimum_f if minimum_f is not None else exact_f
        high = maximum_f if maximum_f is not None else exact_f
        if low is not None and high is not None:
            return min(low, high), max(low, high)
    if exact_f is not None:
        return exact_f, exact_f

    identity = _identity(component)
    match = re.search(r"\b(\d+(?:\.\d+)?)\s*v(?:\s+\d+(?:\.\d+)?\s*a)?\s*(?:output|out|vout)\b", identity, re.I)
    if match:
        value = float(match.group(1))
        return value, value
    return None


def _ranges_overlap(left: Tuple[float, float], right: Tuple[float, float], tolerance: float = 0.08) -> bool:
    slack = max(max(left), max(right), 1.0) * tolerance
    return max(left) + slack >= min(right) and max(right) + slack >= min(left)


def _inferred_peripheral_voltage_range(
    peripheral: Mapping[str, Any], host: Mapping[str, Any] | None = None,
) -> Tuple[Tuple[float, float] | None, bool]:
    declared = _voltage_range(peripheral)
    if declared:
        return declared, False
    identity = _identity(peripheral)
    if re.search(r"\b(?:ultrasonic|sonar)\b", identity):
        return (5.0, 5.0), True
    if re.search(r"\b(?:imu|inertial)\b", identity):
        host_identity = _identity(host or {})
        # Most raw MCU/SoC buses are 3.3 V. This remains explicitly
        # provisional and is never represented as supplier-verified evidence.
        if re.search(r"\b(?:stm32|esp32|jetson|raspberry pi|3\.3\s*v|3v3)\b", host_identity):
            return (3.3, 3.3), True
        return (3.3, 5.0), True
    if _is_host_attached_module(peripheral):
        buses = _standard_host_buses(peripheral)
        bus = next((value for value in ("usb", "pcie", "sdio", "ethernet") if value in buses), "")
        if bus == "usb":
            return (5.0, 5.0), True
        if bus in {"pcie", "sdio"}:
            return (3.3, 3.3), True
        return (3.3, 5.0), True
    return None, False


def _charging_lifecycle_only(component: Mapping[str, Any]) -> bool:
    identity = _identity(component)
    return bool(re.search(
        r"\b(?:charger|charging dock|dock charge|charge connector|charge inlet|external adapter|bench supply)\b",
        identity,
    ))


def _operating_return_root(
    components: Sequence[MutableMapping[str, Any]],
) -> Tuple[MutableMapping[str, Any], str] | None:
    candidates: List[Tuple[MutableMapping[str, Any], str]] = []
    for component in components:
        if _charging_lifecycle_only(component):
            continue
        identity = _identity(component)
        kind = str(component.get("type") or "").lower()
        if kind not in {"power source", "battery", "energy source"} and not re.search(
            r"\b(?:battery|cell pack|energy storage|onboard pack)\b", identity
        ):
            continue
        negative = _find_pin(component, [r"^(?:BAT-|B-|PACK-|NEG|NEGATIVE|GND|GROUND|0V)$"])
        if negative:
            candidates.append((component, negative))
    return candidates[0] if len(candidates) == 1 else None


def _power_provider_candidates(
    peripheral: Mapping[str, Any],
    host: Mapping[str, Any] | None,
    components: Sequence[MutableMapping[str, Any]],
    connections: Sequence[Mapping[str, Any]],
) -> List[Tuple[int, MutableMapping[str, Any], str, Tuple[float, float]]]:
    target_range, _ = _inferred_peripheral_voltage_range(peripheral, host)
    if not target_range:
        return []
    host_id = str((host or {}).get("id") or "")
    peripheral_id = str(peripheral.get("id") or "")
    candidates: List[Tuple[int, MutableMapping[str, Any], str, Tuple[float, float]]] = []
    for provider in components:
        provider_id = str(provider.get("id") or "")
        if not provider_id or provider_id in {host_id, peripheral_id} and provider is peripheral:
            continue
        if _charging_lifecycle_only(provider):
            continue
        pins = _source_power_pins(provider)
        for pin in pins:
            provider_range = _output_voltage_range(provider, pin)
            if not provider_range or not _ranges_overlap(provider_range, target_range):
                continue
            score = 0
            identity = _identity(provider)
            if re.search(r"\b(?:regulator|converter|buck|boost|bec|power distribution|fused distribution|sensor rail)\b", identity):
                score += 10
            if host_id and _edge_between(connections, provider_id, host_id, r"\b(?:supply|rail|power|vout|3v3|5v|12v|24v)\b"):
                score += 12
            if host_id and _edge_between(connections, provider_id, host_id):
                score += 4
            midpoint = (provider_range[0] + provider_range[1]) / 2.0
            target_mid = (target_range[0] + target_range[1]) / 2.0
            score += max(0, 6 - int(abs(midpoint - target_mid) * 2))
            candidates.append((score, provider, pin, provider_range))
    return sorted(candidates, key=lambda item: item[0], reverse=True)


def _select_power_provider(
    peripheral: Mapping[str, Any],
    host: Mapping[str, Any] | None,
    components: Sequence[MutableMapping[str, Any]],
    connections: Sequence[Mapping[str, Any]],
) -> Tuple[MutableMapping[str, Any], str, Tuple[float, float], bool] | None:
    candidates = _power_provider_candidates(peripheral, host, components, connections)
    if not candidates:
        return None
    best = candidates[0]
    if len(candidates) > 1 and candidates[1][0] == best[0] and str(candidates[1][1].get("id")) != str(best[1].get("id")):
        return None
    _, provider, pin, voltage_range = best
    _, inferred = _inferred_peripheral_voltage_range(peripheral, host)
    return provider, pin, voltage_range, inferred


def _target_power_pin(
    peripheral: MutableMapping[str, Any],
    voltage_range: Tuple[float, float],
) -> Tuple[str, bool]:
    targets = _power_pins(peripheral)
    matching: List[str] = []
    generic: List[str] = []
    for target in targets:
        value = _pin_voltage(target)
        if value is not None and voltage_range[0] - 0.15 <= value <= voltage_range[1] + 0.15:
            matching.append(target)
        elif _normalized_pin(target) in {"VIN", "VINPOS", "VCC", "VDD", "POWER", "PWR"}:
            generic.append(target)
    if len(matching) == 1:
        return matching[0], False
    if len(generic) == 1:
        return generic[0], False
    midpoint = (voltage_range[0] + voltage_range[1]) / 2.0
    label = f"{str(round(midpoint, 2)).replace('.0', '')}V_SUPPLY_IN"
    _append_semantic_pin(peripheral, label)
    return label, True


def _has_positive(edge: Mapping[str, Any], target_id: str) -> bool:
    if _endpoint(edge, source=False) != target_id:
        return False
    blob = _text(edge.get("label"), edge.get("wire"), edge.get("interface"), edge.get("to_pin"))
    return not re.search(r"\b(?:gnd|ground|return|0v|vss)\b", blob, re.I) and bool(re.search(
        r"\b(?:vbat|vin|vcc|vdd|positive|supply|rail|power|3v3|4v5|5v|9v|12v|24v)\b", blob, re.I
    ))


def _has_return(edge: Mapping[str, Any], target_id: str) -> bool:
    if target_id not in {_endpoint(edge, source=True), _endpoint(edge, source=False)}:
        return False
    return bool(re.search(r"\b(?:gnd|ground|return|0v|vss)\b", _text(
        edge.get("label"), edge.get("wire"), edge.get("interface"), edge.get("from_pin"), edge.get("to_pin")
    ), re.I))


def _ensure_power(
    peripheral: MutableMapping[str, Any], host: MutableMapping[str, Any],
    components: Sequence[MutableMapping[str, Any]],
    connections: List[MutableMapping[str, Any]], used_ids: set[str],
) -> None:
    """Complete a peripheral supply bundle from the actual rail provider.

    The data host is not assumed to source power.  Maverick first tries an
    explicitly declared host rail, then searches the full architecture for the
    unique compatible regulator/distribution output.  This is the key
    difference between a real system harness and the previous controller-only
    heuristic.
    """
    peripheral_id = str(peripheral.get("id") or "")
    incident = _incident(connections, peripheral_id)
    provider: MutableMapping[str, Any] = host
    mapping = _select_power_mapping(host, peripheral)
    semantic_target = False
    inferred_voltage = False
    provider_range: Tuple[float, float] | None = None

    if mapping is not None:
        source_pin, target_pin = mapping
        provider_range = _output_voltage_range(host, source_pin)
    else:
        selected = _select_power_provider(peripheral, host, components, connections)
        if selected:
            provider, source_pin, provider_range, inferred_voltage = selected
            target_pin, semantic_target = _target_power_pin(peripheral, provider_range)
            mapping = (source_pin, target_pin)

    positive_present = any(_has_positive(edge, peripheral_id) for edge in incident)
    if mapping and not positive_present:
        source_pin, target_pin = mapping
        provider_range = provider_range or _output_voltage_range(provider, source_pin)
        voltage_domain: Any = ""
        if provider_range:
            voltage_domain = (
                provider_range[0]
                if abs(provider_range[1] - provider_range[0]) < 1e-9
                else {"min_v": provider_range[0], "max_v": provider_range[1]}
            )
        p_if_source = _ensure_interface(
            provider, pin=source_pin, kind="power_source", direction="output", voltage_domain=voltage_domain
        )
        p_if_target = _ensure_interface(
            peripheral, pin=target_pin, kind="power_input", direction="input", voltage_domain=voltage_domain
        )
        if semantic_target or inferred_voltage:
            p_if_target.update({
                "inferred_terminal": True,
                "terminal_semantics": "Logical operating-supply port; verify exact supplier pad and accepted input range.",
                "verification_status": "requires_confirmation",
                "source_of_truth": "provisional_peripheral_integration_bundle",
                "confidence": 0.78,
            })
        midpoint = (
            (provider_range[0] + provider_range[1]) / 2.0
            if provider_range else None
        )
        label = (
            f"{str(round(midpoint, 2)).replace('.0', '')}V_SENSOR_SUPPLY"
            if midpoint is not None else "SENSOR_SUPPLY"
        )
        _add_connection(
            connections, used_ids, desired_id=f"{provider.get('id')}_to_{peripheral_id}_supply",
            source=provider, target=peripheral, source_pin=source_pin, target_pin=target_pin,
            label=label, interface="regulated peripheral operating supply", wire_kind="power", kind="resource",
            source_interface_id=str(p_if_source.get("id") or ""), target_interface_id=str(p_if_target.get("id") or ""),
            confidence=0.78 if inferred_voltage or semantic_target else 0.95,
            reason=(
                "The data host and power provider are modeled separately. The selected regulator/distribution output is the "
                "unique compatible rail already present in the architecture."
            ),
            assumptions=[
                "Verify the exact peripheral input range, rail current capacity, connector, and decoupling before schematic release."
            ],
            compatibility_status="uncertain" if inferred_voltage or semantic_target else "unverified",
            description=(
                "Completed the peripheral operating supply from the architecture's actual rail provider; exact terminal evidence remains visible."
            ),
        )
        positive_present = True
        incident = _incident(connections, peripheral_id)

    if any(_has_return(edge, peripheral_id) for edge in incident):
        return
    if not positive_present:
        return

    root = _operating_return_root(components)
    if root and not re.search(r"\bisolat(?:ed|ion)\b", _identity(provider)):
        return_provider, provider_gnd = root
    else:
        return_provider = provider
        provider_gnd = _find_pin(return_provider, [r"^(?:VOUT-|GND_OUT|OUTPUT_GND)$"])
        if not provider_gnd:
            provider_gnd = _find_pin(return_provider, [r"^(?:GND(?:_\w+)?|GROUND|0V|VSS|VIN-|BAT-)$"])
    if not provider_gnd:
        # A regulator/distribution block with a proven output but no named
        # return terminal still requires one logical common-reference port.
        provider_gnd = "GND_RETURN"
        _append_semantic_pin(return_provider, provider_gnd)
        provider_return_semantic = True
    else:
        provider_return_semantic = False

    peripheral_gnd = _find_pin(peripheral, [r"^(?:GND(?:_\w+)?|GROUND|0V|VSS|GND_RETURN)$"])
    if not peripheral_gnd:
        peripheral_gnd = "GND_RETURN"
        _append_semantic_pin(peripheral, peripheral_gnd)
        peripheral_return_semantic = True
    else:
        peripheral_return_semantic = False

    provider_if = _ensure_interface(
        return_provider, pin=provider_gnd, kind="ground", direction="passive", signal_role="GROUND", voltage_domain=0.0
    )
    peripheral_if = _ensure_interface(
        peripheral, pin=peripheral_gnd, kind="ground", direction="passive", signal_role="GROUND", voltage_domain=0.0
    )
    if provider_return_semantic:
        provider_if.update({
            "inferred_terminal": True,
            "terminal_semantics": "Logical shared return for the selected power output; verify exact supplier terminal.",
            "verification_status": "requires_confirmation",
            "source_of_truth": "provisional_peripheral_integration_bundle",
            "confidence": 0.8,
        })
    if peripheral_return_semantic:
        peripheral_if.update({
            "inferred_terminal": True,
            "terminal_semantics": "Logical common-return port; verify exact supplier pad.",
            "verification_status": "requires_confirmation",
            "source_of_truth": "provisional_peripheral_integration_bundle",
            "confidence": 0.8,
        })
    _add_connection(
        connections, used_ids, desired_id=f"{return_provider.get('id')}_to_{peripheral_id}_return",
        source=return_provider, target=peripheral, source_pin=provider_gnd, target_pin=peripheral_gnd,
        label="GND_COMMON", interface="shared operating return", wire_kind="power", kind="resource",
        source_interface_id=str(provider_if.get("id") or ""), target_interface_id=str(peripheral_if.get("id") or ""),
        confidence=0.82 if provider_return_semantic or peripheral_return_semantic else 0.98,
        reason="The peripheral return must reference the same regulator/distribution domain that provides its positive rail.",
        assumptions=["Verify connector pin names and return-current capacity before schematic release."],
        compatibility_status="uncertain" if provider_return_semantic or peripheral_return_semantic else "unverified",
        description="Completed the paired common return for the selected peripheral operating rail.",
    )

_PASSIVE_CONTACT_IDENTITY_RE = re.compile(
    r"\b(?:dry contact|reed (?:switch|contact)|limit switch|micro ?switch|"
    r"bumper (?:switch|sensor)|collision bumper|mechanical switch|push ?button|"
    r"emergency[ -]?stop|e[ -]?stop|estop|relay contact|normally[ -]?(?:open|closed))\b",
    re.I,
)


def _contact_terminal(pin: Any) -> str:
    normalized = _normalized_pin(pin)
    if normalized in {"COM", "COMMON", "C"} or normalized.startswith("COM") or normalized.endswith("COM"):
        return "COM"
    if normalized in {"NC", "NORMALLYCLOSED"} or normalized.startswith("NC") or normalized.endswith("NC"):
        return "NC"
    if normalized in {"NO", "NORMALLYOPEN"} or normalized.startswith("NO") or normalized.endswith("NO"):
        return "NO"
    return ""


def _is_passive_contact_component(component: Mapping[str, Any]) -> bool:
    identity = _identity(component)
    pins = {_normalized_pin(pin) for pin in _pin_values(component)}
    # A contactor/power relay is an active switching assembly with a coil and
    # main LINE/LOAD path. Its prose may mention an NC E-stop control contact,
    # but that does not turn the contactor itself into a passive dry contact.
    if re.search(r"\b(?:contactor|power relay|motor relay|traction relay|main relay)\b", identity, re.I) and (
        pins & {"COIL", "COILPOS", "COILNEG", "A1", "A2"}
        or pins & {"LINE", "LOAD"}
    ):
        return False
    if re.search(r"\b(?:hall[ -]?effect|optical|inductive|capacitive|powered sensor|active module)\b", identity, re.I):
        return False
    capabilities = {
        str(value.get("name") or value.get("kind") or value.get("id") or "").strip().lower()
        if isinstance(value, Mapping) else str(value or "").strip().lower()
        for value in _list(component.get("capabilities"))
    }
    if capabilities & {"dry_contact", "dry contact", "passive_contact", "passive contact"}:
        return True
    terminals = {_contact_terminal(pin) for pin in _pin_values(component)} - {""}
    return bool(_PASSIVE_CONTACT_IDENTITY_RE.search(identity) and (terminals or re.search(r"\bdry contact\b", identity, re.I)))


def _normalize_passive_contact_components(
    components: Sequence[MutableMapping[str, Any]],
    connections: Sequence[MutableMapping[str, Any]],
) -> None:
    """Canonicalize dry contacts as passive closures, never powered sensors.

    This blanket pass covers bumpers, E-stops, limit switches, reed switches,
    pushbuttons and relay contacts.  It normalizes endpoint semantics before
    interface compatibility validation, so an NC/NO closure does not create a
    fictional supply branch or a direction mismatch against a controller input.
    """
    by_id = {str(item.get("id") or ""): item for item in components}
    for component in components:
        if not _is_passive_contact_component(component):
            continue
        component_id = str(component.get("id") or "")
        component["passive_contact"] = True
        component["self_powered"] = True  # Exempt from operating-supply validation; it generates no energy.
        component["power_requirements"] = {
            "requires_positive_supply": False,
            "requires_return": False,
            "passive_contact_reference_required": True,
        }
        capabilities: List[Any] = []
        for value in _list(component.get("capabilities")):
            normalized = str(value.get("name") or value.get("kind") or value.get("id") or "").strip().lower() if isinstance(value, Mapping) else str(value or "").strip().lower()
            if normalized in {"consumes_power", "requires_positive_supply", "requires_return", "protocol_device"}:
                continue
            capabilities.append(value)
        for value in ("dry_contact", "passive"):
            if value not in capabilities:
                capabilities.append(value)
        component["capabilities"] = capabilities

        terminal_pins = {role: pin for pin in _pin_values(component) if (role := _contact_terminal(pin))}
        # A declared NO/NC contact necessarily has a paired common terminal at
        # the architecture level.  Add a logical COM only when the model already
        # declared one of the switched terminals; exact supplier numbering is
        # still marked unverified.
        if terminal_pins and "COM" not in terminal_pins:
            terminal_pins["COM"] = "COM"
            _append_semantic_pin(component, "COM")
        for role, pin in terminal_pins.items():
            interface = _ensure_interface(
                component, pin=pin, kind="control", direction="passive",
                protocol="dry_contact", signal_role=role,
            )
            interface.update({
                "current_role": "none",
                "source_of_truth": "canonical_passive_contact_semantics",
                "verification_status": "requires_confirmation" if pin == "COM" and _normalized_pin(pin) not in {_normalized_pin(v) for v in _pin_values(component) if v != pin} else "unverified",
                "terminal_semantics": f"Passive {role} contact terminal; verify exact supplier terminal numbering and contact rating.",
            })

        for edge in connections:
            source_id = _endpoint(edge, source=True)
            target_id = _endpoint(edge, source=False)
            if component_id not in {source_id, target_id}:
                continue
            contact_is_source = source_id == component_id
            contact_pin = _endpoint_pin(edge, source=contact_is_source)
            role = _contact_terminal(contact_pin)
            if not role:
                blob = _text(edge.get("label"), edge.get("interface"), edge.get("wire"), edge.get("description"))
                if re.search(r"\bNC\b|normally[ -]?closed", blob, re.I):
                    role = "NC"
                elif re.search(r"\bNO\b|normally[ -]?open", blob, re.I):
                    role = "NO"
                elif re.search(r"\bCOM(?:MON)?\b", blob, re.I):
                    role = "COM"
            if not role:
                continue
            # Preserve the exact declared terminal when multiple independent
            # contact sets exist (for example NC_COIL and NC_STATUS).
            contact_pin = contact_pin or terminal_pins.get(role) or role
            if contact_pin not in _pin_values(component):
                _append_semantic_pin(component, contact_pin)
            peer_id = target_id if contact_is_source else source_id
            peer = by_id.get(peer_id)
            peer_pin = _endpoint_pin(edge, source=not contact_is_source) or "DISCRETE_INPUT"
            edge_blob = _text(
                edge.get("label"), edge.get("interface"), edge.get("wire"), edge.get("description"),
                contact_pin, peer_pin,
            )
            power_contact_path = bool(
                str(edge.get("wire_kind") or "").lower() == "power"
                and re.search(r"\b(?:coil|line|load|contactor|relay|switched return|power path)\b", edge_blob, re.I)
            )
            contact_if = _ensure_interface(
                component, pin=contact_pin,
                kind="ground" if power_contact_path and re.search(r"return|coil-", edge_blob, re.I) else "control",
                direction="passive", protocol="dry_contact", signal_role=role,
            )
            if not peer:
                continue
            if power_contact_path:
                # Series contacts in a relay/contactor coil circuit remain a
                # resource/safety path. Reclassifying them as GPIO data breaks
                # the physical return compiler.
                edge.update({
                    "protocol": "dry_contact",
                    "signal_role": role,
                    "signal_roles": list(dict.fromkeys(list(edge.get("signal_roles") or []) + [role, "SAFETY_CONTACT"])),
                    "compatibility_status": "unverified" if edge.get("compatibility_status") == "incompatible" else edge.get("compatibility_status") or "unverified",
                    "repair_rule": "ARCHITECTURE.PASSIVE_CONTACT_POWER_PATH_SEMANTICS",
                })
                if contact_is_source:
                    edge["source_interface_id"] = edge["from_interface_id"] = str(contact_if.get("id") or "")
                else:
                    edge["target_interface_id"] = edge["to_interface_id"] = str(contact_if.get("id") or "")
                continue
            peer_pin = _endpoint_pin(edge, source=not contact_is_source) or "DISCRETE_INPUT"
            if peer_pin == "DISCRETE_INPUT":
                _append_semantic_pin(peer, peer_pin)
            peer_if = _ensure_interface(
                peer, pin=peer_pin, kind="control", direction="input",
                protocol="dry_contact", signal_role="CONTACT_SENSE",
            )
            if contact_is_source:
                edge.update({
                    "source_interface_id": str(contact_if.get("id") or ""),
                    "from_interface_id": str(contact_if.get("id") or ""),
                    "target_interface_id": str(peer_if.get("id") or ""),
                    "to_interface_id": str(peer_if.get("id") or ""),
                    "from_pin": contact_pin, "source_pin": contact_pin,
                    "to_pin": peer_pin, "target_pin": peer_pin,
                })
            else:
                edge.update({
                    "source_interface_id": str(peer_if.get("id") or ""),
                    "from_interface_id": str(peer_if.get("id") or ""),
                    "target_interface_id": str(contact_if.get("id") or ""),
                    "to_interface_id": str(contact_if.get("id") or ""),
                    "from_pin": peer_pin, "source_pin": peer_pin,
                    "to_pin": contact_pin, "target_pin": contact_pin,
                })
            edge.update({
                "classification": "control",
                "connection_kind": "control",
                "kind": "control",
                "wire_kind": "data",
                "protocol": "dry_contact",
                "signal_role": role,
                "signal_roles": [role, "CONTACT_SENSE"],
                "compatibility_status": "unverified",
                "reason": (
                    "Canonical passive-contact closure: NO/NC is sensed by a discrete input; "
                    "COM/reference is modeled separately and no fictional positive supply is required."
                ),
                "repair_rule": "ARCHITECTURE.PASSIVE_CONTACT_SEMANTICS",
            })


def _mark_self_contained_module(
    component: MutableMapping[str, Any],
    connections: Sequence[Mapping[str, Any]] | None = None,
) -> None:
    kind = str(component.get("type") or "").strip().lower()
    identity = _identity(component)
    if kind not in {"actuator", "other"} and not re.search(r"\b(?:buzzer|beeper|finder)\b", identity):
        return
    pins = {_normalized_pin(pin) for pin in _pin_values(component)}
    has_supply = bool(pins & {"3V3", "4V5", "5V", "9V", "12V", "24V", "VIN", "VCC", "VDD", "VBAT", "POWER", "PWR"})
    has_ground = bool(pins & {"GND", "GROUND", "0V", "VSS"})
    has_control = bool(
        pins & {"EN", "ENABLE", "CTRL", "CONTROL", "SIGNAL", "BEEP", "BUZZ", "SA", "TRAMP"}
        or any(re.fullmatch(r"(?:BUZ(?:Z)?|BZ|BEEP|CTRL|CONTROL|SIGNAL|ENABLE|EN)(?:NEG|POS)?", pin) for pin in pins)
    )

    component_id = str(component.get("id") or "")
    for edge in _incident(connections or [], component_id):
        source_side = _endpoint(edge, source=True) == component_id
        local_pin = _normalized_pin(_endpoint_pin(edge, source=source_side))
        blob = _text(
            edge.get("label"), edge.get("interface"), edge.get("description"),
            edge.get("wire_kind"), edge.get("kind"), edge.get("protocol"), local_pin,
        ).lower()
        if local_pin in {"3V3", "4V5", "5V", "9V", "12V", "24V", "VIN", "VCC", "VDD", "VBAT", "POWER", "PWR"} or re.search(r"\b(?:3\.?3|4\.?5|5|9|12|24)\s*v\b|\b(?:vcc|vdd|vin|power)\b", blob):
            has_supply = True
        if local_pin in {"GND", "GROUND", "0V", "VSS"} or re.search(r"\b(?:gnd|ground|return|0v)\b", blob):
            has_ground = True
        if str(edge.get("wire_kind") or edge.get("kind") or "").lower() in {"data", "signal", "control"} or re.search(r"\b(?:buz|buzz|beep|control|signal|gpio)\b", blob):
            has_control = True

    module_identity = bool(re.search(
        r"\b(?:module|board|finder|controller|driver|amplifier|active buzzer|powered beeper|"
        r"lost[ -]?model buzzer|lost[ -]?model beeper|recovery buzzer|recovery beeper|buzzer module|beeper module|vifly finder)\b",
        identity,
    ))
    if has_supply and has_ground and has_control and module_identity:
        component["self_contained_powered_module"] = True
        component["integrated_driver"] = True
        component.setdefault(
            "self_contained_powered_module_basis",
            "Selected active/recovery module has an explicit operating supply, return, and control harness.",
        )
        capabilities = list(component.get("capabilities") or [])
        for value in ("self_contained_powered_module", "integrated_driver"):
            if value not in capabilities:
                capabilities.append(value)
        component["capabilities"] = capabilities


def _remove_invalid_peer_uart_edges(
    components: Sequence[MutableMapping[str, Any]],
    connections: Sequence[MutableMapping[str, Any]],
) -> tuple[List[MutableMapping[str, Any]], List[str]]:
    """Remove impossible peripheral-to-peripheral UART conductors.

    A like-direction TX->TX or RX->RX conductor is never a valid UART link.
    In flight-control architectures, GPS/GNSS and RC receivers are independent
    peripherals of the flight controller and must not be wired directly to one
    another. Removing these invalid edges lets the bounded host harness repair
    allocate separate crossed UARTs without preserving the original defect.
    """
    by_id = {str(item.get("id") or ""): item for item in components if item.get("id")}
    host_ids = {component_id for component_id, item in by_id.items() if _is_host(item)}
    removed: List[str] = []
    kept: List[MutableMapping[str, Any]] = []
    for edge in connections:
        left = _endpoint(edge, source=True)
        right = _endpoint(edge, source=False)
        blob = _text(
            edge.get("protocol"), edge.get("interface"), edge.get("label"), edge.get("description"),
            edge.get("from_pin"), edge.get("to_pin"), edge.get("source_pin"), edge.get("target_pin"),
        ).lower()
        if not re.search(r"\b(?:uart|serial|crsf|tx|rx)\b", blob):
            kept.append(edge)
            continue
        left_role = _uart_edge_local_role(edge, left)
        right_role = _uart_edge_local_role(edge, right)
        like_direction = bool(left_role and left_role == right_role)
        left_identity = _identity(by_id.get(left, {}))
        right_identity = _identity(by_id.get(right, {}))
        gps_receiver_pair = bool(
            host_ids
            and left not in host_ids
            and right not in host_ids
            and (
                re.search(r"\b(?:gps|gnss|navigation)\b", left_identity)
                and re.search(r"\b(?:receiver|elrs|expresslrs|crsf|radio control|rc rx)\b", right_identity)
                or re.search(r"\b(?:gps|gnss|navigation)\b", right_identity)
                and re.search(r"\b(?:receiver|elrs|expresslrs|crsf|radio control|rc rx)\b", left_identity)
            )
        )
        if like_direction or gps_receiver_pair:
            removed.append(str(edge.get("id") or f"{left}_to_{right}"))
            continue
        kept.append(edge)
    return kept, removed


def repair_unambiguous_peripheral_harnesses(architecture: Mapping[str, Any] | None) -> Dict[str, Any]:
    """Complete architecture-wide host/peripheral harnesses before validation."""
    result: Dict[str, Any] = deepcopy(dict(architecture or {}))
    components = [item for item in _list(result.get("components")) if isinstance(item, MutableMapping)]
    connections: List[MutableMapping[str, Any]] = [
        item for item in _list(result.get("connections")) if isinstance(item, MutableMapping)
    ]
    connections, removed_invalid_uart_ids = _remove_invalid_peer_uart_edges(components, connections)
    used_ids = {str(item.get("id") or "") for item in connections}
    _normalize_passive_contact_components(components, connections)
    hosts = [item for item in components if _is_host(item)]
    if removed_invalid_uart_ids:
        result.setdefault("generation_repair_history", []).append({
            "tier": "deterministic_uart_cleanup",
            "status": "invalid_peer_edges_removed",
            "removed_connection_ids": removed_invalid_uart_ids,
            "reason": "Removed impossible like-direction or flight-peripheral peer UART conductors before host allocation.",
        })
    if not hosts:
        result["components"] = components
        result["connections"] = connections
        return result

    for component in components:
        _mark_self_contained_module(component, connections)
        if component in hosts or not _is_peripheral(component):
            continue
        host = _preferred_host(component, hosts, connections)
        if host is None:
            continue
        active_cooling = _is_active_cooling_accessory(component)
        if active_cooling:
            component["host_component_id"] = str(host.get("id") or "")
            component["parent_component_id"] = str(host.get("id") or "")
            component["integrated_host_accessory"] = True
            component["thermal_role"] = component.get("thermal_role") or "active_compute_cooling"
            # Reuse explicit host accessory/5 V and ground terminals. If the
            # cooler omitted its pin names, materialize only logical terminals
            # whose exact supplier numbering remains a verification item.
            host_supply = _find_pin(host, [r"^(?:FAN_?5V|5V|VCC|VDD|FAN_PWR|FAN_POWER)$"])
            host_ground = _find_pin(host, [r"^(?:FAN_GND|GND(?:_\w+)?|GROUND|0V|VSS)$"])
            if host_supply and not _find_pin(component, [r"^(?:FAN_?5V|5V|VCC|VDD|VIN|POWER|PWR)$"]):
                _append_semantic_pin(component, "5V")
            if host_ground and not _find_pin(component, [r"^(?:GND(?:_\w+)?|GROUND|0V|VSS)$"]):
                _append_semantic_pin(component, "GND")
        protocols = _protocols(component)
        # Active cooling accessories use a fan/header power-control contract,
        # never a fabricated USB/PCIe host-module bus merely because the host
        # product family appears in the accessory name.
        linked = False if active_cooling else _ensure_standard_host_bus(component, host, connections, used_ids)
        if "i2c" in protocols:
            linked = _ensure_i2c(component, host, connections, used_ids) or linked
        if "uart" in protocols:
            linked = _ensure_uart(component, host, connections, used_ids) or linked
        if "spi" in protocols:
            linked = _ensure_spi(component, host, connections, used_ids) or linked
        if "analog" in protocols:
            linked = _ensure_analog(component, host, connections, used_ids) or linked
        linked = _ensure_control(component, host, connections, used_ids) or linked
        linked = _ensure_semantic_sensor_control(component, host, connections, used_ids) or linked
        # Existing data/control membership is also sufficient evidence to close
        # the ordinary operating supply and return fanout.
        if active_cooling or linked or any(
            str(edge.get("wire_kind") or edge.get("classification") or "").lower() in {"data", "signal", "control"}
            for edge in _incident(connections, str(component.get("id") or ""))
        ):
            _ensure_power(component, host, components, connections, used_ids)
        _mark_self_contained_module(component, connections)

    # A module may only become classifiable after its supply/return/control
    # harness is completed, so perform one final idempotent classification pass.
    for component in components:
        _mark_self_contained_module(component, connections)

    result["components"] = components
    result["connections"] = connections
    return result


__all__ = ["repair_unambiguous_peripheral_harnesses"]
