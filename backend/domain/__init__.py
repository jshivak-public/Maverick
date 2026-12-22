"""Canonical Maverick domain model."""

from .system_model import (
    SYSTEM_MODEL_COLLECTIONS,
    SYSTEM_MODEL_VERSION,
    commit_system_model,
    migrate_architecture_to_system_model,
    project_electrical_architecture,
    project_system_map,
    validate_system_model,
)

__all__ = [
    "SYSTEM_MODEL_COLLECTIONS",
    "SYSTEM_MODEL_VERSION",
    "commit_system_model",
    "migrate_architecture_to_system_model",
    "project_electrical_architecture",
    "project_system_map",
    "validate_system_model",
]
