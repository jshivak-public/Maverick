"""Monotonic proof-state helpers for Electrical Realization part selection.

The part resolver owns exact-product identity and implementation evidence.  This
module keeps that progress durable across bounded provider retries and downstream
terminal/support stages.  Transient wait/retry conditions are represented
separately from the highest durable proof stage so a timeout cannot erase facts
that were already established by authoritative evidence.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from typing import Any, Mapping, MutableMapping, Sequence

from .implementation_proof import build_implementation_proof, implementation_identity
from .models import PartProofState, PartVerificationState
from .selection_contract import concrete_exact_identity_record


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).casefold()).strip("_")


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


def _identity_authority_rank(record: Mapping[str, Any]) -> int:
    """Return typed identity authority without trusting arbitrary reference lists."""
    raw = _text(
        record.get("identity_authority")
        or _mapping(record.get("normalized_identity")).get("identity_authority")
    ).upper()
    ranks = {
        "UNKNOWN": 0,
        "MODEL_GENERATED_PROPOSAL": 10,
        "GENERAL_WEB_RESULT": 20,
        "TRUSTED_COMPONENT_CATALOG": 30,
        "AUTHORIZED_DISTRIBUTOR_EXACT": 40,
        "MANUFACTURER_FAMILY_VARIANT": 50,
        "MANUFACTURER_EXACT_ORDERABLE": 60,
    }
    try:
        return int(raw)
    except (TypeError, ValueError):
        return ranks.get(raw, 0)


def replacement_identity_locked(record: Mapping[str, Any]) -> bool:
    """Return whether automatic replacement is forbidden for this identity."""
    source_kind = _token(record.get("source_kind") or record.get("selection_source"))
    return bool(
        record.get("user_locked_identity") is True
        or record.get("user_locked") is True
        or record.get("locked_by_user") is True
        or record.get("reference_locked_identity") is True
        or source_kind in {"user_verified", "reference_design", "open_source"}
    )


def _availability_required(record: Mapping[str, Any]) -> bool:
    if record.get("availability_required_for_selection") is True:
        return True
    constraints = _mapping(record.get("selection_constraints"))
    availability_tokens = {
        "availability", "availability_status", "lifecycle_status", "product_status",
        "in_stock", "orderable", "procurement_availability",
    }
    if any(_token(key) in availability_tokens for key in constraints):
        return True
    requirement = _mapping(record.get("component_requirement") or record.get("selection_requirement_contract"))
    for raw in _list(requirement.get("hard_constraints")):
        if not isinstance(raw, Mapping):
            continue
        field = _token(raw.get("field") or raw.get("predicate") or raw.get("name"))
        if field in availability_tokens or any(token in field for token in ("availability", "lifecycle", "in_stock", "orderable")):
            return True
    return False


def replacement_authorization_reason(record: Mapping[str, Any]) -> str:
    """Return the causal reason that permits automatic compatible replacement.

    Missing evidence, source/provider failures, parser failures and UNKNOWN proof
    are intentionally absent from this function.  They can never authorize a
    product identity change.
    """
    if replacement_identity_locked(record):
        return ""
    if any(record.get(key) is True for key in (
        "explicit_replacement_requested", "replacement_requested_by_user",
        "user_requested_replacement", "force_replacement",
    )):
        return "user_requested_replacement"

    invalidations = [
        _mapping(item) for item in _list(record.get("resolution_invalidations"))
        if isinstance(item, Mapping)
    ]
    if any(_token(item.get("kind")) == "authoritative_hard_constraint_invalidation" for item in invalidations):
        return "authoritative_hard_constraint_fail"

    proof = _mapping(record.get("implementation_proof")) or build_implementation_proof(record)
    statuses = _mapping(proof.get("check_statuses"))
    if int(proof.get("authoritative_fact_count") or 0) > 0 and any(
        key.startswith("constraint:") and _token(value) == "fail"
        for key, value in statuses.items()
    ):
        return "authoritative_hard_constraint_fail"

    normalized_identity = _mapping(record.get("normalized_identity"))
    binding_status = _token(
        record.get("identity_binding_status")
        or normalized_identity.get("identity_binding_status")
    )
    if binding_status == "conflict":
        # A conflict label on an unanchored/model-proposed product name is not
        # authoritative evidence that the physical implementation is wrong.
        # Replacement is allowed only when the conflict itself is traceable to
        # identity evidence or an authoritative EvidenceRecord. This prevents a
        # failed/404 source lookup from masquerading as product incompatibility.
        identity_refs = [
            _text(item) for item in [
                *_list(record.get("identity_evidence_refs")),
                *_list(normalized_identity.get("identity_evidence_refs")),
            ] if _text(item)
        ]
        authoritative_conflict_record = any(
            _token(item.get("authority")) in {"manufacturer", "authorized_distributor", "standards_body"}
            and _token(item.get("identity_binding")) in {"identity_mismatch", "conflict", "scope_incompatible"}
            for item in [
                _mapping(raw) for raw in [
                    *_list(record.get("evidence_records")),
                    *_list(_mapping(record.get("evidence")).get("evidence_records")),
                ] if isinstance(raw, Mapping)
            ]
        )
        # A list of evidence-reference IDs is not itself authority.  It may have
        # originated from search/model discovery.  References can authorize an
        # identity transition only when the selected identity is already anchored
        # at authorized-distributor-or-stronger authority; otherwise require an
        # explicit authoritative EvidenceRecord that proves the mismatch.
        refs_are_authoritative = bool(identity_refs and _identity_authority_rank(record) >= 40)
        if refs_are_authoritative or authoritative_conflict_record:
            return "authoritative_identity_conflict"

    if record.get("selected_identity_role_invalid") is True or _text(record.get("selected_identity_role_incompatibility")):
        return "deterministic_role_incompatibility"

    lifecycle = _token(
        record.get("availability_status")
        or record.get("lifecycle_status")
        or record.get("product_status")
        or _mapping(record.get("evidence")).get("lifecycle_status")
    )
    if _availability_required(record) and lifecycle in {
        "obsolete", "discontinued", "unavailable", "not_available", "end_of_life", "eol",
    }:
        return "required_availability_unmet"
    return ""


PROOF_STATE_ORDER = (
    PartProofState.UNRESOLVED_ROLE.value,
    PartProofState.IDENTITY_PROPOSED.value,
    PartProofState.IDENTITY_SELECTED.value,
    PartProofState.MANUFACTURER_VERIFIED.value,
    PartProofState.OFFICIAL_DOCUMENT_FOUND.value,
    PartProofState.RATINGS_PARTIAL.value,
    PartProofState.RATINGS_VERIFIED.value,
    PartProofState.INTERFACE_PARTIAL.value,
    PartProofState.INTERFACE_VERIFIED.value,
    PartProofState.TERMINALS_PARTIAL.value,
    PartProofState.TERMINALS_VERIFIED.value,
    PartProofState.SUPPORT_FACTS_VERIFIED.value,
    PartProofState.FULLY_RESOLVED.value,
)
_PROOF_RANK = {state: index for index, state in enumerate(PROOF_STATE_ORDER)}
# Explicit durable-state partial order.  Today the proof stages form a chain,
# but callers use dominance rather than integer comparison so future independent
# proof dimensions can become incomparable without changing merge semantics.
PROOF_STATE_PREDECESSORS = {
    state: ({PROOF_STATE_ORDER[index - 1]} if index else set())
    for index, state in enumerate(PROOF_STATE_ORDER)
}
_SPECIAL_STATES = {
    PartProofState.REPLACEMENT_REQUIRED.value,
    PartProofState.WAITING_FOR_EXTERNAL_EVIDENCE.value,
    PartProofState.WAITING_FOR_USER_DECISION.value,
}

VERIFICATION_STATE_ORDER = tuple(state.value for state in PartVerificationState)
_VERIFICATION_RANK = {state: index for index, state in enumerate(VERIFICATION_STATE_ORDER)}
_LEGACY_TO_VERIFICATION = {
    PartProofState.UNRESOLVED_ROLE.value: PartVerificationState.UNRESOLVED.value,
    PartProofState.IDENTITY_PROPOSED.value: PartVerificationState.CANDIDATE_SELECTED.value,
    PartProofState.IDENTITY_SELECTED.value: PartVerificationState.CANDIDATE_SELECTED.value,
    PartProofState.MANUFACTURER_VERIFIED.value: PartVerificationState.AUTHORITATIVE_SOURCE_FOUND.value,
    PartProofState.OFFICIAL_DOCUMENT_FOUND.value: PartVerificationState.DOCUMENT_BOUND.value,
    PartProofState.RATINGS_PARTIAL.value: PartVerificationState.FACTS_EXTRACTED.value,
    PartProofState.RATINGS_VERIFIED.value: PartVerificationState.FACTS_EXTRACTED.value,
    PartProofState.INTERFACE_PARTIAL.value: PartVerificationState.FACTS_EXTRACTED.value,
    PartProofState.INTERFACE_VERIFIED.value: PartVerificationState.FACTS_EXTRACTED.value,
    PartProofState.TERMINALS_PARTIAL.value: PartVerificationState.PROOF_EVALUATED.value,
    PartProofState.TERMINALS_VERIFIED.value: PartVerificationState.PROOF_EVALUATED.value,
    PartProofState.SUPPORT_FACTS_VERIFIED.value: PartVerificationState.PROOF_EVALUATED.value,
    PartProofState.FULLY_RESOLVED.value: PartVerificationState.VERIFIED.value,
}
_VALID_INVALIDATION_DEPENDENCIES = {
    "requirement_changed": "component_requirement",
    "selected_identity_changed": "selected_identity",
    "selected_candidate_changed": "selected_identity",  # legacy alias
    "source_document_hash_changed": "authoritative_document",
    "document_hash_changed": "authoritative_document",
    "typed_fact_changed": "typed_fact",
    "proof_engine_contract_changed": "proof_engine_contract",
    "authoritative_hard_constraint_invalidation": "hard_constraint",
}
_INVALID_REGRESSION_CAUSE_MARKERS = (
    "request_restarted",
    "request_restart",
    "orchestrator_revision",
    "revision_incremented",
    "browser_timeout",
    "browser_timed_out",
    "retry_lane_restarted",
    "retry_lane_restart",
)

ATTEMPT_KEYS = (
    "identity_attempts",
    "manufacturer_attempts",
    "documentation_attempts",
    "rating_extraction_attempts",
    "interface_attempts",
    "terminal_attempts",
    "support_attempts",
    "replacement_attempts",
)


def normalize_attempt_counters(value: Any) -> dict[str, int]:
    raw = _mapping(value)
    output: dict[str, int] = {}
    for key in ATTEMPT_KEYS:
        try:
            output[key] = max(0, int(raw.get(key) or 0))
        except (TypeError, ValueError):
            output[key] = 0
    return output


def proof_state_rank(value: Any) -> int:
    state = _text(value).upper()
    return _PROOF_RANK.get(state, -1)


def proof_state_dominates(value: Any, other: Any) -> bool:
    """Return whether ``value`` is at least as strong as ``other`` in the durable-state poset."""
    value_state = _text(value).upper()
    other_state = _text(other).upper()
    if value_state == other_state and value_state in PROOF_STATE_PREDECESSORS:
        return True
    if value_state not in PROOF_STATE_PREDECESSORS or other_state not in PROOF_STATE_PREDECESSORS:
        return False
    frontier = list(PROOF_STATE_PREDECESSORS.get(value_state) or ())
    seen: set[str] = set()
    while frontier:
        state = frontier.pop()
        if state == other_state:
            return True
        if state in seen:
            continue
        seen.add(state)
        frontier.extend(PROOF_STATE_PREDECESSORS.get(state) or ())
    return False


def merge_strongest_valid_state(prior: Any, derived: Any, *, invalidation_ceiling: Any = "") -> str:
    """Merge two durable proof states without allowing transient regression.

    If one state dominates the other, the stronger valid state wins.  If a future
    state graph contains incomparable dimensions, the previously durable state is
    retained until a caller supplies a state that explicitly dominates it.  An
    authoritative invalidation may cap the result without discarding lower proof.
    """
    prior_state = _text(prior).upper()
    derived_state = _text(derived).upper()
    if prior_state not in PROOF_STATE_PREDECESSORS:
        chosen = derived_state
    elif derived_state not in PROOF_STATE_PREDECESSORS:
        chosen = prior_state
    elif proof_state_dominates(derived_state, prior_state):
        chosen = derived_state
    elif proof_state_dominates(prior_state, derived_state):
        chosen = prior_state
    else:
        chosen = prior_state

    ceiling = _text(invalidation_ceiling).upper()
    if ceiling in PROOF_STATE_PREDECESSORS and proof_state_dominates(chosen, ceiling):
        chosen = ceiling
    return chosen


def state_at_least(value: Any, minimum: Any) -> bool:
    return proof_state_dominates(value, minimum)


def verification_state_rank(value: Any) -> int:
    return _VERIFICATION_RANK.get(_text(value).upper(), -1)


def verification_state_at_least(value: Any, minimum: Any) -> bool:
    return verification_state_rank(value) >= verification_state_rank(minimum) >= 0


def _canonical_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _canonical_value(value[key]) for key in sorted(value, key=lambda item: str(item))}
    if isinstance(value, (list, tuple, set)):
        values = [_canonical_value(item) for item in value]
        try:
            return sorted(values, key=lambda item: json.dumps(item, sort_keys=True, default=str))
        except TypeError:
            return values
    if hasattr(value, "value") and not isinstance(value, (str, bytes)):
        return _canonical_value(getattr(value, "value"))
    return value


def _snapshot_hash(value: Any) -> str:
    if value in (None, "", {}, [], (), set()):
        return ""
    payload = json.dumps(_canonical_value(value), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _relevant_requirement_snapshot(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return only requirement fields that can change deterministic proof."""
    nested = _mapping(record.get("component_requirement") or record.get("selection_requirement_contract"))
    output: dict[str, Any] = {}
    if nested:
        for key in (
            "role", "taxonomy", "component_class", "implementation_level",
            "implementation_class", "selection_policy", "hard_constraints",
            "proof_requirements", "required_proof",
        ):
            if key in nested and nested.get(key) not in (None, "", [], {}, ()):
                output[key] = deepcopy(nested.get(key))
    constraints = _mapping(record.get("selection_constraints"))
    if constraints:
        output["selection_constraints"] = deepcopy(constraints)
    implementation = _mapping(record.get("implementation_requirement"))
    if implementation:
        relevant = {
            key: deepcopy(implementation.get(key))
            for key in (
                "implementation_level", "implementation_class", "hard_constraints",
                "constraints", "required", "proof_requirements",
            )
            if implementation.get(key) not in (None, "", [], {}, ())
        }
        if relevant:
            output["implementation_requirement"] = relevant
    # Top-level component class selects the deterministic proof contract.
    for key in ("taxonomy", "part_type", "implementation_level", "implementation_class", "role"):
        if _text(record.get(key)):
            output.setdefault(key, _text(record.get(key)))
    return _canonical_value(output) if output else {}


def _authoritative_document_snapshot(record: Mapping[str, Any]) -> dict[str, str]:
    output: dict[str, str] = {}
    for item in _evidence_records(record):
        digest = _text(item.get("content_hash") or item.get("document_hash")).casefold()
        if not digest:
            continue
        authority = _token(item.get("authority") or item.get("source_authority"))
        if authority in {"", "unknown", "general_web", "community"}:
            continue
        key = _text(item.get("source_url") or item.get("evidence_id") or item.get("id"))
        if key:
            output[key] = digest
    evidence = _mapping(record.get("evidence"))
    revision = _text(evidence.get("document_hash") or record.get("evidence_revision")).casefold()
    if revision:
        output.setdefault("__document_revision__", revision)
    return dict(sorted(output.items()))


def _flatten_fact_mapping(prefix: str, value: Any, output: MutableMapping[str, Any]) -> None:
    if isinstance(value, Mapping):
        for key in sorted(value, key=lambda item: str(item)):
            _flatten_fact_mapping(f"{prefix}.{key}" if prefix else str(key), value[key], output)
        return
    if isinstance(value, (list, tuple)):
        output[prefix] = _canonical_value(value)
        return
    if prefix and value not in (None, ""):
        output[prefix] = value


def _typed_fact_snapshot(record: Mapping[str, Any]) -> dict[str, Any]:
    """Canonical semantic facts; IDs/timestamps/prose anchors are intentionally excluded."""
    evidence = _mapping(record.get("evidence"))
    claims: dict[str, list[Any]] = {}
    for raw in [*_list(record.get("fact_claims")), *_list(evidence.get("fact_claims"))]:
        if not isinstance(raw, Mapping):
            continue
        predicate = _text(raw.get("predicate") or raw.get("fact_type"))
        if not predicate:
            continue
        subject = _text(raw.get("subject_id"))
        unit = _text(raw.get("unit"))
        key = "|".join((_token(subject), _token(predicate), _token(unit)))
        value = _canonical_value(raw.get("value"))
        if value not in claims.setdefault(key, []):
            claims[key].append(value)
    if claims:
        return {key: sorted(values, key=lambda item: json.dumps(item, sort_keys=True, default=str)) for key, values in sorted(claims.items())}

    legacy: dict[str, Any] = {}
    for field in ("ratings", "key_ratings", "specifications", "electrical_characteristics", "interface_contract"):
        value = record.get(field)
        if value not in (None, "", {}, [], ()):
            _flatten_fact_mapping(field, value, legacy)
    for field in ("ratings", "electrical_characteristics", "supply_ranges", "battery_ratings"):
        value = evidence.get(field)
        if value not in (None, "", {}, [], ()):
            _flatten_fact_mapping(f"evidence.{field}", value, legacy)
    return _canonical_value(legacy) if legacy else {}


def _proof_engine_contract_snapshot(record: Mapping[str, Any]) -> dict[str, Any]:
    proof = _mapping(record.get("implementation_proof"))
    if not proof:
        return {}
    output = {
        key: deepcopy(proof.get(key))
        for key in (
            "proof_semantics_version", "component_proof_class", "accepted_identity_modes",
            "required_identity_claims", "required_engineering_facts",
            "required_interface_facts", "required_terminal_facts", "required_bom_facts",
        )
        if proof.get(key) not in (None, "", [], {}, ())
    }
    return _canonical_value(output) if output else {}


def verification_dependency_snapshot(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "requirement": _relevant_requirement_snapshot(record),
        "identity": _text(record.get("selected_identity_fingerprint") or identity_fingerprint(record)),
        "documents": _authoritative_document_snapshot(record),
        "facts": _typed_fact_snapshot(record),
        "proof_engine_contract": _proof_engine_contract_snapshot(record),
    }


def verification_dependency_fingerprints(record: Mapping[str, Any]) -> dict[str, str]:
    snapshot = verification_dependency_snapshot(record)
    return {key: _snapshot_hash(value) for key, value in snapshot.items() if value not in (None, "", {}, [], ())}


def _dependency_changed(prior_value: Any, current_value: Any, *, intersection_only: bool = False) -> bool:
    if prior_value in (None, "", {}, [], ()) or current_value in (None, "", {}, [], ()):
        return False
    if intersection_only and isinstance(prior_value, Mapping) and isinstance(current_value, Mapping):
        common = set(prior_value) & set(current_value)
        return bool(common and any(_canonical_value(prior_value[key]) != _canonical_value(current_value[key]) for key in common))
    return _canonical_value(prior_value) != _canonical_value(current_value)


def _normalize_invalidation(item: Mapping[str, Any]) -> dict[str, Any] | None:
    kind = _token(item.get("kind") or item.get("cause"))
    reason = _text(item.get("reason"))
    marker_blob = _token(f"{kind} {reason}")
    if any(marker in marker_blob for marker in _INVALID_REGRESSION_CAUSE_MARKERS):
        return None
    dependency = _text(item.get("affected_dependency") or _VALID_INVALIDATION_DEPENDENCIES.get(kind))
    if not reason or not dependency:
        return None
    if kind not in _VALID_INVALIDATION_DEPENDENCIES and item.get("allows_state_regression") is not True:
        return None
    normalized = deepcopy(dict(item))
    normalized["kind"] = kind
    normalized["reason"] = reason
    normalized["affected_dependency"] = dependency
    normalized["allows_state_regression"] = True
    return normalized


def make_resolution_invalidation(kind: str, reason: str, affected_dependency: str = "", **details: Any) -> dict[str, Any]:
    """Create an auditable invalidation that is eligible to lower durable state."""
    item = {"kind": kind, "reason": reason, "affected_dependency": affected_dependency, **details}
    normalized = _normalize_invalidation(item)
    if normalized is None:
        raise ValueError("Invalid verification invalidation cause or missing reason/affected_dependency.")
    return normalized


def _dependency_invalidations(prior: Mapping[str, Any], current: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not prior:
        return []
    prior_snapshot = _mapping(prior.get("verification_dependency_snapshot")) or verification_dependency_snapshot(prior)
    current_snapshot = verification_dependency_snapshot(current)
    output: list[dict[str, Any]] = []

    old_identity = _text(prior_snapshot.get("identity") or prior.get("selected_identity_fingerprint") or identity_fingerprint(prior))
    new_identity = _text(current_snapshot.get("identity") or identity_fingerprint(current))
    if old_identity and new_identity and old_identity != new_identity:
        output.append(make_resolution_invalidation(
            "selected_identity_changed",
            "Selected physical implementation identity changed.",
            "selected_identity",
            from_identity_fingerprint=old_identity,
            to_identity_fingerprint=new_identity,
        ))

    if _dependency_changed(prior_snapshot.get("requirement"), current_snapshot.get("requirement")):
        output.append(make_resolution_invalidation(
            "requirement_changed",
            "Relevant component requirement inputs changed and deterministic proof must be re-evaluated.",
            "component_requirement",
            from_requirement_fingerprint=_snapshot_hash(prior_snapshot.get("requirement")),
            to_requirement_fingerprint=_snapshot_hash(current_snapshot.get("requirement")),
        ))

    if _dependency_changed(prior_snapshot.get("documents"), current_snapshot.get("documents"), intersection_only=True):
        output.append(make_resolution_invalidation(
            "source_document_hash_changed",
            "An authoritative source/document content hash changed.",
            "authoritative_document",
            from_document_fingerprint=_snapshot_hash(prior_snapshot.get("documents")),
            to_document_fingerprint=_snapshot_hash(current_snapshot.get("documents")),
        ))

    changed_fact_keys: list[str] = []
    old_facts = _mapping(prior_snapshot.get("facts"))
    new_facts = _mapping(current_snapshot.get("facts"))
    for key in sorted(set(old_facts) & set(new_facts)):
        if _canonical_value(old_facts.get(key)) != _canonical_value(new_facts.get(key)):
            changed_fact_keys.append(key)
    if changed_fact_keys:
        output.append(make_resolution_invalidation(
            "typed_fact_changed",
            "One or more typed fact values changed and dependent proof must be re-evaluated.",
            "typed_fact",
            changed_fact_keys=changed_fact_keys[:32],
        ))

    if _dependency_changed(prior_snapshot.get("proof_engine_contract"), current_snapshot.get("proof_engine_contract")):
        output.append(make_resolution_invalidation(
            "proof_engine_contract_changed",
            "The deterministic proof-engine contract changed.",
            "proof_engine_contract",
            from_contract_fingerprint=_snapshot_hash(prior_snapshot.get("proof_engine_contract")),
            to_contract_fingerprint=_snapshot_hash(current_snapshot.get("proof_engine_contract")),
        ))
    return output


def _identity_bound(record: Mapping[str, Any]) -> bool:
    normalized = _mapping(record.get("normalized_identity"))
    if _token(record.get("identity_binding_status") or normalized.get("identity_binding_status")) in {"exact_bound", "bound", "verified"}:
        return bool(concrete_exact_identity_record(record))
    for item in _evidence_records(record):
        if _token(item.get("identity_binding")) not in {"exact_product", "product_family_variant"}:
            continue
        authority = _token(item.get("authority") or item.get("source_authority"))
        if authority in {"manufacturer", "authorized_distributor", "trusted_component_catalog"}:
            return bool(concrete_exact_identity_record(record))
    return False


def _document_bound(record: Mapping[str, Any]) -> bool:
    if not _official_document_found(record):
        return False
    for item in _evidence_records(record):
        if _token(item.get("identity_binding")) not in {"exact_product", "product_family_variant"}:
            continue
        if _text(item.get("content_hash") or item.get("document_hash")):
            return True
    evidence = _mapping(record.get("evidence"))
    return bool(_text(evidence.get("document_hash") or record.get("evidence_revision")))


def derive_verification_state(record: Mapping[str, Any], *, legacy_state: Any = "") -> str:
    """Project legacy proof fields + durable evidence into the canonical milestone chain."""
    legacy = _text(legacy_state or record.get("proof_state") or record.get("last_durable_proof_state")).upper()
    state = _LEGACY_TO_VERIFICATION.get(legacy, PartVerificationState.UNRESOLVED.value)

    def advance(target: PartVerificationState) -> None:
        nonlocal state
        if verification_state_rank(target.value) > verification_state_rank(state):
            state = target.value

    if concrete_exact_identity_record(record):
        advance(PartVerificationState.CANDIDATE_SELECTED)
    if _identity_bound(record):
        advance(PartVerificationState.IDENTITY_BOUND)
    if _manufacturer_verified(record):
        advance(PartVerificationState.AUTHORITATIVE_SOURCE_FOUND)
    if _document_bound(record):
        advance(PartVerificationState.DOCUMENT_BOUND)
    facts = _typed_fact_snapshot(record)
    if facts and verification_state_at_least(state, PartVerificationState.DOCUMENT_BOUND.value):
        advance(PartVerificationState.FACTS_EXTRACTED)
    proof = _mapping(record.get("implementation_proof"))
    proof_evaluated = bool(proof and (
        _mapping(proof.get("check_statuses"))
        or _mapping(proof.get("checks"))
        or _mapping(proof.get("gates"))
        or _text(proof.get("status"))
    ))
    if proof_evaluated and verification_state_at_least(state, PartVerificationState.FACTS_EXTRACTED.value):
        advance(PartVerificationState.PROOF_EVALUATED)
    if record.get("part_fully_resolved") is True or legacy == PartProofState.FULLY_RESOLVED.value:
        advance(PartVerificationState.VERIFIED)
    return state


def _merge_verification_state(prior: Any, derived: Any, *, reset_allowed: bool) -> str:
    prior_state = _text(prior).upper()
    derived_state = _text(derived).upper()
    if reset_allowed:
        return derived_state if derived_state in _VERIFICATION_RANK else PartVerificationState.UNRESOLVED.value
    if prior_state not in _VERIFICATION_RANK:
        return derived_state
    if derived_state not in _VERIFICATION_RANK:
        return prior_state
    return derived_state if verification_state_rank(derived_state) >= verification_state_rank(prior_state) else prior_state


def _evidence_records(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    evidence = _mapping(record.get("evidence"))
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in [*_list(record.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        key = _text(item.get("evidence_id") or item.get("id") or item.get("source_url"))
        if key and key not in seen:
            seen.add(key)
            output.append(item)
    return output


def _has_durable_evidence(record: Mapping[str, Any]) -> bool:
    evidence = _mapping(record.get("evidence"))
    return bool(
        _evidence_records(record)
        or [item for item in _list(record.get("evidence_ids")) if _text(item)]
        or [item for item in _list(evidence.get("evidence_ids")) if _text(item)]
        or _text(evidence.get("document_hash"))
        or _text(record.get("evidence_revision"))
    )


def _manufacturer_verified(record: Mapping[str, Any]) -> bool:
    records = _evidence_records(record)
    manufacturer_records = [item for item in records if _token(item.get("authority")) == "manufacturer"]
    manufacturer = _text(
        record.get("manufacturer")
        or _mapping(record.get("documentation")).get("manufacturer")
        or next((_text(item.get("manufacturer")) for item in manufacturer_records if _text(item.get("manufacturer"))), "")
    )
    # A bound manufacturer-authored EvidenceRecord is itself stronger than a
    # coarse MANUFACTURER_VERIFIED label. Do not send a part back to manufacturer
    # discovery merely because a partial refresh omitted the top-level string.
    if any(
        _text(item.get("content_hash") or item.get("document_hash"))
        and _token(item.get("identity_binding")) in {"exact_product", "product_family_variant"}
        and (item.get("verified_domain") is True or item.get("document_authorship_verified") is True)
        for item in manufacturer_records
    ):
        return True
    if not manufacturer:
        return False
    if record.get("manufacturer_domain_trusted") is True:
        return True
    if record.get("source_authority_verified") is True and _token(record.get("source_kind")) == "manufacturer":
        return True
    if any(item.get("verified_domain") is True or item.get("document_authorship_verified") is True for item in manufacturer_records):
        return True
    # Backward-compatible authority for already normalized manufacturer/reference
    # evidence. Presence of a manufacturer string alone is never enough.
    source_kind = _token(record.get("source_kind") or record.get("selection_source"))
    return bool(source_kind in {"manufacturer", "user_verified", "reference_design"} and _has_durable_evidence(record))


def _official_document_found(record: Mapping[str, Any]) -> bool:
    documentation = _mapping(record.get("documentation"))
    url = _text(
        record.get("manufacturer_product_url")
        or record.get("official_product_url")
        or record.get("datasheet_url")
        or documentation.get("manufacturer_product_url")
        or documentation.get("datasheet_url")
    )
    for item in _evidence_records(record):
        if _token(item.get("authority")) != "manufacturer":
            continue
        if not (item.get("verified_domain") is True or item.get("document_authorship_verified") is True):
            continue
        if _token(item.get("identity_binding")) in {"exact_product", "product_family_variant"} and _text(item.get("source_url")):
            return True
    # "Found" is intentionally weaker than "implementation proof complete": an
    # independently trusted official URL can survive while extraction is partial.
    return bool(url and record.get("manufacturer_domain_trusted") is True and _manufacturer_verified(record))


def _rating_fact_types(record: Mapping[str, Any]) -> set[str]:
    values: set[str] = set()
    for item in _evidence_records(record):
        for fact_type in _list(item.get("extracted_fact_types")):
            token = _token(fact_type)
            if token:
                values.add(token)
    return values


def _ratings_present(record: Mapping[str, Any]) -> bool:
    evidence = _mapping(record.get("evidence"))
    return bool(
        _mapping(record.get("ratings"))
        or _mapping(record.get("key_ratings"))
        or _mapping(record.get("specifications"))
        or _mapping(record.get("electrical_characteristics"))
        or _mapping(evidence.get("ratings"))
        or _mapping(evidence.get("electrical_characteristics"))
        or _list(evidence.get("supply_ranges"))
        or _list(evidence.get("battery_ratings"))
        or any(
            marker in token
            for token in _rating_fact_types(record)
            for marker in ("rating", "voltage", "current", "power", "temperature", "electrical_characteristic")
        )
    )


def _ratings_verified(record: Mapping[str, Any]) -> bool:
    return bool(_ratings_present(record) and _official_document_found(record) and _has_durable_evidence(record))


def _interfaces_present(record: Mapping[str, Any]) -> bool:
    evidence = _mapping(record.get("evidence"))
    return bool(
        _list(record.get("interfaces"))
        or _mapping(record.get("interface_contract") or record.get("electrical_interface"))
        or _list(evidence.get("interfaces"))
        or any("interface" in token or token in {"protocol", "connector_labels", "wiring"} for token in _rating_fact_types(record))
    )


def _interfaces_verified(record: Mapping[str, Any]) -> bool:
    return bool(_interfaces_present(record) and _official_document_found(record) and _has_durable_evidence(record))


def _terminal_records(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    evidence = _mapping(record.get("evidence"))
    values: list[dict[str, Any]] = []
    for collection in (
        record.get("verified_physical_terminals"),
        record.get("physical_terminals"),
        evidence.get("package_pins"),
        evidence.get("external_pads"),
        evidence.get("external_connectors"),
        evidence.get("connector_terminals"),
        evidence.get("pinout"),
        evidence.get("module_pins"),
    ):
        for raw in _list(collection):
            if isinstance(raw, Mapping):
                values.append(dict(raw))
    return values


def _terminal_verified(item: Mapping[str, Any]) -> bool:
    status = _token(item.get("verification_status") or item.get("status") or item.get("physical_terminal_status"))
    authority = _token(item.get("authority") or item.get("source_kind") or _mapping(item.get("source")).get("authority"))
    return status in {"document_supported", "deterministically_verified", "user_verified", "verified"} or authority in {
        "manufacturer", "manufacturer_datasheet", "normalized_datasheet_evidence", "user_verified",
    }


def _terminal_state(record: Mapping[str, Any]) -> str:
    terminals = _terminal_records(record)
    if not terminals:
        return ""
    verified_count = sum(1 for item in terminals if _terminal_verified(item))
    if verified_count and verified_count == len(terminals):
        return PartProofState.TERMINALS_VERIFIED.value
    return PartProofState.TERMINALS_PARTIAL.value


def _support_facts_verified(record: Mapping[str, Any]) -> bool:
    if record.get("support_facts_verified") is True:
        return True
    evidence = _mapping(record.get("evidence"))
    if _mapping(record.get("support_requirements")) or _list(record.get("support_requirements")):
        return bool(_official_document_found(record) and _has_durable_evidence(record))
    if _mapping(evidence.get("support_requirements")) or _list(evidence.get("support_requirements")):
        return bool(_official_document_found(record) and _has_durable_evidence(record))
    return any(
        token in {"support_recommendations", "support_requirements", "decoupling", "biasing", "termination", "wiring_recommendations"}
        or token.startswith("support_")
        for token in _rating_fact_types(record)
    )


def identity_fingerprint(record: Mapping[str, Any]) -> str:
    """Fingerprint the selected physical identity, not later evidence enrichment.

    Family/package metadata is frequently discovered *after* an exact MPN/model is
    already selected. Including those fields made a normal evidence refresh look
    like a candidate replacement and incorrectly allowed durable proof state to
    regress (for example OFFICIAL_DOCUMENT_FOUND -> IDENTITY_SELECTED). Only a
    change to the selected exact/orderable identity or manufacturer may reset the
    monotonic proof chain.
    """
    normalized = _mapping(record.get("normalized_identity"))
    payload = {
        "manufacturer": _token(record.get("manufacturer") or normalized.get("manufacturer")),
        "identity": _token(implementation_identity(record)),
    }
    if not payload["identity"]:
        return ""
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:24]


def derive_part_proof_state(record: Mapping[str, Any]) -> str:
    """Return the highest *contiguous* durable proof stage for this exact part.

    Ratings and interface facts are independent evidence dimensions, but the
    persisted state is intentionally ordered. A later dimension cannot make the
    state appear farther advanced while an earlier required dimension is still
    pending. Optional dimensions may be skipped for hardware classes that do not
    require them.
    """
    exact_identity = concrete_exact_identity_record(record)
    if not exact_identity:
        return PartProofState.UNRESOLVED_ROLE.value
    identity = _text(
        exact_identity.get("mpn")
        or exact_identity.get("orderable_variant")
        or exact_identity.get("product_code")
        or exact_identity.get("exact_part")
    )

    selection_status = _token(record.get("selection_status"))
    source_kind = _token(record.get("source_kind"))
    state = (
        PartProofState.IDENTITY_PROPOSED.value
        if selection_status == "proposed" and source_kind in {"model", "unknown"}
        else PartProofState.IDENTITY_SELECTED.value
    )
    if not _manufacturer_verified(record):
        return state
    state = PartProofState.MANUFACTURER_VERIFIED.value
    if not _official_document_found(record):
        return state
    state = PartProofState.OFFICIAL_DOCUMENT_FOUND.value

    proof = _mapping(record.get("implementation_proof")) or build_implementation_proof(record)

    # Typed component contracts already encode which engineering/interface
    # dimensions are required.  Advance the durable state only when those
    # deterministic checks pass; do not infer readiness from the mere presence
    # of a legacy ratings/interface dictionary.
    if _token(proof.get("proof_semantics_version")) == "component_contract_v1":
        statuses = _mapping(proof.get("check_statuses"))
        engineering = [_text(item) for item in _list(proof.get("required_engineering_facts")) if _text(item)]
        interfaces = [_text(item) for item in _list(proof.get("required_interface_facts")) if _text(item)]

        if engineering:
            values = [_token(statuses.get(f"fact:{item}")) for item in engineering]
            if all(value == "pass" for value in values):
                state = PartProofState.RATINGS_VERIFIED.value
            elif any(value == "pass" for value in values):
                return PartProofState.RATINGS_PARTIAL.value
            else:
                return state

        if interfaces:
            values = [_token(statuses.get(f"fact:{item}")) for item in interfaces]
            if all(value == "pass" for value in values):
                state = PartProofState.INTERFACE_VERIFIED.value
            elif any(value == "pass" for value in values):
                partial = PartProofState.INTERFACE_PARTIAL.value
                return partial if proof_state_rank(partial) > proof_state_rank(state) else state
            else:
                return state

        try:
            hard_count = max(0, int(record.get("hard_constraint_count") or 0))
        except (TypeError, ValueError):
            hard_count = 0
        hard_ready = bool(not hard_count or record.get("hard_constraint_pass") is True)
        if proof.get("complete") is not True or not hard_ready:
            return state

        terminal_state = _terminal_state(record)
        if terminal_state and proof_state_rank(terminal_state) > proof_state_rank(state):
            state = terminal_state
        if _support_facts_verified(record) and proof_state_rank(state) >= proof_state_rank(PartProofState.TERMINALS_VERIFIED.value):
            state = PartProofState.SUPPORT_FACTS_VERIFIED.value
        if record.get("part_fully_resolved") is True and proof_state_rank(state) >= proof_state_rank(PartProofState.TERMINALS_VERIFIED.value):
            state = PartProofState.FULLY_RESOLVED.value
        return state

    required = {_token(item) for item in _list(proof.get("required"))}
    unverified = {_token(item) for item in _list(record.get("unverified_constraints"))}
    rating_pending = any(
        any(marker in item for marker in ("voltage", "current", "power", "temperature", "thermal", "rating", "supply"))
        for item in unverified
    )
    interface_pending = any(
        any(marker in item for marker in ("interface", "protocol", "logic", "bus", "channel", "topology"))
        for item in unverified
    )
    ratings_required = "verified_ratings" in required or rating_pending
    interfaces_required = bool(
        {"verified_electrical_interface", "concrete_interface_contract"} & required
    ) or interface_pending

    ratings_present = _ratings_present(record)
    if ratings_present:
        if rating_pending:
            state = PartProofState.RATINGS_PARTIAL.value
        else:
            state = PartProofState.RATINGS_VERIFIED.value if _ratings_verified(record) else PartProofState.RATINGS_PARTIAL.value
    elif ratings_required:
        return state

    # A required rating gap is an earlier stage than interface verification.
    if ratings_required and proof_state_rank(state) < proof_state_rank(PartProofState.RATINGS_VERIFIED.value):
        return state

    interfaces_present = _interfaces_present(record)
    if interfaces_present:
        if interface_pending:
            interface_state = PartProofState.INTERFACE_PARTIAL.value
        else:
            interface_state = PartProofState.INTERFACE_VERIFIED.value if _interfaces_verified(record) else PartProofState.INTERFACE_PARTIAL.value
        if proof_state_rank(interface_state) > proof_state_rank(state):
            state = interface_state
    elif interfaces_required:
        return state

    if interfaces_required and proof_state_rank(state) < proof_state_rank(PartProofState.INTERFACE_VERIFIED.value):
        return state

    # Terminal/support proof belongs downstream of a complete implementation
    # proof and all declared hard electrical constraints. Stale terminal facts
    # cannot leapfrog a newly pending rating/interface obligation.
    try:
        hard_count = max(0, int(record.get("hard_constraint_count") or 0))
    except (TypeError, ValueError):
        hard_count = 0
    hard_ready = bool(not hard_count or record.get("hard_constraint_pass") is True)
    if proof.get("complete") is not True or not hard_ready:
        return state

    terminal_state = _terminal_state(record)
    if terminal_state and proof_state_rank(terminal_state) > proof_state_rank(state):
        state = terminal_state
    if _support_facts_verified(record) and proof_state_rank(state) >= proof_state_rank(PartProofState.TERMINALS_VERIFIED.value):
        state = PartProofState.SUPPORT_FACTS_VERIFIED.value
    if record.get("part_fully_resolved") is True and proof_state_rank(state) >= proof_state_rank(PartProofState.TERMINALS_VERIFIED.value):
        state = PartProofState.FULLY_RESOLVED.value
    return state


def _append_unique_history(history: list[dict[str, Any]], item: Mapping[str, Any]) -> None:
    entry = deepcopy(dict(item))
    signature = (
        _text(entry.get("state")),
        _text(entry.get("proof_state")),
        _text(entry.get("verification_state")),
        _text(entry.get("reason")),
        _text(entry.get("architecture_revision_id")),
        _text(entry.get("identity_fingerprint")),
    )
    for existing in history:
        if (
            _text(existing.get("state")),
            _text(existing.get("proof_state")),
            _text(existing.get("verification_state")),
            _text(existing.get("reason")),
            _text(existing.get("architecture_revision_id")),
            _text(existing.get("identity_fingerprint")),
        ) == signature:
            return
    history.append(entry)


def reconcile_part_resolution_state(
    record: Mapping[str, Any],
    *,
    prior_record: Mapping[str, Any] | None = None,
    architecture_revision_id: str = "",
    wait_state: str = "",
    current_strategy: str = "",
    attempts: Mapping[str, Any] | None = None,
    invalidations: Sequence[Mapping[str, Any]] = (),
    replacement_required: bool = False,
) -> dict[str, Any]:
    """Persist monotonic proof state and explicit invalidation provenance.

    Durable proof/verification does not regress for timeout, request restarts,
    revision churn, or partial retries. Downward movement is permitted only when
    a changed proof dependency is recorded as an auditable invalidation.
    """
    result = deepcopy(dict(record))
    prior = _mapping(prior_record)
    architecture_revision_id = _text(
        architecture_revision_id
        or _mapping(result.get("traceability")).get("architecture_revision_id")
        or result.get("state_architecture_revision_id")
    )
    prior_arch = _text(
        prior.get("state_architecture_revision_id")
        or _mapping(prior.get("traceability")).get("architecture_revision_id")
    )
    old_fingerprint = _text(prior.get("selected_identity_fingerprint") or identity_fingerprint(prior))
    new_fingerprint = identity_fingerprint(result)

    invalidation_log = [deepcopy(dict(item)) for item in _list(prior.get("resolution_invalidations")) if isinstance(item, Mapping)]
    new_invalidations: list[dict[str, Any]] = []
    # Revision/request churn is deliberately *not* an invalidation. Only a
    # changed proof dependency may authorize downward movement.
    for item in [*_dependency_invalidations(prior, result), *[dict(raw) for raw in invalidations if isinstance(raw, Mapping)]]:
        normalized = _normalize_invalidation(item)
        if normalized is None:
            continue
        signature = json.dumps(normalized, sort_keys=True, default=str)
        if any(json.dumps(existing, sort_keys=True, default=str) == signature for existing in new_invalidations):
            continue
        new_invalidations.append(normalized)
        if not any(json.dumps(existing, sort_keys=True, default=str) == signature for existing in invalidation_log):
            invalidation_log.append(normalized)
    reset_allowed = bool(new_invalidations)

    derived = derive_part_proof_state(result)
    prior_proof = _text(prior.get("proof_state") or prior.get("part_resolution_state")).upper()
    if prior_proof in _SPECIAL_STATES:
        prior_proof = _text(prior.get("last_durable_proof_state")).upper()
    if prior_proof not in _PROOF_RANK:
        prior_proof = derive_part_proof_state(prior) if prior else PartProofState.UNRESOLVED_ROLE.value

    if reset_allowed:
        proof_state = derived
    else:
        proof_state = merge_strongest_valid_state(prior_proof, derived)

    # An authoritative hard-constraint contradiction invalidates the dependent
    # ratings/interface proof while preserving identity/manufacturer/document proof.
    # Keep this ceiling active across serialization/reprojection passes while the
    # contradiction itself remains present; otherwise a second reconcile of the
    # same record could silently promote the legacy state again.
    active_hard_invalidations = [
        item for item in invalidation_log
        if _token(item.get("kind")) == "authoritative_hard_constraint_invalidation"
        and _text(item.get("reason"))
    ]
    if result.get("hard_constraint_pass") is False and active_hard_invalidations:
        hard_reason = " ".join(_text(item.get("reason")) for item in active_hard_invalidations).casefold()
        if any(marker in hard_reason for marker in ("voltage", "current", "temperature", "rating", "interface", "package", "topology", "channel")):
            ceiling = PartProofState.OFFICIAL_DOCUMENT_FOUND.value if _official_document_found(result) else PartProofState.MANUFACTURER_VERIFIED.value
            proof_state = merge_strongest_valid_state(
                proof_state, proof_state, invalidation_ceiling=ceiling
            )

    prior_verification = _text(
        prior.get("last_durable_verification_state")
        or prior.get("verification_state")
        or derive_verification_state(prior, legacy_state=prior_proof)
    ).upper()
    derived_verification = derive_verification_state(result, legacy_state=proof_state)
    verification_state = _merge_verification_state(
        prior_verification, derived_verification, reset_allowed=reset_allowed
    )

    normalized_wait = _token(wait_state or result.get("resolution_wait_state"))
    replacement_required = bool(
        replacement_required
        or (
            _token(result.get("part_resolution_state")) == "replacement_required"
            and _token(current_strategy or result.get("current_strategy")) == "compatible_replacement"
            and bool(replacement_authorization_reason(result))
        )
    )
    # Terminal waits are the effective orchestration state *after* bounded
    # automatic selection/evidence work is exhausted. They must outrank the
    # underlying REPLACEMENT_REQUIRED lifecycle marker; otherwise reconciliation
    # immediately converts a freshly persisted external wait back into
    # REPLACEMENT_REQUIRED and the scheduler reopens the same dead lane.
    if normalized_wait == "waiting_for_user_decision":
        effective_state = PartProofState.WAITING_FOR_USER_DECISION.value
    elif normalized_wait == "waiting_for_external_evidence":
        effective_state = PartProofState.WAITING_FOR_EXTERNAL_EVIDENCE.value
    elif replacement_required:
        effective_state = PartProofState.REPLACEMENT_REQUIRED.value
    else:
        effective_state = proof_state

    history = [deepcopy(dict(item)) for item in _list(prior.get("resolution_state_history")) if isinstance(item, Mapping)]
    if not history and prior:
        old_state = _text(prior.get("part_resolution_state") or prior.get("proof_state"))
        if old_state:
            _append_unique_history(history, {
                "state": old_state,
                "reason": "carried_from_prior_revision",
                "architecture_revision_id": prior_arch or architecture_revision_id,
                "identity_fingerprint": old_fingerprint,
                "verification_state": prior_verification,
            })
    _append_unique_history(history, {
        "state": effective_state,
        "proof_state": proof_state,
        "verification_state": verification_state,
        "reason": _text(current_strategy) or "proof_reconciled",
        "architecture_revision_id": architecture_revision_id,
        "identity_fingerprint": new_fingerprint,
    })

    result["part_resolution_state"] = effective_state
    result["proof_state"] = proof_state
    result["last_durable_proof_state"] = proof_state
    result["verification_state"] = verification_state
    result["last_durable_verification_state"] = verification_state
    dependency_snapshot = verification_dependency_snapshot(result)
    # Sparse retries inherit unaffected dependency snapshots they did not
    # re-materialize. Invalidated dependencies (and their downstream evidence)
    # never leak across the invalidation boundary.
    prior_dependency_snapshot = _mapping(prior.get("verification_dependency_snapshot"))
    blocked_snapshot_keys: set[str] = set()
    invalidated_dependencies = {_token(item.get("affected_dependency")) for item in new_invalidations}
    if "selected_identity" in invalidated_dependencies:
        blocked_snapshot_keys.update({"identity", "documents", "facts"})
    if "authoritative_document" in invalidated_dependencies:
        blocked_snapshot_keys.update({"documents", "facts"})
    if "typed_fact" in invalidated_dependencies:
        blocked_snapshot_keys.add("facts")
    if "component_requirement" in invalidated_dependencies:
        blocked_snapshot_keys.add("requirement")
    if "proof_engine_contract" in invalidated_dependencies:
        blocked_snapshot_keys.add("proof_engine_contract")
    for key, value in prior_dependency_snapshot.items():
        if key in blocked_snapshot_keys:
            continue
        if dependency_snapshot.get(key) in (None, "", {}, [], ()):
            dependency_snapshot[key] = deepcopy(value)
    result["verification_dependency_snapshot"] = dependency_snapshot
    result["verification_dependency_fingerprints"] = {
        key: _snapshot_hash(value)
        for key, value in dependency_snapshot.items()
        if value not in (None, "", {}, [], ())
    }
    result["current_strategy"] = _text(current_strategy or result.get("current_strategy"))
    result["resolution_attempts"] = normalize_attempt_counters(attempts if attempts is not None else result.get("resolution_attempts") or prior.get("resolution_attempts"))
    result["resolution_invalidations"] = invalidation_log[-50:]
    result["resolution_state_history"] = history[-100:]
    result["state_architecture_revision_id"] = architecture_revision_id
    result["selected_identity_fingerprint"] = new_fingerprint
    return result


def _component_terminal_status(revision: Mapping[str, Any], component_id: str) -> tuple[bool, bool]:
    summary = _mapping(revision.get("terminal_resolution_summary"))
    missing = {_text(item) for item in _list(summary.get("missing_catalog_component_ids"))}
    incomplete = {_text(item) for item in _list(summary.get("incomplete_catalog_component_ids"))}
    terminals = [
        dict(item) for item in _list(revision.get("physical_terminals"))
        if isinstance(item, Mapping) and _text(item.get("component_id")) == component_id
    ]
    any_terminals = bool(terminals)
    all_verified = bool(any_terminals and component_id not in missing and component_id not in incomplete and all(_terminal_verified(item) for item in terminals))
    return any_terminals, all_verified


def _component_support_verified(revision: Mapping[str, Any], component_id: str) -> bool:
    obligations = [
        dict(item) for item in _list(revision.get("support_obligations"))
        if isinstance(item, Mapping) and component_id in {_text(value) for value in _list(item.get("component_ids"))}
    ]
    if not obligations:
        # No support obligation is a valid not-applicable outcome after the support
        # stage has actually run to a non-pending state.
        return _token(revision.get("support_synthesis_status")) in {"support_resolved", "resolved", "complete"}
    acceptable = {"resolved", "verified", "not_applicable"}
    return all(_token(item.get("status")) in acceptable for item in obligations)


def reconcile_revision_part_states(revision: Mapping[str, Any]) -> dict[str, Any]:
    """Project terminal/support progress back onto each durable SelectedPart."""
    body = deepcopy(dict(revision))
    architecture_revision_id = _text(body.get("architecture_revision_id"))
    selected_parts: list[dict[str, Any]] = []
    for raw in _list(body.get("selected_parts")):
        if not isinstance(raw, Mapping):
            continue
        part = deepcopy(dict(raw))
        component_id = _text(part.get("component_id"))
        any_terminals, terminals_verified = _component_terminal_status(body, component_id)
        if any_terminals:
            part["physical_terminals"] = [
                deepcopy(dict(item)) for item in _list(body.get("physical_terminals"))
                if isinstance(item, Mapping) and _text(item.get("component_id")) == component_id
            ]
        if terminals_verified:
            part["verified_physical_terminals"] = deepcopy(part.get("physical_terminals") or [])
        support_verified = terminals_verified and _component_support_verified(body, component_id)
        if support_verified:
            part["support_facts_verified"] = True
        proof = _mapping(part.get("implementation_proof")) or build_implementation_proof(part)
        try:
            hard_count = max(0, int(part.get("hard_constraint_count") or 0))
        except (TypeError, ValueError):
            hard_count = 0
        hard_ok = bool(not hard_count or part.get("hard_constraint_pass") is True)
        if terminals_verified and support_verified and proof.get("complete") is True and hard_ok:
            part["part_fully_resolved"] = True
        strategy = _text(part.get("current_strategy"))
        if proof.get("complete") is True and hard_ok and not terminals_verified:
            strategy = "terminal_evidence_retrieval"
        elif terminals_verified and not support_verified:
            strategy = "support_fact_resolution"
        elif part.get("part_fully_resolved") is True:
            strategy = "fully_resolved"
        part = reconcile_part_resolution_state(
            part,
            prior_record=part,
            architecture_revision_id=architecture_revision_id,
            wait_state=_text(part.get("resolution_wait_state")),
            current_strategy=strategy,
            attempts=_mapping(part.get("resolution_attempts")),
        )
        selected_parts.append(part)
    if selected_parts:
        body["selected_parts"] = selected_parts
    return body


__all__ = [
    "ATTEMPT_KEYS",
    "PROOF_STATE_ORDER",
    "PROOF_STATE_PREDECESSORS",
    "VERIFICATION_STATE_ORDER",
    "derive_part_proof_state",
    "derive_verification_state",
    "identity_fingerprint",
    "normalize_attempt_counters",
    "proof_state_rank",
    "proof_state_dominates",
    "merge_strongest_valid_state",
    "make_resolution_invalidation",
    "replacement_authorization_reason",
    "replacement_identity_locked",
    "reconcile_part_resolution_state",
    "reconcile_revision_part_states",
    "state_at_least",
    "verification_dependency_fingerprints",
    "verification_dependency_snapshot",
    "verification_state_at_least",
    "verification_state_rank",
]
