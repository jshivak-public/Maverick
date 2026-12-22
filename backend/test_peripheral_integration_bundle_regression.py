from architecture.electronic_engine import run_electronic_engine


def _interface(interface_id, component_id, pin, kind, direction, voltage_domain="", **extra):
    return {
        "id": interface_id,
        "component_id": component_id,
        "name": pin,
        "pin": pin,
        "interface_kind": kind,
        "kind": kind,
        "direction": direction,
        "voltage_domain": voltage_domain,
        "confidence": 1.0,
        "source_of_truth": "regression_fixture",
        **extra,
    }


def _architecture_with_orphan_sensor_bank():
    return {
        "title": "Indoor rover peripheral integration regression",
        "components": [
            {
                "id": "battery_pack",
                "label": "25.6 V onboard battery",
                "type": "Power Source",
                "voltage": "25.6 V nominal",
                "capabilities": ["provides_power"],
                "pins": ["BAT+", "BAT-"],
                "typed_interfaces": [
                    _interface("battery_positive", "battery_pack", "BAT+", "power_source", "output", 25.6),
                    _interface("battery_return", "battery_pack", "BAT-", "ground", "passive", 0.0),
                ],
            },
            {
                "id": "logic_5v",
                "label": "5 V logic regulator",
                "type": "Regulator",
                "voltage": "9-36 V input, 5 V output",
                "input_voltage_min_v": 9.0,
                "input_voltage_max_v": 36.0,
                "output_voltage_v": 5.0,
                "capabilities": [
                    "power_conversion",
                    "provides_power",
                    "requires_positive_supply",
                    "requires_return",
                ],
                "pins": ["VIN+", "VIN-", "VOUT+", "VOUT-"],
                "typed_interfaces": [
                    _interface("logic_input", "logic_5v", "VIN+", "power_input", "input", {"min_v": 9.0, "max_v": 36.0}),
                    _interface("logic_input_return", "logic_5v", "VIN-", "ground", "passive", 0.0),
                    _interface("logic_output", "logic_5v", "VOUT+", "power_source", "output", 5.0, current_role="source"),
                    _interface("logic_output_return", "logic_5v", "VOUT-", "ground", "passive", 0.0),
                ],
            },
            {
                "id": "stm32_controller",
                "label": "STM32 real-time safety controller",
                "type": "Controller",
                "voltage": "5 V input; 3.3 V logic",
                "pins": ["5V", "GND", "SDA", "SCL", "PA1", "PA2"],
                "capabilities": ["requires_positive_supply", "requires_return"],
                "typed_interfaces": [
                    _interface("stm32_5v", "stm32_controller", "5V", "power_input", "input", 5.0),
                    _interface("stm32_gnd", "stm32_controller", "GND", "ground", "passive", 0.0),
                    _interface("stm32_sda", "stm32_controller", "SDA", "data", "bidirectional", protocol="i2c", signal_role="SDA", signal_roles=["SDA"]),
                    _interface("stm32_scl", "stm32_controller", "SCL", "data", "bidirectional", protocol="i2c", signal_role="SCL", signal_roles=["SCL"]),
                ],
            },
            {
                "id": "imu_sensor",
                "label": "IMU sensor",
                "type": "Sensor",
                "voltage": "3.3-5 V input",
                "pins": ["VIN", "GND", "SDA", "SCL"],
                "capabilities": ["sensor", "protocol_device", "requires_positive_supply", "requires_return"],
                "typed_interfaces": [
                    _interface("imu_sda", "imu_sensor", "SDA", "data", "bidirectional", protocol="i2c", signal_role="SDA", signal_roles=["SDA"]),
                    _interface("imu_scl", "imu_sensor", "SCL", "data", "bidirectional", protocol="i2c", signal_role="SCL", signal_roles=["SCL"]),
                ],
            },
            {
                "id": "ultrasonic_array",
                "label": "Four ultrasonic sensors",
                "type": "Sensor",
                "voltage": "5 V input",
                "pins": [],
                "capabilities": ["sensor", "protocol_device", "requires_positive_supply", "requires_return"],
            },
        ],
        "connections": [
            {
                "id": "battery_to_logic_positive",
                "from": "battery_pack",
                "to": "logic_5v",
                "source_component_id": "battery_pack",
                "target_component_id": "logic_5v",
                "from_pin": "BAT+",
                "to_pin": "VIN+",
                "source_interface_id": "battery_positive",
                "target_interface_id": "logic_input",
                "label": "VBAT_PROTECTED",
                "wire_kind": "power",
                "classification": "positive_power",
            },
            {
                "id": "battery_to_logic_return",
                "from": "battery_pack",
                "to": "logic_5v",
                "source_component_id": "battery_pack",
                "target_component_id": "logic_5v",
                "from_pin": "BAT-",
                "to_pin": "VIN-",
                "source_interface_id": "battery_return",
                "target_interface_id": "logic_input_return",
                "label": "GND_COMMON",
                "wire_kind": "power",
                "classification": "ground",
            },
            {
                "id": "logic_to_stm32_positive",
                "from": "logic_5v",
                "to": "stm32_controller",
                "source_component_id": "logic_5v",
                "target_component_id": "stm32_controller",
                "from_pin": "VOUT+",
                "to_pin": "5V",
                "source_interface_id": "logic_output",
                "target_interface_id": "stm32_5v",
                "label": "5V_LOGIC",
                "wire_kind": "power",
                "classification": "positive_power",
            },
            {
                "id": "logic_to_stm32_return",
                "from": "logic_5v",
                "to": "stm32_controller",
                "source_component_id": "logic_5v",
                "target_component_id": "stm32_controller",
                "from_pin": "VOUT-",
                "to_pin": "GND",
                "source_interface_id": "logic_output_return",
                "target_interface_id": "stm32_gnd",
                "label": "GND_COMMON",
                "wire_kind": "power",
                "classification": "ground",
            },
            {
                "id": "imu_sda",
                "from": "stm32_controller",
                "to": "imu_sensor",
                "source_component_id": "stm32_controller",
                "target_component_id": "imu_sensor",
                "from_pin": "SDA",
                "to_pin": "SDA",
                "source_interface_id": "stm32_sda",
                "target_interface_id": "imu_sda",
                "label": "I2C_SDA",
                "wire_kind": "data",
                "classification": "data",
                "protocol": "i2c",
                "signal_roles": ["SDA"],
            },
            {
                "id": "imu_scl",
                "from": "stm32_controller",
                "to": "imu_sensor",
                "source_component_id": "stm32_controller",
                "target_component_id": "imu_sensor",
                "from_pin": "SCL",
                "to_pin": "SCL",
                "source_interface_id": "stm32_scl",
                "target_interface_id": "imu_scl",
                "label": "I2C_SCL",
                "wire_kind": "data",
                "classification": "data",
                "protocol": "i2c",
                "signal_roles": ["SCL"],
            },
        ],
    }


def test_peripheral_bundle_compiler_clears_ultrasonic_and_imu_power_blockers():
    result = run_electronic_engine(_architecture_with_orphan_sensor_bank())
    blocker_rules = {issue["rule_id"] for issue in result["structural_blockers"]}
    assert blocker_rules.isdisjoint({
        "GRAPH.ISOLATED_LIVE_COMPONENT",
        "POWER.MISSING_POSITIVE",
        "POWER.MISSING_RETURN",
        "POWER.VOLTAGE_INCOMPATIBLE",
    })

    connections = result["architecture"]["connections"]
    ultrasonic_edges = [edge for edge in connections if "ultrasonic_array" in {edge.get("from"), edge.get("to")}]
    assert {edge.get("label") for edge in ultrasonic_edges} >= {
        "ULTRASONIC_TRIGGER_BUNDLE",
        "ULTRASONIC_ECHO_BUNDLE",
        "5V_SENSOR_SUPPLY",
        "GND_COMMON",
    }
    imu_supply = next(edge for edge in connections if edge.get("to") == "imu_sensor" and edge.get("classification") == "positive_power")
    assert imu_supply.get("from") == "logic_5v"
    assert imu_supply.get("from_pin") == "VOUT+"


def test_converter_output_domain_wins_over_its_broad_input_range():
    result = run_electronic_engine(_architecture_with_orphan_sensor_bank())
    imu = next(component for component in result["architecture"]["components"] if component["id"] == "imu_sensor")
    vin = next(interface for interface in imu["typed_interfaces"] if interface.get("pin") == "VIN")
    assert vin.get("voltage_domain") == 5.0
    assert not any(issue["rule_id"] == "POWER.VOLTAGE_INCOMPATIBLE" for issue in result["issues"])


def test_synthesized_harness_entities_inherit_canonical_traceability():
    architecture = _architecture_with_orphan_sensor_bank()
    for component in architecture["components"]:
        component["traceability_paths"] = [{
            "root_id": "req_peripheral_integration",
            "path": [component["id"], "req_peripheral_integration"],
        }]

    result = run_electronic_engine(architecture)
    synthesized = [
        edge for edge in result["architecture"]["connections"]
        if edge.get("repair_rule") == "ARCHITECTURE.FIRST_PASS_HARNESS"
    ]

    assert synthesized
    assert all(edge.get("traceability_paths") for edge in synthesized)
    assert all(
        edge["traceability_paths"][0]["root_id"] == "req_peripheral_integration"
        for edge in synthesized
    )
