"""Generic blocker-blanket regressions built from stochastic production outputs.

These tests protect the normalization boundary: harmless LLM shape variation must
not become a structural blocker, while explicit unsafe contradictions remain
blocking.
"""

from __future__ import annotations

from chatbot_backend import apply_design_gate, normalize_architecture_response
from architecture import service
from architecture.electronic_engine import run_electronic_engine


def _production(raw_architecture):
    envelope = {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": raw_architecture,
    }
    return apply_design_gate(normalize_architecture_response(envelope), [])["architecture"]


def _rule_ids(issues):
    return {str(item.get("rule_id") or item.get("id") or "") for item in issues}


def _all_rule_ids(result):
    return _rule_ids(result.get("structural_blockers", [])) | _rule_ids(result.get("verification_items", []))


def test_aggregate_esc_motor_output_does_not_invent_per_channel_interfaces():
    architecture = {
        "components": [
            {
                "id": "battery",
                "label": "4S LiPo",
                "type": "Power Source",
                "voltage": "12.0-16.8V",
                "interfaces": ["XT60 positive", "XT60 negative"],
                "pins": ["+", "-"],
            },
            {
                "id": "esc",
                "label": "4-in-1 ESC with 5V BEC",
                "type": "Driver",
                "voltage": "3-6S input; 5V BEC output",
                "interfaces": ["VBAT input", "GND", "5V BEC output", "M1-M4 three-phase outputs"],
                "pins": ["VBAT+", "GND", "5V", "M1 A/B/C", "M2 A/B/C", "M3 A/B/C", "M4 A/B/C"],
            },
            {
                "id": "motors",
                "label": "2207 brushless motors",
                "type": "Actuator",
                "voltage": "4S-compatible three-phase drive",
                "quantity": 4,
                "interfaces": ["three-phase input", "shaft output"],
                "pins": ["phase A", "phase B", "phase C", "shaft"],
            },
        ],
        "connections": [
            {
                "id": "battery_positive",
                "from": "battery",
                "to": "esc",
                "from_pin": "+",
                "to_pin": "VBAT+",
                "label": "VBAT_RAW",
                "wire_kind": "power",
            },
            {
                "id": "battery_ground",
                "from": "battery",
                "to": "esc",
                "from_pin": "-",
                "to_pin": "GND",
                "label": "GND_RAW",
                "wire_kind": "power",
            },
            {
                "id": "esc_to_motors",
                "from": "esc",
                "to": "motors",
                "from_pin": "A/B/C M1-M4",
                "to_pin": "phase A/B/C x4",
                "label": "MOTOR_3PHASE_M1_M4",
                "interface": "four three-phase outputs",
                "wire_kind": "power",
            },
        ],
    }

    expanded = service.expand_multichannel_driver_outputs(architecture)
    motor_edges = [edge for edge in expanded["connections"] if edge["id"].startswith("esc_to_motors")]
    assert len(motor_edges) == 1
    assert motor_edges[0]["aggregate_repeated_load"] is True
    assert motor_edges[0]["multiplicity"] == 4

    result = _production(architecture)
    blockers = _rule_ids(result["structural_blockers"])
    assert "GRAPH.INVALID_INTERFACE_ENDPOINT" not in blockers
    assert "POWER.VOLTAGE_INCOMPATIBLE" not in blockers


def test_passive_rf_antenna_never_requires_dc_power():
    architecture = {
        "components": [
            {
                "id": "vtx",
                "label": "5.8GHz video transmitter",
                "type": "Communication",
                "voltage": "5V",
                "interfaces": ["5V", "GND", "MMCX RF output"],
            },
            {
                "id": "antenna",
                "label": "5.8GHz RHCP MMCX antenna",
                "type": "Passive",
                "voltage": "Not powered",
                "interfaces": ["MMCX male RF"],
            },
        ],
        "connections": [
            {
                "id": "vtx_rf",
                "from": "vtx",
                "to": "antenna",
                "label": "5.8GHz RF",
                "wire_kind": "data",
                "from_pin": "MMCX",
                "to_pin": "MMCX",
            }
        ],
    }
    result = _production(architecture)
    antenna_issues = [
        item for item in result["structural_blockers"]
        if "antenna" in str(item.get("subject_id") or "").lower()
    ]
    assert not antenna_issues


def test_internal_battery_handheld_radio_is_external_self_powered():
    architecture = {
        "components": [
            {
                "id": "radio",
                "label": "Pilot ELRS radio transmitter",
                "type": "Communication",
                "category": "External Interface",
                "voltage": "Internal user-managed battery",
                "interfaces": ["2.4GHz ExpressLRS RF"],
            },
            {
                "id": "receiver",
                "label": "ELRS receiver",
                "type": "Communication",
                "voltage": "5V",
                "interfaces": ["2.4GHz RF"],
            },
        ],
        "connections": [
            {
                "id": "rf_link",
                "from": "radio",
                "to": "receiver",
                "label": "ELRS 2.4GHz RF",
                "wire_kind": "data",
            }
        ],
    }
    result = _production(architecture)
    radio_power_blockers = [
        item for item in result["structural_blockers"]
        if item.get("subject_id") == "radio" and str(item.get("rule_id") or "").startswith("POWER.")
    ]
    assert not radio_power_blockers


def test_bundled_bidirectional_crsf_link_is_not_tx_to_tx():
    architecture = {
        "components": [
            {"id": "receiver", "label": "Integrated ELRS receiver", "type": "Communication", "interfaces": ["Internal CRSF UART"]},
            {"id": "fc", "label": "Flight controller", "type": "Controller", "interfaces": ["UART1"]},
        ],
        "connections": [
            {
                "id": "crsf",
                "from": "receiver",
                "to": "fc",
                "label": "CRSF_UART",
                "interface": "Internal CRSF serial",
                "wire_kind": "data",
                "from_pin": "TX/RX",
                "to_pin": "RX1/TX1",
            }
        ],
    }
    result = _production(architecture)
    assert "UART.TX_TO_TX" not in _rule_ids(result["structural_blockers"])


def test_finished_usb_c_host_and_cable_have_implicit_cc_and_can_source_vbus():
    architecture = {
        "components": [
            {
                "id": "phone",
                "label": "USB-C iPhone",
                "type": "Communication",
                "category": "External Interface",
                "voltage": "USB-C VBUS nominal 5V; internal battery",
                "interfaces": ["USB-C receptacle"],
                "pins": ["VBUS", "GND", "D+", "D-"],
            },
            {
                "id": "cable",
                "label": "USB-C to USB-B cable",
                "type": "Connector",
                "interfaces": ["USB-C male", "USB-B male"],
                "pins": ["VBUS", "GND", "D+", "D-"],
            },
            {
                "id": "dac",
                "label": "USB bus-powered DAC",
                "type": "Communication",
                "voltage": "USB bus powered, nominal 5V",
                "interfaces": ["USB-B receptacle"],
                "pins": ["USB VBUS", "USB GND", "USB D+", "USB D-"],
            },
        ],
        "connections": [
            {"id": "p_vbus", "from": "phone", "to": "cable", "label": "USB_VBUS", "wire_kind": "power", "from_pin": "VBUS", "to_pin": "VBUS"},
            {"id": "p_gnd", "from": "phone", "to": "cable", "label": "USB_GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
            {"id": "p_dp", "from": "phone", "to": "cable", "label": "USB_DPLUS", "wire_kind": "data", "from_pin": "D+", "to_pin": "D+"},
            {"id": "p_dm", "from": "phone", "to": "cable", "label": "USB_DMINUS", "wire_kind": "data", "from_pin": "D-", "to_pin": "D-"},
            {"id": "c_vbus", "from": "cable", "to": "dac", "label": "USB_VBUS", "wire_kind": "power", "from_pin": "VBUS", "to_pin": "USB VBUS"},
            {"id": "c_gnd", "from": "cable", "to": "dac", "label": "USB_GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "USB GND"},
            {"id": "c_dp", "from": "cable", "to": "dac", "label": "USB_DPLUS", "wire_kind": "data", "from_pin": "D+", "to_pin": "USB D+"},
            {"id": "c_dm", "from": "cable", "to": "dac", "label": "USB_DMINUS", "wire_kind": "data", "from_pin": "D-", "to_pin": "USB D-"},
        ],
    }
    result = _production(architecture)
    blockers = _rule_ids(result["structural_blockers"])
    assert "USB.MISSING_CC" not in blockers
    assert not any(
        item.get("rule_id") == "POWER.MISSING_POSITIVE" and item.get("subject_id") == "dac"
        for item in result["structural_blockers"]
    )


def test_integrated_receiver_accepts_compact_3v3_internal_power_edge():
    architecture = {
        "components": [
            {
                "id": "battery",
                "label": "1S battery",
                "type": "Power Source",
                "voltage": "3.0-4.35V",
                "interfaces": ["VBAT", "GND"],
            },
            {
                "id": "esc",
                "label": "AIO ESC and regulator section",
                "type": "Driver",
                "part_id": "aio_board",
                "voltage": "1S input; internal 3.3V regulated output",
                "interfaces": ["VBAT input", "GND", "Internal 3.3V rail"],
                "pins": ["VBAT", "GND", "3V3"],
            },
            {
                "id": "fc",
                "label": "AIO flight controller section",
                "type": "Controller",
                "part_id": "aio_board",
                "voltage": "3.3V regulated internally from 1S input",
                "interfaces": ["Internal 3.3V rail", "GND"],
                "pins": ["3V3", "GND"],
            },
            {
                "id": "receiver",
                "label": "Integrated ELRS receiver",
                "type": "Communication",
                "part_id": "aio_board",
                "voltage": "3.3V regulated internally",
                "interfaces": ["Internal CRSF UART"],
                "pins": ["3V3", "GND", "TX", "RX"],
            },
        ],
        "connections": [
            {"id": "bat_esc_vbat", "from": "battery", "to": "esc", "label": "VBAT_1S", "wire_kind": "power", "from_pin": "VBAT", "to_pin": "VBAT"},
            {"id": "bat_esc_gnd", "from": "battery", "to": "esc", "label": "GND_COMMON", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
            {"id": "esc_fc_3v3", "from": "esc", "to": "fc", "label": "3V3_LOGIC", "wire_kind": "power", "from_pin": "3V3", "to_pin": "3V3", "wire": "Board copper trace"},
            {"id": "esc_fc_gnd", "from": "esc", "to": "fc", "label": "GND_COMMON", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND", "wire": "Board copper trace"},
            {"id": "fc_rx_3v3", "from": "fc", "to": "receiver", "label": "3V3_LOGIC", "wire_kind": "power", "from_pin": "3V3", "to_pin": "3V3", "wire": "Board copper trace"},
            {"id": "fc_rx_gnd", "from": "fc", "to": "receiver", "label": "GND_COMMON", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND", "wire": "Board copper trace"},
        ],
    }
    result = _production(architecture)
    assert not any(
        item.get("rule_id") == "POWER.MISSING_POSITIVE" and item.get("subject_id") == "receiver"
        for item in result["structural_blockers"]
    )


def test_bare_usb_c_breakout_still_blocks_without_cc_configuration():
    architecture = {
        "components": [
            {
                "id": "source",
                "label": "5V bench source",
                "type": "Power Source",
                "voltage": "5V",
                "interfaces": ["5V output", "GND"],
            },
            {
                "id": "usb_breakout",
                "label": "Bare USB-C receptacle breakout",
                "type": "Connector",
                "interfaces": ["USB-C receptacle"],
                "pins": ["VBUS", "GND", "D+", "D-"],
            },
            {
                "id": "device",
                "label": "USB device controller",
                "type": "Controller",
                "voltage": "5V",
                "interfaces": ["USB device"],
                "pins": ["VBUS", "GND", "D+", "D-"],
            },
        ],
        "connections": [
            {"id": "vbus_in", "from": "source", "to": "usb_breakout", "label": "USB_VBUS", "wire_kind": "power", "from_pin": "5V", "to_pin": "VBUS"},
            {"id": "gnd_in", "from": "source", "to": "usb_breakout", "label": "USB_GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
            {"id": "usb_dp", "from": "usb_breakout", "to": "device", "label": "USB_DPLUS", "wire_kind": "data", "from_pin": "D+", "to_pin": "D+"},
            {"id": "usb_dm", "from": "usb_breakout", "to": "device", "label": "USB_DMINUS", "wire_kind": "data", "from_pin": "D-", "to_pin": "D-"},
            {"id": "usb_vbus", "from": "usb_breakout", "to": "device", "label": "USB_VBUS", "wire_kind": "power", "from_pin": "VBUS", "to_pin": "VBUS"},
            {"id": "usb_gnd", "from": "usb_breakout", "to": "device", "label": "USB_GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
        ],
    }
    result = _production(architecture)
    assert "USB.MISSING_CC" in _rule_ids(result["structural_blockers"])


def test_power_source_identity_fields_do_not_form_phantom_compound_terms():
    architecture = {
        "components": [
            {
                "id": "portable_battery",
                "part_id": "monitor_module_supply",
                "label": "3S portable battery",
                "type": "Power Source",
                "voltage": "11.1V nominal, 12.6V maximum",
                "interfaces": ["XT60 positive output", "XT60 negative return"],
                "pins": ["XT60 +", "XT60 -"],
            },
            {
                "id": "display",
                "label": "Portable field display",
                "type": "Display",
                "voltage": "7-24V DC input",
                "interfaces": ["DC positive input", "DC return"],
                "pins": ["DC +", "DC -"],
            },
        ],
        "connections": [
            {
                "id": "display_positive",
                "from": "portable_battery",
                "to": "display",
                "label": "DISPLAY_POSITIVE",
                "kind": "resource",
                "wire_kind": "power",
                "from_pin": "XT60 +",
                "to_pin": "DC +",
            },
            {
                "id": "display_return",
                "from": "portable_battery",
                "to": "display",
                "label": "DISPLAY_RETURN",
                "kind": "resource",
                "wire_kind": "power",
                "from_pin": "XT60 -",
                "to_pin": "DC -",
            },
        ],
    }
    result = _production(architecture)
    blockers = _rule_ids(result["structural_blockers"])
    assert "POWER.MISSING_POSITIVE" not in blockers
    assert "POWER.MISSING_RETURN" not in blockers


def test_multiple_power_domains_are_validated_against_their_local_sources():
    architecture = {
        "components": [
            {"id": "source_a", "label": "12V battery pack", "type": "Power Source", "voltage": "12V", "pins": ["+", "-"]},
            {"id": "source_b", "label": "5V power bank", "type": "Power Source", "voltage": "5V", "pins": ["5V OUT", "GND"]},
            {"id": "controller", "label": "12V controller", "type": "Controller", "voltage": "12V", "pins": ["VIN", "GND"]},
            {"id": "display", "label": "5V display", "type": "Display", "voltage": "5V", "pins": ["5V", "GND"]},
        ],
        "connections": [
            {"id": "a_pos", "from": "source_a", "to": "controller", "label": "12V_POS", "wire_kind": "power", "from_pin": "+", "to_pin": "VIN"},
            {"id": "a_ret", "from": "source_a", "to": "controller", "label": "12V_RETURN", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
            {"id": "b_pos", "from": "source_b", "to": "display", "label": "5V_POS", "wire_kind": "power", "from_pin": "5V OUT", "to_pin": "5V"},
            {"id": "b_ret", "from": "source_b", "to": "display", "label": "5V_RETURN", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
        ],
    }
    result = _production(architecture)
    blockers = _rule_ids(result["structural_blockers"])
    assert "POWER.MISSING_POSITIVE" not in blockers
    assert "POWER.MISSING_RETURN" not in blockers
    assert "POWER.SOURCE_REFERENCE_MISMATCH" not in blockers


def test_positive_and_return_from_different_sources_still_blocks():
    architecture = {
        "components": [
            {"id": "source_a", "label": "12V battery", "type": "Power Source", "voltage": "12V", "pins": ["+", "-"]},
            {"id": "source_b", "label": "12V secondary battery", "type": "Power Source", "voltage": "12V", "pins": ["+", "-"]},
            {"id": "load", "label": "12V controller", "type": "Controller", "voltage": "12V", "pins": ["VIN", "GND"]},
        ],
        "connections": [
            {"id": "wrong_pos", "from": "source_a", "to": "load", "label": "12V_POS", "wire_kind": "power", "from_pin": "+", "to_pin": "VIN"},
            {"id": "wrong_ret", "from": "source_b", "to": "load", "label": "12V_RETURN", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
        ],
    }
    result = run_electronic_engine(architecture)
    assert "POWER.SOURCE_REFERENCE_MISMATCH" in _rule_ids(result["structural_blockers"])


def test_control_only_serial_wording_does_not_create_full_uart_requirement():
    architecture = {
        "components": [
            {"id": "host", "label": "Main controller", "type": "Controller", "interfaces": ["control output"], "pins": ["CTRL"]},
            {"id": "device", "label": "Configurable peripheral", "type": "Communication", "voltage": "5V", "interfaces": ["one-wire control"], "pins": ["CFG"]},
            {"id": "supply", "label": "5V power supply", "type": "Power Source", "voltage": "5V", "pins": ["5V", "GND"]},
        ],
        "connections": [
            {"id": "host_power", "from": "supply", "to": "host", "label": "5V", "wire_kind": "power", "from_pin": "5V", "to_pin": "5V"},
            {"id": "host_ground", "from": "supply", "to": "host", "label": "GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
            {"id": "device_power", "from": "supply", "to": "device", "label": "5V", "wire_kind": "power", "from_pin": "5V", "to_pin": "5V"},
            {"id": "device_ground", "from": "supply", "to": "device", "label": "GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
            {
                "id": "config_control",
                "from": "host",
                "to": "device",
                "label": "CONFIG_CONTROL",
                "kind": "control",
                "wire_kind": "data",
                "description": "Controller UART TX configures the peripheral over one control conductor.",
                "from_pin": "CTRL",
                "to_pin": "CFG",
            },
        ],
    }
    result = _production(architecture)
    assert "UART.MISSING_TX_RX" not in _rule_ids(result["structural_blockers"])


def test_explicit_simplex_uart_is_allowed_but_incomplete_full_duplex_uart_blocks():
    base_components = [
        {"id": "host", "label": "Host controller", "type": "Controller", "interfaces": ["UART TX", "UART RX"], "pins": ["TX", "RX"]},
        {"id": "device", "label": "Serial peripheral", "type": "Communication", "interfaces": ["UART"], "pins": ["TX", "RX"]},
        {"id": "supply", "label": "5V supply", "type": "Power Source", "voltage": "5V", "pins": ["5V", "GND"]},
    ]
    power_edges = [
        {"id": "host_pos", "from": "supply", "to": "host", "label": "5V", "wire_kind": "power", "from_pin": "5V", "to_pin": "5V"},
        {"id": "host_ret", "from": "supply", "to": "host", "label": "GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
        {"id": "device_pos", "from": "supply", "to": "device", "label": "5V", "wire_kind": "power", "from_pin": "5V", "to_pin": "5V"},
        {"id": "device_ret", "from": "supply", "to": "device", "label": "GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
    ]
    simplex = {
        "components": base_components,
        "connections": power_edges + [{
            "id": "simplex_uart",
            "from": "host",
            "to": "device",
            "protocol": "uart",
            "link_mode": "simplex_tx",
            "label": "UART TX only",
            "wire_kind": "data",
            "from_pin": "TX",
            "to_pin": "RX",
        }],
    }
    assert "UART.MISSING_TX_RX" not in _rule_ids(_production(simplex)["structural_blockers"])

    full_duplex = {
        "components": base_components,
        "connections": power_edges + [{
            "id": "incomplete_uart",
            "from": "host",
            "to": "device",
            "protocol": "uart",
            "label": "UART data",
            "wire_kind": "data",
            "from_pin": "TX",
            "to_pin": "RX",
        }],
    }
    assert "UART.MISSING_TX_RX" in _rule_ids(_production(full_duplex)["structural_blockers"])


def test_combined_power_return_harness_preserves_both_source_paths():
    architecture = {
        "components": [
            {"id": "battery", "label": "24V battery pack", "type": "Power Source", "voltage": "24V", "pins": ["+", "-"]},
            {"id": "distribution", "label": "Protected power distribution", "type": "Power Distribution", "pins": ["VIN+", "GND", "HARNESS"]},
            {"id": "controller", "label": "Controller with 5V regulator", "type": "Controller", "voltage": "24V input; 5V output", "pins": ["VIN/GND", "5V", "GND"]},
            {"id": "sensor", "label": "5V active sensor", "type": "Sensor", "voltage": "5V", "pins": ["5V", "GND", "OUT"]},
        ],
        "connections": [
            {"id": "source_pos", "from": "battery", "to": "distribution", "label": "24V_POS", "wire_kind": "power", "from_pin": "+", "to_pin": "VIN+"},
            {"id": "source_ret", "from": "battery", "to": "distribution", "label": "24V_RETURN", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
            {"id": "combined_harness", "from": "distribution", "to": "controller", "label": "24V/GND HARNESS", "wire_kind": "power", "from_pin": "24V/GND", "to_pin": "VIN/GND"},
            {"id": "sensor_pos", "from": "controller", "to": "sensor", "label": "5V_SENSOR", "wire_kind": "power", "from_pin": "5V", "to_pin": "5V"},
            {"id": "sensor_ret", "from": "controller", "to": "sensor", "label": "GND_SENSOR", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
        ],
    }
    result = _production(architecture)
    sensor_blockers = {
        item.get("rule_id") for item in result["structural_blockers"]
        if item.get("subject_id") == "sensor"
    }
    assert "POWER.MISSING_POSITIVE" not in sensor_blockers
    assert "POWER.MISSING_RETURN" not in sensor_blockers
    combined = [edge for edge in result["connections"] if str(edge.get("id") or "").startswith("combined_harness")]
    assert {tuple(edge.get("power_conductors") or []) for edge in combined} == {("positive",), ("return",)}


def test_internal_operating_battery_makes_standalone_device_self_powered():
    architecture = {
        "components": [
            {
                "id": "portable_display",
                "label": "Portable wireless display",
                "type": "Display",
                "voltage": "Internal rechargeable battery",
                "interfaces": ["wireless receiver", "USB charging port"],
            },
            {
                "id": "mount",
                "label": "Display mounting bracket",
                "type": "Mechanical Structure",
                "voltage": "Not powered",
            },
        ],
        "connections": [
            {"id": "mounting", "from": "mount", "to": "portable_display", "label": "BRACKET_MOUNT", "wire_kind": "mechanical"},
        ],
    }
    result = _production(architecture)
    blockers = [item for item in result["structural_blockers"] if item.get("subject_id") == "portable_display"]
    assert not blockers
    display = next(component for component in result["components"] if component["id"] == "portable_display")
    assert display.get("self_powered") is True


def test_backup_cell_does_not_hide_required_external_operating_power():
    architecture = {
        "components": [
            {"id": "source", "label": "5V power supply", "type": "Power Source", "voltage": "5V", "pins": ["5V", "GND"]},
            {
                "id": "alarm",
                "label": "Alarm module with backup cell",
                "type": "Actuator",
                "voltage": "5V operating input plus backup cell",
                "interfaces": ["5V input", "GND", "alarm control"],
                "pins": ["5V", "GND", "CTRL"],
            },
        ],
        "connections": [
            {"id": "alarm_pos", "from": "source", "to": "alarm", "label": "5V", "wire_kind": "power", "from_pin": "5V", "to_pin": "5V"},
        ],
    }
    result = _production(architecture)
    alarm = next(component for component in result["components"] if component["id"] == "alarm")
    assert alarm.get("self_powered") is False
    assert any(
        item.get("rule_id") == "POWER.MISSING_RETURN" and item.get("subject_id") == "alarm"
        for item in result["structural_blockers"]
    )


def test_battery_context_in_fuse_role_does_not_make_fuse_a_source():
    architecture = {
        "components": [
            {"id": "battery", "label": "12V battery pack", "type": "Power Source", "voltage": "12V", "pins": ["+", "-"]},
            {
                "id": "battery_fuse",
                "label": "Inline fuse",
                "type": "Power Distribution",
                "role": "Battery overcurrent protection",
                "voltage": "12V rail",
                "pins": ["IN+", "OUT+"],
            },
            {"id": "load", "label": "12V controller", "type": "Controller", "voltage": "12V", "pins": ["VIN", "GND"]},
        ],
        "connections": [
            {"id": "fuse_in", "from": "battery", "to": "battery_fuse", "label": "12V_POS", "wire_kind": "power", "from_pin": "+", "to_pin": "IN+"},
            {"id": "fuse_out", "from": "battery_fuse", "to": "load", "label": "12V_FUSED", "wire_kind": "power", "from_pin": "OUT+", "to_pin": "VIN"},
            {"id": "return", "from": "battery", "to": "load", "label": "12V_RETURN", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
        ],
    }
    result = _production(architecture)
    fuse = next(component for component in result["components"] if component["id"] == "battery_fuse")
    assert "provides_power" not in set(fuse.get("capabilities") or [])
    assert "energy_storage" not in set(fuse.get("capabilities") or [])


def test_one_way_uart_through_level_shifter_does_not_require_rx_return():
    architecture = {
        "components": [
            {
                "id": "host",
                "label": "Raspberry Pi controller",
                "type": "Computer",
                "interfaces": ["UART_TX_GPIO14", "3V3_OUT", "GND"],
                "pins": ["GPIO14 TXD", "3V3", "GND"],
            },
            {
                "id": "translator",
                "label": "3.3 V to 5 V UART level shifter",
                "type": "Communication",
                "interfaces": ["LV_3V3", "HV_5V", "GND", "LV1", "HV1"],
                "pins": ["LV", "HV", "GND", "LV1", "HV1"],
                "assumptions": ["Only one-way packet serial control is used."],
            },
            {
                "id": "driver",
                "label": "Packet serial motor driver",
                "type": "Driver",
                "interfaces": ["S1_SERIAL_IN"],
                "pins": ["S1"],
            },
        ],
        "connections": [
            {
                "id": "host_to_translator",
                "from": "host",
                "to": "translator",
                "protocol": "uart",
                "label": "UART_TX_3V3",
                "interface": "simplex UART command",
                "wire_kind": "data",
                "from_pin": "GPIO14 TXD",
                "to_pin": "LV1",
            },
            {
                "id": "translator_to_driver",
                "from": "translator",
                "to": "driver",
                "protocol": "uart",
                "label": "UART_TX_5V",
                "interface": "packet serial input",
                "wire_kind": "data",
                "from_pin": "HV1",
                "to_pin": "S1",
            },
        ],
    }
    result = _production(architecture)
    assert "UART.MISSING_TX_RX" not in _rule_ids(result["structural_blockers"])
    translator = next(component for component in result["components"] if component["id"] == "translator")
    by_name = {interface["name"]: interface for interface in translator["typed_interfaces"]}
    assert by_name["LV1"]["family"] == "data"
    assert by_name["HV1"]["family"] == "data"
    uart_edges = [edge for edge in result["connections"] if edge.get("protocol") == "uart"]
    assert any(edge.get("link_mode") in {"simplex", "simplex_tx"} for edge in uart_edges)
