from __future__ import annotations

from copy import deepcopy

from architecture import service


def _base_architecture(peripherals):
    materials = [
        {"id": "source_part", "name": "12 V source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12 V source", "why": "power", "notes": ""},
        {"id": "controller_part", "name": "controller", "category": "Controller", "quantity": 1, "required": True, "exact_part": "controller board", "why": "control", "notes": ""},
    ]
    components = [
        {"id": "source", "label": "12 V source", "type": "Power Source", "layer": "power", "role": "12 V source", "part_id": "source_part", "voltage": "12V", "pins": ["12V", "GND"]},
        {"id": "controller", "label": "STM32 controller", "type": "Controller", "layer": "compute", "role": "Controller with 5 V output, UART1 and I2C1", "part_id": "controller_part", "voltage": "12 V input; 5 V output; 3.3 V logic", "interfaces": ["UART1", "I2C1", "ADC"], "pins": ["VIN", "GND", "5V", "UART1_TX", "UART1_RX", "SDA", "SCL", "ADC1", "BUZZER"]},
    ]
    for material, component in peripherals:
        materials.append(material)
        components.append(component)
    return {
        "mode": "architecture",
        "message": "baseline",
        "questions": [],
        "architecture": {
            "title": "Generic embedded system",
            "summary": "Controller with peripherals",
            "difficulty": "Intermediate",
            "estimated_build_time": "4 hours",
            "assumptions": [],
            "materials": materials,
            "components": components,
            "connections": [
                {"id": "source_controller_pos", "from": "source", "to": "controller", "label": "12V", "interface": "power", "wire_kind": "power", "from_pin": "12V", "to_pin": "VIN", "wire": "12V", "kind": "resource", "direction": "output", "compatibility_status": "compatible", "reason": "", "assumptions": [], "confidence": 0.9},
                {"id": "source_controller_gnd", "from": "source", "to": "controller", "label": "GND", "interface": "return", "wire_kind": "power", "from_pin": "GND", "to_pin": "GND", "wire": "GND", "kind": "resource", "direction": "output", "compatibility_status": "compatible", "reason": "", "assumptions": [], "confidence": 0.9},
            ],
            "workflow_steps": [],
            "validation_requirements": [],
            "safety_notes": [],
            "next_steps": [],
        },
    }


def _run(candidate):
    normalized = service.normalize_architecture_response(deepcopy(candidate))
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    screened = service.run_production_electronic_engine(prepared)
    return prepared, screened


def test_universal_uart_module_gets_crossed_uart_power_and_return():
    candidate = _base_architecture([(
        {"id": "radio_part", "name": "serial radio module", "category": "Communication", "quantity": 1, "required": True, "exact_part": "serial radio module", "why": "radio", "notes": ""},
        {"id": "radio", "label": "Serial radio module", "type": "Communication", "layer": "communication", "role": "Full duplex UART radio module", "part_id": "radio_part", "voltage": "5V", "interfaces": ["UART"], "pins": ["5V", "GND", "TX", "RX"]},
    )])
    prepared, screened = _run(candidate)
    rules = {str(item.get("rule_id") or item.get("code")) for item in screened.get("structural_blockers") or []}
    assert not {"GRAPH.ISOLATED_LIVE_COMPONENT", "POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN", "UART.MISSING_TX_RX"} & rules
    inferred = [edge for edge in prepared["connections"] if edge.get("repair_rule") == "ARCHITECTURE.FIRST_PASS_HARNESS"]
    assert len(inferred) >= 4
    assert any(edge.get("from") == "radio" and edge.get("to_pin") == "UART1_RX" for edge in inferred)
    assert any(edge.get("to") == "radio" and edge.get("from_pin") == "UART1_TX" for edge in inferred)


def test_universal_i2c_sensor_gets_shared_bus_power_and_return():
    candidate = _base_architecture([(
        {"id": "imu_part", "name": "I2C IMU", "category": "Sensor", "quantity": 1, "required": True, "exact_part": "I2C IMU module", "why": "motion", "notes": ""},
        {"id": "imu", "label": "I2C IMU", "type": "Sensor", "layer": "sensor", "role": "5 V I2C inertial sensor module", "part_id": "imu_part", "voltage": "5V", "interfaces": ["I2C"], "pins": ["5V", "GND", "SDA", "SCL"]},
    )])
    prepared, screened = _run(candidate)
    rules = {str(item.get("rule_id") or item.get("code")) for item in screened.get("structural_blockers") or []}
    assert not {"GRAPH.ISOLATED_LIVE_COMPONENT", "POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN", "I2C.MISSING_SDA", "I2C.MISSING_SCL"} & rules
    inferred = [edge for edge in prepared["connections"] if edge.get("repair_rule") == "ARCHITECTURE.FIRST_PASS_HARNESS"]
    assert any(edge.get("label") == "I2C_SDA" for edge in inferred)
    assert any(edge.get("label") == "I2C_SCL" for edge in inferred)


def test_self_contained_powered_accessory_does_not_require_external_driver():
    candidate = _base_architecture([(
        {"id": "alarm_part", "name": "active alarm module", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "active buzzer module", "why": "alarm", "notes": ""},
        {"id": "alarm", "label": "Active buzzer module", "type": "Actuator", "layer": "actuator", "role": "Self-contained powered alarm module", "part_id": "alarm_part", "voltage": "5V", "interfaces": ["GPIO control"], "pins": ["5V", "GND", "BEEP"]},
    )])
    prepared, screened = _run(candidate)
    assert next(item for item in prepared["components"] if item.get("id") == "alarm").get("self_contained_powered_module") is True
    messages = " ".join(str(item.get("message") or item.get("explanation") or "") for item in screened.get("structural_blockers") or []).lower()
    assert "load driver path missing" not in messages


def test_universal_spi_module_gets_clock_data_chip_select_power_and_return():
    candidate = _base_architecture([(
        {"id": "flash_part", "name": "SPI flash module", "category": "Storage", "quantity": 1, "required": True, "exact_part": "SPI flash module", "why": "storage", "notes": ""},
        {"id": "flash", "label": "SPI flash module", "type": "Other", "layer": "compute", "role": "5 V SPI storage module", "part_id": "flash_part", "voltage": "5V", "interfaces": ["SPI"], "pins": ["5V", "GND", "SCK", "MOSI", "MISO", "CS"]},
    )])
    controller = candidate["architecture"]["components"][1]
    controller["pins"].extend(["SPI1_SCK", "SPI1_MOSI", "SPI1_MISO", "SPI1_CS1"])
    controller["interfaces"].append("SPI1")
    prepared, screened = _run(candidate)
    rules = {str(item.get("rule_id") or item.get("code")) for item in screened.get("structural_blockers") or []}
    assert not {"GRAPH.ISOLATED_LIVE_COMPONENT", "POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"} & rules
    inferred = [edge for edge in prepared["connections"] if edge.get("repair_rule") == "ARCHITECTURE.FIRST_PASS_HARNESS"]
    labels = {edge.get("label") for edge in inferred}
    assert {"SPI_SCLK", "SPI_MOSI", "SPI_MISO", "SPI_CS"} <= labels


def test_ambiguous_multiple_hosts_are_not_guessed():
    candidate = _base_architecture([(
        {"id": "radio_part", "name": "serial radio module", "category": "Communication", "quantity": 1, "required": True, "exact_part": "serial radio module", "why": "radio", "notes": ""},
        {"id": "radio", "label": "Serial radio module", "type": "Communication", "layer": "communication", "role": "Full duplex UART radio module", "part_id": "radio_part", "voltage": "5V", "interfaces": ["UART"], "pins": ["5V", "GND", "TX", "RX"]},
    )])
    second = dict(candidate["architecture"]["components"][1])
    second.update({"id": "controller_b", "label": "Second controller", "part_id": "controller_part"})
    candidate["architecture"]["components"].append(second)
    normalized = service.normalize_architecture_response(deepcopy(candidate))
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    inferred = [edge for edge in prepared["connections"] if edge.get("repair_rule") == "ARCHITECTURE.FIRST_PASS_HARNESS" and "radio" in {edge.get("from"), edge.get("to")}]
    assert inferred == []
