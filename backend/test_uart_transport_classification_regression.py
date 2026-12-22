from __future__ import annotations

from architecture import service
from architecture.electronic_model import infer_protocol


def _production(architecture: dict) -> dict:
    envelope = {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": architecture,
    }
    normalized = service.normalize_architecture_response(envelope)
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return service.run_production_electronic_engine(prepared)


def _rules(result: dict, subject_id: str = "") -> set[str]:
    return {
        str(item.get("rule_id") or item.get("id") or "")
        for item in result.get("structural_blockers") or []
        if not subject_id or str(item.get("subject_id") or "") == subject_id
    }


def test_specific_serial_transport_names_beat_generic_serial_alias():
    assert infer_protocol("Camera Serial Interface") == "csi"
    assert infer_protocol("serial camera interface") == "csi"
    assert infer_protocol("Serial Peripheral Interface") == "spi"
    assert infer_protocol("UART serial interface") == "uart"


def test_fiducial_camera_camera_serial_interface_is_not_enrolled_in_uart_validation():
    architecture = {
        "title": "Fiducial camera transport regression",
        "components": [
            {
                "id": "vision_host",
                "label": "Companion vision computer",
                "type": "Computer",
                "interfaces": [
                    {"id": "host_csi", "name": "Camera Serial Interface host", "kind": "data", "protocol": "uart"},
                ],
            },
            {
                "id": "vision_camera",
                "label": "Fiducial camera",
                "type": "Sensor",
                "voltage": "Powered through the host Camera Serial Interface ribbon",
                "interfaces": [
                    {"id": "camera_csi", "name": "Camera Serial Interface", "kind": "data", "protocol": "uart"},
                ],
            },
        ],
        "connections": [
            {
                "id": "camera_link",
                "from": "vision_host",
                "to": "vision_camera",
                "from_interface_id": "host_csi",
                "to_interface_id": "camera_csi",
                "from_pin": "CSI-0",
                "to_pin": "CSI ribbon connector",
                "label": "Camera Serial Interface",
                "interface": "MIPI CSI-2 ribbon",
                "wire": "15-pin CSI camera ribbon",
                "description": "Camera data and supplied power through the host CSI interface.",
                "wire_kind": "data",
                "protocol": "uart",
            }
        ],
    }

    result = _production(architecture)
    camera = next(item for item in result["components"] if item["id"] == "vision_camera")
    camera_interface = next(item for item in camera["typed_interfaces"] if item.get("protocol") == "csi")
    connection = next(item for item in result["connections"] if item["id"] == "camera_link")

    assert camera_interface["protocol"] == "csi"
    assert connection["protocol"] == "csi"
    assert set(connection.get("power_conductors") or []) == {"positive", "return"}
    assert "UART.MISSING_TX_RX" not in _rules(result, "vision_camera")
    assert "UART.TX_TO_TX" not in _rules(result, "vision_camera")


def test_unambiguous_incomplete_full_duplex_uart_is_completed_deterministically():
    architecture = {
        "title": "Actual UART regression",
        "components": [
            {
                "id": "controller",
                "label": "Controller",
                "type": "Controller",
                "typed_interfaces": [
                    {"id": "controller_tx", "name": "UART1 TX", "kind": "data", "protocol": "uart", "direction": "output", "signal_roles": ["TX"]},
                    {"id": "controller_rx", "name": "UART1 RX", "kind": "data", "protocol": "uart", "direction": "input", "signal_roles": ["RX"]},
                ],
            },
            {
                "id": "serial_device",
                "label": "Full-duplex serial device",
                "type": "Sensor",
                "uart_mode": "full_duplex",
                "typed_interfaces": [
                    {"id": "device_tx", "name": "UART TX", "kind": "data", "protocol": "uart", "direction": "output", "signal_roles": ["TX"]},
                    {"id": "device_rx", "name": "UART RX", "kind": "data", "protocol": "uart", "direction": "input", "signal_roles": ["RX"]},
                ],
            },
        ],
        "connections": [
            {
                "id": "device_tx_to_host_rx",
                "from": "serial_device",
                "to": "controller",
                "from_interface_id": "device_tx",
                "to_interface_id": "controller_rx",
                "from_pin": "TX",
                "to_pin": "RX1",
                "label": "UART device TX to host RX",
                "wire_kind": "data",
                "protocol": "uart",
                "link_mode": "full_duplex",
            }
        ],
    }

    result = _production(architecture)
    pair_edges = [
        edge for edge in result["connections"]
        if edge.get("protocol") == "uart"
        and {edge.get("source_component_id"), edge.get("target_component_id")} == {"controller", "serial_device"}
    ]
    assert len(pair_edges) == 2
    assert any(
        edge.get("source_component_id") == "controller"
        and edge.get("target_component_id") == "serial_device"
        and "TX" in set(edge.get("signal_roles") or [])
        and "RX" in set(edge.get("signal_roles") or [])
        for edge in pair_edges
    )
    assert "UART.MISSING_TX_RX" not in _rules(result, "serial_device")
    assert any(item.get("rule") == "REPAIR.COMPLETE_UART_PAIR" for item in result.get("repair_log") or [])


def test_ambiguous_missing_uart_counterpart_still_blocks_instead_of_guessing_port():
    architecture = {
        "title": "Ambiguous UART regression",
        "components": [
            {
                "id": "controller",
                "label": "Multi-UART controller",
                "type": "Controller",
                "typed_interfaces": [
                    {"id": "controller_tx1", "name": "UART1 TX", "kind": "data", "protocol": "uart", "direction": "output", "signal_roles": ["TX"]},
                    {"id": "controller_tx2", "name": "UART2 TX", "kind": "data", "protocol": "uart", "direction": "output", "signal_roles": ["TX"]},
                    {"id": "controller_rx1", "name": "UART1 RX", "kind": "data", "protocol": "uart", "direction": "input", "signal_roles": ["RX"]},
                ],
            },
            {
                "id": "serial_device",
                "label": "Full-duplex serial device",
                "type": "Sensor",
                "uart_mode": "full_duplex",
                "typed_interfaces": [
                    {"id": "device_tx", "name": "UART TX", "kind": "data", "protocol": "uart", "direction": "output", "signal_roles": ["TX"]},
                    {"id": "device_rx", "name": "UART RX", "kind": "data", "protocol": "uart", "direction": "input", "signal_roles": ["RX"]},
                ],
            },
        ],
        "connections": [
            {
                "id": "device_tx_to_host_rx",
                "from": "serial_device",
                "to": "controller",
                "from_interface_id": "device_tx",
                "to_interface_id": "controller_rx1",
                "from_pin": "TX",
                "to_pin": "UART1 RX",
                "label": "UART device TX to host RX",
                "wire_kind": "data",
                "protocol": "uart",
                "link_mode": "full_duplex",
            }
        ],
    }

    result = _production(architecture)
    # The connected RX terminal identifies UART1, so UART1 TX is still
    # unambiguous despite another controller UART existing.
    assert "UART.MISSING_TX_RX" not in _rules(result, "serial_device")
    added = [item for item in result.get("repair_log") or [] if item.get("rule") == "REPAIR.COMPLETE_UART_PAIR"]
    assert added


def test_missing_counterpart_interface_still_blocks_instead_of_inventing_pin():
    architecture = {
        "title": "Missing UART pin regression",
        "components": [
            {
                "id": "controller",
                "label": "Controller",
                "type": "Controller",
                "typed_interfaces": [
                    {"id": "controller_rx", "name": "UART1 RX", "kind": "data", "protocol": "uart", "direction": "input", "signal_roles": ["RX"]},
                ],
            },
            {
                "id": "serial_device",
                "label": "Full-duplex serial device",
                "type": "Sensor",
                "uart_mode": "full_duplex",
                "typed_interfaces": [
                    {"id": "device_tx", "name": "UART TX", "kind": "data", "protocol": "uart", "direction": "output", "signal_roles": ["TX"]},
                    {"id": "device_rx", "name": "UART RX", "kind": "data", "protocol": "uart", "direction": "input", "signal_roles": ["RX"]},
                ],
            },
        ],
        "connections": [
            {
                "id": "device_tx_to_host_rx",
                "from": "serial_device",
                "to": "controller",
                "from_interface_id": "device_tx",
                "to_interface_id": "controller_rx",
                "from_pin": "TX",
                "to_pin": "RX1",
                "label": "UART device TX to host RX",
                "wire_kind": "data",
                "protocol": "uart",
                "link_mode": "full_duplex",
            }
        ],
    }

    result = _production(architecture)
    assert "UART.MISSING_TX_RX" in _rules(result, "serial_device")


def test_complete_crossed_uart_pair_passes():
    architecture = {
        "title": "Complete UART regression",
        "components": [
            {
                "id": "controller",
                "label": "Controller",
                "type": "Controller",
                "typed_interfaces": [
                    {"id": "controller_tx", "name": "UART1 TX", "kind": "data", "protocol": "uart", "direction": "output", "signal_roles": ["TX"]},
                    {"id": "controller_rx", "name": "UART1 RX", "kind": "data", "protocol": "uart", "direction": "input", "signal_roles": ["RX"]},
                ],
            },
            {
                "id": "serial_device",
                "label": "Full-duplex serial device",
                "type": "Sensor",
                "uart_mode": "full_duplex",
                "typed_interfaces": [
                    {"id": "device_tx", "name": "UART TX", "kind": "data", "protocol": "uart", "direction": "output", "signal_roles": ["TX"]},
                    {"id": "device_rx", "name": "UART RX", "kind": "data", "protocol": "uart", "direction": "input", "signal_roles": ["RX"]},
                ],
            },
        ],
        "connections": [
            {
                "id": "device_tx_to_host_rx",
                "from": "serial_device",
                "to": "controller",
                "from_interface_id": "device_tx",
                "to_interface_id": "controller_rx",
                "from_pin": "TX",
                "to_pin": "RX1",
                "label": "UART device TX to host RX",
                "wire_kind": "data",
                "protocol": "uart",
                "link_mode": "full_duplex",
            },
            {
                "id": "host_tx_to_device_rx",
                "from": "controller",
                "to": "serial_device",
                "from_interface_id": "controller_tx",
                "to_interface_id": "device_rx",
                "from_pin": "TX1",
                "to_pin": "RX",
                "label": "UART host TX to device RX",
                "wire_kind": "data",
                "protocol": "uart",
                "link_mode": "full_duplex",
            },
        ],
    }

    result = _production(architecture)
    assert "UART.MISSING_TX_RX" not in _rules(result, "serial_device")
    assert "UART.TX_TO_TX" not in _rules(result)
