"""Normalize architecture intent into a revisioned electrical-realization model.

This module deliberately does *not* retrieve datasheets, synthesize support
circuits, create an actual netlist, or perform electrical calculations.  It
only establishes stable typed records, traceability, component realization
classification, and deterministic readiness obligations for those later steps.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from typing import Any, Iterable, Mapping, Sequence

from .models import (
    ElectricalFinding,
    ElectricalRequirements,
    ImplementationClass,
    ImplementationRole,
    InterfaceEndpoint,
    InterfaceIntent,
    PhysicalTerminal,
    PhysicalTerminalStatus,
    PartResolutionStatus,
    TerminalResolutionStatus,
    SelectedPart,
    SemanticNet,
    Traceability,
    to_primitive,
)
from .readiness import build_readiness_report, apply_progressive_realization_readiness
from .implementation_proof import build_implementation_proof, build_schematic_readiness_proof
from .part_state import (
    reconcile_part_resolution_state,
    reconcile_revision_part_states,
    replacement_authorization_reason,
)
from .proof_work_queue import external_evidence_wait_eligible
from .selection_contract import (
    candidate_identity_record,
    exact_identity_record,
    concrete_exact_identity_record,
    implementation_requirement_record,
    normalize_selection_constraints,
)
from product_identity import normalize_part_identity


ELECTRICAL_DESIGN_SCHEMA_VERSION = "1.0"

_ROLE_ALIASES = {
    "user_supplied_device": ImplementationClass.USER_SUPPLIED_DEVICE,
    "user_supplied": ImplementationClass.USER_SUPPLIED_DEVICE,
    "custom_device": ImplementationClass.USER_SUPPLIED_DEVICE,
    "external_device": ImplementationClass.EXTERNAL_DEVICE,
    "external": ImplementationClass.EXTERNAL_DEVICE,
    "device": ImplementationClass.EXTERNAL_DEVICE,
    "prebuilt_module": ImplementationClass.PREBUILT_MODULE,
    "module": ImplementationClass.PREBUILT_MODULE,
    "commercial_module": ImplementationClass.PREBUILT_MODULE,
    "board_module": ImplementationClass.BOARD_MODULE,
    "board": ImplementationClass.BOARD_MODULE,
    "development_board": ImplementationClass.BOARD_MODULE,
    "breakout": ImplementationClass.BOARD_MODULE,
    "bare_ic": ImplementationClass.BARE_IC,
    "ic": ImplementationClass.BARE_IC,
    "integrated_circuit": ImplementationClass.BARE_IC,
    "discrete_component": ImplementationClass.DISCRETE_COMPONENT,
    "discrete": ImplementationClass.DISCRETE_COMPONENT,
    "connector": ImplementationClass.CONNECTOR,
    "mechanical_only": ImplementationClass.MECHANICAL_ONLY,
    "mechanical": ImplementationClass.MECHANICAL_ONLY,
}

_MECHANICAL_TERMS = re.compile(r"\b(?:propeller|frame|chassis|bracket|mount|standoff|housing|enclosure|shaft|gear|bearing|mechanical)\b", re.I)
_CONNECTOR_TERMS = re.compile(r"\b(?:connector|receptacle|header|terminal block|socket|plug|jack)\b", re.I)
_MODULE_TERMS = re.compile(
    r"\b(?:breakout|dev(?:elopment)?\s*board|devkit|module|board|carrier|shield|hat|"
    r"flight controller|esc board|electronic speed controller|esc|4\s*[- ]?\s*in\s*[- ]?\s*1)\b",
    re.I,
)
_DISCRETE_TERMS = re.compile(r"\b(?:resistor|capacitor|inductor|diode|led|transistor|mosfet|fuse|thermistor|crystal|oscillator)\b", re.I)
_MOTOR_TERMS = re.compile(r"\b(?:motor|servo|solenoid|actuator|speaker|buzzer|pump|fan)\b", re.I)
_BARE_IC_TERMS = re.compile(r"\b(?:microcontroller|\bmcu\b|processor|integrated circuit|\bic\b|adc|dac|op[- ]?amp|transceiver|regulator)\b", re.I)
_DRIVER_TERMS = re.compile(r"\b(?:motor driver|h[- ]?bridge|gate driver|esc|driver module|driver board)\b", re.I)

# Functional categories that normally describe bare semiconductor devices when
# accompanied by a concrete manufacturer MPN.  Package metadata is desirable
# but must not be required merely to recognize an orderable IC: architecture
# commonly selects the exact MPN before the package/pin evidence pass hydrates
# the rest of the physical implementation.
_SEMICONDUCTOR_FUNCTION_TERMS = re.compile(
    r"\b(?:microcontroller|mcu|processor|controller|regulator|ldo|buck|boost|buck[- ]?boost|"
    r"watchdog|supervisor|reset supervisor|voltage supervisor|adc|dac|op[- ]?amp|"
    r"comparator|transceiver|level shifter|translator|isolator|gate driver|"
    r"load switch|power switch|current sense|current monitor|timer|pll|codec)\b",
    re.I,
)

_VERIFIED_STATES = {
    PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value,
    PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
    PhysicalTerminalStatus.USER_VERIFIED.value,
}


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


def _confidence(value: Any, default: float = 0.0) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return default


def _stable_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _stable_id(prefix: str, *parts: Any) -> str:
    joined = "|".join(_text(part) for part in parts)
    digest = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:12]
    readable = _token(next((part for part in reversed(parts) if _text(part)), "record"))[:52] or "record"
    return f"{prefix}_{readable}_{digest}"


def _mapping(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def _explicit_implementation_class(component: Mapping[str, Any]) -> tuple[ImplementationClass | None, str]:
    candidates = [
        component.get("electrical_implementation_role"),
        component.get("implementation_role"),
        component.get("implementation_class"),
        component.get("realization_role"),
        component.get("component_form"),
        component.get("hardware_form"),
    ]
    metadata = _mapping(component.get("metadata"))
    part_selection = _mapping(component.get("part_selection"))
    candidates = [part_selection.get("implementation_level"), part_selection.get("implementation_class"), *candidates]
    candidates.extend([
        metadata.get("electrical_implementation_role"),
        metadata.get("implementation_class"),
        metadata.get("component_form"),
    ])
    for raw in candidates:
        if isinstance(raw, Mapping):
            raw = raw.get("implementation_class") or raw.get("role") or raw.get("value") or raw.get("kind")
        key = _token(raw)
        if key in _ROLE_ALIASES:
            return _ROLE_ALIASES[key], f"explicit:{key}"
    return None, ""


def _identity_text(component: Mapping[str, Any]) -> str:
    return " ".join(_text(component.get(key)) for key in (
        "id", "label", "name", "kind", "category", "type", "role", "exact_part", "model", "manufacturer", "mpn"
    ))


def _concrete_semiconductor_identity(component: Mapping[str, Any], identity: str) -> bool:
    """Return True for a concrete orderable semiconductor selected as a bare IC.

    This is intentionally narrower than "has an MPN". Finished modules, boards,
    connectors and electromechanical devices also have MPNs, so they must retain
    their external-terminal authority boundary. The heuristic only fills the gap
    where an architecture already names a manufacturer+MPN and the component's
    typed function is semiconductor-like, but package metadata has not yet been
    hydrated from evidence.
    """
    metadata = _mapping(component.get("metadata"))
    manufacturer = _text(component.get("manufacturer") or metadata.get("manufacturer"))
    mpn = _text(component.get("mpn") or component.get("manufacturer_part_number") or metadata.get("mpn"))
    if not manufacturer or not mpn:
        return False
    if component.get("is_module") is True or metadata.get("is_module") is True or _MODULE_TERMS.search(identity):
        return False
    kind_text = " ".join(_text(component.get(key)) for key in ("type", "kind", "category", "role", "label"))
    return bool(_SEMICONDUCTOR_FUNCTION_TERMS.search(kind_text) or _BARE_IC_TERMS.search(identity))


def _preferred_reference_semiconductor_form(component: Mapping[str, Any], identity: str) -> bool:
    """Infer only *physical form* from an unanchored preferred product reference.

    Architecture reference candidates are selection hints, not verified identity.
    They therefore must not populate manufacturer/MPN truth before evidence binds
    them.  Electrical realization still needs to know whether the hinted product
    is an IC (internal support circuitry/pins required) or an external module.

    This helper makes that narrower inference generically: a semiconductor-like
    functional role plus a concrete-looking commercial reference can establish
    BARE_IC form, while explicit module/board wording keeps the external boundary.
    It never extracts, anchors, or persists an MPN.
    """
    metadata = _mapping(component.get("metadata"))
    if component.get("is_module") is True or metadata.get("is_module") is True:
        return False

    requirement = _mapping(component.get("component_requirement") or component.get("selection_requirement_contract"))
    raw_preferred = [*_list(component.get("preferred_candidates")), *_list(requirement.get("preferred_candidates"))]
    references: list[str] = [_text(component.get("exact_part"))]
    for raw in raw_preferred:
        if isinstance(raw, Mapping):
            ident = _mapping(raw.get("identity"))
            references.extend([
                _text(raw.get("label") or raw.get("display_name")),
                _text(ident.get("display_name")),
                _text(ident.get("mpn") or ident.get("manufacturer_product_number") or ident.get("ordering_code")),
            ])
        else:
            references.append(_text(raw))
    reference_text = " ".join(value for value in references if value)
    if not reference_text or _MODULE_TERMS.search(reference_text) or _MODULE_TERMS.search(identity):
        return False

    function_text = " ".join([
        *(_text(component.get(key)) for key in ("type", "kind", "category", "role", "label")),
        *(_text(value) for value in _list(component.get("capabilities"))),
    ])
    if not (_SEMICONDUCTOR_FUNCTION_TERMS.search(function_text) or _BARE_IC_TERMS.search(function_text)):
        return False

    # Require a concrete-looking model token so a generic phrase such as
    # "5 V regulator" does not silently become a bare IC. This is intentionally
    # syntax-only and vendor-independent; it does not claim the token is an MPN.
    for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9._/+\-]{2,63}", reference_text):
        compact = re.sub(r"[^A-Za-z0-9]", "", token)
        if len(compact) >= 4 and re.search(r"[A-Za-z]", compact) and re.search(r"\d", compact):
            return True
    return False


def classify_component(component: Mapping[str, Any], *, architecture_revision_id: str = "") -> dict:
    """Classify physical realization using ordered typed evidence plus identity.

    No single free-form string is authoritative. Explicit typed fields win,
    followed by domain/role metadata, known part/form metadata, and finally a
    conservative multi-field identity fallback.
    """
    component_id = _text(component.get("id"))
    requirement_ids = _unique(_list(component.get("requirement_ids")))
    evidence_ids = _unique(_list(component.get("evidence_ids")))
    trace = Traceability(
        architecture_revision_id=architecture_revision_id,
        architecture_component_ids=[component_id] if component_id else [],
        requirement_ids=requirement_ids,
        evidence_ids=evidence_ids,
    )

    explicit, explicit_basis = _explicit_implementation_class(component)
    domain = _token(component.get("domain") or component.get("discipline"))
    layer = _token(component.get("layer"))
    kind = _token(component.get("kind") or component.get("category") or component.get("type"))
    role = _token(component.get("canonical_role") or component.get("role"))
    capabilities = {_token(value) for value in _list(component.get("capabilities")) if _text(value)}
    identity = _identity_text(component)
    metadata = _mapping(component.get("metadata"))
    package = _text(component.get("package") or component.get("package_name") or metadata.get("package"))
    mpn = _text(component.get("mpn") or component.get("manufacturer_part_number") or metadata.get("mpn"))
    is_module = component.get("is_module") is True or metadata.get("is_module") is True
    is_bare_ic = component.get("is_bare_ic") is True or metadata.get("is_bare_ic") is True
    electrically_relevant = component.get("electrically_relevant") is not False and metadata.get("electrically_relevant") is not False

    basis: list[str] = []
    selected: ImplementationClass
    confidence: float

    if explicit is not None:
        selected = explicit
        confidence = 0.99
        basis.append(explicit_basis)
    elif not electrically_relevant or domain in {"mechanical", "software", "firmware"} or layer in {"mechanical", "physical"} or role == "mechanical_support":
        selected = ImplementationClass.MECHANICAL_ONLY
        confidence = 0.98
        basis.extend([item for item in (f"domain:{domain}" if domain else "", f"layer:{layer}" if layer else "", f"role:{role}" if role else "") if item])
    elif "mechanical_structure" in capabilities and not ({"consumes_power", "provides_power", "protocol_device", "protocol_host"} & capabilities):
        selected = ImplementationClass.MECHANICAL_ONLY
        confidence = 0.96
        basis.append("capability:mechanical_structure")
    elif kind in {"connector", "receptacle", "header"} or role == "external_boundary" or _CONNECTOR_TERMS.search(identity):
        selected = ImplementationClass.CONNECTOR
        confidence = 0.93
        basis.extend([f"kind:{kind}" if kind else "", "identity:connector"])
    elif kind in {"motor", "actuator", "load"} or role in {"motor", "actuator", "load"} or ("actuator" in capabilities and not "driver" in capabilities) or (_MOTOR_TERMS.search(identity) and not _DRIVER_TERMS.search(identity)):
        # A motor is a physical load/external device. Never promote it to an
        # internal driver module just because another field contains "driver".
        selected = ImplementationClass.EXTERNAL_DEVICE
        confidence = 0.95
        basis.extend([f"kind:{kind}" if kind else "", f"role:{role}" if role else "", "identity:electromechanical_load"])
    elif is_bare_ic or (package and mpn and (kind in {"microcontroller", "mcu", "ic", "processor"} or _BARE_IC_TERMS.search(identity)) and not is_module) or _concrete_semiconductor_identity(component, identity) or _preferred_reference_semiconductor_form(component, identity):
        selected = ImplementationClass.BARE_IC
        confidence = 0.97 if (is_bare_ic or package) else 0.94
        basis.extend([
            "metadata:is_bare_ic" if is_bare_ic else "",
            "package+mpn+ic_role" if package else (
                "manufacturer+mpn+semiconductor_function"
                if _concrete_semiconductor_identity(component, identity)
                else "preferred_reference+semiconductor_function"
            ),
        ])
    elif is_module or _MODULE_TERMS.search(identity):
        selected = ImplementationClass.BOARD_MODULE if ("board" in identity.lower() or "breakout" in identity.lower() or "devkit" in identity.lower() or "flight controller" in identity.lower()) else ImplementationClass.PREBUILT_MODULE
        confidence = 0.92
        basis.extend(["metadata:is_module" if is_module else "", "identity:commercial_module"])
    elif kind in {"resistor", "capacitor", "inductor", "diode", "transistor", "mosfet", "fuse", "passive"} or _DISCRETE_TERMS.search(identity):
        selected = ImplementationClass.DISCRETE_COMPONENT
        confidence = 0.93
        basis.append("typed_or_identity:discrete")
    elif kind in {"microcontroller", "mcu", "ic", "processor"} and (package or component.get("pin_count")):
        selected = ImplementationClass.BARE_IC
        confidence = 0.9
        basis.append("typed_ic_with_physical_package_metadata")
    else:
        selected = ImplementationClass.PREBUILT_MODULE
        confidence = 0.62
        basis.append("conservative_default:prebuilt_module")

    included = selected != ImplementationClass.MECHANICAL_ONLY
    requires_internal = selected in {ImplementationClass.BARE_IC, ImplementationClass.DISCRETE_COMPONENT}
    external_terminals_only = selected in {
        ImplementationClass.USER_SUPPLIED_DEVICE,
        ImplementationClass.EXTERNAL_DEVICE,
        ImplementationClass.PREBUILT_MODULE,
        ImplementationClass.BOARD_MODULE,
        ImplementationClass.CONNECTOR,
    }
    role_record = ImplementationRole(
        id=_stable_id("impl", component_id, selected.value),
        component_id=component_id,
        implementation_class=selected.value,
        confidence=confidence,
        basis=[item for item in basis if item],
        requires_internal_circuit_synthesis=requires_internal,
        expose_external_terminals_only=external_terminals_only,
        included_in_electrical_realization=included,
        traceability=trace,
    )
    return to_primitive(role_record)


def _evidence_ids(record: Mapping[str, Any]) -> list[str]:
    return _unique([
        *_list(record.get("evidence_ids")),
        record.get("evidence_id"),
        record.get("source_evidence_id"),
    ])


def _status_from_record(record: Mapping[str, Any], *, has_value: bool = False) -> str:
    raw = _token(record.get("physical_terminal_status") or record.get("verification_status") or record.get("status") or record.get("authority_state"))
    aliases = {
        "document_supported": PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value,
        "datasheet_verified": PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value,
        "deterministically_checked": PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
        "deterministically_verified": PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
        "user_verified": PhysicalTerminalStatus.USER_VERIFIED.value,
        "verified": PhysicalTerminalStatus.USER_VERIFIED.value,
        "proposed": PhysicalTerminalStatus.PROPOSED.value,
        "unresolved": PhysicalTerminalStatus.UNRESOLVED.value,
    }
    if raw in aliases:
        return aliases[raw]
    if has_value:
        return PhysicalTerminalStatus.PROPOSED.value
    return PhysicalTerminalStatus.UNRESOLVED.value


def _logical_role(interface: Mapping[str, Any], source: bool) -> str:
    endpoint = _mapping(interface.get("source_endpoint" if source else "target_endpoint"))
    candidates = [
        endpoint.get("logical_role"),
        interface.get("source_signal_role" if source else "target_signal_role"),
        interface.get("from_signal_role" if source else "to_signal_role"),
        interface.get("source_role" if source else "target_role"),
    ]
    for value in candidates:
        if _text(value):
            return _text(value)
    # Legacy architecture often put logical names in from_pin/to_pin. Preserve
    # them as semantic intent only; the realization status remains unverified.
    legacy = interface.get("source_pin" if source else "target_pin") or interface.get("from_pin" if source else "to_pin")
    return _text(legacy)


def _physical_terminal(interface: Mapping[str, Any], source: bool) -> tuple[str | None, str, str, float]:
    endpoint = _mapping(interface.get("source_endpoint" if source else "target_endpoint"))
    terminal = _text(endpoint.get("physical_terminal"))
    if not terminal:
        terminal = _text(interface.get("source_physical_terminal" if source else "target_physical_terminal"))
    # Legacy from_pin/to_pin may be a physical proposal, but absent evidence it
    # is intentionally not promoted beyond proposed.
    if not terminal:
        terminal = _text(interface.get("source_pin" if source else "target_pin") or interface.get("from_pin" if source else "to_pin"))
    evidence = _text(endpoint.get("evidence_id") or interface.get("source_evidence_id" if source else "target_evidence_id"))
    raw_status = _text(endpoint.get("physical_terminal_status") or interface.get("source_physical_terminal_status" if source else "target_physical_terminal_status"))
    status = _status_from_record({"status": raw_status}, has_value=bool(terminal)) if raw_status else (PhysicalTerminalStatus.PROPOSED.value if terminal else PhysicalTerminalStatus.UNRESOLVED.value)
    confidence = _confidence(endpoint.get("confidence") or interface.get("confidence"), 0.65 if terminal else 0.0)
    return terminal or None, status, evidence, confidence


def _endpoint_direction(interface: Mapping[str, Any], source: bool) -> str:
    endpoint = _mapping(interface.get("source_endpoint" if source else "target_endpoint"))
    explicit = _text(endpoint.get("direction") or interface.get("source_direction" if source else "target_direction"))
    if explicit:
        return _token(explicit)
    role = _token(_logical_role(interface, source))
    if role in {"tx", "mosi", "sck", "cs", "pwm", "output", "out"}:
        return "output"
    if role in {"rx", "miso", "input", "in"}:
        return "input"
    return _token(interface.get("direction")) or "bidirectional"


def _voltage_domain(interface: Mapping[str, Any], source: bool) -> str:
    endpoint = _mapping(interface.get("source_endpoint" if source else "target_endpoint"))
    return _text(
        endpoint.get("voltage_domain")
        or interface.get("source_voltage_domain" if source else "target_voltage_domain")
        or interface.get("logic_voltage_domain")
        or interface.get("voltage_domain")
        or interface.get("nominal_voltage")
    )


def _part_for_component(component: Mapping[str, Any], impl: Mapping[str, Any], architecture_revision_id: str) -> dict:
    component_id = _text(component.get("id"))
    metadata = _mapping(component.get("metadata"))
    selected = _mapping(component.get("part_selection"))
    documentation = _mapping(selected.get("documentation") or component.get("documentation"))
    evidence = _mapping(selected.get("evidence") or component.get("evidence"))
    manufacturer = _text(selected.get("manufacturer") or documentation.get("manufacturer") or component.get("manufacturer") or metadata.get("manufacturer"))
    raw_mpn = _text(selected.get("mpn") or documentation.get("mpn") or component.get("mpn") or component.get("manufacturer_part_number") or metadata.get("mpn"))
    raw_product_code = _text(selected.get("product_code") or component.get("product_code") or component.get("model_number") or metadata.get("product_code"))
    raw_exact_part = _text(selected.get("exact_part") or component.get("exact_part") or component.get("model") or metadata.get("exact_part") or raw_mpn)
    identity_source = {
        **deepcopy(dict(component)),
        **deepcopy(dict(selected)),
        "manufacturer": manufacturer,
        "mpn": raw_mpn,
        "product_code": raw_product_code,
        "exact_part": raw_exact_part,
    }
    selected_exact_identity = exact_identity_record(identity_source)
    mpn = _text(selected_exact_identity.get("mpn")) if selected_exact_identity else ""
    product_code = _text(selected_exact_identity.get("product_code")) if selected_exact_identity else ""
    exact_part = _text(selected_exact_identity.get("exact_part") or mpn or product_code) if selected_exact_identity else ""
    package = _text(selected.get("package") or component.get("package") or component.get("package_name") or metadata.get("package"))
    symbol_id = _text(selected.get("symbol_id") or component.get("symbol_id") or metadata.get("symbol_id"))
    footprint_id = _text(selected.get("footprint_id") or selected.get("footprint") or component.get("footprint_id") or component.get("footprint") or metadata.get("footprint_id") or metadata.get("footprint"))
    datasheet_url = _text(selected.get("datasheet_url") or documentation.get("datasheet_url") or component.get("datasheet_url"))
    datasheet_source = _text(selected.get("datasheet_source") or selected.get("source_kind") or selected.get("source_provider") or documentation.get("datasheet_source"))
    datasheet_revision = _text(selected.get("datasheet_revision") or documentation.get("datasheet_revision"))
    lifecycle_status = _verified_status_text(selected.get("lifecycle_status") or component.get("lifecycle_status") or metadata.get("lifecycle_status"))
    availability_status = _verified_status_text(selected.get("availability_status") or component.get("availability_status") or metadata.get("availability_status"))
    evidence_records_by_id: dict[str, dict[str, Any]] = {}
    for raw_record in [*_list(selected.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(raw_record, Mapping):
            continue
        record = deepcopy(dict(raw_record))
        record_key = _text(record.get("evidence_id") or record.get("id") or record.get("source_url"))
        if record_key:
            evidence_records_by_id[record_key] = record
    evidence_records = list(evidence_records_by_id.values())
    evidence_record_ids = [
        _text(item.get("evidence_id") or item.get("id"))
        for item in evidence_records
        if _text(item.get("evidence_id") or item.get("id"))
    ]
    evidence_ids = _unique([
        *_evidence_ids(component), *_list(selected.get("evidence_ids")),
        *_list(evidence.get("evidence_ids")), *evidence_record_ids,
    ])
    evidence_revision = _text(selected.get("evidence_revision") or evidence.get("document_hash") or datasheet_revision)
    manufacturer_product_url = _text(selected.get("manufacturer_product_url") or selected.get("official_product_url") or documentation.get("manufacturer_product_url") or component.get("manufacturer_product_url"))
    official_product_url = _text(selected.get("official_product_url") or manufacturer_product_url)
    manufacturer_domain = _text(selected.get("manufacturer_domain"))
    manufacturer_domain_trusted = selected.get("manufacturer_domain_trusted") is True
    manufacturer_trust_basis = _text(selected.get("manufacturer_trust_basis"))
    hard_constraint_pass = selected.get("hard_constraint_pass")
    if hard_constraint_pass not in {True, False, None}:
        hard_constraint_pass = None
    status = _text(selected.get("selection_status")) or _status_from_record(component, has_value=bool(mpn or exact_part))
    if not selected and manufacturer and mpn and datasheet_url and evidence_ids:
        status = PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value
    normalized_identity = normalize_part_identity(
        {**deepcopy(dict(component)), **deepcopy(dict(selected))},
        display_query=_text(selected.get("display_description") or exact_part or component.get("name")),
    )
    if not selected_exact_identity:
        # Requirement prose must remain a requirement. Compatibility identity
        # normalization must not repopulate exact_product/model from a display
        # label such as "4S LiPo battery pack".
        for key in ("exact_product", "mpn", "model", "orderable_variant"):
            normalized_identity[key] = ""
    if manufacturer:
        normalized_identity["manufacturer"] = manufacturer
    product_family = _text(selected.get("product_family") or normalized_identity.get("product_family"))
    orderable_variant = _text(selected.get("orderable_variant") or normalized_identity.get("orderable_variant") or mpn or product_code)
    package_variant = _text(selected.get("package_variant") or normalized_identity.get("package_variant") or package)
    family_relationship = deepcopy(_mapping(selected.get("family_relationship") or normalized_identity.get("family_relationship") or evidence.get("family_relationship")))
    normalized_identity["product_family"] = product_family
    normalized_identity["orderable_variant"] = orderable_variant
    normalized_identity["package_variant"] = package_variant
    if family_relationship:
        normalized_identity["family_relationship"] = deepcopy(family_relationship)
    implementation_proof = deepcopy(_mapping(selected.get("implementation_proof"))) if selected else {}
    if selected:
        proof_input = {
            **deepcopy(dict(selected)),
            "component_id": component_id,
            "manufacturer": manufacturer,
            "mpn": mpn,
            "product_code": product_code,
            "exact_part": exact_part,
            "product_family": product_family,
            "orderable_variant": orderable_variant,
            "package_variant": package_variant,
            "normalized_identity": deepcopy(normalized_identity),
            "family_relationship": deepcopy(family_relationship),
            "implementation_level": _text(selected.get("implementation_level") or impl.get("implementation_class")),
            "datasheet_url": datasheet_url,
            "manufacturer_product_url": manufacturer_product_url,
            "official_product_url": official_product_url,
            "manufacturer_domain_trusted": manufacturer_domain_trusted,
            "evidence_ids": evidence_ids,
            "evidence": deepcopy(evidence),
            "hard_constraint_pass": hard_constraint_pass,
        }
        implementation_proof = build_implementation_proof(proof_input)
        if not implementation_proof.get("identity"):
            status = PhysicalTerminalStatus.UNRESOLVED.value
        elif implementation_proof.get("complete"):
            status = PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value
        else:
            status = PhysicalTerminalStatus.PROPOSED.value
    selection_constraints = normalize_selection_constraints(
        component,
        _mapping(selected.get("selection_constraints")) or _mapping(component.get("selection_constraints")),
    )
    implementation_requirement = deepcopy(_mapping(selected.get("implementation_requirement"))) or implementation_requirement_record(
        component,
        implementation_level=_text(selected.get("implementation_level") or impl.get("implementation_class")),
        constraints=selection_constraints,
        exact_identity=exact_part or mpn or product_code,
    )
    candidate_identity = deepcopy(_mapping(selected.get("candidate_identity"))) or candidate_identity_record(selected)
    selected_exact_identity = deepcopy(_mapping(selected.get("selected_exact_identity"))) or selected_exact_identity
    part_record = to_primitive(SelectedPart(
        id=_stable_id("part", component_id),
        component_id=component_id,
        implementation_requirement=implementation_requirement,
        selection_constraints=selection_constraints,
        candidate_identity=candidate_identity,
        selected_exact_identity=selected_exact_identity,
        manufacturer=manufacturer,
        mpn=mpn,
        exact_part=exact_part,
        model=_text(selected.get("model") or normalized_identity.get("model")) if selected_exact_identity else "",
        product_family=product_family,
        package_variant=package_variant,
        orderable_variant=orderable_variant,
        display_description=_text(selected.get("display_description") or normalized_identity.get("display_description")),
        user_locked_identity=selected.get("user_locked_identity") is True or normalized_identity.get("user_locked_identity") is True,
        maverick_replaceable_identity=selected.get("maverick_replaceable_identity") is True,
        normalized_identity=deepcopy(normalized_identity),
        family_relationship=deepcopy(family_relationship),
        part_type=_text(selected.get("part_type") or component.get("part_type") or component.get("type") or component.get("kind")),
        implementation_level=_text(selected.get("implementation_level") or impl.get("implementation_class")),
        selection_status=status,
        module_classification=_text(selected.get("module_classification") or impl.get("implementation_class")),
        package=package,
        symbol_id=symbol_id,
        footprint_id=footprint_id,
        footprint=footprint_id,
        datasheet_url=datasheet_url,
        datasheet_source=datasheet_source,
        datasheet_revision=datasheet_revision,
        lifecycle_status=lifecycle_status,
        availability_status=availability_status,
        source_confidence=_confidence(selected.get("source_confidence"), 0.0),
        source_provider=_text(selected.get("source_provider")),
        selection_reason=_text(selected.get("selection_reason")),
        hard_constraint_pass=hard_constraint_pass,
        hard_constraint_count=int(selected.get("hard_constraint_count") or 0),
        unverified_constraints=_unique(_list(selected.get("unverified_constraints"))),
        rejection_reasons=_unique(_list(selected.get("rejection_reasons"))),
        evidence_ids=evidence_ids,
        evidence_revision=evidence_revision,
        evidence=deepcopy(evidence),
        evidence_records=evidence_records,
        evidence_attempt_diagnostics=deepcopy(_list(selected.get("evidence_attempt_diagnostics"))),
        hardware_evidence_research=deepcopy(_mapping(selected.get("hardware_evidence_research"))),
        authoritative_evidence_cache=deepcopy(_mapping(selected.get("authoritative_evidence_cache"))),
        specifications=deepcopy(_mapping(selected.get("specifications"))),
        ratings=deepcopy(_mapping(selected.get("ratings") or selected.get("key_ratings"))),
        interfaces=deepcopy(_list(selected.get("interfaces"))),
        interface_contract=deepcopy(_mapping(selected.get("interface_contract") or selected.get("electrical_interface"))),
        connector_contract=deepcopy(_mapping(selected.get("connector_contract") or selected.get("connector_specification") or selected.get("connector_spec"))),
        verified_physical_terminals=deepcopy(_list(selected.get("verified_physical_terminals"))),
        source_kind=_text(selected.get("source_kind")),
        product_code=product_code,
        manufacturer_product_url=manufacturer_product_url,
        official_product_url=official_product_url,
        manufacturer_domain=manufacturer_domain,
        manufacturer_domain_trusted=manufacturer_domain_trusted,
        manufacturer_trust_basis=manufacturer_trust_basis,
        resolution_wait_state=_text(selected.get("resolution_wait_state")),
        part_resolution_state=_text(selected.get("part_resolution_state")) or "UNRESOLVED_ROLE",
        proof_state=_text(selected.get("proof_state")) or "UNRESOLVED_ROLE",
        last_durable_proof_state=_text(selected.get("last_durable_proof_state")) or _text(selected.get("proof_state")) or "UNRESOLVED_ROLE",
        verification_state=_text(selected.get("verification_state")) or "UNRESOLVED",
        last_durable_verification_state=_text(selected.get("last_durable_verification_state")) or _text(selected.get("verification_state")) or "UNRESOLVED",
        verification_dependency_fingerprints=deepcopy(_mapping(selected.get("verification_dependency_fingerprints"))),
        verification_dependency_snapshot=deepcopy(_mapping(selected.get("verification_dependency_snapshot"))),
        current_strategy=_text(selected.get("current_strategy") or _mapping(selected.get("resolution_diagnostics")).get("current_strategy") or _mapping(selected.get("resolution_diagnostics")).get("next_strategy")),
        resolution_attempts=deepcopy(_mapping(selected.get("resolution_attempts"))),
        resolution_invalidations=deepcopy(_list(selected.get("resolution_invalidations"))),
        resolution_state_history=deepcopy(_list(selected.get("resolution_state_history"))),
        state_architecture_revision_id=_text(selected.get("state_architecture_revision_id") or architecture_revision_id),
        selected_identity_fingerprint=_text(selected.get("selected_identity_fingerprint")),
        replacement_of_identity=_text(selected.get("replacement_of_identity")),
        resolution_diagnostics=deepcopy(_mapping(selected.get("resolution_diagnostics"))),
        proof_work_queue=deepcopy(_list(selected.get("proof_work_queue"))),
        proof_action_history=deepcopy(_list(selected.get("proof_action_history"))),
        proof_checkpoint_history=deepcopy(_list(selected.get("proof_checkpoint_history"))),
        implementation_proof=implementation_proof,
        traceability=Traceability(
            architecture_revision_id=architecture_revision_id,
            architecture_component_ids=[component_id],
            requirement_ids=_unique(_list(component.get("requirement_ids"))),
            evidence_ids=evidence_ids,
        ),
    ))
    return reconcile_part_resolution_state(
        part_record,
        prior_record=selected,
        architecture_revision_id=architecture_revision_id,
        wait_state=_text(selected.get("resolution_wait_state")),
        current_strategy=_text(selected.get("current_strategy") or _mapping(selected.get("resolution_diagnostics")).get("current_strategy") or _mapping(selected.get("resolution_diagnostics")).get("next_strategy")),
        attempts=_mapping(selected.get("resolution_attempts")),
    )


def _terminals_from_component(component: Mapping[str, Any], architecture_revision_id: str) -> list[dict]:
    """Project only explicitly authoritative component terminal definitions.

    Plain architecture ``pins``/``interfaces`` are logical intent and are not
    physical-terminal authority. Provider-backed datasheet catalogs are added
    later by ``terminal_resolution.resolve_revision_terminals``.
    """
    component_id = _text(component.get("id"))
    output: list[dict] = []
    raw_records = []
    for key in ("verified_physical_terminals", "physical_terminal_catalog", "verified_pin_catalog"):
        raw_records.extend(_list(component.get(key)))
    connector = _mapping(component.get("connector_specification") or component.get("connector_spec"))
    raw_records.extend(_list(connector.get("pins") or connector.get("terminals")))
    for raw in raw_records:
        if not isinstance(raw, Mapping):
            continue
        item = _mapping(raw)
        terminal = _text(item.get("physical_terminal") or item.get("physical_pin_number") or item.get("pin_number") or item.get("number") or item.get("pad_number") or item.get("name") or item.get("label"))
        if not terminal:
            continue
        evidence = _text(item.get("evidence_id") or connector.get("evidence_id"))
        raw_status = _token(item.get("verification_status") or item.get("physical_terminal_status") or item.get("status") or connector.get("verification_status") or connector.get("status"))
        authority = _token(item.get("authority") or item.get("source_kind") or item.get("source"))
        if raw_status not in _VERIFIED_STATES and authority not in {"user_verified", "manufacturer", "manufacturer_datasheet", "normalized_datasheet_evidence", "connector_specification"}:
            continue
        status = raw_status if raw_status in _VERIFIED_STATES else (
            PhysicalTerminalStatus.USER_VERIFIED.value if authority == "user_verified" else PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value
        )
        output.append(to_primitive(PhysicalTerminal(
            id=_stable_id("terminal", component_id, terminal),
            component_id=component_id,
            terminal=terminal,
            physical_pin_number=_text(item.get("physical_pin_number") or item.get("pin_number") or item.get("number")),
            pad_number=_text(item.get("pad_number") or item.get("pad")),
            pin_name=_text(item.get("pin_name") or item.get("name") or item.get("label") or terminal),
            alternate_functions=_unique(_list(item.get("alternate_functions") or item.get("functions"))),
            electrical_type=_text(item.get("electrical_type") or item.get("type")),
            direction=_text(item.get("direction")),
            power_domain=_text(item.get("power_domain") or item.get("voltage_domain")),
            logic_domain=_text(item.get("logic_domain") or item.get("logic_voltage_domain")),
            absolute_max=deepcopy(_mapping(item.get("absolute_max") or item.get("absolute_maximum"))),
            recommended_operating_range=deepcopy(_mapping(item.get("recommended_operating_range") or item.get("operating_range"))),
            source={"kind": authority or "explicit_verified_definition", "reference": _text(item.get("evidence_reference"))},
            logical_roles=_unique(_list(item.get("logical_roles") or item.get("function") or item.get("role"))),
            terminal_type=_text(item.get("electrical_type") or item.get("type")),
            status=status,
            evidence_id=evidence,
            evidence_ids=_unique([evidence, *_evidence_ids(component)]),
            confidence=_confidence(item.get("confidence"), 1.0 if status == PhysicalTerminalStatus.USER_VERIFIED.value else 0.95),
            exposed=item.get("exposed") is not False,
            required=bool(item.get("required") or item.get("mandatory")),
            nc=bool(item.get("nc") or item.get("no_connect")),
            exclusive=item.get("exclusive") is not False,
            connector_id=_text(item.get("connector_id") or connector.get("id")),
            traceability=Traceability(
                architecture_revision_id=architecture_revision_id,
                architecture_component_ids=[component_id],
                requirement_ids=_unique(_list(component.get("requirement_ids"))),
                evidence_ids=_unique([evidence, *_evidence_ids(component)]),
            ),
        )))
    return output


def _obligation(
    kind: str,
    subject_type: str,
    subject_id: str,
    description: str,
    architecture_revision_id: str,
    *,
    component_ids: Sequence[str] = (),
    interface_ids: Sequence[str] = (),
    requirement_ids: Sequence[str] = (),
    evidence_ids: Sequence[str] = (),
    status: str = PhysicalTerminalStatus.UNRESOLVED.value,
    metadata: Mapping[str, Any] | None = None,
) -> dict:
    return to_primitive(ElectricalRequirements(
        id=_stable_id("req", kind, subject_type, subject_id),
        kind=kind,
        subject_type=subject_type,
        subject_id=subject_id,
        description=description,
        status=status,
        traceability=Traceability(
            architecture_revision_id=architecture_revision_id,
            architecture_component_ids=_unique(component_ids),
            architecture_interface_ids=_unique(interface_ids),
            requirement_ids=_unique(requirement_ids),
            evidence_ids=_unique(evidence_ids),
        ),
        metadata=deepcopy(dict(metadata or {})),
    ))


def _obligations_for_component(component: Mapping[str, Any], impl: Mapping[str, Any], part: Mapping[str, Any], terminals: Sequence[Mapping[str, Any]], architecture_revision_id: str) -> list[dict]:
    component_id = _text(component.get("id"))
    cls = _text(impl.get("implementation_class"))
    if cls == ImplementationClass.MECHANICAL_ONLY.value:
        return []
    req_ids = _unique(_list(component.get("requirement_ids")))
    part_trace = _mapping(part.get("traceability"))
    evidence_ids = _unique([*_evidence_ids(component), *_list(part.get("evidence_ids")), *_list(part_trace.get("evidence_ids"))])
    result: list[dict] = []

    exact_identity = bool(_text(part.get("manufacturer")) and _text(part.get("mpn")))
    part_status = _text(part.get("selection_status")) if exact_identity else PhysicalTerminalStatus.UNRESOLVED.value
    result.append(_obligation(
        "exact_part", "component", component_id,
        "Resolve and evidence the exact manufacturer and MPN for this electrical implementation role.",
        architecture_revision_id,
        component_ids=[component_id], requirement_ids=req_ids, evidence_ids=evidence_ids,
        status=part_status,
        metadata={"manufacturer": _text(part.get("manufacturer")), "mpn": _text(part.get("mpn"))},
    ))

    datasheet_url = _text(part.get("datasheet_url"))
    datasheet_status = PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value if (datasheet_url and evidence_ids) else (PhysicalTerminalStatus.PROPOSED.value if datasheet_url else PhysicalTerminalStatus.UNRESOLVED.value)
    result.append(_obligation(
        "datasheet", "component", component_id,
        "Attach or identify authoritative documentation for the selected part before pin allocation or schematic synthesis.",
        architecture_revision_id,
        component_ids=[component_id], requirement_ids=req_ids, evidence_ids=evidence_ids,
        status=datasheet_status,
        metadata={"datasheet_url": datasheet_url, "datasheet_revision": _text(part.get("datasheet_revision"))},
    ))

    hard_count = int(part.get("hard_constraint_count") or 0)
    hard_pass = part.get("hard_constraint_pass")
    if hard_count:
        hard_status = PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value if hard_pass is True else PhysicalTerminalStatus.UNRESOLVED.value
        result.append(_obligation(
            "hard_constraints", "component", component_id,
            "Verify the selected part against all available deterministic electrical and implementation constraints.",
            architecture_revision_id,
            component_ids=[component_id], requirement_ids=req_ids, evidence_ids=evidence_ids,
            status=hard_status,
            metadata={
                "unverified_constraints": _unique(_list(part.get("unverified_constraints"))),
                "rejection_reasons": _unique(_list(part.get("rejection_reasons"))),
            },
        ))

    lifecycle = _text(part.get("lifecycle_status"))
    result.append(_obligation(
        "lifecycle_status", "component", component_id,
        "Verify lifecycle status for the exact selected part; do not infer active/NRND/EOL state when the source is silent.",
        architecture_revision_id,
        component_ids=[component_id], requirement_ids=req_ids, evidence_ids=evidence_ids,
        status=PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value if lifecycle else PhysicalTerminalStatus.UNRESOLVED.value,
        metadata={"lifecycle_status": lifecycle},
    ))

    availability = _text(part.get("availability_status"))
    result.append(_obligation(
        "availability_status", "component", component_id,
        "Verify current availability/procurement status for the exact selected part when procurement readiness matters.",
        architecture_revision_id,
        component_ids=[component_id], requirement_ids=req_ids, evidence_ids=evidence_ids,
        status=PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value if availability else PhysicalTerminalStatus.UNRESOLVED.value,
        metadata={"availability_status": availability},
    ))

    terminal_status = PhysicalTerminalStatus.UNRESOLVED.value
    if terminals and all(_text(item.get("status")) in _VERIFIED_STATES for item in terminals):
        terminal_status = PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value
    elif terminals:
        terminal_status = PhysicalTerminalStatus.PROPOSED.value
    result.append(_obligation(
        "physical_pin_catalog", "component", component_id,
        "Resolve the physical pins, pads, leads, or connector terminals exposed by the selected physical implementation.",
        architecture_revision_id,
        component_ids=[component_id], requirement_ids=req_ids, evidence_ids=evidence_ids,
        status=terminal_status,
    ))

    if cls == ImplementationClass.BARE_IC.value:
        support_status = _token(component.get("support_circuit_status"))
        result.append(_obligation(
            "support_circuit", "component", component_id,
            "Resolve the required bare-IC support topology (power, decoupling, reset/boot, clock, protection, and protocol support as applicable).",
            architecture_revision_id,
            component_ids=[component_id], requirement_ids=req_ids, evidence_ids=evidence_ids,
            status=support_status if support_status in _VERIFIED_STATES else PhysicalTerminalStatus.UNRESOLVED.value,
        ))

    if cls in {
        ImplementationClass.BARE_IC.value,
        ImplementationClass.BOARD_MODULE.value,
        ImplementationClass.PREBUILT_MODULE.value,
        ImplementationClass.EXTERNAL_DEVICE.value,
        ImplementationClass.USER_SUPPLIED_DEVICE.value,
    }:
        ratings = _mapping(component.get("key_ratings") or component.get("design_ratings") or component.get("ratings") or component.get("specifications"))
        power_keys = {"current", "current_a", "max_current_a", "peak_current_a", "power_w", "supply_current_a", "input_current_a"}
        has_power = any(key in ratings and ratings.get(key) not in (None, "") for key in power_keys) or any(component.get(key) not in (None, "") for key in power_keys)
        result.append(_obligation(
            "power_current_requirement", "component", component_id,
            "Resolve the electrical supply/current requirements needed to size rails, protection, and conductors.",
            architecture_revision_id,
            component_ids=[component_id], requirement_ids=req_ids, evidence_ids=evidence_ids,
            status=PhysicalTerminalStatus.PROPOSED.value if has_power else PhysicalTerminalStatus.UNRESOLVED.value,
        ))

    if cls in {ImplementationClass.EXTERNAL_DEVICE.value, ImplementationClass.USER_SUPPLIED_DEVICE.value}:
        result.append(_obligation(
            "external_interface_contract", "component", component_id,
            "Resolve the off-board electrical connector/interface contract without synthesizing internal device circuitry.",
            architecture_revision_id,
            component_ids=[component_id], requirement_ids=req_ids, evidence_ids=evidence_ids,
            status=PhysicalTerminalStatus.UNRESOLVED.value,
        ))

    pcb_bound = component.get("pcb_bound") is True or _mapping(component.get("metadata")).get("pcb_bound") is True or cls in {
        ImplementationClass.BARE_IC.value,
        ImplementationClass.DISCRETE_COMPONENT.value,
        ImplementationClass.CONNECTOR.value,
    }
    if pcb_bound:
        footprint_id = _text(part.get("footprint_id") or part.get("footprint"))
        result.append(_obligation(
            "footprint", "component", component_id,
            "Resolve the physical package/footprint and pin-to-pad implementation for PCB realization.",
            architecture_revision_id,
            component_ids=[component_id], requirement_ids=req_ids, evidence_ids=evidence_ids,
            status=PhysicalTerminalStatus.PROPOSED.value if footprint_id else PhysicalTerminalStatus.UNRESOLVED.value,
        ))

    if cls == ImplementationClass.CONNECTOR.value or component.get("connector_orientation_required") is True:
        orientation = _text(component.get("connector_orientation") or _mapping(component.get("metadata")).get("connector_orientation"))
        result.append(_obligation(
            "connector_orientation", "component", component_id,
            "Resolve connector mating/orientation convention and physical pin numbering.",
            architecture_revision_id,
            component_ids=[component_id], requirement_ids=req_ids, evidence_ids=evidence_ids,
            status=PhysicalTerminalStatus.PROPOSED.value if orientation else PhysicalTerminalStatus.UNRESOLVED.value,
        ))
    return result


def _interface_records(interfaces: Sequence[Mapping[str, Any]], architecture_revision_id: str) -> tuple[list[dict], list[dict], list[dict]]:
    intents: list[dict] = []
    nets: list[dict] = []
    obligations: list[dict] = []
    for index, interface in enumerate(interfaces):
        interface_id = _text(interface.get("id")) or _stable_id("interface", index, interface.get("from_component_id") or interface.get("from"), interface.get("to_component_id") or interface.get("to"))
        source_component_id = _text(interface.get("from_component_id") or interface.get("from") or interface.get("source_component_id"))
        target_component_id = _text(interface.get("to_component_id") or interface.get("to") or interface.get("target_component_id"))
        if not source_component_id or not target_component_id:
            continue
        protocol = _text(interface.get("protocol") or interface.get("bus") or interface.get("interface") or interface.get("kind") or interface.get("type"))
        requirement_ids = _unique(_list(interface.get("requirement_ids")))
        evidence_ids = _evidence_ids(interface)
        source_terminal, source_status, source_evidence, source_confidence = _physical_terminal(interface, True)
        target_terminal, target_status, target_evidence, target_confidence = _physical_terminal(interface, False)
        source_endpoint = InterfaceEndpoint(
            component_id=source_component_id,
            logical_role=_logical_role(interface, True),
            protocol=protocol,
            direction=_endpoint_direction(interface, True),
            voltage_domain=_voltage_domain(interface, True),
            physical_terminal=source_terminal,
            physical_terminal_status=source_status,
            evidence_id=source_evidence,
            confidence=source_confidence,
        )
        target_endpoint = InterfaceEndpoint(
            component_id=target_component_id,
            logical_role=_logical_role(interface, False),
            protocol=protocol,
            direction=_endpoint_direction(interface, False),
            voltage_domain=_voltage_domain(interface, False),
            physical_terminal=target_terminal,
            physical_terminal_status=target_status,
            evidence_id=target_evidence,
            confidence=target_confidence,
        )
        trace = Traceability(
            architecture_revision_id=architecture_revision_id,
            architecture_component_ids=[source_component_id, target_component_id],
            architecture_interface_ids=[interface_id],
            requirement_ids=requirement_ids,
            evidence_ids=_unique([*evidence_ids, source_evidence, target_evidence]),
        )
        intent_record = to_primitive(InterfaceIntent(
            id=_stable_id("intent", interface_id),
            architecture_interface_id=interface_id,
            protocol=protocol,
            source=source_endpoint,
            target=target_endpoint,
            requirement_ids=requirement_ids,
            evidence_ids=evidence_ids,
            traceability=trace,
            metadata=deepcopy(_mapping(interface.get("metadata"))),
        ))
        # Preserve deterministic allocation constraints from architecture intent
        # without treating them as terminal authority. They may narrow a verified
        # catalog (for example USART2_TX vs USART1_TX), but can never create a pin.
        for endpoint_name, source_flag in (("source", True), ("target", False)):
            raw_endpoint = _mapping(interface.get("source_endpoint" if source_flag else "target_endpoint"))
            endpoint_record = _mapping(intent_record.get(endpoint_name))
            for key in (
                "peripheral_instance", "peripheral", "peripheral_id",
                "required_alternate_function", "required_alternate_functions",
                "constraints", "pin_constraints", "allocation_constraints",
            ):
                value = raw_endpoint.get(key)
                if value not in (None, "", [], {}):
                    endpoint_record[key] = deepcopy(value)
            prefix = "source_" if source_flag else "target_"
            for key in ("peripheral_instance", "required_alternate_function"):
                value = interface.get(prefix + key)
                if value not in (None, "", [], {}):
                    endpoint_record[key] = deepcopy(value)
            intent_record[endpoint_name] = endpoint_record
        intents.append(intent_record)
        # InterfaceIntent is logical architecture authority only. Physical
        # SemanticNet records are compiled later, after SelectedPart, verified
        # terminals, and CircuitBlock support topology are available.
        for endpoint_name, endpoint in (("source", source_endpoint), ("target", target_endpoint)):
            if endpoint.physical_terminal_status not in _VERIFIED_STATES:
                obligations.append(_obligation(
                    "physical_terminal", "interface_endpoint", f"{interface_id}:{endpoint_name}",
                    f"Resolve the verified physical terminal for the {endpoint_name} endpoint while preserving its logical {endpoint.logical_role or protocol or 'interface'} role.",
                    architecture_revision_id,
                    component_ids=[endpoint.component_id], interface_ids=[interface_id],
                    requirement_ids=requirement_ids, evidence_ids=_unique([*evidence_ids, endpoint.evidence_id]),
                    status=endpoint.physical_terminal_status,
                    metadata={"endpoint": endpoint_name, "logical_role": endpoint.logical_role, "protocol": protocol},
                ))
    return intents, nets, obligations


def _merge_existing_statuses(requirements: list[dict], existing: Mapping[str, Any]) -> list[dict]:
    """Preserve stronger realization closure for stable obligation IDs."""
    prior = {
        _text(item.get("id")): item
        for item in _list(existing.get("electrical_requirements"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    rank = {
        PhysicalTerminalStatus.UNRESOLVED.value: 0,
        PhysicalTerminalStatus.PROPOSED.value: 1,
        PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value: 2,
        PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value: 3,
        PhysicalTerminalStatus.USER_VERIFIED.value: 4,
        "not_applicable": 5,
    }
    output: list[dict] = []
    for requirement in requirements:
        item = deepcopy(requirement)
        previous = prior.get(_text(item.get("id")))
        if previous:
            old_status = _text(previous.get("status"))
            new_status = _text(item.get("status"))
            if rank.get(old_status, -1) > rank.get(new_status, -1):
                item["status"] = old_status
            prior_trace = _mapping(previous.get("traceability"))
            trace = _mapping(item.get("traceability"))
            trace["evidence_ids"] = _unique([*_list(trace.get("evidence_ids")), *_list(prior_trace.get("evidence_ids"))])
            item["traceability"] = trace
        output.append(item)
    return output


def _findings_from_requirements(requirements: Sequence[Mapping[str, Any]], architecture_revision_id: str) -> list[dict]:
    findings: list[dict] = []
    for requirement in requirements:
        status = _text(requirement.get("status"))
        if status in _VERIFIED_STATES or status in {"not_applicable", "closed", "complete", "verified"}:
            continue
        trace = _mapping(requirement.get("traceability"))
        findings.append(to_primitive(ElectricalFinding(
            id=_stable_id("finding", requirement.get("id")),
            code=f"ELECTRICAL_REALIZATION.{_token(requirement.get('kind')).upper() or 'OBLIGATION'}_UNRESOLVED",
            severity="readiness_obligation",
            subject_type=_text(requirement.get("subject_type")),
            subject_id=_text(requirement.get("subject_id")),
            message=_text(requirement.get("description")),
            requirement_ids=_unique(_list(trace.get("requirement_ids"))),
            evidence_ids=_unique(_list(trace.get("evidence_ids"))),
            traceability=Traceability(
                architecture_revision_id=architecture_revision_id,
                architecture_component_ids=_unique(_list(trace.get("architecture_component_ids"))),
                architecture_interface_ids=_unique(_list(trace.get("architecture_interface_ids"))),
                requirement_ids=_unique(_list(trace.get("requirement_ids"))),
                evidence_ids=_unique(_list(trace.get("evidence_ids"))),
            ),
        )))
    return findings


def collect_realization_components(
    source: Mapping[str, Any],
    *,
    part_selection_overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict]:
    """Merge canonical components with BOM/material metadata by stable IDs.

    The returned records are realization inputs only; the canonical architecture
    is never mutated. Part-selection overrides are keyed by architecture
    component ID and therefore remain traceable without relying on labels.
    """
    source = _mapping(source)
    system_model = _mapping(source.get("system_model"))
    canonical = system_model or source
    raw_components = [dict(item) for item in _list(canonical.get("components") or source.get("components")) if isinstance(item, Mapping) and _text(item.get("id"))]
    material_records = [
        dict(item)
        for collection in (source.get("materials"), source.get("bom_items"), canonical.get("bom_items"))
        for item in _list(collection)
        if isinstance(item, Mapping) and _text(item.get("id"))
    ]
    material_by_id = {_text(item.get("id")): item for item in material_records}
    overrides = {str(key): dict(value) for key, value in (part_selection_overrides or {}).items() if isinstance(value, Mapping)}
    components: list[dict] = []
    for component in raw_components:
        material_id = _text(component.get("bom_item_id") or component.get("part_id") or component.get("bom_part_id") or component.get("material_id"))
        material = material_by_id.get(material_id, {})
        merged = {**material, **component}
        if material:
            merged["metadata"] = {**_mapping(material.get("metadata")), **_mapping(component.get("metadata"))}
            merged["evidence_ids"] = _unique([*_evidence_ids(material), *_evidence_ids(component)])
            merged["requirement_ids"] = _unique([*_list(material.get("requirement_ids")), *_list(component.get("requirement_ids"))])
            merged["source_material_id"] = material_id
        component_id = _text(component.get("id"))
        if component_id in overrides:
            merged["part_selection"] = deepcopy(overrides[component_id])
        components.append(merged)
    components.sort(key=lambda item: _text(item.get("id")))
    return components


def derive_part_resolution_status(
    selected_parts: Sequence[Mapping[str, Any]],
    implementation_roles: Sequence[Mapping[str, Any]],
) -> tuple[str, bool, dict]:
    role_by_component = {_text(item.get("component_id")): item for item in implementation_roles if isinstance(item, Mapping)}
    part_by_component = {_text(item.get("component_id")): item for item in selected_parts if isinstance(item, Mapping)}
    required_ids = sorted(
        component_id for component_id, role in role_by_component.items()
        if role.get("included_in_electrical_realization") is not False
        and _text(role.get("implementation_class")) != ImplementationClass.MECHANICAL_ONLY.value
    )
    unresolved: list[str] = []
    evidence_incomplete: list[str] = []
    resolved: list[str] = []
    schematic_ready: list[str] = []
    schematic_evidence_incomplete: list[str] = []
    bom_evidence_incomplete: list[str] = []
    waiting_for_user_decision: list[str] = []
    waiting_for_external_evidence: list[str] = []
    product_selection_required: list[str] = []
    user_locked: list[str] = []
    maverick_replaceable: list[str] = []
    for component_id in required_ids:
        part = part_by_component.get(component_id, {})
        if part.get("user_locked_identity") is True:
            user_locked.append(component_id)
        if part.get("maverick_replaceable_identity") is True:
            maverick_replaceable.append(component_id)
        requirement = _mapping(part.get("implementation_requirement"))
        proof_input = dict(part)
        if not _text(proof_input.get("implementation_level") or proof_input.get("implementation_class")):
            proof_input["implementation_level"] = _text(role_by_component.get(component_id, {}).get("implementation_class"))
        concrete_identity = concrete_exact_identity_record(proof_input)
        if requirement.get("requires_product_selection") is True and not concrete_identity:
            product_selection_required.append(component_id)
        proof = _mapping(part.get("implementation_proof")) or build_implementation_proof(proof_input)
        schematic_proof = build_schematic_readiness_proof(proof_input)
        # Explicit terminal wait state is scheduler authority and must outrank
        # the underlying proof/replacement lifecycle state. A part can legitimately
        # enter WAITING_FOR_EXTERNAL_EVIDENCE *from* REPLACEMENT_REQUIRED after its
        # bounded replacement lane is exhausted. Looking at part_resolution_state
        # first hid that terminal wait from part_resolution_summary and caused the
        # scheduler to repeatedly dispatch mark_external_evidence_wait.
        wait_state = _token(
            part.get("resolution_wait_state")
            or part.get("selection_wait_state")
            or part.get("proof_terminal_escalation")
            or part.get("part_resolution_state")
            or part.get("resolution_state")
        )
        if wait_state == "replacement_required" and not replacement_authorization_reason(part):
            wait_state = ""
        if wait_state == "waiting_for_external_evidence" and not external_evidence_wait_eligible(part, exhausted=True):
            wait_state = ""
        if wait_state == "waiting_for_user_decision":
            waiting_for_user_decision.append(component_id)
        elif wait_state == "waiting_for_external_evidence":
            waiting_for_external_evidence.append(component_id)
        if wait_state == "replacement_required":
            evidence_incomplete.append(component_id)
            schematic_evidence_incomplete.append(component_id)
            continue
        if not concrete_identity:
            unresolved.append(component_id)
            schematic_evidence_incomplete.append(component_id)
            if component_id not in product_selection_required:
                product_selection_required.append(component_id)
            continue
        hard_count = int(part.get("hard_constraint_count") or 0)
        hard_pass = part.get("hard_constraint_pass")
        full_ready = bool(proof.get("complete") is True and (not hard_count or hard_pass is True))
        # Full implementation proof is a backward-compatible superset authority
        # path. New schematic-specific readiness may complete earlier for black-box
        # external hardware, but must never make a historically fully-resolved part
        # become *less* ready because older projections omitted newer provenance
        # marker fields.
        schematic_ready_now = bool(
            full_ready
            or (schematic_proof.get("complete") is True and (not hard_count or hard_pass is True))
        )
        if full_ready:
            resolved.append(component_id)
        else:
            evidence_incomplete.append(component_id)
        if schematic_ready_now:
            schematic_ready.append(component_id)
            if not full_ready:
                bom_evidence_incomplete.append(component_id)
        else:
            schematic_evidence_incomplete.append(component_id)
    if unresolved:
        status = PartResolutionStatus.PARTS_UNRESOLVED.value
    elif evidence_incomplete:
        status = PartResolutionStatus.EVIDENCE_INCOMPLETE.value
    else:
        status = PartResolutionStatus.PARTS_RESOLVED.value
    summary = {
        "required_component_count": len(required_ids),
        "resolved_component_count": len(resolved),
        "required_component_ids": required_ids,
        "resolved_component_ids": resolved,
        "unresolved_component_ids": unresolved,
        "evidence_incomplete_component_ids": evidence_incomplete,
        # Schematic readiness is intentionally narrower than full BOM/procurement
        # verification. These fields drive physical realization while the legacy
        # resolved_component_* fields remain the full implementation proof count.
        "schematic_ready_component_count": len(schematic_ready),
        "schematic_ready_component_ids": schematic_ready,
        "schematic_evidence_incomplete_component_ids": schematic_evidence_incomplete,
        "bom_evidence_incomplete_component_ids": bom_evidence_incomplete,
        "waiting_for_user_decision_component_ids": waiting_for_user_decision,
        "waiting_for_external_evidence_component_ids": waiting_for_external_evidence,
        "product_selection_required_component_ids": product_selection_required,
        "user_locked_identity_component_ids": user_locked,
        "maverick_replaceable_identity_component_ids": maverick_replaceable,
        "mechanical_only_ignored_count": sum(1 for item in implementation_roles if _text(item.get("implementation_class")) == ImplementationClass.MECHANICAL_ONLY.value),
    }
    return status, status == PartResolutionStatus.PARTS_RESOLVED.value, summary



def refresh_electrical_design_revision(
    revision_body: Mapping[str, Any],
    *,
    source: Mapping[str, Any],
    existing_revision: Mapping[str, Any] | None = None,
) -> dict:
    """Finalize a locally advanced realization without rebuilding upstream stages.

    Recovery may hydrate terminals, regenerate support, rebuild SemanticNet, or
    rerun ERC against the current selected parts.  This helper assigns immutable
    revision/hash/history metadata to that locally advanced body while keeping
    attempt diagnostics out of canonical content identity.
    """
    body = deepcopy(dict(revision_body))
    existing = _mapping(existing_revision)
    for key in (
        "revision",
        "electrical_design_revision_id",
        "parent_electrical_design_revision_id",
        "content_hash",
        "status",
        "revision_history",
        "traceability",
        "part_resolution_attempt",
        "terminal_resolution_attempt",
    ):
        body.pop(key, None)

    source = _mapping(source)
    system_model = _mapping(source.get("system_model"))
    canonical = system_model or source
    project_id = _text(body.get("project_id") or canonical.get("project_id") or source.get("project_id") or "project")
    architecture_revision = int(body.get("architecture_revision") or canonical.get("revision") or source.get("architecture_revision") or source.get("system_revision") or 1)
    architecture_revision_id = _text(body.get("architecture_revision_id") or canonical.get("system_revision_id") or source.get("system_revision_id")) or f"{project_id}:architecture_revision:{architecture_revision}"
    body["project_id"] = project_id
    body["architecture_revision"] = architecture_revision
    body["architecture_revision_id"] = architecture_revision_id
    body["readiness_report"] = build_readiness_report(_list(body.get("electrical_requirements")))
    body = reconcile_revision_part_states(body)

    # Recompute part-resolution derived state from the *current* durable
    # SelectedPart records after every local terminal/support/netlist/ERC refresh.
    # Keeping the old summary caused already-proven parts to reappear as
    # PART_RESOLUTION.UNRESOLVED roots after downstream work, even though their
    # SelectedPart evidence had not regressed. Preserve attempt-only telemetry
    # while replacing readiness/count ledgers with an authoritative derivation.
    prior_part_summary = _mapping(body.get("part_resolution_summary"))
    part_status, parts_ready, derived_part_summary = derive_part_resolution_status(
        _list(body.get("selected_parts")),
        _list(body.get("implementation_roles")),
    )
    derived_keys = set(derived_part_summary)
    attempt_only_summary = {
        key: deepcopy(value)
        for key, value in prior_part_summary.items()
        if key not in derived_keys
    }
    body["part_resolution_status"] = part_status
    body["parts_ready"] = parts_ready
    body["part_resolution_summary"] = {**attempt_only_summary, **derived_part_summary}
    body["schematic_parts_ready"] = bool(
        int(derived_part_summary.get("required_component_count") or 0) > 0
        and int(derived_part_summary.get("schematic_ready_component_count") or 0)
        >= int(derived_part_summary.get("required_component_count") or 0)
    )

    # Progressive readiness is canonical derived state. It deliberately records
    # per-component identity/schematic/terminal/BOM readiness before finding
    # normalization so dependency roots can remain scoped to only the affected
    # realization island rather than globally freezing every downstream stage.
    body = apply_progressive_realization_readiness(body)
    # Finding dependency metadata is canonical realization state. Normalize it
    # before hashing so repeated validation produces identical revision hashes
    # and root blocker counts.
    from .findings import normalize_revision_findings
    body = normalize_revision_findings(body)

    content_hash = _stable_hash(body)
    prior_hash = _text(existing.get("content_hash"))
    same_content = bool(
        prior_hash
        and prior_hash == content_hash
        and _text(existing.get("architecture_revision_id")) == architecture_revision_id
    )
    prior_revision = int(existing.get("revision") or 0)
    revision = prior_revision if same_content and prior_revision else max(1, prior_revision + 1)
    revision_id = _text(existing.get("electrical_design_revision_id")) if same_content else f"{project_id}:electrical_design:{revision}:{content_hash[:12]}"
    parent_id = _text(existing.get("parent_electrical_design_revision_id")) if same_content else _text(existing.get("electrical_design_revision_id"))
    history = [dict(item) for item in _list(existing.get("revision_history")) if isinstance(item, Mapping)]
    history_entry = {
        "electrical_design_revision_id": revision_id,
        "revision": revision,
        "architecture_revision": architecture_revision,
        "architecture_revision_id": architecture_revision_id,
        "content_hash": content_hash,
        "readiness_percent": body["readiness_report"]["readiness_percent"],
        "status": _text(body.get("erc_status")) or "verification_required",
        "readiness_status": "ready" if body["readiness_report"]["open_obligations"] == 0 else "incomplete",
        "part_resolution_status": _text(body.get("part_resolution_status")),
        "terminal_resolution_status": _text(body.get("terminal_resolution_status")),
        "support_synthesis_status": _text(body.get("support_synthesis_status")),
        "support_ready": bool(body.get("support_ready")),
        "support_netlist_ready": bool(body.get("support_netlist_ready")),
        "semantic_netlist_status": _text(body.get("semantic_netlist_status")),
        "semantic_netlist_ready": bool(body.get("semantic_netlist_ready")),
        "wiring_ready": bool(body.get("wiring_ready")),
        "erc_status": _text(body.get("erc_status")),
        "complete_reviewable": bool(body.get("complete_reviewable")),
        "deterministic_gate_status": {
            _text(item.get("gate_id")): _text(item.get("status"))
            for item in _list(body.get("deterministic_gates")) if isinstance(item, Mapping)
        },
    }
    if not any(_text(item.get("electrical_design_revision_id")) == revision_id for item in history):
        history.append(history_entry)
    history = history[-50:]

    components = collect_realization_components(source)
    component_by_id = {_text(item.get("id")): item for item in components}
    interface_intents = [dict(item) for item in _list(body.get("interface_intents")) if isinstance(item, Mapping)]
    return {
        **body,
        "revision": revision,
        "electrical_design_revision_id": revision_id,
        "parent_electrical_design_revision_id": parent_id,
        "content_hash": content_hash,
        "status": history_entry["status"],
        "revision_history": history,
        "traceability": {
            "architecture_revision_id": architecture_revision_id,
            "architecture_component_ids": sorted(component_by_id),
            "architecture_interface_ids": sorted({_text(item.get("architecture_interface_id")) for item in interface_intents if _text(item.get("architecture_interface_id"))}),
            "requirement_ids": sorted({_text(req_id) for component in components for req_id in _list(component.get("requirement_ids")) if _text(req_id)}),
            "evidence_ids": sorted({_text(eid) for component in components for eid in _evidence_ids(component) if _text(eid)}),
        },
    }

def build_electrical_design_revision(
    source: Mapping[str, Any],
    *,
    existing_revision: Mapping[str, Any] | None = None,
    part_selection_overrides: Mapping[str, Mapping[str, Any]] | None = None,
    advance_downstream: bool = True,
) -> dict:
    """Build the current canonical electrical-realization revision.

    ``source`` may be a system model or an architecture compatibility
    projection.  Stable architecture IDs are retained throughout.  Missing
    supplier/pin/datasheet facts become realization obligations and never alter
    architecture structural-blocker semantics.
    """
    source = _mapping(source)
    existing = _mapping(existing_revision or source.get("electrical_design"))
    system_model = _mapping(source.get("system_model"))
    canonical = system_model or source
    project_id = _text(canonical.get("project_id") or source.get("project_id") or "project")
    architecture_revision = int(canonical.get("revision") or source.get("architecture_revision") or source.get("system_revision") or 1)
    architecture_revision_id = _text(canonical.get("system_revision_id") or source.get("system_revision_id")) or f"{project_id}:architecture_revision:{architecture_revision}"
    # A compact/stale frontend checkpoint must never contaminate a newly
    # generated architecture merely because both happen to use revision 1.
    # Reuse is permitted only when the immutable architecture revision identity
    # matches exactly.
    if existing and _text(existing.get("architecture_revision_id")) != architecture_revision_id:
        existing = {}

    components = collect_realization_components(source, part_selection_overrides=part_selection_overrides)
    interfaces = [dict(item) for item in _list(canonical.get("interfaces") or source.get("connections")) if isinstance(item, Mapping)]
    components.sort(key=lambda item: _text(item.get("id")))
    interfaces.sort(key=lambda item: _text(item.get("id")) or _stable_hash(item))

    implementation_roles: list[dict] = []
    selected_parts: list[dict] = []
    physical_terminals: list[dict] = []
    datasheet_facts: list[dict] = []
    requirements: list[dict] = []
    component_by_id = {_text(item.get("id")): item for item in components}

    for component in components:
        impl = classify_component(component, architecture_revision_id=architecture_revision_id)
        implementation_roles.append(impl)
        if not impl.get("included_in_electrical_realization"):
            continue
        part = _part_for_component(component, impl, architecture_revision_id)
        terminals = _terminals_from_component(component, architecture_revision_id)
        selected_parts.append(part)
        physical_terminals.extend(terminals)
        from .support_synthesis import datasheet_facts_from_selected_part
        datasheet_facts.extend(datasheet_facts_from_selected_part(
            part,
            architecture_revision_id=architecture_revision_id,
            requirement_ids=_unique(_list(component.get("requirement_ids"))),
        ))
        requirements.extend(_obligations_for_component(component, impl, part, terminals, architecture_revision_id))

    interface_intents, semantic_nets, interface_obligations = _interface_records(interfaces, architecture_revision_id)
    requirements.extend(interface_obligations)
    from .support_synthesis import merge_datasheet_facts
    datasheet_facts = merge_datasheet_facts(
        [dict(item) for item in _list(existing.get("datasheet_facts")) if isinstance(item, Mapping)],
        [dict(item) for item in _list(source.get("datasheet_facts")) if isinstance(item, Mapping)],
        datasheet_facts,
    )
    requirements = _merge_existing_statuses(requirements, existing)
    requirements.sort(key=lambda item: (_text(item.get("kind")), _text(item.get("subject_id")), _text(item.get("id"))))
    implementation_roles.sort(key=lambda item: _text(item.get("component_id")))
    selected_parts.sort(key=lambda item: _text(item.get("component_id")))
    physical_terminals.sort(key=lambda item: (_text(item.get("component_id")), _text(item.get("terminal"))))
    interface_intents.sort(key=lambda item: _text(item.get("architecture_interface_id")))
    semantic_nets.sort(key=lambda item: _text(item.get("id")))

    # Physical terminals named only by architecture connection endpoints are
    # proposals in InterfaceIntent, not a verified component pin catalog. Part
    # resolution and physical-terminal resolution are separate gates.
    findings = _findings_from_requirements(requirements, architecture_revision_id)
    part_resolution_status, parts_ready, part_resolution_summary = derive_part_resolution_status(selected_parts, implementation_roles)

    body = {
        "schema_version": ELECTRICAL_DESIGN_SCHEMA_VERSION,
        "project_id": project_id,
        "architecture_revision": architecture_revision,
        "architecture_revision_id": architecture_revision_id,
        "electrical_requirements": requirements,
        "interface_intents": interface_intents,
        "implementation_roles": implementation_roles,
        "selected_parts": selected_parts,
        "physical_terminals": physical_terminals,
        "datasheet_facts": datasheet_facts,
        "circuit_blocks": [],
        "circuit_components": [],
        "circuit_terminals": [],
        "calculation_records": [],
        "semantic_nets": semantic_nets,
        "findings": findings,
        "readiness_report": {},
        "part_resolution_status": part_resolution_status,
        "parts_ready": parts_ready,
        "schematic_parts_ready": bool(
            int(part_resolution_summary.get("required_component_count") or 0) > 0
            and int(part_resolution_summary.get("schematic_ready_component_count") or 0)
                >= int(part_resolution_summary.get("required_component_count") or 0)
        ),
        "terminal_resolution_status": TerminalResolutionStatus.TERMINALS_UNRESOLVED.value,
        "wiring_ready": False,
        "part_resolution_summary": part_resolution_summary,
        "compatibility_review_required": True,
        "compatibility_review_ready": False,
        "compatibility_review_status": "pending",
        "compatibility_review_summary": {"status": "pending", "ready": False, "deterministic": True, "overridable": False},
        "compatibility_repair_history": [],
        "terminal_resolution_summary": {},
        "support_synthesis_status": "support_unresolved",
        "support_ready": False,
        "support_netlist_ready": False,
        "support_synthesis_summary": {},
        "support_obligations": [],
        "semantic_netlist_status": "netlist_unresolved",
        "semantic_netlist_ready": False,
        "semantic_netlist_summary": {},
        "deterministic_gates": [],
        "erc_rule_results": [],
        "erc_status": "verification_required",
        "complete_reviewable": False,
        "electrical_analysis_summary": {},
    }

    if advance_downstream:
        # Compatibility construction may materialize all currently authoritative
        # downstream stages without provider/network work. The convergence
        # orchestrator disables this mode during part resolution so each stage
        # advances only on its own bounded iteration.
        from .compatibility import review_and_repair_compatibility
        # Direct full-build compatibility mode still uses the same production
        # deterministic review. Repairs are disabled here; the bounded recovery
        # orchestrator owns replacement/remap attempts.
        body = review_and_repair_compatibility(body, components=components, allow_repair=False)
        from .terminal_resolution import resolve_revision_terminals
        body = resolve_revision_terminals(
            body,
            components=components,
            allow_provider_resolution=False,
            # Compatibility construction intentionally materializes a draft from
            # every locally documented selected part. Production convergence uses
            # progressive eligibility and still requires canonical release gates.
            eligible_component_ids=[
                _text(item.get("component_id")) for item in selected_parts
                if isinstance(item, Mapping) and _text(item.get("component_id"))
            ],
        )
        body.pop("terminal_resolution_attempt", None)
        terminal_findings = [
            dict(item) for item in _list(body.get("findings"))
            if isinstance(item, Mapping) and _text(item.get("code")).startswith("PHYSICAL_TERMINAL.")
        ]
        from .support_synthesis import synthesize_circuit_blocks
        body = synthesize_circuit_blocks(body, components=components)
        support_findings = [
            dict(item) for item in _list(body.get("findings"))
            if isinstance(item, Mapping) and _text(item.get("code")).startswith("SUPPORT.")
        ]
        from .semantic_netlist import synthesize_semantic_netlist
        body = synthesize_semantic_netlist(body, components=components)
        # Re-run after terminals/support/netlist exist so terminal capability,
        # required support and connector/interface checks can close before ERC.
        body = review_and_repair_compatibility(body, components=components, allow_repair=False)
        semantic_findings = [
            dict(item) for item in _list(body.get("findings"))
            if isinstance(item, Mapping) and _text(item.get("code")).startswith("SEMANTIC_NETLIST.")
        ]
        compatibility_findings = [
            dict(item) for item in _list(body.get("findings"))
            if isinstance(item, Mapping) and _text(item.get("code")).startswith("COMPAT.")
        ]
        body["readiness_report"] = build_readiness_report(_list(body.get("electrical_requirements")))
        body["findings"] = _findings_from_requirements(_list(body.get("electrical_requirements")), architecture_revision_id) + terminal_findings + support_findings + semantic_findings + compatibility_findings

        # Deterministic ERC is downstream of exact parts, pin authority, support
        # synthesis, and SemanticNet compilation.  It never changes architecture
        # structural validity and an LLM may not override its gate results.
        from .analysis import analyze_electrical_design
        body = analyze_electrical_design(body)
    else:
        # Downstream stages are intentionally not executed here, but their
        # dependency state must still be explicit. Logical connectivity remains
        # visible as draft intent while physical SemanticNet authority is pending.
        body["support_synthesis_status"] = "support_pending_dependency"
        body["support_synthesis_summary"] = {
            "declared_prerequisites": ["selected_part", "physical_terminal_catalog"],
            "status": "pending_dependency",
        }
        body["semantic_netlist_status"] = "netlist_pending_dependency"
        body["semantic_netlist_summary"] = {
            "declared_prerequisites": ["selected_part", "physical_endpoints", "support_synthesis"],
            "status": "pending_dependency",
            "draft_intent_count": len(interface_intents),
        }
        body["semantic_netlist_drafts"] = [
            {
                "id": _stable_id("logical_net_intent", intent.get("architecture_interface_id") or intent.get("id")),
                "architecture_interface_id": _text(intent.get("architecture_interface_id") or intent.get("id")),
                "status": "pending_dependency",
                "physical": False,
                "protocol": _text(intent.get("protocol")),
                "source": deepcopy(_mapping(intent.get("source"))),
                "target": deepcopy(_mapping(intent.get("target"))),
                "missing_prerequisites": ["physical_endpoints", "support_synthesis"],
            }
            for intent in interface_intents
            if _text(intent.get("architecture_interface_id") or intent.get("id"))
        ]
        body["findings"].extend(
            {
                "id": _stable_id("finding", "semantic_netlist_pending", intent.get("architecture_interface_id") or intent.get("id")),
                "code": "SEMANTIC_NETLIST.PENDING_DEPENDENCY",
                "severity": "pending_dependency",
                "classification": "pending_dependency",
                "subject_type": "interface_intent",
                "subject_id": _text(intent.get("architecture_interface_id") or intent.get("id")),
                "message": "Physical SemanticNet compilation is pending until authoritative physical endpoints and required support synthesis are available.",
                "traceability": deepcopy(intent.get("traceability") or {}),
                "metadata": {"missing_prerequisites": ["physical_endpoints", "support_synthesis"]},
            }
            for intent in interface_intents
            if _text(intent.get("architecture_interface_id") or intent.get("id"))
        )
        body["erc_status"] = "pending"
        body["electrical_analysis_summary"] = {
            "declared_prerequisites": ["semantic_netlist"],
            "status": "pending",
        }
        body["readiness_report"] = build_readiness_report(_list(body.get("electrical_requirements")))
    return refresh_electrical_design_revision(
        body,
        source=source,
        existing_revision=existing,
    )



__all__ = [
    "ELECTRICAL_DESIGN_SCHEMA_VERSION",
    "build_electrical_design_revision",
    "classify_component",
    "collect_realization_components",
    "derive_part_resolution_status",
    "refresh_electrical_design_revision",
]
