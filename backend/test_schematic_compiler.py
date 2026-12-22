from __future__ import annotations

import json

import schematic_generation
from schematic_compiler import (
    compile_architecture_schematic,
    compiler_issues,
    review_compiled_schematic,
)


def missing_return_architecture():
    return {
        "title": "FPV camera controller",
        "components": [
            {"id": "battery", "label": "6S battery", "type": "Power Source", "layer": "power", "pins": ["BAT+", "BAT-"]},
            {"id": "fc", "label": "Flight controller", "type": "Controller", "layer": "compute", "pins": ["VBAT", "GND", "5V", "CAM"]},
            {"id": "camera", "label": "Analog FPV camera", "type": "Sensor", "layer": "sensor", "pins": ["5V", "GND", "VIDEO"]},
        ],
        "connections": [
            {"id": "battery_fc_positive", "from": "battery", "to": "fc", "from_pin": "BAT+", "to_pin": "VBAT", "kind": "power", "label": "VBAT"},
            {"id": "fc_camera_positive", "from": "fc", "to": "camera", "from_pin": "5V", "to_pin": "5V", "kind": "power", "label": "5V_CAMERA"},
            {"id": "camera_video", "from": "camera", "to": "fc", "from_pin": "VIDEO", "to_pin": "CAM", "kind": "data", "label": "CVBS_CAMERA"},
        ],
    }


def endpoint_pairs(plan):
    return {
        (endpoint["part_id"], endpoint["pin"])
        for net in plan["nets"]
        for endpoint in net["endpoints"]
    }


def test_compiler_closes_cascaded_explicit_return_paths_without_model_topology():
    plan = compile_architecture_schematic(missing_return_architecture(), "Create the complete circuit")
    pairs = endpoint_pairs(plan)
    assert ("battery", "BAT-") in pairs
    assert ("fc", "GND") in pairs
    assert ("camera", "GND") in pairs
    assert plan["generation_mode"] == "deterministic_architecture_compiler"
    assert len(plan["diagnostics"]["compiler_inferred_returns"]) == 2
    assert compiler_issues(plan, missing_return_architecture()) == []


def test_compiler_never_invents_a_return_pin_when_component_does_not_expose_one():
    architecture = missing_return_architecture()
    architecture["components"][2]["pins"] = ["5V", "VIDEO"]
    plan = compile_architecture_schematic(architecture)
    camera = next(part for part in plan["parts"] if part["id"] == "camera")
    assert "GND" not in {pin["label"] for pin in camera["pins"]}
    assert not any(item["part_id"] == "camera" for item in plan["diagnostics"]["compiler_inferred_returns"])


def test_zero_memory_reviewer_can_apply_only_bounded_return_operation(monkeypatch):
    architecture = missing_return_architecture()
    # Deliberately start from the architecture normalizer before compiler return closure.
    plan = schematic_generation.normalize_schematic_plan(
        {"title": "Unclosed", "generation_status": "complete", "parts": [], "nets": []},
        architecture,
    )
    calls = []

    def fake_call(**kwargs):
        calls.append({"purpose": kwargs["purpose"], "payload": json.loads(kwargs["user_prompt"])})
        if len(calls) == 1:
            operation_ids = [item["operation_id"] for item in calls[-1]["payload"]["available_safe_operations"]]
            return {
                "verdict": "safe_patch",
                "summary": "Explicit positive supplies require their paired explicit returns.",
                "blocking_issues": [{"code": "RETURN_INPUT_UNCONNECTED", "subject_id": "fc", "message": "Missing return"}],
                "operation_ids": operation_ids,
                "remaining_advisories": [],
            }
        return {"verdict": "pass", "summary": "All explicit source and return paths are now complete.", "blocking_issues": [], "operation_ids": [], "remaining_advisories": []}

    monkeypatch.setattr(schematic_generation, "call_llm_json", fake_call)
    reviewed, review = review_compiled_schematic(plan, architecture, user_requirements="Build a grounded FPV circuit")
    assert review["approved"] is True
    assert review["zero_memory_reviewer"] is True
    assert len(review["cycles"]) == 2
    assert review["cycles"][0]["reviewer_context_id"] != review["cycles"][1]["reviewer_context_id"]
    assert all(item["purpose"].startswith("schematic_compiler_independent_review_") for item in calls)
    assert compiler_issues(reviewed, architecture) == []


def test_compiler_preserves_independent_power_domains():
    architecture = {
        "title": "Aircraft and ground monitor",
        "components": [
            {"id": "flight_battery", "label": "6S battery", "type": "Power Source", "layer": "power", "pins": ["+", "-"]},
            {"id": "fc", "label": "Flight controller", "type": "Controller", "layer": "compute", "pins": ["VBAT", "GND"]},
            {"id": "monitor_battery", "label": "3S monitor battery", "type": "Power Source", "layer": "power", "pins": ["+", "-"]},
            {"id": "monitor", "label": "Ground monitor", "type": "Display", "layer": "display", "pins": ["DC+", "DC-"]},
        ],
        "connections": [
            {"id": "flight_pos", "from": "flight_battery", "to": "fc", "from_pin": "+", "to_pin": "VBAT", "kind": "power"},
            {"id": "monitor_pos", "from": "monitor_battery", "to": "monitor", "from_pin": "+", "to_pin": "DC+", "kind": "power"},
        ],
    }
    plan = compile_architecture_schematic(architecture)
    return_nets = [net for net in plan["nets"] if net["net_class"] == "GND"]
    assert len(return_nets) == 2
    domains = [{endpoint["part_id"] for endpoint in net["endpoints"]} for net in return_nets]
    assert {"flight_battery", "fc"} in domains
    assert {"monitor_battery", "monitor"} in domains


def test_compiler_promotes_explicit_negative_conductor_to_gnd_without_merging_domains():
    architecture = {
        "title": "Explicit battery return",
        "components": [
            {"id": "battery", "label": "6S battery", "type": "Power Source", "layer": "power", "pins": ["BAT+", "BAT-"]},
            {"id": "fc", "label": "Flight controller", "type": "Controller", "layer": "compute", "pins": ["VBAT", "GND"]},
        ],
        "connections": [
            {"id": "battery_positive", "from": "battery", "to": "fc", "from_pin": "BAT+", "to_pin": "VBAT", "kind": "power", "label": "VBAT"},
            {"id": "battery_negative", "from": "battery", "to": "fc", "from_pin": "BAT-", "to_pin": "GND", "kind": "power", "label": "BATTERY_RETURN"},
        ],
    }
    plan = compile_architecture_schematic(architecture)
    return_net = next(net for net in plan["nets"] if "battery_negative" in net.get("source_connection_ids", []))
    assert return_net["net_class"] == "GND"
    assert return_net["return_domain_compiled"] is True
    assert {endpoint["part_id"] for endpoint in return_net["endpoints"]} == {"battery", "fc"}


def rover_gpio_collision_architecture():
    return {
        "title": "Indoor rover controller",
        "materials": [{"id": "esp32", "exact_part": "Espressif ESP32-DevKitC V4"}],
        "components": [
            {
                "id": "esp32_controller",
                "label": "ESP32 control board",
                "type": "Controller",
                "layer": "compute",
                "part_id": "esp32",
                "pins": ["5V", "GND", "RX2_GPIO16", "TX2_GPIO17", "GPIO18", "GPIO19", "GPIO25", "GPIO26"],
            },
            {"id": "source", "label": "5V source", "type": "Power Source", "layer": "power", "pins": ["5V", "GND"]},
            {"id": "lidar_sensor", "label": "2D scanning lidar", "type": "Sensor", "layer": "sensor", "pins": ["5V", "GND", "TX", "RX"]},
            {"id": "left_bumper", "label": "Left NC bumper switch", "type": "Sensor", "layer": "sensor", "pins": ["NC", "COM"]},
            {"id": "right_bumper", "label": "Right NC bumper switch", "type": "Sensor", "layer": "sensor", "pins": ["NC", "COM"]},
        ],
        "connections": [
            {"id": "p1", "from": "source", "to": "esp32_controller", "from_pin": "5V", "to_pin": "5V", "kind": "power", "label": "5V"},
            {"id": "g1", "from": "source", "to": "esp32_controller", "from_pin": "GND", "to_pin": "GND", "kind": "power", "label": "GND"},
            {"id": "p2", "from": "source", "to": "lidar_sensor", "from_pin": "5V", "to_pin": "5V", "kind": "power", "label": "5V"},
            {"id": "g2", "from": "source", "to": "lidar_sensor", "from_pin": "GND", "to_pin": "GND", "kind": "power", "label": "GND"},
            {"id": "c21", "from": "lidar_sensor", "to": "esp32_controller", "from_pin": "TX", "to_pin": "RX2_GPIO16", "kind": "data", "label": "LIDAR_TX_3V3"},
            {"id": "c22", "from": "esp32_controller", "to": "lidar_sensor", "from_pin": "TX2_GPIO17", "to_pin": "RX", "kind": "data", "label": "LIDAR_RX_3V3"},
            {
                "id": "c23",
                "from": "left_bumper",
                "to": "esp32_controller",
                "from_pin": "NC",
                "to_pin": "GPIO16",
                "kind": "signal",
                "label": "BUMPER_LEFT_NC",
                "assumptions": ["Move lidar RX pin if GPIO16 is used for this bumper; use GPIO32 for lidar RX in firmware."],
            },
            {"id": "c24", "from": "left_bumper", "to": "esp32_controller", "from_pin": "COM", "to_pin": "GND", "kind": "signal", "label": "GND"},
            {
                "id": "c25",
                "from": "right_bumper",
                "to": "esp32_controller",
                "from_pin": "NC",
                "to_pin": "GPIO17",
                "kind": "signal",
                "label": "BUMPER_RIGHT_NC",
                "assumptions": ["Move lidar TX pin if GPIO17 is used for this bumper; use GPIO33 for lidar TX in firmware."],
            },
            {"id": "c26", "from": "right_bumper", "to": "esp32_controller", "from_pin": "COM", "to_pin": "GND", "kind": "signal", "label": "GND"},
        ],
        "workflow_steps": [{"description": "Resolve GPIO pin conflicts by using GPIO32/GPIO33 for lidar UART."}],
    }


def test_known_esp32_symbol_uses_complete_header_and_resolves_explicit_gpio_conflicts():
    architecture = rover_gpio_collision_architecture()
    plan = compile_architecture_schematic(architecture)
    controller = next(part for part in plan["parts"] if part["id"] == "esp32_controller")

    assert controller["pin_catalog_complete"] is True
    assert controller["pin_catalog_id"] == "espressif_esp32_devkitc_v4"
    assert len(controller["pins"]) == 38
    assert sum(pin["label"] == "GND" for pin in controller["pins"]) == 3
    assert {pin["number"] for pin in controller["pins"]} >= {"J2-7", "J2-8", "J3-11", "J3-12"}

    assignments = plan["diagnostics"]["compiler_resolved_pin_assignments"]
    assert {(item["connection_id"], item["to_pin_number"]) for item in assignments} == {
        ("c21", "J2-7"),
        ("c22", "J2-8"),
    }
    endpoints_by_connection = {
        source_id: {(endpoint["part_id"], endpoint["pin_number"]) for endpoint in net["endpoints"]}
        for net in plan["nets"]
        for source_id in net.get("source_connection_ids", [])
    }
    assert ("esp32_controller", "J2-7") in endpoints_by_connection["c21"]
    assert ("esp32_controller", "J2-8") in endpoints_by_connection["c22"]
    assert ("esp32_controller", "J3-12") in endpoints_by_connection["c23"]
    assert ("esp32_controller", "J3-11") in endpoints_by_connection["c25"]
    assert compiler_issues(plan, architecture) == []


def test_zero_memory_review_keeps_datasheet_and_capacity_checks_advisory_when_circuit_is_complete(monkeypatch):
    architecture = rover_gpio_collision_architecture()
    plan = compile_architecture_schematic(architecture)

    def fake_call(**kwargs):
        return {
            "verdict": "architecture_change_required",
            "summary": "Current ratings and physical stopping behavior still need verification.",
            "blocking_issues": [
                {"code": "POWER.CAPACITY_UNKNOWN", "subject_id": "source", "message": "Confirm source capacity from a datasheet."},
                {"code": "BUILD_TEST.PENDING", "subject_id": "rover", "message": "Perform the physical endurance test."},
            ],
            "remaining_advisories": [],
        }

    monkeypatch.setattr(schematic_generation, "call_llm_json", fake_call)
    reviewed, review = review_compiled_schematic(plan, architecture)
    assert review["approved"] is True
    assert review["verdict"] == "pass"
    assert reviewed["generation_status"] == "complete"


def test_normalized_interface_ids_do_not_become_floating_physical_pins_and_usb_dminus_stays_data():
    architecture = {
        "title": "Pi USB lidar power path",
        "components": [
            {
                "id": "battery",
                "label": "24 V battery",
                "type": "Power Source",
                "layer": "power",
                "pins": ["BAT+", "BAT-"],
            },
            {
                "id": "buck",
                "label": "5 V buck regulator",
                "type": "Regulator",
                "layer": "power",
                "pins": ["VIN", "GND_IN", "VOUT", "GND_OUT"],
                "typed_interfaces": [
                    {"id": "buck_resource_power", "name": "POWER", "pin": "VIN", "interface_kind": "power_input"},
                    {"id": "buck_resource_gnd", "name": "GND", "pin": "GND_IN", "interface_kind": "ground"},
                ],
            },
            {
                "id": "pi",
                "label": "Raspberry Pi 5",
                "type": "Computer",
                "layer": "compute",
                "pins": ["Pin 2 5V", "Pin 6 GND", "USB-A VBUS", "USB-A GND", "USB-A D+", "USB-A D-"],
                "typed_interfaces": [
                    {"id": "pi_resource_5v", "name": "5V", "pin": "Pin 2 5V", "interface_kind": "power_input"},
                    {"id": "pi_resource_vbus", "name": "VBUS", "pin": "USB-A VBUS", "interface_kind": "power_output"},
                ],
            },
            {
                "id": "lidar",
                "label": "RPLIDAR A1",
                "type": "Sensor",
                "layer": "sensor",
                "pins": ["USB VBUS", "USB GND", "USB D+", "USB D-"],
                "typed_interfaces": [
                    {"id": "lidar_resource_vbus", "name": "VBUS", "pin": "USB VBUS", "interface_kind": "power_input"},
                    {"id": "lidar_resource_gnd", "name": "GND", "pin": "USB GND", "interface_kind": "ground"},
                ],
            },
        ],
        "connections": [
            {"id": "c1", "from": "battery", "to": "buck", "from_pin": "BAT+", "to_pin": "VIN", "from_interface_id": "battery_resource_vbat", "to_interface_id": "buck_resource_power", "label": "24V", "kind": "resource", "wire_kind": "power"},
            {"id": "c2", "from": "battery", "to": "buck", "from_pin": "BAT-", "to_pin": "GND_IN", "from_interface_id": "battery_resource_gnd", "to_interface_id": "buck_resource_gnd", "label": "GND", "kind": "resource", "wire_kind": "power"},
            {"id": "c3", "from": "buck", "to": "pi", "from_pin": "VOUT", "to_pin": "Pin 2 5V", "from_interface_id": "buck_resource_vout", "to_interface_id": "pi_resource_5v", "label": "5V", "kind": "resource", "wire_kind": "power"},
            {"id": "c4", "from": "buck", "to": "pi", "from_pin": "GND_OUT", "to_pin": "Pin 6 GND", "from_interface_id": "buck_resource_gnd", "to_interface_id": "pi_resource_gpio_gnd", "label": "GND", "kind": "resource", "wire_kind": "power"},
            {"id": "c5", "from": "pi", "to": "lidar", "from_pin": "USB-A VBUS", "to_pin": "USB VBUS", "from_interface_id": "pi_resource_vbus", "to_interface_id": "lidar_resource_vbus", "label": "USB_5V", "classification": "positive_power", "kind": "resource", "wire_kind": "power"},
            {"id": "c6", "from": "pi", "to": "lidar", "from_pin": "USB-A GND", "to_pin": "USB GND", "from_interface_id": "pi_resource_gpio_gnd", "to_interface_id": "lidar_resource_gnd", "label": "USB_GND", "classification": "ground", "kind": "resource", "wire_kind": "power"},
            {"id": "c7", "from": "pi", "to": "lidar", "from_pin": "USB-A D+", "to_pin": "USB D+", "label": "USB_D+", "classification": "data", "kind": "data", "wire_kind": "data"},
            {"id": "c8", "from": "pi", "to": "lidar", "from_pin": "USB-A D-", "to_pin": "USB D-", "label": "USB_D-", "classification": "data", "kind": "data", "wire_kind": "data"},
        ],
    }

    plan = compile_architecture_schematic(architecture)
    pins_by_part = {
        part["id"]: {pin["label"] for pin in part["pins"]}
        for part in plan["parts"]
    }
    assert "pi_resource_vbus" not in pins_by_part["pi"]
    assert "lidar_resource_vbus" not in pins_by_part["lidar"]
    assert "buck_resource_gnd" not in pins_by_part["buck"]
    usb_minus = next(net for net in plan["nets"] if "c8" in net.get("source_connection_ids", []))
    assert usb_minus["net_class"] == "DATA"
    assert compiler_issues(plan, architecture) == []


def series_power_rover_architecture():
    return {
        "title": "Protected rover power chain",
        "components": [
            {"id": "battery", "label": "24 V battery", "type": "Power Source", "layer": "power", "pins": ["BAT+", "BAT-"]},
            {"id": "fuse", "label": "40 A main fuse", "type": "Passive", "layer": "power", "pins": ["IN", "OUT"]},
            {"id": "disconnect", "label": "Emergency battery disconnect", "type": "Power Distribution", "layer": "power", "pins": ["BAT_IN", "VBAT_SW_OUT"]},
            {"id": "distribution", "label": "Fused 24 V distribution", "type": "Power Distribution", "layer": "power", "pins": ["POS_IN", "GND_BUS", "MOTOR_OUT", "LOGIC_OUT"]},
            {"id": "buck", "label": "5 V buck regulator", "type": "Regulator", "layer": "power", "pins": ["VIN+", "VIN-", "VOUT+", "VOUT-"]},
            {"id": "driver", "label": "Dual motor driver", "type": "Driver", "layer": "actuator", "pins": ["B+", "B-", "M1A", "M1B"]},
        ],
        "connections": [
            {"id": "c01", "from": "battery", "to": "fuse", "from_pin": "BAT+", "to_pin": "IN", "kind": "resource", "wire_kind": "power", "label": "VBAT_RAW"},
            {"id": "c02", "from": "fuse", "to": "disconnect", "from_pin": "OUT", "to_pin": "BAT_IN", "kind": "resource", "wire_kind": "power", "label": "VBAT_FUSED"},
            {"id": "c03", "from": "disconnect", "to": "distribution", "from_pin": "VBAT_SW_OUT", "to_pin": "POS_IN", "kind": "resource", "wire_kind": "power", "label": "VBAT_SW"},
            {"id": "c04", "from": "battery", "to": "distribution", "from_pin": "BAT-", "to_pin": "GND_BUS", "kind": "resource", "wire_kind": "power", "label": "GND_COMMON"},
            {"id": "c05", "from": "distribution", "to": "driver", "from_pin": "MOTOR_OUT", "to_pin": "B+", "kind": "resource", "wire_kind": "power", "label": "VBAT_MOTOR"},
            {"id": "c06", "from": "distribution", "to": "driver", "from_pin": "GND_BUS", "to_pin": "B-", "kind": "resource", "wire_kind": "power", "label": "GND_COMMON"},
            {"id": "c07", "from": "distribution", "to": "buck", "from_pin": "LOGIC_OUT", "to_pin": "VIN+", "kind": "resource", "wire_kind": "power", "label": "VBAT_LOGIC"},
            {"id": "c08", "from": "distribution", "to": "buck", "from_pin": "GND_BUS", "to_pin": "VIN-", "kind": "resource", "wire_kind": "power", "label": "GND_COMMON"},
        ],
    }


def test_compiler_marks_complete_series_power_chain_and_shared_return_hub():
    architecture = series_power_rover_architecture()
    plan = compile_architecture_schematic(architecture)
    diagnostics = plan["diagnostics"]
    assert diagnostics["compiler_series_power_issues"] == []
    assert len(diagnostics["compiler_series_power_chains"]) == 1
    chain = diagnostics["compiler_series_power_chains"][0]
    assert chain["part_ids"] == ["battery", "fuse", "disconnect", "distribution"]
    by_connection = {
        source_id: net
        for net in plan["nets"]
        for source_id in net.get("source_connection_ids", [])
    }
    for index, connection_id in enumerate(("c01", "c02", "c03")):
        net = by_connection[connection_id]
        assert net["routing_hint"] == "series_inline"
        assert net["topology_role"] == "series_power_segment"
        assert net["critical_route"] is True
        assert net["power_chain_index"] == index
    ground = by_connection["c04"]
    assert ground["preferred_hub_part_id"] == "distribution"
    assert ground["routing_hint"] == "shared_return_bus"
    assert compiler_issues(plan, architecture) == []


def test_compiler_blocks_one_sided_fuse_even_when_other_connections_are_valid():
    architecture = series_power_rover_architecture()
    architecture["connections"] = [item for item in architecture["connections"] if item["id"] != "c02"]
    plan = compile_architecture_schematic(architecture)
    issues = compiler_issues(plan, architecture)
    open_issue = next(item for item in issues if item["code"] == "SERIES_POWER_PATH_OPEN" and item["part_id"] == "fuse")
    assert open_issue["incoming_connection_ids"] == ["c01"]
    assert open_issue["outgoing_connection_ids"] == []


def test_zero_memory_reviewer_cannot_pass_a_one_sided_series_fuse(monkeypatch):
    architecture = series_power_rover_architecture()
    architecture["connections"] = [item for item in architecture["connections"] if item["id"] != "c02"]
    plan = compile_architecture_schematic(architecture)

    monkeypatch.setattr(schematic_generation, "call_llm_json", lambda **kwargs: {
        "verdict": "pass",
        "summary": "Looks fine.",
        "blocking_issues": [],
        "operation_ids": [],
        "remaining_advisories": [],
    })
    reviewed, review = review_compiled_schematic(plan, architecture)
    assert review["approved"] is False
    assert review["verdict"] == "architecture_change_required"
    assert any(item["code"] == "SERIES_POWER_PATH_OPEN" for item in review["remaining_issues"])
    assert reviewed["generation_status"] == "partial"


def test_rover_138_compiler_preserves_complete_power_chain_and_resolves_real_controller_pins():
    import json
    from pathlib import Path

    architecture = json.loads((Path(__file__).parent / "fixtures" / "rover_138_architecture.json").read_text())
    plan = compile_architecture_schematic(architecture)
    assert compiler_issues(plan, architecture) == []

    chains = plan["diagnostics"]["compiler_series_power_chains"]
    main_chain = next(item for item in chains if item["part_ids"][0] == "battery")
    assert main_chain["part_ids"] == [
        "battery",
        "main_fuse_block",
        "main_contactor_node",
        "power_distribution",
    ]
    assert main_chain["connection_ids"] == ["c01", "c02", "c06"]

    controller = next(part for part in plan["parts"] if part["id"] == "rover_controller")
    catalog_labels = {pin["label"] for pin in controller["pins"]}
    assert "5V" in catalog_labels
    assert "IO21" in catalog_labels
    assert "IO22" in catalog_labels

    assignments = plan["diagnostics"]["compiler_resolved_pin_assignments"]
    assert any(item.get("source_connection_id") == "c34" and item.get("to_pin_number") == "J3-2" for item in assignments)
    assert any(item.get("source_connection_id") == "c35" and item.get("to_pin_number") == "J3-8" for item in assignments)

    ground_nets = [net for net in plan["nets"] if net.get("net_class") == "GND"]
    assert len(ground_nets) == 1
    endpoint_pairs = {(item["part_id"], item.get("pin_number")) for item in ground_nets[0]["endpoints"]}
    assert ("logic_buck", "2") in endpoint_pairs
    assert ("logic_buck", "4") in endpoint_pairs
    assert ("rover_controller", "J3-1") in endpoint_pairs
    assert all((sensor_id, "2") in endpoint_pairs for sensor_id in ("front_left_tof", "front_center_tof", "front_right_tof"))


def test_contactor_enabled_description_does_not_misclassify_as_led():
    architecture = {
        "title": "Protected contactor rail",
        "components": [
            {
                "id": "battery",
                "label": "24 V battery",
                "type": "Power Source",
                "pins": ["B+", "B-"],
            },
            {
                "id": "safety_contactor",
                "label": "24 V safety contactor",
                "type": "Power Distribution",
                "role": "Emergency power cutoff",
                "description": "Normally-open contactor enabled by the closed emergency-stop loop.",
                "pins": ["BAT_IN", "LOAD_OUT", "A1", "A2"],
            },
            {
                "id": "load",
                "label": "24 V load",
                "type": "Actuator",
                "pins": ["VIN", "GND"],
            },
        ],
        "connections": [
            {"id": "c1", "from": "battery", "to": "safety_contactor", "from_pin": "B+", "to_pin": "BAT_IN", "kind": "power", "label": "VBAT"},
            {"id": "c2", "from": "safety_contactor", "to": "load", "from_pin": "LOAD_OUT", "to_pin": "VIN", "kind": "power", "label": "24V_SWITCHED"},
            {"id": "c3", "from": "battery", "to": "load", "from_pin": "B-", "to_pin": "GND", "kind": "power", "label": "GND"},
        ],
    }
    plan = compile_architecture_schematic(architecture)
    contactor = next(part for part in plan["parts"] if part["id"] == "safety_contactor")
    assert contactor["symbol_type"] == "blank_ic"
    assert [pin["label"] for pin in contactor["pins"]] == ["BAT_IN", "LOAD_OUT", "A1", "A2"]


def test_local_bulk_capacitor_is_bound_to_esc_with_explicit_render_segments():
    architecture = {
        "title": "FPV power input",
        "components": [
            {"id": "battery", "label": "6S battery", "type": "Power Source", "layer": "power", "pins": ["VBAT", "GND"]},
            {"id": "esc", "label": "4-in-1 ESC", "type": "Driver", "layer": "actuator", "role": "Brushless motor driver", "pins": ["VBAT", "GND", "M1"]},
            {"id": "input_capacitor", "label": "ESC input capacitor", "type": "Passive", "layer": "power", "role": "Suppresses ESC supply transients", "pins": ["+", "-"]},
        ],
        "connections": [
            {"id": "battery_esc_vbat", "from": "battery", "to": "esc", "from_pin": "VBAT", "to_pin": "VBAT", "kind": "resource", "label": "VBAT_6S"},
            {"id": "battery_esc_gnd", "from": "battery", "to": "esc", "from_pin": "GND", "to_pin": "GND", "kind": "resource", "label": "GND"},
            {"id": "battery_cap_vbat", "from": "battery", "to": "input_capacitor", "from_pin": "VBAT", "to_pin": "+", "kind": "resource", "label": "VBAT_6S", "description": "Capacitor positive terminal across ESC input"},
            {"id": "battery_cap_gnd", "from": "battery", "to": "input_capacitor", "from_pin": "GND", "to_pin": "-", "kind": "resource", "label": "GND", "description": "Capacitor negative terminal across ESC input"},
        ],
    }

    plan = compile_architecture_schematic(architecture)
    capacitor = next(part for part in plan["parts"] if part["id"] == "input_capacitor")
    assert capacitor["topology_role"] == "local_parallel_support"
    assert capacitor["render_policy"] == "explicit_wire"
    assert capacitor["target_part_id"] == "esc"
    assert capacitor["placement_constraints"]["adjacent_to"] == "esc"

    support_segments = [
        segment
        for net in plan["nets"]
        for segment in net.get("render_segments", [])
        if segment.get("support_part_id") == "input_capacitor"
    ]
    assert len(support_segments) == 2
    assert all(segment["target_part_id"] == "esc" for segment in support_segments)
    assert all(segment["render_policy"] == "explicit_wire" for segment in support_segments)
    assert all(segment["required_rendered_route"] is True for segment in support_segments)


def test_compiler_preserves_all_explicit_ground_connection_ids_on_shared_return_tree():
    architecture = {
        "title": "Shared FPV return tree",
        "components": [
            {"id": "esc", "label": "ESC", "type": "Driver", "layer": "power", "pins": ["VBAT+", "GND", "5V"]},
            {"id": "fc", "label": "F405 FC", "type": "Controller", "layer": "compute", "pins": ["VBAT", "GND1", "GND2", "5V"]},
            {"id": "rx", "label": "ELRS RX", "type": "Receiver", "layer": "communications", "pins": ["5V", "GND"]},
            {"id": "camera", "label": "Analog camera", "type": "Camera", "layer": "sensor", "pins": ["5V", "GND"]},
            {"id": "vtx", "label": "Analog VTX", "type": "Transmitter", "layer": "communications", "pins": ["5V", "GND"]},
        ],
        "connections": [
            {"id": "esc_fc_power", "from": "esc", "to": "fc", "from_pin": "VBAT+", "to_pin": "VBAT", "kind": "power", "label": "VBAT"},
            {"id": "c_esc_fc_gnd", "from": "esc", "to": "fc", "from_pin": "GND", "to_pin": "GND1", "kind": "power", "label": "GND"},
            {"id": "fc_rx_power", "from": "fc", "to": "rx", "from_pin": "5V", "to_pin": "5V", "kind": "power", "label": "5V_RX"},
            {"id": "c_fc_rx_gnd", "from": "fc", "to": "rx", "from_pin": "GND2", "to_pin": "GND", "kind": "power", "label": "GND"},
            {"id": "fc_cam_power", "from": "fc", "to": "camera", "from_pin": "5V", "to_pin": "5V", "kind": "power", "label": "5V_CAM"},
            {"id": "c_fc_cam_gnd", "from": "fc", "to": "camera", "from_pin": "GND2", "to_pin": "GND", "kind": "power", "label": "GND"},
            {"id": "fc_vtx_power", "from": "fc", "to": "vtx", "from_pin": "5V", "to_pin": "5V", "kind": "power", "label": "5V_VTX"},
            {"id": "c_fc_vtx_gnd", "from": "fc", "to": "vtx", "from_pin": "GND2", "to_pin": "GND", "kind": "power", "label": "GND"},
        ],
    }
    plan = compile_architecture_schematic(architecture)
    covered = {
        source_id
        for net in plan["nets"]
        for source_id in net.get("source_connection_ids", [])
    }
    assert {"c_esc_fc_gnd", "c_fc_rx_gnd", "c_fc_cam_gnd", "c_fc_vtx_gnd"}.issubset(covered)
    assert not any(issue["code"] == "ARCHITECTURE_CONNECTION_NOT_COMPILED" for issue in compiler_issues(plan, architecture))
    ground_nets = [net for net in plan["nets"] if net.get("net_class") == "GND"]
    assert ground_nets
    ground_parts = {endpoint["part_id"] for net in ground_nets for endpoint in net.get("endpoints", [])}
    assert {"esc", "fc", "rx", "camera", "vtx"}.issubset(ground_parts)
