from schematic_support import infer_support_requirements
from schematic_validation import log_schematic_wiring, validate_schematic_state


def _trace(start, end, net_id, *, label="", net_class="signal"):
    return {
        "points": [{"pinId": start}, {"pinId": end}],
        "netId": net_id,
        "netClass": net_class,
        "label": label,
    }


def _logic_state():
    return {
        "schematicParts": [
            {
                "id": "source",
                "type": "Power Source",
                "label": "Logic supply",
                "pins": [
                    {"number": "1", "label": "3V3", "electrical_type": "power"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                ],
            },
            {
                "id": "controller",
                "type": "Controller",
                "label": "Controller",
                "pins": [
                    {"number": "1", "label": "VCC", "electrical_type": "power"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                    {"number": "3", "label": "SDA", "electrical_type": "open_drain"},
                    {"number": "4", "label": "SCL", "electrical_type": "open_drain"},
                ],
            },
            {
                "id": "peripheral",
                "type": "Sensor",
                "label": "Peripheral",
                "pins": [
                    {"number": "1", "label": "VDD", "electrical_type": "power"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                    {"number": "3", "label": "SDA", "electrical_type": "open_drain"},
                    {"number": "4", "label": "SCL", "electrical_type": "open_drain"},
                ],
            },
        ],
        "traces": [
            _trace("source-pin-1", "controller-pin-1", "3V3", net_class="power"),
            _trace("controller-pin-1", "peripheral-pin-1", "3V3", net_class="power"),
            _trace("source-pin-2", "controller-pin-2", "GND", net_class="return"),
            _trace("controller-pin-2", "peripheral-pin-2", "GND", net_class="return"),
            _trace("controller-pin-3", "peripheral-pin-3", "SDA", label="I2C SDA"),
            _trace("controller-pin-4", "peripheral-pin-4", "SCL", label="I2C SCL"),
        ],
    }


def test_infers_local_decoupling_and_open_drain_pullups_without_product_rules():
    analysis = infer_support_requirements(_logic_state())
    requirements = analysis["requirements"]
    assert analysis["counts"] == {"decoupling": 2, "pullup": 2}
    assert {item["targetPartId"] for item in requirements if item["kind"] == "decoupling"} == {
        "controller",
        "peripheral",
    }
    assert {item["signalNetId"] for item in requirements if item["kind"] == "pullup"} == {"SDA", "SCL"}
    assert any(
        decision["kind"] == "pullup" and decision["status"] == "required_pending"
        for decision in analysis["decisions"]
    )


def test_existing_support_components_satisfy_requirements_idempotently():
    state = _logic_state()
    state["schematicParts"].extend([
        {
            "id": "c1",
            "type": "capacitor",
            "label": "100 nF",
            "pins": [{"number": "A", "label": "A"}, {"number": "B", "label": "B"}],
        },
        {
            "id": "r1",
            "type": "resistor",
            "label": "4.7 kOhm",
            "pins": [{"number": "A", "label": "A"}, {"number": "B", "label": "B"}],
        },
    ])
    state["traces"].extend([
        _trace("c1-pin-A", "controller-pin-1", "3V3", net_class="power"),
        _trace("c1-pin-B", "controller-pin-2", "GND", net_class="return"),
        _trace("r1-pin-A", "source-pin-1", "3V3", net_class="power"),
        _trace("r1-pin-B", "controller-pin-3", "SDA"),
    ])
    analysis = infer_support_requirements(state)
    assert not any(
        item["kind"] == "decoupling" and item["targetPartId"] == "controller"
        for item in analysis["requirements"]
    )
    assert not any(
        item["kind"] == "pullup" and item.get("signalNetId") == "SDA"
        for item in analysis["requirements"]
    )
    assert any(item["kind"] == "pullup" and item.get("signalNetId") == "SCL" for item in analysis["requirements"])


def test_ordinary_analog_signal_does_not_infer_pullup():
    state = _logic_state()
    state["schematicParts"][1]["pins"][2] = {
        "number": "3",
        "label": "AUDIO_IN",
        "electrical_type": "analog_input",
    }
    state["schematicParts"][2]["pins"][2] = {
        "number": "3",
        "label": "AUDIO_OUT",
        "electrical_type": "analog_output",
    }
    state["traces"][4] = _trace("controller-pin-3", "peripheral-pin-3", "AUDIO", label="Analog audio")
    state["traces"] = [trace for trace in state["traces"] if trace.get("netId") != "SCL"]
    analysis = infer_support_requirements(state)
    assert analysis["counts"]["pullup"] == 0
    assert any(
        decision["kind"] == "pullup" and decision["status"] == "not_required"
        for decision in analysis["decisions"]
    )


def test_uart_and_smartaudio_do_not_infer_fake_pullups_and_record_the_decision():
    state = _logic_state()
    state["schematicParts"][1]["pins"][2] = {
        "number": "3", "label": "CRSF TX", "electrical_type": "output"
    }
    state["schematicParts"][2]["pins"][2] = {
        "number": "3", "label": "CRSF RX", "electrical_type": "input"
    }
    state["schematicParts"][1]["pins"][3] = {
        "number": "4", "label": "SmartAudio TX", "electrical_type": "output"
    }
    state["schematicParts"][2]["pins"][3] = {
        "number": "4", "label": "SmartAudio RX", "electrical_type": "input"
    }
    state["traces"][4] = _trace("controller-pin-3", "peripheral-pin-3", "CRSF_UART", label="CRSF UART")
    state["traces"][5] = _trace("controller-pin-4", "peripheral-pin-4", "SMARTAUDIO", label="SmartAudio")
    analysis = infer_support_requirements(state)
    assert analysis["counts"]["pullup"] == 0
    assert next(item for item in analysis["decisions"] if item["kind"] == "pullup") == {
        "kind": "pullup",
        "status": "not_required",
        "required": False,
        "net_ids": [],
        "reason": "Pull-ups are not required from the available interface evidence; no open-drain or open-collector net is represented.",
        "provenance": "deterministic_support_policy",
    }


def test_validation_surfaces_support_decisions_even_when_no_part_is_added():
    state = _logic_state()
    state["traces"] = [trace for trace in state["traces"] if trace.get("netId") not in {"SDA", "SCL"}]
    state["schematicParts"][1]["pins"] = state["schematicParts"][1]["pins"][:2]
    state["schematicParts"][2]["pins"] = state["schematicParts"][2]["pins"][:2]
    result = validate_schematic_state(state)
    assert next(
        item for item in result["support_decisions"] if item["kind"] == "pullup"
    )["status"] == "not_required"
    assert any(issue["code"] == "SCHEMATIC.SUPPORT_DECISION" for issue in result["issues"])


def test_deterministic_decoupling_policy_records_when_it_overrides_model_advice():
    state = _logic_state()
    state["schematicSupportDecisions"] = [{
        "kind": "decoupling",
        "target_ids": ["controller"],
        "decision": "No external decoupling should be added.",
    }]
    analysis = infer_support_requirements(state)
    decision = next(
        item for item in analysis["decisions"]
        if item["kind"] == "decoupling" and item["target_part_id"] == "controller"
    )
    assert decision["model_decision"] == "No external decoupling should be added."
    assert decision["effective_decision"] == "required"
    assert decision["override_source"] == "deterministic_support_policy"


def test_validation_returns_focusable_support_requirements():
    result = validate_schematic_state(_logic_state())
    support_issues = [issue for issue in result["issues"] if issue["code"] == "SCHEMATIC.SUPPORT_REQUIRED"]
    assert support_issues
    assert all(issue["focus"].get("partId") for issue in support_issues)
    assert result["support_counts"] == {"decoupling": 2, "pullup": 2}


def test_terminal_wiring_log_includes_endpoints_and_support(capsys):
    state = _logic_state()
    result = validate_schematic_state(state)
    log_schematic_wiring(state, result, request_id="test-log")
    output = capsys.readouterr().out
    assert "[maverick schematic test-log]" in output
    assert "Controller:VCC" in output
    assert "Peripheral:VDD" in output
    assert "support pending kind=decoupling" in output


def test_decoupling_targets_supply_inputs_not_regulator_outputs():
    state = {
        "schematicParts": [
            {
                "id": "source",
                "type": "Power Source",
                "label": "Battery",
                "pins": [
                    {"number": "1", "label": "VBAT", "electrical_type": "power_out"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                ],
            },
            {
                "id": "regulator",
                "type": "Regulator",
                "label": "Regulator",
                "pins": [
                    {"number": "1", "label": "VIN", "electrical_type": "power_in"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                    {"number": "3", "label": "VOUT", "electrical_type": "power_out"},
                ],
            },
            {
                "id": "load",
                "type": "Controller",
                "label": "Load",
                "pins": [
                    {"number": "1", "label": "VCC", "electrical_type": "power_in"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                ],
            },
        ],
        "traces": [
            _trace("source-pin-1", "regulator-pin-1", "VBAT", net_class="power"),
            _trace("source-pin-2", "regulator-pin-2", "GND", net_class="return"),
            _trace("regulator-pin-3", "load-pin-1", "5V", net_class="power"),
            _trace("regulator-pin-2", "load-pin-2", "GND", net_class="return"),
        ],
    }
    requirements = infer_support_requirements(state)["requirements"]
    regulator_decoupling = [
        item
        for item in requirements
        if item.get("kind") == "decoupling" and item.get("targetPartId") == "regulator"
    ]
    assert len(regulator_decoupling) == 1
    assert regulator_decoupling[0]["positivePinId"] == "regulator-pin-1"
    assert not any(
        item.get("positivePinId") == "regulator-pin-3"
        for item in requirements
    )



def test_compact_battery_input_pin_names_infer_one_local_bypass_without_fabricating_pullups():
    state = {
        "schematicParts": [
            {
                "id": "battery",
                "type": "Power Source",
                "label": "Battery",
                "pins": [
                    {"number": "1", "label": "BT2.0 +", "electrical_type": "unspecified"},
                    {"number": "2", "label": "BT2.0 -", "electrical_type": "unspecified"},
                ],
            },
            {
                "id": "module",
                "type": "blank_ic",
                "architectureType": "Controller",
                "label": "Integrated active module",
                "pins": [
                    {"number": "1", "label": "BT+", "name": "BT+", "function": "BT+", "electrical_type": "unspecified"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                    {"number": "3", "label": "M1 A", "electrical_type": "unspecified"},
                ],
            },
            {
                "id": "load",
                "type": "Actuator",
                "label": "Load",
                "pins": [{"number": "1", "label": "A"}],
            },
        ],
        "traces": [
            _trace("battery-pin-1", "module-pin-1", "VBAT:1", net_class="VBAT"),
            _trace("battery-pin-2", "module-pin-2", "GND:1", net_class="GND"),
            _trace("module-pin-3", "load-pin-1", "MOTOR_PHASE:1", label="Motor phase"),
        ],
    }
    analysis = infer_support_requirements(state)
    assert analysis["counts"] == {"decoupling": 1, "pullup": 0}
    requirement = analysis["requirements"][0]
    assert requirement["positivePinId"] == "module-pin-1"
    assert requirement["returnPinId"] == "module-pin-2"


def test_self_contained_modules_do_not_get_duplicate_external_decoupling_requirements():
    state = _logic_state()
    state["schematicParts"][1]["moduleLevel"] = True
    analysis = infer_support_requirements(state)
    decoupling_targets = {
        item["targetPartId"]
        for item in analysis["requirements"]
        if item["kind"] == "decoupling"
    }
    assert "controller" not in decoupling_targets
    assert "peripheral" in decoupling_targets


def test_pullups_prefer_connected_3v3_source_output_over_controller_5v_input():
    state = {
        "schematicParts": [
            {
                "id": "source",
                "type": "Power Source",
                "label": "5 V source",
                "pins": [
                    {"number": "1", "label": "5V", "electrical_type": "power_out"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                ],
            },
            {
                "id": "controller",
                "type": "Controller",
                "label": "Controller board",
                "moduleLevel": True,
                "pins": [
                    {"number": "1", "label": "5V", "electrical_type": "power_in"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                    {"number": "3", "label": "3V3", "electrical_type": "power_out"},
                    {"number": "4", "label": "SDA", "electrical_type": "open_drain"},
                    {"number": "5", "label": "SCL", "electrical_type": "open_drain"},
                ],
            },
            {
                "id": "sensor",
                "type": "Sensor",
                "label": "Sensor module",
                "moduleLevel": True,
                "pins": [
                    {"number": "1", "label": "VIN", "electrical_type": "power_in"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                    {"number": "3", "label": "SDA", "electrical_type": "open_drain"},
                    {"number": "4", "label": "SCL", "electrical_type": "open_drain"},
                ],
            },
        ],
        "traces": [
            _trace("source-pin-1", "controller-pin-1", "5V", net_class="power"),
            _trace("source-pin-2", "controller-pin-2", "GND", net_class="return"),
            _trace("controller-pin-3", "sensor-pin-1", "3V3", net_class="power"),
            _trace("controller-pin-2", "sensor-pin-2", "GND", net_class="return"),
            _trace("controller-pin-4", "sensor-pin-3", "SDA", label="I2C SDA"),
            _trace("controller-pin-5", "sensor-pin-4", "SCL", label="I2C SCL"),
        ],
    }
    analysis = infer_support_requirements(state)
    pullups = [item for item in analysis["requirements"] if item["kind"] == "pullup"]
    assert {item["signalNetId"] for item in pullups} == {"SDA", "SCL"}
    assert {item["supplyNetId"] for item in pullups} == {"3V3"}
