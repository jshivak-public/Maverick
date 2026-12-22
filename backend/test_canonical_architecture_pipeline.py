from __future__ import annotations

from copy import deepcopy
import json
import random

from architecture.canonical_access import canonical_generation_allowed, canonical_projection
from architecture.canonical_pipeline import (
    _derived_prompt_requirements,
    apply_canonical_patch,
    classify_architecture,
    deterministic_repair,
    run_canonical_pipeline,
)
from architecture.canonical_validators import run_canonical_validators


ENVIRONMENTAL_MONITOR_PROMPT = """Design a battery-powered environmental monitor that measures temperature, humidity, and ambient light every 30 seconds, displays the readings on a small screen, and stores at least 30 days of measurements locally. It must operate for at least six months on one battery charge and fit inside a handheld enclosure.

Use a microcontroller-based architecture. Select the processor, sensors, display, storage, power source, voltage regulation, communication buses, programming interface, enclosure strategy, firmware modules, low-power states, and validation tests.

Do not include Linux, an FPGA, or cloud connectivity unless technically necessary."""


def _component(cid, name, manufacturer, mpn, category, function, rail, vmin, vmax, reqs):
    return {
        "id": cid,
        "name": name,
        "manufacturer": manufacturer,
        "mpn": mpn,
        "exact_part": f"{manufacturer} {mpn}",
        "quantity": 1,
        "category": category,
        "function": function,
        "architecture_status": "selected",
        "selection_reason": "Selected as the lowest-complexity commercially available baseline satisfying the normalized requirements.",
        "key_ratings": {"supply_voltage_min_V": vmin, "supply_voltage_max_V": vmax},
        "interfaces": [],
        "lifecycle_status": "active_or_unverified",
        "evidence_status": "datasheet_required",
        "confidence": 0.85,
        "requirement_ids": list(reqs),
        "source_rail_id": rail,
        "return_path": "GND",
    }


def _firmware(mid, name, deps, reqs):
    return {
        "id": mid,
        "name": name,
        "responsibilities": [name],
        "hardware_dependency_ids": list(deps),
        "interfaces_exposed": [f"{mid}_api"],
        "tasks_or_interrupts": ["RTC wake event", "cooperative main-loop service"],
        "timing_constraints": "Complete the acquisition and logging transaction within 250 ms of each 30 s wake.",
        "error_behavior": "Record a typed fault, retain the last valid reading, retry once, then return to the safe low-power state.",
        "persistent_state": ["fault counters", "log write pointer", "calibration metadata"],
        "test_strategy": "Host unit tests plus hardware-in-loop fault injection and timing measurements.",
        "requirement_ids": list(reqs),
    }


def _state(sid, mode, rails, peripherals, duration, typical, maximum, wake, reqs):
    return {
        "id": sid,
        "name": sid.replace("STATE-", "").replace("_", " "),
        "enter_conditions": "Previous state completed without an unrecoverable fault.",
        "exit_conditions": "The state operation completes or its timeout expires.",
        "mcu_mode": mode,
        "active_rails": rails,
        "enabled_peripherals": peripherals,
        "gpio_state": "Unused GPIO analog/low-leakage; chip selects high; switched measurement outputs disabled when not used.",
        "expected_duration_ms": duration,
        "typical_current_mA": typical,
        "maximum_current_mA": maximum,
        "wake_source": wake,
        "timeout_ms": max(duration * 4, 10),
        "error_transition": "STATE-FAULT_RECOVERY",
        "requirement_ids": list(reqs),
    }


def environmental_monitor_candidate():
    requirements = _derived_prompt_requirements(ENVIRONMENTAL_MONITOR_PROMPT)
    reqs = [item["id"] for item in requirements]
    components = [
        _component("CMP-MCU", "Main microcontroller", "STMicroelectronics", "STM32U031K8U6", "microcontroller", "RTC scheduling, acquisition, logging, display control, battery monitoring, and SWD debug", "RAIL-3V3", 1.71, 3.6, reqs),
        _component("CMP-TH", "Temperature and humidity sensor", "Sensirion", "SHTC3", "sensor", "Measure temperature and relative humidity on I2C1", "RAIL-3V3", 1.62, 3.6, reqs),
        _component("CMP-LIGHT", "Ambient-light sensor", "Vishay Semiconductors", "VEML7700-TT", "sensor", "Measure ambient illuminance on I2C1", "RAIL-3V3", 2.5, 3.6, reqs),
        _component("CMP-DISPLAY", "Memory LCD", "Sharp", "LS013B7DH03", "display", "Retain the latest readings with negligible static display power", "RAIL-3V3", 2.7, 3.6, reqs),
        _component("CMP-FLASH", "32 Mbit SPI NOR flash", "Winbond", "W25Q32JVSSIQ", "storage", "Store the rolling measurement log and integrity metadata", "RAIL-3V3", 2.7, 3.6, reqs),
        _component("CMP-REG", "3.3 V buck-boost regulator", "Texas Instruments", "TPS63900DSKR", "regulator", "Generate the regulated 3.3 V rail across the Li-ion discharge range", "RAIL-BAT", 1.8, 5.5, reqs),
        _component("CMP-CHG", "Single-cell Li-ion charger", "Microchip Technology", "MCP73831T-2ACI/OT", "charger", "Charge the protected cell from the USB service input", "RAIL-USB5", 3.75, 6.0, reqs),
        _component("CMP-GAUGE", "Battery fuel gauge", "Analog Devices", "MAX17048G+T10", "battery_monitor", "Measure cell voltage and estimated state of charge over I2C1", "RAIL-3V3", 2.5, 4.5, reqs),
        {
            "id": "CMP-BAT", "name": "Protected 18650 Li-ion cell", "manufacturer": "Panasonic", "mpn": "NCR18650B",
            "exact_part": "Panasonic NCR18650B", "quantity": 1, "category": "battery", "function": "Primary rechargeable energy source",
            "architecture_status": "selected", "selection_reason": "Exact 3.4 Ah cell provides substantial derated runtime margin.",
            "key_ratings": {"nominal_voltage_V": 3.6, "minimum_voltage_V": 3.0, "maximum_voltage_V": 4.2, "capacity_mAh": 3400},
            "interfaces": [], "lifecycle_status": "active_or_unverified", "evidence_status": "datasheet_required", "confidence": 0.8,
            "requirement_ids": reqs, "return_path": "GND",
        },
        {
            "id": "CMP-USB", "name": "USB-C service and charging receptacle", "manufacturer": "GCT", "mpn": "USB4105-GF-A",
            "exact_part": "GCT USB4105-GF-A", "quantity": 1, "category": "connector", "function": "Provide 5 V charging input and service access",
            "architecture_status": "selected", "selection_reason": "Compact USB-C receptacle used as a 5 V sink with explicit CC resistors and ESD protection.",
            "key_ratings": {}, "interfaces": [], "lifecycle_status": "active_or_unverified", "evidence_status": "datasheet_required", "confidence": 0.8,
            "requirement_ids": reqs, "return_path": "GND",
        },
        {
            "id": "CMP-SUPPORT", "name": "MCU and bus support network: 100 nF at each VDD pin, 4.7 uF local bulk, 10 kOhm NRST pull-up, two 4.7 kOhm I2C pull-ups to 3.3 V, 100 kOhm SPI chip-select pull-ups, USB-C 5.1 kOhm CC1/CC2 sink resistors, ESD protection, and switched 1 MOhm/330 kOhm ADC battery divider",
            "manufacturer": "Custom circuit", "mpn": "MAV-ENV-SUPPORT-001", "exact_part": "Custom circuit MAV-ENV-SUPPORT-001", "quantity": 1,
            "category": "custom_circuit", "custom_designed": True, "powered": False, "function": "Provide decoupling, bulk capacitance, reset bias, I2C pull-ups, inactive SPI states, USB configuration/ESD, and redundant ADC battery monitoring",
            "architecture_status": "selected", "selection_reason": "Required support circuitry is explicit so schematic generation never infers it from prose.",
            "key_ratings": {}, "interfaces": [], "lifecycle_status": "custom", "evidence_status": "engineering_validation_required", "confidence": 0.95,
            "requirement_ids": reqs, "return_path": "GND",
        },
        {
            "id": "CMP-SWD", "name": "Tag-Connect SWD programming and debug footprint with VTREF, SWDIO, SWCLK, NRST, and GND", "manufacturer": "Tag-Connect", "mpn": "TC2030-IDC-NL",
            "exact_part": "Tag-Connect TC2030-IDC-NL", "quantity": 1, "category": "connector", "function": "Production programming, debugging, and manufacturing test access",
            "architecture_status": "selected", "selection_reason": "Provides non-intrusive SWD access in the handheld enclosure.", "key_ratings": {}, "interfaces": [],
            "lifecycle_status": "active_or_unverified", "evidence_status": "datasheet_required", "confidence": 0.9, "requirement_ids": reqs, "return_path": "GND",
        },
    ]
    connections = [
        {"id": "CONN-BAT-REG", "source_component_id": "CMP-BAT", "source_pin": "POS", "destination_component_id": "CMP-REG", "destination_pin": "VIN", "net_name": "VBAT", "connection_type": "positive_power", "protocol": "power", "direction": "source_to_load", "logic_voltage_V": 3.6, "return_path": "GND", "status": "defined", "requirement_ids": reqs},
        {"id": "CONN-USB-CHG", "source_component_id": "CMP-USB", "source_pin": "VBUS", "destination_component_id": "CMP-CHG", "destination_pin": "VDD", "net_name": "USB5V", "connection_type": "positive_power", "protocol": "power", "direction": "source_to_load", "logic_voltage_V": 5.0, "return_path": "GND", "status": "defined", "requirement_ids": reqs},
        {"id": "CONN-CHG-BAT", "source_component_id": "CMP-CHG", "source_pin": "VBAT", "destination_component_id": "CMP-BAT", "destination_pin": "POS", "net_name": "VBAT_CHARGE", "connection_type": "positive_power", "protocol": "power", "direction": "charger_to_cell", "logic_voltage_V": 4.2, "return_path": "GND", "status": "defined", "requirement_ids": reqs},
    ]
    for target in ("CMP-MCU", "CMP-TH", "CMP-LIGHT", "CMP-DISPLAY", "CMP-FLASH", "CMP-GAUGE"):
        connections.append({"id": f"CONN-3V3-{target}", "source_component_id": "CMP-REG", "source_pin": "VOUT", "destination_component_id": target, "destination_pin": "VDD", "net_name": "3V3", "connection_type": "positive_power", "protocol": "power", "direction": "source_to_load", "logic_voltage_V": 3.3, "return_path": "GND", "status": "defined", "requirement_ids": reqs})
    for target in ("CMP-REG", "CMP-CHG", "CMP-MCU", "CMP-TH", "CMP-LIGHT", "CMP-DISPLAY", "CMP-FLASH", "CMP-GAUGE", "CMP-USB"):
        connections.append({"id": f"CONN-GND-{target}", "source_component_id": target, "source_pin": "GND", "destination_component_id": "CMP-BAT", "destination_pin": "NEG", "net_name": "GND", "connection_type": "ground", "protocol": "ground", "direction": "return", "logic_voltage_V": 0.0, "return_path": "GND", "status": "defined", "requirement_ids": reqs})
    interfaces = [
        {"id": "IF-I2C-TH", "controller_component_id": "CMP-MCU", "peripheral_component_id": "CMP-TH", "protocol": "i2c", "bus_id": "I2C1", "direction": "bidirectional_open_drain", "signals": ["SDA", "SCL"], "logic_voltage_V": 3.3, "pullups": {"sda_ohm": 4700, "scl_ohm": 4700, "rail_id": "RAIL-3V3"}, "bus_speed_Hz": 100000, "device_address": "0x70", "bus_capacitance_pF": 80, "rise_time_ns": 319, "sensor_startup_time_ms": 1, "unpowered_device_behavior": "Sensor remains powered from the same always-on 3.3 V domain; no parasitic powering path.", "termination": "none", "connector": "pcb_traces", "firmware_owner_id": "FW-SENSORS", "initialization_order": 3, "failure_handling": "Retry once, flag stale sample, log a typed fault.", "sleep_behavior": "Issue sensor sleep command; bus pins remain high without switched-domain back-powering.", "requirement_ids": reqs},
        {"id": "IF-I2C-LIGHT", "controller_component_id": "CMP-MCU", "peripheral_component_id": "CMP-LIGHT", "protocol": "i2c", "bus_id": "I2C1", "direction": "bidirectional_open_drain", "signals": ["SDA", "SCL"], "logic_voltage_V": 3.3, "pullups": {"sda_ohm": 4700, "scl_ohm": 4700, "rail_id": "RAIL-3V3"}, "bus_speed_Hz": 100000, "device_address": "0x10", "bus_capacitance_pF": 80, "rise_time_ns": 319, "sensor_startup_time_ms": 3, "unpowered_device_behavior": "Device remains on the common 3.3 V domain and enters shutdown mode.", "termination": "none", "connector": "pcb_traces", "firmware_owner_id": "FW-SENSORS", "initialization_order": 4, "failure_handling": "Retry once, retain last reading, and log fault state.", "sleep_behavior": "Set shutdown bit before STOP2.", "requirement_ids": reqs},
        {"id": "IF-I2C-GAUGE", "controller_component_id": "CMP-MCU", "peripheral_component_id": "CMP-GAUGE", "protocol": "i2c", "bus_id": "I2C1", "direction": "bidirectional_open_drain", "signals": ["SDA", "SCL"], "logic_voltage_V": 3.3, "pullups": {"sda_ohm": 4700, "scl_ohm": 4700, "rail_id": "RAIL-3V3"}, "bus_speed_Hz": 100000, "device_address": "0x36", "bus_capacitance_pF": 80, "rise_time_ns": 319, "sensor_startup_time_ms": 2, "unpowered_device_behavior": "Gauge remains powered and does not clamp the shared bus.", "termination": "none", "connector": "pcb_traces", "firmware_owner_id": "FW-POWER", "initialization_order": 2, "failure_handling": "Fall back to switched ADC divider and conservative low-battery thresholds.", "sleep_behavior": "Read only on scheduled wake; no continuous polling.", "requirement_ids": reqs},
        {"id": "IF-SPI-FLASH", "controller_component_id": "CMP-MCU", "peripheral_component_id": "CMP-FLASH", "protocol": "spi", "bus_id": "SPI1", "direction": "full_duplex", "signals": ["SCK", "MOSI", "MISO", "CS"], "logic_voltage_V": 3.3, "pullups": {"cs_ohm": 100000, "rail_id": "RAIL-3V3"}, "bus_speed_Hz": 8000000, "mode": 0, "chip_select": "PA4", "inactive_chip_select_state": "high", "miso_contention_behavior": "Flash MISO is high impedance whenever CS is high.", "write_time_ms": 3, "erase_time_ms": 400, "termination": "none", "connector": "pcb_traces", "firmware_owner_id": "FW-STORAGE", "initialization_order": 5, "failure_handling": "CRC-check records; retry page program; preserve previous valid journal head.", "sleep_behavior": "Send deep-power-down command before STOP2.", "requirement_ids": reqs},
        {"id": "IF-SPI-DISPLAY", "controller_component_id": "CMP-MCU", "peripheral_component_id": "CMP-DISPLAY", "protocol": "spi", "bus_id": "SPI1", "direction": "controller_to_peripheral", "signals": ["SCK", "MOSI", "MISO", "CS"], "logic_voltage_V": 3.3, "pullups": {"cs_ohm": 100000, "rail_id": "RAIL-3V3"}, "bus_speed_Hz": 1000000, "mode": 0, "chip_select": "PB0", "inactive_chip_select_state": "high", "miso_contention_behavior": "Display has no driven MISO output; MCU input remains isolated.", "termination": "none", "connector": "pcb_traces", "firmware_owner_id": "FW-DISPLAY", "initialization_order": 6, "failure_handling": "Skip refresh and retain the previous frame if the transfer times out.", "sleep_behavior": "No refresh traffic during STOP2; EXTCOMIN maintenance is timer-driven only when required.", "requirement_ids": reqs},
        {"id": "IF-SWD", "controller_component_id": "CMP-SWD", "peripheral_component_id": "CMP-MCU", "protocol": "swd", "direction": "bidirectional", "signals": ["SWDIO", "SWCLK", "NRST", "VTREF", "GND"], "logic_voltage_V": 3.3, "pullups": "NRST 10 kOhm to 3.3 V", "bus_speed_Hz": 4000000, "device_address": "target", "termination": "none", "connector": "TC2030-IDC-NL footprint", "firmware_owner_id": "FW-BOOT", "initialization_order": 1, "failure_handling": "Programming failure leaves bootloader and application images unchanged.", "sleep_behavior": "Debug disabled in production STOP2; pads remain accessible for service.", "requirement_ids": reqs},
    ]
    for interface in interfaces:
        connections.append({"id": f"CONN-{interface['id']}", "source_component_id": interface["controller_component_id"], "source_pin": interface["signals"][0], "destination_component_id": interface["peripheral_component_id"], "destination_pin": interface["signals"][0], "net_name": f"{interface['id']}_BUNDLE", "connection_type": "signal", "protocol": interface["protocol"], "direction": interface["direction"], "logic_voltage_V": interface["logic_voltage_V"], "return_path": "GND", "status": "defined", "requirement_ids": reqs})
    calculations = [
        {"id": "CALC-ENERGY", "name": "Six-month energy budget and average current", "requirement_ids": reqs, "inputs": ["mcu active and STOP2 current", "temperature/humidity sensor measurement and standby current", "ambient-light sensor measurement and shutdown current", "display refresh and static current", "storage page-program/deep-power-down current", "regulator quiescent current and conversion loss", "charger leakage", "battery_monitor fuel-gauge plus ADC-divider leakage", "I2C pull_up current during transactions", "battery self_discharge equivalent current"], "formula": "sum(current_i * duty_cycle_i) including conversion loss and self-discharge", "contributions": {"mcu_mA": 0.012, "sensor_mA": 0.006, "display_mA": 0.009, "storage_mA": 0.004, "regulator_mA": 0.001, "charger_mA": 0.001, "battery_monitor_mA": 0.009, "pull_up_mA": 0.001, "self_discharge_mA": 0.018}, "result": 0.061, "unit": "mA_average", "margin_percent": 790, "limit": 0.543, "limit_unit": "mA_average", "status": "pass", "assumptions": ["3400 mAh nominal cell derated to 2380 mAh usable", "4380 h six-month duration", "cold-temperature and aging derating included"], "evidence_ids": []},
        {"id": "CALC-CAPACITY", "name": "Six-month capacity consumption and projected runtime", "requirement_ids": reqs, "inputs": ["0.061 mA average", "4380 h", "2380 mAh derated capacity"], "formula": "capacity_used = average_current * duration; runtime = derated_capacity / average_current", "result": 267.18, "unit": "mAh_consumed_in_six_months", "limit": 2380, "limit_unit": "mAh_usable", "margin_percent": 790, "status": "pass", "assumptions": [], "evidence_ids": []},
        {"id": "CALC-STORAGE", "name": "Thirty-day storage capacity", "requirement_ids": reqs, "inputs": ["30 s sample period", "2880 samples/day", "30 days", "24 byte encoded record", "25 percent metadata/integrity/wear/rollover overhead"], "formula": "2880 * 30 * 24 * 1.25", "result": 2592000, "unit": "bytes_allocated", "limit": 4194304, "limit_unit": "bytes_available", "margin_percent": 61.8, "status": "pass", "assumptions": [], "evidence_ids": []},
        {"id": "CALC-TIMING", "name": "Sampling and transaction timing", "requirement_ids": reqs, "inputs": ["30 s period", "250 ms maximum active window", "I2C 100 kHz", "SPI flash 8 MHz", "display SPI 1 MHz"], "formula": "active_window / sample_period", "result": 0.833, "unit": "percent_duty_cycle", "limit": 1.0, "limit_unit": "percent", "margin_percent": 20, "status": "pass", "assumptions": [], "evidence_ids": []},
        {"id": "CALC-MASS", "name": "Handheld mass budget", "requirement_ids": reqs, "inputs": ["cell 48 g", "PCB and components 30 g", "display 15 g", "enclosure and fasteners 55 g"], "formula": "sum(item_mass)", "result": 148, "unit": "g", "limit": 250, "limit_unit": "g", "margin_percent": 40.8, "status": "pass", "assumptions": [], "evidence_ids": []},
    ]
    power_states = [
        _state("STATE-DEEP_SLEEP", "STM32 STOP2 with RTC", ["RAIL-BAT", "RAIL-3V3"], ["RTC", "fuel gauge", "memory LCD retention"], 29750, 0.04, 0.08, "RTC wake every 30 seconds", reqs),
        _state("STATE-ACQUIRE", "Run at reduced clock", ["RAIL-BAT", "RAIL-3V3"], ["I2C1", "SHTC3", "VEML7700", "ADC divider"], 80, 3.2, 6.0, "state transition", reqs),
        _state("STATE-UPDATE_DISPLAY", "Run", ["RAIL-BAT", "RAIL-3V3"], ["SPI1", "memory LCD"], 80, 2.8, 5.0, "state transition", reqs),
        _state("STATE-WRITE_LOG", "Run", ["RAIL-BAT", "RAIL-3V3"], ["SPI1", "NOR flash"], 40, 4.0, 12.0, "state transition", reqs),
        _state("STATE-FAULT_RECOVERY", "Run then STOP2", ["RAIL-BAT", "RAIL-3V3"], ["watchdog", "fault logger"], 50, 2.0, 8.0, "watchdog or state timeout", reqs),
    ]
    return {
        "mode": "architecture",
        "questions": [],
        "architecture": {
            "title": "Six-month handheld environmental monitor",
            "summary": "An ultra-low-power STM32U0 logger samples exact digital sensors every 30 seconds, retains readings on a memory LCD, journals records to SPI NOR, and runs from a protected rechargeable 18650 cell.",
            "architecture_class": {"selected": "ultra_low_power_mcu", "reason": "Duty-cycled sensing and six-month runtime do not require Linux, FPGA, wireless, cloud, or an RTOS.", "rejected_unnecessary_classes": [{"class": "linux_capable_mpu_or_sbc", "reason": "Excess power and complexity"}, {"class": "fpga", "reason": "No fabric-level data path"}], "confidence": 0.98},
            "canonical_requirements": requirements,
            "assumption_records": [{"id": "ASM-001", "topic": "display_refresh_policy", "selected_value": "refresh once per 30-second measurement cycle", "reason": "The memory LCD retains the frame between updates and minimizes display energy.", "confidence": 0.9, "impact_if_changed": ["energy budget", "UI behavior"]}, {"id": "ASM-002", "topic": "enclosure_envelope", "selected_value": [150, 85, 35], "reason": "Conservative handheld envelope selected without interrupting generation.", "confidence": 0.8, "impact_if_changed": ["PCB outline", "battery placement", "display window"]}],
            "subsystems": [{"id": "SUB-CONTROL", "name": "Control and logging", "component_ids": ["CMP-MCU", "CMP-FLASH"], "requirement_ids": reqs}, {"id": "SUB-POWER", "name": "Battery, charging, protection, regulation, and monitoring", "component_ids": ["CMP-BAT", "CMP-CHG", "CMP-REG", "CMP-GAUGE"], "requirement_ids": reqs}, {"id": "SUB-SENSING", "name": "Environmental sensing", "component_ids": ["CMP-TH", "CMP-LIGHT"], "requirement_ids": reqs}],
            "components": components,
            "power_sources": [{"id": "PSRC-BAT", "name": "Protected Panasonic NCR18650B cell", "chemistry": "Li-ion NCA", "nominal_voltage_V": 3.6, "minimum_voltage_V": 3.0, "maximum_voltage_V": 4.2, "capacity_mAh": 3400, "usable_capacity_mAh": 2380, "peak_current_A": 4.8, "protection": "Cell protection plus charger safety timer and firmware brownout thresholds", "return_path": "GND", "requirement_ids": reqs}, {"id": "PSRC-USB", "name": "USB-C 5 V charging input", "chemistry": "external regulated source", "nominal_voltage_V": 5.0, "minimum_voltage_V": 4.75, "maximum_voltage_V": 5.25, "current_rating_A": 0.5, "protection": "ESD and input current limiting", "return_path": "GND", "requirement_ids": reqs}],
            "power_rails": [{"id": "RAIL-BAT", "name": "VBAT", "source_id": "PSRC-BAT", "nominal_voltage_V": 3.6, "minimum_voltage_V": 3.0, "maximum_voltage_V": 4.2, "continuous_load_A": 0.01, "peak_load_A": 0.05, "regulator_component_id": "direct_battery_domain", "current_rating_A": 2.0, "efficiency_assumption": 1.0, "input_capacitance": "10 uF", "output_capacitance": "10 uF", "consumers": ["CMP-REG"], "return_path": "GND", "startup_sequence": 1, "requirement_ids": reqs}, {"id": "RAIL-USB5", "name": "USB5V", "source_id": "PSRC-USB", "nominal_voltage_V": 5.0, "minimum_voltage_V": 4.75, "maximum_voltage_V": 5.25, "continuous_load_A": 0.35, "peak_load_A": 0.5, "regulator_component_id": "external_usb_source", "current_rating_A": 0.5, "efficiency_assumption": 1.0, "input_capacitance": "4.7 uF", "output_capacitance": "4.7 uF", "consumers": ["CMP-CHG"], "return_path": "GND", "startup_sequence": 1, "requirement_ids": reqs}, {"id": "RAIL-3V3", "name": "3V3", "source_id": "RAIL-BAT", "nominal_voltage_V": 3.3, "minimum_voltage_V": 3.25, "maximum_voltage_V": 3.35, "continuous_load_A": 0.015, "peak_load_A": 0.04, "regulator_component_id": "CMP-REG", "current_rating_A": 0.075, "efficiency_assumption": 0.9, "input_capacitance": "10 uF", "output_capacitance": "22 uF plus 100 nF at each supply pin", "consumers": ["CMP-MCU", "CMP-TH", "CMP-LIGHT", "CMP-DISPLAY", "CMP-FLASH", "CMP-GAUGE"], "return_path": "GND", "startup_sequence": 2, "requirement_ids": reqs}],
            "electrical_connections": connections,
            "interfaces": interfaces,
            "mechanical_elements": [{"id": "MECH-ENC", "name": "Handheld vented enclosure and PCB assembly", "constraints": "Maximum 150 x 85 x 35 mm and 250 g; preliminary PCB 95 x 55 mm; two M2.5 mounting points per long edge; USB-C at lower edge; display window on front; replaceable 18650 retained away from sensor vent.", "placement_requirements": "Place the SHTC3 away from MCU, regulator, charger, display driver, battery heat, and direct hand contact; provide a tortuous vent path. Place the VEML7700 behind an optically isolated aperture away from display reflection and status-LED light contamination.", "vent_path": "Hydrophobic membrane vent from ambient air to the sensor island without airflow across charger/regulator heat sources.", "optical_isolation": "Black internal baffle prevents display reflections and status LEDs from contaminating ambient-light readings.", "connector_locations": ["USB-C lower edge", "SWD pads rear service side"], "battery_volume_mm": [70, 20, 20], "cable_routing": "No internal loose harness; short PCB traces only.", "thermal_separation": "At least 25 mm between SHTC3 and charger/regulator; thermal slot around sensor island.", "service_access": "Rear cover provides cell and SWD access.", "assembly_order": ["populate/test PCB", "install display", "install PCB", "install cell", "close enclosure"], "manufacturing_process": "Two-part injection-moldable enclosure with prototype 3D-print option.", "requirement_ids": reqs}],
            "firmware_modules": [_firmware("FW-BOOT", "Boot, clocks, reset, brownout, watchdog, and SWD manufacturing support", ["CMP-MCU", "CMP-SWD"], reqs), _firmware("FW-POWER", "Power-state manager, RTC scheduler, battery gauge, ADC divider, and low-battery policy", ["CMP-MCU", "CMP-GAUGE", "CMP-REG", "CMP-BAT"], reqs), _firmware("FW-SENSORS", "SHTC3 and VEML7700 drivers plus measurement acquisition manager", ["CMP-MCU", "CMP-TH", "CMP-LIGHT"], reqs), _firmware("FW-STORAGE", "SPI NOR driver, journal, CRC, rollover, and interrupted-write recovery", ["CMP-MCU", "CMP-FLASH"], reqs), _firmware("FW-DISPLAY", "Memory LCD driver and UI renderer", ["CMP-MCU", "CMP-DISPLAY"], reqs)],
            "software_tasks": [{"id": "TASK-SAMPLE", "name": "30-second cooperative sample cycle", "owner_module_id": "FW-POWER", "period_ms": 30000, "deadline_ms": 250, "priority": 2, "requirement_ids": reqs}],
            "calculations": calculations,
            "storage_architecture": {"sample_period_s": 30, "samples_per_day": 2880, "retention_days": 30, "record_schema": "uint32 unix_time_s, int16 temp_centi_c, uint16 rh_centi_percent, uint32 lux_milli, uint16 battery_mV, uint16 flags, uint32 sequence, uint32 crc32", "record_size_bytes": 24, "timestamp_representation": "uint32 Unix seconds UTC", "endianness": "little_endian", "required_records": 86400, "required_storage_bytes": 2073600, "metadata_bytes": 65536, "integrity_overhead_bytes": 345600, "wear_leveling_overhead_bytes": 108800, "rollover_margin_bytes": 432000, "allocated_storage_bytes": 2963456, "integrity_method": "CRC-32 per record plus dual journal headers", "page_buffering_strategy": "Buffer ten records in RAM and program one aligned page; flush early before brownout shutdown.", "erase_block_behavior": "Pre-erase the next sector only after the current journal head is committed.", "power_loss_recovery": "Scan dual headers and the final sector for the last valid sequence and CRC.", "rolling_log_behavior": "Circular log overwrites the oldest complete sector after 30 days.", "flash_endurance": "Sector rotation keeps projected erase cycles below the selected flash endurance; verify against datasheet.", "data_export_behavior": "SWD manufacturing utility or future USB service firmware reads records without changing the stored format.", "full_storage_behavior": "Continue circular overwrite; never stop sampling.", "corruption_detection": "CRC-32 and monotonically increasing sequence number", "requirement_ids": reqs},
            "power_states": power_states,
            "verification_obligations": [],
            "risks": [{"id": "RISK-001", "name": "Battery capacity and self-discharge variation", "severity": "warning", "mitigation": "Use conservative derating and validate at temperature extremes.", "requirement_ids": reqs}],
            "questions": [],
        },
    }


def test_environmental_monitor_golden_architecture_is_complete():
    result, diagnostics = run_canonical_pipeline(
        environmental_monitor_candidate(),
        user_prompt=ENVIRONMENTAL_MONITOR_PROMPT,
        repair_callback=None,
        max_repair_passes=5,
    )
    architecture = result["architecture"]
    model = architecture["system_model"]
    assert diagnostics["completion_gate"]["complete"] is True, model["validation_issues"]
    assert architecture["design_status"] == "architecture_complete"
    assert architecture["questions"] == [] and result["questions"] == []
    assert model["architecture_class"]["selected"] == "ultra_low_power_mcu"
    selected = {(item["manufacturer"], item["mpn"]) for item in model["components"]}
    assert ("STMicroelectronics", "STM32U031K8U6") in selected
    assert ("Sensirion", "SHTC3") in selected
    assert ("Vishay Semiconductors", "VEML7700-TT") in selected
    assert ("Sharp", "LS013B7DH03") in selected
    assert ("Winbond", "W25Q32JVSSIQ") in selected
    assert not any(token in json.dumps(model).lower() for token in ("raspberry pi", "or similar", "or equivalent", "tbd"))
    assert any(item["name"].lower().startswith("six-month energy") for item in model["calculations"])
    assert model["storage_architecture"]["required_storage_bytes"] == 2073600
    assert len(model["power_states"]) >= 5
    assert all(req["implementation_ids"] for req in model["requirements"] if req["priority"] == "must")
    assert all(req["verification_obligation_ids"] for req in model["requirements"] if req["priority"] == "must")
    assert canonical_generation_allowed(architecture) is True
    projection = canonical_projection(architecture)
    assert projection["components"] == model["components"]
    assert projection["connections"] == model["electrical_connections"]
    assert model["human_readable_projection"]["architecture_status"] == "Architecture complete"


def test_incomplete_canonical_model_cannot_enable_downstream_generation():
    candidate = environmental_monitor_candidate()
    candidate["architecture"]["power_rails"] = []
    result, _ = run_canonical_pipeline(candidate, user_prompt=ENVIRONMENTAL_MONITOR_PROMPT, repair_callback=None)
    assert result["architecture"]["design_status"] == "architecture_has_unresolved_blockers"
    assert canonical_generation_allowed(result["architecture"]) is False
    assert any(item["validator"] == "validate_power_rails" for item in result["architecture"]["canonical_validation_issues"])


def test_classification_does_not_treat_prohibited_technology_as_requested():
    classification = classify_architecture(ENVIRONMENTAL_MONITOR_PROMPT, {}, {})
    assert classification["selected"] == "ultra_low_power_mcu"


SCENARIOS = [
    ("Battery sensor node with one-year life", "ultra_low_power_mcu"),
    ("High-current three-phase motor controller with FOC", "motor_control_system"),
    ("Industrial CAN controller for a machine", "rf_or_communication_system"),
    ("Small autonomous rover", "robotics_or_mechatronics_system"),
    ("5-inch FPV drone", "robotics_or_mechatronics_system"),
    ("Solar MPPT charge controller", "power_electronics_controller"),
    ("Embedded audio playback device", "general_embedded_mcu"),
    ("BLE wearable activity monitor", "wireless_mcu"),
    ("USB measurement instrument with ADC", "sensor_and_data_acquisition_system"),
    ("High-resolution machine vision neural inference camera", "linux_capable_mpu_or_sbc"),
    ("FPGA signal-processing system in Verilog", "fpga"),
    ("Linux edge-compute gateway", "linux_capable_mpu_or_sbc"),
    ("Synchronous buck power converter", "power_electronics_controller"),
    ("Local temperature data logger", "sensor_and_data_acquisition_system"),
    ("Multi-board warehouse robot", "robotics_or_mechatronics_system"),
    ("Programmable safety interlock", "general_embedded_mcu"),
    ("LoRa RF telemetry device", "wireless_mcu"),
    ("Precision analog acquisition system with 24-bit ADC", "sensor_and_data_acquisition_system"),
    ("Closed-loop stepper control system", "motor_control_system"),
    ("Embedded HMI with touch display", "general_embedded_mcu"),
]


def test_broader_architecture_classification_regression_suite():
    for prompt, expected in SCENARIOS:
        assert classify_architecture(prompt, {}, {})["selected"] == expected, prompt


def test_schema_validation_repair_merge_and_projection_fuzz_1000_cases_do_not_crash():
    rng = random.Random(20260801)
    base = environmental_monitor_candidate()
    result, _ = run_canonical_pipeline(base, user_prompt=ENVIRONMENTAL_MONITOR_PROMPT, repair_callback=None)
    model = result["architecture"]["system_model"]
    collections = ["requirements", "components", "power_sources", "power_rails", "electrical_connections", "interfaces", "mechanical_elements", "firmware_modules", "calculations", "verification_obligations", "power_states"]
    for index in range(1000):
        candidate = deepcopy(model)
        collection = rng.choice(collections)
        if candidate.get(collection) and rng.random() < 0.7:
            record = rng.choice(candidate[collection])
            if isinstance(record, dict):
                record.pop(rng.choice(list(record.keys())), None)
        else:
            candidate[collection] = None if rng.random() < 0.5 else []
        repaired, _ops = deterministic_repair(candidate)
        issues = run_canonical_validators(repaired)
        patch = {"set": {"revision": index + 2}, "upsert": {"risks": [{"id": f"RISK-FUZZ-{index}", "name": "fuzz", "severity": "info"}]}, "remove": {}}
        merged = apply_canonical_patch(repaired, patch)
        json.dumps({"issues": issues, "model": merged}, sort_keys=True, default=str)
        assert merged["revision"] == index + 2


def test_canonical_persistence_migration_preserves_gate_and_extended_state():
    from domain.system_model import migrate_architecture_to_system_model, project_electrical_architecture

    completed, _ = run_canonical_pipeline(
        environmental_monitor_candidate(), user_prompt=ENVIRONMENTAL_MONITOR_PROMPT, repair_callback=None
    )
    architecture = completed["architecture"]
    migrated, _diagnostics = migrate_architecture_to_system_model(
        architecture, existing_model=architecture["system_model"], revision=2
    )
    assert str(migrated["schema_version"]) == "7.0"
    assert migrated["completion_gate"]["complete"] is True
    assert migrated["power_rails"]
    assert migrated["calculations"]
    assert migrated["firmware_modules"]
    projected = project_electrical_architecture(migrated, architecture)
    assert projected["completion_gate"]["complete"] is True
    assert projected["projection_metadata"]["downstream_generation_allowed"] is True


def test_legacy_electrical_blockers_are_part_of_the_canonical_completion_gate():
    candidate = environmental_monitor_candidate()
    candidate["architecture"]["structural_blockers"] = [{
        "rule_id": "POWER.MISSING_RETURN",
        "message": "The display has no ground return.",
        "component_ids": ["CMP-DISPLAY"],
        "repair_instruction": "Add the display ground connection.",
    }]
    result, diagnostics = run_canonical_pipeline(
        candidate, user_prompt=ENVIRONMENTAL_MONITOR_PROMPT, repair_callback=None
    )
    assert diagnostics["completion_gate"]["complete"] is False
    assert result["architecture"]["design_status"] == "architecture_has_unresolved_blockers"
    assert canonical_generation_allowed(result["architecture"]) is False
    assert any(
        item["validator"] == "validate_legacy_electrical_gate"
        for item in result["architecture"]["system_model"]["validation_issues"]
    )


def test_canonical_bom_and_chat_projection_derive_from_the_system_model():
    result, diagnostics = run_canonical_pipeline(
        environmental_monitor_candidate(), user_prompt=ENVIRONMENTAL_MONITOR_PROMPT, repair_callback=None
    )
    architecture = result["architecture"]
    model = architecture["system_model"]
    component_ids = {item["id"] for item in model["components"]}
    assert {item["id"] for item in model["bom_items"]} == component_ids
    assert {item["component_id"] for item in model["bom_items"]} == component_ids
    assert architecture["materials"] == model["bom_items"]
    assert all(item["part_id"] == item["id"] for item in model["components"])
    assert "### Exact component selections" in result["message"]
    assert "### Numerical budgets" in result["message"]
    assert "### Validation plan" in result["message"]
    stage_names = {item["name"] for item in diagnostics["pipeline_stages"]}
    assert {
        "requirement_normalization",
        "architecture_classification",
        "assumption_resolution",
        "candidate_architecture_generation",
        "canonical_model_normalization",
        "deterministic_validation",
        "automatic_repair_loop",
        "final_validation",
        "canonical_persistence",
        "human_readable_projection",
        "downstream_projection_authority",
    } <= stage_names


def _completed_model_for_class(class_name):
    result, _ = run_canonical_pipeline(
        environmental_monitor_candidate(), user_prompt=ENVIRONMENTAL_MONITOR_PROMPT, repair_callback=None
    )
    model = deepcopy(result["architecture"]["system_model"])
    model["architecture_class"] = {
        "selected": class_name,
        "reason": "Golden regression fixture",
        "confidence": 1.0,
        "rejected_unnecessary_classes": [],
    }
    return model


def test_class_specific_golden_closure_rules_cover_motor_fpga_linux_rf_power_and_precision_analog():
    from architecture.canonical_validators import validate_architecture_class_invariants

    motor = _completed_model_for_class("motor_control_system")
    motor["components"].extend([
        {"id": "CMP-MOTOR-DRIVER", "name": "three-phase gate driver inverter motor driver with body-diode freewheel switching path"},
        {"id": "CMP-CURRENT-SENSE", "name": "phase current sense shunt amplifier"},
    ])
    motor["firmware_modules"].append({"id": "FW-MOTOR-FAULT", "name": "overcurrent stall and thermal shutdown fault manager"})
    motor["calculations"].extend([
        {"id": "CALC-MOTOR-THERMAL", "name": "MOSFET conduction loss switching loss and junction temperature thermal budget"},
        {"id": "CALC-MOTOR-PEAK", "name": "phase peak current and stall current budget"},
    ])
    assert validate_architecture_class_invariants(motor) == []

    fpga = _completed_model_for_class("fpga")
    fpga["components"].extend([
        {"id": "CMP-FPGA", "name": "FPGA with PLL clock domains and reset synchronizer"},
        {"id": "CMP-FPGA-CONFIG", "name": "QSPI configuration flash and JTAG configuration connector"},
    ])
    fpga["parameters"].extend([
        {"id": "PAR-FPGA-IO", "name": "LVCMOS33 and LVDS I/O standard bank voltage"},
        {"id": "PAR-FPGA-SEQ", "name": "FPGA power sequencing and rail startup sequence"},
    ])
    fpga["calculations"].append({"id": "CALC-FPGA-TIMING", "name": "static timing closure setup slack hold slack and Fmax"})
    assert validate_architecture_class_invariants(fpga) == []

    linux = _completed_model_for_class("linux_capable_mpu_or_sbc")
    linux["components"].extend([
        {"id": "CMP-EMMC", "name": "eMMC boot storage"},
        {"id": "CMP-DDR", "name": "LPDDR4 system memory"},
    ])
    linux["power_rails"].append({"id": "RAIL-LINUX-SEQUENCE", "name": "PMIC power sequencing startup sequence"})
    linux["firmware_modules"].append({"id": "SW-LINUX", "name": "Linux kernel device tree systemd OS service with safe shutdown filesystem sync"})
    assert validate_architecture_class_invariants(linux) == []

    rf = _completed_model_for_class("wireless_mcu")
    rf["components"].append({"id": "CMP-RF", "name": "915 MHz radio with 50 ohm U.FL antenna"})
    rf["calculations"].append({"id": "CALC-RF-LINK", "name": "RF link budget path loss receiver sensitivity fade margin"})
    rf["risks"].append({"id": "RISK-RF", "name": "FCC regulatory certification"})
    rf["mechanical_elements"].append({"id": "MECH-RF", "name": "antenna keep-out and ground clearance"})
    assert validate_architecture_class_invariants(rf) == []

    power = _completed_model_for_class("power_electronics_controller")
    power["components"].extend([
        {"id": "CMP-POWER-MOSFET", "name": "power MOSFET switch node"},
        {"id": "CMP-POWER-FEEDBACK", "name": "voltage feedback divider and current sense"},
        {"id": "CMP-POWER-PROTECTION", "name": "fuse TVS reverse polarity and overcurrent protection"},
    ])
    power["calculations"].append({"id": "CALC-POWER-LOSS", "name": "converter efficiency switching loss conduction loss thermal dissipation"})
    assert validate_architecture_class_invariants(power) == []

    analog = _completed_model_for_class("sensor_and_data_acquisition_system")
    analog["summary"] = "Precision analog acquisition system with 24-bit ADC and instrumentation amplifier"
    analog["components"].append({"id": "CMP-VREF", "name": "precision voltage reference VREF"})
    analog["parameters"].extend([
        {"id": "PAR-AGND", "name": "analog ground AGND star ground plane"},
        {"id": "PAR-FILTER", "name": "anti alias RC low pass input filter"},
        {"id": "PAR-CAL", "name": "zero calibration and gain calibration"},
    ])
    analog["calculations"].extend([
        {"id": "CALC-NOISE", "name": "input referred RMS noise budget and ENOB"},
        {"id": "CALC-RANGE", "name": "input range full scale gain budget"},
    ])
    assert validate_architecture_class_invariants(analog) == []
