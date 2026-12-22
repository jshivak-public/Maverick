from architecture.electronic_engine import run_electronic_engine
from architecture.validate import deduplicate_issues


def _iface(interface_id, component_id, pin, kind, direction, voltage=None, role=""):
    value = {
        "id": interface_id,
        "component_id": component_id,
        "owner_component_id": component_id,
        "name": pin,
        "pin": pin,
        "kind": kind,
        "interface_kind": kind,
        "direction": direction,
        "current_role": role or None,
        "required": True,
    }
    if voltage is not None:
        value["voltage_domain"] = voltage
    return value


def _edge(edge_id, source, target, source_pin, target_pin, classification, source_if, target_if, label, protocol=""):
    return {
        "id": edge_id,
        "from": source,
        "to": target,
        "source_component_id": source,
        "target_component_id": target,
        "from_pin": source_pin,
        "to_pin": target_pin,
        "source_pin": source_pin,
        "target_pin": target_pin,
        "source_interface_id": source_if,
        "target_interface_id": target_if,
        "from_interface_id": source_if,
        "to_interface_id": target_if,
        "classification": classification,
        "connection_kind": classification,
        "kind": "data" if classification in {"data", "control"} else "resource",
        "wire_kind": "signal" if classification in {"data", "control"} else "power",
        "label": label,
        "net_id": label,
        "protocol": protocol,
    }


def _architecture_without_source():
    return {
        "title": "Autonomous mobile indoor platform",
        "summary": "Untethered differential-drive robot with wheel encoders and a charging dock.",
        "requirements": ["Operate for six hours before returning to the charging dock."],
        "components": [
            {
                "id": "logic_5v",
                "label": "5 V logic converter",
                "type": "Regulator",
                "capabilities": ["power_conversion", "provides_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "pins": ["VIN", "GND_IN", "5V", "GND_OUT"],
                "typed_interfaces": [
                    _iface("logic_vin", "logic_5v", "VIN", "power_input", "input", {"min_v": 18.0, "nominal_v": 24.0, "max_v": 32.0}),
                    _iface("logic_gnd_in", "logic_5v", "GND_IN", "ground", "passive", 0.0),
                    _iface("logic_5v_out", "logic_5v", "5V", "power_source", "output", 5.0, "source"),
                    _iface("logic_gnd_out", "logic_5v", "GND_OUT", "ground", "passive", 0.0),
                ],
            },
            {
                "id": "stm32_controller",
                "label": "STM32 real-time controller",
                "type": "Controller",
                "capabilities": ["controller", "protocol_host", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "pins": ["5V", "GND", "PWM", "DIR"],
                "typed_interfaces": [
                    _iface("stm32_5v", "stm32_controller", "5V", "power_input", "input", 5.0),
                    _iface("stm32_gnd", "stm32_controller", "GND", "ground", "passive", 0.0),
                    _iface("stm32_pwm", "stm32_controller", "PWM", "control", "output"),
                ],
            },
            {
                "id": "motor_driver",
                "label": "24 V dual motor driver",
                "type": "Driver",
                "capabilities": ["driver", "consumes_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "pins": ["B+", "B-", "PWM", "M1", "M2"],
                "typed_interfaces": [
                    _iface("driver_bplus", "motor_driver", "B+", "power_input", "input", 24.0),
                    _iface("driver_bminus", "motor_driver", "B-", "ground", "passive", 0.0),
                    _iface("driver_pwm", "motor_driver", "PWM", "control", "input"),
                ],
            },
            {
                "id": "wheel_encoders",
                "label": "Wheel Encoders",
                "name": "CUI Devices incremental encoder kits",
                "type": "Sensor",
                "category": "Sensor",
                "quantity": 2,
                "capabilities": ["sensor", "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "pins": [],
                "typed_interfaces": [],
            },
        ],
        "connections": [
            _edge("logic_to_stm32_pos", "logic_5v", "stm32_controller", "5V", "5V", "positive_power", "logic_5v_out", "stm32_5v", "5V_LOGIC"),
            _edge("logic_to_stm32_gnd", "logic_5v", "stm32_controller", "GND_OUT", "GND", "ground", "logic_gnd_out", "stm32_gnd", "GND_COMMON"),
            _edge("stm32_to_driver_pwm", "stm32_controller", "motor_driver", "PWM", "PWM", "control", "stm32_pwm", "driver_pwm", "MOTOR_PWM", "gpio"),
        ],
        "materials": [],
    }


def test_missing_source_and_standalone_encoder_are_compiled_into_canonical_obligations():
    result = run_electronic_engine(_architecture_without_source())
    blockers = {(item.get("rule_id"), item.get("subject_id")) for item in result["structural_blockers"]}

    assert ("POWER.NO_SOURCE", "architecture") not in blockers
    assert ("GRAPH.ISOLATED_LIVE_COMPONENT", "wheel_encoders") not in blockers
    assert ("POWER.MISSING_POSITIVE", "wheel_encoders") not in blockers
    assert ("POWER.MISSING_RETURN", "wheel_encoders") not in blockers

    architecture = result["architecture"]
    source = next(item for item in architecture["components"] if item.get("id") == "provisional_operating_energy_source")
    assert source.get("provisional_selection") is True
    assert source.get("source_obligation", {}).get("status") == "unselected"
    assert source.get("source_obligation", {}).get("nominal_voltage_v") == 24.0

    encoder_edges = [edge for edge in architecture["connections"] if "wheel_encoders" in {edge.get("from"), edge.get("to")}]
    classes = {edge.get("classification") for edge in encoder_edges}
    data_edges = [edge for edge in encoder_edges if edge.get("protocol") == "encoder" and edge.get("classification") == "data"]
    assert "positive_power" in classes
    assert "ground" in classes
    assert sum(1 for edge in data_edges if str(edge.get("source_pin") or "").endswith("_A")) == 2
    assert sum(1 for edge in data_edges if str(edge.get("source_pin") or "").endswith("_B")) == 2


def test_power_no_source_duplicates_collapse_to_one_global_root():
    issues = [
        {
            "id": "POWER.NO_SOURCE",
            "rule_id": "POWER.NO_SOURCE",
            "severity": "structural_blocker",
            "category": "power_path",
            "subject_type": "architecture",
            "subject_id": "Architecture",
            "message": "The live electrical graph has power-consuming components but no real operating energy source.",
            "required_fields": ["power_source"],
        },
        {
            "id": "power_no_source",
            "code": "POWER.NO_SOURCE",
            "severity": "structural_blocker",
            "category": "power and ground",
            "subject_type": "Architecture",
            "subject_id": "architecture",
            "message": "The live electrical graph has power-consuming components but no real operating energy source.",
            "required_fields": [],
        },
    ]
    assert len(deduplicate_issues(issues)) == 1


def test_missing_source_and_encoder_closure_is_idempotent():
    first = run_electronic_engine(_architecture_without_source())
    second = run_electronic_engine(first["architecture"])
    architecture = second["architecture"]

    assert sum(1 for item in architecture["components"] if item.get("id") == "provisional_operating_energy_source") == 1
    encoder_edges = [
        edge for edge in architecture["connections"]
        if "wheel_encoders" in {edge.get("from"), edge.get("to")}
    ]
    unique_ids = {edge.get("id") for edge in encoder_edges}
    assert len(unique_ids) == len(encoder_edges)
    assert not any(item.get("rule_id") == "POWER.NO_SOURCE" for item in second["structural_blockers"])
    assert not any(
        item.get("rule_id") == "GRAPH.ISOLATED_LIVE_COMPONENT" and item.get("subject_id") == "wheel_encoders"
        for item in second["structural_blockers"]
    )
