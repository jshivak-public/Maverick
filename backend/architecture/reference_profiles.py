"""Offline deterministic reference fixtures only.

These profiles exist for regression and benchmark tests.  Production
architecture generation must not import them or use them as product-specific
fallback architectures.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Mapping

from .canonical_pipeline import _derived_prompt_requirements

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

def _verification_obligations(requirements):
    obligations = []
    for index, requirement in enumerate(requirements, start=1):
        rid = str(requirement.get("id") or f"REQ-{index:03d}")
        parameter = str(requirement.get("parameter") or "requirement")
        method = str(requirement.get("verification_method") or "test")
        acceptance = str(requirement.get("acceptance_criteria") or "The requirement is satisfied.")
        obligation = {
            "id": f"VER-{index:03d}",
            "requirement_ids": [rid],
            "name": f"Verify {parameter.replace('_', ' ')}",
            "method": method,
            "setup": "Production-equivalent assembled hardware, released firmware, calibrated instruments, and the defined normal operating profile.",
            "procedure": [
                "Configure the production-equivalent system for the requirement's normal operating profile.",
                "Exercise or inspect the implementation using the stated verification method.",
                "Record measured values, calculation inputs, pass/fail limits, and firmware revision.",
            ],
            "measurements": ["observed_result", "acceptance_limit", "margin", "test_conditions"],
            "acceptance_criteria": acceptance,
            "status": "planned",
        }
        if parameter == "battery_life":
            obligation.update({
                "name": "Verify six-month battery runtime",
                "method": "analysis_and_test",
                "setup": "Production-equivalent monitor with normal 30 s sampling, display refresh, flash logging, charger disconnected, a characterized NCR18650B cell, and a precision current profiler/charge integrator.",
                "procedure": [
                    "Capture current waveforms for every power state, including wake, sensor conversion, display refresh, flash program/erase, STOP2, divider sampling, and fault recovery.",
                    "Integrate charge over representative accelerated duty cycles and compare it with the component-level analytical energy budget.",
                    "Apply cell-capacity, regulator-efficiency, temperature, aging, protection, and self-discharge derating; repeat at the defined low and high temperature corners.",
                    "Run interrupted-write, brownout, depleted-cell, accelerated soak, and representative long-duration tests; retain a real-duration six-month confirmation obligation before production release.",
                ],
                "measurements": [
                    "state_current_waveforms_mA", "integrated_charge_mAh", "average_current_uA",
                    "derated_usable_capacity_mAh", "projected_runtime_months", "brownout_voltage_V",
                    "temperature_C", "reset_and_log_recovery_result",
                ],
                "acceptance_criteria": "Projected and measured battery duration is at least six months under the defined operating profile after all stated derating and self-discharge allowances.",
            })
        obligations.append(obligation)
    return obligations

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
            "verification_obligations": _verification_obligations(requirements),
            "risks": [{"id": "RISK-001", "name": "Battery capacity and self-discharge variation", "severity": "warning", "mitigation": "Use conservative derating and validate at temperature extremes.", "requirement_ids": reqs}],
            "questions": [],
        },
    }

_ENVIRONMENTAL_REQUIRED_MARKERS = (
    r"\btemperature\b",
    r"\bhumidity\b",
    r"\bambient light\b|\billuminance\b",
    r"\b30\s*(?:seconds?|s)\b",
    r"\b30\s*days?\b",
    r"\bsix\s*months?\b|\b6\s*months?\b",
    r"\bhandheld\b",
    r"\bmicrocontroller\b|\bmcu\b",
)


def matches_environmental_monitor_reference_profile(prompt: str) -> bool:
    text = str(prompt or "").lower()
    return all(re.search(pattern, text, flags=re.I) for pattern in _ENVIRONMENTAL_REQUIRED_MARKERS)


def _legacy_interface_records(model: Mapping[str, Any]) -> dict[str, list[dict]]:
    records: dict[str, list[dict]] = {
        str(item.get("id")): []
        for item in model.get("components") or []
        if isinstance(item, Mapping) and item.get("id")
    }
    used: set[str] = set()
    for interface in model.get("interfaces") or []:
        if not isinstance(interface, Mapping):
            continue
        protocol = str(interface.get("protocol") or "").lower()
        controller = str(interface.get("controller_component_id") or "")
        peripheral = str(interface.get("peripheral_component_id") or "")
        signals = [str(value) for value in interface.get("signals") or []]
        for component_id, endpoint_role in ((controller, "controller"), (peripheral, "peripheral")):
            if component_id not in records:
                continue
            for signal in signals:
                upper = signal.upper()
                direction = "bidirectional"
                if protocol == "spi":
                    if upper == "MISO":
                        direction = "input" if endpoint_role == "controller" else "output"
                    else:
                        direction = "output" if endpoint_role == "controller" else "input"
                elif protocol == "swd":
                    direction = "bidirectional" if upper == "SWDIO" else ("output" if endpoint_role == "controller" else "input")
                base = re.sub(r"[^a-z0-9]+", "_", f"{component_id}_{protocol}_{signal}".lower()).strip("_") or "interface"
                candidate = base
                suffix = 2
                while candidate in used:
                    candidate = f"{base}_{suffix}"
                    suffix += 1
                used.add(candidate)
                records[component_id].append({
                    "id": candidate,
                    "name": signal,
                    "pin": signal,
                    "kind": "control" if protocol == "swd" else "data",
                    "protocol": protocol,
                    "signal_role": signal,
                    "signal_roles": [signal],
                    "direction": direction,
                    "interface_kind": "data" if protocol not in {"swd"} else "control",
                    "required": True,
                    "required_for_operation": protocol != "swd",
                    "active": True,
                    "selection_status": "selected",
                    "source_of_truth": "deterministic_reference_profile",
                })
    return records


def project_environmental_reference_to_legacy(candidate: Mapping[str, Any]) -> dict:
    """Add the legacy graph/BOM/workflow projection consumed before canonicalization."""
    output = deepcopy(dict(candidate))
    architecture = deepcopy(dict(output.get("architecture") or {}))
    model = architecture
    # Preserve canonical records under explicit keys before the compatibility
    # normalizer canonicalizes legacy graph IDs to snake_case.  The canonical
    # pipeline therefore retains stable CMP-/SUB- IDs while the canvas can keep
    # its existing lowercase identifiers.
    architecture["canonical_components"] = deepcopy(model.get("components") or [])
    architecture["canonical_subsystems"] = deepcopy(model.get("subsystems") or [])
    interface_records = _legacy_interface_records(model)
    legacy_components: list[dict] = []
    for component in model.get("components") or []:
        if not isinstance(component, Mapping):
            continue
        cid = str(component.get("id") or "")
        category = str(component.get("category") or "component")
        legacy = {
            **deepcopy(dict(component)),
            "id": cid,
            "label": component.get("name") or cid,
            "name": component.get("name") or cid,
            "type": category,
            "category": category,
            "role": component.get("function") or "",
            "description": component.get("function") or "",
            "part_id": cid,
            "bom_item_id": cid,
            "required": True,
            "selected_status": "selected",
            "interfaces": interface_records.get(cid, []),
            "typed_interfaces": deepcopy(interface_records.get(cid, [])),
            "pins": [item.get("pin") for item in interface_records.get(cid, []) if item.get("pin")],
        }
        if cid in {"CMP-SUPPORT", "CMP-SWD"}:
            legacy.update({"passive": True, "active": False, "support_only": cid == "CMP-SUPPORT"})
        if cid == "CMP-USB":
            legacy.update({
                "type": "External Power Source",
                "category": "external_power_source",
                "role": "External regulated USB 5 V charging source",
                "voltage": "5 V VBUS source with GND return",
                "capabilities": ["provides_power", "external_interface", "connector"],
            })
        elif cid == "CMP-BAT":
            legacy.update({
                "type": "Power Source",
                "category": "power_source",
                "voltage": "3.0-4.2 V battery output POS and NEG",
                "capabilities": ["provides_power", "energy_storage"],
            })
        legacy_components.append(legacy)

    interface_by_pair: dict[tuple[str, str, str], Mapping[str, Any]] = {}
    for interface in model.get("interfaces") or []:
        if isinstance(interface, Mapping):
            interface_by_pair[(
                str(interface.get("controller_component_id") or ""),
                str(interface.get("peripheral_component_id") or ""),
                str(interface.get("protocol") or "").lower(),
            )] = interface

    legacy_connections: list[dict] = []
    for connection in model.get("electrical_connections") or []:
        if not isinstance(connection, Mapping):
            continue
        source = str(connection.get("source_component_id") or "")
        target = str(connection.get("destination_component_id") or "")
        protocol = str(connection.get("protocol") or "").lower()
        interface = interface_by_pair.get((source, target, protocol), {})
        members = [str(value) for value in interface.get("signals") or []]
        connection_type = str(connection.get("connection_type") or "signal").lower()
        if connection_type == "positive_power":
            classification, wire_kind, kind, roles, conductors = "positive_power", "power", "resource", ["POSITIVE"], ["positive"]
        elif connection_type in {"ground", "return", "power_return"}:
            classification, wire_kind, kind, roles, conductors = "ground", "ground", "resource", ["GROUND"], ["return"]
        else:
            classification, wire_kind, kind, roles, conductors = "data", "data", "relationship", members, []
        legacy_connections.append({
            **deepcopy(dict(connection)),
            "id": str(connection.get("id") or "connection"),
            "from": source,
            "to": target,
            "source_component_id": source,
            "target_component_id": target,
            "from_pin": connection.get("source_pin") or (members[0] if members else ""),
            "to_pin": connection.get("destination_pin") or (members[0] if members else ""),
            "label": connection.get("net_name") or f"{protocol.upper()} bundle",
            "wire": connection.get("net_name") or "",
            "interface": protocol,
            "protocol": protocol,
            "kind": kind,
            "classification": classification,
            "connection_kind": classification,
            "wire_kind": wire_kind,
            "signal_role": roles[0] if len(roles) == 1 else "",
            "signal_roles": roles,
            "member_wires": members or roles,
            "power_conductors": conductors,
            "required": True,
            "composite_protocol_bundle": bool(members),
        })

    materials = []
    for component in model.get("components") or []:
        if not isinstance(component, Mapping):
            continue
        cid = str(component.get("id") or "")
        materials.append({
            "id": cid,
            "component_id": cid,
            "name": component.get("name") or cid,
            "type": component.get("category") or "component",
            "category": component.get("category") or "component",
            "quantity": int(component.get("quantity") or 1),
            "exact_part": component.get("exact_part") or "",
            "manufacturer": component.get("manufacturer") or "",
            "mpn": component.get("mpn") or "",
            "required": True,
            "why": component.get("selection_reason") or component.get("function") or "",
        })
    workflow = [{
        "step": 1,
        "order": 1,
        "title": "Assemble and verify the canonical environmental monitor",
        "description": "Populate, inspect, program, and validate the complete canonical architecture.",
        "material_ids": [item["id"] for item in materials],
        "connections_to_make": [item["id"] for item in legacy_connections],
        "verification": "Run rail, bus, sleep-current, storage-capacity, interrupted-write, and six-month runtime acceptance tests.",
    }]
    architecture["components"] = legacy_components
    architecture["connections"] = legacy_connections
    architecture["materials"] = materials
    architecture["selected_bom"] = materials
    architecture["bom_items"] = materials
    architecture["build_order"] = workflow
    architecture["workflow"] = workflow
    architecture["questions"] = []
    architecture["reference_profile"] = "environmental_monitor_v1"
    architecture["reference_profile_reason"] = "The request exactly matches Maverick's deterministic low-power environmental logger closure profile."
    output["architecture"] = architecture
    output["questions"] = []
    return output


def build_environmental_monitor_reference_candidate(prompt: str) -> dict:
    candidate = environmental_monitor_candidate()
    candidate["architecture"]["user_request"] = str(prompt or ENVIRONMENTAL_MONITOR_PROMPT)
    candidate["architecture"]["canonical_requirements"] = _derived_prompt_requirements(str(prompt or ENVIRONMENTAL_MONITOR_PROMPT))
    requirement_ids = [item["id"] for item in candidate["architecture"]["canonical_requirements"]]
    for collection in (
        "assumption_records", "subsystems", "components", "power_sources", "power_rails",
        "electrical_connections", "interfaces", "mechanical_elements", "firmware_modules",
        "software_tasks", "calculations", "power_states", "risks",
    ):
        for item in candidate["architecture"].get(collection) or []:
            if isinstance(item, dict) and item.get("requirement_ids") is not None:
                item["requirement_ids"] = list(requirement_ids)
    storage = candidate["architecture"].get("storage_architecture")
    if isinstance(storage, dict):
        storage["requirement_ids"] = list(requirement_ids)
    return project_environmental_reference_to_legacy(candidate)

