from architecture.service import (
    apply_design_gate,
    blocking_issues_from,
    load_has_driver_output_path,
    preprocess_architecture_for_validation,
    validate_architecture,
    validate_generic_compatibility,
)
from architecture.display_contract import build_display_graph


def wrap_architecture(architecture):
    return {
        "mode": "architecture",
        "message": architecture.get("summary", "Generated architecture."),
        "questions": [],
        "architecture": architecture,
    }


def passed_requirements():
    return [
        {
            "id": "ratings_selected",
            "requirement": "Core source, driver, load, and wiring ratings are selected or queued for review.",
            "status": "passed",
            "reason": "The deterministic cleanup tests provide enough structure for graph validation.",
            "related_material_ids": [],
            "related_component_ids": [],
        }
    ]


def base_workflow(component_ids=None, material_ids=None):
    return [
        {
            "order": 1,
            "title": "Assemble and test",
            "goal": "Build the live chain and verify it safely.",
            "description": "Connect the listed live components, then test at low power first.",
            "component_ids": component_ids or [],
            "material_ids": material_ids or [],
            "connections_to_make": ["Connect the listed power, data, and mechanical paths."],
            "test": "Verify the output responds and nothing overheats.",
        }
    ]


def test_temporary_support_bypass_preserves_material_and_review_warning():
    architecture = {
        "title": "Generic powered driver",
        "summary": "Battery powers a driver; smoke stopper is only for first power-up.",
        "difficulty": "Beginner",
        "estimated_build_time": "30 minutes",
        "assumptions": [],
        "materials": [
            {"id": "battery", "name": "12V battery pack", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12V battery pack", "why": "Operating source", "notes": "12V output"},
            {"id": "smoke_stopper", "name": "XT60 smoke stopper", "category": "Tool", "quantity": 1, "required": True, "exact_part": "XT60 smoke stopper", "why": "First power-up protection", "notes": "Temporary inline test tool"},
            {"id": "driver", "name": "Generic driver module", "category": "Driver", "quantity": 1, "required": True, "exact_part": "12V driver module", "why": "Drives the load", "notes": "12V input"},
        ],
        "components": [
            {"id": "battery", "label": "12V Battery", "type": "Power Source", "layer": "power", "role": "Operating source", "part_id": "battery", "voltage": "12V", "interfaces": ["12V_OUT"], "pins": ["+", "-"]},
            {"id": "smoke_stopper", "label": "Smoke Stopper", "type": "Tool", "layer": "power", "role": "Temporary inline first-power-up tester", "part_id": "smoke_stopper", "voltage": "12V", "interfaces": ["XT60"], "pins": ["IN", "OUT"]},
            {"id": "driver", "label": "Driver", "type": "Driver", "layer": "actuator", "role": "Powered driver stage", "part_id": "driver", "voltage": "12V", "interfaces": ["VIN"], "pins": ["VIN", "GND"]},
        ],
        "connections": [
            {"id": "battery_to_smoke", "from": "battery", "to": "smoke_stopper", "label": "12V_FUSED", "wire_kind": "power", "kind": "resource", "from_pin": "+", "to_pin": "IN", "wire": "16 AWG", "description": "Temporary first-power-up power path."},
            {"id": "smoke_to_driver", "from": "smoke_stopper", "to": "driver", "label": "12V_FUSED", "wire_kind": "power", "kind": "resource", "from_pin": "OUT", "to_pin": "VIN", "wire": "16 AWG", "description": "Temporary first-power-up power path."},
        ],
        "workflow_steps": base_workflow(["battery", "smoke_stopper", "driver"], ["battery", "smoke_stopper", "driver"]),
        "validation_requirements": passed_requirements(),
        "safety_notes": ["Use the smoke stopper only during first power-up."],
        "next_steps": [],
    }

    result = apply_design_gate(wrap_architecture(architecture), [])
    cleaned = result["architecture"]
    display_graph = cleaned["display_graph"]

    assert "smoke_stopper" not in {node["id"] for node in display_graph["nodes"]}
    assert any(edge["from"] == "battery" and edge["to"] == "driver" for edge in display_graph["edges"])
    assert any(material["id"] == "smoke_stopper" for material in cleaned["materials"])
    assert any("omitted from live operating graph" in warning["problem"] for warning in cleaned["review_warnings"])


def test_regulated_output_does_not_conflict_with_source_input_range():
    architecture = {
        "materials": [
            {"id": "battery", "name": "4S LiPo battery", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "4S LiPo 14.8V pack", "why": "Operating source", "notes": "4S LiPo, 14.8V nominal, 16.8V full"},
            {"id": "driver", "name": "Driver with BEC", "category": "Driver", "quantity": 1, "required": True, "exact_part": "Generic 2S-6S driver with 5V BEC", "why": "Power stage", "notes": "Supports 2S-6S LiPo input and has a regulated 5V BEC output"},
        ],
        "components": [],
        "connections": [],
        "workflow_steps": [],
        "validation_requirements": passed_requirements(),
    }

    warnings = validate_generic_compatibility(architecture)

    assert not any("Driver voltage specification conflict" in warning for warning in warnings)
    assert not any("Voltage rating mismatch" in warning for warning in warnings)


def test_driver_output_terms_count_as_load_path():
    architecture = {
        "components": [
            {"id": "driver", "label": "Driver", "type": "Driver", "layer": "actuator", "role": "Power stage", "part_id": "driver", "voltage": "12V", "interfaces": [], "pins": []},
            {"id": "actuator", "label": "Actuator", "type": "Actuator", "layer": "actuator", "role": "High-current load", "part_id": "actuator", "voltage": "12V", "interfaces": [], "pins": []},
        ],
        "connections": [
            {"id": "driver_to_actuator", "from": "driver", "to": "actuator", "label": "PHASE_OUTPUT_LOAD", "wire_kind": "power", "kind": "resource", "description": "Driver phase output to actuator load."}
        ],
    }

    assert load_has_driver_output_path(architecture, "actuator")


def test_mechanical_recovery_adds_frame_motor_and_load_edges():
    architecture = {
        "title": "Generic moving mechanism",
        "summary": "A frame holds a motor and a rotating load.",
        "materials": [],
        "components": [
            {"id": "frame", "label": "Aluminum frame", "type": "Mechanical Structure", "layer": "mechanical", "role": "Frame mounts and holds the moving assembly.", "part_id": "frame", "voltage": "", "interfaces": [], "pins": []},
            {"id": "motor", "label": "Drive motor", "type": "Actuator", "layer": "actuator", "role": "Spins the shaft load.", "part_id": "motor", "voltage": "12V", "interfaces": [], "pins": []},
            {"id": "wheel", "label": "Drive wheel", "type": "Mechanical Load", "layer": "mechanical", "role": "Wheel attaches to motor shaft and rotates.", "part_id": "wheel", "voltage": "", "interfaces": [], "pins": []},
        ],
        "connections": [],
        "workflow_steps": [
            {
                "order": 1,
                "title": "Mount moving assembly",
                "goal": "Mount the motor to the frame and attach the wheel to the motor shaft.",
                "description": "Secure the motor to the frame, then attach the wheel to the shaft so it can rotate.",
                "component_ids": ["frame", "motor", "wheel"],
                "material_ids": [],
                "connections_to_make": ["Mechanical: frame holds motor; motor shaft drives wheel."],
                "test": "Spin by hand and verify clearance.",
            }
        ],
    }

    display_graph = build_display_graph(architecture)
    mechanical_pairs = {
        (edge["from"], edge["to"])
        for edge in display_graph["edges"]
        if edge["kind"] == "mechanical"
    }

    assert ("frame", "motor") in mechanical_pairs or ("motor", "frame") in mechanical_pairs
    assert ("motor", "wheel") in mechanical_pairs
    assert display_graph["diagnostics"]["structural_blockers"] == []


def test_driver_load_recovery_adds_output_edge_from_workflow_text():
    architecture = {
        "title": "Generic driven load",
        "summary": "A driver output powers an actuator load.",
        "materials": [],
        "components": [
            {"id": "driver", "label": "Driver module", "type": "Driver", "layer": "actuator", "role": "Driver phase output powers the load.", "part_id": "driver", "voltage": "12V", "interfaces": [], "pins": []},
            {"id": "load", "label": "Actuator load", "type": "Actuator", "layer": "actuator", "role": "Actuator load receives driver output.", "part_id": "load", "voltage": "12V", "interfaces": [], "pins": []},
        ],
        "connections": [],
        "workflow_steps": base_workflow(["driver", "load"], []),
    }

    display_graph = build_display_graph(architecture)

    assert any(edge["from"] == "driver" and edge["to"] == "load" and edge["kind"] == "power" for edge in display_graph["edges"])


def test_uncertainty_is_review_only_not_structural_blocker():
    issues = [
        "Validation review needed: driver current needs_datasheet.",
        "Generated text contains unresolved uncertainty or verification language.",
        "SBUS inversion / interface mode uncertainty may need verification.",
        "Exact current draw unknown; verify product page.",
        "Exact pin name inferred from module silkscreen.",
    ]

    assert blocking_issues_from(issues) == []


def test_review_only_missing_validation_requirement_does_not_block():
    architecture = {
        "title": "Review-only validation example",
        "summary": "A simple source-driver-load chain needs datasheet confirmation.",
        "materials": [
            {"id": "source", "name": "12V source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12V source", "why": "Power", "notes": "12V"},
            {"id": "driver", "name": "12V driver", "category": "Driver", "quantity": 1, "required": True, "exact_part": "12V driver", "why": "Drive load", "notes": "12V input"},
            {"id": "load", "name": "12V actuator", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "12V actuator", "why": "Output", "notes": "12V load"},
        ],
        "components": [
            {"id": "source", "label": "12V Source", "type": "Power Source", "layer": "power", "role": "Power", "part_id": "source", "voltage": "12V", "interfaces": [], "pins": []},
            {"id": "driver", "label": "Driver", "type": "Driver", "layer": "actuator", "role": "Self-contained 12V driver with a fixed internal control path.", "part_id": "driver", "voltage": "12V", "interfaces": [], "pins": [], "capabilities": ["driver", "control_input_optional"]},
            {"id": "load", "label": "Actuator", "type": "Actuator", "layer": "actuator", "role": "Load", "part_id": "load", "voltage": "12V", "interfaces": [], "pins": []},
        ],
        "connections": [
            {"id": "source_to_driver", "from": "source", "to": "driver", "label": "12V/GND driver supply", "wire_kind": "power", "kind": "resource", "from_pin": "+/-", "to_pin": "VIN/GND", "wire": "power pair"},
            {"id": "driver_to_load", "from": "driver", "to": "load", "label": "LOAD_OUTPUT +/-", "wire_kind": "power", "kind": "resource", "from_pin": "OUT+/OUT-", "to_pin": "+/-", "wire": "load power pair"},
        ],
        "workflow_steps": base_workflow(["source", "driver", "load"], ["source", "driver", "load"]),
        "validation_requirements": [
            {
                "id": "confirm_current",
                "requirement": "Confirm datasheet current rating and verify motor rotation direction before use.",
                "status": "missing",
                "reason": "Current rating needs exact datasheet and rotation verification.",
                "related_material_ids": ["driver", "load"],
                "related_component_ids": ["driver", "load"],
            }
        ],
    }

    result = apply_design_gate(wrap_architecture(architecture), validate_architecture(preprocess_architecture_for_validation(architecture)))

    assert result["architecture"]["blocked"] is False
    assert result["architecture"]["design_status"] == "needs_verification"
    assert result["architecture"]["status_label"] == "Needs verification"


def test_missing_endpoint_is_structural_and_skipped_from_display_graph():
    architecture = {
        "title": "Missing endpoint example",
        "summary": "A source connection references a nonexistent component.",
        "materials": [
            {"id": "source", "name": "12V source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12V source", "why": "Power", "notes": "12V"},
            {"id": "load", "name": "Load", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "12V load", "why": "Output", "notes": "12V"},
        ],
        "components": [
            {"id": "source", "label": "12V Source", "type": "Power Source", "layer": "power", "role": "Power", "part_id": "source", "voltage": "12V", "interfaces": [], "pins": []},
            {"id": "load", "label": "Load", "type": "Actuator", "layer": "actuator", "role": "Output", "part_id": "load", "voltage": "12V", "interfaces": [], "pins": []},
        ],
        "connections": [
            {"id": "source_to_missing", "from": "source", "to": "ghost_driver", "label": "12V", "wire_kind": "power", "kind": "resource"}
        ],
        "workflow_steps": base_workflow(["source", "load"], ["source", "load"]),
        "validation_requirements": passed_requirements(),
    }

    preprocessed = preprocess_architecture_for_validation(architecture)
    issues = validate_architecture(preprocessed)
    result = apply_design_gate(wrap_architecture(architecture), issues)
    display_graph = result["architecture"]["display_graph"]

    assert any("Connection references missing component" in issue for issue in issues)
    assert result["architecture"]["blocked"] is True
    assert result["architecture"]["display_graph"]["diagnostics"]["structural_blockers"]
    assert not any(edge["to"] == "ghost_driver" for edge in display_graph["edges"])


def test_support_tools_are_excluded_from_live_display_nodes():
    architecture = {
        "title": "Tool exclusion example",
        "summary": "A powered module uses tools only in workflow.",
        "materials": [
            {"id": "battery", "name": "12V battery", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12V battery", "why": "Power", "notes": "12V"},
            {"id": "driver", "name": "Driver", "category": "Driver", "quantity": 1, "required": True, "exact_part": "12V driver", "why": "Power stage", "notes": "12V"},
            {"id": "charger", "name": "Balance charger", "category": "Tool", "quantity": 1, "required": True, "exact_part": "Balance charger", "why": "Charge battery before use", "notes": "External tool"},
            {"id": "multimeter", "name": "Digital multimeter", "category": "Tool", "quantity": 1, "required": True, "exact_part": "Digital multimeter", "why": "Measure voltage", "notes": "External tool"},
            {"id": "soldering_iron", "name": "Soldering iron", "category": "Tool", "quantity": 1, "required": True, "exact_part": "Soldering iron", "why": "Assembly tool", "notes": "External tool"},
            {"id": "prop_balancer", "name": "Prop balancer", "category": "Tool", "quantity": 1, "required": True, "exact_part": "Generic prop balancer", "why": "Balance rotating loads before use", "notes": "External tool"},
            {"id": "locknuts", "name": "M5 locknuts and screws", "category": "Support", "quantity": 1, "required": True, "exact_part": "M5 locknut kit", "why": "Fasten assemblies", "notes": "Support hardware"},
        ],
        "components": [
            {"id": "battery", "label": "Battery", "type": "Power Source", "layer": "power", "role": "Power", "part_id": "battery", "voltage": "12V", "interfaces": [], "pins": []},
            {"id": "driver", "label": "Driver", "type": "Driver", "layer": "actuator", "role": "Power stage", "part_id": "driver", "voltage": "12V", "interfaces": [], "pins": []},
            {"id": "charger", "label": "Balance Charger", "type": "Tool", "layer": "power", "role": "External charging tool", "part_id": "charger", "voltage": "", "interfaces": [], "pins": []},
            {"id": "multimeter", "label": "Multimeter", "type": "Tool", "layer": "support", "role": "External measurement tool", "part_id": "multimeter", "voltage": "", "interfaces": [], "pins": []},
            {"id": "soldering_iron", "label": "Soldering Iron", "type": "Tool", "layer": "support", "role": "Assembly tool", "part_id": "soldering_iron", "voltage": "", "interfaces": [], "pins": []},
            {"id": "prop_balancer", "label": "Prop Balancer", "type": "Tool", "layer": "support", "role": "External balancing tool", "part_id": "prop_balancer", "voltage": "", "interfaces": [], "pins": []},
            {"id": "locknuts", "label": "M5 Locknuts", "type": "Support", "layer": "mechanical", "role": "Loose fasteners and screws", "part_id": "locknuts", "voltage": "", "interfaces": [], "pins": []},
        ],
        "connections": [
            {"id": "battery_to_driver", "from": "battery", "to": "driver", "label": "12V", "wire_kind": "power", "kind": "resource"}
        ],
        "workflow_steps": base_workflow(["battery", "driver"], ["battery", "driver", "charger", "multimeter", "soldering_iron"]),
        "validation_requirements": passed_requirements(),
    }

    result = apply_design_gate(wrap_architecture(architecture), [])
    node_ids = {node["id"] for node in result["architecture"]["display_graph"]["nodes"]}

    assert "charger" not in node_ids
    assert "multimeter" not in node_ids
    assert "soldering_iron" not in node_ids
    assert "prop_balancer" not in node_ids
    assert "locknuts" not in node_ids
    assert {"battery", "driver"}.issubset(node_ids)


def test_material_endpoint_hint_repairs_wrong_valid_component_id():
    architecture = {
        "title": "Low-current vehicle logger",
        "summary": "Vehicle battery feeds a fuse, buck regulator, and controller.",
        "materials": [
            {
                "id": "m_vehicle_battery",
                "name": "Vehicle 12V battery (external)",
                "category": "External Interface",
                "quantity": 1,
                "required": True,
                "exact_part": "Vehicle 12V battery (external vehicle power)",
                "why": "Operating power source",
                "notes": "12V nominal external source",
            },
            {
                "id": "m_fuse",
                "name": "Inline 3A automotive blade fuse",
                "category": "Power Distribution",
                "quantity": 1,
                "required": True,
                "exact_part": "Inline blade fuse holder with 3A fuse",
                "why": "Overcurrent protection",
                "notes": "Install on BAT+",
            },
            {
                "id": "m_buck",
                "name": "5V buck regulator",
                "category": "Regulator",
                "quantity": 1,
                "required": True,
                "exact_part": "12V to 5V buck regulator",
                "why": "Creates controller rail",
                "notes": "5V output",
            },
            {
                "id": "m_controller",
                "name": "Controller board",
                "category": "Controller",
                "quantity": 1,
                "required": True,
                "exact_part": "5V controller board",
                "why": "Logs data",
                "notes": "5V input",
            },
        ],
        "components": [
            {
                "id": "c_fuse",
                "label": "Inline 3A automotive fuse",
                "type": "Power Distribution",
                "layer": "power",
                "role": "Overcurrent protection",
                "part_id": "m_fuse",
                "voltage": "12V",
                "interfaces": ["IN", "OUT"],
                "pins": ["IN", "OUT"],
            },
            {
                "id": "c_buck",
                "label": "5V buck regulator",
                "type": "Regulator",
                "layer": "power",
                "role": "12V to 5V conversion",
                "part_id": "m_buck",
                "voltage": "12V in, 5V out",
                "interfaces": ["VIN", "VOUT", "GND"],
                "pins": ["VIN", "VOUT", "GND"],
            },
            {
                "id": "c_controller",
                "label": "Controller board",
                "type": "Controller",
                "layer": "compute",
                "role": "Low-current logger",
                "part_id": "m_controller",
                "voltage": "5V",
                "interfaces": ["VIN", "GND"],
                "pins": ["VIN", "GND"],
            },
        ],
        "connections": [
            {
                "id": "battery_to_fuse",
                # Deliberately wrong but valid component id from an LLM response.
                "from": "c_controller",
                "to": "c_fuse",
                "label": "BAT+ -> FUSE_IN",
                "wire_kind": "power",
                "kind": "resource",
                "from_pin": "BAT+",
                "to_pin": "IN",
                # Exact material ids identify the intended endpoints.
                "from_interface_id": "m_vehicle_battery",
                "to_interface_id": "m_fuse",
            },
            {
                "id": "fuse_to_buck",
                "from": "c_fuse",
                "to": "c_buck",
                "label": "FUSED_12V",
                "wire_kind": "power",
                "kind": "resource",
                "from_pin": "OUT",
                "to_pin": "VIN",
                "from_interface_id": "OUT",
                "to_interface_id": "VIN",
            },
            {
                "id": "buck_to_controller",
                "from": "c_buck",
                "to": "c_controller",
                "label": "5V_RAIL",
                "wire_kind": "power",
                "kind": "resource",
                "from_pin": "VOUT",
                "to_pin": "VIN",
                "from_interface_id": "VOUT",
                "to_interface_id": "VIN",
            },
        ],
        "workflow_steps": base_workflow(
            ["c_fuse", "c_buck", "c_controller"],
            ["m_vehicle_battery", "m_fuse", "m_buck", "m_controller"],
        ),
        "validation_requirements": passed_requirements(),
        "safety_notes": ["Fuse the positive input."],
        "next_steps": [],
    }

    preprocessed = preprocess_architecture_for_validation(architecture)
    source = next(
        component
        for component in preprocessed["components"]
        if component.get("part_id") == "m_vehicle_battery"
    )
    battery_edge = next(
        connection
        for connection in preprocessed["connections"]
        if connection.get("id") == "battery_to_fuse"
    )

    assert battery_edge["from"] == source["id"]
    assert battery_edge["to"] == "c_fuse"
    assert source["semantic_kind"] == "external_power_source"
    assert preprocessed.get("_endpoint_repairs")

    issues = validate_architecture(preprocessed)
    assert not any("Important component is isolated" in issue for issue in issues)
    assert not any(
        "Power path missing: the graph names a power source" in issue
        for issue in issues
    )
    assert not any("Power source missing" in issue for issue in issues)


def test_series_protection_ratings_are_not_summed_as_load_current():
    architecture = {
        "materials": [
            {"id": "battery", "name": "Vehicle 12V battery (external)", "category": "External Interface", "quantity": 1, "required": True, "exact_part": "Vehicle 12V battery", "why": "Operating source", "notes": "Low-current logger"},
            {"id": "fuse", "name": "Inline 3A automotive blade fuse", "category": "Power Distribution", "quantity": 1, "required": True, "exact_part": "3A blade fuse", "why": "Overcurrent protection", "notes": "3A rating"},
            {"id": "diode", "name": "SS34 Schottky diode 3A 40V", "category": "Passive", "quantity": 1, "required": True, "exact_part": "SS34 diode", "why": "Reverse polarity protection", "notes": "3A current rating"},
            {"id": "controller", "name": "Low-current telemetry controller", "category": "Controller", "quantity": 1, "required": True, "exact_part": "ESP32 controller", "why": "Logs telemetry", "notes": "Low-current logic"},
        ],
        "components": [],
        "connections": [],
        "workflow_steps": [],
        "validation_requirements": passed_requirements(),
    }

    warnings = validate_generic_compatibility(architecture)
    assert not any("Power source sizing incomplete" in warning for warning in warnings)
