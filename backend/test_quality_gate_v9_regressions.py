"""Regressions from the second production quality-gate audit."""

import json
from pathlib import Path

from architecture import service
from architecture.capabilities import enrich_component_capabilities
from architecture.electronic_engine import run_electronic_engine
from architecture.electronic_model import infer_protocol
from architecture.quality_gate import evaluate_candidate_quality


def _rule_ids(result):
    return {
        str(item.get("rule_id") or item.get("id") or "")
        for item in result.get("issues") or []
        if isinstance(item, dict)
    }


def test_retryable_structural_issues_make_candidate_incomplete():
    report = evaluate_candidate_quality(
        {
            "architecture": {
                "title": "Candidate",
                "materials": [{"id": "controller"}],
                "components": [{"id": "controller", "label": "Controller", "type": "Controller"}],
                "connections": [],
                "workflow_steps": [],
            }
        },
        "build me a controller",
        issues=[{
            "id": "TEST.BLOCKER",
            "rule_id": "TEST.BLOCKER",
            "severity": "structural_blocker",
            "blocking": True,
            "message": "A real structural gap remains.",
        }],
    )
    assert report["retryable_validation_issues"]
    assert report["retry_recommended"] is True
    assert report["complete"] is False


def test_twai_tx_and_rx_are_inferred_as_can_protocol():
    assert infer_protocol("GPIO22 TWAI_TX", "TXD") == "can"
    assert infer_protocol("RXD", "GPIO21 TWAI_RX") == "can"


def test_can_validator_accepts_twai_roles_even_when_protocol_field_is_missing():
    result = run_electronic_engine({
        "components": [
            {
                "id": "esp32", "label": "ESP32 CAN logger", "type": "Controller",
                "interfaces": ["TWAI"], "pins": ["GPIO22 TWAI_TX", "GPIO21 TWAI_RX"],
            },
            {
                "id": "can_phy", "label": "SN65HVD230 CAN transceiver", "type": "Communication CAN Transceiver",
                "interfaces": ["TXD", "RXD", "CANH", "CANL"],
                "pins": ["TXD", "RXD", "CANH", "CANL"],
            },
            {"id": "obd", "label": "OBD-II CAN connector", "type": "Connector", "pins": ["CANH", "CANL"]},
        ],
        "connections": [
            {"id": "tx", "from": "esp32", "to": "can_phy", "label": "TWAI_TX", "from_pin": "GPIO22 TWAI_TX", "to_pin": "TXD", "wire_kind": "data", "protocol": "", "signal_roles": ["TXCAN"]},
            {"id": "rx", "from": "can_phy", "to": "esp32", "label": "TWAI_RX", "from_pin": "RXD", "to_pin": "GPIO21 TWAI_RX", "wire_kind": "data", "protocol": "", "signal_roles": ["RXCAN"]},
            {"id": "h", "from": "obd", "to": "can_phy", "label": "CANH", "from_pin": "CANH", "to_pin": "CANH", "wire_kind": "data"},
            {"id": "l", "from": "obd", "to": "can_phy", "label": "CANL", "from_pin": "CANL", "to_pin": "CANL", "wire_kind": "data"},
        ],
    })
    assert "CAN.MISSING_TX" not in _rule_ids(result)
    assert "CAN.MISSING_RX" not in _rule_ids(result)


def test_official_spi_or_sdio_product_name_is_one_part_not_an_alternative():
    material = {
        "id": "sd_breakout",
        "name": "microSD breakout",
        "exact_part": "Adafruit MicroSD SPI or SDIO Card Breakout Board PID 4682",
        "required": True,
    }
    assert service.material_alternative_options(material) == []


def test_bare_microsd_card_is_passive_storage_media():
    component = enrich_component_capabilities({
        "id": "log_card",
        "label": "32 GB microSD Log Card",
        "type": "Storage",
        "part_id": "microsd_card",
        "interfaces": ["microSD contacts"],
    })
    assert "storage" in component["capabilities"]
    assert "passive" in component["capabilities"]
    assert "consumes_power" not in component["capabilities"]
    assert component["power_requirements"]["requires_positive_supply"] is False
    assert component["power_requirements"]["requires_return"] is False


def test_tvs_with_solder_note_remains_live_during_preprocessing():
    raw = {
        "mode": "architecture", "message": "test", "questions": [],
        "architecture": {
            "materials": [{
                "id": "input_tvs", "name": "24 V bidirectional TVS diode", "category": "Passive",
                "quantity": 1, "required": True, "exact_part": "Littelfuse SMBJ24CA",
                "why": "Required transient protection", "notes": "Solder across VBAT_FUSED and GND with short leads.",
            }],
            "components": [
                {"id": "source", "label": "12 V source", "type": "Power Source", "interfaces": ["positive", "ground"], "pins": ["+", "-"]},
                {"id": "input_tvs_diode", "label": "24 V Bidirectional TVS", "type": "Passive", "part_id": "input_tvs", "interfaces": ["transient suppression"], "pins": ["A", "B"]},
                {"id": "load", "label": "5 V buck", "type": "Regulator", "interfaces": ["VIN", "GND"], "pins": ["VIN", "GND"]},
            ],
            "connections": [
                {"id": "p", "from": "source", "to": "input_tvs_diode", "label": "VBAT_FUSED", "wire_kind": "power", "from_pin": "+", "to_pin": "A"},
                {"id": "g", "from": "source", "to": "input_tvs_diode", "label": "GND", "wire_kind": "power", "from_pin": "-", "to_pin": "B"},
                {"id": "pl", "from": "source", "to": "load", "label": "VBAT_FUSED", "wire_kind": "power", "from_pin": "+", "to_pin": "VIN"},
                {"id": "gl", "from": "source", "to": "load", "label": "GND", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
            ],
            "workflow_steps": [],
        },
    }
    normalized = service.normalize_architecture_response(raw)
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    assert any(item.get("id") == "input_tvs_diode" for item in prepared["components"])
    issues = service.collect_architecture_issues(normalized, [])
    assert not any("GRAPH.REQUIRED_PROTECTIVE_PART_MISSING" in str(item) for item in issues)


def test_collapsed_charger_ground_bypass_preserves_return_semantics():
    raw = {
        "mode": "architecture", "message": "test", "questions": [],
        "architecture": {
            "materials": [],
            "components": [
                {"id": "battery", "label": "Li-ion battery", "type": "Power Source", "pins": ["+", "-"]},
                {"id": "charger", "label": "USB-C Li-ion charger", "type": "Support", "pins": ["B+", "B-", "OUT+", "OUT-"]},
                {"id": "boost", "label": "5 V boost regulator", "type": "Regulator", "pins": ["VIN", "GND", "VOUT"]},
            ],
            "connections": [
                {"id": "bp", "from": "battery", "to": "charger", "label": "BAT+", "wire_kind": "power", "from_pin": "+", "to_pin": "B+"},
                {"id": "bn", "from": "battery", "to": "charger", "label": "BAT-", "wire_kind": "power", "from_pin": "-", "to_pin": "B-"},
                {"id": "op", "from": "charger", "to": "boost", "label": "OUT+", "wire_kind": "power", "from_pin": "OUT+", "to_pin": "VIN"},
                {"id": "on", "from": "charger", "to": "boost", "label": "GND", "wire_kind": "power", "from_pin": "OUT-", "to_pin": "GND"},
            ],
            "workflow_steps": [],
        },
    }
    normalized = service.normalize_architecture_response(raw)
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return_edges = [edge for edge in prepared["connections"] if edge.get("classification") == "ground" or "GROUND" in (edge.get("signal_roles") or [])]
    assert any({edge.get("from"), edge.get("to")} == {"battery", "boost"} for edge in return_edges)


def test_microsd_card_socket_insertion_is_not_interface_incompatible():
    raw = {
        "mode": "architecture", "message": "test", "questions": [],
        "architecture": {
            "materials": [],
            "components": [
                {"id": "socket", "label": "microSD SPI breakout", "type": "Storage", "interfaces": ["microSD socket"], "pins": ["microSD socket"]},
                {"id": "card", "label": "microSD Log Card", "type": "Storage", "interfaces": ["microSD contacts"], "pins": ["Card body"]},
            ],
            "connections": [{"id": "insert", "from": "socket", "to": "card", "label": "microSD insertion", "wire_kind": "mechanical", "from_pin": "microSD socket", "to_pin": "Card body", "compatibility_status": "compatible"}],
            "workflow_steps": [],
        },
    }
    normalized = service.normalize_architecture_response(raw)
    issues = service.validate_interface_model(normalized["architecture"])
    assert not any("Interface compatibility incompatible" in str(item) for item in issues)


def test_passive_standoff_and_reverse_voltage_are_ratings_not_operating_rails():
    raw = {
        "mode": "architecture", "message": "test", "questions": [],
        "architecture": {
            "materials": [],
            "components": [
                {"id": "source", "label": "12 V source", "type": "Power Source", "voltage": "12 V", "pins": ["+", "-"]},
                {"id": "tvs", "label": "24 V TVS", "type": "Passive", "voltage": "24 V standoff", "pins": ["A", "B"]},
                {"id": "diode", "label": "Reverse polarity diode", "type": "Passive", "voltage": "1000 V repetitive peak reverse voltage", "pins": ["A", "K"]},
                {"id": "load", "label": "Buck regulator", "type": "Regulator", "voltage": "9-72 V input, 5 V output", "pins": ["VIN", "GND", "VOUT"]},
            ],
            "connections": [
                {"id": "s_t", "from": "source", "to": "tvs", "label": "12V", "wire_kind": "power", "from_pin": "+", "to_pin": "A"},
                {"id": "t_d", "from": "tvs", "to": "diode", "label": "12V", "wire_kind": "power", "from_pin": "A", "to_pin": "A"},
                {"id": "d_l", "from": "diode", "to": "load", "label": "12V", "wire_kind": "power", "from_pin": "K", "to_pin": "VIN"},
                {"id": "g", "from": "source", "to": "load", "label": "GND", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
            ],
            "workflow_steps": [],
        },
    }
    normalized = service.normalize_architecture_response(raw)
    gated = service.apply_design_gate(normalized, service.collect_architecture_issues(normalized, []), messages=[])
    messages = [
        item.get("message", "") if isinstance(item, dict) else str(item)
        for item in (gated["architecture"].get("verification_items") or [])
    ]
    assert not any("voltage domains" in message for message in messages)


def test_wide_input_converter_range_and_named_output_are_terminal_specific():
    raw = {
        "mode": "architecture", "message": "test", "questions": [],
        "architecture": {
            "materials": [],
            "components": [
                {"id": "source", "label": "12 V source", "type": "Power Source", "voltage": "12 V", "pins": ["+", "-"]},
                {"id": "buck", "label": "5 V buck", "type": "Regulator", "voltage": "9-72 V input, 5 V output", "interfaces": ["VIN", "VOUT", "GND"], "pins": ["VIN", "VOUT", "GND"]},
                {"id": "load", "label": "5 V controller", "type": "Controller", "voltage": "5 V input; 3.3 V GPIO", "interfaces": ["5V", "GND"], "pins": ["5V", "GND"]},
            ],
            "connections": [
                {"id": "in", "from": "source", "to": "buck", "label": "12V", "wire_kind": "power", "from_pin": "+", "to_pin": "VIN"},
                {"id": "out", "from": "buck", "to": "load", "label": "5V", "wire_kind": "power", "from_pin": "VOUT", "to_pin": "5V"},
                {"id": "g1", "from": "source", "to": "buck", "label": "GND", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
                {"id": "g2", "from": "buck", "to": "load", "label": "GND", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND"},
            ],
            "workflow_steps": [],
        },
    }
    normalized = service.normalize_architecture_response(raw)
    gated = service.apply_design_gate(normalized, service.collect_architecture_issues(normalized, []), messages=[])
    issues = (gated["architecture"].get("structural_blockers") or []) + (gated["architecture"].get("verification_items") or [])
    assert not any("voltage domains" in str(item) for item in issues)


def test_onboard_usb_c_charger_with_bat_and_load_pads_is_not_collapsed_as_tool():
    raw = {
        "mode": "architecture", "message": "test", "questions": [],
        "architecture": {
            "materials": [],
            "components": [
                {"id": "usb_c_charger", "label": "USB-C Li-ion Charger", "type": "Power Distribution", "role": "Charges cell and provides load rail", "interfaces": ["USB-C input", "BAT JST", "LOAD output"], "pins": ["USB VBUS", "USB GND", "BAT+", "BAT-", "LOAD+", "LOAD-"]},
                {"id": "battery", "label": "Li-ion battery", "type": "Power Source", "pins": ["+", "-"]},
                {"id": "boost", "label": "5 V boost", "type": "Regulator", "pins": ["VIN", "GND", "VOUT"]},
            ],
            "connections": [
                {"id": "bp", "from": "battery", "to": "usb_c_charger", "label": "BAT+", "wire_kind": "power", "from_pin": "+", "to_pin": "BAT+"},
                {"id": "bn", "from": "battery", "to": "usb_c_charger", "label": "BAT-", "wire_kind": "power", "from_pin": "-", "to_pin": "BAT-"},
                {"id": "lp", "from": "usb_c_charger", "to": "boost", "label": "LOAD+", "wire_kind": "power", "from_pin": "LOAD+", "to_pin": "VIN"},
                {"id": "ln", "from": "usb_c_charger", "to": "boost", "label": "LOAD-", "wire_kind": "power", "from_pin": "LOAD-", "to_pin": "GND"},
            ],
            "workflow_steps": [],
        },
    }
    normalized = service.normalize_architecture_response(raw)
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    assert any(item.get("id") == "usb_c_charger" for item in prepared["components"])
    assert not any(str(item.get("id", "")).startswith("bypass_usb_c_charger") for item in prepared["connections"])


def test_usb_vbus_endpoint_does_not_resolve_to_battery_terminal():
    parsed = {
        "mode": "architecture",
        "message": "USB-C charging path.",
        "questions": [],
        "architecture": {
            "title": "USB-C charger",
            "summary": "USB VBUS enters a multi-domain battery charger.",
            "difficulty": "Beginner",
            "estimated_build_time": "1 hour",
            "assumptions": [],
            "materials": [
                {
                    "id": "cable_part", "name": "USB-C cable", "category": "Connector",
                    "quantity": 1, "required": True, "exact_part": "USB-C cable",
                    "why": "Carries charging power.", "notes": "5 V VBUS and GND.",
                },
                {
                    "id": "charger_part", "name": "USB-C Li-ion charger", "category": "Power",
                    "quantity": 1, "required": True, "exact_part": "BQ24074 charger",
                    "why": "Charges one cell and exposes a load rail.",
                    "notes": "USB input, BAT, and LOAD terminals.",
                },
            ],
            "components": [
                {
                    "id": "cable", "label": "USB-C Cable", "type": "Connector", "layer": "power",
                    "role": "Charging cable", "part_id": "cable_part", "voltage": "5 V",
                    "interfaces": ["USB-C end"], "pins": ["B VBUS", "B GND"], "quantity": 1,
                    "description": "Charging cable.",
                },
                {
                    "id": "charger", "label": "USB-C Charger", "type": "Power Distribution", "layer": "power",
                    "role": "Charges cell and provides load rail", "part_id": "charger_part",
                    "voltage": "5 V input; 3.0-4.2 V battery/load",
                    "interfaces": ["USB-C input", "BAT JST", "LOAD output"],
                    "pins": ["USB VBUS", "USB GND", "BAT+", "BAT-", "LOAD+", "LOAD-"],
                    "quantity": 1, "description": "Multi-domain charger.",
                },
            ],
            "connections": [
                {
                    "id": "usb_vbus", "from": "cable", "to": "charger", "label": "USB_5V_VBUS",
                    "interface": "USB-C VBUS", "wire_kind": "power", "from_pin": "B VBUS",
                    "to_pin": "USB VBUS", "wire": "USB VBUS", "description": "5 V charging input.",
                    "kind": "resource", "direction": "output", "compatibility_status": "compatible",
                    "reason": "USB charging input.", "assumptions": [], "confidence": 0.95,
                }
            ],
            "workflow_steps": [], "validation_requirements": [], "safety_notes": [], "next_steps": [],
        },
    }
    result = service.normalize_architecture_response(parsed)
    edge = next(item for item in result["architecture"]["connections"] if item["id"] == "usb_vbus")
    target = edge.get("to_interface") or edge.get("target_interface_id") or ""
    assert "vbus" in str(target).lower()
    assert "bat jst" not in str(target).lower()
    issues = service.collect_architecture_issues(result, [{"role": "user", "content": "build a USB-C charger"}])
    assert not any("voltage domains" in str(issue).lower() for issue in issues)


def test_motor_context_does_not_make_unrelated_components_inductive():
    unrelated = [
        {"id": "battery", "label": "4-cell AA NiMH pack", "type": "Power Source", "role": "motor rail source"},
        {"id": "switch", "label": "Power switch", "type": "Other", "role": "switches motor rail"},
        {"id": "cap", "label": "470 uF motor rail capacitor", "type": "Passive", "role": "motor filtering"},
        {"id": "controller", "label": "Arduino Nano Every", "type": "Controller", "role": "motor control outputs"},
    ]
    for component in unrelated:
        assert "inductive_load" not in enrich_component_capabilities(component).get("capabilities", [])
    motor = enrich_component_capabilities({
        "id": "left_motor", "label": "6 V brushed DC motor", "type": "Actuator", "role": "propulsion",
    })
    assert "inductive_load" in motor.get("capabilities", [])
