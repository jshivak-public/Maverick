from __future__ import annotations

import copy

from architecture.electronic_engine import run_electronic_engine
from architecture.electronic_model import normalize_electronic_architecture
from architecture.electronic_rules import validate_power_paths, validate_uart
from architecture.service import component_kind


def _component(architecture: dict, component_id: str) -> dict:
    return next(item for item in architecture["components"] if item["id"] == component_id)


def _rule_ids(issues: list[dict], subject_id: str = "") -> set[str]:
    return {
        str(item.get("rule_id") or item.get("id") or item.get("code") or "")
        for item in issues
        if not subject_id or str(item.get("subject_id") or "") == subject_id
    }


def _controller() -> dict:
    return {
        "id": "controller",
        "label": "Flight controller / video router",
        "type": "Controller",
        "typed_interfaces": [
            {
                "id": "cam_in",
                "name": "CAM_IN analog video input",
                "kind": "data",
                "protocol": "analog",
                "direction": "input",
                "signal_roles": ["ANALOG"],
            },
            {
                "id": "uart1_tx",
                "name": "UART1 TX",
                "kind": "data",
                "protocol": "uart",
                "direction": "output",
                "signal_roles": ["TX"],
            },
            {
                "id": "uart1_rx",
                "name": "UART1 RX",
                "kind": "data",
                "protocol": "uart",
                "direction": "input",
                "signal_roles": ["RX"],
            },
        ],
    }


def _analog_camera(*, verified_uart: bool = False, one_wire_control: bool = False) -> dict:
    interfaces = [
        {
            "id": "camera_video_out",
            "name": "VIDEO_OUT / CVBS_OUT",
            "kind": "data",
            "protocol": "analog",
            "direction": "output",
            "signal_roles": ["ANALOG"],
        },
        {
            "id": "camera_5v",
            "name": "+5V supply",
            "kind": "power_input",
            "direction": "input",
            "voltage_domain": "5 V",
        },
        {
            "id": "camera_gnd",
            "name": "GND return",
            "kind": "ground",
            "direction": "passive",
        },
    ]
    if one_wire_control:
        interfaces.append(
            {
                "id": "camera_menu",
                "name": "Camera menu control",
                # Deliberately malformed model metadata. Canonical domain
                # semantics must turn this into dedicated simplex control.
                "kind": "data",
                "protocol": "uart",
                "direction": "input",
                "signal_roles": ["RX"],
            }
        )
    else:
        # Generic strings must not enroll a conventional analog camera in UART.
        interfaces.extend(
            [
                {
                    "id": "camera_tx",
                    "name": "TX serial camera control",
                    "kind": "data",
                    "protocol": "uart",
                    "direction": "output",
                    "signal_roles": ["TX"],
                },
                {
                    "id": "camera_rx",
                    "name": "RX serial camera control",
                    "kind": "data",
                    "protocol": "uart",
                    "direction": "input",
                    "signal_roles": ["RX"],
                },
            ]
        )
    camera = {
        "id": "analog_camera",
        "label": "Conventional analog CVBS FPV camera",
        "type": "Sensor",
        "role": "Analog video camera; generic camera control serial metadata",
        "voltage": "5 V",
        "typed_interfaces": interfaces,
    }
    if verified_uart:
        camera["verified_full_duplex_uart"] = True
        for interface in interfaces:
            if interface["id"] in {"camera_tx", "camera_rx"}:
                interface["verification_status"] = "datasheet_verified"
                interface["source_of_truth"] = "manufacturer_datasheet"
    return camera


def _video_edge() -> dict:
    return {
        "id": "camera_video",
        "from": "analog_camera",
        "to": "controller",
        "from_interface_id": "camera_video_out",
        "to_interface_id": "cam_in",
        "from_pin": "VIDEO_OUT",
        "to_pin": "CAM_IN",
        "protocol": "analog",
        "wire_kind": "data",
        "classification": "signal",
    }


def test_analog_cvbs_camera_video_out_does_not_create_uart_obligation():
    result = run_electronic_engine(
        {
            "title": "Analog camera semantic contract",
            "components": [_controller(), _analog_camera()],
            "connections": [_video_edge()],
        }
    )
    architecture = result["architecture"]
    camera = _component(architecture, "analog_camera")
    video = next(item for item in architecture["connections"] if item["id"] == "camera_video")

    assert camera["domain_specialization"] == "analog_video_camera"
    assert camera["uart_mode"] == "not_applicable"
    assert camera["analog_video_contract"]["primary_data_path"] == "VIDEO_OUT->downstream_video_input"
    assert video["protocol"] == "analog"
    assert video["link_mode"] == "simplex_tx"
    assert "UART.MISSING_TX_RX" not in _rule_ids(result["issues"], "analog_camera")
    assert not any(
        edge.get("protocol") == "uart"
        and "analog_camera" in {edge.get("source_component_id"), edge.get("target_component_id")}
        for edge in architecture["connections"]
    )


def test_analog_camera_one_wire_menu_control_stays_simplex_without_return_conductor():
    architecture = {
        "title": "One-wire analog camera menu control",
        "components": [_controller(), _analog_camera(one_wire_control=True)],
        "connections": [
            _video_edge(),
            {
                "id": "camera_menu_control",
                "from": "controller",
                "to": "analog_camera",
                "from_interface_id": "uart1_tx",
                "to_interface_id": "camera_menu",
                "from_pin": "UART1_TX",
                "to_pin": "MENU_CONTROL",
                # Deliberately stale generic UART metadata from model output.
                "protocol": "uart",
                "link_mode": "full_duplex",
                "classification": "control",
                "wire_kind": "data",
            },
        ],
    }
    result = run_electronic_engine(architecture)
    final = result["architecture"]
    camera = _component(final, "analog_camera")
    controls = [
        edge for edge in final["connections"]
        if "analog_camera" in {edge.get("source_component_id"), edge.get("target_component_id")}
        and edge.get("protocol") == "camera_control"
    ]

    assert camera["camera_control_mode"] == "single_wire_or_simplex"
    assert len(controls) == 1
    assert controls[0]["link_mode"] == "single_wire"
    assert "UART.MISSING_TX_RX" not in _rule_ids(result["issues"], "analog_camera")
    assert not any(
        edge.get("source_component_id") == "analog_camera"
        and edge.get("target_component_id") == "controller"
        and edge.get("protocol") in {"uart", "camera_control"}
        for edge in final["connections"]
    )


def test_verified_full_duplex_camera_uart_still_requires_crossed_tx_rx():
    base = {
        "title": "Verified camera UART",
        "components": [_controller(), _analog_camera(verified_uart=True)],
        "connections": [
            _video_edge(),
            {
                "id": "camera_tx_to_fc_rx",
                "from": "analog_camera",
                "to": "controller",
                "from_interface_id": "camera_tx",
                "to_interface_id": "uart1_rx",
                "from_pin": "TX",
                "to_pin": "UART1_RX",
                "protocol": "uart",
                "link_mode": "full_duplex",
                "classification": "data",
            },
        ],
    }
    normalized = normalize_electronic_architecture(base)
    camera = _component(normalized, "analog_camera")
    assert camera["analog_video_contract"]["full_duplex_uart_verified"] is True
    assert camera["uart_mode"] == "full_duplex"
    assert "UART.MISSING_TX_RX" in _rule_ids(validate_uart(normalized), "analog_camera")

    complete = copy.deepcopy(base)
    complete["connections"].append(
        {
            "id": "fc_tx_to_camera_rx",
            "from": "controller",
            "to": "analog_camera",
            "from_interface_id": "uart1_tx",
            "to_interface_id": "camera_rx",
            "from_pin": "UART1_TX",
            "to_pin": "RX",
            "protocol": "uart",
            "link_mode": "full_duplex",
            "classification": "data",
        }
    )
    assert "UART.MISSING_TX_RX" not in _rule_ids(
        validate_uart(normalize_electronic_architecture(complete)), "analog_camera"
    )


def test_expresslrs_receiver_keeps_full_duplex_crossed_uart_contract():
    base = {
        "title": "ELRS crossed UART contract",
        "components": [
            _controller(),
            {
                "id": "receiver",
                "label": "ExpressLRS receiver",
                "type": "Communication",
                "role": "CRSF receiver",
                "typed_interfaces": [
                    {"id": "rx_tx", "name": "RX_TX / CRSF TX", "kind": "data", "protocol": "uart", "direction": "output", "signal_roles": ["TX"]},
                    {"id": "rx_rx", "name": "RX_RX / CRSF RX", "kind": "data", "protocol": "uart", "direction": "input", "signal_roles": ["RX"]},
                ],
            },
        ],
        "connections": [
            {
                "id": "receiver_tx_to_fc_rx",
                "from": "receiver",
                "to": "controller",
                "from_interface_id": "rx_tx",
                "to_interface_id": "uart1_rx",
                "from_pin": "RX_TX",
                "to_pin": "UART1_RX",
                "protocol": "uart",
                "link_mode": "full_duplex",
                "classification": "data",
            }
        ],
    }
    normalized = normalize_electronic_architecture(base)
    receiver = _component(normalized, "receiver")
    assert receiver["uart_mode"] == "full_duplex"
    assert receiver["serial_contract"] == "crossed_tx_rx"
    assert "UART.MISSING_TX_RX" in _rule_ids(validate_uart(normalized), "receiver")

    complete = copy.deepcopy(base)
    complete["connections"].append(
        {
            "id": "fc_tx_to_receiver_rx",
            "from": "controller",
            "to": "receiver",
            "from_interface_id": "uart1_tx",
            "to_interface_id": "rx_rx",
            "from_pin": "UART1_TX",
            "to_pin": "RX_RX",
            "protocol": "uart",
            "link_mode": "full_duplex",
            "classification": "data",
        }
    )
    assert "UART.MISSING_TX_RX" not in _rule_ids(
        validate_uart(normalize_electronic_architecture(complete)), "receiver"
    )


def test_smartaudio_and_tramp_control_are_valid_simplex_links():
    for control_name in ("SmartAudio", "Tramp"):
        architecture = {
            "title": f"{control_name} simplex VTX control",
            "components": [
                _controller(),
                {
                    "id": "vtx",
                    "label": f"Analog video transmitter with {control_name}",
                    "type": "Communication",
                    "role": f"VTX {control_name} control",
                    "typed_interfaces": [
                        {
                            "id": "vtx_control",
                            "name": f"{control_name} control input",
                            "kind": "control",
                            "protocol": "uart",
                            "direction": "input",
                            "signal_roles": ["RX"],
                        }
                    ],
                },
            ],
            "connections": [
                {
                    "id": "vtx_control",
                    "from": "controller",
                    "to": "vtx",
                    "from_interface_id": "uart1_tx",
                    "to_interface_id": "vtx_control",
                    "from_pin": "UART1_TX",
                    "to_pin": "CONTROL",
                    "protocol": "uart",
                    "link_mode": "full_duplex",
                    "classification": "control",
                }
            ],
        }
        result = run_electronic_engine(architecture)
        final = result["architecture"]
        vtx = _component(final, "vtx")
        vtx_edges = [
            edge for edge in final["connections"]
            if {edge.get("source_component_id"), edge.get("target_component_id")} == {"controller", "vtx"}
            and edge.get("protocol") == "uart"
        ]
        assert vtx["uart_mode"] == "simplex_rx"
        assert vtx["serial_contract"] == "controller_tx_to_control_input"
        assert len(vtx_edges) == 1
        assert vtx_edges[0]["link_mode"] in {"simplex_tx", "simplex_rx", "single_wire"}
        assert "UART.MISSING_TX_RX" not in _rule_ids(result["issues"], "vtx")


def test_antenna_with_malformed_power_metadata_is_hard_excluded_as_source():
    normalized = normalize_electronic_architecture(
        {
            "components": [
                {
                    "id": "vtx_antenna",
                    "label": "5.8 GHz VTX antenna",
                    "type": "Power Source",
                    "category": "Power Source",
                    "provides_power": True,
                    "capabilities": ["antenna", "provides_power", "energy_storage"],
                    "voltage": "5 V",
                    "typed_interfaces": [
                        {"id": "fake_vout", "name": "VOUT 5V", "kind": "power_source", "direction": "output", "voltage_domain": "5 V"},
                        {"id": "rf", "name": "RF connector", "kind": "rf", "direction": "passive"},
                    ],
                }
            ],
            "connections": [],
        }
    )
    antenna = _component(normalized, "vtx_antenna")
    contract = antenna["energy_source_contract"]

    assert component_kind(antenna) == "communication"
    assert contract["hard_excluded"] is True
    assert contract["eligible"] is False
    assert contract["root_operating_source"] is False
    assert antenna["is_operating_energy_source"] is False
    assert "provides_power" not in set(antenna.get("capabilities") or [])
    assert "energy_storage" not in set(antenna.get("capabilities") or [])

    power_graph = normalize_electronic_architecture(
        {
            "components": [
                copy.deepcopy(normalized["components"][0]),
                {
                    "id": "flight_battery",
                    "label": "4S LiPo battery pack",
                    "type": "Power Source",
                    "voltage": "14.8 V",
                    "typed_interfaces": [
                        {"id": "battery_vbat", "name": "VBAT+", "kind": "power_source", "direction": "output", "voltage_domain": "14.8 V"},
                        {"id": "battery_gnd", "name": "GND", "kind": "ground", "direction": "passive"},
                    ],
                },
                {
                    "id": "load_controller",
                    "label": "Flight controller",
                    "type": "Controller",
                    "voltage": "5 V",
                    "typed_interfaces": [
                        {"id": "load_5v", "name": "5V input", "kind": "power_input", "direction": "input", "voltage_domain": "5 V"},
                        {"id": "load_gnd", "name": "GND", "kind": "ground", "direction": "passive"},
                    ],
                },
            ],
            "connections": [],
        }
    )
    power_issues = validate_power_paths(power_graph)
    missing = next(item for item in power_issues if item.get("rule_id") == "POWER.MISSING_POSITIVE")
    assert (missing.get("evidence") or [{}])[0].get("available_source_ids") == ["flight_battery"]


def test_battery_is_valid_root_energy_source_with_real_output_and_voltage():
    normalized = normalize_electronic_architecture(
        {
            "components": [
                {
                    "id": "flight_battery",
                    "label": "4S LiPo battery pack",
                    "type": "Power Source",
                    "voltage": "14.8 V nominal, 16.8 V maximum",
                    "typed_interfaces": [
                        {"id": "battery_vbat", "name": "VBAT+", "kind": "power_input", "direction": "input", "voltage_domain": "14.8 V"},
                        {"id": "battery_gnd", "name": "GND / battery negative", "kind": "ground", "direction": "passive"},
                    ],
                }
            ],
            "connections": [],
        }
    )
    battery = _component(normalized, "flight_battery")
    contract = battery["energy_source_contract"]
    positive = next(item for item in battery["typed_interfaces"] if item["id"] == "battery_vbat")

    assert contract["eligible"] is True
    assert contract["root_operating_source"] is True
    assert contract["source_kind"] == "energy_storage"
    assert positive["interface_kind"] == "power_source"
    assert positive["direction"] == "output"
    assert positive["current_role"] == "source"


def test_regulator_output_is_valid_downstream_source_not_root_energy_source():
    normalized = normalize_electronic_architecture(
        {
            "components": [
                {
                    "id": "five_volt_buck",
                    "label": "5 V buck regulator",
                    "type": "Regulator",
                    "voltage": "16.8 V input, regulated 5 V output",
                    "typed_interfaces": [
                        {"id": "vin", "name": "VIN", "kind": "power_input", "direction": "input", "voltage_domain": "16.8 V"},
                        {"id": "vout", "name": "VOUT 5V", "kind": "power_source", "direction": "output", "voltage_domain": "5 V"},
                        {"id": "gnd", "name": "GND", "kind": "ground", "direction": "passive"},
                    ],
                }
            ],
            "connections": [],
        }
    )
    regulator = _component(normalized, "five_volt_buck")
    contract = regulator["energy_source_contract"]

    assert contract["eligible"] is True
    assert contract["downstream_power_source"] is True
    assert contract["root_operating_source"] is False
    assert contract["source_kind"] == "regulator_output"
    assert "vout" in contract["power_output_interface_ids"]


def test_ordinary_sensor_is_never_promoted_to_source_by_bad_text_metadata():
    normalized = normalize_electronic_architecture(
        {
            "components": [
                {
                    "id": "temperature_sensor",
                    "label": "Temperature sensor",
                    "type": "Power Source",
                    "category": "Power Source",
                    "role": "Generated text incorrectly calls this a 5 V power source",
                    "description": "Bad model metadata: provides_power=true; power source output 5 V",
                    "provides_power": True,
                    "capabilities": ["sensor", "provides_power", "energy_storage"],
                    "voltage": "5 V",
                    "typed_interfaces": [
                        {"id": "fake_vout", "name": "VOUT", "kind": "power_source", "direction": "output", "voltage_domain": "5 V"},
                    ],
                }
            ],
            "connections": [],
        }
    )
    sensor = _component(normalized, "temperature_sensor")
    contract = sensor["energy_source_contract"]

    assert component_kind(sensor) == "sensor"
    assert contract["hard_excluded"] is True
    assert contract["eligible"] is False
    assert contract["root_operating_source"] is False
    assert sensor["is_operating_energy_source"] is False
    assert "provides_power" not in set(sensor.get("capabilities") or [])
    assert "energy_storage" not in set(sensor.get("capabilities") or [])
