"""Implementation-class-specific proof rules for exact electrical hardware.

These rules define what it means for an implementation selection to be ready for
physical-terminal hydration. They intentionally distinguish bare silicon from
commercial boards/modules and external/user-supplied devices instead of forcing
all hardware through a distributor-style manufacturer+MPN contract.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from .models import ImplementationClass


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


def implementation_identity(record: Mapping[str, Any]) -> str:
    """Return the selected exact/orderable identity, never a family display label."""
    documentation = _mapping(record.get("documentation"))
    normalized = _mapping(record.get("normalized_identity"))
    return _text(
        record.get("mpn")
        or normalized.get("mpn")
        or record.get("orderable_variant")
        or normalized.get("orderable_variant")
        or record.get("product_code")
        or record.get("manufacturer_product_number")
        or documentation.get("mpn")
        or normalized.get("exact_product")
        or record.get("exact_part")
        or normalized.get("model")
        or record.get("model")
        or record.get("stable_identity")
    )


def _evidence_records(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    evidence = _mapping(record.get("evidence"))
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in [*_list(record.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        key = _text(item.get("evidence_id") or item.get("id") or item.get("source_url"))
        if not key or key in seen:
            continue
        seen.add(key)
        output.append(item)
    return output


def _has_evidence(record: Mapping[str, Any]) -> bool:
    evidence = _mapping(record.get("evidence"))
    return bool(
        _evidence_records(record)
        or [item for item in _list(record.get("evidence_ids")) if _text(item)]
        or [item for item in _list(evidence.get("evidence_ids")) if _text(item)]
        or _text(evidence.get("document_hash"))
        or _text(record.get("evidence_revision"))
    )




def _has_authoritative_evidence(record: Mapping[str, Any]) -> bool:
    """Return True only for evidence with an explicit trusted authority path."""
    source_kind = _token(record.get("source_kind") or record.get("selection_source"))
    for item in _evidence_records(record):
        authority = _token(item.get("authority"))
        if authority == "manufacturer":
            if (
                _token(item.get("identity_binding")) in {"exact_product", "product_family_variant"}
                and _text(item.get("content_hash"))
                and (item.get("verified_domain") is True or item.get("document_authorship_verified") is True)
            ):
                return True
        if authority in {"approved_reference", "user_verified"}:
            return True
    if source_kind in {"reference_design", "user_verified"} and _has_evidence(record):
        return True
    # Backward compatibility for manufacturer records predating durable
    # EvidenceRecord promotion: only allow when the manufacturer URL/domain was
    # independently trusted. A random/mirrored PDF hash alone is insufficient.
    if source_kind == "manufacturer" and record.get("manufacturer_domain_trusted") is True and _has_evidence(record):
        return True
    return False


def _explicit_external(item: Any) -> bool:
    if not isinstance(item, Mapping):
        return False
    scope = _token(item.get("accessibility") or item.get("classification") or item.get("scope") or item.get("external_internal_classification"))
    return item.get("external") is True or item.get("externally_accessible") is True or scope in {
        "external", "externally_accessible", "user_accessible", "connector", "pad", "pigtail",
    }


def _has_terminal_contract(record: Mapping[str, Any]) -> bool:
    evidence = _mapping(record.get("evidence"))
    connector = _mapping(record.get("connector_contract") or record.get("connector_specification") or record.get("connector_spec"))
    level = _token(record.get("implementation_level") or record.get("implementation_class") or record.get("module_classification"))

    if level in {ImplementationClass.BARE_IC.value, ImplementationClass.DISCRETE_COMPONENT.value}:
        return any(isinstance(item, Mapping) for item in _list(evidence.get("package_pins") or evidence.get("pinout")))

    if level == ImplementationClass.CONNECTOR.value:
        if any(isinstance(item, Mapping) for item in _list(evidence.get("connector_terminals") or evidence.get("external_pads"))):
            return True
        if any(isinstance(item, Mapping) for item in _list(evidence.get("pinout"))):
            return True

    if level in {
        ImplementationClass.PREBUILT_MODULE.value, ImplementationClass.BOARD_MODULE.value,
        ImplementationClass.EXTERNAL_DEVICE.value, ImplementationClass.USER_SUPPLIED_DEVICE.value,
    }:
        for key in ("external_pads", "external_connectors", "external_terminal_labels", "connector_terminals", "pigtail_terminals", "verified_physical_terminals"):
            if any(isinstance(item, Mapping) for item in _list(evidence.get(key) or record.get(key))):
                return True
        # Legacy module pinout/module_pins do not prove a wiring contract unless
        # each accepted record explicitly identifies external accessibility.
        if any(_explicit_external(item) for item in _list(evidence.get("module_pins")) + _list(evidence.get("pinout"))):
            return True

    if any(isinstance(item, Mapping) for item in _list(connector.get("pins") or connector.get("terminals"))):
        return True
    return False


def _has_interface_contract(record: Mapping[str, Any]) -> bool:
    evidence = _mapping(record.get("evidence"))
    interface_contract = record.get("interface_contract") or record.get("electrical_interface")
    explicit_terminal_facts = any(
        _text(item) or isinstance(item, Mapping)
        for key in (
            "external_terminal_labels", "connector_terminals", "pigtail_terminals",
            "external_pads", "external_connectors",
        )
        for item in [*_list(record.get(key)), *_list(evidence.get(key))]
    )
    return bool(
        isinstance(interface_contract, Mapping) and interface_contract
        or any(_text(item) or isinstance(item, Mapping) for item in _list(record.get("interfaces")))
        or any(_text(item) or isinstance(item, Mapping) for item in _list(evidence.get("interfaces")))
        or explicit_terminal_facts
        or _has_terminal_contract(record)
    )


def _has_ratings(record: Mapping[str, Any]) -> bool:
    evidence = _mapping(record.get("evidence"))
    # Promoted proof fields are emitted only on identity-bound manufacturer
    # EvidenceRecords after source-grounded extraction.  Preserve that durable
    # proof even when a later partial refresh omitted the raw rating arrays.
    for raw in [*_list(record.get("evidence_records")), *_list(evidence.get("evidence_records"))]:
        if not isinstance(raw, Mapping):
            continue
        if _text(raw.get("authority")).casefold() != "manufacturer":
            continue
        if _text(raw.get("identity_binding")) not in {"exact_product", "product_family_variant"}:
            continue
        if "verified_ratings" in {_text(item) for item in _list(raw.get("promoted_proof_fields"))}:
            return True
    for key in ("ratings", "key_ratings", "specifications", "electrical_characteristics", "verified_ratings"):
        if _mapping(record.get(key)):
            return True
    # Keep the proof contract aligned with schematic_evidence.rating_facts.
    # ``logic_levels`` was previously extracted/promoted as an electrical rating
    # fact but ignored here, leaving modules stuck at EXTRACT_RATINGS even after
    # an authoritative page produced usable electrical facts.  Accept the same
    # structured rating arrays at either the SelectedPart top level or under its
    # evidence object; source authority is still enforced independently by the
    # evidence/documentation proof fields.
    for key in (
        "supply_ranges", "current_ratings", "battery_ratings", "logic_levels",
        "recommended_operating_limits", "absolute_maximums",
    ):
        if _list(record.get(key)) or _list(evidence.get(key)):
            return True
    return bool(
        _mapping(evidence.get("ratings"))
        or _mapping(evidence.get("electrical_ratings"))
        or _mapping(evidence.get("electrical_characteristics"))
    )



def _approved_open_hardware_documentation(record: Mapping[str, Any]) -> bool:
    source_kind = _token(record.get("source_kind") or record.get("selection_source"))
    if source_kind != "open_source" or record.get("open_hardware_authority_verified") is not True:
        return False
    if record.get("approved") is not True and record.get("reference_approved") is not True:
        return False
    documentation = _mapping(record.get("documentation"))
    url = _text(
        record.get("open_hardware_url")
        or record.get("repository_url")
        or record.get("official_product_url")
        or record.get("manufacturer_product_url")
        or documentation.get("manufacturer_product_url")
        or documentation.get("datasheet_url")
    )
    return bool(url and _has_evidence(record))

def _official_documentation(record: Mapping[str, Any]) -> bool:
    documentation = _mapping(record.get("documentation"))
    evidence = _mapping(record.get("evidence"))

    # Durable manufacturer-authored evidence may arrive either directly from a
    # verified manufacturer domain OR through an authorized distributor/CDN
    # mirror.  A mirror is accepted only when document authorship and exact/family
    # identity binding were independently verified from the document contents.
    # This preserves the authority gate without making physical realization
    # depend on whether a vendor's website happens to allow automated downloads.
    for item in _evidence_records(record):
        if _token(item.get("authority")) != "manufacturer":
            continue
        if _token(item.get("identity_binding")) not in {"exact_product", "product_family_variant"}:
            continue
        if not _text(item.get("source_url")) or not _text(item.get("content_hash")):
            continue
        if item.get("verified_domain") is True or item.get("document_authorship_verified") is True:
            return True

    url = _text(
        record.get("manufacturer_product_url")
        or record.get("official_product_url")
        or documentation.get("manufacturer_product_url")
        or record.get("datasheet_url")
        or documentation.get("datasheet_url")
    )
    if not url or record.get("manufacturer_domain_trusted") is not True:
        return False

    extraction_method = _token(evidence.get("extraction_method"))
    if _text(evidence.get("document_hash")) and extraction_method in {
        "official_product_page", "deterministic_pdf", "deterministic_pdf_focused_llm",
        "deterministic_pdf+focused_llm",
    }:
        return False

    # Backward-compatible path for already-normalized reference/architecture
    # evidence that predates EvidenceRecord promotion. Domain trust is still
    # independently established by the manufacturer registry and evidence must
    # already be attached; model-proposed URLs alone do not pass.
    return bool(_has_evidence(record))


def build_schematic_readiness_proof(record: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate the authority needed to wire this selected implementation.

    This is intentionally narrower than full implementation/BOM verification.
    A schematic needs an authoritative electrical contract for the physical
    object; procurement/lifecycle/orderability proof may remain a verification
    item owned by the BOM artifact. Bare PCB-mounted devices remain strict: an
    exact manufacturer identity and authoritative device documentation are
    mandatory before pin hydration.
    """
    level = _token(record.get("implementation_level") or record.get("implementation_class") or record.get("module_classification"))
    manufacturer = _text(record.get("manufacturer") or _mapping(record.get("documentation")).get("manufacturer"))
    mpn = _text(record.get("mpn") or record.get("manufacturer_part_number") or _mapping(record.get("documentation")).get("mpn"))
    identity = implementation_identity(record)
    source_kind = _token(record.get("source_kind") or record.get("selection_source"))
    missing: list[str] = []
    required: list[str] = []
    checks: dict[str, str] = {}

    def need(name: str, passed: bool) -> None:
        required.append(name)
        checks[name] = "pass" if passed else "pending"
        if not passed:
            missing.append(name)

    if level in {ImplementationClass.BARE_IC.value, ImplementationClass.DISCRETE_COMPONENT.value, ImplementationClass.CONNECTOR.value}:
        need("manufacturer", bool(manufacturer))
        need("mpn", bool(mpn))
        need("authoritative_device_documentation", _official_documentation(record) or _has_authoritative_evidence(record))
    elif level in {ImplementationClass.PREBUILT_MODULE.value, ImplementationClass.BOARD_MODULE.value}:
        need("stable_product_identity", bool(identity))
        # Manufacturer HTML, manufacturer-authored mirrors, approved references,
        # and approved open-hardware docs can all establish the black-box
        # electrical object. Connector/pad details are still enforced later by
        # PHYSICAL_TERMINALS.
        if _approved_open_hardware_documentation(record):
            need("authoritative_electrical_source", True)
        else:
            need("authoritative_electrical_source", _has_authoritative_evidence(record))
    elif level == ImplementationClass.USER_SUPPLIED_DEVICE.value:
        need("stable_identity", bool(identity or _text(record.get("component_id"))))
        user_docs = source_kind == "user_verified" or bool(record.get("user_documentation_verified"))
        need("user_or_verified_documentation", user_docs and _has_evidence(record))
        need("concrete_interface_contract", _has_interface_contract(record))
    elif level == ImplementationClass.EXTERNAL_DEVICE.value:
        need("stable_identity", bool(identity or _text(record.get("component_id"))))
        need("authoritative_electrical_source", _has_authoritative_evidence(record))
        need("verified_electrical_interface", _has_interface_contract(record) and _has_evidence(record))
        need("verified_ratings", _has_ratings(record) and _has_evidence(record))
    else:
        need("stable_product_identity", bool(identity))
        need("authoritative_electrical_source", _has_authoritative_evidence(record))

    try:
        hard_count = max(0, int(record.get("hard_constraint_count") or 0))
    except (TypeError, ValueError):
        hard_count = 0
    if record.get("hard_constraint_pass") is False:
        missing.append("hard_constraints")
    elif hard_count and record.get("hard_constraint_pass") is not True:
        missing.append("hard_constraints_unverified")

    return {
        "implementation_level": level,
        "identity": identity,
        "required": required,
        "checks": checks,
        "missing": list(dict.fromkeys(missing)),
        "complete": not missing,
        "scope": "schematic_electrical_contract",
    }


def build_implementation_proof(record: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate exact-implementation proof requirements by implementation class."""
    level = _token(record.get("implementation_level") or record.get("implementation_class") or record.get("module_classification"))
    manufacturer = _text(record.get("manufacturer") or _mapping(record.get("documentation")).get("manufacturer"))
    mpn = _text(record.get("mpn") or record.get("manufacturer_part_number") or _mapping(record.get("documentation")).get("mpn"))
    identity = implementation_identity(record)
    source_kind = _token(record.get("source_kind") or record.get("selection_source"))
    missing: list[str] = []
    required: list[str] = []
    checks: dict[str, str] = {}

    def need(name: str, passed: bool) -> None:
        required.append(name)
        checks[name] = "pass" if passed else "pending"
        if not passed:
            missing.append(name)

    if level in {ImplementationClass.BARE_IC.value, ImplementationClass.DISCRETE_COMPONENT.value, ImplementationClass.CONNECTOR.value}:
        need("manufacturer", bool(manufacturer))
        need("mpn", bool(mpn))
        package_required = bool(record.get("package_required")) or bool(_list(record.get("allowed_packages")))
        if package_required:
            need("package", bool(_text(record.get("package"))))
        need("datasheet_or_official_documentation", bool(_text(record.get("datasheet_url")) or _official_documentation(record)))
        need("evidence", _has_evidence(record))
    elif level in {ImplementationClass.PREBUILT_MODULE.value, ImplementationClass.BOARD_MODULE.value}:
        need("exact_product_identity", bool(identity))
        if _approved_open_hardware_documentation(record):
            need("approved_open_hardware_documentation", True)
        else:
            need("manufacturer", bool(manufacturer))
            need("official_manufacturer_documentation", _official_documentation(record))
        # Exact-product/document proof belongs to PART_EVIDENCE. The externally
        # wireable connector/pad contract is enforced by PHYSICAL_TERMINALS so a
        # resolved module with missing connector documentation produces the
        # correct terminal-stage root instead of masquerading as part selection.
        need("evidence", _has_evidence(record))
    elif level == ImplementationClass.USER_SUPPLIED_DEVICE.value:
        need("stable_identity", bool(identity or _text(record.get("component_id"))))
        user_docs = source_kind == "user_verified" or bool(record.get("user_documentation_verified"))
        need("user_or_verified_documentation", user_docs and _has_evidence(record))
        need("concrete_interface_contract", _has_interface_contract(record))
    elif level == ImplementationClass.EXTERNAL_DEVICE.value:
        need("stable_identity", bool(identity or _text(record.get("component_id"))))
        need("verified_electrical_interface", _has_interface_contract(record) and _has_evidence(record))
        need("verified_ratings", _has_ratings(record) and _has_evidence(record))
        # Connector/wiring evidence remains mandatory for physical realization,
        # but terminal hydration owns that safety gate.
    else:
        need("exact_product_identity", bool(identity))
        need("evidence", _has_evidence(record))

    if record.get("hard_constraint_pass") is False:
        missing.append("hard_constraints")
    return {
        "implementation_level": level,
        "identity": identity,
        "required": required,
        "checks": checks,
        "missing": list(dict.fromkeys(missing)),
        "complete": not missing,
    }


__all__ = ["build_implementation_proof", "build_schematic_readiness_proof", "implementation_identity"]
