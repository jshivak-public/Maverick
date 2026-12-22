from schematic_compiler import _complete_common_embedded_interfaces, compile_architecture_schematic, compiler_issues


def architecture():
    return {
        "title": "Generic mobile machine",
        "summary": "Controller uses I2C distance sensors and fail-safe contactor control.",
        "components": [
            {"id":"battery","label":"24 V battery","type":"Power Source","pins":["BAT+","BAT-"],"interfaces":["BAT+","BAT-"]},
            {"id":"main_fuse","label":"Main fuse","type":"Passive","pins":["LINE","LOAD"]},
            {"id":"contactor","label":"Drive contactor","type":"Driver","pins":["MAIN_IN","MAIN_OUT","COIL+","COIL-"]},
            {"id":"buck","label":"5 V buck regulator","type":"Regulator","pins":["VIN+","VIN-","VOUT","GND_OUT"]},
            {"id":"controller","label":"NUCLEO-F405RG","type":"Controller","pins":["5V","GND","3V3","SDA","SCL","HEARTBEAT"]},
            {"id":"sensor_a","label":"Front distance sensor","type":"Sensor","interfaces":["I2C"],"pins":["VIN","GND","SDA","SCL","XSHUT"]},
            {"id":"sensor_b","label":"Side range sensor","type":"Sensor","interfaces":["I2C"],"pins":["VIN","GND","SDA","SCL","XSHUT"]},
            {"id":"imu","label":"I2C IMU","type":"Sensor","interfaces":["I2C"],"pins":["VIN","GND","SDA","SCL"]},
            {"id":"estop","label":"Emergency stop","type":"Passive","pins":["COM","NC"]},
            {"id":"watchdog","label":"Hardware watchdog","type":"Controller","pins":["24V","GND","HEARTBEAT","SAFE_COM","SAFE_OUT"]},
        ],
        "connections": [
            {"id":"c1","from":"battery","to":"main_fuse","from_pin":"BAT+","to_pin":"LINE","wire_kind":"power"},
            {"id":"c2","from":"main_fuse","to":"contactor","from_pin":"LOAD","to_pin":"MAIN_IN","wire_kind":"power"},
            {"id":"c3","from":"battery","to":"buck","from_pin":"BAT-","to_pin":"VIN-","wire_kind":"power","label":"GND_COMMON"},
            {"id":"c4","from":"buck","to":"controller","from_pin":"VOUT","to_pin":"5V","wire_kind":"power"},
            {"id":"c5","from":"buck","to":"controller","from_pin":"GND_OUT","to_pin":"GND","wire_kind":"power","label":"GND_COMMON"},
            {"id":"c6","from":"controller","to":"imu","from_pin":"SDA/SCL","to_pin":"SDA/SCL","wire_kind":"data","label":"I2C"},
        ],
        "assumptions": ["Controller heartbeat loss must stop traction."],
    }


def test_blanket_completion_powers_distance_and_range_sensor_names_and_materializes_i2c_drops():
    completed, records = _complete_common_embedded_interfaces(architecture())
    edges = completed["connections"]
    for target in ("sensor_a", "sensor_b", "imu"):
        assert any(e.get("to") == target and e.get("to_pin") == "VIN" for e in edges)
        assert any(e.get("to") == target and e.get("to_pin") == "GND" for e in edges)
        assert any(e.get("to") == target and e.get("to_pin") == "SDA" for e in edges)
        assert any(e.get("to") == target and e.get("to_pin") == "SCL" for e in edges)
    assert any(r.get("kind") == "complete_shared_i2c_drop" for r in records)


def test_blanket_completion_compiles_without_sensor_power_or_missing_i2c_connection_blockers():
    plan = compile_architecture_schematic(architecture())
    issues = compiler_issues(plan, plan["compiled_architecture"])
    bad = {item.get("code") for item in issues}
    assert "POWER_INPUT_UNCONNECTED" not in bad
    assert "ARCHITECTURE_CONNECTION_NOT_COMPILED" not in bad
