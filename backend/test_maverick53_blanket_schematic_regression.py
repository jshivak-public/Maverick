from __future__ import annotations

from architecture.capabilities import infer_capabilities, normalize_category
from architecture.electronic_rules import validate_driver_paths
from architecture.service import normalize_architecture_response


def _normalize(components, connections):
    return normalize_architecture_response({
        "mode": "architecture",
        "architecture": {
            "title": "blanket schematic regression",
            "materials": [],
            "components": components,
            "connections": connections,
        },
    })["architecture"]


def test_discrete_capacitor_never_becomes_load_driver():
    capacitor = {
        "id": "input_capacitor",
        "label": "Input capacitor",
        "type": "Driver",
        "category": "Driver",
        "pins": ["+", "-"],
    }
    capacitor["capabilities"] = infer_capabilities(capacitor)
    assert normalize_category(capacitor) == "passive"
    assert "passive" in capacitor["capabilities"]
    assert "driver" not in capacitor["capabilities"]
    assert validate_driver_paths({"components": [capacitor], "connections": []}) == []


def test_protocol_and_mechanical_endpoints_override_stale_pin_hints():
    architecture = _normalize(
        [
            {"id": "fc", "label": "F405 flight controller", "type": "Controller", "pins": ["VBAT", "GND", "TX2"], "interfaces": ["UART TX", "Mechanical mount"]},
            {"id": "vtx", "label": "5.8 GHz analog VTX", "type": "Communication", "pins": ["9V", "GND", "SA", "MMCX"], "interfaces": ["SmartAudio UART input", "5.8 GHz RF", "Mechanical mount"]},
            {"id": "frame", "label": "Carbon frame", "type": "Mechanical Structure", "mechanical_only": True, "pins": ["mechanical mount"]},
        ],
        [
            {"id": "smartaudio", "from": "fc", "to": "vtx", "label": "SMARTAUDIO", "kind": "data", "wire_kind": "data", "from_pin": "TX2", "to_pin": "5.8 GHz RF"},
            {"id": "fc_mount", "from": "fc", "to": "frame", "label": "FC_MOUNT", "interface": "mechanical mount", "kind": "mechanical", "wire_kind": "mechanical", "from_pin": "VBAT", "to_pin": "mechanical mount"},
        ],
    )
    by_id = {edge["id"]: edge for edge in architecture["connections"]}
    smartaudio = by_id["smartaudio"]
    assert smartaudio["to_pin"] == "SmartAudio UART input"
    assert "SmartAudio" in smartaudio["to_interface"]
    assert smartaudio["compatibility_status"] == "compatible"

    mount = by_id["fc_mount"]
    assert mount["wire_kind"] == "mechanical"
    assert mount["from_pin"] == "mechanical mount"
    assert mount["to_pin"] == "mechanical mount"


def test_series_cell_count_corrects_stray_downstream_voltage():
    architecture = _normalize(
        [{"id": "battery", "label": "4S LiPo flight battery", "type": "Power Source", "voltage": "5 V", "pins": ["BAT+", "BAT-"]}],
        [],
    )
    battery = architecture["components"][0]
    assert "14.8 V nominal" in battery["voltage"]
    assert "16.8 V fully charged" in battery["voltage"]
