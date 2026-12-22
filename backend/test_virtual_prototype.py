import pytest
from copy import deepcopy

from architecture.virtual_prototype import (
    VIRTUAL_PROTOTYPE_PRIMITIVES,
    calculate_estimates,
    category_profile,
    derive_virtual_prototype,
    normalize_or_derive_virtual_prototype,
    normalize_virtual_prototype,
    synchronize_virtual_prototype,
    validate_virtual_prototype,
)


def architecture_fixture():
    return {
        "title": "Generalized bench instrument",
        "materials": [
            {"id": "case_part", "name": "ABS enclosure 200 x 140 x 70 mm", "category": "Enclosure"},
            {"id": "battery_part", "name": "12 V 10 Ah battery", "category": "Power Source", "notes": "2.8 kg"},
            {"id": "motor_part", "name": "24 V motor", "category": "Actuator"},
            {"id": "wheel_part", "name": "80 mm roller", "category": "Mechanical Load"},
        ],
        "components": [
            {"id": "enclosure", "label": "Main enclosure", "type": "Mechanical Structure", "layer": "mechanical", "part_id": "case_part", "pins": ["MOUNT"]},
            {"id": "battery", "label": "Battery pack", "type": "Power Source", "layer": "power", "part_id": "battery_part", "pins": ["BAT+", "BAT-"]},
            {"id": "controller", "label": "Main controller board", "type": "Controller", "layer": "compute", "pins": ["5V", "GND"]},
            {"id": "sensor", "label": "External range sensor", "type": "Sensor", "layer": "sensor", "pins": ["5V", "GND", "OUT"]},
            {"id": "motor", "label": "Drive motor", "type": "Actuator", "layer": "actuator", "part_id": "motor_part", "quantity": 2, "pins": ["M+", "M-"]},
            {"id": "wheel", "label": "Drive wheel", "type": "Mechanical Load", "layer": "mechanical", "part_id": "wheel_part", "quantity": 2, "pins": ["HUB"]},
            {"id": "laptop", "label": "Setup laptop", "type": "External Interface", "layer": "compute", "pins": ["USB"]},
        ],
        "system_map": {
            "nodes": [
                {"id": "req_payload", "domain": "requirements", "label": "Payload area", "related_component_ids": ["enclosure"], "specifications": {"payload_lb": 20}},
                {"id": "electrical_control", "domain": "electrical", "label": "Control", "related_component_ids": ["controller", "sensor"]},
            ],
            "relationships": [],
        },
        "assumptions": ["Battery energy is 120 Wh."],
    }


def test_generalized_category_mapping_covers_required_profiles():
    cases = [
        ({"label": "Electronics enclosure"}, "enclosure", "rounded_box"),
        ({"label": "Aluminum frame"}, "structure", "rounded_box"),
        ({"label": "5-inch FPV carbon frame"}, "structure", "drone_frame"),
        ({"label": "ESP32 controller board"}, "board", "board"),
        ({"label": "Battery pack"}, "battery", "box"),
        ({"label": "Brushless motor"}, "motor", "cylinder"),
        ({"label": "Range sensor"}, "sensor", "sensor"),
        ({"label": "Terminal connector"}, "connector", "connector"),
        ({"label": "Drive wheel"}, "wheel", "cylinder"),
        ({"label": "Linear actuator"}, "motor", "cylinder"),
        ({"label": "Unknown module"}, "placeholder", "placeholder"),
    ]
    for component, category, primitive in cases:
        profile = category_profile(component)
        assert profile == {"category": category, "primitive": primitive}


def test_derived_prototype_is_deterministic_traceable_and_excludes_external_tools():
    architecture = architecture_fixture()
    first = derive_virtual_prototype(architecture)
    second = derive_virtual_prototype(deepcopy(architecture))
    assert first == second
    assert first["parts"]
    assert "laptop" not in {source for part in first["parts"] for source in part.get("source_component_ids", [])}
    assert all(part["primitive"] in VIRTUAL_PROTOTYPE_PRIMITIVES for part in first["parts"])
    assert all(part["source_component_ids"] for part in first["parts"])
    assert all(all(part["dimensions"][axis] > 0 for axis in ("x", "y", "z")) for part in first["parts"])
    assert first["assembly"]["dimensions"]["x"] > 0


def test_estimates_report_partial_mass_and_center_of_gravity_honestly():
    prototype = derive_virtual_prototype(architecture_fixture())
    mass = prototype["estimates"]["mass"]
    assert mass["known_mass_kg"] >= 0
    assert mass["estimated_mass_kg"] >= 0
    assert mass["total_mass_kg"] > 0
    assert prototype["estimates"]["estimated_center_of_gravity_mm"] is not None
    assert prototype["estimates"]["center_of_gravity_status"] in {"estimated", "partial", "known"}


def test_normalization_repairs_missing_optional_fields_and_keeps_source_references():
    architecture = architecture_fixture()
    raw = {
        "version": 1,
        "units": "mm",
        "parts": [{
            "id": "custom_controller",
            "name": "Controller",
            "category": "board",
            "primitive": "board",
            "source_component_ids": ["controller"],
            "dimensions": {"x": 70, "y": 45, "z": 8},
            "transform": {"position": {"x": 1, "y": 2, "z": 3}},
        }],
    }
    normalized, diagnostics = normalize_virtual_prototype(raw, architecture=architecture)
    assert isinstance(diagnostics.get("warnings"), list)
    part = next(item for item in normalized["parts"] if item["id"] == "custom_controller")
    assert part["source_component_ids"] == ["controller"]
    assert part["transform"]["position"] == {"x": 1.0, "y": 2.0, "z": 3.0}
    assert part["transform"]["rotation"] == {"x": 0.0, "y": 0.0, "z": 0.0}
    assert validate_virtual_prototype(normalized, architecture=architecture)["valid"] is True


def test_invalid_schema_falls_back_without_touching_architecture():
    architecture = architecture_fixture()
    before = deepcopy(architecture)
    invalid = {
        "version": 99,
        "units": "inch",
        "parts": [{"id": "bad", "primitive": "javascript", "dimensions": {"x": -1, "y": 2, "z": 3}, "transform": {}}],
    }
    prototype, diagnostics = normalize_or_derive_virtual_prototype(architecture, invalid)
    assert diagnostics["fallback_used"] is True
    assert prototype["version"] == 1
    assert prototype["parts"]
    assert architecture == before


def test_synchronization_preserves_unique_custom_ids_for_multi_instance_component():
    architecture = architecture_fixture()
    previous = derive_virtual_prototype(architecture)
    motor_parts = [
        part for part in previous["parts"]
        if "motor" in part.get("source_component_ids", [])
    ]
    assert len(motor_parts) == 2
    motor_parts[0]["id"] = "prototype_front_motor"
    motor_parts[0]["transform"]["position"]["x"] = 111
    motor_parts[1]["id"] = "prototype_rear_motor"
    motor_parts[1]["transform"]["position"]["x"] = -111

    synchronized, diagnostics = synchronize_virtual_prototype(
        architecture,
        previous=previous,
        affected_component_ids=["battery"],
    )

    synchronized_motors = [
        part for part in synchronized["parts"]
        if "motor" in part.get("source_component_ids", [])
    ]
    assert {part["id"] for part in synchronized_motors} == {
        "prototype_front_motor",
        "prototype_rear_motor",
    }
    assert {part["transform"]["position"]["x"] for part in synchronized_motors} == {111, -111}
    assert len({part["id"] for part in synchronized["parts"]}) == len(synchronized["parts"])
    assert validate_virtual_prototype(synchronized, architecture=architecture)["valid"] is True
    assert set(diagnostics["preserved_part_ids"]) >= {"prototype_front_motor", "prototype_rear_motor"}


def test_validation_detects_duplicate_ids_missing_parent_cycles_and_nonfinite_values():
    architecture = architecture_fixture()
    base = derive_virtual_prototype(architecture)
    first = deepcopy(base["parts"][0])
    first["id"] = "same"
    first["parent_id"] = "second"
    first["transform"]["position"]["x"] = float("inf")
    second = deepcopy(base["parts"][1])
    second["id"] = "same"
    second["parent_id"] = "same"
    candidate = {**base, "parts": [first, second]}
    result = validate_virtual_prototype(candidate, architecture=architecture)
    codes = {item["code"] for item in result["errors"]}
    assert "PROTOTYPE.DUPLICATE_PART_ID" in codes
    assert "PROTOTYPE.INVALID_TRANSFORM" in codes
    assert "PROTOTYPE.PARENT_CYCLE" in codes



def test_parent_local_transform_updates_bounds_and_center_of_gravity():
    architecture = architecture_fixture()
    raw = {
        "version": 1,
        "units": "mm",
        "parts": [
            {
                "id": "motor_fl",
                "name": "Front-left motor",
                "category": "motor",
                "primitive": "cylinder",
                "parent_id": "root_assembly",
                "transform_space": "world",
                "dimensions": {"x": 28, "y": 28, "z": 30},
                "transform": {"position": {"x": 90, "y": 90, "z": 18}, "rotation": {"x": 0, "y": 0, "z": 0}, "scale": {"x": 1, "y": 1, "z": 1}},
                "estimated_mass_kg": 0.032,
            },
            {
                "id": "propeller_fl",
                "name": "Front-left propeller",
                "category": "mechanical_load",
                "primitive": "cylinder",
                "parent_id": "motor_fl",
                "transform_space": "local",
                "dimensions": {"x": 127, "y": 127, "z": 4},
                "transform": {"position": {"x": 0, "y": 0, "z": 18}, "rotation": {"x": 0, "y": 0, "z": 0}, "scale": {"x": 1, "y": 1, "z": 1}},
                "estimated_mass_kg": 0.004,
            },
        ],
    }
    normalized, _ = normalize_virtual_prototype(raw, architecture=architecture)
    estimates = calculate_estimates(architecture, raw["parts"], [])
    assert estimates["bounds"]["max"]["x"] > 150
    assert estimates["bounds"]["max"]["y"] > 150
    assert estimates["estimated_center_of_gravity_mm"]["x"] > 80
    child = next(part for part in normalized["parts"] if part["id"] == "propeller_fl")
    assert child["transform_space"] == "local"

def test_runtime_estimate_requires_sufficient_energy_and_power_data():
    architecture = architecture_fixture()
    prototype = derive_virtual_prototype(architecture)
    energy = prototype["estimates"]["energy"]
    assert energy["status"] in {"estimated", "insufficient_data"}
    sparse = {"title": "Passive bracket", "components": [{"id": "bracket", "label": "Bracket", "type": "Mechanical Structure", "layer": "mechanical"}]}
    sparse_prototype = derive_virtual_prototype(sparse)
    assert sparse_prototype["estimates"]["energy"]["estimated_runtime_hours"] is None


def test_dimension_parser_ignores_model_numbers_and_does_not_double_convert_thickness():
    from architecture.virtual_prototype import _dimensions_from_text

    assert _dimensions_from_text("Cytron 2x32 Motor Driver") == (None, "")
    dimensions, source = _dimensions_from_text("Cargo deck 24 x 18 x 0.75 inch")
    assert source == "text"
    assert dimensions == pytest.approx({"x": 609.6, "y": 457.2, "z": 19.05})


def rover_architecture_fixture():
    import json
    from pathlib import Path
    return json.loads((Path(__file__).parent / "fixtures" / "rover_138_architecture.json").read_text())


def test_rover_template_is_coherent_fast_and_cad_valid():
    import time
    architecture = rover_architecture_fixture()
    started = time.perf_counter()
    prototype = derive_virtual_prototype(architecture)
    elapsed = time.perf_counter() - started
    validation = validate_virtual_prototype(prototype, architecture=architecture)
    assert elapsed < 0.5
    assert validation["valid"] is True
    assert len(prototype["parts"]) >= 18
    assert any(part.get("id") == "prototype_derived_electronics_deck" for part in prototype["parts"])

    by_source = {
        source_id: part
        for part in prototype["parts"]
        for source_id in part.get("source_component_ids", [])
    }
    chassis = by_source["rover_chassis"]
    tray = by_source["delivery_tray"]
    left_motor = by_source["left_drive_motor"]
    right_motor = by_source["right_drive_motor"]
    left_sensor = by_source["front_left_tof"]
    center_sensor = by_source["front_center_tof"]
    right_sensor = by_source["front_right_tof"]

    assert chassis["metadata"]["visual_profile"] == "rover_chassis"
    assert tray["metadata"]["visual_profile"] == "cargo_tray"
    assert left_motor["transform"]["position"]["y"] == -right_motor["transform"]["position"]["y"]
    assert left_sensor["transform"]["position"]["x"] == center_sensor["transform"]["position"]["x"] == right_sensor["transform"]["position"]["x"]
    assert left_sensor["transform"]["position"]["y"] == -right_sensor["transform"]["position"]["y"]
    assert tray["transform"]["position"]["z"] > chassis["transform"]["position"]["z"]
    assert prototype["cad_model"]["parameters"]


def four_motor_rover_architecture_fixture():
    return {
        "title": "Indoor four-wheel delivery rover",
        "summary": "A 24 V differential-drive rover carrying cargo.",
        "materials": [
            {"id": "chassis_mat", "name": "Rover chassis", "category": "Mechanical Structure", "exact_part": "Four-wheel rover chassis"},
            {"id": "motor_mat", "name": "24 V encoder gearmotor", "category": "Actuator", "exact_part": "37D 24 V gearmotor"},
            {"id": "wheel_mat", "name": "Drive wheel", "category": "Mechanical Load", "exact_part": "Pololu 90×10mm Scooter Wheel"},
            {"id": "receiver_mat", "name": "ELRS receiver", "category": "Communication", "exact_part": "RadioMaster ER6"},
            {"id": "transmitter_mat", "name": "Operator transmitter", "category": "External Interface", "exact_part": "RadioMaster Pocket ELRS", "notes": "User-operated external device."},
        ],
        "components": [
            {"id": "rover_chassis", "label": "Rover chassis and cargo deck", "type": "Mechanical Structure", "layer": "mechanical", "part_id": "chassis_mat"},
            {"id": "motor_left_front", "label": "Left-front encoder gearmotor", "type": "Actuator", "layer": "actuator", "part_id": "motor_mat"},
            {"id": "motor_left_rear", "label": "Left-rear encoder gearmotor", "type": "Actuator", "layer": "actuator", "part_id": "motor_mat"},
            {"id": "motor_right_front", "label": "Right-front encoder gearmotor", "type": "Actuator", "layer": "actuator", "part_id": "motor_mat"},
            {"id": "motor_right_rear", "label": "Right-rear encoder gearmotor", "type": "Actuator", "layer": "actuator", "part_id": "motor_mat"},
            {"id": "drive_wheels", "label": "Four drive wheels", "type": "Mechanical Load", "layer": "mechanical", "part_id": "wheel_mat", "quantity": 4},
            {"id": "radio_receiver", "label": "ELRS remote-control receiver", "type": "Communication", "layer": "communication", "role": "Vehicle-mounted manual-control receiver", "part_id": "receiver_mat"},
            {"id": "radio_transmitter", "label": "ELRS operator transmitter", "type": "External Interface", "layer": "communication", "role": "External handheld operator control", "part_id": "transmitter_mat"},
        ],
        "system_map": {"nodes": [], "relationships": []},
    }


def test_four_motor_rover_uses_uniform_catalog_wheels_and_excludes_handheld_transmitter():
    architecture = four_motor_rover_architecture_fixture()
    prototype = derive_virtual_prototype(architecture)
    validation = validate_virtual_prototype(prototype, architecture=architecture)

    wheels = [part for part in prototype["parts"] if part.get("category") == "wheel"]
    motors = [part for part in prototype["parts"] if part.get("category") == "motor"]
    sources = {source for part in prototype["parts"] for source in part.get("source_component_ids", [])}

    assert validation["valid"] is True
    assert len(wheels) == 4
    assert len(motors) == 4
    assert "radio_receiver" in sources
    assert "radio_transmitter" not in sources
    assert {tuple(part["dimensions"][axis] for axis in ("x", "y", "z")) for part in wheels} == {(90.0, 10.0, 90.0)}
    assert {part.get("metadata", {}).get("rover_station") for part in wheels} == {
        "front_left", "rear_left", "front_right", "rear_right",
    }
    assert {part["parent_id"] for part in wheels} == {part["id"] for part in motors}


def test_rover_normalization_repairs_partial_wheel_resize_and_drops_external_transmitter():
    architecture = four_motor_rover_architecture_fixture()
    raw = derive_virtual_prototype(architecture)
    wheels = [part for part in raw["parts"] if part.get("category") == "wheel"]
    wheels[0]["dimensions"] = {"x": 180, "y": 35, "z": 180}
    wheels[1]["dimensions"] = {"x": 180, "y": 35, "z": 180}
    raw["parts"].append({
        "id": "prototype_radio_transmitter",
        "source_component_ids": ["radio_transmitter"],
        "source_node_ids": [],
        "source_material_ids": ["transmitter_mat"],
        "name": "ELRS operator transmitter",
        "category": "placeholder",
        "primitive": "placeholder",
        "parent_id": "root_assembly",
        "transform_space": "world",
        "transform": {
            "position": {"x": 900, "y": 0, "z": 80},
            "rotation": {"x": 0, "y": 0, "z": 0},
            "scale": {"x": 1, "y": 1, "z": 1},
        },
        "dimensions": {"x": 160, "y": 95, "z": 55},
    })

    normalized, diagnostics = normalize_virtual_prototype(raw, architecture=architecture)
    validation = validate_virtual_prototype(normalized, architecture=architecture)
    normalized_wheels = [part for part in normalized["parts"] if part.get("category") == "wheel"]
    sources = {source for part in normalized["parts"] for source in part.get("source_component_ids", [])}

    assert diagnostics["system_template"] == "four_wheel_rover"
    assert validation["valid"] is True
    assert "radio_transmitter" not in sources
    assert {tuple(part["dimensions"][axis] for axis in ("x", "y", "z")) for part in normalized_wheels} == {(90.0, 10.0, 90.0)}


def test_rover_validator_rejects_inconsistent_repeated_wheel_geometry():
    architecture = four_motor_rover_architecture_fixture()
    prototype = derive_virtual_prototype(architecture)
    wheel = next(part for part in prototype["parts"] if part.get("category") == "wheel")
    wheel["dimensions"] = {"x": 180, "y": 35, "z": 180}

    validation = validate_virtual_prototype(prototype, architecture=architecture)
    codes = {item["code"] for item in validation["errors"]}

    assert "PROTOTYPE.ROVER_WHEEL_GEOMETRY_INCONSISTENT" in codes


def fpv_quad_architecture_fixture():
    return {
        "title": "6S 5-inch FPV quadcopter",
        "materials": [
            {"id": "frame_mat", "name": "AOS 5 V5 frame", "category": "Mechanical Structure", "exact_part": "AOS 5 V5 Frame Kit"},
            {"id": "esc_mat", "name": "4-in-1 ESC", "category": "Driver", "exact_part": "SpeedyBee BLHeli_32 50A 3-6S 4-in-1 ESC"},
            {"id": "fc_mat", "name": "Flight controller", "category": "Controller", "exact_part": "SpeedyBee F405 V4 Flight Controller"},
            {"id": "motor_mat", "name": "Brushless motors", "category": "Actuator", "exact_part": "EMAX ECO II 2306 1700KV Brushless Motor"},
            {"id": "prop_mat", "name": "5-inch tri-blade propellers", "category": "Mechanical Load", "exact_part": "Gemfan Hurricane 51466-3 5-inch tri-blade propeller"},
            {"id": "battery_mat", "name": "6S LiPo battery", "category": "Power Source", "exact_part": "CNHL 1300mAh 6S LiPo Battery"},
            {"id": "camera_mat", "name": "FPV camera", "category": "Sensor", "exact_part": "RunCam Phoenix 2"},
            {"id": "vtx_mat", "name": "Analog VTX", "category": "Communication", "exact_part": "Rush Tank Solo 5.8GHz VTX"},
            {"id": "receiver_mat", "name": "ELRS receiver", "category": "Communication", "exact_part": "RadioMaster RP1 ELRS Receiver"},
            {"id": "beeper_mat", "name": "Recovery beeper", "category": "Other", "exact_part": "VIFLY Finder 2"},
            {"id": "pigtail_mat", "name": "MMCX to SMA pigtail", "category": "Connector", "exact_part": "MMCX male to SMA female pigtail"},
            {"id": "antenna_mat", "name": "Aircraft antenna", "category": "Communication", "exact_part": "Foxeer Lollipop 4 Plus RHCP Antenna"},
        ],
        "components": [
            {"id": "quad_frame", "label": "5-inch FPV quad frame", "type": "Mechanical Structure", "layer": "mechanical", "part_id": "frame_mat"},
            {"id": "esc_4in1", "label": "50A 4-in-1 ESC", "type": "Driver", "layer": "actuator", "part_id": "esc_mat"},
            {"id": "flight_controller", "label": "F405 flight controller", "type": "Controller", "layer": "compute", "part_id": "fc_mat"},
            {"id": "motors", "label": "Brushless motor", "type": "Actuator", "layer": "actuator", "part_id": "motor_mat", "quantity": 4},
            {"id": "propellers", "label": "5-inch propeller set", "type": "Mechanical Load", "layer": "mechanical", "part_id": "prop_mat", "quantity": 1},
            {"id": "flight_battery", "label": "6S flight battery", "type": "Power Source", "layer": "power", "part_id": "battery_mat"},
            {"id": "fpv_camera", "label": "Analog FPV camera", "type": "Sensor", "layer": "sensor", "part_id": "camera_mat"},
            {"id": "video_transmitter", "label": "5.8GHz analog VTX", "type": "Communication", "layer": "communication", "part_id": "vtx_mat"},
            {"id": "elrs_receiver", "label": "ELRS receiver", "type": "Communication", "layer": "communication", "part_id": "receiver_mat"},
            {"id": "recovery_beeper", "label": "Self-powered recovery beeper", "type": "Other", "layer": "communication", "part_id": "beeper_mat"},
            {"id": "rf_pigtail", "label": "MMCX-to-SMA pigtail", "type": "Connector", "layer": "communication", "part_id": "pigtail_mat"},
            {"id": "aircraft_antenna", "label": "Aircraft RHCP antenna", "type": "Communication", "layer": "communication", "part_id": "antenna_mat"},
        ],
        "connections": [],
        "system_map": {"nodes": [], "relationships": []},
    }


def test_multirotor_compiler_creates_component_specific_drone_twin():
    architecture = fpv_quad_architecture_fixture()
    prototype = derive_virtual_prototype(architecture)
    validation = validate_virtual_prototype(prototype, architecture=architecture)
    assert validation["valid"] is True

    frame = next(part for part in prototype["parts"] if part["primitive"] == "drone_frame")
    motors = [part for part in prototype["parts"] if part.get("metadata", {}).get("visual_profile") == "fpv_brushless_motor"]
    propellers = [part for part in prototype["parts"] if part.get("metadata", {}).get("visual_profile") == "fpv_tri_blade_propeller"]
    esc = next(part for part in prototype["parts"] if part.get("metadata", {}).get("visual_profile") == "fpv_4in1_esc")
    fc = next(part for part in prototype["parts"] if part.get("metadata", {}).get("visual_profile") == "speedybee_f405_v4")

    assert frame["dimensions"] == {"x": 180.0, "y": 140.0, "z": 34.0}
    assert frame["metadata"]["wheelbase_mm"] == 228.0
    assert len(frame["metadata"]["motor_mount_positions"]) == 4
    assert len(motors) == 4
    assert len(propellers) == 4
    assert len({(motor["transform"]["position"]["x"], motor["transform"]["position"]["y"]) for motor in motors}) == 4
    assert {prop["parent_id"] for prop in propellers} == {motor["id"] for motor in motors}
    assert all(prop["primitive"] == "ring" for prop in propellers)
    assert esc["parent_id"] == frame["id"]
    assert fc["parent_id"] == frame["id"]
    assert fc["transform"]["position"]["z"] > esc["transform"]["position"]["z"]


def test_multirotor_normalization_repairs_box_propellers_and_bad_authored_positions():
    architecture = fpv_quad_architecture_fixture()
    raw = derive_virtual_prototype(architecture)
    for part in raw["parts"]:
        if "propeller" in part.get("name", "").lower():
            part["primitive"] = "rounded_box"
            part["parent_id"] = "root_assembly"
            part["transform_space"] = "world"
            part["transform"]["position"] = {"x": 0, "y": 0, "z": 20}
        if "motor" in part.get("name", "").lower() and "driver" not in part.get("name", "").lower():
            part["transform"]["position"] = {"x": 0, "y": 0, "z": 10}
    normalized, diagnostics = normalize_virtual_prototype(raw, architecture=architecture)
    validation = validate_virtual_prototype(normalized, architecture=architecture)
    propellers = [part for part in normalized["parts"] if part.get("metadata", {}).get("visual_profile") == "fpv_tri_blade_propeller"]
    motors = [part for part in normalized["parts"] if part.get("metadata", {}).get("visual_profile") == "fpv_brushless_motor"]

    assert diagnostics["system_template"] == "multirotor_quad_x"
    assert diagnostics["authored_placements_repaired"] is True
    assert validation["valid"] is True
    assert all(part["primitive"] == "ring" for part in propellers)
    assert len({(motor["transform"]["position"]["x"], motor["transform"]["position"]["y"]) for motor in motors}) == 4
    assert all(prop["parent_id"] in {motor["id"] for motor in motors} for prop in propellers)


def test_multirotor_identity_ignores_neighbor_hardware_mentions_and_keeps_ground_station_detached():
    architecture = fpv_quad_architecture_fixture()
    next(item for item in architecture["materials"] if item["id"] == "motor_mat")["notes"] = (
        "Use two CW and two CCW propeller orientations through Betaflight motor direction configuration."
    )
    next(item for item in architecture["materials"] if item["id"] == "receiver_mat")["notes"] = (
        "Route receiver antennas away from the VTX antenna and carbon."
    )
    architecture["materials"].extend([
        {
            "id": "monitor_mat",
            "name": "5.8 GHz diversity FPV monitor",
            "category": "Display",
            "exact_part": "Eachine LCD5802D ground monitor",
            "notes": "Integrated diversity receiver.",
        },
        {
            "id": "monitor_ant_mat",
            "name": "Ground monitor RHCP antenna pair",
            "category": "Communication",
            "exact_part": "Foxeer Lollipop 4 SMA RHCP antennas",
        },
        {
            "id": "radio_mat",
            "name": "ELRS pilot radio transmitter",
            "category": "Communication",
            "exact_part": "RadioMaster Pocket ELRS transmitter",
        },
        {
            "id": "radio_cells_mat",
            "name": "Transmitter 18650 battery pair",
            "category": "Power Source",
            "exact_part": "Molicel P28A 18650 cells",
        },
    ])
    architecture["components"].extend([
        {"id": "ground_monitor", "label": "Ground FPV monitor", "type": "Display", "layer": "display", "part_id": "monitor_mat"},
        {"id": "monitor_antennas", "label": "Ground monitor RHCP antenna pair", "type": "Communication", "layer": "communication", "part_id": "monitor_ant_mat"},
        {"id": "pilot_radio", "label": "ELRS pilot transmitter", "type": "Communication", "layer": "communication", "part_id": "radio_mat"},
        {"id": "radio_battery", "label": "Transmitter 18650 battery pair", "type": "Power Source", "layer": "power", "part_id": "radio_cells_mat"},
    ])

    prototype = derive_virtual_prototype(architecture)
    validation = validate_virtual_prototype(prototype, architecture=architecture)
    assert validation["valid"] is True, validation["errors"]

    motors = [part for part in prototype["parts"] if part.get("metadata", {}).get("visual_profile") == "fpv_brushless_motor"]
    propellers = [part for part in prototype["parts"] if part.get("metadata", {}).get("visual_profile") == "fpv_tri_blade_propeller"]
    monitor = next(part for part in prototype["parts"] if part.get("metadata", {}).get("visual_profile") == "fpv_ground_monitor")
    monitor_antennas = [part for part in prototype["parts"] if part.get("metadata", {}).get("visual_profile") == "ground_monitor_antenna"]
    radio = next(part for part in prototype["parts"] if part.get("metadata", {}).get("visual_profile") == "radio_transmitter")
    radio_battery = next(part for part in prototype["parts"] if part.get("source_component_ids") == ["radio_battery"])

    assert len(motors) == 4
    assert len(propellers) == 4
    assert len(monitor_antennas) == 2
    assert monitor["parent_id"] == "root_assembly"
    assert {part["parent_id"] for part in monitor_antennas} == {monitor["id"]}
    assert radio["parent_id"] == "root_assembly"
    assert radio_battery["parent_id"] == radio["id"]
    assert radio_battery["visible"] is False


def test_multirotor_normalization_reclassifies_model_poisoned_motor_profiles_and_rebuilds_joints():
    architecture = fpv_quad_architecture_fixture()
    raw = derive_virtual_prototype(architecture)
    motor_ids = []
    for part in raw["parts"]:
        if part.get("metadata", {}).get("visual_profile") == "fpv_brushless_motor":
            motor_ids.append(part["id"])
            part["metadata"]["visual_profile"] = "fpv_tri_blade_propeller"
            part["metadata"]["model_key"] = "fpv_tri_blade_propeller"
            part["category"] = "actuator"
            part["primitive"] = "ring"
    raw["cad_model"]["joints"].append({
        "id": "stale_ground_joint",
        "type": "rigid",
        "parent_part_id": "prototype_quad_frame",
        "child_part_id": motor_ids[0],
        "origin": {"x": 0, "y": 0, "z": 0},
        "axis": {"x": 0, "y": 0, "z": 1},
        "limits": {},
    })

    normalized, diagnostics = normalize_virtual_prototype(raw, architecture=architecture)
    validation = validate_virtual_prototype(normalized, architecture=architecture)
    motors = [part for part in normalized["parts"] if part.get("metadata", {}).get("visual_profile") == "fpv_brushless_motor"]
    propellers = [part for part in normalized["parts"] if part.get("metadata", {}).get("visual_profile") == "fpv_tri_blade_propeller"]

    assert diagnostics["system_template"] == "multirotor_quad_x"
    assert validation["valid"] is True, validation["errors"]
    assert len(motors) == 4
    assert len(propellers) == 4
    assert "stale_ground_joint" not in {joint["id"] for joint in normalized["cad_model"]["joints"]}


def test_exact_part_product_twins_are_topology_independent_and_camera_is_not_generic_board():
    from architecture.virtual_prototype import visual_fidelity_summary

    architecture = {
        "title": "Vision inspection appliance",
        "materials": [
            {"id": "camera_part", "name": "Raspberry Pi Camera Module 3", "category": "Sensor", "exact_part": "Raspberry Pi Camera Module 3"},
            {"id": "computer_part", "name": "Raspberry Pi 4 Model B 2GB", "category": "Computer", "exact_part": "Raspberry Pi 4 Model B 2GB"},
            {"id": "controller_part", "name": "STMicroelectronics NUCLEO-F405RG", "category": "Controller", "exact_part": "NUCLEO-F405RG"},
            {"id": "unknown_camera_part", "name": "Industrial CSI camera", "category": "Sensor", "exact_part": "TBD CSI camera"},
        ],
        "components": [
            {"id": "enclosure", "label": "Inspection enclosure", "type": "Mechanical Structure", "layer": "mechanical"},
            {"id": "camera", "label": "Fiducial CSI camera", "type": "Sensor", "layer": "sensor", "part_id": "camera_part"},
            {"id": "computer", "label": "Vision computer", "type": "Computer", "layer": "compute", "part_id": "computer_part"},
            {"id": "controller", "label": "Safety controller", "type": "Controller", "layer": "compute", "part_id": "controller_part"},
            {"id": "backup_camera", "label": "Backup CSI camera", "type": "Sensor", "layer": "sensor", "part_id": "unknown_camera_part"},
        ],
    }

    prototype = derive_virtual_prototype(architecture)
    by_source = {
        source_id: part
        for part in prototype["parts"]
        for source_id in part.get("source_component_ids", [])
    }

    assert by_source["camera"]["metadata"]["visual_profile"] == "raspberry_pi_camera_module_3"
    assert by_source["camera"]["metadata"]["visual_fidelity"] == "catalog_exact_part"
    assert by_source["camera"]["primitive"] == "sensor"
    assert by_source["backup_camera"]["metadata"]["visual_profile"] == "camera_module"
    assert by_source["backup_camera"]["metadata"]["visual_fidelity"] == "family_parametric"
    assert by_source["computer"]["metadata"]["visual_profile"] == "raspberry_pi_4_model_b"
    assert by_source["controller"]["metadata"]["visual_profile"] == "nucleo_f405rg"
    assert by_source["enclosure"]["metadata"]["visual_profile"] in {"enclosure_body", "structural_frame"}

    fidelity = visual_fidelity_summary(prototype["parts"])
    assert fidelity["catalog_exact_part"] == 3
    assert fidelity["family_parametric"] >= 2
    assert fidelity["generic_envelope"] == 0


def test_component_family_profiles_cover_non_rover_power_and_sensor_hardware():
    architecture = {
        "title": "Fixed industrial sensing node",
        "materials": [],
        "components": [
            {"id": "housing", "label": "IP-rated electronics enclosure", "type": "Mechanical Structure", "layer": "mechanical"},
            {"id": "camera", "label": "MIPI vision camera", "type": "Sensor", "layer": "sensor"},
            {"id": "imu", "label": "I2C inertial measurement unit", "type": "Sensor", "layer": "sensor"},
            {"id": "driver", "label": "Dual-channel H-bridge motor driver", "type": "Driver", "layer": "actuator"},
            {"id": "contactor", "label": "Main DC contactor", "type": "Power Distribution", "layer": "power"},
            {"id": "fuse", "label": "Bolt-down main fuse", "type": "Passive", "layer": "power"},
            {"id": "distribution", "label": "Protected power distribution busbar", "type": "Power Distribution", "layer": "power"},
            {"id": "regulator", "label": "24 V to 5 V DC/DC regulator", "type": "Regulator", "layer": "power"},
            {"id": "translator", "label": "Logic level translator", "type": "Communication", "layer": "compute"},
        ],
    }
    prototype = derive_virtual_prototype(architecture)
    profiles = {
        source_id: part.get("metadata", {}).get("visual_profile")
        for part in prototype["parts"]
        for source_id in part.get("source_component_ids", [])
    }
    assert profiles["housing"] == "enclosure_body"
    assert profiles["camera"] == "camera_module"
    assert profiles["imu"] == "imu_breakout"
    assert profiles["driver"] == "dual_motor_driver"
    assert profiles["contactor"] == "dc_contactor"
    assert profiles["fuse"] == "bolt_down_fuse"
    assert profiles["distribution"] == "busbar"
    assert profiles["regulator"] == "dc_dc_regulator"
    assert profiles["translator"] == "logic_level_translator"


def test_model_authored_only_normalization_does_not_fill_missing_components_or_relayout():
    architecture = architecture_fixture()
    raw = {
        "version": 1,
        "units": "mm",
        "assembly": {"id": "root_assembly", "name": "AI authored assembly"},
        "parts": [
            {
                "id": "ai_case",
                "source_component_ids": ["case"],
                "source_material_ids": ["case_part"],
                "source_node_ids": [],
                "name": "AI case",
                "category": "enclosure",
                "primitive": "rounded_box",
                "parent_id": "root_assembly",
                "transform_space": "world",
                "transform": {
                    "position": {"x": 123, "y": -45, "z": 35},
                    "rotation": {"x": 0, "y": 0, "z": 0.4},
                    "scale": {"x": 1, "y": 1, "z": 1},
                },
                "dimensions": {"x": 200, "y": 140, "z": 70},
                "placement_mode": "model_estimated",
                "metadata": {"visual_profile": "enclosure_body"},
            }
        ],
        "functional_regions": [],
        "assumptions": ["AI assumption"],
        "verification_items": [],
    }

    prototype, diagnostics = normalize_virtual_prototype(
        raw,
        architecture=architecture,
        model_authored_only=True,
    )

    assert diagnostics["model_authored_only"] is True
    assert diagnostics["derived"] is False
    assert [part["id"] for part in prototype["parts"]] == ["ai_case"]
    assert prototype["parts"][0]["transform"]["position"] == {"x": 123.0, "y": -45.0, "z": 35.0}
    assert prototype["assembly"]["source"] == "model"
    assert prototype["assumptions"] == ["AI assumption"]
    assert prototype["cad_model"]["bodies"] == []
    assert prototype["cad_model"]["features"] == []


def test_model_authored_only_empty_output_stays_empty_instead_of_deriving_geometry():
    prototype, diagnostics = normalize_virtual_prototype(
        {"version": 1, "units": "mm", "parts": []},
        architecture=architecture_fixture(),
        model_authored_only=True,
    )

    assert prototype["parts"] == []
    assert diagnostics["derived"] is False
    assert any("no valid physical parts" in warning.lower() for warning in diagnostics["warnings"])


def test_external_operator_computers_are_not_rendered_on_product():
    from architecture.virtual_prototype import component_is_off_product_external

    assert component_is_off_product_external({
        "label": "External operator laptop",
        "type": "External Interface",
        "layer": "compute",
    }) is True
    assert component_is_off_product_external({
        "label": "Onboard operator display",
        "type": "Computer",
        "layer": "compute",
    }) is False


def test_model_authored_drone_aliases_reconcile_frame_mounts_without_false_repair_errors():
    motors = []
    propellers = []
    stations = [
        ("front_right", 77.78, 77.78),
        ("rear_right", -77.78, 77.78),
        ("rear_left", -77.78, -77.78),
        ("front_left", 77.78, -77.78),
    ]
    for index, (station, x, y) in enumerate(stations, start=1):
        motor_id = f"motor_{station}"
        motors.append({
            "id": motor_id,
            "name": f"{station} 2207 brushless motor",
            "category": "motor",
            "primitive": "cylinder",
            "parent_id": "frame_main",
            "transform_space": "world",
            "transform": {
                "position": {"x": x, "y": y, "z": 24.5},
                "rotation": {"x": 0, "y": 0, "z": 0},
                "scale": {"x": 1, "y": 1, "z": 1},
            },
            "dimensions": {"x": 28.5, "y": 28.5, "z": 18},
            "metadata": {"visual_profile": "2207_outunner_motor", "station": station},
        })
        propellers.append({
            "id": f"prop_{station}",
            "name": f"5-inch tri-blade propeller {station}",
            "category": "propeller",
            "primitive": "ring",
            "parent_id": motor_id,
            "transform_space": "world",
            "transform": {
                "position": {"x": x, "y": y, "z": 35},
                "rotation": {"x": 0, "y": 0, "z": 0},
                "scale": {"x": 1, "y": 1, "z": 1},
            },
            "dimensions": {"x": 127, "y": 127, "z": 4},
            "metadata": {"visual_profile": "three_blade_5in_propeller", "station": station},
        })

    raw = {
        "version": 1,
        "units": "mm",
        "assembly": {"id": "root_assembly", "name": "5-inch analog FPV quadcopter"},
        "parts": [
            {
                "id": "frame_main",
                "name": "TBS Source One V5 5-inch carbon frame",
                "category": "structure",
                "primitive": "drone_frame",
                "parent_id": "root_assembly",
                "transform_space": "world",
                "transform": {
                    "position": {"x": 0, "y": 0, "z": 12},
                    "rotation": {"x": 0, "y": 0, "z": 0},
                    "scale": {"x": 1, "y": 1, "z": 1},
                },
                "dimensions": {"x": 225, "y": 225, "z": 8},
                "metadata": {
                    "visual_profile": "carbon_x_frame_freestyle",
                    "motor_diagonal_mm": 220,
                    "forward_axis": "+X",
                },
            },
            *motors,
            *propellers,
            {
                "id": "battery",
                "name": "1800mAh 4S LiPo battery",
                "category": "battery",
                "primitive": "rounded_box",
                "parent_id": "frame_main",
                "transform_space": "world",
                "transform": {
                    "position": {"x": -3, "y": 0, "z": 55},
                    "rotation": {"x": 0, "y": 0, "z": 0},
                    "scale": {"x": 1, "y": 1, "z": 1},
                },
                "dimensions": {"x": 105, "y": 35, "z": 34},
            },
            {
                "id": "battery_strap_front",
                "name": "Front battery retention strap",
                "category": "derived_retention",
                "primitive": "ring",
                "parent_id": "battery",
                "transform_space": "world",
                "transform": {
                    "position": {"x": 22, "y": 0, "z": 55},
                    "rotation": {"x": 90, "y": 0, "z": 0},
                    "scale": {"x": 1, "y": 1, "z": 1},
                },
                "dimensions": {"x": 45, "y": 42, "z": 3},
            },
        ],
        "functional_regions": [],
        "cad_model": {"version": 1, "units": "mm", "design_mode": "placement", "parameters": [], "sketches": [], "bodies": [], "features": [], "joints": []},
    }

    normalized, diagnostics = normalize_virtual_prototype(raw, architecture={}, model_authored_only=True)
    validation = validate_virtual_prototype(normalized, architecture={})
    by_id = {part["id"]: part for part in normalized["parts"]}

    assert len(by_id["frame_main"]["metadata"]["motor_mount_positions"]) == 4
    assert by_id["frame_main"]["metadata"]["motor_mount_source"] == "derived_from_authored_motor_centers"
    assert by_id["battery_strap_front"]["metadata"]["visual_profile"] == "battery_strap"
    assert diagnostics["render_attachment_metadata_reconciled"]
    assert not any(item["code"] == "PROTOTYPE.MULTIROTOR_MOTOR_COUNT" for item in validation["errors"])
    assert not any(item["code"] == "PROTOTYPE.MULTIROTOR_PROPELLER_COUNT" for item in validation["errors"])
    assert not any(item["code"] == "PROTOTYPE.MULTIROTOR_FRAME_MOUNT_MISALIGNED" for item in validation["errors"])
