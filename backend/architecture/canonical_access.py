"""Authoritative access and downstream generation gates for canonical projects."""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping


def _dict(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def canonical_model(architecture: Mapping[str, Any] | None) -> dict:
    architecture = _dict(architecture)
    return _dict(architecture.get("canonical_model") or architecture.get("system_model"))


def canonical_release_contract(architecture: Mapping[str, Any] | None) -> dict:
    architecture = _dict(architecture)
    return _dict(architecture.get("canonical_release_contract"))


def canonical_completion_gate(architecture: Mapping[str, Any] | None) -> dict:
    architecture = _dict(architecture)
    model = canonical_model(architecture)
    release = canonical_release_contract(architecture)
    return _dict(
        architecture.get("canonical_completion_gate")
        or model.get("completion_gate")
        or release.get("completion_gate")
    )


def _compact_release_contract_valid(architecture: Mapping[str, Any] | None) -> bool:
    architecture = _dict(architecture)
    release = canonical_release_contract(architecture)
    if not release:
        return False
    metadata = _dict(release.get("projection_metadata"))
    revision = int(release.get("canonical_revision") or metadata.get("canonical_revision") or 0)
    return bool(
        str(release.get("contract_version") or "") == "1.0"
        and str(release.get("authority") or "") == "canonical_architecture_release"
        and str(release.get("canonical_model_schema_version") or "") == "7.0"
        and str(release.get("system_revision_id") or "").strip()
        and revision >= 1
        and int(metadata.get("canonical_revision") or revision) == revision
        and str(metadata.get("validation_status") or "") == "complete"
        and metadata.get("downstream_generation_allowed") is True
    )


def canonical_generation_allowed(architecture: Mapping[str, Any] | None) -> bool:
    architecture = _dict(architecture)
    model = canonical_model(architecture)
    release = canonical_release_contract(architecture)
    gate = canonical_completion_gate(architecture)
    metadata = _dict(model.get("projection_metadata") or release.get("projection_metadata"))
    canonical_authority_present = bool(model) or _compact_release_contract_valid(architecture)
    unresolved = [
        item for item in (architecture.get("structural_blockers") or [])
        if not isinstance(item, Mapping) or str(item.get("severity") or item.get("status") or "blocker").lower() not in {"resolved", "closed", "info", "informational", "warning"}
    ]
    return bool(
        canonical_authority_present
        and not unresolved
        and architecture.get("blocked") is not True
        and architecture.get("buildable") is not False
        and gate.get("complete") is True
        and int(gate.get("blocker_count") or 0) == 0
        and int(gate.get("error_count") or 0) == 0
        and gate.get("all_must_requirements_have_implementation") is True
        and gate.get("all_must_requirements_have_verification") is True
        and gate.get("canonical_model_schema_valid") is True
        and metadata.get("downstream_generation_allowed") is True
    )



def working_architecture_conversion_allowed(architecture: Mapping[str, Any] | None) -> bool:
    """Allow an agent to project a usable working graph into a draft artifact.

    This is deliberately weaker than canonical release authority. It does not
    claim the architecture is buildable or verified; it only permits the
    downstream agent to create the best grounded editable draft and carry the
    source blocker ledger forward.
    """
    architecture = _dict(architecture)
    components = architecture.get("components") or []
    connections = architecture.get("connections") or architecture.get("electrical_connections") or []
    interfaces = architecture.get("interfaces") or []
    status = str(architecture.get("design_status") or architecture.get("lifecycle_state") or "").strip().lower()
    if status in {"generation_error", "generation_failed", "schema_error"}:
        return False
    return bool(
        isinstance(components, list)
        and len(components) > 0
        and (
            (isinstance(connections, list) and len(connections) > 0)
            or (isinstance(interfaces, list) and len(interfaces) > 0)
        )
    )


def downstream_conversion_projection(
    architecture: Mapping[str, Any] | None,
    *,
    allow_working_architecture: bool = False,
) -> tuple[dict, str]:
    """Return the source graph and authority class for artifact conversion.

    Released architectures use the canonical projection. A caller that
    explicitly opts into working-draft conversion may instead use the current
    model-authored graph without granting it canonical release authority.
    """
    architecture = _dict(architecture)
    if canonical_generation_allowed(architecture):
        return canonical_projection(architecture), "canonical_release"
    if allow_working_architecture and working_architecture_conversion_allowed(architecture):
        projection = deepcopy(architecture)
        # A working graph must never inherit a stale canonical projection from
        # the last released revision. Downstream draft generators should use
        # the visible working graph and derive their own draft model from it.
        for key in (
            "canonical_model",
            "system_model",
            "systemModel",
            "canonical_release_contract",
            "canonical_completion_gate",
        ):
            projection.pop(key, None)
        projection["artifact_conversion_authority"] = "working_architecture_draft"
        projection["downstream_generation_allowed"] = False
        projection["commit_allowed"] = False
        return projection, "working_architecture_draft"
    return {}, ""

def canonical_gate_failure(architecture: Mapping[str, Any] | None, area: str) -> dict:
    model = canonical_model(architecture)
    release = canonical_release_contract(architecture)
    gate = canonical_completion_gate(architecture)
    issues = [
        deepcopy(dict(item))
        for item in (model.get("validation_issues") or release.get("validation_issues") or [])
        if isinstance(item, Mapping) and item.get("severity") in {"blocker", "error"}
    ]
    if not model and not release:
        message = "This project has not been migrated to the canonical architecture schema. Regenerate or repair System Architecture before generating downstream artifacts."
        code = "CANONICAL_MODEL_REQUIRED"
    else:
        message = f"{area} generation is blocked until the canonical architecture has zero blockers and errors with complete implementation and verification traceability."
        code = "CANONICAL_ARCHITECTURE_INCOMPLETE"
    return {
        "code": code,
        "message": message,
        "completion_gate": deepcopy(gate),
        "blockers": issues,
        "can_commit": False,
    }


def canonical_projection(architecture: Mapping[str, Any] | None) -> dict:
    """Return a compatibility projection derived only from the canonical model."""
    architecture = _dict(architecture)
    model = canonical_model(architecture)
    release = canonical_release_contract(architecture)
    if not model and not release:
        return {}
    projection = deepcopy(architecture)
    if not model:
        projection["canonical_completion_gate"] = deepcopy(canonical_completion_gate(architecture))
        projection["design_status"] = "architecture_complete" if canonical_generation_allowed(projection) else "architecture_has_unresolved_blockers"
        projection["buildable"] = canonical_generation_allowed(projection)
        return projection
    projection["system_model"] = deepcopy(model)
    projection["canonical_model"] = deepcopy(model)
    projection["components"] = deepcopy(model.get("components") or [])
    projection["materials"] = deepcopy(model.get("bom_items") or [])
    projection["selected_bom"] = deepcopy(model.get("bom_items") or [])
    projection["bom_items"] = deepcopy(model.get("bom_items") or [])
    projection["connections"] = deepcopy(model.get("electrical_connections") or [])
    projection["electrical_connections"] = deepcopy(model.get("electrical_connections") or [])
    projection["interfaces"] = deepcopy(model.get("interfaces") or [])
    projection["power_sources"] = deepcopy(model.get("power_sources") or [])
    projection["power_rails"] = deepcopy(model.get("power_rails") or [])
    projection["mechanical_elements"] = deepcopy(model.get("mechanical_elements") or [])
    projection["firmware_modules"] = deepcopy(model.get("firmware_modules") or [])
    projection["calculations"] = deepcopy(model.get("calculations") or [])
    projection["verification_obligations"] = deepcopy(model.get("verification_obligations") or [])
    projection["pipeline_stages"] = deepcopy(model.get("pipeline_stages") or [])
    projection["canonical_completion_gate"] = deepcopy(model.get("completion_gate") or {})
    projection["design_status"] = "architecture_complete" if canonical_generation_allowed(projection) else "architecture_has_unresolved_blockers"
    projection["buildable"] = canonical_generation_allowed(projection)
    return projection
