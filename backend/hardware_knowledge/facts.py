"""Typed, provenance-backed hardware fact extraction.

This module is deliberately downstream of immutable evidence ingestion and
upstream of proof.  It never discovers parts, fetches sources, binds product
identity, or marks requirements PASS.  It only converts already-parsed evidence
into atomic :class:`FactClaim` objects and builds demand-driven extraction
requests from architecture requirements plus proof work.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any

from .evidence_scope import scope_battery_ratings
from .models import (
    ComponentRequirement,
    EvidenceDocument,
    FactClaim,
    FactMethod,
    FactPredicate,
    SourceAuthority,
    thaw_value,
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
    payload = json.dumps(parts, sort_keys=True, default=str, separators=(",", ":"), ensure_ascii=False)
    return f"{prefix}_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]}"


def _unique(values: Sequence[Any]) -> tuple[str, ...]:
    output: list[str] = []
    for value in values:
        item = _text(value)
        if item and item not in output:
            output.append(item)
    return tuple(output)


# Legacy names are normalized only when their engineering meaning is stable.
# Unknown strings remain explicit extension predicates; prose sentences are not
# promoted to a typed predicate.
_PREDICATE_ALIASES: dict[str, str] = {
    "supply_voltage_min_v": FactPredicate.SUPPLY_VOLTAGE_MIN_V.value,
    "input_voltage_min_v": FactPredicate.SUPPLY_VOLTAGE_MIN_V.value,
    "vin_min_v": FactPredicate.SUPPLY_VOLTAGE_MIN_V.value,
    "supply_voltage_max_v": FactPredicate.SUPPLY_VOLTAGE_MAX_V.value,
    "input_voltage_max_v": FactPredicate.SUPPLY_VOLTAGE_MAX_V.value,
    "vin_max_v": FactPredicate.SUPPLY_VOLTAGE_MAX_V.value,
    "series_cells": FactPredicate.RATED_SERIES_CELLS.value,
    "cell_count": FactPredicate.RATED_SERIES_CELLS.value,
    "cells": FactPredicate.RATED_SERIES_CELLS.value,
    "continuous_current_a": FactPredicate.CONTINUOUS_CURRENT_A.value,
    "continuous_output_current_a": FactPredicate.CONTINUOUS_CURRENT_A.value,
    "max_output_current_a": FactPredicate.CONTINUOUS_CURRENT_A.value,
    "output_current_a": FactPredicate.CONTINUOUS_CURRENT_A.value,
    "peak_current_a": FactPredicate.PEAK_CURRENT_A.value,
    "max_current_a": FactPredicate.PEAK_CURRENT_A.value,
    "motor_kv": FactPredicate.MOTOR_KV.value,
    "kv": FactPredicate.MOTOR_KV.value,
    "kv_rating": FactPredicate.MOTOR_KV.value,
    "capacity_mah": FactPredicate.CAPACITY_MAH.value,
    "nominal_capacity_mah": FactPredicate.CAPACITY_MAH.value,
    "battery_capacity_mah": FactPredicate.CAPACITY_MAH.value,
    "discharge_c": FactPredicate.DISCHARGE_C.value,
    "continuous_discharge_c": FactPredicate.DISCHARGE_C.value,
    "c_rating": FactPredicate.DISCHARGE_C.value,
    "chemistry": FactPredicate.BATTERY_CHEMISTRY.value,
    "battery_chemistry": FactPredicate.BATTERY_CHEMISTRY.value,
    "energy_wh": FactPredicate.ENERGY_WH.value,
    "package": FactPredicate.PACKAGE.value,
    "package_variant": FactPredicate.PACKAGE.value,
    "pin_count": FactPredicate.PIN_COUNT.value,
    "uart_count": FactPredicate.UART_COUNT.value,
    "spi_supported": FactPredicate.SPI_SUPPORTED.value,
    "can_supported": FactPredicate.CAN_SUPPORTED.value,
    "i2c_supported": FactPredicate.I2C_SUPPORTED.value,
    "usb_supported": FactPredicate.USB_SUPPORTED.value,
    "logic_voltage_v": FactPredicate.LOGIC_VOLTAGE_V.value,
    "logic_voltage_min_v": FactPredicate.LOGIC_VOLTAGE_MIN_V.value,
    "io_voltage_min_v": FactPredicate.LOGIC_VOLTAGE_MIN_V.value,
    "logic_voltage_max_v": FactPredicate.LOGIC_VOLTAGE_MAX_V.value,
    "io_voltage_max_v": FactPredicate.LOGIC_VOLTAGE_MAX_V.value,
    "connector_type": FactPredicate.CONNECTOR_TYPE.value,
    "mass_g": FactPredicate.MASS_G.value,
    "dimensions": FactPredicate.DIMENSIONS.value,
    "lifecycle_status": FactPredicate.LIFECYCLE_STATUS.value,
    "temperature_min_c": FactPredicate.TEMPERATURE_MIN_C.value,
    "temperature_max_c": FactPredicate.TEMPERATURE_MAX_C.value,
    "channels": FactPredicate.CHANNEL_COUNT.value,
    "channel_count": FactPredicate.CHANNEL_COUNT.value,
    "topology": FactPredicate.TOPOLOGY.value,
    "firmware_compatibility": FactPredicate.FIRMWARE_COMPATIBILITY.value,
    "protocol_compatibility": FactPredicate.PROTOCOL_COMPATIBILITY.value,
    "control_protocol": FactPredicate.PROTOCOL_COMPATIBILITY.value,
    "protocol": FactPredicate.PROTOCOL_COMPATIBILITY.value,
}


def canonical_predicate(value: Any) -> str:
    token = _token(value)
    if not token:
        return ""
    return _PREDICATE_ALIASES.get(token, token)


@dataclass(frozen=True, slots=True)
class FactExtractionRequest:
    """Smallest fact set needed to advance currently UNKNOWN proof work.

    The request references already-fetched evidence documents.  Discovery and
    refetch are intentionally disabled by default; an evidence/source layer may
    decide separately that another document is necessary after this extraction
    attempt proves insufficient.
    """

    request_id: str
    subject_id: str
    requirement_id: str
    predicates: tuple[str, ...]
    evidence_document_ids: tuple[str, ...] = ()
    queue_task_types: tuple[str, ...] = ()
    reason: str = ""
    reuse_existing_documents: bool = True
    allow_source_discovery: bool = False

    def __post_init__(self) -> None:
        if not _text(self.request_id) or not _text(self.subject_id) or not _text(self.requirement_id):
            raise ValueError("FactExtractionRequest requires request_id, subject_id, and requirement_id.")
        predicates = _unique(tuple(canonical_predicate(item) for item in self.predicates))
        if not predicates:
            raise ValueError("FactExtractionRequest requires at least one typed predicate.")
        object.__setattr__(self, "predicates", predicates)
        object.__setattr__(self, "evidence_document_ids", _unique(self.evidence_document_ids))
        object.__setattr__(self, "queue_task_types", _unique(self.queue_task_types))
        object.__setattr__(self, "reason", _text(self.reason))


def fact_claim_to_dict(claim: FactClaim) -> dict[str, Any]:
    return {
        "fact_id": claim.fact_id,
        "subject_id": claim.subject_id,
        "predicate": claim.predicate,
        "value": thaw_value(claim.value),
        "unit": claim.unit,
        "evidence_document_id": claim.evidence_document_id,
        "source_authority": claim.source_authority.value,
        "page": claim.page,
        "section": claim.section,
        "text_anchor": claim.text_anchor,
        "extraction_method": claim.extraction_method.value,
        "confidence": claim.confidence,
        "timestamp": claim.timestamp,
        "version": claim.version,
    }


def fact_claim_from_dict(record: Mapping[str, Any]) -> FactClaim | None:
    predicate = canonical_predicate(record.get("predicate") or record.get("fact_type"))
    # Do not reinterpret arbitrary prose such as "voltage is okay" as a fact.
    if not predicate or " " in _text(record.get("predicate") or record.get("fact_type")):
        return None
    fact_id = _text(record.get("fact_id") or record.get("claim_id"))
    subject_id = _text(record.get("subject_id") or record.get("subject_identity") or record.get("part_id"))
    doc_id = _text(record.get("evidence_document_id"))
    if not doc_id:
        docs = _list(record.get("evidence_document_ids"))
        if len(docs) == 1:
            doc_id = _text(docs[0])
    if not fact_id or not subject_id or not doc_id:
        return None
    try:
        return FactClaim(
            fact_id=fact_id,
            subject_id=subject_id,
            predicate=predicate,
            value=record.get("value"),
            unit=_text(record.get("unit")),
            evidence_document_id=doc_id,
            source_authority=record.get("source_authority") or SourceAuthority.UNKNOWN,
            page=record.get("page"),
            section=_text(record.get("section")),
            text_anchor=_text(record.get("text_anchor") or record.get("anchor") or record.get("quote")),
            extraction_method=record.get("extraction_method") or record.get("method") or FactMethod.IMPORTED,
            confidence=record.get("confidence"),
            timestamp=_text(record.get("timestamp") or record.get("extracted_at")),
            version=_text(record.get("version") or record.get("extractor_version")),
        )
    except (TypeError, ValueError):
        return None


def _document_for_row(row: Mapping[str, Any], documents: Sequence[EvidenceDocument]) -> EvidenceDocument | None:
    """Resolve one immutable provenance document without guessing.

    Legacy extraction rows often carry page/section provenance inside a nested
    ``source_reference`` while the immutable evidence adapter may expose more
    than one document object for the same fetched manufacturer snapshot.  Treat
    byte-identical documents from the same locator as one source, but never pick
    arbitrarily across genuinely different documents.
    """
    if not documents:
        return None

    references: list[Mapping[str, Any]] = [row]
    nested = row.get("source_reference")
    if isinstance(nested, Mapping):
        references.append(nested)
    for item in _list(row.get("source_references")):
        if isinstance(item, Mapping):
            references.append(item)

    for reference in references:
        explicit_id = _text(reference.get("evidence_document_id") or reference.get("document_id"))
        if explicit_id:
            for document in documents:
                if document.document_id == explicit_id:
                    return document
            return None

    def normalized_locator(value: Any) -> str:
        return _text(value).rstrip("/").casefold()

    urls = [
        normalized_locator(reference.get("source_url") or reference.get("url") or reference.get("document_url") or reference.get("locator"))
        for reference in references
    ]
    urls = [value for value in urls if value]
    if urls:
        matching = [
            document for document in documents
            if normalized_locator(document.source_url) in urls or normalized_locator(document.locator) in urls
        ]
        if len(matching) == 1:
            return matching[0]
        if matching:
            fingerprints = {
                (normalized_locator(document.source_url or document.locator), _text(document.content_hash).casefold())
                for document in matching
            }
            if len(fingerprints) == 1:
                return sorted(matching, key=lambda item: item.document_id)[0]
            return None

    if len(documents) == 1:
        return documents[0]

    # Duplicate compatibility projections of the same immutable manufacturer
    # snapshot are semantically one provenance source. This is safe only when
    # both locator and content hash agree for every document.
    fingerprints = {
        (normalized_locator(document.source_url or document.locator), _text(document.content_hash).casefold())
        for document in documents
    }
    if len(fingerprints) == 1 and next(iter(fingerprints))[0] and next(iter(fingerprints))[1]:
        return sorted(documents, key=lambda item: item.document_id)[0]
    return None


def _method(value: Any, default: FactMethod) -> FactMethod:
    if isinstance(value, FactMethod):
        return value
    token = _token(value)
    if "llm" in token or "model" in token:
        return FactMethod.LLM_EXTRACTION
    if "human" in token:
        return FactMethod.HUMAN_EXTRACTION
    if token:
        return FactMethod.DETERMINISTIC_EXTRACTION
    return default


def fact_claims_from_legacy_evidence(
    record: Mapping[str, Any],
    documents: Sequence[EvidenceDocument],
    *,
    requested_predicates: Sequence[str] | None = None,
    subject_id: str = "",
) -> tuple[FactClaim, ...]:
    """Convert legacy evidence dictionaries to atomic typed claims.

    A claim is emitted only when one immutable EvidenceDocument can be selected
    without guessing.  With multiple documents, a legacy row must carry a
    document ID/source URL; otherwise that row remains legacy-only until its
    provenance is made explicit.
    """

    requested = {canonical_predicate(item) for item in (requested_predicates or ()) if canonical_predicate(item)}
    evidence = _mapping(record.get("evidence"))
    resolved_subject = _text(subject_id or record.get("part_id") or record.get("component_id") or record.get("id"))
    if not resolved_subject:
        resolved_subject = _stable_id("subject", record.get("manufacturer"), record.get("mpn"), record.get("exact_part"))
    default_method = _method(record.get("extraction_method") or evidence.get("extraction_method"), FactMethod.IMPORTED)
    claims: list[FactClaim] = []
    seen: set[tuple[str, str, str, int | None, str]] = set()

    def emit(predicate: Any, value: Any, row: Mapping[str, Any], *, unit: str = "", method: FactMethod | None = None) -> None:
        pred = canonical_predicate(predicate)
        if not pred or value in (None, "", [], {}):
            return
        if requested and pred not in requested:
            return
        document = _document_for_row(row, documents)
        if document is None:
            return
        page = row.get("page")
        try:
            page_value = int(page) if page not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            page_value = None
        section = _text(row.get("section") or row.get("heading") or row.get("parameter"))
        anchor = _text(row.get("text_anchor") or row.get("quote") or row.get("context") or row.get("text"))[:500]
        serialized = json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))
        key = (pred, serialized, document.document_id, page_value, anchor)
        if key in seen:
            return
        seen.add(key)
        confidence = row.get("confidence")
        try:
            confidence_value = float(confidence) if confidence is not None else None
        except (TypeError, ValueError):
            confidence_value = None
        claim = FactClaim(
            fact_id=_stable_id("fact", resolved_subject, pred, serialized, document.document_id, page_value, section, anchor),
            subject_id=resolved_subject,
            predicate=pred,
            value=value,
            unit=unit or _text(row.get("unit")),
            evidence_document_id=document.document_id,
            source_authority=document.source_authority,
            page=page_value,
            section=section,
            text_anchor=anchor,
            extraction_method=method or _method(row.get("extraction_method"), default_method),
            confidence=confidence_value,
            timestamp=_text(row.get("timestamp") or evidence.get("extracted_at") or document.retrieved_at),
            version=_text(row.get("version") or evidence.get("fact_cache_version") or document.parser_version),
        )
        claims.append(claim)

    # Preserve already-typed LLM/deterministic outputs if their document
    # provenance is valid.  The extraction method may be LLM; proof remains a
    # separate deterministic stage.
    for raw in [*_list(record.get("fact_claims")), *_list(evidence.get("fact_claims"))]:
        if not isinstance(raw, Mapping):
            continue
        claim = fact_claim_from_dict(raw)
        if claim is None or claim.evidence_document_id not in {doc.document_id for doc in documents}:
            continue
        if requested and canonical_predicate(claim.predicate) not in requested:
            continue
        claims.append(claim)
        seen.add((claim.predicate, json.dumps(thaw_value(claim.value), sort_keys=True, default=str), claim.evidence_document_id, claim.page, claim.text_anchor))

    for row in _list(evidence.get("supply_ranges")):
        if not isinstance(row, Mapping):
            continue
        emit(FactPredicate.SUPPLY_VOLTAGE_MIN_V.value, row.get("minimum_v"), row, unit="V")
        emit(FactPredicate.SUPPLY_VOLTAGE_MAX_V.value, row.get("maximum_v"), row, unit="V")

    for row in scope_battery_ratings(
        record,
        [item for item in _list(evidence.get("battery_ratings")) if isinstance(item, Mapping)],
    ):
        emit(FactPredicate.CAPACITY_MAH.value, row.get("capacity_mah"), row, unit="mAh")
        emit(FactPredicate.ENERGY_WH.value, row.get("energy_wh"), row, unit="Wh")
        discharge_c = row.get("continuous_discharge_c")
        context = _text(row.get("context") or row.get("text") or row.get("description"))
        if discharge_c in (None, "") and context:
            # Deterministically recover an explicitly stated battery C-rating
            # from the already-grounded evidence row. This is evidence parsing,
            # not identity-name inference: the resulting FactClaim retains the
            # immutable document provenance of this row.
            match = re.search(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*C(?![A-Za-z])", context, flags=re.I)
            if match:
                discharge_c = float(match.group(1))
        emit(FactPredicate.DISCHARGE_C.value, discharge_c, row, unit="C")
        emit(FactPredicate.BATTERY_CHEMISTRY.value, row.get("chemistry"), row)
        if context:
            connector = re.search(
                r"\b(XT30|XT60|XT90|EC3|EC5|DEANS|T[- ]?PLUG|JST(?:[- ][A-Z0-9]+)?)\b",
                context, flags=re.I,
            )
            if connector:
                emit(FactPredicate.CONNECTOR_TYPE.value, connector.group(1).upper().replace(" ", "-"), row)
        low, high = row.get("minimum_series_cells"), row.get("maximum_series_cells")
        if low not in (None, "") and high not in (None, ""):
            try:
                low_i, high_i = int(float(low)), int(float(high))
                value: Any = low_i if low_i == high_i else [low_i, high_i]
                emit(FactPredicate.RATED_SERIES_CELLS.value, value, row, unit="cells")
            except (TypeError, ValueError):
                pass

    for row in _list(evidence.get("motor_ratings")):
        if not isinstance(row, Mapping):
            continue
        emit(FactPredicate.MOTOR_KV.value, row.get("motor_kv") or row.get("kv") or row.get("kv_rating"), row, unit="KV")
        emit(FactPredicate.CONTINUOUS_CURRENT_A.value, row.get("continuous_current_a") or row.get("rated_current_a"), row, unit="A")
        emit(FactPredicate.PEAK_CURRENT_A.value, row.get("peak_current_a") or row.get("max_current_a"), row, unit="A")
        emit(FactPredicate.MASS_G.value, row.get("mass_g"), row, unit="g")

    for row in _list(evidence.get("current_ratings")):
        if not isinstance(row, Mapping):
            continue
        value = row.get("value") if row.get("value") is not None else row.get("maximum_a") or row.get("max_a")
        unit = _text(row.get("unit") or "A")
        try:
            numeric = float(value) if value is not None else None
            if numeric is not None and unit.casefold() == "ma":
                numeric /= 1000.0
                unit = "A"
        except (TypeError, ValueError):
            numeric = value
        context = _text(row.get("parameter") or row.get("name") or row.get("label") or row.get("context")).casefold()
        predicate = FactPredicate.PEAK_CURRENT_A.value if re.search(r"\b(peak|surge|burst)\b", context) else FactPredicate.CONTINUOUS_CURRENT_A.value
        emit(predicate, numeric, row, unit=unit)

    # Generic interfaces become capability facts. We never invent a peripheral
    # count beyond what the evidence states explicitly.
    for raw in _list(evidence.get("interfaces")):
        row = raw if isinstance(raw, Mapping) else {"interface": raw}
        interface = _token(row.get("interface") or row.get("protocol") or row.get("name") or raw)
        count = row.get("count") if isinstance(row, Mapping) else None
        if interface in {"uart", "usart"}:
            if count not in (None, ""):
                emit(FactPredicate.UART_COUNT.value, count, row, unit="ports")
            else:
                emit(FactPredicate.UART_SUPPORTED.value, True, row)
        elif interface == "spi":
            emit(FactPredicate.SPI_SUPPORTED.value, True, row)
        elif interface in {"can", "fdcan", "can_fd"}:
            emit(FactPredicate.CAN_SUPPORTED.value, True, row)
        elif interface in {"i2c", "iic", "smbus"}:
            emit(FactPredicate.I2C_SUPPORTED.value, True, row)
        elif interface == "usb":
            emit(FactPredicate.USB_SUPPORTED.value, True, row)
        elif interface:
            # Non-bus control protocols (for example an ESC control protocol)
            # remain typed protocol facts rather than disappearing into prose.
            emit(FactPredicate.PROTOCOL_COMPATIBILITY.value,
                 row.get("protocol") or row.get("interface") or row.get("name") or raw, row)
        if isinstance(row, Mapping):
            emit(FactPredicate.CHANNEL_COUNT.value, row.get("channel_count") or row.get("channels"), row, unit="channels")

    pin_rows = [
        item for field in ("package_pins", "pinout", "external_pads", "external_connectors", "connector_terminals", "pigtail_terminals")
        for item in _list(evidence.get(field)) if isinstance(item, Mapping)
    ]
    if pin_rows:
        # Pin count is only emitted when the list represents a package/pin table,
        # not a handful of selectively extracted interface terminals.
        package_rows = [item for item in _list(evidence.get("package_pins")) if isinstance(item, Mapping)]
        if package_rows:
            emit(FactPredicate.PIN_COUNT.value, len(package_rows), package_rows[0], unit="pins")
        for row in pin_rows:
            pin = _text(row.get("pin") or row.get("number") or row.get("pad") or row.get("label"))
            function = _text(row.get("function") or row.get("name") or row.get("signal") or row.get("description"))
            if pin and function:
                emit(FactPredicate.PIN_FUNCTION.value, {"pin": pin, "function": function}, row)
            emit(FactPredicate.TERMINAL_TYPE.value, row.get("terminal_type") or row.get("type"), row)
            emit(FactPredicate.CONNECTOR_TYPE.value, row.get("connector_type"), row)

    for row in _list(evidence.get("mechanical_dimensions")):
        if not isinstance(row, Mapping):
            continue
        value = row.get("values") or row.get("dimensions")
        emit(FactPredicate.DIMENSIONS.value, value, row, unit=_text(row.get("unit")))

    for row in _list(evidence.get("logic_levels")):
        if not isinstance(row, Mapping):
            continue
        emit(FactPredicate.LOGIC_VOLTAGE_V.value, row.get("value_v") or row.get("voltage_v"), row, unit="V")
        emit(FactPredicate.LOGIC_VOLTAGE_MIN_V.value, row.get("minimum_v"), row, unit="V")
        emit(FactPredicate.LOGIC_VOLTAGE_MAX_V.value, row.get("maximum_v"), row, unit="V")

    # Direct structured specifications are still accepted during migration, but
    # only if they can be tied to one document without guessing.
    direct: dict[str, Any] = {}
    for key in ("specifications", "key_ratings", "ratings", "electrical_characteristics"):
        direct.update(_mapping(record.get(key)))
    for raw_key, value in direct.items():
        pred = canonical_predicate(raw_key)
        if pred in set(_PREDICATE_ALIASES.values()):
            unit = ""
            if pred.endswith("_v"):
                unit = "V"
            elif pred.endswith("_a"):
                unit = "A"
            elif pred == FactPredicate.CAPACITY_MAH.value:
                unit = "mAh"
            elif pred == FactPredicate.MOTOR_KV.value:
                unit = "KV"
            elif pred == FactPredicate.MASS_G.value:
                unit = "g"
            emit(pred, value, {}, unit=unit, method=FactMethod.IMPORTED)

    # Selected/package metadata may itself have come from a bound document.
    emit(FactPredicate.PACKAGE.value, record.get("package") or direct.get("package"), {}, method=FactMethod.IMPORTED)
    emit(FactPredicate.LIFECYCLE_STATUS.value, record.get("lifecycle_status") or direct.get("lifecycle_status"), {}, method=FactMethod.IMPORTED)
    emit(FactPredicate.CONNECTOR_TYPE.value, record.get("connector_type") or direct.get("connector_type"), {}, method=FactMethod.IMPORTED)
    emit(FactPredicate.MASS_G.value, record.get("mass_g") or direct.get("mass_g"), {}, unit="g", method=FactMethod.IMPORTED)
    # Demand-driven interface extraction may return these as top-level evidence
    # fields rather than generic ``interfaces`` rows. They are still only facts
    # when one immutable evidence document can be resolved from provenance.
    emit(
        FactPredicate.CHANNEL_COUNT.value,
        evidence.get("channel_count") or record.get("channel_count") or record.get("channels") or direct.get("channel_count") or direct.get("channels"),
        evidence, unit="channels", method=default_method,
    )
    emit(
        FactPredicate.PROTOCOL_COMPATIBILITY.value,
        evidence.get("protocol_compatibility") or evidence.get("control_protocol") or record.get("control_protocol") or record.get("protocol_compatibility") or direct.get("control_protocol") or direct.get("protocol_compatibility"),
        evidence, method=default_method,
    )
    emit(
        FactPredicate.FIRMWARE_COMPATIBILITY.value,
        evidence.get("firmware_compatibility") or record.get("firmware_compatibility") or direct.get("firmware_compatibility"),
        evidence, method=default_method,
    )

    # Preserve first occurrence order; stable fact IDs make repeated extraction
    # idempotent for unchanged evidence/anchors.
    output: list[FactClaim] = []
    ids: set[str] = set()
    for claim in claims:
        if claim.fact_id in ids:
            continue
        ids.add(claim.fact_id)
        output.append(claim)
    return tuple(output)


_CONSTRAINT_PREDICATES: dict[str, tuple[str, ...]] = {
    "supply_voltage_v": (FactPredicate.SUPPLY_VOLTAGE_MIN_V.value, FactPredicate.SUPPLY_VOLTAGE_MAX_V.value),
    "supply_voltage_range": (FactPredicate.SUPPLY_VOLTAGE_MIN_V.value, FactPredicate.SUPPLY_VOLTAGE_MAX_V.value),
    "supply_voltage_min_v": (FactPredicate.SUPPLY_VOLTAGE_MIN_V.value,),
    "supply_voltage_max_v": (FactPredicate.SUPPLY_VOLTAGE_MAX_V.value,),
    "series_cells": (FactPredicate.RATED_SERIES_CELLS.value,),
    "rated_series_cells": (FactPredicate.RATED_SERIES_CELLS.value,),
    "capacity_mah": (FactPredicate.CAPACITY_MAH.value,),
    "min_capacity_mah": (FactPredicate.CAPACITY_MAH.value,),
    "max_capacity_mah": (FactPredicate.CAPACITY_MAH.value,),
    "min_discharge_c": (FactPredicate.DISCHARGE_C.value,),
    "discharge_c": (FactPredicate.DISCHARGE_C.value,),
    "motor_kv": (FactPredicate.MOTOR_KV.value,),
    "motor_kv_min": (FactPredicate.MOTOR_KV.value,),
    "motor_kv_max": (FactPredicate.MOTOR_KV.value,),
    "peak_current_a": (FactPredicate.PEAK_CURRENT_A.value,),
    "min_peak_current_a": (FactPredicate.PEAK_CURRENT_A.value,),
    "min_output_current_a": (FactPredicate.CONTINUOUS_CURRENT_A.value,),
    "continuous_current_a": (FactPredicate.CONTINUOUS_CURRENT_A.value,),
    "logic_voltage_v": (FactPredicate.LOGIC_VOLTAGE_MIN_V.value, FactPredicate.LOGIC_VOLTAGE_MAX_V.value),
    "logic_voltage_range": (FactPredicate.LOGIC_VOLTAGE_MIN_V.value, FactPredicate.LOGIC_VOLTAGE_MAX_V.value),
    "logic_voltage_min_v": (FactPredicate.LOGIC_VOLTAGE_MIN_V.value,),
    "logic_voltage_max_v": (FactPredicate.LOGIC_VOLTAGE_MAX_V.value,),
    "package": (FactPredicate.PACKAGE.value,),
    "allowed_packages": (FactPredicate.PACKAGE.value,),
    "temperature_min_c": (FactPredicate.TEMPERATURE_MIN_C.value,),
    "temperature_max_c": (FactPredicate.TEMPERATURE_MAX_C.value,),
    "mass_g": (FactPredicate.MASS_G.value,),
    "dimensions": (FactPredicate.DIMENSIONS.value,),
    "connector_type": (FactPredicate.CONNECTOR_TYPE.value,),
    "firmware_compatibility": (FactPredicate.FIRMWARE_COMPATIBILITY.value,),
    "protocol_compatibility": (FactPredicate.PROTOCOL_COMPATIBILITY.value,),
}


def predicates_for_constraint(field: Any, expected: Any = None) -> tuple[str, ...]:
    token = _token(field)
    if token == "interfaces":
        output: list[str] = []
        for item in _list(expected):
            interface = _token(item)
            if interface in {"uart", "usart"}:
                output.extend((FactPredicate.UART_COUNT.value, FactPredicate.UART_SUPPORTED.value))
            elif interface == "spi":
                output.append(FactPredicate.SPI_SUPPORTED.value)
            elif interface in {"can", "fdcan", "can_fd"}:
                output.append(FactPredicate.CAN_SUPPORTED.value)
            elif interface in {"i2c", "iic", "smbus"}:
                output.append(FactPredicate.I2C_SUPPORTED.value)
            elif interface == "usb":
                output.append(FactPredicate.USB_SUPPORTED.value)
        return _unique(output)
    return _CONSTRAINT_PREDICATES.get(token, (canonical_predicate(token),) if token in _PREDICATE_ALIASES else ())


def required_predicates_for_requirement(
    requirement: ComponentRequirement,
    *,
    unresolved_fields: Sequence[str] | None = None,
    queue_task_types: Sequence[str] = (),
) -> tuple[str, ...]:
    """Return only predicates needed by unresolved proof/constraint work."""
    unresolved = {_token(item) for item in (unresolved_fields or ()) if _token(item)}
    predicates: list[str] = []
    for constraint in requirement.hard_constraints:
        field = _token(constraint.field)
        if unresolved and field not in unresolved and not any(field in item or item in field for item in unresolved):
            continue
        predicates.extend(predicates_for_constraint(constraint.field, thaw_value(constraint.expected)))

    # Explicit proof requirements are the strongest demand signal.
    for proof in requirement.proof_requirements:
        for fact_type in proof.required_fact_types:
            pred = canonical_predicate(fact_type)
            if pred and (not unresolved or pred in unresolved or any(pred in item or item in pred for item in unresolved)):
                predicates.append(pred)

    task_tokens = {_token(item) for item in queue_task_types}
    if "verify_package" in task_tokens:
        predicates.append(FactPredicate.PACKAGE.value)
    if "extract_terminals" in task_tokens:
        predicates.extend((FactPredicate.PIN_FUNCTION.value, FactPredicate.TERMINAL_TYPE.value, FactPredicate.CONNECTOR_TYPE.value))
    # For coarse legacy queue tasks, only fall back to a bounded class of facts
    # when no more-specific unresolved constraint/proof predicate exists.
    if not predicates and "extract_interface" in task_tokens:
        predicates.extend((
            FactPredicate.UART_COUNT.value, FactPredicate.UART_SUPPORTED.value,
            FactPredicate.SPI_SUPPORTED.value, FactPredicate.I2C_SUPPORTED.value,
            FactPredicate.CAN_SUPPORTED.value, FactPredicate.LOGIC_VOLTAGE_V.value,
        ))
    if not predicates and "extract_ratings" in task_tokens:
        predicates.extend((
            FactPredicate.SUPPLY_VOLTAGE_MIN_V.value, FactPredicate.SUPPLY_VOLTAGE_MAX_V.value,
            FactPredicate.CONTINUOUS_CURRENT_A.value, FactPredicate.PEAK_CURRENT_A.value,
        ))
    return _unique(predicates)


def build_fact_extraction_request(
    requirement: ComponentRequirement,
    *,
    subject_id: str,
    proof_work_queue: Sequence[Mapping[str, Any]],
    unresolved_fields: Sequence[str] = (),
    evidence_document_ids: Sequence[str] = (),
) -> FactExtractionRequest | None:
    task_types = _unique(tuple(item.get("task_type") for item in proof_work_queue if isinstance(item, Mapping)))
    predicates = required_predicates_for_requirement(
        requirement,
        unresolved_fields=unresolved_fields,
        queue_task_types=task_types,
    )
    if not predicates:
        return None
    return FactExtractionRequest(
        request_id=_stable_id("fact_request", requirement.requirement_id, subject_id, *predicates, *evidence_document_ids),
        subject_id=subject_id,
        requirement_id=requirement.requirement_id,
        predicates=predicates,
        evidence_document_ids=_unique(evidence_document_ids),
        queue_task_types=task_types,
        reason="Resolve only currently unknown fact predicates using already-fetched evidence.",
        reuse_existing_documents=True,
        allow_source_discovery=False,
    )


__all__ = [
    "FactExtractionRequest",
    "build_fact_extraction_request",
    "canonical_predicate",
    "fact_claim_from_dict",
    "fact_claim_to_dict",
    "fact_claims_from_legacy_evidence",
    "predicates_for_constraint",
    "required_predicates_for_requirement",
]
