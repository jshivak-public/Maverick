"""Fail-closed scoping helpers for product-page evidence.

Manufacturer product pages often include recommendation carousels, reviews, or
comparison tables for sibling products.  Those rows are authoritative statements
about *some* manufacturer product, but not necessarily the selected identity.
These helpers use identity descriptors only to decide which evidence rows belong
to the selected product.  Identity text is never promoted into an engineering
fact by this module.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence


def _text(value: Any) -> str:
    return str(value or "").strip()


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _float(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _text(value).casefold())


def _identity_blob(record: Mapping[str, Any]) -> str:
    normalized = _mapping(record.get("normalized_identity"))
    selected = _mapping(record.get("selected_exact_identity"))
    values = [
        record.get("mpn"), record.get("manufacturer_part_number"),
        record.get("manufacturer_product_number"), record.get("product_code"),
        record.get("orderable_variant"), record.get("ordering_code"),
        record.get("catalog_sku"), record.get("exact_part"), record.get("model"),
        record.get("model_number"), record.get("product_name"), record.get("name"),
        normalized.get("mpn"), normalized.get("manufacturer_product_number"),
        normalized.get("product_code"), normalized.get("orderable_variant"),
        normalized.get("exact_identity"), normalized.get("display_description"),
        selected.get("mpn"), selected.get("manufacturer_product_number"),
        selected.get("product_code"), selected.get("orderable_variant"),
        selected.get("exact_part"), selected.get("display_description"),
    ]
    return " ".join(_text(value) for value in values if _text(value))


def battery_identity_descriptors(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return product selectors parsed from identity text, never proof facts."""
    blob = _identity_blob(record)
    result: dict[str, Any] = {"capacity_mah": None, "series_cells": None, "identifiers": []}
    capacity = re.search(r"(?<!\d)(\d{3,6})\s*m\s*a?\s*h\b", blob, re.I)
    if capacity:
        result["capacity_mah"] = float(capacity.group(1))
    series = re.search(r"(?<![A-Za-z0-9])(\d{1,2})\s*S(?:\s*\d{1,2}\s*P)?(?![A-Za-z0-9])", blob, re.I)
    if series:
        result["series_cells"] = int(series.group(1))

    explicit_values = []
    normalized = _mapping(record.get("normalized_identity"))
    selected = _mapping(record.get("selected_exact_identity"))
    for source in (record, normalized, selected):
        for key in (
            "mpn", "manufacturer_part_number", "manufacturer_product_number",
            "product_code", "orderable_variant", "ordering_code", "catalog_sku",
            "exact_identity",
        ):
            value = _text(source.get(key))
            compact = _token(value)
            if len(compact) < 4:
                continue
            # Common electrical/interface descriptors are not exact product IDs.
            if re.fullmatch(r"(?:xt\d+|ec\d+|jst[a-z0-9]*|dshot\d*|blheli\d*)", compact):
                continue
            if re.fullmatch(r"\d+s(?:\d+p)?", compact):
                continue
            if compact not in explicit_values:
                explicit_values.append(compact)
    result["identifiers"] = explicit_values
    return result


def _row_context(row: Mapping[str, Any]) -> str:
    ref = _mapping(row.get("source_reference"))
    return " ".join(
        _text(row.get(key))
        for key in ("context", "text", "description", "parameter", "name", "label", "section", "heading")
        if _text(row.get(key))
    ) + " " + " ".join(_text(ref.get(key)) for key in ("section", "quote") if _text(ref.get(key)))


def scope_battery_ratings(record: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return only battery rows attributable to the selected product.

    Exact product identifiers are the strongest row selector.  When a product
    name has no manufacturer code, the common battery identity tuple
    capacity+series-count may scope a row.  If a page is heterogeneous and the
    selected identity provides too little information to distinguish sibling
    rows, return no rows rather than guessing.
    """
    candidates = [dict(row) for row in rows if isinstance(row, Mapping)]
    if not candidates:
        return []
    selectors = battery_identity_descriptors(record)
    exact_ids = list(selectors.get("identifiers") or [])
    wanted_capacity = _float(selectors.get("capacity_mah"))
    wanted_cells = selectors.get("series_cells")

    if exact_ids:
        anchored = [
            row for row in candidates
            if any(identifier in _token(_row_context(row)) for identifier in exact_ids)
        ]
        if anchored:
            return anchored

    scoped: list[dict[str, Any]] = []
    for row in candidates:
        capacity = _float(row.get("capacity_mah"))
        low = _float(row.get("minimum_series_cells"))
        high = _float(row.get("maximum_series_cells"))
        if wanted_capacity is not None and capacity is not None:
            if abs(capacity - wanted_capacity) > max(1.0, wanted_capacity * 0.01):
                continue
        if wanted_cells is not None and low is not None and high is not None:
            if not (int(low) <= int(wanted_cells) <= int(high)):
                continue
        scoped.append(row)

    # Capacity + series count is a sufficiently specific selector for ordinary
    # battery product-page rows. It scopes evidence but does not prove either
    # value; the returned row still has to carry those values from the document.
    if wanted_capacity is not None and wanted_cells is not None:
        return scoped

    # Without a strong selected-product selector, a heterogeneous manufacturer
    # page is ambiguous. Fail closed instead of choosing the first recommendation.
    signatures = {
        (_float(row.get("capacity_mah")), _float(row.get("minimum_series_cells")), _float(row.get("maximum_series_cells")))
        for row in candidates
    }
    signatures.discard((None, None, None))
    if len(signatures) > 1:
        return []
    return scoped


__all__ = ["battery_identity_descriptors", "scope_battery_ratings"]
