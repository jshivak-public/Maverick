"""Stable evidence fields shared by architecture and schematic layers.

Documentation, procurement metadata, and extracted electrical evidence are kept
separate so distributor records never become electrical truth by accident.
"""

from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Dict, Iterable, List, Mapping
from urllib.parse import urlparse


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).lower()).strip("_")


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _url(value: Any) -> str:
    candidate = _text(value)
    if not candidate:
        return ""
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return candidate


_BATTERY_CAPACITY_RE = re.compile(r"(?P<value>\d+(?:\.\d+)?)\s*mAh\b", re.I)
_BATTERY_ENERGY_RE = re.compile(r"(?P<value>\d+(?:\.\d+)?)\s*(?:Watt\s*Hours?|Wh)\b", re.I)
_BATTERY_CONTEXT_RE = re.compile(r"\b(?:battery|cell|lipo|li[- ]?ion|capacity|energy)\b", re.I)
_BATTERY_SERIES_RANGE_RE = re.compile(r"(?P<low>[1-9]\d?)\s*(?:-|–|to)\s*(?P<high>[1-9]\d?)\s*S\b", re.I)
_BATTERY_SERIES_SINGLE_RE = re.compile(r"\b(?P<cells>[1-9]\d?)\s*S\b", re.I)
_BATTERY_CHEMISTRY_RE = re.compile(r"\b(?P<chemistry>LiPo|Li[- ]?ion|LiFePO4|NiMH|NiCd)\b", re.I)
_BATTERY_DISCHARGE_C_RE = re.compile(r"(?:discharge(?:\s+rate)?\s*[:=]?\s*)?(?P<value>\d+(?:\.\d+)?)\s*C\b(?=[^.;]{0,40}\b(?:continuous|continual|cont\.?|burst|discharge)\b|)", re.I)


def extract_battery_ratings(text: Any, *, page: int = 0) -> List[Dict[str, Any]]:
    """Extract source-stated battery capacity/energy/topology ratings.

    This helper is intentionally conservative: chemistry alone is descriptive
    and never counts as a rating. A numeric mAh/Wh value or explicit series-cell
    count must be present on battery-context text.
    """
    compact = re.sub(r"\s+", " ", _text(text)).strip()
    if not compact or not _BATTERY_CONTEXT_RE.search(compact):
        return []
    capacity_match = _BATTERY_CAPACITY_RE.search(compact)
    energy_match = _BATTERY_ENERGY_RE.search(compact)
    series_range_match = _BATTERY_SERIES_RANGE_RE.search(compact)
    series_single_matches = list(_BATTERY_SERIES_SINGLE_RE.finditer(compact))
    chemistry_match = _BATTERY_CHEMISTRY_RE.search(compact)
    discharge_matches = [float(match.group("value")) for match in _BATTERY_DISCHARGE_C_RE.finditer(compact)]
    rating: Dict[str, Any] = {"context": compact[:220], "page": int(page or 0)}
    if capacity_match:
        rating["capacity_mah"] = float(capacity_match.group("value"))
    if energy_match:
        rating["energy_wh"] = float(energy_match.group("value"))
    if chemistry_match:
        rating["chemistry"] = chemistry_match.group("chemistry")
    if discharge_matches:
        # When both continuous and burst C ratings are listed, the first stated
        # discharge value is the continuous/rated value in manufacturer tables.
        rating["continuous_discharge_c"] = discharge_matches[0]
        if len(discharge_matches) > 1:
            rating["burst_discharge_c"] = max(discharge_matches[1:])
    if series_range_match:
        rating["minimum_series_cells"] = int(series_range_match.group("low"))
        rating["maximum_series_cells"] = int(series_range_match.group("high"))
    elif series_single_matches:
        series_values = sorted({int(match.group("cells")) for match in series_single_matches})
        if series_values:
            rating["minimum_series_cells"] = series_values[0]
            rating["maximum_series_cells"] = series_values[-1]
    if not any(key in rating for key in (
        "capacity_mah", "energy_wh", "minimum_series_cells", "maximum_series_cells"
    )):
        return []
    return [rating]


def _unique_records(records: Iterable[Mapping[str, Any]], keys: tuple[str, ...]) -> List[Dict[str, Any]]:
    output: List[Dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    for raw in records:
        if not isinstance(raw, Mapping):
            continue
        record = {str(key): deepcopy(value) for key, value in raw.items() if value not in (None, "", [], {})}
        identity = tuple(_text(record.get(key)).lower() for key in keys)
        if not any(identity) or identity in seen:
            continue
        seen.add(identity)
        output.append(record)
    return output


def normalize_documentation(value: Any, material: Mapping[str, Any] | None = None) -> Dict[str, Any]:
    source = value if isinstance(value, Mapping) else {}
    material = material if isinstance(material, Mapping) else {}
    manufacturer = _text(source.get("manufacturer") or material.get("manufacturer"))
    mpn = _text(
        source.get("mpn")
        or source.get("manufacturer_part_number")
        or material.get("mpn")
        or material.get("manufacturer_part_number")
    )
    product_url = _url(
        source.get("manufacturer_product_url")
        or source.get("product_url")
        or material.get("manufacturer_product_url")
        or material.get("product_url")
    )
    datasheet_url = _url(source.get("datasheet_url") or material.get("datasheet_url"))
    documents = []
    for item in _list(source.get("documents")):
        if isinstance(item, str):
            item = {"url": item, "kind": "documentation"}
        if not isinstance(item, Mapping):
            continue
        url = _url(item.get("url"))
        if not url:
            continue
        documents.append({
            "title": _text(item.get("title") or item.get("name") or "Documentation"),
            "kind": _text(item.get("kind") or item.get("type") or "documentation").lower(),
            "url": url,
            "source": _text(item.get("source") or item.get("provider") or "manufacturer"),
        })
    if datasheet_url:
        documents.append({
            "title": "Datasheet",
            "kind": "datasheet",
            "url": datasheet_url,
            "source": _text(source.get("datasheet_source") or "manufacturer"),
        })
    if product_url:
        documents.append({
            "title": "Manufacturer product page",
            "kind": "product",
            "url": product_url,
            "source": "manufacturer",
        })
    documents = _unique_records(documents, ("kind", "url"))
    return {
        "manufacturer": manufacturer,
        "mpn": mpn,
        "manufacturer_product_url": product_url,
        "datasheet_url": datasheet_url,
        "documents": documents,
    }


def normalize_procurement(value: Any, material: Mapping[str, Any] | None = None) -> Dict[str, Any]:
    source = value if isinstance(value, Mapping) else {}
    material = material if isinstance(material, Mapping) else {}
    raw_links = _list(source.get("distributor_links")) + _list(material.get("distributor_links"))
    links: List[Dict[str, Any]] = []
    for item in raw_links:
        if isinstance(item, str):
            item = {"url": item}
        if not isinstance(item, Mapping):
            continue
        url = _url(item.get("url") or item.get("product_url"))
        if not url:
            continue
        links.append({
            "provider": _text(item.get("provider") or item.get("distributor") or "Distributor"),
            "sku": _text(item.get("sku") or item.get("part_number") or item.get("mouser_part_number")),
            "url": url,
            "retrieved_at": _text(item.get("retrieved_at")),
            "availability": deepcopy(item.get("availability")) if item.get("availability") not in (None, "") else "",
            "pricing": deepcopy(item.get("pricing")) if item.get("pricing") not in (None, "") else [],
        })
    return {
        "distributor_links": _unique_records(links, ("provider", "sku", "url")),
        "resolved_at": _text(source.get("resolved_at")),
    }


def normalize_evidence(value: Any) -> Dict[str, Any]:
    source = value if isinstance(value, Mapping) else {}
    references: List[Dict[str, Any]] = []
    for item in _list(source.get("source_references")):
        if not isinstance(item, Mapping):
            continue
        references.append({
            "document": _text(item.get("document") or item.get("title") or "Datasheet"),
            "url": _url(item.get("url")),
            "page": item.get("page") if isinstance(item.get("page"), int) else None,
            "section": _text(item.get("section")),
            "quote": _text(item.get("quote") or item.get("excerpt"))[:320],
            "attachment_id": _text(item.get("attachment_id")),
            "hardware_revision": _text(item.get("hardware_revision") or item.get("revision")),
        })
    references = _unique_records(references, ("document", "page", "section", "quote"))
    evidence_records: List[Dict[str, Any]] = []
    for item in _list(source.get("evidence_records") or source.get("records")):
        if not isinstance(item, Mapping):
            continue
        evidence_id = _text(item.get("evidence_id") or item.get("id"))
        source_url = _url(item.get("source_url") or item.get("url"))
        if not evidence_id or not source_url:
            continue
        evidence_records.append({
            "evidence_id": evidence_id,
            "source_type": _text(item.get("source_type") or item.get("type")),
            "source_url": source_url,
            "source_domain": _text(item.get("source_domain")),
            "authority": _text(item.get("authority")),
            "manufacturer": _text(item.get("manufacturer")),
            "product_family": _text(item.get("product_family")),
            "exact_product": _text(item.get("exact_product")),
            "mpn": _text(item.get("mpn")),
            "model": _text(item.get("model")),
            "package_variant": _text(item.get("package_variant")),
            "orderable_variant": _text(item.get("orderable_variant")),
            "document_title": _text(item.get("document_title") or item.get("title")),
            "verified_domain": item.get("verified_domain") is True,
            # Some manufacturer-authored datasheets are retrieved through an
            # authorized distributor/CDN mirror because the manufacturer's own
            # site blocks automated fetches.  The mirror host is not trusted as
            # the manufacturer domain; authorship is proven from the document
            # content plus exact/family identity binding.
            "document_authorship_verified": item.get("document_authorship_verified") is True,
            "retrieval_via": _text(item.get("retrieval_via")),
            "identity_binding": _text(item.get("identity_binding")),
            "identity_match_strength": _text(item.get("identity_match_strength")),
            "family_relationship": deepcopy(dict(item.get("family_relationship"))) if isinstance(item.get("family_relationship"), Mapping) else {},
            "extracted_fact_types": list(dict.fromkeys(
                _text(value) for value in _list(item.get("extracted_fact_types")) if _text(value)
            )),
            "promoted_proof_fields": list(dict.fromkeys(
                _text(value) for value in _list(item.get("promoted_proof_fields")) if _text(value)
            )),
            "retrieval_timestamp": _text(item.get("retrieval_timestamp") or item.get("retrieved_at")),
            "content_hash": _text(item.get("content_hash") or item.get("document_hash")),
            # Typed immutable-document provenance is additive during migration.
            # Preserve it verbatim; normalization must not collapse a fetched
            # snapshot back into a URL/hash pair.
            "evidence_document_id": _text(item.get("evidence_document_id")),
            "source_id": _text(item.get("source_id")),
            "source_attempt_id": _text(item.get("source_attempt_id")),
            "mime_type": _text(item.get("mime_type") or item.get("media_type")),
            "raw_storage_reference": _text(item.get("raw_storage_reference")),
            "parser_version": _text(item.get("parser_version")),
            "rendered": item.get("rendered") is True,
            "retrieval_mode": _text(item.get("retrieval_mode")),
            "evidence_document": deepcopy(dict(item.get("evidence_document"))) if isinstance(item.get("evidence_document"), Mapping) else {},
            "evidence_binding": deepcopy(dict(item.get("evidence_binding"))) if isinstance(item.get("evidence_binding"), Mapping) else {},
        })
    evidence_records = _unique_records(evidence_records, ("evidence_id", "source_url"))
    evidence_documents: List[Dict[str, Any]] = []
    seen_document_ids: set[str] = set()
    for record in evidence_records:
        raw_document = record.get("evidence_document")
        if not isinstance(raw_document, Mapping):
            continue
        document = deepcopy(dict(raw_document))
        document_id = _text(document.get("document_id") or record.get("evidence_document_id"))
        if not document_id or document_id in seen_document_ids:
            continue
        seen_document_ids.add(document_id)
        evidence_documents.append(document)

    return {
        "document_hash": _text(source.get("document_hash")),
        "implementation_class": _text(source.get("implementation_class") or source.get("implementation_level")),
        "evidence_records": evidence_records,
        "evidence_documents": evidence_documents,
        "normalized_identity": deepcopy(dict(source.get("normalized_identity"))) if isinstance(source.get("normalized_identity"), Mapping) else {},
        "family_relationship": deepcopy(dict(source.get("family_relationship"))) if isinstance(source.get("family_relationship"), Mapping) else {},
        # Package-pin evidence is distinct from externally wireable module/board
        # interfaces. ``pinout`` remains a legacy compatibility field and is
        # sanitized by the implementation-aware extractor before terminal use.
        "package_pins": deepcopy(_list(source.get("package_pins"))),
        "pinout": deepcopy(_list(source.get("pinout"))),
        "module_pins": deepcopy(_list(source.get("module_pins"))),
        "external_pads": deepcopy(_list(source.get("external_pads"))),
        "external_connectors": deepcopy(_list(source.get("external_connectors"))),
        "external_terminal_labels": deepcopy(_list(source.get("external_terminal_labels"))),
        "connector_terminals": deepcopy(_list(source.get("connector_terminals"))),
        "pigtail_terminals": deepcopy(_list(source.get("pigtail_terminals"))),
        "supply_ranges": deepcopy(_list(source.get("supply_ranges"))),
        "current_ratings": deepcopy(_list(source.get("current_ratings"))),
        # Self-contained powered products (backup buzzers, trackers, etc.) may
        # publish battery capacity/energy rather than an external supply rail.
        # Preserve those source-grounded electrical ratings explicitly instead
        # of fabricating a voltage requirement that the manufacturer did not
        # state.
        "battery_ratings": deepcopy(_list(source.get("battery_ratings"))),
        "motor_ratings": deepcopy(_list(source.get("motor_ratings"))),
        "mechanical_dimensions": deepcopy(_list(source.get("mechanical_dimensions"))),
        "logic_levels": deepcopy(_list(source.get("logic_levels"))),
        "interfaces": deepcopy(_list(source.get("interfaces"))),
        # Product/module interface proof may be stated as compatibility facts
        # rather than a bus/pin table (for example DShot or BLHeli support).
        # Preserve these typed fields through normalization; proof remains
        # deterministic and source/provenance-bound downstream.
        "protocol_compatibility": _text(source.get("protocol_compatibility")),
        "firmware_compatibility": _text(source.get("firmware_compatibility")),
        "channel_count": source.get("channel_count"),
        "required_support": deepcopy(_list(source.get("required_support"))),
        "reference_circuit_facts": deepcopy(_list(source.get("reference_circuit_facts"))),
        "recommended_operating_limits": deepcopy(_list(source.get("recommended_operating_limits"))),
        "absolute_maximums": deepcopy(_list(source.get("absolute_maximums"))),
        "package_variants": deepcopy(_list(source.get("package_variants"))),
        "unresolved_fields": list(dict.fromkeys(_text(item) for item in _list(source.get("unresolved_fields")) if _text(item))),
        "source_references": references,
        "claims": deepcopy(_list(source.get("claims"))),
        # Typed FactClaims are an additive migration surface. They remain separate
        # from free-form legacy claims and must carry EvidenceDocument provenance.
        "fact_claims": deepcopy(_list(source.get("fact_claims"))),
        "extracted_at": _text(source.get("extracted_at")),
        "extraction_method": _text(source.get("extraction_method")),
        "extraction_metrics": deepcopy(_list(source.get("extraction_metrics"))),
        "fact_cache_version": _text(source.get("fact_cache_version")),
    }


def implementation_class_for_material(material: Mapping[str, Any]) -> str:
    raw = _token(material.get("implementation_level") or material.get("implementation_class") or material.get("component_form"))
    aliases = {
        "ic": "bare_ic", "integrated_circuit": "bare_ic", "bare_silicon": "bare_ic",
        "discrete": "discrete_component",
        "module": "prebuilt_module", "commercial_module": "prebuilt_module",
        "development_board": "board_module", "dev_board": "board_module", "control_board": "board_module",
        "external": "external_device", "actuator": "external_device",
        "plug": "connector", "receptacle": "connector",
    }
    return aliases.get(raw, raw)


def _explicit_external_record(item: Any) -> bool:
    if not isinstance(item, Mapping):
        return False
    scope = _token(item.get("accessibility") or item.get("classification") or item.get("scope") or item.get("external_internal_classification"))
    return item.get("external") is True or item.get("externally_accessible") is True or scope in {
        "external", "externally_accessible", "user_accessible", "connector", "pad", "pigtail",
    }


def _tag_external_records(value: Any, *, kind: str) -> List[Dict[str, Any]]:
    output: List[Dict[str, Any]] = []
    for raw in _list(value):
        if isinstance(raw, str) and raw.strip() and kind == "terminal_label":
            # Some official module documentation exposes only silk/header labels.
            # Preserve those labels as evidence-backed external terminals rather
            # than discarding them; they still cannot imply hidden MCU pins.
            raw = {"terminal_label": raw.strip()}
        if not isinstance(raw, Mapping):
            continue
        item = deepcopy(dict(raw))
        item.setdefault("accessibility", "external")
        item.setdefault("interface_surface", kind)
        output.append(item)
    return output


def terminal_contract_fields(implementation_level: str) -> List[str]:
    level = _token(implementation_level)
    if level in {"bare_ic", "discrete_component"}:
        return ["package_pins"]
    if level == "connector":
        return ["connector_terminals", "external_connectors", "external_pads", "external_terminal_labels"]
    if level in {"prebuilt_module", "board_module", "external_device", "user_supplied_device"}:
        return ["external_pads", "external_connectors", "external_terminal_labels", "connector_terminals", "pigtail_terminals"]
    return []


def normalize_implementation_evidence(material: Mapping[str, Any], value: Any) -> Dict[str, Any]:
    """Normalize electrical evidence according to the selected implementation class.

    Generic package pin tables are authoritative for bare parts, but not for an
    assembled board/module where the same table may describe hidden internal ICs.
    """
    source = value if isinstance(value, Mapping) else {}
    evidence = normalize_evidence(source)
    level = implementation_class_for_material(material)
    evidence["implementation_class"] = level
    package_classes = {"bare_ic", "discrete_component"}
    external_classes = {"prebuilt_module", "board_module", "external_device", "user_supplied_device"}

    if level in package_classes:
        package_pins = _list(evidence.get("package_pins")) or _list(evidence.get("pinout"))
        normalized: List[Dict[str, Any]] = []
        for raw in package_pins:
            if not isinstance(raw, Mapping):
                continue
            item = deepcopy(dict(raw))
            item.setdefault("accessibility", "package_pin")
            item.setdefault("external", True)
            normalized.append(item)
        evidence["package_pins"] = normalized
        evidence["pinout"] = deepcopy(normalized)
        evidence["module_pins"] = []
        evidence["external_pads"] = []
        evidence["external_connectors"] = []
        evidence["external_terminal_labels"] = []
        evidence["connector_terminals"] = []
        evidence["pigtail_terminals"] = []
    elif level in external_classes:
        evidence["external_pads"] = _tag_external_records(evidence.get("external_pads"), kind="pad")
        evidence["external_connectors"] = _tag_external_records(evidence.get("external_connectors"), kind="connector")
        evidence["external_terminal_labels"] = _tag_external_records(evidence.get("external_terminal_labels"), kind="terminal_label")
        evidence["connector_terminals"] = _tag_external_records(evidence.get("connector_terminals"), kind="connector_terminal")
        evidence["pigtail_terminals"] = _tag_external_records(evidence.get("pigtail_terminals"), kind="pigtail")
        legacy_external = [deepcopy(dict(item)) for item in _list(source.get("module_pins")) if _explicit_external_record(item)]
        legacy_external += [deepcopy(dict(item)) for item in _list(evidence.get("pinout")) if _explicit_external_record(item)]
        if legacy_external:
            evidence["external_terminal_labels"].extend(_tag_external_records(legacy_external, kind="legacy_external_terminal"))
        evidence["package_pins"] = []
        evidence["pinout"] = []
        evidence["module_pins"] = []
    elif level == "connector":
        evidence["connector_terminals"] = _tag_external_records(evidence.get("connector_terminals") or evidence.get("pinout"), kind="connector_terminal")
        evidence["external_connectors"] = _tag_external_records(evidence.get("external_connectors"), kind="connector")
        evidence["external_pads"] = _tag_external_records(evidence.get("external_pads"), kind="pad")
        evidence["external_terminal_labels"] = _tag_external_records(evidence.get("external_terminal_labels"), kind="terminal_label")
        evidence["package_pins"] = []
        evidence["pinout"] = []
        evidence["module_pins"] = []
    else:
        evidence["package_pins"] = []
        evidence["pinout"] = []
        evidence["module_pins"] = []
        evidence["external_pads"] = []
        evidence["external_connectors"] = []
        evidence["external_terminal_labels"] = []
        evidence["connector_terminals"] = []
        evidence["pigtail_terminals"] = []

    return normalize_evidence(evidence)


def salvage_legacy_material_evidence(material: Any) -> Any:
    """Map legacy flat link fields into the separated contract without deleting them."""
    if not isinstance(material, dict):
        return material
    material["documentation"] = normalize_documentation(material.get("documentation"), material)
    material["procurement"] = normalize_procurement(material.get("procurement"), material)
    material["evidence"] = normalize_evidence(material.get("evidence"))
    return material


def normalized_material_evidence_contract(material: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "documentation": normalize_documentation(material.get("documentation"), material),
        "procurement": normalize_procurement(material.get("procurement"), material),
        "evidence": normalize_evidence(material.get("evidence")),
    }
