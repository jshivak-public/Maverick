from __future__ import annotations

from architecture.electronic_model import normalize_electronic_architecture
from architecture.electronic_repair import apply_deterministic_repairs
from architecture.electronic_rules import validate_i2c, validate_uart


def _interface(component_id: str, name: str, protocol: str, direction: str = "bidirectional") -> dict:
    return {
        "id": f"{component_id}_{name.lower()}",
        "component_id": component_id,
        "name": name,
        "pin": name,
        "kind": "data",
        "interface_kind": "data",
        "protocol": protocol,
        "direction": direction,
        "required": True,
        "required_for_operation": True,
    }


def _candidate() -> dict:
    return {
        "title": "IMU interface regression",
        "components": [
            {
                "id": "stm32_controller",
                "label": "STM32 safety controller",
                "type": "Microcontroller",
                "capabilities": ["controller", "protocol_host"],
                "typed_interfaces": [
                    _interface("stm32_controller", "SDA", "i2c"),
                    _interface("stm32_controller", "SCL", "i2c", "output"),
                    _interface("stm32_controller", "TX", "uart", "output"),
                    _interface("stm32_controller", "RX", "uart", "input"),
                ],
            },
            {
                "id": "imu_sensor",
                "label": "IMU",
                "type": "Sensor",
                "capabilities": ["sensor", "protocol_device"],
                "protocols": ["i2c", "uart"],
                "typed_interfaces": [
                    _interface("imu_sensor", "SDA", "i2c"),
                    _interface("imu_sensor", "SCL", "i2c", "input"),
                    _interface("imu_sensor", "TX", "uart", "output"),
                    _interface("imu_sensor", "RX", "uart", "input"),
                ],
            },
        ],
        "connections": [
            {
                "id": "imu_scl",
                "from": "stm32_controller",
                "to": "imu_sensor",
                "from_interface_id": "stm32_controller_scl",
                "to_interface_id": "imu_sensor_scl",
                "from_pin": "SCL",
                "to_pin": "SCL",
                "protocol": "i2c",
                "signal_roles": ["SCL"],
                "wire_kind": "data",
            },
            {
                "id": "imu_sda_mislabeled_uart",
                "from": "stm32_controller",
                "to": "imu_sensor",
                "from_interface_id": "stm32_controller_sda",
                "to_interface_id": "imu_sensor_sda",
                "from_pin": "SDA",
                "to_pin": "SDA",
                "protocol": "uart",
                "signal_roles": ["SDA"],
                "wire_kind": "data",
            },
        ],
    }


def _repaired() -> dict:
    normalized = normalize_electronic_architecture(_candidate())
    return normalize_electronic_architecture(apply_deterministic_repairs(normalized))


def test_conductor_roles_override_stale_uart_label_and_select_i2c():
    architecture = _repaired()
    sda = next(edge for edge in architecture["connections"] if edge["id"] == "imu_sda_mislabeled_uart")
    assert sda["protocol"] == "i2c"

    imu = next(component for component in architecture["components"] if component["id"] == "imu_sensor")
    assert imu["operating_protocol"] == "i2c"
    assert imu["active_protocols"] == ["i2c"]
    assert set(imu["supported_protocols"]) >= {"i2c", "uart"}
    uart_interfaces = [item for item in imu["typed_interfaces"] if item.get("protocol") == "uart"]
    assert uart_interfaces
    assert all(item.get("required_for_operation") is False for item in uart_interfaces)


def test_selected_i2c_mode_does_not_create_coupled_i2c_and_uart_blockers():
    architecture = _repaired()
    i2c_issues = validate_i2c(architecture)
    uart_issues = validate_uart(architecture)
    assert not any(item.get("subject_id") == "imu_sensor" for item in i2c_issues)
    assert not any(item.get("subject_id") == "imu_sensor" for item in uart_issues)


def test_protocol_selection_does_not_prune_multi_bus_host():
    architecture = _repaired()
    controller = next(component for component in architecture["components"] if component["id"] == "stm32_controller")
    assert not controller.get("operating_protocol")
    assert {interface.get("protocol") for interface in controller["typed_interfaces"]} >= {"i2c", "uart"}
    assert all(interface.get("selection_status") != "supported_not_selected" for interface in controller["typed_interfaces"])


def test_rf_rx_terminal_is_not_reclassified_as_uart():
    candidate = {
        "components": [
            {
                "id": "vtx",
                "label": "Analog VTX",
                "type": "Communication",
                "typed_interfaces": [{
                    "id": "vtx_rf_out", "component_id": "vtx", "name": "RF_OUT",
                    "pin": "RF_OUT", "kind": "rf", "interface_kind": "rf",
                    "protocol": "rf", "direction": "output",
                }],
            },
            {
                "id": "monitor",
                "label": "FPV monitor",
                "type": "Display",
                "typed_interfaces": [{
                    "id": "monitor_rf_rx", "component_id": "monitor", "name": "RF_RX",
                    "pin": "RF_RX", "kind": "rf", "interface_kind": "rf",
                    "protocol": "rf", "direction": "input",
                }],
            },
        ],
        "connections": [{
            "id": "rf_video", "from": "vtx", "to": "monitor",
            "from_interface_id": "vtx_rf_out", "to_interface_id": "monitor_rf_rx",
            "from_pin": "RF_OUT", "to_pin": "RF_RX", "label": "5.8 GHz RF video",
            "protocol": "rf", "wire_kind": "data",
        }],
    }
    architecture = normalize_electronic_architecture(candidate)
    architecture = normalize_electronic_architecture(apply_deterministic_repairs(architecture))
    edge = architecture["connections"][0]
    assert edge["protocol"] == "rf"
    assert not validate_uart(architecture)


def test_service_pipeline_does_not_release_coupled_imu_protocol_blockers():
    from architecture import service

    normalized = service.normalize_architecture_response({
        "reply": "Generated architecture",
        "architecture": _candidate(),
    })
    messages = [{"role": "user", "content": "Build a robot using one IMU over I2C."}]
    issues = service.collect_architecture_issues(normalized, messages)
    issues = service.collect_authoritative_architecture_issues(normalized, issues, messages)
    protocol_blockers = [
        item for item in issues
        if isinstance(item, dict)
        and item.get("subject_id") == "imu_sensor"
        and str(item.get("rule_id") or "").startswith(("I2C.", "UART."))
    ]
    assert protocol_blockers == []
