"""Dedicated Schematic Agent planner, preview, apply, undo, and history API."""

from __future__ import annotations

from copy import deepcopy
import json
import os
import re
import threading
from typing import Any, Dict, List, Mapping, MutableMapping

from flask import Blueprint, Response, jsonify, request, stream_with_context

from document_upload import attachment_context, attachment_evidence_records
from error_handling import frontend_safe_error, log_backend_exception
from security import demo_scoped_key
from llm import call_llm_json
from schematic_patch import (
    PATCH_OPERATION_TYPES,
    PATCH_SCHEMA_VERSION,
    apply_patch,
    canonical_schematic_for_planner,
    compact_history_record,
    explain_history_record,
    preview_patch,
    stable_hash,
    patch_program_from_auditor_operation,
)
from schematic_validation import validate_schematic_state
from schematic_auditor import _audit as run_schematic_audit

schematic_agent_bp = Blueprint("schematic_agent", __name__)
_HISTORY: MutableMapping[str, List[Dict[str, Any]]] = {}
_HISTORY_LOCK = threading.Lock()
_HISTORY_LIMIT = max(5, min(50, int(os.getenv("SCHEMATIC_AGENT_HISTORY_LIMIT", "30"))))


def _text(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _revision(value: Any, default: int = 1) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _packet(payload: Mapping[str, Any]) -> str:
    return json.dumps(dict(payload), ensure_ascii=False, default=str) + "\n"


def _progress(identifier: str, message: str, elapsed: int, status: str = "done") -> Dict[str, Any]:
    return {
        "type": "progress",
        "event": {"id": identifier, "message": message, "elapsed": elapsed, "status": status, "type": "stage"},
    }


def _history_for(workspace_id: str, supplied: Any = None) -> List[Dict[str, Any]]:
    supplied_records = [dict(item) for item in _list(supplied) if isinstance(item, Mapping)]
    if supplied_records:
        return supplied_records[-_HISTORY_LIMIT:]
    with _HISTORY_LOCK:
        return deepcopy(_HISTORY.get(demo_scoped_key(workspace_id), []))


def _store_history(workspace_id: str, record: Mapping[str, Any]) -> None:
    if not workspace_id or not isinstance(record, Mapping):
        return
    compact = compact_history_record(record)
    with _HISTORY_LOCK:
        records = list(_HISTORY.get(demo_scoped_key(workspace_id), []))
        records.append(compact)
        _HISTORY[demo_scoped_key(workspace_id)] = records[-_HISTORY_LIMIT:]



def _normalized_token(value: Any) -> str:
    return re.sub(r"[^A-Z0-9+_-]+", "", _text(value).upper())


def _part_pin_records(state: Mapping[str, Any]) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for part in _list(state.get("schematicParts")):
        if not isinstance(part, Mapping) or part.get("visualOnly"):
            continue
        part_id = _text(part.get("id"))
        for index, raw_pin in enumerate(_list(part.get("pins"))):
            pin = dict(raw_pin) if isinstance(raw_pin, Mapping) else {"number": index + 1, "label": raw_pin}
            number = _text(pin.get("number")) or str(index + 1)
            names = [_text(pin.get("label") or pin.get("name")), number]
            names.extend(_text(alias) for alias in _list(pin.get("aliases")))
            records.append({
                "part": dict(part),
                "part_id": part_id,
                "pin": pin,
                "pin_id": f"{part_id}-pin-{number}",
                "tokens": {_normalized_token(name) for name in names if _normalized_token(name)},
            })
    return records


def _trace_endpoint_ids(trace: Mapping[str, Any]) -> List[str]:
    points = trace.get("points") if isinstance(trace.get("points"), list) else trace
    if not isinstance(points, list):
        return []
    return [_text(point.get("pinId") or point.get("pin_id")) for point in points if isinstance(point, Mapping) and _text(point.get("pinId") or point.get("pin_id"))]


def _choose_pin(records: List[Mapping[str, Any]], part_id: str, preferred: List[str], *, protocol: str = "", electrical: str = "") -> Mapping[str, Any] | None:
    candidates = [record for record in records if _text(record.get("part_id")) == part_id]
    normalized_preferences = [_normalized_token(value) for value in preferred]
    scored: List[tuple[int, Mapping[str, Any]]] = []
    for record in candidates:
        tokens = set(record.get("tokens") or set())
        pin = _dict(record.get("pin"))
        score = 0
        for index, preferred_token in enumerate(normalized_preferences):
            if preferred_token and preferred_token in tokens:
                score = max(score, 1000 - index * 20)
            elif preferred_token and any(preferred_token in token or token in preferred_token for token in tokens):
                score = max(score, 600 - index * 10)
        pin_protocol = _text(pin.get("protocol")).upper()
        if protocol and pin_protocol == protocol.upper():
            score += 100
        pin_type = _text(pin.get("electricalType") or pin.get("electrical_type")).lower()
        if electrical and electrical.lower() in pin_type:
            score += 60
        voltage = _text(pin.get("voltageDomain") or pin.get("voltage_domain")).upper()
        if preferred and any(value in voltage for value in ("12V", "VBAT", "MOTOR")):
            score += 20
        if score:
            scored.append((score, record))
    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], _text(item[1].get("pin_id"))))
    return scored[0][1]


def _find_part(state: Mapping[str, Any], patterns: List[str], *, pin_preferences: List[str] | None = None) -> Mapping[str, Any] | None:
    records = _part_pin_records(state)
    candidates: List[tuple[int, Mapping[str, Any]]] = []
    for part in _list(state.get("schematicParts")):
        if not isinstance(part, Mapping) or part.get("visualOnly"):
            continue
        haystack = " ".join(_text(part.get(key)) for key in ("id", "label", "name", "type", "partNumber", "part_number")).lower()
        score = sum(100 - index * 5 for index, pattern in enumerate(patterns) if pattern.lower() in haystack)
        if pin_preferences:
            chosen = _choose_pin(records, _text(part.get("id")), pin_preferences)
            if chosen:
                score += 50
        if score:
            candidates.append((score, part))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], _text(item[1].get("id"))))
    return candidates[0][1]


def _existing_net_for_pin(state: Mapping[str, Any], pin_id: str, *, preferred_class: str = "", preferred_label: str = "") -> Mapping[str, Any] | None:
    candidates: List[tuple[int, Mapping[str, Any]]] = []
    for trace in _list(state.get("traces")):
        if not isinstance(trace, Mapping) or trace.get("visualOnly"):
            continue
        endpoints = _trace_endpoint_ids(trace)
        if pin_id not in endpoints:
            continue
        score = 100
        net_class = _text(trace.get("netClass")).upper()
        label = _text(trace.get("label")).upper()
        if preferred_class and preferred_class.upper() == net_class:
            score += 100
        if preferred_label and preferred_label.upper() in label:
            score += 80
        candidates.append((score, trace))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], _text(item[1].get("id"))))
    return candidates[0][1]


def _unique_part_id(state: Mapping[str, Any], base: str) -> str:
    existing = {_text(part.get("id")) for part in _list(state.get("schematicParts")) if isinstance(part, Mapping)}
    if base not in existing:
        return base
    index = 2
    while f"{base}_{index}" in existing:
        index += 1
    return f"{base}_{index}"


def _unique_net_id(state: Mapping[str, Any], base: str) -> str:
    existing = {_text(trace.get("netId")) for trace in _list(state.get("traces")) if isinstance(trace, Mapping)}
    if base not in existing:
        return base
    index = 2
    while f"{base}_{index}" in existing:
        index += 1
    return f"{base}_{index}"


def _operation_common(op: str, operation_id: str, revision: int, architecture_revision: int, reason: str, **fields: Any) -> Dict[str, Any]:
    return {
        "operation_id": operation_id,
        "op": op,
        "atomic_group_id": "group_ina219_insertion",
        "reason": reason,
        "expected_schematic_revision": revision,
        "architecture_source_revision": architecture_revision,
        "evidence_ids": [],
        "approval_required": True,
        "preconditions": [],
        "expected_result": {},
        **fields,
    }


def _ina219_clarification(revision: int, architecture_revision: int, missing: List[str]) -> Dict[str, Any]:
    exact = "; ".join(missing)
    return {
        "schema_version": PATCH_SCHEMA_VERSION,
        "command_type": "clarification_required",
        "base_schematic_revision": revision,
        "base_architecture_revision": architecture_revision,
        "intent_summary": "Insert an INA219 into the existing high-side motor-supply path.",
        "message": f"Maverick could not resolve the INA219 patch because {exact}.",
        "questions": [
            {"id": f"ina219_missing_{index + 1}", "question": item}
            for index, item in enumerate(missing)
        ],
    }


def _deterministic_ina219_patch(user_request: str, payload: Mapping[str, Any]) -> Dict[str, Any] | None:
    """Legacy compatibility hook; physical part/pin authority is no longer local.

    INA219 insertion previously relied on a hard-coded pin catalog. Exact-part
    selection and provider/user-backed terminal resolution now happen in
    Electrical Realization, so this shortcut must never synthesize the part or
    its pins. The normal planner may reference only verified library entries
    exposed in CURRENT_SCHEMATIC, and the patch executor enforces that boundary.
    """
    return None


def _schematic_has_content(state: Mapping[str, Any]) -> bool:
    parts = [part for part in _list(state.get("schematicParts")) if isinstance(part, Mapping) and not bool(part.get("visualOnly"))]
    traces = [trace for trace in _list(state.get("traces")) if isinstance(trace, Mapping)]
    return bool(parts or traces)


def _architecture_has_electrical_context(payload: Mapping[str, Any]) -> bool:
    architecture = _dict(payload.get("architecture"))
    components = [item for item in _list(architecture.get("components")) if isinstance(item, Mapping)]
    connections = [item for item in _list(architecture.get("connections")) if isinstance(item, Mapping)]
    if components or connections:
        return True
    source_graph = _dict(payload.get("source_graph"))
    nodes = [item for item in _list(source_graph.get("nodes")) if isinstance(item, Mapping)]
    edges = [item for item in _list(source_graph.get("edges")) if isinstance(item, Mapping)]
    return bool(nodes or edges)


def _empty_schematic_recovery(user_request: str, payload: Mapping[str, Any]) -> Dict[str, Any] | None:
    state = _dict(payload.get("schematic_state"))
    if _schematic_has_content(state) or not _architecture_has_electrical_context(payload):
        return None
    normalized = user_request.lower().strip()
    if not re.search(r"\b(create|generate|build|wire|draw|make|output|produce|fix|repair|resolve|complete|regenerate|retry|convert|do it|try again)\b", normalized):
        return None
    revision = _revision(payload.get("schematic_revision") or state.get("schematicRevision"))
    architecture_revision = _revision(payload.get("architecture_source_revision") or state.get("architectureSourceRevision"), 0)
    return {
        "schema_version": PATCH_SCHEMA_VERSION,
        "command_type": "regenerate_from_architecture",
        "base_schematic_revision": revision,
        "base_architecture_revision": architecture_revision,
        "intent_summary": "Recover the missing editable schematic from the current approved architecture.",
        "message": "The editable schematic is empty, but the current architecture contains electrical components and connections. Maverick will regenerate and commit the safest grounded schematic instead of asking for another design detail.",
    }


def _deterministic_command(user_request: str, history: List[Mapping[str, Any]], payload: Mapping[str, Any] | None = None) -> Dict[str, Any] | None:
    normalized = user_request.lower().strip()
    if re.search(r"\bundo\b.*\b(last|latest|change|edit|patch)\b|^undo$", normalized):
        return {
            "schema_version": PATCH_SCHEMA_VERSION,
            "command_type": "undo_last_change",
            "intent_summary": "Undo the last committed Schematic Agent change.",
        }
    if re.search(r"\b(explain|what)\b.*\b(changed|change|did you do)\b", normalized):
        latest = history[-1] if history else None
        return {
            "schema_version": PATCH_SCHEMA_VERSION,
            "command_type": "explain_last_change",
            "intent_summary": "Explain the last committed Schematic Agent change.",
            "message": explain_history_record(latest or {}),
        }
    if payload:
        recovery = _empty_schematic_recovery(user_request, payload)
        if recovery is not None:
            return recovery
        ina219_patch = _deterministic_ina219_patch(user_request, payload)
        if ina219_patch is not None:
            return ina219_patch
    if re.search(r"\b(fix|resolve|repair)\b.*\b(blocker|blockers|issues|schematic)\b", normalized) and payload:
        state = _dict(payload.get("schematic_state"))
        revision = _revision(payload.get("schematic_revision") or state.get("schematicRevision"))
        architecture_revision = _revision(payload.get("architecture_source_revision") or state.get("architectureSourceRevision"), 0)
        evidence = [dict(item) for item in _list(payload.get("existing_evidence")) if isinstance(item, Mapping)]
        evidence.extend(attachment_evidence_records(payload.get("attachments")))
        source_graph = _dict(payload.get("source_graph") or state.get("sourceGraph"))
        audit_state = {**state, "sourceGraph": source_graph} if source_graph else state
        audit = run_schematic_audit(
            audit_state,
            revision,
            architecture_revision,
            source_graph,
            existing_evidence=evidence,
            last_user_edit=_text(state.get("lastUserEditSummary")),
        )
        operations: List[Dict[str, Any]] = []
        affected_parts: set[str] = set()
        affected_nets: set[str] = set()
        for issue in _list(audit.get("issues")):
            if not isinstance(issue, Mapping) or _text(issue.get("category")) != "automatically_repairable":
                continue
            for auditor_operation in _list(issue.get("proposed_operations")):
                if not isinstance(auditor_operation, Mapping):
                    continue
                translated = patch_program_from_auditor_operation(
                    audit_state, auditor_operation, revision, architecture_revision,
                )
                if not translated:
                    continue
                operations.extend(deepcopy(_list(translated.get("operations"))))
                affected_parts.update(_text(value) for value in _list(translated.get("affected_part_ids")) if _text(value))
                affected_nets.update(_text(value) for value in _list(translated.get("affected_net_ids")) if _text(value))
        if operations:
            return {
                "schema_version": PATCH_SCHEMA_VERSION,
                "command_type": "patch",
                "request_id": _text(payload.get("request_id")) or f"schematic_auditor_patch_{stable_hash(operations)[:12]}",
                "base_schematic_revision": revision,
                "base_architecture_revision": architecture_revision,
                "intent_summary": "Resolve all currently deterministic Schematic Auditor blockers without regenerating the design.",
                "assumptions": [],
                "affected_part_ids": sorted(affected_parts),
                "affected_net_ids": sorted(affected_nets),
                "operations": operations,
                "validation_expectations": {
                    "must_not_increase_structural_blockers": True,
                    "must_preserve_unaffected_parts": True,
                    "must_preserve_unaffected_manual_routes": True,
                },
                "auditor_run_summary": {
                    "validation_counts": audit.get("validation_counts") or {},
                    "remaining_user_decisions": len(_list(audit.get("user_decisions"))),
                    "remaining_physical_tests": len(_list(audit.get("physical_test_requirements"))),
                },
            }
        blocker_count = int(_dict(audit.get("validation_counts")).get("structural_blockers") or 0)
        return {
            "schema_version": PATCH_SCHEMA_VERSION,
            "command_type": "no_change_required" if blocker_count == 0 else "clarification_required",
            "intent_summary": "No deterministic blocker repair is currently available.",
            "message": (
                "The refreshed Schematic Auditor found no structural blockers."
                if blocker_count == 0
                else f"The refreshed Schematic Auditor found {blocker_count} blocker(s), but none has a deterministic evidence-backed operation yet. Upload the required datasheet or answer the unresolved design decision."
            ),
        }
    if re.search(r"\breplace\b.*\b(mcu|microcontroller|controller)\b", normalized) and not re.search(r"\b(with|using|to)\s+[a-z0-9]", normalized):
        return {
            "schema_version": PATCH_SCHEMA_VERSION,
            "command_type": "clarification_required",
            "intent_summary": "Choose the replacement controller.",
            "question": "Which exact MCU or controller should replace the current one?",
        }
    return None


SYSTEM_PROMPT = f"""
You are Maverick's Schematic Agent planner. Return exactly one JSON object and no prose.
You edit the current schematic with a restricted patch program. The deterministic server may use regenerate_from_architecture only when the editable schematic is empty but an approved architecture is supplied; the model itself must not request full regeneration.
Schema version is {PATCH_SCHEMA_VERSION}.
Top-level command_type must be one of patch, undo_last_change, explain_last_change, clarification_required, no_change_required, regenerate_from_architecture.
For patch, operations may use only: {', '.join(sorted(PATCH_OPERATION_TYPES))}.
Every operation must contain operation_id, op, atomic_group_id, reason, expected_schematic_revision,
architecture_source_revision, evidence_ids, approval_required, preconditions, and expected_result.
Use only existing part, pin, and net IDs supplied in CURRENT_SCHEMATIC, except IDs for explicitly added parts/nets.
CURRENT_SCHEMATIC may include server-supplied verified component-library definitions under available_component_library. Use only those definitions; the model is never physical-pin authority.
For newly added verified-library parts, reference pins with part_id + pin_name. The deterministic executor resolves stable pin IDs only from the verified definition.
Never invent pins, ratings, evidence, component-library definitions, SelectedPart identities, or route geometry. If an exact part or physical terminal is absent, return clarification_required or no_change_required instead of synthesizing it.
Use clarification_required when the target or exact pin mapping is ambiguous.
Preserve all unaffected part IDs, positions, manual routes, custom parts, evidence, and history.
Only list directly affected IDs.  Normal changes require approval_required=true.
For replace_part, preserve instance_id, position, rotation, reference, user_label, and unrelated_metadata by default.
For protocol changes, preserve power and ground and disconnect only the old protocol nets.
For add_support_network, exact topology/value claims require supplied evidence IDs.
For requests to fix blockers, use only safe operations already present in auditor_issues/proposed_operations when available.
Do not output schematic_state, schematicParts, traces, architecture, SVG, coordinates, JavaScript, or Python.
""".strip()


def _planner_prompt(payload: Mapping[str, Any]) -> str:
    state = _dict(payload.get("schematic_state"))
    revision = _revision(payload.get("schematic_revision") or state.get("schematicRevision"))
    architecture_revision = _revision(payload.get("architecture_source_revision") or state.get("architectureSourceRevision"), 0)
    validation = _dict(payload.get("validation_summary")) or validate_schematic_state(state, _dict(payload.get("source_graph")))
    evidence = [dict(item) for item in _list(payload.get("existing_evidence")) if isinstance(item, Mapping)]
    evidence.extend(attachment_evidence_records(payload.get("attachments")))
    history = _history_for(_text(payload.get("workspace_id")), payload.get("recent_patch_history"))
    canonical = canonical_schematic_for_planner(state, validation=validation, evidence=evidence, recent_history=history)
    documents = attachment_context(payload.get("attachments"), max_chars=24000)
    return "\n\n".join([
        f"USER_REQUEST:\n{_text(payload.get('user_request'))}",
        f"EXPECTED_REVISIONS:\nschematic={revision}; architecture_source={architecture_revision}",
        f"CURRENT_SCHEMATIC:\n{json.dumps(canonical, ensure_ascii=False, separators=(',', ':'))}",
        f"UPLOADED_DOCUMENTS:\n{documents}" if documents else "UPLOADED_DOCUMENTS:\nNone",
        "Return the one valid patch-program JSON object now.",
    ])


def _sanitize_program(raw: Any, payload: Mapping[str, Any]) -> Dict[str, Any]:
    program = dict(raw) if isinstance(raw, Mapping) else {}
    state = _dict(payload.get("schematic_state"))
    revision = _revision(payload.get("schematic_revision") or state.get("schematicRevision"))
    architecture_revision = _revision(payload.get("architecture_source_revision") or state.get("architectureSourceRevision"), 0)
    program.setdefault("schema_version", PATCH_SCHEMA_VERSION)
    program.setdefault("command_type", "clarification_required")
    program.setdefault("request_id", _text(payload.get("request_id")) or f"schematic_agent_{stable_hash(payload)[:12]}")
    program.setdefault("base_schematic_revision", revision)
    program.setdefault("base_architecture_revision", architecture_revision)
    program.setdefault("intent_summary", _text(payload.get("user_request")))
    program.setdefault("assumptions", [])
    program.setdefault("affected_part_ids", [])
    program.setdefault("affected_net_ids", [])
    if program.get("command_type") == "patch":
        program.setdefault("operations", [])
        for index, operation in enumerate(_list(program.get("operations"))):
            if not isinstance(operation, dict):
                continue
            operation.setdefault("operation_id", f"op_{index + 1}_{stable_hash(operation)[:8]}")
            operation.setdefault("op", operation.get("operation"))
            operation.setdefault("atomic_group_id", operation["operation_id"])
            operation.setdefault("reason", program.get("intent_summary"))
            operation.setdefault("expected_schematic_revision", revision)
            operation.setdefault("architecture_source_revision", architecture_revision)
            operation.setdefault("evidence_ids", [])
            operation.setdefault("approval_required", True)
            operation.setdefault("preconditions", [])
            operation.setdefault("expected_result", {})
        program.setdefault("validation_expectations", {
            "must_not_increase_structural_blockers": True,
            "must_preserve_unaffected_parts": True,
            "must_preserve_unaffected_manual_routes": True,
        })
    return program


@schematic_agent_bp.post("/schematic/agent/plan/stream")
def schematic_agent_plan_stream():
    payload = request.get_json(silent=True) or {}

    @stream_with_context
    def generate():
        try:
            yield _packet(_progress("inspect_revision", "Inspecting current schematic revision", 0, "active"))
            workspace_id = _text(payload.get("workspace_id"))
            history = _history_for(workspace_id, payload.get("recent_patch_history"))
            deterministic = _deterministic_command(_text(payload.get("user_request")), history, payload)
            if deterministic:
                program = _sanitize_program(deterministic, payload)
                yield _packet(_progress("command_ready", "Resolved command from patch history", 0))
                yield _packet({"type": "final", "data": {"status": "complete", "patch_program": program, "message": program.get("message") or program.get("intent_summary")}})
                return
            yield _packet(_progress("canonical_state", "Building compact typed schematic context", 0))
            yield _packet(_progress("plan_patch", "Planning restricted schematic operations", 0, "active"))
            raw = call_llm_json(
                system_prompt=SYSTEM_PROMPT,
                user_prompt=_planner_prompt(payload),
                temperature=0.0,
                max_tokens=int(os.getenv("SCHEMATIC_AGENT_MAX_TOKENS", "7000")),
                purpose="schematic_agent_patch_plan",
            )
            program = _sanitize_program(raw, payload)
            yield _packet(_progress("plan_ready", "Patch program ready for deterministic preview", 0))
            yield _packet({
                "type": "final",
                "data": {
                    "status": "complete",
                    "patch_program": program,
                    "message": _text(program.get("message") or program.get("question") or program.get("intent_summary")) or "I prepared a bounded schematic patch.",
                },
            })
        except Exception as error:
            log_backend_exception("Schematic Agent planning", error)
            yield _packet({"type": "error", "error": frontend_safe_error("The Schematic Agent could not plan this change.", "schematic_agent_plan_failed").get("error")})

    return Response(generate(), mimetype="application/x-ndjson")


@schematic_agent_bp.post("/schematic/agent/preview")
def schematic_agent_preview():
    try:
        payload = request.get_json(silent=True) or {}
        state = _dict(payload.get("schematic_state"))
        revision = _revision(payload.get("schematic_revision") or state.get("schematicRevision"))
        architecture_revision = _revision(payload.get("architecture_source_revision") or state.get("architectureSourceRevision"), 0)
        result = preview_patch(
            state,
            _dict(payload.get("patch_program")),
            revision,
            architecture_revision,
            _dict(payload.get("source_graph")),
        )
        status = _text(result.get("status"))
        return jsonify(result), 200 if status in {"preview_ready", "unsafe_preview"} else (200 if result.get("ok") else 409)
    except Exception as error:
        log_backend_exception("Schematic Agent preview", error)
        return jsonify({"ok": False, **frontend_safe_error("The schematic patch could not be previewed.", "schematic_agent_preview_failed")}), 500


@schematic_agent_bp.post("/schematic/agent/apply")
def schematic_agent_apply():
    try:
        payload = request.get_json(silent=True) or {}
        state = _dict(payload.get("schematic_state"))
        revision = _revision(payload.get("schematic_revision") or state.get("schematicRevision"))
        architecture_revision = _revision(payload.get("architecture_source_revision") or state.get("architectureSourceRevision"), 0)
        result = apply_patch(
            state,
            _dict(payload.get("patch_program")),
            revision,
            architecture_revision,
            _dict(payload.get("source_graph")),
            preview_fingerprint=_text(payload.get("preview_fingerprint")),
            user_approved=bool(payload.get("user_approved")),
            allow_unsafe=bool(payload.get("allow_unsafe")),
            user_request=_text(payload.get("user_request")),
        )
        if result.get("ok"):
            _store_history(_text(payload.get("workspace_id")), _dict(result.get("history_record")))
        return jsonify(result), 200 if result.get("ok") else 409
    except Exception as error:
        log_backend_exception("Schematic Agent apply", error)
        return jsonify({"ok": False, **frontend_safe_error("The schematic patch could not be applied.", "schematic_agent_apply_failed")}), 500


@schematic_agent_bp.post("/schematic/agent/undo")
def schematic_agent_undo():
    try:
        payload = request.get_json(silent=True) or {}
        workspace_id = _text(payload.get("workspace_id"))
        history = _history_for(workspace_id, payload.get("patch_history"))
        target = _dict(payload.get("history_record")) or (history[-1] if history else {})
        inverse = _dict(target.get("inverse_patch"))
        if not inverse:
            return jsonify({"ok": False, "status": "no_history", "error": "There is no reversible Schematic Agent patch."}), 409
        state = _dict(payload.get("schematic_state"))
        revision = _revision(payload.get("schematic_revision") or state.get("schematicRevision"))
        architecture_revision = _revision(payload.get("architecture_source_revision") or state.get("architectureSourceRevision"), 0)
        inverse["base_schematic_revision"] = revision
        inverse["base_architecture_revision"] = architecture_revision
        for operation in _list(inverse.get("operations")):
            if isinstance(operation, dict):
                operation["expected_schematic_revision"] = revision
                operation["architecture_source_revision"] = architecture_revision
        preview = preview_patch(state, inverse, revision, architecture_revision, _dict(payload.get("source_graph")), allow_internal=True)
        if not bool(payload.get("user_approved")):
            return jsonify({**preview, "status": "undo_preview_ready", "undoes_patch_id": target.get("patch_id")}), 200 if preview.get("ok") else 409
        result = apply_patch(
            state,
            inverse,
            revision,
            architecture_revision,
            _dict(payload.get("source_graph")),
            preview_fingerprint=_text(payload.get("preview_fingerprint")),
            user_approved=True,
            allow_internal=True,
            user_request=f"Undo patch {_text(target.get('patch_id'))}",
        )
        if result.get("ok"):
            record = _dict(result.get("history_record"))
            record["is_undo"] = True
            record["undid_patch_id"] = _text(target.get("patch_id"))
            result["history_record"] = record
            _store_history(workspace_id, record)
        return jsonify(result), 200 if result.get("ok") else 409
    except Exception as error:
        log_backend_exception("Schematic Agent undo", error)
        return jsonify({"ok": False, **frontend_safe_error("The last schematic patch could not be undone.", "schematic_agent_undo_failed")}), 500


@schematic_agent_bp.get("/schematic/agent/history/<safeid:workspace_id>")
def schematic_agent_history(workspace_id: str):
    history = _history_for(_text(workspace_id))
    return jsonify({"ok": True, "workspace_id": workspace_id, "history": history})
