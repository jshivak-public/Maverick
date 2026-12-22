from architecture.service import normalize_architecture_response
from schematic_compiler import compile_architecture_schematic, compiler_issues


def _architecture_result():
    return {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": {
            "title": "Buck terminal identity regression",
            "summary": "Protected source, buck, controller, and lidar.",
            "materials": [],
            "components": [
                {
                    "id": "battery",
                    "label": "24 V battery",
                    "type": "Power Source",
                    "role": "Main source",
                    "interfaces": ["BAT+", "BAT-"],
                    "pins": ["BAT+", "BAT-"],
                },
                {
                    "id": "breaker",
                    "label": "40 A main breaker",
                    "type": "Power Distribution",
                    "role": "Series protection",
                    "interfaces": ["LINE", "LOAD"],
                    "pins": ["LINE", "LOAD"],
                },
                {
                    "id": "buck",
                    "label": "5 V buck converter",
                    "type": "Regulator",
                    "role": "Logic rail regulator",
                    "interfaces": ["IN+", "IN-", "OUT+", "OUT-"],
                    "pins": ["IN+", "IN-", "OUT+", "OUT-"],
                },
                {
                    "id": "controller",
                    "label": "ESP32 development controller",
                    "type": "Controller",
                    "role": "Control",
                    "interfaces": ["5V", "GND", "GPIO16", "GPIO17", "GPIO18", "GPIO19"],
                    "pins": ["5V", "GND", "GPIO16", "GPIO17", "GPIO18", "GPIO19"],
                },
                {
                    "id": "lidar",
                    "label": "LD19 lidar",
                    "type": "Sensor",
                    "role": "Obstacle sensor",
                    "interfaces": ["5V", "GND", "TX", "RX"],
                    "pins": ["5V", "GND", "TX", "RX"],
                },
                {
                    "id": "driver",
                    "label": "Dual motor driver",
                    "type": "Driver",
                    "role": "Motor control",
                    "interfaces": ["VIN+", "GND", "PWM2", "DIR2"],
                    "pins": ["VIN+", "GND", "PWM2", "DIR2"],
                },
            ],
            "connections": [
                {"id": "battery_to_breaker", "from": "battery", "to": "breaker", "from_pin": "BAT+", "to_pin": "LINE", "kind": "resource", "wire_kind": "power", "label": "VBAT_RAW"},
                {"id": "breaker_to_buck", "from": "breaker", "to": "buck", "from_pin": "LOAD", "to_pin": "IN+", "kind": "resource", "wire_kind": "power", "label": "VBAT_FUSED"},
                {"id": "breaker_to_driver", "from": "breaker", "to": "driver", "from_pin": "LOAD", "to_pin": "VIN+", "kind": "resource", "wire_kind": "power", "label": "VBAT_FUSED"},
                {"id": "battery_to_buck_return", "from": "battery", "to": "buck", "from_pin": "BAT-", "to_pin": "IN-", "kind": "resource", "wire_kind": "power", "label": "GND_COMMON"},
                {"id": "buck_to_controller", "from": "buck", "to": "controller", "from_pin": "OUT+", "to_pin": "5V", "kind": "resource", "wire_kind": "power", "label": "5V_LOGIC"},
                {"id": "buck_to_controller_return", "from": "buck", "to": "controller", "from_pin": "OUT-", "to_pin": "GND", "kind": "resource", "wire_kind": "power", "label": "GND_COMMON"},
                {"id": "buck_to_lidar", "from": "buck", "to": "lidar", "from_pin": "OUT+", "to_pin": "5V", "kind": "resource", "wire_kind": "power", "label": "5V_LOGIC"},
                {"id": "buck_to_lidar_return", "from": "buck", "to": "lidar", "from_pin": "OUT-", "to_pin": "GND", "kind": "resource", "wire_kind": "power", "label": "GND_COMMON"},
                {"id": "right_pwm", "from": "controller", "to": "driver", "from_pin": "GPIO16", "to_pin": "PWM2", "kind": "control", "wire_kind": "signal", "label": "RIGHT_PWM"},
                {"id": "right_dir", "from": "controller", "to": "driver", "from_pin": "GPIO17", "to_pin": "DIR2", "kind": "control", "wire_kind": "signal", "label": "RIGHT_DIR"},
                {"id": "lidar_tx", "from": "lidar", "to": "controller", "from_pin": "TX", "to_pin": "GPIO16", "kind": "data", "wire_kind": "data", "label": "LIDAR_UART_TX"},
                {"id": "lidar_rx", "from": "controller", "to": "lidar", "from_pin": "GPIO17", "to_pin": "RX", "kind": "data", "wire_kind": "data", "label": "LIDAR_UART_RX"},
            ],
            "workflow_steps": [],
            "validation_requirements": [],
            "safety_notes": [],
            "next_steps": [],
        },
    }


def test_power_normalization_preserves_all_four_buck_terminals():
    architecture = normalize_architecture_response(_architecture_result())["architecture"]
    buck = next(item for item in architecture["components"] if item["id"] == "buck")
    interfaces = {item["name"]: item for item in buck["typed_interfaces"]}

    assert set(interfaces) == {"IN+", "IN-", "OUT+", "OUT-"}
    assert interfaces["IN+"]["interface_kind"] == "power_input"
    assert interfaces["IN-"]["interface_kind"] == "ground"
    assert interfaces["OUT+"]["interface_kind"] == "power_source"
    assert interfaces["OUT-"]["interface_kind"] == "ground"

    endpoints = {item["id"]: (item["from_pin"], item["from_interface"], item["to_pin"], item["to_interface"]) for item in architecture["connections"]}
    assert endpoints["battery_to_buck_return"][-1] == "IN-"
    assert endpoints["buck_to_controller_return"][1] == "OUT-"
    assert endpoints["buck_to_lidar_return"][1] == "OUT-"


def test_compiler_keeps_physical_output_return_and_resolves_gpio_collision():
    architecture = normalize_architecture_response(_architecture_result())["architecture"]
    plan = compile_architecture_schematic(architecture, "Create the complete rover circuit")
    buck = next(item for item in plan["parts"] if item.get("source_architecture_component_id") == "buck" or item.get("id") == "buck")
    buck_id = buck["id"]

    buck_endpoints = {
        endpoint.get("pin")
        for net in plan["nets"]
        for endpoint in net.get("endpoints", [])
        if endpoint.get("part_id") == buck_id
    }
    assert {"IN+", "IN-", "OUT+", "OUT-"}.issubset(buck_endpoints)

    exact_segments = {
        segment.get("source_connection_id"): (
            segment.get("from_part_id"), segment.get("from_pin"),
            segment.get("to_part_id"), segment.get("to_pin"),
        )
        for net in plan["nets"]
        for segment in net.get("connection_segments", [])
    }
    assert exact_segments["battery_to_buck_return"][-1] == "IN-"
    assert exact_segments["buck_to_controller_return"][1] == "OUT-"
    assert exact_segments["buck_to_lidar_return"][1] == "OUT-"

    assignments = plan.get("diagnostics", {}).get("compiler_resolved_pin_assignments", [])
    reassigned = {item["connection_id"]: item["to_pin_label"] for item in assignments}
    assert reassigned["lidar_tx"] == "IO32"
    assert reassigned["lidar_rx"] == "IO33"

    issue_codes = {item["code"] for item in compiler_issues(plan, architecture)}
    assert "SERIES_POWER_PATH_OPEN" not in issue_codes
    assert "SIGNAL_NET_COLLISION" not in issue_codes
