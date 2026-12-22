"""Normalized commercial-part identity and manufacturer-document binding.

The matcher deliberately separates manufacturer authority from product identity.
It never treats descriptive display prose as an MPN, and it only accepts family
coverage when manufacturer evidence proves that the selected orderable variant
belongs to the documented family.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Mapping, Sequence

from hardware_knowledge.adapters import part_identity_to_legacy
from hardware_knowledge.identity import IdentityMergeResult, merge_part_identities
from hardware_knowledge.models import (
    IdentityAuthority,
    IdentityBindingStatus,
    IdentityMode,
    PartIdentity,
)
from manufacturer_adapters import get_manufacturer_adapter


def _text(value: Any) -> str:
    return str(value or "").strip()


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


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _text(value).casefold())


def _name_token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _text(value).casefold()).strip()


_SPEC_UNITS = {
    "v", "mv", "kv", "a", "ma", "ua", "w", "mw", "kw", "mah", "ah", "wh",
    "hz", "khz", "mhz", "ghz", "rpm", "mm", "cm", "db", "ohm", "kohm", "c",
}
_GENERIC_WORDS = {
    "module", "board", "sensor", "connector", "controller", "device", "product",
    "supervisor", "timer", "watchdog", "receiver", "transmitter", "camera", "motor",
    "regulator", "converter", "driver", "management", "rail", "compatible", "reset",
    "programmable", "open", "drain", "development", "evaluation", "kit", "breakout",
}
_PACKAGE_ALIASES = {
    "vqfn": "qfn", "wqfn": "qfn", "qfn": "qfn", "dfn": "dfn", "wson": "son",
    "vson": "son", "son": "son", "soic": "soic", "sop": "soic", "ssop": "ssop",
    "tssop": "tssop", "msop": "msop", "sot23": "sot23", "sot223": "sot223",
    "tqfp": "qfp", "lqfp": "qfp", "qfp": "qfp", "bga": "bga", "lga": "lga",
    "dip": "dip", "pdip": "dip", "to220": "to220", "to263": "to263",
}


def _looks_like_configuration_shorthand(value: Any) -> bool:
    """Return True for topology/configuration tokens that are not orderable IDs.

    Product names routinely contain tokens such as ``4in1`` or ``4S1P``.  They
    contain both letters and digits, so the generic MPN heuristic used to promote
    them into durable product codes (XRotor Micro 60A 4in1 -> ``4in1``).  These
    strings describe configuration, not a manufacturer's orderable identity.
    """
    compact = re.sub(r"[^A-Za-z0-9]", "", _text(value)).casefold()
    return bool(
        re.fullmatch(r"\d+in\d+", compact)
        or re.fullmatch(r"\d+s\d+p", compact)
        or re.fullmatch(r"\d+x\d+", compact)
    )


def _looks_like_orderable_code(value: Any) -> bool:
    text = _text(value)
    if not text or " " in text or len(text) < 4 or len(text) > 64:
        return False
    if _looks_like_configuration_shorthand(text):
        return False
    compact = re.sub(r"[^A-Za-z0-9]", "", text)
    # Interface/connector family labels are not orderable commercial identities.
    # They may legitimately appear inside a finished product name (for example a
    # battery "with XT60 plug") and must never be promoted to that product's MPN.
    # A connector component still needs an actual manufacturer/orderable code to
    # cross the exact-identity gate.
    if re.fullmatch(r"(?:XT\d+|EC\d+|JST[A-Za-z0-9]*|DShot\d*|BLHeli\d*)", compact, re.I):
        return False
    if not (re.search(r"[A-Za-z]", compact) and re.search(r"\d", compact)):
        return False
    lowered = compact.casefold()
    if re.fullmatch(r"\d+(?:\d+)?(?:" + "|".join(_SPEC_UNITS) + r")", lowered):
        return False
    return True


def _extract_orderable_code(display: Any, manufacturer: Any = "") -> str:
    """Extract one model/MPN-like token from prose without treating prose as identity."""
    text = _text(display)
    if not text:
        return ""
    manufacturer_words = set(re.findall(r"[a-z0-9]+", _name_token(manufacturer)))
    candidates: list[tuple[int, str]] = []
    for raw in re.findall(r"[A-Za-z0-9][A-Za-z0-9._/+\-]{2,63}", text):
        stripped = raw.strip(".,;:()[]{}")
        if not _looks_like_orderable_code(stripped):
            continue
        word = _name_token(stripped)
        if word in manufacturer_words or word in _GENERIC_WORDS:
            continue
        compact = re.sub(r"[^A-Za-z0-9]", "", stripped)
        score = 0
        if "-" in stripped or "_" in stripped:
            score += 3
        if re.search(r"[A-Z].*\d|\d.*[A-Z]", stripped):
            score += 3
        if stripped.upper() == stripped:
            score += 2
        if len(compact) >= 7:
            score += 2
        if re.search(r"\d{3,}", compact):
            score += 1
        candidates.append((score, stripped))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: (item[0], len(item[1])), reverse=True)
    return candidates[0][1]


def _first(record: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        value = record.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _identity_enum(enum_type, value: Any, default):
    if isinstance(value, enum_type):
        return value
    text = _text(value)
    if not text:
        return default
    normalized = text.upper().replace("-", "_").replace(" ", "_")
    try:
        return enum_type[normalized]
    except KeyError:
        try:
            return enum_type(normalized)
        except (TypeError, ValueError):
            return default


def _identity_evidence_records(source: Mapping[str, Any]) -> list[dict[str, Any]]:
    evidence = _mapping(source.get("evidence"))
    records: list[dict[str, Any]] = []
    for raw in [*_list(source.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(raw, Mapping):
            continue
        record = deepcopy(dict(raw))
        if record not in records:
            records.append(record)
    return records


def _identity_evidence_refs(source: Mapping[str, Any]) -> tuple[str, ...]:
    refs: list[str] = []
    for value in [*_list(source.get("identity_evidence_refs")), *_list(source.get("evidence_ids"))]:
        text = _text(value)
        if text and text not in refs:
            refs.append(text)
    for record in _identity_evidence_records(source):
        value = _text(record.get("evidence_id") or record.get("id") or record.get("content_hash") or record.get("document_hash"))
        if value and value not in refs:
            refs.append(value)
    return tuple(refs)


def _identity_authority(
    source: Mapping[str, Any],
    *,
    mode: IdentityMode | None = None,
    exact_expression: bool = False,
) -> IdentityAuthority:
    """Return the strongest already-present identity authority.

    Persisted authority is a floor, not an override: later manufacturer-bound
    evidence may monotonically upgrade a model/catalog identity, while sparse
    refreshes cannot lower it. This function only interprets supplied metadata;
    it performs no source discovery or fetch.
    """
    explicit = _identity_enum(
        IdentityAuthority,
        source.get("identity_authority") or _mapping(source.get("normalized_identity")).get("identity_authority"),
        IdentityAuthority.UNKNOWN,
    )
    strongest = explicit

    for record in _identity_evidence_records(source):
        authority = _name_token(record.get("authority"))
        binding = _name_token(record.get("identity_binding"))
        durable = bool(_text(record.get("content_hash") or record.get("document_hash")))
        verified_domain = record.get("verified_domain") is True or record.get("authority_verified") is True
        if authority == "manufacturer" and durable and verified_domain:
            if binding in {"exact product", "exact orderable", "orderable variant", "ordering table"}:
                strongest = max(strongest, IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE)
            elif binding in {"product family variant", "family variant", "product family"}:
                strongest = max(strongest, IdentityAuthority.MANUFACTURER_FAMILY_VARIANT)
        elif authority in {"authorized distributor", "distributor"} and binding in {"exact product", "exact orderable", "orderable variant"}:
            strongest = max(strongest, IdentityAuthority.AUTHORIZED_DISTRIBUTOR_EXACT)
        elif authority in {"trusted catalog", "component catalog", "catalog"}:
            strongest = max(strongest, IdentityAuthority.TRUSTED_COMPONENT_CATALOG)
        elif authority in {"web", "third party", "general web"}:
            strongest = max(strongest, IdentityAuthority.GENERAL_WEB_RESULT)

    source_kind = _name_token(source.get("source_kind") or source.get("selection_source"))
    inferred = IdentityAuthority.UNKNOWN
    if source_kind == "manufacturer" and source.get("manufacturer_domain_trusted") is True:
        inferred = (
            IdentityAuthority.MANUFACTURER_FAMILY_VARIANT
            if mode is IdentityMode.FAMILY_VARIANT
            else IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE
            if exact_expression
            else IdentityAuthority.UNKNOWN
        )
    elif source_kind in {"distributor", "authorized distributor"}:
        inferred = IdentityAuthority.AUTHORIZED_DISTRIBUTOR_EXACT if exact_expression else IdentityAuthority.GENERAL_WEB_RESULT
    elif source_kind in {"catalog", "trusted catalog", "component catalog"} or source.get("catalog_trusted") is True:
        inferred = IdentityAuthority.TRUSTED_COMPONENT_CATALOG
    elif source_kind in {"web", "search", "general web", "third party"}:
        inferred = IdentityAuthority.GENERAL_WEB_RESULT
    elif source_kind in {"model", "architecture", "unknown", "candidate discovery"} or source.get("candidate_discovery_unverified") is True:
        inferred = IdentityAuthority.MODEL_GENERATED_PROPOSAL
    return max(strongest, inferred)


def _identity_binding(
    source: Mapping[str, Any],
    *,
    authority: IdentityAuthority,
    exact_expression: bool,
    has_family: bool,
) -> IdentityBindingStatus:
    """Return the strongest compatible binding already present on the record."""
    explicit = _identity_enum(
        IdentityBindingStatus,
        source.get("identity_binding_status") or _mapping(source.get("normalized_identity")).get("identity_binding_status"),
        IdentityBindingStatus.UNANCHORED,
    )
    if explicit is IdentityBindingStatus.CONFLICT:
        return explicit

    rank = {
        IdentityBindingStatus.UNANCHORED: 0,
        IdentityBindingStatus.FAMILY_BOUND: 1,
        IdentityBindingStatus.EXACT_BOUND: 2,
    }
    candidates = [IdentityBindingStatus.UNANCHORED]
    if explicit is IdentityBindingStatus.EXACT_BOUND and exact_expression:
        candidates.append(explicit)
    elif explicit is IdentityBindingStatus.FAMILY_BOUND and has_family:
        candidates.append(explicit)

    for record in _identity_evidence_records(source):
        binding = _name_token(record.get("identity_binding"))
        durable = bool(_text(record.get("content_hash") or record.get("document_hash")))
        if not durable:
            continue
        if binding in {"exact product", "exact orderable", "orderable variant", "ordering table", "product family variant", "family variant"} and exact_expression:
            candidates.append(IdentityBindingStatus.EXACT_BOUND)
        elif binding in {"product family", "family"} and has_family:
            candidates.append(IdentityBindingStatus.FAMILY_BOUND)

    # Non-model authority can bind the expression it actually supports, but it
    # never turns family-only identity into exact orderable identity.
    if authority not in {IdentityAuthority.MODEL_GENERATED_PROPOSAL, IdentityAuthority.UNKNOWN}:
        if exact_expression:
            candidates.append(IdentityBindingStatus.EXACT_BOUND)
        elif has_family:
            candidates.append(IdentityBindingStatus.FAMILY_BOUND)
    return max(candidates, key=lambda status: rank[status])


def _catalog_semantics_are_manufacturer_owned(source: Mapping[str, Any], manufacturer: str, canonical_manufacturer: str) -> bool:
    mode = _identity_enum(IdentityMode, source.get("identity_mode"), None)
    if mode is IdentityMode.CATALOG_SKU:
        return True
    semantics = _name_token(source.get("catalog_semantics") or source.get("catalog_identity_semantics"))
    if semantics in {"manufacturer", "manufacturer catalog", "manufacturer sku"}:
        return True
    if source.get("manufacturer_catalog") is True:
        return True
    owner = _name_token(source.get("catalog_owner"))
    return bool(owner and owner in {_name_token(manufacturer), _name_token(canonical_manufacturer)})


def resolve_part_identity(
    record: Mapping[str, Any],
    *,
    display_query: str = "",
    allow_display_proposal: bool = False,
) -> PartIdentity | None:
    """Resolve one typed commercial identity expression from already-known data.

    This function performs no web/provider fetch and no electrical validation. It
    consumes identity fields and existing provenance only. Model/discovery output
    may propose an identity expression, but remains ``UNANCHORED`` until a stronger
    source supports it.
    """
    source = deepcopy(dict(record or {}))
    nested_identity = _mapping(source.get("normalized_identity") or source.get("part_identity") or source.get("bom_identity"))
    selected = _mapping(source.get("selected_exact_identity"))
    documentation = _mapping(source.get("documentation"))
    metadata = _mapping(source.get("metadata"))
    part_selection = _mapping(source.get("part_selection"))

    # Explicit wrappers are compatibility carriers, not stronger authority by
    # themselves. Top-level fresh fields still win when present.
    merged = deepcopy(nested_identity)
    for layer in (selected, documentation, metadata, part_selection, source):
        for key, value in layer.items():
            if value not in (None, "", [], {}):
                merged[key] = deepcopy(value)

    manufacturer = _text(
        merged.get("manufacturer")
        or merged.get("brand")
    )
    try:
        from electrical_design.manufacturer_registry import get_manufacturer_registry
        canonical_manufacturer = get_manufacturer_registry().canonical_name(manufacturer) if manufacturer else ""
    except Exception:
        canonical_manufacturer = manufacturer

    aliases: list[str] = []
    for value in [*_list(merged.get("identity_aliases")), *_list(merged.get("aliases"))]:
        text = _text(value)
        if text and text not in aliases:
            aliases.append(text)
    if manufacturer and canonical_manufacturer and _name_token(manufacturer) != _name_token(canonical_manufacturer):
        aliases.append(manufacturer)

    nested_mode = _identity_enum(IdentityMode, nested_identity.get("identity_mode") or nested_identity.get("mode"), None)
    direct_mode = _identity_enum(
        IdentityMode,
        source.get("identity_mode")
        or selected.get("identity_mode")
        or part_selection.get("identity_mode")
        or documentation.get("identity_mode"),
        None,
    )

    direct_mpn = _text(
        part_selection.get("mpn")
        or part_selection.get("manufacturer_part_number")
        or selected.get("mpn")
        or selected.get("manufacturer_part_number")
        or documentation.get("mpn")
        or documentation.get("manufacturer_part_number")
        or source.get("mpn")
        or source.get("manufacturer_part_number")
        or source.get("manufacturerPartNumber")
        or metadata.get("mpn")
    )
    nested_mpn = _text(nested_identity.get("mpn") or nested_identity.get("manufacturer_part_number"))
    explicit_mpn = direct_mpn or (nested_mpn if nested_mode in {None, IdentityMode.EXACT_MPN} else "")

    direct_manufacturer_product_number = _text(
        part_selection.get("manufacturer_product_number")
        or selected.get("manufacturer_product_number")
        or documentation.get("manufacturer_product_number")
        or source.get("manufacturer_product_number")
        or metadata.get("manufacturer_product_number")
    )
    direct_product_code = _text(
        part_selection.get("product_code")
        or selected.get("product_code")
        or source.get("product_code")
        or source.get("model_number")
        or metadata.get("product_code")
    )
    nested_manufacturer_product_number = _text(
        nested_identity.get("manufacturer_product_number")
        or nested_identity.get("product_code")
        or nested_identity.get("model_number")
    )
    manufacturer_product_number = direct_manufacturer_product_number or (
        nested_manufacturer_product_number if nested_mode in {None, IdentityMode.MANUFACTURER_PRODUCT_NUMBER} else ""
    )
    product_code = direct_product_code

    direct_family = _text(
        part_selection.get("product_family")
        or selected.get("product_family")
        or documentation.get("product_family")
        or source.get("product_family")
        or source.get("family")
        or metadata.get("product_family")
    )
    family = direct_family or _text(nested_identity.get("product_family") or nested_identity.get("family"))

    direct_ordering_code = _text(
        part_selection.get("ordering_code")
        or selected.get("ordering_code")
        or source.get("ordering_code")
        or source.get("ordering_table_code")
    )
    ordering_code = direct_ordering_code or (
        _text(nested_identity.get("ordering_code") or nested_identity.get("ordering_table_code"))
        if nested_mode in {None, IdentityMode.ORDERING_TABLE}
        else ""
    )
    direct_catalog_sku = _text(
        part_selection.get("catalog_sku")
        or selected.get("catalog_sku")
        or source.get("catalog_sku")
        or source.get("catalog_number")
    )
    catalog_sku = direct_catalog_sku or (
        _text(nested_identity.get("catalog_sku") or nested_identity.get("catalog_number"))
        if nested_mode in {None, IdentityMode.CATALOG_SKU}
        else ""
    )
    package_variant = _text(merged.get("package_variant") or merged.get("package") or merged.get("package_name"))
    display_name = _text(
        source.get("exact_part")
        or source.get("exact_product")
        or source.get("product_name")
        or source.get("commercial_product_name")
        or source.get("name")
        or selected.get("exact_part")
        or selected.get("display_description")
        or part_selection.get("exact_part")
        or merged.get("exact_part")
        or merged.get("exact_product")
        or merged.get("product_name")
        or merged.get("commercial_product_name")
        or merged.get("name")
        or merged.get("display_description")
        or display_query
    )

    direct_variant_attributes = _mapping(
        source.get("variant_attributes")
        or selected.get("variant_attributes")
        or part_selection.get("variant_attributes")
    )
    variant_attributes = direct_variant_attributes or _mapping(nested_identity.get("variant_attributes"))
    raw_variant = (
        source.get("variant")
        or source.get("family_variant")
        or selected.get("variant")
        or part_selection.get("variant")
        or nested_identity.get("variant")
        or nested_identity.get("family_variant")
    )
    if isinstance(raw_variant, Mapping):
        variant_attributes = {**dict(raw_variant), **variant_attributes}
    elif _text(raw_variant) and not variant_attributes:
        variant_attributes = {"variant": _text(raw_variant)}
    direct_orderable_variant = _text(
        source.get("orderable_variant")
        or selected.get("orderable_variant")
        or part_selection.get("orderable_variant")
    )
    orderable_variant = direct_orderable_variant or (
        _text(nested_identity.get("orderable_variant"))
        if nested_mode in {None, IdentityMode.FAMILY_VARIANT, IdentityMode.ORDERING_TABLE, IdentityMode.EXACT_MPN}
        else ""
    )
    if family and orderable_variant and not variant_attributes and nested_mode is not IdentityMode.EXACT_MPN:
        variant_attributes = {"variant": orderable_variant}

    # A typed mode stored in an older normalized wrapper cannot outrank fresh
    # direct identity fields. Infer from those fields first unless the current
    # record itself explicitly declares a mode.
    direct_identity_fields_present = bool(
        direct_mpn
        or direct_manufacturer_product_number
        or direct_product_code
        or direct_ordering_code
        or direct_catalog_sku
        or direct_family
        or direct_variant_attributes
    )
    explicit_mode = direct_mode if direct_mode is not None else (None if direct_identity_fields_present else nested_mode)

    mode = explicit_mode
    mpn = explicit_mpn
    if mode is IdentityMode.EXACT_MPN and not mpn:
        mode = None
    elif mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER and not (manufacturer_product_number or product_code):
        mode = None
    elif mode is IdentityMode.ORDERING_TABLE and not (ordering_code or orderable_variant):
        mode = None
    elif mode is IdentityMode.CATALOG_SKU and not catalog_sku:
        mode = None
    elif mode is IdentityMode.FAMILY_VARIANT and not family:
        mode = None
    if mode is None:
        if explicit_mpn:
            mode = IdentityMode.EXACT_MPN
        elif family and ordering_code:
            mode = IdentityMode.ORDERING_TABLE
        elif family:
            mode = IdentityMode.FAMILY_VARIANT
        elif manufacturer and manufacturer_product_number:
            mode = IdentityMode.MANUFACTURER_PRODUCT_NUMBER
        elif manufacturer and product_code and not _looks_like_configuration_shorthand(product_code):
            mode = IdentityMode.MANUFACTURER_PRODUCT_NUMBER
            manufacturer_product_number = product_code
        elif catalog_sku and _catalog_semantics_are_manufacturer_owned(merged, manufacturer, canonical_manufacturer):
            mode = IdentityMode.CATALOG_SKU
        elif manufacturer and display_name:
            mode = IdentityMode.MANUFACTURER_PRODUCT_NAME
        else:
            return None

    if mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER and not manufacturer_product_number:
        manufacturer_product_number = product_code
    if mode is IdentityMode.ORDERING_TABLE and not ordering_code:
        ordering_code = orderable_variant
    if mode is IdentityMode.CATALOG_SKU and not _catalog_semantics_are_manufacturer_owned(merged, manufacturer, canonical_manufacturer):
        return None

    # Only the fields belonging to the selected expression mode remain primary.
    # Cross-form identifiers belong in aliases/evidence, not in ambiguous slots.
    if mode is IdentityMode.EXACT_MPN:
        manufacturer_product_number = ""
        ordering_code = ""
        catalog_sku = ""
    elif mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER:
        mpn = ""
        ordering_code = ""
        catalog_sku = ""
    elif mode is IdentityMode.FAMILY_VARIANT:
        mpn = ""
        manufacturer_product_number = ""
        ordering_code = ""
        catalog_sku = ""
    elif mode is IdentityMode.ORDERING_TABLE:
        mpn = ""
        manufacturer_product_number = ""
        catalog_sku = ""
    elif mode is IdentityMode.CATALOG_SKU:
        mpn = ""
        manufacturer_product_number = ""
        ordering_code = ""
    elif mode is IdentityMode.MANUFACTURER_PRODUCT_NAME:
        mpn = ""
        manufacturer_product_number = ""
        ordering_code = ""
        catalog_sku = ""
        product_code = ""

    # Nested normalized_identity is a compatibility cache, not an authority
    # oracle. If fresh direct identity fields contradict that cached identity,
    # do not let the new product inherit the old product's authority/binding.
    nested_manufacturer = _text(nested_identity.get("canonical_manufacturer") or nested_identity.get("manufacturer"))
    try:
        from electrical_design.manufacturer_registry import get_manufacturer_registry
        nested_canonical_manufacturer = (
            get_manufacturer_registry().canonical_name(nested_manufacturer)
            if nested_manufacturer
            else ""
        )
    except Exception:
        nested_canonical_manufacturer = nested_manufacturer

    nested_family = _text(nested_identity.get("product_family") or nested_identity.get("family"))
    nested_ordering_code = _text(nested_identity.get("ordering_code") or nested_identity.get("ordering_table_code"))
    nested_catalog_sku = _text(nested_identity.get("catalog_sku") or nested_identity.get("catalog_number"))
    nested_variant_attributes = _mapping(nested_identity.get("variant_attributes") or nested_identity.get("variant"))
    stale_nested_identity = bool(
        (manufacturer and nested_canonical_manufacturer and _name_token(canonical_manufacturer) != _name_token(nested_canonical_manufacturer))
        or (direct_mpn and nested_mpn and _token(direct_mpn) != _token(nested_mpn))
        or (direct_manufacturer_product_number and nested_manufacturer_product_number and _token(direct_manufacturer_product_number) != _token(nested_manufacturer_product_number))
        or (direct_product_code and nested_manufacturer_product_number and _token(direct_product_code) != _token(nested_manufacturer_product_number))
        or (direct_family and nested_family and _token(direct_family) != _token(nested_family))
        or (direct_ordering_code and nested_ordering_code and _token(direct_ordering_code) != _token(nested_ordering_code))
        or (direct_catalog_sku and nested_catalog_sku and _token(direct_catalog_sku) != _token(nested_catalog_sku))
        or (direct_variant_attributes and nested_variant_attributes and direct_variant_attributes != nested_variant_attributes)
    )

    provenance_source = merged
    if stale_nested_identity:
        provenance_source = {}
        for layer in (selected, documentation, metadata, part_selection, source):
            for key, value in layer.items():
                if key in {"normalized_identity", "part_identity", "bom_identity"}:
                    continue
                if value not in (None, "", [], {}):
                    provenance_source[key] = deepcopy(value)

    # Construct once to determine exact-expression shape, then interpret only
    # already-present authority/binding metadata. No evidence is fetched here.
    evidence_refs = _identity_evidence_refs(provenance_source)
    provisional = PartIdentity(
        mode=mode,
        manufacturer=manufacturer,
        canonical_manufacturer=canonical_manufacturer,
        mpn=mpn,
        manufacturer_product_number=manufacturer_product_number,
        product_family=family,
        variant_attributes=variant_attributes,
        ordering_code=ordering_code,
        catalog_sku=catalog_sku,
        aliases=tuple(aliases),
        authority=IdentityAuthority.UNKNOWN,
        identity_evidence_refs=evidence_refs,
        package_variant=package_variant,
        display_name=display_name or mpn or manufacturer_product_number or ordering_code or catalog_sku,
    )
    authority = _identity_authority(
        provenance_source,
        mode=mode,
        exact_expression=provisional.has_exact_expression,
    )
    binding = _identity_binding(
        provenance_source,
        authority=authority,
        exact_expression=provisional.has_exact_expression,
        has_family=bool(provisional.product_family),
    )
    return PartIdentity(
        mode=provisional.mode,
        manufacturer=provisional.manufacturer,
        canonical_manufacturer=provisional.canonical_manufacturer,
        mpn=provisional.mpn,
        manufacturer_product_number=provisional.manufacturer_product_number,
        product_family=provisional.product_family,
        variant_attributes=provisional.variant_attributes,
        ordering_code=provisional.ordering_code,
        catalog_sku=provisional.catalog_sku,
        aliases=provisional.aliases,
        binding_status=binding,
        authority=authority,
        identity_evidence_refs=provisional.identity_evidence_refs,
        package_variant=provisional.package_variant,
        display_name=provisional.display_name,
    )


def merge_identity_records(current: Mapping[str, Any], incoming: Mapping[str, Any]) -> IdentityMergeResult | None:
    """Merge two legacy identity-bearing records using typed monotonic rules."""
    left = resolve_part_identity(current, allow_display_proposal=True)
    right = resolve_part_identity(incoming, allow_display_proposal=True)
    if left is None and right is None:
        return None
    if left is None:
        return IdentityMergeResult(right, True, False, "incoming_only")
    if right is None:
        return IdentityMergeResult(left, False, False, "current_only")
    return merge_part_identities(left, right)


def normalize_part_identity(record: Mapping[str, Any], *, display_query: str = "") -> dict[str, Any]:
    """Compatibility dict view over the first-class typed identity resolver.

    Legacy display-token inference is retained only as an unanchored proposal so
    old discovery/search paths keep working. The returned authority/binding fields
    make it impossible for that proposal to masquerade as manufacturer-bound
    identity in new code.
    """
    source = deepcopy(dict(record or {}))
    identity = resolve_part_identity(source, display_query=display_query, allow_display_proposal=True)
    metadata = _mapping(source.get("metadata"))
    part_selection = _mapping(source.get("part_selection"))
    nested = _mapping(source.get("normalized_identity") or source.get("part_identity") or source.get("bom_identity"))
    implementation_level = _text(
        _first(nested, "implementation_level")
        or _first(source, "implementation_level", "implementation_class", "component_form", "module_classification")
        or _first(metadata, "implementation_class")
    )
    user_locked_identity = bool(
        nested.get("user_locked_identity") is True
        or source.get("user_locked_identity") is True
        or part_selection.get("user_locked_identity") is True
        or _name_token(source.get("selection_status")) == "user verified"
    )
    family_relationship = deepcopy(_mapping(nested.get("family_relationship") or source.get("family_relationship")))

    query = _text(display_query or source.get("exact_part") or source.get("product_name") or source.get("name"))
    output = {
        "manufacturer": "",
        "canonical_manufacturer": "",
        "exact_product": "",
        "mpn": "",
        "manufacturer_product_number": "",
        "model": _text(source.get("model") or source.get("model_number")),
        "product_family": "",
        "variant_attributes": {},
        "package_variant": _text(source.get("package_variant") or source.get("package")),
        "orderable_variant": "",
        "ordering_code": "",
        "catalog_sku": "",
        "identity_mode": "",
        "identity_binding_status": IdentityBindingStatus.UNANCHORED.value,
        "identity_authority": IdentityAuthority.UNKNOWN.name,
        "identity_aliases": [],
        "identity_evidence_refs": [],
        "implementation_level": implementation_level,
        "user_locked_identity": user_locked_identity,
        "display_description": _text(source.get("display_description") or source.get("description") or query),
        "family_relationship": family_relationship,
    }
    if identity is None:
        return output

    legacy = part_identity_to_legacy(identity)
    output.update(legacy)
    output["manufacturer"] = identity.manufacturer
    output["canonical_manufacturer"] = identity.canonical_manufacturer
    output["mpn"] = identity.mpn
    output["manufacturer_product_number"] = identity.manufacturer_product_number
    output["product_family"] = identity.product_family
    output["variant_attributes"] = identity.variant_mapping
    output["ordering_code"] = identity.ordering_code
    output["catalog_sku"] = identity.catalog_sku
    output["identity_mode"] = identity.mode.value
    output["identity_binding_status"] = identity.binding_status.value
    output["identity_authority"] = identity.authority.name
    output["identity_aliases"] = list(identity.aliases)
    output["identity_evidence_refs"] = list(identity.identity_evidence_refs)

    # Legacy callers historically used normalize_part_identity(display_query=...)
    # to derive a searchable order-code token from prose. Preserve that dict-only
    # hint without changing the typed mode/binding/authority.
    legacy_display_code = ""
    if identity.mode is IdentityMode.MANUFACTURER_PRODUCT_NAME and display_query:
        legacy_display_code = _extract_orderable_code(display_query, identity.manufacturer)
        if legacy_display_code:
            output["mpn"] = legacy_display_code
            output["orderable_variant"] = legacy_display_code

    if identity.mode is IdentityMode.EXACT_MPN:
        output["exact_product"] = identity.mpn
    elif identity.mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER:
        output["exact_product"] = identity.manufacturer_product_number
    elif identity.mode is IdentityMode.ORDERING_TABLE:
        output["exact_product"] = identity.ordering_code
    elif identity.mode is IdentityMode.CATALOG_SKU:
        output["exact_product"] = identity.catalog_sku
    else:
        output["exact_product"] = _text(legacy_display_code or identity.display_name or legacy.get("exact_part") or identity.exact_identifier)
    if identity.mode is IdentityMode.EXACT_MPN:
        output["orderable_variant"] = identity.mpn
    elif identity.mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER:
        output["orderable_variant"] = identity.manufacturer_product_number
    elif identity.mode is IdentityMode.ORDERING_TABLE:
        output["orderable_variant"] = identity.ordering_code
    elif identity.mode is IdentityMode.FAMILY_VARIANT and set(identity.variant_mapping) == {"variant"}:
        output["orderable_variant"] = _text(identity.variant_mapping.get("variant"))
    if not output["display_description"]:
        output["display_description"] = identity.display_name
    return output


def _canonical_package(value: Any) -> str:
    compact = _token(value)
    if not compact:
        return ""
    for alias, canonical in _PACKAGE_ALIASES.items():
        if alias in compact:
            return canonical
    return compact


def _selected_pin_count(identity: Mapping[str, Any], material: Mapping[str, Any]) -> int | None:
    for value in (
        identity.get("pin_count"), material.get("pin_count"), material.get("number_of_pins"),
        material.get("physical_pin_count"), material.get("package_pin_count"),
    ):
        try:
            if value not in (None, ""):
                return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _variant_rows(documentation: Mapping[str, Any], text: str, selected_code: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for key in ("orderable_variants", "ordering_codes", "orderable_parts", "variants", "variant_table"):
        for raw in _list(documentation.get(key)):
            if isinstance(raw, Mapping):
                rows.append(deepcopy(dict(raw)))
            elif _text(raw):
                rows.append({"mpn": _text(raw)})
    selected_compact = _token(selected_code)
    if selected_compact:
        for line in text.splitlines():
            if selected_compact not in _token(line):
                continue
            package = ""
            for alias in sorted(_PACKAGE_ALIASES, key=len, reverse=True):
                if alias in _token(line):
                    package = alias
                    break
            pin_match = re.search(r"\b(\d{1,4})\s*[- ]?pins?\b", line, re.I)
            rows.append({
                "mpn": selected_code,
                "package": package,
                "pin_count": int(pin_match.group(1)) if pin_match else None,
                "source_line": line.strip()[:500],
                "table_context": bool(re.search(r"order|ordering|package|device|part number|variant|option", line, re.I)),
            })
    return rows


def _comparable(value: Any) -> Any:
    if isinstance(value, str):
        text = _name_token(value)
        try:
            return float(text)
        except (TypeError, ValueError):
            return text
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, (list, tuple, set)):
        return sorted({_name_token(item) for item in value if _text(item)})
    return value


def _variant_compatible(identity: Mapping[str, Any], material: Mapping[str, Any], row: Mapping[str, Any]) -> tuple[bool, str]:
    selected_package = _canonical_package(identity.get("package_variant") or material.get("package") or material.get("package_name"))
    documented_package = _canonical_package(row.get("package") or row.get("package_variant"))
    if selected_package and documented_package and selected_package != documented_package:
        return False, f"package_mismatch:{selected_package}!={documented_package}"
    selected_pins = _selected_pin_count(identity, material)
    documented_pins = row.get("pin_count") or row.get("pins") or row.get("number_of_pins")
    try:
        documented_pins = int(documented_pins) if documented_pins not in (None, "") else None
    except (TypeError, ValueError):
        documented_pins = None
    if selected_pins is not None and documented_pins is not None and selected_pins != documented_pins:
        return False, f"pin_count_mismatch:{selected_pins}!={documented_pins}"

    # Compare variant-defining attributes when both sides provide them. These
    # checks are generic across ICs, modules, sensors, connectors, and boards;
    # missing attributes are not invented. If the caller explicitly marks an
    # attribute as variant-specific, absence in the document row is unresolved.
    field_groups = {
        "channel_count": ("channel_count", "channels", "number_of_channels"),
        "temperature_grade": ("temperature_grade", "temp_grade", "temperature_range", "operating_temperature_grade"),
        "interface": ("interface", "interface_type", "interfaces", "bus", "protocol"),
        "memory": ("memory", "memory_size", "flash", "flash_size", "ram", "ram_size"),
        "performance": ("performance", "performance_grade", "speed_grade", "max_frequency", "frequency_grade"),
        "voltage": ("voltage", "voltage_grade", "nominal_voltage", "supply_voltage", "input_voltage"),
        "revision": ("revision", "revision_suffix", "hardware_revision"),
    }
    explicit_constraints = _mapping(material.get("variant_constraints") or material.get("variant_specific_facts") or material.get("required_variant_facts"))
    for label, keys in field_groups.items():
        selected_value = next((identity.get(key) for key in keys if identity.get(key) not in (None, "", [], {})), None)
        if selected_value in (None, "", [], {}):
            selected_value = next((material.get(key) for key in keys if material.get(key) not in (None, "", [], {})), None)
        if selected_value in (None, "", [], {}) and label in explicit_constraints:
            selected_value = explicit_constraints.get(label)
        documented_value = next((row.get(key) for key in keys if row.get(key) not in (None, "", [], {})), None)
        required = label in explicit_constraints or any(key in explicit_constraints for key in keys)
        if selected_value not in (None, "", [], {}) and documented_value in (None, "", [], {}):
            if required:
                return False, f"variant_specific_evidence_missing:{label}"
            continue
        if selected_value not in (None, "", [], {}) and documented_value not in (None, "", [], {}):
            left, right = _comparable(selected_value), _comparable(documented_value)
            if label == "interface" and isinstance(left, list) and isinstance(right, list):
                if not set(left).intersection(right):
                    return False, f"interface_mismatch:{left}!={right}"
            elif left != right:
                return False, f"{label}_mismatch:{left}!={right}"
    return True, ""


def _family_candidates(identity: Mapping[str, Any], documentation: Mapping[str, Any], text: str) -> list[str]:
    candidates: list[str] = []
    for value in (
        identity.get("product_family"), documentation.get("product_family"), documentation.get("family"),
        documentation.get("documented_family"), documentation.get("product_line"),
    ):
        value = _text(value)
        if value and value not in candidates:
            candidates.append(value)
    # If the manufacturer document itself names a shorter model token that is a
    # prefix of the selected orderable code, it is a family candidate only. It
    # does not prove membership until an orderable-variant row does so below.
    selected = _token(identity.get("orderable_variant") or identity.get("mpn"))
    if selected:
        for raw in re.findall(r"\b[A-Za-z][A-Za-z0-9-]{3,31}\b", text):
            compact = _token(raw)
            if 4 <= len(compact) < len(selected) and selected.startswith(compact) and re.search(r"\d", compact):
                if raw not in candidates:
                    candidates.append(raw)
    return candidates


_DESCRIPTIVE_PRODUCT_SUFFIX_WORDS = {
    "self", "contained", "powered", "module", "board", "device", "product",
    "analog", "digital", "video", "transmitter", "receiver", "vtx", "camera",
    "motor", "brushless", "battery", "pack", "fpv", "ghz", "mhz", "hz",
}

def _descriptive_product_core_tokens(value: Any, manufacturer: Any = "") -> list[str]:
    """Normalize an exact marketing identity without fuzzy family guessing."""
    text = _name_token(value)
    # RF frequency is a technology descriptor, not a model discriminator.
    text = re.sub(r"\b\d+(?:[ .]\d+)?\s*(?:ghz|mhz|khz|hz)\b", " ", text)
    manufacturer_tokens = set(re.findall(r"[a-z0-9]+", _name_token(manufacturer)))
    out: list[str] = []
    for raw in re.findall(r"[a-z0-9]+", text):
        token = raw
        if token in manufacturer_tokens or token in _DESCRIPTIVE_PRODUCT_SUFFIX_WORDS:
            continue
        if re.fullmatch(r"v\d+", token):
            token = token[1:]
        if token:
            out.append(token)
    return out

def _descriptive_product_core(value: Any, manufacturer: Any = "") -> str:
    return "".join(_descriptive_product_core_tokens(value, manufacturer))

def _descriptive_product_core_present(selected: Any, manufacturer: Any, raw_text: str) -> bool:
    selected_tokens = _descriptive_product_core_tokens(selected, manufacturer)
    cores = ["".join(selected_tokens)]
    # Marketing exact_part strings often prefix a short brand alias while the
    # registry canonical name may use a longer manufacturer name. Permit a
    # second deterministic comparison with only that leading alphabetic token
    # removed; require at least two remaining model tokens to avoid family fuzz.
    if len(selected_tokens) >= 3 and selected_tokens[0].isalpha():
        cores.append("".join(selected_tokens[1:]))
    cores = [core for core in dict.fromkeys(cores) if len(core) >= 5 and re.search(r"[a-z]", core)]
    if not cores:
        return False
    # Compare against bounded text windows after applying the exact same
    # deterministic normalization. A marketing label with an appended role can
    # normalize to its model tokens without accepting fuzzy family matches.
    lines = [line for line in raw_text.splitlines() if line.strip()]
    for line in lines[:5000]:
        line_core = _descriptive_product_core(line[:800], manufacturer)
        if any(core in line_core for core in cores):
            return True
    return False


_NON_ELECTRICAL_ORDERABLE_SUFFIX = re.compile(
    r"^(?:T|TR|TRG\d*|REEL\d*|RL\d*|TAPE|TAPEANDREEL)$",
    re.I,
)


def _manufacturer_order_pattern_binding(
    selected_code: Any,
    manufacturer: Any,
    raw_text: str,
) -> dict[str, Any] | None:
    """Delegate manufacturer ordering/variant composition to capability adapters.

    Product identity remains fail-closed: adapters may only prove relationships
    from manufacturer-published ordering/variant conventions present in the
    fetched document. Exact commercial SKUs do not live in this generic matcher.
    """
    adapter = get_manufacturer_adapter(manufacturer)
    result = adapter.bind_document_identity(selected_code, raw_text)
    return dict(result) if isinstance(result, Mapping) else None


def _packaging_base_candidates(selected_code: Any, manufacturer: Any = "") -> list[str]:
    """Return electrical base identities after packaging-only normalization.

    Manufacturer-specific packaging syntax is owned by capability adapters;
    the generic fallback strips only unambiguous trailing packaging tokens.
    """
    selected = _text(selected_code)
    if not selected:
        return []
    candidates: list[str] = []

    def add_base(base: str) -> None:
        base = _text(base)
        compact = _token(base)
        if base and len(compact) >= 4 and re.search(r"\d", compact) and base not in candidates:
            candidates.append(base)

    adapter = get_manufacturer_adapter(manufacturer)
    normalized = adapter.normalize_orderable_identity({"mpn": selected})
    for base in normalized.get("packaging_base_candidates") or []:
        add_base(base)

    if "-" in selected:
        pieces = selected.split("-")
        while len(pieces) > 1 and _NON_ELECTRICAL_ORDERABLE_SUFFIX.fullmatch(pieces[-1].strip()):
            pieces = pieces[:-1]
            add_base("-".join(pieces).strip())
    return candidates


def _document_has_exact_model_token(raw_text: str, model: str) -> bool:
    target = _token(model)
    if not target:
        return False
    # PDF text extraction can insert whitespace/newlines around ordering-code
    # punctuation (``MIC6315-\n31D2UY``).  Normalize only whitespace adjacent
    # to punctuation before token comparison; do not globally compact prose,
    # which could turn a shorter family token into a false substring match.
    normalized_text = re.sub(r"\s*([._/+\-])\s*", r"\1", raw_text)
    # Compare complete model-ish tokens, not compact substrings, so a base model
    # does not accidentally match a longer orderable token.
    for raw in re.findall(r"[A-Za-z0-9][A-Za-z0-9._/+\-]{2,63}", normalized_text):
        if _token(raw) == target:
            return True
    return False


def match_manufacturer_document(
    identity: Mapping[str, Any],
    *,
    material: Mapping[str, Any] | None = None,
    documentation: Mapping[str, Any] | None = None,
    pages: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return an evidence-backed product binding; never fuzzy-infer membership."""
    material = dict(material or {})
    documentation = dict(documentation or {})
    identity = normalize_part_identity({**material, "normalized_identity": dict(identity or {})})
    raw_text = "\n".join(_text(page.get("text")) for page in (pages or []) if isinstance(page, Mapping))
    if not raw_text:
        return {"accepted": False, "binding": "", "reason": "empty_document"}

    selected_manufacturer = _name_token(identity.get("manufacturer"))
    documented_manufacturer = _name_token(documentation.get("manufacturer") or material.get("manufacturer"))
    if selected_manufacturer and documented_manufacturer and selected_manufacturer != documented_manufacturer:
        return {"accepted": False, "binding": "", "reason": "manufacturer_mismatch"}

    selected_code = _text(identity.get("orderable_variant") or identity.get("mpn") or identity.get("model") or identity.get("exact_product"))
    selected_compact = _token(selected_code)
    rows = _variant_rows(documentation, raw_text, selected_code)
    matching_rows = [row for row in rows if selected_compact and _token(row.get("mpn") or row.get("model") or row.get("ordering_code") or row.get("orderable_variant")) == selected_compact]
    for row in matching_rows:
        compatible, incompatibility = _variant_compatible(identity, material, row)
        if not compatible:
            return {
                "accepted": False,
                "binding": "",
                "reason": "variant_incompatible",
                "incompatibility": incompatibility,
                "variant_row": deepcopy(dict(row)),
            }

    family_candidates = _family_candidates(identity, documentation, raw_text)
    documented_family = next((family for family in family_candidates if _token(family) and _token(family) in _token(raw_text)), "")
    exact_present = bool(selected_compact and selected_compact in _token(raw_text))
    structured_exact = bool(matching_rows)
    descriptive_exact = bool(
        selected_code
        and _descriptive_product_core_present(
            selected_code, identity.get("manufacturer") or documentation.get("manufacturer"), raw_text
        )
    )

    packaging_base = next(
        (
            base for base in _packaging_base_candidates(
                selected_code, identity.get("manufacturer") or documentation.get("manufacturer") or material.get("manufacturer")
            )
            if _document_has_exact_model_token(raw_text, base)
        ),
        "",
    )

    order_pattern_binding = _manufacturer_order_pattern_binding(
        selected_code,
        identity.get("manufacturer") or documentation.get("manufacturer") or material.get("manufacturer"),
        raw_text,
    )

    if exact_present or structured_exact or descriptive_exact:
        # If the document is family-scoped, preserve that relationship instead
        # of mutating the selected exact MPN into the shorter family identity.
        if documented_family and _token(documented_family) != selected_compact:
            strongest = any(row.get("table_context") is True for row in matching_rows)
            return {
                "accepted": True,
                "binding": "product_family_variant",
                "match_strength": "exact_orderable_table" if strongest else "family_with_exact_variant",
                "matched_identity": selected_code,
                "product_family": documented_family,
                "orderable_variant": selected_code,
                "variant_row": deepcopy(dict(matching_rows[0])) if matching_rows else {},
                "relationship_proven": True,
            }
        return {
            "accepted": True,
            "binding": "exact_product",
            "match_strength": "exact_orderable_part",
            "matched_identity": selected_code,
            "product_family": _text(identity.get("product_family")),
            "orderable_variant": selected_code,
            "variant_row": deepcopy(dict(matching_rows[0])) if matching_rows else {},
            "relationship_proven": bool(documented_family),
        }


    if order_pattern_binding:
        # Manufacturer-published composition rules are more specific than the
        # generic packaging suffix heuristic and may also return an explicit
        # rejection when a family datasheet does not prove the selected package.
        return order_pattern_binding

    if packaging_base:
        # The document proves the exact electrical base device and the selected
        # order code differs only by an explicitly recognized packaging suffix.
        # Preserve the full selected MPN/orderable variant in the binding.
        return {
            "accepted": True,
            "binding": "product_family_variant",
            "match_strength": "orderable_packaging_suffix",
            "matched_identity": selected_code,
            "product_family": packaging_base,
            "orderable_variant": selected_code,
            "relationship_proven": True,
            "packaging_base_identity": packaging_base,
        }

    # A cached manufacturer-evidence relationship is durable provenance and may
    # be reused on later realization passes without re-inferring the family.
    relationship = _mapping(identity.get("family_relationship"))
    if (
        relationship.get("proven") is True
        and _token(relationship.get("orderable_variant")) == selected_compact
        and any(_token(family) == _token(relationship.get("product_family")) for family in family_candidates)
        and _text(relationship.get("evidence_id") or relationship.get("content_hash"))
    ):
        return {
            "accepted": True,
            "binding": "product_family_variant",
            "match_strength": "cached_family_relationship",
            "matched_identity": selected_code,
            "product_family": _text(relationship.get("product_family")),
            "orderable_variant": selected_code,
            "relationship_proven": True,
            "relationship_provenance": deepcopy(relationship),
        }

    if documented_family:
        return {
            "accepted": False,
            "binding": "",
            "reason": "family_without_orderable_variant_proof",
            "product_family": documented_family,
            "orderable_variant": selected_code,
        }
    return {"accepted": False, "binding": "", "reason": "selected_product_not_identified"}


__all__ = [
    "merge_identity_records",
    "normalize_part_identity",
    "resolve_part_identity",
    "match_manufacturer_document",
]
