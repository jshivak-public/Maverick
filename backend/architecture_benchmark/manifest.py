"""Build the deterministic 1,000-case benchmark manifest.

The manifest varies architectural decisions rather than merely changing a
product noun. Every case has a stable ID and is safe to resume/cache.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from .taxonomy import LEVELS

PRODUCTS = {
    1: [
        "USB temperature logger", "battery air-quality badge", "ESP32 irrigation timer", "RP2040 macro keypad",
        "STM32 bicycle light controller", "Arduino greenhouse monitor", "PIC appliance timer", "AVR tachometer",
        "Raspberry Pi kiosk", "BLE asset beacon", "Wi-Fi relay module", "LoRa mailbox sensor", "GNSS trip logger",
        "portable audio player", "electronic combination lock", "smart plant monitor", "door occupancy indicator",
        "USB-C environmental sensor", "battery e-paper dashboard", "simple line-following robot", "servo camera slider",
        "desktop fan controller", "rechargeable LED lantern", "water leak alarm", "basic motorized turntable",
        "consumer alarm clock", "handheld reaction timer", "digital level", "pet feeder controller", "room CO2 display",
    ],
    2: [
        "multi-axis stepper controller", "precision thermocouple instrument", "closed-loop BLDC pump", "load-cell dispenser",
        "battery management monitor", "multi-channel audio mixer", "portable impedance analyzer", "cellular cold-chain logger",
        "LoRa mesh sensor gateway", "GNSS disciplined data logger", "CAN motor-control node", "RS-485 process sensor",
        "USB mixed-signal instrument", "RTOS wearable recorder", "multi-board access controller", "solenoid valve manifold",
        "servo robotic gripper", "closed-loop heater plate", "ultrasonic flow meter", "electrochemical gas detector",
        "wireless vibration monitor", "precision strain gauge reader", "isolated current monitor", "smart battery charger",
        "multi-sensor drone payload", "audio beamforming recorder", "industrial handheld HMI", "portable medical training monitor",
        "four-axis motion stage", "redundant safety interlock controller",
    ],
    3: [
        "autonomous warehouse cart", "Jetson visual inspection station", "ROS 2 mobile manipulator", "smart traffic camera",
        "edge AI wildlife monitor", "stereo depth mapping rover", "indoor delivery robot", "autonomous crop scout",
        "drone perception computer", "robotic sorting cell controller", "Linux industrial HMI", "multi-camera sports tracker",
        "edge speech assistant", "network video recorder", "machine-vision quality gate", "teleoperated inspection crawler",
        "autonomous surface vessel", "warehouse inventory drone", "medical imaging edge appliance", "GPU vibration classifier",
        "BeagleBone deterministic controller", "Jetson plus STM32 gimbal", "ROS 2 warehouse tug", "smart microscope",
        "high-speed document scanner", "retail shelf analytics camera", "edge acoustic monitoring array", "robot lawn mower",
        "autonomous wheelchair prototype", "distributed robot arm controller", "thermal inspection drone", "portable SLAM scanner",
    ],
    4: [
        "FPGA high-speed data acquisition card", "Zynq machine-vision pipeline", "software-defined radio transceiver",
        "FPGA radar preprocessor", "lidar point-cloud accelerator", "PCIe packet capture card", "deterministic motor-control FPGA",
        "LVDS camera aggregator", "SERDES protocol bridge", "FPGA audio DSP platform", "custom Ethernet switch fabric",
        "high-speed oscilloscope acquisition engine", "FPGA ultrasound beamformer", "real-time video scaler", "DDR-backed logic analyzer",
        "multi-channel digital downconverter", "FPGA GNSS correlator", "hardware neural-network accelerator", "custom industrial fieldbus endpoint",
        "FPGA time-sensitive networking node", "Zynq robotic vision controller", "low-latency trading feed processor",
        "FPGA cryptographic appliance", "multi-clock sensor fusion fabric", "PCIe DMA accelerator", "FPGA test-equipment backplane",
        "high-speed ADC calibration engine", "RFSoC spectrum monitor", "FPGA motor encoder interpolator", "deterministic trigger sequencer",
    ],
    5: [
        "isolated 48 V to 12 V converter", "three-phase motor inverter", "bidirectional battery charger", "solar MPPT controller",
        "grid-tied microinverter", "rack battery management system", "high-current electronic load", "AC-DC laboratory supply",
        "EV auxiliary power module", "uninterruptible power supply", "supercapacitor backup module", "regenerative motor drive",
        "portable power station", "isolated gate-driver board", "high-voltage capacitor charger", "battery formation cycler",
        "DC fast-charge power stage", "industrial LED driver", "programmable bench supply", "fuel-cell power conditioner",
        "wind turbine charge controller", "vehicle power distribution unit", "solid-state circuit breaker", "resonant induction heater",
        "medical isolated power supply", "telecom rectifier shelf", "multi-string solar combiner", "active front-end rectifier",
        "thermal-managed battery pack", "grid battery inverter",
    ],
    6: [
        "PLC conveyor line", "distributed packaging machine", "industrial robot cell", "water-treatment control skid",
        "safety PLC press controller", "SCADA pump station", "EtherCAT motion platform", "PROFINET assembly fixture",
        "CANopen material handler", "Modbus furnace controller", "OPC UA factory cell", "redundant process controller",
        "automated palletizer", "distributed warehouse conveyor", "batch chemical reactor", "industrial vision inspection line",
        "servo web-handling machine", "machine-tool retrofit", "automated test stand", "cold-storage refrigeration plant",
        "food processing line", "pharmaceutical filling machine", "semiconductor handling tool", "mining ventilation controller",
        "building automation plant", "industrial boiler controller", "robotic welding cell", "AGV fleet coordination system",
        "safety-rated lift platform", "distributed irrigation pumping station",
    ],
    7: [
        "autonomous electric vehicle", "flight-control computer", "medical infusion platform", "agricultural combine electronics",
        "large autonomous excavator", "megawatt battery storage installation", "distributed radar platform", "uncrewed aircraft avionics",
        "surgical robot architecture", "rail signaling subsystem", "fault-tolerant marine autopilot", "autonomous mining truck",
        "satellite payload controller", "electric vertical takeoff aircraft", "medical ventilator platform", "defense sensor mast",
        "redundant mobile robot", "distributed vehicle domain controller", "industrial exoskeleton", "autonomous emergency response robot",
        "hydrogen energy control system", "high-speed train control network", "aerospace actuation controller", "critical-care monitoring platform",
        "robotic agricultural sprayer", "fault-tolerant drone swarm node", "subsea inspection vehicle", "grid-scale microgrid controller",
        "autonomous snowplow", "multi-domain test range instrument",
    ],
}

COMPUTE_BY_LEVEL = {
    1: ["arduino_class_mcu", "stm32_mcu", "esp32_mcu", "rp2040_mcu", "raspberry_pi_sbc"],
    2: ["stm32_rtos", "esp32_rtos", "dual_mcu", "mcu_plus_analog_frontend", "mcu_plus_wireless_module"],
    3: ["linux_mpu", "jetson_gpu", "mpu_plus_realtime_mcu", "distributed_mcu_mpu", "ros2_compute_cluster"],
    4: ["fpga_only", "cpu_fpga", "zynq_soc", "fpga_plus_mcu", "rfsoc"],
    5: ["digital_power_mcu", "dsp_controller", "mcu_plus_fpga_protection", "analog_control_plus_supervisor", "redundant_power_controllers"],
    6: ["plc", "safety_plc_plus_standard_plc", "industrial_pc_plus_plc", "distributed_motion_controllers", "redundant_plc_pair"],
    7: ["distributed_hybrid", "redundant_mpu_mcu", "fpga_gpu_mcu", "safety_island_plus_domain_compute", "triple_redundant_compute"],
}

RUNTIME_BY_LEVEL = {
    1: ["bare_metal", "simple_scheduler", "embedded_linux"],
    2: ["rtos", "bare_metal_plus_interrupts", "dual_firmware_images"],
    3: ["linux_services", "ros2_linux", "linux_plus_rtos"],
    4: ["hdl_only", "hdl_plus_bare_metal", "hdl_plus_linux"],
    5: ["real_time_control", "bare_metal_protection", "rtos_supervisory"],
    6: ["iec_61131_plc", "plc_plus_linux_supervisor", "distributed_realtime"],
    7: ["mixed_criticality", "partitioned_rtos_linux", "redundant_safety_runtime"],
}

PROTOCOLS_BY_LEVEL = {
    1: ["i2c", "spi", "uart", "usb", "wifi", "ble"],
    2: ["can", "rs485", "ethernet", "usb", "lora", "cellular", "gnss", "i2c_spi"],
    3: ["ethernet", "usb3", "csi", "pcie", "can_fd", "wifi6", "ros2_dds"],
    4: ["pcie", "lvds", "serdes", "10gbe", "axi", "jesd204", "ddr", "custom_protocol"],
    5: ["isolated_can", "rs485", "ethernet", "analog_feedback", "pwm_gate_drive", "grid_sync"],
    6: ["ethercat", "profinet", "opc_ua", "modbus_tcp", "canopen", "safety_fieldbus"],
    7: ["tsn_ethernet", "can_fd", "arinc_429", "spacewire", "redundant_ethernet", "mixed_vehicle_networks"],
}

POWER_BY_LEVEL = {
    1: ["usb_5v", "single_cell_battery", "aa_battery", "12v_adapter"],
    2: ["rechargeable_battery", "24v_industrial", "usb_c_pd", "vehicle_12v"],
    3: ["24v_battery", "48v_battery", "mains_ac", "vehicle_power"],
    4: ["multi_rail_12v_5v_3v3_1v", "pcie_slot_power", "mains_ac", "48v_backplane"],
    5: ["high_voltage_dc", "mains_ac", "three_phase_ac", "solar_plus_battery", "vehicle_hv"],
    6: ["three_phase_mains", "24v_control_power", "redundant_dc_supplies", "industrial_mains_plus_ups"],
    7: ["vehicle_hv_plus_12v", "aircraft_28v", "redundant_battery_buses", "mains_plus_backup", "distributed_hv_lv"],
}

CONTEXT_BY_LEVEL = {
    1: ["consumer", "education", "prototype"],
    2: ["consumer", "industrial", "laboratory", "medical_prototype"],
    3: ["industrial", "robotics", "commercial", "research"],
    4: ["instrumentation", "telecom", "aerospace_prototype", "industrial"],
    5: ["industrial", "automotive", "renewable_energy", "medical"],
    6: ["industrial", "process", "factory_automation", "critical_infrastructure"],
    7: ["automotive", "aerospace", "medical", "agriculture", "defense", "energy"],
}


def _pick(values: list[str], index: int, salt: int = 0) -> str:
    if not values:
        raise ValueError("benchmark variation axis cannot be empty")
    if len(values) == 1:
        return values[0]
    # Use a step coprime to the axis length. The prior formula could collapse an
    # entire axis to one value when the multiplier was divisible by len(values)
    # (for example five compute options with salt=2). This preserves stable,
    # deterministic ordering while guaranteeing a complete cycle.
    step = salt * 2 + 1
    while math.gcd(step, len(values)) != 1:
        step += 2
    return values[(index * step + salt) % len(values)]


def _stable_id(level: int, sequence: int, product: str) -> str:
    digest = hashlib.sha1(f"{level}|{sequence}|{product}".encode()).hexdigest()[:8]
    return f"archbench_l{level}_{sequence + 1:04d}_{digest}"


def _prompt(case: dict[str, Any]) -> str:
    quality = case["specification_quality"]
    base = (
        f"Design a {case['product']} as a {case['maturity'].replace('_', ' ')} {case['context'].replace('_', ' ')} system. "
        f"Use a {case['control_partition'].replace('_', ' ')} {case['compute_architecture'].replace('_', ' ')} architecture "
        f"running {case['runtime'].replace('_', ' ')}, powered by {case['power_source'].replace('_', ' ')}, "
        f"with {case['protocol'].replace('_', ' ')} communications. Optimize for {case['optimization'].replace('_', ' ')}. "
        f"Use {case['control_mode'].replace('_', ' ')} control, {case['processing_location'].replace('_', ' ')} processing, "
        f"and {case['redundancy'].replace('_', ' ')} redundancy. "
        f"Design for a {case['mission_duration_min']}-minute mission window, {case['peak_load_percent']}% peak loading, "
        f"and a {case['production_volume']} unit production assumption."
    )
    constraints = (
        " Produce requirements, subsystem allocation, selected components, power and return paths, interfaces, software/firmware or HDL partition, "
        "mechanical integration, safety/fault handling, verification, and requirement traceability. Mark assumptions and unsupported claims explicitly."
    )
    if quality == "well_specified":
        return base + " Require a measurable power budget, explicit update rate or latency budget, service access, thermal path, and production test strategy." + constraints
    if quality == "incomplete":
        return base + " The enclosure dimensions, exact operating temperature, and final supplier parts are not yet known; make bounded visible assumptions." + constraints
    if quality == "ambiguous":
        return base + " The phrase 'fast and low power' is intentionally ambiguous; expose the tradeoff and ask only if it blocks a safe architecture." + constraints
    return base + " The request simultaneously asks for minimum cost and dual-fault tolerance with no budget increase; identify the conflict and propose a bounded resolution." + constraints


def build_manifest() -> list[dict[str, Any]]:
    manifest: list[dict[str, Any]] = []
    global_index = 0
    for level_info in LEVELS:
        level = int(level_info["level"])
        for local_index in range(int(level_info["target_count"])):
            product = _pick(PRODUCTS[level], local_index, 1)
            compute = _pick(COMPUTE_BY_LEVEL[level], local_index, 2)
            runtime = _pick(RUNTIME_BY_LEVEL[level], local_index, 3)
            protocol = _pick(PROTOCOLS_BY_LEVEL[level], local_index, 4)
            power = _pick(POWER_BY_LEVEL[level], local_index, 5)
            context = _pick(CONTEXT_BY_LEVEL[level], local_index, 6)
            case = {
                "architecture_id": _stable_id(level, local_index, product),
                "sequence": global_index + 1,
                "complexity_level": level,
                "level_slug": level_info["slug"],
                "level_name": level_info["name"],
                "system_category": context,
                "context": context,
                "product": product,
                "control_partition": _pick(["centralized", "distributed", "hierarchical"], local_index, 7),
                "compute_architecture": compute,
                "runtime": runtime,
                "protocol": protocol,
                "connectivity": "offline" if protocol in {"analog_feedback", "pwm_gate_drive", "ddr", "axi"} else ("wireless" if protocol in {"wifi", "wifi6", "ble", "lora", "cellular", "gnss"} else "wired"),
                "power_source": power,
                "optimization": _pick(["cost", "performance", "safety", "low_power"], local_index, 8),
                "maturity": _pick(["prototype", "production_ready"], local_index, 9),
                "processing_location": _pick(["local", "edge_plus_cloud", "distributed_local"], local_index, 10),
                "redundancy": _pick(["none", "monitoring", "failover", "dual_channel"], local_index, 11),
                "specification_quality": _pick(["well_specified", "incomplete", "ambiguous", "conflicting"], local_index, 12),
                "control_mode": _pick(["open_loop", "closed_loop", "supervisory"], local_index, 13),
                "mission_duration_min": 30 + local_index * 5 + level,
                "peak_load_percent": 55 + ((local_index * 7 + level) % 41),
                "production_volume": [1, 10, 100, 1000, 10000][(local_index + level) % 5],
                "expected_capabilities": deepcopy(level_info["focus"]),
                "benchmark_mode": "deterministic_reference",
            }
            case["prompt"] = _prompt(case)
            manifest.append(case)
            global_index += 1
    assert len(manifest) == 1000
    assert len({case["architecture_id"] for case in manifest}) == 1000
    assert len({case["prompt"] for case in manifest}) == 1000
    return manifest


def write_manifest(path: str | Path) -> list[dict[str, Any]]:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest = build_manifest()
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
