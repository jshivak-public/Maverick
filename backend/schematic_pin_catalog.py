"""Compatibility adapter for authoritative physical-terminal catalogs.

Historically this module shipped a tiny device-name catalog and allowed
architecture pin strings to extend it. That made architecture text an
unauthorized source of physical schematic pins. The implementation now consumes
only Electrical Realization physical terminals backed by provider/user/connector
evidence, with an optional normalized local terminal cache fallback.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Dict, List, Mapping, Sequence

from electrical_design.models import PhysicalTerminalStatus
from electrical_design.terminal_cache import NormalizedPhysicalTerminalCache


# Retained as an empty compatibility symbol for older imports. Production pin
# catalogs are provider/evidence-backed and are not hard-coded here.
CATALOGS: Dict[str, Dict[str, Any]] = {}
_VERIFIED_STATES = {
    PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value,
    PhysicalTerminalStatus.DETERMINISTICALLY_VERIFIED.value,
    PhysicalTerminalStatus.USER_VERIFIED.value,
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9+.-]+", "_", _text(value).lower()).strip("_")


def _terminal_aliases(terminal: Mapping[str, Any]) -> list[str]:
    values = [
        terminal.get("terminal"), terminal.get("physical_pin_number"), terminal.get("pad_number"), terminal.get("pin_name"),
        *_list(terminal.get("alternate_functions")), *_list(terminal.get("logical_roles")),
    ]
    return list(dict.fromkeys(_text(value) for value in values if _text(value)))


def _renderer_pin(terminal: Mapping[str, Any]) -> Dict[str, Any]:
    number = _text(terminal.get("physical_pin_number") or terminal.get("pad_number") or terminal.get("terminal"))
    label = _text(terminal.get("pin_name") or terminal.get("terminal") or number)
    aliases = _terminal_aliases(terminal)
    electrical_type = _text(terminal.get("electrical_type") or terminal.get("terminal_type") or "unspecified")
    direction = _text(terminal.get("direction"))
    return {
        "number": number,
        "label": label,
        "name": label,
        "function": " / ".join(_list(terminal.get("alternate_functions"))) or label,
        "electrical_type": electrical_type,
        "voltage_domain": _text(terminal.get("logic_domain") or terminal.get("power_domain")),
        "protocol": "",
        "aliases": aliases,
        "preferred_aliases": [],
        "display_side": "left" if electrical_type in {"power", "power_in", "ground", "return"} else "right",
        "allocatable": not bool(terminal.get("nc")) and electrical_type not in {"power", "power_in", "ground", "return", "nc"},
        "input_only": direction == "input",
        "output_capable": direction in {"output", "bidirectional", "unspecified", ""} and electrical_type not in {"power", "power_in", "ground", "return", "nc"},
        "reserved": bool(terminal.get("nc")),
        "catalog_pin": True,
        "physical_terminal_authority": True,
        "physical_terminal_id": _text(terminal.get("id")),
        "physical_terminal_status": _text(terminal.get("status")),
        "pad_number": _text(terminal.get("pad_number")),
        "source": deepcopy(terminal.get("source") or {}),
        "evidence_ids": deepcopy(_list(terminal.get("evidence_ids"))),
        "confidence": terminal.get("confidence"),
        "nc": bool(terminal.get("nc")),
        "required": bool(terminal.get("required")),
        "connector_id": _text(terminal.get("connector_id")),
    }


def _selected_part(electrical_design: Mapping[str, Any], component_id: str) -> dict[str, Any]:
    return next((
        dict(item) for item in _list(electrical_design.get("selected_parts"))
        if isinstance(item, Mapping) and _text(item.get("component_id")) == component_id
    ), {})


def _realization_terminals(electrical_design: Mapping[str, Any], component_id: str) -> list[dict[str, Any]]:
    return [
        dict(item) for item in _list(electrical_design.get("physical_terminals"))
        if isinstance(item, Mapping)
        and _text(item.get("component_id")) == component_id
        and _text(item.get("status")) in _VERIFIED_STATES
        and item.get("exposed") is not False
    ]


def _assigned_terminal_ids(electrical_design: Mapping[str, Any], component_id: str) -> set[str]:
    assigned: set[str] = set()
    for intent in _list(electrical_design.get("interface_intents")):
        if not isinstance(intent, Mapping):
            continue
        for side in ("source", "target"):
            endpoint = intent.get(side) if isinstance(intent.get(side), Mapping) else {}
            if _text(endpoint.get("component_id")) != component_id:
                continue
            if _text(endpoint.get("physical_terminal_status")) not in _VERIFIED_STATES:
                continue
            terminal_id = _text(endpoint.get("physical_terminal_id"))
            if terminal_id:
                assigned.add(terminal_id)
    return assigned


def enrich_component_with_pin_catalog(
    component: Mapping[str, Any],
    material: Mapping[str, Any] | None = None,
    electrical_design: Mapping[str, Any] | None = None,
    *,
    terminal_cache: NormalizedPhysicalTerminalCache | None = None,
) -> Dict[str, Any]:
    """Attach only authoritative realization terminals to a schematic component.

    Architecture ``pins`` / ``interfaces`` are deliberately discarded here.
    Pin-like architecture text may later be used as a *request* to match one of
    these terminals, but can never enlarge the physical catalog.
    """
    output = deepcopy(dict(component))
    component_id = _text(output.get("id"))
    electrical_design = dict(electrical_design) if isinstance(electrical_design, Mapping) else {}
    selected = _selected_part(electrical_design, component_id)
    terminals = _realization_terminals(electrical_design, component_id)

    if not terminals and selected:
        manufacturer = _text(selected.get("manufacturer"))
        mpn = _text(selected.get("mpn"))
        revision = _text(selected.get("evidence_revision") or selected.get("datasheet_revision"))
        cache = terminal_cache or NormalizedPhysicalTerminalCache()
        catalog = cache.get_catalog(manufacturer, mpn, revision) if revision else cache.get_latest_catalog(manufacturer, mpn)
        if isinstance(catalog, Mapping):
            terminals = [
                dict(item) for item in _list(catalog.get("terminals"))
                if isinstance(item, Mapping)
                and _text(item.get("status")) in _VERIFIED_STATES
                and item.get("exposed") is not False
            ]
            for terminal in terminals:
                terminal["component_id"] = component_id

    assigned_terminal_ids = _assigned_terminal_ids(electrical_design, component_id)
    output["pins"] = [_renderer_pin(item) for item in terminals]
    for pin in output["pins"]:
        pin["allocated_by_electrical_realization"] = _text(pin.get("physical_terminal_id")) in assigned_terminal_ids
    output["assigned_physical_terminal_ids"] = sorted(assigned_terminal_ids)
    output["physical_terminal_allocation_complete"] = bool(electrical_design.get("wiring_ready"))
    output["pin_catalog_id"] = _text(
        next((item.get("source", {}).get("reference") for item in terminals if isinstance(item.get("source"), Mapping) and item.get("source", {}).get("reference")), "")
    ) or (_text(selected.get("id")) if terminals else "")
    output["pin_catalog_source"] = "electrical_realization_verified_terminal_catalog" if terminals else ""
    output["pin_catalog_complete"] = bool(terminals)
    output["pin_catalog_pin_count"] = len(terminals)
    output["physical_terminal_authority"] = bool(terminals)
    output["flexible_gpio_matrix"] = bool(selected.get("flexible_gpio_matrix"))
    if selected:
        output["manufacturer"] = _text(selected.get("manufacturer")) or _text(output.get("manufacturer"))
        output["mpn"] = _text(selected.get("mpn")) or _text(output.get("mpn"))
        output["catalog_exact_part"] = _text(selected.get("exact_part"))
    elif material:
        output["catalog_exact_part"] = _text(material.get("exact_part"))
    return output


__all__ = ["CATALOGS", "enrich_component_with_pin_catalog"]
