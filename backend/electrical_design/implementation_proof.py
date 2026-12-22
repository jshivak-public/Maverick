"""Deterministic, component-class-specific hardware proof evaluation.

New typed records are evaluated through :mod:`hardware_knowledge.proof_contracts`
using provenance-backed FactClaims.  Legacy dict-only records remain supported
through a compatibility evaluator while the runtime migration continues.

No function in this module discovers sources, fetches evidence, extracts facts,
or asks a model to decide proof.  A model-extracted FactClaim may be consumed as
input, but PASS is produced only by deterministic rules over authoritative,
identity-compatible evidence.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any
import re

from hardware_knowledge.adapters import (
    evidence_documents_from_legacy,
    fact_claims_from_legacy,
    part_identity_from_legacy,
)
from hardware_knowledge.facts import fact_claim_from_dict, predicates_for_constraint
from hardware_knowledge.models import (
    ConstraintOperator,
    FactClaim,
    IdentityAuthority,
    IdentityBindingStatus,
    IdentityMode,
    PartIdentity,
    ProofClaim,
    ProofMethod,
    ProofResult,
    ProofStatus,
    SourceAuthority,
    thaw_value,
)
from hardware_knowledge.proof_contracts import (
    ComponentProofClass,
    FactRequirement,
    ProofContract,
    ProofGate,
    classify_component,
    proof_contract_for,
)

from . import implementation_proof_legacy as _legacy

# Compatibility exports used by older tests/callers while migration proceeds.
implementation_identity = _legacy.implementation_identity
_has_ratings = _legacy._has_ratings
_has_interface_contract = _legacy._has_interface_contract
_has_terminal_contract = _legacy._has_terminal_contract
_has_authoritative_evidence = _legacy._has_authoritative_evidence
_official_documentation = _legacy._official_documentation


_TYPED_PROOF_VERSION = "component_contract_v1"
_AUTHORITATIVE_FACT_SOURCES = frozenset({
    SourceAuthority.MANUFACTURER,
    SourceAuthority.STANDARDS_BODY,
    SourceAuthority.AUTHORIZED_DISTRIBUTOR,
    SourceAuthority.APPROVED_REFERENCE,
    SourceAuthority.USER_PROVIDED,
})
_IDENTITY_BINDING_TOKENS = {"exact_product", "product_family_variant", "compatible"}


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
    if isinstance(value, (tuple, set, frozenset)):
        return list(value)
    return [value]


def _typed_proof_applicable(record: Mapping[str, Any]) -> bool:
    """Use strict typed semantics once the new evidence/fact pipeline is present."""
    evidence = _mapping(record.get("evidence"))
    if _list(record.get("fact_claims")) or _list(evidence.get("fact_claims")):
        return True
    if _list(record.get("evidence_documents")) or _list(evidence.get("evidence_documents")):
        return True
    for raw in [*_list(record.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(raw, Mapping):
            continue
        if isinstance(raw.get("evidence_document"), Mapping):
            return True
        if _text(raw.get("evidence_document_id")) and _text(raw.get("raw_storage_reference")):
            return True
    return _text(record.get("proof_semantics_version")) == _TYPED_PROOF_VERSION


def _evidence_records(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    evidence = _mapping(record.get("evidence"))
    output: list[dict[str, Any]] = []
    for raw in [*_list(record.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if isinstance(raw, Mapping):
            output.append(dict(raw))
    return output


def _document_id(raw: Mapping[str, Any]) -> str:
    nested = _mapping(raw.get("evidence_document"))
    return _text(
        raw.get("evidence_document_id")
        or nested.get("document_id")
        or raw.get("document_id")
        or raw.get("evidence_id")
        or raw.get("id")
    )


def _binding_status(raw: Mapping[str, Any]) -> str:
    binding = _mapping(raw.get("evidence_binding") or raw.get("identity_binding_result"))
    return _token(binding.get("status") or raw.get("identity_binding"))


def _compatible_document_ids(record: Mapping[str, Any]) -> set[str]:
    """Return documents separately proven compatible with the selected identity."""
    compatible: set[str] = set()
    evidence = _mapping(record.get("evidence"))
    bindings = [
        *_list(record.get("evidence_identity_bindings")),
        *_list(evidence.get("evidence_identity_bindings")),
        *_list(record.get("evidence_bindings")),
        *_list(evidence.get("evidence_bindings")),
    ]
    for raw in bindings:
        if not isinstance(raw, Mapping):
            continue
        if _token(raw.get("status")) == "compatible" and _text(raw.get("document_id")):
            compatible.add(_text(raw.get("document_id")))

    for raw in _evidence_records(record):
        document_id = _document_id(raw)
        if not document_id:
            continue
        if _binding_status(raw) in _IDENTITY_BINDING_TOKENS:
            compatible.add(document_id)
    return compatible


def _all_fact_claims(record: Mapping[str, Any]) -> tuple[FactClaim, ...]:
    claims: list[FactClaim] = list(fact_claims_from_legacy(record))
    evidence = _mapping(record.get("evidence"))
    seen = {item.fact_id for item in claims}
    for raw in [*_list(record.get("fact_claims")), *_list(evidence.get("fact_claims"))]:
        if not isinstance(raw, Mapping):
            continue
        claim = fact_claim_from_dict(raw)
        if claim is not None and claim.fact_id not in seen:
            claims.append(claim)
            seen.add(claim.fact_id)
    return tuple(claims)


def _authoritative_claims(record: Mapping[str, Any], claims: Sequence[FactClaim]) -> tuple[FactClaim, ...]:
    documents = {item.document_id: item for item in evidence_documents_from_legacy(record)}
    compatible_ids = _compatible_document_ids(record)
    output: list[FactClaim] = []
    for claim in claims:
        document = documents.get(claim.evidence_document_id)
        # Every fact used in proof must resolve to an immutable snapshot.
        if document is None:
            continue
        if claim.source_authority not in _AUTHORITATIVE_FACT_SOURCES:
            continue
        if document.source_authority not in _AUTHORITATIVE_FACT_SOURCES:
            continue
        # Identity binding is a distinct stage. Fetch/parse alone never proves a
        # fact belongs to the selected product.
        if claim.evidence_document_id not in compatible_ids:
            continue
        output.append(claim)
    return tuple(output)


def _identity_from_record(record: Mapping[str, Any]) -> PartIdentity | None:
    return part_identity_from_legacy(record)


def _identity_evidence_bound(record: Mapping[str, Any], identity: PartIdentity | None) -> bool:
    if identity is not None and identity.binding_status is IdentityBindingStatus.EXACT_BOUND:
        minimum = (
            IdentityAuthority.MANUFACTURER_FAMILY_VARIANT
            if identity.mode is IdentityMode.FAMILY_VARIANT
            else IdentityAuthority.AUTHORIZED_DISTRIBUTOR_EXACT
        )
        if identity.authority >= minimum:
            return True
    # Compatibility with durable manufacturer-authored EvidenceRecords that
    # predate explicit IdentityAuthority fields.
    for raw in _evidence_records(record):
        if _token(raw.get("authority")) != "manufacturer":
            continue
        if _binding_status(raw) not in _IDENTITY_BINDING_TOKENS:
            continue
        if not _text(raw.get("content_hash") or _mapping(raw.get("evidence_document")).get("content_hash")):
            continue
        if raw.get("verified_domain") is True or raw.get("document_authorship_verified") is True or isinstance(raw.get("evidence_document"), Mapping):
            return True
    return False


def _identity_checks(record: Mapping[str, Any], contract: ProofContract) -> dict[str, ProofStatus]:
    identity = _identity_from_record(record)
    manufacturer = _text(
        (identity.manufacturer if identity else "")
        or record.get("manufacturer")
        or _mapping(record.get("documentation")).get("manufacturer")
    )
    if identity is not None and identity.binding_status is IdentityBindingStatus.CONFLICT:
        binding = ProofStatus.FAIL
    elif identity is not None and identity.mode in contract.accepted_identity_modes and identity.has_exact_expression:
        binding = ProofStatus.PASS if _identity_evidence_bound(record, identity) else ProofStatus.UNKNOWN
    else:
        binding = ProofStatus.UNKNOWN

    exact_expression = ProofStatus.UNKNOWN
    if identity is not None:
        if identity.binding_status is IdentityBindingStatus.CONFLICT:
            exact_expression = ProofStatus.FAIL
        elif identity.mode in contract.accepted_identity_modes and identity.has_exact_expression:
            exact_expression = ProofStatus.PASS

    return {
        "manufacturer": ProofStatus.PASS if manufacturer else ProofStatus.UNKNOWN,
        "exact_identity": exact_expression,
        "authoritative_identity_binding": binding,
    }


def _facts_by_predicate(claims: Sequence[FactClaim]) -> dict[str, list[FactClaim]]:
    output: dict[str, list[FactClaim]] = {}
    for claim in claims:
        output.setdefault(_token(claim.predicate), []).append(claim)
    return output


def _requirement_status(requirement: FactRequirement, facts: Mapping[str, list[FactClaim]]) -> tuple[ProofStatus, tuple[FactClaim, ...]]:
    groups = [tuple(facts.get(_token(predicate), ())) for predicate in requirement.predicates]
    if requirement.any_of:
        used = tuple(item for group in groups for item in group)
        return (ProofStatus.PASS if used else ProofStatus.UNKNOWN), used
    if all(groups):
        return ProofStatus.PASS, tuple(item for group in groups for item in group)
    return ProofStatus.UNKNOWN, tuple(item for group in groups for item in group)


def _as_number(value: Any) -> float | None:
    try:
        if isinstance(value, bool):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _scalar_matches(actual: Any, operator: ConstraintOperator, expected: Any) -> bool | None:
    actual = thaw_value(actual)
    expected = thaw_value(expected)
    if isinstance(actual, (list, tuple)) and len(actual) == 2:
        low, high = _as_number(actual[0]), _as_number(actual[1])
        target = _as_number(expected)
        if low is not None and high is not None and target is not None:
            if operator in {ConstraintOperator.EQ, ConstraintOperator.IN, ConstraintOperator.COMPATIBLE_WITH}:
                return low <= target <= high
    a_num, e_num = _as_number(actual), _as_number(expected)
    if operator is ConstraintOperator.GTE and a_num is not None and e_num is not None:
        return a_num >= e_num
    if operator is ConstraintOperator.LTE and a_num is not None and e_num is not None:
        return a_num <= e_num
    if operator is ConstraintOperator.NE:
        return actual != expected
    if operator is ConstraintOperator.IN:
        if isinstance(expected, (list, tuple, set, frozenset)):
            return actual in expected
        if isinstance(actual, (list, tuple, set, frozenset)):
            return expected in actual
        return actual == expected
    if operator is ConstraintOperator.CONTAINS:
        if isinstance(actual, (list, tuple, set, frozenset, str)):
            return expected in actual
        return None
    if operator is ConstraintOperator.COMPATIBLE_WITH:
        if isinstance(actual, (list, tuple, set, frozenset)):
            return expected in actual
        if isinstance(expected, (list, tuple, set, frozenset)):
            return actual in expected
        return _text(actual).casefold() == _text(expected).casefold()
    if operator is ConstraintOperator.EQ:
        if a_num is not None and e_num is not None:
            return abs(a_num - e_num) <= max(1e-9, abs(e_num) * 1e-9)
        return _text(actual).casefold() == _text(expected).casefold()
    return None


def _constraint_result(constraint: Any, facts: Mapping[str, list[FactClaim]]) -> tuple[ProofStatus, tuple[FactClaim, ...], tuple[str, ...]]:
    predicates = tuple(predicates_for_constraint(constraint.field, thaw_value(constraint.expected)))
    if not predicates:
        return ProofStatus.UNKNOWN, (), ()

    if _token(constraint.field) == "interfaces":
        expected_interfaces = [_token(item) for item in _list(thaw_value(constraint.expected)) if _token(item)]
        used: list[FactClaim] = []
        statuses: list[ProofStatus] = []
        for interface in expected_interfaces:
            candidate_predicates: tuple[str, ...]
            if interface in {"uart", "usart"}:
                candidate_predicates = ("uart_supported", "uart_count")
            elif interface == "spi":
                candidate_predicates = ("spi_supported",)
            elif interface in {"can", "can_fd", "fdcan"}:
                candidate_predicates = ("can_supported",)
            elif interface in {"i2c", "iic", "smbus"}:
                candidate_predicates = ("i2c_supported",)
            elif interface == "usb":
                candidate_predicates = ("usb_supported",)
            else:
                statuses.append(ProofStatus.UNKNOWN)
                continue
            claims = [claim for predicate in candidate_predicates for claim in facts.get(predicate, ())]
            used.extend(claims)
            if not claims:
                statuses.append(ProofStatus.UNKNOWN)
                continue
            supported: list[bool] = []
            for claim in claims:
                value = thaw_value(claim.value)
                if claim.predicate == "uart_count":
                    numeric = _as_number(value)
                    if numeric is not None:
                        supported.append(numeric >= 1)
                elif isinstance(value, bool):
                    supported.append(value)
                else:
                    supported.append(_token(value) not in {"", "false", "no", "unsupported", "none", "0"})
            if any(supported):
                statuses.append(ProofStatus.PASS)
            elif supported:
                statuses.append(ProofStatus.FAIL)
            else:
                statuses.append(ProofStatus.UNKNOWN)
        return _aggregate(statuses), tuple(used), predicates

    # Range compatibility such as supply_voltage_v requires both bounds when
    # those two predicates are requested.
    tokens = {_token(item) for item in predicates}
    min_tokens = [item for item in tokens if item.endswith("_min_v")]
    max_tokens = [item for item in tokens if item.endswith("_max_v")]
    if min_tokens and max_tokens and len(predicates) >= 2:
        min_claims = [item for token in min_tokens for item in facts.get(token, ())]
        max_claims = [item for token in max_tokens for item in facts.get(token, ())]
        if not min_claims or not max_claims:
            return ProofStatus.UNKNOWN, tuple((*min_claims, *max_claims)), predicates
        target = _as_number(thaw_value(constraint.expected))
        mins = [_as_number(thaw_value(item.value)) for item in min_claims]
        maxs = [_as_number(thaw_value(item.value)) for item in max_claims]
        mins = [item for item in mins if item is not None]
        maxs = [item for item in maxs if item is not None]
        if target is None or not mins or not maxs:
            return ProofStatus.UNKNOWN, tuple((*min_claims, *max_claims)), predicates
        return (
            ProofStatus.PASS if min(mins) <= target <= max(maxs) else ProofStatus.FAIL,
            tuple((*min_claims, *max_claims)),
            predicates,
        )

    used: list[FactClaim] = []
    outcomes: list[bool] = []
    for predicate in predicates:
        for claim in facts.get(_token(predicate), ()):
            used.append(claim)
            outcome = _scalar_matches(thaw_value(claim.value), constraint.operator, thaw_value(constraint.expected))
            if outcome is not None:
                outcomes.append(outcome)
    if not outcomes:
        return ProofStatus.UNKNOWN, tuple(used), predicates
    # A single authoritative fact proving compatibility is enough to PASS. If
    # every authoritative fact contradicts the requirement, the result is FAIL.
    return (ProofStatus.PASS if any(outcomes) else ProofStatus.FAIL), tuple(used), predicates


def _component_requirement(record: Mapping[str, Any]):
    nested = _mapping(record.get("component_requirement") or record.get("selection_requirement_contract"))
    if not nested:
        return None
    try:
        from hardware_knowledge.adapters import component_requirement_from_legacy
        probe = deepcopy(dict(record))
        probe.update({key: value for key, value in nested.items() if key not in probe})
        probe["component_requirement"] = nested
        return component_requirement_from_legacy(probe)
    except Exception:
        return None


def _serialize_result(result: ProofResult) -> dict[str, Any]:
    return {
        "claim_id": result.claim.claim_id,
        "proof_requirement_id": result.claim.proof_requirement_id,
        "subject_id": result.claim.subject_id,
        "predicate": result.claim.predicate,
        "fact_claim_ids": list(result.claim.fact_claim_ids),
        "evaluation_method": result.claim.evaluation_method.value,
        "status": result.status.value,
        "reason": result.reason,
        "evaluated_at": result.evaluated_at,
    }


def _proof_result(
    *, requirement_id: str, subject_id: str, predicate: str, status: ProofStatus,
    facts: Sequence[FactClaim], reason: str = "",
) -> ProofResult | None:
    ids = tuple(dict.fromkeys(item.fact_id for item in facts if item.fact_id))
    if not ids:
        return None
    claim = ProofClaim(
        claim_id=f"proof:{subject_id}:{requirement_id}",
        proof_requirement_id=requirement_id,
        subject_id=subject_id,
        predicate=predicate,
        fact_claim_ids=ids,
        evaluation_method=ProofMethod.DETERMINISTIC_RULE,
    )
    return ProofResult(claim=claim, status=status, reason=reason)


def _aggregate(statuses: Sequence[ProofStatus]) -> ProofStatus:
    if any(item is ProofStatus.FAIL for item in statuses):
        return ProofStatus.FAIL
    if statuses and all(item is ProofStatus.PASS for item in statuses):
        return ProofStatus.PASS
    return ProofStatus.UNKNOWN


def evaluate_component_proof(record: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate the typed class contract without any legacy proof shortcuts."""
    contract = proof_contract_for(record)
    component_class = contract.component_class
    identity = _identity_from_record(record)
    all_claims = _all_fact_claims(record)
    authoritative_claims = _authoritative_claims(record, all_claims)
    facts = _facts_by_predicate(authoritative_claims)
    subject_id = _text(record.get("component_id") or record.get("id") or record.get("part_id")) or "selected_part"

    checks: dict[str, ProofStatus] = {}
    check_facts: dict[str, tuple[FactClaim, ...]] = {}
    check_predicates: dict[str, tuple[str, ...]] = {}

    identity_checks = _identity_checks(record, contract)
    checks.update({f"identity:{key}": value for key, value in identity_checks.items()})

    requirements_by_id = {item.requirement_id: item for item in contract.fact_requirements}
    for requirement in contract.fact_requirements:
        status, used = _requirement_status(requirement, facts)
        key = f"fact:{requirement.requirement_id}"
        checks[key] = status
        check_facts[key] = used
        check_predicates[key] = requirement.predicates

    component_requirement = _component_requirement(record)
    dynamic_constraint_ids: list[str] = []
    if component_requirement is not None:
        for constraint in component_requirement.hard_constraints:
            mapped_predicates = tuple(predicates_for_constraint(constraint.field, thaw_value(constraint.expected)))
            # Selection/architecture metadata such as implementation_type is not
            # an evidence fact. It is enforced by class/selection logic rather
            # than converted into a permanent UNKNOWN proof blocker.
            if not mapped_predicates:
                continue
            key = f"constraint:{constraint.constraint_id}"
            status, used, predicates = _constraint_result(constraint, facts)
            checks[key] = status
            check_facts[key] = used
            check_predicates[key] = predicates
            dynamic_constraint_ids.append(key)

    # Explicit authoritative selection contradiction remains a deterministic
    # failure signal while old constraint evaluators migrate to FactClaims.
    if record.get("hard_constraint_pass") is False and not dynamic_constraint_ids:
        checks["constraint:legacy_hard_constraints"] = ProofStatus.FAIL
        dynamic_constraint_ids.append("constraint:legacy_hard_constraints")

    gates: dict[str, dict[str, Any]] = {}
    for gate_contract in contract.gates:
        gate_keys = [f"identity:{item}" for item in gate_contract.identity_claims]
        gate_keys.extend(f"fact:{item}" for item in gate_contract.fact_requirement_ids)
        if gate_contract.gate is not ProofGate.IDENTITY_READY:
            gate_keys.extend(dynamic_constraint_ids)
        gate_statuses = [checks.get(key, ProofStatus.UNKNOWN) for key in gate_keys]
        status = _aggregate(gate_statuses)
        gates[gate_contract.gate.value] = {
            "status": status.value,
            "required": gate_keys,
            "missing": [key for key in gate_keys if checks.get(key, ProofStatus.UNKNOWN) is ProofStatus.UNKNOWN],
            "failed": [key for key in gate_keys if checks.get(key) is ProofStatus.FAIL],
        }

    proof_results: list[dict[str, Any]] = []
    for key, status in checks.items():
        if key.startswith("identity:"):
            continue
        used = check_facts.get(key, ())
        result = _proof_result(
            requirement_id=key,
            subject_id=subject_id,
            predicate="|".join(check_predicates.get(key, (key,))),
            status=status,
            facts=used,
            reason="Deterministic evaluation of authoritative provenance-backed facts.",
        )
        if result is not None:
            proof_results.append(_serialize_result(result))

    bom_gate = gates[ProofGate.BOM_VERIFICATION_READY.value]
    schematic_gate = gates[ProofGate.SCHEMATIC_CONTRACT_READY.value]
    missing_fact_predicates: list[str] = []
    failed_fact_predicates: list[str] = []
    for key, status in checks.items():
        if not key.startswith(("fact:", "constraint:")):
            continue
        target = missing_fact_predicates if status is ProofStatus.UNKNOWN else failed_fact_predicates if status is ProofStatus.FAIL else None
        if target is not None:
            target.extend(check_predicates.get(key, ()))

    identity_text = ""
    if identity is not None:
        identity_text = identity.exact_identifier or identity.product_family or identity.display_name

    rendered_checks = {key: ("pass" if value is ProofStatus.PASS else "fail" if value is ProofStatus.FAIL else "pending") for key, value in checks.items()}
    documents = {item.document_id: item for item in evidence_documents_from_legacy(record)}
    compatible_ids = _compatible_document_ids(record)
    authoritative_document = any(
        doc_id in compatible_ids and document.source_authority in _AUTHORITATIVE_FACT_SOURCES
        for doc_id, document in documents.items()
    )
    identity_pass = identity_checks.get("exact_identity") is ProofStatus.PASS
    binding_pass = identity_checks.get("authoritative_identity_binding") is ProofStatus.PASS
    manufacturer_pass = identity_checks.get("manufacturer") is ProofStatus.PASS
    engineering_checks = [checks.get(f"fact:{item.requirement_id}", ProofStatus.UNKNOWN) for item in contract.required_engineering_facts]
    interface_checks = [checks.get(f"fact:{item.requirement_id}", ProofStatus.UNKNOWN) for item in contract.required_interface_facts]
    package_status = next((checks.get(f"fact:{item.requirement_id}") for item in contract.fact_requirements if "package" in item.requirement_id), None)
    # Compatibility aliases keep older consumers/tests working without making
    # these universal names part of the new gate contract.
    rendered_checks.update({
        "manufacturer": "pass" if manufacturer_pass else "pending",
        "mpn": "pass" if identity is not None and identity.mode is IdentityMode.EXACT_MPN and identity.has_exact_expression else "pending",
        "exact_product_identity": "pass" if identity_pass else "pending",
        "stable_product_identity": "pass" if identity_pass else "pending",
        "stable_identity": "pass" if identity_pass else "pending",
        "official_manufacturer_documentation": "pass" if authoritative_document else "pending",
        "datasheet_or_official_documentation": "pass" if authoritative_document else "pending",
        "authoritative_electrical_source": "pass" if authoritative_document else "pending",
        "evidence": "pass" if authoritative_document else "pending",
        "verified_ratings": "pass" if engineering_checks and all(item is ProofStatus.PASS for item in engineering_checks) else "pending",
        "verified_electrical_interface": "pass" if interface_checks and all(item is ProofStatus.PASS for item in interface_checks) else "pending",
        "package": "pass" if package_status is ProofStatus.PASS else "pending",
    })

    return {
        "proof_semantics_version": _TYPED_PROOF_VERSION,
        "component_proof_class": component_class.value,
        "implementation_level": _token(record.get("implementation_level") or record.get("implementation_class")),
        "identity": identity_text or implementation_identity(record),
        "identity_mode": identity.mode.value if identity is not None else "",
        "accepted_identity_modes": [item.value for item in contract.accepted_identity_modes],
        "required_identity_claims": list(contract.required_identity_claims),
        "required_engineering_facts": [item.requirement_id for item in contract.required_engineering_facts],
        "required_interface_facts": [item.requirement_id for item in contract.required_interface_facts],
        "required_terminal_facts": [item.requirement_id for item in contract.required_terminal_facts],
        "required_bom_facts": [item.requirement_id for item in contract.required_bom_facts],
        "checks": rendered_checks,
        "check_statuses": {key: value.value for key, value in checks.items()},
        "gates": gates,
        "proof_results": proof_results,
        "missing_fact_predicates": list(dict.fromkeys(item for item in missing_fact_predicates if item)),
        "failed_fact_predicates": list(dict.fromkeys(item for item in failed_fact_predicates if item)),
        "authoritative_fact_count": len(authoritative_claims),
        "fact_claim_count": len(all_claims),
        # Compatibility: implementation proof historically meant part/BOM proof,
        # before terminals/support.  Preserve that meaning while exposing all five
        # explicit gates above.
        "complete": bom_gate["status"] == ProofStatus.PASS.value,
        "status": bom_gate["status"],
        "required": list(bom_gate["required"]),
        "missing": list(bom_gate["missing"]),
        "failed": list(bom_gate["failed"]),
        "schematic_complete": schematic_gate["status"] == ProofStatus.PASS.value,
    }


def _augment_legacy(record: Mapping[str, Any], proof: Mapping[str, Any], *, schematic: bool = False) -> dict[str, Any]:
    output = deepcopy(dict(proof))
    contract = proof_contract_for(record)
    status = ProofStatus.PASS if output.get("complete") is True else ProofStatus.FAIL if record.get("hard_constraint_pass") is False else ProofStatus.UNKNOWN
    gate_name = ProofGate.SCHEMATIC_CONTRACT_READY if schematic else ProofGate.BOM_VERIFICATION_READY
    output.setdefault("proof_semantics_version", "legacy_compatibility")
    output.setdefault("component_proof_class", contract.component_class.value)
    output.setdefault("accepted_identity_modes", [item.value for item in contract.accepted_identity_modes])
    output.setdefault("status", status.value)
    output.setdefault("gates", {})
    output["gates"].setdefault(gate_name.value, {
        "status": status.value,
        "required": list(output.get("required") or []),
        "missing": list(output.get("missing") or []),
        "failed": ["hard_constraints"] if status is ProofStatus.FAIL else [],
    })
    return output


def build_implementation_proof(record: Mapping[str, Any]) -> dict[str, Any]:
    if _typed_proof_applicable(record):
        return evaluate_component_proof(record)
    return _augment_legacy(record, _legacy.build_implementation_proof(record), schematic=False)


def build_schematic_readiness_proof(record: Mapping[str, Any]) -> dict[str, Any]:
    if _typed_proof_applicable(record):
        proof = evaluate_component_proof(record)
        gate = _mapping(_mapping(proof.get("gates")).get(ProofGate.SCHEMATIC_CONTRACT_READY.value))
        return {
            **proof,
            "scope": "schematic_electrical_contract",
            "complete": gate.get("status") == ProofStatus.PASS.value,
            "status": _text(gate.get("status") or ProofStatus.UNKNOWN.value),
            "required": list(gate.get("required") or []),
            "missing": list(gate.get("missing") or []),
            "failed": list(gate.get("failed") or []),
        }
    return _augment_legacy(record, _legacy.build_schematic_readiness_proof(record), schematic=True)


__all__ = [
    "build_implementation_proof",
    "build_schematic_readiness_proof",
    "evaluate_component_proof",
    "implementation_identity",
    "_has_ratings",
]
