"""Physical-terminal authority, catalog normalization, and deterministic allocation.

Architecture owns logical intent only. This module is the authority boundary
that turns exact SelectedPart evidence (or an explicitly verified connector/user
definition) into physical pins/pads. It never creates a terminal from an
architecture connection label or model-authored schematic endpoint.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import re
import time
from typing import Any, Iterable, Mapping, MutableMapping, Sequence

from .implementation_proof import implementation_identity
from .models import (
    ImplementationClass,
    PhysicalTerminal,
    PhysicalTerminalStatus,
    TerminalResolutionStatus,
    Traceability,
    to_primitive,
)
from .part_cache import NormalizedPartEvidenceCache
from .authoritative_evidence_cache import get_authoritative_evidence_cache
from .part_state import normalize_attempt_counters, reconcile_revision_part_states
from .proof_work_queue import build_proof_work_queue
from .terminal_cache import NormalizedPhysicalTerminalCache


_VERIFIED_STATES = {
    PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value,
    PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
    PhysicalTerminalStatus.USER_VERIFIED.value,
}
_SIGNAL_ROLES = {
    "tx", "rx", "uart_tx", "uart_rx", "sda", "scl", "i2c_sda", "i2c_scl",
    "mosi", "miso", "sck", "clk", "cs", "pwm", "adc", "adc_in", "gpio",
    "canh", "canl", "d+", "d-", "usb_d+", "usb_d-", "signal",
}
_POWER_TYPES = {"power", "power_in", "power_out", "ground", "return"}
_PACKAGE_IMPLEMENTATIONS = {ImplementationClass.BARE_IC.value, ImplementationClass.DISCRETE_COMPONENT.value}
_EXTERNAL_IMPLEMENTATIONS = {
    ImplementationClass.PREBUILT_MODULE.value, ImplementationClass.BOARD_MODULE.value,
    ImplementationClass.EXTERNAL_DEVICE.value, ImplementationClass.USER_SUPPLIED_DEVICE.value,
}
_EXTERNAL_COLLECTIONS = {
    "external_pads", "external_connectors", "external_terminal_labels",
    "connector_terminals", "pigtail_terminals",
}

_TERMINAL_EVIDENCE_FIELDS = {
    ImplementationClass.BARE_IC.value: ("package_pins",),
    ImplementationClass.DISCRETE_COMPONENT.value: ("package_pins",),
    ImplementationClass.PREBUILT_MODULE.value: ("external_connectors", "external_pads", "external_terminal_labels", "connector_terminals", "pigtail_terminals"),
    ImplementationClass.BOARD_MODULE.value: ("external_connectors", "external_pads", "external_terminal_labels", "connector_terminals", "pigtail_terminals"),
    ImplementationClass.EXTERNAL_DEVICE.value: ("external_connectors", "external_pads", "external_terminal_labels", "connector_terminals", "pigtail_terminals"),
    ImplementationClass.USER_SUPPLIED_DEVICE.value: ("external_connectors", "external_pads", "external_terminal_labels", "connector_terminals", "pigtail_terminals"),
    ImplementationClass.CONNECTOR.value: ("connector_terminals", "external_connectors", "external_pads", "external_terminal_labels"),
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9+.-]+", "_", _text(value).lower()).strip("_")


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


def _unique(values: Iterable[Any]) -> list[str]:
    output: list[str] = []
    for value in values:
        text = _text(value)
        if text and text not in output:
            output.append(text)
    return output


def _stable_id(*parts: Any) -> str:
    raw = "|".join(_text(part) for part in parts if _text(part))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16] if raw else ""


def _confidence(value: Any, default: float = 0.0) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return default


def _source_evidence_ids(selected_part: Mapping[str, Any], evidence_record: Mapping[str, Any]) -> list[str]:
    evidence = _mapping(evidence_record.get("evidence"))
    ids = [*_list(selected_part.get("evidence_ids")), *_list(evidence_record.get("evidence_ids")), *_list(evidence.get("evidence_ids"))]
    revision = _text(evidence.get("document_hash") or evidence_record.get("evidence_revision") or selected_part.get("evidence_revision"))
    if revision:
        ids.append(f"datasheet:{revision}")
    return _unique(ids)


def _direction_from_text(raw: Mapping[str, Any], pin_name: str, alternate_functions: Sequence[str]) -> str:
    explicit = _token(raw.get("direction") or raw.get("io_direction") or raw.get("electrical_type") or raw.get("type"))
    if explicit in {"input", "in", "input_only"}:
        return "input"
    if explicit in {"output", "out", "output_only"}:
        return "output"
    if explicit in {"bidirectional", "bidir", "io", "i_o"}:
        return "bidirectional"
    joined = " ".join([pin_name, *alternate_functions]).upper()
    if re.search(r"(?:^|[_ /-])(?:RX|RXD|MISO|ADC\d*|AIN)(?:$|[_ /-])", joined):
        return "input"
    if re.search(r"(?:^|[_ /-])(?:TX|TXD|MOSI|PWM)(?:$|[_ /-])", joined):
        return "output"
    if re.search(r"(?:SDA|SCL|GPIO|IO\d*)", joined):
        return "bidirectional"
    return "unspecified"


def _electrical_type(raw: Mapping[str, Any], pin_name: str, description: str) -> str:
    explicit = _token(raw.get("electrical_type") or raw.get("type"))
    if explicit:
        aliases = {"pwr_in": "power_in", "pwr_out": "power_out", "gnd": "ground", "nc": "nc"}
        return aliases.get(explicit, explicit)
    text = f"{pin_name} {description}".upper()
    if re.search(r"\b(?:GND|VSS|GROUND|PGND|AGND|DGND)\b", text):
        return "ground"
    if re.search(r"\b(?:VDD|VCC|VBAT|VIN|VOUT|VDDA|VDDD|AVDD|DVDD|VREF\+?)\b", text):
        return "power"
    if re.fullmatch(r"(?:NC|DNC|N/?C|DO_NOT_CONNECT)", _token(pin_name).upper().replace("_", "")):
        return "nc"
    return "signal"


def _alternate_functions(raw: Mapping[str, Any], pin_name: str, description: str) -> list[str]:
    explicit = _list(raw.get("alternate_functions") or raw.get("alternateFunctions") or raw.get("functions"))
    values = _unique(explicit)
    function = _text(raw.get("function"))
    if function:
        values.extend(item for item in re.split(r"\s*/\s*|\s*,\s*", function) if item)
    # Extract only recognizable function tokens from evidence text; this is a
    # deterministic normalization of source text, not a fabricated capability.
    for match in re.findall(
        r"\b(?:USART|UART|I2C|SPI|TIM|ADC|DAC|CAN|USB)\d*[_ -]?(?:TX|RX|SDA|SCL|MOSI|MISO|SCK|CLK|CH\d+|IN\d*|OUT\d*|D\+|D-)?\b|\bGPIO\d+\b",
        f"{pin_name} {description}",
        flags=re.IGNORECASE,
    ):
        values.append(match.upper().replace(" ", "_"))
    return _unique(values)


def _explicit_verified_terminal_records(component: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return only component definitions carrying explicit physical authority."""
    records: list[dict[str, Any]] = []
    for key in ("verified_physical_terminals", "physical_terminal_catalog", "verified_pin_catalog"):
        for raw in _list(component.get(key)):
            if not isinstance(raw, Mapping):
                continue
            item = dict(raw)
            status = _token(item.get("verification_status") or item.get("physical_terminal_status") or item.get("status"))
            authority = _token(item.get("authority") or item.get("source_kind") or item.get("source"))
            if key == "physical_terminal_catalog" and status not in _VERIFIED_STATES and authority not in {
                "user_verified", "manufacturer", "manufacturer_datasheet",
                "normalized_datasheet_evidence", "connector_specification",
            }:
                # A field named "catalog" is not evidence by itself.
                continue
            item.setdefault("authority", "user_verified" if key.startswith("verified") else authority)
            records.append(item)
    connector = _mapping(component.get("connector_specification") or component.get("connector_spec"))
    for raw in _list(connector.get("pins") or connector.get("terminals")):
        if isinstance(raw, Mapping):
            item = dict(raw)
            item.setdefault("authority", "connector_specification")
            item.setdefault("connector_id", _text(connector.get("id") or component.get("id")))
            item.setdefault("verification_status", connector.get("verification_status") or connector.get("status") or "document_supported")
            item.setdefault("evidence_id", connector.get("evidence_id"))
            records.append(item)
    # Legacy component pins are accepted only when each record itself proves
    # authority. Plain architecture strings/records are intentionally ignored.
    for raw in _list(component.get("pins") or component.get("terminals")):
        if not isinstance(raw, Mapping):
            continue
        status = _token(raw.get("verification_status") or raw.get("physical_terminal_status") or raw.get("status"))
        authority = _token(raw.get("authority") or raw.get("source_kind") or raw.get("source"))
        if status in _VERIFIED_STATES or authority in {
            "user_verified", "manufacturer", "manufacturer_datasheet", "normalized_datasheet_evidence", "connector_specification"
        }:
            records.append(dict(raw))
    return records


def _explicit_external(raw: Mapping[str, Any]) -> bool:
    scope = _token(raw.get("accessibility") or raw.get("classification") or raw.get("scope") or raw.get("external_internal_classification"))
    return raw.get("external") is True or raw.get("externally_accessible") is True or scope in {
        "external", "externally_accessible", "user_accessible", "connector", "pad", "pigtail",
    }


def _inherit_evidence_location(child: Mapping[str, Any], parent: Mapping[str, Any], *, connector_id: str = "") -> dict[str, Any]:
    item = dict(child)
    for key in (
        "page", "section", "source_document", "document", "source_url", "url",
        "verification_status", "confidence", "voltage_domain", "power_domain",
        "current_limit", "current_limit_a", "recommended_operating_range", "absolute_max",
    ):
        if item.get(key) in (None, "", [], {} ) and parent.get(key) not in (None, "", [], {}):
            item[key] = deepcopy(parent.get(key))
    if connector_id and not _text(item.get("connector_id") or item.get("connector")):
        item["connector_id"] = connector_id
    return item


def _flatten_external_collection(source_name: str, raw_records: Any) -> tuple[list[dict[str, Any]], list[str]]:
    records: list[dict[str, Any]] = []
    unresolved: list[str] = []
    for index, raw in enumerate(_list(raw_records)):
        if not isinstance(raw, Mapping):
            unresolved.append(f"{source_name}:{index}")
            continue
        parent = dict(raw)
        parent.setdefault("accessibility", "external")
        connector_id = _text(parent.get("connector_id") or parent.get("id") or parent.get("connector") or parent.get("name")) if source_name in {"external_connectors", "connector_terminals", "pigtail_terminals"} else _text(parent.get("connector_id") or parent.get("connector"))
        nested = None
        for key in ("pins", "terminals", "pads", "contacts"):
            values = [item for item in _list(parent.get(key)) if isinstance(item, Mapping)]
            if values:
                nested = values
                break
        if nested is not None:
            for child in nested:
                item = _inherit_evidence_location(child, parent, connector_id=connector_id)
                item.setdefault("accessibility", "external")
                item.setdefault("interface_surface", source_name)
                records.append(item)
            continue
        has_terminal_identity = any(_text(parent.get(key)) for key in (
            "physical_pin_number", "package_pin_number", "pin_number", "number", "pin",
            "pad_number", "pad", "land_number", "pin_name", "label", "signal", "terminal_label",
        ))
        if not has_terminal_identity:
            unresolved.append(connector_id or f"{source_name}:{index}")
            continue
        parent.setdefault("connector_id", connector_id)
        parent.setdefault("interface_surface", source_name)
        records.append(parent)
    return records, unresolved


def _evidence_terminal_records(
    evidence_record: Mapping[str, Any], implementation_level: str
) -> tuple[list[tuple[dict[str, Any], str]], list[str]]:
    """Return only terminal records authorized by the implementation class.

    Generic module ``pinout`` content is intentionally not a terminal surface.
    It may describe hidden IC pins from an internal schematic. Legacy entries
    are accepted only when the individual record explicitly proves external
    accessibility.
    """
    evidence = _mapping(evidence_record.get("evidence"))
    records: list[tuple[dict[str, Any], str]] = []
    unresolved: list[str] = []

    if implementation_level in _PACKAGE_IMPLEMENTATIONS:
        package_records = [dict(item) for item in _list(evidence.get("package_pins")) if isinstance(item, Mapping)]
        if not package_records:
            package_records = [dict(item) for item in _list(evidence.get("pinout")) if isinstance(item, Mapping)]
        for item in package_records:
            item.setdefault("accessibility", "package_pin")
            records.append((item, "package_pins"))
        return records, unresolved

    if implementation_level in _EXTERNAL_IMPLEMENTATIONS:
        for source_name in ("external_pads", "external_connectors", "external_terminal_labels", "connector_terminals", "pigtail_terminals"):
            flattened, missing = _flatten_external_collection(source_name, evidence.get(source_name))
            records.extend((item, source_name) for item in flattened)
            unresolved.extend(missing)
        # Legacy evidence is deliberately gated record-by-record. A generic
        # module pinout without explicit external classification has no wiring
        # authority.
        for source_name in ("module_pins", "pinout"):
            for raw in _list(evidence.get(source_name)):
                if isinstance(raw, Mapping) and _explicit_external(raw):
                    item = dict(raw)
                    item.setdefault("accessibility", "external")
                    records.append((item, f"legacy_{source_name}"))
        return records, unresolved

    if implementation_level == ImplementationClass.CONNECTOR.value:
        for source_name in ("connector_terminals", "external_connectors", "external_pads", "external_terminal_labels"):
            flattened, missing = _flatten_external_collection(source_name, evidence.get(source_name))
            records.extend((item, source_name) for item in flattened)
            unresolved.extend(missing)
        # Connector pinout is safe only because the selected implementation is
        # itself the connector, not a board containing an internal connector.
        if not records:
            flattened, missing = _flatten_external_collection("connector_terminals", evidence.get("pinout"))
            records.extend((item, "connector_terminals") for item in flattened)
            unresolved.extend(missing)
        return records, unresolved

    return [], ["implementation_class_unresolved"]


def _source_location(evidence_record: Mapping[str, Any], raw: Mapping[str, Any]) -> tuple[str, int | None, str, str]:
    evidence = _mapping(evidence_record.get("evidence"))
    page = raw.get("page") if isinstance(raw.get("page"), int) else None
    section = _text(raw.get("source_section") or raw.get("section"))
    document = _text(raw.get("source_document") or raw.get("document"))
    url = _text(raw.get("source_url") or raw.get("url"))
    for reference in _list(evidence.get("source_references")):
        if not isinstance(reference, Mapping):
            continue
        ref_page = reference.get("page") if isinstance(reference.get("page"), int) else None
        if page is not None and ref_page not in {None, page}:
            continue
        if not document:
            document = _text(reference.get("document") or reference.get("title"))
        if not section:
            section = _text(reference.get("section"))
        if not url:
            url = _text(reference.get("url"))
        if document or section or url:
            break
    return document, page, section, url


def _normalize_terminal(
    raw: Mapping[str, Any],
    *,
    selected_part: Mapping[str, Any],
    component_id: str,
    architecture_revision_id: str,
    evidence_ids: Sequence[str],
    evidence_record: Mapping[str, Any],
    source_kind: str,
    source_reference: str,
    implementation_level: str,
) -> dict[str, Any] | None:
    accessibility = _token(raw.get("accessibility") or raw.get("classification") or raw.get("scope") or raw.get("external_internal_classification"))
    if raw.get("internal") is True:
        accessibility = "internal"
    elif raw.get("external") is True or raw.get("externally_accessible") is True:
        accessibility = "external"
    if implementation_level in _PACKAGE_IMPLEMENTATIONS and not accessibility:
        accessibility = "package_pin"
    if source_reference in _EXTERNAL_COLLECTIONS or source_reference.startswith("legacy_"):
        accessibility = "external" if accessibility != "internal" else "internal"
    if implementation_level == ImplementationClass.CONNECTOR.value and not accessibility:
        accessibility = "external"

    # Module/board/external-device terminals require explicit external authority
    # from the collection contract or record itself. Internal records never pass.
    if accessibility == "internal":
        return None
    if implementation_level in _EXTERNAL_IMPLEMENTATIONS and accessibility != "external":
        return None

    package_pin_number = _text(raw.get("package_pin_number") or raw.get("physical_pin_number"))
    physical_pin_number = package_pin_number or _text(raw.get("pin_number") or raw.get("number") or raw.get("pin"))
    pad_number = _text(raw.get("pad_number") or raw.get("pad") or raw.get("land_number"))
    if source_reference == "external_pads" and not pad_number:
        pad_number = _text(raw.get("number") or raw.get("pin_number") or raw.get("pin"))
        if not package_pin_number:
            physical_pin_number = ""
    pin_name = _text(raw.get("pin_name") or raw.get("name") or raw.get("label") or raw.get("terminal_label") or raw.get("signal") or physical_pin_number or pad_number)
    if not (physical_pin_number or pad_number or pin_name):
        return None
    description = _text(raw.get("description") or raw.get("function") or raw.get("notes"))
    alternate_functions = _alternate_functions({
        **dict(raw),
        "alternate_functions": _list(raw.get("alternate_functions") or raw.get("alternateFunctions") or raw.get("functions") or raw.get("interface_capabilities")),
    }, pin_name, description)
    electrical_type = _electrical_type(raw, pin_name, description)
    nc = electrical_type == "nc" or bool(raw.get("nc") or raw.get("no_connect")) or _token(pin_name) in {"nc", "dnc", "do_not_connect"}
    direction = "none" if nc or electrical_type in _POWER_TYPES else _direction_from_text(raw, pin_name, alternate_functions)
    status = _token(raw.get("verification_status") or raw.get("physical_terminal_status") or raw.get("status"))
    authority = _token(raw.get("authority") or source_kind)
    if status not in _VERIFIED_STATES:
        if authority == "user_verified":
            status = PhysicalTerminalStatus.USER_VERIFIED.value
        elif source_kind in {"manufacturer_datasheet", "normalized_datasheet_evidence", "connector_specification", "part_evidence_cache"}:
            status = PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value
        else:
            return None
    local_evidence = _unique([raw.get("evidence_id"), *_list(raw.get("evidence_ids")), *evidence_ids])
    part_id = _text(selected_part.get("id"))
    terminal_name = physical_pin_number or pad_number or pin_name
    required_explicit = raw.get("required") if isinstance(raw.get("required"), bool) else raw.get("mandatory")
    required = bool(required_explicit) if isinstance(required_explicit, bool) else False
    if implementation_level == ImplementationClass.BARE_IC.value and electrical_type in {"power", "power_in", "ground", "return"}:
        required = True
    exposed = raw.get("exposed") is not False and accessibility != "internal"

    recommended = deepcopy(_mapping(raw.get("recommended_operating_range") or raw.get("operating_range")))
    if not recommended and isinstance(raw.get("recommended_operating_limits"), Mapping):
        recommended = deepcopy(dict(raw.get("recommended_operating_limits")))
    if raw.get("current_limit_a") not in (None, "") and "current_max" not in recommended:
        recommended["current_max"] = raw.get("current_limit_a")
        recommended.setdefault("current_unit", "A")
    elif raw.get("current_limit") not in (None, "") and "current_max" not in recommended:
        recommended["current_max"] = raw.get("current_limit")

    source_document, source_page, source_section, source_url = _source_location(evidence_record, raw)
    part_revision = _text(selected_part.get("evidence_revision") or selected_part.get("datasheet_revision"))
    source = {
        "kind": source_kind,
        "reference": source_reference,
        "document": source_document,
        "page": source_page,
        "section": source_section,
        "url": source_url,
        "evidence_revision": part_revision,
        "accessibility": accessibility,
    }
    connector_id = _text(raw.get("connector_id") or raw.get("connector"))
    return to_primitive(PhysicalTerminal(
        id=f"terminal:{component_id}:{_stable_id(part_id, connector_id, physical_pin_number, pad_number, pin_name)}",
        component_id=component_id,
        terminal=terminal_name,
        part_id=part_id,
        physical_pin_number=physical_pin_number,
        pad_number=pad_number,
        pin_name=pin_name,
        alternate_functions=alternate_functions,
        electrical_type=electrical_type,
        direction=direction,
        power_domain=_text(raw.get("power_domain") or raw.get("voltage_domain")),
        logic_domain=_text(raw.get("logic_domain") or raw.get("logic_voltage_domain")),
        absolute_max=deepcopy(_mapping(raw.get("absolute_max") or raw.get("absolute_maximum"))),
        recommended_operating_range=recommended,
        source=source,
        source_document=source_document,
        source_page=source_page,
        source_section=source_section,
        part_revision=part_revision,
        accessibility=accessibility,
        external_internal_classification="external" if accessibility in {"external", "package_pin"} else accessibility,
        confidence=_confidence(raw.get("confidence"), 1.0 if status == PhysicalTerminalStatus.USER_VERIFIED.value else 0.95),
        logical_roles=_unique(_list(raw.get("logical_roles"))),
        terminal_type=electrical_type,
        status=status,
        verification_status=status,
        evidence_id=local_evidence[0] if local_evidence else "",
        evidence_ids=local_evidence,
        exposed=exposed,
        required=required,
        nc=nc,
        exclusive=raw.get("exclusive") is not False,
        connector_id=connector_id,
        traceability=Traceability(
            architecture_revision_id=architecture_revision_id,
            architecture_component_ids=[component_id],
            requirement_ids=_unique(_list(selected_part.get("traceability", {}).get("requirement_ids")) if isinstance(selected_part.get("traceability"), Mapping) else []),
            evidence_ids=local_evidence,
        ),
    ))


def normalize_terminal_catalog(
    selected_part: Mapping[str, Any],
    *,
    component: Mapping[str, Any] | None = None,
    evidence_record: Mapping[str, Any] | None = None,
    architecture_revision_id: str = "",
) -> dict[str, Any]:
    """Normalize one authoritative implementation-aware terminal catalog."""
    selected_part = _mapping(selected_part)
    component = _mapping(component)
    evidence_record = _mapping(evidence_record)
    component_id = _text(selected_part.get("component_id") or component.get("id"))
    implementation_level = _token(selected_part.get("implementation_level") or selected_part.get("module_classification"))
    evidence_ids = _source_evidence_ids(selected_part, evidence_record)
    evidence_records, unresolved_external_interfaces = _evidence_terminal_records(evidence_record, implementation_level)
    records: list[tuple[dict[str, Any], str, str]] = []
    for raw, collection in evidence_records:
        records.append((raw, "manufacturer_datasheet", collection))
    for raw in _explicit_verified_terminal_records(component):
        item = dict(raw)
        authority = _token(item.get("authority"))
        source_kind = "connector_specification" if authority == "connector_specification" else ("user_verified" if authority == "user_verified" else "normalized_datasheet_evidence")
        if item.get("internal") is not True and not _text(item.get("accessibility") or item.get("classification")):
            if implementation_level in _EXTERNAL_IMPLEMENTATIONS or implementation_level == ImplementationClass.CONNECTOR.value:
                item["accessibility"] = "external"
            elif implementation_level in _PACKAGE_IMPLEMENTATIONS:
                item["accessibility"] = "package_pin"
        records.append((item, source_kind, _text(item.get("evidence_reference") or item.get("source_reference") or authority or "verified_physical_terminal")))

    terminals: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for raw, source_kind, source_reference in records:
        terminal = _normalize_terminal(
            raw,
            selected_part=selected_part,
            component_id=component_id,
            architecture_revision_id=architecture_revision_id,
            evidence_ids=evidence_ids,
            evidence_record=evidence_record,
            source_kind=source_kind,
            source_reference=source_reference,
            implementation_level=implementation_level,
        )
        if not terminal or terminal.get("exposed") is False:
            continue
        key = (
            _token(terminal.get("connector_id")),
            _token(terminal.get("physical_pin_number")),
            _token(terminal.get("pad_number")),
            _token(terminal.get("pin_name")),
        )
        if key in seen:
            continue
        seen.add(key)
        terminals.append(terminal)
    terminals.sort(key=lambda item: (
        _text(item.get("connector_id")),
        _text(item.get("physical_pin_number") or item.get("pad_number") or item.get("pin_name")),
    ))
    manufacturer = _text(selected_part.get("manufacturer"))
    mpn = _text(selected_part.get("mpn"))
    revision = _text(selected_part.get("evidence_revision") or selected_part.get("datasheet_revision"))
    evidence_backed = bool(evidence_records)
    complete = bool(terminals) and not unresolved_external_interfaces
    return {
        "schema_version": "2.0",
        "catalog_id": f"terminal_catalog:{_stable_id(manufacturer.casefold(), mpn.casefold(), revision.casefold(), implementation_level)}" if manufacturer and mpn else "",
        "part_identity": {"manufacturer": manufacturer, "mpn": mpn, "evidence_revision": revision},
        "component_id": component_id,
        "implementation_level": implementation_level,
        "source": "provider_backed_evidence" if evidence_backed else ("explicit_verified_definition" if terminals else "unresolved"),
        "terminals": terminals,
        "complete": complete,
        "unresolved_external_interfaces": sorted(set(unresolved_external_interfaces)),
        "external_only": implementation_level in _EXTERNAL_IMPLEMENTATIONS or implementation_level == ImplementationClass.CONNECTOR.value,
    }


class PhysicalTerminalCatalogService:
    """Hydrate verified terminal catalogs from the existing part/evidence stack."""

    def __init__(
        self,
        *,
        part_cache: NormalizedPartEvidenceCache | None = None,
        terminal_cache: NormalizedPhysicalTerminalCache | None = None,
        evidence_provider: Any | None = None,
        max_provider_calls: int | None = None,
    ):
        self.part_cache = part_cache or NormalizedPartEvidenceCache()
        self.terminal_cache = terminal_cache or NormalizedPhysicalTerminalCache()
        self.evidence_provider = evidence_provider
        self.provider_failures: list[dict[str, Any]] = []
        self.provider_attempts: list[dict[str, Any]] = []
        self.provider_call_count: int = 0
        self.max_provider_calls = None if max_provider_calls is None else max(0, int(max_provider_calls))

    def provider_budget_available(self) -> bool:
        return self.max_provider_calls is None or self.provider_call_count < self.max_provider_calls

    def catalog_for_part(
        self,
        selected_part: Mapping[str, Any],
        *,
        component: Mapping[str, Any] | None = None,
        architecture_revision_id: str = "",
        allow_provider_resolution: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        selected_part = _mapping(selected_part)
        component = _mapping(component)
        manufacturer = _text(selected_part.get("manufacturer"))
        mpn = _text(selected_part.get("mpn"))
        revision = _text(selected_part.get("evidence_revision") or selected_part.get("datasheet_revision"))
        # Component-scoped verified definitions are authority too. They must not
        # be shadowed by a previously cached catalog for the same commercial
        # identity, because a user-verified connector/pad definition may add or
        # constrain the exposed terminal surface for this realization.
        has_explicit_definition = bool(_explicit_verified_terminal_records(component))
        if manufacturer and mpn and not has_explicit_definition:
            cached = self.terminal_cache.get_catalog(manufacturer, mpn, revision) if revision else self.terminal_cache.get_latest_catalog(manufacturer, mpn)
            expected_level = _token(selected_part.get("implementation_level") or selected_part.get("module_classification"))
            if cached and cached.get("complete") is True and _token(cached.get("implementation_level")) == expected_level:
                cached = deepcopy(cached)
                cached["component_id"] = _text(selected_part.get("component_id") or component.get("id"))
                for terminal in _list(cached.get("terminals")):
                    if isinstance(terminal, MutableMapping):
                        terminal["component_id"] = cached["component_id"]
                        terminal["part_id"] = _text(selected_part.get("id"))
                        identity = _text(terminal.get("physical_pin_number") or terminal.get("pad_number") or terminal.get("pin_name") or terminal.get("terminal"))
                        connector_id = _text(terminal.get("connector_id"))
                        terminal["id"] = f"terminal:{cached['component_id']}:{_stable_id(selected_part.get('id'), connector_id, identity)}"
                        trace = _mapping(terminal.get("traceability"))
                        trace["architecture_revision_id"] = architecture_revision_id
                        trace["architecture_component_ids"] = [cached["component_id"]]
                        terminal["traceability"] = trace
                return cached

        evidence_record: dict[str, Any] = {}
        if manufacturer and mpn:
            evidence_record = self.part_cache.get_record(manufacturer, mpn, revision) if revision else (self.part_cache.get_latest_record(manufacturer, mpn) or {})
        if not evidence_record and implementation_identity(selected_part):
            evidence_record = self.part_cache.get_for_candidate(selected_part, revision) if revision else (self.part_cache.get_latest_for_candidate(selected_part) or {})
        if not evidence_record and _mapping(selected_part.get("evidence")):
            # The selected realization may already carry authoritative module or
            # external-device evidence even when no distributor-style MPN exists.
            evidence_record = deepcopy(dict(selected_part))

        catalog = normalize_terminal_catalog(
            selected_part,
            component=component,
            evidence_record=evidence_record,
            architecture_revision_id=architecture_revision_id,
        )

        # A partial evidence record must never suppress terminal hydration. Once
        # exact part resolution is complete, retrieve only the missing terminal
        # contract (pin table / connector table / header / pad map / AF table)
        # instead of re-running broad part search/resolution.
        if (
            catalog.get("complete") is not True
            and allow_provider_resolution
            and self.evidence_provider is not None
            and implementation_identity(selected_part)
        ):
            expected_level = _token(selected_part.get("implementation_level") or selected_part.get("module_classification"))
            required_fields = list(_TERMINAL_EVIDENCE_FIELDS.get(expected_level, ()))
            unresolved_surfaces = [
                _text(item) for item in _list(catalog.get("unresolved_external_interfaces")) if _text(item)
            ]
            if not _list(catalog.get("terminals")):
                unresolved_surfaces = _unique([*unresolved_surfaces, *required_fields])
            provider_input = deepcopy(dict(selected_part))
            if evidence_record:
                provider_input = {**provider_input, **deepcopy(dict(evidence_record))}
                provider_input["component_id"] = _text(selected_part.get("component_id") or component.get("id"))
                provider_input["id"] = _text(selected_part.get("id") or provider_input.get("id"))
                provider_input["implementation_level"] = expected_level
                provider_input["module_classification"] = expected_level
            targeted = getattr(self.evidence_provider, "resolve_terminal_evidence", None)
            broad = getattr(self.evidence_provider, "resolve_evidence", None)
            operation = ""
            resolver = None
            kwargs: dict[str, Any] = {"force": force}
            if callable(targeted):
                operation = "resolve_terminal_evidence"
                resolver = targeted
                kwargs.update({
                    "required_fields": required_fields,
                    "unresolved_surfaces": unresolved_surfaces,
                })
            elif not evidence_record and callable(broad):
                # Compatibility fallback only when there is no evidence record at
                # all. Partial evidence must not trigger broad rediscovery.
                operation = "resolve_evidence"
                resolver = broad

            if resolver is not None:
                attempt = {
                    "operation": operation,
                    "component_id": _text(selected_part.get("component_id") or component.get("id")),
                    "manufacturer": manufacturer,
                    "mpn": mpn,
                    "product_identity": implementation_identity(selected_part),
                    "required_fields": required_fields,
                    "unresolved_surfaces": unresolved_surfaces,
                    "status": "started",
                }
                if not self.provider_budget_available():
                    attempt["status"] = "provider_budget_deferred"
                    attempt["reason"] = "terminal_resolution_provider_budget_exhausted"
                    self.provider_attempts.append(attempt)
                    return catalog
                try:
                    self.provider_call_count += 1
                    refreshed = _mapping(resolver(provider_input, **kwargs))
                    if refreshed:
                        evidence_record = refreshed
                        self.part_cache.put(evidence_record)
                        catalog = normalize_terminal_catalog(
                            selected_part,
                            component=component,
                            evidence_record=evidence_record,
                            architecture_revision_id=architecture_revision_id,
                        )
                        attempt["status"] = "resolved" if catalog.get("complete") is True else "partial"
                        attempt["terminal_count"] = len(_list(catalog.get("terminals")))
                    else:
                        attempt["status"] = "no_evidence_returned"
                except TypeError as error:
                    # Older injected providers may implement the targeted method
                    # without the optional diagnostic keyword arguments. Only
                    # retry signature mismatch; an internal provider TypeError is
                    # a real failure and must not be hidden by a second call.
                    signature_mismatch = any(
                        token in str(error).lower()
                        for token in ("unexpected keyword", "keyword argument", "positional argument")
                    )
                    if not signature_mismatch:
                        attempt["status"] = "error"
                        attempt["error"] = str(error)[:1000]
                        self.provider_failures.append(deepcopy(attempt))
                    else:
                        if not self.provider_budget_available():
                            attempt["status"] = "provider_budget_deferred"
                            attempt["reason"] = "terminal_resolution_provider_budget_exhausted_before_signature_fallback"
                            self.provider_attempts.append(attempt)
                            return catalog
                        try:
                            self.provider_call_count += 1
                            refreshed = _mapping(resolver(provider_input, force=force))
                            if refreshed:
                                evidence_record = refreshed
                                self.part_cache.put(evidence_record)
                                catalog = normalize_terminal_catalog(
                                    selected_part,
                                    component=component,
                                    evidence_record=evidence_record,
                                    architecture_revision_id=architecture_revision_id,
                                )
                                attempt["status"] = "resolved" if catalog.get("complete") is True else "partial"
                                attempt["terminal_count"] = len(_list(catalog.get("terminals")))
                            else:
                                attempt["status"] = "no_evidence_returned"
                        except Exception as fallback_error:
                            attempt["status"] = "error"
                            attempt["error"] = str(fallback_error)[:1000]
                            self.provider_failures.append(deepcopy(attempt))
                except Exception as error:
                    attempt["status"] = "error"
                    attempt["error"] = str(error)[:1000]
                    self.provider_failures.append(deepcopy(attempt))
                self.provider_attempts.append(attempt)

        # Only provider-backed evidence is reusable as a cross-project part
        # catalog. Component/user-scoped verified definitions remain local to
        # the realization that supplied them.
        if manufacturer and mpn and catalog.get("complete") is True and catalog.get("source") == "provider_backed_evidence":
            self.terminal_cache.put(catalog)
        catalog["hydration_diagnostics"] = {
            "provider_attempts": [
                deepcopy(item) for item in self.provider_attempts
                if _text(item.get("component_id")) == _text(selected_part.get("component_id") or component.get("id"))
            ],
            "provider_failures": [
                deepcopy(item) for item in self.provider_failures
                if _text(item.get("component_id")) == _text(selected_part.get("component_id") or component.get("id"))
            ],
            "required_fields": list(_TERMINAL_EVIDENCE_FIELDS.get(
                _token(selected_part.get("implementation_level") or selected_part.get("module_classification")), ()
            )),
        }
        return catalog


def _terminal_aliases(terminal: Mapping[str, Any]) -> set[str]:
    values = [
        terminal.get("terminal"), terminal.get("physical_pin_number"), terminal.get("pad_number"), terminal.get("pin_name"),
        *_list(terminal.get("alternate_functions")), *_list(terminal.get("logical_roles")),
    ]
    aliases = {_token(value) for value in values if _token(value)}
    expanded = set(aliases)
    for alias in aliases:
        gpio = re.search(r"(?:^|_)(?:gpio|io)(\d+)(?:_|$)", alias)
        if gpio:
            expanded.update({f"gpio{gpio.group(1)}", f"io{gpio.group(1)}"})
        if re.search(r"(?:^|_)(?:i2c_)?sda(?:_|$)", alias):
            expanded.update({"sda", "i2c_sda"})
        if re.search(r"(?:^|_)(?:i2c_)?scl(?:_|$)", alias):
            expanded.update({"scl", "i2c_scl"})
        if re.search(r"(?:^|_)(?:uart|usart)\d*_?tx(?:_|$)", alias) or alias in {"tx", "txd"}:
            expanded.add("uart_tx")
        if re.search(r"(?:^|_)(?:uart|usart)\d*_?rx(?:_|$)", alias) or alias in {"rx", "rxd"}:
            expanded.add("uart_rx")
        if alias in {"gnd", "ground", "vss", "agnd", "dgnd", "pgnd"}:
            expanded.update({"gnd", "ground", "return"})
        if alias in {"vdd", "vcc", "vin", "vbat", "power", "supply"}:
            expanded.update({"power", "supply"})
    return expanded


def _logical_keys(endpoint: Mapping[str, Any], hint: str = "") -> set[str]:
    role = _token(endpoint.get("logical_role"))
    protocol = _token(endpoint.get("protocol"))
    direction = _token(endpoint.get("direction"))
    values = {_token(hint), role, protocol}
    values.discard("")
    if role in {"tx", "uart_tx", "transmit"} or ("uart" in protocol and direction == "output"):
        values.update({"tx", "uart_tx"})
    if role in {"rx", "uart_rx", "receive"} or ("uart" in protocol and direction == "input"):
        values.update({"rx", "uart_rx"})
    if "sda" in role:
        values.update({"sda", "i2c_sda"})
    if "scl" in role:
        values.update({"scl", "i2c_scl"})
    if role in {"ground", "gnd", "return"}:
        values.update({"gnd", "ground", "return"})
    if role in {"power", "supply", "vcc", "vdd", "vin", "vbat"}:
        values.update({"power", "supply"})
    return values


def _endpoint_constraint_values(endpoint: Mapping[str, Any], *keys: str) -> list[str]:
    values: list[Any] = []
    nested = _mapping(endpoint.get("constraints") or endpoint.get("pin_constraints") or endpoint.get("allocation_constraints"))
    metadata = _mapping(endpoint.get("metadata"))
    for key in keys:
        values.extend(_list(endpoint.get(key)))
        values.extend(_list(nested.get(key)))
        values.extend(_list(metadata.get(key)))
    return _unique(values)


def _required_function_keys(endpoint: Mapping[str, Any]) -> set[str]:
    return {
        _token(value)
        for value in _endpoint_constraint_values(
            endpoint,
            "required_alternate_function",
            "required_alternate_functions",
            "alternate_function",
            "pin_function",
        )
        if _token(value)
    }


def _endpoint_peripheral_instance(endpoint: Mapping[str, Any], semantic_keys: set[str]) -> tuple[str, str] | None:
    values = [
        *semantic_keys,
        *_endpoint_constraint_values(
            endpoint,
            "peripheral_instance",
            "peripheral",
            "peripheral_id",
            "controller_peripheral",
            "required_alternate_function",
            "required_alternate_functions",
        ),
    ]
    for value in values:
        instance = _peripheral_instance(_text(value))
        if instance:
            return instance
    return None


def _is_power_role(keys: set[str]) -> bool:
    return bool(keys & {"power", "supply", "gnd", "ground", "return", "vcc", "vdd", "vin", "vbat"})


def _direction_compatible(endpoint_direction: str, terminal_direction: str) -> bool:
    endpoint_direction = _token(endpoint_direction)
    terminal_direction = _token(terminal_direction)
    if endpoint_direction not in {"input", "output"} or terminal_direction in {"", "unspecified", "bidirectional"}:
        return True
    return endpoint_direction == terminal_direction


def _peripheral_instance(value: str) -> tuple[str, str] | None:
    match = re.search(
        r"(?:^|_|\b)(uart|usart|i2c|spi|tim|can)(\d+)(?=_|\b|$)",
        value,
        flags=re.IGNORECASE,
    )
    return (match.group(1).lower(), match.group(2)) if match else None


def _candidate_terminals(endpoint: Mapping[str, Any], terminals: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    hint = _text(endpoint.get("physical_terminal"))
    semantic_keys = _logical_keys(endpoint)
    keys = set(semantic_keys)
    hint_key = _token(hint)
    if hint_key:
        keys.add(hint_key)
    valid: list[tuple[int, dict[str, Any]]] = []
    rejected: list[dict[str, Any]] = []
    endpoint_instance = _endpoint_peripheral_instance(endpoint, semantic_keys)
    required_function_keys = _required_function_keys(endpoint)
    power_role = _is_power_role(semantic_keys)
    for raw in terminals:
        terminal = dict(raw)
        aliases = _terminal_aliases(terminal)
        reason = ""
        if terminal.get("exposed") is False:
            reason = "terminal_not_exposed"
        elif terminal.get("nc") or _token(terminal.get("electrical_type")) == "nc":
            reason = "nc_pin"
        elif not power_role and _token(terminal.get("electrical_type")) in _POWER_TYPES:
            reason = "power_pin_used_as_signal"
        elif not _direction_compatible(_text(endpoint.get("direction")), _text(terminal.get("direction"))):
            reason = "direction_mismatch"
        if reason:
            rejected.append({"terminal_id": terminal.get("id"), "reason": reason})
            continue

        terminal_instance = None
        for alias in aliases:
            terminal_instance = _peripheral_instance(alias)
            if terminal_instance:
                break
        if endpoint_instance:
            if terminal_instance != endpoint_instance:
                rejected.append({"terminal_id": terminal.get("id"), "reason": "peripheral_instance_mismatch"})
                continue
        if required_function_keys and not (required_function_keys & aliases):
            rejected.append({"terminal_id": terminal.get("id"), "reason": "required_function_mismatch"})
            continue

        semantic_overlap = semantic_keys & aliases
        hint_match = bool(hint_key and hint_key in aliases)
        # A pin-looking architecture/model hint is never sufficient authority
        # for a signal assignment. The verified catalog must also advertise a
        # compatible logical/alternate function. This prevents e.g. a PA9 hint
        # from forcing UART_TX onto a PA9 catalog entry that only supports TIM.
        if not power_role and not semantic_overlap:
            if hint_match:
                rejected.append({"terminal_id": terminal.get("id"), "reason": "alternate_function_mismatch"})
            continue

        score = len(semantic_overlap) * 10
        if required_function_keys & aliases:
            score += 60
        if hint_match:
            score += 100
        if power_role:
            etype = _token(terminal.get("electrical_type"))
            if semantic_keys & {"gnd", "ground", "return"}:
                if etype not in {"ground", "return"}:
                    continue
            elif etype not in {"power", "power_in", "power_out"}:
                continue
            score += 20
        valid.append((score, terminal))
    valid.sort(key=lambda item: (-item[0], _text(item[1].get("physical_pin_number") or item[1].get("pad_number") or item[1].get("pin_name"))))
    if not valid:
        return [], rejected
    best_score = valid[0][0]
    best = [terminal for score, terminal in valid if score == best_score]
    return best, rejected


def _assignment_signature(endpoint: Mapping[str, Any], terminal: Mapping[str, Any]) -> str:
    keys = sorted(_logical_keys(endpoint))
    instance = _peripheral_instance(" ".join([*keys, *_list(terminal.get("alternate_functions"))]))
    if instance:
        return f"{instance[0]}{instance[1]}:{_token(endpoint.get('logical_role'))}:{_token(endpoint.get('direction'))}"
    return f"{_token(endpoint.get('protocol'))}:{_token(endpoint.get('logical_role'))}:{_token(endpoint.get('direction'))}"


def filter_renderer_endpoints(
    endpoints: Sequence[Mapping[str, Any]],
    terminals_by_component: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Allow only endpoints that resolve to an authoritative physical terminal."""
    valid: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for endpoint in endpoints:
        component_id = _text(endpoint.get("component_id") or endpoint.get("part_id"))
        requested = _text(endpoint.get("physical_terminal") or endpoint.get("pin") or endpoint.get("pin_number"))
        matches = [
            terminal for terminal in _list(terminals_by_component.get(component_id))
            if isinstance(terminal, Mapping) and _token(requested) in _terminal_aliases(terminal)
        ]
        matches = [terminal for terminal in matches if terminal.get("exposed") is not False and not terminal.get("nc") and _text(terminal.get("status")) in _VERIFIED_STATES]
        if len(matches) != 1:
            rejected.append({**dict(endpoint), "reason": "unverified_or_ambiguous_physical_terminal"})
            continue
        terminal = matches[0]
        valid.append({
            **dict(endpoint),
            "physical_terminal_id": _text(terminal.get("id")),
            "pin": _text(terminal.get("pin_name") or terminal.get("terminal")),
            "pin_number": _text(terminal.get("physical_pin_number") or terminal.get("pad_number")),
        })
    return valid, rejected


def resolve_revision_terminals(
    revision_body: Mapping[str, Any],
    *,
    components: Sequence[Mapping[str, Any]],
    part_cache: NormalizedPartEvidenceCache | None = None,
    terminal_cache: NormalizedPhysicalTerminalCache | None = None,
    evidence_provider: Any | None = None,
    allow_provider_resolution: bool = False,
    eligible_component_ids: Sequence[str] | None = None,
    cancellation_check: Any | None = None,
    deadline_monotonic: float | None = None,
    max_provider_calls: int | None = None,
) -> dict[str, Any]:
    """Resolve terminal catalogs + logical endpoint assignments for one revision."""
    body = deepcopy(dict(revision_body))

    def ensure_running(stage: str) -> None:
        # The outer orchestrator sets cancellation when a hard deadline expires.
        # Check the shared deadline first so bounded exhaustion is classified as
        # a timeout rather than a false internal RuntimeError.
        if deadline_monotonic is not None and time.monotonic() >= float(deadline_monotonic):
            raise TimeoutError(f"Physical terminal resolution deadline exceeded during {stage}.")
        if callable(cancellation_check) and cancellation_check():
            raise RuntimeError(f"Physical terminal resolution cancelled during {stage}.")

    ensure_running("initialization")
    architecture_revision_id = _text(body.get("architecture_revision_id"))
    components_by_id = {_text(item.get("id")): dict(item) for item in components if isinstance(item, Mapping) and _text(item.get("id"))}
    role_by_component = {
        _text(item.get("component_id")): dict(item)
        for item in _list(body.get("implementation_roles"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }
    part_summary = _mapping(body.get("part_resolution_summary"))
    if "schematic_ready_component_ids" in part_summary:
        schematic_ready_ids = {
            _text(value) for value in _list(part_summary.get("schematic_ready_component_ids"))
            if _text(value)
        }
    else:
        # Legacy/direct unit fixtures predate progressive readiness. Preserve
        # their behavior by treating selected non-mechanical parts as ready for
        # terminal work.
        schematic_ready_ids = {
            _text(item.get("component_id")) for item in _list(body.get("selected_parts"))
            if isinstance(item, Mapping) and _text(item.get("component_id"))
        }
    hydration_target_ids = (
        set(schematic_ready_ids)
        if eligible_component_ids is None
        else {_text(value) for value in eligible_component_ids if _text(value)}
    )
    # ``eligible_ids`` is retained as the local hydration-workset name for the
    # catalog loop below. Endpoint allocation must *not* use this scoped batch
    # as global readiness authority; doing so made every cross-batch interface
    # pending again and prevented incremental terminal convergence.
    eligible_ids = hydration_target_ids
    prior_terminal_summary = _mapping(body.get("terminal_resolution_summary"))
    prior_hydrated_ids = {
        _text(value) for value in _list(prior_terminal_summary.get("physically_hydrated_component_ids"))
        if _text(value)
    }
    required_component_ids = {
        _text(value) for value in _list(part_summary.get("required_component_ids")) if _text(value)
    } or {
        component_id for component_id, role in role_by_component.items()
        if role.get("included_in_electrical_realization") is not False
        and _text(role.get("implementation_class")) != ImplementationClass.MECHANICAL_ONLY.value
    }
    # Components that are schematic-ready but outside this action's hydration
    # batch are not pending evidence. Only genuinely non-schematic-ready parts
    # belong in the evidence dependency set.
    skipped_pending_evidence = sorted(required_component_ids - schematic_ready_ids)
    service = PhysicalTerminalCatalogService(
        part_cache=part_cache,
        terminal_cache=terminal_cache,
        evidence_provider=evidence_provider,
        max_provider_calls=max_provider_calls,
    )

    def emit_terminal_progress(message: str, **metadata: Any) -> None:
        emitter = getattr(evidence_provider, "_emit", None)
        if callable(emitter):
            try:
                emitter("terminal_resolution", message, **metadata)
            except Exception:
                pass

    catalogs: dict[str, dict[str, Any]] = {}
    # Preserve previously verified terminals on components outside the current
    # progressive eligibility set; never preserve architecture-only proposals as
    # physical authority.
    all_terminals: list[dict[str, Any]] = [
        deepcopy(dict(item)) for item in _list(body.get("physical_terminals"))
        if isinstance(item, Mapping)
        and _text(item.get("component_id")) not in eligible_ids
        and _text(item.get("status") or item.get("verification_status")) in _VERIFIED_STATES
    ]
    catalog_missing: list[str] = []
    catalog_incomplete: list[str] = []
    eligible_selected_parts = [
        item for item in _list(body.get("selected_parts"))
        if isinstance(item, Mapping)
        and _text(item.get("component_id")) in eligible_ids
        and _text(role_by_component.get(_text(item.get("component_id")), {}).get("implementation_class")) != ImplementationClass.MECHANICAL_ONLY.value
    ]
    catalog_total = len(eligible_selected_parts)
    catalog_completed = 0
    for selected_part in _list(body.get("selected_parts")):
        ensure_running("catalog hydration")
        if not isinstance(selected_part, Mapping):
            continue
        component_id = _text(selected_part.get("component_id"))
        role = role_by_component.get(component_id, {})
        if _text(role.get("implementation_class")) == ImplementationClass.MECHANICAL_ONLY.value:
            continue
        if component_id not in eligible_ids:
            continue
        catalog = service.catalog_for_part(
            selected_part,
            component=components_by_id.get(component_id),
            architecture_revision_id=architecture_revision_id,
            allow_provider_resolution=allow_provider_resolution,
        )
        catalogs[component_id] = catalog
        terminals = [dict(item) for item in _list(catalog.get("terminals")) if isinstance(item, Mapping)]
        if not terminals:
            catalog_missing.append(component_id)
        if not catalog.get("complete"):
            catalog_incomplete.append(component_id)
        all_terminals.extend(terminals)
        catalog_completed += 1
        emit_terminal_progress(
            f"Physical terminal catalog hydrated — {catalog_completed}/{max(1, catalog_total)} components",
            component_id=component_id,
            terminal_component_completed_count=catalog_completed,
            terminal_component_total=catalog_total,
            physical_terminal_count=len(all_terminals),
            status="active",
        )

    complete_catalog_ids = {
        component_id for component_id, catalog in catalogs.items()
        if catalog.get("complete") is True and _list(catalog.get("terminals"))
    }
    allocation_ready_ids = (prior_hydrated_ids | complete_catalog_ids) & schematic_ready_ids

    terminals_by_component = {
        component_id: [item for item in all_terminals if _text(item.get("component_id")) == component_id]
        for component_id in required_component_ids | set(catalogs)
    }
    findings: list[dict[str, Any]] = [
        dict(item) for item in _list(body.get("findings")) if isinstance(item, Mapping) and not _text(item.get("code")).startswith("PHYSICAL_TERMINAL.")
    ]
    selected_by_component = {
        _text(item.get("component_id")): dict(item)
        for item in _list(body.get("selected_parts"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }
    for component_id in sorted(set(catalog_incomplete)):
        selected = selected_by_component.get(component_id, {})
        catalog = catalogs.get(component_id, {})
        unresolved_surfaces = [str(item) for item in _list(catalog.get("unresolved_external_interfaces")) if _text(item)]
        findings.append({
            "id": f"finding:{_stable_id('terminal_catalog_evidence', component_id, ','.join(unresolved_surfaces))}",
            "code": "PHYSICAL_TERMINAL.UNRESOLVED",
            "severity": "blocker",
            "classification": "blocker",
            "subject_type": "component",
            "subject_id": component_id,
            "message": (
                "The selected physical implementation is resolved, but no authoritative physical-terminal contract could be established."
                if not unresolved_surfaces
                else f"The selected physical implementation is resolved, but required external terminal evidence remains incomplete ({', '.join(unresolved_surfaces)})."
            ),
            "affected_part_ids": [_text(selected.get("id"))] if _text(selected.get("id")) else [],
            "terminal_hydration_diagnostics": deepcopy(catalog.get("hydration_diagnostics") or {}),
            "traceability": deepcopy(selected.get("traceability") or {}),
        })
    unresolved_endpoints: list[str] = []
    decision_endpoints: list[str] = []
    pending_dependency_endpoints: list[str] = []
    assignments: list[dict[str, Any]] = []
    ownership: dict[tuple[str, str], list[tuple[str, str]]] = {}
    intents: list[dict[str, Any]] = []
    eligible_endpoint_total = 0
    for raw_intent in _list(body.get("interface_intents")):
        ensure_running("endpoint planning")
        if not isinstance(raw_intent, Mapping):
            continue
        endpoint_component_ids = [
            _text(_mapping(raw_intent.get(endpoint_name)).get("component_id"))
            for endpoint_name in ("source", "target")
        ]
        if endpoint_component_ids and all(component_id in allocation_ready_ids for component_id in endpoint_component_ids if component_id):
            eligible_endpoint_total += sum(1 for component_id in endpoint_component_ids if component_id)
    processed_eligible_endpoints = 0

    for raw_intent in _list(body.get("interface_intents")):
        ensure_running("endpoint allocation")
        if not isinstance(raw_intent, Mapping):
            continue
        intent = deepcopy(dict(raw_intent))
        interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
        intent_component_ids = _unique(
            _text(_mapping(intent.get(endpoint_name)).get("component_id"))
            for endpoint_name in ("source", "target")
        )
        dependency_component_ids = sorted(
            component_id for component_id in intent_component_ids
            if component_id and component_id not in allocation_ready_ids
        )
        # An interface is one dependency unit. If either endpoint has not reached
        # schematic-contract readiness, do not consume/allocate a physical pin on
        # the ready side yet. The ready component's terminal *catalog* can still
        # hydrate independently; only this cross-island endpoint assignment waits.
        if dependency_component_ids:
            for endpoint_name in ("source", "target"):
                endpoint = _mapping(intent.get(endpoint_name))
                component_id = _text(endpoint.get("component_id"))
                endpoint_key = f"{interface_id}:{endpoint_name}"
                pending_dependency_endpoints.append(endpoint_key)
                endpoint["physical_terminal"] = None
                endpoint["physical_terminal_id"] = ""
                endpoint["physical_terminal_status"] = PhysicalTerminalStatus.UNRESOLVED.value
                findings.append({
                    "id": f"finding:{_stable_id('terminal_pending_dependency', endpoint_key)}",
                    "code": "PHYSICAL_TERMINAL.PENDING_DEPENDENCY",
                    "severity": "pending_dependency",
                    "classification": "pending_dependency",
                    "subject_type": "interface_endpoint",
                    "subject_id": endpoint_key,
                    "message": "Physical endpoint assignment is pending because the connected interface crosses an unresolved schematic-contract dependency island.",
                    "traceability": deepcopy(intent.get("traceability") or {}),
                    "metadata": {
                        "missing_prerequisite": "schematic_contract_ready",
                        "component_id": component_id,
                        "dependency_component_ids": dependency_component_ids,
                    },
                })
                intent[endpoint_name] = endpoint
            intents.append(intent)
            continue

        for endpoint_name in ("source", "target"):
            endpoint = _mapping(intent.get(endpoint_name))
            component_id = _text(endpoint.get("component_id"))
            endpoint_key = f"{interface_id}:{endpoint_name}"
            terminals = terminals_by_component.get(component_id, [])
            best, rejected = _candidate_terminals(endpoint, terminals)
            if len(best) == 1:
                terminal = best[0]
                signature = _assignment_signature(endpoint, terminal)
                physical_identity = _text(terminal.get("physical_pin_number") or terminal.get("pad_number") or terminal.get("pin_name"))
                owner_key = (component_id, physical_identity)
                prior = ownership.setdefault(owner_key, [])
                exclusive = terminal.get("exclusive") is not False
                # Physical exclusivity applies uniformly to package pins, pads,
                # connector contacts, and pigtails. A second logical owner is a
                # blocker unless the authoritative terminal contract explicitly
                # marks that terminal shareable (exclusive=False).
                exclusive_reuse = bool(prior and exclusive)
                incompatible = bool(prior and any(previous_signature != signature for _, previous_signature in prior))
                if exclusive_reuse or incompatible:
                    findings.append({
                        "id": f"finding:{_stable_id('duplicate_pin', component_id, physical_identity, endpoint_key)}",
                        "code": "PHYSICAL_TERMINAL.DUPLICATE_OWNERSHIP",
                        "severity": "blocker",
                        "subject_type": "interface_endpoint",
                        "subject_id": endpoint_key,
                        "message": f"Physical terminal {physical_identity} on {component_id} is assigned to incompatible functions.",
                        "traceability": deepcopy(intent.get("traceability") or {}),
                    })
                    unresolved_endpoints.append(endpoint_key)
                    endpoint["physical_terminal"] = None
                    endpoint["physical_terminal_status"] = PhysicalTerminalStatus.UNRESOLVED.value
                else:
                    prior.append((endpoint_key, signature))
                    endpoint["physical_terminal"] = physical_identity
                    endpoint["physical_terminal_id"] = _text(terminal.get("id"))
                    endpoint["physical_pin_number"] = _text(terminal.get("physical_pin_number"))
                    endpoint["pad_number"] = _text(terminal.get("pad_number"))
                    endpoint["physical_terminal_status"] = PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value
                    endpoint["evidence_id"] = _text(terminal.get("evidence_id"))
                    endpoint["confidence"] = _confidence(terminal.get("confidence"), 0.95)
                    assignments.append({
                        "interface_id": interface_id,
                        "endpoint": endpoint_name,
                        "component_id": component_id,
                        "terminal_id": _text(terminal.get("id")),
                        "physical_terminal": physical_identity,
                        "logical_role": _text(endpoint.get("logical_role")),
                    })
            elif len(best) > 1:
                decision_endpoints.append(endpoint_key)
                endpoint["physical_terminal"] = None
                endpoint["physical_terminal_status"] = PhysicalTerminalStatus.UNRESOLVED.value
                endpoint["candidate_terminal_ids"] = [_text(item.get("id")) for item in best]
                findings.append({
                    "id": f"finding:{_stable_id('decision', endpoint_key)}",
                    "code": "PHYSICAL_TERMINAL.DESIGN_DECISION_REQUIRED",
                    "severity": "verification",
                    "subject_type": "interface_endpoint",
                    "subject_id": endpoint_key,
                    "message": f"Multiple documented physical terminals satisfy {_text(endpoint.get('logical_role') or intent.get('protocol') or 'this logical interface')}; an explicit design decision is required.",
                    "traceability": deepcopy(intent.get("traceability") or {}),
                })
            else:
                unresolved_endpoints.append(endpoint_key)
                endpoint["physical_terminal"] = None
                endpoint["physical_terminal_status"] = PhysicalTerminalStatus.UNRESOLVED.value
                if rejected:
                    codes = sorted({_text(item.get("reason")) for item in rejected if _text(item.get("reason"))})
                    findings.append({
                        "id": f"finding:{_stable_id('no_valid_terminal', endpoint_key, ','.join(codes))}",
                        "code": "PHYSICAL_TERMINAL.NO_VALID_ASSIGNMENT",
                        # A documented exact terminal catalog exists and none of
                        # its terminals can satisfy the required endpoint. This
                        # is a real deterministic incompatibility, not merely an
                        # evidence wait state. Dependency normalization will
                        # still demote it to pending_dependency when the exact
                        # part prerequisite itself is unresolved.
                        "severity": "blocker",
                        "subject_type": "interface_endpoint",
                        "subject_id": endpoint_key,
                        "message": f"No documented physical terminal can satisfy this endpoint ({', '.join(codes)}).",
                        "traceability": deepcopy(intent.get("traceability") or {}),
                    })
            intent[endpoint_name] = endpoint
            if component_id in eligible_ids:
                processed_eligible_endpoints += 1
                emit_terminal_progress(
                    f"Resolving physical terminals — {len(assignments)}/{max(1, eligible_endpoint_total)} endpoints resolved",
                    component_id=component_id,
                    architecture_interface_id=interface_id,
                    processed_endpoint_count=processed_eligible_endpoints,
                    resolved_endpoint_count=len(assignments),
                    required_endpoint_count=eligible_endpoint_total,
                    status="active",
                )
        intents.append(intent)

    # A bare IC cannot be wiring-ready while required documented supply/ground
    # pins are absent from the logical endpoint allocation. This records the
    # omission; support-network synthesis is intentionally out of scope.
    assigned_terminal_ids = {_text(item.get("terminal_id")) for item in assignments}
    mandatory_omissions: list[str] = []
    for component_id, role in role_by_component.items():
        if _text(role.get("implementation_class")) != ImplementationClass.BARE_IC.value:
            continue
        for terminal in terminals_by_component.get(component_id, []):
            if not terminal.get("required") or _token(terminal.get("electrical_type")) not in {"power", "power_in", "ground", "return"}:
                continue
            terminal_id = _text(terminal.get("id"))
            if terminal_id in assigned_terminal_ids:
                continue
            mandatory_omissions.append(terminal_id)
            findings.append({
                "id": f"finding:{_stable_id('mandatory_power', terminal_id)}",
                "code": "PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED",
                "severity": "blocker",
                "subject_type": "physical_terminal",
                "subject_id": terminal_id,
                "message": f"Required documented {_text(terminal.get('pin_name') or terminal.get('terminal'))} terminal on bare IC {component_id} has no realized power/ground endpoint.",
                "traceability": deepcopy(terminal.get("traceability") or {}),
            })

    requirements: list[dict[str, Any]] = []
    assigned_endpoint_keys = {f"{item['interface_id']}:{item['endpoint']}" for item in assignments}
    catalog_components = {component_id for component_id, catalog in catalogs.items() if _list(catalog.get("terminals"))}
    for raw in _list(body.get("electrical_requirements")):
        if not isinstance(raw, Mapping):
            continue
        requirement = deepcopy(dict(raw))
        kind = _text(requirement.get("kind"))
        subject_id = _text(requirement.get("subject_id"))
        if kind == "physical_pin_catalog" and subject_id in catalog_components:
            requirement["status"] = PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value
        elif kind == "physical_terminal" and subject_id in assigned_endpoint_keys:
            requirement["status"] = PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value
        requirements.append(requirement)

    endpoint_component_ids = {
        _text(_mapping(intent.get(endpoint_name)).get("component_id"))
        for intent in intents
        for endpoint_name in ("source", "target")
        if _text(_mapping(intent.get(endpoint_name)).get("component_id"))
    }
    components_with_mandatory_omissions = {
        _text(item.get("component_id")) for item in all_terminals
        if _text(item.get("id")) in set(mandatory_omissions)
    }
    physically_hydrated_component_ids = sorted(
        component_id for component_id in allocation_ready_ids
        if component_id not in set(catalog_incomplete)
        and component_id not in components_with_mandatory_omissions
        and (
            component_id in complete_catalog_ids
            or component_id in prior_hydrated_ids
            or component_id not in endpoint_component_ids
        )
    )
    physical_pending_component_ids = sorted(required_component_ids - set(physically_hydrated_component_ids))

    if decision_endpoints:
        terminal_status = TerminalResolutionStatus.DESIGN_DECISION_REQUIRED.value
    elif unresolved_endpoints or catalog_incomplete or mandatory_omissions:
        terminal_status = (
            TerminalResolutionStatus.TERMINALS_PARTIAL.value
            if physically_hydrated_component_ids
            else TerminalResolutionStatus.TERMINALS_UNRESOLVED.value
        )
    elif pending_dependency_endpoints or skipped_pending_evidence:
        terminal_status = TerminalResolutionStatus.TERMINALS_PARTIAL.value
    else:
        terminal_status = TerminalResolutionStatus.TERMINALS_RESOLVED.value

    parts_ready = body.get("schematic_parts_ready") is True or body.get("parts_ready") is True
    blocking_findings = [item for item in findings if _text(item.get("code")).startswith("PHYSICAL_TERMINAL.") and _text(item.get("severity")) in {"blocker", "error"}]
    wiring_ready = bool(parts_ready and terminal_status == TerminalResolutionStatus.TERMINALS_RESOLVED.value and not blocking_findings)
    attempted_component_ids = {
        _text(item.get("component_id")) for item in service.provider_attempts
        if _text(item.get("component_id"))
    }
    if attempted_component_ids:
        updated_parts: list[dict[str, Any]] = []
        for raw_part in _list(body.get("selected_parts")):
            if not isinstance(raw_part, Mapping):
                continue
            part = deepcopy(dict(raw_part))
            component_id = _text(part.get("component_id"))
            attempts = normalize_attempt_counters(part.get("resolution_attempts"))
            if component_id in attempted_component_ids:
                attempts["terminal_attempts"] += 1
                part["current_strategy"] = "terminal_evidence_retrieval"
            part["resolution_attempts"] = attempts
            updated_parts.append(part)
        body["selected_parts"] = updated_parts

    body.update({
        "interface_intents": intents,
        "physical_terminals": sorted(all_terminals, key=lambda item: (_text(item.get("component_id")), _text(item.get("physical_pin_number") or item.get("pad_number") or item.get("pin_name")))),
        "electrical_requirements": requirements,
        "findings": findings,
        "terminal_resolution_status": terminal_status,
        "wiring_ready": wiring_ready,
        "terminal_resolution_summary": {
            "catalog_component_count": len(catalog_components),
            "missing_catalog_component_ids": sorted(catalog_missing),
            "incomplete_catalog_component_ids": sorted(set(catalog_incomplete)),
            "unresolved_external_interfaces": {
                component_id: deepcopy(catalogs.get(component_id, {}).get("unresolved_external_interfaces") or [])
                for component_id in sorted(set(catalog_incomplete))
                if catalogs.get(component_id, {}).get("unresolved_external_interfaces")
            },
            "resolved_endpoint_count": len(assignments),
            "processed_endpoint_count": processed_eligible_endpoints,
            "required_endpoint_count": eligible_endpoint_total,
            "unresolved_endpoint_ids": sorted(set(unresolved_endpoints)),
            "decision_endpoint_ids": sorted(set(decision_endpoints)),
            "pending_dependency_endpoint_ids": sorted(set(pending_dependency_endpoints)),
            "eligible_component_ids": sorted(eligible_ids),
            "skipped_pending_evidence_component_ids": skipped_pending_evidence,
            "physically_hydrated_component_ids": physically_hydrated_component_ids,
            "physical_terminals_ready_component_ids": physically_hydrated_component_ids,
            "physical_pending_component_ids": physical_pending_component_ids,
            "mandatory_power_omission_ids": sorted(set(mandatory_omissions)),
            "physical_terminal_count": len(all_terminals),
        },
        "terminal_resolution_attempt": {
            "provider": type(evidence_provider).__name__ if evidence_provider is not None else "cache_only",
            "allow_provider_resolution": bool(allow_provider_resolution),
            "provider_attempts": deepcopy(service.provider_attempts),
            "provider_failures": deepcopy(service.provider_failures),
            "provider_call_count": int(service.provider_call_count),
            "provider_call_limit": service.max_provider_calls,
            "provider_budget_exhausted": bool(
                service.max_provider_calls is not None
                and service.provider_call_count >= service.max_provider_calls
            ),
            "budget_usage": {
                "terminal_resolution_attempts": max(1, int(service.provider_call_count)),
            },
        },
    })
    emit_terminal_progress(
        f"Physical terminal checkpoint committed — {len(assignments)}/{max(1, eligible_endpoint_total)} endpoints resolved",
        processed_endpoint_count=processed_eligible_endpoints,
        resolved_endpoint_count=len(assignments),
        required_endpoint_count=eligible_endpoint_total,
        physical_terminal_count=len(all_terminals),
        status="done",
    )
    body = reconcile_revision_part_states(body)
    component_by_id = {
        _text(item.get("id")): dict(item) for item in _list(components)
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    refreshed_parts: list[dict[str, Any]] = []
    for raw_part in _list(body.get("selected_parts")):
        if not isinstance(raw_part, Mapping):
            continue
        part = deepcopy(dict(raw_part))
        component_id = _text(part.get("component_id"))
        part["proof_work_queue"] = build_proof_work_queue(
            component_by_id.get(component_id, {"id": component_id}), part, include_downstream=True
        )
        refreshed_parts.append(part)
    if refreshed_parts:
        body["selected_parts"] = refreshed_parts

    # Terminal hydration is a later evidence stage than source promotion. Add
    # complete verified physical-terminal contracts to the exact-identity cache
    # without renewing the source-document revalidation clock. The cache method
    # still requires an existing authoritative manufacturer EvidenceRecord.
    try:
        authoritative_cache = get_authoritative_evidence_cache()
        persisted_parts: list[dict[str, Any]] = []
        for raw_part in _list(body.get("selected_parts")):
            if not isinstance(raw_part, Mapping):
                continue
            part = deepcopy(dict(raw_part))
            terminals = [
                deepcopy(dict(item))
                for item in _list(part.get("verified_physical_terminals"))
                if isinstance(item, Mapping)
            ]
            if terminals:
                prior_cached = authoritative_cache.lookup_exact(part, include_stale=True)
                cached = authoritative_cache.augment_verified_facts(part)
                if cached:
                    current = authoritative_cache.lookup_exact(part, include_stale=True) or cached
                    part["authoritative_evidence_cache"] = {
                        "cache_hit": prior_cached is not None,
                        "cache_key": _text(cached.get("cache_key")),
                        "stale": current.get("stale") is True,
                        "cached_at": _text(cached.get("cached_at")),
                        "revalidate_after": _text(cached.get("revalidate_after")),
                        "document_hashes": deepcopy(_list(cached.get("document_hashes"))),
                        "fact_augmented_at": _text(cached.get("fact_augmented_at")),
                    }
            persisted_parts.append(part)
        if persisted_parts:
            body["selected_parts"] = persisted_parts
    except Exception:
        # Cache persistence is an optimization/durability layer, never a release
        # authority bypass and never a reason to weaken terminal/ERC results.
        pass

    from .findings import normalize_revision_findings
    return normalize_revision_findings(body)


__all__ = [
    "PhysicalTerminalCatalogService",
    "filter_renderer_endpoints",
    "normalize_terminal_catalog",
    "resolve_revision_terminals",
]
