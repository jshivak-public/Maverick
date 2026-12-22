from __future__ import annotations

from architecture import service
from architecture.electronic_rules import validate_power_paths


def _candidate() -> dict:
    powered = [
        ("roboclaw", "Dual motor driver", "Motor Driver", "24 V input", ["B+", "B-"]),
        ("jetson", "Jetson Orin Nano", "Single board computer", "19 V input", ["19V", "GND"]),
        ("stm32", "STM32 safety controller", "Microcontroller", "5 V input", ["5V", "GND"]),
        ("lidar", "2D LiDAR", "Sensor", "5 V input", ["5V", "GND"]),
        ("imu", "IMU", "Sensor", "5 V input", ["5V", "GND"]),
        ("ultrasonic", "Six ultrasonic sensors", "Sensor", "5 V input", ["5V", "GND"]),
        ("usb_hub", "Powered USB hub", "Communication", "5 V input", ["5V", "GND"]),
        ("front_camera", "Front camera", "Sensor", "5 V input", ["5V", "GND"]),
        ("rear_camera", "Rear camera", "Sensor", "5 V input", ["5V", "GND"]),
    ]
    components = [
        {
            "id": "battery",
            "label": "25.6 V LiFePO4 battery pack",
            "type": "Battery pack",
            "voltage": "25.6 V nominal",
            "pins": ["BAT+", "BAT-"],
            "interfaces": ["BAT+", "BAT-"],
            # Deliberately omit capabilities. Source recognition must use the
            # shared typed inference instead of trusting the model token list.
        },
        {
            "id": "charging_dock",
            "label": "Autonomous charging dock connector",
            "type": "External power source",
            "category": "external power source",
            "pins": ["DOCK+", "DOCK-"],
            "interfaces": ["DOCK+", "DOCK-"],
        },
        {
            "id": "main_distribution",
            "label": "Main protected distribution",
            "type": "Power distribution",
            "pins": ["VIN", "VOUT", "GND"],
            "interfaces": ["VIN", "VOUT", "GND"],
        },
        {
            "id": "compute_regulator",
            "label": "19 V compute regulator",
            "type": "DC-DC buck converter",
            "voltage": "18-36 V input, 19 V output",
            "pins": ["VIN+", "VIN-", "VOUT+", "VOUT-"],
            "interfaces": ["VIN+", "VIN-", "VOUT+", "VOUT-"],
            "capabilities": ["provides_power", "power_conversion", "consumes_power", "requires_positive_supply", "requires_return"],
            "power_requirements": {"requires_positive_supply": True, "requires_return": True},
        },
        {
            "id": "logic_regulator",
            "label": "5 V logic regulator",
            "type": "DC-DC buck converter",
            "voltage": "18-36 V input, 5 V output",
            "pins": ["VIN+", "VIN-", "VOUT+", "VOUT-"],
            "interfaces": ["VIN+", "VIN-", "VOUT+", "VOUT-"],
            "capabilities": ["provides_power", "power_conversion", "consumes_power", "requires_positive_supply", "requires_return"],
            "power_requirements": {"requires_positive_supply": True, "requires_return": True},
        },
    ]
    for component_id, label, kind, voltage, pins in powered:
        components.append({
            "id": component_id,
            "label": label,
            "type": kind,
            "voltage": voltage,
            "pins": pins,
            "interfaces": pins,
        })

    connections = [
        {
            "id": "dock_charge_positive",
            "from": "charging_dock",
            "to": "battery",
            "from_pin": "DOCK+",
            "to_pin": "BAT+",
            "classification": "positive_power",
            "power_conductors": ["positive"],
            "connection_scope": "charging",
            "description": "Charging lifecycle only.",
        },
        {"id": "battery_distribution", "from": "battery", "to": "main_distribution", "from_pin": "BAT+", "to_pin": "VIN", "classification": "positive_power", "power_conductors": ["positive"]},
        {"id": "distribution_compute", "from": "main_distribution", "to": "compute_regulator", "from_pin": "VOUT", "to_pin": "VIN+", "classification": "positive_power", "power_conductors": ["positive"]},
        {"id": "distribution_logic", "from": "main_distribution", "to": "logic_regulator", "from_pin": "VOUT", "to_pin": "VIN+", "classification": "positive_power", "power_conductors": ["positive"]},
        {"id": "distribution_motor", "from": "main_distribution", "to": "roboclaw", "from_pin": "VOUT", "to_pin": "B+", "classification": "positive_power", "power_conductors": ["positive"]},
        {"id": "compute_jetson", "from": "compute_regulator", "to": "jetson", "from_pin": "VOUT+", "to_pin": "19V", "classification": "positive_power", "power_conductors": ["positive"]},
    ]
    for component_id in ("stm32", "lidar", "imu", "ultrasonic", "usb_hub", "front_camera", "rear_camera"):
        connections.append({
            "id": f"logic_{component_id}",
            "from": "logic_regulator",
            "to": component_id,
            "from_pin": "VOUT+",
            "to_pin": "5V",
            "classification": "positive_power",
            "power_conductors": ["positive"],
        })

    return {
        "mode": "architecture",
        "message": "candidate",
        "questions": [],
        "architecture": {
            "title": "Indoor delivery robot",
            "materials": [],
            "components": components,
            "connections": connections,
            "workflow_steps": [],
        },
    }


def _production_architecture() -> dict:
    normalized = service.normalize_architecture_response(_candidate())
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return service.run_production_electronic_engine(prepared)


def test_charging_dock_never_replaces_onboard_battery_as_operating_source():
    normalized = service.normalize_architecture_response(_candidate())["architecture"]
    issues = validate_power_paths(normalized)
    missing = [item for item in issues if item.get("rule_id") == "POWER.MISSING_RETURN"]
    assert missing
    for issue in missing:
        source_ids = set((issue.get("evidence") or [{}])[0].get("available_source_ids") or [])
        assert "battery" in source_ids
        assert "charging_dock" not in source_ids


def test_one_deterministic_pass_closes_the_complete_shared_return_tree():
    architecture = _production_architecture()
    assert not any(
        item.get("rule_id") == "POWER.MISSING_RETURN"
        and item.get("subject_id") in {
            "roboclaw", "jetson", "stm32", "lidar", "imu", "ultrasonic",
            "usb_hub", "front_camera", "rear_camera", "compute_regulator", "logic_regulator",
        }
        for item in architecture.get("structural_blockers") or []
    )
    return_edges = [
        edge for edge in architecture.get("connections") or []
        if "return" in set(edge.get("power_conductors") or [])
    ]
    grounded_targets = {edge.get("to") for edge in return_edges if edge.get("from") == "battery"}
    assert {"roboclaw", "stm32", "lidar", "imu", "ultrasonic", "compute_regulator", "logic_regulator"} <= grounded_targets
    assert not any(edge.get("from") == "charging_dock" for edge in return_edges)


def test_many_missing_returns_are_presented_as_one_common_return_root_cause():
    from auditor import _annotate_issue_repair_groups
    issues = []
    for index, subject_id in enumerate(("roboclaw", "jetson", "stm32"), start=1):
        issues.append({
            "issue_id": f"issue_{index}",
            "rule_id": "POWER.MISSING_RETURN",
            "severity": "structural_blockers",
            "subject_id": subject_id,
            "raw_issue": {
                "evidence": [{"available_source_ids": ["charging_dock"]}],
            },
        })
    architecture = service.normalize_architecture_response(_candidate())["architecture"]
    _annotate_issue_repair_groups(issues, architecture)
    group_ids = {item.get("repair_group_id") for item in issues}
    assert len(group_ids) == 1
    assert next(iter(group_ids)).startswith("repair_group_shared_return_")
    assert all(item.get("repair_group_family") == "shared_return_domain" for item in issues)
    assert all(item.get("related_issue_count") == 3 for item in issues)
