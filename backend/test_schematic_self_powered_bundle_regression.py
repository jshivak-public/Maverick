from __future__ import annotations

import schematic_generation
from architecture import service


def fpv_architecture():
    return {
        "title": "4S FPV quad",
        "components": [
            {
                "id": "flight_battery",
                "label": "4S flight battery",
                "type": "Power Source",
                "layer": "power",
                "pins": ["XT60+", "XT60-"],
            },
            {
                "id": "esc",
                "label": "50A 4-in-1 ESC",
                "type": "Driver",
                "layer": "actuator",
                "pins": ["BAT+", "GND", "S1-S4", "M1 A/B/C", "M2 A/B/C", "M3 A/B/C", "M4 A/B/C"],
            },
            {
                "id": "flight_controller",
                "label": "F7 flight controller",
                "type": "Controller",
                "layer": "compute",
                "pins": ["BAT", "GND", "M1-M4"],
            },
            *[
                {
                    "id": f"motor_{index}",
                    "label": f"Motor {index}",
                    "type": "Actuator",
                    "layer": "actuator",
                    "pins": ["A/B/C"],
                }
                for index in range(1, 5)
            ],
            {
                "id": "radio_transmitter",
                "label": "ELRS radio transmitter",
                "type": "Communication",
                "layer": "communication",
                "voltage": "Internal battery",
                "pins": ["2.4GHz antenna"],
                "description": "Handheld external controller; self-powered.",
            },
            {
                "id": "receiver",
                "label": "ELRS receiver",
                "type": "Communication",
                "layer": "communication",
                "pins": ["ANT1", "ANT2"],
            },
            {
                "id": "remote_id_beacon",
                "label": "Remote ID beacon",
                "type": "Communication",
                "layer": "communication",
                "voltage": "Internal rechargeable battery",
                "pins": ["internal battery", "RF aperture"],
                "role": "Self-powered US Remote ID broadcast node",
                "description": "Externally mounted and self-powered Remote ID device.",
            },
            {
                "id": "airframe",
                "label": "5-inch carbon airframe",
                "type": "Mechanical Structure",
                "layer": "mechanical",
                "voltage": "Not electrically powered",
                "pins": ["stack", "FL arm", "FR arm", "RR arm", "RL arm"],
            },
        ],
        "connections": [
            {"id": "battery_pos", "from": "flight_battery", "to": "esc", "from_pin": "XT60+", "to_pin": "BAT+", "kind": "resource"},
            {"id": "battery_gnd", "from": "flight_battery", "to": "esc", "from_pin": "XT60-", "to_pin": "GND", "kind": "resource"},
            {"id": "fc_commands", "from": "flight_controller", "to": "esc", "from_pin": "M1-M4", "to_pin": "S1-S4", "kind": "control"},
            *[
                {"id": f"motor_{index}_phases", "from": "esc", "to": f"motor_{index}", "from_pin": f"M{index} A/B/C", "to_pin": "A/B/C", "kind": "resource"}
                for index in range(1, 5)
            ],
            {"id": "radio_rf", "from": "radio_transmitter", "to": "receiver", "from_pin": "2.4GHz antenna", "to_pin": "ANT1", "kind": "data"},
            {"id": "frame_mount", "from": "airframe", "to": "flight_controller", "from_pin": "stack", "to_pin": "mounting holes", "kind": "mechanical", "wire_kind": "mechanical"},
        ],
    }


def complete_plan():
    parts = [
        {"id": "flight_battery", "source_component_ids": ["flight_battery"]},
        {"id": "esc", "source_component_ids": ["esc"]},
        {"id": "flight_controller", "source_component_ids": ["flight_controller"]},
        *[{"id": f"motor_{index}", "source_component_ids": [f"motor_{index}"]} for index in range(1, 5)],
        {"id": "radio_transmitter", "source_component_ids": ["radio_transmitter"]},
        {"id": "receiver", "source_component_ids": ["receiver"]},
    ]
    nets = [
        {"id": "battery_pos", "net_class": "BATTERY", "endpoints": [{"part_id": "flight_battery", "pin": "XT60+"}, {"part_id": "esc", "pin": "BAT+"}]},
        {"id": "battery_gnd", "net_class": "GND", "endpoints": [{"part_id": "flight_battery", "pin": "XT60-"}, {"part_id": "esc", "pin": "GND"}, {"part_id": "flight_controller", "pin": "GND"}]},
        {"id": "radio_rf", "net_class": "RF", "endpoints": [{"part_id": "radio_transmitter", "pin": "2.4GHz antenna"}, {"part_id": "receiver", "pin": "ANT1"}]},
    ]
    for index in range(1, 5):
        nets.append({
            "id": f"motor_command_{index}",
            "net_class": "CONTROL",
            "source_connection_ids": ["fc_commands"],
            "endpoints": [{"part_id": "flight_controller", "pin": f"M{index}"}, {"part_id": "esc", "pin": f"S{index}"}],
        })
        for phase in "ABC":
            nets.append({
                "id": f"motor_{index}_{phase}",
                "net_class": "MOTOR_OUTPUT",
                "source_connection_ids": [f"motor_{index}_phases"],
                "endpoints": [{"part_id": "esc", "pin": f"M{index} {phase}"}, {"part_id": f"motor_{index}", "pin": phase}],
            })
    return {
        "generation_status": "complete",
        "parts": parts,
        "nets": nets,
        "architecture_change_proposals": [],
    }


def test_airframe_and_isolated_self_powered_remote_id_are_not_forced_into_electrical_plan():
    components, _ = schematic_generation._architecture_components(fpv_architecture())
    ids = {component["id"] for component in components}
    assert "airframe" not in ids
    assert "remote_id_beacon" not in ids
    assert "radio_transmitter" in ids


def test_explicit_motor_pin_bundles_expand_without_inventing_values():
    architecture = fpv_architecture()
    plan = schematic_generation.normalize_schematic_plan(complete_plan(), architecture)
    assert plan["diagnostics"]["dropped_endpoints"] == []
    assert plan["diagnostics"]["dropped_nets"] == []
    assert plan["diagnostics"]["unconnected_parts"] == []
    assert plan["diagnostics"]["incomplete_core_parts"] == []
    assert schematic_generation._semantic_plan_issues(plan) == []
    assert len([net for net in plan["nets"] if net["net_class"] == "MOTOR_OUTPUT"]) == 12
    assert len([net for net in plan["nets"] if net["net_class"] == "CONTROL"]) == 4


def test_self_powered_external_devices_do_not_trigger_legacy_isolation_errors():
    architecture = fpv_architecture()
    assert service.component_is_nonpower_external(next(item for item in architecture["components"] if item["id"] == "remote_id_beacon"))
    assert service.component_is_nonpower_external(next(item for item in architecture["components"] if item["id"] == "radio_transmitter"))
    issues = service.validate_architecture(architecture)
    assert not any("Remote ID beacon" in issue and "isolated" in issue for issue in issues)


def wired_external_radio_architecture():
    return {
        "title": "Handheld radio power reference",
        "components": [
            {
                "id": "radio_cells_unit",
                "label": "Boxer 2-cell battery pack",
                "type": "Power Source",
                "layer": "power",
                "pins": ["PACK_POS", "PACK_NEG"],
            },
            {
                "id": "radio_transmitter_unit",
                "label": "Boxer ELRS radio",
                "type": "External Interface",
                "layer": "communication",
                "voltage": "2S Li-ion input",
                "pins": ["BAT_POS", "BAT_NEG", "ELRS_RF"],
                "description": "Handheld transmitter operated by the pilot.",
            },
            {
                "id": "wifi_phone",
                "label": "Operator phone",
                "type": "External Interface",
                "layer": "communication",
                "pins": ["WIFI"],
            },
            {
                "id": "aircraft_receiver",
                "label": "ELRS receiver RF endpoint",
                "type": "External Interface",
                "layer": "communication",
                "pins": ["ANTENNA"],
            },
        ],
        "connections": [
            {
                "id": "radio_power_positive",
                "from": "radio_cells_unit",
                "to": "radio_transmitter_unit",
                "from_pin": "PACK_POS",
                "to_pin": "BAT_POS",
                "kind": "resource",
                "wire_kind": "power",
            },
            {
                "id": "radio_power_ground",
                "from": "radio_cells_unit",
                "to": "radio_transmitter_unit",
                "from_pin": "PACK_NEG",
                "to_pin": "BAT_NEG",
                "kind": "resource",
                "wire_kind": "power",
            },
            {
                "id": "radio_control_rf",
                "from": "radio_transmitter_unit",
                "to": "aircraft_receiver",
                "from_pin": "ELRS_RF",
                "to_pin": "ANTENNA",
                "kind": "data",
                "wire_kind": "data",
                "wire": "over-air 2.4GHz RF",
                "interface": "2.4GHz ELRS RF link",
            },
            {
                "id": "phone_wifi",
                "from": "wifi_phone",
                "to": "aircraft_receiver",
                "from_pin": "WIFI",
                "to_pin": "ANTENNA",
                "kind": "data",
                "wire": "wireless Wi-Fi link",
            },
        ],
    }


def test_wired_external_radio_is_kept_while_wireless_only_external_devices_are_excluded():
    components, _ = schematic_generation._architecture_components(wired_external_radio_architecture())
    ids = {component["id"] for component in components}
    assert "radio_cells_unit" in ids
    assert "radio_transmitter_unit" in ids
    assert "wifi_phone" not in ids
    assert "aircraft_receiver" not in ids


def test_generic_polarity_aliases_reuse_unique_canonical_radio_terminals():
    raw = {
        "generation_status": "complete",
        "parts": [
            {"id": "radio_cells_unit", "source_component_ids": ["radio_cells_unit"]},
            {"id": "radio_transmitter_unit", "source_component_ids": ["radio_transmitter_unit"]},
        ],
        "nets": [
            {
                "id": "radio_positive",
                "net_class": "BATTERY",
                "endpoints": [
                    {"part_id": "radio_cells_unit", "pin": "PACK_POS"},
                    {"part_id": "radio_cells_unit", "pin": "POSITIVE"},
                    {"part_id": "radio_transmitter_unit", "pin": "POSITIVE"},
                ],
            },
            {
                "id": "radio_return",
                "net_class": "GND",
                "endpoints": [
                    {"part_id": "radio_cells_unit", "pin": "PACK_NEG"},
                    {"part_id": "radio_cells_unit", "pin": "GND"},
                    {"part_id": "radio_transmitter_unit", "pin": "BAT_NEG"},
                    {"part_id": "radio_transmitter_unit", "pin": "GND"},
                ],
            },
        ],
        "architecture_change_proposals": [],
    }
    plan = schematic_generation.normalize_schematic_plan(raw, wired_external_radio_architecture())
    assert plan["diagnostics"]["dropped_endpoints"] == []
    assert plan["diagnostics"]["dropped_nets"] == []
    positive = next(net for net in plan["nets"] if net["id"] == "radio_positive")
    return_net = next(net for net in plan["nets"] if net["id"] == "radio_return")
    assert {(endpoint["part_id"], endpoint["pin"]) for endpoint in positive["endpoints"]} == {
        ("radio_cells_unit", "PACK_POS"),
        ("radio_transmitter_unit", "BAT_POS"),
    }
    assert {(endpoint["part_id"], endpoint["pin"]) for endpoint in return_net["endpoints"]} == {
        ("radio_cells_unit", "PACK_NEG"),
        ("radio_transmitter_unit", "BAT_NEG"),
    }
    assert schematic_generation._semantic_plan_issues(plan) == []


def test_same_part_alias_net_is_dropped_instead_of_faking_connectedness():
    architecture = wired_external_radio_architecture()
    architecture["components"] = [
        component for component in architecture["components"]
        if component["id"] == "radio_cells_unit"
    ]
    architecture["connections"] = []
    raw = {
        "generation_status": "complete",
        "parts": [{"id": "radio_cells_unit", "source_component_ids": ["radio_cells_unit"]}],
        "nets": [{
            "id": "fake_positive",
            "net_class": "BATTERY",
            "endpoints": [
                {"part_id": "radio_cells_unit", "pin": "PACK_POS"},
                {"part_id": "radio_cells_unit", "pin": "POSITIVE"},
            ],
        }],
    }
    plan = schematic_generation.normalize_schematic_plan(raw, architecture)
    assert plan["nets"] == []
    assert any(
        item["reason"] in {"fewer_than_two_valid_endpoints", "same_part_only_net_is_not_an_external_connection"}
        for item in plan["diagnostics"]["dropped_nets"]
    )


def test_comma_separated_esc_phase_fallbacks_are_motor_outputs_not_control_wires():
    architecture = {
        "title": "Four-channel ESC reference",
        "components": [
            {
                "id": "esc",
                "label": "50A 4-in-1 ESC",
                "type": "Driver",
                "layer": "actuator",
                "pins": [
                    "M1_S1", "M1_S2", "M1_S3",
                    "M2_S1", "M2_S2", "M2_S3",
                    "M3_S1", "M3_S2", "M3_S3",
                    "M4_S1", "M4_S2", "M4_S3",
                ],
            },
            *[
                {
                    "id": f"motor_{index}",
                    "label": f"Brushless motor {index}",
                    "type": "Actuator",
                    "layer": "actuator",
                    "pins": ["U", "V", "W"],
                }
                for index in range(1, 5)
            ],
        ],
        "connections": [
            {
                "id": f"esc_motor_{index}",
                "from": "esc",
                "to": f"motor_{index}",
                "from_pin": f"M{index}_S1,M{index}_S2,M{index}_S3",
                "to_pin": "U,V,W",
                "kind": "resource",
                "wire_kind": "power",
                "interface": "three-phase motor drive",
            }
            for index in range(1, 5)
        ],
    }
    raw = {
        "generation_status": "complete",
        "parts": [
            {"id": "esc", "source_component_ids": ["esc"]},
            *[
                {"id": f"motor_{index}", "source_component_ids": [f"motor_{index}"]}
                for index in range(1, 5)
            ],
        ],
        "nets": [],
        "architecture_change_proposals": [],
    }
    plan = schematic_generation.normalize_schematic_plan(raw, architecture)
    motor_nets = [net for net in plan["nets"] if net["net_class"] == "MOTOR_OUTPUT"]
    assert len(motor_nets) == 12
    assert not any(
        issue["code"] == "DRIVER_LOAD_PATH_MISSING"
        for issue in schematic_generation._semantic_plan_issues(plan)
    )


def test_wireless_relationships_are_not_replayed_as_galvanic_fallback_nets():
    architecture = wired_external_radio_architecture()
    raw = {
        "generation_status": "complete",
        "parts": [
            {"id": "radio_cells_unit", "source_component_ids": ["radio_cells_unit"]},
            {"id": "radio_transmitter_unit", "source_component_ids": ["radio_transmitter_unit"]},
        ],
        "nets": [],
        "architecture_change_proposals": [],
    }
    plan = schematic_generation.normalize_schematic_plan(raw, architecture)
    assert {source for net in plan["nets"] for source in net["source_connection_ids"]} == {
        "radio_power_positive",
        "radio_power_ground",
    }
    assert any(
        item["id"] == "radio_control_rf"
        and item["reason"] == "wireless_relationship_is_not_a_galvanic_net"
        for item in plan["diagnostics"]["omitted_architecture_connections"]
    )


def test_resolved_structural_proposal_does_not_keep_complete_radio_plan_partial():
    raw = {
        "generation_status": "partial",
        "parts": [
            {"id": "radio_cells_unit", "source_component_ids": ["radio_cells_unit"]},
            {"id": "radio_transmitter_unit", "source_component_ids": ["radio_transmitter_unit"]},
        ],
        "nets": [
            {
                "id": "radio_positive",
                "net_class": "BATTERY",
                "endpoints": [
                    {"part_id": "radio_cells_unit", "pin": "PACK_POS"},
                    {"part_id": "radio_transmitter_unit", "pin": "BAT_POS"},
                ],
            },
            {
                "id": "radio_return",
                "net_class": "GND",
                "endpoints": [
                    {"part_id": "radio_cells_unit", "pin": "PACK_NEG"},
                    {"part_id": "radio_transmitter_unit", "pin": "BAT_NEG"},
                ],
            },
        ],
        "architecture_change_proposals": [{
            "id": "stale_radio_redesign",
            "affected_component_ids": ["radio_cells_unit", "radio_transmitter_unit"],
            "blocker_codes": ["CANONICAL_PART_UNCONNECTED", "CORE_PATH_INCOMPLETE"],
            "title": "Add the missing radio power interface",
        }],
    }
    plan = schematic_generation.normalize_schematic_plan(raw, wired_external_radio_architecture())
    assert schematic_generation._semantic_plan_issues(plan) == []
    assert schematic_generation._blocking_architecture_change_proposals(plan) == []
    assert schematic_generation._repair_plan_issues(plan) == []
