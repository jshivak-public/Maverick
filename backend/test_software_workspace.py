import io
import json
import zipfile

from flask import Flask

from software_workspace import (
    REQUIRED_PROJECT_FILES,
    generate_project,
    propose_patch,
    software_workspace_bp,
    validate_project,
)


def rover_architecture():
    return {
        "title": "Indoor delivery rover: 20-pound payload, two-hour runtime, obstacle avoidance",
        "summary": "A 24 V differential-drive rover costing less than $1,000.",
        "architecture_revision": 7,
        "assumptions": ["Maximum speed is limited to 0.4 m/s on smooth indoor floors."],
        "components": [
            {"id": "battery", "label": "24 V 20 Ah LiFePO4 battery", "type": "Power Source", "voltage": "25.6 V nominal"},
            {"id": "controller", "label": "ESP32 rover controller", "type": "Controller"},
            {"id": "motor_driver", "label": "Dual 30 A motor driver", "type": "Driver"},
            {"id": "left_motor", "label": "Left 24 V 250 W motor", "type": "Actuator"},
            {"id": "right_motor", "label": "Right 24 V 250 W motor", "type": "Actuator"},
            {"id": "tof", "label": "VL53L1X obstacle sensor", "type": "Sensor", "quantity": 4},
        ],
        "system_map": {
            "nodes": [
                {"id": "payload", "specifications": {"payload_lb": 20}},
                {"id": "runtime", "specifications": {"runtime_hours": 2}},
            ]
        },
    }


def canonical_rover_firmware_model(architecture=None):
    architecture = architecture or rover_architecture()
    components = [item for item in architecture.get("components", []) if isinstance(item, dict)]
    nodes = [item for item in (architecture.get("system_map") or {}).get("nodes", []) if isinstance(item, dict)]

    def component_id(*terms, fallback=None):
        for component in components:
            haystack = " ".join(str(component.get(key) or "") for key in ("id", "label", "type", "role")).lower()
            if any(term in haystack for term in terms):
                return component["id"]
        return fallback or components[0]["id"]

    def component_ids(*terms):
        matches = []
        for component in components:
            haystack = " ".join(str(component.get(key) or "") for key in ("id", "label", "type", "role")).lower()
            if any(term in haystack for term in terms):
                matches.append(component["id"])
        return matches

    def node_id(term, fallback):
        for node in nodes:
            haystack = " ".join(str(node.get(key) or "") for key in ("id", "label", "kind", "summary")).lower()
            if term in haystack:
                return node["id"]
        return fallback

    controller = component_id("controller", "esp32", "computer")
    battery = component_id("battery", "power source")
    driver = component_id("motor_driver", "motor driver", "h-bridge", "smartdrive", "driver")
    sensors = component_ids("range_sensor", "distance sensor", "obstacle sensor", "tof", "lidar", "ultrasonic")
    sensor = sensors[0] if sensors else component_id("sensor")
    motors = component_ids("drive_motors", "motor")
    if not motors:
        motors = [driver]
    payload = node_id("payload", "payload")
    runtime = node_id("runtime", "runtime")
    motion_sources = list(dict.fromkeys([controller, driver, *motors, payload]))
    safety_sources = list(dict.fromkeys([battery, sensor, runtime]))

    return {
        "project_name": "indoor-delivery-rover-firmware",
        "project_type": "platformio",
        "summary": "ESP32 firmware projection for the canonical indoor delivery rover system model.",
        "target": {
            "controller_component_ids": [controller],
            "platform": "Espressif ESP32",
            "board": "esp32dev",
            "framework": "Arduino via PlatformIO",
            "validation_command": "pio run",
        },
        "modules": [
            {
                "id": "motion_control",
                "name": "Motion control",
                "purpose": "Bound speed, acceleration, and drive current for the selected motor path.",
                "source_ids": motion_sources,
                "file_paths": ["include/safety_limits.h", "src/main.cpp"],
            },
            {
                "id": "power_and_obstacle_safety",
                "name": "Power and obstacle safety",
                "purpose": "Track the selected battery and stop when the obstacle threshold is crossed.",
                "source_ids": safety_sources,
                "file_paths": ["include/hardware_config.h", "include/system_requirements.h", "src/main.cpp"],
            },
        ],
        "files": [
            {
                "path": "README.md",
                "source_ids": list(dict.fromkeys([*motion_sources, *safety_sources])),
                "content": "# Indoor delivery rover firmware\n\nCanonical ESP32/PlatformIO firmware for the committed rover system model. Verify exact board pins and sensor addresses against attached hardware evidence before flashing.\n",
            },
            {
                "path": "platformio.ini",
                "source_ids": [controller],
                "content": "[env:esp32dev]\nplatform = espressif32\nboard = esp32dev\nframework = arduino\nmonitor_speed = 115200\n",
            },
            {
                "path": "include/hardware_config.h",
                "source_ids": [controller, battery, driver, sensor],
                "content": "#pragma once\nnamespace maverick {\ninline constexpr float BATTERY_CAPACITY_AH = 20.0f;\ninline constexpr int OBSTACLE_SENSOR_COUNT = 4;\n}\n",
            },
            {
                "path": "include/system_requirements.h",
                "source_ids": [payload, runtime],
                "content": "#pragma once\nnamespace maverick {\ninline constexpr float PAYLOAD_LB = 20.0f;\ninline constexpr float TARGET_RUNTIME_HOURS = 2.0f;\ninline constexpr float PROJECT_BUDGET_USD = 1000.0f;\n}\n",
            },
            {
                "path": "include/safety_limits.h",
                "source_ids": list(dict.fromkeys([driver, *motors, sensor, payload])),
                "content": "#pragma once\nnamespace maverick {\ninline constexpr float MAX_MOTOR_CURRENT_A = 12.0f;\ninline constexpr float MAX_ACCELERATION_MPS2 = 1.2f;\ninline constexpr float MAX_SPEED_MPS = 0.4f;\ninline constexpr float MIN_OBSTACLE_DISTANCE_M = 0.44f;\n}\n",
            },
            {
                "path": "src/main.cpp",
                "source_ids": [controller, driver, sensor, battery],
                "content": "#include <Arduino.h>\n#include \"hardware_config.h\"\n#include \"safety_limits.h\"\n#include \"system_requirements.h\"\n\nvoid setup() { Serial.begin(115200); }\nvoid loop() { delay(20); }\n",
            },
        ],
        "bindings": [
            {"variable": "MAX_MOTOR_CURRENT_A", "path": "include/safety_limits.h", "value": 12, "unit": "A", "label": "Maximum motor current", "requirement": "Selected motor-driver current envelope.", "source_ids": list(dict.fromkeys([driver, *motors]))},
            {"variable": "BATTERY_CAPACITY_AH", "path": "include/hardware_config.h", "value": 20, "unit": "Ah", "label": "Battery capacity", "requirement": "Selected battery capacity for runtime.", "source_ids": [battery, runtime]},
            {"variable": "MAX_ACCELERATION_MPS2", "path": "include/safety_limits.h", "value": 1.2, "unit": "m/s^2", "label": "Maximum acceleration", "requirement": "Payload-stability limit.", "source_ids": list(dict.fromkeys([payload, *motors]))},
            {"variable": "MAX_SPEED_MPS", "path": "include/safety_limits.h", "value": 0.4, "unit": "m/s", "label": "Maximum speed", "requirement": "Indoor operating-speed limit.", "source_ids": [controller, driver]},
            {"variable": "MIN_OBSTACLE_DISTANCE_M", "path": "include/safety_limits.h", "value": 0.44, "unit": "m", "label": "Minimum obstacle distance", "requirement": "Obstacle stop threshold.", "source_ids": [sensor]},
            {"variable": "PAYLOAD_LB", "path": "include/system_requirements.h", "value": 20, "unit": "lb", "label": "Payload requirement", "requirement": "Canonical payload requirement.", "source_ids": [payload]},
            {"variable": "TARGET_RUNTIME_HOURS", "path": "include/system_requirements.h", "value": 2, "unit": "hours", "label": "Runtime requirement", "requirement": "Canonical runtime requirement.", "source_ids": [runtime]},
            {"variable": "PROJECT_BUDGET_USD", "path": "include/system_requirements.h", "value": 1000, "unit": "USD", "label": "Project budget", "requirement": "Canonical project cost ceiling.", "source_ids": [payload, runtime]},
        ],
        "assumptions": ["Exact ESP32 GPIO assignments remain blocked until board-level evidence is attached."],
        "verification_items": [
            {"id": "verify_board_pins", "message": "Verify exact motor-driver and sensor GPIO assignments before flashing.", "source_ids": [controller, driver, sensor], "blocking": True}
        ],
    }


def generated_rover_workspace():
    return generate_project(rover_architecture(), firmware_model=canonical_rover_firmware_model(rover_architecture()))


def test_generation_creates_canonical_ai_workspace_with_file_traceability():
    workspace = generated_rover_workspace()
    assert set(REQUIRED_PROJECT_FILES).issubset(workspace["files"])
    assert workspace["architecture_revision"] == 7
    assert workspace["artifact_type"] == "canonical_firmware_model"
    assert workspace["generation_mode"] == "canonical_ai"
    assert workspace["project_type"] == "platformio"
    assert workspace["target"]["controller_component_ids"] == ["controller"]
    variables = {item["variable"] for item in workspace["bindings"]}
    assert {"MAX_MOTOR_CURRENT_A", "BATTERY_CAPACITY_AH", "MAX_ACCELERATION_MPS2"}.issubset(variables)

    manifest = json.loads(workspace["files"]["maverick-system.json"])
    assert manifest["source_system_revision"] == 7
    assert manifest["artifact_type"] == "canonical_firmware_model"
    assert manifest["file_traceability"]["src/main.cpp"] == ["controller", "motor_driver", "tof", "battery"]
    assert all(manifest["file_traceability"].values())


def test_patch_agent_only_proposes_bounded_linked_constant_edits_with_reasons():
    workspace = generated_rover_workspace()
    patch = propose_patch(
        "Set max motor current to 21 A, battery capacity to 25 Ah, and acceleration to 0.7 m/s2",
        rover_architecture(),
        workspace["files"],
        workspace["bindings"],
    )
    assert patch["status"] == "proposed"
    by_variable = {item["variable"]: item for item in patch["edits"]}
    assert by_variable["MAX_MOTOR_CURRENT_A"]["after_value"] == 21
    assert by_variable["BATTERY_CAPACITY_AH"]["after_value"] == 25
    assert by_variable["MAX_ACCELERATION_MPS2"]["after_value"] == 0.7
    assert all(item["reason"] and item["requirement"] for item in patch["edits"])
    assert all(item["source_ids"] for item in patch["edits"])
    assert all(item["path"] in {"include/hardware_config.h", "include/safety_limits.h"} for item in patch["edits"])


def test_generated_project_passes_real_or_structural_syntax_validation():
    workspace = generated_rover_workspace()
    result = validate_project(workspace["files"])
    assert result["ok"] is True, result
    assert result["command"]
    assert result["mode"] in {"platformio", "c++ syntax", "structural"}


def test_download_endpoint_returns_project_zip_with_relative_tree():
    app = Flask(__name__)
    app.register_blueprint(software_workspace_bp, url_prefix="/api")
    workspace = generated_rover_workspace()
    response = app.test_client().post("/api/software/download", json={
        "project_name": "rover-firmware",
        "files": workspace["files"],
    })
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        names = set(archive.namelist())
    assert "rover-firmware/platformio.ini" in names
    assert "rover-firmware/src/main.cpp" in names
    assert "rover-firmware/maverick-system.json" in names
