"""Architecture/BOM physical implementation identity invariants.

One architecture component may describe many *functions*, but one concrete
implementation identity may name at most one physical commercial item.  This
module detects composite identity prose (for example, one exact MPN followed by
"plus" a second generic device role) and performs a conservative deterministic
split only when the existing graph makes the second role unambiguous.

The split never invents the second device's manufacturer or MPN.  It creates a
separate unresolved functional component/BOM row and rewires only relationships
whose endpoint semantics already identify that role.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Iterable, Mapping, MutableMapping, Sequence

from product_identity import normalize_part_identity, resolve_part_identity
from hardware_knowledge.adapters import part_identity_to_legacy
from hardware_knowledge.models import PartIdentity


COMPOSITE_RULE_ID = "ARCHITECTURE.COMPOSITE_IMPLEMENTATION_IDENTITY"

_IDENTITY_FIELDS = (
    "exact_part",
    "mpn",
    "manufacturer_part_number",
    "model",
    "model_number",
    "part_number",
    "product",
    "product_name",
)

# Deliberately requires whitespace around '+' so ordinary product spelling such
# as C++, Sensor+, USB-C PD+ and similar names is not treated as a separator.
_SEPARATOR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("plus", re.compile(r"\s+plus\s+", re.IGNORECASE)),
    ("plus_symbol", re.compile(r"\s+\+\s+")),
    (
        "with_separate",
        re.compile(
            r"\s+with\s+(?=(?:an?\s+)?(?:external|separate|additional|dedicated|off[- ]board)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "and_separate",
        re.compile(
            r"\s+and\s+(?=(?:an?\s+)?(?:external|separate|additional|dedicated|off[- ]board)\b)",
            re.IGNORECASE,
        ),
    ),
)

# Generic commercial/functional roles.  These are intentionally broad across
# semiconductors, modules, sensors, connectors, boards, and electromechanical
# hardware.  A role noun is necessary but not sufficient for a split.
_ROLE_TERMS = {
    "adc", "amplifier", "antenna", "bms", "board", "buffer", "charger",
    "comparator", "connector", "controller", "converter", "dac", "diode",
    "driver", "eeprom", "encoder", "filter", "flash", "fpga", "fuse",
    "gateway", "isolator", "inductor", "interface", "level shifter", "memory",
    "microcontroller", "module", "monitor", "mosfet", "multiplexer", "oscillator",
    "processor", "receiver", "regulator", "relay", "resistor", "sensor", "soc",
    "supervisor", "switch", "timer", "transceiver", "transformer", "translator",
    "transmitter", "watchdog", "crystal", "op amp", "op-amp", "power supply",
    "load switch", "reset supervisor", "voltage supervisor", "current sensor",
    "temperature sensor", "motor driver", "gate driver", "protection device",
}

_ROLE_CATEGORY_HINTS: tuple[tuple[re.Pattern[str], tuple[str, str]], ...] = (
    (re.compile(r"\b(?:regulator|converter|charger|power supply|load switch|bms)\b", re.I), ("Regulator", "power")),
    (re.compile(r"\b(?:sensor|monitor|encoder|adc)\b", re.I), ("Sensor", "sensor")),
    (re.compile(r"\b(?:driver|relay|mosfet|switch)\b", re.I), ("Driver", "actuator")),
    (re.compile(r"\b(?:connector|receptacle|header)\b", re.I), ("Connector", "communication")),
    (re.compile(r"\b(?:transceiver|receiver|transmitter|gateway|antenna)\b", re.I), ("Communication", "communication")),
    (re.compile(r"\b(?:microcontroller|controller|processor|fpga|soc)\b", re.I), ("Controller", "compute")),
    (re.compile(r"\b(?:memory|flash|eeprom)\b", re.I), ("Other", "compute")),
    (re.compile(r"\b(?:supervisor|watchdog|timer|oscillator|crystal|comparator|amplifier|buffer|isolator|translator|level shifter)\b", re.I), ("Other", "compute")),
    (re.compile(r"\b(?:diode|resistor|capacitor|inductor|fuse|filter|transformer)\b", re.I), ("Passive", "other")),
)

_STOPWORDS = {
    "a", "an", "the", "and", "plus", "with", "external", "separate", "additional",
    "dedicated", "off", "board", "compatible", "compatibility", "device", "component",
    "part", "hardware", "required", "management", "rail", "open", "drain", "for", "to",
    "of", "on", "in", "by", "from", "using", "use", "implementation",
}

_SPEC_UNITS = {
    "v", "mv", "kv", "a", "ma", "ua", "w", "mw", "kw", "mah", "ah", "wh",
    "hz", "khz", "mhz", "ghz", "rpm", "mm", "cm", "db", "ohm", "kohm", "c",
}


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _slug(value: Any, fallback: str = "item") -> str:
    token = re.sub(r"[^a-z0-9]+", "_", _text(value).casefold()).strip("_")
    return token or fallback


def _list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _unique_id(base: str, existing: set[str]) -> str:
    candidate = _slug(base)
    if candidate not in existing:
        existing.add(candidate)
        return candidate
    index = 2
    while f"{candidate}_{index}" in existing:
        index += 1
    candidate = f"{candidate}_{index}"
    existing.add(candidate)
    return candidate


def _looks_like_orderable_code(value: Any) -> bool:
    text = _text(value)
    if not text or " " in text or len(text) < 4 or len(text) > 64:
        return False
    compact = re.sub(r"[^A-Za-z0-9]", "", text)
    if not (re.search(r"[A-Za-z]", compact) and re.search(r"\d", compact)):
        return False
    lowered = compact.casefold()
    if re.fullmatch(r"\d+(?:\d+)?(?:" + "|".join(sorted(_SPEC_UNITS, key=len, reverse=True)) + r")", lowered):
        return False
    return True


def _contains_orderable_code(text: str) -> bool:
    for raw in re.findall(r"[A-Za-z0-9][A-Za-z0-9._/#\-]{2,63}", _text(text)):
        token = raw.strip(".,;:()[]{}")
        if _looks_like_orderable_code(token):
            return True
    return False


def _role_terms(text: str) -> list[str]:
    normalized = _text(text).casefold()
    matched = [term for term in sorted(_ROLE_TERMS, key=len, reverse=True) if re.search(rf"\b{re.escape(term)}\b", normalized)]
    return matched


def _strip_secondary_prefix(text: str) -> str:
    return re.sub(
        r"^(?:an?\s+)?(?:external|separate|additional|dedicated|off[- ]board)\s+",
        "",
        _text(text),
        flags=re.IGNORECASE,
    ).strip()


def _split_identity_text(value: str) -> dict[str, Any]:
    text = _text(value)
    if not text:
        return {}
    for separator, pattern in _SEPARATOR_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        left = _text(text[: match.start()])
        right = _strip_secondary_prefix(text[match.end() :])
        if not left or not right:
            continue
        roles = _role_terms(right)
        if not roles:
            continue
        # A second orderable code is a two-product bundle, not the bounded
        # "exact product + generic unresolved role" case that can be split
        # without selecting or deleting a commercial identity.
        if _contains_orderable_code(right):
            return {
                "composite": True,
                "separator": separator,
                "exact_segment": left,
                "secondary_description": right,
                "secondary_role_terms": roles,
                "split_safe": False,
                "reason": "multiple_concrete_product_identities",
            }
        return {
            "composite": True,
            "separator": separator,
            "exact_segment": left,
            "secondary_description": right,
            "secondary_role_terms": roles,
            "split_safe": True,
            "reason": "exact_product_plus_generic_hardware_role",
        }
    return {}


def _verified_single_product_integration(record: Mapping[str, Any]) -> bool:
    # Model-authored booleans are not sufficient authority to collapse two
    # apparent physical roles into one product. Integration must be backed by
    # a verified manufacturer-authority evidence record (or equivalent typed
    # integration_evidence object).
    evidence_records: list[Any] = []
    integration_evidence = record.get("integration_evidence")
    if isinstance(integration_evidence, Mapping):
        evidence_records.append(integration_evidence)
    for container in (record, record.get("evidence") if isinstance(record.get("evidence"), Mapping) else {}):
        if not isinstance(container, Mapping):
            continue
        evidence_records.extend(_list(container.get("evidence_records")))
    for raw in evidence_records:
        if not isinstance(raw, Mapping):
            continue
        authority = _text(raw.get("authority")).casefold()
        verified = raw.get("verified") is True or raw.get("verified_domain") is True or _text(raw.get("status")).casefold() in {
            "verified", "document_supported", "datasheet_verified", "manufacturer_verified",
        }
        integrated = any(raw.get(key) is True for key in (
            "single_physical_product", "integrated_functions", "integrated_functions_verified"
        ))
        if authority == "manufacturer" and verified and integrated:
            return True
    return False


def architecture_part_identity(record: Mapping[str, Any]) -> PartIdentity | None:
    """Return only a mandatory architecture implementation identity.

    New architecture requirement contracts may retain ``exact_part`` and even
    legacy identity projections for compatibility while declaring that the
    value is merely preferred. Those fields must not be reinterpreted here as
    a mandatory physical selection. Preferred identities travel through
    ``component_requirement.preferred_candidates`` instead.
    """
    contract = record.get("component_requirement") if isinstance(record.get("component_requirement"), Mapping) else {}
    policy = _text(contract.get("selection_policy") or record.get("selection_policy")).upper().replace("-", "_").replace(" ", "_")
    if policy in {"REQUIREMENT_ONLY", "PREFERRED_WITH_FALLBACK", "PREFERRED", "REFERENCE_PREFERRED", "OPEN"} and not (
        record.get("user_locked_identity") is True or record.get("identity_locked") is True
    ):
        return None
    search_query = _text(record.get("part_search_query"))
    concrete_identity = any(_text(record.get(key)) for key in (
        "exact_part", "exact_product", "product", "product_name", "mpn",
        "manufacturer_part_number", "manufacturer_product_number", "part_number",
        "product_code", "model", "model_number", "orderable_variant", "ordering_code",
        "catalog_sku", "product_family", "variant_attributes",
    ))
    if search_query and not concrete_identity:
        return None
    display = _text(record.get("exact_part") or record.get("product") or record.get("product_name") or record.get("name"))
    return resolve_part_identity(record, display_query=display, allow_display_proposal=True)


def normalize_architecture_identity(record: Mapping[str, Any]) -> dict[str, Any]:
    """Compatibility dict view over :func:`architecture_part_identity`."""
    search_query = _text(record.get("part_search_query"))
    identity = architecture_part_identity(record)
    if identity is None:
        return {
            "manufacturer": _text(record.get("manufacturer")),
            "canonical_manufacturer": _text(record.get("manufacturer")),
            "exact_product": "",
            "mpn": "",
            "manufacturer_product_number": "",
            "model": "",
            "product_family": _text(record.get("product_family")),
            "variant_attributes": deepcopy(_mapping(record.get("variant_attributes"))),
            "package_variant": _text(record.get("package_variant") or record.get("package")),
            "orderable_variant": "",
            "ordering_code": "",
            "catalog_sku": "",
            "identity_mode": "",
            "identity_binding_status": "UNANCHORED",
            "identity_authority": "UNKNOWN",
            "identity_aliases": [],
            "identity_evidence_refs": [],
            "display_description": _text(record.get("display_description") or record.get("description") or record.get("name") or search_query),
        }

    output = normalize_part_identity(record, display_query=identity.display_name)
    typed_legacy = part_identity_to_legacy(identity)
    output.update(typed_legacy)
    output["exact_product"] = _text(typed_legacy.get("exact_part") or identity.display_name or identity.exact_identifier)
    output["model"] = _text(record.get("model") or record.get("model_number"))
    return output


def analyze_implementation_identity(record: Mapping[str, Any]) -> dict[str, Any]:
    """Analyze one material/component identity for a composite physical item."""
    if not isinstance(record, Mapping):
        return {"composite": False}
    contract = record.get("component_requirement") if isinstance(record.get("component_requirement"), Mapping) else {}
    policy = _text(contract.get("selection_policy") or record.get("selection_policy")).upper().replace("-", "_").replace(" ", "_")
    if policy in {"REQUIREMENT_ONLY", "PREFERRED_WITH_FALLBACK", "PREFERRED", "REFERENCE_PREFERRED", "OPEN"} and not (
        record.get("user_locked_identity") is True or record.get("identity_locked") is True
    ):
        # On the requirement-first boundary, legacy exact_part text is only a
        # display/reference projection. A multi-device requirement such as a
        # protection network is not a malformed *commercial identity* because
        # no exact commercial identity has been asserted yet.
        return {
            "composite": False,
            "reason": "requirement_contract_not_exact_identity",
            "normalized_identity": normalize_architecture_identity(record),
        }
    if _verified_single_product_integration(record):
        return {
            "composite": False,
            "integrated_verified": True,
            "reason": "manufacturer_or_structured_integration_evidence",
            "normalized_identity": normalize_architecture_identity(record),
        }

    for field in _IDENTITY_FIELDS:
        raw = _text(record.get(field))
        if not raw:
            continue
        split = _split_identity_text(raw)
        if not split.get("composite"):
            continue
        exact_segment = _text(split.get("exact_segment"))
        # The deterministic split requires one preserved exact commercial
        # identity.  If the left side cannot be tied to an MPN/model-like code,
        # the validator still blocks release but repair escalates rather than
        # guessing which words are the product identity.
        typed_exact_identity = resolve_part_identity(
            {**deepcopy(dict(record)), field: exact_segment, "exact_part": exact_segment},
            display_query=exact_segment,
            allow_display_proposal=True,
        )
        exact_identity = (
            normalize_part_identity(
                {**deepcopy(dict(record)), field: exact_segment, "exact_part": exact_segment},
                display_query=exact_segment,
            )
            if typed_exact_identity is not None
            else {}
        )
        exact_code = _text(
            exact_identity.get("mpn")
            or exact_identity.get("manufacturer_product_number")
            or exact_identity.get("ordering_code")
            or exact_identity.get("model")
            or exact_identity.get("orderable_variant")
        )
        explicit_code = _text(record.get("mpn") or record.get("manufacturer_part_number") or record.get("part_number") or record.get("model"))
        exact_code_proven = bool(
            (exact_code and _looks_like_orderable_code(exact_code))
            or (explicit_code and explicit_code.casefold() in exact_segment.casefold() and _looks_like_orderable_code(explicit_code))
        )
        split_safe = bool(split.get("split_safe") and exact_code_proven)
        return {
            **split,
            "field": field,
            "raw_value": raw,
            "split_safe": split_safe,
            "reason": split.get("reason") if split_safe else (
                split.get("reason") if split.get("reason") == "multiple_concrete_product_identities"
                else "exact_product_identity_not_proven"
            ),
            "normalized_identity": exact_identity,
            "exact_code": exact_code,
            "secondary_role": _text(split.get("secondary_description")),
        }
    return {
        "composite": False,
        "normalized_identity": normalize_architecture_identity(record),
    }


def _record_identity(record: Mapping[str, Any]) -> str:
    return _text(
        record.get("id")
        or record.get("canonical_bom_item_id")
        or record.get("component_id")
        or record.get("name")
        or record.get("label")
    )


def find_composite_implementation_identities(architecture: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return one canonical finding per composite physical implementation."""
    if not isinstance(architecture, Mapping):
        return []
    materials = [item for item in architecture.get("materials") or architecture.get("bom_items") or [] if isinstance(item, Mapping)]
    components = [item for item in architecture.get("components") or [] if isinstance(item, Mapping)]
    findings: list[dict[str, Any]] = []
    composite_material_ids: set[str] = set()
    composite_material_signatures: set[str] = set()

    for material in materials:
        analysis = analyze_implementation_identity(material)
        if not analysis.get("composite"):
            continue
        subject_id = _record_identity(material) or "material"
        composite_material_ids.add(subject_id)
        composite_material_signatures.add(_text(analysis.get("raw_value")).casefold())
        findings.append({
            "rule_id": COMPOSITE_RULE_ID,
            "code": COMPOSITE_RULE_ID,
            "subject_type": "material",
            "subject_id": subject_id,
            "message": f"BOM item {subject_id} contains more than one physical implementation identity in one exact-part field.",
            "analysis": analysis,
        })

    for component in components:
        linked_ids = {
            _text(component.get(key))
            for key in ("canonical_bom_item_id", "bom_part_id", "part_id", "_source_material_id")
            if _text(component.get(key))
        }
        analysis = analyze_implementation_identity(component)
        if not analysis.get("composite"):
            continue
        # When the component simply mirrors an already-flagged BOM identity,
        # keep one root cause at the physical BOM boundary.
        if linked_ids & composite_material_ids or _text(analysis.get("raw_value")).casefold() in composite_material_signatures:
            continue
        subject_id = _record_identity(component) or "component"
        findings.append({
            "rule_id": COMPOSITE_RULE_ID,
            "code": COMPOSITE_RULE_ID,
            "subject_type": "component",
            "subject_id": subject_id,
            "message": f"Component {subject_id} contains more than one physical implementation identity in one exact-part field.",
            "analysis": analysis,
        })
    return findings


def _secondary_keywords(role: str) -> set[str]:
    words = set(re.findall(r"[a-z][a-z0-9_-]{2,}", _text(role).casefold()))
    terms = set()
    for term in _role_terms(role):
        terms.update(re.findall(r"[a-z][a-z0-9_-]{2,}", term.casefold()))
    distinctive = {word for word in words if word not in _STOPWORDS and len(word) >= 4}
    return distinctive | terms


def _primary_keywords(component: Mapping[str, Any], secondary: str) -> set[str]:
    text = " ".join(_text(component.get(key)) for key in ("role", "description", "label", "name"))
    for token in _secondary_keywords(secondary):
        text = re.sub(rf"\b{re.escape(token)}\b", " ", text, flags=re.I)
    return {
        word for word in re.findall(r"[a-z][a-z0-9_-]{3,}", text.casefold())
        if word not in _STOPWORDS
    }


def _semantic_match_text(value: Any) -> str:
    # Architecture identifiers commonly use underscores and hyphens. Regex
    # word-boundary matching treats '_' as a word character, so normalize
    # separators before role matching (for example
    # supervisor_to_controller_reset -> supervisor to controller reset).
    text = _text(value).casefold()
    text = re.sub(r"[_\-/]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _relationship_text(connection: Mapping[str, Any]) -> str:
    values: list[str] = []
    for key in (
        "id", "label", "interface", "wire", "description", "from_pin", "to_pin",
        "source_pin", "target_pin", "from_interface", "to_interface",
        "source_interface_id", "target_interface_id", "from_interface_id", "to_interface_id",
        "protocol", "signal_role", "wire_role", "relationship_type", "classification",
    ):
        values.append(_semantic_match_text(connection.get(key)))
    return " ".join(value for value in values if value)


def _endpoint_semantic_text(connection: Mapping[str, Any], component: Mapping[str, Any]) -> str:
    component_id = _record_identity(component)
    if not component_id:
        return ""
    source_side = component_id in {
        _text(connection.get("from")),
        _text(connection.get("source_component_id")),
        _text(connection.get("from_component_id")),
    }
    target_side = component_id in {
        _text(connection.get("to")),
        _text(connection.get("target_component_id")),
        _text(connection.get("to_component_id")),
    }
    interface_ids: set[str] = set()
    pin_values: list[str] = []
    if source_side:
        interface_ids.update(
            _text(connection.get(key))
            for key in ("from_interface_id", "source_interface_id")
            if _text(connection.get(key))
        )
        pin_values.extend([_text(connection.get("from_pin")), _text(connection.get("source_pin"))])
    if target_side:
        interface_ids.update(
            _text(connection.get(key))
            for key in ("to_interface_id", "target_interface_id")
            if _text(connection.get(key))
        )
        pin_values.extend([_text(connection.get("to_pin")), _text(connection.get("target_pin"))])

    values: list[str] = [*pin_values]
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, Mapping):
            continue
        interface_id = _text(interface.get("id"))
        if interface_ids and interface_id not in interface_ids:
            continue
        if not interface_ids and not any(
            _text(interface.get("pin")) == pin or _text(interface.get("name")) == pin
            for pin in pin_values if pin
        ):
            continue
        # Do not include the interface ID here. Legacy IDs often embed the
        # original composite component name (for example supervisor_wdi),
        # which is naming provenance rather than endpoint function and can
        # misroute a watchdog input to a reset-supervisor split.
        for key in (
            "name", "pin", "interface_role", "kind", "interface_kind",
            "protocol", "direction", "signal_role",
        ):
            values.append(_text(interface.get(key)))
        values.extend(_text(value) for value in _list(interface.get("signal_roles")))
    return " ".join(_semantic_match_text(value) for value in values if _text(value))


def _connection_belongs_to_secondary(connection: Mapping[str, Any], component: Mapping[str, Any], secondary: str) -> bool:
    # Prefer structured endpoint semantics, then fall back to normalized
    # relationship text. This keeps the repair conservative while allowing
    # typed roles such as open_drain_reset_output to prove which half of a
    # composite identity owns an existing relationship.
    endpoint_text = _endpoint_semantic_text(connection, component)
    relationship_text = _relationship_text(connection)
    secondary_words = {_semantic_match_text(word) for word in _secondary_keywords(secondary)}
    secondary_words = {word for word in secondary_words if word}
    if not secondary_words:
        return False
    role_nouns = {
        _semantic_match_text(token) for term in _role_terms(secondary)
        for token in re.findall(r"[a-z][a-z0-9_-]{2,}", term.casefold())
        if _semantic_match_text(token)
    }

    # Typed endpoint semantics outrank prose and identifier names. If the
    # endpoint says watchdog_input, it must stay with the watchdog even when
    # the legacy connection ID contains the word "supervisor". Conversely,
    # open_drain_reset_output is sufficient proof for the reset-supervisor half.
    if endpoint_text:
        endpoint_secondary = {
            word for word in secondary_words
            if re.search(rf"\b{re.escape(word)}\b", endpoint_text)
        }
        if endpoint_secondary & role_nouns:
            return True
        endpoint_roles = _role_terms(endpoint_text)
        endpoint_is_authoritative = not any(
            marker in endpoint_text
            for marker in ("unknown", "unspecified", "inferred")
        )
        if endpoint_roles and endpoint_is_authoritative:
            return False

    matched_secondary = {
        word for word in secondary_words
        if re.search(rf"\b{re.escape(word)}\b", relationship_text)
    }
    if not matched_secondary:
        return False
    primary_words = {_semantic_match_text(word) for word in _primary_keywords(component, secondary)}
    primary_words = {word for word in primary_words if word}
    matched_primary = {
        word for word in primary_words
        if re.search(rf"\b{re.escape(word)}\b", relationship_text)
    }
    # A named secondary role noun in the normalized relationship is strong
    # enough on its own when the endpoint contract did not identify another
    # function. Otherwise require secondary evidence to dominate primary prose.
    return bool(matched_secondary & role_nouns) or len(matched_secondary) > len(matched_primary)


def _infer_category_layer(role: str) -> tuple[str, str]:
    for pattern, value in _ROLE_CATEGORY_HINTS:
        if pattern.search(role):
            return value
    return "Other", "other"


def _infer_unresolved_implementation_class(role: str) -> str:
    """Preserve obvious physical class when a composite identity is split.

    The deterministic split deliberately does not invent a product identity,
    but it *can* retain unambiguous physical ontology already stated by the
    role.  Otherwise semiconductor roles such as ``reset supervisor`` fall
    through the electrical classifier's conservative module default and later
    reject perfectly valid bare-IC product candidates.
    """
    text = _text(role)
    if re.search(
        r"\b(?:reset supervisor|voltage supervisor|watchdog|timer|comparator|"
        r"regulator|ldo|buck|boost|adc|dac|op[- ]?amp|transceiver|translator|"
        r"isolator|level shifter|gate driver|load switch|current monitor)\b",
        text,
        re.I,
    ):
        return "bare_ic"
    if re.search(
        r"\b(?:diode|fuse|tvs|transient voltage suppressor|resistor|capacitor|"
        r"inductor|mosfet|transistor|thermistor|crystal)\b",
        text,
        re.I,
    ):
        return "discrete_component"
    if re.search(r"\b(?:connector|header|receptacle|terminal block|socket)\b", text, re.I):
        return "connector"
    return ""


def _copy_traceability(record: Mapping[str, Any]) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for key in ("requirement_ids", "obligation_ids", "decision_ids", "traceability_paths"):
        if key in record:
            output[key] = deepcopy(record.get(key))
    return output


def _remove_secondary_role_from_text(value: Any, secondary: str) -> str:
    text = _text(value)
    if not text or not secondary:
        return text
    secondary_terms = _role_terms(secondary)
    if not secondary_terms:
        return text
    # Only shorten descriptive fields at an explicit conjunction boundary; do
    # not delete arbitrary words that happen to overlap a role term.
    for pattern in (
        re.compile(r"\s+(?:plus|\+)\s+", re.I),
        re.compile(r"\s+and\s+", re.I),
        re.compile(r"\s+with\s+", re.I),
    ):
        match = pattern.search(text)
        if not match:
            continue
        right = _strip_secondary_prefix(text[match.end():])
        if any(re.search(rf"\b{re.escape(term)}\b", right, re.I) for term in secondary_terms):
            left = _text(text[:match.start()])
            if left:
                return left
    return text


def _apply_exact_identity(record: MutableMapping[str, Any], analysis: Mapping[str, Any]) -> None:
    exact = _text(analysis.get("exact_segment"))
    identity = normalize_part_identity(
        {**deepcopy(dict(record)), "exact_part": exact},
        display_query=exact,
    )
    record["exact_part"] = exact
    if identity.get("manufacturer"):
        record["manufacturer"] = identity["manufacturer"]
    if identity.get("mpn"):
        record["mpn"] = identity["mpn"]
        if "manufacturer_part_number" in record:
            record["manufacturer_part_number"] = identity["mpn"]
        if "part_number" in record and _text(record.get("part_number")) == _text(analysis.get("raw_value")):
            record["part_number"] = identity["mpn"]
    if "model" in record and _text(record.get("model")) == _text(analysis.get("raw_value")):
        record["model"] = _text(identity.get("model") or identity.get("mpn"))
    if "model_number" in record and _text(record.get("model_number")) == _text(analysis.get("raw_value")):
        record["model_number"] = _text(identity.get("model") or identity.get("mpn"))
    if "product" in record and _text(record.get("product")) == _text(analysis.get("raw_value")):
        record["product"] = _text(identity.get("exact_product") or exact)
    if "product_name" in record and _text(record.get("product_name")) == _text(analysis.get("raw_value")):
        record["product_name"] = exact
    secondary = _text(analysis.get("secondary_role") or analysis.get("secondary_description"))
    for descriptive_field in ("name", "label", "role", "description", "function"):
        if descriptive_field in record:
            record[descriptive_field] = _remove_secondary_role_from_text(record.get(descriptive_field), secondary)
    record["normalized_identity"] = identity
    record["implementation_identity_status"] = "single_physical_implementation"
    record["composite_identity_repaired"] = True


def _make_unresolved_material(
    source: Mapping[str, Any],
    *,
    material_id: str,
    role: str,
    provenance: Mapping[str, Any],
) -> dict[str, Any]:
    category, _ = _infer_category_layer(role)
    quantity = source.get("quantity") if source.get("quantity") not in (None, "") else 1
    implementation_class = _infer_unresolved_implementation_class(role)
    record = {
        "id": material_id,
        "canonical_bom_item_id": material_id,
        "physical_identity_id": material_id,
        "name": role,
        "category": category,
        "quantity": quantity,
        "bom_quantity": source.get("bom_quantity") if source.get("bom_quantity") not in (None, "") else quantity,
        "required": source.get("required") is not False,
        "exact_part": "",
        "manufacturer": "",
        "mpn": "",
        "model": "",
        "part_number": "",
        "product": "",
        "why": f"Separate required {role} function split from a composite implementation identity; exact implementation remains unresolved.",
        "notes": "Select and verify one physical implementation during Electrical Realization; no exact part was invented by architecture repair.",
        "selected_status": "uncertain",
        "verification_status": "unverified",
        "provisional_selection": True,
        "implementation_unresolved": True,
        "implementation_identity_status": "unresolved",
        **({"implementation_class": implementation_class, "implementation_level": implementation_class} if implementation_class else {}),
        "normalized_identity": {
            "manufacturer": "",
            "exact_product": "",
            "mpn": "",
            "model": "",
            "product_family": "",
            "package_variant": "",
            "orderable_variant": "",
            "implementation_level": "",
            "user_locked_identity": False,
            "display_description": role,
            "family_relationship": {},
        },
        "uncertainty": [{
            "field": "implementation_identity",
            "issue": f"Exact physical implementation for {role} is unresolved after deterministic composite-identity split.",
            "evidence": _text(provenance.get("raw_value"))[:240],
        }],
        "evidence_ids": [],
        "evidence": [],
        "composite_identity_split": deepcopy(dict(provenance)),
        **_copy_traceability(source),
    }
    return record


def _make_unresolved_component(
    source: Mapping[str, Any],
    *,
    component_id: str,
    material_id: str,
    role: str,
    provenance: Mapping[str, Any],
) -> dict[str, Any]:
    category, layer = _infer_category_layer(role)
    implementation_class = _infer_unresolved_implementation_class(role)
    quantity = source.get("quantity") if source.get("quantity") not in (None, "") else 1
    return {
        "id": component_id,
        "label": role,
        "name": role,
        "type": category,
        "category": category,
        "layer": layer,
        "role": role,
        "description": f"Separate {role} function; exact implementation unresolved.",
        "part_id": material_id,
        "bom_part_id": material_id,
        "canonical_bom_item_id": material_id,
        "_source_material_id": material_id,
        "exact_part": "",
        "manufacturer": "",
        "mpn": "",
        "model": "",
        "part_number": "",
        "product": "",
        "quantity": quantity,
        "bom_quantity": source.get("bom_quantity") if source.get("bom_quantity") not in (None, "") else quantity,
        "active_quantity": source.get("active_quantity") if source.get("active_quantity") not in (None, "") else quantity,
        "required": source.get("required") is not False,
        "selected_status": "uncertain",
        "verification_status": "unverified",
        "provisional_selection": True,
        "implementation_unresolved": True,
        "implementation_identity_status": "unresolved",
        **({"implementation_class": implementation_class, "implementation_level": implementation_class} if implementation_class else {}),
        "interfaces": [],
        "typed_interfaces": [],
        "pins": [],
        "uncertainty": [{
            "field": "implementation_identity",
            "issue": f"Select one exact physical {role} implementation during Electrical Realization.",
            "evidence": _text(provenance.get("raw_value"))[:240],
        }],
        "normalized_identity": {
            "manufacturer": "",
            "exact_product": "",
            "mpn": "",
            "model": "",
            "product_family": "",
            "package_variant": "",
            "orderable_variant": "",
            "implementation_level": "",
            "user_locked_identity": False,
            "display_description": role,
            "family_relationship": {},
        },
        "composite_identity_split": deepcopy(dict(provenance)),
        **_copy_traceability(source),
    }


def _interface_ids(component: Mapping[str, Any]) -> set[str]:
    return {
        _text(interface.get("id"))
        for interface in component.get("typed_interfaces") or []
        if isinstance(interface, Mapping) and _text(interface.get("id"))
    }


def _rewire_secondary_relationships(
    components: list[dict[str, Any]],
    connections: list[dict[str, Any]],
    *,
    source_component: dict[str, Any],
    new_component: dict[str, Any],
    role: str,
) -> int:
    source_id = _text(source_component.get("id"))
    new_id = _text(new_component.get("id"))
    if not source_id or not new_id:
        return 0
    moved: list[tuple[dict[str, Any], str]] = []
    for connection in connections:
        if not isinstance(connection, MutableMapping):
            continue
        endpoint = ""
        if _text(connection.get("from")) == source_id or _text(connection.get("source_component_id")) == source_id:
            endpoint = "source"
        elif _text(connection.get("to")) == source_id or _text(connection.get("target_component_id")) == source_id:
            endpoint = "target"
        if not endpoint or not _connection_belongs_to_secondary(connection, source_component, role):
            continue
        moved.append((connection, endpoint))

    if not moved:
        return 0

    source_interfaces = [deepcopy(dict(item)) for item in source_component.get("typed_interfaces") or [] if isinstance(item, Mapping)]
    interface_by_id = {_text(item.get("id")): item for item in source_interfaces if _text(item.get("id"))}
    used_new_ids: set[str] = set()
    new_interfaces: list[dict[str, Any]] = []
    moved_source_interface_ids: set[str] = set()

    for connection, endpoint in moved:
        if endpoint == "source":
            connection["from"] = new_id
            if "source_component_id" in connection:
                connection["source_component_id"] = new_id
            if "from_component_id" in connection:
                connection["from_component_id"] = new_id
            interface_keys = ("from_interface_id", "source_interface_id")
        else:
            connection["to"] = new_id
            if "target_component_id" in connection:
                connection["target_component_id"] = new_id
            if "to_component_id" in connection:
                connection["to_component_id"] = new_id
            interface_keys = ("to_interface_id", "target_interface_id")

        old_interface_id = next((_text(connection.get(key)) for key in interface_keys if _text(connection.get(key))), "")
        old_interface = interface_by_id.get(old_interface_id)
        if old_interface:
            new_interface_id = _unique_id(f"{new_id}_{old_interface_id}", used_new_ids)
            copied = deepcopy(old_interface)
            copied["id"] = new_interface_id
            copied["component_id"] = new_id
            copied.setdefault("source_of_truth", old_interface.get("source_of_truth") or "composite_identity_split")
            copied["composite_identity_split_from_interface_id"] = old_interface_id
            new_interfaces.append(copied)
            moved_source_interface_ids.add(old_interface_id)
            for key in interface_keys:
                if _text(connection.get(key)) == old_interface_id:
                    connection[key] = new_interface_id
        connection.setdefault("repair_provenance", [])
        provenance = connection["repair_provenance"] if isinstance(connection["repair_provenance"], list) else []
        provenance.append({
            "rule": "REPAIR.SPLIT_COMPOSITE_IMPLEMENTATION_IDENTITY",
            "from_component_id": source_id,
            "to_component_id": new_id,
            "functional_role": role,
        })
        connection["repair_provenance"] = provenance

    # Remove a moved interface from the original only when no remaining
    # relationship still references it. This prevents deterministic repair from
    # breaking a shared physical interface contract.
    remaining_refs = {
        _text(connection.get(key))
        for connection in connections
        for key in ("from_interface_id", "source_interface_id", "to_interface_id", "target_interface_id")
        if _text(connection.get(key))
    }
    source_component["typed_interfaces"] = [
        item for item in source_interfaces
        if _text(item.get("id")) not in moved_source_interface_ids or _text(item.get("id")) in remaining_refs
    ]
    new_component["typed_interfaces"] = new_interfaces
    new_component["interfaces"] = [_text(item.get("name") or item.get("id")) for item in new_interfaces if _text(item.get("name") or item.get("id"))]
    new_component["pins"] = [_text(item.get("pin")) for item in new_interfaces if _text(item.get("pin"))]
    return len(moved)


def _components_for_material(components: Sequence[dict[str, Any]], material_id: str) -> list[dict[str, Any]]:
    output = []
    for component in components:
        refs = {
            _text(component.get(key))
            for key in ("canonical_bom_item_id", "bom_part_id", "part_id", "_source_material_id")
            if _text(component.get(key))
        }
        if material_id in refs:
            output.append(component)
    return output


def _split_one_material(
    architecture: dict[str, Any],
    material: dict[str, Any],
    analysis: Mapping[str, Any],
) -> tuple[bool, str]:
    materials = [dict(item) for item in architecture.get("materials") or architecture.get("bom_items") or [] if isinstance(item, Mapping)]
    components = [dict(item) for item in architecture.get("components") or [] if isinstance(item, Mapping)]
    had_connections = "connections" in architecture
    had_electrical_connections = "electrical_connections" in architecture
    connections = [dict(item) for item in architecture.get("connections") or architecture.get("electrical_connections") or [] if isinstance(item, Mapping)]
    material_id = _record_identity(material)
    target_index = next((index for index, item in enumerate(materials) if _record_identity(item) == material_id), None)
    if target_index is None:
        return False, "material_not_found"
    target = materials[target_index]
    role = _text(analysis.get("secondary_role") or analysis.get("secondary_description"))
    linked_components = _components_for_material(components, material_id)
    if not linked_components:
        return False, "no_linked_component_for_deterministic_split"

    # At least one existing relationship must already identify the secondary
    # function. Otherwise splitting would create an isolated required node and
    # guess topology rather than merely normalize identity.
    if not any(
        _connection_belongs_to_secondary(connection, component, role)
        for component in linked_components
        for connection in connections
        if _text(connection.get("from")) == _text(component.get("id"))
        or _text(connection.get("to")) == _text(component.get("id"))
        or _text(connection.get("source_component_id")) == _text(component.get("id"))
        or _text(connection.get("target_component_id")) == _text(component.get("id"))
    ):
        return False, "secondary_relationship_not_unambiguous"

    material_ids = {_record_identity(item) for item in materials if _record_identity(item)}
    new_material_id = _unique_id(f"{material_id}_{role}", material_ids)
    provenance = {
        "rule_id": COMPOSITE_RULE_ID,
        "source_material_id": material_id,
        "source_field": _text(analysis.get("field")),
        "raw_value": _text(analysis.get("raw_value")),
        "preserved_exact_product": _text(analysis.get("exact_segment")),
        "unresolved_role": role,
        "repair_kind": "deterministic_identity_split",
    }
    _apply_exact_identity(target, analysis)
    target["composite_identity_split"] = deepcopy(provenance)
    materials[target_index] = target
    new_material = _make_unresolved_material(target, material_id=new_material_id, role=role, provenance=provenance)
    materials.append(new_material)

    component_ids = {_text(item.get("id")) for item in components if _text(item.get("id"))}
    new_components: list[dict[str, Any]] = []
    total_rewired = 0
    for component in linked_components:
        component_index = next((index for index, item in enumerate(components) if _text(item.get("id")) == _text(component.get("id"))), None)
        if component_index is None:
            continue
        source_component = components[component_index]
        _apply_exact_identity(source_component, analysis)
        new_component_id = _unique_id(f"{source_component.get('id')}_{role}", component_ids)
        new_component = _make_unresolved_component(
            source_component,
            component_id=new_component_id,
            material_id=new_material_id,
            role=role,
            provenance={**provenance, "source_component_id": _text(source_component.get("id"))},
        )
        rewired = _rewire_secondary_relationships(
            components,
            connections,
            source_component=source_component,
            new_component=new_component,
            role=role,
        )
        if rewired:
            components[component_index] = source_component
            new_components.append(new_component)
            total_rewired += rewired

    if not new_components or total_rewired <= 0:
        return False, "secondary_relationship_not_unambiguous"
    components.extend(new_components)

    architecture["materials"] = materials
    if "bom_items" in architecture:
        architecture["bom_items"] = deepcopy(materials)
    architecture["components"] = components
    architecture["connections"] = connections
    if had_electrical_connections:
        architecture["electrical_connections"] = deepcopy(connections)
    if not had_connections and had_electrical_connections:
        architecture["connection_projection_source"] = "electrical_connections"
    architecture.setdefault("repair_log", [])
    repair_log = architecture["repair_log"] if isinstance(architecture["repair_log"], list) else []
    repair_log.append({
        "id": f"repair_{_slug(material_id)}_{_slug(role)}",
        "rule": "REPAIR.SPLIT_COMPOSITE_IMPLEMENTATION_IDENTITY",
        "subject_type": "material",
        "subject_id": material_id,
        "field": _text(analysis.get("field")),
        "original_value": _text(analysis.get("raw_value")),
        "repaired_value": _text(analysis.get("exact_segment")),
        "created_material_id": new_material_id,
        "created_component_ids": [_text(item.get("id")) for item in new_components],
        "rewired_relationship_count": total_rewired,
        "provenance": provenance,
    })
    architecture["repair_log"] = repair_log
    return True, "deterministic_split_applied"


def _split_one_component(
    architecture: dict[str, Any],
    component: dict[str, Any],
    analysis: Mapping[str, Any],
) -> tuple[bool, str]:
    # Component-only legacy graphs have no BOM row. Materialize an identity row
    # for the preserved exact product and then delegate to the material path so
    # graph/BOM identity cannot diverge after repair.
    components = [dict(item) for item in architecture.get("components") or [] if isinstance(item, Mapping)]
    component_id = _record_identity(component)
    target = next((item for item in components if _record_identity(item) == component_id), None)
    if not target:
        return False, "component_not_found"
    existing_materials = [dict(item) for item in architecture.get("materials") or architecture.get("bom_items") or [] if isinstance(item, Mapping)]
    material_ids = {_record_identity(item) for item in existing_materials if _record_identity(item)}
    base_material_id = _text(target.get("canonical_bom_item_id") or target.get("bom_part_id") or target.get("part_id"))
    if not base_material_id or base_material_id in material_ids:
        base_material_id = _unique_id(f"{component_id}_implementation", material_ids)
    material = {
        "id": base_material_id,
        "canonical_bom_item_id": base_material_id,
        "physical_identity_id": base_material_id,
        "name": _text(target.get("name") or target.get("label") or component_id),
        "category": _text(target.get("category") or target.get("type") or "Other"),
        "quantity": target.get("quantity") or 1,
        "required": target.get("required") is not False,
        "exact_part": _text(analysis.get("raw_value")),
        "manufacturer": _text(target.get("manufacturer")),
        "mpn": _text(target.get("mpn") or target.get("manufacturer_part_number")),
        "selected_status": _text(target.get("selected_status") or "selected"),
        "verification_status": _text(target.get("verification_status") or "unverified"),
        **_copy_traceability(target),
    }
    existing_materials.append(material)
    for item in components:
        if _record_identity(item) == component_id:
            item["part_id"] = base_material_id
            item["bom_part_id"] = base_material_id
            item["canonical_bom_item_id"] = base_material_id
            item["_source_material_id"] = base_material_id
    architecture["materials"] = existing_materials
    architecture["components"] = components
    return _split_one_material(architecture, material, analysis)


def repair_composite_implementation_identities(
    architecture: Mapping[str, Any],
    *,
    finding: Mapping[str, Any] | None = None,
    split_all_safe: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Apply conservative identity splits and return repair outcomes.

    Without ``split_all_safe`` only the supplied finding is attempted.  This is
    the registered architecture-closure resolver path.  Adapter/compiler
    normalization may request ``split_all_safe=True`` to close all provable
    composites before validation.
    """
    working = deepcopy(dict(architecture or {}))
    outcomes: list[dict[str, Any]] = []
    candidates = find_composite_implementation_identities(working)
    if finding is not None:
        subject_id = _text(finding.get("subject_id") or finding.get("component_id"))
        subject_type = _text(finding.get("subject_type"))
        candidates = [
            item for item in candidates
            if _text(item.get("subject_id")) == subject_id
            and (not subject_type or _text(item.get("subject_type")) == subject_type)
        ]
    elif not split_all_safe:
        candidates = []

    for candidate in candidates:
        analysis = candidate.get("analysis") if isinstance(candidate.get("analysis"), Mapping) else {}
        if not analysis.get("split_safe"):
            outcomes.append({
                "subject_type": candidate.get("subject_type"),
                "subject_id": candidate.get("subject_id"),
                "changed": False,
                "reason": _text(analysis.get("reason") or "composite_identity_not_deterministically_splittable"),
            })
            continue
        if candidate.get("subject_type") == "material":
            material = next((
                item for item in working.get("materials") or working.get("bom_items") or []
                if isinstance(item, Mapping) and _record_identity(item) == _text(candidate.get("subject_id"))
            ), None)
            if not isinstance(material, Mapping):
                changed, reason = False, "material_not_found"
            else:
                changed, reason = _split_one_material(working, dict(material), analysis)
        else:
            component = next((
                item for item in working.get("components") or []
                if isinstance(item, Mapping) and _record_identity(item) == _text(candidate.get("subject_id"))
            ), None)
            if not isinstance(component, Mapping):
                changed, reason = False, "component_not_found"
            else:
                changed, reason = _split_one_component(working, dict(component), analysis)
        outcomes.append({
            "subject_type": candidate.get("subject_type"),
            "subject_id": candidate.get("subject_id"),
            "changed": changed,
            "reason": reason,
        })
        if changed and not split_all_safe:
            break
    return working, outcomes


__all__ = [
    "COMPOSITE_RULE_ID",
    "analyze_implementation_identity",
    "find_composite_implementation_identities",
    "normalize_architecture_identity",
    "repair_composite_implementation_identities",
]
