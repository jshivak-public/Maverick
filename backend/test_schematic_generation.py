from __future__ import annotations

import json

import schematic_generation
from main import app


def architecture_fixture():
    return {
        "title": "Sensor controller",
        "components": [
            {"id": "battery", "label": "12 V battery", "type": "Power Source", "layer": "power", "pins": ["BAT+", "BAT-"]},
            {"id": "switch", "label": "Main switch", "type": "Power Distribution", "layer": "power", "pins": ["IN", "OUT"]},
            {"id": "buck", "label": "5 V regulator", "type": "Regulator", "layer": "power", "pins": ["VIN", "GND", "VOUT"]},
            {"id": "controller", "label": "Controller", "type": "Controller", "layer": "compute", "pins": ["5V", "GND", "SDA", "SCL"]},
            {"id": "sensor", "label": "I2C sensor", "type": "Sensor", "layer": "sensor", "pins": ["VCC", "GND", "SDA", "SCL"]},
            {"id": "chassis", "label": "Chassis", "type": "Mechanical Structure", "layer": "mechanical", "pins": ["MOUNT"]},
        ],
        "connections": [
            {"id": "battery_switch", "from": "battery", "to": "switch", "from_pin": "BAT+", "to_pin": "IN", "label": "VBAT", "kind": "power"},
            {"id": "switch_buck", "from": "switch", "to": "buck", "from_pin": "OUT", "to_pin": "VIN", "label": "12V_SW", "kind": "power"},
            {"id": "battery_buck_gnd", "from": "battery", "to": "buck", "from_pin": "BAT-", "to_pin": "GND", "label": "GND", "kind": "power"},
            {"id": "buck_controller", "from": "buck", "to": "controller", "from_pin": "VOUT", "to_pin": "5V", "label": "5V", "kind": "power"},
            {"id": "battery_controller_gnd", "from": "battery", "to": "controller", "from_pin": "BAT-", "to_pin": "GND", "label": "GND", "kind": "power"},
            {"id": "buck_sensor", "from": "buck", "to": "sensor", "from_pin": "VOUT", "to_pin": "VCC", "label": "5V", "kind": "power"},
            {"id": "battery_sensor_gnd", "from": "battery", "to": "sensor", "from_pin": "BAT-", "to_pin": "GND", "label": "GND", "kind": "power"},
            {"id": "i2c_sda", "from": "controller", "to": "sensor", "from_pin": "SDA", "to_pin": "SDA", "label": "SDA", "kind": "data"},
            {"id": "i2c_scl", "from": "controller", "to": "sensor", "from_pin": "SCL", "to_pin": "SCL", "label": "SCL", "kind": "data"},
        ],
    }


def model_plan():
    return {
        "schema_version": "1.0",
        "title": "AI schematic",
        "parts": [
            {"id": "battery", "source_component_ids": ["battery"], "symbol_type": "blank_ic"},
            {"id": "switch", "source_component_ids": ["switch"], "symbol_type": "switch"},
            {"id": "buck", "source_component_ids": ["buck"], "symbol_type": "blank_ic"},
            {"id": "controller", "source_component_ids": ["controller"], "symbol_type": "blank_ic"},
            {"id": "sensor", "source_component_ids": ["sensor"], "symbol_type": "blank_ic"},
            {
                "id": "c_controller",
                "source_component_ids": [],
                "source_kind": "ai_support_network",
                "support_kind": "decoupling",
                "symbol_type": "capacitor",
                "label": "100 nF",
                "value": "100 nF provisional",
                "evidence_basis": "The controller is an active device with explicit 5V and GND pins; verify module-local bypassing.",
                "assumption": True,
            },
            {
                "id": "r_sda",
                "source_component_ids": [],
                "source_kind": "ai_support_network",
                "support_kind": "pullup",
                "symbol_type": "resistor",
                "label": "4.7 kOhm",
                "value": "4.7 kOhm provisional",
                "evidence_basis": "I2C is open-drain and the architecture does not confirm module pull-ups.",
                "assumption": True,
            },
        ],
        "nets": [
            {
                "id": "five_volt",
                "label": "5V",
                "net_class": "REGULATED_POWER",
                "endpoints": [
                    {"part_id": "buck", "pin": "VOUT"},
                    {"part_id": "controller", "pin": "5V"},
                    {"part_id": "sensor", "pin": "VCC"},
                    {"part_id": "c_controller", "pin": "A"},
                    {"part_id": "r_sda", "pin": "A"},
                ],
                "source_connection_ids": ["buck_controller", "buck_sensor"],
            },
            {
                "id": "ground",
                "label": "GND",
                "net_class": "GND",
                "endpoints": [
                    {"part_id": "battery", "pin": "BAT-"},
                    {"part_id": "buck", "pin": "GND"},
                    {"part_id": "controller", "pin": "GND"},
                    {"part_id": "sensor", "pin": "GND"},
                    {"part_id": "c_controller", "pin": "B"},
                ],
                "source_connection_ids": ["battery_buck_gnd", "battery_controller_gnd", "battery_sensor_gnd"],
            },
            {
                "id": "sda",
                "label": "SDA",
                "net_class": "I2C",
                "endpoints": [
                    {"part_id": "controller", "pin": "SDA"},
                    {"part_id": "sensor", "pin": "SDA"},
                    {"part_id": "r_sda", "pin": "B"},
                ],
                "source_connection_ids": ["i2c_sda"],
            },
        ],
        "support_decisions": [
            {"kind": "pullup", "target_ids": ["controller", "sensor"], "decision": "Add provisional SDA pull-up", "rationale": "Module pull-ups are not confirmed", "confidence": 0.75, "verification_required": True}
        ],
        "unresolved_questions": ["Confirm whether the sensor module already includes I2C pull-ups."],
    }



def test_optical_and_fiducial_relationships_never_become_conductive_nets():
    relationship = {
        "kind": "signal",
        "label": "FIDUCIAL_VISIBILITY",
        "from_pin": "tag face",
        "to_pin": "lens field",
        "description": "Installed marker is visible in the camera field of view.",
    }
    assert schematic_generation._connection_is_conductive(relationship) is False
    assert schematic_generation._connection_is_conductive({
        "kind": "data",
        "label": "CAMERA_UART",
        "from_pin": "TX",
        "to_pin": "RX",
    }) is True

def endpoints(plan, net_id):
    net = next(item for item in plan["nets"] if item["id"] == net_id)
    return {(item["part_id"], item["pin"]) for item in net["endpoints"]}


def test_normalization_preserves_real_sources_and_ai_support_networks():
    plan = schematic_generation.normalize_schematic_plan(model_plan(), architecture_fixture())
    assert "chassis" not in {part["id"] for part in plan["parts"]}
    assert {"battery", "switch", "buck", "controller", "sensor", "c_controller", "r_sda"}.issubset({part["id"] for part in plan["parts"]})
    assert ("battery", "BAT+") in endpoints(plan, "arch_battery_switch")
    assert ("switch", "IN") in endpoints(plan, "arch_battery_switch")
    assert ("controller", "5V") in endpoints(plan, "five_volt")
    assert ("c_controller", "A") in endpoints(plan, "five_volt")
    assert ("c_controller", "B") in endpoints(plan, "ground")
    assert ("r_sda", "B") in endpoints(plan, "sda")
    assert plan["diagnostics"]["unconnected_parts"] == []


def test_shared_source_pin_branches_merge_into_one_electrical_net():
    raw = model_plan()
    raw["nets"] = []
    plan = schematic_generation.normalize_schematic_plan(raw, architecture_fixture())
    ground_nets = [net for net in plan["nets"] if any(endpoint["part_id"] == "battery" and endpoint["pin"] == "BAT-" for endpoint in net["endpoints"])]
    assert len(ground_nets) == 1
    ground_endpoints = {(endpoint["part_id"], endpoint["pin"]) for endpoint in ground_nets[0]["endpoints"]}
    assert {("buck", "GND"), ("controller", "GND"), ("sensor", "GND")}.issubset(ground_endpoints)


def test_generation_stream_returns_normalized_plan(monkeypatch):
    monkeypatch.setattr(schematic_generation, "call_llm_json", lambda **_: {"verdict": "pass", "summary": "Compiled circuit is complete.", "blocking_issues": [], "operation_ids": [], "remaining_advisories": []})
    client = app.test_client()
    response = client.post("/api/schematic/generate/stream", json={"architecture": architecture_fixture(), "user_request": "Create schematic"})
    assert response.status_code == 200
    packets = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
    final = next(packet for packet in packets if packet.get("type") == "final")
    assert final["data"]["schematic_plan"]["generation_mode"] == "deterministic_architecture_compiler"
    assert len(final["data"]["schematic_plan"]["parts"]) == 5
    assert final["data"]["compiler_review"]["zero_memory_reviewer"] is True
    assert any(packet.get("type") == "progress" and packet.get("event", {}).get("id") == "compile_power_domains" for packet in packets)
    assert any(packet.get("type") == "progress" and packet.get("event", {}).get("id") == "independent_review" for packet in packets)


def test_support_parts_accept_numeric_pin_aliases():
    raw = model_plan()
    raw["nets"][0]["endpoints"][-2]["pin"] = "1"
    raw["nets"][1]["endpoints"][-1]["pin"] = "2"
    raw["nets"][0]["endpoints"][-1]["pin"] = "1"
    raw["nets"][2]["endpoints"][-1]["pin"] = "2"
    plan = schematic_generation.normalize_schematic_plan(raw, architecture_fixture())
    assert ("c_controller", "A") in endpoints(plan, "five_volt")
    assert ("c_controller", "B") in endpoints(plan, "ground")
    assert ("r_sda", "A") in endpoints(plan, "five_volt")
    assert ("r_sda", "B") in endpoints(plan, "sda")


def test_ai_replanned_endpoint_is_not_bypassed_by_architecture_fallback():
    raw = model_plan()
    raw["parts"].append({
        "id": "r_series",
        "source_component_ids": [],
        "source_kind": "ai_support_network",
        "support_kind": "series_resistor",
        "symbol_type": "resistor",
        "label": "Series resistor",
        "evidence_basis": "The agent selected a bounded series element for this signal path.",
    })
    raw["nets"] = [
        {
            "id": "sda_controller_side",
            "label": "SDA controller side",
            "net_class": "I2C",
            "endpoints": [
                {"part_id": "controller", "pin": "SDA"},
                {"part_id": "r_series", "pin": "A"},
            ],
        },
        {
            "id": "sda_sensor_side",
            "label": "SDA sensor side",
            "net_class": "I2C",
            "endpoints": [
                {"part_id": "r_series", "pin": "B"},
                {"part_id": "sensor", "pin": "SDA"},
            ],
            "source_connection_ids": ["i2c_sda"],
        },
    ]
    plan = schematic_generation.normalize_schematic_plan(raw, architecture_fixture())
    assert not any(net["id"] == "arch_i2c_sda" for net in plan["nets"])
    assert not any(
        {("controller", "SDA"), ("sensor", "SDA")}.issubset({(ep["part_id"], ep["pin"]) for ep in net["endpoints"]})
        for net in plan["nets"]
    )


def test_generation_repairs_incomplete_ai_plan_before_commit(monkeypatch):
    monkeypatch.setenv("SCHEMATIC_GENERATION_MODE", "legacy_ai")
    incomplete = model_plan()
    for net in incomplete["nets"]:
        net["source_connection_ids"] = []
        if net["id"] == "ground":
            net["endpoints"] = [endpoint for endpoint in net["endpoints"] if endpoint["part_id"] != "battery"]
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["purpose"])
        return incomplete if len(calls) == 1 else model_plan()

    monkeypatch.setattr(schematic_generation, "call_llm_json", fake_call)
    client = app.test_client()
    response = client.post("/api/schematic/generate/stream", json={"architecture": architecture_fixture(), "user_request": "Create schematic"})
    packets = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
    final = next(packet for packet in packets if packet.get("type") == "final")
    assert calls == ["schematic_generation", "schematic_generation_repair_1"]
    assert final["data"]["schematic_plan"]["diagnostics"]["repair_attempted"] is True
    assert any(packet.get("type") == "progress" and packet.get("event", {}).get("id") == "repair_plan_1" for packet in packets)


def test_grouped_quantity_expands_to_distinct_physical_instances():
    architecture = {
        "title": "Dual motor drive",
        "components": [
            {"id": "driver", "label": "Dual H bridge", "type": "Driver", "layer": "actuator", "pins": ["M1A", "M1B", "M2A", "M2B"]},
            {"id": "motors", "label": "Drive motors", "type": "Actuator", "layer": "actuator", "quantity": 2, "pins": ["M+", "M-"]},
        ],
        "connections": [],
    }
    raw = {
        "parts": [
            {"id": "driver", "source_component_ids": ["driver"]},
            {"id": "motors_left", "source_component_ids": ["motors"], "label": "Left motor"},
            {"id": "motors_right", "source_component_ids": ["motors"], "label": "Right motor"},
        ],
        "nets": [
            {"id": "left_a", "endpoints": [{"part_id": "driver", "pin": "M1A"}, {"part_id": "motors_left", "pin": "M+"}]},
            {"id": "left_b", "endpoints": [{"part_id": "driver", "pin": "M1B"}, {"part_id": "motors_left", "pin": "M-"}]},
            {"id": "right_a", "endpoints": [{"part_id": "driver", "pin": "M2A"}, {"part_id": "motors_right", "pin": "M+"}]},
            {"id": "right_b", "endpoints": [{"part_id": "driver", "pin": "M2B"}, {"part_id": "motors_right", "pin": "M-"}]},
        ],
    }
    plan = schematic_generation.normalize_schematic_plan(raw, architecture)
    ids = {part["id"] for part in plan["parts"]}
    assert {"motors_1", "motors_2"}.issubset(ids)
    assert {item["alias"]: item["physical_id"] for item in plan["diagnostics"]["quantity_aliases"]} == {
        "motors_left": "motors_1",
        "motors_right": "motors_2",
    }
    incident = {part_id: 0 for part_id in ("motors_1", "motors_2")}
    for net in plan["nets"]:
        for endpoint in net["endpoints"]:
            if endpoint["part_id"] in incident:
                incident[endpoint["part_id"]] += 1
    assert incident == {"motors_1": 2, "motors_2": 2}
    assert not plan["diagnostics"]["unconnected_parts"]


def test_external_setup_laptop_is_not_required_in_schematic():
    architecture = architecture_fixture()
    architecture["components"].append({
        "id": "laptop",
        "label": "Setup laptop",
        "type": "External Interface",
        "layer": "compute",
        "role": "External development and service interface",
        "pins": ["USB"],
    })
    plan = schematic_generation.normalize_schematic_plan(model_plan(), architecture)
    assert "laptop" not in {part["id"] for part in plan["parts"]}


def test_generation_returns_partial_plan_and_architecture_proposals_instead_of_error(monkeypatch):
    incomplete = model_plan()
    incomplete["nets"] = [
        {
            "id": "partial_power",
            "label": "5V",
            "net_class": "REGULATED_POWER",
            "endpoints": [{"part_id": "buck", "pin": "VOUT"}, {"part_id": "controller", "pin": "5V"}],
        }
    ]
    incomplete["generation_status"] = "partial"
    incomplete["architecture_change_proposals"] = [{
        "id": "clarify_switch_return",
        "title": "Clarify the switch return path",
        "summary": "Expose the exact return pin and connection.",
        "affected_component_ids": ["switch"],
        "suggested_changes": [{"target_id": "switch", "action": "Add the missing return connection."}],
        "blocker_codes": ["CORE_PATH_INCOMPLETE"],
    }]
    monkeypatch.setattr(schematic_generation, "call_llm_json", lambda **_: incomplete)
    client = app.test_client()
    response = client.post("/api/schematic/generate/stream", json={"architecture": architecture_fixture(), "user_request": "Create schematic"})
    packets = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
    assert not any(packet.get("type") == "error" for packet in packets)
    final = next(packet for packet in packets if packet.get("type") == "final")
    assert final["data"]["status"] == "partial"
    assert final["data"]["can_commit"] is True
    assert final["data"]["architecture_change_proposals"]



def test_connection_asserted_usb_subpins_are_grounded_without_freeform_invention():
    architecture = {
        "title": "USB lidar device",
        "components": [
            {"id": "buck", "label": "5 V buck", "type": "Regulator", "layer": "power", "pins": ["VOUT+", "VOUT-"]},
            {"id": "pi", "label": "Raspberry Pi", "type": "Computer", "layer": "compute", "pins": ["USB 2.0", "5V", "GND"]},
            {"id": "lidar", "label": "RPLIDAR A1M8-R6", "type": "Sensor", "layer": "sensor", "pins": ["USB Type-A cable"]},
        ],
        "connections": [
            {"id": "lidar_vbus", "from": "buck", "to": "lidar", "from_pin": "VOUT+", "to_pin": "USB Type-A cable VBUS", "kind": "power", "label": "5V_LOGIC"},
            {"id": "lidar_gnd", "from": "buck", "to": "lidar", "from_pin": "VOUT-", "to_pin": "USB Type-A cable GND", "kind": "power", "label": "GND_COMMON"},
            {"id": "lidar_usb", "from": "pi", "to": "lidar", "from_pin": "USB 2.0", "to_pin": "USB Type-A cable", "kind": "data", "label": "USB_LIDAR"},
        ],
    }
    raw = {
        "parts": [
            {"id": "buck", "source_component_ids": ["buck"]},
            {"id": "pi", "source_component_ids": ["pi"]},
            {"id": "lidar", "source_component_ids": ["lidar"]},
        ],
        "nets": [
            {"id": "five", "net_class": "REGULATED_POWER", "endpoints": [{"part_id": "buck", "pin": "VOUT+"}, {"part_id": "lidar", "pin": "USB Type-A cable VBUS"}]},
            {"id": "gnd", "net_class": "GND", "endpoints": [{"part_id": "buck", "pin": "VOUT-"}, {"part_id": "lidar", "pin": "USB Type-A cable GND"}]},
            {"id": "usb", "net_class": "DIGITAL", "endpoints": [{"part_id": "pi", "pin": "USB 2.0"}, {"part_id": "lidar", "pin": "USB Type-A cable"}]},
        ],
    }
    plan = schematic_generation.normalize_schematic_plan(raw, architecture)
    lidar = next(part for part in plan["parts"] if part["id"] == "lidar")
    labels = {pin["label"] for pin in lidar["pins"]}
    assert {"USB Type-A cable", "USB Type-A cable VBUS", "USB Type-A cable GND"}.issubset(labels)
    assert "lidar" not in plan["diagnostics"]["unconnected_parts"]
    assert not schematic_generation._semantic_plan_issues(plan)


def test_unresolved_unconnected_component_is_omitted_from_drawable_partial_plan(monkeypatch):
    monkeypatch.setenv("SCHEMATIC_GENERATION_MODE", "legacy_ai")
    architecture = architecture_fixture()
    architecture["components"].append({
        "id": "orphan_sensor",
        "label": "Unspecified auxiliary sensor",
        "type": "Sensor",
        "layer": "sensor",
        "pins": ["5V", "GND", "OUT"],
    })
    raw = model_plan()
    raw["parts"].append({"id": "orphan_sensor", "source_component_ids": ["orphan_sensor"], "label": "Unspecified auxiliary sensor"})
    monkeypatch.setattr(schematic_generation, "call_llm_json", lambda **_: raw)
    client = app.test_client()
    response = client.post("/api/schematic/generate/stream", json={"architecture": architecture, "user_request": "Create schematic"})
    packets = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
    final = next(packet for packet in packets if packet.get("type") == "final")["data"]
    assert final["status"] == "partial"
    assert final["can_commit"] is True
    assert not any(part["id"] == "orphan_sensor" for part in final["schematic_plan"]["parts"])
    assert any(item["id"] == "orphan_sensor" for item in final["schematic_plan"]["diagnostics"]["omitted_unconnected_parts"])
    assert "floating symbols" in final["message"]


def test_generation_uses_multiple_review_passes_until_issue_count_improves(monkeypatch):
    monkeypatch.setenv("SCHEMATIC_GENERATION_MODE", "legacy_ai")
    architecture = architecture_fixture()
    architecture["components"].append({
        "id": "orphan_sensor",
        "label": "Auxiliary powered sensor",
        "type": "Sensor",
        "layer": "sensor",
        "pins": ["5V", "GND", "OUT"],
    })
    initial = model_plan()
    initial["parts"].append({"id": "orphan_sensor", "source_component_ids": ["orphan_sensor"]})
    second = model_plan()
    second["parts"].append({"id": "orphan_sensor", "source_component_ids": ["orphan_sensor"]})
    second["nets"][0]["endpoints"].append({"part_id": "orphan_sensor", "pin": "5V"})
    final_plan = model_plan()
    final_plan["parts"].append({"id": "orphan_sensor", "source_component_ids": ["orphan_sensor"]})
    final_plan["nets"][0]["endpoints"].append({"part_id": "orphan_sensor", "pin": "5V"})
    final_plan["nets"][1]["endpoints"].append({"part_id": "orphan_sensor", "pin": "GND"})
    final_plan["nets"].append({
        "id": "orphan_signal",
        "label": "AUX_OUT",
        "net_class": "DIGITAL",
        "endpoints": [{"part_id": "orphan_sensor", "pin": "OUT"}, {"part_id": "controller", "pin": "SCL"}],
    })
    responses = iter([initial, second, final_plan])
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["purpose"])
        return next(responses)

    monkeypatch.setenv("SCHEMATIC_GENERATION_MAX_REPAIR_PASSES", "3")
    monkeypatch.setattr(schematic_generation, "call_llm_json", fake_call)
    client = app.test_client()
    response = client.post("/api/schematic/generate/stream", json={"architecture": architecture, "user_request": "Create schematic"})
    packets = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
    final = next(packet for packet in packets if packet.get("type") == "final")["data"]
    assert calls == ["schematic_generation", "schematic_generation_repair_1", "schematic_generation_repair_2"]
    assert final["status"] in {"complete", "partial"}
    assert final["schematic_plan"]["diagnostics"]["repair_history"][-1]["after_issue_count"] == 0
    assert final["blockers"] == []


def test_semantic_completeness_does_not_treat_driver_references_as_driver_identity():
    architecture = {
        "title": "Controller and motor driver",
        "components": [
            {"id": "power_bus", "label": "12V distribution", "type": "Power Distribution", "layer": "power", "role": "Distributes power to driver", "pins": ["12V"]},
            {"id": "controller", "label": "ESP32 controller", "type": "Controller", "layer": "compute", "role": "Commands motor driver", "pins": ["5V", "GND", "TX"]},
            {"id": "driver", "label": "Dual motor driver", "type": "Driver", "layer": "actuator", "pins": ["VIN", "GND", "S1", "M1A", "M1B"]},
            {"id": "motor", "label": "Motor", "type": "Actuator", "layer": "actuator", "pins": ["M+", "M-"]},
        ],
        "connections": [],
    }
    raw = {
        "parts": [{"id": item["id"], "source_component_ids": [item["id"]]} for item in architecture["components"]],
        "nets": [
            {"id": "power", "net_class": "POWER", "endpoints": [{"part_id": "power_bus", "pin": "12V"}, {"part_id": "driver", "pin": "VIN"}]},
            {"id": "control", "net_class": "UART", "endpoints": [{"part_id": "controller", "pin": "TX"}, {"part_id": "driver", "pin": "S1"}]},
            {"id": "out_a", "net_class": "MOTOR_OUTPUT", "endpoints": [{"part_id": "driver", "pin": "M1A"}, {"part_id": "motor", "pin": "M+"}]},
            {"id": "out_b", "net_class": "MOTOR_OUTPUT", "endpoints": [{"part_id": "driver", "pin": "M1B"}, {"part_id": "motor", "pin": "M-"}]},
        ],
    }
    plan = schematic_generation.normalize_schematic_plan(raw, architecture)
    issues = schematic_generation._semantic_plan_issues(plan)
    assert not [issue for issue in issues if issue.get("code") == "DRIVER_LOAD_PATH_MISSING"]


def test_unique_explicit_controller_return_is_completed_on_existing_common_ground():
    architecture = {
        "title": "Arduino rover controller",
        "components": [
            {"id": "battery", "label": "24 V battery", "type": "Power Source", "layer": "power", "pins": ["B+", "B-"]},
            {"id": "buck", "label": "5.1 V logic buck", "type": "Regulator", "layer": "power", "pins": ["VIN+", "VIN-", "VOUT+", "VOUT-"]},
            {"id": "arduino", "label": "Arduino Uno real-time motor controller", "type": "Controller", "layer": "compute", "pins": ["5V", "GND", "TX", "RX", "PWM_L", "PWM_R"]},
        ],
        "connections": [
            {"id": "battery_buck_positive", "from": "battery", "to": "buck", "from_pin": "B+", "to_pin": "VIN+", "kind": "power"},
            {"id": "battery_buck_ground", "from": "battery", "to": "buck", "from_pin": "B-", "to_pin": "VIN-", "kind": "power", "label": "GND_COMMON"},
            {"id": "buck_arduino_positive", "from": "buck", "to": "arduino", "from_pin": "VOUT+", "to_pin": "5V", "kind": "power", "label": "5V_LOGIC"},
        ],
    }
    raw = {
        "parts": [
            {"id": "battery", "source_component_ids": ["battery"]},
            {"id": "buck", "source_component_ids": ["buck"]},
            {"id": "arduino", "source_component_ids": ["arduino"]},
        ],
        "nets": [
            {"id": "logic_5v", "net_class": "REGULATED_POWER", "endpoints": [{"part_id": "buck", "pin": "VOUT+"}, {"part_id": "arduino", "pin": "5V"}]},
            {"id": "common_ground", "label": "GND_COMMON", "net_class": "GND", "endpoints": [{"part_id": "battery", "pin": "B-"}, {"part_id": "buck", "pin": "VIN-"}, {"part_id": "buck", "pin": "VOUT-"}]},
        ],
    }
    plan = schematic_generation.normalize_schematic_plan(raw, architecture)
    ground = next(net for net in plan["nets"] if net["id"] == "common_ground")
    assert ("arduino", "GND") in {(endpoint["part_id"], endpoint["pin"]) for endpoint in ground["endpoints"]}
    assert plan["diagnostics"]["auto_completed_return_paths"] == [{
        "part_id": "arduino",
        "pin": "GND",
        "net_id": "common_ground",
        "reason": "unique_explicit_return_to_existing_common_ground",
    }]
    assert not any(issue.get("code") == "RETURN_INPUT_UNCONNECTED" and issue.get("part_id") == "arduino" for issue in schematic_generation._semantic_plan_issues(plan))


def test_single_grouped_plan_part_distributes_endpoints_to_physical_instances():
    architecture = {
        "title": "Dual external ports",
        "components": [
            {"id": "hub", "label": "Diversity hub", "type": "Communication", "layer": "communication", "pins": ["PORT-A", "PORT-B"]},
            {"id": "port_pair", "label": "External port pair", "type": "Communication", "layer": "communication", "quantity": 2, "pins": ["PORT-A plug", "PORT-B plug"]},
        ],
        "connections": [
            {"id": "hub_port_a", "from": "port_pair", "to": "hub", "from_pin": "PORT-A plug", "to_pin": "PORT-A", "kind": "signal"},
            {"id": "hub_port_b", "from": "port_pair", "to": "hub", "from_pin": "PORT-B plug", "to_pin": "PORT-B", "kind": "signal"},
        ],
    }
    raw = {
        "parts": [
            {"id": "hub", "source_component_ids": ["hub"]},
            {"id": "port_pair", "source_component_ids": ["port_pair"]},
        ],
        "nets": [
            {
                "id": "port_a",
                "endpoints": [{"part_id": "port_pair", "pin": "PORT-A plug"}, {"part_id": "hub", "pin": "PORT-A"}],
                "source_connection_ids": ["hub_port_a"],
            },
            {
                "id": "port_b",
                "endpoints": [{"part_id": "port_pair", "pin": "PORT-B plug"}, {"part_id": "hub", "pin": "PORT-B"}],
                "source_connection_ids": ["hub_port_b"],
            },
        ],
    }

    plan = schematic_generation.normalize_schematic_plan(raw, architecture)
    pair_parts = [part["id"] for part in plan["parts"] if part.get("source_component_ids") == ["port_pair"]]
    assert len(pair_parts) == 2
    connected_pair_parts = {
        endpoint["part_id"]
        for net in plan["nets"]
        for endpoint in net["endpoints"]
        if endpoint["part_id"] in pair_parts
    }
    assert connected_pair_parts == set(pair_parts)
    assert not plan["diagnostics"]["unconnected_parts"]
    assert len(plan["diagnostics"]["grouped_endpoint_remaps"]) == 2


def test_optional_agent_architecture_suggestion_does_not_downgrade_complete_plan(monkeypatch):
    monkeypatch.setenv("SCHEMATIC_GENERATION_MODE", "legacy_ai")
    raw = model_plan()
    raw["generation_status"] = "needs_architecture_changes"
    raw["architecture_change_proposals"] = [{
        "id": "optional_extra_protection",
        "title": "Consider optional extra protection",
        "summary": "Add an optional series protection device if the deployment requires one.",
        "affected_component_ids": ["battery"],
        "blocker_codes": ["OPTIONAL_PROTECTION_NOT_SPECIFIED"],
        "user_decision_required": True,
    }]
    monkeypatch.setattr(schematic_generation, "call_llm_json", lambda **_: raw)
    monkeypatch.setattr(schematic_generation, "architecture_blockers_for_schematic", lambda _: [])

    response = app.test_client().post(
        "/api/schematic/generate/stream",
        json={"architecture": architecture_fixture(), "user_request": "Create schematic"},
    )
    packets = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
    final = next(packet for packet in packets if packet.get("type") == "final")["data"]

    assert final["status"] == "complete"
    assert final["architecture_change_proposals"] == []
    assert final["schematic_plan"]["diagnostics"]["nonblocking_agent_suggestions"]


def test_polarized_passive_aliases_bind_to_declared_plus_minus_terminals():
    component = {
        "id": "bulk_cap",
        "label": "Bulk capacitor",
        "type": "Passive",
        "pins": [
            {"number": "+", "label": "+"},
            {"number": "-", "label": "-"},
        ],
    }
    pins = schematic_generation._augment_component_pins_from_connections(
        component,
        ["POSITIVE", "GND"],
    )
    assert len(pins) == 2
    assert "POSITIVE" in pins[0]["aliases"]
    assert "GND" in pins[1]["aliases"]
