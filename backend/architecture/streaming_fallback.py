"""Failure-safe helpers for streamed architecture generation.

This module deliberately has no Flask or model-provider dependencies so the
zero-blocker release contract can be tested independently of the HTTP stack.
"""

from __future__ import annotations

import time
from copy import deepcopy
from typing import Any, Dict, Mapping


def snapshot_has_usable_architecture(snapshot: Any) -> bool:
    if not isinstance(snapshot, Mapping):
        return False
    architecture = snapshot.get("architecture") if isinstance(snapshot.get("architecture"), Mapping) else snapshot
    components = architecture.get("components") if isinstance(architecture, Mapping) else None
    connections = architecture.get("connections") if isinstance(architecture, Mapping) else None
    if not isinstance(components, list) or not components:
        return False
    return len(components) == 1 or bool(connections)


def _candidate_summary(snapshot: Mapping[str, Any]) -> Dict[str, Any]:
    architecture = snapshot.get("architecture") if isinstance(snapshot.get("architecture"), Mapping) else snapshot
    architecture = architecture if isinstance(architecture, Mapping) else {}
    components = architecture.get("components") if isinstance(architecture.get("components"), list) else []
    connections = architecture.get("connections") if isinstance(architecture.get("connections"), list) else []
    blockers = architecture.get("structural_blockers") if isinstance(architecture.get("structural_blockers"), list) else []
    return {
        "title": architecture.get("title") or "Working architecture",
        "component_count": len(components),
        "connection_count": len(connections),
        "structural_blocker_count": len(blockers),
        "component_ids": [
            item.get("id") for item in components[:80]
            if isinstance(item, Mapping) and item.get("id")
        ],
        "connection_ids": [
            item.get("id") for item in connections[:120]
            if isinstance(item, Mapping) and item.get("id")
        ],
        "failed_blockers": deepcopy(blockers),
    }


def working_architecture_fallback(
    snapshot: Mapping[str, Any],
    *,
    request_id: str,
    progress: Any,
    error: Exception,
) -> Dict[str, Any]:
    """Keep the last streamed graph visible after an interrupted repair worker.

    The graph remains a non-authoritative working branch: it is never committed,
    it cannot feed downstream artifacts, and its blocker ledger remains visible
    so the user can retry or repair from a concrete system instead of an empty
    canvas.
    """
    summary = _candidate_summary(snapshot)
    architecture_source = snapshot.get("architecture") if isinstance(snapshot.get("architecture"), Mapping) else snapshot
    architecture = deepcopy(dict(architecture_source or {}))
    blockers = deepcopy(summary.get("failed_blockers") or [])
    warning = {
        "id": "architecture_background_repair_interrupted",
        "severity": "retryable_generation_failure",
        "category": "generation_recovery",
        "subject_type": "architecture",
        "subject_id": request_id,
        "message": (
            "Architecture generation stopped after a working candidate was streamed, "
            "but before the zero-blocker release contract completed. The visible graph is not committed."
        ),
        "blocking": False,
        "retryable": True,
        "failure_type": type(error).__name__,
    }
    architecture.update({
        "structural_blockers": blockers,
        "failed_blockers": blockers,
        "structural_blocker_count": len(blockers),
        "design_status": "needs_structural_fix",
        "candidate_state": "working_architecture",
        "lifecycle_state": "working_architecture",
        "status_label": "Working architecture — repair interrupted",
        "readiness_level": "Working architecture — not buildable",
        "render_mode": "working",
        "blocked": True,
        "repair_in_progress": False,
        "background_repair_interrupted": True,
        "recovery_exhausted": False,
        "buildable": False,
        "commit_allowed": False,
        "active_revision_replacement_allowed": False,
        "downstream_generation_allowed": False,
        "workspace_display_allowed": True,
        "failure_type": "repair_interrupted",
        "generation_failure_reason": "streaming_worker_interrupted_before_release",
        "retryable": True,
    })
    for model_key in ("canonical_model", "system_model", "systemModel"):
        model = architecture.get(model_key)
        if not isinstance(model, dict):
            continue
        metadata = dict(model.get("projection_metadata") or {})
        metadata.update({
            "downstream_generation_allowed": False,
            "architecture_lifecycle_state": "working_architecture",
            "validation_status": "repair_required",
        })
        model["projection_metadata"] = metadata

    result: Dict[str, Any] = {
        "mode": "architecture",
        "design_status": "working_architecture",
        "candidate_state": "working_architecture",
        "lifecycle_state": "working_architecture",
        "status_label": "Working architecture — repair interrupted",
        "failure_type": "repair_interrupted",
        "generation_failure_reason": "streaming_worker_interrupted_before_release",
        "repair_in_progress": False,
        "buildable": False,
        "commit_allowed": False,
        "downstream_generation_allowed": False,
        "workspace_display_allowed": True,
        "blocked": True,
        "retryable": True,
        "background_repair_interrupted": True,
        "message": (
            "Maverick streamed a working architecture before the repair worker stopped. "
            "The graph remains visible and editable, but it is not committed and downstream artifacts stay locked."
        ),
        "retryable_generation_failures": [warning],
        "working_candidate_summary": summary,
        "architecture": architecture,
    }
    timing = {
        "request_id": request_id,
        "total_elapsed_ms": int((time.perf_counter() - progress.started_at) * 1000),
        "events": progress.events,
    }
    result["architecture_generation_timing"] = timing
    result["architecture"]["generation_timing"] = timing
    return result
