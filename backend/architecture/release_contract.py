"""Architecture candidate/commit contract.

A generated graph is a *candidate* until the authoritative structural validators
report zero build-breaking findings.  This module centralizes that rule so the
backend, recovery workflow, and frontend receive one unambiguous state instead
of inferring buildability from whether a graph happens to contain nodes.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import re
from typing import Any, Mapping, MutableMapping, Sequence


BUILDABLE_STATES = {"buildable_unverified", "committed_architecture"}
BLOCKED_STATE = "working_architecture"


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return str(value or "").strip()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _set_projection_release_state(
    architecture: MutableMapping[str, Any],
    *,
    allowed: bool,
    state: str,
) -> None:
    """Keep the canonical projection gate synchronized with candidate state."""
    updated = False
    for key in ("system_model", "canonical_model"):
        model = architecture.get(key)
        if not isinstance(model, MutableMapping):
            continue
        projection = model.get("projection_metadata")
        if not isinstance(projection, MutableMapping):
            projection = {}
            model["projection_metadata"] = projection
        projection["downstream_generation_allowed"] = bool(allowed)
        projection["architecture_lifecycle_state"] = state
        updated = True
    if not updated:
        return


def _token(value: Any, fallback: str = "") -> str:
    token = re.sub(r"[^a-z0-9]+", "_", _text(value).lower()).strip("_")
    return token or fallback


def _issue_id(issue: Any, index: int) -> str:
    if isinstance(issue, Mapping):
        return _text(issue.get("issue_id") or issue.get("id")) or (
            f"{_text(issue.get('rule_id') or issue.get('code')) or 'ARCHITECTURE.BLOCKER'}:{_text(issue.get('subject_id')) or index + 1}"
        )
    return f"ARCHITECTURE.BLOCKER:{index + 1}"


def _rule_id(issue: Any) -> str:
    if isinstance(issue, Mapping):
        return _text(issue.get("rule_id") or issue.get("code") or issue.get("validator")) or "ARCHITECTURE.BLOCKER"
    return "ARCHITECTURE.BLOCKER"


def _message(issue: Any) -> str:
    if isinstance(issue, Mapping):
        return _text(
            issue.get("message")
            or issue.get("explanation")
            or issue.get("problem")
            or issue.get("summary")
        )
    return _text(issue)


def _object_ids(issue: Any) -> list[str]:
    if not isinstance(issue, Mapping):
        return []
    values: list[str] = []
    for key in (
        "subject_id", "component_id", "connection_id", "net_id", "bus_id",
        "source_component_id", "target_component_id",
    ):
        value = _text(issue.get(key))
        if value:
            values.append(value)
    for key in ("object_ids", "affected_object_ids", "component_ids", "connection_ids"):
        for value in _list(issue.get(key)):
            value = _text(value)
            if value:
                values.append(value)
    return list(dict.fromkeys(values))


def _attempts_for_issue(
    issue: Any,
    *,
    repair_guard_history: Sequence[Mapping[str, Any]] | None = None,
    repair_log: Sequence[Mapping[str, Any]] | None = None,
    generation_attempts: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict]:
    rule = _rule_id(issue).lower()
    subject_ids = set(_object_ids(issue))
    attempts: list[dict] = []

    for entry in generation_attempts or []:
        if not isinstance(entry, Mapping):
            continue
        attempts.append({
            "tier": _text(entry.get("tier") or entry.get("kind")) or "generation",
            "status": _text(entry.get("status")) or ("accepted" if entry.get("accepted") else "rejected"),
            "reason": _text(entry.get("reason") or entry.get("error") or entry.get("rejected_reason")),
            "before_blockers": entry.get("before_blockers") or entry.get("before_root_causes"),
            "after_blockers": entry.get("after_blockers") or entry.get("after_root_causes"),
        })

    for entry in repair_guard_history or []:
        if not isinstance(entry, Mapping):
            continue
        attempts.append({
            "tier": "bounded_patch",
            "status": "accepted" if entry.get("accepted") else "rejected",
            "reason": _text(entry.get("reason") or entry.get("rejected_reason")),
            "before_blockers": entry.get("before_root_causes") or entry.get("before_findings"),
            "after_blockers": entry.get("after_root_causes") or entry.get("after_findings"),
        })

    for entry in repair_log or []:
        if not isinstance(entry, Mapping):
            continue
        haystack = " ".join(_text(entry.get(key)) for key in (
            "rule", "rule_id", "repair_rule", "target_id", "subject_id", "reason",
        )).lower()
        if rule and rule != "architecture.blocker" and rule not in haystack:
            if subject_ids and not any(subject.lower() in haystack for subject in subject_ids):
                continue
        attempts.append({
            "tier": "deterministic_closure",
            "status": "applied" if entry.get("applied", True) else "skipped",
            "reason": _text(entry.get("reason") or entry.get("description") or entry.get("repair_rule") or entry.get("rule")),
            "target_id": _text(entry.get("target_id") or entry.get("subject_id")),
        })

    # Keep the card useful instead of flooding it with the complete global log.
    output: list[dict] = []
    seen = set()
    for attempt in attempts:
        key = tuple((name, str(value)) for name, value in sorted(attempt.items()) if value not in (None, "", []))
        if key in seen:
            continue
        seen.add(key)
        output.append({key: value for key, value in attempt.items() if value not in (None, "", [])})
    return output[-8:]


def build_resolution_ledger(
    blockers: Sequence[Any],
    *,
    repair_guard_history: Sequence[Mapping[str, Any]] | None = None,
    repair_log: Sequence[Mapping[str, Any]] | None = None,
    generation_attempts: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict]:
    ledger: list[dict] = []
    for index, issue in enumerate(blockers or []):
        message = _message(issue) or "A build-breaking architecture contract remains unresolved."
        rule_id = _rule_id(issue)
        object_ids = _object_ids(issue)
        repairability = _text(issue.get("repairability")) if isinstance(issue, Mapping) else ""
        expected = ""
        current = ""
        repair_instruction = ""
        if isinstance(issue, Mapping):
            expected = _text(issue.get("expected_behavior") or issue.get("expected") or issue.get("required_contract"))
            current = _text(issue.get("observed_behavior") or issue.get("actual") or issue.get("current_contract"))
            repair_instruction = _text(issue.get("repair_instruction") or issue.get("recommended_correction") or issue.get("next_action"))
        next_actions = []
        if repair_instruction:
            next_actions.append(repair_instruction)
        if repairability in {"needs_lookup", "repairable_after_lookup"}:
            next_actions.append("Verify the exact part rating, pinout, or datasheet contract, then rerun recovery.")
        elif repairability in {"requires_user_decision", "user_decision"}:
            next_actions.append("Choose one of the ranked compatible topology options; Maverick will dry-run it before approval.")
        else:
            next_actions.append("Run full architecture recovery from the locked requirements; the active architecture will remain unchanged until a zero-blocker candidate is approved.")
        ledger.append({
            "issue_id": _issue_id(issue, index),
            "rule_id": rule_id,
            "title": _text(issue.get("title")) if isinstance(issue, Mapping) else rule_id,
            "message": message,
            "severity": _text(issue.get("severity")) if isinstance(issue, Mapping) else "structural_blocker",
            "affected_object_ids": object_ids,
            "current_contract": current,
            "expected_contract": expected,
            "repairability": repairability or "recovery_required",
            "attempts": _attempts_for_issue(
                issue,
                repair_guard_history=repair_guard_history,
                repair_log=repair_log,
                generation_attempts=generation_attempts,
            ),
            "next_actions": list(dict.fromkeys(action for action in next_actions if action)),
            "resolution_status": "unresolved",
        })
    return ledger


def apply_candidate_release_contract(
    result: Mapping[str, Any],
    *,
    base_revision: int | None = None,
    generation_attempts: Sequence[Mapping[str, Any]] | None = None,
) -> dict:
    """Apply the only commit rule: zero structural blockers.

    Verification obligations may remain. Structural blockers may not feed
    downstream artifacts. A blocked graph still becomes the visible working
    architecture so the user can inspect it while repair continues.
    """
    output = deepcopy(dict(result or {}))
    architecture: MutableMapping[str, Any] = output.get("architecture") if isinstance(output.get("architecture"), MutableMapping) else {}
    output["architecture"] = architecture
    blockers = list(_list(architecture.get("structural_blockers")))
    graph_usable = bool(_list(architecture.get("components"))) and (
        len(_list(architecture.get("components"))) == 1 or bool(_list(architecture.get("connections")))
    )
    fatal_failure = _text(output.get("failure_type") or architecture.get("failure_type")) in {
        "schema_invalid", "truncated_json", "retryable_generation_failure", "generation_failed",
    }
    buildable = bool(graph_usable and not blockers and not fatal_failure)
    verification_count = len(_list(architecture.get("verification_items")))

    resolved_base_revision = int(base_revision or architecture.get("base_architecture_revision") or architecture.get("architecture_revision") or 0)
    architecture["base_architecture_revision"] = resolved_base_revision
    architecture["architecture_revision"] = int(architecture.get("architecture_revision") or (resolved_base_revision + 1) or 1)
    architecture["structural_blocker_count"] = len(blockers)
    architecture["workspace_display_allowed"] = bool(graph_usable and not fatal_failure)
    architecture["commit_allowed"] = buildable
    architecture["downstream_generation_allowed"] = buildable
    architecture["draft_downstream_generation_allowed"] = bool(graph_usable and not fatal_failure)
    architecture["buildable"] = buildable
    architecture["active_revision_replacement_allowed"] = buildable

    if buildable:
        architecture["lifecycle_state"] = "buildable_unverified"
        architecture["candidate_state"] = "buildable_unverified"
        architecture["design_status"] = "buildable_unverified"
        architecture["status_label"] = "Buildable — verification pending" if verification_count else "Buildable architecture"
        architecture["readiness_level"] = architecture["status_label"]
        architecture["blocked"] = False
        architecture["render_mode"] = "normal"
        architecture["blocked_title"] = ""
        architecture["resolution_ledger"] = []
        architecture["workspace_display_allowed"] = True
        architecture["repair_in_progress"] = False
        architecture["automatic_repair_in_progress"] = False
        architecture["recovery_exhausted"] = False
        architecture["recovery_state"] = "CANONICAL_READY"
        architecture.pop("failed_blockers", None)
        architecture.pop("generation_failure_reason", None)
        architecture.pop("working_candidate_summary", None)
        architecture.pop("candidate_preservation_policy", None)
        _set_projection_release_state(
            architecture,
            allowed=True,
            state="buildable_unverified",
        )
        output["candidate_state"] = "buildable_unverified"
        output["lifecycle_state"] = "buildable_unverified"
        output["design_status"] = "buildable_unverified"
        output["commit_allowed"] = True
        output["downstream_generation_allowed"] = True
        output["draft_downstream_generation_allowed"] = True
        output["active_revision_replacement_allowed"] = True
        output["workspace_display_allowed"] = True
        output["buildable"] = True
        output["repair_in_progress"] = False
        output["automatic_repair_in_progress"] = False
        output["recovery_exhausted"] = False
        output["recovery_state"] = "CANONICAL_READY"
        output["structural_blockers"] = []
        output["build_breaking_issue_count"] = 0
        output.pop("unresolved_blockers", None)
        output.pop("generation_failure_reason", None)
        output.pop("working_candidate_summary", None)
    else:
        architecture["lifecycle_state"] = BLOCKED_STATE
        architecture["candidate_state"] = BLOCKED_STATE
        architecture["design_status"] = BLOCKED_STATE
        architecture["status_label"] = "Working architecture — repair in progress"
        architecture["readiness_level"] = "Working architecture — not buildable"
        architecture["blocked"] = True
        architecture["active_revision_replacement_allowed"] = True
        architecture["workspace_display_allowed"] = True
        architecture["downstream_generation_allowed"] = False
        architecture["draft_downstream_generation_allowed"] = bool(graph_usable and not fatal_failure)
        architecture["render_mode"] = "working"
        architecture["blocked_title"] = "Working architecture has build-breaking blockers"
        architecture["repair_in_progress"] = True
        architecture["automatic_repair_in_progress"] = True
        architecture.setdefault("recovery_state", "AUTOMATED_REPAIR_IN_PROGRESS")
        architecture["resolution_ledger"] = build_resolution_ledger(
            blockers,
            repair_guard_history=_list(architecture.get("repair_guard_history")),
            repair_log=_list(architecture.get("repair_log")),
            generation_attempts=generation_attempts,
        )
        architecture["candidate_preservation_policy"] = {
            "working_architecture_visible": True,
            "last_buildable_revision_preserved_for_downstream": True,
            "downstream_artifacts_unchanged": True,
            "approval_required_for_fundamental_topology_replacement": True,
            "commit_condition": "zero_structural_blockers",
        }
        _set_projection_release_state(
            architecture,
            allowed=False,
            state=BLOCKED_STATE,
        )
        output["candidate_state"] = BLOCKED_STATE
        output["lifecycle_state"] = BLOCKED_STATE
        output["design_status"] = BLOCKED_STATE
        output["commit_allowed"] = False
        output["downstream_generation_allowed"] = False
        output["draft_downstream_generation_allowed"] = bool(graph_usable and not fatal_failure)
        output["active_revision_replacement_allowed"] = True
        output["workspace_display_allowed"] = True
        output["buildable"] = False
        output["repair_in_progress"] = True
        output["automatic_repair_in_progress"] = True
        output["recovery_state"] = architecture.get("recovery_state") or "AUTOMATED_REPAIR_IN_PROGRESS"
        output["structural_blockers"] = blockers
        if graph_usable and blockers:
            root_count = int((architecture.get("root_cause_counts") or {}).get("structural_blockers") or len(architecture.get("root_cause_groups") or []) or len(blockers))
            output["message"] = (
                f"Maverick loaded the working architecture with {root_count} build-breaking root cause"
                f"{' remaining' if root_count == 1 else 's remaining'}. The graph and blocker ledger are visible in the workspace. "
                "Downstream artifacts remain gated while the embedded agent continues bounded repair from the locked requirements."
            )
    return output


def candidate_is_committable(architecture: Mapping[str, Any] | None) -> bool:
    if not isinstance(architecture, Mapping):
        return False
    return bool(
        architecture.get("commit_allowed") is True
        and architecture.get("buildable") is True
        and not _list(architecture.get("structural_blockers"))
        and _text(architecture.get("lifecycle_state") or architecture.get("candidate_state")) in BUILDABLE_STATES
    )


def mark_architecture_committed(
    architecture: Mapping[str, Any],
    *,
    revision: int | None = None,
    committed_at: str | None = None,
) -> dict:
    """Promote a zero-blocker candidate to the active architecture revision.

    This promotion function is deliberately separate from generation.  The
    model and closure loop can produce a ``buildable_unverified`` candidate,
    but only the explicit project-commit path may label it
    ``committed_architecture`` and authorize downstream artifacts.
    """
    contracted = apply_candidate_release_contract(
        {"architecture": architecture},
        base_revision=int(
            revision
            or architecture.get("base_architecture_revision")
            or architecture.get("architecture_revision")
            or 0
        ),
    )
    candidate = contracted["architecture"]
    if not candidate_is_committable(candidate):
        raise ValueError("Architecture cannot be committed while structural blockers remain.")

    committed = deepcopy(candidate)
    if revision is not None:
        committed["architecture_revision"] = int(revision)
    committed["lifecycle_state"] = "committed_architecture"
    committed["candidate_state"] = "buildable_unverified"
    committed["design_status"] = "committed_architecture"
    committed["status_label"] = (
        "Committed — verification pending"
        if _list(committed.get("verification_items"))
        else "Committed architecture"
    )
    committed["readiness_level"] = committed["status_label"]
    committed["committed_at"] = _text(committed_at) or _utc_now()
    committed["commit_allowed"] = True
    committed["active_revision_replacement_allowed"] = True
    committed["downstream_generation_allowed"] = True
    committed["buildable"] = True
    committed["blocked"] = False
    committed["render_mode"] = "normal"
    committed["structural_blocker_count"] = 0
    committed["resolution_ledger"] = []
    committed.pop("candidate_preservation_policy", None)
    _set_projection_release_state(
        committed,
        allowed=True,
        state="committed_architecture",
    )
    return committed
