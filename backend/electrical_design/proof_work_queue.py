"""Proof-specific work scheduling for Electrical Realization.

The queue is deliberately independent of any concrete evidence provider. It
translates durable selected-part state into the smallest missing proof
operations that can make forward progress. Discovery never becomes authority;
normal EvidenceRecord promotion and electrical release gates remain final.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from typing import Any, Mapping, Sequence

from .implementation_proof import build_implementation_proof, implementation_identity
from .models import PartProofState
from .part_state import derive_part_proof_state, state_at_least
from .selection_contract import concrete_exact_identity_record, physical_role_mismatch_reason
from hardware_knowledge.adapters import part_identity_from_legacy
from hardware_knowledge.models import SourceAttemptStatus, SourceAuthority
from hardware_knowledge.sources import canonical_attempt_status, source_from_legacy

SELECT_EXACT_PRODUCT = "SELECT_EXACT_PRODUCT"
SELECT_COMPATIBLE_REPLACEMENT = "SELECT_COMPATIBLE_REPLACEMENT"
VERIFY_MANUFACTURER = "VERIFY_MANUFACTURER"
FIND_OFFICIAL_DOCUMENT = "FIND_OFFICIAL_DOCUMENT"
FETCH_DOCUMENT = "FETCH_DOCUMENT"
BIND_DOCUMENT_IDENTITY = "BIND_DOCUMENT_IDENTITY"
EXTRACT_RATINGS = "EXTRACT_RATINGS"
EXTRACT_INTERFACE = "EXTRACT_INTERFACE"
EXTRACT_TERMINALS = "EXTRACT_TERMINALS"
VERIFY_PACKAGE = "VERIFY_PACKAGE"
VERIFY_SUPPORT_REQUIREMENTS = "VERIFY_SUPPORT_REQUIREMENTS"

PROOF_TASK_ORDER = (
    SELECT_EXACT_PRODUCT, SELECT_COMPATIBLE_REPLACEMENT, VERIFY_MANUFACTURER, FIND_OFFICIAL_DOCUMENT,
    FETCH_DOCUMENT, BIND_DOCUMENT_IDENTITY, VERIFY_PACKAGE, EXTRACT_RATINGS,
    EXTRACT_INTERFACE, EXTRACT_TERMINALS, VERIFY_SUPPORT_REQUIREMENTS,
)
_DETERMINISTIC_EXTRACTION_TASKS = {
    VERIFY_PACKAGE, EXTRACT_RATINGS, EXTRACT_INTERFACE, EXTRACT_TERMINALS,
    VERIFY_SUPPORT_REQUIREMENTS,
}
_DISCOVERY_TASKS = {SELECT_EXACT_PRODUCT, SELECT_COMPATIBLE_REPLACEMENT, VERIFY_MANUFACTURER, FIND_OFFICIAL_DOCUMENT}
_AUTHORITATIVE_SOURCE_AUTHORITIES = {
    SourceAuthority.MANUFACTURER,
    SourceAuthority.STANDARDS_BODY,
    SourceAuthority.AUTHORIZED_DISTRIBUTOR,
    SourceAuthority.APPROVED_REFERENCE,
    SourceAuthority.USER_PROVIDED,
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).lower()).strip("_")


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _unique(values: Sequence[Any]) -> list[str]:
    output: list[str] = []
    for value in values:
        item = _text(value)
        if item and item not in output:
            output.append(item)
    return output


def _json_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:24]


def _official_urls(record: Mapping[str, Any]) -> list[str]:
    documentation = _mapping(record.get("documentation"))
    values = [
        record.get("datasheet_url"), record.get("manufacturer_product_url"),
        record.get("official_product_url"), documentation.get("datasheet_url"),
        documentation.get("manufacturer_product_url"),
    ]
    for evidence in [*_list(record.get("evidence_records")), *_list(_mapping(record.get("evidence")).get("evidence_records"))]:
        if isinstance(evidence, Mapping):
            values.append(evidence.get("source_url"))
    # Discovery-only OfficialSourceCandidate records are intentionally included
    # for work routing. They prove only that a manufacturer-domain URL was
    # previously discovered; FETCH/BIND/EXTRACT gates still require hashes and
    # EvidenceRecords before any electrical proof can advance.
    for source in _list(record.get("official_source_candidates")):
        if isinstance(source, Mapping) and source.get("domain_trusted") is True:
            values.append(source.get("source_url"))
    return _unique(values)


def _typed_authoritative_sources(record: Mapping[str, Any]) -> list[Any]:
    """Return source-local authoritative candidates without fetching anything.

    Source eligibility is deliberately derived from the typed source state rather
    than the legacy top-level ``datasheet_url``/``active_url`` projection.  A
    failed source therefore cannot suppress a sibling source that has never been
    attempted.
    """
    identity = part_identity_from_legacy(record)
    manufacturer = _text(
        record.get("manufacturer")
        or _mapping(record.get("documentation")).get("manufacturer")
    )
    output: list[Any] = []
    seen: set[str] = set()
    for raw in _list(record.get("official_source_candidates")):
        if not isinstance(raw, Mapping):
            continue
        source = source_from_legacy(
            raw,
            identity=identity,
            default_manufacturer=manufacturer,
        )
        if source is None or source.authority not in _AUTHORITATIVE_SOURCE_AUTHORITIES:
            continue
        if source.url in seen:
            continue
        seen.add(source.url)
        output.append(source)
    return output


def has_untried_authoritative_source(record: Mapping[str, Any]) -> bool:
    """True when any independent authoritative source lane is still untouched."""
    return any(
        canonical_attempt_status(source.status) is SourceAttemptStatus.UNTRIED
        for source in _typed_authoritative_sources(record)
    )


def external_evidence_wait_eligible(record: Mapping[str, Any], *, exhausted: bool = False) -> bool:
    """Return whether ``WAITING_FOR_EXTERNAL_EVIDENCE`` is causally valid.

    This state is intentionally narrow: a concrete selected identity must remain
    valid, proof must still be UNKNOWN, and no authoritative source candidate may
    be UNTRIED. ``exhausted`` is supplied by bounded retry orchestration after the
    scoped proof node has actually consumed its retry budget.
    """
    if not concrete_exact_identity_record(record):
        return False
    proof = _mapping(record.get("implementation_proof")) or build_implementation_proof(record)
    if _token(proof.get("status")) != "unknown":
        return False
    if has_untried_authoritative_source(record):
        return False
    if exhausted:
        return True
    failure = _token(record.get("proof_task_failed"))
    escalation = _token(record.get("proof_terminal_escalation") or record.get("resolution_wait_state"))
    return bool(
        failure in {"known_official_sources_exhausted", "provider_exhausted"}
        or escalation == "waiting_for_external_evidence"
    )


def source_set_fingerprint(record: Mapping[str, Any]) -> str:
    evidence = _mapping(record.get("evidence"))
    records = []
    for item in [*_list(record.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(item, Mapping):
            continue
        records.append({
            "url": _text(item.get("source_url")),
            "hash": _text(item.get("content_hash") or item.get("document_hash")),
            "authority": _text(item.get("authority")),
            "binding": _text(item.get("identity_binding")),
        })
    return _json_hash({
        "urls": sorted(_official_urls(record)),
        "document_hash": _text(evidence.get("document_hash") or record.get("evidence_revision")),
        "records": sorted(records, key=lambda item: (item["url"], item["hash"], item["authority"], item["binding"])),
        "source_candidates": sorted(
            _text(item.get("source_url"))
            for item in _list(record.get("official_source_candidates"))
            if isinstance(item, Mapping) and item.get("domain_trusted") is True and _text(item.get("source_url"))
        ),
    })


def proof_input_fingerprint(record: Mapping[str, Any], task_type: str) -> str:
    proof = _mapping(record.get("implementation_proof")) or build_implementation_proof(record)
    return _json_hash({
        "task": task_type,
        "identity": _text(implementation_identity(record)),
        "manufacturer": _text(record.get("manufacturer") or _mapping(record.get("documentation")).get("manufacturer")),
        "proof_state": derive_part_proof_state(record),
        "missing": sorted(_token(item) for item in _list(proof.get("missing")) if _token(item)),
        "unverified_constraints": sorted(_token(item) for item in _list(record.get("unverified_constraints")) if _token(item)),
        "package": _text(record.get("package")),
    })


def _rating_missing(record: Mapping[str, Any], proof: Mapping[str, Any]) -> bool:
    typed_missing = {_token(item) for item in _list(proof.get("missing_fact_predicates"))}
    rating_predicates = {
        "supply_voltage_min_v", "supply_voltage_max_v", "rated_series_cells",
        "continuous_current_a", "peak_current_a", "motor_kv", "capacity_mah",
        "discharge_c", "battery_chemistry", "energy_wh", "mass_g",
    }
    if typed_missing & rating_predicates:
        return True
    missing = {_token(item) for item in _list(proof.get("missing"))}
    unverified = {_token(item) for item in _list(record.get("unverified_constraints"))}
    proof_rating_missing = bool(
        "verified_ratings" in missing
        or any("rating" in item for item in missing)
    )
    if proof_rating_missing:
        return True
    # Preserve causal proof order. If some *other* implementation proof field is
    # still missing (for example an external-device interface), close that first
    # and revisit constraint-only rating gaps on the next checkpoint. This keeps
    # existing external-device behavior stable while still allowing a prebuilt
    # battery whose product/document proof is complete to schedule capacity,
    # cell-count and C-rate extraction.
    if missing:
        return False
    level = _token(record.get("implementation_level") or record.get("implementation_class"))
    markers = ["voltage", "current", "power", "temperature", "thermal", "rating", "supply"]
    if level in {"prebuilt_module", "board_module"}:
        markers.extend(["capacity", "discharge", "chemistry", "series_cells", "cell_count", "battery"])
    return bool(any(any(marker in item for marker in markers) for item in unverified))


def _interface_missing(record: Mapping[str, Any], proof: Mapping[str, Any]) -> bool:
    typed_missing = {_token(item) for item in _list(proof.get("missing_fact_predicates"))}
    interface_predicates = {
        "uart_count", "uart_supported", "spi_supported", "i2c_supported",
        "can_supported", "usb_supported", "logic_voltage_v",
        "logic_voltage_min_v", "logic_voltage_max_v", "protocol_compatibility",
        "channel_count",
    }
    if typed_missing & interface_predicates:
        return True
    missing = {_token(item) for item in _list(proof.get("missing"))}
    unverified = {_token(item) for item in _list(record.get("unverified_constraints"))}
    return bool(
        {"verified_electrical_interface", "concrete_interface_contract"} & missing
        or any("interface" in item or "terminal_contract" in item for item in missing)
        or any(any(marker in item for marker in ("interface", "protocol", "logic", "bus", "channel", "topology")) for item in unverified)
    )


def _package_missing(proof: Mapping[str, Any]) -> bool:
    typed_missing = {_token(item) for item in _list(proof.get("missing_fact_predicates"))}
    if "package" in typed_missing:
        return True
    return "package" in {_token(item) for item in _list(proof.get("missing"))}


def _evidence_document_ids(record: Mapping[str, Any]) -> list[str]:
    evidence = _mapping(record.get("evidence"))
    values: list[Any] = []
    for item in [*_list(record.get("evidence_documents")), *_list(evidence.get("evidence_documents"))]:
        if isinstance(item, Mapping):
            values.append(item.get("document_id") or item.get("evidence_document_id"))
    for item in [*_list(record.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(item, Mapping):
            continue
        values.append(item.get("evidence_document_id"))
        nested = _mapping(item.get("evidence_document"))
        values.append(nested.get("document_id"))
    return _unique(values)


def _attach_fact_requests(
    component: Mapping[str, Any],
    record: Mapping[str, Any],
    tasks: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Add demand-driven typed fact requests to extraction work only.

    This adapter never triggers source discovery/fetch itself.  It tells the
    existing extraction runtime which predicates remain unknown and which
    immutable EvidenceDocuments should be reused first.
    """
    extraction_types = {EXTRACT_RATINGS, EXTRACT_INTERFACE, EXTRACT_TERMINALS, VERIFY_PACKAGE, VERIFY_SUPPORT_REQUIREMENTS}
    if not any(_text(item.get("task_type")) in extraction_types for item in tasks if isinstance(item, Mapping)):
        return [deepcopy(dict(item)) for item in tasks if isinstance(item, Mapping)]
    try:
        from hardware_knowledge.adapters import component_requirement_from_legacy
        from hardware_knowledge.facts import build_fact_extraction_request
    except Exception:
        return [deepcopy(dict(item)) for item in tasks if isinstance(item, Mapping)]
    try:
        requirement = component_requirement_from_legacy(component)
    except Exception:
        return [deepcopy(dict(item)) for item in tasks if isinstance(item, Mapping)]

    component_id = _text(record.get("component_id") or component.get("id"))
    unresolved = _unique(_list(record.get("unverified_constraints")))
    typed_missing = _unique(_list(_mapping(record.get("implementation_proof")).get("missing_fact_predicates")))
    document_ids = _evidence_document_ids(record)
    output: list[dict[str, Any]] = []
    for raw in tasks:
        if not isinstance(raw, Mapping):
            continue
        task = deepcopy(dict(raw))
        task_type = _text(task.get("task_type"))
        if task_type not in extraction_types:
            output.append(task)
            continue
        try:
            request = build_fact_extraction_request(
                requirement,
                subject_id=component_id or requirement.component_id,
                proof_work_queue=(task,),
                unresolved_fields=unresolved,
                evidence_document_ids=document_ids,
            )
        except Exception:
            request = None
        if request is not None:
            requested_predicates = list(request.predicates)
            if typed_missing:
                rating = {"supply_voltage_min_v", "supply_voltage_max_v", "rated_series_cells", "continuous_current_a", "peak_current_a", "motor_kv", "capacity_mah", "discharge_c", "battery_chemistry", "energy_wh", "mass_g"}
                interface = {"uart_count", "uart_supported", "spi_supported", "i2c_supported", "can_supported", "usb_supported", "logic_voltage_v", "logic_voltage_min_v", "logic_voltage_max_v", "protocol_compatibility", "channel_count"}
                terminal = {"package", "pin_count", "pin_function", "terminal_type", "connector_type"}
                allowed = (
                    rating if task_type == EXTRACT_RATINGS else
                    interface if task_type == EXTRACT_INTERFACE else
                    terminal if task_type in {EXTRACT_TERMINALS, VERIFY_PACKAGE} else
                    set(typed_missing)
                )
                focused = [item for item in typed_missing if _token(item) in allowed]
                if focused:
                    requested_predicates = focused
            request_dict = {
                "request_id": request.request_id,
                "subject_id": request.subject_id,
                "requirement_id": request.requirement_id,
                "predicates": requested_predicates,
                "evidence_document_ids": list(request.evidence_document_ids),
                "queue_task_types": list(request.queue_task_types),
                "reason": request.reason,
                "reuse_existing_documents": request.reuse_existing_documents,
                "allow_source_discovery": request.allow_source_discovery,
            }
            task["requested_fact_predicates"] = requested_predicates
            task["fact_extraction_request"] = request_dict
            task["reuse_existing_evidence"] = True
            task["requires_discovery"] = False
        output.append(task)
    return output


def _task(task_type: str, component_id: str, record: Mapping[str, Any], *, reason: str, phase: str = "part_resolution") -> dict[str, Any]:
    return {
        "task_type": task_type,
        "component_id": component_id,
        "phase": phase,
        "reason": reason,
        "source_already_discovered": bool(_official_urls(record)),
        "deterministic_extraction_first": task_type in _DETERMINISTIC_EXTRACTION_TASKS,
        "requires_discovery": task_type in _DISCOVERY_TASKS,
        "input_fingerprint": proof_input_fingerprint(record, task_type),
        "source_set_fingerprint": source_set_fingerprint(record),
        "strict_prerequisite": (
            FETCH_DOCUMENT if task_type in {BIND_DOCUMENT_IDENTITY, EXTRACT_RATINGS, EXTRACT_INTERFACE, VERIFY_PACKAGE}
            and not _text(_mapping(record.get("evidence")).get("document_hash") or record.get("evidence_revision"))
            else ""
        ),
    }


def build_proof_work_queue(component: Mapping[str, Any], selected_part: Mapping[str, Any] | None, *, include_downstream: bool = True) -> list[dict[str, Any]]:
    """Return only currently missing proof tasks, in causal order.

    v11 deliberately derives the next node from durable *facts*, not from the
    coarse ordinal ``proof_state`` label. A stale IDENTITY_SELECTED label cannot
    send a motor back to VERIFY_MANUFACTURER when a bound manufacturer document
    already exists, and requirement prose cannot skip SELECT_EXACT_PRODUCT merely
    because ``implementation_identity`` found a model-like string.
    """
    component_id = _text((selected_part or {}).get("component_id") or component.get("id"))
    record = deepcopy(dict(selected_part or {}))
    if not _text(record.get("implementation_level") or record.get("implementation_class")):
        record["implementation_level"] = _text(
            component.get("implementation_level")
            or component.get("implementation_class")
            or component.get("component_form")
            or component.get("type")
        )
    exact_identity = concrete_exact_identity_record(record)
    role_mismatch = physical_role_mismatch_reason(component, record)
    if role_mismatch and record.get("user_locked_identity") is not True:
        return [_task(SELECT_EXACT_PRODUCT, component_id, record, reason=role_mismatch)]
    if not exact_identity:
        return [_task(SELECT_EXACT_PRODUCT, component_id, record, reason="No concrete physical identity has been selected yet.")]

    # Restore typed identity fields into a partial SelectedPart before deriving
    # evidence facts. This does not grant authority; it only prevents a partial
    # refresh from forgetting an already-selected orderable identity.
    for key in ("manufacturer", "mpn", "product_code", "orderable_variant", "exact_part"):
        if not _text(record.get(key)) and _text(exact_identity.get(key)):
            record[key] = exact_identity.get(key)

    proof = _mapping(record.get("implementation_proof")) or build_implementation_proof(record)
    evidence = _mapping(record.get("evidence"))
    evidence_records = [
        item for item in [*_list(record.get("evidence_records")), *_list(evidence.get("evidence_records"))]
        if isinstance(item, Mapping)
    ]
    manufacturer_records = [
        item for item in evidence_records
        if _token(item.get("authority")) == "manufacturer"
    ]
    bound_manufacturer_records = [
        item for item in manufacturer_records
        if _token(item.get("identity_binding")) in {"exact_product", "product_family_variant"}
        and _text(item.get("content_hash") or item.get("document_hash"))
    ]
    source_candidates = [
        item for item in _list(record.get("official_source_candidates"))
        if isinstance(item, Mapping) and item.get("domain_trusted") is True
    ]

    # OFFICIAL_DOCUMENT_FOUND is not used as the router. Durable URL/hash/binding
    # facts own FIND -> FETCH -> BIND directly. Compute those facts *before* the
    # coarse manufacturer state so a trusted source candidate does not get sent
    # back through a redundant manufacturer-search pass.
    urls = _official_urls(record)
    trusted_source_urls = _unique(
        item.get("source_url") for item in source_candidates
        if _text(item.get("source_url"))
    )
    has_hash = bool(
        _text(evidence.get("document_hash") or record.get("evidence_revision"))
        or any(_text(item.get("content_hash") or item.get("document_hash")) for item in manufacturer_records)
        or any(
            _text(item.get("content_hash")) and _text(item.get("fetch_status")).casefold() == "fetched"
            for item in source_candidates
        )
    )
    has_binding = bool(bound_manufacturer_records)

    manufacturer_name = _text(
        record.get("manufacturer")
        or _mapping(record.get("documentation")).get("manufacturer")
        or exact_identity.get("manufacturer")
        or next((_text(item.get("manufacturer")) for item in manufacturer_records if _text(item.get("manufacturer"))), "")
    )
    manufacturer_verified = bool(
        bound_manufacturer_records
        or any(
            item.get("verified_domain") is True or item.get("document_authorship_verified") is True
            for item in manufacturer_records
        )
        or (manufacturer_name and record.get("manufacturer_domain_trusted") is True)
        or (manufacturer_name and record.get("source_authority_verified") is True and _token(record.get("source_kind")) == "manufacturer")
    )

    # A trusted OfficialSourceCandidate is a discovery fact, not electrical
    # authority, but it is enough to advance to FETCH/BIND without performing
    # the same manufacturer search again. Authority is still granted only by a
    # bound EvidenceRecord. This is especially important for external devices
    # whose implementation proof is ratings/interface-centric.
    if not manufacturer_verified and trusted_source_urls:
        if not has_hash:
            return [_task(FETCH_DOCUMENT, component_id, record, reason="Trusted official source is already known; fetch/hash it before any further manufacturer discovery.")]
        if not has_binding:
            return [_task(BIND_DOCUMENT_IDENTITY, component_id, record, reason="Trusted official content is fetched; bind it to the selected exact/family identity.")]

    if not manufacturer_verified:
        return [_task(VERIFY_MANUFACTURER, component_id, record, reason="Exact identity exists but manufacturer authority is not yet verified.")]

    if not urls:
        return [_task(FIND_OFFICIAL_DOCUMENT, component_id, record, reason="Manufacturer is verified but no official technical source is discovered.")]
    if not has_hash:
        return [_task(FETCH_DOCUMENT, component_id, record, reason="Official source URL is known but authoritative content has not been fetched and hashed.")]
    if not has_binding:
        return [_task(BIND_DOCUMENT_IDENTITY, component_id, record, reason="Official content is available but exact/family identity binding is not yet proven.")]

    tasks: list[dict[str, Any]] = []
    if _package_missing(proof):
        tasks.append(_task(VERIFY_PACKAGE, component_id, record, reason="Package is required for this selected exact part but remains unverified."))
    if _rating_missing(record, proof):
        tasks.append(_task(EXTRACT_RATINGS, component_id, record, reason="Official documentation exists but required ratings/operating limits remain unverified."))
    if _interface_missing(record, proof):
        tasks.append(_task(EXTRACT_INTERFACE, component_id, record, reason="Official documentation exists but the required electrical interface remains unverified."))
    if tasks:
        return _attach_fact_requests(component, record, tasks)

    state = derive_part_proof_state(record)
    if include_downstream and proof.get("complete") is True:
        if not state_at_least(state, PartProofState.TERMINALS_VERIFIED.value):
            return _attach_fact_requests(component, record, [_task(EXTRACT_TERMINALS, component_id, record, reason="Part evidence is ready; physical terminal proof remains downstream.", phase="terminal_resolution")])
        if not state_at_least(state, PartProofState.SUPPORT_FACTS_VERIFIED.value):
            return _attach_fact_requests(component, record, [_task(VERIFY_SUPPORT_REQUIREMENTS, component_id, record, reason="Physical terminals are verified; support requirements remain downstream.", phase="support_synthesis")])
    return []


def action_signature(task: Mapping[str, Any]) -> str:
    return _json_hash({
        "task_type": _text(task.get("task_type")),
        "input_fingerprint": _text(task.get("input_fingerprint")),
        "source_set_fingerprint": _text(task.get("source_set_fingerprint")),
    })


def previous_no_change_count(history: Sequence[Mapping[str, Any]], task: Mapping[str, Any]) -> int:
    signature = action_signature(task)
    return sum(
        1 for item in history
        if isinstance(item, Mapping)
        and _text(item.get("action_signature")) == signature
        and _token(item.get("status")) in {"no_change", "failed", "skipped_duplicate"}
    )


def escalation_for_repeated_no_change(task: Mapping[str, Any], history: Sequence[Mapping[str, Any]]) -> str:
    count = previous_no_change_count(history, task)
    if count <= 0:
        return ""
    task_type = _text(task.get("task_type"))
    if task_type in {VERIFY_MANUFACTURER, FIND_OFFICIAL_DOCUMENT, FETCH_DOCUMENT, BIND_DOCUMENT_IDENTITY}:
        return "alternate_evidence_lane" if count == 1 else "external_wait"
    if task_type in {EXTRACT_RATINGS, EXTRACT_INTERFACE, VERIFY_PACKAGE}:
        return "alternate_official_source" if count == 1 else "external_wait"
    if task_type == SELECT_EXACT_PRODUCT:
        return "alternate_candidate_lane" if count == 1 else "external_wait"
    return "external_wait" if count >= 2 else "retry_targeted_extraction"


def task_priority_key(task: Mapping[str, Any]) -> tuple[int, int]:
    task_type = _text(task.get("task_type"))
    try:
        order = PROOF_TASK_ORDER.index(task_type)
    except ValueError:
        order = len(PROOF_TASK_ORDER)
    return (0 if task.get("deterministic_extraction_first") is True else 1, order)


__all__ = [
    "SELECT_EXACT_PRODUCT", "SELECT_COMPATIBLE_REPLACEMENT", "VERIFY_MANUFACTURER", "FIND_OFFICIAL_DOCUMENT",
    "FETCH_DOCUMENT", "BIND_DOCUMENT_IDENTITY", "EXTRACT_RATINGS",
    "EXTRACT_INTERFACE", "EXTRACT_TERMINALS", "VERIFY_PACKAGE",
    "VERIFY_SUPPORT_REQUIREMENTS", "PROOF_TASK_ORDER", "build_proof_work_queue",
    "proof_input_fingerprint", "source_set_fingerprint", "action_signature",
    "previous_no_change_count", "escalation_for_repeated_no_change", "task_priority_key",
    "has_untried_authoritative_source", "external_evidence_wait_eligible",
]
