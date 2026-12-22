"""Stable taxonomy and coverage targets for the Maverick architecture benchmark."""
from __future__ import annotations

LEVELS = (
    {
        "level": 1,
        "slug": "basic_embedded_sbc",
        "name": "Basic embedded and single-board-computer systems",
        "target_count": 140,
        "focus": ["single controller", "basic sensors and actuators", "USB or battery power", "basic IoT", "consumer electronics"],
    },
    {
        "level": 2,
        "slug": "advanced_embedded_mixed_signal",
        "name": "Advanced embedded and mixed-signal systems",
        "target_count": 150,
        "focus": ["closed-loop control", "mixed signal", "wireless", "RTOS", "multi-board embedded", "fault handling"],
    },
    {
        "level": 3,
        "slug": "edge_compute_robotics",
        "name": "Microprocessor, edge-computing, and robotics systems",
        "target_count": 160,
        "focus": ["Linux", "application processor plus MCU", "ROS 2", "computer vision", "high-bandwidth sensors", "thermal and storage"],
    },
    {
        "level": 4,
        "slug": "fpga_programmable_logic",
        "name": "FPGA and programmable-logic systems",
        "target_count": 130,
        "focus": ["HDL modules", "clock and reset domains", "memory", "SERDES", "timing", "CPU-FPGA partition"],
    },
    {
        "level": 5,
        "slug": "power_electronics_energy",
        "name": "Power electronics and energy systems",
        "target_count": 140,
        "focus": ["power flow", "switching", "gate drivers", "isolation", "protection", "thermal", "high voltage"],
    },
    {
        "level": 6,
        "slug": "industrial_distributed_control",
        "name": "Industrial and distributed control systems",
        "target_count": 140,
        "focus": ["PLC", "distributed I/O", "industrial networking", "safety PLC", "SCADA", "deterministic control"],
    },
    {
        "level": 7,
        "slug": "multidisciplinary_safety_critical",
        "name": "Complex multidisciplinary and safety-critical systems",
        "target_count": 140,
        "focus": ["redundancy", "fault tolerance", "distributed controllers", "mixed compute", "safety functions", "large mechanical systems"],
    },
)

SCORE_CATEGORIES = (
    "requirements_interpretation",
    "system_completeness",
    "electrical_correctness",
    "mechanical_completeness",
    "software_firmware_correctness",
    "interface_correctness",
    "power_integrity",
    "safety_fault_handling",
    "requirement_traceability",
    "cross_domain_consistency",
    "manufacturability",
    "clarity_usability",
)

SEVERITIES = ("blocker", "critical", "major", "minor", "informational")

VARIATION_AXES = {
    "control_partition": ["centralized", "distributed", "hierarchical"],
    "compute_architecture": ["mcu", "mpu", "fpga", "plc", "hybrid"],
    "runtime": ["bare_metal", "rtos", "linux", "plc_runtime", "hdl_plus_firmware"],
    "connectivity": ["wired", "wireless", "hybrid", "offline"],
    "optimization": ["cost", "performance", "safety", "low_power"],
    "maturity": ["prototype", "production_ready"],
    "processing_location": ["local", "edge_plus_cloud", "distributed_local"],
    "redundancy": ["none", "monitoring", "failover", "dual_channel"],
    "specification_quality": ["well_specified", "incomplete", "ambiguous", "conflicting"],
    "control_mode": ["open_loop", "closed_loop", "supervisory"],
}


def taxonomy_document() -> dict:
    return {
        "benchmark_version": "1000.1",
        "levels": list(LEVELS),
        "score_categories": list(SCORE_CATEGORIES),
        "issue_severities": list(SEVERITIES),
        "variation_axes": VARIATION_AXES,
        "total_target": sum(level["target_count"] for level in LEVELS),
    }
