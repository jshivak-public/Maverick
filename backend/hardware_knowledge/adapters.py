"""Compatibility adapters between Maverick's legacy dicts and typed knowledge.

Adapters are deliberately conservative.  They preserve unknown legacy fields on
round-trip, never infer an MPN from display prose, and never promote a discovered
identity to a :class:`VerifiedPart` without document-backed facts and passing
proof results.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from typing import Any, Iterable, Mapping, Sequence

from .models import (
    CandidatePart,
    ComponentRequirement,
    ConstraintOperator,
    EvidenceDocument,
    EvidenceSource,
    FactClaim,
    FactMethod,
    HardConstraint,
    IdentityAuthority,
    IdentityBindingStatus,
    IdentityMode,
    PartIdentity,
    PreferredCandidate,
    ProofClaim,
    ProofMethod,
    ProofRequirement,
    ProofResult,
    ProofStatus,
    SelectionPolicy,
    SoftConstraint,
    SourceAttempt,
    SourceAttemptStatus,
    SourceAuthority,
    VerifiedPart,
    thaw_value,
)
from .sources import (
    canonical_attempt_status,
    legacy_status as source_legacy_status,
    rank_sources,
    source_from_legacy,
    source_to_legacy,
)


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


def _stable_id(prefix: str, *parts: Any) -> str:
    payload = json.dumps([_text(item) for item in parts], separators=(",", ":"), ensure_ascii=False)
    return f"{prefix}_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:20]}"


def _dedupe_text(values: Iterable[Any]) -> tuple[str, ...]:
    output: list[str] = []
    for value in values:
        text = _text(value)
        if text and text not in output:
            output.append(text)
    return tuple(output)


def _identity_source(record: Mapping[str, Any]) -> dict[str, Any]:
    """Merge typed legacy identity wrappers without invoking heuristic MPN inference."""
    source = deepcopy(dict(record or {}))
    selected = _mapping(source.get("selected_exact_identity"))
    normalized = _mapping(source.get("normalized_identity") or source.get("part_identity"))
    merged = dict(normalized)
    merged.update({key: value for key, value in selected.items() if value not in (None, "", [], {})})
    merged.update({key: value for key, value in source.items() if value not in (None, "", [], {})})
    return merged


def _identity_enum(enum_type, raw: Any, default):
    if isinstance(raw, enum_type):
        return raw
    text = _text(raw)
    if not text:
        return default
    try:
        return enum_type[text.upper()]
    except KeyError:
        try:
            return enum_type(text.upper())
        except (TypeError, ValueError):
            return default


def part_identity_from_legacy(record: Mapping[str, Any]) -> PartIdentity | None:
    """Map existing identity fields without fabricating an MPN.

    This adapter consumes already-present identity metadata. Authority inference
    from provider/evidence semantics belongs to :mod:`product_identity`; keeping
    that inference out of this generic adapter prevents hidden network/source
    policy from leaking into the domain model.
    """
    source = _identity_source(record)
    documentation = _mapping(source.get("documentation"))
    manufacturer = _text(source.get("manufacturer") or documentation.get("manufacturer"))
    canonical_manufacturer = _text(source.get("canonical_manufacturer") or manufacturer)
    package_variant = _text(source.get("package_variant") or source.get("package") or documentation.get("package"))
    display_name = _text(
        source.get("display_description")
        or source.get("exact_part")
        or source.get("product_name")
        or source.get("commercial_product_name")
        or source.get("name")
    )
    binding_status = _identity_enum(
        IdentityBindingStatus,
        source.get("identity_binding_status") or source.get("binding_status"),
        IdentityBindingStatus.UNANCHORED,
    )
    authority = _identity_enum(
        IdentityAuthority,
        source.get("identity_authority") or source.get("authority_level"),
        IdentityAuthority.UNKNOWN,
    )
    aliases = _dedupe_text(_list(source.get("identity_aliases") or source.get("aliases")))
    evidence_refs = _dedupe_text(
        [
            *_list(source.get("identity_evidence_refs")),
            *_list(source.get("evidence_ids")),
        ]
    )
    explicit_mode = _identity_enum(IdentityMode, source.get("identity_mode") or source.get("mode"), None)

    mpn = _text(source.get("mpn") or source.get("manufacturer_part_number"))
    manufacturer_product_number = _text(
        source.get("manufacturer_product_number")
        or source.get("product_code")
        or source.get("model_number")
    )
    family = _text(source.get("product_family") or source.get("family"))
    variant_attributes = _mapping(source.get("variant_attributes") or source.get("variant"))
    orderable_variant = _text(source.get("orderable_variant"))
    if not variant_attributes and orderable_variant and family:
        variant_attributes = {"variant": orderable_variant}
    ordering_code = _text(source.get("ordering_code") or source.get("ordering_table_code"))
    catalog_sku = _text(source.get("catalog_sku") or source.get("catalog_number"))

    mode = explicit_mode
    if mode is None:
        if mpn:
            mode = IdentityMode.EXACT_MPN
        elif family and ordering_code:
            mode = IdentityMode.ORDERING_TABLE
        elif family:
            mode = IdentityMode.FAMILY_VARIANT
        elif manufacturer and manufacturer_product_number:
            mode = IdentityMode.MANUFACTURER_PRODUCT_NUMBER
        elif catalog_sku:
            mode = IdentityMode.CATALOG_SKU
        elif manufacturer and display_name:
            mode = IdentityMode.MANUFACTURER_PRODUCT_NAME
        else:
            return None

    # A typed mode owns its identity fields. Legacy wrappers sometimes retain
    # stale siblings from an earlier representation; do not carry those across
    # the typed boundary as simultaneous identities.
    if mode is IdentityMode.EXACT_MPN:
        manufacturer_product_number = ordering_code = catalog_sku = ""
    elif mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER:
        mpn = ordering_code = catalog_sku = ""
    elif mode is IdentityMode.FAMILY_VARIANT:
        mpn = manufacturer_product_number = ordering_code = catalog_sku = ""
    elif mode is IdentityMode.ORDERING_TABLE:
        mpn = manufacturer_product_number = catalog_sku = ""
    elif mode is IdentityMode.CATALOG_SKU:
        mpn = manufacturer_product_number = ordering_code = ""
    elif mode is IdentityMode.MANUFACTURER_PRODUCT_NAME:
        mpn = manufacturer_product_number = ordering_code = catalog_sku = ""

    try:
        return PartIdentity(
            mode=mode,
            manufacturer=manufacturer,
            canonical_manufacturer=canonical_manufacturer,
            mpn=mpn,
            manufacturer_product_number=manufacturer_product_number,
            product_family=family,
            variant_attributes=variant_attributes,
            ordering_code=ordering_code,
            catalog_sku=catalog_sku,
            aliases=aliases,
            binding_status=binding_status,
            authority=authority,
            identity_evidence_refs=evidence_refs,
            package_variant=package_variant,
            display_name=display_name,
        )
    except ValueError:
        return None


def part_identity_to_legacy(identity: PartIdentity) -> dict[str, Any]:
    """Serialize typed identity into legacy fields without inventing an MPN."""
    output: dict[str, Any] = {
        "identity_mode": identity.mode.value,
        "identity_binding_status": identity.binding_status.value,
        "identity_authority": identity.authority.name,
    }
    if identity.manufacturer:
        output["manufacturer"] = identity.manufacturer
    if identity.canonical_manufacturer:
        output["canonical_manufacturer"] = identity.canonical_manufacturer
    if identity.aliases:
        output["identity_aliases"] = list(identity.aliases)
    if identity.identity_evidence_refs:
        output["identity_evidence_refs"] = list(identity.identity_evidence_refs)
    if identity.package_variant:
        output["package_variant"] = identity.package_variant
    if identity.display_name:
        output["exact_part"] = identity.display_name

    if identity.mode is IdentityMode.EXACT_MPN:
        output["mpn"] = identity.mpn
        output.setdefault("orderable_variant", identity.mpn)
        output.setdefault("exact_part", identity.mpn)
    elif identity.mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER:
        output["manufacturer_product_number"] = identity.manufacturer_product_number
        output["product_code"] = identity.manufacturer_product_number
        output.setdefault("exact_part", identity.manufacturer_product_number)
    elif identity.mode is IdentityMode.FAMILY_VARIANT:
        output["product_family"] = identity.product_family
        if identity.variant_mapping:
            output["variant_attributes"] = identity.variant_mapping
            if set(identity.variant_mapping) == {"variant"}:
                output["orderable_variant"] = _text(identity.variant_mapping.get("variant"))
        output.setdefault("exact_part", identity.display_name or identity.product_family)
    elif identity.mode is IdentityMode.ORDERING_TABLE:
        output["product_family"] = identity.product_family
        output["ordering_code"] = identity.ordering_code
        output["orderable_variant"] = identity.ordering_code
        if identity.variant_mapping:
            output["variant_attributes"] = identity.variant_mapping
        output.setdefault("exact_part", identity.display_name or identity.ordering_code)
    elif identity.mode is IdentityMode.CATALOG_SKU:
        output["catalog_sku"] = identity.catalog_sku
        output.setdefault("exact_part", identity.display_name or identity.catalog_sku)
    elif identity.mode is IdentityMode.MANUFACTURER_PRODUCT_NAME:
        output["exact_part"] = identity.display_name
    return output


def _constraint_operator(field_name: str) -> ConstraintOperator:
    token = _token(field_name)
    if token.startswith("min_") or token.startswith("minimum_"):
        return ConstraintOperator.GTE
    if token.startswith("max_") or token.startswith("maximum_"):
        return ConstraintOperator.LTE
    if token.startswith("allowed_"):
        return ConstraintOperator.IN
    if "compatib" in token:
        return ConstraintOperator.COMPATIBLE_WITH
    return ConstraintOperator.EQ


def _constraint_unit(field_name: str) -> str:
    token = _token(field_name)
    for suffix, unit in (
        ("_mv", "mV"), ("_v", "V"), ("_ma", "mA"), ("_a", "A"),
        ("_mw", "mW"), ("_w", "W"), ("_mah", "mAh"), ("_ah", "Ah"),
        ("_khz", "kHz"), ("_mhz", "MHz"), ("_hz", "Hz"),
    ):
        if token.endswith(suffix):
            return unit
    return ""


def _selection_policy(value: Any, default: SelectionPolicy = SelectionPolicy.REQUIREMENT_ONLY) -> SelectionPolicy:
    if isinstance(value, SelectionPolicy):
        return value
    token = _text(value).upper().replace("-", "_").replace(" ", "_")
    aliases = {
        "OPEN": SelectionPolicy.REQUIREMENT_ONLY,
        "REQUIREMENT": SelectionPolicy.REQUIREMENT_ONLY,
        "REQUIREMENT_ONLY": SelectionPolicy.REQUIREMENT_ONLY,
        "PREFERRED": SelectionPolicy.PREFERRED_WITH_FALLBACK,
        "REFERENCE_PREFERRED": SelectionPolicy.PREFERRED_WITH_FALLBACK,
        "PREFERRED_WITH_FALLBACK": SelectionPolicy.PREFERRED_WITH_FALLBACK,
        "EXACT": SelectionPolicy.EXACT_REQUIRED,
        "LOCKED": SelectionPolicy.EXACT_REQUIRED,
        "EXACT_REQUIRED": SelectionPolicy.EXACT_REQUIRED,
    }
    return aliases.get(token, default)


def _component_requirement_mapping(component: Mapping[str, Any]) -> dict[str, Any]:
    value = component.get("component_requirement") or component.get("selection_requirement_contract")
    return deepcopy(dict(value)) if isinstance(value, Mapping) else {}


def _explicit_soft_constraints(component: Mapping[str, Any], contract: Mapping[str, Any] | None = None) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for key in ("soft_constraints", "selection_preferences", "preferences", "preferred_constraints"):
        output.update(_mapping(component.get(key)))
    nested = _mapping(contract)
    raw = nested.get("soft_constraints")
    if isinstance(raw, Mapping):
        output.update(dict(raw))
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, Mapping) and _text(item.get("field")):
                output[_text(item.get("field"))] = item.get("preference")
    return output


def _proof_requirement_records(component: Mapping[str, Any], contract: Mapping[str, Any] | None = None) -> list[ProofRequirement]:
    nested = _mapping(contract)
    raw_values = _list(
        nested.get("required_proof")
        or nested.get("proof_requirements")
        or component.get("proof_requirements")
        or component.get("verification_requirements")
        or component.get("required_evidence")
    )
    output: list[ProofRequirement] = []
    for index, raw in enumerate(raw_values):
        if isinstance(raw, Mapping):
            proof_type = _text(raw.get("proof_type") or raw.get("type") or raw.get("name") or raw.get("id"))
            description = _text(raw.get("description") or raw.get("reason"))
            fact_types = _dedupe_text(_list(raw.get("required_fact_types") or raw.get("fact_types")))
            mandatory = raw.get("mandatory") is not False
            requirement_id = _text(raw.get("requirement_id") or raw.get("id"))
        else:
            proof_type = _text(raw)
            description = ""
            fact_types = ()
            mandatory = True
            requirement_id = ""
        if not proof_type:
            continue
        output.append(ProofRequirement(
            requirement_id=requirement_id or _stable_id("proof_req", _text(component.get("id")), proof_type, index),
            proof_type=proof_type,
            description=description,
            required_fact_types=fact_types,
            mandatory=mandatory,
        ))
    return output


def _preferred_candidate_records(component: Mapping[str, Any], contract: Mapping[str, Any] | None = None) -> list[PreferredCandidate]:
    output: list[PreferredCandidate] = []
    component_id = _text(component.get("id")) or "component"
    nested = _mapping(contract)
    policy = _selection_policy(nested.get("selection_policy") or component.get("selection_policy"))

    def append_candidate(raw: Mapping[str, Any], index: int, rationale_default: str, *, force_locked: bool = False) -> None:
        identity_raw = raw.get("identity") if isinstance(raw.get("identity"), Mapping) else raw
        identity = part_identity_from_legacy(identity_raw)
        label = _text(raw.get("label") or raw.get("name") or raw.get("exact_part") or raw.get("model") or raw.get("mpn"))
        candidate_id = _text(raw.get("candidate_id") or raw.get("id")) or _stable_id(
            "preferred", component_id, index, label, identity.canonical_key if identity else ""
        )
        locked = bool(force_locked or raw.get("locked") is True or raw.get("required") is True)
        candidate = PreferredCandidate(
            candidate_id=candidate_id,
            identity=identity,
            label=label or (identity.display_name if identity else ""),
            rationale=_text(raw.get("selection_reason") or raw.get("rationale") or raw.get("source") or rationale_default),
            locked=locked,
        )
        signature = (candidate.identity.canonical_key if candidate.identity else "", candidate.label.casefold(), candidate.locked)
        if not any((item.identity.canonical_key if item.identity else "", item.label.casefold(), item.locked) == signature for item in output):
            output.append(candidate)

    raw_preferred = nested.get("preferred_candidates") or component.get("preferred_candidates")
    explicit_preferred = [raw for raw in _list(raw_preferred) if isinstance(raw, Mapping)]
    for index, raw in enumerate(explicit_preferred):
        append_candidate(raw, index, "architecture_preference", force_locked=policy is SelectionPolicy.EXACT_REQUIRED)

    # When the new contract explicitly supplies preferred candidates it is the
    # authority boundary.  Do not reinterpret the legacy ``exact_part`` display
    # field as an additional candidate and accidentally reintroduce the old
    # architecture-is-selection coupling. Legacy payloads without the contract
    # still get their exact identity adapted as before.
    if not explicit_preferred:
        exact_identity = part_identity_from_legacy(component)
        if exact_identity is not None:
            append_candidate(
                {**part_identity_to_legacy(exact_identity), "label": exact_identity.display_name},
                len(output),
                "legacy_architecture_identity",
                force_locked=bool(
                    policy is SelectionPolicy.EXACT_REQUIRED
                    or component.get("user_locked_identity") is True
                    or component.get("identity_locked") is True
                ),
            )

    for index, raw in enumerate(_list(component.get("part_candidates") or component.get("implementation_candidates")), start=len(output)):
        if isinstance(raw, Mapping):
            append_candidate(raw, index, "legacy_candidate")
    return output


def _typed_hard_constraints(
    component: Mapping[str, Any],
    contract: Mapping[str, Any],
    component_id: str,
    constraints: Mapping[str, Any],
) -> tuple[HardConstraint, ...]:
    raw = contract.get("hard_constraints")
    if isinstance(raw, list):
        output: list[HardConstraint] = []
        represented: set[str] = set()
        for index, item in enumerate(raw):
            if not isinstance(item, Mapping):
                continue
            field_name = _text(item.get("field"))
            if not field_name:
                continue
            operator = _identity_enum(
                ConstraintOperator,
                item.get("operator"),
                _constraint_operator(field_name),
            )
            expected = item.get("expected")
            output.append(HardConstraint(
                constraint_id=_text(item.get("constraint_id") or item.get("id")) or _stable_id("hard", component_id, field_name, index),
                field=field_name,
                operator=operator,
                expected=expected,
                unit=_text(item.get("unit")) or _constraint_unit(field_name),
                source_path=_text(item.get("source_path")) or f"component_requirement.hard_constraints.{field_name}",
            ))
            represented.add(field_name)
        for key, value in sorted(constraints.items()):
            if key in represented or value in (None, "", [], {}):
                continue
            output.append(HardConstraint(
                constraint_id=_stable_id("hard", component_id, key),
                field=_text(key),
                operator=_constraint_operator(key),
                expected=value,
                unit=_constraint_unit(key),
                source_path=f"component.{key}",
            ))
        return tuple(output)
    return tuple(
        HardConstraint(
            constraint_id=_stable_id("hard", component_id, key),
            field=_text(key),
            operator=_constraint_operator(key),
            expected=value,
            unit=_constraint_unit(key),
            source_path=f"component.{key}",
        )
        for key, value in sorted(constraints.items())
        if value not in (None, "", [], {})
    )


def component_requirement_from_legacy(
    component: Mapping[str, Any],
    *,
    use_runtime_constraint_normalizer: bool = True,
) -> ComponentRequirement:
    """Adapt architecture/runtime dicts into the requirement-first boundary.

    An explicit nested ``component_requirement`` contract outranks compatibility
    prose. Legacy exact identities are retained as preferred candidates rather
    than being treated as mandatory unless a lock/exact policy says otherwise.
    """
    source = deepcopy(dict(component or {}))
    contract = _component_requirement_mapping(source)
    component_id = _text(contract.get("component_id") or source.get("id") or source.get("component_id")) or _stable_id("component", source.get("name"), source.get("type"))
    role = _text(contract.get("role") or source.get("canonical_role") or source.get("role") or source.get("type") or source.get("kind") or source.get("category"))
    taxonomy = _text(
        contract.get("taxonomy")
        or contract.get("component_class")
        or source.get("taxonomy")
        or source.get("component_class")
        or source.get("canonical_role")
        or source.get("category")
        or source.get("type")
    )
    try:
        quantity = max(1, int(float(contract.get("quantity") or source.get("quantity") or 1)))
    except (TypeError, ValueError):
        quantity = 1
    implementation_level = _text(
        contract.get("implementation_level")
        or source.get("implementation_level")
        or source.get("implementation_class")
        or source.get("component_form")
        or source.get("module_classification")
    )
    description = _text(
        contract.get("description")
        or source.get("description")
        or source.get("selection_requirement")
        or source.get("part_search_query")
        or source.get("name")
        or source.get("label")
    )

    constraints: dict[str, Any] = {}
    if use_runtime_constraint_normalizer:
        try:
            # Lazy import keeps the typed domain independent from network/Flask code
            # while reflecting the real legacy hard-constraint vocabulary.
            from electrical_design.part_resolution import extract_hard_constraints
            from electrical_design.selection_contract import normalize_selection_constraints, explicit_requirement_text
            constraints = normalize_selection_constraints(source, extract_hard_constraints(source))
            if not contract.get("description"):
                description = explicit_requirement_text(source) or description
            for key in ("selection_constraints", "hard_constraints", "implementation_constraints", "electrical_constraints"):
                for field_name, value in _mapping(source.get(key)).items():
                    constraints.setdefault(field_name, value)
        except Exception:
            for key in ("selection_constraints", "hard_constraints", "implementation_constraints", "electrical_constraints"):
                constraints.update(_mapping(source.get(key)))
    else:
        # Architecture serialization must be pure.  Do not import the electrical
        # resolver (which can reinterpret legacy prose) merely to project the
        # explicit architecture -> selection contract.
        for key in ("selection_constraints", "hard_constraints", "implementation_constraints", "electrical_constraints"):
            value = source.get(key)
            if isinstance(value, Mapping):
                constraints.update(dict(value))
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, Mapping) and _text(item.get("field")):
                        constraints[_text(item.get("field"))] = item.get("expected")

    raw_contract_hard = contract.get("hard_constraints")
    if isinstance(raw_contract_hard, Mapping):
        constraints.update(dict(raw_contract_hard))
    elif isinstance(raw_contract_hard, list):
        for item in raw_contract_hard:
            if isinstance(item, Mapping) and _text(item.get("field")):
                constraints[_text(item.get("field"))] = item.get("expected")

    preferred_candidates = tuple(_preferred_candidate_records(source, contract))
    default_policy = SelectionPolicy.PREFERRED_WITH_FALLBACK if preferred_candidates else SelectionPolicy.REQUIREMENT_ONLY
    if (
        source.get("user_locked_identity") is True
        or source.get("identity_locked") is True
        or _mapping(source.get("selection_constraints")).get("exact_part_required") is True
    ):
        default_policy = SelectionPolicy.EXACT_REQUIRED
    policy = _selection_policy(contract.get("selection_policy") or source.get("selection_policy"), default_policy)

    # Ensure an exact policy has a locked identity even when old payloads stored
    # the lock only as a top-level boolean.
    if policy is SelectionPolicy.EXACT_REQUIRED and preferred_candidates and not any(item.locked for item in preferred_candidates):
        preferred_candidates = tuple(
            PreferredCandidate(
                candidate_id=item.candidate_id,
                identity=item.identity,
                label=item.label,
                rationale=item.rationale,
                locked=True if index == 0 and item.identity is not None else item.locked,
            )
            for index, item in enumerate(preferred_candidates)
        )

    return ComponentRequirement(
        requirement_id=_text(contract.get("requirement_id") or contract.get("id")) or _stable_id("component_req", component_id, description, implementation_level),
        component_id=component_id,
        role=role,
        taxonomy=taxonomy,
        quantity=quantity,
        description=description,
        implementation_level=implementation_level,
        hard_constraints=_typed_hard_constraints(source, contract, component_id, constraints),
        soft_constraints=tuple(
            SoftConstraint(
                constraint_id=_stable_id("soft", component_id, key),
                field=_text(key),
                preference=value,
                weight=1.0,
                unit=_constraint_unit(key),
                source_path=f"component_requirement.soft_constraints.{key}",
            )
            for key, value in sorted(_explicit_soft_constraints(source, contract).items())
            if value not in (None, "", [], {})
        ),
        proof_requirements=tuple(_proof_requirement_records(source, contract)),
        preferred_candidates=preferred_candidates,
        selection_policy=policy,
    )


def component_requirement_to_legacy(requirement: ComponentRequirement, *, base: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Serialize the typed requirement while retaining legacy compatibility fields."""
    output = deepcopy(dict(base or {}))
    output.setdefault("id", requirement.component_id)
    output.setdefault("quantity", requirement.quantity)
    if requirement.role:
        output.setdefault("canonical_role", requirement.role)
    if requirement.taxonomy:
        output.setdefault("taxonomy", requirement.taxonomy)
        output.setdefault("component_class", requirement.taxonomy)
    if requirement.description:
        # Keep the old string field because current realization code consumes it.
        output.setdefault("implementation_requirement", requirement.description)
    if requirement.implementation_level:
        output.setdefault("implementation_level", requirement.implementation_level)

    hard_mapping = {
        constraint.field: thaw_value(constraint.expected) for constraint in requirement.hard_constraints
    }
    soft_mapping = {
        constraint.field: thaw_value(constraint.preference) for constraint in requirement.soft_constraints
    }
    proof_records = [
        {
            "id": item.requirement_id,
            "proof_type": item.proof_type,
            "description": item.description,
            "required_fact_types": list(item.required_fact_types),
            "mandatory": item.mandatory,
        }
        for item in requirement.proof_requirements
    ]
    preferred_records = []
    for item in requirement.preferred_candidates:
        candidate: dict[str, Any] = {
            "candidate_id": item.candidate_id,
            "label": item.label,
            "rationale": item.rationale,
            "locked": item.locked,
        }
        if item.identity is not None:
            candidate["identity"] = part_identity_to_legacy(item.identity)
        preferred_records.append(candidate)

    output["selection_constraints"] = hard_mapping
    if soft_mapping:
        output["soft_constraints"] = soft_mapping
    if proof_records:
        output["proof_requirements"] = proof_records
    if preferred_records:
        output["preferred_candidates"] = deepcopy(preferred_records)
    output["selection_policy"] = requirement.selection_policy.value
    output["allow_replacement"] = requirement.selection_policy is not SelectionPolicy.EXACT_REQUIRED
    if requirement.selection_policy is SelectionPolicy.EXACT_REQUIRED:
        output["identity_locked"] = True
        output["selection_constraints"]["exact_part_required"] = True

    output["component_requirement"] = {
        "requirement_id": requirement.requirement_id,
        "component_id": requirement.component_id,
        "role": requirement.role,
        "taxonomy": requirement.taxonomy,
        "component_class": requirement.taxonomy,
        "quantity": requirement.quantity,
        "description": requirement.description,
        "implementation_level": requirement.implementation_level,
        "hard_constraints": [
            {
                "constraint_id": item.constraint_id,
                "field": item.field,
                "operator": item.operator.value,
                "expected": thaw_value(item.expected),
                "unit": item.unit,
                "source_path": item.source_path,
            }
            for item in requirement.hard_constraints
        ],
        "soft_constraints": [
            {
                "constraint_id": item.constraint_id,
                "field": item.field,
                "preference": thaw_value(item.preference),
                "weight": item.weight,
                "unit": item.unit,
                "source_path": item.source_path,
            }
            for item in requirement.soft_constraints
        ],
        "required_proof": deepcopy(proof_records),
        "preferred_candidates": deepcopy(preferred_records),
        "selection_policy": requirement.selection_policy.value,
    }
    return output


def component_requirements_projection(
    components: Sequence[Mapping[str, Any]] = (),
    materials: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Return the serialized architecture -> electrical requirement projection.

    Components are authoritative for functional roles.  Material rows are used
    only to fill requirements that have no component projection (for example a
    required support/protection item).  The projection is intentionally pure:
    it consumes only fields already present in the architecture and never asks
    the electrical resolver to rediscover constraints from preferred-product
    prose.
    """

    output: list[dict[str, Any]] = []
    seen_requirement_ids: set[str] = set()
    seen_component_ids: set[str] = set()

    for source_kind, records in (("component", components), ("material", materials)):
        for record in records or ():
            if not isinstance(record, Mapping):
                continue
            nested = _component_requirement_mapping(record)
            has_contract_signal = bool(
                nested
                or _text(record.get("selection_policy"))
                or record.get("preferred_candidates")
                or record.get("hard_constraints")
                or record.get("selection_constraints")
                or record.get("required_proof")
                or record.get("proof_requirements")
            )
            if not has_contract_signal:
                continue
            try:
                requirement = component_requirement_from_legacy(
                    record,
                    use_runtime_constraint_normalizer=False,
                )
            except (TypeError, ValueError):
                # Migration projection should never make a previously accepted
                # architecture unserializable. Malformed legacy records remain
                # available through their original component/material payloads.
                continue
            if requirement.requirement_id in seen_requirement_ids:
                continue
            if source_kind == "material" and requirement.component_id in seen_component_ids:
                continue
            serialized = component_requirement_to_legacy(requirement).get("component_requirement", {})
            if not serialized:
                continue
            output.append(deepcopy(serialized))
            seen_requirement_ids.add(requirement.requirement_id)
            seen_component_ids.add(requirement.component_id)
    return output

def _authority_from_legacy(value: Any) -> SourceAuthority:
    token = _token(value)
    if token in {"manufacturer", "manufacturer_datasheet", "first_party"}:
        return SourceAuthority.MANUFACTURER
    if token in {"standards_body", "standard", "specification_body"}:
        return SourceAuthority.STANDARDS_BODY
    if token in {"distributor", "authorized_distributor", "digikey", "mouser"}:
        return SourceAuthority.AUTHORIZED_DISTRIBUTOR
    if token in {"reference_design", "approved_reference", "approved_reference_design", "open_source"}:
        return SourceAuthority.APPROVED_REFERENCE
    if token in {"user_verified", "user_provided", "user"}:
        return SourceAuthority.USER_PROVIDED
    if token in {"model", "llm"}:
        return SourceAuthority.MODEL
    if token:
        return SourceAuthority.THIRD_PARTY
    return SourceAuthority.UNKNOWN


def evidence_source_from_legacy(record: Mapping[str, Any]) -> EvidenceSource | None:
    return source_from_legacy(record)


def evidence_sources_from_legacy(record: Mapping[str, Any]) -> tuple[EvidenceSource, ...]:
    evidence = _mapping(record.get("evidence"))
    raw_records: list[Mapping[str, Any]] = []
    raw_records.extend(item for item in _list(record.get("evidence_records")) if isinstance(item, Mapping))
    raw_records.extend(item for item in _list(evidence.get("evidence_records")) if isinstance(item, Mapping))
    raw_records.extend(item for item in _list(record.get("official_source_candidates")) if isinstance(item, Mapping))
    documentation = _mapping(record.get("documentation"))
    for key, source_type in (("datasheet_url", "datasheet"), ("manufacturer_product_url", "manufacturer_product_page")):
        url = _text(record.get(key) or documentation.get(key))
        if url:
            raw_records.append({
                "source_url": url,
                "source_type": source_type,
                "authority": "manufacturer",
                "manufacturer": record.get("manufacturer") or documentation.get("manufacturer"),
                "verified_domain": record.get("manufacturer_domain_trusted") is True,
            })
    identity = part_identity_from_legacy(record)
    default_manufacturer = _text(
        record.get("manufacturer")
        or documentation.get("manufacturer")
        or (identity.canonical_manufacturer if identity is not None else "")
    )
    output: list[EvidenceSource] = []
    for raw in raw_records:
        source = source_from_legacy(
            raw,
            identity=identity,
            default_manufacturer=default_manufacturer,
            cached=_token(raw.get("discovery_method") or raw.get("discovery_stage")) in {
                "cache", "cache_rehydration", "official_source_cache",
            },
        )
        if source is None:
            continue
        output.append(source)
    return tuple(rank_sources(identity, output))


def _evidence_records(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    evidence = _mapping(record.get("evidence"))
    output: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in [*_list(record.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(raw, Mapping):
            continue
        item = deepcopy(dict(raw))
        key = (_text(item.get("evidence_id") or item.get("id")), _text(item.get("content_hash") or item.get("document_hash")))
        if key in seen:
            continue
        seen.add(key)
        output.append(item)
    return output


def evidence_document_from_legacy(record: Mapping[str, Any]) -> EvidenceDocument | None:
    nested = record.get("evidence_document") if isinstance(record.get("evidence_document"), Mapping) else {}
    if nested:
        try:
            from .evidence_ingestion import evidence_document_from_dict
            document = evidence_document_from_dict(nested)
        except Exception:
            document = None
        if document is not None:
            return document

    digest = _text(record.get("content_hash") or record.get("document_hash"))
    source = evidence_source_from_legacy(record)
    if not digest or source is None:
        return None
    evidence_id = _text(record.get("evidence_document_id") or record.get("evidence_id") or record.get("id"))
    document_id = evidence_id or _stable_id("document", source.source_id, digest)
    metadata_keys = (
        "authority", "manufacturer", "product_family", "exact_product", "mpn", "model",
        "package_variant", "orderable_variant", "identity_match_strength", "family_relationship",
        "extracted_fact_types", "promoted_proof_fields", "verified_domain",
        "document_authorship_verified",
    )
    metadata = {key: deepcopy(record.get(key)) for key in metadata_keys if record.get(key) not in (None, "", [], {})}
    return EvidenceDocument(
        document_id=document_id,
        source_id=source.source_id,
        content_hash=digest,
        locator=source.uri,
        retrieved_at=_text(record.get("retrieval_timestamp") or record.get("retrieved_at")),
        media_type=_text(record.get("mime_type") or record.get("media_type") or record.get("content_type") or record.get("source_type")),
        title=_text(record.get("document_title") or record.get("title")),
        revision=_text(record.get("document_revision") or record.get("revision")),
        identity_binding=_text(record.get("identity_binding")),
        source_url=source.url,
        source_authority=source.authority,
        manufacturer=_text(record.get("manufacturer") or source.manufacturer or source.publisher),
        source_type=_text(record.get("source_type") or source.source_type),
        raw_storage_reference=_text(record.get("raw_storage_reference")),
        parser_version=_text(record.get("parser_version")),
        rendered=bool(record.get("rendered") is True or _text(record.get("retrieval_mode")).casefold() == "browser_rendered"),
        source_attempt_id=_text(record.get("source_attempt_id")),
        metadata=metadata,
    )


def evidence_document_to_legacy(
    document: EvidenceDocument,
    *,
    base: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project a typed immutable document into the existing evidence-record shape."""
    from .evidence_ingestion import evidence_document_to_dict
    output = deepcopy(dict(base or {}))
    serialized = evidence_document_to_dict(document)
    output["evidence_document"] = deepcopy(serialized)
    output["evidence_document_id"] = document.document_id
    output.setdefault("evidence_id", document.document_id)
    output["source_id"] = document.source_id
    output["source_url"] = document.source_url
    output["content_hash"] = document.content_hash
    output["retrieval_timestamp"] = document.retrieved_at
    output["mime_type"] = document.media_type
    output["raw_storage_reference"] = document.raw_storage_reference
    output["parser_version"] = document.parser_version
    output["rendered"] = bool(document.rendered)
    output["retrieval_mode"] = "browser_rendered" if document.rendered else "static"
    output["source_attempt_id"] = document.source_attempt_id
    if document.manufacturer:
        output.setdefault("manufacturer", document.manufacturer)
    if document.source_type:
        output.setdefault("source_type", document.source_type)
    if document.source_authority is not SourceAuthority.UNKNOWN:
        output.setdefault("authority", document.source_authority.value.casefold())
    return output


def evidence_documents_from_legacy(record: Mapping[str, Any]) -> tuple[EvidenceDocument, ...]:
    output: dict[str, EvidenceDocument] = {}
    for raw in _evidence_records(record):
        document = evidence_document_from_legacy(raw)
        if document is not None:
            output[document.document_id] = document
    return tuple(output.values())


def _fact_method(record: Mapping[str, Any]) -> FactMethod:
    extraction = _token(record.get("extraction_method") or _mapping(record.get("evidence")).get("extraction_method"))
    if "llm" in extraction or "model" in extraction:
        return FactMethod.LLM_EXTRACTION
    if extraction:
        return FactMethod.DETERMINISTIC_EXTRACTION
    return FactMethod.IMPORTED


def fact_claims_from_legacy(record: Mapping[str, Any]) -> tuple[FactClaim, ...]:
    """Project legacy evidence into atomic, provenance-backed typed facts.

    Engineering ratings/interfaces/terminals are delegated to the typed fact
    adapter.  Identity/document meta-facts remain temporarily for compatibility
    with the existing proof adapter, but each one is also scoped to exactly one
    immutable EvidenceDocument.
    """
    documents = evidence_documents_from_legacy(record)
    if not documents:
        return ()
    subject_id = _text(record.get("component_id") or record.get("id") or record.get("part_id")) or _stable_id(
        "subject", record.get("exact_part"), record.get("mpn")
    )
    from .facts import fact_claims_from_legacy_evidence

    claims: list[FactClaim] = list(
        fact_claims_from_legacy_evidence(record, documents, subject_id=subject_id)
    )
    seen = {claim.fact_id for claim in claims}

    evidence_records = _evidence_records(record)
    by_document: dict[str, Mapping[str, Any]] = {}
    for raw in evidence_records:
        document = evidence_document_from_legacy(raw)
        if document is not None:
            by_document[document.document_id] = raw

    def add_meta(document: EvidenceDocument, predicate: str, value: Any) -> None:
        if value in (None, "", [], {}):
            return
        serialized = json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))
        fact_id = _stable_id("fact", subject_id, predicate, serialized, document.document_id)
        if fact_id in seen:
            return
        seen.add(fact_id)
        claims.append(FactClaim(
            fact_id=fact_id,
            subject_id=subject_id,
            predicate=predicate,
            value=value,
            evidence_document_id=document.document_id,
            source_authority=document.source_authority,
            extraction_method=FactMethod.IMPORTED,
            timestamp=document.retrieved_at,
            version=document.parser_version,
        ))

    for document in documents:
        raw = by_document.get(document.document_id, {})
        add_meta(document, "evidence.document", {"content_hash": document.content_hash, "locator": document.locator})
        authority = _text(raw.get("authority")) or (
            document.source_authority.value.casefold() if document.source_authority is not SourceAuthority.UNKNOWN else ""
        )
        if authority:
            add_meta(document, "source.authority", authority)
        manufacturer = _text(raw.get("manufacturer") or document.manufacturer)
        if manufacturer:
            add_meta(document, "identity.manufacturer", manufacturer)
        binding = _text(raw.get("identity_binding"))
        if binding:
            add_meta(document, "identity.binding", {
                "binding": binding,
                "mpn": _text(raw.get("mpn")),
                "exact_product": _text(raw.get("exact_product")),
                "product_family": _text(raw.get("product_family")),
                "orderable_variant": _text(raw.get("orderable_variant")),
            })
    return tuple(claims)


def _attempt_status(raw: Mapping[str, Any]) -> SourceAttemptStatus:
    # Source-candidate records carry the canonical per-URL state directly.
    if raw.get("source_status") not in (None, "") or raw.get("fetch_status") not in (None, ""):
        return source_legacy_status(raw)
    status = _token(raw.get("status"))
    error_type = _token(raw.get("error_type"))
    if status in {"parsed"}:
        return SourceAttemptStatus.PARSED
    if status in {"fetched", "completed", "advanced", "success", "passed"}:
        return SourceAttemptStatus.FETCHED
    if status in {"discovered", "found"}:
        return SourceAttemptStatus.UNTRIED
    if "timeout" in status or "timeout" in error_type:
        return SourceAttemptStatus.TIMEOUT
    if status in {"identity_mismatch", "rejected", "invalid"}:
        return SourceAttemptStatus.IDENTITY_MISMATCH
    if status in {"forbidden", "http_403"}:
        return SourceAttemptStatus.FORBIDDEN
    if status in {"not_found", "http_404"}:
        return SourceAttemptStatus.NOT_FOUND
    if status in {"failed", "error", "no_change"} or error_type:
        return SourceAttemptStatus.EXHAUSTED
    return SourceAttemptStatus.UNTRIED


def source_attempts_from_legacy(record: Mapping[str, Any]) -> tuple[SourceAttempt, ...]:
    diagnostics = _mapping(record.get("resolution_diagnostics"))
    raw_attempts: list[Mapping[str, Any]] = []
    # New typed resolver/backend adapters may emit source-local attempts directly.
    # Preserve them alongside the older diagnostic projections so a timeout on
    # source A becomes durable history without suppressing sibling source B.
    raw_attempts.extend(item for item in _list(record.get("source_attempts")) if isinstance(item, Mapping))
    raw_attempts.extend(item for item in _list(record.get("evidence_attempt_diagnostics")) if isinstance(item, Mapping))
    raw_attempts.extend(item for item in _list(diagnostics.get("evidence_attempt_diagnostics")) if isinstance(item, Mapping))
    raw_attempts.extend(item for item in _list(diagnostics.get("provider_errors")) if isinstance(item, Mapping))
    # Preserve per-source state even when an older caller did not emit a separate
    # diagnostics record. Each URL owns its own attempt state.
    raw_attempts.extend(item for item in _list(record.get("official_source_candidates")) if isinstance(item, Mapping))
    output: dict[str, SourceAttempt] = {}
    for index, raw in enumerate(raw_attempts):
        url = _text(raw.get("source_url") or raw.get("url"))
        source_id = _text(raw.get("source_id")) or (_stable_id("source", url) if url else "")
        attempt_id = _text(raw.get("attempt_id")) or _stable_id(
            "attempt", record.get("component_id"), raw.get("operation"), raw.get("query"), raw.get("provider_attempt"), index
        )
        output[attempt_id] = SourceAttempt(
            attempt_id=attempt_id,
            status=_attempt_status(raw),
            source_id=source_id,
            query=_text(raw.get("query")),
            provider=_text(raw.get("provider") or raw.get("source_provider")),
            operation=_text(raw.get("operation") or raw.get("task_type")),
            started_at=_text(raw.get("started_at")),
            completed_at=_text(raw.get("completed_at")),
            error_type=_text(raw.get("error_type")),
            error_message=_text(raw.get("error") or raw.get("message")),
        )
    return tuple(output.values())


def candidate_part_from_legacy(record: Mapping[str, Any], *, requirement_id: str | None = None) -> CandidatePart:
    documents = evidence_documents_from_legacy(record)
    facts = fact_claims_from_legacy(record)
    sources = evidence_sources_from_legacy(record)
    attempts = source_attempts_from_legacy(record)
    component_id = _text(record.get("component_id") or record.get("id") or record.get("part_id"))
    identity = part_identity_from_legacy(record)
    resolved_requirement_id = _text(requirement_id) or _stable_id("component_req", component_id or "part")
    candidate_id = _text(record.get("part_id") or record.get("id")) or _stable_id(
        "candidate", component_id, identity.canonical_key if identity else record.get("exact_part") or record.get("name")
    )
    return CandidatePart(
        candidate_id=candidate_id,
        requirement_id=resolved_requirement_id,
        identity=identity,
        display_name=_text(record.get("exact_part") or record.get("product_name") or record.get("name") or record.get("label")),
        discovery_source_ids=tuple(source.source_id for source in sources),
        source_attempt_ids=tuple(attempt.attempt_id for attempt in attempts),
        evidence_document_ids=tuple(document.document_id for document in documents),
        fact_claims=facts,
    )


def candidate_part_to_legacy(candidate: CandidatePart, *, base: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Merge typed candidate state into a legacy dict while preserving unknown fields."""
    output = deepcopy(dict(base or {}))
    output.setdefault("id", candidate.candidate_id)
    if candidate.display_name:
        output.setdefault("exact_part", candidate.display_name)
    if candidate.identity is not None:
        output.update(part_identity_to_legacy(candidate.identity))
    if candidate.evidence_document_ids:
        existing = _dedupe_text([*_list(output.get("evidence_ids")), *candidate.evidence_document_ids])
        output["evidence_ids"] = list(existing)
    if candidate.fact_claims:
        from .facts import fact_claim_to_dict
        serialized_facts = [fact_claim_to_dict(item) for item in candidate.fact_claims]
        output["fact_claims"] = deepcopy(serialized_facts)
        evidence = _mapping(output.get("evidence"))
        evidence["fact_claims"] = deepcopy(serialized_facts)
        output["evidence"] = evidence
    return output


def _legacy_proof(record: Mapping[str, Any]) -> dict[str, Any]:
    proof = _mapping(record.get("implementation_proof"))
    if proof:
        return proof
    try:
        from electrical_design.implementation_proof import build_implementation_proof
        return _mapping(build_implementation_proof(record))
    except Exception:
        return {}


def _facts_for_proof_requirement(requirement: str, facts: Sequence[FactClaim]) -> tuple[str, ...]:
    token = _token(requirement)
    patterns: tuple[str, ...]
    if token == "manufacturer":
        patterns = ("identity.manufacturer",)
    elif token in {"mpn", "exact_product_identity", "stable_identity", "stable_product_identity"}:
        patterns = ("identity.binding",)
    elif token in {
        "datasheet_or_official_documentation", "official_manufacturer_documentation",
        "authoritative_device_documentation", "authoritative_electrical_source",
        "approved_open_hardware_documentation", "user_or_verified_documentation", "evidence",
    }:
        patterns = ("evidence.document", "source.authority")
    elif token in {"verified_electrical_interface", "concrete_interface_contract"}:
        patterns = (
            "uart_count", "uart_supported", "spi_supported", "i2c_supported",
            "can_supported", "usb_supported", "logic_voltage_v",
            "logic_voltage_min_v", "logic_voltage_max_v", "pin_function",
            "terminal_type", "connector_type",
            # Compatibility for pre-migration records.
            "part.interfaces", "evidence.interfaces", "extracted.interface",
            "extracted.protocol", "extracted.wiring",
        )
    elif token == "verified_ratings":
        patterns = (
            "supply_voltage_min_v", "supply_voltage_max_v", "rated_series_cells",
            "continuous_current_a", "peak_current_a", "motor_kv", "capacity_mah",
            "discharge_c", "logic_voltage_v", "logic_voltage_min_v",
            "logic_voltage_max_v", "temperature_min_c", "temperature_max_c",
            "channel_count", "mass_g", "dimensions",
            # Compatibility for pre-migration records.
            "part.ratings", "part.specifications", "evidence.supply_ranges",
            "evidence.current_ratings", "evidence.battery_ratings",
            "extracted.rating", "extracted.voltage", "extracted.current",
        )
    elif token == "package":
        patterns = ("package", "pin_count", "part.package", "extracted.package")
    else:
        patterns = ()

    matched: list[str] = []
    for fact in facts:
        fact_type = fact.fact_type.casefold()
        if any(fact_type == pattern or fact_type.startswith(pattern + ".") or pattern in fact_type for pattern in patterns):
            matched.append(fact.claim_id)
    return _dedupe_text(matched)


def proof_results_from_legacy(record: Mapping[str, Any], *, candidate: CandidatePart | None = None) -> tuple[ProofResult, ...]:
    """Conservatively project legacy proof checks into typed results.

    A legacy ``pass`` is only promoted to typed PASS when the adapter can attach
    relevant document-backed FactClaims.  Otherwise the typed result stays
    UNKNOWN, even if an old boolean said complete.
    """
    candidate = candidate or candidate_part_from_legacy(record)
    proof = _legacy_proof(record)
    required = _dedupe_text(_list(proof.get("required")))
    checks = _mapping(proof.get("checks"))
    results: list[ProofResult] = []
    for requirement in required:
        fact_ids = _facts_for_proof_requirement(requirement, candidate.fact_claims)
        # UNKNOWN still needs provenance.  If there is no relevant fact but at
        # least one evidence document exists, attach the document-presence fact
        # solely to explain why verification remains incomplete.
        if not fact_ids:
            fact_ids = _dedupe_text(
                fact.claim_id for fact in candidate.fact_claims if fact.fact_type == "evidence.document"
            )
        if not fact_ids:
            continue
        legacy_status = _token(checks.get(requirement))
        if legacy_status in {"fail", "failed"}:
            status = ProofStatus.FAIL
        elif legacy_status in {"pass", "passed"} and _facts_for_proof_requirement(requirement, candidate.fact_claims):
            status = ProofStatus.PASS
        else:
            status = ProofStatus.UNKNOWN
        claim = ProofClaim(
            claim_id=_stable_id("proof_claim", candidate.candidate_id, requirement, *fact_ids),
            proof_requirement_id=requirement,
            subject_id=candidate.candidate_id,
            predicate=requirement,
            fact_claim_ids=fact_ids,
            evaluation_method=ProofMethod.LEGACY_DETERMINISTIC,
        )
        results.append(ProofResult(
            claim=claim,
            status=status,
            reason=f"legacy_check={legacy_status or 'unknown'}",
        ))
    return tuple(results)


def verified_part_from_legacy(record: Mapping[str, Any], *, requirement_id: str | None = None) -> VerifiedPart | None:
    """Promote only legacy parts whose required checks have typed, fact-backed PASS results."""
    candidate = candidate_part_from_legacy(record, requirement_id=requirement_id)
    proof = _legacy_proof(record)
    required = _dedupe_text(_list(proof.get("required")))
    if candidate.identity is None or not required:
        return None
    results = proof_results_from_legacy(record, candidate=candidate)
    passed = {result.claim.proof_requirement_id for result in results if result.status is ProofStatus.PASS}
    if set(required) - passed:
        return None
    try:
        return VerifiedPart(
            verified_part_id=_stable_id("verified_part", candidate.candidate_id, *required),
            candidate=candidate,
            required_proof_requirement_ids=required,
            proof_results=tuple(result for result in results if result.claim.proof_requirement_id in required),
            verified_at=_text(record.get("verified_at") or record.get("resolution_timestamp")),
        )
    except ValueError:
        return None


__all__ = [
    "candidate_part_from_legacy",
    "candidate_part_to_legacy",
    "component_requirement_from_legacy",
    "component_requirement_to_legacy",
    "component_requirements_projection",
    "evidence_document_from_legacy",
    "evidence_document_to_legacy",
    "evidence_documents_from_legacy",
    "evidence_source_from_legacy",
    "evidence_sources_from_legacy",
    "fact_claims_from_legacy",
    "part_identity_from_legacy",
    "part_identity_to_legacy",
    "proof_results_from_legacy",
    "source_attempts_from_legacy",
    "verified_part_from_legacy",
]
