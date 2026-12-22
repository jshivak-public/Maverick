from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Mapping, Sequence

from ._utils import as_dict, as_list, clean_id, text, unique_strings


CANONICAL_PROJECTION_ARTIFACTS = {"system_map", "electrical_architecture"}
CURRENT_ARTIFACT_STATUSES = {"current", "synced", "synchronized", "verified", "accepted", "complete", "updated", "implemented"}
INCOMPLETE_ARTIFACT_STATUSES = {"preview", "partial", "draft", "requires_review", "review_required", "blocked", "failed"}
STALE_ARTIFACT_STATUSES = {"stale", "out_of_date", "requires_regeneration", "stale_requires_ai_regeneration", "invalidated", "substitution_required"}
PROPAGATION_PENDING_STATUSES = {"unchanged_requires_acceptance", "unaffected_requires_acceptance", "still_valid_requires_acceptance"}
PROPAGATION_TERMINAL_STATUSES = {"unaffected", "accepted_unchanged", "unresolved"}

ARTIFACT_DEFINITIONS: dict[str, dict[str, Any]] = {
    "system_map": {
        "projection_path": "system_map",
        "dependencies": ["system_model"],
        "generator_version": "system-model-projection/v2",
    },
    "electrical_architecture": {
        "projection_path": "components,connections",
        "dependencies": ["system_model"],
        "generator_version": "system-model-projection/v2",
    },
    "bom": {
        "projection_path": "materials",
        "dependencies": ["system_model", "electrical_architecture"],
        "generator_version": "bom-generator/unassigned",
    },
    "schematic": {
        "projection_path": "schematic",
        "dependencies": ["electrical_architecture", "bom"],
        "generator_version": "schematic-generator/unassigned",
    },
    "firmware_workspace": {
        "projection_path": "software_workspace",
        "dependencies": ["system_model", "electrical_architecture"],
        "generator_version": "firmware-generator/unassigned",
    },
    "virtual_prototype": {
        "projection_path": "virtual_prototype",
        "dependencies": ["system_map", "bom"],
        "generator_version": "virtual-prototype-generator/unassigned",
    },
    "test_plan": {
        "projection_path": "verification_items",
        "dependencies": ["system_model", "schematic", "firmware_workspace", "virtual_prototype"],
        "generator_version": "test-plan-generator/unassigned",
    },
    "build_plan": {
        "projection_path": "workflow_steps",
        "dependencies": ["bom", "schematic", "firmware_workspace", "virtual_prototype", "test_plan"],
        "generator_version": "build-plan-generator/unassigned",
    },
}

ARTIFACT_STATUS_ALIASES: dict[str, tuple[str, ...]] = {
    "system_map": ("system_map",),
    "electrical_architecture": ("electrical_architecture", "architecture"),
    "bom": ("bom",),
    "schematic": ("schematic",),
    "firmware_workspace": ("firmware_workspace", "software_workspace", "firmware_configuration"),
    "virtual_prototype": ("virtual_prototype", "physical_integration", "cad"),
    "test_plan": ("test_plan", "verification"),
    "build_plan": ("build_plan", "build_instructions"),
}


ARTIFACT_MANIFEST_FIELDS = (
    "project_id",
    "system_revision_id",
    "artifact_revision_id",
    "artifact_type",
    "generator_version",
    "model_provider",
    "model_deployment",
    "prompt_version",
    "input_hash",
    "generation_status",
    "validation_status",
    "evidence_dependencies",
    "created_at",
    "superseded_by",
    "human_approval_status",
)


def stamp_artifact_payload(payload: Mapping[str, Any], manifest: Mapping[str, Any]) -> dict:
    """Embed immutable lineage in a generated artifact payload.

    The canonical registry remains authoritative, but artifacts are self-
    describing when exported, cached, or moved outside the project document.
    """
    artifact = deepcopy(dict(payload))
    normalized = {field: deepcopy(manifest.get(field)) for field in ARTIFACT_MANIFEST_FIELDS}
    for field, value in normalized.items():
        artifact[field] = deepcopy(value)
    artifact["artifact_manifest"] = normalized
    artifact["source_revision"] = int(manifest.get("source_revision") or 0)
    artifact["artifact_status"] = text(manifest.get("status") or manifest.get("generation_status"))
    return artifact


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stable_hash(value: Any) -> str:
    body = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def resolve_project_id(architecture: Mapping[str, Any], existing_model: Mapping[str, Any] | None = None) -> str:
    existing = as_dict(existing_model)
    explicit = text(existing.get("project_id") or architecture.get("project_id"))
    if explicit:
        return clean_id(explicit, "project")
    title = text(architecture.get("title") or architecture.get("name") or "project")
    return f"proj_{clean_id(title, 'project')[:48]}"


def resolve_revision(architecture: Mapping[str, Any], existing_model: Mapping[str, Any] | None = None, explicit: int | None = None) -> int:
    if explicit is not None:
        return max(1, int(explicit))
    existing = as_dict(existing_model)
    for value in (existing.get("revision"), architecture.get("system_revision"), architecture.get("architecture_revision")):
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            continue
    return 1


def canonical_revision_payload(
    project_id: str,
    revision: int,
    canonical_state: Mapping[str, Any],
    *,
    schema_version: int,
) -> dict:
    """Return the content-addressed portion of an immutable system revision.

    Artifact manifests and compatibility projections are intentionally excluded.
    A canonical revision describes only multidisciplinary engineering truth.
    """
    return {
        "schema_version": int(schema_version),
        "project_id": project_id,
        "revision": int(revision),
        **deepcopy(dict(canonical_state)),
    }


def build_system_revisions(
    project_id: str,
    revision: int,
    canonical_state: Mapping[str, Any],
    *,
    schema_version: int,
    existing: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[dict], dict]:
    payload = canonical_revision_payload(project_id, revision, canonical_state, schema_version=schema_version)
    content_hash = _stable_hash(payload)
    revision_id = f"{project_id}:system_revision:{revision}:{content_hash[:12]}"

    records: list[dict] = []
    seen_ids: set[str] = set()
    for raw in as_list(existing):
        if not isinstance(raw, Mapping):
            continue
        record = deepcopy(dict(raw))
        record_id = text(record.get("system_revision_id") or record.get("id"))
        if not record_id or record_id in seen_ids:
            continue
        record["id"] = record_id
        record["system_revision_id"] = record_id
        records.append(record)
        seen_ids.add(record_id)

    parent = next((item for item in reversed(records) if int(item.get("revision") or 0) < revision), None)
    existing_current = next((item for item in records if item.get("system_revision_id") == revision_id), None)
    current = existing_current or {
        "id": revision_id,
        "system_revision_id": revision_id,
        "project_id": project_id,
        "revision": int(revision),
        "parent_system_revision_id": text(parent.get("system_revision_id")) if parent else "",
        "content_hash": content_hash,
        "schema_version": int(schema_version),
        "status": "committed",
        "created_at": utc_now(),
        "snapshot": payload,
    }
    if existing_current is None:
        records.append(current)

    records.sort(key=lambda item: (int(item.get("revision") or 0), text(item.get("created_at")), text(item.get("system_revision_id"))))
    return records[-50:], deepcopy(current)


def build_revision_history(
    architecture: Mapping[str, Any],
    revision: int,
    existing: list[Mapping[str, Any]] | None = None,
    *,
    system_revision: Mapping[str, Any] | None = None,
) -> list[dict]:
    """Normalize committed project revisions, including legacy system-patch history."""
    by_id: dict[str, dict] = {}
    for item in as_list(existing):
        if not isinstance(item, Mapping):
            continue
        try:
            number = max(1, int(item.get("revision") or item.get("new_revision")))
        except (TypeError, ValueError):
            continue
        item_id = text(item.get("system_revision_id") or item.get("id")) or f"revision_{number}"
        normalized = deepcopy(dict(item))
        normalized["id"] = item_id
        normalized["revision"] = number
        by_id[item_id] = normalized

    for item in as_list(architecture.get("system_patch_history")):
        if not isinstance(item, Mapping):
            continue
        try:
            number = max(1, int(item.get("new_revision")))
        except (TypeError, ValueError):
            continue
        item_id = text(item.get("system_revision_id")) or f"revision_{number}"
        by_id[item_id] = {
            **by_id.get(item_id, {}),
            "id": item_id,
            "revision": number,
            "parent_revision": int(item.get("base_revision") or max(0, number - 1)),
            "status": "undone" if item.get("undone") else "committed",
            "source": "system_patch",
            "source_patch_id": text(item.get("patch_id")),
            "summary": text(item.get("user_request") or item.get("intent_summary") or f"System revision {number}"),
            "committed_at": text(item.get("timestamp") or item.get("applied_at")),
            "undo_revision": item.get("undo_revision"),
        }

    current_state = as_dict(architecture.get("system_patch_state"))
    exact = as_dict(system_revision)
    current_id = text(exact.get("system_revision_id")) or f"revision_{revision}"
    existing_current = by_id.get(current_id, {})
    by_id[current_id] = {
        **existing_current,
        "id": current_id,
        "system_revision_id": current_id,
        "revision": revision,
        "parent_revision": existing_current.get("parent_revision", max(0, revision - 1)),
        "parent_system_revision_id": text(exact.get("parent_system_revision_id") or existing_current.get("parent_system_revision_id")),
        "content_hash": text(exact.get("content_hash") or existing_current.get("content_hash")),
        "status": text(existing_current.get("status")) or "committed",
        "source": text(existing_current.get("source")) or ("system_patch" if current_state else "system_model_commit"),
        "source_patch_id": text(existing_current.get("source_patch_id") or current_state.get("patch_id")),
        "summary": text(existing_current.get("summary")) or f"Committed immutable system revision {revision}",
        "committed_at": text(existing_current.get("committed_at") or current_state.get("applied_at") or exact.get("created_at")) or utc_now(),
    }
    return sorted(by_id.values(), key=lambda item: (int(item.get("revision") or 0), text(item.get("committed_at")), text(item.get("id"))))[-50:]


def _status_for_artifact(statuses: Mapping[str, Any], artifact_type: str) -> dict:
    for alias in ARTIFACT_STATUS_ALIASES.get(artifact_type, (artifact_type,)):
        candidate = statuses.get(alias)
        if isinstance(candidate, Mapping):
            return deepcopy(dict(candidate))
    return {}


def _source_revision(value: Mapping[str, Any]) -> int:
    for key in (
        "source_revision", "sourceRevision", "synchronized_revision", "system_revision",
        "source_system_revision", "architecture_source_revision", "architectureSourceRevision",
        "source_architecture_revision", "architecture_revision", "architectureRevision",
        "last_valid_architecture_revision", "lastValidArchitectureRevision",
    ):
        try:
            candidate = int(value.get(key))
            if candidate > 0:
                return candidate
        except (TypeError, ValueError):
            continue
    return 0


def _revision_id_for_number(system_revisions: Sequence[Mapping[str, Any]], revision: int) -> str:
    matches = [
        item for item in as_list(system_revisions)
        if isinstance(item, Mapping) and int(item.get("revision") or 0) == int(revision)
    ]
    return text(matches[-1].get("system_revision_id")) if matches else ""


def _manifest_sequence(history: Sequence[Mapping[str, Any]], artifact_type: str) -> int:
    return 1 + sum(1 for item in as_list(history) if isinstance(item, Mapping) and text(item.get("artifact_type") or item.get("artifact")) == artifact_type and text(item.get("artifact_revision_id")))


def _normalize_manifest(
    raw: Mapping[str, Any] | None,
    *,
    artifact_type: str,
    project_id: str,
) -> dict:
    source = deepcopy(as_dict(raw))
    definition = ARTIFACT_DEFINITIONS[artifact_type]
    source_revision = _source_revision(source)
    return {
        **source,
        "project_id": text(source.get("project_id")) or project_id,
        "system_revision_id": text(source.get("system_revision_id")),
        "artifact_revision_id": text(source.get("artifact_revision_id")),
        "artifact_type": artifact_type,
        "generator_version": text(source.get("generator_version")) or definition["generator_version"],
        "model_provider": text(source.get("model_provider")),
        "model_deployment": text(source.get("model_deployment") or source.get("model")),
        "prompt_version": text(source.get("prompt_version")),
        "input_hash": text(source.get("input_hash")),
        "generation_status": clean_id(source.get("generation_status") or source.get("status"), "not_generated"),
        "validation_status": clean_id(source.get("validation_status"), "not_run"),
        "evidence_dependencies": unique_strings(source.get("evidence_dependencies") or source.get("evidence_ids")),
        "created_at": text(source.get("created_at") or source.get("updated_at")),
        "superseded_by": text(source.get("superseded_by")),
        "human_approval_status": clean_id(source.get("human_approval_status"), "not_required"),
        # Compatibility fields. They describe the artifact's own lineage, never
        # the project's newest revision.
        "artifact": artifact_type,
        "projection_path": definition["projection_path"],
        "source": "system_model",
        "source_revision": source_revision,
        "status": clean_id(source.get("status") or source.get("generation_status"), "not_generated"),
        "updated_at": text(source.get("updated_at") or source.get("created_at")),
    }


def _manifest_signature(manifest: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        text(manifest.get("artifact_type")),
        text(manifest.get("system_revision_id")),
        int(manifest.get("source_revision") or 0),
        text(manifest.get("generator_version")),
        text(manifest.get("model_provider")),
        text(manifest.get("model_deployment")),
        text(manifest.get("prompt_version")),
        text(manifest.get("input_hash")),
        clean_id(manifest.get("generation_status"), "not_generated"),
        clean_id(manifest.get("validation_status"), "not_run"),
        clean_id(manifest.get("human_approval_status"), "not_required"),
    )


def _create_manifest(
    artifact_type: str,
    *,
    project_id: str,
    source_revision: int,
    source_system_revision_id: str,
    status: Mapping[str, Any],
    history: Sequence[Mapping[str, Any]],
    generated_at: str | None = None,
    deterministic_projection: bool = False,
) -> dict:
    definition = ARTIFACT_DEFINITIONS[artifact_type]
    created_at = text(status.get("created_at") or status.get("updated_at") or generated_at) or utc_now()
    generation_status = clean_id(status.get("generation_status") or status.get("status"), "complete" if deterministic_projection else "not_generated")
    if deterministic_projection:
        generation_status = "complete"
    validation_status = clean_id(status.get("validation_status") or status.get("review_status"), "valid" if deterministic_projection else "not_run")
    generator_version = text(status.get("generator_version")) or definition["generator_version"]
    model_provider = text(status.get("model_provider")) or ("deterministic" if deterministic_projection else "")
    model_deployment = text(status.get("model_deployment") or status.get("model"))
    prompt_version = text(status.get("prompt_version")) or ("none" if deterministic_projection else "")
    input_hash = text(status.get("input_hash")) or _stable_hash({
        "system_revision_id": source_system_revision_id,
        "artifact_type": artifact_type,
        "generator_version": generator_version,
        "prompt_version": prompt_version,
    })
    explicit_id = text(status.get("artifact_revision_id"))
    artifact_revision_id = explicit_id or f"{project_id}:{artifact_type}:a{_manifest_sequence(history, artifact_type)}"
    manifest = {
        "project_id": project_id,
        "system_revision_id": source_system_revision_id,
        "artifact_revision_id": artifact_revision_id,
        "artifact_type": artifact_type,
        "generator_version": generator_version,
        "model_provider": model_provider,
        "model_deployment": model_deployment,
        "prompt_version": prompt_version,
        "input_hash": input_hash,
        "generation_status": generation_status,
        "validation_status": validation_status,
        "evidence_dependencies": unique_strings(status.get("evidence_dependencies") or status.get("evidence_ids")),
        "created_at": created_at,
        "superseded_by": "",
        "human_approval_status": clean_id(status.get("human_approval_status"), "not_required" if deterministic_projection else "pending"),
        # Compatibility fields
        "artifact": artifact_type,
        "projection_path": definition["projection_path"],
        "source": "system_model",
        "source_revision": int(source_revision),
        "status": "current" if generation_status in CURRENT_ARTIFACT_STATUSES | {"complete"} else generation_status,
        "updated_at": created_at,
    }
    return manifest


def _materialized_status(status: Mapping[str, Any]) -> bool:
    """Return whether a status record proves that artifact bytes were emitted.

    Staleness and regeneration requests describe an existing artifact; they must
    never mint a new artifact revision. Preview/draft records may materialize an
    artifact when tied to an exact source revision.
    """
    if not _source_revision(status):
        return False
    if text(status.get("artifact_revision_id")):
        return True
    token = clean_id(status.get("generation_status") or status.get("status"), "")
    return token in CURRENT_ARTIFACT_STATUSES | {
        "complete", "preview", "partial", "draft", "requires_review", "review_required",
    }


def _legacy_artifact_present(architecture: Mapping[str, Any], artifact_type: str) -> bool:
    if artifact_type == "bom":
        return bool(as_list(architecture.get("materials")) or as_list(architecture.get("bom")))
    if artifact_type == "schematic":
        return bool(as_dict(architecture.get("schematic")) or as_list(architecture.get("schematic_parts")))
    if artifact_type == "firmware_workspace":
        return bool(as_dict(architecture.get("software_workspace")) or as_dict(architecture.get("firmware_workspace")))
    if artifact_type == "virtual_prototype":
        prototype = as_dict(architecture.get("virtual_prototype"))
        return bool(as_list(prototype.get("parts")) or as_dict(prototype.get("cad_model")))
    if artifact_type == "test_plan":
        return bool(as_list(architecture.get("verification_items")) or as_list(architecture.get("test_plan")))
    if artifact_type == "build_plan":
        return bool(as_list(architecture.get("workflow_steps")) or as_list(architecture.get("build_plan")) or as_list(architecture.get("build_instructions")))
    return False


def _derive_manifest_view(manifest: Mapping[str, Any], *, current_revision: int, current_system_revision_id: str, explicit_status: Mapping[str, Any]) -> dict:
    view = deepcopy(dict(manifest))
    source_revision = int(view.get("source_revision") or 0)
    generation_status = clean_id(view.get("generation_status"), "not_generated")
    requested = clean_id(explicit_status.get("status") or explicit_status.get("generation_status"), "")

    if not text(view.get("artifact_revision_id")) or source_revision <= 0:
        status = "not_generated"
    elif requested in PROPAGATION_TERMINAL_STATUSES:
        status = requested
    elif requested in PROPAGATION_PENDING_STATUSES:
        status = requested
    elif requested in INCOMPLETE_ARTIFACT_STATUSES:
        status = "requires_review" if requested in {"preview", "partial", "draft", "review_required"} else requested
    elif requested in STALE_ARTIFACT_STATUSES:
        status = "requires_regeneration" if requested == "stale_requires_ai_regeneration" else requested
    elif source_revision < current_revision or (text(view.get("system_revision_id")) and text(view.get("system_revision_id")) != current_system_revision_id):
        status = "stale"
    elif generation_status in CURRENT_ARTIFACT_STATUSES | {"complete"}:
        status = "current"
    else:
        status = generation_status

    view["status"] = status
    view["is_current"] = status == "current"
    view["is_valid_for_current_revision"] = status in {"current", "unaffected", "accepted_unchanged"}
    view["stale_against_system_revision_id"] = current_system_revision_id if status in {"stale", "requires_regeneration", "invalidated", "substitution_required"} else ""
    view["target_revision"] = current_revision
    view["reason"] = text(explicit_status.get("reason") or explicit_status.get("summary"))
    if status == "stale" and not view["reason"]:
        view["reason"] = f"Generated from system revision {source_revision}; project is now on revision {current_revision}."
    return view


def build_artifact_registry(
    architecture: Mapping[str, Any],
    revision: int,
    *,
    project_id: str,
    system_revision_id: str,
    system_revisions: Sequence[Mapping[str, Any]] | None = None,
    existing_manifests: Mapping[str, Any] | None = None,
    existing_history: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[dict, list[dict]]:
    """Build latest artifact views without falsely advancing stale artifacts.

    Only deterministic canonical projections or an explicit successful generation
    record can create an artifact revision for the current system revision.
    """
    statuses = as_dict(architecture.get("artifact_statuses"))
    history = [
        _normalize_manifest(item, artifact_type=text(item.get("artifact_type") or item.get("artifact")), project_id=project_id)
        for item in as_list(existing_history)
        if isinstance(item, Mapping) and text(item.get("artifact_type") or item.get("artifact")) in ARTIFACT_DEFINITIONS
    ]
    by_id = {text(item.get("artifact_revision_id")): item for item in history if text(item.get("artifact_revision_id"))}
    manifests: dict[str, dict] = {}

    for artifact_type in ARTIFACT_DEFINITIONS:
        status = _status_for_artifact(statuses, artifact_type)
        prior = _normalize_manifest(as_dict(existing_manifests).get(artifact_type), artifact_type=artifact_type, project_id=project_id)
        prior_id = text(prior.get("artifact_revision_id"))
        if not prior_id:
            historical = [item for item in history if item.get("artifact_type") == artifact_type]
            prior = deepcopy(historical[-1]) if historical else prior
            prior_id = text(prior.get("artifact_revision_id"))
        elif prior_id not in by_id:
            # Older projects stored only the latest manifest. Promote that exact
            # record into immutable history before any newer artifact supersedes it.
            history.append(deepcopy(prior))
            by_id[prior_id] = deepcopy(prior)

        candidate: dict | None = None
        if artifact_type in CANONICAL_PROJECTION_ARTIFACTS:
            candidate = _create_manifest(
                artifact_type,
                project_id=project_id,
                source_revision=revision,
                source_system_revision_id=system_revision_id,
                status=status,
                history=history,
                deterministic_projection=True,
            )
        elif _materialized_status(status):
            source_revision = _source_revision(status)
            source_id = text(status.get("system_revision_id")) or _revision_id_for_number(system_revisions or [], source_revision)
            if source_revision == revision and not source_id:
                source_id = system_revision_id
            candidate = _create_manifest(
                artifact_type,
                project_id=project_id,
                source_revision=source_revision,
                source_system_revision_id=source_id,
                status=status,
                history=history,
            )
        elif not prior_id and _legacy_artifact_present(architecture, artifact_type):
            candidate = _create_manifest(
                artifact_type,
                project_id=project_id,
                source_revision=revision,
                source_system_revision_id=system_revision_id,
                status={
                    "status": "complete",
                    "generation_status": "complete",
                    "validation_status": "not_run",
                    "generator_version": "legacy-artifact-import/v1",
                    "model_provider": "legacy_import",
                    "prompt_version": "legacy_unknown",
                    "human_approval_status": "imported",
                    "updated_at": text(architecture.get("updated_at")),
                },
                history=history,
            )

        if candidate is not None and prior_id and _manifest_signature(candidate) == _manifest_signature(prior):
            candidate = deepcopy(prior)
        elif candidate is not None:
            candidate_id = text(candidate.get("artifact_revision_id"))
            if candidate_id in by_id:
                candidate = deepcopy(by_id[candidate_id])
            else:
                if prior_id and prior_id in by_id and prior_id != candidate_id:
                    by_id[prior_id]["superseded_by"] = candidate_id
                    for index, item in enumerate(history):
                        if text(item.get("artifact_revision_id")) == prior_id:
                            history[index] = deepcopy(by_id[prior_id])
                            break
                history.append(deepcopy(candidate))
                by_id[candidate_id] = deepcopy(candidate)

        selected = candidate or prior
        manifests[artifact_type] = _derive_manifest_view(
            selected,
            current_revision=revision,
            current_system_revision_id=system_revision_id,
            explicit_status=status,
        )

    history.sort(key=lambda item: (text(item.get("created_at")), text(item.get("artifact_type")), text(item.get("artifact_revision_id"))))
    return manifests, history[-250:]


def build_artifact_manifests(
    architecture: Mapping[str, Any],
    revision: int,
    existing: Mapping[str, Any] | None = None,
    *,
    project_id: str = "project",
    system_revision_id: str = "",
    system_revisions: Sequence[Mapping[str, Any]] | None = None,
    existing_history: Sequence[Mapping[str, Any]] | None = None,
) -> dict:
    """Compatibility wrapper returning the latest manifest view per artifact."""
    manifests, _ = build_artifact_registry(
        architecture,
        revision,
        project_id=project_id,
        system_revision_id=system_revision_id,
        system_revisions=system_revisions,
        existing_manifests=existing,
        existing_history=existing_history,
    )
    return manifests


def build_artifact_dependency_graph(
    project_id: str,
    system_revision_id: str,
    revision: int,
    manifests: Mapping[str, Any],
) -> dict:
    nodes = [{
        "id": "system_model",
        "artifact_type": "system_model",
        "project_id": project_id,
        "system_revision_id": system_revision_id,
        "status": "current",
    }]
    edges: list[dict] = []
    jobs: list[dict] = []
    for artifact_type, definition in ARTIFACT_DEFINITIONS.items():
        manifest = as_dict(manifests.get(artifact_type))
        status = clean_id(manifest.get("status"), "not_generated")
        nodes.append({
            "id": artifact_type,
            "artifact_type": artifact_type,
            "project_id": project_id,
            "system_revision_id": text(manifest.get("system_revision_id")),
            "artifact_revision_id": text(manifest.get("artifact_revision_id")),
            "status": status,
        })
        for dependency in definition["dependencies"]:
            edges.append({
                "id": f"dependency_{dependency}_{artifact_type}",
                "from": dependency,
                "to": artifact_type,
                "type": "generates_or_invalidates",
            })
        if status not in {"current", "unaffected", "accepted_unchanged", "unresolved"}:
            dependency_revisions = {
                dependency: (
                    system_revision_id
                    if dependency == "system_model"
                    else text(as_dict(manifests.get(dependency)).get("artifact_revision_id"))
                )
                for dependency in definition["dependencies"]
            }
            blocked_by = [
                dependency for dependency in definition["dependencies"]
                if dependency != "system_model" and clean_id(as_dict(manifests.get(dependency)).get("status"), "not_generated") not in {"current", "unaffected", "accepted_unchanged", "unresolved"}
            ]
            awaiting_acceptance = status in PROPAGATION_PENDING_STATUSES
            jobs.append({
                "job_id": f"{project_id}:{system_revision_id}:{artifact_type}",
                "project_id": project_id,
                "system_revision_id": system_revision_id,
                "artifact_type": artifact_type,
                "job_type": "human_disposition" if awaiting_acceptance else "generation",
                "generation_status": "awaiting_acceptance" if awaiting_acceptance else "blocked" if blocked_by else "queued",
                "blocked_by": blocked_by if not awaiting_acceptance else [],
                "allowed_resolutions": ["accepted_unchanged", "unresolved"] if awaiting_acceptance else ["regenerated", "unresolved"],
                "depends_on_artifact_revision_ids": dependency_revisions,
                "input_hash": _stable_hash({
                    "system_revision_id": system_revision_id,
                    "artifact_type": artifact_type,
                    "dependency_revisions": dependency_revisions,
                }),
                "created_at": utc_now(),
            })
    return {
        "project_id": project_id,
        "system_revision_id": system_revision_id,
        "revision": int(revision),
        "nodes": nodes,
        "edges": edges,
        "jobs": jobs,
    }


__all__ = [
    "ARTIFACT_DEFINITIONS",
    "ARTIFACT_MANIFEST_FIELDS",
    "build_artifact_dependency_graph",
    "build_artifact_manifests",
    "build_artifact_registry",
    "build_revision_history",
    "build_system_revisions",
    "stamp_artifact_payload",
    "canonical_revision_payload",
    "resolve_project_id",
    "resolve_revision",
    "utc_now",
]
