"""Canonical architecture schema and status vocabulary.

This module is intentionally dependency-free.  The production pipeline accepts
legacy architecture projections at its boundary, normalizes them into this
contract, and validates the normalized model before any artifact is marked
current.
"""
from __future__ import annotations

CANONICAL_ARCHITECTURE_SCHEMA_VERSION = "7.0"

ARCHITECTURE_CLASSES = (
    "passive_analog_system",
    "discrete_digital_logic",
    "ultra_low_power_mcu",
    "general_embedded_mcu",
    "real_time_control_mcu_or_dsp",
    "wireless_mcu",
    "linux_capable_mpu_or_sbc",
    "fpga",
    "fpga_plus_processor_soc",
    "power_electronics_controller",
    "motor_control_system",
    "robotics_or_mechatronics_system",
    "sensor_and_data_acquisition_system",
    "rf_or_communication_system",
    "mixed_architecture",
)

CANONICAL_STATUSES = (
    "draft",
    "validating",
    "repair_required",
    "complete",
    "infeasible",
)

ISSUE_SEVERITIES = ("blocker", "error", "warning", "info")

CANONICAL_COLLECTIONS = (
    "requirements",
    "assumptions",
    "subsystems",
    "components",
    "power_sources",
    "power_rails",
    "electrical_connections",
    "interfaces",
    "mechanical_elements",
    "firmware_modules",
    "software_tasks",
    "parameters",
    "calculations",
    "evidence",
    "verification_obligations",
    "risks",
    "validation_issues",
    "change_history",
    "power_states",
)

CANONICAL_SYSTEM_MODEL_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version",
        "project_id",
        "revision",
        "status",
        "architecture_class",
        *CANONICAL_COLLECTIONS,
        "projection_metadata",
    ],
    "properties": {
        "schema_version": {"type": "string", "const": CANONICAL_ARCHITECTURE_SCHEMA_VERSION},
        "project_id": {"type": "string"},
        "revision": {"type": "integer", "minimum": 1},
        "status": {"type": "string", "enum": list(CANONICAL_STATUSES)},
        "architecture_class": {"type": "object"},
        **{name: {"type": "array"} for name in CANONICAL_COLLECTIONS},
        "storage_architecture": {"type": "object"},
        "bom_items": {"type": "array"},
        "completion_gate": {"type": "object"},
        "repair_history": {"type": "array"},
        "pipeline_stages": {"type": "array"},
        "human_readable_projection": {"type": "object"},
        "projection_metadata": {"type": "object"},
    },
}

COMPLETION_CRITERIA = (
    "blocker_count == 0",
    "error_count == 0",
    "all_must_requirements_have_implementation == true",
    "all_must_requirements_have_verification == true",
    "canonical_model_schema_valid == true",
)
