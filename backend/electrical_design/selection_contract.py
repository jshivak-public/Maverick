"""Selection-requirement contracts for Electrical Realization.

Architecture frequently describes *what hardware must do* before a concrete
orderable product has been chosen.  This module keeps those requirements
separate from exact physical identities so evidence verification is only ever
performed on one real product candidate.

The contract is deliberately provider-independent.  Search/catalog providers
may propose candidate identities, but they do not gain electrical authority
until the normal manufacturer evidence pipeline promotes them.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Mapping

from architecture.implementation_identity import analyze_implementation_identity
from product_identity import normalize_part_identity, resolve_part_identity
from hardware_knowledge.adapters import part_identity_to_legacy
from hardware_knowledge.models import IdentityBindingStatus, IdentityMode, SelectionPolicy


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).casefold()).strip("_")


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}




def _component_requirement_contract(component: Mapping[str, Any]) -> dict[str, Any]:
    raw = component.get("component_requirement") or component.get("selection_requirement_contract")
    return deepcopy(dict(raw)) if isinstance(raw, Mapping) else {}


def architecture_selection_policy(component: Mapping[str, Any]) -> SelectionPolicy | None:
    """Return an explicitly declared architecture selection policy, if present."""
    contract = _component_requirement_contract(component)
    raw = _text(contract.get("selection_policy") or component.get("selection_policy"))
    if not raw:
        return None
    token = raw.upper().replace("-", "_").replace(" ", "_")
    aliases = {
        "REQUIREMENT_ONLY": SelectionPolicy.REQUIREMENT_ONLY,
        "OPEN": SelectionPolicy.REQUIREMENT_ONLY,
        "PREFERRED": SelectionPolicy.PREFERRED_WITH_FALLBACK,
        "REFERENCE_PREFERRED": SelectionPolicy.PREFERRED_WITH_FALLBACK,
        "PREFERRED_WITH_FALLBACK": SelectionPolicy.PREFERRED_WITH_FALLBACK,
        "EXACT": SelectionPolicy.EXACT_REQUIRED,
        "LOCKED": SelectionPolicy.EXACT_REQUIRED,
        "EXACT_REQUIRED": SelectionPolicy.EXACT_REQUIRED,
    }
    return aliases.get(token)


def preferred_candidate_records(component: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return architecture candidate shortcuts without treating them as proof."""
    contract = _component_requirement_contract(component)
    raw_values = contract.get("preferred_candidates") or component.get("preferred_candidates") or []
    if not isinstance(raw_values, list):
        raw_values = [raw_values]
    output: list[dict[str, Any]] = []
    for raw in raw_values:
        if not isinstance(raw, Mapping):
            continue
        identity = raw.get("identity") if isinstance(raw.get("identity"), Mapping) else raw
        record = deepcopy(dict(identity))
        record["candidate_id"] = _text(raw.get("candidate_id") or raw.get("id"))
        record["label"] = _text(raw.get("label") or record.get("display_name") or record.get("exact_part") or record.get("mpn") or record.get("product_family"))
        # A preference may intentionally be only a commercial display identity
        # while exact manufacturer semantics are still unresolved. Feed that
        # label into discovery as a candidate proposal without fabricating an
        # MPN or granting it authority.
        if record["label"] and not _text(record.get("exact_part")):
            record["exact_part"] = record["label"]
        if _text(record.get("manufacturer_product_number")) and not _text(record.get("product_code")):
            record["product_code"] = _text(record.get("manufacturer_product_number"))
        record["selection_reason"] = _text(raw.get("rationale") or raw.get("selection_reason") or "architecture preferred candidate")
        record["preferred_candidate"] = True
        record["preferred_candidate_locked"] = raw.get("locked") is True
        output.append(record)
    return output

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


_GENERIC_REQUIREMENT_WORDS = {
    "battery", "pack", "lipo", "lifepo4", "lithium", "ion", "polymer", "protected",
    "rechargeable", "esc", "controller", "motor", "brushless", "brushed", "buzzer",
    "module", "external", "generic", "compatible", "compatibility", "firmware", "driver",
    "sensor", "receiver", "transmitter", "vtx", "camera", "gps", "regulator", "converter",
    "fuse", "diode", "tvs", "protection", "chain", "device", "board", "power", "supply",
    "current", "voltage", "capacity", "rating", "rated", "required", "requirement", "series",
    "cell", "cells", "active", "passive", "analog", "digital", "standard", "input", "output",
    "blheli", "blheli32", "dshot", "kv", "mah", "ah", "volt", "volts", "amp", "amps",
    "channel", "channels", "electronic", "speed",
    "in", "and", "reverse", "polarity", "transient", "suppressor", "surge",
    "management", "rail", "reset", "supervisor", "fpv", "video", "status", "lost",
    "drone", "quad", "quadcopter", "four", "in1",
}


def looks_like_implementation_requirement(value: Any) -> bool:
    """Return True for role/specification prose rather than a concrete product.

    This is intentionally conservative.  Manufacturer + exact model/product
    names are accepted elsewhere; pure engineering descriptors remain selection
    requirements even when architecture placed them in ``model``/``exact_part``.
    """
    text = _text(value)
    if not text:
        return False
    lowered = text.casefold().replace("×", "x")
    # Pure electrical configuration tokens are requirements, not orderable
    # identities. Examples include ``4S``, ``4S1P`` and similar cell-topology
    # shorthand. A branded/model MPN may contain these fragments, but a token
    # consisting only of the topology must remain behind SELECT_EXACT_PRODUCT.
    if re.fullmatch(r"\s*\d{1,2}\s*s(?:\s*\d{1,2}\s*p)?\s*", lowered):
        return True
    # Model-generated battery pseudo-SKUs such as ``LP4S1P-2200`` and
    # ``LIPO-4S1P-2200`` encode only cell topology/capacity.  They are useful
    # discovery descriptors but are not externally anchored commercial
    # identities.  Keep them behind SELECT_EXACT_PRODUCT.
    compact_topology = re.sub(r"\s+", "", lowered)
    if re.fullmatch(
        r"(?:li[-_]?po|lipo|lip|lp|battery|pack)?[-_]?\d{1,2}s(?:\d{1,2}p)?[-_]?\d{3,5}(?:mah)?",
        compact_topology,
    ):
        return True
    # Unbranded battery specification prose is also a requirement, not a SKU.
    # Product-discovery models commonly emit strings such as
    # ``14.8V 5000mAh 4S Li-Polymer Battery Pack with PCM``.  Every semantic
    # token in that string describes chemistry/topology/capacity/protection;
    # none identifies a manufacturer or orderable model.  Keep such prose
    # behind SELECT_EXACT_PRODUCT while preserving branded batteries.
    battery_spec = bool(
        re.search(r"\b\d+(?:\.\d+)?\s*v\b", lowered)
        and re.search(r"\b\d{3,6}\s*mah\b", lowered)
        and re.search(r"\b\d{1,2}\s*s(?:\d{1,2}\s*p)?\b", lowered)
        and re.search(r"\b(?:li[- ]?polymer|lipo|li[- ]?ion|battery|pack)\b", lowered)
    )
    if battery_spec:
        battery_scrubbed = re.sub(
            r"\b\d+(?:\.\d+)?\s*(?:v|mv|mah|ah|wh|a|c)\b|\b\d{1,2}\s*s(?:\d{1,2}\s*p)?\b",
            " ", lowered,
        )
        battery_words = [
            token for token in re.findall(r"[a-z0-9]+", battery_scrubbed)
            if token not in {
                "li", "lithium", "polymer", "lipo", "ion", "battery", "pack",
                "cell", "cells", "with", "pcm", "pcb", "bms", "protected",
                "protection", "rechargeable", "high", "discharge", "rate",
                "connector", "lead", "wire", "wires", "balance", "plug",
            } and not token.isdigit()
        ]
        if not battery_words:
            return True
    # Numeric manufacturer product/SKU codes are valid exact identities. Short
    # forms such as ``4S`` are handled above as engineering constraints.
    if re.fullmatch(r"\d{3,}", text):
        return False
    if analyze_implementation_identity({"exact_part": text}).get("composite"):
        return True
    if re.search(r"\bblheli(?:[_\s-]*32)?(?:[_\s-]*compatible)?\b", lowered):
        normalized_blheli = re.sub(r"\b\d+\s*in\s*\d+\b|\b\d+in\d+\b", " ", lowered)
        normalized_blheli = re.sub(
            r"\b\d+(?:\.\d+)?\s*(?:a|v|s|w|mah|ah|c|kv|rpm)\b",
            " ",
            normalized_blheli,
        )
        productish = [
            token for token in re.findall(r"[a-z0-9]+", normalized_blheli)
            if token not in _GENERIC_REQUIREMENT_WORDS and not token.isdigit()
        ]
        if not productish:
            return True
    scrubbed = re.sub(
        r"\b\d+(?:\.\d+)?\s*(?:mv|kv|v|ma|a|mw|kw|w|mah|ah|khz|mhz|ghz|hz|rpm|mm|cm|inches|inch|in|wh|ohm|kohm|c)\b",
        " ", lowered,
    )
    scrubbed = re.sub(r"\b\d+\s*s\b", " ", scrubbed)
    scrubbed = re.sub(r"\b\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?(?:\s*x\s*\d+(?:\.\d+)?)?\s*(?:mm|cm|in)?\b", " ", scrubbed)
    tokens = [token for token in re.findall(r"[a-z0-9]+", scrubbed) if token and not token.isdigit()]
    meaningful = [token for token in tokens if token not in _GENERIC_REQUIREMENT_WORDS]
    return not meaningful


def explicit_requirement_text(component: Mapping[str, Any]) -> str:
    metadata = _mapping(component.get("metadata"))
    contract = _component_requirement_contract(component)
    explicit = _text(contract.get("description")) or _text(
        component.get("implementation_requirement")
        if not isinstance(component.get("implementation_requirement"), Mapping)
        else _mapping(component.get("implementation_requirement")).get("description")
    )
    if explicit:
        return explicit
    # Compatibility schemas sometimes placed the requirement prose in an exact-
    # identity field. Preserve that text as the requirement while keeping the
    # physical identity fields empty.
    for raw in (component.get("exact_part"), component.get("model"), component.get("model_number")):
        text = _text(raw)
        if text and looks_like_implementation_requirement(text):
            return text
    return _text(
        component.get("part_search_query")
        or component.get("selection_requirement")
        or metadata.get("part_search_query")
        or component.get("description")
        or component.get("label")
        or component.get("name")
        or component.get("canonical_role")
        or component.get("type")
        or component.get("kind")
    )


def normalize_selection_constraints(
    component: Mapping[str, Any],
    constraints: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize explicit structured constraints plus facts stated in requirement prose.

    Text parsing only promotes literal engineering values/classes present in the
    architecture phrase; it never invents performance targets.
    """
    output = deepcopy(dict(constraints or {}))
    policy = architecture_selection_policy(component)
    contract = _component_requirement_contract(component)
    raw_contract_hard = contract.get("hard_constraints")
    has_typed_hard_contract = bool(
        isinstance(raw_contract_hard, Mapping) and raw_contract_hard
        or isinstance(raw_contract_hard, list) and any(isinstance(item, Mapping) for item in raw_contract_hard)
    )
    # Legacy payloads historically encoded engineering requirements and product
    # identity/description prose in the same fields.  Once architecture emits an
    # explicit typed hard-constraint contract, that contract is authoritative:
    # descriptive prose may explain the role (for example "drives brushless
    # propulsion motors") but must not silently create new hard constraints on
    # the implementation itself. Text parsing remains only a legacy fallback.
    legacy_identity_text = [] if policy is not None else [
        _text(component.get("model")),
        _text(component.get("exact_part")),
    ]
    text = "" if has_typed_hard_contract else " ".join(filter(None, [
        explicit_requirement_text(component),
        *legacy_identity_text,
        _text(component.get("selection_requirement")),
    ]))
    lowered = text.casefold()

    if "series_cells" not in output:
        match = re.search(r"\b(\d{1,2})\s*s\b", lowered)
        if match:
            output["series_cells"] = int(match.group(1))
    if "chemistry" not in output:
        if re.search(r"\b(?:lipo|li[- ]?poly|lithium polymer)\b", lowered):
            output["chemistry"] = "lipo"
        elif re.search(r"\b(?:lifepo4|lithium iron phosphate)\b", lowered):
            output["chemistry"] = "lifepo4"
        elif re.search(r"\b(?:li[- ]?ion|lithium ion)\b", lowered):
            output["chemistry"] = "li_ion"
    if "capacity_mah" not in output:
        match = re.search(r"\b(\d+(?:\.\d+)?)\s*mah\b", lowered)
        if match:
            output["capacity_mah"] = float(match.group(1))
    if "min_discharge_c" not in output:
        match = re.search(r"\b(\d+(?:\.\d+)?)\s*c\b", lowered)
        if match and "mah" in lowered:
            output["min_discharge_c"] = float(match.group(1))
    if "motor_kv" not in output:
        match = re.search(r"\b(\d+(?:\.\d+)?)\s*kv\b", lowered)
        if match:
            output["motor_kv"] = float(match.group(1))
    if "motor_type" not in output:
        if "brushless" in lowered:
            output["motor_type"] = "brushless"
        elif re.search(r"\bbrushed\s+motor\b", lowered):
            output["motor_type"] = "brushed"
    if "firmware_compatibility" not in output:
        if re.search(r"\bblheli(?:[_\s-]*32)?\b", lowered):
            output["firmware_compatibility"] = "blheli"
    if "protocol_compatibility" not in output:
        dshot = re.search(r"\bdshot\s*(\d+)?\b", lowered)
        if dshot:
            output["protocol_compatibility"] = f"dshot{dshot.group(1) or ''}"
    if "output_topology" not in output:
        if re.search(r"\bopen[- ]drain\b", lowered):
            output["output_topology"] = "open_drain"
        elif re.search(r"\bpush[- ]pull\b", lowered):
            output["output_topology"] = "push_pull"

    # Preserve the explicit typed architecture contract before falling back to
    # legacy structured selection fields.
    structured = {}
    if isinstance(raw_contract_hard, Mapping):
        structured.update(dict(raw_contract_hard))
    elif isinstance(raw_contract_hard, list):
        for item in raw_contract_hard:
            if isinstance(item, Mapping) and _text(item.get("field")):
                structured[_text(item.get("field"))] = item.get("expected")
    # Once architecture supplies a typed hard-constraint contract it owns the
    # complete hard-constraint surface. Legacy projections may contain stale
    # fields from an earlier architecture revision; merging them here can create
    # phantom blockers (for example an ESC inheriting motor_type merely because
    # its role prose mentions brushless motors). Legacy structured fields remain
    # a compatibility fallback only when no typed contract exists.
    if not has_typed_hard_contract:
        for key in ("selection_constraints", "hard_constraints", "implementation_constraints", "electrical_constraints"):
            structured.update(_mapping(component.get(key)))
    aliases = {
        "cell_count": "series_cells",
        "cells": "series_cells",
        "battery_chemistry": "chemistry",
        "capacity_mah": "capacity_mah",
        "minimum_capacity_mah": "min_capacity_mah",
        "min_capacity_mah": "min_capacity_mah",
        "discharge_c": "min_discharge_c",
        "minimum_discharge_c": "min_discharge_c",
        "min_discharge_c": "min_discharge_c",
        "kv": "motor_kv",
        "motor_kv": "motor_kv",
        "required_kv": "motor_kv",
        "min_kv": "motor_kv_min",
        "minimum_kv": "motor_kv_min",
        "max_kv": "motor_kv_max",
        "maximum_kv": "motor_kv_max",
        "firmware": "firmware_compatibility",
        "firmware_compatibility": "firmware_compatibility",
        "protocol_compatibility": "protocol_compatibility",
        "output_topology": "output_topology",
        "required_output_topology": "output_topology",
        "motor_type": "motor_type",
        "chemistry": "chemistry",
    }
    for source_key, target_key in aliases.items():
        if target_key in output or structured.get(source_key) in (None, "", [], {}):
            continue
        value = structured.get(source_key)
        if target_key in {"series_cells"}:
            number = _float(value)
            if number is not None:
                output[target_key] = int(number)
        elif target_key in {"capacity_mah", "min_capacity_mah", "min_discharge_c", "motor_kv", "motor_kv_min", "motor_kv_max"}:
            number = _float(value)
            if number is not None:
                output[target_key] = number
        else:
            output[target_key] = _token(value)
    return output


def implementation_requirement_record(
    component: Mapping[str, Any],
    *,
    implementation_level: str,
    constraints: Mapping[str, Any],
    exact_identity: str = "",
) -> dict[str, Any]:
    description = explicit_requirement_text(component)
    role = _text(component.get("canonical_role") or component.get("role") or component.get("type") or component.get("kind") or component.get("category"))
    policy = architecture_selection_policy(component)
    preferred = preferred_candidate_records(component)
    return {
        "kind": "implementation_requirement",
        "description": description,
        "physical_role": role,
        "implementation_level": _text(implementation_level),
        "requires_product_selection": not bool(_text(exact_identity)),
        "source_component_id": _text(component.get("id")),
        "selection_constraints": deepcopy(dict(constraints or {})),
        "selection_policy": policy.value if policy is not None else "",
        "preferred_candidates": deepcopy(preferred),
    }


def _configuration_shorthand_identity(value: Any) -> bool:
    compact = re.sub(r"[^A-Za-z0-9]", "", _text(value)).casefold()
    return bool(
        re.fullmatch(r"\d+in\d+", compact)
        or re.fullmatch(r"\d+s\d+p", compact)
        or re.fullmatch(r"\d+x\d+", compact)
    )


def exact_identity_record(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Return one typed exact commercial identity expression as a legacy record.

    Exactness and authority are separate. A model may propose an MPN-shaped
    identity, but the record remains ``UNANCHORED`` until an external source binds
    it. Product-family-only records never cross this exact-identity gate.
    """
    metadata = _mapping(candidate.get("metadata"))
    requirement = _mapping(candidate.get("implementation_requirement"))
    selection_query = _text(candidate.get("part_search_query") or metadata.get("part_search_query"))
    requires_selection = requirement.get("requires_product_selection") is True

    explicit_identity = _text(
        candidate.get("mpn")
        or candidate.get("manufacturer_part_number")
        or candidate.get("manufacturer_product_number")
        or candidate.get("product_code")
        or candidate.get("model_number")
        or candidate.get("ordering_code")
        or candidate.get("catalog_sku")
        or candidate.get("exact_part")
    )
    explicit_is_concrete = bool(explicit_identity and not looks_like_implementation_requirement(explicit_identity))
    if (selection_query or requires_selection) and not explicit_is_concrete:
        return {}

    identity = resolve_part_identity(
        candidate,
        display_query=_text(candidate.get("exact_part") or candidate.get("name")),
        allow_display_proposal=False,
    )
    if identity is None or not identity.has_exact_expression:
        # Compatibility boundary for non-commercial local/open hardware. These
        # records are exact physical assemblies but are intentionally not forced
        # into a manufacturer commercial identity mode.
        source_kind = _token(candidate.get("source_kind") or candidate.get("selection_source"))
        anchored_identity = _text(candidate.get("exact_part") or candidate.get("product_name") or candidate.get("name"))
        has_external_anchor = bool(
            _mapping(candidate.get("evidence"))
            or candidate.get("evidence_records")
            or candidate.get("evidence_ids")
        )
        if (
            source_kind in {"reference_design", "user_verified", "open_source"}
            and anchored_identity
            and has_external_anchor
            and not looks_like_implementation_requirement(anchored_identity)
        ):
            return {
                "kind": "selected_exact_identity",
                "manufacturer": _text(candidate.get("manufacturer")),
                "canonical_manufacturer": _text(candidate.get("canonical_manufacturer") or candidate.get("manufacturer")),
                "mpn": _text(candidate.get("mpn") or candidate.get("manufacturer_part_number")),
                "manufacturer_product_number": _text(candidate.get("manufacturer_product_number")),
                "product_code": _text(candidate.get("product_code") or candidate.get("model_number")),
                "orderable_variant": _text(candidate.get("orderable_variant")),
                "ordering_code": _text(candidate.get("ordering_code")),
                "catalog_sku": _text(candidate.get("catalog_sku")),
                "exact_part": anchored_identity,
                "product_family": _text(candidate.get("product_family")),
                "variant_attributes": deepcopy(_mapping(candidate.get("variant_attributes"))),
                "package_variant": _text(candidate.get("package_variant")),
                "display_description": anchored_identity,
                "identity_mode": "",
                "identity_binding_status": "EXACT_BOUND",
                "identity_authority": "UNKNOWN",
                "identity_aliases": [],
                "identity_evidence_refs": list(candidate.get("evidence_ids") or []),
            }
        return {}

    primary = identity.exact_identifier or identity.display_name
    if _configuration_shorthand_identity(primary):
        return {}
    if primary and looks_like_implementation_requirement(primary):
        return {}
    exact_part = _text(identity.display_name or primary)
    if exact_part and analyze_implementation_identity({**deepcopy(dict(candidate)), "exact_part": exact_part}).get("composite"):
        return {}

    # Discovery-model output may express a plausible SKU, but short family-like
    # tokens remain unanchored proposals rather than exact physical selections.
    source_kind = _text(candidate.get("source_kind") or candidate.get("selection_source")).casefold()
    source_provider = _text(candidate.get("source_provider") or candidate.get("provider")).casefold()
    discovery_unverified = bool(
        candidate.get("candidate_discovery_unverified") is True
        or source_kind == "model"
        or source_provider == "candidate_discovery"
    )
    if discovery_unverified and identity.binding_status is IdentityBindingStatus.UNANCHORED:
        token = _text(identity.exact_identifier or identity.display_name)
        compact_identity = re.sub(r"[^A-Za-z0-9]", "", token)
        single_token = len(re.findall(r"[A-Za-z0-9]+", token)) == 1
        short_family_shape = bool(
            re.fullmatch(r"[A-Za-z]{1,8}\d{1,3}[A-Za-z]{0,4}", compact_identity)
            or re.fullmatch(r"[A-Za-z]{2,8}\d{1,4}", compact_identity)
        )
        if single_token and short_family_shape:
            return {}

    legacy = part_identity_to_legacy(identity)
    return {
        "kind": "selected_exact_identity",
        "manufacturer": identity.manufacturer,
        "canonical_manufacturer": identity.canonical_manufacturer,
        "mpn": identity.mpn,
        "manufacturer_product_number": identity.manufacturer_product_number,
        "product_code": _text(legacy.get("product_code")),
        "orderable_variant": _text(legacy.get("orderable_variant")),
        "ordering_code": identity.ordering_code,
        "catalog_sku": identity.catalog_sku,
        "exact_part": _text(legacy.get("exact_part") or exact_part or primary),
        "product_family": identity.product_family,
        "variant_attributes": identity.variant_mapping,
        "package_variant": identity.package_variant,
        "display_description": _text(identity.display_name or exact_part or primary),
        "identity_mode": identity.mode.value,
        "identity_binding_status": identity.binding_status.value,
        "identity_authority": identity.authority.name,
        "identity_aliases": list(identity.aliases),
        "identity_evidence_refs": list(identity.identity_evidence_refs),
    }


def concrete_exact_identity_record(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Return the canonical exact-product identity used by proof scheduling.

    ``implementation_identity`` is intentionally permissive because legacy data may
    carry useful model/stable labels.  Electrical proof scheduling needs a stricter
    predicate: requirement prose must never advance to VERIFY_MANUFACTURER, and
    PCB-mounted bare/discrete/connector parts must have an orderable MPN/product
    code before manufacturer proof begins.  A previously typed
    ``selected_exact_identity`` is folded back into the top-level record so partial
    refreshes cannot accidentally lose the concrete identity.
    """
    merged = deepcopy(dict(candidate or {}))
    selected = _mapping(merged.get("selected_exact_identity"))
    requirement = _mapping(merged.get("implementation_requirement"))
    strong_explicit_identity = _text(
        merged.get("mpn")
        or merged.get("manufacturer_part_number")
        or merged.get("product_code")
        or merged.get("model_number")
        or merged.get("orderable_variant")
    )
    # Old checkpoints may contain a typed ``selected_exact_identity`` that was
    # created before the requirement/exact-product split was hardened. Do not let
    # that wrapper self-authenticate generic prose such as ``4-channel 4-in-1
    # electronic speed controller`` or configuration shorthand such as ``4S1P``.
    selected_strong_code = _text(
        selected.get("mpn")
        or selected.get("manufacturer_part_number")
        or selected.get("product_code")
        or selected.get("orderable_variant")
    )
    if _configuration_shorthand_identity(selected_strong_code):
        selected_strong_code = ""
    selected_exact_text = _text(
        selected.get("exact_part")
        or selected.get("display_description")
        or selected.get("model")
        or selected_strong_code
    )
    selected_manufacturer = _text(selected.get("manufacturer"))
    selected_is_concrete = bool(
        selected
        and (
            selected_strong_code
            or (
                selected_manufacturer
                and selected_exact_text
                and not looks_like_implementation_requirement(selected_exact_text)
            )
        )
    )
    if selected and not selected_is_concrete:
        selected = {}
        merged["selected_exact_identity"] = {}
    # If architecture explicitly says product selection is still required, a
    # descriptive ``exact_part``/stable/model label is not enough to cross the
    # identity gate. A genuinely concrete typed SelectedExactIdentity or an
    # explicit orderable code is required to prove that selection happened.
    if requirement.get("requires_product_selection") is True and not selected and not strong_explicit_identity:
        return {}
    for key in (
        "manufacturer", "mpn", "product_code", "orderable_variant", "exact_part",
        "product_family", "package_variant", "display_description",
    ):
        if not _text(merged.get(key)) and _text(selected.get(key)):
            merged[key] = selected.get(key)

    record = exact_identity_record(merged)
    if not record:
        source_kind = _token(merged.get("source_kind") or merged.get("selection_source"))
        anchored_identity = _text(merged.get("exact_part") or merged.get("product_name") or merged.get("name"))
        has_external_anchor = bool(
            _mapping(merged.get("evidence"))
            or merged.get("evidence_records")
            or merged.get("evidence_ids")
        )
        if (
            source_kind in {"reference_design", "user_verified", "open_source"}
            and anchored_identity
            and has_external_anchor
            and not looks_like_implementation_requirement(anchored_identity)
        ):
            record = {
                "kind": "selected_exact_identity",
                "manufacturer": _text(merged.get("manufacturer")),
                "mpn": _text(merged.get("mpn") or merged.get("manufacturer_part_number")),
                "product_code": _text(merged.get("product_code") or merged.get("model_number")),
                "orderable_variant": _text(merged.get("orderable_variant")),
                "exact_part": anchored_identity,
                "product_family": _text(merged.get("product_family")),
                "package_variant": _text(merged.get("package_variant")),
                "display_description": anchored_identity,
            }
        else:
            return {}

    level = _token(
        merged.get("implementation_level")
        or merged.get("implementation_class")
        or merged.get("module_classification")
        or merged.get("component_form")
    )
    # Bare PCB-mounted parts and connectors must be orderable identities. A
    # manufacturer-qualified marketing name is not sufficient for a diode/fuse/TVS
    # or IC because package/pin evidence must bind to one exact ordering code.
    if level in {"bare_ic", "discrete_component", "connector"}:
        if not _text(record.get("mpn") or record.get("product_code") or record.get("orderable_variant")):
            return {}
    return record


def has_concrete_exact_identity(candidate: Mapping[str, Any]) -> bool:
    return bool(concrete_exact_identity_record(candidate))


def physical_role_mismatch_reason(component: Mapping[str, Any], candidate: Mapping[str, Any]) -> str:
    """Return a deterministic rejection reason for obvious role/category mismatches.

    This is intentionally a *negative* gate only.  It never proves that a
    candidate is electrically compatible; it merely prevents a clearly unrelated
    product category (for example an LDO regulator) from satisfying a discrete
    reverse-polarity-diode role because its MPN happened to rank highly in a
    distributor result.
    """
    role_text = " ".join(filter(None, [
        _text(component.get("canonical_role")),
        _text(component.get("role")),
        _text(component.get("type")),
        _text(component.get("kind")),
        explicit_requirement_text(component),
    ])).casefold()
    descriptive_text = " ".join(filter(None, [
        _text(candidate.get("category")),
        _text(candidate.get("part_type")),
        _text(candidate.get("description")),
        _text(candidate.get("product_description")),
        _text(candidate.get("short_description")),
        _text(candidate.get("name")),
    ])).casefold()
    identity_text = _text(candidate.get("exact_part") or candidate.get("mpn")).casefold()
    candidate_text = " ".join(filter(None, [descriptive_text, identity_text]))
    if not role_text or not candidate_text:
        return ""

    negative_categories = {
        "fuse": r"\b(?:regulator|ldo|converter|microcontroller|mcu|supervisor|amplifier|op[- ]?amp|transceiver)\b",
        "tvs": r"\b(?:regulator|ldo|converter|microcontroller|mcu|supervisor|amplifier|op[- ]?amp|transceiver)\b",
        "diode": r"\b(?:regulator|ldo|converter|microcontroller|mcu|supervisor|amplifier|op[- ]?amp|transceiver)\b",
    }
    expected_markers = {
        "fuse": r"\b(?:fuse|polyfuse|resettable)\b",
        "tvs": r"\b(?:tvs|transient|suppressor|zener|avalanche diode|esd|electrostatic discharge|surge protection|transient protection)\b",
        # Reverse-polarity protection may legitimately use a diode or MOSFET.
        "diode": r"\b(?:diode|schottky|rectifier|mosfet|fet)\b",
    }
    role = ""
    if re.search(r"\b(?:tvs|transient voltage suppressor|surge suppressor)\b", role_text):
        role = "tvs"
    elif re.search(r"\bfuse\b", role_text):
        role = "fuse"
    elif re.search(r"\b(?:reverse polarity diode|blocking diode|diode)\b", role_text):
        role = "diode"
    if not role:
        return ""

    # Distributor descriptions are often sparse, while standard TVS/ESD ordering
    # codes themselves carry a strong *category* prefix.  This is only a negative
    # role gate (never ratings/compatibility proof): accept common protection-family
    # prefixes such as ESD108, DESD..., PESD..., SMAJ/SMBJ/SMCJ, then require the
    # normal authoritative evidence pipeline to prove voltage/current constraints.
    normalized_identity_token = re.sub(r"[^a-z0-9]", "", identity_text)
    identity_role_hint = bool(
        role == "tvs"
        and re.match(r"^(?:d?esd|pesd|tvs|smaj|smbj|smcj|smfj|p6ke|15ke)", normalized_identity_token)
    )

    # Distributor identities must carry enough product metadata to establish that
    # they even belong to the requested physical category. An opaque MPN alone
    # (for example AP2202K-5.0TRG1) must never inherit the architecture role and
    # pass selection merely because the distributor API omitted its description.
    # This is still a negative selection boundary: it does not prove electrical
    # compatibility, it only rejects category-unverifiable distributor results.
    provider_token = _text(candidate.get("provider") or candidate.get("source_provider")).casefold()
    source_token = _text(candidate.get("source_kind")).casefold()
    distributor_candidate = source_token == "distributor" or provider_token in {"digikey", "mouser"}

    # A distributor result can be metadata-poor even after the *same exact
    # identity* has already been bound to authoritative manufacturer content.
    # The role gate is intentionally a negative gate (see docstring), so an
    # absent distributor category must not invalidate stronger durable evidence.
    # Explicit negative text (e.g. ``low dropout regulator`` for a diode role)
    # still rejects the candidate and therefore preserves the AP2202 safeguard.
    evidence = candidate.get("evidence") if isinstance(candidate.get("evidence"), Mapping) else {}
    durable_records = []
    if isinstance(evidence.get("evidence_records"), list):
        durable_records.extend(evidence.get("evidence_records") or [])
    if isinstance(candidate.get("evidence_records"), list):
        durable_records.extend(candidate.get("evidence_records") or [])
    authoritative_bound_identity = any(
        isinstance(record, Mapping)
        and _text(record.get("authority")).casefold() == "manufacturer"
        and record.get("verified_domain") is True
        and _text(record.get("identity_binding")).casefold() in {"exact_product", "product_family_variant"}
        and bool(_text(record.get("content_hash") or record.get("document_hash")))
        for record in durable_records
    )
    if distributor_candidate:
        # For simple protection roles, distributor metadata is a category boundary,
        # not merely a ranking hint.  An exact MPN is insufficient if the returned
        # description/category does not positively establish the requested physical
        # class.  This closes the AP2202 failure mode where a regulator lived under a
        # broad PMIC/IC category that contained none of the explicit negative tokens.
        # A legitimate fuse/TVS/diode result normally carries one of the positive
        # class markers in its distributor description/category.
        if re.search(negative_categories[role], descriptive_text):
            return (
                f"PHYSICAL_ROLE_CATEGORY_MISMATCH: candidate description is inconsistent with required {role} role."
            )
        if not descriptive_text and not re.search(expected_markers[role], identity_text) and not identity_role_hint:
            if authoritative_bound_identity:
                # Missing distributor metadata cannot demote the same exact identity
                # after it has already been bound to manufacturer-controlled content.
                # Explicit contradictory distributor text is still handled above.
                return ""
            return (
                f"PHYSICAL_ROLE_CATEGORY_UNVERIFIED: distributor candidate lacks product category/description for required {role} role."
            )
        if not re.search(expected_markers[role], candidate_text) and not identity_role_hint:
            if authoritative_bound_identity:
                # The distributor record is incomplete, not contradictory. Keep
                # the exact manufacturer-bound candidate in the proof DAG instead
                # of incorrectly forcing replacement.
                return ""
            return (
                f"PHYSICAL_ROLE_CATEGORY_UNVERIFIED: distributor metadata does not positively identify the candidate as the required {role} class."
            )

    if re.search(expected_markers[role], candidate_text):
        return ""
    if re.search(negative_categories[role], candidate_text):
        return (
            f"PHYSICAL_ROLE_CATEGORY_MISMATCH: candidate description is inconsistent with required {role} role."
        )
    return ""


def candidate_identity_record(candidate: Mapping[str, Any]) -> dict[str, Any]:
    record = concrete_exact_identity_record(candidate)
    if not record:
        return {}
    record = deepcopy(record)
    record["kind"] = "candidate_identity"
    return record

_GENERIC_PHYSICAL_ROLE_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("fuse", re.compile(r"\b(?:fuse|polyfuse|resettable fuse)\b", re.I), "series_protection"),
    ("diode", re.compile(r"\b(?:diode|reverse polarity diode|blocking diode)\b", re.I), "series_protection"),
    ("tvs", re.compile(r"\b(?:tvs|transient voltage suppressor|surge suppressor|esd(?: protection)?|electrostatic discharge)\b", re.I), "shunt_protection"),
    ("resistor", re.compile(r"\bresistor\b", re.I), "series_or_bias"),
    ("capacitor", re.compile(r"\bcapacitor\b", re.I), "shunt_or_filter"),
    ("inductor", re.compile(r"\binductor\b", re.I), "series_filter"),
    ("mosfet", re.compile(r"\bmosfet\b", re.I), "switching_or_protection"),
)


def _generic_composite_roles(value: Any) -> list[tuple[str, str, str]]:
    text = _text(value)
    if not text or not re.search(r"\s(?:\+|plus|and)\s", text, re.I):
        return []
    segments = [
        _text(item)
        for item in re.split(r"\s+(?:\+|plus|and)\s+", text, flags=re.I)
        if _text(item)
    ]
    if len(segments) < 2:
        return []
    roles: list[tuple[str, str, str]] = []
    for segment in segments:
        matched = next((item for item in _GENERIC_PHYSICAL_ROLE_PATTERNS if item[1].search(segment)), None)
        if not matched:
            return []
        # Concrete orderable/model-like codes indicate a multi-product bundle;
        # that remains an architecture blocker rather than being rewritten here.
        compact_tokens = re.findall(r"[A-Za-z0-9._/-]+", segment)
        if any(re.search(r"[A-Za-z]", token) and re.search(r"\d", token) for token in compact_tokens):
            return []
        roles.append((matched[0], segment, matched[2]))
    return roles


def _component_composite_requirement(component: Mapping[str, Any]) -> tuple[str, list[tuple[str, str, str]]]:
    for key in ("exact_part", "model", "model_number", "product_name", "part_search_query", "implementation_requirement"):
        raw = component.get(key)
        if isinstance(raw, Mapping):
            raw = raw.get("description")
        roles = _generic_composite_roles(raw)
        if roles:
            return _text(raw), roles
    return "", []


def expand_composite_requirement_source(source: Mapping[str, Any]) -> dict[str, Any]:
    """Split bounded generic multi-device requirements for Electrical Realization.

    This is a downstream safety backstop for legacy architecture records. It does
    not invent MPNs or claim evidence.  Every split role remains an unresolved
    ``implementation_requirement`` and carries explicit connectivity semantics.
    Existing incoming/outgoing relationships are moved to the first/last series
    elements when that orientation is present; shunt elements are represented as
    branches from the protected node with an explicit return-path requirement.
    """
    prepared = deepcopy(dict(source or {}))
    has_system_model = isinstance(prepared.get("system_model"), Mapping)
    canonical_source = prepared.get("system_model") if has_system_model else prepared
    canonical = deepcopy(dict(canonical_source))
    if has_system_model:
        prepared["system_model"] = canonical
    components = [deepcopy(dict(item)) for item in canonical.get("components") or [] if isinstance(item, Mapping)]
    connections = [deepcopy(dict(item)) for item in canonical.get("connections") or prepared.get("connections") or [] if isinstance(item, Mapping)]
    existing_ids = {_text(item.get("id")) for item in components if _text(item.get("id"))}
    output_components: list[dict[str, Any]] = []
    split_metadata: list[dict[str, Any]] = []

    for component in components:
        component_id = _text(component.get("id"))
        raw, roles = _component_composite_requirement(component)
        if not component_id or not roles:
            output_components.append(component)
            continue

        split_ids: list[str] = []
        split_components: list[dict[str, Any]] = []
        for index, (role_name, description, connectivity_role) in enumerate(roles, start=1):
            base_id = f"{component_id}__{role_name}"
            split_id = base_id
            suffix = 2
            while split_id in existing_ids:
                split_id = f"{base_id}_{suffix}"
                suffix += 1
            existing_ids.add(split_id)
            split_ids.append(split_id)
            split_component = deepcopy(component)
            split_component["id"] = split_id
            split_component["label"] = description
            split_component["name"] = description
            split_component["role"] = role_name
            split_component["canonical_role"] = role_name
            split_component["type"] = role_name.title() if role_name != "tvs" else "TVS Diode"
            split_component["part_search_query"] = description
            for key in (
                "exact_part", "mpn", "manufacturer_part_number", "manufacturerPartNumber",
                "part_number", "product_code", "model", "model_number", "product_name",
                "normalized_identity", "part_selection",
            ):
                split_component.pop(key, None)
            selection_constraints = _mapping(split_component.get("selection_constraints"))
            selection_constraints["connectivity_role"] = connectivity_role
            split_component["selection_constraints"] = selection_constraints
            split_component["implementation_requirement"] = {
                "kind": "implementation_requirement",
                "description": description,
                "physical_role": role_name,
                "requires_product_selection": True,
                "source_component_id": component_id,
            }
            split_component["composite_requirement_split"] = {
                "source_component_id": component_id,
                "source_text": raw,
                "index": index,
                "count": len(roles),
                "connectivity_role": connectivity_role,
            }
            split_components.append(split_component)

        series_ids = [
            split_id for split_id, (_, _, connectivity_role) in zip(split_ids, roles)
            if connectivity_role.startswith("series")
        ]
        first_series = series_ids[0] if series_ids else split_ids[0]
        last_series = series_ids[-1] if series_ids else split_ids[-1]

        for connection in connections:
            if _text(connection.get("to")) == component_id:
                connection["to"] = first_series
                connection["composite_requirement_rewired_from"] = component_id
            if _text(connection.get("target_component_id")) == component_id:
                connection["target_component_id"] = first_series
                connection["composite_requirement_rewired_from"] = component_id
            if _text(connection.get("from")) == component_id:
                connection["from"] = last_series
                connection["composite_requirement_rewired_from"] = component_id
            if _text(connection.get("source_component_id")) == component_id:
                connection["source_component_id"] = last_series
                connection["composite_requirement_rewired_from"] = component_id

        for left, right in zip(series_ids, series_ids[1:]):
            connections.append({
                "id": f"{component_id}__series__{left}__{right}",
                "from": left,
                "to": right,
                "relationship_type": "derived_series_protection_connectivity",
                "source_of_truth": "composite_requirement_split",
                "requires_electrical_validation": True,
            })
        protected_node = last_series
        for split_id, (_, _, connectivity_role) in zip(split_ids, roles):
            if connectivity_role.startswith("shunt"):
                connections.append({
                    "id": f"{component_id}__shunt__{split_id}",
                    "from": protected_node,
                    "to": split_id,
                    "relationship_type": "derived_shunt_protection_branch",
                    "source_of_truth": "composite_requirement_split",
                    "requires_return_connection": True,
                    "return_role": "power_return",
                    "requires_electrical_validation": True,
                })
        output_components.extend(split_components)
        derived_connection_ids = [
            f"{component_id}__series__{left}__{right}"
            for left, right in zip(series_ids, series_ids[1:])
        ]
        derived_connection_ids.extend(
            f"{component_id}__shunt__{split_id}"
            for split_id, (_, _, connectivity_role) in zip(split_ids, roles)
            if connectivity_role.startswith("shunt")
        )
        split_metadata.append({
            "source_component_id": component_id,
            "source_text": raw,
            "split_component_ids": split_ids,
            "series_component_ids": series_ids,
            "protected_node_component_id": protected_node,
            "derived_connection_ids": derived_connection_ids,
        })

    canonical["components"] = output_components
    canonical["connections"] = connections
    if has_system_model:
        prepared["system_model"] = canonical
        if "connections" in prepared:
            prepared["connections"] = deepcopy(connections)
    else:
        prepared["components"] = output_components
        prepared["connections"] = connections
    if split_metadata:
        prepared["electrical_composite_requirement_splits"] = split_metadata
    return prepared
