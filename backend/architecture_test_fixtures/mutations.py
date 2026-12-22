"""Deterministic single-fault mutations for semantic architecture fixtures."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable

from .catalog import ArchetypeSpec
from .motifs import compile_archetype


@dataclass(frozen=True)
class MutationExpectation:
    rule_id: str
    subject_id: str
    bucket: str = "structural_blockers"


@dataclass(frozen=True)
class MutationCase:
    id: str
    archetype_slug: str
    fault: str
    architecture: dict[str, Any]
    expectation: MutationExpectation


Mutation = Callable[[dict[str, Any]], tuple[dict[str, Any], MutationExpectation]]


def _components(architecture: dict[str, Any]) -> list[dict[str, Any]]:
    return architecture.setdefault("components", [])


def _connections(architecture: dict[str, Any]) -> list[dict[str, Any]]:
    return architecture.setdefault("connections", [])


def _component(architecture: dict[str, Any], component_id: str) -> dict[str, Any]:
    return next(component for component in _components(architecture) if component.get("id") == component_id)


def _remove_connection_ids(architecture: dict[str, Any], connection_ids: set[str]) -> None:
    architecture["connections"] = [
        edge for edge in _connections(architecture) if edge.get("id") not in connection_ids
    ]
    for net in architecture.get("nets", []):
        net["member_connection_ids"] = [
            edge_id for edge_id in net.get("member_connection_ids", [])
            if edge_id not in connection_ids
        ]


def _remove_edges(architecture: dict[str, Any], predicate: Callable[[dict[str, Any]], bool]) -> set[str]:
    removed = {str(edge.get("id")) for edge in _connections(architecture) if predicate(edge)}
    if not removed:
        raise AssertionError("mutation did not find a matching connection")
    _remove_connection_ids(architecture, removed)
    return removed


def _remove_component(architecture: dict[str, Any], component_id: str) -> None:
    architecture["components"] = [
        component for component in _components(architecture)
        if component.get("id") != component_id
    ]
    removed = {
        str(edge.get("id")) for edge in _connections(architecture)
        if edge.get("source_component_id", edge.get("from")) == component_id
        or edge.get("target_component_id", edge.get("to")) == component_id
    }
    _remove_connection_ids(architecture, removed)


def _missing_power_edge(architecture: dict[str, Any], classification: str) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    _remove_edges(
        graph,
        lambda edge: edge.get("target_component_id", edge.get("to")) == "controller"
        and edge.get("classification") == classification,
    )
    rule = "POWER.MISSING_POSITIVE" if classification == "positive_power" else "POWER.MISSING_RETURN"
    return graph, MutationExpectation(rule, "controller")


def missing_positive(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _missing_power_edge(architecture, "positive_power")


def missing_return(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _missing_power_edge(architecture, "ground_return")


def no_source(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    _remove_component(graph, "source")
    return graph, MutationExpectation("POWER.NO_SOURCE", "architecture")


def _remove_protocol_signal(
    architecture: dict[str, Any],
    protocol: str,
    signal_role: str,
    rule_id: str,
    subject_id: str,
) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    _remove_edges(
        graph,
        lambda edge: str(edge.get("protocol") or "").upper() == protocol.upper()
        and edge.get("signal_role") == signal_role
        and edge.get("classification") != "termination",
    )
    return graph, MutationExpectation(rule_id, subject_id)


def missing_sck(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "SPI", "sck", "SPI.MISSING_SCK", "spi_bus")


def missing_mosi(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "SPI", "mosi", "SPI.MISSING_MOSI", "spi_bus")


def missing_miso(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "SPI", "miso", "SPI.MISSING_MISO", "spi_bus")


def missing_cs(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "SPI", "cs", "SPI.MISSING_CS", "spi_bus")


def duplicate_cs(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    chip_selects = [
        edge for edge in _connections(graph)
        if str(edge.get("protocol") or "").upper() == "SPI" and edge.get("signal_role") == "cs"
    ]
    if len(chip_selects) < 2:
        raise AssertionError("duplicate_cs requires at least two SPI devices")
    first, second = chip_selects[:2]
    old_net = second.get("net_id")
    second["net_id"] = first.get("net_id")
    second["source_interface_id"] = first.get("source_interface_id")
    second["from_interface_id"] = first.get("from_interface_id")
    second["source_pin"] = first.get("source_pin")
    second["from_pin"] = first.get("from_pin")
    for net in graph.get("nets", []):
        members = net.get("member_connection_ids", [])
        if net.get("id") == old_net:
            net["member_connection_ids"] = [item for item in members if item != second.get("id")]
        if net.get("id") == first.get("net_id") and second.get("id") not in members:
            members.append(second.get("id"))
    return graph, MutationExpectation("SPI.DUPLICATE_CS", "spi_bus")


def missing_sda(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "I2C", "sda", "I2C.MISSING_SDA", "i2c_bus")


def missing_scl(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "I2C", "scl", "I2C.MISSING_SCL", "i2c_bus")


def i2c_missing_pullups(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    _remove_component(graph, "i2c_pullups")
    graph["i2c_pullups_provided"] = False
    for net in graph.get("nets", []):
        if str(net.get("protocol") or "").upper() == "I2C":
            net["pullups_present"] = False
    return graph, MutationExpectation("I2C.MISSING_PULLUPS", "i2c_bus")


def i2c_address_collision(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    endpoint = _component(graph, "endpoint")
    clone = deepcopy(endpoint)
    clone["id"] = "endpoint_collision"
    clone["part_id"] = "part_endpoint_collision"
    for interface in clone.get("typed_interfaces", []):
        old_id = interface["id"]
        interface["id"] = old_id.replace("endpoint", "endpoint_collision", 1)
        interface["component_id"] = "endpoint_collision"
    _components(graph).append(clone)
    for role in ("sda", "scl"):
        template = next(
            edge for edge in _connections(graph)
            if str(edge.get("protocol") or "").upper() == "I2C"
            and edge.get("signal_role") == role
            and edge.get("target_component_id", edge.get("to")) == "endpoint"
        )
        edge = deepcopy(template)
        edge["id"] = f"i2c_collision_{role}"
        edge["to"] = edge["target_component_id"] = "endpoint_collision"
        edge["target_interface_id"] = edge["to_interface_id"] = str(edge["target_interface_id"]).replace("endpoint", "endpoint_collision", 1)
        _connections(graph).append(edge)
        next(net for net in graph.get("nets", []) if net.get("id") == edge.get("net_id"))["member_connection_ids"].append(edge["id"])
    return graph, MutationExpectation("I2C.ADDRESS_COLLISION", "i2c_bus")


def uart_tx_to_tx(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    edge = next(edge for edge in _connections(graph) if str(edge.get("protocol") or "").upper() == "UART")
    target_id = edge.get("target_component_id", edge.get("to"))
    target = _component(graph, target_id)
    target_tx = next(
        interface for interface in target.get("typed_interfaces", [])
        if interface.get("protocol") == "UART" and interface.get("signal_role") == "tx"
    )
    edge["target_interface_id"] = edge["to_interface_id"] = target_tx["id"]
    edge["target_pin"] = edge["to_pin"] = "TX"
    edge["target_signal_role"] = "tx"
    return graph, MutationExpectation("UART.TX_TO_TX", edge.get("bus_id") or "uart_bus")


def uart_missing_pair(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    uart_edges = [edge for edge in _connections(graph) if str(edge.get("protocol") or "").upper() == "UART"]
    _remove_connection_ids(graph, {str(uart_edges[0]["id"])})
    return graph, MutationExpectation("UART.MISSING_TX_RX", uart_edges[0].get("bus_id") or "uart_bus")


def can_missing_transceiver(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    _remove_component(graph, "transceiver")
    return graph, MutationExpectation("CAN.MISSING_CONTROLLER_TRANSCEIVER", "can_bus")


def can_missing_tx(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "CAN", "tx", "CAN.MISSING_TX", "can_bus")


def can_missing_rx(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "CAN", "rx", "CAN.MISSING_RX", "can_bus")


def can_missing_canh(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "CAN", "canh", "CAN.MISSING_CANH", "can_bus")


def can_missing_canl(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "CAN", "canl", "CAN.MISSING_CANL", "can_bus")


def rs485_missing_pair(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "RS-485", "b", "RS485.MISSING_PAIR", "rs485_bus")


def rs485_missing_direction(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "RS-485", "direction", "RS485.MISSING_DIRECTION_CONTROL", "transceiver")


def _usb_missing(architecture: dict[str, Any], role: str, rule: str) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "USB", role, rule, "usb_bus")


def usb_missing_vbus(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _usb_missing(architecture, "vbus", "USB.MISSING_VBUS")


def usb_missing_gnd(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _usb_missing(architecture, "gnd", "USB.MISSING_GND")


def usb_missing_dplus(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _usb_missing(architecture, "dplus", "USB.MISSING_DPLUS")


def usb_missing_dminus(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _usb_missing(architecture, "dminus", "USB.MISSING_DMINUS")


def usb_missing_cc(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _usb_missing(architecture, "cc", "USB.MISSING_CC")


def _driver_missing(
    architecture: dict[str, Any],
    predicate: Callable[[dict[str, Any]], bool],
    rule_id: str,
) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    _remove_edges(graph, predicate)
    return graph, MutationExpectation(rule_id, "driver")


def driver_missing_power(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _driver_missing(
        architecture,
        lambda edge: edge.get("target_component_id", edge.get("to")) == "driver"
        and edge.get("classification") == "positive_power",
        "DRIVER.MISSING_POWER",
    )


def driver_missing_control(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _driver_missing(
        architecture,
        lambda edge: edge.get("target_component_id", edge.get("to")) == "driver"
        and (
            edge.get("signal_role") in {"control", "control_input", "audio"}
            or edge.get("kind") in {"control", "signal", "data"}
        ),
        "DRIVER.MISSING_CONTROL",
    )


def driver_missing_output(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _driver_missing(
        architecture,
        lambda edge: edge.get("source_component_id", edge.get("from")) == "driver"
        and edge.get("signal_role") == "load_output",
        "DRIVER.MISSING_OUTPUT",
    )


def voltage_incompatible(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    endpoint = _component(graph, "endpoint")
    endpoint["power_requirements"]["nominal_voltage_v"] = 3.3
    endpoint["voltage"] = "3.3V only"
    endpoint["nominal_voltage_v"] = 3.3
    for domain in endpoint.get("voltage_domains", []):
        if domain.get("kind") == "power":
            domain["nominal_v"] = 3.3
    positive = next(interface for interface in endpoint.get("typed_interfaces", []) if interface.get("current_role") == "positive_input")
    positive["voltage_domain"] = 3.3
    positive["required_properties"] = {"voltage": "3.3V"}
    return graph, MutationExpectation("POWER.VOLTAGE_INCOMPATIBLE", "endpoint")


def series_capacity(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    fuse = _component(graph, "fuse")
    fuse["continuous_rating_a"] = 0.05
    fuse["fixture_metadata"]["series_path_capacity_a"] = 0.05
    return graph, MutationExpectation("POWER.SERIES_CAPACITY", "fuse")


def parallel_overload(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    source = _component(graph, "source")
    source["continuous_rating_a"] = 0.2
    source["output_current_a"] = 0.2
    source["fixture_metadata"]["parallel_load_budget_a"] = 0.2
    if any(component.get("id") == "regulator" for component in _components(graph)):
        regulator = _component(graph, "regulator")
        regulator["continuous_rating_a"] = 0.2
    return graph, MutationExpectation("POWER.PARALLEL_LOAD_EXCEEDED", "source")


def holder_without_battery(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    source = _component(graph, "source")
    source["label"] = source["name"] = "Empty battery holder"
    source["type"] = source["category"] = "Support"
    source["capabilities"] = ["connector", "assembly_support"]
    source["self_powered"] = False
    source["fixture_metadata"]["actual_energy_source_present"] = False
    source["fixture_metadata"]["holder_only"] = True
    return graph, MutationExpectation("SOURCE.HOLDER_WITHOUT_BATTERY", "source")


def charger_operating_path(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    charger = _component(graph, "charger")
    charger.update({
        "active": True,
        "live": True,
        "support_only": False,
        "capabilities": ["battery_charging", "provides_power", "power_conversion"],
    })
    charger["fixture_metadata"].update({"operating_path": True, "charging_only": False})
    charger["typed_interfaces"] = [
        {"id": "charger_positive_in", "component_id": "charger", "name": "charger input", "kind": "resource", "direction": "input", "current_role": "positive_input", "required": True, "confidence": 1.0},
        {"id": "charger_positive_out", "component_id": "charger", "name": "charger output", "kind": "resource", "direction": "output", "current_role": "positive_output", "required": True, "confidence": 1.0},
    ]
    charger["interfaces"] = ["charger input", "charger output"]
    source_to_fuse = next(edge for edge in _connections(graph) if edge.get("id") == "source_to_fuse")
    source_to_fuse["from"] = source_to_fuse["source_component_id"] = "charger"
    source_to_fuse["source_interface_id"] = source_to_fuse["from_interface_id"] = "charger_positive_out"
    inserted = deepcopy(source_to_fuse)
    inserted.update({
        "id": "source_to_charger_operating",
        "from": "source",
        "source_component_id": "source",
        "source_interface_id": "source_positive",
        "from_interface_id": "source_positive",
        "to": "charger",
        "target_component_id": "charger",
        "target_interface_id": "charger_positive_in",
        "to_interface_id": "charger_positive_in",
        "net_id": "charger_operating_input",
    })
    _connections(graph).append(inserted)
    graph.setdefault("nets", []).append({"id": "charger_operating_input", "kind": "resource", "member_connection_ids": [inserted["id"]]})
    return graph, MutationExpectation("POWER.CHARGER_IN_OPERATING_PATH", "charger")


def mechanical_electrical(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    edge = next(edge for edge in _connections(graph) if edge.get("classification") == "mechanical")
    edge.update({
        "kind": "resource",
        "connection_kind": "resource",
        "classification": "positive_power",
        "wire_kind": "power",
    })
    return graph, MutationExpectation("MECHANICAL.ELECTRICAL_MISMATCH", "mechanism")


def analog_missing_signal(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    return _remove_protocol_signal(architecture, "ANALOG", "analog", "ANALOG.MISSING_SIGNAL", "endpoint")


def led_missing_limiting(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    driver = _component(graph, "driver")
    driver["capabilities"] = [
        capability for capability in driver.get("capabilities", [])
        if capability not in {"current_limiting", "led_current_limiting", "regulated_led_driver"}
    ]
    return graph, MutationExpectation("LED.MISSING_CURRENT_LIMITING", "load")


def rf_conductive(architecture: dict[str, Any]) -> tuple[dict[str, Any], MutationExpectation]:
    graph = deepcopy(architecture)
    edge = next(edge for edge in _connections(graph) if edge.get("signal_role") == "air_link")
    edge.update({
        "kind": "data",
        "connection_kind": "data",
        "classification": "conductive_wire",
        "wire_kind": "data",
        "conductive": True,
    })
    return graph, MutationExpectation("RF.CONDUCTIVE_AIR_LINK", "wireless_link")


MUTATIONS: dict[str, Mutation] = {
    "missing_positive": missing_positive,
    "missing_return": missing_return,
    "no_source": no_source,
    "missing_sck": missing_sck,
    "missing_mosi": missing_mosi,
    "missing_miso": missing_miso,
    "missing_cs": missing_cs,
    "duplicate_cs": duplicate_cs,
    "missing_sda": missing_sda,
    "missing_scl": missing_scl,
    "i2c_missing_pullups": i2c_missing_pullups,
    "i2c_address_collision": i2c_address_collision,
    "uart_tx_to_tx": uart_tx_to_tx,
    "uart_missing_pair": uart_missing_pair,
    "can_missing_transceiver": can_missing_transceiver,
    "can_missing_tx": can_missing_tx,
    "can_missing_rx": can_missing_rx,
    "can_missing_canh": can_missing_canh,
    "can_missing_canl": can_missing_canl,
    "rs485_missing_pair": rs485_missing_pair,
    "rs485_missing_direction": rs485_missing_direction,
    "usb_missing_vbus": usb_missing_vbus,
    "usb_missing_gnd": usb_missing_gnd,
    "usb_missing_dplus": usb_missing_dplus,
    "usb_missing_dminus": usb_missing_dminus,
    "usb_missing_cc": usb_missing_cc,
    "driver_missing_power": driver_missing_power,
    "driver_missing_control": driver_missing_control,
    "driver_missing_output": driver_missing_output,
    "voltage_incompatible": voltage_incompatible,
    "series_capacity": series_capacity,
    "parallel_overload": parallel_overload,
    "holder_without_battery": holder_without_battery,
    "charger_operating_path": charger_operating_path,
    "mechanical_electrical": mechanical_electrical,
    "analog_missing_signal": analog_missing_signal,
    "led_missing_limiting": led_missing_limiting,
    "rf_conductive": rf_conductive,
}


def compile_mutation(spec: ArchetypeSpec) -> MutationCase:
    canonical = compile_archetype(spec)
    try:
        mutation = MUTATIONS[spec.mutation]
    except KeyError as exc:
        raise AssertionError(f"Unknown mutation {spec.mutation!r} for {spec.slug}") from exc
    architecture, expectation = mutation(canonical)
    architecture["fixture_mutation"] = {
        "id": f"{spec.slug}.{spec.mutation}",
        "fault": spec.mutation,
        "expected_rule_id": expectation.rule_id,
        "expected_subject_id": expectation.subject_id,
        "expected_bucket": expectation.bucket,
    }
    return MutationCase(
        id=f"{spec.slug}.{spec.mutation}",
        archetype_slug=spec.slug,
        fault=spec.mutation,
        architecture=architecture,
        expectation=expectation,
    )
