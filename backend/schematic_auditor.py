"""Transactional auditor for Maverick schematic workspaces.

This module orchestrates the authoritative schematic validator.  It exposes a
restricted operation contract, applies operations to a transaction copy, and
commits only when validation quality is preserved or improved.  It never asks
an LLM to redraw a schematic and never mutates architecture intent silently.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
import threading
import uuid
from typing import Any, Dict, List, Mapping, MutableMapping, Sequence, Tuple

from flask import Blueprint, jsonify, request

from document_upload import attachment_evidence_records
from error_handling import frontend_safe_error, log_backend_exception
from security import demo_scoped_key
from schematic_validation import validate_schematic_state
from schematic_patch import apply_patch as apply_shared_schematic_patch, patch_program_from_auditor_operation


schematic_auditor_bp = Blueprint("schematic_auditor", __name__)

ISSUE_CATEGORIES = {
    "automatically_repairable",
    "repairable_after_lookup",
    "requires_user_decision",
    "requires_physical_test",
    "not_applicable_or_false_positive",
}

OPERATION_TYPES = {
    "reroute_net",
    "trim_route_segment",
    "remove_orphan_segment",
    "snap_route_endpoint",
    "add_junction",
    "remove_junction",
    "bind_power_symbol_to_net",
    "add_power_symbol",
    "remove_unused_power_symbol",
    "connect_schematic_pins",
    "disconnect_schematic_net",
    "update_net_class",
    "update_net_label",
    "synchronize_from_architecture",
    "mark_requires_build_test",
    "attach_evidence",
    "dismiss_issue",
}

REQUIRED_OPERATION_FIELDS = {
    "operation_id",
    "operation",
    "reason",
    "rule_ids",
    "evidence_ids",
    "expected_schematic_revision",
    "architecture_source_revision",
    "confidence",
    "approval_required",
    "expected_result",
}

AUTO_ROUTE_CODES = {
    "SCHEMATIC.ROUTE_ENDPOINT_METADATA_MISSING",
    "SCHEMATIC.ROUTE_START_ANCHOR_MISSING",
    "SCHEMATIC.ROUTE_END_ANCHOR_MISSING",
    "SCHEMATIC.ROUTE_DANGLING",
    "SCHEMATIC.ROUTE_START_NOT_SNAPPED",
    "SCHEMATIC.ROUTE_END_NOT_SNAPPED",
    "SCHEMATIC.ROUTE_NONFINITE_POINT",
    "SCHEMATIC.ROUTE_ZERO_LENGTH_SEGMENT",
    "SCHEMATIC.ROUTE_NONORTHOGONAL_SEGMENT",
    "SCHEMATIC.ROUTE_INTERSECTS_COMPONENT",
    "SCHEMATIC.GEOMETRIC_CONNECTIVITY_MISMATCH",
}

LOOKUP_CODES = {
    "SCHEMATIC.SUPPORT_VALUE_VERIFY",
    "SCHEMATIC.BUZZER_CONNECTION_SEMANTICS_UNVERIFIED",
}

_RUNS: MutableMapping[str, Dict[str, Any]] = {}
_RUNS_LOCK = threading.Lock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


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


def _stable_hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _operation_id(prefix: str, *parts: Any) -> str:
    basis = ":".join(_text(part) for part in parts if _text(part))
    return f"{prefix}_{hashlib.sha1(basis.encode('utf-8')).hexdigest()[:12]}"


def _trace_points(trace: Mapping[str, Any]) -> List[Dict[str, Any]]:
    return [dict(point) for point in _list(trace.get("points")) if isinstance(point, Mapping)]


def _trace_id(trace: Mapping[str, Any], index: int) -> str:
    return _text(
        trace.get("id")
        or trace.get("routeId")
        or trace.get("sourceArchitectureEdgeId")
        or trace.get("supportRequirementId")
        or trace.get("netId")
    ) or f"trace_{index}"


def _pin_index(state: Mapping[str, Any]) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    result: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for part in _list(state.get("schematicParts")):
        if not isinstance(part, Mapping):
            continue
        part_id = _text(part.get("id"))
        for index, raw_pin in enumerate(_list(part.get("pins"))):
            pin = dict(raw_pin) if isinstance(raw_pin, Mapping) else {"number": index + 1, "label": raw_pin}
            number = _text(pin.get("number")) or str(index + 1)
            result[f"{part_id}-pin-{number}"] = (part_id, pin)
    return result


def _validation_counts(validation: Mapping[str, Any]) -> Dict[str, int]:
    counts = _dict(validation.get("counts"))
    return {
        "structural_blockers": int(counts.get("structural_blockers") or 0),
        "verification_items": int(counts.get("verification") or counts.get("verification_items") or 0),
        "advisories": int(counts.get("advisory") or counts.get("advisories") or 0),
        "informational": int(counts.get("information") or counts.get("informational") or 0),
    }


def _category_for_issue(issue: Mapping[str, Any]) -> str:
    code = _text(issue.get("code") or issue.get("rule_id"))
    message = _text(issue.get("message")).lower()
    if code in AUTO_ROUTE_CODES or code in {
        "SCHEMATIC.POWER_SYMBOL_FLOATING",
        "SCHEMATIC.POWER_SYMBOL_NET_MISSING",
        "SCHEMATIC.GROUND_SYMBOL_CLASS_MISMATCH",
        "SCHEMATIC.WIRELESS_CLASSIFIED_AS_GROUND",
    }:
        return "automatically_repairable"
    if code in LOOKUP_CODES or any(token in message for token in ("datasheet", "pinout", "rating", "exact documentation", "evidence")):
        return "repairable_after_lookup"
    if any(token in message for token in ("measure", "bench test", "physical", "actual current", "thermal", "range test")):
        return "requires_physical_test"
    if code in {
        "SCHEMATIC.REPEATED_COMPONENT_NOT_EXPANDED",
        "SCHEMATIC.POWER_INPUT_UNCONNECTED",
        "SCHEMATIC.RETURN_UNCONNECTED",
        "SCHEMATIC.SOURCE_RETURN_UNCONNECTED",
        "SCHEMATIC.COMBINED_POWER_RETURN_PIN",
    }:
        return "requires_user_decision"
    return "repairable_after_lookup" if issue.get("evidence") else "requires_user_decision"


def _base_operation(
    operation: str,
    issue: Mapping[str, Any],
    revision: int,
    architecture_revision: int,
    *,
    approval_required: bool = False,
    confidence: float = 1.0,
    expected_result: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    issue_id = _text(issue.get("issue_id") or issue.get("id"))
    rule = _text(issue.get("rule_id") or issue.get("code")) or "SCHEMATIC.AUDIT"
    return {
        "operation_id": _operation_id(operation, issue_id, revision),
        "operation": operation,
        "reason": _text(issue.get("message") or issue.get("reasoning_summary")),
        "rule_ids": [rule],
        "evidence_ids": [str(item) for item in _list(issue.get("evidence_ids")) if _text(item)],
        "expected_schematic_revision": revision,
        "architecture_source_revision": architecture_revision,
        "confidence": float(confidence),
        "approval_required": bool(approval_required),
        "expected_result": dict(expected_result or {}),
        "issue_id": issue_id,
        "issue_category": _text(issue.get("category")),
    }


def _find_trace_index(state: Mapping[str, Any], issue: Mapping[str, Any]) -> int:
    focus = _dict(issue.get("focus"))
    explicit = focus.get("traceIndex")
    if isinstance(explicit, int) and explicit >= 0:
        return explicit
    net_id = _text(focus.get("netId") or issue.get("subjectId") or issue.get("subject_id"))
    source_id = _text(focus.get("sourceArchitectureEdgeId"))
    for index, trace in enumerate(_list(state.get("traces"))):
        if not isinstance(trace, Mapping):
            continue
        if source_id and _text(trace.get("sourceArchitectureEdgeId")) == source_id:
            return index
        if net_id and _text(trace.get("netId")) == net_id:
            return index
    return -1


def _find_power_symbol_id(state: Mapping[str, Any], issue: Mapping[str, Any]) -> str:
    focus = _dict(issue.get("focus"))
    requested = _text(focus.get("partId") or issue.get("subjectId") or issue.get("subject_id"))
    for part in _list(state.get("schematicParts")):
        if not isinstance(part, Mapping) or not part.get("visualOnly"):
            continue
        if _text(part.get("id")) == requested:
            return requested
    return ""


def _normalized_pin_label(value: Any) -> str:
    return "".join(character for character in _text(value).upper() if character.isalnum() or character in "+-")


def _pin_semantic(value: Any) -> str:
    token = _normalized_pin_label(value)
    if token in {
        "-", "GND", "GROUND", "RETURN", "VSS", "BAT-", "BATT-", "VBAT-", "XT60-",
        "VIN-", "VOUT-", "IN-", "OUT-", "INPUT-", "OUTPUT-", "DC-", "PWR-", "POWER-",
        "SUPPLY-", "COM", "COMMON", "RET",
    } or re.fullmatch(r"(?:A?GND|D?GND|P?GND|GROUND|RETURN|VSS|VSSA|VSSD|COM|COMMON|RET)\d*", token):
        return "return"
    if token in {
        "+", "VCC", "VDD", "VBAT", "BAT+", "BATT+", "VBAT+", "VIN", "XT60+",
        "VIN+", "VOUT+", "IN+", "OUT+", "INPUT+", "OUTPUT+", "DC+", "PWR+", "POWER+",
        "SUPPLY+",
    } or re.fullmatch(r"(?:VCC|VDD|VBAT|VIN|VOUT|3V3|5V|9V|12V|24V)\d*", token):
        return "positive"
    return "signal"


def _part_pin_candidates(part: Mapping[str, Any], label: Any) -> List[str]:
    wanted = _normalized_pin_label(label)
    semantic = _pin_semantic(label)
    exact: List[str] = []
    fallback: List[str] = []
    part_id = _text(part.get("id"))
    for index, raw_pin in enumerate(_list(part.get("pins"))):
        pin = raw_pin if isinstance(raw_pin, Mapping) else {"number": index + 1, "label": raw_pin}
        number = _text(pin.get("number")) or str(index + 1)
        fields = [pin.get("label"), pin.get("name"), pin.get("function"), pin.get("source_pin_label"), number]
        normalized = {_normalized_pin_label(value) for value in fields if _text(value)}
        pin_id = f"{part_id}-pin-{number}"
        if wanted and wanted in normalized:
            exact.append(pin_id)
        elif semantic != "signal" and any(_pin_semantic(value) == semantic for value in fields):
            fallback.append(pin_id)
    return exact or fallback




def _preferred_part_pin_candidate(
    part: Mapping[str, Any],
    label: Any,
    requested_pin_ids: Sequence[str] | None = None,
) -> str:
    candidates = _part_pin_candidates(part, label)
    requested = {_text(value) for value in (requested_pin_ids or []) if _text(value)}
    requested_matches = [candidate for candidate in candidates if candidate in requested]
    if len(requested_matches) == 1:
        return requested_matches[0]
    if len(candidates) == 1:
        return candidates[0]
    semantic = _pin_semantic(label)
    if semantic in {"return", "positive"} and candidates:
        # Multiple supply/return pads on the same module are equivalent at the
        # canonical schematic level. Choose one stable rendered pad instead of
        # refusing the explicit architecture conductor altogether.
        return sorted(candidates)[0]
    return ""
def _connect_operation_from_source_graph(
    state: Mapping[str, Any],
    issue: Mapping[str, Any],
    revision: int,
    architecture_revision: int,
) -> Dict[str, Any] | None:
    """Do not allocate physical pins from architecture/source-graph text.

    The historical auditor selected a rendered pin by matching ``from_pin`` /
    ``to_pin`` labels from the architecture graph. Physical endpoint selection
    now belongs exclusively to Electrical Realization. A missing architecture
    relationship may remain an audit finding, but this repair layer cannot turn
    logical labels into a new physical assignment.
    """
    return None


def _proposed_operation(state: Mapping[str, Any], issue: Mapping[str, Any], revision: int, architecture_revision: int) -> Dict[str, Any] | None:
    code = _text(issue.get("code") or issue.get("rule_id"))
    category = _text(issue.get("category")) or _category_for_issue(issue)
    normalized = {**dict(issue), "category": category}

    if code in {
        "SCHEMATIC.SOURCE_CONNECTION_MISSING",
        "SCHEMATIC.SOURCE_RETURN_UNCONNECTED",
        "SCHEMATIC.POWER_INPUT_UNCONNECTED",
        "SCHEMATIC.RETURN_UNCONNECTED",
    }:
        operation = _connect_operation_from_source_graph(state, normalized, revision, architecture_revision)
        if operation:
            return operation

    if code in AUTO_ROUTE_CODES:
        trace_index = _find_trace_index(state, issue)
        if trace_index < 0:
            return None
        operation = _base_operation(
            "reroute_net", normalized, revision, architecture_revision,
            expected_result={"route_recalculated": True, "trace_index": trace_index},
        )
        operation["trace_index"] = trace_index
        trace = _list(state.get("traces"))[trace_index]
        if isinstance(trace, Mapping):
            operation["net_id"] = _text(trace.get("netId"))
            operation["source_architecture_edge_id"] = _text(trace.get("sourceArchitectureEdgeId"))
        return operation

    if code == "SCHEMATIC.WIRELESS_CLASSIFIED_AS_GROUND":
        trace_index = _find_trace_index(state, issue)
        if trace_index < 0:
            return None
        operation = _base_operation(
            "update_net_class", normalized, revision, architecture_revision,
            expected_result={"net_class": "RF", "nonconductive": True},
        )
        operation.update({"trace_index": trace_index, "net_class": "RF", "nonconductive": True})
        return operation

    if code in {"SCHEMATIC.POWER_SYMBOL_FLOATING", "SCHEMATIC.POWER_SYMBOL_NET_MISSING", "SCHEMATIC.GROUND_SYMBOL_CLASS_MISMATCH"}:
        symbol_id = _find_power_symbol_id(state, issue)
        if not symbol_id:
            return None
        operation = _base_operation(
            "remove_unused_power_symbol", normalized, revision, architecture_revision,
            expected_result={"unused_power_symbol_removed": symbol_id},
        )
        operation["symbol_id"] = symbol_id
        return operation

    if category == "requires_physical_test":
        operation = _base_operation(
            "mark_requires_build_test", normalized, revision, architecture_revision,
            expected_result={"build_test_recorded": True},
        )
        operation["test"] = {
            "id": _operation_id("schematic_test", _text(issue.get("issue_id") or issue.get("id"))),
            "title": _text(issue.get("message")) or "Complete schematic build verification",
            "subject_ids": _list(issue.get("subject_ids")) or [_text(issue.get("subjectId") or issue.get("subject_id"))],
            "status": "pending",
        }
        return operation

    return None


def _normalize_issue(state: Mapping[str, Any], raw: Mapping[str, Any], revision: int, architecture_revision: int) -> Dict[str, Any]:
    code = _text(raw.get("code") or raw.get("rule_id") or raw.get("id")) or "SCHEMATIC.AUDIT"
    subject = _text(raw.get("subjectId") or raw.get("subject_id")) or "schematic"
    issue_id = _text(raw.get("id")) or f"{code}:{subject}"
    category = _category_for_issue(raw)
    issue = {
        **dict(raw),
        "issue_id": issue_id,
        "rule_id": code,
        "severity": _text(raw.get("severity")) or "verification",
        "category": category,
        "subject_ids": _list(raw.get("subject_ids")) or [subject],
        "resolution_state": _text(raw.get("resolution_state")) or "open",
        "reasoning_summary": _text(raw.get("reasoning_summary") or raw.get("message")),
        "evidence_ids": [str(item) for item in _list(raw.get("evidence_ids")) if _text(item)],
        "design_revision": revision,
        "schematic_revision": revision,
        "architecture_source_revision": architecture_revision,
    }
    operation = _proposed_operation(state, issue, revision, architecture_revision)
    if operation and operation.get("operation") == "connect_schematic_pins":
        issue["category"] = "automatically_repairable"
        operation["issue_category"] = "automatically_repairable"
    issue["proposed_operations"] = [operation] if operation else []
    issue["proposed_operation_ids"] = [operation["operation_id"]] if operation else []
    issue["approval_required"] = bool(operation and operation.get("approval_required"))
    return issue


def _validate_operation(operation: Mapping[str, Any]) -> List[str]:
    errors: List[str] = []
    missing = sorted(field for field in REQUIRED_OPERATION_FIELDS if field not in operation)
    if missing:
        errors.append(f"Missing required operation fields: {', '.join(missing)}")
    if _text(operation.get("operation")) not in OPERATION_TYPES:
        errors.append("Unsupported schematic operation type")
    if not _text(operation.get("operation_id")):
        errors.append("operation_id is required")
    if not isinstance(operation.get("rule_ids"), list):
        errors.append("rule_ids must be a list")
    if not isinstance(operation.get("evidence_ids"), list):
        errors.append("evidence_ids must be a list")
    if not isinstance(operation.get("expected_result"), Mapping):
        errors.append("expected_result must be an object")
    try:
        confidence = float(operation.get("confidence"))
        if confidence < 0 or confidence > 1:
            errors.append("confidence must be between 0 and 1")
    except (TypeError, ValueError):
        errors.append("confidence must be numeric")
    return errors


def _apply_operation_mutation(state: Dict[str, Any], operation: Mapping[str, Any]) -> None:
    kind = _text(operation.get("operation"))
    traces = [dict(trace) if isinstance(trace, Mapping) else trace for trace in _list(state.get("traces"))]
    parts = [dict(part) if isinstance(part, Mapping) else part for part in _list(state.get("schematicParts"))]

    if kind in {"reroute_net", "trim_route_segment", "snap_route_endpoint"}:
        index = int(operation.get("trace_index", -1))
        if index < 0 or index >= len(traces) or not isinstance(traces[index], dict):
            raise ValueError("The target trace does not exist")
        trace = traces[index]
        points = _trace_points(trace)
        pin_points = [point for point in points if _text(point.get("pinId"))]
        if len(pin_points) < 2:
            raise ValueError("The route does not have two valid pin endpoints")
        trace["points"] = [pin_points[0], pin_points[-1]]
        trace["manual"] = False
        trace["routeRevision"] = int(trace.get("routeRevision") or 0) + 1
        trace.pop("cachedRoute", None)
        trace.pop("renderedPoints", None)
        state["renderedRouteIssues"] = [
            item for item in _list(state.get("renderedRouteIssues"))
            if not (
                isinstance(item, Mapping)
                and (
                    _text(item.get("subjectId")) == _text(trace.get("netId"))
                    or _text(_dict(item.get("focus")).get("sourceArchitectureEdgeId")) == _text(trace.get("sourceArchitectureEdgeId"))
                )
            )
        ]

    elif kind == "remove_orphan_segment":
        index = int(operation.get("trace_index", -1))
        if index < 0 or index >= len(traces):
            raise ValueError("The target trace does not exist")
        traces.pop(index)

    elif kind == "update_net_class":
        index = int(operation.get("trace_index", -1))
        net_id = _text(operation.get("net_id"))
        matched = False
        for trace_index, trace in enumerate(traces):
            if not isinstance(trace, dict):
                continue
            if (index >= 0 and trace_index == index) or (net_id and _text(trace.get("netId")) == net_id):
                trace["netClass"] = _text(operation.get("net_class")) or trace.get("netClass")
                if operation.get("nonconductive"):
                    trace["nonConductiveRelationship"] = True
                    trace["wirelessLink"] = True
                matched = True
        if not matched:
            raise ValueError("No matching net or trace exists")

    elif kind == "update_net_label":
        net_id = _text(operation.get("net_id"))
        label = _text(operation.get("label"))
        if not net_id or not label:
            raise ValueError("net_id and label are required")
        matched = False
        for trace in traces:
            if isinstance(trace, dict) and _text(trace.get("netId")) == net_id:
                trace["label"] = label
                matched = True
        if not matched:
            raise ValueError("No matching net exists")

    elif kind == "remove_unused_power_symbol":
        symbol_id = _text(operation.get("symbol_id"))
        if not symbol_id:
            raise ValueError("symbol_id is required")
        symbol = next(
            (part for part in parts if isinstance(part, Mapping) and _text(part.get("id")) == symbol_id),
            None,
        )
        if symbol is None:
            raise ValueError("The power symbol does not exist")
        removed_source_edge_ids = {
            _text(trace.get("sourceArchitectureEdgeId"))
            for trace in traces
            if isinstance(trace, Mapping)
            and any(_text(point.get("pinId")).startswith(f"{symbol_id}-pin-") for point in _trace_points(trace))
            and _text(trace.get("sourceArchitectureEdgeId"))
        }
        parts = [part for part in parts if not (isinstance(part, Mapping) and _text(part.get("id")) == symbol_id)]
        traces = [
            trace for trace in traces
            if not (
                isinstance(trace, Mapping)
                and any(_text(point.get("pinId")).startswith(f"{symbol_id}-pin-") for point in _trace_points(trace))
            )
        ]
        # A long rail is hidden only because each endpoint was replaced by a
        # valid local symbol stub. If one of those symbols is removed, reveal
        # the source trace again so electrical connectivity never disappears
        # from the rendered schematic.
        for trace in traces:
            if not isinstance(trace, dict) or not trace.get("renderAsNetLabel"):
                continue
            source_edge_id = _text(trace.get("sourceArchitectureEdgeId"))
            if source_edge_id and source_edge_id in removed_source_edge_ids:
                trace["renderAsNetLabel"] = False
                trace["visualLabelEndpointCount"] = 0

    elif kind == "bind_power_symbol_to_net":
        symbol_id = _text(operation.get("symbol_id"))
        net_id = _text(operation.get("net_id"))
        net_class = _text(operation.get("net_class"))
        target = next((part for part in parts if isinstance(part, dict) and _text(part.get("id")) == symbol_id), None)
        if target is None or not target.get("visualOnly"):
            raise ValueError("The target power symbol does not exist")
        if not net_id:
            raise ValueError("net_id is required")
        target["netId"] = net_id
        target["netClass"] = net_class or target.get("netClass")

    elif kind == "connect_schematic_pins":
        from_pin = _text(operation.get("from_pin_id"))
        to_pin = _text(operation.get("to_pin_id"))
        pins = _pin_index(state)
        if from_pin not in pins or to_pin not in pins:
            raise ValueError("Both referenced pins must exist")
        if from_pin == to_pin:
            raise ValueError("A pin cannot be connected to itself")
        if any(
            isinstance(trace, Mapping)
            and {from_pin, to_pin}.issubset({_text(point.get("pinId")) for point in _trace_points(trace)})
            for trace in traces
        ):
            raise ValueError("The requested pin connection already exists")
        traces.append({
            "id": _operation_id("schematic_trace", from_pin, to_pin, operation.get("operation_id")),
            "points": [{"pinId": from_pin}, {"pinId": to_pin}],
            "netId": _text(operation.get("net_id")) or _operation_id("net", from_pin, to_pin),
            "netClass": _text(operation.get("net_class")) or "SIGNAL",
            "label": _text(operation.get("label")) or _text(operation.get("net_id")) or "Connection",
            "autoGenerated": True,
            "auditorOperationId": _text(operation.get("operation_id")),
            "sourceArchitectureEdgeId": _text(operation.get("source_architecture_edge_id")),
            "sourceConductorIndex": int(operation.get("source_conductor_index") or 0),
            "fromArchitectureNodeId": _text(operation.get("from_architecture_node_id")),
            "toArchitectureNodeId": _text(operation.get("to_architecture_node_id")),
        })

    elif kind == "disconnect_schematic_net":
        net_id = _text(operation.get("net_id"))
        if not net_id:
            raise ValueError("net_id is required")
        before = len(traces)
        traces = [trace for trace in traces if not (isinstance(trace, Mapping) and _text(trace.get("netId")) == net_id)]
        if len(traces) == before:
            raise ValueError("The requested net does not exist")

    elif kind == "mark_requires_build_test":
        tests = [dict(item) for item in _list(state.get("schematicBuildTests")) if isinstance(item, Mapping)]
        test = _dict(operation.get("test"))
        if not _text(test.get("id")):
            raise ValueError("A stable test ID is required")
        tests = [item for item in tests if _text(item.get("id")) != _text(test.get("id"))]
        tests.append(test)
        state["schematicBuildTests"] = tests

    elif kind == "attach_evidence":
        record = _dict(operation.get("evidence"))
        evidence_id = _text(record.get("id"))
        if not evidence_id:
            raise ValueError("An evidence record ID is required")
        records = [dict(item) for item in _list(state.get("schematicEvidenceRecords")) if isinstance(item, Mapping)]
        records = [item for item in records if _text(item.get("id")) != evidence_id]
        records.append(record)
        state["schematicEvidenceRecords"] = records

    elif kind == "dismiss_issue":
        explanation = _text(operation.get("explanation") or operation.get("reason"))
        if not explanation:
            raise ValueError("A dismissal explanation is required")
        dismissals = [dict(item) for item in _list(state.get("schematicDismissals")) if isinstance(item, Mapping)]
        dismissals.append({
            "issue_id": _text(operation.get("issue_id")),
            "rule_ids": _list(operation.get("rule_ids")),
            "explanation": explanation,
            "schematic_revision": _revision(operation.get("expected_schematic_revision")),
            "created_at": _utc_now(),
        })
        state["schematicDismissals"] = dismissals

    elif kind == "synchronize_from_architecture":
        state["schematicSyncStatus"] = "update_requested"

    elif kind in {"add_junction", "remove_junction", "add_power_symbol"}:
        raise ValueError(f"{kind} requires rendered geometry and is not safe to execute server-side without exact anchors")

    else:
        raise ValueError("Unsupported schematic operation")

    state["traces"] = traces
    state["schematicParts"] = parts


def _diff(before: Mapping[str, Any], after: Mapping[str, Any]) -> Dict[str, Any]:
    before_parts = {_text(item.get("id")) for item in _list(before.get("schematicParts")) if isinstance(item, Mapping)}
    after_parts = {_text(item.get("id")) for item in _list(after.get("schematicParts")) if isinstance(item, Mapping)}
    before_traces = {_trace_id(item, index) for index, item in enumerate(_list(before.get("traces"))) if isinstance(item, Mapping)}
    after_traces = {_trace_id(item, index) for index, item in enumerate(_list(after.get("traces"))) if isinstance(item, Mapping)}
    return {
        "before_hash": _stable_hash(before),
        "after_hash": _stable_hash(after),
        "parts_added": sorted(after_parts - before_parts),
        "parts_removed": sorted(before_parts - after_parts),
        "traces_added": sorted(after_traces - before_traces),
        "traces_removed": sorted(before_traces - after_traces),
        "schematic_changed": _stable_hash(before) != _stable_hash(after),
    }


def _new_safety_blockers(before: Mapping[str, Any], after: Mapping[str, Any]) -> List[str]:
    safety_tokens = ("POWER", "RETURN", "VOLTAGE", "CURRENT", "POLARITY", "SOURCE_RETURN")
    before_codes = {
        _text(issue.get("code"))
        for issue in _list(before.get("issues"))
        if isinstance(issue, Mapping) and _text(issue.get("severity")) == "structural_blockers"
    }
    return [
        _text(issue.get("code"))
        for issue in _list(after.get("issues"))
        if isinstance(issue, Mapping)
        and _text(issue.get("severity")) == "structural_blockers"
        and _text(issue.get("code")) not in before_codes
        and any(token in _text(issue.get("code")).upper() for token in safety_tokens)
    ]


def _operation_target_persists(
    operation: Mapping[str, Any],
    before_validation: Mapping[str, Any],
    after_validation: Mapping[str, Any],
) -> bool:
    """Reject apparent repairs that leave the selected authoritative issue unchanged."""

    issue_id = _text(operation.get("issue_id"))
    rule_ids = {_text(value) for value in _list(operation.get("rule_ids")) if _text(value)}

    def matches(issue: Mapping[str, Any]) -> bool:
        candidate_id = _text(issue.get("issue_id") or issue.get("id"))
        candidate_rule = _text(issue.get("rule_id") or issue.get("code"))
        if issue_id:
            return candidate_id == issue_id
        return bool(rule_ids and candidate_rule in rule_ids)

    before_targets = [
        issue for issue in _list(before_validation.get("issues"))
        if isinstance(issue, Mapping) and matches(issue)
    ]
    if not before_targets:
        return False
    return any(
        isinstance(issue, Mapping) and matches(issue)
        for issue in _list(after_validation.get("issues"))
    )


def _execute_operation(
    state: Mapping[str, Any],
    operation: Mapping[str, Any],
    revision: int,
    architecture_revision: int,
    source_graph: Mapping[str, Any] | None,
    *,
    user_approved: bool = False,
) -> Dict[str, Any]:
    errors = _validate_operation(operation)
    if errors:
        return {"committed": False, "status": "rejected", "reason": "; ".join(errors), "operation": dict(operation)}
    if _revision(operation.get("expected_schematic_revision")) != revision:
        return {"committed": False, "status": "rejected", "reason": "Schematic revision mismatch", "operation": dict(operation)}
    if _revision(operation.get("architecture_source_revision"), 0) != architecture_revision:
        return {"committed": False, "status": "rejected", "reason": "Architecture source revision mismatch", "operation": dict(operation)}
    if operation.get("approval_required") and not user_approved:
        return {"committed": False, "status": "awaiting_approval", "reason": "User approval is required", "operation": dict(operation)}
    if _text(operation.get("issue_category")) == "repairable_after_lookup" and not _list(operation.get("evidence_ids")):
        return {"committed": False, "status": "rejected", "reason": "Evidence-required operation has no evidence IDs", "operation": dict(operation)}

    try:
        shared_program = patch_program_from_auditor_operation(state, operation, revision, architecture_revision)
        if shared_program is not None:
            shared = apply_shared_schematic_patch(
                state,
                shared_program,
                revision,
                architecture_revision,
                source_graph,
                user_approved=user_approved or not bool(operation.get("approval_required")),
                user_request=_text(operation.get("reason")),
            )
            return {
                "committed": bool(shared.get("ok")),
                "status": "committed" if shared.get("ok") else _text(shared.get("status")) or "rejected",
                "reason": _text(shared.get("explanation") or shared.get("error") or shared.get("reason")),
                "operation": dict(operation),
                "schematic_revision_before": shared.get("schematic_revision_before", revision),
                "schematic_revision_after": shared.get("schematic_revision_after", revision),
                "validation_before": shared.get("validation_before"),
                "validation_after": shared.get("validation_after") or shared.get("validation_before"),
                "diff": shared.get("diff") or {},
                "schematic_state": shared.get("schematic_state"),
                "history_record": shared.get("history_record"),
            }
    except Exception as error:
        # Auditor operations are user-triggered transactions. A malformed or
        # stale operation must be rejected without taking down the workspace or
        # leaking a backend 500 into the editor.
        log_backend_exception("Schematic auditor shared patch", error)
        return {
            "committed": False,
            "status": "rejected",
            "error_code": "schematic_patch_rejected",
            "reason": f"The operation could not be applied safely: {error}",
            "operation": dict(operation),
            "schematic_revision_before": revision,
            "schematic_revision_after": revision,
        }

    before_state = deepcopy(dict(state))
    candidate = deepcopy(dict(state))
    before_validation = validate_schematic_state(before_state, source_graph)
    try:
        _apply_operation_mutation(candidate, operation)
    except Exception as error:  # deterministic validation error, not a server failure
        return {
            "committed": False,
            "status": "rejected",
            "reason": str(error),
            "operation": dict(operation),
            "validation_before": before_validation,
        }
    candidate["schematicRevision"] = revision + 1
    candidate["architectureSourceRevision"] = architecture_revision
    after_validation = validate_schematic_state(candidate, source_graph)
    before_counts = _validation_counts(before_validation)
    after_counts = _validation_counts(after_validation)
    safety = _new_safety_blockers(before_validation, after_validation)
    target_persists = _operation_target_persists(operation, before_validation, after_validation)
    worsened = (
        after_counts["structural_blockers"] > before_counts["structural_blockers"]
        or bool(safety)
        or target_persists
    )
    if target_persists:
        result_reason = "Operation did not resolve the selected schematic blocker."
    elif worsened:
        result_reason = "Operation introduced additional or safety-critical blockers."
    else:
        result_reason = "Operation preserved or improved schematic validation."
    result = {
        "committed": not worsened,
        "status": "committed" if not worsened else "rolled_back",
        "reason": result_reason,
        "operation": dict(operation),
        "schematic_revision_before": revision,
        "schematic_revision_after": revision + 1 if not worsened else revision,
        "validation_before": before_validation,
        "validation_after": after_validation if not worsened else before_validation,
        "validation_delta": {
            "structural_blockers": after_counts["structural_blockers"] - before_counts["structural_blockers"],
            "verification_items": after_counts["verification_items"] - before_counts["verification_items"],
        },
        "new_safety_blockers": safety,
        "target_issue_persisted": target_persists,
        "diff": _diff(before_state, candidate),
    }
    if not worsened:
        result["schematic_state"] = candidate
    return result


def _evidence_from_payload(payload: Mapping[str, Any]) -> List[Dict[str, Any]]:
    uploaded_evidence = attachment_evidence_records(payload.get("attachments"))
    explicit_evidence = [dict(item) for item in _list(payload.get("existing_evidence")) if isinstance(item, Mapping)]
    evidence_by_id = {
        _text(item.get("evidence_id") or item.get("id") or _stable_hash(item)): item
        for item in [*explicit_evidence, *uploaded_evidence]
    }
    return list(evidence_by_id.values())


def _audit(
    state: Mapping[str, Any],
    revision: int,
    architecture_revision: int,
    source_graph: Mapping[str, Any] | None,
    *,
    existing_evidence: Sequence[Mapping[str, Any]] | None = None,
    last_user_edit: str = "",
) -> Dict[str, Any]:
    validation = validate_schematic_state(state, source_graph)
    available_evidence = [dict(item) for item in (existing_evidence or []) if isinstance(item, Mapping)]
    available_evidence_ids = [
        _text(item.get("evidence_id") or item.get("id"))
        for item in available_evidence
        if _text(item.get("evidence_id") or item.get("id"))
    ]
    issues = [
        _normalize_issue(state, item, revision, architecture_revision)
        for item in _list(validation.get("issues"))
        if isinstance(item, Mapping)
    ]
    for issue in issues:
        if issue.get("category") == "repairable_after_lookup":
            # Uploaded documents are visible to the auditor, but are not treated as
            # proof for this exact issue until a scoped evidence extraction binds them.
            issue["available_evidence_ids"] = available_evidence_ids
            issue["evidence_state"] = "documents_available_for_scoped_lookup" if available_evidence_ids else "missing"
    operations: List[Dict[str, Any]] = []
    seen_operation_targets: set[Tuple[str, str, str, str, str]] = set()
    for issue in issues:
        unique_issue_operations: List[Dict[str, Any]] = []
        for raw_operation in _list(issue.get("proposed_operations")):
            if not isinstance(raw_operation, Mapping):
                continue
            operation = dict(raw_operation)
            signature = (
                _text(operation.get("operation")),
                _text(operation.get("source_architecture_edge_id")),
                _text(operation.get("from_pin_id")),
                _text(operation.get("to_pin_id")),
                _text(operation.get("net_id")),
            )
            if signature in seen_operation_targets:
                continue
            seen_operation_targets.add(signature)
            unique_issue_operations.append(operation)
            operations.append(operation)
        issue["proposed_operations"] = unique_issue_operations
        issue["proposed_operation_ids"] = [
            _text(operation.get("operation_id"))
            for operation in unique_issue_operations
            if _text(operation.get("operation_id"))
        ]
        issue["approval_required"] = any(bool(operation.get("approval_required")) for operation in unique_issue_operations)
    selected = [
        _text(operation.get("operation_id"))
        for operation in operations
        if _text(operation.get("issue_category")) == "automatically_repairable" and not operation.get("approval_required")
    ]
    return {
        "validation": validation,
        "validation_counts": _validation_counts(validation),
        "issues": issues,
        "operations": operations,
        "selected_safe_operation_ids": selected,
        "lookup_requests": [
            {
                "issue_id": issue["issue_id"],
                "subject_ids": issue.get("subject_ids", []),
                "needed": issue.get("message"),
                "available_evidence_ids": available_evidence_ids,
            }
            for issue in issues if issue.get("category") == "repairable_after_lookup"
        ],
        "available_evidence": available_evidence,
        "last_user_edit": _text(last_user_edit),
        "schematic_fingerprint": _stable_hash({
            "revision": revision,
            "parts": state.get("schematicParts"),
            "traces": state.get("traces"),
            "strap_traces": state.get("strapTraces"),
            "rendered_route_issues": state.get("renderedRouteIssues"),
        }),
        "user_decisions": [issue for issue in issues if issue.get("category") == "requires_user_decision"],
        "physical_test_requirements": [issue for issue in issues if issue.get("category") == "requires_physical_test"],
    }


def _store_run(run: Dict[str, Any]) -> None:
    with _RUNS_LOCK:
        _RUNS[demo_scoped_key(_text(run.get("schematic_auditor_run_id")))] = deepcopy(run)


@schematic_auditor_bp.post("/schematic/auditor/run")
def schematic_auditor_run_endpoint():
    try:
        payload = request.get_json(silent=True) or {}
        state = _dict(payload.get("schematic_state"))
        revision = _revision(payload.get("schematic_revision") or state.get("schematicRevision"), 1)
        architecture_revision = _revision(payload.get("architecture_source_revision") or state.get("architectureSourceRevision"), 0)
        source_graph = _dict(payload.get("source_graph") or state.get("sourceGraph"))
        evidence = _evidence_from_payload(payload)
        result = _audit(
            state,
            revision,
            architecture_revision,
            source_graph,
            existing_evidence=evidence,
            last_user_edit=_text(payload.get("last_user_edit")),
        )
        run_id = f"schematic_audit_{uuid.uuid4().hex[:12]}"
        now = _utc_now()
        run = {
            "schematic_auditor_run_id": run_id,
            "auditor_run_id": run_id,
            "status": "audit_complete",
            "started_at": now,
            "completed_at": now,
            "schematic_revision_before": revision,
            "schematic_revision_after": revision,
            "design_revision_before": revision,
            "design_revision_after": revision,
            "architecture_source_revision": architecture_revision,
            "issue_counts_before": result["validation_counts"],
            "issue_counts_after": result["validation_counts"],
            "operations": [],
        }
        _store_run(run)
        return jsonify({"ok": True, "schematic_state": state, **result, **run})
    except Exception as error:
        log_backend_exception("Schematic auditor run", error)
        return jsonify({"ok": False, **frontend_safe_error("The schematic audit could not be completed.", "schematic_audit_failed")}), 500


@schematic_auditor_bp.post("/schematic/auditor/apply-operation")
def schematic_auditor_apply_operation_endpoint():
    try:
        payload = request.get_json(silent=True) or {}
        state = _dict(payload.get("schematic_state"))
        revision = _revision(payload.get("schematic_revision") or state.get("schematicRevision"), 1)
        architecture_revision = _revision(payload.get("architecture_source_revision") or state.get("architectureSourceRevision"), 0)
        source_graph = _dict(payload.get("source_graph") or state.get("sourceGraph"))
        operation = _dict(payload.get("operation"))
        result = _execute_operation(
            state, operation, revision, architecture_revision, source_graph,
            user_approved=bool(payload.get("user_approved")),
        )
        status = 200 if result.get("committed") else 409
        return jsonify({"ok": bool(result.get("committed")), **result}), status
    except Exception as error:
        log_backend_exception("Schematic auditor operation", error)
        return jsonify({"ok": False, **frontend_safe_error("The schematic operation could not be applied.", "schematic_operation_failed")}), 500


@schematic_auditor_bp.post("/schematic/auditor/resolve-safe")
def schematic_auditor_resolve_safe_endpoint():
    try:
        payload = request.get_json(silent=True) or {}
        state = _dict(payload.get("schematic_state"))
        revision = _revision(payload.get("schematic_revision") or state.get("schematicRevision"), 1)
        architecture_revision = _revision(payload.get("architecture_source_revision") or state.get("architectureSourceRevision"), 0)
        source_graph = _dict(payload.get("source_graph") or state.get("sourceGraph"))
        evidence = _evidence_from_payload(payload)
        last_user_edit = _text(payload.get("last_user_edit"))
        audit = _audit(
            state, revision, architecture_revision, source_graph,
            existing_evidence=evidence, last_user_edit=last_user_edit,
        )
        selected = set(_text(item) for item in _list(payload.get("selected_operation_ids")) if _text(item))
        operations = [
            operation for operation in audit["operations"]
            if operation.get("issue_category") == "automatically_repairable"
            and not operation.get("approval_required")
            and (not selected or _text(operation.get("operation_id")) in selected)
        ]
        run_id = _text(payload.get("schematic_auditor_run_id")) or f"schematic_audit_{uuid.uuid4().hex[:12]}"
        started = _utc_now()
        current = deepcopy(state)
        current_revision = revision
        results: List[Dict[str, Any]] = []
        for operation in operations:
            operation = {**operation, "expected_schematic_revision": current_revision}
            result = _execute_operation(current, operation, current_revision, architecture_revision, source_graph)
            results.append(result)
            if result.get("committed"):
                current = _dict(result.get("schematic_state"))
                current_revision = _revision(result.get("schematic_revision_after"), current_revision + 1)
        final_audit = _audit(
            current, current_revision, architecture_revision, source_graph,
            existing_evidence=evidence, last_user_edit=last_user_edit,
        )
        before_counts = audit["validation_counts"]
        after_counts = final_audit["validation_counts"]
        run = {
            "schematic_auditor_run_id": run_id,
            "auditor_run_id": run_id,
            "status": "completed" if not after_counts["structural_blockers"] else "completed_with_remaining_items",
            "started_at": started,
            "completed_at": _utc_now(),
            "schematic_revision_before": revision,
            "schematic_revision_after": current_revision,
            "design_revision_before": revision,
            "design_revision_after": current_revision,
            "architecture_source_revision": architecture_revision,
            "issue_counts_before": before_counts,
            "issue_counts_after": after_counts,
            "automatically_resolved": sum(1 for result in results if result.get("committed")),
            "evidence_resolved": 0,
            "requires_user_decision": sum(1 for issue in final_audit["issues"] if issue.get("category") == "requires_user_decision"),
            "requires_physical_test": sum(1 for issue in final_audit["issues"] if issue.get("category") == "requires_physical_test"),
            "rejected_operations": sum(1 for result in results if not result.get("committed")),
            "operations": results,
        }
        _store_run(run)
        return jsonify({
            "ok": True,
            "schematic_state": current,
            "updated_revision": current_revision,
            "operation_results": results,
            "remaining_issues": final_audit["issues"],
            "validation": final_audit["validation"],
            "validation_counts": after_counts,
            "operations_available": final_audit["operations"],
            **run,
        })
    except Exception as error:
        log_backend_exception("Schematic auditor safe resolution", error)
        return jsonify({"ok": False, **frontend_safe_error("Safe schematic issues could not be resolved.", "schematic_resolution_failed")}), 500


@schematic_auditor_bp.get("/schematic/auditor/runs/<safeid:run_id>")
def schematic_auditor_read_run_endpoint(run_id: str):
    with _RUNS_LOCK:
        run = deepcopy(_RUNS.get(demo_scoped_key(run_id)))
    if not run:
        return jsonify({"ok": False, "message": "Schematic auditor run not found."}), 404
    return jsonify({"ok": True, **run})
