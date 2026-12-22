"""Concrete electrical part resolution and implementation selection.

This stage sits between zero-structural-blocker architecture and physical pin
allocation. It may select exact commercial parts/modules and attach evidence,
but it does not allocate pins, synthesize support networks, generate nets, or
perform schematic wiring.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
import re
import time
from typing import Any, Iterable, Mapping, Sequence

from .evidence_adapter import ExistingEvidenceProvider, rehydrate_durable_evidence
from .evidence_diagnostics import (
    category_for_missing_proof,
    concise_evidence_diagnostic,
    error_diagnostic_details,
    new_evidence_attempt_diagnostic,
    proof_failure_diagnostics,
)
from .implementation_proof import build_implementation_proof, implementation_identity
from .manufacturer_registry import get_manufacturer_registry
from .models import ImplementationClass, PartProofState, PartResolutionStatus, PhysicalTerminalStatus
from .part_state import (
    derive_part_proof_state,
    normalize_attempt_counters,
    proof_state_rank,
    reconcile_part_resolution_state,
    replacement_authorization_reason,
    replacement_identity_locked,
    state_at_least,
)
from .part_cache import NormalizedPartEvidenceCache
from .realization import build_electrical_design_revision, classify_component, collect_realization_components
from .proof_work_queue import (
    BIND_DOCUMENT_IDENTITY,
    EXTRACT_INTERFACE,
    EXTRACT_RATINGS,
    EXTRACT_TERMINALS,
    FETCH_DOCUMENT,
    FIND_OFFICIAL_DOCUMENT,
    SELECT_EXACT_PRODUCT,
    SELECT_COMPATIBLE_REPLACEMENT,
    VERIFY_MANUFACTURER,
    VERIFY_PACKAGE,
    VERIFY_SUPPORT_REQUIREMENTS,
    PROOF_TASK_ORDER,
    action_signature,
    build_proof_work_queue,
    escalation_for_repeated_no_change,
    external_evidence_wait_eligible,
    has_untried_authoritative_source,
    previous_no_change_count,
    task_priority_key,
)
from .selection_contract import (
    architecture_selection_policy,
    candidate_identity_record,
    concrete_exact_identity_record,
    exact_identity_record,
    expand_composite_requirement_source,
    implementation_requirement_record,
    looks_like_implementation_requirement,
    normalize_selection_constraints,
    physical_role_mismatch_reason,
    preferred_candidate_records,
)
from product_identity import merge_identity_records, normalize_part_identity, resolve_part_identity
from hardware_knowledge.adapters import (
    candidate_part_to_legacy,
    component_requirement_from_legacy,
    component_requirement_to_legacy,
    evidence_sources_from_legacy,
    part_identity_from_legacy,
    part_identity_to_legacy,
)
from hardware_knowledge.identity import merge_part_identities, same_manufacturer
from hardware_knowledge.models import (
    CandidatePart,
    ComponentRequirement,
    EvidenceSource,
    IdentityAuthority,
    PartIdentity,
    SelectionPolicy,
)
from hardware_knowledge.part_resolver import (
    GenericPartResolver,
    PartResolverBackend,
    PartResolverResult,
    PartResolverStatus,
)
from hardware_knowledge.store import SQLiteHardwareKnowledgeStore, get_hardware_knowledge_store
from hardware_knowledge.sources import source_to_legacy
from hardware_knowledge.evidence_scope import scope_battery_ratings


_SOURCE_PRIORITY = {
    "user_verified": -3,
    "architecture": -2,
    "reference_design": -1,
    "manufacturer": 0,
    "distributor": 1,
    "open_source": 2,
    "model": 4,
    "unknown": 5,
}
_SOURCE_CONFIDENCE = {
    "user_verified": 1.0,
    "manufacturer": 0.99,
    "distributor": 0.95,
    "reference_design": 0.97,
    "architecture": 0.9,
    "open_source": 0.82,
    "model": 0.35,
    "unknown": 0.25,
}

_RESOLUTION_STRATEGIES = (
    "architecture_exact_identity",
    "approved_reference_evidence",
    "manufacturer_exact_product",
    "official_documentation",
    "candidate_discovery",
    "distributor_search",
    "compatible_replacement",
)


class HardProviderCallTimeout(TimeoutError):
    """Action-local wall-clock boundary; unlike provider TimeoutError, never retry in-place."""


def _provider_retry_limit() -> int:
    try:
        return max(1, min(5, int(os.getenv("ELECTRICAL_PART_PROVIDER_RETRY_ATTEMPTS", "2"))))
    except (TypeError, ValueError):
        return 2


def _resolution_attempt_limit() -> int:
    try:
        return max(1, min(8, int(os.getenv("ELECTRICAL_PART_RESOLUTION_MAX_ATTEMPTS", "3"))))
    except (TypeError, ValueError):
        return 3


def _stable_part_id(component_id: str) -> str:
    digest = hashlib.sha256(component_id.encode("utf-8")).hexdigest()[:12]
    readable = _token(component_id)[:52] or "record"
    return f"part_{readable}_{digest}"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).lower()).strip("_")


def _verified_status_text(value: Any) -> str:
    text = _text(value)
    token = _token(text)
    if not text or token in {"unknown", "unverified", "unspecified", "tbd", "n_a", "na", "active_or_unverified"} or "unverified" in token or token.startswith("unknown_"):
        return ""
    return text


def _mapping(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _unique(values: Iterable[Any]) -> list[str]:
    output: list[str] = []
    for value in values:
        item = _text(value)
        if item and item not in output:
            output.append(item)
    return output


def _component_fanout(source: Mapping[str, Any], component_id: str) -> int:
    """Count architecture records that directly reference a component.

    This is only a retry scheduling hint; it never affects evidence authority or
    electrical validity.  The traversal accepts both canonical connection fields
    and legacy nested architecture shapes.
    """
    target = _text(component_id)
    if not target:
        return 0

    def references(value: Any) -> bool:
        if isinstance(value, Mapping):
            return any(references(item) for item in value.values())
        if isinstance(value, (list, tuple, set)):
            return any(references(item) for item in value)
        return _text(value) == target

    pools: list[Any] = []
    for container in (source, _mapping(source.get("architecture")), _mapping(source.get("system_architecture"))):
        for key in ("connections", "interfaces", "nets", "links"):
            pools.extend(_list(container.get(key)))
    return sum(1 for item in pools if isinstance(item, Mapping) and references(item))


def _retry_gap_score(component: Mapping[str, Any], prior: Mapping[str, Any]) -> int:
    """Estimate remaining proof distance for second-pass scheduling."""
    if not implementation_identity(prior):
        # Product selection implies the entire evidence chain still follows.
        return 100
    proof = _mapping(prior.get("implementation_proof")) or build_implementation_proof(prior)
    queue = build_proof_work_queue(component, prior, include_downstream=False)
    state = derive_part_proof_state(prior)
    missing = len(_unique(_list(proof.get("missing"))))
    if not state_at_least(state, PartProofState.MANUFACTURER_VERIFIED.value):
        return 60 + max(1, missing)
    if not state_at_least(state, PartProofState.OFFICIAL_DOCUMENT_FOUND.value):
        return 30 + max(1, missing)
    return max(1, len(queue), missing) if proof.get("complete") is not True else 0


def _float(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"[-+]?\d+(?:\.\d+)?", _text(value).replace(",", ""))
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if mapping.get(key) not in (None, "", [], {}):
            return mapping.get(key)
    return None


def _first_float(mapping: Mapping[str, Any], *keys: str) -> float | None:
    return _float(_first(mapping, *keys))


def _candidate_source_kind(candidate: Mapping[str, Any], default: str = "unknown") -> str:
    raw = _token(candidate.get("source_kind") or candidate.get("evidence_source") or candidate.get("selection_source") or default)
    aliases = {
        "official_manufacturer": "manufacturer",
        "manufacturer_documentation": "manufacturer",
        "digikey": "distributor",
        "mouser": "distributor",
        "approved_reference_design": "reference_design",
        "verified_open_source": "open_source",
        "llm": "model",
        "ai": "model",
    }
    return aliases.get(raw, raw if raw in _SOURCE_PRIORITY else default)


_SEMICONDUCTOR_ROLE_TERMS = re.compile(
    r"\b(mcu|microcontroller|processor|controller|supervisor|watchdog|reset|regulator|"
    r"transceiver|converter|adc|dac|op\s*amp|amplifier|driver|interface\s*ic|logic\s*ic)\b",
    re.I,
)
_DISCRETE_ROLE_TERMS = re.compile(
    r"\b(resistor|capacitor|inductor|diode|schottky|tvs|transient\s+voltage|mosfet|"
    r"transistor|fuse|polyfuse|ptc|ntc|varistor|discrete)\b",
    re.I,
)
_ASSEMBLED_MODULE_TERMS = re.compile(
    r"\b(module|board|breakout|development\s+board|dev\s*board|devkit|carrier\s+board|"
    r"flight\s+controller|4[- ]?in[- ]?1|esc|receiver|transmitter|camera|buzzer|battery\s+pack)\b",
    re.I,
)


def _manufacturer_qualified_numeric_product_code(
    manufacturer: Any,
    value: Any,
    exact_part: Any = "",
) -> bool:
    """Return True when a numeric token is embedded in a concrete manufacturer identity.

    Numeric manufacturer product numbers are legitimate commercial identifiers;
    numeric requirement values are not.  This helper only recognizes the narrow
    case where the manufacturer is named and the code is part of the concrete
    product expression.  Other identity anchors are handled separately.
    """
    manufacturer_text = _text(manufacturer)
    code = _text(value)
    if not manufacturer_text or not re.fullmatch(r"\d{3,18}", code):
        return False
    exact_compact = re.sub(r"[^a-z0-9]", "", _text(exact_part).casefold())
    return bool(exact_compact and code.casefold() in exact_compact)


def _product_code_has_identity_anchor(
    record: Mapping[str, Any],
    manufacturer: Any,
    value: Any,
    exact_part: Any = "",
) -> bool:
    """Whether an explicit product-code field has non-spec identity context.

    No network work happens here.  Existing identity metadata is enough: an
    explicit manufacturer-product-number field, a concrete manufacturer-qualified
    name containing the code, or an already-present manufacturer product/document
    reference can anchor a numeric product code.  A naked numeric model/spec token
    therefore remains rejectable without teaching the resolver any vendor rules.
    """
    code = _text(value)
    if not code or not _text(manufacturer):
        return False
    if _text(record.get("manufacturer_product_number")) == code:
        return True
    if _manufacturer_qualified_numeric_product_code(manufacturer, code, exact_part):
        return True

    evidence = _mapping(record.get("evidence"))
    documentation = _mapping(record.get("documentation"))
    existing_refs = (
        record.get("manufacturer_product_url"),
        record.get("official_product_url"),
        record.get("manufacturer_url"),
        record.get("datasheet_url"),
        documentation.get("manufacturer_product_url"),
        documentation.get("official_product_url"),
        documentation.get("datasheet_url"),
        evidence.get("manufacturer_product_url"),
        evidence.get("official_product_url"),
        evidence.get("datasheet_url"),
    )
    return any(_text(ref) for ref in existing_refs)


def _compact_physical_identity(value: Any) -> bool:
    text = _text(value).strip()
    if not text or " " in text or _looks_like_spec_descriptor(text):
        return False
    return bool(
        len(text) >= 4
        and re.search(r"[A-Za-z]", text)
        and re.search(r"\d", text)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+/\-]*", text)
    )


def _infer_implementation_level(
    candidate: Mapping[str, Any],
    fallback: str,
    *,
    component: Mapping[str, Any] | None = None,
) -> str:
    """Infer physical implementation class without letting a generic fallback poison exact parts.

    Architecture synthesis occasionally labels an otherwise concrete semiconductor as
    ``prebuilt_module``.  That conservative fallback is useful for unknown commercial
    hardware, but it must not disable the distributor/manufacturer-datasheet evidence
    lane for exact MCUs, supervisors, regulators, or discretes.  Strong assembled-board
    markers still win, so an ESC/flight-controller/module is never reclassified as a
    bare IC merely because its role contains the word ``controller``.
    """
    context = component if isinstance(component, Mapping) else {}
    explicit = _token(
        candidate.get("implementation_level") or candidate.get("implementation_class")
        or candidate.get("module_classification") or candidate.get("component_form")
        or context.get("implementation_level") or context.get("implementation_class")
        or context.get("module_classification") or context.get("component_form")
    )
    valid = {item.value for item in ImplementationClass}
    candidate_part_type = _token(candidate.get("part_type") or candidate.get("type") or candidate.get("category"))
    part_type = candidate_part_type or _token(
        context.get("part_type") or context.get("type") or context.get("kind") or context.get("category")
    )
    role_text = " ".join(
        _text(value) for value in (
            candidate.get("canonical_role"), candidate.get("role"), candidate.get("function"),
            context.get("canonical_role"), context.get("role"), context.get("function"),
            context.get("kind"), context.get("type"), context.get("category"),
        ) if _text(value)
    )
    name = " ".join(
        _text(value) for value in (
            candidate.get("exact_part"), candidate.get("mpn"), candidate.get("product_code"),
            candidate.get("name"), candidate.get("label"), candidate.get("part_type"), candidate.get("category"), candidate.get("component_form"),
            context.get("name"), context.get("label"), context.get("exact_part"), context.get("model"),
            context.get("type"), context.get("kind"), context.get("category"), context.get("component_form"),
        ) if _text(value)
    )
    metadata = _mapping(context.get("metadata"))
    module_flag = bool(
        candidate.get("is_module") is True or context.get("is_module") is True
        or metadata.get("is_module") is True
    )
    explicit_module = explicit in {
        ImplementationClass.PREBUILT_MODULE.value,
        ImplementationClass.BOARD_MODULE.value,
        ImplementationClass.EXTERNAL_DEVICE.value,
        ImplementationClass.USER_SUPPLIED_DEVICE.value,
    }
    assembled_marker = bool(
        module_flag
        or part_type in {"module", "board_module", "breakout", "development_board", "external_device"}
        or _ASSEMBLED_MODULE_TERMS.search(name)
    )

    # When classifying the architecture component itself, preserve a strong
    # board/module classification if its own label/form says it is assembled.
    # Provider candidates are handled separately below so a bare IC offered for
    # that board role remains a detectable implementation-type mismatch.
    if candidate is component and assembled_marker and fallback in {
        ImplementationClass.PREBUILT_MODULE.value,
        ImplementationClass.BOARD_MODULE.value,
        ImplementationClass.EXTERNAL_DEVICE.value,
        ImplementationClass.USER_SUPPLIED_DEVICE.value,
    }:
        return fallback
    if part_type in {"user_supplied_device", "user_device", "custom_device"}:
        return ImplementationClass.USER_SUPPLIED_DEVICE.value
    if candidate_part_type in {"connector", "header", "receptacle"}:
        return ImplementationClass.CONNECTOR.value
    if candidate_part_type in {"resistor", "capacitor", "inductor", "diode", "schottky", "tvs", "mosfet", "transistor", "fuse", "discrete"}:
        return ImplementationClass.DISCRETE_COMPONENT.value
    # A provider's typed catalog record is stronger evidence of the candidate's
    # physical form than the architecture requirement's board/module fallback.
    # Keep it distinct so the existing implementation-level mismatch gate can
    # reject a bare IC offered for a board-level role.
    if candidate_part_type in {
        "ic", "mcu", "microcontroller", "regulator", "transceiver", "adc", "dac",
        "processor", "supervisor", "voltage_supervisor", "reset_supervisor", "watchdog",
        "logic", "converter",
    }:
        return ImplementationClass.BARE_IC.value

    identity = _text(
        candidate.get("mpn") or candidate.get("manufacturer_part_number")
        or candidate.get("product_code") or candidate.get("exact_part")
    )
    compact_identity = _compact_physical_identity(identity)
    semiconductor_semantics = bool(
        part_type in {
            "ic", "mcu", "microcontroller", "regulator", "transceiver", "adc", "dac",
            "processor", "supervisor", "voltage_supervisor", "reset_supervisor", "watchdog",
            "logic", "converter",
        }
        or _SEMICONDUCTOR_ROLE_TERMS.search(role_text)
    )
    discrete_semantics = bool(_DISCRETE_ROLE_TERMS.search(role_text))

    # Strong module/board semantics outrank generic controller-like role words.
    if assembled_marker and (
        explicit_module
        or fallback in {
            ImplementationClass.PREBUILT_MODULE.value,
            ImplementationClass.BOARD_MODULE.value,
            ImplementationClass.EXTERNAL_DEVICE.value,
            ImplementationClass.USER_SUPPLIED_DEVICE.value,
        }
    ):
        return explicit if explicit_module else fallback
    if part_type in {"module", "board_module", "breakout", "development_board"} or re.search(r"\b(module|breakout|dev(?:elopment)? board|devkit|carrier board)\b", name, re.I):
        return ImplementationClass.BOARD_MODULE.value if re.search(r"\b(board|breakout|devkit)\b", name, re.I) else ImplementationClass.PREBUILT_MODULE.value

    # Correct only the conservative/generic module fallback when the selected exact
    # identity and the architecture role independently point at a catalog component.
    if compact_identity and semiconductor_semantics and not assembled_marker:
        return ImplementationClass.BARE_IC.value
    if compact_identity and discrete_semantics and not assembled_marker:
        return ImplementationClass.DISCRETE_COMPONENT.value

    if explicit in valid:
        return explicit
    if part_type in {"ic", "mcu", "microcontroller", "regulator", "transceiver", "adc", "dac", "processor"}:
        return ImplementationClass.BARE_IC.value
    if _DISCRETE_ROLE_TERMS.search(name):
        return ImplementationClass.DISCRETE_COMPONENT.value
    return fallback


def _dedupe_evidence_records(*collections: Any) -> list[dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    anonymous: list[dict[str, Any]] = []
    for collection in collections:
        for raw in _list(collection):
            if not isinstance(raw, Mapping):
                continue
            item = deepcopy(dict(raw))
            key = _text(item.get("evidence_id") or item.get("id") or item.get("source_url"))
            if key:
                records[key] = item
            elif item not in anonymous:
                anonymous.append(item)
    return [*records.values(), *anonymous]


def _existing_candidate(component: Mapping[str, Any], implementation_level: str) -> dict[str, Any] | None:
    documentation = _mapping(component.get("documentation"))
    evidence = _mapping(component.get("evidence"))
    metadata = _mapping(component.get("metadata"))
    part_selection = _mapping(component.get("part_selection"))
    bom_identity = _mapping(component.get("bom_identity") or component.get("part_identity"))
    manufacturer = _text(
        part_selection.get("manufacturer")
        or documentation.get("manufacturer")
        or component.get("manufacturer")
        or component.get("brand")
        or bom_identity.get("manufacturer")
        or metadata.get("manufacturer")
    )
    mpn = _text(
        part_selection.get("mpn")
        or part_selection.get("manufacturer_part_number")
        or documentation.get("mpn")
        or documentation.get("manufacturer_part_number")
        or component.get("mpn")
        or component.get("manufacturer_part_number")
        or component.get("manufacturerPartNumber")
        or bom_identity.get("mpn")
        or bom_identity.get("manufacturer_part_number")
        or metadata.get("mpn")
    )
    exact_part = _text(
        part_selection.get("exact_part")
        or part_selection.get("model")
        or component.get("exact_part")
        or component.get("model")
        or component.get("model_number")
        or component.get("board_identity")
        or component.get("module_name")
        or bom_identity.get("exact_part")
        or bom_identity.get("model")
        or metadata.get("exact_part")
        or mpn
        or _specific_product_name(component)
    )
    # Architecture roles/specifications are search constraints, not physical
    # product identities.  In particular firmware/protocol descriptors such as
    # "BLHeli_32-compatible" must not be sent through manufacturer evidence as
    # though BLHeli were a manufacturer/MPN. A lock only applies to a concrete
    # product identity; it cannot turn requirement prose into an exact product.
    product_code = _text(component.get("product_code") or component.get("model_number") or metadata.get("product_code"))
    if mpn and _looks_like_spec_descriptor(mpn) and not _manufacturer_qualified_numeric_product_code(manufacturer, mpn, exact_part):
        mpn = ""
    if exact_part and _looks_like_spec_descriptor(exact_part):
        exact_part = ""
    if product_code and _looks_like_spec_descriptor(product_code) and not _product_code_has_identity_anchor(
        component, manufacturer, product_code, exact_part
    ):
        product_code = ""
    if manufacturer and _looks_like_spec_descriptor(manufacturer) and not any((mpn, exact_part, product_code)):
        manufacturer = ""
    if not any((manufacturer, mpn, exact_part, product_code)):
        return None
    evidence_records = _dedupe_evidence_records(
        part_selection.get("evidence_records"),
        component.get("evidence_records"),
        evidence.get("evidence_records"),
    )
    evidence_ids = _unique([
        *_list(component.get("evidence_ids")), component.get("evidence_id"),
        *_list(evidence.get("evidence_ids")),
        *[_text(item.get("evidence_id") or item.get("id")) for item in evidence_records],
    ])
    source_kind = "user_verified" if _token(component.get("selection_status")) == "user_verified" else "architecture"
    return {
        "manufacturer": manufacturer,
        "mpn": mpn,
        "product_code": product_code,
        "exact_part": exact_part,
        "product_family": _text(component.get("product_family") or bom_identity.get("product_family") or metadata.get("product_family")),
        "orderable_variant": _text(component.get("orderable_variant") or bom_identity.get("orderable_variant") or mpn or component.get("product_code")),
        "package_variant": _text(component.get("package_variant") or component.get("package") or component.get("package_name") or metadata.get("package_variant")),
        "normalized_identity": deepcopy(_mapping(component.get("normalized_identity"))),
        "family_relationship": deepcopy(_mapping(component.get("family_relationship") or evidence.get("family_relationship"))),
        "part_type": _text(component.get("part_type") or component.get("type") or component.get("kind")),
        "implementation_level": implementation_level,
        "package": _text(component.get("package") or component.get("package_name") or metadata.get("package")),
        "symbol_id": _text(component.get("symbol_id") or metadata.get("symbol_id")),
        "footprint_id": _text(component.get("footprint_id") or component.get("footprint") or metadata.get("footprint_id") or metadata.get("footprint")),
        "datasheet_url": _text(documentation.get("datasheet_url") or component.get("datasheet_url")),
        "manufacturer_product_url": _text(documentation.get("manufacturer_product_url") or component.get("manufacturer_product_url") or component.get("official_product_url")),
        "official_product_url": _text(component.get("official_product_url") or documentation.get("manufacturer_product_url") or component.get("manufacturer_product_url")),
        "datasheet_revision": _text(documentation.get("datasheet_revision") or component.get("datasheet_revision")),
        "lifecycle_status": _verified_status_text(component.get("lifecycle_status") or metadata.get("lifecycle_status")),
        "availability_status": _verified_status_text(component.get("availability_status") or metadata.get("availability_status")),
        "evidence": deepcopy(evidence),
        "evidence_records": evidence_records,
        "evidence_ids": evidence_ids,
        "evidence_revision": _text(evidence.get("document_hash") or component.get("evidence_revision")),
        "source_kind": source_kind,
        "source_provider": _text(component.get("source_provider") or "architecture"),
        "selection_reason": "Exact identity already present in architecture/BOM metadata.",
        "specifications": deepcopy(_mapping(part_selection.get("specifications") or component.get("specifications") or component.get("key_ratings") or component.get("ratings"))),
        "ratings": deepcopy(_mapping(part_selection.get("ratings") or part_selection.get("key_ratings") or component.get("ratings") or component.get("key_ratings"))),
        "interfaces": deepcopy(_list(part_selection.get("interfaces") or component.get("interfaces"))),
        "interface_contract": deepcopy(_mapping(part_selection.get("interface_contract") or part_selection.get("electrical_interface") or component.get("interface_contract") or component.get("electrical_interface"))),
        "connector_contract": deepcopy(_mapping(part_selection.get("connector_contract") or part_selection.get("connector_specification") or part_selection.get("connector_spec") or component.get("connector_contract") or component.get("connector_specification") or component.get("connector_spec"))),
        "verified_physical_terminals": deepcopy(_list(part_selection.get("verified_physical_terminals") or component.get("verified_physical_terminals"))),
        "user_documentation_verified": component.get("user_documentation_verified") is True,
    }


def _normalize_candidate(raw: Mapping[str, Any], *, fallback_level: str, default_source: str) -> dict[str, Any]:
    candidate = deepcopy(dict(raw))
    documentation = _mapping(candidate.get("documentation"))
    evidence = _mapping(candidate.get("evidence"))
    procurement = _mapping(candidate.get("procurement"))
    source_kind = _candidate_source_kind(candidate, default_source)
    distributor_links = [item for item in _list(procurement.get("distributor_links")) if isinstance(item, Mapping)]
    availability = candidate.get("availability_status") or candidate.get("availability")
    if not availability and distributor_links:
        availability = next((item.get("availability") for item in distributor_links if item.get("availability") not in (None, "")), "")
    manufacturer = _text(candidate.get("manufacturer") or documentation.get("manufacturer"))
    mpn = _text(candidate.get("mpn") or candidate.get("manufacturer_part_number") or documentation.get("mpn"))
    exact_part = _text(candidate.get("exact_part") or candidate.get("name") or mpn)
    product_code = _text(candidate.get("product_code") or candidate.get("model_number") or candidate.get("product_number"))

    # Candidate-discovery models sometimes emit a short product-family token in
    # mpn_or_product_code even when their exact_part contains the actual variant.
    # Example: mpn=F55A, exact_part="T-MOTOR F55A Pro II 4-in-1 ESC".  Keeping
    # F55A as the selected identity loses the Pro-II/Pro-III distinction (including
    # BLHeli32 vs AM32 firmware).  Demote only unanchored model/unknown codes; a
    # manufacturer/distributor/reference code is never rewritten here.
    discovery_unverified = bool(
        candidate.get("candidate_discovery_unverified") is True
        or source_kind == "model"
        or _text(candidate.get("source_provider")).casefold() == "candidate_discovery"
    )
    if discovery_unverified and not _candidate_has_external_identity_anchor(candidate):
        weak_code = mpn or product_code
        if weak_code and _weak_unanchored_discovery_code(weak_code):
            exact_compact = re.sub(r"[^a-z0-9]", "", exact_part.casefold())
            code_compact = re.sub(r"[^a-z0-9]", "", weak_code.casefold())
            has_more_specific_variant_name = bool(
                manufacturer
                and exact_part
                and exact_compact != code_compact
                and code_compact in exact_compact
                and not _looks_like_spec_descriptor(exact_part)
                and not _looks_like_generated_commercial_spec_identity(exact_part)
            )
            if has_more_specific_variant_name:
                candidate["discovery_family_code_hint"] = weak_code
                mpn = ""
                product_code = ""
            elif exact_compact == code_compact:
                # Keep the token available for diagnostics/search hints, but do
                # not let it self-authenticate as an exact selected product.
                candidate["discovery_family_code_hint"] = weak_code
                mpn = ""
                product_code = ""

    # Architecture/model fields sometimes contain compatibility/specification
    # descriptors (BLHeli_32-compatible, 4S, 2400KV, 2.4GHz) rather than an
    # orderable identity. Never let those descriptors leak back in through
    # product_code after exact_part/mpn normalization. Provider/manufacturer
    # candidates are left untouched because their codes are concrete discoveries.
    if source_kind in {"architecture", "model", "unknown"}:
        if mpn and _looks_like_spec_descriptor(mpn) and not _manufacturer_qualified_numeric_product_code(manufacturer, mpn, exact_part):
            mpn = ""
        if product_code and _looks_like_spec_descriptor(product_code) and not _product_code_has_identity_anchor(
            candidate, manufacturer, product_code, exact_part
        ):
            product_code = ""
        if exact_part and (
            _looks_like_spec_descriptor(exact_part)
            or _looks_like_generated_commercial_spec_identity(exact_part)
        ):
            exact_part = ""
        if manufacturer and _looks_like_spec_descriptor(manufacturer) and not any((mpn, exact_part, product_code)):
            manufacturer = ""
    evidence_records = _dedupe_evidence_records(
        candidate.get("evidence_records"),
        evidence.get("evidence_records"),
    )
    evidence_ids = _unique([
        *_list(candidate.get("evidence_ids")), *_list(evidence.get("evidence_ids")),
        *[_text(item.get("evidence_id") or item.get("id")) for item in evidence_records],
    ])
    normalized = {
        **candidate,
        "manufacturer": manufacturer,
        "mpn": mpn,
        "product_code": product_code,
        "exact_part": exact_part,
        "part_type": _text(candidate.get("part_type") or candidate.get("type") or candidate.get("category")),
        "implementation_level": _infer_implementation_level(candidate, fallback_level),
        "package": _text(candidate.get("package")),
        "symbol_id": _text(candidate.get("symbol_id")),
        "footprint_id": _text(candidate.get("footprint_id") or candidate.get("footprint")),
        "datasheet_url": _text(candidate.get("datasheet_url") or documentation.get("datasheet_url")),
        "manufacturer_product_url": _text(candidate.get("manufacturer_product_url") or candidate.get("official_product_url") or documentation.get("manufacturer_product_url")),
        "official_product_url": _text(candidate.get("official_product_url") or candidate.get("manufacturer_product_url") or documentation.get("manufacturer_product_url")),
        "datasheet_source": _text(candidate.get("datasheet_source") or source_kind),
        "datasheet_revision": _text(candidate.get("datasheet_revision") or documentation.get("datasheet_revision")),
        "lifecycle_status": _verified_status_text(candidate.get("lifecycle_status")),
        "availability_status": _verified_status_text(availability),
        "source_kind": source_kind,
        "source_provider": _text(candidate.get("source_provider") or candidate.get("provider") or source_kind),
        "source_confidence": float(candidate.get("source_confidence")) if isinstance(candidate.get("source_confidence"), (int, float)) else _SOURCE_CONFIDENCE.get(source_kind, 0.25),
        "selection_reason": _text(candidate.get("selection_reason")),
        "evidence_ids": evidence_ids,
        "evidence_revision": _text(candidate.get("evidence_revision") or evidence.get("document_hash") or candidate.get("datasheet_revision")),
        "evidence": deepcopy(evidence),
        "evidence_records": evidence_records,
        "official_source_candidates": deepcopy(_list(candidate.get("official_source_candidates"))),
        "procurement": deepcopy(procurement),
    }
    normalized = get_manufacturer_registry().annotate_candidate(normalized)
    display_query = _text(candidate.get("display_description") or candidate.get("exact_part") or candidate.get("name"))
    if source_kind in {"architecture", "model", "unknown"} and display_query and (
        _looks_like_spec_descriptor(display_query)
        or _looks_like_generated_commercial_spec_identity(display_query)
    ):
        display_query = ""
    normalized_identity = normalize_part_identity(
        normalized,
        display_query=display_query,
    )
    if source_kind in {"architecture", "model", "unknown"}:
        # Do not let a compatibility/spec descriptor reappear through normalized
        # identity fallbacks after exact_part/product_code were correctly cleared.
        for key in ("mpn", "orderable_variant", "exact_product", "model"):
            value = _text(normalized_identity.get(key))
            if value and (
                _looks_like_spec_descriptor(value)
                or _looks_like_generated_commercial_spec_identity(value)
            ):
                normalized_identity[key] = ""
        for key in ("model", "model_number", "manufacturer_part_number"):
            value = _text(normalized.get(key))
            if value and _looks_like_spec_descriptor(value):
                normalized[key] = ""
    if normalized.get("manufacturer"):
        normalized_identity["manufacturer"] = _text(normalized.get("manufacturer"))
    normalized["normalized_identity"] = normalized_identity
    normalized["product_family"] = _text(normalized_identity.get("product_family") or normalized.get("product_family"))
    normalized["orderable_variant"] = _text(normalized_identity.get("orderable_variant") or normalized.get("orderable_variant") or normalized.get("mpn"))
    normalized["package_variant"] = _text(normalized_identity.get("package_variant") or normalized.get("package_variant") or normalized.get("package"))
    family_relationship = _mapping(normalized_identity.get("family_relationship") or normalized.get("family_relationship") or evidence.get("family_relationship"))
    if family_relationship:
        normalized["family_relationship"] = deepcopy(family_relationship)
        normalized["normalized_identity"]["family_relationship"] = deepcopy(family_relationship)
        normalized["normalized_identity"]["product_family"] = _text(family_relationship.get("product_family") or normalized["normalized_identity"].get("product_family"))
    normalized["implementation_proof"] = build_implementation_proof(normalized)
    return normalized


def extract_hard_constraints(component: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize only explicit structured hard constraints; never infer values."""
    # Start with the typed architecture requirement contract.  Legacy dict
    # fields may add equivalent projections below, but they must not be the
    # only way constraints cross the architecture/electrical boundary.
    structured: dict[str, Any] = normalize_selection_constraints(component)
    requirement_contract = _mapping(component.get("component_requirement") or component.get("selection_requirement_contract"))
    raw_typed_hard = requirement_contract.get("hard_constraints")
    has_typed_hard_contract = bool(
        isinstance(raw_typed_hard, Mapping) and raw_typed_hard
        or isinstance(raw_typed_hard, list) and any(isinstance(item, Mapping) for item in raw_typed_hard)
    )
    if not has_typed_hard_contract:
        for key in ("hard_constraints", "selection_constraints", "electrical_constraints", "implementation_constraints"):
            structured.update(_mapping(component.get(key)))
        ratings = _mapping(component.get("required_ratings") or component.get("design_ratings"))
        structured = {**ratings, **structured}
    # IMPORTANT: ``component.interfaces`` is the architecture's logical terminal
    # inventory (VIN/GND/VOUT, UART_TX, RESET_N, ...), not a product-selection
    # capability contract.  Treating those terminal labels as hard candidate
    # constraints makes perfectly evidenced ICs/modules impossible to resolve:
    # supplier evidence normally describes pins/terminals in a separate physical
    # terminal stage and does not expose the architecture's normalized aliases.
    #
    # Explicit ``selection_constraints.interfaces`` / ``hard_constraints.interfaces``
    # remain authoritative because they were deliberately authored as selection
    # requirements. Direct semantic singular fields such as ``required_interface``
    # are also preserved.
    for key in (
        "supply_voltage_v", "input_voltage_v", "supply_voltage_min_v", "supply_voltage_max_v",
        "logic_voltage_v", "logic_voltage_min_v", "logic_voltage_max_v",
        "min_output_current_a", "required_output_current_a", "output_current_a",
        "interface_type", "required_interface", "package", "allowed_packages",
        "temperature_min_c", "temperature_max_c", "topology", "required_channels", "min_channels",
        "implementation_type", "implementation_class", "implementation_level",
        "series_cells", "cell_count", "chemistry", "battery_chemistry",
        "capacity_mah", "min_capacity_mah", "max_capacity_mah",
        "capacity_mah_min", "capacity_mah_max", "minimum_capacity_mah", "maximum_capacity_mah",
        "min_discharge_c", "discharge_c", "minimum_discharge_c",
        "motor_kv", "motor_kv_min", "motor_kv_max", "motor_type",
        "firmware_compatibility", "protocol_compatibility",
    ):
        if (
            not has_typed_hard_contract
            and key not in structured
            and component.get(key) not in (None, "", [], {})
        ):
            structured[key] = component.get(key)

    constraints: dict[str, Any] = {}
    supply = _first_float(structured, "supply_voltage_v", "input_voltage_v", "nominal_supply_voltage_v")
    if supply is not None:
        constraints["supply_voltage_v"] = supply
    supply_min = _first_float(structured, "supply_voltage_min_v", "input_voltage_min_v", "minimum_supply_voltage_v")
    supply_max = _first_float(structured, "supply_voltage_max_v", "input_voltage_max_v", "maximum_supply_voltage_v")
    if supply_min is not None:
        constraints["supply_voltage_min_v"] = supply_min
    if supply_max is not None:
        constraints["supply_voltage_max_v"] = supply_max
    logic = _first_float(structured, "logic_voltage_v", "io_voltage_v")
    if logic is not None:
        constraints["logic_voltage_v"] = logic
    logic_min = _first_float(structured, "logic_voltage_min_v", "io_voltage_min_v")
    logic_max = _first_float(structured, "logic_voltage_max_v", "io_voltage_max_v")
    if logic_min is not None:
        constraints["logic_voltage_min_v"] = logic_min
    if logic_max is not None:
        constraints["logic_voltage_max_v"] = logic_max
    current = _first_float(structured, "min_output_current_a", "required_output_current_a", "output_current_a", "minimum_output_current_a")
    if current is not None:
        constraints["min_output_current_a"] = current
    interfaces = _unique([*_list(structured.get("interfaces")), structured.get("interface_type"), structured.get("required_interface")])
    if interfaces:
        constraints["interfaces"] = interfaces
    packages = _unique([*_list(structured.get("allowed_packages")), structured.get("package")])
    if packages:
        constraints["allowed_packages"] = packages
    temp_min = _first_float(structured, "temperature_min_c", "min_temperature_c", "operating_temperature_min_c")
    temp_max = _first_float(structured, "temperature_max_c", "max_temperature_c", "operating_temperature_max_c")
    if temp_min is not None:
        constraints["temperature_min_c"] = temp_min
    if temp_max is not None:
        constraints["temperature_max_c"] = temp_max
    topology = _text(structured.get("topology") or structured.get("required_topology"))
    if topology:
        constraints["topology"] = topology
    channels = _first_float(structured, "required_channels", "min_channels", "channels")
    if channels is not None:
        constraints["min_channels"] = int(channels)
    implementation_type = _token(_first(structured, "implementation_type", "implementation_class", "implementation_level"))
    if implementation_type:
        constraints["implementation_type"] = implementation_type
    series_cells = _first_float(structured, "series_cells", "cell_count", "cells")
    if series_cells is not None:
        constraints["series_cells"] = int(series_cells)
    chemistry = _token(_first(structured, "chemistry", "battery_chemistry", "cell_chemistry"))
    if chemistry:
        constraints["chemistry"] = chemistry
    capacity = _first_float(structured, "capacity_mah", "battery_capacity_mah", "nominal_capacity_mah")
    capacity_min = _first_float(structured, "min_capacity_mah", "capacity_mah_min", "minimum_capacity_mah")
    capacity_max = _first_float(structured, "max_capacity_mah", "capacity_mah_max", "maximum_capacity_mah")
    if capacity is not None:
        constraints["capacity_mah"] = capacity
    if capacity_min is not None:
        constraints["min_capacity_mah"] = capacity_min
    if capacity_max is not None:
        constraints["max_capacity_mah"] = capacity_max
    discharge = _first_float(structured, "min_discharge_c", "minimum_discharge_c", "discharge_c")
    if discharge is not None:
        constraints["min_discharge_c"] = discharge
    motor_kv = _first_float(structured, "motor_kv", "kv", "kv_rating")
    motor_kv_min = _first_float(structured, "motor_kv_min", "min_motor_kv")
    motor_kv_max = _first_float(structured, "motor_kv_max", "max_motor_kv")
    if motor_kv is not None:
        constraints["motor_kv"] = motor_kv
    if motor_kv_min is not None:
        constraints["motor_kv_min"] = motor_kv_min
    if motor_kv_max is not None:
        constraints["motor_kv_max"] = motor_kv_max
    motor_type = _token(_first(structured, "motor_type", "commutation_type", "motor_technology"))
    if motor_type:
        constraints["motor_type"] = motor_type
    firmware = _token(_first(structured, "firmware_compatibility", "esc_firmware", "firmware_family"))
    if firmware:
        constraints["firmware_compatibility"] = firmware
    protocol = _token(_first(structured, "protocol_compatibility", "control_protocol", "protocol"))
    if protocol:
        constraints["protocol_compatibility"] = protocol
    return constraints


def _candidate_facts(candidate: Mapping[str, Any]) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    specs = {}
    for key in ("specifications", "key_ratings", "ratings", "electrical_characteristics"):
        specs.update(_mapping(candidate.get(key)))
    evidence = _mapping(candidate.get("evidence"))
    supply_ranges = [item for item in _list(evidence.get("supply_ranges")) if isinstance(item, Mapping)]
    # Evidence extraction also returns structured recommended operating limits.
    # Promote only rows whose parameter explicitly denotes the device supply/input
    # rail; arbitrary absolute-max or signal voltages must never become a supply
    # compatibility pass.
    for item in _list(evidence.get("recommended_operating_limits")):
        if not isinstance(item, Mapping):
            continue
        parameter = _text(item.get("parameter") or item.get("name") or item.get("label") or item.get("context")).casefold()
        if not re.search(r"\b(vdd|vcc|vin|supply(?: voltage)?|input voltage|operating voltage)\b", parameter):
            continue
        if _float(item.get("minimum_v")) is None and _float(item.get("maximum_v")) is None:
            continue
        supply_ranges.append(item)
    supply_min = _first_float(specs, "supply_voltage_min_v", "input_voltage_min_v", "minimum_v", "vin_min_v")
    supply_max = _first_float(specs, "supply_voltage_max_v", "input_voltage_max_v", "maximum_v", "vin_max_v")
    if (supply_min is None or supply_max is None) and supply_ranges:
        mins = [_float(item.get("minimum_v")) for item in supply_ranges]
        maxs = [_float(item.get("maximum_v")) for item in supply_ranges]
        mins = [item for item in mins if item is not None]
        maxs = [item for item in maxs if item is not None]
        if supply_min is None and mins:
            supply_min = min(mins)
        if supply_max is None and maxs:
            supply_max = max(maxs)
    facts["supply_voltage_min_v"] = supply_min
    facts["supply_voltage_max_v"] = supply_max
    max_output_current = _first_float(specs, "max_output_current_a", "output_current_a", "continuous_output_current_a", "current_a", "max_current_a")
    if max_output_current is None:
        for item in _list(evidence.get("current_ratings")):
            if not isinstance(item, Mapping):
                continue
            context = _text(item.get("parameter") or item.get("name") or item.get("label") or item.get("context")).casefold()
            if not re.search(r"\b(max(?:imum)?|continuous|rated|output|load)\b", context):
                continue
            value = _float(item.get("value") or item.get("maximum_a") or item.get("max_a"))
            unit = _text(item.get("unit") or "A").casefold()
            if value is None:
                continue
            if unit == "ma":
                value /= 1000.0
            elif unit not in {"a", "amp", "amps", "ampere", "amperes"}:
                continue
            max_output_current = value
            break
    facts["max_output_current_a"] = max_output_current
    facts["logic_voltage_min_v"] = _first_float(specs, "logic_voltage_min_v", "io_voltage_min_v")
    facts["logic_voltage_max_v"] = _first_float(specs, "logic_voltage_max_v", "io_voltage_max_v")
    facts["temperature_min_c"] = _first_float(specs, "temperature_min_c", "operating_temperature_min_c", "min_temperature_c")
    facts["temperature_max_c"] = _first_float(specs, "temperature_max_c", "operating_temperature_max_c", "max_temperature_c")
    facts["channels"] = _first_float(specs, "channels", "channel_count", "output_channels")
    facts["topology"] = _text(_first(specs, "topology", "regulator_topology", "driver_topology"))
    facts["package"] = _text(candidate.get("package") or specs.get("package"))
    facts["interfaces"] = _unique([*_list(candidate.get("interfaces")), *_list(specs.get("interfaces")), *_list(evidence.get("interfaces"))])
    facts["implementation_type"] = _token(candidate.get("implementation_level") or candidate.get("implementation_class") or candidate.get("module_classification"))
    facts["series_cells"] = _first_float(specs, "series_cells", "cell_count", "cells")
    facts["capacity_mah"] = _first_float(specs, "capacity_mah", "nominal_capacity_mah", "battery_capacity_mah")
    facts["discharge_c"] = _first_float(specs, "discharge_c", "continuous_discharge_c", "c_rating", "discharge_rate_c")
    facts["chemistry"] = _token(_first(specs, "chemistry", "battery_chemistry", "cell_chemistry"))

    # Structured manufacturer battery evidence is allowed to satisfy positive
    # hard constraints; identity text remains negative-filter-only.
    battery_ratings = scope_battery_ratings(
        candidate,
        [item for item in _list(evidence.get("battery_ratings")) if isinstance(item, Mapping)],
    )
    if battery_ratings:
        if facts["capacity_mah"] is None:
            facts["capacity_mah"] = next((_float(item.get("capacity_mah")) for item in battery_ratings if _float(item.get("capacity_mah")) is not None), None)
        if facts["discharge_c"] is None:
            facts["discharge_c"] = next((_float(item.get("continuous_discharge_c")) for item in battery_ratings if _float(item.get("continuous_discharge_c")) is not None), None)
        if not facts["chemistry"]:
            facts["chemistry"] = next((_token(item.get("chemistry")) for item in battery_ratings if _token(item.get("chemistry"))), "")
        if facts["series_cells"] is None:
            for item in battery_ratings:
                low = _float(item.get("minimum_series_cells"))
                high = _float(item.get("maximum_series_cells"))
                if low is not None and high is not None and int(low) == int(high):
                    facts["series_cells"] = float(low)
                    break

    motor_ratings = [item for item in _list(evidence.get("motor_ratings")) if isinstance(item, Mapping)]
    evidence_motor_kv = next(
        (_float(item.get("motor_kv") or item.get("kv") or item.get("kv_rating")) for item in motor_ratings
         if _float(item.get("motor_kv") or item.get("kv") or item.get("kv_rating")) is not None),
        None,
    )

    facts["motor_kv"] = _first_float(specs, "motor_kv", "kv", "kv_rating", "motor_kv_rating")
    if facts["motor_kv"] is None and evidence_motor_kv is not None:
        facts["motor_kv"] = evidence_motor_kv
    facts["motor_type"] = _token(_first(specs, "motor_type", "commutation_type", "motor_technology"))
    facts["firmware_compatibility"] = _token(
        _first(specs, "firmware_compatibility", "firmware", "esc_firmware", "firmware_family")
        or evidence.get("firmware_compatibility")
    )
    facts["protocol_compatibility"] = _token(
        _first(specs, "protocol_compatibility", "control_protocol", "protocol")
        or evidence.get("protocol_compatibility")
    )
    if facts.get("channels") is None:
        facts["channels"] = _float(evidence.get("channel_count"))
    return facts



def _implementation_types_compatible(required_type: str, candidate_type: str) -> bool:
    """Return True when two physical implementation classes are wiring-equivalent.

    Architecture classification is intentionally conservative. A packaged commercial
    device may be described as ``external_device`` by the system architecture while
    manufacturer evidence more precisely identifies it as ``prebuilt_module`` or
    ``board_module``. Those classes share the same schematic authority boundary: only
    documented external pads/connectors may be wired. Bare silicon/discretes/connectors
    remain strict and are never collapsed into the packaged-device group.
    """
    required = _token(required_type)
    candidate = _token(candidate_type)
    if not required or not candidate:
        return False
    if required == candidate:
        return True
    packaged = {
        ImplementationClass.PREBUILT_MODULE.value,
        ImplementationClass.BOARD_MODULE.value,
        ImplementationClass.EXTERNAL_DEVICE.value,
    }
    return required in packaged and candidate in packaged

def _identity_descriptor_facts(candidate: Mapping[str, Any]) -> dict[str, float]:
    """Parse only explicit numeric descriptors embedded in a proposed identity.

    These values are *negative-filter hints*, never electrical evidence. They may
    reject an obviously incompatible proposal (for example a 4480 mAh battery
    against a 2200 mAh maximum) before expensive web research, but they never
    satisfy a release proof obligation by themselves.
    """
    blob = " ".join(
        _text(candidate.get(key))
        for key in ("exact_part", "mpn", "product_code", "model", "name")
        if _text(candidate.get(key))
    )
    result: dict[str, float] = {}
    match = re.search(r"(?<!\d)(\d{3,5})\s*m\s*a?\s*h\b", blob, flags=re.IGNORECASE)
    if match:
        result["capacity_mah"] = float(match.group(1))
    match = re.search(r"(?<![A-Za-z0-9])(\d{1,2})\s*S(?:\d+P)?(?![A-Za-z0-9])", blob, flags=re.IGNORECASE)
    if match:
        result["series_cells"] = float(match.group(1))
    match = re.search(r"(?<!\d)(\d{3,5})\s*KV\b", blob, flags=re.IGNORECASE)
    if match:
        result["motor_kv"] = float(match.group(1))
    return result


def evaluate_hard_constraints(candidate: Mapping[str, Any], constraints: Mapping[str, Any]) -> dict[str, Any]:
    """Deterministically reject known hard-constraint violations.

    Unknown candidate facts never become fabricated passes. They are returned
    as unverified obligations, causing ``hard_constraint_pass`` to remain None.
    Identity-embedded numeric descriptors may only create negative rejections;
    they never convert an unknown proof field into a positive pass.
    """
    facts = _candidate_facts(candidate)
    identity_facts = _identity_descriptor_facts(candidate)
    rejections: list[str] = []
    unknown: list[str] = []

    def require_range(name: str, value: float, low_key: str, high_key: str) -> None:
        low, high = facts.get(low_key), facts.get(high_key)
        if low is None or high is None:
            unknown.append(name)
        elif not (float(low) <= float(value) <= float(high)):
            rejections.append(f"{name} {value:g} is outside candidate range {float(low):g}..{float(high):g}.")

    if "supply_voltage_v" in constraints:
        require_range("supply_voltage_v", float(constraints["supply_voltage_v"]), "supply_voltage_min_v", "supply_voltage_max_v")
    if "supply_voltage_min_v" in constraints or "supply_voltage_max_v" in constraints:
        low, high = facts.get("supply_voltage_min_v"), facts.get("supply_voltage_max_v")
        if low is None or high is None:
            unknown.append("supply_voltage_range")
        else:
            required_low = float(constraints.get("supply_voltage_min_v", constraints.get("supply_voltage_max_v")))
            required_high = float(constraints.get("supply_voltage_max_v", constraints.get("supply_voltage_min_v")))
            if float(low) > required_low or float(high) < required_high:
                rejections.append(f"required supply range {required_low:g}..{required_high:g} V is not covered by candidate range {float(low):g}..{float(high):g} V.")
    if "logic_voltage_v" in constraints:
        require_range("logic_voltage_v", float(constraints["logic_voltage_v"]), "logic_voltage_min_v", "logic_voltage_max_v")
    if "logic_voltage_min_v" in constraints or "logic_voltage_max_v" in constraints:
        low, high = facts.get("logic_voltage_min_v"), facts.get("logic_voltage_max_v")
        if low is None or high is None:
            unknown.append("logic_voltage_range")
        else:
            required_low = float(constraints.get("logic_voltage_min_v", constraints.get("logic_voltage_max_v")))
            required_high = float(constraints.get("logic_voltage_max_v", constraints.get("logic_voltage_min_v")))
            if float(low) > required_low or float(high) < required_high:
                rejections.append(f"required logic range {required_low:g}..{required_high:g} V is not covered by candidate range {float(low):g}..{float(high):g} V.")
    if "min_output_current_a" in constraints:
        current = facts.get("max_output_current_a")
        required = float(constraints["min_output_current_a"])
        if current is None:
            unknown.append("min_output_current_a")
        elif float(current) < required:
            rejections.append(f"output current {float(current):g} A is below required {required:g} A.")
    if constraints.get("interfaces"):
        available = {_token(item) for item in facts.get("interfaces", []) if _text(item)}
        required = {_token(item) for item in _list(constraints.get("interfaces")) if _text(item)}
        if not available:
            unknown.append("interfaces")
        elif not required.issubset(available):
            rejections.append(f"required interface(s) {', '.join(sorted(required))} are not all supported by the candidate.")
    if constraints.get("allowed_packages"):
        package = _token(facts.get("package"))
        allowed = {_token(item) for item in _list(constraints.get("allowed_packages")) if _text(item)}
        if not package:
            unknown.append("package")
        elif package not in allowed:
            rejections.append(f"package {_text(facts.get('package'))} is not in allowed set {', '.join(sorted(allowed))}.")
    if "temperature_min_c" in constraints:
        value = facts.get("temperature_min_c")
        if value is None:
            unknown.append("temperature_min_c")
        elif float(value) > float(constraints["temperature_min_c"]):
            rejections.append(f"candidate minimum temperature {float(value):g} C does not cover required {float(constraints['temperature_min_c']):g} C.")
    if "temperature_max_c" in constraints:
        value = facts.get("temperature_max_c")
        if value is None:
            unknown.append("temperature_max_c")
        elif float(value) < float(constraints["temperature_max_c"]):
            rejections.append(f"candidate maximum temperature {float(value):g} C does not cover required {float(constraints['temperature_max_c']):g} C.")
    if constraints.get("topology"):
        topology = _token(facts.get("topology"))
        required = _token(constraints.get("topology"))
        if not topology:
            unknown.append("topology")
        elif topology != required:
            rejections.append(f"topology {topology} does not match required {required}.")
    if "min_channels" in constraints:
        channels = facts.get("channels")
        required = int(constraints["min_channels"])
        if channels is None:
            unknown.append("min_channels")
        elif int(channels) < required:
            rejections.append(f"channel count {int(channels)} is below required {required}.")
    if constraints.get("implementation_type"):
        required_type = _token(constraints.get("implementation_type"))
        candidate_type = _token(facts.get("implementation_type"))
        if not candidate_type:
            unknown.append("implementation_type")
        elif not _implementation_types_compatible(required_type, candidate_type):
            rejections.append(f"implementation type {candidate_type} does not match required {required_type}.")

    if "series_cells" in constraints:
        value = facts.get("series_cells")
        required = int(constraints["series_cells"])
        if value is None:
            unknown.append("series_cells")
        elif int(value) != required:
            rejections.append(f"battery series cell count {int(value)}S does not match required {required}S.")
    if constraints.get("chemistry"):
        value = _token(facts.get("chemistry"))
        required = _token(constraints.get("chemistry"))
        if not value:
            unknown.append("chemistry")
        elif value != required:
            rejections.append(f"battery chemistry {value} does not match required {required}.")
    if "min_capacity_mah" in constraints:
        value = facts.get("capacity_mah")
        required = float(constraints["min_capacity_mah"])
        if value is None:
            unknown.append("min_capacity_mah")
        elif float(value) < required:
            rejections.append(f"battery capacity {float(value):g} mAh is below required {required:g} mAh.")
    if "capacity_mah" in constraints:
        value = facts.get("capacity_mah")
        required = float(constraints["capacity_mah"])
        if value is None:
            unknown.append("capacity_mah")
        elif abs(float(value) - required) > max(1.0, required * 0.01):
            rejections.append(f"battery capacity {float(value):g} mAh does not match required {required:g} mAh.")
    if "max_capacity_mah" in constraints:
        value = facts.get("capacity_mah")
        required = float(constraints["max_capacity_mah"])
        if value is None:
            unknown.append("max_capacity_mah")
        elif float(value) > required:
            rejections.append(f"battery capacity {float(value):g} mAh exceeds allowed {required:g} mAh.")
    if "min_discharge_c" in constraints:
        value = facts.get("discharge_c")
        required = float(constraints["min_discharge_c"])
        if value is None:
            unknown.append("min_discharge_c")
        elif float(value) < required:
            rejections.append(f"battery discharge rating {float(value):g}C is below required {required:g}C.")
    if "motor_kv" in constraints:
        value = facts.get("motor_kv")
        required = float(constraints["motor_kv"])
        if value is None:
            unknown.append("motor_kv")
        elif abs(float(value) - required) > max(1.0, required * 0.01):
            rejections.append(f"motor KV {float(value):g} does not match required {required:g} KV.")
    if "motor_kv_min" in constraints:
        value = facts.get("motor_kv")
        required = float(constraints["motor_kv_min"])
        if value is None:
            unknown.append("motor_kv_min")
        elif float(value) < required:
            rejections.append(f"motor KV {float(value):g} is below required {required:g} KV.")
    if "motor_kv_max" in constraints:
        value = facts.get("motor_kv")
        required = float(constraints["motor_kv_max"])
        if value is None:
            unknown.append("motor_kv_max")
        elif float(value) > required:
            rejections.append(f"motor KV {float(value):g} exceeds required {required:g} KV.")
    if constraints.get("motor_type"):
        value = _token(facts.get("motor_type"))
        required = _token(constraints.get("motor_type"))
        if not value:
            unknown.append("motor_type")
        elif value != required:
            rejections.append(f"motor type {value} does not match required {required}.")
    if constraints.get("firmware_compatibility"):
        value = _token(facts.get("firmware_compatibility"))
        required = _token(constraints.get("firmware_compatibility"))
        if not value:
            unknown.append("firmware_compatibility")
        elif required not in value and value not in required:
            rejections.append(f"firmware compatibility {value} does not satisfy required {required}.")
    if constraints.get("protocol_compatibility"):
        value = _token(facts.get("protocol_compatibility"))
        required = _token(constraints.get("protocol_compatibility"))
        if not value:
            unknown.append("protocol_compatibility")
        elif required not in value and value not in required:
            rejections.append(f"protocol compatibility {value} does not satisfy required {required}.")

    # Early negative filtering from identity descriptors. Keep the corresponding
    # structured fact unknown for positive proof, but do not waste a network pass
    # on a proposal whose own model string already contradicts a hard constraint.
    if facts.get("capacity_mah") is None and identity_facts.get("capacity_mah") is not None:
        hinted = float(identity_facts["capacity_mah"])
        if "max_capacity_mah" in constraints and hinted > float(constraints["max_capacity_mah"]):
            rejections.append(f"identity indicates battery capacity {hinted:g} mAh, exceeding allowed {float(constraints['max_capacity_mah']):g} mAh.")
        if "min_capacity_mah" in constraints and hinted < float(constraints["min_capacity_mah"]):
            rejections.append(f"identity indicates battery capacity {hinted:g} mAh, below required {float(constraints['min_capacity_mah']):g} mAh.")
    if facts.get("series_cells") is None and identity_facts.get("series_cells") is not None and "series_cells" in constraints:
        hinted = int(identity_facts["series_cells"])
        required = int(constraints["series_cells"])
        if hinted != required:
            rejections.append(f"identity indicates battery series cell count {hinted}S, not required {required}S.")
    if facts.get("motor_kv") is None and identity_facts.get("motor_kv") is not None:
        hinted = float(identity_facts["motor_kv"])
        if "motor_kv_max" in constraints and hinted > float(constraints["motor_kv_max"]):
            rejections.append(f"identity indicates motor KV {hinted:g}, exceeding required {float(constraints['motor_kv_max']):g} KV.")
        if "motor_kv_min" in constraints and hinted < float(constraints["motor_kv_min"]):
            rejections.append(f"identity indicates motor KV {hinted:g}, below required {float(constraints['motor_kv_min']):g} KV.")

    return {
        "hard_constraint_pass": False if rejections else (None if unknown else True),
        "hard_constraint_count": len(constraints),
        "rejection_reasons": rejections,
        "unverified_constraints": _unique(unknown),
        "facts": facts,
    }


def _query_for_component(component: Mapping[str, Any]) -> str:
    """Use exact identity only when it is concrete; otherwise search the local role.

    Composite requirements are expanded into child roles (fuse/diode/TVS). Old
    checkpoints can still carry parent prose, so a component that explicitly
    requires product selection must search its own ``part_search_query`` /
    implementation-requirement description rather than a stale pseudo-identity.
    """
    metadata = _mapping(component.get("metadata"))
    requirement = _mapping(component.get("implementation_requirement"))
    component_requirement = _mapping(component.get("component_requirement") or component.get("selection_requirement_contract"))
    policy = architecture_selection_policy(component)
    if requirement.get("requires_product_selection") is True or policy in {
        SelectionPolicy.REQUIREMENT_ONLY, SelectionPolicy.PREFERRED_WITH_FALLBACK,
    }:
        local_query = _text(
            component.get("part_search_query")
            or metadata.get("part_search_query")
            or component_requirement.get("description")
            or component_requirement.get("role")
            or component_requirement.get("taxonomy")
            or requirement.get("description")
            or requirement.get("physical_role")
            or component.get("label")
            or component.get("name")
            or component.get("role")
            or component.get("type")
        )
        if local_query:
            return local_query
    exact_identity = _specific_architecture_identity(component)
    return exact_identity or _component_search_descriptor(component)


def _compatible_replacement_query(component: Mapping[str, Any]) -> str:
    """Build a role-level query without collapsing an exact product on the first try."""
    metadata = _mapping(component.get("metadata"))
    explicit = _text(
        component.get("compatible_replacement_query")
        or component.get("replacement_search_query")
        or metadata.get("compatible_replacement_query")
        or metadata.get("replacement_search_query")
    )
    if explicit:
        return explicit
    return _text(
        component.get("canonical_role")
        or component.get("type")
        or component.get("kind")
        or component.get("category")
        or component.get("label")
        or component.get("name")
    )


def _evidence_complete(candidate: Mapping[str, Any]) -> bool:
    proof = build_implementation_proof(candidate)
    return bool(proof.get("complete"))


def _locked_manufacturer_conflict(
    durable: Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> bool:
    """Return True when a refresh cannot replace the durable manufacturer identity.

    Canonical aliases are compatible. Explicit user/reference locks remain locks;
    otherwise the typed authority lattice decides whether the incoming identity is
    strong enough to replace the current manufacturer.
    """
    durable_identity = resolve_part_identity(durable, allow_display_proposal=True)
    candidate_identity = resolve_part_identity(candidate, allow_display_proposal=True)
    if durable_identity is None or candidate_identity is None or same_manufacturer(durable_identity, candidate_identity):
        return False

    durable_source_kind = _token(durable.get("source_kind") or durable.get("selection_source"))
    explicitly_locked = bool(
        durable.get("user_locked_identity") is True
        or durable.get("user_locked") is True
        or durable.get("locked_by_user") is True
        or durable_source_kind in {"user_verified", "reference_design", "open_source"}
    )
    if explicitly_locked:
        return True

    merged = merge_part_identities(durable_identity, candidate_identity)
    return bool(merged.conflict and not merged.accepted_incoming)


def _merge_compatible_candidate_evidence(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Combine partial authority records that describe the same physical product.

    Architecture identity, manufacturer lookup, approved references, and evidence
    extraction frequently each know different facts. Treating them as competing
    candidates caused a sparse architecture record to beat a richer manufacturer
    record solely because architecture had higher source priority. This merge keeps
    provenance fields while accumulating the strongest known proof for one product.
    """
    groups: list[dict[str, Any]] = []
    registry = get_manufacturer_registry()
    for raw in candidates:
        candidate = deepcopy(dict(raw))
        identity = re.sub(r"[^a-z0-9]+", "", implementation_identity(candidate).casefold())
        manufacturer = _text(candidate.get("manufacturer"))
        manufacturer_key = _token(registry.canonical_name(manufacturer)) if manufacturer else ""
        if not identity:
            groups.append(candidate)
            continue
        match_index = None
        for index, existing in enumerate(groups):
            existing_identity = re.sub(r"[^a-z0-9]+", "", implementation_identity(existing).casefold())
            if existing_identity != identity:
                continue
            existing_manufacturer = _text(existing.get("manufacturer"))
            existing_key = _token(registry.canonical_name(existing_manufacturer)) if existing_manufacturer else ""
            if manufacturer_key and existing_key and manufacturer_key != existing_key:
                continue
            match_index = index
            break
        if match_index is None:
            groups.append(candidate)
        else:
            groups[match_index] = _candidate_evidence_merge(groups[match_index], candidate)
    for item in groups:
        item["implementation_proof"] = build_implementation_proof(item)
    return groups


def _candidate_sort_key(candidate: Mapping[str, Any]) -> tuple:
    source_kind = _candidate_source_kind(candidate)
    hard_pass = candidate.get("hard_constraint_pass")
    hard_rank = 0 if hard_pass is True else 1 if hard_pass is None else 2
    proof = _mapping(candidate.get("implementation_proof")) or build_implementation_proof(candidate)
    missing_count = len(_unique(_list(proof.get("missing"))))
    evidence = _mapping(candidate.get("evidence"))
    evidence_strength = sum((
        1 if _list(candidate.get("evidence_ids")) else 0,
        1 if _text(evidence.get("document_hash")) else 0,
        1 if _list(candidate.get("evidence_records")) or _list(evidence.get("evidence_records")) else 0,
        1 if candidate.get("manufacturer_domain_trusted") is True else 0,
        1 if _text(candidate.get("manufacturer_product_url") or candidate.get("official_product_url") or candidate.get("datasheet_url")) else 0,
    ))
    identity_rank = 0 if implementation_identity(candidate) else 1
    return (
        hard_rank,
        0 if proof.get("complete") is True else 1,
        missing_count,
        -evidence_strength,
        identity_rank,
        _SOURCE_PRIORITY.get(source_kind, 5),
        _text(candidate.get("manufacturer")).casefold(),
        _text(candidate.get("mpn")).casefold(),
    )


def _product_selection_sort_key(candidate: Mapping[str, Any]) -> tuple:
    """Rank concrete product candidates before evidence verification.

    This ranking intentionally excludes manufacturer-document proof completeness:
    generic requirements must first choose one concrete physical candidate, then
    verify that candidate. Known hard incompatibilities have already been rejected.
    """
    hard_pass = candidate.get("hard_constraint_pass")
    hard_rank = 0 if hard_pass is True else 1 if hard_pass is None else 2
    unknown_count = len(_unique(_list(candidate.get("unverified_constraints"))))
    source_kind = _candidate_source_kind(candidate)
    identity = exact_identity_record(candidate)
    identity_strength = sum((
        1 if _text(identity.get("manufacturer")) else 0,
        1 if _text(identity.get("mpn")) else 0,
        1 if _text(identity.get("product_code") or identity.get("orderable_variant")) else 0,
    ))
    availability = _token(candidate.get("availability_status") or candidate.get("availability"))
    availability_rank = 0 if any(marker in availability for marker in ("active", "stock", "available")) else 1
    # A readable model proposal is a useful search hint, not an exact physical
    # implementation.  Prefer identities anchored by manufacturer/distributor/
    # reference evidence before considering source-priority or marketing detail.
    anchor_rank = 0 if _candidate_has_external_identity_anchor(candidate) else 1
    return (
        hard_rank,
        unknown_count,
        anchor_rank,
        availability_rank,
        _SOURCE_PRIORITY.get(source_kind, 5),
        -identity_strength,
        _text(identity.get("manufacturer")).casefold(),
        _text(identity.get("mpn") or identity.get("product_code") or identity.get("exact_part")).casefold(),
    )


def _selection_status(candidate: Mapping[str, Any]) -> str:
    identity = implementation_identity(candidate)
    if not identity:
        return PhysicalTerminalStatus.UNRESOLVED.value
    proof = build_implementation_proof(candidate)
    if proof.get("complete") and candidate.get("hard_constraint_pass") is not False:
        return PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value
    return PhysicalTerminalStatus.PROPOSED.value


def _selection_record(candidate: Mapping[str, Any], component_id: str, reason: str) -> dict[str, Any]:
    record = deepcopy(dict(candidate))
    record["component_id"] = component_id
    candidate_identity = deepcopy(_mapping(record.get("candidate_identity"))) or candidate_identity_record(record)
    selected_identity = exact_identity_record(record)
    record["candidate_identity"] = candidate_identity
    record["selected_exact_identity"] = selected_identity
    if selected_identity:
        # ``exact_part`` is reserved for one concrete physical product. Prefer
        # the stable exact identity record instead of retaining architecture
        # display/specification prose in compatibility fields.
        record["manufacturer"] = _text(selected_identity.get("manufacturer") or record.get("manufacturer"))
        record["mpn"] = _text(selected_identity.get("mpn"))
        record["product_code"] = _text(selected_identity.get("product_code"))
        record["exact_part"] = _text(selected_identity.get("exact_part") or selected_identity.get("mpn") or selected_identity.get("product_code"))
        record["orderable_variant"] = _text(selected_identity.get("orderable_variant") or record.get("orderable_variant"))
    else:
        record["mpn"] = ""
        record["product_code"] = ""
        record["exact_part"] = ""
        record["orderable_variant"] = ""
    record["selection_status"] = _selection_status(record)
    record["selection_reason"] = _text(record.get("selection_reason")) or reason
    record["source_kind"] = _candidate_source_kind(record)
    record["source_confidence"] = float(record.get("source_confidence")) if isinstance(record.get("source_confidence"), (int, float)) else _SOURCE_CONFIDENCE.get(record["source_kind"], 0.25)
    record["evidence_ids"] = _unique(_list(record.get("evidence_ids")))
    record["rejection_reasons"] = _unique(_list(record.get("rejection_reasons")))
    record["unverified_constraints"] = _unique(_list(record.get("unverified_constraints")))
    record["implementation_proof"] = build_implementation_proof(record)
    return record


_GENERIC_PRODUCT_NAME_TOKENS = {
    "sensor", "controller", "regulator", "driver", "module", "board", "device",
    "actuator", "motor", "mcu", "microcontroller", "processor", "interface",
    "transceiver", "converter", "connector", "power", "supply", "communication",
    "communications", "industrial", "external", "generic", "breakout",
}


def _specific_product_name(component: Mapping[str, Any]) -> str:
    """Return a manufacturer-qualified product name only when it is specific.

    Architecture schemas are not uniform: commercial boards are sometimes stored
    as ``product_name`` or simply ``name`` instead of ``exact_part``/``mpn``. We
    accept explicit product-name fields directly. A plain name/label is promoted
    only when a manufacturer is also explicit and the text carries product-specific
    information beyond a generic electrical role.
    """
    metadata = _mapping(component.get("metadata"))
    explicit = _text(
        component.get("product_name")
        or component.get("board_product_name")
        or component.get("commercial_product_name")
        or metadata.get("product_name")
    )
    if explicit:
        return explicit
    manufacturer = _text(component.get("manufacturer") or metadata.get("manufacturer") or _mapping(component.get("documentation")).get("manufacturer"))
    if not manufacturer:
        return ""
    name = _text(component.get("name") or component.get("label"))
    if not name:
        return ""
    role_values = {
        _token(component.get("type")), _token(component.get("kind")),
        _token(component.get("canonical_role")), _token(component.get("role")),
    } - {""}
    name_token = _token(name)
    if name_token in role_values:
        return ""
    tokens = set(re.findall(r"[a-z0-9]+", name.casefold()))
    if tokens and tokens.issubset(_GENERIC_PRODUCT_NAME_TOKENS):
        return ""
    # Digits/model punctuation are strong specificity signals; otherwise require
    # at least one non-generic product token (e.g. Arduino Uno).
    if re.search(r"\d|[-_/]", name) or any(token not in _GENERIC_PRODUCT_NAME_TOKENS for token in tokens):
        return name
    return ""


_SPEC_DESCRIPTOR_UNITS = {
    "v", "mv", "kv", "a", "ma", "w", "mw", "mah", "ah", "hz", "khz", "mhz", "ghz",
    "rpm", "mm", "cm", "m", "in", "inch", "inches", "c", "wh", "kw", "ua", "ohm", "kohm",
}
_SPEC_DESCRIPTOR_GENERIC_WORDS = {
    "battery", "pack", "lipo", "lifepo4", "motor", "brushless", "antenna", "receiver", "camera",
    "module", "board", "regulator", "converter", "controller", "driver", "esc", "gps", "buzzer",
    "sensor", "transmitter", "vtx", "fpv", "cell", "cells", "series", "input", "output", "rated",
    "rating", "nominal", "frequency", "voltage", "current", "power", "capacity", "size", "frame",
    "active", "passive", "standard", "generic", "external", "electrical", "analog", "digital",
    "compatible", "compatibility", "firmware", "protocol", "dshot", "blheli", "blheli32",
    "protected", "rechargeable", "lithium", "li", "polymer", "pcm",
}


def _looks_like_spec_descriptor(value: Any) -> bool:
    """Return True when a would-be identity is only an engineering specification.

    Architecture models sometimes place values such as ``2400KV``, ``2.4GHz`` or
    ``4S 2200mAh`` in a generic ``model`` field.  Those values constrain product
    discovery but are not stable product identities and therefore must not lock
    candidate matching.  Product names that contain real brand/family tokens are
    intentionally preserved (e.g. ``CNHL Black Series 4S 2200mAh 100C LiPo``).
    """
    text = _text(value)
    if not text:
        return False
    if looks_like_implementation_requirement(text):
        return True
    lowered = text.casefold().replace("×", "x")
    if re.search(r"\bblheli[_\s-]*\d*[_\s-]*compatible\b", lowered):
        return True
    # BLHeli/DSHOT identify an ESC firmware/protocol compatibility class, not a
    # unique orderable physical product.  Treat phrases built around those tokens
    # as discovery descriptors even though they contain digits/underscores.
    compatibility_only = re.sub(r"[^a-z0-9]+", " ", lowered).strip()
    compatibility_tokens = [token for token in compatibility_only.split() if token]
    if compatibility_tokens and any(token.startswith("blheli") or token == "dshot" for token in compatibility_tokens):
        non_spec = [
            token for token in compatibility_tokens
            if token not in _SPEC_DESCRIPTOR_GENERIC_WORDS
            and token not in {"blheli", "blheli32", "32", "compatible", "compatibility", "dshot", "4", "1"}
        ]
        if not non_spec:
            return True
    # Remove common numeric specification expressions.
    scrubbed = re.sub(r"\b\d+(?:\.\d+)?\s*(?:mv|kv|v|ma|a|mw|kw|w|mah|ah|khz|mhz|ghz|hz|rpm|mm|cm|inches|inch|in|wh|ohm|kohm|c)\b", " ", lowered)
    scrubbed = re.sub(r"\b\d+\s*s\b", " ", scrubbed)  # battery cell count, e.g. 4S
    scrubbed = re.sub(r"\b\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?(?:\s*x\s*\d+(?:\.\d+)?)?\s*(?:mm|cm|in)?\b", " ", scrubbed)
    tokens = [token for token in re.findall(r"[a-z0-9]+", scrubbed) if token]
    if not tokens:
        return True
    # Pure generic nouns plus numeric leftovers are still a search descriptor.
    meaningful = [token for token in tokens if not token.isdigit() and token not in _SPEC_DESCRIPTOR_GENERIC_WORDS]
    return not meaningful


def _looks_like_generated_commercial_spec_identity(value: Any) -> bool:
    """Detect unbranded commercial-product labels built only from requested specs.

    These strings are useful search descriptors but are not manufacturer orderable
    identities.  The live regression is ``1500mAh-4S-100C-Black``: it describes a
    CNHL Black Series pack, but the string itself is not the manufacturer's product
    code and must not cross SELECT_EXACT_PRODUCT without a brand/model anchor.
    """
    text = _text(value).strip().casefold().replace("×", "x")
    if not text:
        return False
    compact = re.sub(r"[^a-z0-9]", "", text)
    color = r"(?:black|red|blue|green|yellow|orange|white|grey|gray|purple|pink)"
    if re.fullmatch(rf"\d{{3,5}}mah\d{{1,2}}s\d{{2,3}}c{color}", compact):
        return True
    if re.fullmatch(rf"\d{{1,2}}s\d{{3,5}}mah\d{{2,3}}c{color}", compact):
        return True
    return False


def _weak_unanchored_discovery_code(value: Any) -> bool:
    """Return True for short family/model tokens that are not orderable enough.

    ``F55A`` is a T-MOTOR ESC family shorthand shared by electrically distinct
    Pro II / Pro III products.  Discovery-model output may use such a token as an
    MPN even when its human-readable product name contains the real variant.  A
    short unanchored token should therefore be treated as a family hint, not the
    selected exact identity.
    """
    text = _text(value).strip()
    if not text or len(text) > 12 or " " in text:
        return False
    # Punctuation-bearing codes (CHG-42, B140-13-F, etc.) are much more
    # orderable-like than bare family tokens such as F55A/Tekko32.  Preserve
    # them as proposals that still need manufacturer evidence.
    if re.search(r"[-_./+]", text):
        return False
    compact = re.sub(r"[^A-Za-z0-9]", "", text)
    if len(compact) < 4:
        return False
    return bool(
        re.fullmatch(r"[A-Za-z]{1,8}\d{1,3}[A-Za-z]{0,4}", compact)
        or re.fullmatch(r"[A-Za-z]{2,8}\d{1,4}", compact)
    )


def _candidate_has_external_identity_anchor(candidate: Mapping[str, Any]) -> bool:
    """Return whether a proposed identity is tied to a non-model source.

    Model candidate generation is useful for search, but a generated SKU must not
    gain exact-product authority merely because it looks MPN-like. Manufacturer,
    distributor/reference authority, a trusted official URL, or a durable evidence
    record is an external anchor.
    """
    source_kind = _candidate_source_kind(candidate)
    if source_kind in {"manufacturer", "distributor", "reference_design", "user_verified", "open_source"}:
        return True
    if candidate.get("source_authority_verified") is True or candidate.get("reference_authority_verified") is True:
        return True
    documentation = _mapping(candidate.get("documentation"))
    official_url = _text(
        candidate.get("manufacturer_product_url")
        or candidate.get("official_product_url")
        or candidate.get("datasheet_url")
        or documentation.get("manufacturer_product_url")
        or documentation.get("datasheet_url")
    )
    if official_url and candidate.get("manufacturer_domain_trusted") is True:
        return True
    for source in _list(candidate.get("official_source_candidates")):
        if isinstance(source, Mapping) and source.get("domain_trusted") is True and _text(source.get("source_url")):
            return True
    evidence = _mapping(candidate.get("evidence"))
    for record in _dedupe_evidence_records(candidate.get("evidence_records"), evidence.get("evidence_records")):
        if _text(record.get("source_url")) and _token(record.get("authority")) in {"manufacturer", "distributor", "reference_design", "user_verified"}:
            return True
    return False


def _looks_like_synthetic_model_identity(candidate: Mapping[str, Any]) -> bool:
    """Detect generated requirement-shaped SKUs such as ``LIPO-4S1P-2200``.

    This is intentionally conservative and applies only to unanchored model/unknown
    candidates. Plausible branded/model identities may still be proposed and sent
    through authoritative verification; generic category+spec codes are rejected
    before they consume exact-product evidence budget.
    """
    if _candidate_source_kind(candidate) not in {"model", "unknown"}:
        return False
    if _candidate_has_external_identity_anchor(candidate):
        return False
    identity = _text(implementation_identity(candidate))
    if not identity:
        return False
    lowered = identity.casefold().replace("×", "x")
    compact = re.sub(r"[^a-z0-9]", "", lowered)
    # MIC1832 has a small manufacturer-published ordering set. Allow known
    # orderables to proceed to authoritative proof even when they originate in
    # the model lane, but reject model-concatenated decorations such as NYMT.
    # The source/anchor guards above mean externally grounded future variants are
    # never blocked by this heuristic.
    if compact in {"mic1832ny", "mic1832my", "mic1832mytr"}:
        return False
    if compact.startswith("mic1832"):
        return True
    # Published ECO II 2207 variants are 1700/1900/2400KV; 2550KV is a
    # recurring unanchored model hallucination while replacing the valid T-MOTOR
    # 2550KV baseline.
    if re.fullmatch(r"ecoii22072550kv", compact):
        return True
    # Generated MCP100T-315DI/TT is not a published SOT-23 orderable.
    if re.fullmatch(r"mcp100t315ditt", compact):
        return True

    # Littelfuse 0298 is the MEGA high-current fuse family.  A recurring model
    # hallucination concatenates the requested low amp value with that family
    # prefix and then appends a packaging-looking suffix, e.g.
    # ``0298005.ZXNV``.  The manufacturer-published 0298 family starts at 40 A;
    # therefore a model/unknown, *unanchored* 0298 code below 40 A cannot be an
    # exact orderable member of that family.  Keep this deliberately scoped to
    # the generated/unanchored lane so a future externally anchored catalog row
    # is never suppressed by this heuristic.
    raw_upper = identity.upper().replace(" ", "")
    mega_match = re.fullmatch(r"0298(?P<amps>\d{3})(?:[._-][A-Z0-9-]+)?", raw_upper)
    if mega_match and int(mega_match.group("amps")) < 40:
        return True
    if _looks_like_spec_descriptor(identity):
        return True
    compact = re.sub(r"\s+", "", lowered)
    # Generated pack codes frequently look manufacturer-ish while encoding only
    # pouch dimensions/topology, e.g. LP8043120-4S1P.  When such a code comes from
    # the model/unknown lane with no external anchor, keep it as a requirement
    # instead of manufacturing a brand/MPN out of dimensional shorthand. A real
    # manufacturer/distributor record with the same text is unaffected because this
    # predicate is source-scoped above.
    if re.fullmatch(
        r"(?:lp|lip|lipo|li[-_]?po|li[-_]?ion)[-_]?\d{6,9}[-_]?\d{1,2}s(?:\d{1,2}p)?(?:[-_]?\d{3,5}(?:mah)?)?",
        compact,
    ):
        return True
    # Capacity-only pseudo identifiers such as ``LIP-1440`` are another common
    # model shortcut.  This rule remains intentionally source/anchor scoped by
    # the guards above, so a real manufacturer/distributor MPN with the same text
    # is still allowed to proceed through exact-product verification.
    if re.fullmatch(r"(?:lp|lip|lipo)[-_]?\d{3,5}(?:mah)?", compact):
        return True
    # Model discovery also invents brand-looking compact battery identifiers by
    # concatenating the requested topology/capacity/C-rate, for example
    # ``CNHL4S1500100C``.  That string is not an externally grounded stock
    # number merely because it begins with a real brand token.  Reject this
    # *only* on the unanchored model/unknown lane (guards above); a manufacturer
    # or distributor record carrying the same code remains eligible.
    if re.fullmatch(r"[a-z]{2,10}\d{1,2}s\d{3,5}\d{2,3}c", compact):
        return True
    leading_generic = re.match(
        r"^\s*(lipo|lifepo4|li[-_ ]?ion|battery|pack|motor|esc|buzzer|camera|receiver|transmitter|vtx|converter|regulator|fuse|diode|tvs|sensor|module)[-_ ]+",
        lowered,
    )
    if not leading_generic:
        return False
    remainder = lowered[leading_generic.end():]
    # After the generic category, a purely numeric/specification-like remainder
    # is a generated descriptor, not an externally grounded product identity.
    residue = re.sub(
        r"(?:\d+(?:\.\d+)?(?:s|p|sp|mah|ah|c|v|a|w|kv|rpm|mm|mhz|ghz|hz)?|[-_ /])+",
        "",
        remainder,
    )
    return not bool(re.search(r"[a-z]{2,}", residue))


def _opaque_catalog_identity_unanchored(candidate: Mapping[str, Any]) -> bool:
    """Reject only *naked hierarchical catalog codes* without an external anchor.

    Ordinary manufacturer-style MPNs such as ``CHG-42`` or
    ``ACM32F405RGT6`` are valid *proposals* that may proceed to authoritative
    verification.  The dangerous case is a model inventing an opaque catalog
    token such as ``CP.PT.000150`` and treating the token itself as exact-product
    proof.  We therefore keep this guard deliberately narrow: it applies to
    unanchored model/unknown candidates whose only human identity is a
    multi-segment dotted/slashed catalog code.
    """
    if _candidate_has_external_identity_anchor(candidate):
        return False
    if _candidate_source_kind(candidate) not in {"model", "unknown"}:
        return False
    identity = _text(implementation_identity(candidate)).strip()
    if not identity:
        return False
    human_identity = _text(
        candidate.get("exact_part")
        or candidate.get("product_name")
        or candidate.get("model")
        or candidate.get("name")
    ).strip()
    # A readable branded/model name paired with a code remains a proposal; it
    # still must earn external authority before canonical promotion.
    if (
        human_identity
        and human_identity.casefold() != identity.casefold()
        and bool(re.search(r"[A-Za-z]{2,}", human_identity))
        and bool(re.search(r"\s", human_identity))
    ):
        return False
    # Hierarchical ERP/catalog identifiers are unusually easy for a model to
    # fabricate and are not self-authenticating.  Require an external anchor.
    hierarchical_code = bool(
        re.fullmatch(r"[A-Za-z0-9]{1,12}(?:[./][A-Za-z0-9]{1,12}){2,}", identity)
        and re.search(r"\d", identity)
    )
    return hierarchical_code


def _component_search_descriptor(component: Mapping[str, Any]) -> str:
    metadata = _mapping(component.get("metadata"))
    explicit = _text(component.get("part_search_query") or metadata.get("part_search_query"))
    if explicit:
        return explicit
    manufacturer = _text(component.get("manufacturer") or metadata.get("manufacturer"))
    values = [
        component.get("label"), component.get("name"), component.get("product_name"),
        component.get("type"), component.get("canonical_role"), component.get("kind"),
    ]
    descriptor = next((_text(value) for value in values if _text(value)), "")
    model = _text(component.get("model") or component.get("model_number"))
    if model and _looks_like_spec_descriptor(model) and model.casefold() not in descriptor.casefold():
        descriptor = f"{descriptor} {model}".strip()
    if manufacturer and manufacturer.casefold() not in descriptor.casefold():
        descriptor = f"{manufacturer} {descriptor}".strip()
    return descriptor


def _candidate_evidence_merge(previous: Mapping[str, Any], refreshed: Mapping[str, Any]) -> dict[str, Any]:
    """Merge evidence monotonically; a refresh may strengthen but not erase proof.

    Provider retries frequently return partial records.  Replacing a previously
    complete SelectedPart with such a partial response caused the observed 1/11
    -> 0/11 regression.  This merge preserves authoritative fields and unions
    evidence while still allowing new contradictory hard facts to be evaluated
    by the deterministic hard-constraint gate afterwards.
    """
    old = deepcopy(dict(previous or {}))
    new = deepcopy(dict(refreshed or {}))
    identity_merge = merge_identity_records(old, new)
    result = deepcopy(old)
    nested_maps = {"documentation", "evidence", "procurement", "ratings", "key_ratings", "specifications", "electrical_characteristics", "interface_contract", "connector_contract", "normalized_identity", "family_relationship", "hardware_evidence_research", "authoritative_evidence_cache"}
    list_fields = {"evidence_ids", "evidence_records", "official_source_candidates", "evidence_attempt_diagnostics", "interfaces", "verified_physical_terminals", "external_pads", "external_connectors", "external_terminal_labels"}
    boolean_or_fields = {"manufacturer_domain_trusted", "reference_approved", "approved", "reference_authority_verified", "open_hardware_authority_verified", "user_documentation_verified"}

    def merge_mapping(old_value: Mapping[str, Any], new_value: Mapping[str, Any]) -> dict[str, Any]:
        merged = deepcopy(dict(old_value or {}))
        for nested_key, nested_value in dict(new_value or {}).items():
            if isinstance(nested_value, Mapping):
                merged[nested_key] = merge_mapping(_mapping(merged.get(nested_key)), nested_value)
            elif isinstance(nested_value, list):
                combined = []
                for item in [*_list(merged.get(nested_key)), *nested_value]:
                    if item not in combined:
                        combined.append(deepcopy(item))
                merged[nested_key] = combined
            elif nested_value not in (None, "", [], {}):
                merged[nested_key] = deepcopy(nested_value)
        return merged

    for key, value in new.items():
        if key in nested_maps and isinstance(value, Mapping):
            result[key] = merge_mapping(_mapping(result.get(key)), value)
            continue
        if key in list_fields:
            combined = []
            for item in [*_list(result.get(key)), *_list(value)]:
                if item not in combined:
                    combined.append(deepcopy(item))
            result[key] = combined
            continue
        if key in boolean_or_fields:
            result[key] = bool(result.get(key) is True or value is True)
            continue
        if key == "source_confidence":
            try:
                result[key] = max(float(result.get(key) or 0.0), float(value or 0.0))
            except (TypeError, ValueError):
                pass
            continue
        if key == "hard_constraint_pass":
            if value is False:
                result[key] = False
            elif result.get(key) is not True and value is True:
                result[key] = True
            continue
        if value not in (None, "", [], {}):
            result[key] = deepcopy(value)

    if identity_merge is not None:
        identity = identity_merge.identity
        typed_legacy = part_identity_to_legacy(identity)
        # Identity-bearing scalar fields are owned by the typed merge. Clear
        # incompatible refresh values before projecting the winning identity.
        for field in (
            "mpn", "manufacturer_part_number", "manufacturer_product_number",
            "product_code", "ordering_code", "catalog_sku", "orderable_variant",
            "product_family", "variant_attributes",
        ):
            result[field] = "" if field != "variant_attributes" else {}
        result["manufacturer"] = identity.manufacturer
        result["canonical_manufacturer"] = identity.canonical_manufacturer
        result["mpn"] = identity.mpn
        result["manufacturer_part_number"] = identity.mpn
        result["manufacturer_product_number"] = identity.manufacturer_product_number
        result["product_code"] = identity.manufacturer_product_number
        result["ordering_code"] = identity.ordering_code
        result["catalog_sku"] = identity.catalog_sku
        result["product_family"] = identity.product_family
        result["variant_attributes"] = identity.variant_mapping
        result["orderable_variant"] = _text(typed_legacy.get("orderable_variant"))
        result["exact_part"] = _text(typed_legacy.get("exact_part") or identity.display_name or identity.exact_identifier)
        result["identity_mode"] = identity.mode.value
        result["identity_binding_status"] = identity.binding_status.value
        result["identity_authority"] = identity.authority.name
        result["identity_aliases"] = list(identity.aliases)
        result["identity_evidence_refs"] = list(identity.identity_evidence_refs)
        normalized_identity = _mapping(result.get("normalized_identity"))
        for field in (
            "mpn", "manufacturer_part_number", "manufacturer_product_number",
            "product_code", "ordering_code", "catalog_sku", "orderable_variant",
            "product_family", "variant_attributes",
        ):
            normalized_identity[field] = "" if field != "variant_attributes" else {}
        normalized_identity.update(typed_legacy)
        normalized_identity.update({
            "manufacturer": identity.manufacturer,
            "canonical_manufacturer": identity.canonical_manufacturer,
            "mpn": identity.mpn,
            "manufacturer_product_number": identity.manufacturer_product_number,
            "product_family": identity.product_family,
            "variant_attributes": identity.variant_mapping,
            "ordering_code": identity.ordering_code,
            "catalog_sku": identity.catalog_sku,
            "identity_mode": identity.mode.value,
            "identity_binding_status": identity.binding_status.value,
            "identity_authority": identity.authority.name,
            "identity_aliases": list(identity.aliases),
            "identity_evidence_refs": list(identity.identity_evidence_refs),
        })
        result["normalized_identity"] = normalized_identity
        if identity_merge.conflict:
            rejections = _list(result.get("identity_merge_conflicts"))
            diagnostic = {
                "reason": identity_merge.reason,
                "incoming_rejected": not identity_merge.accepted_incoming,
                "winning_authority": identity.authority.name,
                "binding_status": identity.binding_status.value,
            }
            if diagnostic not in rejections:
                rejections.append(diagnostic)
            result["identity_merge_conflicts"] = rejections

    result["evidence_records"] = _dedupe_evidence_records(
        result.get("evidence_records"),
        _mapping(result.get("evidence")).get("evidence_records"),
    )
    result["evidence_ids"] = _unique([
        *_list(old.get("evidence_ids")), *_list(new.get("evidence_ids")),
        *_list(_mapping(result.get("evidence")).get("evidence_ids")),
        *[
            _text(item.get("evidence_id") or item.get("id"))
            for item in [*_list(result.get("evidence_records")), *_list(_mapping(result.get("evidence")).get("evidence_records"))]
            if isinstance(item, Mapping)
        ],
    ])
    result["implementation_proof"] = build_implementation_proof(result)
    return result


def _candidate_resolution_complete(candidate: Mapping[str, Any]) -> bool:
    proof = _mapping(candidate.get("implementation_proof")) or build_implementation_proof(candidate)
    if proof.get("complete") is not True or candidate.get("hard_constraint_pass") is False:
        return False
    try:
        hard_count = max(0, int(candidate.get("hard_constraint_count") or 0))
    except (TypeError, ValueError):
        hard_count = 0
    return bool(not hard_count or candidate.get("hard_constraint_pass") is True)


def _resolved_part_can_be_retained(part: Mapping[str, Any], *, architecture_revision_id: str, existing_revision: Mapping[str, Any]) -> bool:
    if not part:
        return False
    if part.get("hard_constraint_pass") is False:
        return False
    revision_id = _text(_mapping(part.get("traceability")).get("architecture_revision_id"))
    existing_architecture_revision_id = _text(existing_revision.get("architecture_revision_id"))
    if architecture_revision_id and existing_architecture_revision_id and architecture_revision_id != existing_architecture_revision_id:
        return False
    if revision_id and architecture_revision_id and revision_id != architecture_revision_id:
        return False
    if (
        part.get("resolution_invalidated") is True
        or part.get("evidence_invalidated") is True
        or part.get("authoritative_revalidation_required") is True
    ):
        return False
    return _candidate_resolution_complete(part)


def _distributor_search_allowed(
    component: Mapping[str, Any],
    implementation_level: str,
    exact_identity: str,
    *,
    role_confidence: float = 0.0,
    discovery_available: bool = False,
) -> bool:
    metadata = _mapping(component.get("metadata"))
    if component.get("allow_distributor_search") is True or metadata.get("allow_distributor_search") is True:
        return True
    if _text(os.getenv("ELECTRICAL_PART_DISTRIBUTOR_SEARCH_FOR_MODULES", "false")).lower() in {"1", "true", "yes", "on"}:
        return True
    if implementation_level in {
        ImplementationClass.BARE_IC.value,
        ImplementationClass.DISCRETE_COMPONENT.value,
        ImplementationClass.CONNECTOR.value,
    }:
        return True
    packaged = {
        ImplementationClass.PREBUILT_MODULE.value,
        ImplementationClass.BOARD_MODULE.value,
        ImplementationClass.EXTERNAL_DEVICE.value,
        ImplementationClass.USER_SUPPLIED_DEVICE.value,
    }
    # Finished modules/devices are poorly covered by component distributors. Once
    # product discovery is available, keep these on the manufacturer/reference lane
    # even when the architecture classifier's confidence is conservative. Distributor
    # lookup remains opt-in through ELECTRICAL_PART_DISTRIBUTOR_SEARCH_FOR_MODULES.
    # Finished packaged hardware belongs on the product/manufacturer lane whenever
    # concrete product discovery is available.  If that richer lane is absent,
    # retain distributor discovery as a compatibility fallback for older providers.
    if implementation_level in packaged and discovery_available:
        return False
    return True


def _identity_is_user_locked(component: Mapping[str, Any]) -> bool:
    """Return True when architecture explicitly requires this physical identity.

    ``EXACT_REQUIRED`` covers both a user-selected exact product and a committed
    requirement that mandates one exact implementation. Compiler/reference
    preferences use ``PREFERRED_WITH_FALLBACK`` and are never locked here.
    """
    policy = architecture_selection_policy(component)
    if policy is SelectionPolicy.EXACT_REQUIRED:
        return True
    metadata = _mapping(component.get("metadata"))
    selection = _mapping(component.get("part_selection"))
    constraints = _mapping(component.get("selection_constraints"))
    explicit_true = (
        component.get("exact_part_locked") is True
        or component.get("part_selection_locked") is True
        or component.get("selection_locked") is True
        or component.get("user_selected_part") is True
        or metadata.get("exact_part_locked") is True
        or metadata.get("part_selection_locked") is True
        or constraints.get("exact_part_required") is True
    )
    if explicit_true:
        return True
    authority = _token(
        component.get("part_selection_authority")
        or component.get("selection_authority")
        or selection.get("selection_authority")
        or selection.get("source_kind")
        or metadata.get("part_selection_authority")
    )
    status = _token(component.get("selection_status") or selection.get("selection_status"))
    return authority in {"user", "user_verified", "user_selected", "locked"} or status in {"user_verified", "user_selected"}


def _identity_has_model_specificity(value: str, component: Mapping[str, Any]) -> bool:
    """Separate stable products from brand + role/specification descriptions.

    Examples such as ``JHEMCU 5V active buzzer`` describe a search space, not a
    unique manufacturer product. ``RunCam Phoenix 2 SP`` and ``Beitian BN-220``
    contain family/model tokens and remain exact/proposed identities.
    """
    text = _text(value)
    if not text:
        return False
    manufacturer = _text(
        component.get("manufacturer")
        or _mapping(component.get("metadata")).get("manufacturer")
        or _mapping(component.get("part_selection")).get("manufacturer")
    )
    scrubbed = text.casefold()
    if manufacturer:
        for token in re.findall(r"[a-z0-9]+", manufacturer.casefold()):
            scrubbed = re.sub(rf"\b{re.escape(token)}\b", " ", scrubbed)
    scrubbed = re.sub(r"\b\d+(?:\.\d+)?\s*(?:mv|kv|v|ma|a|mw|kw|w|mah|ah|khz|mhz|ghz|hz|rpm|mm|cm|inches|inch|in|wh|ohm|kohm|c)\b", " ", scrubbed)
    scrubbed = re.sub(r"\b\d+\s*s\b", " ", scrubbed)
    tokens = [token for token in re.findall(r"[a-z0-9]+", scrubbed) if token]
    meaningful = [token for token in tokens if token not in _SPEC_DESCRIPTOR_GENERIC_WORDS and token not in _GENERIC_PRODUCT_NAME_TOKENS]
    # A mixed alphanumeric/model token or a named product-family token is strong
    # enough to preserve the architecture-selected identity.
    if any(re.search(r"[a-z]", token) and re.search(r"\d", token) for token in meaningful):
        return True
    if any(re.search(r"\d", token) for token in meaningful):
        return True
    return bool(meaningful)


def _resolution_family_key(
    component: Mapping[str, Any],
    *,
    implementation_level: str,
    constraints: Mapping[str, Any],
    exact_identity: str,
) -> str:
    """Stable key for components that share one physical implementation family.

    Four identical motors should resolve one product/evidence record and then fan
    that result out to four architecture instances. The key includes hard
    constraints so electrically different instances are never collapsed.
    """
    metadata = _mapping(component.get("metadata"))
    explicit_family = _text(
        component.get("part_family_id")
        or component.get("shared_part_family")
        or component.get("bom_group_id")
        or metadata.get("part_family_id")
        or metadata.get("shared_part_family")
    )
    if exact_identity:
        identity_or_query = exact_identity
    elif explicit_family:
        identity_or_query = f"family:{explicit_family}"
    else:
        # A generic functional role is not enough evidence that two instances use
        # the same physical part. Keep them independent unless an exact product or
        # explicit family/group identity exists.
        identity_or_query = f"component:{_text(component.get('id'))}"
    payload = {
        "implementation_level": _token(implementation_level),
        "identity_or_query": re.sub(r"\s+", " ", _text(identity_or_query).casefold()).strip(),
        "manufacturer": _text(component.get("manufacturer") or _mapping(component.get("metadata")).get("manufacturer")).casefold(),
        "constraints": deepcopy(dict(constraints or {})),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")).hexdigest()[:24]


def _specific_architecture_identity(component: Mapping[str, Any]) -> str:
    # Requirement-first architecture may retain legacy exact_part fields for API
    # compatibility. They are candidate shortcuts, not proof identities, unless
    # the architecture contract explicitly requires the exact implementation.
    policy = architecture_selection_policy(component)
    if policy in {SelectionPolicy.REQUIREMENT_ONLY, SelectionPolicy.PREFERRED_WITH_FALLBACK}:
        return ""
    metadata = _mapping(component.get("metadata"))
    documentation = _mapping(component.get("documentation"))
    part_selection = _mapping(component.get("part_selection"))
    bom_identity = _mapping(component.get("bom_identity") or component.get("part_identity"))
    # An explicit part_search_query means the architecture intentionally left product
    # selection open.  Never turn the human-readable component label/name back into
    # an exact identity unless an explicit concrete identity field is also present.
    # This prevents descriptors such as "4-channel 4-in-1 electronic speed
    # controller" from bypassing SELECT_EXACT_PRODUCT after the compiler correctly
    # emitted an empty exact_part.
    selection_query = _text(component.get("part_search_query") or metadata.get("part_search_query"))
    implementation_requirement = _mapping(component.get("implementation_requirement"))
    # A role explicitly marked as requiring product selection cannot regain a
    # pseudo exact identity from legacy ``exact_part``/``model`` prose. Only an
    # explicit orderable code may cross this architecture identity gate.
    if implementation_requirement.get("requires_product_selection") is True:
        strong_identity = _text(
            part_selection.get("mpn")
            or part_selection.get("manufacturer_part_number")
            or part_selection.get("product_code")
            or documentation.get("mpn")
            or documentation.get("manufacturer_part_number")
            or component.get("mpn")
            or component.get("manufacturer_part_number")
            or component.get("manufacturerPartNumber")
            or component.get("part_number")
            or component.get("partNumber")
            or component.get("product_code")
            or component.get("orderable_variant")
            or bom_identity.get("mpn")
            or bom_identity.get("manufacturer_part_number")
            or metadata.get("mpn")
        )
        if not strong_identity:
            return ""
    explicit_identity_values = [
        part_selection.get("mpn"), part_selection.get("manufacturer_part_number"),
        part_selection.get("exact_part"), part_selection.get("product_code"),
        documentation.get("mpn"), documentation.get("manufacturer_part_number"),
        component.get("mpn"), component.get("manufacturer_part_number"),
        component.get("manufacturerPartNumber"), component.get("part_number"),
        component.get("partNumber"), component.get("product_code"),
        component.get("model_number"), component.get("board_identity"),
        component.get("module_name"), component.get("exact_part"), component.get("model"),
        bom_identity.get("mpn"), bom_identity.get("manufacturer_part_number"),
        bom_identity.get("exact_part"), bom_identity.get("model"),
        metadata.get("mpn"), metadata.get("exact_part"), metadata.get("model_number"),
    ]
    # Display labels are architectural prose, not identity authority.  A generic
    # label such as "4-channel 4-in-1 electronic speed controller" previously
    # became a fake exact product whenever part_search_query was lost by an older
    # payload/checkpoint. Only allow a display-name fallback when it is
    # manufacturer-qualified; explicit MPN/model/exact_part fields above remain
    # valid without this fallback.
    display_manufacturer = _text(
        component.get("manufacturer")
        or metadata.get("manufacturer")
        or part_selection.get("manufacturer")
        or documentation.get("manufacturer")
        or bom_identity.get("manufacturer")
    )
    allow_display_name_fallback = bool(
        display_manufacturer
        and not selection_query
        and not any(_text(value) for value in explicit_identity_values)
    )
    candidates = [
        part_selection.get("mpn"),
        part_selection.get("manufacturer_part_number"),
        part_selection.get("exact_part"),
        part_selection.get("product_code"),
        documentation.get("mpn"),
        documentation.get("manufacturer_part_number"),
        component.get("mpn"),
        component.get("manufacturer_part_number"),
        component.get("manufacturerPartNumber"),
        component.get("part_number"),
        component.get("partNumber"),
        component.get("product_code"),
        component.get("model_number"),
        component.get("board_identity"),
        component.get("module_name"),
        component.get("exact_part"),
        component.get("model"),
        bom_identity.get("mpn"),
        bom_identity.get("manufacturer_part_number"),
        bom_identity.get("exact_part"),
        bom_identity.get("model"),
        metadata.get("mpn"),
        metadata.get("exact_part"),
        metadata.get("model_number"),
    ]
    if allow_display_name_fallback:
        candidates.extend([
            component.get("product_name"),
            component.get("commercial_product_name"),
            component.get("board_product_name"),
            _specific_product_name(component),
        ])
    for value in candidates:
        text = _text(value)
        if not text or _looks_like_spec_descriptor(text) or looks_like_implementation_requirement(text):
            continue
        if not _identity_has_model_specificity(text, component):
            continue
        return text
    return ""


def _replacement_allowed(component: Mapping[str, Any]) -> bool:
    metadata = _mapping(component.get("metadata"))
    constraints = _mapping(component.get("selection_constraints"))
    policy = architecture_selection_policy(component)
    if policy is SelectionPolicy.EXACT_REQUIRED or _identity_is_user_locked(component):
        return False
    if policy in {SelectionPolicy.REQUIREMENT_ONLY, SelectionPolicy.PREFERRED_WITH_FALLBACK}:
        return True
    if (
        component.get("allow_replacement") is False
        or component.get("allow_compatible_alternative") is False
        or metadata.get("allow_replacement") is False
        or constraints.get("allow_replacement") is False
    ):
        return False
    if (
        component.get("allow_replacement") is True
        or component.get("allow_compatible_alternative") is True
        or metadata.get("allow_replacement") is True
        or constraints.get("allow_replacement") is True
        or constraints.get("compatible_alternative_allowed") is True
    ):
        return True
    # Architecture/model-selected parts are proposals, not user constraints. If
    # their exact evidence cannot be established Maverick may select a compatible,
    # better-evidenced implementation while preserving all deterministic hard
    # constraints.
    return bool(_specific_architecture_identity(component))


def _identity_tokens(value: Any) -> set[str]:
    return {
        token for token in re.findall(r"[a-z0-9]+", _text(value).casefold())
        if len(token) >= 2 and token not in {"the", "with", "for", "board", "module", "device", "controller", "sensor"}
    }


def _matches_architecture_identity(candidate: Mapping[str, Any], component: Mapping[str, Any]) -> bool:
    locked = _specific_architecture_identity(component)
    if not locked:
        return True
    architecture_manufacturer = _text(component.get("manufacturer") or _mapping(component.get("metadata")).get("manufacturer"))
    candidate_manufacturer = _text(candidate.get("manufacturer"))
    if architecture_manufacturer and candidate_manufacturer:
        registry = get_manufacturer_registry()
        if _token(registry.canonical_name(architecture_manufacturer)) != _token(registry.canonical_name(candidate_manufacturer)):
            return False
    candidate_identities = _unique([
        candidate.get("mpn"), candidate.get("product_code"), candidate.get("exact_part"),
        candidate.get("model"), candidate.get("name"), implementation_identity(candidate),
    ])
    if not candidate_identities:
        return False
    left = re.sub(r"[^a-z0-9]", "", locked.casefold())
    left_tokens = _identity_tokens(locked)
    for candidate_identity in candidate_identities:
        right = re.sub(r"[^a-z0-9]", "", _text(candidate_identity).casefold())
        if left and right and (left in right or right in left):
            return True
        right_tokens = _identity_tokens(candidate_identity)
        if left_tokens and right_tokens and len(left_tokens & right_tokens) >= min(2, len(left_tokens), len(right_tokens)):
            return True
    return False


def _matches_selected_identity(candidate: Mapping[str, Any], expected_identity: str) -> bool:
    """Match a durable Maverick-selected exact identity without architecture locking."""
    expected = _text(expected_identity)
    if not expected:
        return True
    left = re.sub(r"[^a-z0-9]", "", expected.casefold())
    left_tokens = _identity_tokens(expected)
    for value in _unique([
        candidate.get("mpn"), candidate.get("product_code"), candidate.get("exact_part"),
        candidate.get("model"), candidate.get("name"), implementation_identity(candidate),
    ]):
        right = re.sub(r"[^a-z0-9]", "", value.casefold())
        if left and right and (left == right or left in right or right in left):
            return True
        right_tokens = _identity_tokens(value)
        if left_tokens and right_tokens and len(left_tokens & right_tokens) >= min(2, len(left_tokens), len(right_tokens)):
            return True
    return False


def _approved_reference_candidates(source: Mapping[str, Any], component: Mapping[str, Any]) -> list[dict[str, Any]]:
    component_id = _text(component.get("id"))
    collections = [
        component.get("reference_evidence"),
        component.get("approved_reference_evidence"),
        source.get("reference_evidence"),
        source.get("reference_architecture_evidence"),
        _mapping(source.get("system_model")).get("reference_evidence"),
    ]
    output: list[dict[str, Any]] = []
    for collection in collections:
        for raw in _list(collection):
            if not isinstance(raw, Mapping):
                continue
            related = _text(raw.get("component_id") or raw.get("architecture_component_id") or raw.get("subject_id"))
            if related and related != component_id:
                continue
            if raw.get("approved") is not True and raw.get("reference_approved") is not True:
                continue
            candidate = _mapping(raw.get("part") or raw.get("selected_part") or raw.get("implementation") or raw)
            candidate["source_kind"] = "reference_design"
            candidate["reference_approved"] = True
            candidate["reference_authority_verified"] = True
            candidate.setdefault("approved", True)
            output.append(candidate)
    return output


def _approved_open_hardware_candidates(source: Mapping[str, Any], component: Mapping[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for raw in [*_list(component.get("open_hardware_evidence")), *_list(source.get("open_hardware_evidence"))]:
        if not isinstance(raw, Mapping) or raw.get("approved") is not True:
            continue
        related = _text(raw.get("component_id") or raw.get("architecture_component_id") or raw.get("subject_id"))
        if related and related != _text(component.get("id")):
            continue
        candidate = _mapping(raw.get("part") or raw.get("implementation") or raw)
        candidate["source_kind"] = "open_source"
        candidate["reference_approved"] = True
        candidate["open_hardware_authority_verified"] = True
        output.append(candidate)
    return output


def _dedupe_candidates(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in candidates:
        candidate = dict(raw)
        key = (
            _token(candidate.get("manufacturer")),
            _token(implementation_identity(candidate)),
            _candidate_source_kind(candidate),
        )
        if not key[1] or key in seen:
            continue
        seen.add(key)
        output.append(candidate)
    return output


def _candidate_diagnostic(candidate: Mapping[str, Any]) -> dict[str, Any]:
    proof = _mapping(candidate.get("implementation_proof")) or build_implementation_proof(candidate)
    return {
        "identity": _text(implementation_identity(candidate)),
        "manufacturer": _text(candidate.get("manufacturer")),
        "source_kind": _candidate_source_kind(candidate),
        "source_provider": _text(candidate.get("source_provider") or candidate.get("provider")),
        "implementation_level": _text(candidate.get("implementation_level") or candidate.get("implementation_class")),
        "hard_constraint_pass": candidate.get("hard_constraint_pass"),
        "proof_complete": proof.get("complete") is True,
        "missing_evidence": _unique(_list(proof.get("missing"))),
        "rejection_reasons": _unique(_list(candidate.get("rejection_reasons"))),
    }


def _final_unresolved_reason(
    *,
    exact_identity: str,
    rejected: Sequence[Mapping[str, Any]],
    provider_errors: Sequence[Mapping[str, Any]],
    accepted: Sequence[Mapping[str, Any]],
) -> str:
    if provider_errors:
        category = _text(provider_errors[-1].get("terminal_failure_reason")).upper()
        specific = {
            "FETCH_TIMEOUT": "Official evidence fetch timed out after bounded retry.",
            "FETCH_FORBIDDEN": "The candidate official evidence source returned HTTP 403.",
            "FETCH_NOT_FOUND": "The candidate official evidence source returned HTTP 404.",
            "DOCUMENT_PARSE_FAILED": "The official document was fetched but could not be parsed.",
            "IDENTITY_BINDING_FAILED": "The fetched official document did not bind to the selected exact/family identity.",
            "EVIDENCE_RECORD_REJECTED": "The fetched document could not be promoted into an authoritative EvidenceRecord.",
            "SOURCE_AUTHORITY_INSUFFICIENT": "A source was found, but manufacturer authority could not be established.",
        }.get(category)
        if specific:
            return specific
        return "External part/evidence providers were exhausted after bounded retry."
    rejection_reasons = _unique(
        reason for item in rejected for reason in _list(item.get("rejection_reasons"))
    )
    if rejection_reasons:
        return "; ".join(rejection_reasons)
    incomplete = [
        _mapping(item.get("implementation_proof")) or build_implementation_proof(item)
        for item in accepted
    ]
    missing = _unique(value for proof in incomplete for value in _list(proof.get("missing")))
    if missing:
        return "Required authoritative implementation evidence is incomplete: " + ", ".join(missing)
    if exact_identity:
        return f"The architecture-selected implementation '{exact_identity}' could not be authoritatively verified."
    return "No compatible evidenced physical implementation candidate was found."


_RATING_CONSTRAINT_MARKERS = (
    "voltage", "current", "power", "temperature", "thermal", "rating", "supply",
)
_PACKAGED_RATING_CONSTRAINT_MARKERS = (
    # Finished batteries do not require a generic ``verified_ratings`` proof
    # field, so these hard-constraint gaps must explicitly schedule extraction.
    "capacity", "discharge", "chemistry", "series_cells", "cell_count", "battery",
)
_INTERFACE_CONSTRAINT_MARKERS = (
    "interface", "protocol", "logic", "bus", "channel", "topology",
)


def _candidate_has_authoritative_evidence(candidate: Mapping[str, Any]) -> bool:
    source_kind = _candidate_source_kind(candidate)
    if candidate.get("manufacturer_domain_trusted") is True:
        return True
    if candidate.get("source_authority_verified") is True and source_kind in {"manufacturer", "reference_design", "user_verified"}:
        return True
    evidence = _mapping(candidate.get("evidence"))
    for raw in [*_list(candidate.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(raw, Mapping):
            continue
        authority = _token(raw.get("authority"))
        if authority == "manufacturer" and (
            raw.get("verified_domain") is True or raw.get("document_authorship_verified") is True
        ):
            return True
        if authority in {"user_verified", "approved_reference"}:
            return True
    return source_kind in {"manufacturer", "reference_design", "user_verified"} and bool(
        _list(candidate.get("evidence_ids")) or _list(evidence.get("evidence_ids")) or _text(evidence.get("document_hash"))
    )


def _attempt_key_for_strategy(strategy: str) -> str:
    token = _token(strategy)
    if token in {"candidate_discovery", "identity_discovery", "retry_candidate_search"}:
        return "identity_attempts"
    if token in {"manufacturer_verification", "manufacturer_exact_product"}:
        return "manufacturer_attempts"
    if token in {"official_documentation_retrieval", "official_documentation", "implementation_evidence_retrieval", "external_evidence_or_user_supplied_contract"}:
        return "documentation_attempts"
    if token == "rating_evidence_retrieval":
        return "rating_extraction_attempts"
    if token == "interface_evidence_retrieval":
        return "interface_attempts"
    if token in {"terminal_evidence_retrieval", "physical_terminal_resolution"}:
        return "terminal_attempts"
    if token == "support_fact_resolution":
        return "support_attempts"
    if token == "compatible_replacement":
        return "replacement_attempts"
    return ""


def _increment_attempt(attempts: dict[str, int], key: str) -> None:
    if key:
        attempts[key] = int(attempts.get(key) or 0) + 1


def _next_proof_strategy(candidate: Mapping[str, Any] | None, constraints: Mapping[str, Any]) -> str:
    if not candidate or not implementation_identity(candidate):
        return "candidate_discovery"
    state = derive_part_proof_state(candidate)
    if not state_at_least(state, PartProofState.MANUFACTURER_VERIFIED.value):
        return "manufacturer_verification"
    if not state_at_least(state, PartProofState.OFFICIAL_DOCUMENT_FOUND.value):
        return "official_documentation_retrieval"

    proof = _mapping(candidate.get("implementation_proof")) or build_implementation_proof(candidate)
    if proof.get("complete") is not True:
        missing = {_token(item) for item in _list(proof.get("missing"))}
        if any("documentation" in item or item == "evidence" for item in missing):
            return "official_documentation_retrieval"
        if any("rating" in item for item in missing):
            return "rating_evidence_retrieval"
        if any("interface" in item or "terminal_contract" in item for item in missing):
            return "interface_evidence_retrieval"
        return "implementation_evidence_retrieval"

    unverified = [_token(item) for item in _list(candidate.get("unverified_constraints"))]
    level = _token(candidate.get("implementation_level") or candidate.get("implementation_class"))
    rating_markers = _RATING_CONSTRAINT_MARKERS + (
        _PACKAGED_RATING_CONSTRAINT_MARKERS
        if level in {ImplementationClass.PREBUILT_MODULE.value, ImplementationClass.BOARD_MODULE.value}
        else ()
    )
    if any(any(marker in item for marker in rating_markers) for item in unverified):
        return "rating_evidence_retrieval"
    if any(any(marker in item for marker in _INTERFACE_CONSTRAINT_MARKERS) for item in unverified):
        return "interface_evidence_retrieval"
    return "terminal_evidence_retrieval"


def _same_architecture_revision(prior: Mapping[str, Any], architecture_revision_id: str, existing_revision: Mapping[str, Any]) -> bool:
    if not prior:
        return False
    existing_arch = _text(existing_revision.get("architecture_revision_id"))
    prior_arch = _text(prior.get("state_architecture_revision_id") or _mapping(prior.get("traceability")).get("architecture_revision_id"))
    if architecture_revision_id and existing_arch and architecture_revision_id != existing_arch:
        return False
    if prior_arch and architecture_revision_id and prior_arch != architecture_revision_id:
        return False
    return True


def _authoritative_unavailability(candidate: Mapping[str, Any]) -> bool:
    if not _candidate_has_authoritative_evidence(candidate):
        return False
    fields = [
        candidate.get("lifecycle_status"), candidate.get("availability_status"), candidate.get("product_status"),
        _mapping(candidate.get("evidence")).get("lifecycle_status"),
    ]
    token = " ".join(_token(value) for value in fields if _text(value))
    return any(marker in token for marker in ("obsolete", "discontinued", "not_available", "unavailable", "end_of_life", "eol"))


def _availability_constraint_required(component: Mapping[str, Any], constraints: Mapping[str, Any]) -> bool:
    availability_tokens = {
        "availability", "availability_status", "lifecycle_status", "product_status",
        "in_stock", "orderable", "procurement_availability",
    }
    if any(_token(key) in availability_tokens for key in constraints):
        return True
    # Availability is a selection-policy concern, not an electrical fact. Preserve
    # raw architecture hard-selection markers even when the electrical constraint
    # normalizer intentionally ignores procurement fields.
    for raw_constraints in (
        _mapping(component.get("selection_constraints")),
        _mapping(component.get("hard_constraints")),
        _mapping(component.get("implementation_constraints")),
    ):
        if any(_token(key) in availability_tokens for key in raw_constraints):
            return True
    requirement = _mapping(component.get("component_requirement") or component.get("selection_requirement_contract"))
    for raw in _list(requirement.get("hard_constraints")):
        if not isinstance(raw, Mapping):
            continue
        field = _token(raw.get("field") or raw.get("predicate") or raw.get("name"))
        if field in availability_tokens or any(token in field for token in ("availability", "lifecycle", "in_stock", "orderable")):
            return True
    return False


def _authoritative_invalidation(
    prior: Mapping[str, Any],
    candidate: Mapping[str, Any],
    reasons: Sequence[Any],
    *,
    architecture_revision_id: str,
) -> dict[str, Any] | None:
    if not prior or not _candidate_has_authoritative_evidence(candidate):
        return None
    prior_state = _text(prior.get("proof_state") or prior.get("last_durable_proof_state") or derive_part_proof_state(prior))
    reason = "; ".join(_unique(reasons))
    if not reason:
        return None
    return {
        "kind": "authoritative_hard_constraint_invalidation",
        "reason": reason,
        "from_state": prior_state,
        "architecture_revision_id": architecture_revision_id,
        "evidence_ids": _unique(_list(candidate.get("evidence_ids"))),
    }


class _LegacyGenericResolverBackend(PartResolverBackend):
    """Adapter that reuses the current provider stack behind GenericPartResolver.

    This class is intentionally thin: it translates the generic resolver's typed
    stage calls into the strict legacy provider operations that already exist.
    No identity/evidence/proof rule is duplicated here.
    """

    def __init__(self, owner: "PartResolutionService") -> None:
        self.owner = owner

    @staticmethod
    def _component(requirement: ComponentRequirement, context: Mapping[str, Any]) -> dict[str, Any]:
        component = _mapping(context.get("component"))
        if component:
            return deepcopy(component)
        return component_requirement_to_legacy(requirement)

    def discover_candidates(self, requirement: ComponentRequirement, context: Mapping[str, Any]):
        component = self._component(requirement, context)
        constraints = normalize_selection_constraints(component, extract_hard_constraints(component))
        query = _query_for_component(component) or requirement.description or requirement.taxonomy or requirement.role
        output: list[dict[str, Any]] = []

        def add(method: str, operation: str, authority: IdentityAuthority, source_kind: str) -> None:
            for record in self.owner._provider_values(
                method,
                component=component,
                constraints=constraints,
                query=query,
                operation=operation,
                source=_mapping(context.get("source")) or None,
            ):
                row = deepcopy(record)
                row["resolver_discovery_method"] = source_kind
                row["resolver_discovery_authority"] = authority.name
                output.append(row)

        # Manufacturer/catalog/distributor discovery outranks model proposal.
        add("search_manufacturer_candidates", "generic_part_resolver_manufacturer_discovery", IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE, "manufacturer")
        add("search_candidates", "generic_part_resolver_catalog_discovery", IdentityAuthority.AUTHORIZED_DISTRIBUTOR_EXACT, "distributor")
        add("propose_product_candidates", "generic_part_resolver_model_discovery", IdentityAuthority.MODEL_GENERATED_PROPOSAL, "model")
        if requirement.selection_policy is not SelectionPolicy.EXACT_REQUIRED:
            # Existing compatible-search providers remain a low-authority
            # discovery lane; deterministic proof still decides compatibility.
            add("search_compatible_candidates", "generic_part_resolver_compatible_discovery", IdentityAuthority.MODEL_GENERATED_PROPOSAL, "model")
        return output

    def anchor_identity(
        self,
        requirement: ComponentRequirement,
        candidate: CandidatePart,
        record: Mapping[str, Any],
        context: Mapping[str, Any],
    ):
        # Product identity resolver is deliberately pure: it consumes already
        # discovered provider metadata and does not fetch documents or evaluate
        # electrical constraints.
        resolved = resolve_part_identity(record, allow_display_proposal=False)
        if resolved is None:
            return candidate.identity
        return resolved

    def discover_sources(
        self,
        requirement: ComponentRequirement,
        candidate: CandidatePart,
        record: Mapping[str, Any],
        context: Mapping[str, Any],
    ):
        method = getattr(self.owner.provider, "find_official_document_evidence", None)
        if not callable(method):
            return evidence_sources_from_legacy(record)
        try:
            updated = method(record, force=False, escalation="")
        except TypeError:
            updated = method(record)
        except Exception as error:
            self.owner.provider_failures.append({
                "operation": "generic_part_resolver_source_resolution",
                "component_id": requirement.component_id,
                "error_type": type(error).__name__,
                "error": str(error)[:1000],
            })
            return evidence_sources_from_legacy(record)
        return evidence_sources_from_legacy(updated)

    def fetch_source(
        self,
        requirement: ComponentRequirement,
        candidate: CandidatePart,
        record: Mapping[str, Any],
        source: EvidenceSource,
        context: Mapping[str, Any],
    ):
        method = getattr(self.owner.provider, "fetch_official_document_evidence", None)
        if not callable(method):
            return deepcopy(dict(record))
        scoped = deepcopy(dict(record))
        source_record = source_to_legacy(source)
        # Make the chosen source the only active source lane for this one fetch;
        # the generic resolver owns sibling-source scheduling.
        scoped["official_source_candidates"] = [source_record]
        scoped["proof_task_target_source_url"] = source.url
        if "datasheet" in _token(source.source_type) or "reference_manual" in _token(source.source_type):
            scoped["datasheet_url"] = source.url
        else:
            scoped["manufacturer_product_url"] = source.url
        documentation = _mapping(scoped.get("documentation"))
        documentation.setdefault("manufacturer", source.manufacturer or (candidate.identity.manufacturer if candidate.identity else ""))
        documentation.setdefault("datasheet_url", scoped.get("datasheet_url"))
        documentation.setdefault("manufacturer_product_url", scoped.get("manufacturer_product_url"))
        scoped["documentation"] = documentation
        try:
            result = method(scoped, force=False, escalation="")
        except TypeError:
            result = method(scoped)
        result = deepcopy(dict(result or scoped))
        result.pop("proof_task_target_source_url", None)
        return result

    def bind_evidence(
        self,
        requirement: ComponentRequirement,
        candidate: CandidatePart,
        record: Mapping[str, Any],
        source: EvidenceSource,
        context: Mapping[str, Any],
    ):
        method = getattr(self.owner.provider, "bind_document_identity_evidence", None)
        if not callable(method):
            return deepcopy(dict(record))
        try:
            return method(record, force=False, escalation="")
        except TypeError:
            return method(record)

    def extract_facts(
        self,
        requirement: ComponentRequirement,
        candidate: CandidatePart,
        record: Mapping[str, Any],
        predicates: Sequence[str],
        context: Mapping[str, Any],
    ):
        requested = list(dict.fromkeys(_text(item) for item in predicates if _text(item)))
        current = deepcopy(dict(record))
        current["requested_fact_predicates"] = requested
        current["fact_extraction_request"] = {
            "requirement_id": requirement.requirement_id,
            "subject_id": candidate.candidate_id,
            "requested_predicates": requested,
            "reuse_existing_documents": True,
            "allow_source_discovery": False,
        }
        rating = {
            "supply_voltage_min_v", "supply_voltage_max_v", "rated_series_cells",
            "continuous_current_a", "peak_current_a", "motor_kv", "capacity_mah",
            "discharge_c", "battery_chemistry", "energy_wh", "mass_g",
            "temperature_min_c", "temperature_max_c", "channel_count",
        }
        interface = {
            "uart_count", "uart_supported", "spi_supported", "i2c_supported",
            "can_supported", "usb_supported", "logic_voltage_v",
            "logic_voltage_min_v", "logic_voltage_max_v", "protocol_compatibility",
            "firmware_compatibility",
        }
        package = {"package", "pin_count"}
        terminal = {"pin_function", "terminal_type", "connector_type"}
        requested_set = {_token(item) for item in requested}

        methods: list[str] = []
        if requested_set & rating:
            methods.append("resolve_rating_evidence")
        if requested_set & interface:
            methods.append("resolve_interface_evidence")
        if requested_set & package:
            methods.append("resolve_package_evidence")
        if requested_set & terminal:
            methods.append("resolve_terminal_evidence")

        for method_name in methods:
            method = getattr(self.owner.provider, method_name, None)
            if not callable(method):
                continue
            try:
                if method_name == "resolve_terminal_evidence":
                    current = method(current, force=False, required_fields=requested, unresolved_surfaces=[])
                else:
                    current = method(current, force=False, escalation="")
            except TypeError:
                current = method(current)
            if not isinstance(current, Mapping):
                current = deepcopy(dict(record))
        return deepcopy(dict(current))


class PartResolutionService:
    """Resolve architecture electrical roles into evidenced exact implementations.

    Discovery is staged by evidence authority. A concrete architecture-selected
    identity remains locked unless replacement is explicitly allowed; provider
    search is used to normalize/prove that identity before compatible alternatives
    are considered.
    """

    def __init__(
        self,
        *,
        provider: Any | None = None,
        cache: NormalizedPartEvidenceCache | None = None,
        generic_resolver: GenericPartResolver | None = None,
    ):
        self.provider = provider if provider is not None else ExistingEvidenceProvider()
        self.cache = cache if cache is not None else NormalizedPartEvidenceCache()
        self.provider_failures: list[dict[str, Any]] = []
        self.provider_calls: list[dict[str, Any]] = []
        if generic_resolver is not None:
            self.generic_resolver = generic_resolver
        else:
            # Production uses the durable shared HardwareKnowledgeStore. Tests and
            # explicitly isolated callers that pass a custom part cache receive a
            # colocated knowledge store instead, preventing unrelated previously
            # learned products from contaminating deterministic fixture runs.
            if cache is None:
                knowledge_store = get_hardware_knowledge_store()
            else:
                knowledge_root = self.cache.root.parent / "hardware_knowledge"
                knowledge_store = SQLiteHardwareKnowledgeStore(
                    knowledge_root / "hardware_knowledge.sqlite3",
                    object_root=knowledge_root / "objects",
                )
            self.generic_resolver = GenericPartResolver(
                store=knowledge_store,
                backend=_LegacyGenericResolverBackend(self),
                observer=self._observe_generic_resolver_event,
            )

    def _observe_generic_resolver_event(self, event: Any) -> None:
        self._emit_progress(
            "generic_part_resolver",
            f"{_text(getattr(event, 'stage', ''))}: {_text(getattr(event, 'status', ''))}",
            resolver_stage=_text(getattr(getattr(event, 'stage', None), 'value', getattr(event, 'stage', ''))),
            resolver_status=_text(getattr(event, 'status', '')),
            component_id=_text(getattr(event, 'candidate_id', '')),
        )

    def resolve_requirement(
        self,
        requirement: ComponentRequirement,
        *,
        context: Mapping[str, Any] | None = None,
    ) -> PartResolverResult:
        """Stable typed PartResolver interface for incremental callers."""
        return self.generic_resolver.resolve(requirement, context=context)

    def _emit_progress(self, stage: str, message: str, **metadata: Any) -> None:
        emitter = getattr(self.provider, "_emit", None)
        if callable(emitter):
            emitter(stage, message, **metadata)

    def _provider_values(
        self,
        method_name: str,
        *,
        component: Mapping[str, Any],
        constraints: Mapping[str, Any],
        query: str,
        operation: str,
        source: Mapping[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        method = getattr(self.provider, method_name, None)
        if not callable(method) or not query:
            return []
        kwargs = {"component": component, "constraints": constraints}
        if source is not None:
            kwargs["source"] = source
        attempts = [
            lambda: method(query, **kwargs),
            lambda: method(query, component=component, constraints=constraints),
            lambda: method(query, component=component),
            lambda: method(query),
        ]

        # Discovery providers are third-party/network boundaries.  Cooperative
        # deadlines are still propagated into production providers, but a DNS,
        # browser, SDK, or library call can ignore them.  Run discovery-only
        # provider invocations behind a daemon-thread wall-clock boundary so a
        # SELECT_EXACT_PRODUCT action can always return to the outer realization
        # scheduler.  The late return is intentionally discarded: discovery rows
        # have no electrical authority, and the provider instance is action-local.
        #
        # Do not use ThreadPoolExecutor here: its non-daemon worker can keep the
        # process/action alive after timeout.  Strict evidence proof executors keep
        # their normal direct path because they mutate durable evidence caches and
        # already carry their own bounded fetch/model deadlines.
        hard_bounded_methods = {
            "propose_product_candidates",
            "search_candidates",
            "search_manufacturer_candidates",
            "search_compatible_candidates",
        }

        def invoke_with_hard_boundary(invoke):
            if method_name not in hard_bounded_methods:
                return invoke()
            provider_deadline = getattr(self.provider, "deadline_monotonic", None)
            if provider_deadline is None:
                return invoke()
            try:
                remaining = max(0.0, float(provider_deadline) - time.monotonic())
            except (TypeError, ValueError):
                return invoke()
            if remaining <= 0.05:
                raise HardProviderCallTimeout(f"Electrical evidence deadline reached before {operation}.")

            # Keep a small return/checkpoint reserve for PartResolutionService.
            hard_timeout = max(0.05, remaining - min(0.75, max(0.10, remaining * 0.08)))

            # Broad catalog/manufacturer search is useful discovery work, but it
            # must not consume most of a 30-second proof action after a known
            # first-party source already failed.  Bound only the external search
            # methods here; model-backed propose/search-compatible lanes retain
            # their existing action-local budget because they commonly need
            # ~8-10 seconds to return a structured candidate set.
            if method_name in {"search_candidates", "search_manufacturer_candidates"}:
                try:
                    discovery_cap = float(os.getenv("ELECTRICAL_DISCOVERY_PROVIDER_CALL_MAX_SECONDS", "8.0"))
                except (TypeError, ValueError):
                    discovery_cap = 8.0
                discovery_cap = max(0.10, min(12.0, discovery_cap))
                hard_timeout = min(hard_timeout, discovery_cap)
            import queue as _queue
            import threading as _threading
            result_queue: "_queue.Queue[tuple[str, Any]]" = _queue.Queue(maxsize=1)

            print(
                "EVIDENCE PROVIDER CALL START "
                f"component={_text(component.get('id')) or '-'} "
                f"operation={operation} method={method_name} timeout_s={hard_timeout:.1f}",
                flush=True,
            )

            def runner() -> None:
                try:
                    value = invoke()
                    try:
                        result_queue.put_nowait(("ok", value))
                    except _queue.Full:
                        pass
                except BaseException as error:  # transfer provider exception to caller
                    try:
                        result_queue.put_nowait(("error", error))
                    except _queue.Full:
                        pass

            thread = _threading.Thread(
                target=runner,
                name=f"maverick-provider-{method_name}",
                daemon=True,
            )
            started = time.monotonic()
            thread.start()
            try:
                status, payload = result_queue.get(timeout=hard_timeout)
            except _queue.Empty:
                print(
                    "EVIDENCE PROVIDER CALL FAIL "
                    f"component={_text(component.get('id')) or '-'} "
                    f"operation={operation} method={method_name} "
                    f"elapsed_ms={max(0, int((time.monotonic() - started) * 1000))} "
                    "error=HardProviderCallTimeout",
                    flush=True,
                )
                raise HardProviderCallTimeout(
                    f"Provider operation {operation} exceeded the action-local hard call boundary."
                )
            if status == "error":
                raise payload
            print(
                "EVIDENCE PROVIDER CALL DONE "
                f"component={_text(component.get('id')) or '-'} "
                f"operation={operation} method={method_name} "
                f"elapsed_ms={max(0, int((time.monotonic() - started) * 1000))}",
                flush=True,
            )
            return payload

        values = None
        last_type_error: Exception | None = None
        for invoke in attempts:
            signature_mismatch = False
            for retry_number in range(1, _provider_retry_limit() + 1):
                call_started = time.monotonic()
                call_record = {
                    "operation": operation,
                    "component_id": _text(component.get("id")),
                    "provider_attempt": retry_number,
                    "status": "started",
                }
                self.provider_calls.append(call_record)
                try:
                    values = invoke_with_hard_boundary(invoke)
                    cancellation_check = getattr(self.provider, "cancellation_check", None)
                    provider_deadline = getattr(self.provider, "deadline_monotonic", None)
                    cancelled_after_return = bool(callable(cancellation_check) and cancellation_check())
                    deadline_expired_after_return = bool(
                        provider_deadline is not None
                        and time.monotonic() >= float(provider_deadline)
                    )
                    if cancelled_after_return or deadline_expired_after_return:
                        # A nested SDK/browser call may be unable to observe the
                        # cooperative cancellation bit while it is blocked. Once it
                        # returns, quarantine its late result instead of allowing a
                        # discarded action to construct/print a new part revision.
                        raise HardProviderCallTimeout(
                            f"Electrical evidence deadline reached after {operation}."
                        )
                    call_record["status"] = "completed"
                    call_record["elapsed_ms"] = max(0, int((time.monotonic() - call_started) * 1000))
                    last_type_error = None
                    break
                except TypeError as error:
                    call_record["status"] = "signature_mismatch"
                    call_record["elapsed_ms"] = max(0, int((time.monotonic() - call_started) * 1000))
                    last_type_error = error
                    signature_mismatch = True
                    break
                except Exception as error:
                    call_record["status"] = "error"
                    call_record["error_type"] = type(error).__name__
                    call_record["elapsed_ms"] = max(0, int((time.monotonic() - call_started) * 1000))
                    http_error, retryable, category = error_diagnostic_details(error)
                    self.provider_failures.append({
                        "operation": operation,
                        "component_id": _text(component.get("id")),
                        "query": query[:300],
                        "provider_attempt": retry_number,
                        "retry_exhausted": isinstance(error, HardProviderCallTimeout) or retry_number >= _provider_retry_limit(),
                        "error_type": "TimeoutError" if isinstance(error, HardProviderCallTimeout) else type(error).__name__,
                        "error": str(error)[:1000],
                        "HTTP_status_error": http_error,
                        "retryable": False if isinstance(error, HardProviderCallTimeout) else retryable,
                        "terminal_failure_reason": category,
                    })
                    # An action-local hard timeout consumed the remaining safe
                    # provider window. Retrying the same call inside this action
                    # only creates a second zombie and steals checkpoint time.
                    if isinstance(error, HardProviderCallTimeout) or retry_number >= _provider_retry_limit():
                        return []
            if values is not None:
                break
            if signature_mismatch:
                continue
        if last_type_error is not None:
            self.provider_failures.append({
                "operation": operation,
                "component_id": _text(component.get("id")),
                "query": query[:300],
                "error": str(last_type_error)[:1000],
            })
            return []
        output: list[dict[str, Any]] = []
        for item in _list(values):
            if not isinstance(item, Mapping):
                continue
            record = dict(item)
            # Provider calls are the provenance boundary. Model/architecture
            # records cannot self-assert these authority markers.
            if method_name in {"search_candidates", "search_manufacturer_candidates"}:
                record["source_authority_verified"] = True
            output.append(record)
        return output

    def _resolve_evidence(
        self,
        candidate: Mapping[str, Any],
        *,
        force: bool,
        proof_task: str = "",
        escalation: str = "",
    ) -> dict[str, Any]:
        original_candidate = _normalize_candidate(
            candidate,
            fallback_level=_text(candidate.get("implementation_level")),
            default_source=_candidate_source_kind(candidate),
        )
        candidate = deepcopy(original_candidate)
        revision = _text(candidate.get("evidence_revision") or candidate.get("datasheet_revision"))
        if not force and not proof_task:
            cached = self.cache.get_for_candidate(candidate, revision) if revision else self.cache.get_latest_for_candidate(candidate)
            if cached:
                cached = _normalize_candidate(cached, fallback_level=_text(candidate.get("implementation_level")), default_source=_candidate_source_kind(candidate))
                # Reuse a complete cached proof to fill an incomplete candidate,
                # but never let stale/incomplete cache state downgrade stronger
                # reference/manufacturer evidence discovered in this pass.
                if _evidence_complete(cached) and not _evidence_complete(candidate):
                    return cached
                if revision and _text(cached.get("evidence_revision") or cached.get("datasheet_revision")) == revision and _evidence_complete(cached):
                    return cached

        task_to_method = {
            VERIFY_MANUFACTURER: "verify_manufacturer_evidence",
            FIND_OFFICIAL_DOCUMENT: "find_official_document_evidence",
            FETCH_DOCUMENT: "fetch_official_document_evidence",
            BIND_DOCUMENT_IDENTITY: "bind_document_identity_evidence",
            EXTRACT_RATINGS: "resolve_rating_evidence",
            EXTRACT_INTERFACE: "resolve_interface_evidence",
            VERIFY_PACKAGE: "resolve_package_evidence",
        }
        task_type = _text(proof_task)
        method_name = task_to_method.get(task_type, "resolve_evidence")
        resolver = getattr(self.provider, method_name, None)
        strict_executor_tasks = {
            BIND_DOCUMENT_IDENTITY, EXTRACT_RATINGS, EXTRACT_INTERFACE, VERIFY_PACKAGE,
        }
        if not callable(resolver):
            if task_type in strict_executor_tasks and getattr(self.provider, "supports_strict_proof_tasks", False) is True:
                candidate["proof_executor_missing"] = method_name
                candidate["proof_task_failed"] = "STRICT_EXECUTOR_UNAVAILABLE"
                candidate["proof_task_failed_for"] = task_type
                candidate["implementation_proof"] = build_implementation_proof(candidate)
                return candidate
            # Legacy/injected deterministic fixtures may expose only the broad
            # resolver. Production ExistingEvidenceProvider advertises strict
            # support and therefore can never take this compatibility path.
            method_name = "resolve_evidence"
            resolver = getattr(self.provider, method_name, None)
        operation = task_type or "resolve_evidence"
        if callable(resolver) and implementation_identity(candidate):
            for retry_number in range(1, _provider_retry_limit() + 1):
                call_started = time.monotonic()
                call_record = {
                    "operation": operation,
                    "provider_method": method_name,
                    "component_id": _text(candidate.get("component_id")),
                    "provider_attempt": retry_number,
                    "proof_task": _text(proof_task),
                    "escalation": _text(escalation),
                    "status": "started",
                }
                self.provider_calls.append(call_record)
                try:
                    # ``resolve_evidence`` is an outer recovery action, not a
                    # request to redo every upstream proof step. Once an official
                    # artifact exists, identity binding / rating / interface /
                    # package tasks must consume cached authoritative content
                    # first instead of force-revalidating the web source and
                    # rediscovering/fetching it on every targeted retry. Explicit
                    # alternate-source escalation may still force revalidation.
                    refresh_tasks = {VERIFY_MANUFACTURER, FIND_OFFICIAL_DOCUMENT, FETCH_DOCUMENT}
                    effective_force = bool(
                        (_text(proof_task) in refresh_tasks and force)
                        or escalation in {"alternate_evidence_lane", "alternate_official_source"}
                    )
                    if escalation:
                        try:
                            resolved = resolver(candidate, force=effective_force, escalation=escalation)
                        except TypeError as error:
                            if not any(token in str(error).lower() for token in ("unexpected keyword", "keyword argument", "positional argument")):
                                raise
                            resolved = resolver(candidate, force=effective_force)
                    else:
                        resolved = resolver(candidate, force=effective_force)
                    call_record["status"] = "completed"
                    call_record["elapsed_ms"] = max(0, int((time.monotonic() - call_started) * 1000))
                    if isinstance(resolved, Mapping):
                        normalized_resolved = _normalize_candidate(
                            resolved,
                            fallback_level=_text(candidate.get("implementation_level")),
                            default_source=_candidate_source_kind(candidate),
                        )
                        candidate = _candidate_evidence_merge(candidate, normalized_resolved)
                    candidate.pop("evidence_resolution_error", None)
                    break
                except Exception as error:
                    call_record["status"] = "error"
                    call_record["error_type"] = type(error).__name__
                    call_record["elapsed_ms"] = max(0, int((time.monotonic() - call_started) * 1000))
                    candidate["evidence_resolution_error"] = str(error)
                    http_error, retryable, category = error_diagnostic_details(error)
                    self.provider_failures.append({
                        "operation": operation,
                        "provider_method": method_name,
                        "proof_task": _text(proof_task),
                        "escalation": _text(escalation),
                        "component_id": _text(candidate.get("component_id")),
                        "manufacturer": _text(candidate.get("manufacturer")),
                        "product_identity": implementation_identity(candidate),
                        "mpn": _text(candidate.get("mpn")),
                        "provider_attempt": retry_number,
                        "retry_exhausted": retry_number >= _provider_retry_limit(),
                        "error_type": type(error).__name__,
                        "error": str(error)[:1000],
                        "HTTP_status_error": http_error,
                        "retryable": retryable,
                        "terminal_failure_reason": category,
                    })
                    if retry_number >= _provider_retry_limit():
                        break
        if implementation_identity(candidate):
            self.cache.put(candidate)
        candidate["implementation_proof"] = build_implementation_proof(candidate)
        return candidate

    def resolve(
        self,
        source: Mapping[str, Any],
        *,
        existing_revision: Mapping[str, Any] | None = None,
        force: bool = False,
        allow_provider_search: bool = True,
        eligible_component_ids: Sequence[str] | None = None,
        proof_task_by_component: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        self.provider_failures = []
        self.provider_calls = []
        source = expand_composite_requirement_source(source)
        base = build_electrical_design_revision(source, existing_revision=existing_revision, advance_downstream=False)
        components = collect_realization_components(source)
        role_by_component = {item["component_id"]: item for item in base.get("implementation_roles", []) if isinstance(item, Mapping) and _text(item.get("component_id"))}
        prior_part_by_component = {
            _text(item.get("component_id")): dict(item)
            for item in _list(_mapping(existing_revision).get("selected_parts"))
            if isinstance(item, Mapping) and _text(item.get("component_id"))
        }
        base_part_by_component = {
            _text(item.get("component_id")): dict(item)
            for item in _list(base.get("selected_parts"))
            if isinstance(item, Mapping) and _text(item.get("component_id"))
        }
        eligible_scope = (
            {_text(value) for value in eligible_component_ids if _text(value)}
            if eligible_component_ids is not None else None
        )
        scheduled_proof_tasks = {
            _text(component_id): _text(task_type)
            for component_id, task_type in _mapping(proof_task_by_component).items()
            if _text(component_id) and _text(task_type)
        }
        overrides: dict[str, dict[str, Any]] = {}
        candidate_audit: list[dict[str, Any]] = []
        # One product/evidence lookup per unique physical implementation family.
        # Instance multiplicity (e.g. four identical motors) fans the same
        # evidenced selection out to each architecture component without spending
        # provider budget four times.
        family_results: dict[str, dict[str, Any]] = {}

        architecture_revision_id = _text(base.get("architecture_revision_id"))
        required_components: list[dict[str, Any]] = []
        for item in components:
            item_id = _text(item.get("id"))
            if not item_id:
                continue
            item_role = role_by_component.get(item_id) or classify_component(
                item, architecture_revision_id=architecture_revision_id
            )
            if (
                _text(item_role.get("implementation_class")) != ImplementationClass.MECHANICAL_ONLY.value
                and item_role.get("included_in_electrical_realization") is not False
            ):
                required_components.append(item)

        # A targeted recovery action must not rediscover or mutate unrelated
        # implementations. Preserve their current working SelectedPart records
        # verbatim while the scoped batch advances. This is also what makes
        # per-component checkpoints monotonic across multiple bounded actions.
        if eligible_scope is not None:
            for item in required_components:
                item_id = _text(item.get("id"))
                if item_id in eligible_scope:
                    continue
                preserved = prior_part_by_component.get(item_id) or base_part_by_component.get(item_id)
                if preserved:
                    overrides[item_id] = deepcopy(preserved)

        # Retry passes operate only on unresolved implementations.  Previously the
        # service walked all N components again, retained the already-proven ones,
        # and still divided the remaining global deadline by those retained rows.
        # That made a second pass look like a full rediscovery and starved the parts
        # that actually needed evidence (e.g. 53s left / 13 apparent parts -> 6s).
        # Preserve resolved selections up front and make the work queue + fair-share
        # denominator consist only of genuinely unresolved parts.
        retained_ids: set[str] = set()
        live_verified_ids: set[str] = set()
        for item in required_components:
            item_id = _text(item.get("id"))
            if eligible_scope is not None and item_id not in eligible_scope:
                continue
            prior = prior_part_by_component.get(item_id) or {}
            if _resolved_part_can_be_retained(
                prior,
                architecture_revision_id=architecture_revision_id,
                existing_revision=_mapping(existing_revision),
            ):
                retained = deepcopy(prior)
                retained["resolution_wait_state"] = ""
                prior_diag = _mapping(retained.get("resolution_diagnostics"))
                retained_diag = {
                    **prior_diag,
                    "retained_resolved": True,
                    "next_strategy": "physical_terminal_resolution",
                }
                retained["resolution_diagnostics"] = retained_diag
                overrides[item_id] = retained
                retained_ids.add(item_id)
                live_verified_ids.add(item_id)
                candidate_audit.append({
                    "component_id": item_id,
                    "part_id": _text(retained.get("id") or _stable_part_id(item_id)),
                    "architecture_identity": _specific_architecture_identity(item),
                    "implementation_level": _text((role_by_component.get(item_id) or {}).get("implementation_class")),
                    "attempt_number": int(prior_diag.get("attempt_number") or 1),
                    "identity_locked": bool(_specific_architecture_identity(item) and _identity_is_user_locked(item)),
                    "replacement_allowed": _replacement_allowed(item),
                    "strategies_attempted": ["retained_resolved_part"],
                    "stage_candidate_counts": {key: 0 for key in ("architecture", "reference_design", "manufacturer", "candidate_discovery", "distributor", "replacement", "open_source", "model")},
                    "candidate_count": 1,
                    "accepted_candidate_count": 1,
                    "complete_candidate_count": 1,
                    "rejected_candidate_count": 0,
                    "rejection_reasons": [],
                    "provider_errors": [],
                    "next_strategy": "physical_terminal_resolution",
                    "current_strategy": _text(retained.get("current_strategy")) or "physical_terminal_resolution",
                    "part_resolution_state": _text(retained.get("part_resolution_state")),
                    "proof_state": _text(retained.get("proof_state")),
                    "resolution_attempts": deepcopy(retained.get("resolution_attempts") or {}),
                    "invalidations": deepcopy(retained.get("resolution_invalidations") or [])[-20:],
                    "final_unresolved_reason": "",
                    "resolution_wait_state": "",
                    "retained_resolved": True,
                })

        work_components = [
            item for item in required_components
            if _text(item.get("id")) not in retained_ids
            and (eligible_scope is None or _text(item.get("id")) in eligible_scope)
        ]
        retry_pass = any(
            int(_mapping(_mapping(prior_part_by_component.get(_text(item.get("id")))).get("resolution_diagnostics")).get("attempt_number") or 0) > 0
            for item in work_components
        )
        retry_priority_by_component: dict[str, dict[str, Any]] = {}
        if retry_pass:
            original_order = {_text(item.get("id")): index for index, item in enumerate(work_components)}
            for item in work_components:
                item_id = _text(item.get("id"))
                prior = prior_part_by_component.get(item_id) or {}
                queue = build_proof_work_queue(item, prior, include_downstream=False)
                source_discovered = any(task.get("source_already_discovered") is True for task in queue)
                deterministic_first = any(task.get("deterministic_extraction_first") is True for task in queue)
                retry_priority_by_component[item_id] = {
                    "remaining_proof_gap": _retry_gap_score(item, prior),
                    "architecture_fanout": _component_fanout(source, item_id),
                    "source_already_discovered": source_discovered,
                    "deterministic_extraction_first": deterministic_first,
                    "original_index": original_order[item_id],
                }
            work_components.sort(key=lambda item: (
                int(retry_priority_by_component[_text(item.get("id"))]["remaining_proof_gap"]),
                -int(retry_priority_by_component[_text(item.get("id"))]["architecture_fanout"]),
                0 if retry_priority_by_component[_text(item.get("id"))]["source_already_discovered"] else 1,
                0 if retry_priority_by_component[_text(item.get("id"))]["deterministic_extraction_first"] else 1,
                int(retry_priority_by_component[_text(item.get("id"))]["original_index"]),
            ))
        total_components = len(work_components)
        required_component_total = len(required_components)
        processed_components = 0
        component_wall_time_ms: dict[str, int] = {}
        budget_deferred_component_ids: list[str] = []
        try:
            configured_part_cap_seconds = max(1.0, min(90.0, float(os.getenv(
                "SCHEMATIC_ELECTRICAL_REALIZATION_MAX_SECONDS_PER_PART", "45"
            ))))
        except (TypeError, ValueError):
            configured_part_cap_seconds = 45.0
        try:
            minimum_viable_part_seconds = max(1.0, min(
                configured_part_cap_seconds,
                float(os.getenv("SCHEMATIC_ELECTRICAL_REALIZATION_MIN_VIABLE_PART_SECONDS", "4")),
            ))
        except (TypeError, ValueError):
            minimum_viable_part_seconds = min(configured_part_cap_seconds, 4.0)

        # Preserve the active phase deadline while individual components receive
        # smaller fair-share deadlines.
        if hasattr(self.provider, "deadline_monotonic"):
            try:
                setattr(self.provider, "_maverick_action_deadline", float(getattr(self.provider, "deadline_monotonic")))
            except (TypeError, ValueError, AttributeError):
                pass

        def live_progress_metadata() -> dict[str, int]:
            return {
                "examined_count": processed_components,
                "verified_count": len(live_verified_ids),
                "required_count": max(1, required_component_total),
                "retry_work_count": total_components,
                "remaining_unexamined_count": max(0, total_components - processed_components),
            }

        for component in work_components:
            component_id = _text(component.get("id"))
            scheduled_proof_task = _text(scheduled_proof_tasks.get(component_id))
            scheduled_replacement_requested = scheduled_proof_task == SELECT_COMPATIBLE_REPLACEMENT
            component_started_at = time.monotonic()
            role = role_by_component.get(component_id) or classify_component(component, architecture_revision_id=architecture_revision_id)
            implementation_level = _infer_implementation_level(
                component, _text(role.get("implementation_class")), component=component
            )
            if implementation_level and implementation_level != _text(role.get("implementation_class")):
                role = {**dict(role), "implementation_class": implementation_level, "classification_corrected_for_exact_part": True}

            # Do not mark a component examined when the action has too little
            # wall-clock time left to perform a meaningful evidence operation.
            # Under the historical unscoped-action bug a 42s one-part envelope
            # was accidentally divided across 16 parts, eventually emitting
            # "Part evidence budget — up to 0s" and still advancing examined
            # counts.  A bounded action now checkpoints immediately instead.
            provider_action_deadline = getattr(self.provider, "_maverick_action_deadline", None)
            if provider_action_deadline is None:
                provider_action_deadline = getattr(self.provider, "deadline_monotonic", None)
            pending_part_seconds: float | None = None
            if provider_action_deadline is not None and hasattr(self.provider, "deadline_monotonic"):
                try:
                    action_deadline = float(provider_action_deadline)
                    remaining_action = max(0.0, action_deadline - time.monotonic())
                    remaining_parts = max(1, total_components - processed_components)
                    fair_share = max(1.0, remaining_action / remaining_parts * 1.15)
                    pending_part_seconds = min(
                        configured_part_cap_seconds,
                        fair_share,
                        remaining_action,
                    )
                    if pending_part_seconds < minimum_viable_part_seconds:
                        budget_deferred_component_ids = [
                            _text(item.get("id"))
                            for item in work_components[processed_components:]
                            if _text(item.get("id"))
                        ]
                        component_label = _text(
                            component.get("label")
                            or component.get("name")
                            or component.get("exact_part")
                            or component_id
                        )
                        self._emit_progress(
                            "part_resolution_budget_deferred",
                            (
                                f"Deferring {component_label} — only {remaining_action:.1f}s remains; "
                                f"at least {minimum_viable_part_seconds:.1f}s is required for another evidence attempt"
                            ),
                            component_id=component_id,
                            component_index=processed_components + 1,
                            component_total=max(1, total_components),
                            required_count=max(1, required_component_total),
                            examined_count=processed_components,
                            verified_count=len(live_verified_ids),
                            remaining_unexamined_count=max(0, total_components - processed_components),
                            status="deferred",
                        )
                        break
                except (TypeError, ValueError):
                    pending_part_seconds = None

            processed_components += 1
            component_label = _text(component.get("label") or component.get("name") or component.get("exact_part") or component_id)
            retry_prefix = "Retrying unresolved primary part" if retry_pass else "Resolving primary part"
            self._emit_progress(
                "part_resolution_component",
                f"{retry_prefix} {processed_components}/{max(1, total_components)} — {component_label}",
                component_id=component_id,
                component_index=processed_components,
                component_total=max(1, total_components),
                **live_progress_metadata(),
            )

            # Fair-share the shared realization deadline across unresolved primary
            # parts only. Already-proven parts are retained above and no longer
            # dilute the time available to an STM32/vendor page that actually needs
            # another retrieval attempt.
            if provider_action_deadline is not None and hasattr(self.provider, "deadline_monotonic"):
                try:
                    action_deadline = float(provider_action_deadline)
                    remaining_action = max(0.0, action_deadline - time.monotonic())
                    remaining_parts = max(1, total_components - processed_components + 1)
                    # Fair-share only the *active phase/action* envelope. The
                    # request-global deadline is intentionally not used here, or
                    # one component could borrow time reserved by the scheduler.
                    fair_share = max(1.0, remaining_action / remaining_parts * 1.15)
                    part_seconds = (
                        pending_part_seconds
                        if pending_part_seconds is not None
                        else min(configured_part_cap_seconds, fair_share, remaining_action)
                    )
                    setattr(
                        self.provider,
                        "deadline_monotonic",
                        min(action_deadline, time.monotonic() + max(0.0, part_seconds)),
                    )
                    self._emit_progress(
                        "part_resolution_budget",
                        f"Part evidence budget — up to {int(round(part_seconds))}s for {component_label}",
                        component_id=component_id,
                        component_index=processed_components,
                        component_total=max(1, total_components),
                        **live_progress_metadata(),
                    )
                except (TypeError, ValueError):
                    pass

            constraints = normalize_selection_constraints(component, extract_hard_constraints(component))
            explicit_impl = _token(
                component.get("implementation_class")
                or component.get("implementation_level")
                or component.get("component_form")
                or component.get("module_classification")
                or _mapping(component.get("metadata")).get("implementation_class")
            )
            # Implementation level is a hard physical constraint when the
            # architecture stated it explicitly or the deterministic classifier
            # has strong evidence. A low-confidence conservative default may be
            # refined by an evidenced candidate (e.g. generic "ADC" -> bare IC).
            if explicit_impl in {item.value for item in ImplementationClass} or float(role.get("confidence") or 0.0) >= 0.9:
                constraints["implementation_type"] = implementation_level

            # Incremental GenericPartResolver migration: route durable cache
            # reuse through the new typed service before entering the legacy
            # discovery/evidence state machine.  A cache miss/UNKNOWN falls
            # through unchanged; no provider/network work occurs in this path.
            if not force and not scheduled_replacement_requested:
                try:
                    typed_requirement = component_requirement_from_legacy(component)
                    generic_cached = self.generic_resolver.resolve(
                        typed_requirement,
                        context={
                            "cache_only": True,
                            # Requirement-first architecture is now allowed to
                            # reuse any durable candidate whose stored facts pass
                            # the *current* deterministic proof contract. Exact
                            # locked selections stay identity-restricted. A
                            # preferred candidate is only a shortcut, not a lock.
                            "restrict_cache_to_preferred": (
                                typed_requirement.selection_policy is SelectionPolicy.EXACT_REQUIRED
                            ),
                            "component": deepcopy(component),
                            "source": deepcopy(dict(source)),
                            "architecture_revision_id": architecture_revision_id,
                        },
                    )
                except Exception as generic_error:
                    generic_cached = None
                    self.provider_failures.append({
                        "operation": "generic_part_resolver_cache_lookup",
                        "component_id": component_id,
                        "error_type": type(generic_error).__name__,
                        "error": str(generic_error)[:1000],
                    })
                if generic_cached is not None and generic_cached.status is PartResolverStatus.VERIFIED and generic_cached.verified_part is not None:
                    cached_base = deepcopy(dict(generic_cached.legacy_record or {}))
                    cached_base["component_id"] = component_id
                    cached_base["id"] = _stable_part_id(component_id)
                    cached_base["implementation_level"] = implementation_level
                    cached_base["implementation_class"] = implementation_level
                    cached_base["hard_constraint_pass"] = True
                    cached_base["hard_constraint_count"] = len(constraints)
                    if generic_cached.proof is not None:
                        cached_base["implementation_proof"] = deepcopy(dict(generic_cached.proof.snapshot))
                    selected_cached = _selection_record(
                        cached_base,
                        component_id,
                        "Reused durable HardwareKnowledgeStore facts and re-evaluated them against the current ComponentRequirement.",
                    )
                    selected_cached["generic_resolver_trace"] = [
                        {
                            "stage": event.stage.value,
                            "status": event.status,
                            "candidate_id": event.candidate_id,
                            "identity_key": event.identity_key,
                            "source_id": event.source_id,
                            "message": event.message,
                            "metadata": deepcopy(dict(event.metadata)),
                        }
                        for event in generic_cached.events
                    ]
                    selected_cached["implementation_proof"] = (
                        deepcopy(dict(generic_cached.proof.snapshot))
                        if generic_cached.proof is not None
                        else build_implementation_proof(selected_cached)
                    )
                    selected_cached["resolution_diagnostics"] = {
                        **_mapping(selected_cached.get("resolution_diagnostics")),
                        "generic_part_resolver": True,
                        "generic_part_resolver_cache_hit": True,
                        "generic_part_resolver_status": generic_cached.status.value,
                        "next_strategy": "physical_terminal_resolution",
                    }
                    overrides[component_id] = selected_cached
                    live_verified_ids.add(component_id)
                    candidate_audit.append({
                        "component_id": component_id,
                        "component_label": component_label,
                        "part_id": _stable_part_id(component_id),
                        "architecture_identity": _specific_architecture_identity(component),
                        "implementation_level": implementation_level,
                        "attempt_number": 0,
                        "identity_locked": _identity_is_user_locked(component),
                        "replacement_allowed": _replacement_allowed(component),
                        "strategies_attempted": ["generic_part_resolver_cache_lookup"],
                        "stage_candidate_counts": {key: 0 for key in ("architecture", "reference_design", "manufacturer", "candidate_discovery", "distributor", "replacement", "open_source", "model")},
                        "candidate_count": 1,
                        "accepted_candidate_count": 1,
                        "complete_candidate_count": 1,
                        "rejected_candidate_count": 0,
                        "rejection_reasons": [],
                        "provider_errors": [],
                        "next_strategy": "physical_terminal_resolution",
                        "current_strategy": "generic_part_resolver_cache_lookup",
                        "part_resolution_state": _text(selected_cached.get("part_resolution_state")),
                        "proof_state": _text(selected_cached.get("proof_state")),
                        "resolution_attempts": deepcopy(selected_cached.get("resolution_attempts") or {}),
                        "invalidations": deepcopy(selected_cached.get("resolution_invalidations") or [])[-20:],
                        "final_unresolved_reason": "",
                        "resolution_wait_state": "",
                        "generic_part_resolver": True,
                    })
                    self._emit_progress(
                        "part_resolution_component",
                        f"Primary part verified from durable knowledge — {component_label}",
                        component_id=component_id,
                        component_index=processed_components,
                        component_total=max(1, total_components),
                        status="done",
                        **live_progress_metadata(),
                    )
                    component_wall_time_ms[component_id] = max(0, int((time.monotonic() - component_started_at) * 1000))
                    continue

            prior_selected = prior_part_by_component.get(component_id) or {}
            prior_diagnostics = _mapping(prior_selected.get("resolution_diagnostics"))
            prior_same_revision = _same_architecture_revision(prior_selected, architecture_revision_id, _mapping(existing_revision))
            exact_identity = _specific_architecture_identity(component)
            # Self-heal stale pre-v16 checkpoints whose typed selected identity was
            # actually requirement prose/configuration shorthand. Only a concrete
            # exact-product record may become the durable proof identity.
            prior_concrete_identity = (
                concrete_exact_identity_record(prior_selected)
                if prior_same_revision and prior_selected else {}
            )
            durable_selected_identity = (
                _text(
                    prior_concrete_identity.get("mpn")
                    or prior_concrete_identity.get("orderable_variant")
                    or prior_concrete_identity.get("product_code")
                    or prior_concrete_identity.get("exact_part")
                )
                if prior_concrete_identity else ""
            )
            proof_identity = exact_identity or durable_selected_identity
            family_key = _resolution_family_key(
                component,
                implementation_level=implementation_level,
                constraints=constraints,
                exact_identity=proof_identity,
            )

            family_prior = family_results.get(family_key)
            if family_prior is not None:
                reused = deepcopy(family_prior["selected"])
                reused["component_id"] = component_id
                reused["implementation_proof"] = build_implementation_proof(reused)
                reused_diag = {
                    **_mapping(reused.get("resolution_diagnostics")),
                    "family_reused": True,
                    "family_reused_from_component_id": family_prior["component_id"],
                    "family_key": family_key,
                }
                reused["resolution_diagnostics"] = reused_diag
                overrides[component_id] = reused
                proof = _mapping(reused.get("implementation_proof"))
                complete = _candidate_resolution_complete(reused)
                if complete:
                    live_verified_ids.add(component_id)
                candidate_audit.append({
                    "component_id": component_id,
                    "component_label": component_label,
                    "part_id": _stable_part_id(component_id),
                    "architecture_identity": exact_identity,
                    "implementation_level": implementation_level,
                    "attempt_number": int(reused_diag.get("attempt_number") or 1),
                    "identity_locked": _identity_is_user_locked(component),
                    "replacement_allowed": _replacement_allowed(component),
                    "strategies_attempted": ["reused_implementation_family"],
                    "stage_candidate_counts": {key: 0 for key in ("architecture", "reference_design", "manufacturer", "candidate_discovery", "distributor", "replacement", "open_source", "model")},
                    "candidate_count": 1,
                    "accepted_candidate_count": 1,
                    "complete_candidate_count": 1 if complete else 0,
                    "rejected_candidate_count": 0,
                    "rejection_reasons": [],
                    "provider_errors": [],
                    "evidence_attempt_diagnostics": deepcopy(_list(reused_diag.get("evidence_attempt_diagnostics"))[-24:]),
                    "failure_categories": deepcopy(_list(reused_diag.get("failure_categories"))),
                    "next_strategy": _text(reused.get("current_strategy")) or ("terminal_evidence_retrieval" if complete else _text(reused_diag.get("next_strategy")) or "retry_family_evidence"),
                    "current_strategy": _text(reused.get("current_strategy")) or ("terminal_evidence_retrieval" if complete else _text(reused_diag.get("next_strategy")) or "retry_family_evidence"),
                    "part_resolution_state": _text(reused.get("part_resolution_state")),
                    "proof_state": _text(reused.get("proof_state")),
                    "resolution_attempts": deepcopy(reused.get("resolution_attempts") or {}),
                    "invalidations": deepcopy(reused.get("resolution_invalidations") or [])[-20:],
                    "final_unresolved_reason": "" if complete else _text(reused_diag.get("final_unresolved_reason")),
                    "resolution_wait_state": _text(reused.get("resolution_wait_state")),
                    "family_reused": True,
                    "family_reused_from_component_id": family_prior["component_id"],
                })
                self._emit_progress(
                    "part_resolution_component",
                    f"{'Primary part verified' if complete else 'Reusing implementation evidence'} — {component_label}",
                    component_id=component_id,
                    component_index=processed_components,
                    component_total=max(1, total_components),
                    status="done",
                    **live_progress_metadata(),
                )
                component_wall_time_ms[component_id] = max(0, int((time.monotonic() - component_started_at) * 1000))
                continue

            attempt_number = int(prior_diagnostics.get("attempt_number") or 0) + 1
            architecture_revision_id = _text(base.get("architecture_revision_id"))
            attempts = normalize_attempt_counters(prior_selected.get("resolution_attempts") if prior_same_revision else {})
            proof_action_history: list[dict[str, Any]] = [
                deepcopy(dict(item)) for item in _list(prior_selected.get("proof_action_history") if prior_same_revision else [])
                if isinstance(item, Mapping)
            ][-96:]
            proof_checkpoint_history: list[dict[str, Any]] = [
                deepcopy(dict(item)) for item in _list(prior_selected.get("proof_checkpoint_history") if prior_same_revision else [])
                if isinstance(item, Mapping)
            ][-64:]
            invalidations: list[dict[str, Any]] = []
            replacement_allowed = bool(
                _replacement_allowed(component)
                or (prior_same_revision and prior_selected.get("maverick_replaceable_identity") is True)
            )
            component_metadata = _mapping(component.get("metadata"))
            selection_constraints = _mapping(component.get("selection_constraints"))
            # Replacement permission is not replacement intent. Architecture
            # may allow a compatible fallback without asking us to abandon a
            # valid selected identity. Only explicit user/request markers can
            # authorize the user-requested replacement cause.
            explicit_replacement_requested = bool(
                component.get("replacement_requested_by_user") is True
                or component.get("user_requested_replacement") is True
                or component.get("force_replacement") is True
                or component_metadata.get("replacement_requested_by_user") is True
                or component_metadata.get("user_requested_replacement") is True
                or selection_constraints.get("replacement_requested_by_user") is True
                or selection_constraints.get("user_requested_replacement") is True
            )
            query = _query_for_component(component)
            replacement_query = _compatible_replacement_query(component)
            scheduled_selection_task = scheduled_proof_task in {SELECT_EXACT_PRODUCT, SELECT_COMPATIBLE_REPLACEMENT}
            scheduled_existing_proof_task = scheduled_proof_task in {
                FETCH_DOCUMENT, BIND_DOCUMENT_IDENTITY, EXTRACT_RATINGS, EXTRACT_INTERFACE, VERIFY_PACKAGE
            }
            scheduled_discovery_task = scheduled_proof_task in {
                "", SELECT_EXACT_PRODUCT, VERIFY_MANUFACTURER, FIND_OFFICIAL_DOCUMENT
            }
            if scheduled_selection_task:
                print(
                    "ELECTRICAL PART SELECTION STAGE "
                    f"component={component_id or '-'} proof_task={scheduled_proof_task or '-'} "
                    f"stage=entered proof_identity={proof_identity or '-'} query={query[:120] or '-'}",
                    flush=True,
                )
            provider_failure_start = len(self.provider_failures)
            strategies_attempted: list[str] = []
            # Expensive authority proof is intentionally narrower than cheap
            # candidate discovery.  Prove the most relevant candidates first,
            # then widen on later bounded passes instead of fetching documents for
            # every LLM/distributor proposal in one request.
            candidate_proof_batch = max(1, min(5, int(os.getenv("ELECTRICAL_PART_EVIDENCE_CANDIDATE_BATCH", "2"))))
            candidate_proof_limit = min(5, candidate_proof_batch * max(1, attempt_number))

            stages: dict[str, list[dict[str, Any]]] = {
                "architecture": [],
                "reference_design": [],
                "manufacturer": [],
                "candidate_discovery": [],
                "distributor": [],
                "replacement": [],
                "open_source": [],
                "model": [],
            }
            if prior_same_revision and prior_selected and prior_concrete_identity:
                stages["architecture"].append(_normalize_candidate(
                    prior_selected,
                    fallback_level=implementation_level,
                    default_source=_candidate_source_kind(prior_selected),
                ))
            existing = _existing_candidate(component, implementation_level)
            if existing and not (
                prior_same_revision
                and prior_selected
                and prior_concrete_identity
                and _matches_architecture_identity(prior_selected, component)
            ):
                # The durable prior row is the same physical architecture identity
                # with strictly more proof state. Re-inserting the raw architecture
                # row would run the same evidence work a second time in this pass.
                stages["architecture"].append(existing)
            # Typed architecture preferences are discovery shortcuts. They enter
            # the same candidate pool as any other architecture proposal, but do
            # not become ``proof_identity`` unless EXACT_REQUIRED was declared.
            for preferred in preferred_candidate_records(component):
                candidate = deepcopy(dict(preferred))
                candidate["source_kind"] = "architecture"
                candidate["source_provider"] = _text(candidate.get("source_provider") or "architecture_preferred_candidate")
                candidate["preferred_candidate"] = True
                candidate["selection_reason"] = _text(candidate.get("selection_reason") or "Architecture preferred candidate; fallback allowed by requirement contract.")
                normalized_preferred = _normalize_candidate(
                    candidate,
                    fallback_level=implementation_level,
                    default_source="architecture",
                )
                if implementation_identity(normalized_preferred):
                    stages["architecture"].append(normalized_preferred)
            stages["reference_design"].extend(_approved_reference_candidates(source, component))
            stages["open_source"].extend(_approved_open_hardware_candidates(source, component))
            for raw in _list(component.get("part_candidates") or component.get("implementation_candidates")):
                if not isinstance(raw, Mapping):
                    continue
                candidate = dict(raw)
                for authority_key in (
                    "source_authority_verified", "reference_authority_verified",
                    "open_hardware_authority_verified", "manufacturer_domain_trusted",
                    "manufacturer_trust_basis",
                ):
                    candidate.pop(authority_key, None)
                candidate["source_kind"] = "model"
                stages["model"].append(candidate)

            accepted: list[dict[str, Any]] = []
            rejected: list[dict[str, Any]] = []
            seen_candidates: set[tuple[str, str, str, str]] = set()
            attempt_keys_incremented: set[str] = set()

            def count_stage_attempt(strategy: str) -> None:
                key = _attempt_key_for_strategy(strategy)
                if key and key not in attempt_keys_incremented:
                    _increment_attempt(attempts, key)
                    attempt_keys_incremented.add(key)

            def proof_progress_signature(candidate: Mapping[str, Any]) -> str:
                proof = _mapping(candidate.get("implementation_proof")) or build_implementation_proof(candidate)
                evidence = _mapping(candidate.get("evidence"))
                records = [
                    {
                        "id": _text(item.get("evidence_id") or item.get("id")),
                        "url": _text(item.get("source_url")),
                        "hash": _text(item.get("content_hash") or item.get("document_hash")),
                        "binding": _text(item.get("identity_binding")),
                    }
                    for item in _dedupe_evidence_records(candidate.get("evidence_records"), evidence.get("evidence_records"))
                ]
                payload = {
                    "identity": implementation_identity(candidate),
                    "manufacturer": _text(candidate.get("manufacturer")),
                    "manufacturer_domain_trusted": candidate.get("manufacturer_domain_trusted") is True,
                    "proof_state": derive_part_proof_state(candidate),
                    "missing": sorted(_text(item) for item in _list(proof.get("missing"))),
                    "datasheet_url": _text(candidate.get("datasheet_url")),
                    "manufacturer_product_url": _text(candidate.get("manufacturer_product_url") or candidate.get("official_product_url")),
                    "document_hash": _text(evidence.get("document_hash") or candidate.get("evidence_revision")),
                    "records": records,
                    "ratings": candidate.get("ratings") or candidate.get("specifications") or evidence.get("supply_ranges") or evidence.get("current_ratings"),
                    "interfaces": candidate.get("interfaces") or candidate.get("interface_contract") or evidence.get("interfaces"),
                    "package": _text(candidate.get("package")),
                }
                return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()[:24]

            def advance_candidate_proofs(candidate: Mapping[str, Any]) -> dict[str, Any]:
                current = deepcopy(dict(candidate))
                max_tasks = max(1, min(10, int(os.getenv("ELECTRICAL_PROOF_TASKS_PER_COMPONENT_PASS", "6"))))
                executed = 0
                while executed < max_tasks:
                    # Production evidence resolution keeps source/evidence facts in
                    # durable caches. Rehydrate them before choosing the next DAG
                    # node so a fetched document cannot regress back to FETCH or
                    # VERIFY_MANUFACTURER because a partial SelectedPart omitted it.
                    if isinstance(self.provider, ExistingEvidenceProvider):
                        current = rehydrate_durable_evidence(current)
                    current["implementation_proof"] = build_implementation_proof(current)
                    queue = [
                        item for item in build_proof_work_queue(component, current, include_downstream=False)
                        if _text(item.get("phase")) == "part_resolution"
                    ]
                    queue.sort(key=task_priority_key)
                    if scheduled_proof_task:
                        # The recovery scheduler owns the proof DAG node. A scoped
                        # network action may execute only that node; it cannot silently
                        # fall backwards into discovery or forwards into a different
                        # proof operation. Selection/replacement tasks are handled by
                        # the candidate-selection lanes below.
                        if scheduled_proof_task in {SELECT_EXACT_PRODUCT, SELECT_COMPATIBLE_REPLACEMENT}:
                            current["scheduled_proof_task"] = scheduled_proof_task
                            break
                        task = next(
                            (item for item in queue if _text(item.get("task_type")) == scheduled_proof_task),
                            None,
                        )
                        if task is None:
                            reachable = [_text(item.get("task_type")) for item in queue if _text(item.get("task_type"))]
                            # A scheduler decision may have been made from a partial
                            # checkpoint just before durable source/evidence state was
                            # rehydrated. If the durable facts move strictly *forward*
                            # in the proof DAG, execute that now-reachable node rather
                            # than spending an action on a scheduler mismatch. Never
                            # fast-forward backwards or across product selection.
                            first_reachable = reachable[0] if reachable else ""
                            try:
                                scheduled_rank = PROOF_TASK_ORDER.index(scheduled_proof_task)
                                reachable_rank = PROOF_TASK_ORDER.index(first_reachable)
                            except ValueError:
                                scheduled_rank = reachable_rank = -1
                            if (
                                first_reachable
                                and scheduled_rank >= 0
                                and reachable_rank > scheduled_rank
                                and first_reachable not in {SELECT_EXACT_PRODUCT, SELECT_COMPATIBLE_REPLACEMENT}
                            ):
                                task = queue[0]
                                current["proof_task_scheduler_fast_forward"] = {
                                    "scheduled_task": scheduled_proof_task,
                                    "executed_task": first_reachable,
                                    "reason": "durable_proof_state_advanced",
                                }
                            else:
                                current["proof_task_scheduler_mismatch"] = {
                                    "scheduled_task": scheduled_proof_task,
                                    "reachable_tasks": reachable,
                                    "required_prerequisite": first_reachable,
                                }
                                current["implementation_proof"] = build_implementation_proof(current)
                                break
                    elif not queue:
                        if force and executed == 0 and implementation_identity(current):
                            # Explicit authoritative revalidation is allowed to revisit
                            # a complete part only when no scheduler proof-task override
                            # exists. Automatic recovery never invents a FETCH task.
                            task = {
                                "task_type": FETCH_DOCUMENT,
                                "component_id": component_id,
                                "phase": "part_resolution",
                                "reason": "Explicit authoritative revalidation requested.",
                                "input_fingerprint": proof_progress_signature(current),
                                "source_set_fingerprint": _text(current.get("evidence_revision")),
                                "source_already_discovered": True,
                                "deterministic_extraction_first": False,
                                "requires_discovery": False,
                            }
                        else:
                            break
                    else:
                        task = queue[0]
                    task_type = _text(task.get("task_type"))
                    if task_type in {SELECT_EXACT_PRODUCT, SELECT_COMPATIBLE_REPLACEMENT}:
                        break
                    strategy = {
                        VERIFY_MANUFACTURER: "manufacturer_verification",
                        FIND_OFFICIAL_DOCUMENT: "official_documentation_retrieval",
                        FETCH_DOCUMENT: "official_documentation_retrieval",
                        BIND_DOCUMENT_IDENTITY: "official_documentation_retrieval",
                        EXTRACT_RATINGS: "rating_evidence_retrieval",
                        EXTRACT_INTERFACE: "interface_evidence_retrieval",
                        VERIFY_PACKAGE: "implementation_evidence_retrieval",
                    }.get(task_type, "implementation_evidence_retrieval")
                    count_stage_attempt(strategy)
                    escalation = escalation_for_repeated_no_change(task, proof_action_history)
                    no_change_count = previous_no_change_count(proof_action_history, task)
                    before_signature = proof_progress_signature(current)
                    before_state = derive_part_proof_state(current)
                    before_missing = _unique(_list(_mapping(current.get("implementation_proof")).get("missing")))
                    if escalation == "external_wait" and no_change_count >= 2:
                        # UNKNOWN proof is an evidence state, not a selection
                        # failure. Park only after the selected identity remains
                        # valid and every currently known authoritative source lane
                        # has been attempted. A newly discovered sibling source is
                        # fresh work even if another URL timed out twice.
                        if external_evidence_wait_eligible(current, exhausted=True):
                            current["resolution_wait_state"] = "waiting_for_external_evidence"
                            current["proof_terminal_escalation"] = "waiting_for_external_evidence"
                            proof_action_history.append({
                                "component_id": component_id,
                                "resolution_attempt": attempt_number,
                                "task_type": task_type,
                                "action_signature": action_signature(task),
                                "input_fingerprint": _text(task.get("input_fingerprint")),
                                "source_set_fingerprint": _text(task.get("source_set_fingerprint")),
                                "status": "skipped_duplicate",
                                "advanced": False,
                                "escalation": escalation,
                                "before_state": before_state,
                                "after_state": before_state,
                                "missing_before": before_missing,
                                "missing_after": before_missing,
                            })
                            break
                        if has_untried_authoritative_source(current):
                            escalation = (
                                "alternate_official_source"
                                if task_type in {EXTRACT_RATINGS, EXTRACT_INTERFACE, VERIFY_PACKAGE}
                                else "alternate_evidence_lane"
                            )
                    evidence_input = deepcopy(current)
                    if isinstance(task.get("fact_extraction_request"), Mapping):
                        evidence_input["fact_extraction_request"] = deepcopy(dict(task.get("fact_extraction_request")))
                        evidence_input["requested_fact_predicates"] = deepcopy(task.get("requested_fact_predicates") or [])
                    refreshed = self._resolve_evidence(
                        evidence_input,
                        force=force,
                        proof_task=task_type,
                        escalation=escalation,
                    )
                    refreshed["component_id"] = component_id
                    refreshed["implementation_level"] = _infer_implementation_level(refreshed, implementation_level, component=component)
                    # Proof-task providers intentionally return scoped/partial records.
                    # Never replace the selected candidate wholesale: that can erase an
                    # already exact-bound manufacturer EvidenceRecord or let an unrelated
                    # discovery candidate become the selected identity.  The typed merge
                    # is monotonic and rejects lower-authority identity conflicts while
                    # still unioning compatible evidence, facts, URLs and diagnostics.
                    merged = _candidate_evidence_merge(current, refreshed)
                    if implementation_identity(current) and implementation_identity(refreshed) and not _matches_selected_identity(refreshed, implementation_identity(current)):
                        conflicts = _list(merged.get("proof_refresh_identity_conflicts"))
                        conflict = {
                            "selected_identity": implementation_identity(current),
                            "refresh_identity": implementation_identity(refreshed),
                            "proof_task": task_type,
                            "reason": "task_scoped_refresh_cannot_replace_selected_identity",
                        }
                        if conflict not in conflicts:
                            conflicts.append(conflict)
                        merged["proof_refresh_identity_conflicts"] = conflicts[-16:]
                    refreshed = merged
                    refreshed["implementation_proof"] = build_implementation_proof(refreshed)
                    if _text(refreshed.get("proof_terminal_escalation")) == "waiting_for_external_evidence":
                        refreshed["resolution_wait_state"] = "waiting_for_external_evidence"
                    after_signature = proof_progress_signature(refreshed)
                    after_state = derive_part_proof_state(refreshed)
                    after_missing = _unique(_list(_mapping(refreshed.get("implementation_proof")).get("missing")))
                    advanced = after_signature != before_signature
                    proof_action_history.append({
                        "component_id": component_id,
                        "resolution_attempt": attempt_number,
                        "task_type": task_type,
                        "action_signature": action_signature(task),
                        "input_fingerprint": _text(task.get("input_fingerprint")),
                        "source_set_fingerprint": _text(task.get("source_set_fingerprint")),
                        "status": "advanced" if advanced else "no_change",
                        "advanced": advanced,
                        "escalation": escalation,
                        "before_state": before_state,
                        "after_state": after_state,
                        "missing_before": before_missing,
                        "missing_after": after_missing,
                        "provider_operation": task_type,
                    })
                    proof_action_history[:] = proof_action_history[-96:]
                    current = refreshed
                    executed += 1
                    if _text(current.get("resolution_wait_state")) == "waiting_for_external_evidence":
                        break
                    if scheduled_proof_task:
                        if advanced:
                            proof_checkpoint_history.append({
                                "component_id": component_id,
                                "resolution_attempt": attempt_number,
                                "task_type": task_type,
                                "proof_state": after_state,
                                "missing_proof_fields": after_missing,
                                "evidence_revision": _text(current.get("evidence_revision")),
                                "checkpoint_signature": after_signature,
                            })
                            proof_checkpoint_history[:] = proof_checkpoint_history[-64:]
                        # Exactly one scheduled DAG node per outer action. Recompute
                        # the queue from the checkpoint on the next orchestration turn.
                        break
                    if advanced:
                        proof_checkpoint_history.append({
                            "component_id": component_id,
                            "resolution_attempt": attempt_number,
                            "task_type": task_type,
                            "proof_state": after_state,
                            "missing_proof_fields": after_missing,
                            "evidence_revision": _text(current.get("evidence_revision")),
                            "checkpoint_signature": after_signature,
                        })
                        proof_checkpoint_history[:] = proof_checkpoint_history[-64:]
                        # Recompute immediately. Production providers expose
                        # task-specific extractors, so a newly discovered document can
                        # make rating/interface work reachable in the same bounded
                        # component visit. Legacy/injected providers with only a broad
                        # resolver get at most one broad call per pass, preventing the
                        # same operation from being repeated under a different label.
                        next_queue = [
                            item for item in build_proof_work_queue(component, current, include_downstream=False)
                            if _text(item.get("phase")) == "part_resolution"
                        ]
                        next_type = _text(next_queue[0].get("task_type")) if next_queue else ""
                        next_specific = {
                            VERIFY_MANUFACTURER: "verify_manufacturer_evidence",
                            FIND_OFFICIAL_DOCUMENT: "find_official_document_evidence",
                            FETCH_DOCUMENT: "fetch_official_document_evidence",
                            BIND_DOCUMENT_IDENTITY: "bind_document_identity_evidence",
                            EXTRACT_RATINGS: "resolve_rating_evidence",
                            EXTRACT_INTERFACE: "resolve_interface_evidence",
                            VERIFY_PACKAGE: "resolve_package_evidence",
                        }.get(next_type, "")
                        if next_type and next_specific and callable(getattr(self.provider, next_specific, None)):
                            continue
                        break
                    # Do not repeat identical input + source + action in this pass.
                    break
                current["proof_action_history"] = deepcopy(proof_action_history[-96:])
                current["proof_checkpoint_history"] = deepcopy(proof_checkpoint_history[-64:])
                current["proof_work_queue"] = build_proof_work_queue(component, current, include_downstream=True)
                return current

            def evaluate_stage(
                stage_name: str,
                values: Sequence[Mapping[str, Any]],
                *,
                lock_identity: bool,
                verify_evidence: bool = True,
            ) -> None:
                for raw in values:
                    candidate = _normalize_candidate(raw, fallback_level=implementation_level, default_source=stage_name)
                    candidate["component_id"] = component_id
                    candidate["implementation_level"] = _infer_implementation_level(candidate, implementation_level, component=component)
                    # Provider/search refreshes are partial by nature. If they refer
                    # to the same exact physical identity as the durable SelectedPart,
                    # merge them onto that stronger proof state before evaluation. A
                    # timeout/search miss can add diagnostics but cannot demote a
                    # previously bound manufacturer EvidenceRecord.
                    if (
                        prior_same_revision
                        and prior_selected
                        and implementation_identity(prior_selected)
                        and _matches_selected_identity(candidate, implementation_identity(prior_selected))
                    ):
                        # Once an exact identity is locked, a partial provider
                        # refresh may refine evidence for that same part but may
                        # not silently swap its manufacturer.  This prevents an
                        # MPN suffix or mirror hostname (for example ``ZXNV``)
                        # from being promoted as a new manufacturer and then
                        # contaminating first-party evidence discovery.  Registry
                        # canonicalization still permits legitimate aliases.
                        if lock_identity and _locked_manufacturer_conflict(prior_selected, candidate):
                            # A conflicting provider refresh is not evidence that
                            # the already manufacturer-bound durable product is
                            # invalid.  Ignore the refresh rather than turning it
                            # into a rejection reason that can later poison the
                            # selected part (live example: CNHL 2001004BK was
                            # exact-product bound, then a model refresh labelled
                            # the same code as Gens ace).  Genuine authoritative
                            # invalidation still occurs below when a compatible
                            # same-manufacturer candidate fails hard constraints.
                            continue
                        candidate = _candidate_evidence_merge(prior_selected, candidate)
                        candidate["component_id"] = component_id
                        candidate["implementation_level"] = _infer_implementation_level(candidate, implementation_level, component=component)
                    candidate_identity = candidate_identity_record(candidate)
                    if not candidate_identity:
                        candidate["hard_constraint_pass"] = False
                        candidate["rejection_reasons"] = [
                            "candidate did not identify exactly one concrete physical product; retain it as a selection requirement, not an exact part."
                        ]
                        candidate["implementation_proof"] = build_implementation_proof(candidate)
                        rejected.append(candidate)
                        continue
                    candidate["candidate_identity"] = candidate_identity
                    role_mismatch = physical_role_mismatch_reason(component, candidate)
                    if role_mismatch:
                        candidate["hard_constraint_pass"] = False
                        candidate["rejection_reasons"] = [role_mismatch]
                        candidate["implementation_proof"] = build_implementation_proof(candidate)
                        rejected.append(candidate)
                        continue
                    dedupe_key = (
                        _token(candidate.get("manufacturer")),
                        _token(candidate_identity.get("mpn") or candidate_identity.get("product_code") or candidate_identity.get("exact_part")),
                        _candidate_source_kind(candidate, stage_name),
                        "replacement" if stage_name == "replacement" else "primary",
                    )
                    if not dedupe_key[1] or dedupe_key in seen_candidates:
                        continue
                    seen_candidates.add(dedupe_key)
                    identity_matches_lock = (
                        _matches_architecture_identity(candidate, component)
                        if exact_identity
                        else _matches_selected_identity(candidate, proof_identity)
                    )
                    if proof_identity and lock_identity and not identity_matches_lock:
                        candidate["hard_constraint_pass"] = False
                        candidate_identity_text = implementation_identity(candidate) or "<unknown>"
                        candidate_mpn_norm = re.sub(r"[^a-z0-9]", "", _text(candidate_identity_text).casefold())
                        proof_mpn_norm = re.sub(r"[^a-z0-9]", "", _text(proof_identity).casefold())
                        architecture_manufacturer = _text(
                            component.get("manufacturer") or _mapping(component.get("metadata")).get("manufacturer")
                        )
                        candidate_manufacturer = _text(candidate.get("manufacturer"))
                        if candidate_mpn_norm and candidate_mpn_norm == proof_mpn_norm and architecture_manufacturer and candidate_manufacturer:
                            candidate["rejection_reasons"] = [
                                "LOCKED_MANUFACTURER_CONFLICT: exact product identity "
                                f"{proof_identity} matches, but candidate manufacturer {candidate_manufacturer} "
                                f"conflicts with locked manufacturer {architecture_manufacturer}."
                            ]
                        else:
                            candidate["rejection_reasons"] = [
                                f"candidate identity {candidate_identity_text} does not match selected exact identity {proof_identity}."
                            ]
                        candidate["implementation_proof"] = build_implementation_proof(candidate)
                        rejected.append(candidate)
                        continue
                    evaluation = evaluate_hard_constraints(candidate, constraints)
                    candidate.update(evaluation)
                    if evaluation["rejection_reasons"]:
                        candidate["implementation_proof"] = build_implementation_proof(candidate)
                        if prior_same_revision and _matches_architecture_identity(candidate, component):
                            invalidation = _authoritative_invalidation(
                                prior_selected, candidate, evaluation["rejection_reasons"],
                                architecture_revision_id=architecture_revision_id,
                            )
                            if invalidation:
                                invalidations.append(invalidation)
                        rejected.append(candidate)
                        continue
                    if implementation_identity(candidate):
                        candidate["implementation_proof"] = build_implementation_proof(candidate)
                        if verify_evidence and (candidate["implementation_proof"].get("complete") is not True or force):
                            candidate = advance_candidate_proofs(candidate)
                            evaluation = evaluate_hard_constraints(candidate, constraints)
                            candidate.update(evaluation)
                            candidate["implementation_proof"] = build_implementation_proof(candidate)
                            if evaluation["rejection_reasons"]:
                                if prior_same_revision and _matches_architecture_identity(candidate, component):
                                    invalidation = _authoritative_invalidation(
                                        prior_selected, candidate, evaluation["rejection_reasons"],
                                        architecture_revision_id=architecture_revision_id,
                                    )
                                    if invalidation:
                                        invalidations.append(invalidation)
                                rejected.append(candidate)
                                continue
                    accepted.append(candidate)

            # 1. Canonical architecture/BOM identity. Never degrade a concrete
            # product into a broad role before trying to prove the exact product.
            if stages["architecture"]:
                strategies_attempted.append("architecture_exact_identity")
                evaluate_stage(
                    "architecture",
                    stages["architecture"],
                    lock_identity=bool(proof_identity),
                    verify_evidence=bool(proof_identity),
                )

            # 2. Approved reference evidence is authoritative before any public
            # search and is useful for commercial modules that lack distributor MPNs.
            if stages["reference_design"] or stages["open_source"]:
                strategies_attempted.append("approved_reference_evidence")
                evaluate_stage("reference_design", stages["reference_design"], lock_identity=bool(proof_identity), verify_evidence=bool(proof_identity))
                evaluate_stage("open_source", stages["open_source"], lock_identity=bool(proof_identity), verify_evidence=bool(proof_identity))

            def has_complete_candidate() -> bool:
                return any(_candidate_resolution_complete(item) for item in accepted)

            def exact_progress_candidates() -> list[dict[str, Any]]:
                values = [
                    item for item in accepted
                    if proof_identity
                    and (
                        _matches_architecture_identity(item, component)
                        if exact_identity else _matches_selected_identity(item, proof_identity)
                    )
                    and item.get("hard_constraint_pass") is not False
                ]
                values.sort(key=lambda item: (-proof_state_rank(derive_part_proof_state(item)), _candidate_sort_key(item)))
                return values

            def best_exact_progress() -> dict[str, Any] | None:
                values = exact_progress_candidates()
                return values[0] if values else None

            def exact_progress_state() -> str:
                candidate = best_exact_progress()
                return derive_part_proof_state(candidate) if candidate else PartProofState.UNRESOLVED_ROLE.value

            def exact_progress_missing() -> set[str]:
                candidate = best_exact_progress()
                if not candidate:
                    return set()
                proof = _mapping(candidate.get("implementation_proof")) or build_implementation_proof(candidate)
                return {_token(item) for item in _list(proof.get("missing"))}

            def exact_needs_document_evidence() -> bool:
                """True while the exact product still lacks durable authority proof.

                A trusted URL can advance the durable state to OFFICIAL_DOCUMENT_FOUND
                before the document bytes/evidence record were actually acquired.  Do
                not let the ordinal proof state suppress alternate manufacturer,
                candidate-discovery, or distributor evidence lanes in that case.
                """
                candidate = best_exact_progress()
                if not candidate:
                    return True
                missing = exact_progress_missing()
                if any(
                    item == "evidence"
                    or "documentation" in item
                    or item in {"datasheet_or_official_documentation", "official_manufacturer_documentation"}
                    for item in missing
                ):
                    return True
                return not _candidate_has_authoritative_evidence(candidate)

            def exact_identity_in_proof_recovery() -> bool:
                """True when product discovery is done and only proof is missing.

                A durable selected identity must never be reopened as generic product
                discovery merely because a rating/interface extractor made no progress.
                Identity and evidence dimensions are monotonic and independent.
                """
                candidate = best_exact_progress()
                if (
                    not proof_identity
                    or explicit_replacement_requested
                    or not candidate
                    or candidate.get("hard_constraint_pass") is False
                ):
                    return False
                has_durable_selected_identity = bool(durable_selected_identity and prior_same_revision)
                has_manufacturer = bool(_text(candidate.get("manufacturer") or _mapping(candidate.get("documentation")).get("manufacturer")))
                return bool(implementation_identity(candidate) and has_manufacturer and (has_durable_selected_identity or attempt_number > 1))

            def exact_only_needs_local_extraction() -> bool:
                candidate = best_exact_progress()
                if not candidate or not implementation_identity(candidate):
                    return False
                missing = exact_progress_missing()
                if not missing:
                    return False
                extraction_only = {
                    "verified_ratings", "ratings", "verified_electrical_interface",
                    "interface", "interfaces", "package", "verified_package",
                    "hard_constraints", "hard_constraints_unverified",
                }
                document_state = state_at_least(
                    derive_part_proof_state(candidate), PartProofState.OFFICIAL_DOCUMENT_FOUND.value
                )
                has_bound_source = bool(
                    _candidate_has_authoritative_evidence(candidate)
                    or _text(candidate.get("datasheet_url") or candidate.get("manufacturer_product_url") or candidate.get("official_product_url"))
                )
                return document_state and has_bound_source and missing.issubset(extraction_only)

            # Model-authored candidate identities are proposals, not evidence.
            # They may only win after the evidence resolver proves them.
            if (
                not scheduled_existing_proof_task
                and not scheduled_replacement_requested
                and not has_complete_candidate()
                and stages["model"]
                and not (proof_identity and state_at_least(exact_progress_state(), PartProofState.MANUFACTURER_VERIFIED.value))
            ):
                evaluate_stage(
                    "model",
                    stages["model"],
                    lock_identity=bool(proof_identity and not explicit_replacement_requested),
                    verify_evidence=bool(proof_identity),
                )

            # 3/4. Resolve the exact product through manufacturer identity and
            # official documentation before touching distributor discovery.
            if (
                scheduled_discovery_task
                and not scheduled_replacement_requested
                and allow_provider_search and proof_identity and not has_complete_candidate()
                and not exact_only_needs_local_extraction()
                and (
                    not state_at_least(exact_progress_state(), PartProofState.MANUFACTURER_VERIFIED.value)
                    or exact_needs_document_evidence()
                )
            ):
                strategies_attempted.append("manufacturer_exact_product")
                count_stage_attempt("manufacturer_verification")
                stages["manufacturer"].extend(self._provider_values(
                    "normalize_identity",
                    component=component,
                    constraints=constraints,
                    query=proof_identity,
                    operation="normalize_identity",
                    source=source,
                ))
                stages["manufacturer"].extend(self._provider_values(
                    "search_manufacturer_candidates",
                    component=component,
                    constraints=constraints,
                    query=proof_identity,
                    operation="search_manufacturer_candidates",
                    source=source,
                ))
                strategies_attempted.append("official_documentation")
                evaluate_stage("manufacturer", stages["manufacturer"], lock_identity=True)

            # 5. Candidate discovery may propose concrete manufacturer/product
            # identities for hardware classes that distributor catalogs do not
            # cover well (commercial boards, modules, robotics hardware, etc.).
            # These records have NO evidence authority: evaluate_stage immediately
            # sends each identity through the official evidence resolver before it
            # can count as complete.
            discovery_query = proof_identity or query
            if (
                scheduled_proof_task in {"", SELECT_EXACT_PRODUCT}
                and allow_provider_search
                and discovery_query
                and not has_complete_candidate()
                # If exact product + manufacturer are already durable, this is no
                # longer a product-discovery problem. Let the manufacturer/document
                # resolver target the missing proof fields and preserve its progress.
                and not exact_identity_in_proof_recovery()
                and not exact_only_needs_local_extraction()
                and not (
                    proof_identity
                    and state_at_least(exact_progress_state(), PartProofState.OFFICIAL_DOCUMENT_FOUND.value)
                    and not exact_needs_document_evidence()
                )
                and callable(getattr(self.provider, "propose_product_candidates", None))
            ):
                strategies_attempted.append("candidate_discovery")
                count_stage_attempt("candidate_discovery")
                if scheduled_selection_task:
                    print(
                        "ELECTRICAL PART SELECTION STAGE "
                        f"component={component_id or '-'} proof_task={scheduled_proof_task or '-'} "
                        "stage=candidate_discovery_start",
                        flush=True,
                    )
                stages["candidate_discovery"].extend(self._provider_values(
                    "propose_product_candidates",
                    component=component,
                    constraints=constraints,
                    query=discovery_query,
                    operation="propose_product_candidates",
                    source=source,
                ))
                evaluate_stage(
                    "candidate_discovery",
                    stages["candidate_discovery"][:candidate_proof_limit],
                    lock_identity=bool(exact_identity and not replacement_allowed),
                    verify_evidence=bool(exact_identity),
                )
                if scheduled_selection_task:
                    print(
                        "ELECTRICAL PART SELECTION STAGE "
                        f"component={component_id or '-'} proof_task={scheduled_proof_task or '-'} "
                        f"stage=candidate_discovery_done candidates={len(stages['candidate_discovery'])}",
                        flush=True,
                    )

            # 6. Distributor search is a fallback/discovery source, not the
            # electrical authority gate. Generic roles are allowed to enter this
            # search path instead of silently remaining 0/N forever.
            if (
                scheduled_proof_task in {"", SELECT_EXACT_PRODUCT}
                and allow_provider_search
                and query
                and not has_complete_candidate()
                and not exact_only_needs_local_extraction()
                and not (
                    proof_identity
                    and state_at_least(exact_progress_state(), PartProofState.OFFICIAL_DOCUMENT_FOUND.value)
                    and not exact_needs_document_evidence()
                )
                and _distributor_search_allowed(
                    component,
                    implementation_level,
                    proof_identity,
                    role_confidence=float(role.get("confidence") or 0.0),
                    # Treat discovery as sufficient only when it actually
                    # produced a manufacturer-verifiable concrete identity. A
                    # provider merely existing must not suppress distributor
                    # fallback for weak commercial-product proposals.
                    discovery_available=(
                        (
                            implementation_level in {
                                ImplementationClass.PREBUILT_MODULE.value,
                                ImplementationClass.BOARD_MODULE.value,
                            }
                            and callable(getattr(self.provider, "propose_product_candidates", None))
                        )
                        or any(
                            isinstance(item, Mapping)
                            and _candidate_has_external_identity_anchor(item)
                            and not _looks_like_synthetic_model_identity(item)
                            for item in stages["candidate_discovery"]
                        )
                    ),
                )
            ):
                strategies_attempted.append("distributor_search")
                count_stage_attempt("candidate_discovery")
                stages["distributor"].extend(self._provider_values(
                    "search_candidates",
                    component=component,
                    constraints=constraints,
                    query=proof_identity or query,
                    operation="search_candidates",
                    source=source,
                ))
                evaluate_stage(
                    "distributor",
                    stages["distributor"][:candidate_proof_limit],
                    lock_identity=bool(proof_identity and not explicit_replacement_requested),
                    verify_evidence=bool(proof_identity),
                )

            # Requirements without an exact product have a separate selection
            # phase. Discovery/catalog/model rows are identities only: reject
            # known hard incompatibilities, rank the remaining concrete products,
            # select exactly one, and *then* send that identity through the
            # authoritative evidence resolver. Search snippets/proposals never
            # become electrical evidence merely by being selected.
            if not proof_identity and accepted:
                selection_pool = _merge_compatible_candidate_evidence(accepted)
                concrete_pool: list[dict[str, Any]] = []
                for item in selection_pool:
                    if not exact_identity_record(item):
                        continue
                    if _looks_like_synthetic_model_identity(item):
                        rejected_item = deepcopy(dict(item))
                        rejected_item.setdefault("rejection_reasons", [])
                        rejected_item["rejection_reasons"] = _unique([
                            *_list(rejected_item.get("rejection_reasons")),
                            "MODEL_SYNTHETIC_IDENTITY_UNANCHORED: generated category/spec code has no external product source.",
                        ])
                        rejected.append(rejected_item)
                        continue
                    if _opaque_catalog_identity_unanchored(item):
                        rejected_item = deepcopy(dict(item))
                        rejected_item.setdefault("rejection_reasons", [])
                        rejected_item["rejection_reasons"] = _unique([
                            *_list(rejected_item.get("rejection_reasons")),
                            "OPAQUE_CATALOG_IDENTITY_UNANCHORED: opaque product code requires manufacturer plus an external manufacturer/distributor/reference/user identity anchor.",
                        ])
                        rejected.append(rejected_item)
                        continue
                    # Requirement-only resolution may use LLM/model output to form
                    # discovery queries, but a model-only marketing name is not one
                    # concrete commercial product.  Require an external identity anchor
                    # before committing it as selected exact implementation.
                    if _candidate_source_kind(item) == "model" and not _candidate_has_external_identity_anchor(item):
                        model_identity = exact_identity_record(item)
                        explicit_orderable_code = _text(
                            model_identity.get("mpn")
                            or model_identity.get("product_code")
                            or model_identity.get("manufacturer_product_number")
                            or model_identity.get("ordering_code")
                            or model_identity.get("catalog_sku")
                        )
                        if not explicit_orderable_code:
                            rejected_item = deepcopy(dict(item))
                            rejected_item.setdefault("rejection_reasons", [])
                            rejected_item["rejection_reasons"] = _unique([
                                *_list(rejected_item.get("rejection_reasons")),
                                "MODEL_IDENTITY_UNANCHORED: marketing-name-only model proposal retained as discovery hint until an external source anchors the exact product.",
                            ])
                            rejected.append(rejected_item)
                            continue
                    concrete_pool.append(item)
                selection_pool = concrete_pool
                selection_pool.sort(key=_product_selection_sort_key)
                if selection_pool:
                    selected_requirement_candidate = deepcopy(selection_pool[0])
                    selected_requirement_candidate["candidate_identity"] = candidate_identity_record(selected_requirement_candidate)
                    selected_requirement_candidate["selected_exact_identity"] = exact_identity_record(selected_requirement_candidate)
                    selected_requirement_candidate["maverick_replaceable_identity"] = True
                    selected_requirement_candidate["selection_reason"] = (
                        "Selected from concrete candidates after deterministic hard-constraint filtering and provider-neutral ranking; "
                        "authoritative evidence verification follows selection."
                    )
                    selected_requirement_candidate["selection_rank"] = 1
                    selected_requirement_candidate["selection_candidate_count"] = len(selection_pool)
                    strategies_attempted.append("product_selection")
                    selected_identity_debug = exact_identity_record(selected_requirement_candidate)
                    print(
                        "ELECTRICAL PART SELECTION CHOSEN "
                        f"component={component_id or '-'} "
                        f"manufacturer={_text(selected_identity_debug.get('manufacturer')) or '-'} "
                        f"identity={_text(selected_identity_debug.get('mpn') or selected_identity_debug.get('product_code') or selected_identity_debug.get('exact_part')) or '-'} "
                        f"source={_candidate_source_kind(selected_requirement_candidate)} "
                        f"candidates={len(selection_pool)}",
                        flush=True,
                    )

                    proof_before_evidence = _mapping(selected_requirement_candidate.get("implementation_proof")) or build_implementation_proof(selected_requirement_candidate)
                    # A scheduled SELECT_EXACT_PRODUCT action is one DAG node only.
                    # Do not immediately fall through into VERIFY_MANUFACTURER /
                    # FIND / FETCH / BIND / EXTRACT work inside the same outer
                    # realization action.  The scheduler checkpoints the concrete
                    # identity first, then derives the next proof task from the
                    # durable candidate facts on the following turn.  This keeps
                    # product selection bounded and prevents a slow manufacturer
                    # evidence provider from turning SELECT_EXACT_PRODUCT into a
                    # non-cooperative 40s+ worker.
                    selection_only_action = scheduled_proof_task == SELECT_EXACT_PRODUCT
                    if selection_only_action:
                        selected_requirement_candidate["implementation_proof"] = proof_before_evidence
                        selected_requirement_candidate["proof_work_queue"] = build_proof_work_queue(
                            component, selected_requirement_candidate, include_downstream=True
                        )
                        accepted = [selected_requirement_candidate]
                    elif proof_before_evidence.get("complete") is not True or force:
                        evidence_strategy = (
                            "official_documentation_retrieval"
                            if force and proof_before_evidence.get("complete") is True
                            else _next_proof_strategy(selected_requirement_candidate, constraints)
                        )
                        count_stage_attempt(evidence_strategy)
                        selected_requirement_candidate = advance_candidate_proofs(selected_requirement_candidate)
                        selected_requirement_candidate["component_id"] = component_id
                        selected_requirement_candidate["implementation_level"] = _infer_implementation_level(
                            selected_requirement_candidate, implementation_level, component=component
                        )
                        selected_requirement_candidate["candidate_identity"] = candidate_identity_record(selected_requirement_candidate)
                        selected_requirement_candidate["selected_exact_identity"] = exact_identity_record(selected_requirement_candidate)
                        selected_requirement_candidate["maverick_replaceable_identity"] = True
                        post_selection_evaluation = evaluate_hard_constraints(selected_requirement_candidate, constraints)
                        selected_requirement_candidate.update(post_selection_evaluation)
                        selected_requirement_candidate["implementation_proof"] = build_implementation_proof(selected_requirement_candidate)
                        if post_selection_evaluation["rejection_reasons"]:
                            rejected.append(selected_requirement_candidate)
                            accepted = []
                        else:
                            accepted = [selected_requirement_candidate]
                    else:
                        selected_requirement_candidate["implementation_proof"] = proof_before_evidence
                        accepted = [selected_requirement_candidate]
                else:
                    accepted = []

            # 7. Replacement is a guarded state transition, never the generic
            # fallback for a still-incomplete sub-proof. Once manufacturer identity
            # or official documentation is durable, retries stay on that proof stage
            # unless authoritative evidence explicitly invalidates the candidate.
            def matches_proof_identity(item: Mapping[str, Any]) -> bool:
                return (
                    _matches_architecture_identity(item, component)
                    if exact_identity else _matches_selected_identity(item, proof_identity)
                )

            exact_before_replacement = best_exact_progress()
            authoritative_hard_rejected_exact = bool(
                proof_identity and any(
                    matches_proof_identity(item)
                    and item.get("hard_constraint_pass") is False
                    and _candidate_has_authoritative_evidence(item)
                    and _list(item.get("rejection_reasons"))
                    for item in rejected
                )
            )
            replacement_probe = deepcopy(dict(exact_before_replacement or {}))
            replacement_probe["selection_constraints"] = deepcopy(dict(constraints))
            if isinstance(component.get("component_requirement"), Mapping):
                replacement_probe["component_requirement"] = deepcopy(dict(component.get("component_requirement")))
            elif isinstance(component.get("selection_requirement_contract"), Mapping):
                replacement_probe["component_requirement"] = deepcopy(dict(component.get("selection_requirement_contract")))
            replacement_probe["explicit_replacement_requested"] = explicit_replacement_requested
            replacement_probe["availability_required_for_selection"] = _availability_constraint_required(component, constraints)
            role_incompatibility = physical_role_mismatch_reason(component, exact_before_replacement or {}) if exact_before_replacement else ""
            if role_incompatibility:
                replacement_probe["selected_identity_role_invalid"] = True
                replacement_probe["selected_identity_role_incompatibility"] = role_incompatibility
            if authoritative_hard_rejected_exact:
                invalidations = [
                    deepcopy(dict(item)) for item in _list(replacement_probe.get("resolution_invalidations"))
                    if isinstance(item, Mapping)
                ]
                if not any(_token(item.get("kind")) == "authoritative_hard_constraint_invalidation" for item in invalidations):
                    invalidations.append({
                        "kind": "authoritative_hard_constraint_invalidation",
                        "reason": "; ".join(_unique(
                            reason for item in rejected if matches_proof_identity(item)
                            for reason in _list(item.get("rejection_reasons"))
                        )),
                    })
                replacement_probe["resolution_invalidations"] = invalidations
            replacement_reason = replacement_authorization_reason(replacement_probe)
            replacement_transition_allowed = bool(replacement_reason)
            if (
                proof_identity and replacement_allowed and allow_provider_search
                and (not scheduled_proof_task or scheduled_replacement_requested)
                and replacement_query and replacement_transition_allowed
            ):
                strategies_attempted.append("compatible_replacement")
                count_stage_attempt("compatible_replacement")
                compatible_method = "search_compatible_candidates" if callable(getattr(self.provider, "search_compatible_candidates", None)) else "search_candidates"
                replacement_component_context = deepcopy(dict(component))
                replacement_component_context["implementation_level"] = implementation_level
                replacement_component_context["implementation_class"] = implementation_level
                stages["replacement"].extend(self._provider_values(
                    compatible_method,
                    component=replacement_component_context,
                    constraints=constraints,
                    query=replacement_query,
                    operation="search_compatible_candidates",
                    source=source,
                ))
                evaluate_stage(
                    "replacement",
                    stages["replacement"][:candidate_proof_limit],
                    lock_identity=False,
                    # SELECT_COMPATIBLE_REPLACEMENT is also a single DAG node.
                    # Pick/checkpoint the replacement identity here; authoritative
                    # manufacturer/document proof belongs to the next scheduler
                    # action and must not be hidden inside replacement selection.
                    verify_evidence=scheduled_proof_task != SELECT_COMPATIBLE_REPLACEMENT,
                )

            accepted = _merge_compatible_candidate_evidence(accepted)
            accepted.sort(key=_candidate_sort_key)
            # A scheduled replacement is a product-selection transition, not an
            # evidence ranking contest against the old identity.  The previous
            # exact part often has a stronger (but incomplete) EvidenceRecord, so
            # generic proof sorting would keep selecting it and repeatedly spend
            # SELECT_COMPATIBLE_REPLACEMENT without ever checkpointing the newly
            # discovered replacement.  Prefer a concrete compatible candidate that
            # differs from the proof identity; its manufacturer/document proof is
            # intentionally scheduled as the next DAG node.
            replacement_selection_pool: list[dict[str, Any]] = []
            if scheduled_replacement_requested and proof_identity:
                replacement_selection_pool = [
                    item for item in accepted
                    if not matches_proof_identity(item)
                    and item.get("hard_constraint_pass") is not False
                    and exact_identity_record(item)
                ]
                replacement_selection_pool.sort(key=_product_selection_sort_key)
            complete_candidates = [
                item for item in accepted
                if _candidate_resolution_complete(item)
                and not (
                    _authoritative_unavailability(item)
                    and _availability_constraint_required(component, constraints)
                )
            ]
            rejected_exact_authoritative = [
                item for item in rejected
                if proof_identity and matches_proof_identity(item) and _candidate_has_authoritative_evidence(item)
            ]
            rejected_exact_authoritative.sort(key=_candidate_sort_key)
            selected = (
                replacement_selection_pool[0]
                if replacement_selection_pool
                else complete_candidates[0]
                if complete_candidates
                else (accepted[0] if accepted else (rejected_exact_authoritative[0] if rejected_exact_authoritative else None))
            )
            component_provider_errors = [
                dict(item) for item in self.provider_failures[provider_failure_start:]
                if _text(item.get("component_id")) in {"", component_id}
            ]
            exhausted_provider_errors = [item for item in component_provider_errors if item.get("retry_exhausted") is True]
            rejection_reasons = _unique(reason for item in rejected for reason in _list(item.get("rejection_reasons")))
            final_reason = "" if complete_candidates else _final_unresolved_reason(
                exact_identity=exact_identity,
                rejected=rejected,
                provider_errors=exhausted_provider_errors,
                accepted=accepted,
            )
            diagnostic_candidate = selected or (accepted[0] if accepted else {})
            raw_evidence_attempt_diagnostics = [
                new_evidence_attempt_diagnostic(**dict(item))
                for item in _list(diagnostic_candidate.get("evidence_attempt_diagnostics"))
                if isinstance(item, Mapping)
            ]
            evidence_failure_diagnostics = proof_failure_diagnostics(
                diagnostic_candidate,
                component_id=component_id,
                provider_errors=component_provider_errors,
            )
            if not evidence_failure_diagnostics and not complete_candidates:
                fallback_category = (
                    "PRODUCT_SELECTION_REQUIRED" if not implementation_identity(diagnostic_candidate)
                    else "SEARCH_NO_RESULTS" if not any(stages[key] for key in ("manufacturer", "candidate_discovery", "distributor", "replacement"))
                    else "OFFICIAL_SOURCE_NOT_FOUND"
                )
                evidence_failure_diagnostics = [new_evidence_attempt_diagnostic(
                    component_id=component_id,
                    selected_identity=implementation_identity(diagnostic_candidate) or proof_identity,
                    manufacturer=_text(diagnostic_candidate.get("manufacturer")),
                    required_proof_field="exact_product_identity" if not implementation_identity(diagnostic_candidate) else "authoritative_electrical_source",
                    action_attempted="product_selection" if not implementation_identity(diagnostic_candidate) else "authoritative_source_discovery",
                    provider=type(self.provider).__name__,
                    query=proof_identity or query,
                    terminal_failure_reason=fallback_category,
                )]

            hard_rejected_exact = bool(
                proof_identity and any(
                    matches_proof_identity(item)
                    and item.get("hard_constraint_pass") is False
                    and _candidate_has_authoritative_evidence(item)
                    and _list(item.get("rejection_reasons"))
                    for item in rejected
                )
            )
            selected_is_replacement = bool(
                selected is not None and proof_identity and not matches_proof_identity(selected)
            )
            exact_after = next((item for item in accepted if proof_identity and matches_proof_identity(item)), None)
            strategy_candidate = selected if selected_is_replacement else (exact_after or selected)
            current_strategy = _next_proof_strategy(strategy_candidate, constraints)
            wait_state = _text((strategy_candidate or {}).get("resolution_wait_state"))
            if selected_is_replacement:
                # Waiting/exhaustion state belongs to the abandoned identity and
                # must not poison the freshly selected replacement.
                wait_state = ""
            elif wait_state == "waiting_for_external_evidence" and strategy_candidate and not external_evidence_wait_eligible(strategy_candidate, exhausted=True):
                # A stale wait cannot hide a newly discovered authoritative source.
                wait_state = ""
            if wait_state == "waiting_for_external_evidence":
                current_strategy = "external_evidence_or_user_supplied_contract"
            replacement_required = False

            selected_unavailable = bool(
                selected is not None
                and proof_identity
                and matches_proof_identity(selected)
                and _authoritative_unavailability(selected)
                and _availability_constraint_required(component, constraints)
            )
            if complete_candidates:
                wait_state = ""
                current_strategy = "terminal_evidence_retrieval"
            elif wait_state == "waiting_for_external_evidence":
                current_strategy = "external_evidence_or_user_supplied_contract"
            elif (
                _text((strategy_candidate or {}).get("proof_terminal_escalation")) == "replacement_required"
                and replacement_allowed
                and replacement_transition_allowed
            ):
                # Legacy providers may still emit ``replacement_required`` when
                # their bounded source lanes exhaust. Treat that flag only as a
                # hint: product replacement still requires an independent causal
                # authorization such as authoritative incompatibility.
                replacement_required = True
                wait_state = ""
                current_strategy = "compatible_replacement"
            elif selected_unavailable:
                if replacement_allowed:
                    replacement_required = True
                    current_strategy = "compatible_replacement"
                else:
                    wait_state = "waiting_for_user_decision"
                    current_strategy = "localized_architecture_decision"
            elif selected_is_replacement:
                current_strategy = _next_proof_strategy(selected, constraints)
            elif "compatible_replacement" in strategies_attempted and replacement_allowed:
                # A replacement search that found nothing cannot itself justify
                # another identity change. Preserve the original authorized cause
                # and bound the lane; never loop back into generic replacement.
                if replacement_transition_allowed and attempts.get("replacement_attempts", 0) < _resolution_attempt_limit():
                    replacement_required = True
                    current_strategy = "compatible_replacement"
                elif replacement_transition_allowed:
                    wait_state = "waiting_for_user_decision"
                    current_strategy = "localized_architecture_decision"
            elif hard_rejected_exact:
                if replacement_allowed:
                    replacement_required = True
                    current_strategy = "compatible_replacement"
                    if attempts.get("replacement_attempts", 0) >= _resolution_attempt_limit():
                        wait_state = "waiting_for_user_decision"
                        current_strategy = "localized_architecture_decision"
                else:
                    wait_state = "waiting_for_user_decision"
                    current_strategy = "localized_architecture_decision"
            else:
                strategy_attempt_key = _attempt_key_for_strategy(current_strategy)
                stage_attempts = int(attempts.get(strategy_attempt_key) or 0) if strategy_attempt_key else 0
                stage_exhausted = bool(strategy_attempt_key and stage_attempts >= _resolution_attempt_limit())
                if stage_exhausted:
                    if replacement_allowed and replacement_transition_allowed:
                        replacement_required = True
                        current_strategy = "compatible_replacement"
                    elif strategy_candidate and external_evidence_wait_eligible(strategy_candidate, exhausted=True):
                        wait_state = "waiting_for_external_evidence"
                        current_strategy = "external_evidence_or_user_supplied_contract"

            next_strategy = current_strategy

            diagnostics = {
                "part_id": _stable_part_id(component_id),
                "architecture_identity": exact_identity,
                "implementation_level": implementation_level,
                "attempt_number": attempt_number,
                "strategies_attempted": list(dict.fromkeys(strategies_attempted)),
                "reference_candidates": [_candidate_diagnostic(item) for item in stages["reference_design"][:12]],
                "manufacturer_candidates": [_candidate_diagnostic(item) for item in stages["manufacturer"][:12]],
                "candidate_discovery_candidates": [_candidate_diagnostic(item) for item in stages["candidate_discovery"][:12]],
                "distributor_candidates": [_candidate_diagnostic(item) for item in stages["distributor"][:12]],
                "replacement_candidates": [_candidate_diagnostic(item) for item in stages["replacement"][:12]],
                "rejected_candidates": [_candidate_diagnostic(item) for item in rejected[:20]],
                "rejection_reasons": rejection_reasons,
                "provider_errors": component_provider_errors[-12:],
                "evidence_attempt_diagnostics": deepcopy(
                    (raw_evidence_attempt_diagnostics if complete_candidates else evidence_failure_diagnostics)[-24:]
                ),
                "failure_categories": _unique(item.get("terminal_failure_reason") for item in evidence_failure_diagnostics),
                "next_strategy": next_strategy,
                "final_unresolved_reason": final_reason,
                "replacement_allowed": replacement_allowed,
            }

            if selected is not None:
                selected = deepcopy(selected)
                selected["implementation_level"] = _infer_implementation_level(selected, implementation_level, component=component)
                if isinstance(component.get("component_requirement"), Mapping):
                    selected["component_requirement"] = deepcopy(dict(component.get("component_requirement")))
                elif isinstance(component.get("selection_requirement_contract"), Mapping):
                    selected["component_requirement"] = deepcopy(dict(component.get("selection_requirement_contract")))
                selected.setdefault("taxonomy", _text(component.get("taxonomy") or component.get("component_class")))
                selected.setdefault("role", _text(component.get("role")))
                selected["implementation_proof"] = build_implementation_proof(selected)
                selected = _selection_record(
                    selected,
                    component_id,
                    "Best deterministic candidate after ordered identity/evidence resolution and hard-constraint filtering.",
                )
                if exact_identity and replacement_allowed and not _matches_architecture_identity(selected, component):
                    selected["replacement_of_identity"] = exact_identity
                    selected["selection_reason"] = f"Compatible replacement for unverified architecture-selected implementation {exact_identity}."
            else:
                selected = _normalize_candidate(existing, fallback_level=implementation_level, default_source="architecture") if existing else {}
                selected.update({
                    "component_id": component_id,
                    "manufacturer": _text(selected.get("manufacturer")),
                    "mpn": _text(selected.get("mpn")),
                    "product_code": _text(selected.get("product_code")),
                    "exact_part": _text(selected.get("exact_part") or exact_identity),
                    "part_type": _text(selected.get("part_type") or component.get("type") or component.get("kind")),
                    "implementation_level": implementation_level,
                    "selection_status": PhysicalTerminalStatus.PROPOSED.value if exact_identity else PhysicalTerminalStatus.UNRESOLVED.value,
                    "source_kind": _candidate_source_kind(selected, "architecture" if exact_identity else "unknown"),
                    "source_provider": _text(selected.get("source_provider")),
                    "source_confidence": float(selected.get("source_confidence") or (0.9 if exact_identity else 0.0)),
                    "selection_reason": final_reason,
                    "hard_constraint_pass": False if rejection_reasons else None,
                    "hard_constraint_count": len(constraints),
                    "unverified_constraints": list(constraints) if constraints and not rejection_reasons else [],
                    "rejection_reasons": rejection_reasons,
                    "evidence_ids": _unique(_list(selected.get("evidence_ids"))),
                })
                if isinstance(component.get("component_requirement"), Mapping):
                    selected["component_requirement"] = deepcopy(dict(component.get("component_requirement")))
                elif isinstance(component.get("selection_requirement_contract"), Mapping):
                    selected["component_requirement"] = deepcopy(dict(component.get("selection_requirement_contract")))
                selected.setdefault("taxonomy", _text(component.get("taxonomy") or component.get("component_class")))
                selected.setdefault("role", _text(component.get("role")))
                selected["implementation_proof"] = build_implementation_proof(selected)

            selected_identity_record = exact_identity_record(selected)
            user_locked_identity = bool(exact_identity and _identity_is_user_locked(component))
            selected["implementation_requirement"] = implementation_requirement_record(
                component,
                implementation_level=implementation_level,
                constraints=constraints,
                # Preserve whether the architecture supplied a concrete product.
                # A successful Maverick selection satisfies the requirement, but
                # does not rewrite the original requirement into an exact-part
                # declaration.
                exact_identity=exact_identity,
            )
            selected["selection_constraints"] = deepcopy(dict(constraints))
            selected["candidate_identity"] = deepcopy(_mapping(selected.get("candidate_identity"))) or candidate_identity_record(selected)
            selected["selected_exact_identity"] = selected_identity_record
            selected["user_locked_identity"] = user_locked_identity
            selected["explicit_replacement_requested"] = explicit_replacement_requested
            if selected_is_replacement:
                selected["replacement_of_reason"] = replacement_reason
                selected.pop("replacement_authorized_reason", None)
                selected.pop("selected_identity_role_invalid", None)
                selected.pop("selected_identity_role_incompatibility", None)
            else:
                if role_incompatibility:
                    selected["selected_identity_role_invalid"] = True
                    selected["selected_identity_role_incompatibility"] = role_incompatibility
                if replacement_reason:
                    selected["replacement_authorized_reason"] = replacement_reason
                else:
                    selected.pop("replacement_authorized_reason", None)
            selected["maverick_replaceable_identity"] = bool(
                selected_identity_record
                and not user_locked_identity
                and (not exact_identity or replacement_allowed or _candidate_source_kind(selected) in {"model", "architecture"})
            )
            selected["implementation_proof"] = build_implementation_proof(selected)
            if not selected_identity_record:
                # Hard invariant: requirement prose and composite descriptions may
                # never leak into exact physical identity compatibility fields.
                selected["mpn"] = ""
                selected["product_code"] = ""
                selected["exact_part"] = ""
                selected["orderable_variant"] = ""
                selected["selection_status"] = PhysicalTerminalStatus.UNRESOLVED.value
                selected["implementation_proof"] = build_implementation_proof(selected)

            combined_evidence_diagnostics: list[dict[str, Any]] = []
            for item in [*raw_evidence_attempt_diagnostics, *([] if complete_candidates else evidence_failure_diagnostics)]:
                normalized_item = new_evidence_attempt_diagnostic(**dict(item))
                if normalized_item not in combined_evidence_diagnostics:
                    combined_evidence_diagnostics.append(normalized_item)
            selected["evidence_attempt_diagnostics"] = deepcopy(combined_evidence_diagnostics[-64:])
            selected["proof_action_history"] = deepcopy(proof_action_history[-96:])
            selected["proof_checkpoint_history"] = deepcopy(proof_checkpoint_history[-64:])
            selected["proof_work_queue"] = build_proof_work_queue(component, selected, include_downstream=True)
            selected["resolution_wait_state"] = wait_state
            selected = reconcile_part_resolution_state(
                selected,
                # Invalid legacy pseudo-identities must not pin the monotonic state
                # at IDENTITY_SELECTED/REPLACEMENT_REQUIRED after the exact-product
                # contract now correctly classifies them as unresolved roles.
                # Preserve the prior record across revision churn so reconciliation
                # can compare durable proof dependencies. A revision id alone is not
                # an invalidation; only changed requirement/identity/evidence/facts/
                # proof-contract inputs may authorize regression.
                prior_record=(
                    prior_selected
                    if (not prior_selected or prior_concrete_identity or not prior_same_revision)
                    else {}
                ),
                architecture_revision_id=architecture_revision_id,
                wait_state=wait_state,
                current_strategy=current_strategy,
                attempts=attempts,
                invalidations=invalidations,
                replacement_required=replacement_required and not selected_is_replacement,
            )
            diagnostics["family_key"] = family_key
            diagnostics["retry_priority"] = deepcopy(retry_priority_by_component.get(component_id) or {})
            diagnostics["part_resolution_state"] = _text(selected.get("part_resolution_state"))
            diagnostics["proof_state"] = _text(selected.get("proof_state"))
            diagnostics["verification_state"] = _text(selected.get("verification_state"))
            diagnostics["current_strategy"] = _text(selected.get("current_strategy") or current_strategy)
            diagnostics["resolution_attempts"] = deepcopy(selected.get("resolution_attempts") or attempts)
            diagnostics["invalidations"] = deepcopy(selected.get("resolution_invalidations") or [])[-20:]
            diagnostics["next_strategy"] = diagnostics["current_strategy"]
            diagnostics["evidence_attempt_diagnostics"] = deepcopy(selected.get("evidence_attempt_diagnostics") or diagnostics.get("evidence_attempt_diagnostics") or [])[-64:]
            diagnostics["failure_categories"] = _unique(item.get("terminal_failure_reason") for item in evidence_failure_diagnostics)
            diagnostics["implementation_requirement"] = deepcopy(_mapping(selected.get("implementation_requirement")))
            diagnostics["selection_constraints"] = deepcopy(_mapping(selected.get("selection_constraints")))
            diagnostics["candidate_identity"] = deepcopy(_mapping(selected.get("candidate_identity")))
            diagnostics["selected_exact_identity"] = deepcopy(_mapping(selected.get("selected_exact_identity")))
            diagnostics["user_locked_identity"] = selected.get("user_locked_identity") is True
            diagnostics["maverick_replaceable_identity"] = selected.get("maverick_replaceable_identity") is True
            diagnostics["scheduled_proof_task"] = scheduled_proof_task
            diagnostics["proof_work_queue"] = deepcopy(selected.get("proof_work_queue") or [])
            diagnostics["proof_action_history"] = deepcopy(selected.get("proof_action_history") or [])[-32:]
            diagnostics["proof_checkpoint_history"] = deepcopy(selected.get("proof_checkpoint_history") or [])[-24:]
            selected["resolution_diagnostics"] = diagnostics
            overrides[component_id] = selected
            family_results[family_key] = {"component_id": component_id, "selected": deepcopy(selected)}
            selected_proof = _mapping(selected.get("implementation_proof")) or build_implementation_proof(selected)
            if _candidate_resolution_complete(selected):
                live_verified_ids.add(component_id)
                self._emit_progress(
                    "part_resolution_component",
                    f"Primary part verified — {component_label}",
                    component_id=component_id,
                    component_index=processed_components,
                    component_total=max(1, total_components),
                    status="done",
                    **live_progress_metadata(),
                )
            else:
                self._emit_progress(
                    "part_resolution_component",
                    f"Primary part still unresolved — {component_label}: {final_reason[:180]}",
                    component_id=component_id,
                    component_index=processed_components,
                    component_total=max(1, total_components),
                    status="done",
                    **live_progress_metadata(),
                )

            candidate_audit.append({
                "component_id": component_id,
                "component_label": component_label,
                "part_id": diagnostics["part_id"],
                "architecture_identity": exact_identity,
                "implementation_level": implementation_level,
                "attempt_number": attempt_number,
                "identity_locked": bool(exact_identity and _identity_is_user_locked(component)),
                "replacement_allowed": replacement_allowed,
                "strategies_attempted": diagnostics["strategies_attempted"],
                "stage_candidate_counts": {key: len(value) for key, value in stages.items()},
                "candidate_count": len(accepted) + len(rejected),
                "accepted_candidate_count": len(accepted),
                "complete_candidate_count": len(complete_candidates),
                "rejected_candidate_count": len(rejected),
                "rejection_reasons": rejection_reasons,
                "provider_errors": component_provider_errors[-12:],
                "evidence_attempt_diagnostics": deepcopy(
                    (raw_evidence_attempt_diagnostics if complete_candidates else evidence_failure_diagnostics)[-24:]
                ),
                "failure_categories": _unique(item.get("terminal_failure_reason") for item in evidence_failure_diagnostics),
                "next_strategy": _text(selected.get("current_strategy") or next_strategy),
                "current_strategy": _text(selected.get("current_strategy") or next_strategy),
                "part_resolution_state": _text(selected.get("part_resolution_state")),
                "proof_state": _text(selected.get("proof_state")),
                "resolution_attempts": deepcopy(selected.get("resolution_attempts") or attempts),
                "invalidations": deepcopy(selected.get("resolution_invalidations") or [])[-20:],
                "final_unresolved_reason": final_reason,
                "resolution_wait_state": wait_state,
                "proof_work_queue": deepcopy(selected.get("proof_work_queue") or []),
                "next_proof_task": _text((_list(selected.get("proof_work_queue")) or [{}])[0].get("task_type")) if _list(selected.get("proof_work_queue")) else "",
                "proof_action_history": deepcopy(selected.get("proof_action_history") or [])[-48:],
                "proof_checkpoint_history": deepcopy(selected.get("proof_checkpoint_history") or [])[-32:],
                "retry_priority": deepcopy(retry_priority_by_component.get(component_id) or {}),
            })
            component_wall_time_ms[component_id] = max(0, int((time.monotonic() - component_started_at) * 1000))

        # Restore the active action deadline after per-component fair sharing.
        # The provider adapter keeps the request-global deadline separately.
        provider_action_deadline = getattr(self.provider, "_maverick_action_deadline", None)
        if provider_action_deadline is not None and hasattr(self.provider, "deadline_monotonic"):
            try:
                setattr(self.provider, "deadline_monotonic", float(provider_action_deadline))
            except (TypeError, ValueError):
                pass

        final_cancel_check = getattr(self.provider, "cancellation_check", None)
        final_provider_deadline = getattr(self.provider, "deadline_monotonic", None)
        if callable(final_cancel_check) and final_cancel_check():
            raise TimeoutError("Electrical evidence deadline reached before part-resolution checkpoint.")
        if (
            final_provider_deadline is not None
            and time.monotonic() >= float(final_provider_deadline)
        ):
            raise TimeoutError("Electrical evidence deadline reached before part-resolution checkpoint.")

        if any(_text(task) in {SELECT_EXACT_PRODUCT, SELECT_COMPATIBLE_REPLACEMENT} for task in scheduled_proof_tasks.values()):
            print(
                "ELECTRICAL PART SELECTION STAGE stage=checkpoint_build_start "
                f"components={','.join(sorted(k for k, v in scheduled_proof_tasks.items() if _text(v) in {SELECT_EXACT_PRODUCT, SELECT_COMPATIBLE_REPLACEMENT})) or '-'}",
                flush=True,
            )
        resolved = build_electrical_design_revision(
            source,
            existing_revision=base,
            part_selection_overrides=overrides,
            advance_downstream=False,
        )
        if any(_text(task) in {SELECT_EXACT_PRODUCT, SELECT_COMPATIBLE_REPLACEMENT} for task in scheduled_proof_tasks.values()):
            print("ELECTRICAL PART SELECTION STAGE stage=checkpoint_build_done", flush=True)
        part_summary = _mapping(resolved.get("part_resolution_summary"))
        part_summary["composite_requirement_splits"] = deepcopy(
            _list(source.get("electrical_composite_requirement_splits"))
        )
        compact_lines = [
            "ELECTRICAL PART RESOLUTION",
            (
                f"required={int(part_summary.get('required_component_count') or 0)} "
                f"resolved={int(part_summary.get('resolved_component_count') or 0)} "
                f"unresolved={max(0, int(part_summary.get('required_component_count') or 0) - int(part_summary.get('resolved_component_count') or 0))}"
            ),
        ]
        for item in candidate_audit:
            accepted_count = int(item.get("accepted_candidate_count") or 0)
            complete_count = int(item.get("complete_candidate_count") or 0)
            reason = _text(item.get("final_unresolved_reason"))
            strategy = _text(item.get("current_strategy") or item.get("next_strategy") or (item.get("strategies_attempted") or [""])[-1])
            state = _text(item.get("part_resolution_state") or item.get("proof_state"))
            counts = _mapping(item.get("stage_candidate_counts"))
            line = (
                f"[{_text(item.get('component_id'))}] state={state or 'UNRESOLVED_ROLE'} strategy={strategy or 'none'} "
                f"reference_candidates={int(counts.get('reference_design') or 0)} "
                f"manufacturer_candidates={int(counts.get('manufacturer') or 0)} "
                f"discovery_candidates={int(counts.get('candidate_discovery') or 0)} "
                f"distributor_candidates={int(counts.get('distributor') or 0)} "
                f"accepted={accepted_count} complete={complete_count}"
            )
            if reason and not complete_count:
                line += f" reason={reason[:220]}"
            concise = concise_evidence_diagnostic(
                _text(item.get("component_label") or item.get("architecture_identity") or item.get("component_id")),
                _list(item.get("evidence_attempt_diagnostics")),
            )
            if concise and not complete_count:
                line += f" diagnostic={concise[:260]}"
            compact_lines.append(line)
        proof_actions_this_attempt = []
        proof_checkpoints_this_attempt = []
        pending_proof_work = []
        for item in candidate_audit:
            attempt = int(item.get("attempt_number") or 0)
            proof_actions_this_attempt.extend(
                deepcopy(action) for action in _list(item.get("proof_action_history"))
                if isinstance(action, Mapping) and int(action.get("resolution_attempt") or 0) == attempt
            )
            proof_checkpoints_this_attempt.extend(
                deepcopy(checkpoint) for checkpoint in _list(item.get("proof_checkpoint_history"))
                if isinstance(checkpoint, Mapping) and int(checkpoint.get("resolution_attempt") or 0) == attempt
            )
            pending_proof_work.extend(deepcopy(task) for task in _list(item.get("proof_work_queue")) if isinstance(task, Mapping))
        part_summary["proof_work_queue"] = pending_proof_work
        part_summary["proof_action_history_this_attempt"] = proof_actions_this_attempt
        part_summary["proof_checkpoint_history_this_attempt"] = proof_checkpoints_this_attempt
        part_summary["proof_task_counts"] = {
            task_type: sum(1 for task in pending_proof_work if _text(task.get("task_type")) == task_type)
            for task_type in (
                SELECT_EXACT_PRODUCT, VERIFY_MANUFACTURER, FIND_OFFICIAL_DOCUMENT, FETCH_DOCUMENT,
                BIND_DOCUMENT_IDENTITY, VERIFY_PACKAGE, EXTRACT_RATINGS, EXTRACT_INTERFACE,
                EXTRACT_TERMINALS, VERIFY_SUPPORT_REQUIREMENTS,
            )
        }
        timing_by_component: dict[str, dict[str, int]] = {}

        def component_timing(component_id: str) -> dict[str, int]:
            key = _text(component_id)
            if key not in timing_by_component:
                timing_by_component[key] = {
                    "total_component_research_time_ms": max(0, int(component_wall_time_ms.get(key) or 0)),
                    "provider_time_ms": 0,
                    "fetch_time_ms": 0,
                    "browser_time_ms": 0,
                    "parsing_time_ms": 0,
                    "llm_time_ms": 0,
                }
            return timing_by_component[key]

        for call in self.provider_calls:
            if not isinstance(call, Mapping):
                continue
            timing = component_timing(_text(call.get("component_id")))
            elapsed_ms = max(0, int(call.get("elapsed_ms") or 0))
            timing["provider_time_ms"] += elapsed_ms
            token = f"{_text(call.get('operation'))} {_text(call.get('provider_method'))}".casefold()
            if "llm" in token or "model" in token:
                timing["llm_time_ms"] += elapsed_ms

        for selected_part in _list(resolved.get("selected_parts")):
            if not isinstance(selected_part, Mapping):
                continue
            timing = component_timing(_text(selected_part.get("component_id")))
            research = _mapping(selected_part.get("hardware_evidence_research"))
            research_timings = _mapping(research.get("timings_ms"))
            for key in ("fetch_time_ms", "browser_time_ms", "parsing_time_ms", "llm_time_ms"):
                timing[key] = max(timing[key], max(0, int(research_timings.get(key) or 0)))
            provider_ms = max(0, int(research_timings.get("provider_time_ms") or 0))
            timing["provider_time_ms"] = max(timing["provider_time_ms"], provider_ms)
            timing["total_component_research_time_ms"] = max(
                timing["total_component_research_time_ms"],
                timing["provider_time_ms"],
                timing["fetch_time_ms"] + timing["browser_time_ms"] + timing["parsing_time_ms"] + timing["llm_time_ms"],
            )

        for audit in candidate_audit:
            if not isinstance(audit, Mapping):
                continue
            component_id = _text(audit.get("component_id"))
            timing = component_timing(component_id)
            for diagnostic in _list(audit.get("evidence_attempt_diagnostics")):
                if not isinstance(diagnostic, Mapping):
                    continue
                elapsed_ms = max(0, int(diagnostic.get("elapsed_ms") or 0))
                token = " ".join(_text(diagnostic.get(key)) for key in (
                    "action_attempted", "provider", "terminal_failure_reason", "document_type"
                )).casefold()
                if diagnostic.get("fetch_success") is not None or "fetch" in token or "download" in token:
                    timing["fetch_time_ms"] += elapsed_ms
                if "browser" in token or "dynamic_page" in token or "render" in token:
                    timing["browser_time_ms"] += elapsed_ms
                if diagnostic.get("parse_success") is not None or "parse" in token or "extract" in token:
                    timing["parsing_time_ms"] += elapsed_ms
                if "llm" in token or "model" in token:
                    timing["llm_time_ms"] += elapsed_ms

        for timing in timing_by_component.values():
            timing["total_component_research_time_ms"] = max(
                int(timing.get("total_component_research_time_ms") or 0),
                int(timing.get("provider_time_ms") or 0),
                int(timing.get("fetch_time_ms") or 0)
                + int(timing.get("browser_time_ms") or 0)
                + int(timing.get("parsing_time_ms") or 0)
                + int(timing.get("llm_time_ms") or 0),
            )

        for audit in candidate_audit:
            if isinstance(audit, dict):
                audit["research_timing"] = deepcopy(component_timing(_text(audit.get("component_id"))))
        part_summary["component_research_timings"] = deepcopy(timing_by_component)
        part_summary["retry_pass"] = retry_pass
        part_summary["retry_component_order"] = [_text(item.get("component_id")) for item in candidate_audit if not item.get("retained_resolved")]
        part_summary["budget_deferred_component_ids"] = deepcopy(budget_deferred_component_ids)
        part_summary["evidence_diagnostics"] = [
            {
                "component_id": _text(item.get("component_id")),
                "missing_proofs": deepcopy(_list(item.get("evidence_attempt_diagnostics"))),
                "failure_categories": deepcopy(_list(item.get("failure_categories"))),
                "final_unresolved_reason": _text(item.get("final_unresolved_reason")),
            }
            for item in candidate_audit
            if int(item.get("complete_candidate_count") or 0) == 0
        ]
        resolved["part_resolution_summary"] = part_summary
        resolved["part_resolution_attempt"] = {
            "started_status": PartResolutionStatus.PARTS_RESOLVING.value,
            "status": resolved.get("part_resolution_status", PartResolutionStatus.PARTS_UNRESOLVED.value),
            "candidate_audit": candidate_audit,
            "provider": type(self.provider).__name__,
            "force": bool(force),
            # Recovery budgets should only count provider failures that exhausted their
            # bounded retry lane. Recovered transient errors remain available in the
            # per-part diagnostics without masquerading as a failed recovery attempt.
            "provider_failures": [
                deepcopy(item) for item in self.provider_failures
                if item.get("retry_exhausted") is not False
            ],
            "provider_attempt_errors": deepcopy(self.provider_failures),
            "provider_calls": deepcopy(self.provider_calls),
            "component_research_timings": deepcopy(timing_by_component),
            "budget_deferred_component_ids": deepcopy(budget_deferred_component_ids),
            "budget_usage": {
                "part_discovery_attempts": sum(
                    1 for item in self.provider_calls
                    if _text(item.get("operation")) in {
                        "normalize_identity", "search_manufacturer_candidates", "propose_product_candidates", "search_candidates"
                    }
                ),
                "evidence_retrieval_attempts": sum(
                    1 for item in self.provider_calls
                    if _text(item.get("operation")) in {
                        "resolve_evidence", VERIFY_MANUFACTURER, FIND_OFFICIAL_DOCUMENT, FETCH_DOCUMENT,
                        BIND_DOCUMENT_IDENTITY, VERIFY_PACKAGE, EXTRACT_RATINGS, EXTRACT_INTERFACE,
                    }
                ),
                "proof_work_attempts": len(proof_actions_this_attempt),
                "part_replacement_attempts": sum(
                    1 for item in self.provider_calls
                    if _text(item.get("operation")) == "search_compatible_candidates"
                ),
            },
            "compact_diagnostics": compact_lines,
            "unresolved_parts": [
                deepcopy(item) for item in candidate_audit
                if int(item.get("complete_candidate_count") or 0) == 0
            ],
            "evidence_hierarchy": [
                "canonical_architecture_or_bom_identity",
                "approved_reference_architecture",
                "official_manufacturer_product_documentation",
                "official_manufacturer_datasheet_or_manual",
                "authorized_distributor",
                "approved_open_hardware",
            ],
            "resolution_path": [
                "architecture_exact_identity",
                "approved_reference_evidence",
                "manufacturer_exact_product",
                "official_documentation",
                "candidate_discovery",
                "distributor_search",
                "compatible_replacement",
            ],
        }
        resolved["realization_resume_checkpoint"] = {
            "revision_id": _text(resolved.get("electrical_design_revision_id")),
            "revision_hash": _text(resolved.get("content_hash")),
            "completed_action": "resolve_evidence" if force else "resolve_primary_parts",
            "proof_checkpoints": deepcopy(proof_checkpoints_this_attempt[-64:]),
            "pending_proof_work": deepcopy(pending_proof_work[:128]),
            "component_research_timings": deepcopy(timing_by_component),
            "resumable": True,
            "resume_from_existing_revision": True,
        }
        return resolved


def resolve_electrical_parts(
    source: Mapping[str, Any],
    *,
    existing_revision: Mapping[str, Any] | None = None,
    provider: Any | None = None,
    cache: NormalizedPartEvidenceCache | None = None,
    force: bool = False,
    allow_provider_search: bool = True,
    eligible_component_ids: Sequence[str] | None = None,
    proof_task_by_component: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    return PartResolutionService(provider=provider, cache=cache).resolve(
        source,
        existing_revision=existing_revision,
        force=force,
        allow_provider_search=allow_provider_search,
        eligible_component_ids=eligible_component_ids,
        proof_task_by_component=proof_task_by_component,
    )


__all__ = [
    "PartResolutionService",
    "evaluate_hard_constraints",
    "extract_hard_constraints",
    "resolve_electrical_parts",
]
