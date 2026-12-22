from __future__ import annotations

from architecture.electronic_engine import run_electronic_engine


def _interface(component, interface_id):
    return next(
        item
        for item in component.get("typed_interfaces") or []
        if item.get("id") == interface_id
    )


def _component(architecture, component_id):
    return next(
        item
        for item in architecture.get("components") or []
        if item.get("id") == component_id
    )


def _connection(architecture, connection_id):
    return next(
        item
        for item in architecture.get("connections") or []
        if item.get("id") == connection_id
    )


def test_raw_vbat_metadata_is_committed_before_downstream_artifacts():
    architecture = {
        "title": "4S F405 quad",
        "components": [
            {
                "id": "esc",
                "label": "4-in-1 ESC",
                "type": "Driver",
                "voltage": "3-6S VBAT",
                "pins": ["VBAT", "GND"],
                "typed_interfaces": [
                    {
                        "id": "esc_vbat_source",
                        "name": "Raw VBAT output",
                        "pin": "VBAT",
                        "interface_kind": "power_source",
                        "direction": "output",
                        "current_role": "source",
                        "signal_roles": ["POSITIVE"],
                        "voltage_domain": {"min_v": 9, "max_v": 25.2},
                        "required": True,
                    },
                    {
                        "id": "esc_ground",
                        "name": "Ground",
                        "pin": "GND",
                        "interface_kind": "ground",
                        "direction": "output",
                        "current_role": "return",
                        "signal_roles": ["GROUND"],
                        "voltage_domain": 0,
                        "required": True,
                    },
                ],
            },
            {
                "id": "flight_controller",
                "label": "STM32F405 flight controller",
                "type": "Controller",
                "voltage": "VBAT input; 5V and 9V BEC outputs",
                "pins": ["BAT+", "GND", "5V", "9V", "GND_5V"],
                "typed_interfaces": [
                    {
                        "id": "flight_controller_resource_vbat",
                        "name": "BAT+ raw VBAT input",
                        "pin": "BAT+",
                        "interface_kind": "power_input",
                        "direction": "input",
                        "current_role": "sink",
                        "signal_roles": ["POSITIVE"],
                        "voltage_domain": 5,
                        "required": True,
                    },
                    {
                        "id": "flight_controller_resource_esc_harness_2",
                        "name": "ESC harness VBAT input",
                        "pin": "BAT+",
                        "interface_kind": "power_input",
                        "direction": "input",
                        "current_role": "sink",
                        "signal_roles": ["POSITIVE"],
                        "voltage_domain": 5,
                        "required": True,
                    },
                    {
                        "id": "flight_controller_gnd_5v",
                        "name": "GND_5V",
                        "pin": "GND_5V",
                        "interface_kind": "ground",
                        "direction": "output",
                        "current_role": "return",
                        "signal_roles": ["GROUND", "POSITIVE"],
                        "signal_role": "POSITIVE",
                        "voltage_domain": 0,
                        "required": True,
                    },
                    {
                        "id": "flight_controller_5v_output",
                        "name": "5V BEC output",
                        "pin": "5V",
                        "interface_kind": "power_source",
                        "direction": "output",
                        "current_role": "source",
                        "signal_roles": ["POSITIVE"],
                        "voltage_domain": 5,
                        "required": False,
                    },
                    {
                        "id": "flight_controller_9v_output",
                        "name": "9V BEC output",
                        "pin": "9V",
                        "interface_kind": "power_source",
                        "direction": "output",
                        "current_role": "source",
                        "signal_roles": ["POSITIVE"],
                        "voltage_domain": 9,
                        "required": False,
                    },
                ],
            },
        ],
        "connections": [
            {
                "id": "c07",
                "from": "esc",
                "to": "flight_controller",
                "from_interface_id": "esc_vbat_source",
                "to_interface_id": "flight_controller_resource_vbat",
                "from_pin": "VBAT",
                "to_pin": "BAT+",
                "label": "VBAT_FC",
                "description": "ESC passes raw 3-6S VBAT to FC BAT+.",
                "kind": "resource",
                "classification": "positive_power",
                "wire_kind": "power",
            }
        ],
    }

    first = run_electronic_engine(architecture)
    second = run_electronic_engine(first["architecture"])

    for result in (first, second):
        fc = _component(result["architecture"], "flight_controller")
        for interface_id in (
            "flight_controller_resource_vbat",
            "flight_controller_resource_esc_harness_2",
        ):
            domain = _interface(fc, interface_id)["voltage_domain"]
            assert domain["min_v"] == 9
            assert domain["max_v"] == 25.2
        ground = _interface(fc, "flight_controller_gnd_5v")
        assert ground["signal_role"] == "GROUND"
        assert ground["signal_roles"] == ["GROUND"]
        assert _interface(fc, "flight_controller_5v_output")["voltage_domain"] == 5
        assert _interface(fc, "flight_controller_9v_output")["voltage_domain"] == 9


def test_over_air_rf_relationships_never_enter_conductive_nets():
    architecture = {
        "title": "Analog FPV RF graph",
        "components": [
            {
                "id": "pilot_radio",
                "label": "External pilot ELRS radio",
                "type": "Communication",
                "pins": ["2.4GHz antenna"],
            },
            {
                "id": "elrs_receiver",
                "label": "ExpressLRS receiver",
                "type": "Communication",
                "pins": ["antenna"],
            },
            {
                "id": "analog_vtx",
                "label": "5.8GHz analog VTX",
                "type": "Communication",
                "pins": ["MMCX"],
            },
            {
                "id": "vtx_antenna",
                "label": "5.8GHz RHCP antenna",
                "type": "Communication",
                "pins": ["MMCX male"],
            },
            {
                "id": "pilot_goggles",
                "label": "External analog FPV goggles",
                "type": "Display",
                "pins": ["5.8GHz antenna"],
            },
        ],
        "connections": [
            {
                "id": "c19",
                "from": "pilot_radio",
                "to": "elrs_receiver",
                "from_pin": "2.4GHz antenna",
                "to_pin": "antenna",
                "label": "ELRS_2G4_CONTROL",
                "interface": "2.4GHz RF",
                "wire": "2.4GHz RF",
                "description": "Wireless pilot control link.",
                "kind": "data",
                "wire_kind": "data",
            },
            {
                "id": "c27",
                "from": "analog_vtx",
                "to": "vtx_antenna",
                "from_pin": "MMCX",
                "to_pin": "MMCX male",
                "label": "VTX antenna RF link",
                "interface": "MMCX RF",
                "wire": "MMCX 5G8_RF",
                "description": "50-ohm physical RF connection to antenna.",
                "kind": "data",
                "wire_kind": "data",
            },
            {
                "id": "c28",
                "from": "analog_vtx",
                "to": "pilot_goggles",
                "from_pin": "MMCX",
                "to_pin": "5.8GHz antenna",
                "label": "ANALOG_5G8_VIDEO",
                "interface": "5.8GHz RF",
                "wire": "5.8GHz RF",
                "description": "Wireless analog video link.",
                "kind": "data",
                "wire_kind": "data",
            },
        ],
    }

    result = run_electronic_engine(architecture)
    repaired = result["architecture"]

    c19 = _connection(repaired, "c19")
    c27 = _connection(repaired, "c27")
    c28 = _connection(repaired, "c28")

    assert c19["conductive"] is False
    assert c19["wirelessLink"] is True
    assert c19["nonConductiveRelationship"] is True
    assert c27.get("conductive") is not False
    assert not c27.get("wirelessLink")
    assert c28["from"] == "vtx_antenna"
    assert c28["conductive"] is False
    assert c28["wirelessLink"] is True
    assert c28["from_pin"] == "5.8GHz AIR"

    antenna = _component(repaired, "vtx_antenna")
    radiated = [
        interface
        for interface in antenna.get("typed_interfaces") or []
        if interface.get("conductive") is False
    ]
    assert len(radiated) == 1
    assert radiated[0]["signal_role"] == "air_link"

    conductive_connection_ids = {
        connection_id
        for net in repaired.get("nets") or []
        for connection_id in net.get("connection_ids") or net.get("member_connection_ids") or []
    }
    assert "c27" in conductive_connection_ids
    assert "c19" not in conductive_connection_ids
    assert "c28" not in conductive_connection_ids
