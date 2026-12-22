from architecture.electronic_engine import run_electronic_engine


def _iface(identifier, name, kind, direction="passive", voltage=None, protocol="", role=""):
    value = {
        "id": identifier,
        "name": name,
        "pin": name,
        "interface_kind": kind,
        "kind": "resource" if kind in {"power_source", "power_input", "ground"} else "data",
        "direction": direction,
        "interface_role": role,
        "signal_roles": [],
    }
    if voltage is not None:
        value["voltage_domain"] = voltage if isinstance(voltage, dict) else {"nominal_v": voltage}
    if protocol:
        value["protocol"] = protocol
    return value


def _power_edge(identifier, source, target, source_if, target_if, source_pin, target_pin, net, classification):
    is_return = classification == "ground"
    return {
        "id": identifier,
        "from": source,
        "to": target,
        "source_component_id": source,
        "target_component_id": target,
        "source_interface_id": source_if,
        "target_interface_id": target_if,
        "from_interface_id": source_if,
        "to_interface_id": target_if,
        "source_pin": source_pin,
        "target_pin": target_pin,
        "from_pin": source_pin,
        "to_pin": target_pin,
        "classification": classification,
        "connection_kind": classification,
        "kind": "resource",
        "wire_kind": "power",
        "power_conductors": ["return" if is_return else "positive"],
        "net_id": net,
        "label": net,
    }


def test_unique_soil_sensor_analog_output_is_bound_to_the_free_adc():
    architecture = {
        "title": "Soil monitor",
        "components": [
            {
                "id": "mcu",
                "label": "STM32 controller",
                "type": "Controller",
                "category": "Controller",
                "capabilities": ["controller", "protocol_host", "consumes_power"],
                "typed_interfaces": [
                    _iface("mcu_adc", "PA0 ADC1_IN0", "data", "input", protocol="analog", role="analog_input"),
                    _iface("mcu_3v3", "3V3", "power_input", "input", 3.3),
                    _iface("mcu_gnd", "GND", "ground", "passive", 0.0),
                ],
            },
            {
                "id": "soil",
                "label": "DFRobot SEN0193 Soil Sensor",
                "type": "Sensor",
                "category": "Sensor",
                "capabilities": ["sensor", "protocol_device", "consumes_power"],
                "output_range_v": [0.0, 3.0],
                "typed_interfaces": [
                    _iface("soil_aout", "AOUT Analog output", "data", "output", protocol="analog", role="analog_output"),
                    _iface("soil_vcc", "VCC", "power_input", "input", {"min_v": 3.3, "max_v": 5.0}),
                    _iface("soil_gnd", "GND", "ground", "passive", 0.0),
                ],
            },
        ],
        "connections": [],
        "materials": [],
    }
    result = run_electronic_engine(architecture)
    blocker_rules = {issue.get("rule_id") for issue in result["structural_blockers"]}
    assert "ANALOG.MISSING_SIGNAL" not in blocker_rules
    analog_edges = [edge for edge in result["architecture"]["connections"] if edge.get("protocol") == "analog"]
    assert len(analog_edges) == 1
    assert analog_edges[0]["source_component_id"] == "soil"
    assert analog_edges[0]["target_interface_id"] == "mcu_adc"


def test_analog_binding_stays_blocked_when_two_adc_inputs_are_equally_valid():
    architecture = {
        "title": "Ambiguous ADC map",
        "components": [
            {
                "id": "mcu",
                "label": "MCU",
                "type": "Controller",
                "capabilities": ["controller", "protocol_host"],
                "typed_interfaces": [
                    _iface("adc0", "ADC0", "data", "input", protocol="analog"),
                    _iface("adc1", "ADC1", "data", "input", protocol="analog"),
                ],
            },
            {
                "id": "sensor",
                "label": "Analog sensor",
                "type": "Sensor",
                "capabilities": ["sensor", "protocol_device"],
                "typed_interfaces": [
                    _iface("sensor_out", "Analog output", "data", "output", protocol="analog"),
                ],
            },
        ],
        "connections": [],
        "materials": [],
    }
    result = run_electronic_engine(architecture)
    assert "ANALOG.MISSING_SIGNAL" in {issue.get("rule_id") for issue in result["structural_blockers"]}
    assert not [edge for edge in result["architecture"]["connections"] if edge.get("protocol") == "analog"]


def test_required_rc_snubber_is_connected_across_the_exact_load_nets():
    architecture = {
        "title": "Solenoid output",
        "components": [
            {
                "id": "battery",
                "label": "12 V battery",
                "type": "Power Source",
                "category": "Power Source",
                "capabilities": ["provides_power", "energy_storage"],
                "typed_interfaces": [
                    _iface("bat_pos", "12V", "power_source", "output", 12.0),
                    _iface("bat_gnd", "GND", "ground", "passive", 0.0),
                ],
            },
            {
                "id": "switch",
                "label": "MOSFET load switch",
                "type": "Driver",
                "category": "Driver",
                "capabilities": ["driver", "power_switching"],
                "typed_interfaces": [
                    _iface("switch_out", "SW_OUT", "power_source", "output", 12.0),
                    _iface("switch_ctrl", "GATE", "control", "input"),
                ],
            },
            {
                "id": "controller",
                "label": "Controller",
                "type": "Controller",
                "capabilities": ["controller"],
                "typed_interfaces": [_iface("ctrl_out", "GPIO", "control", "output")],
            },
            {
                "id": "coil",
                "label": "12 V solenoid coil",
                "type": "Actuator",
                "category": "Actuator",
                "capabilities": ["actuator", "inductive_load", "consumes_power"],
                "typed_interfaces": [
                    _iface("coil_pos", "COIL+", "power_input", "input", 12.0),
                    _iface("coil_return", "COIL-", "ground", "passive", 0.0),
                ],
            },
            {
                "id": "snubber",
                "part_id": "snubber",
                "label": "RC Snubber Network",
                "type": "Passive",
                "category": "Protection",
                "capabilities": ["passive"],
                "typed_interfaces": [],
            },
        ],
        "connections": [
            _power_edge("switch_to_coil", "switch", "coil", "switch_out", "coil_pos", "SW_OUT", "COIL+", "SWITCHED_COIL_12V", "positive_power"),
            _power_edge("battery_to_coil_return", "battery", "coil", "bat_gnd", "coil_return", "GND", "COIL-", "COIL_RETURN", "ground"),
            {
                "id": "controller_to_switch",
                "from": "controller",
                "to": "switch",
                "source_component_id": "controller",
                "target_component_id": "switch",
                "source_interface_id": "ctrl_out",
                "target_interface_id": "switch_ctrl",
                "source_pin": "GPIO",
                "target_pin": "GATE",
                "classification": "control",
                "connection_kind": "control",
                "kind": "control",
                "protocol": "gpio",
                "signal_role": "ENABLE",
                "signal_roles": ["ENABLE"],
            },
        ],
        "materials": [
            {
                "id": "snubber",
                "name": "RC snubber module",
                "exact_part": "KEMET P409CP224M275AH101 RC suppression module",
                "category": "Protection",
                "required": True,
                "selected_status": "selected",
                "why": "Required snubber directly across the solenoid coil operating nets.",
            }
        ],
    }
    result = run_electronic_engine(architecture)
    rules = {issue.get("rule_id") for issue in result["structural_blockers"]}
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED" not in rules
    snubber = next(component for component in result["architecture"]["components"] if component["id"] == "snubber")
    assert snubber["across_nets"] == ["SWITCHED_COIL_12V", "COIL_RETURN"]
    snubber_edges = [edge for edge in result["architecture"]["connections"] if "snubber" in str(edge.get("id"))]
    assert {edge.get("net_id") for edge in snubber_edges} == {"SWITCHED_COIL_12V", "COIL_RETURN"}


def test_miswired_5v_sensor_feed_is_replaced_with_a_3v3_domain():
    architecture = {
        "title": "Soil monitor with wrong logic rail",
        "components": [
            {
                "id": "logic_5v",
                "label": "Grounded 5 V logic supply",
                "type": "Power Source",
                "category": "Power Source",
                "capabilities": ["provides_power", "energy_storage"],
                "typed_interfaces": [
                    _iface("logic_5v_out", "5V_OUT", "power_source", "output", 5.0),
                    _iface("logic_5v_gnd", "GND", "ground", "passive", 0.0),
                ],
            },
            {
                "id": "mcu",
                "label": "Controller",
                "type": "Controller",
                "category": "Controller",
                "capabilities": ["controller", "protocol_host"],
                "typed_interfaces": [
                    _iface("mcu_adc", "ADC1_IN0", "data", "input", protocol="analog", role="analog_input"),
                ],
            },
            {
                "id": "soil",
                "label": "DFRobot SEN0193 Soil Sensor",
                "type": "Sensor",
                "category": "Sensor",
                "capabilities": ["sensor", "protocol_device", "consumes_power"],
                "typed_interfaces": [
                    _iface("soil_aout", "AOUT", "data", "output", protocol="analog", role="analog_output"),
                    _iface("soil_vcc", "3V3_INPUT", "power_input", "input", 3.3),
                    _iface("soil_gnd", "GND", "ground", "passive", 0.0),
                ],
            },
        ],
        "connections": [
            _power_edge(
                "wrong_5v_to_soil",
                "logic_5v",
                "soil",
                "logic_5v_out",
                "soil_vcc",
                "5V_OUT",
                "3V3_INPUT",
                "LOGIC_5V",
                "positive_power",
            ),
            _power_edge(
                "logic_return_to_soil",
                "logic_5v",
                "soil",
                "logic_5v_gnd",
                "soil_gnd",
                "GND",
                "GND",
                "LOGIC_RETURN",
                "ground",
            ),
        ],
        "materials": [],
    }

    result = run_electronic_engine(architecture)
    repaired = result["architecture"]
    blocker_rules = {issue.get("rule_id") for issue in result["structural_blockers"]}
    assert "INTERFACE.INCOMPATIBLE_ENDPOINTS" not in blocker_rules
    assert "ANALOG.MISSING_SIGNAL" not in blocker_rules
    assert not any(edge.get("id") == "wrong_5v_to_soil" for edge in repaired["connections"])

    soil_positive = [
        edge
        for edge in repaired["connections"]
        if edge.get("target_component_id") == "soil"
        and edge.get("classification") == "positive_power"
    ]
    assert len(soil_positive) == 1
    assert soil_positive[0]["source_component_id"] != "logic_5v"
    source = next(
        component
        for component in repaired["components"]
        if component.get("id") == soil_positive[0]["source_component_id"]
    )
    assert "3.3" in str(source.get("voltage") or source.get("output_voltage_v") or "")
    assert any(
        item.get("rule_id") == "REPAIR.MISWIRED_LOW_VOLTAGE_POWER_DOMAIN"
        for item in repaired.get("rejected_generated_connections") or []
    )
