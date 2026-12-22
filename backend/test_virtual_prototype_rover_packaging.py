from __future__ import annotations

from copy import deepcopy

from architecture.virtual_prototype import derive_virtual_prototype, validate_virtual_prototype


def rover_packaging_architecture() -> dict:
    components = [
        {"id": "chassis", "label": "Indoor rover chassis", "type": "Mechanical Structure", "layer": "mechanical"},
        {"id": "service_deck", "label": "Electronics service mounting deck", "type": "Mechanical Structure", "layer": "mechanical"},
        {"id": "battery", "label": "24 V traction battery pack", "type": "Power Source", "layer": "power"},
        {"id": "left_driver", "label": "Left dual motor driver", "type": "Driver", "layer": "power"},
        {"id": "right_driver", "label": "Right dual motor driver", "type": "Driver", "layer": "power"},
        {"id": "controller", "label": "STM32F405 motion controller", "type": "Controller", "layer": "compute"},
        {"id": "watchdog", "label": "Independent safety watchdog", "type": "Controller", "layer": "safety"},
        {"id": "main_fuse", "label": "Main DC fuse", "type": "Passive", "layer": "power"},
        {"id": "distribution", "label": "Switched fused 24 V distribution", "type": "Power Distribution", "layer": "power"},
        {"id": "estop", "label": "Emergency-stop mushroom switch", "type": "Safety Input", "layer": "safety"},
        {"id": "front_sensor_rail", "label": "Front sensor calibration datum rail", "type": "Mechanical Structure", "layer": "mechanical"},
        {"id": "left_sensor_rail", "label": "Left-side sensor calibration datum rail", "type": "Mechanical Structure", "layer": "mechanical"},
        {"id": "right_sensor_rail", "label": "Right-side sensor calibration datum rail", "type": "Mechanical Structure", "layer": "mechanical"},
        {"id": "front_left_tof", "label": "Front-left ToF sensor", "type": "Sensor", "layer": "sensor"},
        {"id": "front_right_tof", "label": "Front-right ToF sensor", "type": "Sensor", "layer": "sensor"},
        {"id": "left_side_tof", "label": "Left-side clearance ToF sensor", "type": "Sensor", "layer": "sensor"},
        {"id": "right_side_tof", "label": "Right-side clearance ToF sensor", "type": "Sensor", "layer": "sensor"},
        {"id": "camera", "label": "Front AprilTag fiducial camera", "type": "Sensor", "layer": "sensor"},
        {"id": "external_supervisor", "label": "External route supervisor workstation", "type": "External Interface", "layer": "compute"},
    ]
    for station, label in (
        ("front_left", "Left-front"),
        ("rear_left", "Left-rear"),
        ("front_right", "Right-front"),
        ("rear_right", "Right-rear"),
    ):
        components.extend([
            {"id": f"motor_{station}", "label": f"{label} 24 V encoder gearmotor", "type": "Actuator", "layer": "actuator"},
            {"id": f"wheel_{station}", "label": f"{label} drive wheel", "type": "Mechanical Load", "layer": "mechanical"},
            {"id": f"bracket_{station}", "label": f"{label} motor mounting bracket", "type": "Mechanical Structure", "layer": "mechanical"},
        ])
    return {
        "title": "Indoor delivery rover physical packaging baseline",
        "summary": "Four-wheel indoor rover with supported electronics and sensor datums.",
        "materials": [],
        "components": components,
        "system_map": {"nodes": [], "relationships": []},
    }


def by_source(prototype: dict) -> dict[str, dict]:
    return {
        source_id: part
        for part in prototype["parts"]
        for source_id in part.get("source_component_ids", [])
    }


def test_rover_packaging_compiler_enforces_support_stations_and_sensor_datums():
    architecture = rover_packaging_architecture()
    prototype = derive_virtual_prototype(architecture)
    parts = by_source(prototype)

    assert "external_supervisor" not in parts
    assert parts["service_deck"]["metadata"]["visual_profile"] == "service_deck"
    assert parts["battery"]["parent_id"] == parts["service_deck"]["id"]
    assert parts["controller"]["parent_id"] == "prototype_derived_logic_service_deck"
    assert parts["estop"]["metadata"]["visual_profile"] == "emergency_stop"

    for station in ("front_left", "rear_left", "front_right", "rear_right"):
        motor = parts[f"motor_{station}"]
        wheel = parts[f"wheel_{station}"]
        bracket = parts[f"bracket_{station}"]
        assert wheel["parent_id"] == motor["id"]
        assert bracket["metadata"]["supports_motor_station"] == station
        assert bracket["transform"]["position"]["x"] == motor["transform"]["position"]["x"]
        assert bracket["transform"]["position"]["z"] == motor["transform"]["position"]["z"]

    assert parts["front_left_tof"]["parent_id"] == parts["front_sensor_rail"]["id"]
    assert parts["front_right_tof"]["parent_id"] == parts["front_sensor_rail"]["id"]
    assert parts["camera"]["parent_id"] == parts["front_sensor_rail"]["id"]
    assert parts["left_side_tof"]["parent_id"] == parts["left_sensor_rail"]["id"]
    assert parts["right_side_tof"]["parent_id"] == parts["right_sensor_rail"]["id"]

    validation = validate_virtual_prototype(prototype, architecture=architecture)
    assert validation["valid"] is True, validation["errors"]


def test_rover_validator_rejects_bracket_support_and_sensor_datum_regressions():
    architecture = rover_packaging_architecture()
    prototype = derive_virtual_prototype(architecture)
    parts = by_source(prototype)

    broken = deepcopy(prototype)
    broken_parts = by_source(broken)
    broken_parts["bracket_rear_left"]["transform"]["position"]["x"] += 140
    broken_parts["battery"]["transform"]["position"]["z"] = 0
    broken_parts["left_side_tof"]["parent_id"] = broken_parts["chassis"]["id"]

    validation = validate_virtual_prototype(broken, architecture=architecture)
    codes = {item["code"] for item in validation["errors"]}
    assert "PROTOTYPE.ROVER_MOTOR_BRACKET_STATION_MISALIGNED" in codes
    assert "PROTOTYPE.ROVER_SERVICE_PART_INTERSECTS_SUPPORT" in codes
    assert "PROTOTYPE.ROVER_SENSOR_NOT_PARENTED_TO_DATUM" in codes


def aggregated_rover_architecture() -> dict:
    return {
        "title": "Indoor delivery rover: aggregated four-wheel baseline",
        "summary": "A four-wheel skid-drive rover with repeated drive components.",
        "materials": [
            {
                "id": "wheel_material",
                "name": "300 mm non-marking drive wheel",
                "category": "Mechanical Load",
                "quantity": 4,
            }
        ],
        "components": [
            {
                "id": "rover_chassis",
                "label": "Rover chassis and payload deck",
                "type": "Mechanical Structure",
                "layer": "mechanical",
                "dimensions": {"x": 520, "y": 340, "z": 45},
            },
            {
                "id": "drive_motors",
                "label": "24 V encoder gearmotors",
                "type": "Actuator",
                "layer": "actuator",
                "quantity": 4,
            },
            {
                "id": "wheels",
                "label": "Drive wheels",
                "type": "Mechanical Load",
                "layer": "mechanical",
                "part_id": "wheel_material",
                "quantity": 4,
            },
            {"id": "battery", "label": "24 V LiFePO4 battery", "type": "Power Source", "layer": "power"},
            {"id": "controller", "label": "STM32F405 controller board", "type": "Controller", "layer": "compute"},
            {"id": "range_sensors", "label": "Front and side ToF sensors", "type": "Sensor", "layer": "sensor", "quantity": 5},
            {"id": "estop", "label": "Emergency-stop switch", "type": "Safety Input", "layer": "safety"},
        ],
        "connections": [],
        "system_map": {"nodes": [], "relationships": []},
    }


def test_aggregated_rover_occurrences_compile_into_four_distinct_bounded_drive_stations():
    architecture = aggregated_rover_architecture()
    prototype = derive_virtual_prototype(architecture)
    validation = validate_virtual_prototype(prototype, architecture=architecture)
    assert validation["errors"] == []

    wheels = [part for part in prototype["parts"] if part.get("metadata", {}).get("visual_profile") == "drive_wheel"]
    motors = [part for part in prototype["parts"] if part.get("metadata", {}).get("visual_profile") == "geared_drive_motor"]
    assert len(wheels) == len(motors) == 4
    assert {part["metadata"]["rover_station"] for part in wheels} == {
        "front_left", "rear_left", "front_right", "rear_right",
    }
    assert {part["metadata"]["rover_station"] for part in motors} == {
        "front_left", "rear_left", "front_right", "rear_right",
    }
    assert all(wheel["parent_id"] in {motor["id"] for motor in motors} for wheel in wheels)
    assert all(wheel["dimensions"]["x"] <= 220 for wheel in wheels)
    assert all(wheel["metadata"]["architecture_wheel_diameter_mm"] == 300 for wheel in wheels)
    assert all(wheel["metadata"]["dimension_sanity_adjusted"] is True for wheel in wheels)

    sensor_array = [
        part for part in prototype["parts"]
        if "range_sensors" in part.get("source_component_ids", [])
    ]
    assert [part["metadata"].get("inferred_array_role") for part in sensor_array] == [
        "front", "front", "front", "side_left", "side_right",
    ]
    side_sensors = {part["metadata"].get("inferred_array_role"): part for part in sensor_array[-2:]}
    assert side_sensors["side_left"]["parent_id"] == "prototype_derived_left_sensor_rail"
    assert side_sensors["side_right"]["parent_id"] == "prototype_derived_right_sensor_rail"


def test_model_authored_directional_aliases_are_retyped_and_keep_named_stations():
    from architecture.virtual_prototype import normalize_virtual_prototype

    architecture = aggregated_rover_architecture()
    parts = [
        {
            "id": "prototype_rover_chassis",
            "source_component_ids": ["rover_chassis"],
            "name": "Rover chassis",
            "category": "primary_structure",
            "primitive": "rounded_box",
            "parent_id": "root_assembly",
            "transform": {"position": {"x": 0, "y": 0, "z": 20}, "rotation": {"x": 0, "y": 0, "z": 0}, "scale": {"x": 1, "y": 1, "z": 1}},
            "dimensions": {"x": 520, "y": 340, "z": 40},
        }
    ]
    for station in ("front_left", "rear_left", "front_right", "rear_right"):
        parts.extend([
            {
                "id": f"prototype_drive_motor_{station}",
                "source_component_ids": ["drive_motors"],
                "name": f"24 V encoder gearmotor {station}",
                "category": "drive_motor",
                "primitive": "cylinder",
                "parent_id": "prototype_rover_chassis",
                "transform": {"position": {"x": 0, "y": 0, "z": 0}, "rotation": {"x": 0, "y": 0, "z": 0}, "scale": {"x": 1, "y": 1, "z": 1}},
                "dimensions": {"x": 90, "y": 45, "z": 45},
            },
            {
                "id": f"prototype_wheel_{station}",
                "source_component_ids": ["wheels"],
                "name": f"Drive wheel {station}",
                "category": "drive_wheel",
                "primitive": "cylinder",
                "parent_id": "prototype_rover_chassis",
                "transform": {"position": {"x": 0, "y": 0, "z": 0}, "rotation": {"x": 0, "y": 0, "z": 0}, "scale": {"x": 1, "y": 1, "z": 1}},
                "dimensions": {"x": 300, "y": 60, "z": 300},
            },
        ])

    normalized, diagnostics = normalize_virtual_prototype({
        "version": 1,
        "units": "mm",
        "assembly": {"id": "root_assembly", "name": architecture["title"]},
        "parts": parts,
        "functional_regions": [],
        "assumptions": [],
        "verification_items": [],
    }, architecture=architecture)
    validation = validate_virtual_prototype(normalized, architecture=architecture)
    assert validation["errors"] == []
    assert diagnostics["system_template"] == "four_wheel_rover"

    by_id = {part["id"]: part for part in normalized["parts"]}
    for station in ("front_left", "rear_left", "front_right", "rear_right"):
        motor = by_id[f"prototype_drive_motor_{station}"]
        wheel = by_id[f"prototype_wheel_{station}"]
        assert motor["category"] == "motor"
        assert wheel["category"] == "wheel"
        assert motor["metadata"]["rover_station"] == station
        assert wheel["metadata"]["rover_station"] == station
        assert wheel["parent_id"] == motor["id"]


def dense_rover_with_procurement_neighbor_terms() -> dict:
    """Regression for canonical type pollution from BOM requirement prose.

    ``battery contactor`` must remain a contactor and a fuse requirement that
    mentions motor current must remain a protection component.  The dense
    electronics set also exercises automatic low-voltage deck partitioning.
    """
    return {
        "title": "Indoor delivery rover: dense service packaging regression",
        "summary": "Four-motor fixed-route rover with separated traction and logic service zones.",
        "materials": [
            {"id": "battery_mat", "name": "24 V LiFePO4 battery pack", "category": "Power Source"},
            {
                "id": "contactor_mat",
                "name": "24 VDC battery contactor",
                "category": "Safety Power Switching",
                "exact_part": "TBD—battery contactor selected from final motor current",
            },
            {
                "id": "fuse_mat",
                "name": "DC main fuse and holder",
                "category": "Protection",
                "exact_part": "TBD—fuse sized after motor peak-current calculation",
            },
        ],
        "components": [
            {"id": "chassis", "label": "Rover chassis", "type": "Mechanical Structure", "layer": "mechanical"},
            {"id": "battery", "label": "24 V battery", "type": "Power Source", "layer": "power", "part_id": "battery_mat"},
            {"id": "contactor", "label": "Motor safety contactor", "type": "Power Distribution", "layer": "power", "part_id": "contactor_mat"},
            {"id": "fuse", "label": "Main DC fuse", "type": "Passive", "layer": "power", "part_id": "fuse_mat"},
            {"id": "distribution", "label": "24 V protected distribution", "type": "Power Distribution", "layer": "power"},
            {"id": "buck", "label": "5 V logic regulator", "type": "Regulator", "layer": "power"},
            {"id": "driver_left", "label": "Left dual motor driver", "type": "Driver", "layer": "actuator"},
            {"id": "driver_right", "label": "Right dual motor driver", "type": "Driver", "layer": "actuator"},
            {"id": "stm32", "label": "STM32F405 safety controller", "type": "Controller", "layer": "compute"},
            {"id": "pi", "label": "Fiducial companion computer", "type": "Computer", "layer": "compute"},
            {"id": "imu", "label": "I2C IMU", "type": "Sensor", "layer": "sensor"},
            {"id": "estop", "label": "Emergency stop", "type": "Other", "layer": "compute"},
            {"id": "motors", "label": "24 V encoder gearmotors", "type": "Actuator", "layer": "actuator", "quantity": 4},
            {"id": "wheels", "label": "200 mm drive wheels", "type": "Mechanical Load", "layer": "mechanical", "quantity": 4},
        ],
        "system_map": {"nodes": [], "relationships": []},
    }


def test_dense_rover_retypes_neighbor_terms_and_partitions_service_planes_without_overlap():
    architecture = dense_rover_with_procurement_neighbor_terms()
    prototype = derive_virtual_prototype(architecture)
    parts = by_source(prototype)

    assert parts["battery"]["category"] == "battery"
    assert parts["contactor"]["category"] == "power"
    assert parts["fuse"]["category"] == "power"
    assert parts["estop"]["metadata"]["visual_profile"] == "emergency_stop"
    assert parts["stm32"]["parent_id"] == "prototype_derived_logic_service_deck"
    assert parts["pi"]["parent_id"] == "prototype_derived_logic_service_deck"
    assert parts["battery"]["parent_id"] == "prototype_derived_electronics_deck"
    assert parts["contactor"]["parent_id"] == "prototype_derived_electronics_deck"

    validation = validate_virtual_prototype(prototype, architecture=architecture)
    assert validation["errors"] == []


def test_rover_product_twins_remain_topology_independent_and_payload_is_not_electronics():
    from architecture.virtual_prototype import _resolve_world_parts, _world_aabb, visual_fidelity_summary

    architecture = {
        "title": "Catalog-product rover packaging regression",
        "materials": [
            {"id": "battery_mat", "name": "LiTime 24V 50Ah LiFePO4 Battery", "category": "Power Source", "exact_part": "LiTime 24V 50Ah LiFePO4 Battery"},
            {"id": "contactor_mat", "name": "Albright SW80-24P 24 V DC contactor", "category": "Power Switching", "exact_part": "Albright SW80-24P"},
            {"id": "controller_mat", "name": "STMicroelectronics NUCLEO-F405RG", "category": "Controller", "exact_part": "NUCLEO-F405RG"},
            {"id": "computer_mat", "name": "Raspberry Pi 4 Model B 2GB", "category": "Computer", "exact_part": "Raspberry Pi 4 Model B 2GB"},
            {"id": "camera_mat", "name": "Raspberry Pi Camera Module 3", "category": "Sensor", "exact_part": "Raspberry Pi Camera Module 3"},
        ],
        "components": [
            {"id": "chassis", "label": "Rover chassis and payload tray", "type": "Mechanical Structure", "layer": "mechanical"},
            {"id": "payload", "label": "20 lb delivery payload", "type": "Other", "layer": "mechanical"},
            {"id": "battery", "label": "24 V LiFePO4 battery", "type": "Power Source", "layer": "power", "part_id": "battery_mat"},
            {"id": "contactor", "label": "24 V main contactor", "type": "Power Distribution", "layer": "power", "part_id": "contactor_mat"},
            {"id": "controller", "label": "STM32F405 real-time controller", "type": "Controller", "layer": "compute", "part_id": "controller_mat"},
            {"id": "computer", "label": "Fiducial and supervisor computer", "type": "Computer", "layer": "compute", "part_id": "computer_mat"},
            {"id": "camera", "label": "Fiducial CSI camera", "type": "Sensor", "layer": "sensor", "part_id": "camera_mat"},
            {"id": "motors", "label": "24 V encoder gearmotors", "type": "Actuator", "layer": "actuator", "quantity": 4},
            {"id": "wheels", "label": "125 mm drive wheels", "type": "Mechanical Load", "layer": "mechanical", "quantity": 4},
        ],
        "system_map": {"nodes": [], "relationships": []},
    }

    prototype = derive_virtual_prototype(architecture)
    validation = validate_virtual_prototype(prototype, architecture=architecture)
    parts = by_source(prototype)

    assert validation["valid"] is True, validation["errors"]
    assert parts["camera"]["metadata"]["visual_profile"] == "raspberry_pi_camera_module_3"
    assert parts["camera"]["primitive"] == "sensor"
    assert parts["payload"]["metadata"]["visual_profile"] == "payload_box"
    assert parts["payload"]["parent_id"] == "prototype_derived_payload_tray"
    assert parts["controller"]["parent_id"] == "prototype_derived_logic_service_deck"
    assert parts["computer"]["parent_id"] == "prototype_derived_logic_service_deck"
    assert visual_fidelity_summary(prototype["parts"])["generic_envelope"] == 0

    resolved = {part["id"]: part for part in _resolve_world_parts(prototype["parts"])}
    battery_bounds = _world_aabb(resolved[parts["battery"]["id"]])
    logic_bounds = _world_aabb(resolved["prototype_derived_logic_service_deck"])
    assert logic_bounds["min"]["z"] > battery_bounds["max"]["z"]
