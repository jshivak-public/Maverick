"""End-to-end acceptance coverage for the eight bounded Schematic Agent commands."""

from copy import deepcopy

from schematic_agent import _deterministic_command
from schematic_patch import apply_patch, explain_history_record, preview_patch


def verified_component_library():
    def pin(part, number, label, **extra):
        return {
            "number": str(number),
            "label": label,
            "physical_terminal_id": f"terminal:{part}:{number}",
            "physical_terminal_status": "user_verified",
            "physical_terminal_authority": True,
            "source": {"kind": "user_verified", "reference": f"test:{part}"},
            **extra,
        }

    return {
        "esp32_devkit_v1": {
            "library_key": "esp32_devkit_v1", "type": "board_module", "name": "ESP32 DevKit V1", "partNumber": "ESP32-DEVKIT-V1",
            "pins": [
                pin("esp32", 1, "VIN", electricalType="power_input", voltageDomain="5V"),
                pin("esp32", 2, "3V3", electricalType="power_output", voltageDomain="3V3"),
                pin("esp32", 3, "GND", electricalType="ground", voltageDomain="GND"),
                pin("esp32", 4, "GPIO21", aliases=["SDA"], electricalType="bidirectional", protocol="I2C"),
                pin("esp32", 5, "GPIO22", aliases=["SCL"], electricalType="bidirectional", protocol="I2C"),
                pin("esp32", 10, "TX0", electricalType="output", protocol="UART"),
                pin("esp32", 11, "RX0", electricalType="input", protocol="UART"),
            ],
        },
        "ina219": {
            "library_key": "ina219", "type": "bare_ic", "name": "INA219 Current Monitor", "partNumber": "INA219",
            "pins": [
                pin("ina219", 1, "VIN+", electricalType="power_input", voltageDomain="SENSE_HIGH"),
                pin("ina219", 2, "VIN-", electricalType="power_output", voltageDomain="SENSE_HIGH"),
                pin("ina219", 3, "GND", electricalType="ground", voltageDomain="GND"),
                pin("ina219", 4, "VCC", electricalType="power_input", voltageDomain="3V3_5V"),
                pin("ina219", 5, "SCL", electricalType="bidirectional", protocol="I2C"),
                pin("ina219", 6, "SDA", electricalType="bidirectional", protocol="I2C"),
            ],
        },
        "resistor": {
            "library_key": "resistor", "type": "resistor", "name": "Resistor",
            "pins": [pin("resistor", 1, "A"), pin("resistor", 2, "B")],
        },
        "uart_connector_4": {
            "library_key": "uart_connector_4", "type": "connector", "name": "4-pin UART Connector",
            "pins": [
                pin("uart4", 1, "VCC", electricalType="power_input"),
                pin("uart4", 2, "GND", electricalType="ground", voltageDomain="GND"),
                pin("uart4", 3, "TX", electricalType="output", protocol="UART"),
                pin("uart4", 4, "RX", electricalType="input", protocol="UART"),
            ],
        },
    }


def common(revision, architecture_revision, op, operation_id, **extra):
    return {
        "operation_id": operation_id,
        "op": op,
        "atomic_group_id": "acceptance_group",
        "reason": "Acceptance scenario",
        "expected_schematic_revision": revision,
        "architecture_source_revision": architecture_revision,
        "evidence_ids": [],
        "approval_required": True,
        "preconditions": [],
        "expected_result": {},
        **extra,
    }


def program(revision, architecture_revision, intent, operations, *, parts=(), nets=(), request_id="acceptance"):
    return {
        "schema_version": "1.0",
        "command_type": "patch",
        "request_id": request_id,
        "base_schematic_revision": revision,
        "base_architecture_revision": architecture_revision,
        "intent_summary": intent,
        "assumptions": [],
        "affected_part_ids": list(parts),
        "affected_net_ids": list(nets),
        "operations": operations,
    }


def controller_monitor_state():
    return {
        "schematicRevision": 12,
        "architectureSourceRevision": 17,
        "schematicSyncStatus": "synced",
        "componentLibrary": verified_component_library(),
        "schematicParts": [
            {
                "id": "battery",
                "label": "Battery",
                "type": "Power Source",
                "x": 0,
                "y": 0,
                "pins": [
                    {"number": "1", "label": "BAT+", "electricalType": "power_output", "voltageDomain": "VBAT"},
                    {"number": "2", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
                ],
            },
            {
                "id": "arduino",
                "label": "Arduino Nano",
                "reference": "U1",
                "x": 200,
                "y": 40,
                "pins": [
                    {"number": "1", "label": "VIN", "electricalType": "power_input", "voltageDomain": "VBAT"},
                    {"number": "2", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
                    {"number": "3", "label": "SDA", "electricalType": "bidirectional", "protocol": "I2C"},
                    {"number": "4", "label": "SCL", "electricalType": "bidirectional", "protocol": "I2C"},
                ],
            },
            {
                "id": "driver",
                "label": "Motor Driver",
                "x": 420,
                "y": 40,
                "pins": [
                    {"number": "1", "label": "VIN", "electricalType": "power_input", "voltageDomain": "VBAT"},
                    {"number": "2", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
                ],
            },
        ],
        "traces": [
            {"id": "vbat_driver", "points": [{"pinId": "battery-pin-1"}, {"pinId": "driver-pin-1"}], "netId": "vbat_driver", "netClass": "VBAT", "manual": True},
            {"id": "vbat_mcu", "points": [{"pinId": "battery-pin-1"}, {"pinId": "arduino-pin-1"}], "netId": "vbat_mcu", "netClass": "VBAT", "manual": True},
            {"id": "gnd_driver", "points": [{"pinId": "battery-pin-2"}, {"pinId": "driver-pin-2"}], "netId": "gnd", "netClass": "GND", "manual": True},
            {"id": "gnd_mcu", "points": [{"pinId": "battery-pin-2"}, {"pinId": "arduino-pin-2"}], "netId": "gnd", "netClass": "GND", "manual": True},
        ],
        "schematicEvidenceRecords": [{"id": "driver_doc", "part_id": "driver", "summary": "verified motor driver evidence"}],
    }


def scenario_a_program():
    revision, architecture_revision = 12, 17
    operations = [
        common(
            revision,
            architecture_revision,
            "replace_part",
            "replace_controller",
            part_id="arduino",
            replacement={"library_key": "esp32_devkit_v1"},
            preserve={"instance_id": True, "position": True, "rotation": True, "reference": True, "user_label": True, "unrelated_metadata": True},
            pin_map=[
                {"old_pin_id": "arduino-pin-1", "new_pin_name": "VIN", "net_id": "vbat_mcu"},
                {"old_pin_id": "arduino-pin-2", "new_pin_name": "GND", "net_id": "gnd"},
            ],
        ),
        common(
            revision,
            architecture_revision,
            "add_part",
            "add_ina219",
            part={"id": "ina219_1", "library_key": "ina219", "reference": "U2"},
            placement_hint={"near_part_id": "driver", "relationship": "upstream", "preserve_existing_layout": True},
        ),
        common(
            revision,
            architecture_revision,
            "disconnect_net",
            "split_driver_supply",
            net_id="vbat_driver",
            endpoints=[{"pin_id": "battery-pin-1"}, {"pin_id": "driver-pin-1"}],
        ),
        common(revision, architecture_revision, "connect_net", "sense_in", net={"id": "sense_in", "label": "VBAT sense input", "net_class": "VBAT"}, endpoints=[{"pin_id": "battery-pin-1"}, {"pin_id": "ina219_1-pin-1"}]),
        common(revision, architecture_revision, "connect_net", "sense_out", net={"id": "sense_out", "label": "VBAT sensed output", "net_class": "VBAT"}, endpoints=[{"pin_id": "ina219_1-pin-2"}, {"pin_id": "driver-pin-1"}]),
        common(revision, architecture_revision, "connect_net", "ina_vcc", net={"id": "3v3_monitor", "label": "3V3", "net_class": "3V3"}, endpoints=[{"pin_id": "arduino-pin-2"}, {"pin_id": "ina219_1-pin-4"}]),
        common(revision, architecture_revision, "connect_net", "ina_gnd", net={"id": "gnd", "label": "GND", "net_class": "GND"}, endpoints=[{"pin_id": "battery-pin-2"}, {"pin_id": "ina219_1-pin-3"}]),
        common(revision, architecture_revision, "connect_net", "ina_sda", net={"id": "i2c_sda", "label": "SDA", "net_class": "I2C"}, endpoints=[{"pin_id": "arduino-pin-4"}, {"pin_id": "ina219_1-pin-6"}]),
        common(revision, architecture_revision, "connect_net", "ina_scl", net={"id": "i2c_scl", "label": "SCL", "net_class": "I2C"}, endpoints=[{"pin_id": "arduino-pin-5"}, {"pin_id": "ina219_1-pin-5"}]),
    ]
    return program(
        revision,
        architecture_revision,
        "Replace Arduino with ESP32 and add INA219 current sensing",
        operations,
        parts=["arduino", "ina219_1", "battery", "driver"],
        nets=["vbat_driver", "sense_in", "sense_out", "3v3_monitor", "gnd", "i2c_sda", "i2c_scl"],
        request_id="scenario_a",
    )


def test_scenario_a_replace_controller_and_add_current_monitor_preserves_unrelated_state():
    original = controller_monitor_state()
    driver_before = deepcopy(next(part for part in original["schematicParts"] if part["id"] == "driver"))
    evidence_before = deepcopy(original["schematicEvidenceRecords"])
    preview = preview_patch(original, scenario_a_program(), 12, 17)
    assert preview["status"] == "preview_ready", preview.get("errors") or preview.get("validation_after")
    candidate = preview["preview_state"]
    controller = next(part for part in candidate["schematicParts"] if part["id"] == "arduino")
    assert controller["library_key"] == "esp32_devkit_v1"
    assert (controller["x"], controller["y"], controller["reference"]) == (200, 40, "U1")
    assert next(part for part in candidate["schematicParts"] if part["id"] == "driver") == driver_before
    assert candidate["schematicEvidenceRecords"] == evidence_before
    assert any(part["id"] == "ina219_1" for part in candidate["schematicParts"])
    assert "vbat_driver" not in {trace["netId"] for trace in candidate["traces"]}
    assert {"sense_in", "sense_out", "i2c_sda", "i2c_scl"}.issubset({trace["netId"] for trace in candidate["traces"]})
    applied = apply_patch(original, scenario_a_program(), 12, 17, preview_fingerprint=preview["preview_fingerprint"], user_approved=True)
    assert applied["ok"] and applied["schematic_revision_after"] == 13


def test_scenario_b_replace_mcu_only_preserves_unaffected_manual_route():
    original = controller_monitor_state()
    patch = scenario_a_program()
    patch["request_id"] = "scenario_b"
    patch["intent_summary"] = "Replace MCU only"
    patch["operations"] = patch["operations"][:1]
    patch["affected_part_ids"] = ["arduino"]
    patch["affected_net_ids"] = ["vbat_mcu", "gnd"]
    preview = preview_patch(original, patch, 12, 17)
    assert preview["status"] in {"preview_ready", "unsafe_preview"}
    untouched_driver_trace = next(trace for trace in preview["preview_state"]["traces"] if trace["id"] == "vbat_driver")
    assert untouched_driver_trace == original["traces"][0]
    assert preview["diff"]["untouched_parts"] >= 2


def spi_state():
    return {
        "schematicRevision": 3,
        "architectureSourceRevision": 3,
        "componentLibrary": verified_component_library(),
        "schematicParts": [
            {"id": "mcu", "label": "MCU", "pins": [
                {"number": "1", "label": "SDA", "protocol": "I2C", "electricalType": "bidirectional"},
                {"number": "2", "label": "SCL", "protocol": "I2C", "electricalType": "bidirectional"},
                {"number": "3", "label": "SCLK", "protocol": "SPI", "electricalType": "output"},
                {"number": "4", "label": "MOSI", "protocol": "SPI", "electricalType": "output"},
                {"number": "5", "label": "MISO", "protocol": "SPI", "electricalType": "input"},
                {"number": "6", "label": "CS", "protocol": "SPI", "electricalType": "output"},
                {"number": "7", "label": "3V3", "electricalType": "power_output", "voltageDomain": "3V3"},
                {"number": "8", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
            ]},
            {"id": "sensor", "label": "Sensor", "protocol": "I2C", "pins": [
                {"number": "1", "label": "SDA", "protocol": "I2C", "electricalType": "bidirectional"},
                {"number": "2", "label": "SCL", "protocol": "I2C", "electricalType": "bidirectional"},
                {"number": "3", "label": "SCLK", "protocol": "SPI", "electricalType": "input"},
                {"number": "4", "label": "MOSI", "protocol": "SPI", "electricalType": "input"},
                {"number": "5", "label": "MISO", "protocol": "SPI", "electricalType": "output"},
                {"number": "6", "label": "CS", "protocol": "SPI", "electricalType": "input"},
                {"number": "7", "label": "VCC", "electricalType": "power_input", "voltageDomain": "3V3"},
                {"number": "8", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
            ]},
        ],
        "traces": [
            {"id": "sda", "points": [{"pinId": "mcu-pin-1"}, {"pinId": "sensor-pin-1"}], "netId": "i2c_sda", "netClass": "I2C", "manual": True},
            {"id": "scl", "points": [{"pinId": "mcu-pin-2"}, {"pinId": "sensor-pin-2"}], "netId": "i2c_scl", "netClass": "I2C", "manual": True},
            {"id": "vcc", "points": [{"pinId": "mcu-pin-7"}, {"pinId": "sensor-pin-7"}], "netId": "3v3", "netClass": "3V3", "manual": True},
            {"id": "gnd", "points": [{"pinId": "mcu-pin-8"}, {"pinId": "sensor-pin-8"}], "netId": "gnd", "netClass": "GND", "manual": True},
        ],
    }


def test_scenario_c_i2c_to_spi_changes_only_protocol_nets():
    revision = architecture_revision = 3
    operations = [
        common(revision, architecture_revision, "disconnect_net", "drop_sda", net_id="i2c_sda"),
        common(revision, architecture_revision, "disconnect_net", "drop_scl", net_id="i2c_scl"),
        common(revision, architecture_revision, "connect_net", "spi_clk", net={"id": "spi_sclk", "label": "SCLK", "net_class": "SPI"}, endpoints=[{"pin_id": "mcu-pin-3"}, {"pin_id": "sensor-pin-3"}]),
        common(revision, architecture_revision, "connect_net", "spi_mosi", net={"id": "spi_mosi", "label": "MOSI", "net_class": "SPI"}, endpoints=[{"pin_id": "mcu-pin-4"}, {"pin_id": "sensor-pin-4"}]),
        common(revision, architecture_revision, "connect_net", "spi_miso", net={"id": "spi_miso", "label": "MISO", "net_class": "SPI"}, endpoints=[{"pin_id": "sensor-pin-5"}, {"pin_id": "mcu-pin-5"}]),
        common(revision, architecture_revision, "connect_net", "spi_cs", net={"id": "spi_cs", "label": "CS", "net_class": "SPI"}, endpoints=[{"pin_id": "mcu-pin-6"}, {"pin_id": "sensor-pin-6"}]),
        common(revision, architecture_revision, "update_part_property", "sensor_protocol", part_id="sensor", property="protocol", value="SPI"),
    ]
    patch = program(revision, architecture_revision, "Use SPI instead of I2C", operations, parts=["mcu", "sensor"], nets=["i2c_sda", "i2c_scl", "spi_sclk", "spi_mosi", "spi_miso", "spi_cs"])
    original = spi_state()
    preview = preview_patch(original, patch, revision, architecture_revision)
    assert preview["status"] == "preview_ready", preview.get("errors")
    candidate = preview["preview_state"]
    nets = {trace["netId"] for trace in candidate["traces"]}
    assert "i2c_sda" not in nets and "i2c_scl" not in nets
    assert {"spi_sclk", "spi_mosi", "spi_miso", "spi_cs", "3v3", "gnd"}.issubset(nets)
    assert next(trace for trace in candidate["traces"] if trace["id"] == "vcc") == original["traces"][2]
    assert next(trace for trace in candidate["traces"] if trace["id"] == "gnd") == original["traces"][3]


def test_scenario_d_support_circuitry_requires_and_attaches_evidence():
    original = spi_state()
    revision = architecture_revision = 3
    support = common(
        revision,
        architecture_revision,
        "add_support_network",
        "pullups",
        support_type="manufacturer_recommended",
        for_part_id="sensor",
        evidence_ids=["sensor_datasheet_page_12"],
        parts=[
            {"id": "r_sda", "library_key": "resistor", "reference": "R1", "value": "4.7k", "placement_hint": {"near_part_id": "sensor"}},
            {"id": "r_scl", "library_key": "resistor", "reference": "R2", "value": "4.7k", "placement_hint": {"near_part_id": "sensor"}},
        ],
        connections=[
            {"net": {"id": "3v3", "label": "3V3", "net_class": "3V3"}, "endpoints": [{"pin_id": "mcu-pin-7"}, {"pin_id": "r_sda-pin-1"}]},
            {"net": {"id": "i2c_sda", "label": "SDA", "net_class": "I2C"}, "endpoints": [{"pin_id": "r_sda-pin-2"}, {"pin_id": "sensor-pin-1"}]},
            {"net": {"id": "3v3", "label": "3V3", "net_class": "3V3"}, "endpoints": [{"pin_id": "mcu-pin-7"}, {"pin_id": "r_scl-pin-1"}]},
            {"net": {"id": "i2c_scl", "label": "SCL", "net_class": "I2C"}, "endpoints": [{"pin_id": "r_scl-pin-2"}, {"pin_id": "sensor-pin-2"}]},
        ],
    )
    patch = program(revision, architecture_revision, "Add datasheet-backed I2C pull-ups", [support], parts=["sensor", "r_sda", "r_scl"], nets=["3v3", "i2c_sda", "i2c_scl"])
    preview = preview_patch(original, patch, revision, architecture_revision)
    assert preview["status"] == "preview_ready", preview.get("errors")
    assert {"r_sda", "r_scl"}.issubset({part["id"] for part in preview["preview_state"]["schematicParts"]})
    assert preview["patch_program"]["operations"][0]["evidence_ids"] == ["sensor_datasheet_page_12"]


def test_scenario_e_fix_blockers_uses_auditor_without_model():
    payload = {
        "request_id": "fix",
        "user_request": "Fix the blockers in this schematic",
        "schematic_revision": 1,
        "architecture_source_revision": 7,
        "schematic_state": {
            "schematicRevision": 1,
            "architectureSourceRevision": 7,
            "generatedFromArchitecture": True,
            "schematicParts": [
                {"id": "battery", "label": "Flight Battery", "type": "Power Source", "architectureNodeId": "battery_node", "pins": [{"number": "1", "label": "BAT+"}, {"number": "2", "label": "BAT-"}]},
                {"id": "esc", "label": "ESC", "type": "Driver", "architectureNodeId": "esc_node", "pins": [{"number": "1", "label": "VBAT"}, {"number": "2", "label": "GND"}]},
            ],
            "traces": [{"id": "positive", "points": [{"pinId": "battery-pin-1"}, {"pinId": "esc-pin-1"}], "netId": "VBAT:1", "netClass": "VBAT", "sourceArchitectureEdgeId": "positive", "sourceConductorIndex": 0}],
        },
        "source_graph": {
            "nodes": [{"id": "battery_node"}, {"id": "esc_node"}],
            "edges": [
                {"id": "positive", "from": "battery_node", "to": "esc_node", "from_pin": "BAT+", "to_pin": "VBAT", "label": "VBAT", "netId": "VBAT:1", "conductorIndex": 0},
                {"id": "return", "from": "battery_node", "to": "esc_node", "from_pin": "BAT-", "to_pin": "GND", "label": "GND", "netId": "GND:1", "conductorIndex": 0},
            ],
        },
    }
    command = _deterministic_command(payload["user_request"], [], payload)
    assert command["command_type"] == "clarification_required"
    assert "none has a deterministic evidence-backed operation" in command["message"]


def test_scenario_f_remove_bluetooth_and_add_wired_uart_preserves_unrelated_part():
    revision, architecture_revision = 6, 8
    original = {
        "schematicRevision": revision,
        "architectureSourceRevision": architecture_revision,
        "componentLibrary": verified_component_library(),
        "schematicParts": [
            {"id": "mcu", "label": "MCU", "pins": [
                {"number": "1", "label": "TX", "protocol": "UART", "electricalType": "output"},
                {"number": "2", "label": "RX", "protocol": "UART", "electricalType": "input"},
                {"number": "3", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
            ]},
            {"id": "bluetooth", "label": "Bluetooth Module", "pins": [
                {"number": "1", "label": "TX", "protocol": "UART", "electricalType": "output"},
                {"number": "2", "label": "RX", "protocol": "UART", "electricalType": "input"},
                {"number": "3", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
            ]},
            {"id": "unrelated", "label": "Unrelated sensor", "x": 500, "y": 500, "pins": [{"number": "1", "label": "SIG"}]},
        ],
        "traces": [
            {"id": "bt_tx", "points": [{"pinId": "bluetooth-pin-1"}, {"pinId": "mcu-pin-2"}], "netId": "bt_tx", "netClass": "UART"},
            {"id": "bt_rx", "points": [{"pinId": "mcu-pin-1"}, {"pinId": "bluetooth-pin-2"}], "netId": "bt_rx", "netClass": "UART"},
            {"id": "bt_gnd", "points": [{"pinId": "mcu-pin-3"}, {"pinId": "bluetooth-pin-3"}], "netId": "gnd", "netClass": "GND"},
        ],
    }
    operations = [
        common(revision, architecture_revision, "remove_part", "remove_bt", part_id="bluetooth", remove_dependent_traces=True),
        common(revision, architecture_revision, "add_part", "add_uart", part={"id": "uart_connector", "library_key": "uart_connector_4", "reference": "J1"}, placement_hint={"near_part_id": "mcu", "relationship": "right"}),
        common(revision, architecture_revision, "connect_net", "uart_tx", net={"id": "uart_tx", "label": "TX", "net_class": "UART"}, endpoints=[{"pin_id": "mcu-pin-1"}, {"pin_id": "uart_connector-pin-4"}]),
        common(revision, architecture_revision, "connect_net", "uart_rx", net={"id": "uart_rx", "label": "RX", "net_class": "UART"}, endpoints=[{"pin_id": "uart_connector-pin-3"}, {"pin_id": "mcu-pin-2"}]),
        common(revision, architecture_revision, "connect_net", "uart_gnd", net={"id": "gnd", "label": "GND", "net_class": "GND"}, endpoints=[{"pin_id": "mcu-pin-3"}, {"pin_id": "uart_connector-pin-2"}]),
    ]
    patch = program(revision, architecture_revision, "Remove Bluetooth and use wired UART", operations, parts=["bluetooth", "uart_connector", "mcu"], nets=["bt_tx", "bt_rx", "gnd", "uart_tx", "uart_rx"])
    preview = preview_patch(original, patch, revision, architecture_revision)
    assert preview["status"] in {"preview_ready", "unsafe_preview"}, preview.get("errors")
    candidate = preview["preview_state"]
    assert "bluetooth" not in {part["id"] for part in candidate["schematicParts"]}
    assert "uart_connector" in {part["id"] for part in candidate["schematicParts"]}
    assert next(part for part in candidate["schematicParts"] if part["id"] == "unrelated") == original["schematicParts"][2]


def test_scenarios_g_and_h_undo_monotonically_and_explain_from_history():
    original = controller_monitor_state()
    patch = program(12, 17, "Label the motor driver", [common(12, 17, "update_part_property", "label_driver", part_id="driver", property="userLabel", value="Primary driver")], parts=["driver"], request_id="label_driver")
    preview = preview_patch(original, patch, 12, 17)
    applied = apply_patch(original, patch, 12, 17, preview_fingerprint=preview["preview_fingerprint"], user_approved=True, user_request="Label the motor driver")
    assert applied["ok"]
    explanation = explain_history_record(applied["history_record"])
    assert "Revision 12 → 13" in explanation and "Preserved" in explanation
    inverse = deepcopy(applied["inverse_patch"])
    inverse["base_schematic_revision"] = 13
    for operation in inverse["operations"]:
        operation["expected_schematic_revision"] = 13
    undo_preview = preview_patch(applied["schematic_state"], inverse, 13, 17, allow_internal=True)
    undone = apply_patch(applied["schematic_state"], inverse, 13, 17, preview_fingerprint=undo_preview["preview_fingerprint"], user_approved=True, allow_internal=True)
    assert undone["ok"] and undone["schematic_revision_after"] == 14
    restored = next(part for part in undone["schematic_state"]["schematicParts"] if part["id"] == "driver")
    assert "userLabel" not in restored
