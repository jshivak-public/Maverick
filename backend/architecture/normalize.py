"""Small deterministic normalization helpers.

The legacy response normalizer still lives in :mod:`architecture.service`. New
rules belong here so they can be tested without importing Flask or the LLM stack.
"""

import re


SELECTED_STATUSES = {
    "selected", "alternative", "optional", "rejected", "uncertain", "external",
}

_EXTERNAL_CATEGORIES = {
    "external interface", "external device", "external source",
    "external power source", "external power", "external supply",
}

_EXTERNAL_OWNERSHIP_TERMS = (
    "user-supplied", "user supplied", "user-provided", "user provided",
    "user-owned", "user owned", "existing external", "already owned", "owned device",
)

_EXTERNAL_DEVICE_TERMS = (
    "phone", "laptop", "computer", "vehicle", "amplifier", "receiver",
    "bench supply", "power supply", "outlet", "mains", "console", "instrument",
    "can network", "can bus", "appliance", "device",
)

_INTRINSIC_EXTERNAL_TERMS = (
    "power outlet", "wall outlet", "mains outlet", "vehicle can bus",
    "existing can network", "external amplifier", "external receiver",
    "external phone", "external laptop",
)

_LIVE_INLINE_TERMS = (
    "fuse", "polyfuse", "circuit breaker", "breaker", "battery management system",
    "bms", "power distribution module", "power distribution board", "regulator",
    "buck converter", "boost converter", "signal adapter", "can transceiver",
    "amplifier", "load driver",
)

_POWER_SWITCH_TERMS = (
    "power switch", "on/off switch", "on off switch", "rocker switch",
    "toggle switch", "inline switch", "switched power", "switched rail",
)

_SUPPORT_PHRASES = (
    "speaker wire", "hookup wire", "loose wire", "cable tie", "zip tie",
    "heat shrink", "heatshrink", "grill cloth", "grille cloth", "soldering iron",
    "soldering tool", "multimeter", "oscilloscope", "adhesive", "sealant", "glue",
    "screw", "standoff", "spacer",
)

_RAW_MATERIAL_TERMS = (
    "mdf sheet", "plywood sheet", "acrylic sheet", "metal sheet", "raw stock",
    "wire", "cable", "screw", "standoff", "heat shrink", "heatshrink", "glue",
    "sealant", "adhesive", "solder", "tape",
)

_EXACT_IDENTITY_CATEGORIES = {
    "controller", "computer", "sensor", "driver", "actuator", "display",
    "communication", "regulator", "power source", "external power source",
    "power distribution", "connector",
}


def _token(value):
    return re.sub(r"\s+", " ", str(value or "").strip().lower().replace("_", " "))


def item_text(item):
    """Return stable searchable text for a material/component-like dictionary."""
    item = item or {}
    values = (
        item.get("id"), item.get("name"), item.get("label"), item.get("category"),
        item.get("type"), item.get("role"), item.get("description"),
        item.get("exact_part"), item.get("why"), item.get("notes"),
    )
    return _token(" ".join(str(value or "") for value in values))


def is_external_item(item):
    """True only for an external/user-owned operating dependency."""
    item = item or {}
    status = _token(item.get("selected_status"))
    category = _token(item.get("category") or item.get("type"))
    text = item_text(item)
    if status in {
        "external", "external device", "external interface", "external power source",
        "user owned", "user-owned", "owned",
    }:
        return True
    if category in _EXTERNAL_CATEGORIES:
        return True
    if category in {"tool", "support", "wiring", "passive"}:
        return False
    if any(term in text for term in _INTRINSIC_EXTERNAL_TERMS):
        return True
    return (
        any(term in text for term in _EXTERNAL_OWNERSHIP_TERMS)
        and any(term in text for term in _EXTERNAL_DEVICE_TERMS)
    )


def is_optional_item(item):
    item = item or {}
    status = _token(item.get("selected_status"))
    return status in {"optional", "add on", "addon"} or item.get("required") is False


def normalize_selected_status(value, item=None, alternatives=None):
    """Normalize BOM state after computing all evidence it consumes.

    Evidence is deliberately computed before the decision tree; this prevents the
    read-before-assignment control-flow bug that existed in the legacy normalizer.
    """
    item = item or {}
    raw = _token(value).replace(" ", "_")
    aliases = {
        "required": "selected", "select": "selected", "chosen": "selected",
        "maybe": "uncertain", "unknown": "uncertain", "unresolved": "uncertain",
        "option": "alternative", "add_on": "optional", "add-on": "optional", "addon": "optional",
        "external_device": "external", "external_interface": "external",
        "external_power_source": "external", "user_owned": "external", "user-owned": "external", "owned": "external",
    }
    status = aliases.get(raw, raw if raw in SELECTED_STATUSES else "")
    external = is_external_item({**item, "selected_status": value})
    optional = is_optional_item({**item, "selected_status": status})
    has_alternatives = bool([entry for entry in (alternatives or []) if str(entry or "").strip()])
    if external:
        return "external"
    if status in {"alternative", "rejected"}:
        return status
    if optional:
        return "optional"
    if has_alternatives:
        return "uncertain"
    if status:
        return status
    return "selected"


def parse_explicit_quantity(value):
    """Parse only unambiguous count syntax, never dimensions or model numbers."""
    text = str(value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d+", text):
        return max(int(text), 1)
    patterns = (
        # Whitespace/word after x is intentional: 4x motors is a count, while
        # 30x30, 5x4.3, and 20x20 mounting pattern are dimensions/specs.
        r"^\s*(\d+)\s*[x\u00d7]\s+(?=[A-Za-z])",
        r"^\s*[x\u00d7]\s*(\d+)\s+(?=[A-Za-z])",
        r"\b(?:qty|quantity)\s*[:=#-]?\s*(\d+)\b",
        r"\b(?:pack|set)\s+of\s+(\d+)\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return max(int(match.group(1)), 1)
    return None


def normalized_item_quantity(item, default=1):
    item = item or {}
    raw_quantity = item.get("quantity")
    direct = parse_explicit_quantity(raw_quantity)
    quantity = direct if direct is not None else max(int(default or 1), 1)
    for key in ("name", "label", "exact_part", "notes"):
        parsed = parse_explicit_quantity(item.get(key))
        if parsed is not None:
            quantity = max(quantity, parsed)
    return quantity


def strip_explicit_quantity_marker(value):
    """Remove a display count prefix while preserving dimensional prefixes."""
    text = str(value or "").strip()
    if not text:
        return text
    text = re.sub(r"^\s*\d+\s*[x\u00d7]\s+(?=[A-Za-z])", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^\s*[x\u00d7]\s*\d+\s+(?=[A-Za-z])", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def is_live_inline_component(item):
    text = item_text(item)
    return any(term in text for term in _LIVE_INLINE_TERMS + _POWER_SWITCH_TERMS)


def is_support_material(item):
    """Classify loose/support material without demoting live inline devices."""
    item = item or {}
    if is_live_inline_component(item):
        return False
    category = _token(item.get("category") or item.get("type"))
    text = item_text(item)
    if category in {"support", "wiring", "tool", "external tool"}:
        return True
    if "motor mount" in text or "motor bracket" in text:
        return True
    return any(term in text for term in _SUPPORT_PHRASES)


def requires_exact_bom_identity(item):
    """Whether compatibility depends on one exact selected part identity."""
    item = item or {}
    if is_external_item(item) or is_optional_item(item) or is_support_material(item):
        return False
    category = _token(item.get("category") or item.get("type"))
    text = item_text(item)
    if category in {"tool", "passive", "wiring", "support"}:
        return False
    if category in _EXACT_IDENTITY_CATEGORIES:
        return True
    if any(term in text for term in _RAW_MATERIAL_TERMS):
        return False
    return any(term in text for term in (
        "mcu", "breakout", "transceiver", "amplifier board", "battery chemistry",
        "cell count", "connector series", "motor/esc", "motor esc",
    ))
