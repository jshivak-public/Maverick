"""Constrained virtual-prototype normalization, derivation, and validation.

The virtual prototype is a lightweight physical assembly projection of the canonical
architecture.  It never feeds geometry back into electronic validation or schematic
conversion.  The viewport remains constrained, while an attached parametric CAD program preserves named dimensions, bodies, features, and joints for editable export.
"""

from __future__ import annotations

from copy import deepcopy
import math
import re
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

from architecture.cad_model import derive_cad_model, normalize_cad_model, validate_cad_model

VIRTUAL_PROTOTYPE_VERSION = 1
VIRTUAL_PROTOTYPE_UNITS = "mm"
# Product-specific twins often need a few derived mounting planes, hubs, rails,
# and guards in addition to the canonical component instances.  Forty parts was
# enough for the original generic-envelope renderer, but it caused the physical
# compiler to silently run out of room exactly when realistic product envelopes
# were enabled.  Sixty-four remains a small WebGL scene while leaving a bounded
# reserve for honest support geometry.
VIRTUAL_PROTOTYPE_MAX_PARTS = 64
VIRTUAL_PROTOTYPE_MAX_REGIONS = 12
VIRTUAL_PROTOTYPE_MAX_ASSUMPTIONS = 20
VIRTUAL_PROTOTYPE_MAX_VERIFICATION_ITEMS = 20
VIRTUAL_PROTOTYPE_PRIMITIVES = (
    "box",
    "rounded_box",
    "cylinder",
    "board",
    "plate",
    "sphere",
    "capsule",
    "cone",
    "ring",
    "connector",
    "sensor",
    "drone_frame",
    "placeholder",
)

_DIMENSION_KEYS = {
    "x": ("x", "width", "length", "diameter"),
    "y": ("y", "depth", "diameter", "width"),
    "z": ("z", "height", "thickness", "diameter"),
}

_DEFAULT_DIMENSIONS = {
    "structure": {"x": 320.0, "y": 220.0, "z": 45.0},
    "enclosure": {"x": 180.0, "y": 120.0, "z": 70.0},
    "plate": {"x": 180.0, "y": 120.0, "z": 6.0},
    "wheel": {"x": 80.0, "y": 28.0, "z": 80.0},
    "caster": {"x": 55.0, "y": 32.0, "z": 72.0},
    "motor": {"x": 70.0, "y": 42.0, "z": 42.0},
    "battery": {"x": 150.0, "y": 95.0, "z": 90.0},
    "board": {"x": 75.0, "y": 50.0, "z": 12.0},
    "sensor": {"x": 45.0, "y": 35.0, "z": 28.0},
    "connector": {"x": 28.0, "y": 18.0, "z": 16.0},
    "actuator": {"x": 75.0, "y": 45.0, "z": 45.0},
    "power": {"x": 95.0, "y": 65.0, "z": 45.0},
    "placeholder": {"x": 60.0, "y": 42.0, "z": 32.0},
}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _clean_id(value: Any, fallback: str = "item") -> str:
    token = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower())
    token = token.strip("_")
    return token or fallback


def _text(*values: Any) -> str:
    return re.sub(r"\s+", " ", " ".join(str(value or "") for value in values)).strip().lower()


def _short(value: Any, limit: int = 180) -> str:
    text = re.sub(r"\s+", " ", str(value or "").strip())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _finite(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _positive(value: Any, default: float) -> float:
    number = _finite(value, default)
    return number if number > 0 else default


def _confidence(value: Any, default: float = 0.55) -> float:
    return max(0.0, min(1.0, _finite(value, default)))


def _unique_strings(values: Any, limit: int = 40) -> List[str]:
    result: List[str] = []
    seen = set()
    for item in _as_list(values):
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def _convert_to_mm(value: float, unit: str) -> float:
    unit = str(unit or "mm").lower()
    if unit in {"in", "inch", "inches", '"'}:
        return value * 25.4
    if unit in {"cm", "centimeter", "centimeters"}:
        return value * 10.0
    if unit in {"m", "meter", "meters"}:
        return value * 1000.0
    return value


def _dimensions_from_mapping(value: Any) -> Tuple[Dict[str, float] | None, str]:
    source = _as_mapping(value)
    if not source:
        return None, ""
    unit = str(source.get("units") or source.get("unit") or "mm")
    output: Dict[str, float] = {}
    for axis, keys in _DIMENSION_KEYS.items():
        found = None
        for key in keys:
            if key in source:
                found = source.get(key)
                break
        if found is None:
            continue
        number = _finite(found, 0.0)
        if number > 0:
            output[axis] = _convert_to_mm(number, unit)
    if len(output) == 3:
        return output, "explicit"
    return None, ""


def _dimensions_from_text(value: Any) -> Tuple[Dict[str, float] | None, str]:
    text = str(value or "")
    # Common product notation: 24 x 18 x 0.75 inch, 600 by 450 mm, 70x45x8mm.
    match = re.search(
        r"(?<!\d)(\d+(?:\.\d+)?)\s*(?:x|×|by)\s*(\d+(?:\.\d+)?)(?:\s*(?:x|×|by)\s*(\d+(?:\.\d+)?))?\s*(mm|cm|m(?![A-Za-z])|in(?:ch(?:es)?)?(?![A-Za-z])|\")?",
        text,
        flags=re.IGNORECASE,
    )
    if not match:
        diameter = re.search(r"(\d+(?:\.\d+)?)\s*(mm|cm|in(?:ch(?:es)?)?|\")\s+(?:diameter|wheel|tire)", text, flags=re.IGNORECASE)
        if diameter:
            d = _convert_to_mm(float(diameter.group(1)), diameter.group(2))
            return {"x": d, "y": max(12.0, d * 0.28), "z": d}, "text"
        return None, ""
    unit = match.group(4) or ""
    third = match.group(3)
    # Avoid treating model numbers such as "2x32 Motor Driver" as dimensions.
    # Unitless two-value dimensions are accepted only in an explicit physical-size context.
    if not unit and third is None:
        context = text[max(0, match.start() - 28): min(len(text), match.end() + 42)].lower()
        values = (float(match.group(1)), float(match.group(2)))
        if min(values) < 5 or not re.search(r"\b(?:dimension|size|frame|enclosure|housing|tray|deck|panel|plate|footprint|width|length)\b", context):
            return None, ""
    a = _convert_to_mm(float(match.group(1)), unit or "mm")
    b = _convert_to_mm(float(match.group(2)), unit or "mm")
    if third is not None:
        c = _convert_to_mm(float(third), unit or "mm")
    else:
        c = max(6.0, min(a, b) * 0.18)
    return {"x": a, "y": b, "z": c}, "text"


def _mass_kg_from_value(value: Any) -> Tuple[float | None, str]:
    if isinstance(value, (int, float)) and math.isfinite(float(value)) and float(value) >= 0:
        return float(value), "explicit"
    text = str(value or "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(kg|kilograms?|g|grams?|lb|lbs|pounds?|oz)\b", text, flags=re.IGNORECASE)
    if not match:
        return None, ""
    number = float(match.group(1))
    unit = match.group(2).lower()
    if unit.startswith("kg") or unit.startswith("kilogram"):
        return number, "text"
    if unit.startswith("g"):
        return number / 1000.0, "text"
    if unit.startswith("oz"):
        return number * 0.0283495, "text"
    return number * 0.453592, "text"


def _architecture_looks_like_multirotor(architecture: Mapping[str, Any] | None) -> bool:
    """Return whether detached pilot/ground equipment is useful scene context.

    FPV aircraft prototypes intentionally support a separate ground-equipment
    cluster.  Product vehicles such as delivery rovers do not: a handheld radio
    belongs in the BOM/traceability graph, not in the on-vehicle assembly.
    """
    source = _as_mapping(architecture)
    values: List[Any] = [source.get("title"), source.get("summary")]
    for component in _as_list(source.get("components")):
        if isinstance(component, Mapping):
            values.extend((component.get("label"), component.get("type"), component.get("role")))
    identity = _text(*values)
    return bool(re.search(r"\b(?:fpv|quadcopter|multirotor|drone|aircraft)\b", identity))


def component_is_off_product_external(component: Mapping[str, Any], material: Mapping[str, Any] | None = None) -> bool:
    """Identify equipment that is required by the project but not mounted on it.

    This is deliberately semantic rather than a blanket check for the word
    ``external``.  A label such as "external range sensor" may still describe a
    sensor mounted on the enclosure.  Handheld operator controls, chargers,
    setup tools, facility markers, and ground-station devices are off-product.
    """
    material = material or {}
    if component.get("render_in_prototype") is False:
        return True
    selected_status = _text(component.get("selected_status"), component.get("status"))
    if selected_status in {"external", "user_supplied", "user supplied", "off_product", "off product"}:
        return True
    identity = _text(
        component.get("label"), component.get("type"), component.get("layer"),
        component.get("role"), component.get("description"), component.get("voltage"),
        material.get("name"), material.get("category"), material.get("exact_part"),
        material.get("why"), material.get("notes"),
    )
    if re.search(r"\b(?:rover|vehicle|aircraft|product|chassis|frame)[ -]?mounted\b|\bonboard\b|\bon-vehicle\b", identity):
        return False
    return bool(re.search(
        r"\b(?:setup laptop|user-owned laptop|external development|service-only|smoke stopper|"
        r"battery charger|charging equipment|programmer|facility marker|apriltag marker|qr marker|"
        r"handheld operator|operator handheld|external handheld|operator remote-control transmitter|"
        r"operator remote control transmitter|pilot radio transmitter|ground station|ground monitor|"
        r"external operator transmitter|external operator control|"
        r"external operator (?:laptop|computer|console|workstation|tablet)|"
        r"user-operated external device|"
        r"external route supervisor|route supervisor computer|remote route supervisor|"
        r"supervisory workstation|operator workstation|user-owned .*?(?:computer|workstation|tablet))\b",
        identity,
    ))


def _wheel_dimensions_from_text(value: Any) -> Tuple[Dict[str, float] | None, str]:
    """Parse wheel catalog notation into diameter × tread-width × diameter.

    Generic ``90 x 10 mm`` parsing treats the absent third dimension as a thin
    plate.  For a wheel, those two values conventionally mean diameter and tread
    width, so the vertical diameter must be repeated on ``z``.
    """
    text = str(value or "")
    pair_patterns = (
        r"(?P<diameter>\d+(?:\.\d+)?)\s*(?:x|×|by)\s*(?P<width>\d+(?:\.\d+)?)\s*(?P<unit>mm|cm|in(?:ch(?:es)?)?|\")(?=[^A-Za-z]|$)[^\n]{0,55}\b(?:wheel|tire|roller)\b",
        r"\b(?:wheel|tire|roller)\b[^\n]{0,55}?(?P<diameter>\d+(?:\.\d+)?)\s*(?:x|×|by)\s*(?P<width>\d+(?:\.\d+)?)\s*(?P<unit>mm|cm|in(?:ch(?:es)?)?|\")(?=[^A-Za-z]|$)",
    )
    for pattern in pair_patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue
        diameter = _convert_to_mm(float(match.group("diameter")), match.group("unit"))
        width = _convert_to_mm(float(match.group("width")), match.group("unit"))
        if diameter > 0 and width > 0:
            return {"x": diameter, "y": width, "z": diameter}, "text"

    single_patterns = (
        r"(?P<diameter>\d+(?:\.\d+)?)\s*(?P<unit>mm|cm|in(?:ch(?:es)?)?|\")(?=[^A-Za-z]|$)[^\n]{0,55}\b(?:diameter|wheel|tire|roller)\b",
        r"\b(?:diameter|wheel|tire|roller)\b[^\n]{0,55}?(?P<diameter>\d+(?:\.\d+)?)\s*(?P<unit>mm|cm|in(?:ch(?:es)?)?|\")(?=[^A-Za-z]|$)",
    )
    for pattern in single_patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue
        diameter = _convert_to_mm(float(match.group("diameter")), match.group("unit"))
        if diameter > 0:
            return {"x": diameter, "y": max(10.0, diameter * 0.22), "z": diameter}, "text"
    return None, ""


def category_profile(component: Mapping[str, Any], material: Mapping[str, Any] | None = None) -> Dict[str, str]:
    """Return a physical category from canonical identity, not incidental prose.

    Roles often contain neighboring-domain words (an ESP32 "commands motors", a
    battery is "mounted in the chassis"). Treating those words as identity was
    the main reason deterministic prototypes became a pile of motors and frames.
    """
    material = material or {}

    # Physical identity must come from the canonical component and BOM category,
    # not incidental procurement prose.  Exact-part requirement strings often
    # contain neighboring nouns such as ``battery contactor`` or ``fuse sized
    # after motor current calculation``.  Feeding those strings into the broad
    # battery/motor regexes caused contactors to become traction batteries and
    # fuses to become drive motors, which then defeated the rover packer.
    component_identity = _text(component.get("label"), component.get("type"), component.get("layer"))
    material_identity = _text(material.get("name"), material.get("category"))
    identity = _text(component_identity, material_identity)
    descriptive = _text(
        identity,
        component.get("role"),
        component.get("description"),
        material.get("exact_part"),
        material.get("notes"),
    )
    type_text = _text(component.get("type"), component.get("layer"), material.get("category"))
    label_text = _text(component.get("label"), material.get("name"))

    if any(token in descriptive for token in ("external tool", "setup laptop", "user-owned laptop", "smoke stopper", "charger", "programmer")):
        return {"category": "external", "primitive": "placeholder"}
    if re.search(r"mechanical structure|\b(?:chassis|airframe|frame|cargo tray|payload tray|delivery tray|deck|platform)\b", identity):
        if re.search(r"(?:drone|quadcopter|fpv|5[ -]?inch)", identity):
            return {"category": "structure", "primitive": "drone_frame"}
        return {"category": "structure", "primitive": "plate" if re.search(r"tray|deck|plate", identity) else "rounded_box"}

    battery_named = bool(re.search(r"\b(?:battery|lifepo|lipo)(?:\s+(?:pack|module|source|bank))?\b", label_text))
    battery_neighbor = bool(re.search(
        r"\b(?:contactor|relay|fuse|holder|disconnect|charger|distribution|bus|monitor|sensor|connector|cable)\b",
        label_text,
    ))
    if re.search(r"\bpower source\b", type_text) or (battery_named and not battery_neighbor):
        return {"category": "battery", "primitive": "box"}
    if re.search(r"\b(?:caster|swivel caster)\b", identity):
        return {"category": "caster", "primitive": "cylinder"}
    if re.search(r"mechanical load", type_text) and re.search(r"\b(?:wheel|roller|pulley|tire)\b", identity):
        return {"category": "wheel", "primitive": "cylinder"}
    if re.search(r"\b(?:wheel|roller|pulley|tire)s?\b", identity) and not re.search(r"motor|chain|sprocket|reduction", identity):
        return {"category": "wheel", "primitive": "cylinder"}
    if re.search(r"\b(?:controller|computer|processor|mcu|pcb|development board|flight controller|esp32|raspberry)\b", identity):
        return {"category": "board", "primitive": "board"}

    if re.search(r"\b(?:safety input|emergency[- ]?stop|e[- ]?stop|mushroom|switch|button|knob)\b", identity):
        return {"category": "connector", "primitive": "connector"}
    if re.search(r"\b(?:sensor|camera|lidar|receiver|emitter|microphone|time.of.flight|tof)\b", identity):
        return {"category": "sensor", "primitive": "sensor"}
    motor_identity = _text(component.get("label"), component.get("type"), material.get("name"), material.get("category"))
    if (
        re.search(r"\b(?:motor|gearmotor|pump|linear actuator|solenoid|servo|actuator)\b", motor_identity)
        and not re.search(r"driver|controller|contactor|relay|fuse|protection", motor_identity)
    ):
        return {"category": "motor", "primitive": "cylinder"}

    if re.search(
        r"\b(?:power distribution|power switching|safety power switching|protection|passive|"
        r"motor driver|driver|regulator|converter|buck|fuse|contactor|relay|distribution|power module)\b",
        identity,
    ):
        return {"category": "power", "primitive": "board" if re.search(r"driver|regulator|converter|buck", identity) else "connector"}
    if re.search(r"\b(?:connector|terminal|port|busbar|switch|button|knob|display|interface)\b", identity):
        return {"category": "connector", "primitive": "connector"}
    if re.search(r"\b(?:enclosure|housing|case|cabinet)\b", identity):
        return {"category": "enclosure", "primitive": "rounded_box"}
    if re.search(r"\b(?:speaker|fan|rotor|propeller|impeller)\b", identity):
        return {"category": "actuator", "primitive": "ring" if re.search(r"fan|rotor|propeller|impeller", identity) else "cylinder"}
    if re.search(r"\b(?:tank|reservoir)\b", identity):
        return {"category": "structure", "primitive": "capsule"}
    return {"category": "placeholder", "primitive": "placeholder"}


_AUTHORED_CATEGORY_ALIASES = {
    "primary_structure": "structure",
    "mechanical_structure": "structure",
    "chassis": "structure",
    "frame": "structure",
    "service_deck": "plate",
    "mounting_plate": "plate",
    "drive_wheel": "wheel",
    "traction_wheel": "wheel",
    "road_wheel": "wheel",
    "drive_motor": "motor",
    "traction_motor": "motor",
    "gearmotor": "motor",
    "gear_motor": "motor",
    "range_sensor": "sensor",
    "inertial_sensor": "sensor",
    "fiducial_sensor": "sensor",
    "camera_sensor": "sensor",
    "safety_control": "connector",
    "safety_interface": "board",
    "signal_interface": "board",
    "power_regulator": "power",
    "power_protection": "power",
    "power_distribution": "power",
    "motor_driver": "power",
    "controller": "board",
    "computer": "board",
    "communication": "connector",
}


def _normalize_authored_profile(
    item: Mapping[str, Any],
    component_ids: Sequence[str],
    component_lookup: Mapping[str, Mapping[str, Any]],
    material_lookup: Mapping[str, Mapping[str, Any]],
) -> Tuple[str, str]:
    """Map model-invented category labels back to the canonical physical type.

    The generation schema intentionally allows descriptive categories, so models
    commonly return values such as ``drive_wheel`` or ``range_sensor``.  Rover
    placement and validation operate on the stable internal categories
    ``wheel``, ``motor``, and ``sensor``.  Leaving the authored labels untouched
    caused the type-aware compiler to treat every drive occurrence as generic
    electronics and stack it on the service deck.
    """
    profiles: List[Dict[str, str]] = []
    for component_id in component_ids:
        component = component_lookup.get(component_id)
        if not component:
            continue
        material = material_lookup.get(str(component.get("part_id") or ""), {})
        profiles.append(category_profile(component, material))

    canonical_categories = {profile.get("category") for profile in profiles if profile.get("category")}
    canonical_primitives = {profile.get("primitive") for profile in profiles if profile.get("primitive")}
    raw_category = _clean_id(item.get("category"), "placeholder")
    category = _AUTHORED_CATEGORY_ALIASES.get(raw_category, raw_category)
    primitive = str(item.get("primitive") or "placeholder").lower()

    # A traced canonical component is stronger evidence than a descriptive label
    # invented by the planning model.  Multiple source components may legitimately
    # describe one interface envelope, so override only when they agree.
    if len(canonical_categories) == 1:
        category = next(iter(canonical_categories))
    if len(canonical_primitives) == 1:
        canonical_primitive = next(iter(canonical_primitives))
        if category in {"wheel", "caster", "motor", "sensor", "battery", "structure", "enclosure", "board", "power", "connector"}:
            primitive = canonical_primitive

    # Untraced derived items still get a conservative semantic alias.
    identity = _text(item.get("name"), item.get("label"), raw_category, _as_mapping(item.get("metadata")).get("visual_profile"))
    if category not in _DEFAULT_DIMENSIONS and category not in {"mount", "external", "ground_equipment"}:
        if re.search(r"\b(?:drive|traction|road)[ _-]?wheel\b", identity):
            category, primitive = "wheel", "cylinder"
        elif re.search(r"\b(?:drive|traction|gear)[ _-]?motor\b", identity) and "driver" not in identity:
            category, primitive = "motor", "cylinder"
        elif re.search(r"\b(?:tof|range|camera|fiducial|sensor)\b", identity):
            category, primitive = "sensor", "sensor"

    if primitive not in VIRTUAL_PROTOTYPE_PRIMITIVES:
        primitive = "placeholder"
    return category, primitive


def _default_dimensions(category: str) -> Dict[str, float]:
    return deepcopy(_DEFAULT_DIMENSIONS.get(category, _DEFAULT_DIMENSIONS["placeholder"]))


def _component_dimensions(component: Mapping[str, Any], material: Mapping[str, Any], category: str) -> Tuple[Dict[str, float], str, List[str]]:
    assumptions: List[str] = []
    for candidate in (
        component.get("prototype_dimensions"),
        component.get("dimensions"),
        component.get("physical_dimensions"),
        material.get("dimensions"),
    ):
        dimensions, source = _dimensions_from_mapping(candidate)
        if dimensions:
            return dimensions, source, assumptions
    text = " ".join(
        str(value or "")
        for value in (
            component.get("label"), component.get("description"), component.get("constraints"),
            material.get("name"), material.get("exact_part"), material.get("notes"),
        )
    )
    if category == "wheel":
        dimensions, source = _wheel_dimensions_from_text(text)
        if dimensions:
            assumptions.append("Wheel diameter and tread width were parsed from descriptive architecture text and require confirmation.")
            return dimensions, source, assumptions
    dimensions, source = _dimensions_from_text(text)
    if dimensions:
        assumptions.append("Dimensions were parsed from descriptive architecture text and require confirmation.")
        return dimensions, source, assumptions
    assumptions.append("Exact physical dimensions were not supplied; a category default is shown.")
    return _default_dimensions(category), "estimated", assumptions


def _component_mass(component: Mapping[str, Any], material: Mapping[str, Any], category: str) -> Tuple[float | None, str, List[str]]:
    assumptions: List[str] = []
    for candidate in (
        component.get("estimated_mass_kg"), component.get("mass_kg"), component.get("mass"),
        material.get("estimated_mass_kg"), material.get("mass_kg"), material.get("mass"), material.get("notes"),
    ):
        mass, source = _mass_kg_from_value(candidate)
        if mass is not None:
            if source == "text":
                assumptions.append("Mass was parsed from architecture text and requires confirmation.")
            return mass, source, assumptions
    defaults = {
        "structure": 2.0,
        "enclosure": 0.45,
        "plate": 0.6,
        "wheel": 0.45,
        "caster": 0.22,
        "motor": 1.25,
        "battery": 3.8,
        "board": 0.12,
        "sensor": 0.08,
        "connector": 0.04,
        "actuator": 0.4,
        "power": 0.25,
    }
    if category in defaults:
        assumptions.append("Mass is a rough category estimate because no part mass was supplied.")
        return defaults[category], "estimated", assumptions
    return None, "unknown", ["Mass is unknown for this part."]


def _material_lookup(architecture: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    return {
        str(item.get("id")): item
        for item in _as_list(architecture.get("materials"))
        if isinstance(item, Mapping) and item.get("id")
    }


def _system_node_sources(architecture: Mapping[str, Any]) -> Dict[str, List[str]]:
    output: Dict[str, List[str]] = {}
    system_map = _as_mapping(architecture.get("system_map"))
    for node in _as_list(system_map.get("nodes")):
        if not isinstance(node, Mapping):
            continue
        node_id = str(node.get("id") or "")
        for component_id in _unique_strings(node.get("related_component_ids")):
            output.setdefault(component_id, []).append(node_id)
    return output


def _physical_components(architecture: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    result: List[Mapping[str, Any]] = []
    materials = _material_lookup(architecture)
    allow_detached_ground_context = _architecture_looks_like_multirotor(architecture)
    for component in _as_list(architecture.get("components")):
        if not isinstance(component, Mapping) or not component.get("id"):
            continue
        text = _text(component.get("type"), component.get("layer"), component.get("role"), component.get("label"))
        if component.get("internal_subcomponent") or component.get("render_in_prototype") is False:
            continue
        profile = category_profile(component, materials.get(str(component.get("part_id")), {}))
        if profile["category"] == "external":
            continue
        if component_is_off_product_external(component, materials.get(str(component.get("part_id")), {})) and not allow_detached_ground_context:
            continue
        if any(token in text for token in ("software module", "firmware", "requirement")):
            continue
        result.append(component)
    return result[:VIRTUAL_PROTOTYPE_MAX_PARTS]


def _make_part(
    component: Mapping[str, Any],
    material: Mapping[str, Any],
    *,
    source_node_ids: Sequence[str],
    instance_index: int,
    quantity: int,
) -> Dict[str, Any]:
    component_id = str(component.get("id"))
    profile = category_profile(component, material)
    category = profile["category"]
    primitive = str(component.get("prototype_primitive") or profile["primitive"])
    if primitive not in VIRTUAL_PROTOTYPE_PRIMITIVES:
        primitive = "placeholder"
    dimensions, dimension_source, dimension_assumptions = _component_dimensions(component, material, category)
    mass, mass_source, mass_assumptions = _component_mass(component, material, category)
    suffix = f"_{instance_index + 1}" if quantity > 1 else ""
    part_id = _clean_id(f"prototype_{component_id}{suffix}", f"prototype_part_{instance_index + 1}")
    name = str(component.get("label") or material.get("name") or component_id)
    if quantity > 1:
        name = f"{name} {instance_index + 1}"
    part = {
        "id": part_id,
        "source_node_ids": list(source_node_ids),
        "source_component_ids": [component_id],
        "source_material_ids": _unique_strings([component.get("part_id")]),
        "name": _short(name, 90),
        "category": category,
        "primitive": primitive,
        "parent_id": "root_assembly",
        "transform_space": "world",
        "transform": {
            "position": {"x": 0.0, "y": 0.0, "z": dimensions["z"] / 2.0},
            "rotation": {"x": 0.0, "y": 0.0, "z": 0.0},
            "scale": {"x": 1.0, "y": 1.0, "z": 1.0},
        },
        "dimensions": dimensions,
        "dimension_source": dimension_source,
        "estimated_mass_kg": mass,
        "mass_source": mass_source,
        "placement_mode": "estimated",
        "confidence": 0.78 if dimension_source == "explicit" else 0.62 if dimension_source == "text" else 0.45,
        "selectable": True,
        "visible": True,
        "metadata": {
            "role": _short(component.get("role") or component.get("description"), 140),
            "type": str(component.get("type") or ""),
            "layer": str(component.get("layer") or ""),
            "verification_status": str(component.get("verification_status") or "unverified"),
            "quantity": quantity,
            "instance_index": instance_index,
            "material_name": _short(material.get("name"), 120),
            "exact_part": _short(material.get("exact_part"), 160),
            "material_category": str(material.get("category") or ""),
        },
        "requirement_ids": _unique_strings(component.get("requirement_ids")),
        "assumptions": _unique_strings([*dimension_assumptions, *mass_assumptions], 8),
        "verification_status": str(component.get("verification_status") or "unverified"),
    }
    _apply_product_visual_profile(part)
    return part


def _overlap_xy(a: Mapping[str, Any], b: Mapping[str, Any], margin: float = 10.0) -> bool:
    pa = _as_mapping(_as_mapping(a.get("transform")).get("position"))
    pb = _as_mapping(_as_mapping(b.get("transform")).get("position"))
    da = _as_mapping(a.get("dimensions"))
    db = _as_mapping(b.get("dimensions"))
    return (
        abs(_finite(pa.get("x")) - _finite(pb.get("x"))) < (_finite(da.get("x")) + _finite(db.get("x"))) / 2 + margin
        and abs(_finite(pa.get("y")) - _finite(pb.get("y"))) < (_finite(da.get("y")) + _finite(db.get("y"))) / 2 + margin
        and abs(_finite(pa.get("z")) - _finite(pb.get("z"))) < (_finite(da.get("z")) + _finite(db.get("z"))) / 2 + margin
    )


def _set_position(part: Dict[str, Any], x: float, y: float, z: float, rotation: Mapping[str, float] | None = None) -> None:
    part["transform"]["position"] = {"x": round(x, 3), "y": round(y, 3), "z": round(z, 3)}
    if rotation:
        part["transform"]["rotation"] = {
            "x": round(_finite(rotation.get("x")), 3),
            "y": round(_finite(rotation.get("y")), 3),
            "z": round(_finite(rotation.get("z")), 3),
        }




def _part_identity(part: Mapping[str, Any]) -> str:
    metadata = _as_mapping(part.get("metadata"))
    return _text(
        part.get("id"), part.get("name"), part.get("category"), part.get("primitive"),
        metadata.get("role"), metadata.get("type"), metadata.get("layer"),
        metadata.get("material_name"), metadata.get("exact_part"), metadata.get("visual_profile"),
        *part.get("source_component_ids", []), *part.get("source_material_ids", []),
    )


def _looks_like_multirotor(parts: Sequence[Mapping[str, Any]]) -> bool:
    identity = " ".join(_part_identity(part) for part in parts)
    motors = [part for part in parts if re.search(r"\bmotor(?:_|\s|$)", _part_identity(part)) and "driver" not in _part_identity(part)]
    propellers = [part for part in parts if re.search(r"\b(?:propeller|prop(?:_|\s|$)|rotor)\b", _part_identity(part))]
    has_frame = bool(re.search(r"\b(?:quadcopter|multirotor|fpv|drone).*(?:frame|airframe)|(?:frame|airframe).*(?:quadcopter|multirotor|fpv|drone)\b", identity))
    return has_frame and len(motors) >= 4 and bool(propellers or re.search(r"\b(?:5[ -]?inch|quad(?:copter)?)\b", identity))


def _architecture_identity_for_part(part: Mapping[str, Any], architecture: Mapping[str, Any] | None) -> str:
    if not architecture:
        return _part_identity(part)
    components = {
        str(item.get("id")): item for item in _as_list(architecture.get("components"))
        if isinstance(item, Mapping) and item.get("id")
    }
    materials = {
        str(item.get("id")): item for item in _as_list(architecture.get("materials"))
        if isinstance(item, Mapping) and item.get("id")
    }
    values: List[Any] = [_part_identity(part)]
    for component_id in _unique_strings(part.get("source_component_ids")):
        component = components.get(component_id, {})
        values.extend((component.get("label"), component.get("type"), component.get("role"), component.get("description")))
        material = materials.get(str(component.get("part_id") or ""), {})
        values.extend((material.get("name"), material.get("category"), material.get("exact_part"), material.get("notes")))
    for material_id in _unique_strings(part.get("source_material_ids")):
        material = materials.get(material_id, {})
        values.extend((material.get("name"), material.get("category"), material.get("exact_part"), material.get("notes")))
    return _text(*values)


def _canonical_identity_for_part(part: Mapping[str, Any], architecture: Mapping[str, Any] | None) -> str:
    """Return identity-bearing names without incidental neighboring prose.

    Product notes and roles routinely mention nearby hardware (a motor material
    note mentions propellers; an ELRS receiver note mentions the VTX antenna).
    Those words are useful context but are not the identity of the current
    physical part.  Visual classification must therefore use labels, types,
    material names, and exact part numbers only.  It also intentionally ignores
    a model-authored ``visual_profile`` so a bad first-pass classification can be
    deterministically repaired instead of becoming self-reinforcing.
    """
    metadata = _as_mapping(part.get("metadata"))
    values: List[Any] = [
        # Category and primitive are derived fields.  Leaving them out is
        # essential: a bad first-pass guess such as "payload -> connector" or
        # "chassis -> enclosure" must be repairable when the architecture and
        # exact-part identity are available on the next pass.
        part.get("id"), part.get("name"),
        metadata.get("type"), metadata.get("layer"), metadata.get("material_name"),
        metadata.get("exact_part"), *part.get("source_component_ids", []),
        *part.get("source_material_ids", []),
    ]
    if architecture:
        components = {
            str(item.get("id")): item for item in _as_list(architecture.get("components"))
            if isinstance(item, Mapping) and item.get("id")
        }
        materials = {
            str(item.get("id")): item for item in _as_list(architecture.get("materials"))
            if isinstance(item, Mapping) and item.get("id")
        }
        for component_id in _unique_strings(part.get("source_component_ids")):
            component = components.get(component_id, {})
            values.extend((component.get("label"), component.get("type"), component.get("layer")))
            material = materials.get(str(component.get("part_id") or ""), {})
            values.extend((material.get("name"), material.get("category"), material.get("exact_part")))
        for material_id in _unique_strings(part.get("source_material_ids")):
            material = materials.get(material_id, {})
            values.extend((material.get("name"), material.get("category"), material.get("exact_part")))
    return _text(*values)




# Product-twin catalog entries are reusable visual definitions, not system-layout
# hardcoding.  A rover, bench instrument, camera rig, or any other architecture can
# receive the same component twin whenever its canonical exact-part identity matches.
# Dimensions are conservative visual envelopes used only when the architecture did
# not already provide better physical data.
_PRODUCT_TWIN_CATALOG: Tuple[Mapping[str, Any], ...] = (
    {
        "profile": "raspberry_pi_camera_module_3",
        "patterns": (r"raspberry pi camera module 3", r"camera module 3(?: wide)?"),
        "dimensions": {"x": 25.0, "y": 24.0, "z": 13.0},
        "mass_kg": 0.005,
        "features": ("pcb", "central_lens_housing", "csi_ribbon_connector", "four_mount_holes"),
    },
    {
        "profile": "raspberry_pi_4_model_b",
        "patterns": (r"raspberry pi 4 model b", r"raspberry pi 4\b"),
        "dimensions": {"x": 85.6, "y": 56.5, "z": 18.0},
        "mass_kg": 0.046,
        "features": ("pcb", "soc", "ram", "usb_stack", "ethernet", "dual_micro_hdmi", "gpio_header"),
    },
    {
        "profile": "nucleo_f405rg",
        "patterns": (r"nucleo[- ]?f405rg", r"stm32f405rg nucleo", r"nucleo.*f405"),
        "dimensions": {"x": 82.5, "y": 70.0, "z": 18.0},
        "mass_kg": 0.038,
        "features": ("development_board", "st_link_section", "arduino_headers", "morpho_headers", "usb_connector"),
    },
    {
        "profile": "bno085_breakout",
        "patterns": (r"bno0?85", r"9[- ]?dof orientation imu"),
        "dimensions": {"x": 25.5, "y": 22.8, "z": 7.5},
        "mass_kg": 0.004,
        "features": ("breakout_board", "imu_package", "header", "mount_holes"),
    },
    {
        "profile": "vl53l1x_carrier",
        "patterns": (r"vl53l1x", r"pololu item 3415"),
        "dimensions": {"x": 18.0, "y": 13.0, "z": 7.0},
        "mass_kg": 0.003,
        "features": ("carrier_board", "tof_aperture", "header", "mount_hole"),
    },
    {
        "profile": "cytron_mdds30",
        "patterns": (r"cytron mdds30", r"mdds30"),
        "dimensions": {"x": 130.0, "y": 99.0, "z": 34.0},
        "mass_kg": 0.320,
        "features": ("dual_h_bridge", "two_heatsinks", "screw_terminals", "control_header", "status_leds"),
    },
    {
        "profile": "sparkfun_bob_12009",
        "patterns": (r"sparkfun.*bob[- ]?12009", r"logic level converter 4[- ]?channel"),
        "dimensions": {"x": 15.2, "y": 13.5, "z": 5.5},
        "mass_kg": 0.002,
        "features": ("red_breakout_board", "hv_lv_headers", "four_channels"),
    },
    {
        "profile": "pololu_d24v90f5",
        "patterns": (r"d24v90f5", r"pololu 5v[, ]+9a step[- ]?down"),
        "dimensions": {"x": 48.0, "y": 31.0, "z": 14.0},
        "mass_kg": 0.018,
        "features": ("regulator_board", "large_inductor", "capacitors", "power_terminals"),
    },
    {
        "profile": "albright_sw80",
        "patterns": (r"albright sw80", r"sw80[- ]?24p"),
        "dimensions": {"x": 89.0, "y": 52.0, "z": 77.0},
        "mass_kg": 0.520,
        "features": ("dc_contactor", "two_main_studs", "coil_terminals", "mounting_feet"),
    },
    {
        "profile": "littelfuse_mega_fuse",
        "patterns": (r"littelfuse mega", r"0298040", r"mega.*bolt[- ]?down fuse"),
        "dimensions": {"x": 68.0, "y": 19.0, "z": 13.0},
        "mass_kg": 0.018,
        "features": ("bolt_down_fuse", "two_blades", "inspection_window"),
    },
    {
        "profile": "blue_sea_busbar",
        "patterns": (r"blue sea systems 2301", r"common busbar", r"protected 24 v distribution"),
        "dimensions": {"x": 150.0, "y": 32.0, "z": 34.0},
        "mass_kg": 0.180,
        "features": ("insulated_base", "copper_bar", "threaded_studs", "protective_cover"),
    },
    {
        "profile": "litime_lifepo4_battery",
        "patterns": (r"litime 24v 50ah", r"24 v 50 ah lifepo4", r"25\.6 v[, ]+50 ah"),
        "dimensions": {"x": 330.0, "y": 172.0, "z": 215.0},
        "mass_kg": 10.0,
        "features": ("sealed_battery_case", "top_terminals", "carry_handles", "front_label"),
    },
)

_STRUCTURAL_VISUAL_PROFILES = {
    "rover_chassis", "vehicle_chassis", "cargo_tray", "payload_tray",
    "service_deck", "electronics_deck", "motor_bracket", "sensor_rail",
    "structural_mount", "wheel_hub", "drive_wheel", "geared_drive_motor",
    "fpv_drone_frame", "aos_5_v5_frame", "fpv_tri_blade_propeller",
    "fpv_brushless_motor", "speedybee_f405_v4", "flight_controller",
    "fpv_4in1_esc", "fpv_lipo_battery", "fpv_camera", "analog_vtx",
    "elrs_receiver", "recovery_beeper", "electrolytic_capacitor",
    "rf_pigtail", "fpv_lollipop_antenna", "ground_monitor_antenna",
    "radio_transmitter", "fpv_ground_monitor", "emergency_stop",
}


def _apply_product_visual_profile(part: Dict[str, Any], architecture: Mapping[str, Any] | None = None) -> None:
    """Attach an exact-part or reusable family visual profile to any part.

    The resolver is deliberately independent of product topology.  It uses the
    canonical component/material identity, so the same Raspberry Pi camera twin
    is produced in a rover, inspection rig, appliance, drone, or bench instrument.
    Unknown products receive a recognizable family twin rather than a random PCB
    or cuboid, and the fidelity/source are recorded honestly in metadata.
    """
    metadata = part.setdefault("metadata", {})
    current = str(metadata.get("visual_profile") or metadata.get("model_key") or "").lower()
    identity = _canonical_identity_for_part(part, architecture)
    descriptive = _architecture_identity_for_part(part, architecture)
    metadata["identity_text"] = _short(descriptive, 240)
    metadata["classification_identity"] = _short(identity, 240)

    def assign(
        profile: str,
        *,
        source: str,
        fidelity: str,
        confidence: float,
        features: Sequence[str] = (),
        category: str | None = None,
        primitive: str | None = None,
    ) -> None:
        metadata["visual_profile"] = profile
        metadata["model_key"] = profile
        metadata["visual_source"] = source
        metadata["visual_fidelity"] = fidelity
        metadata["appearance_confidence"] = round(confidence, 3)
        metadata["digital_twin_kind"] = "component_specific_parametric"
        metadata["visual_features"] = list(features)
        metadata["render_detail"] = "high"
        if category:
            part["category"] = category
        if primitive:
            part["primitive"] = primitive

    # System-level structural members retain their template profile.  Component
    # catalog matching must never turn a chassis rail into a board just because
    # a neighboring material note contains a controller name.
    if current in _STRUCTURAL_VISUAL_PROFILES:
        metadata.setdefault("visual_source", "system_template")
        metadata.setdefault("visual_fidelity", "system_parametric")
        metadata.setdefault("appearance_confidence", 0.92)
        metadata.setdefault("digital_twin_kind", "component_specific_parametric")
        return

    for entry in _PRODUCT_TWIN_CATALOG:
        if not any(re.search(pattern, identity, flags=re.IGNORECASE) for pattern in entry["patterns"]):
            continue
        catalog_types = {
            "raspberry_pi_camera_module_3": ("sensor", "sensor"),
            "raspberry_pi_4_model_b": ("board", "board"),
            "nucleo_f405rg": ("board", "board"),
            "bno085_breakout": ("sensor", "sensor"),
            "vl53l1x_carrier": ("sensor", "sensor"),
            "cytron_mdds30": ("power", "board"),
            "sparkfun_bob_12009": ("board", "board"),
            "pololu_d24v90f5": ("power", "board"),
            "albright_sw80": ("power", "rounded_box"),
            "littelfuse_mega_fuse": ("power", "connector"),
            "blue_sea_busbar": ("power", "connector"),
            "litime_lifepo4_battery": ("battery", "box"),
        }
        catalog_category, catalog_primitive = catalog_types.get(str(entry["profile"]), (None, None))
        assign(
            str(entry["profile"]),
            source="product_twin_catalog",
            fidelity="catalog_exact_part",
            confidence=0.94,
            features=entry.get("features", ()),
            category=catalog_category,
            primitive=catalog_primitive,
        )
        if str(part.get("dimension_source") or "") in {"", "estimated", "default", "model_estimated"}:
            part["dimensions"] = deepcopy(dict(entry["dimensions"]))
            part["dimension_source"] = "catalog_profile"
            part["assumptions"] = _unique_strings([
                *part.get("assumptions", []),
                "Visual envelope came from the product-twin catalog; verify the selected revision before manufacturing use.",
            ], 8)
        if part.get("estimated_mass_kg") is None or str(part.get("mass_source") or "") in {"", "unknown", "estimated"}:
            part["estimated_mass_kg"] = float(entry["mass_kg"])
            part["mass_source"] = "catalog_profile"
        return

    family_rules: Tuple[Tuple[str, str, str, float, Tuple[str, ...]], ...] = (
        (r"\b(?:rover|vehicle|mobile robot|robotic platform).*(?:chassis|frame|base)|\b(?:rover chassis|vehicle chassis|mobile base)\b", "vehicle_chassis", "structure", 0.90, ("primary_structure", "wheel_stations", "service_bay", "load_path")),
        (r"\b(?:payload|cargo|delivery|load).*(?:tray|deck|platform|bin|tote)\b", "cargo_tray", "structure", 0.86, ("tray_floor", "retaining_lip", "tie_downs", "reference_face")),
        (r"\b(?:sensor|camera).*(?:rail|datum|mount)|(?:rail|datum|mount).*(?:sensor|camera)\b", "sensor_rail", "mount", 0.88, ("rigid_datum", "mounting_pads", "calibration_reference")),
        (r"\b(?:enclosure|housing|case|cabinet|electronics bay)\b", "enclosure_body", "enclosure", 0.78, ("body", "removable_lid", "mounting_feet", "service_fasteners")),
        (r"\b(?:structural frame|base frame|machine frame|support frame|baseplate|base plate)\b", "structural_frame", "structure", 0.76, ("load_path", "rails", "cross_members")),
        (r"\b(?:watchdog|safety relay|control relay|relay module)\b", "relay_module", "power", 0.76, ("relay_body", "terminal_blocks", "status_indicator")),
        (r"\b(?:csi|mipi).*(?:camera|imager)|(?:camera|imager).*(?:csi|mipi)|camera module|fiducial camera|vision camera\b", "camera_module", "sensor", 0.88, ("lens_housing", "image_sensor_board", "ribbon_or_data_connector", "mount_holes")),
        (r"\b(?:time[- ]?of[- ]?flight|tof|laser ranging|distance sensor)\b", "tof_module", "sensor", 0.86, ("optical_aperture", "carrier_board", "header")),
        (r"\b(?:imu|inertial|accelerometer|gyroscope|orientation sensor|magnetometer)\b", "imu_breakout", "sensor", 0.84, ("sensor_package", "breakout_board", "header")),
        (r"\b(?:raspberry pi|single[- ]?board computer|companion computer|edge computer|compute module)\b", "single_board_computer", "board", 0.82, ("processor", "memory", "io_connectors", "gpio_header")),
        (r"\b(?:nucleo|arduino|esp32|development board|microcontroller board|controller board)\b", "development_board", "board", 0.82, ("microcontroller", "usb_connector", "headers", "status_leds")),
        (r"\b(?:dual[- ]?channel|two[- ]?channel|2x\d+).*(?:motor driver|h[- ]?bridge)|motor driver|h[- ]?bridge\b", "dual_motor_driver", "power", 0.82, ("power_stage", "heatsink", "motor_terminals", "control_header")),
        (r"\b(?:dc contactor|main contactor|traction contactor|motor safety contactor|battery contactor)\b", "dc_contactor", "power", 0.86, ("main_studs", "coil_terminals", "mounting_base")),
        (r"\b(?:mega|midi|bolt[- ]?down).*fuse|main dc fuse|main fuse\b", "bolt_down_fuse", "power", 0.85, ("fusible_link", "terminal_blades", "inspection_body")),
        (r"\b(?:busbar|bus bar|power distribution|distribution block|fused distribution)\b", "busbar", "power", 0.82, ("insulated_base", "conductive_bar", "studs")),
        (r"\b(?:buck|step[- ]?down|dc[/ -]?dc|voltage regulator|logic regulator)\b", "dc_dc_regulator", "power", 0.82, ("inductor", "capacitors", "controller_ic", "power_connectors")),
        (r"\b(?:level shifter|level translator|logic translator|encoder translator)\b", "logic_level_translator", "board", 0.84, ("dual_voltage_rails", "channel_headers", "translator_ics")),
        (r"\b(?:payload|cargo|delivery package|carried load)\b", "payload_box", "enclosure", 0.76, ("retained_load", "reference_face", "strap_or_lip")),
        (r"\b(?:plug|socket|connector|terminal block|junction)\b", "connector_module", "connector", 0.68, ("housing", "contacts", "keying")),
        (r"\b(?:camera|imager|vision sensor)\b", "camera_module", "sensor", 0.72, ("lens_housing", "sensor_body", "data_connector")),
        (r"\b(?:sensor|detector|receiver)\b", "sensor_module", "sensor", 0.62, ("sensor_body", "connector", "sensing_face")),
        (r"\b(?:computer|processor|controller)\b", "computer_module", "board", 0.62, ("processor", "io_connectors")),
    )
    family_default_dimensions: Dict[str, Dict[str, float]] = {
        "camera_module": {"x": 32.0, "y": 28.0, "z": 20.0},
        "tof_module": {"x": 22.0, "y": 18.0, "z": 10.0},
        "imu_breakout": {"x": 28.0, "y": 24.0, "z": 8.0},
        "single_board_computer": {"x": 90.0, "y": 62.0, "z": 22.0},
        "development_board": {"x": 86.0, "y": 66.0, "z": 19.0},
        "dual_motor_driver": {"x": 120.0, "y": 88.0, "z": 34.0},
        "dc_contactor": {"x": 90.0, "y": 56.0, "z": 80.0},
        "bolt_down_fuse": {"x": 70.0, "y": 22.0, "z": 16.0},
        "busbar": {"x": 140.0, "y": 36.0, "z": 32.0},
        "dc_dc_regulator": {"x": 56.0, "y": 40.0, "z": 18.0},
        "logic_level_translator": {"x": 30.0, "y": 22.0, "z": 7.0},
        "payload_box": {"x": 220.0, "y": 180.0, "z": 160.0},
        "sensor_module": {"x": 34.0, "y": 28.0, "z": 20.0},
        "computer_module": {"x": 92.0, "y": 66.0, "z": 24.0},
        "relay_module": {"x": 72.0, "y": 45.0, "z": 78.0},
        "connector_module": {"x": 34.0, "y": 24.0, "z": 20.0},
    }
    for pattern, profile, category, confidence, features in family_rules:
        if re.search(pattern, identity, flags=re.IGNORECASE):
            assign(profile, source="semantic_family_classifier", fidelity="family_parametric", confidence=confidence, features=features, category=category)
            if (
                profile in family_default_dimensions
                and str(part.get("dimension_source") or "") in {"", "estimated", "default", "model_estimated"}
            ):
                part["dimensions"] = deepcopy(family_default_dimensions[profile])
                part["dimension_source"] = "family_profile"
                part["assumptions"] = _unique_strings([
                    *part.get("assumptions", []),
                    "A reusable product-family envelope is shown because exact manufacturer dimensions were not supplied.",
                ], 8)
            return

    # Preserve a meaningful pre-existing profile when no product/family match is
    # available.  Otherwise expose the low-fidelity fallback explicitly.
    if current:
        metadata.setdefault("visual_source", "existing_profile")
        metadata.setdefault("visual_fidelity", "family_parametric")
        metadata.setdefault("appearance_confidence", 0.62)
        metadata.setdefault("digital_twin_kind", "component_specific_parametric")
    else:
        category = str(part.get("category") or "").lower()
        category_profiles = {
            "structure": ("structural_frame", ("load_path", "rails", "cross_members")),
            "enclosure": ("enclosure_body", ("body", "removable_lid", "mounting_feet")),
            "plate": ("service_deck", ("mounting_plane", "edge_rails")),
            "battery": ("battery", ("sealed_case", "terminals")),
            "board": ("development_board", ("pcb", "processor", "headers")),
            "sensor": ("sensor_module", ("sensor_body", "sensing_face", "connector")),
            "power": ("power_module", ("power_body", "terminals")),
            "connector": ("connector_module", ("housing", "contacts", "keying")),
            "motor": ("geared_drive_motor", ("motor_can", "gearbox", "shaft")),
            "wheel": ("drive_wheel", ("tire", "rim", "hub")),
        }
        if category in category_profiles:
            profile, features = category_profiles[category]
            assign(profile, source="category_family_classifier", fidelity="family_parametric", confidence=0.55, features=features)
        else:
            metadata["visual_source"] = "generic_envelope"
            metadata["visual_fidelity"] = "generic_envelope"
            metadata["appearance_confidence"] = 0.32
            metadata["digital_twin_kind"] = "constrained_placeholder"


def visual_fidelity_summary(parts: Sequence[Mapping[str, Any]]) -> Dict[str, int]:
    summary = {"catalog_exact_part": 0, "family_parametric": 0, "system_parametric": 0, "generic_envelope": 0}
    for part in parts:
        fidelity = str(_as_mapping(part.get("metadata")).get("visual_fidelity") or "generic_envelope")
        summary[fidelity] = summary.get(fidelity, 0) + 1
    return summary


def _apply_multirotor_visual_profile(part: Dict[str, Any], architecture: Mapping[str, Any] | None = None) -> None:
    identity = _canonical_identity_for_part(part, architecture)
    descriptive_identity = _architecture_identity_for_part(part, architecture)
    metadata = part.setdefault("metadata", {})
    metadata["render_detail"] = "high"
    metadata["digital_twin_kind"] = "component_specific_parametric"
    metadata["identity_text"] = _short(descriptive_identity, 220)
    metadata["classification_identity"] = _short(identity, 220)

    def profile(name: str, *, category: str | None = None, primitive: str | None = None) -> None:
        metadata["visual_profile"] = name
        metadata["model_key"] = name
        if category:
            part["category"] = category
        if primitive:
            part["primitive"] = primitive

    if re.search(r"\baos\s*5\s*v5(?:\.1)?\b", identity):
        profile("aos_5_v5_frame", category="structure", primitive="drone_frame")
        part["dimensions"] = {"x": 180.0, "y": 140.0, "z": 34.0}
        part["dimension_source"] = "catalog_profile"
        part["estimated_mass_kg"] = 0.150
        part["mass_source"] = "catalog_profile"
        metadata.update({"wheelbase_mm": 228.0, "arm_thickness_mm": 6.0, "max_stack_height_mm": 20.0, "camera_width_mm": 19.0})
    # A model-authored propeller or motor can carry broad aircraft context in
    # its traceability fields. Classify the moving part before the generic
    # airframe rule so "drone frame" context never turns four rotors into four
    # duplicate frames.
    elif re.search(r"\b(?:propeller|prop(?:_|\s|$)|rotor|tri[ -]?blade)\b", identity):
        profile("fpv_tri_blade_propeller", category="actuator", primitive="ring")
        prop_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:inch|in\b|\")", identity)
        diameter = _convert_to_mm(float(prop_match.group(1)), "in") if prop_match else max(_positive(_as_mapping(part.get("dimensions")).get("x"), 127.0), 80.0)
        part["dimensions"] = {"x": round(diameter, 2), "y": round(diameter, 2), "z": max(3.0, min(_positive(_as_mapping(part.get("dimensions")).get("z"), 5.0), 10.0))}
    elif re.search(r"\b(?:emax\s+eco\s*ii|22(?:0)?7|23(?:0)?6).*(?:motor)|(?:brushless|fpv).*(?:motor)\b", identity) and "driver" not in identity:
        profile("fpv_brushless_motor", category="motor", primitive="cylinder")
        part["dimensions"] = {"x": 28.0, "y": 28.0, "z": 17.0}
        metadata.update({"mount_pattern_mm": 16.0, "shaft_diameter_mm": 5.0})
    elif re.search(r"\b(?:quadcopter|multirotor|fpv|drone).*(?:frame|airframe)|(?:frame|airframe).*(?:quadcopter|multirotor|fpv|drone)\b", identity):
        profile("fpv_drone_frame", category="structure", primitive="drone_frame")
    elif re.search(r"speedybee.*f405.*(?:flight controller|\bfc\b)|(?:flight controller|\bfc\b).*speedybee.*f405", identity):
        profile("speedybee_f405_v4", category="board", primitive="board")
        part["dimensions"] = {"x": 41.6, "y": 39.4, "z": 7.8}
        part["dimension_source"] = "catalog_profile"
        part["estimated_mass_kg"] = 0.0105
        part["mass_source"] = "catalog_profile"
        metadata.update({"mount_pattern_mm": 30.5, "mount_hole_diameter_mm": 4.0})
    elif re.search(r"(?:4[ -]?in[ -]?1|four[ -]?in[ -]?one).*esc|esc.*(?:4[ -]?in[ -]?1|four[ -]?in[ -]?one)|blheli.*esc", identity):
        profile("fpv_4in1_esc", category="power", primitive="board")
        if "speedybee" in identity:
            part["dimensions"] = {"x": 45.6, "y": 40.0, "z": 8.8}
            part["dimension_source"] = "catalog_profile"
            part["estimated_mass_kg"] = 0.0192
            part["mass_source"] = "catalog_profile"
        metadata.update({"mount_pattern_mm": 30.5, "motor_channels": 4})
    elif re.search(r"\b(?:6s|4s|lipo).*(?:battery|pack)|(?:battery|pack).*(?:6s|4s|lipo)\b", identity):
        profile("fpv_lipo_battery", category="battery", primitive="rounded_box")
    elif re.search(r"\b(?:fpv camera|runcam|foxeer.*camera|camera)\b", identity):
        profile("fpv_camera", category="sensor", primitive="sensor")
    elif re.search(r"\b(?:elrs receiver|expresslrs receiver|radiomaster rp\d|\breceiver\b)\b", identity):
        profile("elrs_receiver", category="board", primitive="board")
    elif re.search(r"\b(?:video transmitter|analog vtx|\bvtx\b|rush tank)\b", identity):
        profile("analog_vtx", category="board", primitive="board")
    elif re.search(r"\b(?:finder 2|recovery beeper|self-powered beeper|buzzer)\b", identity):
        profile("recovery_beeper", category="connector", primitive="connector")
    elif re.search(r"\b(?:electrolytic capacitor|1000\s*u?f|input capacitor)\b", identity):
        profile("electrolytic_capacitor", category="power", primitive="cylinder")
    elif re.search(r"\b(?:mmcx.*sma|rf pigtail|coaxial pigtail)\b", identity):
        profile("rf_pigtail", category="connector", primitive="connector")
    elif re.search(r"\b(?:ground|monitor).*(?:antenna)|(?:antenna).*(?:ground|monitor)\b", identity):
        profile("ground_monitor_antenna", category="ground_equipment", primitive="capsule")
    elif re.search(r"\b(?:lollipop|rhcp antenna|aircraft antenna|5\.8\s*ghz.*antenna)\b", identity):
        profile("fpv_lollipop_antenna", category="connector", primitive="capsule")
    elif re.search(r"\b(?:radiomaster pocket|pilot.*transmitter|radio transmitter)\b", identity):
        profile("radio_transmitter", category="ground_equipment", primitive="rounded_box")
    elif re.search(r"\b(?:fpv monitor|ground monitor|diversity.*monitor|lcd5802)\b", identity):
        profile("fpv_ground_monitor", category="ground_equipment", primitive="rounded_box")


def _set_parent_local(part: Dict[str, Any], parent_id: str, x: float, y: float, z: float, rotation: Mapping[str, float] | None = None) -> None:
    part["parent_id"] = parent_id
    part["transform_space"] = "local"
    _set_position(part, x, y, z, rotation)


def _multirotor_slot(part: Mapping[str, Any]) -> str:
    identity = _part_identity(part)
    front = bool(re.search(r"\bfront\b|\bforward\b", identity))
    rear = bool(re.search(r"\brear\b|\bback\b", identity))
    left = bool(re.search(r"\bleft\b", identity))
    right = bool(re.search(r"\bright\b", identity))
    if front and right:
        return "front_right"
    if rear and right:
        return "rear_right"
    if rear and left:
        return "rear_left"
    if front and left:
        return "front_left"
    match = re.search(r"(?:motor|propeller|prop)[ _-]?(\d)", identity)
    return {"1": "front_right", "2": "rear_right", "3": "rear_left", "4": "front_left"}.get(match.group(1), "") if match else ""


def _layout_multirotor_parts(
    parts: List[Dict[str, Any]],
    architecture: Mapping[str, Any] | None = None,
    *,
    synthesize_missing_rotors: bool = True,
) -> List[Dict[str, Any]]:
    """Compile a traceable multirotor into a coherent aircraft assembly.

    The LLM may estimate dimensions and propose packaging, but a quadcopter has
    deterministic topology: one frame, four arm-tip motors, four shaft-mounted
    propellers, a central ESC/FC stack, a restrained top battery, a forward
    camera, and rear RF hardware.  This pass enforces that topology so display
    quality does not depend on prose interpretation or model token budget.
    """
    if not parts:
        return parts
    for part in parts:
        _apply_multirotor_visual_profile(part, architecture)

    def identity(part: Mapping[str, Any]) -> str:
        return _canonical_identity_for_part(part, architecture)

    def direct_identity(part: Mapping[str, Any]) -> str:
        metadata = _as_mapping(part.get("metadata"))
        return _text(
            part.get("id"), part.get("name"), metadata.get("type"), metadata.get("role"),
            metadata.get("material_name"), metadata.get("exact_part"),
        )

    frame_candidates = [
        part for part in parts
        if part.get("primitive") == "drone_frame"
        or _as_mapping(part.get("metadata")).get("visual_profile") in {"fpv_drone_frame", "aos_5_v5_frame"}
    ]
    frame = next((
        part for part in frame_candidates
        if re.search(r"\b(?:frame|airframe|chassis)\b", direct_identity(part))
        and not re.search(r"\b(?:propeller|prop|rotor|motor)\b", direct_identity(part))
    ), frame_candidates[0] if frame_candidates else None)
    if frame is None:
        frame = next((part for part in parts if re.search(r"\b(?:frame|airframe)\b", identity(part))), parts[0])
        frame["category"] = "structure"
        frame["primitive"] = "drone_frame"
        frame.setdefault("metadata", {})["visual_profile"] = "fpv_drone_frame"

    # Saved or model-authored artifacts can contain four "drone_frame" parts
    # where the intended occurrences are motors or propellers. Keep exactly one
    # primary frame and deterministically repair or suppress every duplicate.
    for candidate in frame_candidates:
        if candidate is frame:
            continue
        candidate_identity = direct_identity(candidate)
        candidate_metadata = candidate.setdefault("metadata", {})
        if re.search(r"\b(?:propeller|prop|rotor|tri[ -]?blade)\b", candidate_identity):
            candidate["category"] = "actuator"
            candidate["primitive"] = "ring"
            candidate_metadata.update({
                "visual_profile": "fpv_tri_blade_propeller",
                "model_key": "fpv_tri_blade_propeller",
                "duplicate_frame_reclassified": True,
            })
            candidate["dimensions"] = {"x": 127.0, "y": 127.0, "z": 5.0}
        elif re.search(r"\b(?:brushless|22(?:0)?7|23(?:0)?6|motor)\b", candidate_identity) and "driver" not in candidate_identity:
            candidate["category"] = "motor"
            candidate["primitive"] = "cylinder"
            candidate_metadata.update({
                "visual_profile": "fpv_brushless_motor",
                "model_key": "fpv_brushless_motor",
                "duplicate_frame_reclassified": True,
            })
            candidate["dimensions"] = {"x": 28.0, "y": 28.0, "z": 17.0}
        else:
            candidate["visible"] = False
            candidate["selectable"] = False
            candidate_metadata["duplicate_frame_suppressed"] = True

    frame_dims = _as_mapping(frame.get("dimensions"))
    frame_x = max(130.0, _positive(frame_dims.get("x"), 180.0))
    frame_y = max(110.0, _positive(frame_dims.get("y"), 140.0))
    frame_z = max(18.0, min(_positive(frame_dims.get("z"), 34.0), 55.0))
    frame["dimensions"] = {"x": frame_x, "y": frame_y, "z": frame_z}
    frame["placement_mode"] = "system_template"
    frame["confidence"] = max(_confidence(frame.get("confidence")), 0.82)
    frame["parent_id"] = "root_assembly"
    frame["transform_space"] = "world"
    _set_position(frame, 0.0, 0.0, frame_z / 2.0)

    metadata = frame.setdefault("metadata", {})
    wheelbase = _positive(metadata.get("wheelbase_mm"), math.hypot(frame_x, frame_y))
    ratio_norm = math.hypot(frame_x, frame_y) or 1.0
    motor_x = wheelbase * frame_x / ratio_norm / 2.0
    motor_y = wheelbase * frame_y / ratio_norm / 2.0
    arm_thickness = _positive(metadata.get("arm_thickness_mm"), 6.0)
    slots = [
        ("front_right", motor_x, motor_y),
        ("rear_right", motor_x, -motor_y),
        ("rear_left", -motor_x, -motor_y),
        ("front_left", -motor_x, motor_y),
    ]
    metadata.update({
        "wheelbase_mm": round(wheelbase, 3),
        "arm_thickness_mm": round(arm_thickness, 3),
        "motor_mount_positions": [{"slot": slot, "x": round(x, 3), "y": round(y, 3)} for slot, x, y in slots],
        "stack_center": {"x": 0.0, "y": 0.0},
        "battery_mount": "top_strapped",
        "camera_mount": "forward_cage",
        "system_template": "multirotor_quad_x",
    })

    motors = [part for part in parts if part.get("visible", True) and (part.get("metadata", {}).get("visual_profile") == "fpv_brushless_motor" or (part.get("category") == "motor" and "driver" not in identity(part)))]
    motors = motors[:4]
    assigned: Dict[str, Dict[str, Any]] = {}
    unassigned: List[Dict[str, Any]] = []
    for motor in motors:
        slot = _multirotor_slot(motor)
        if slot and slot not in assigned:
            assigned[slot] = motor
        else:
            unassigned.append(motor)
    for slot, _, _ in slots:
        if slot not in assigned and unassigned:
            assigned[slot] = unassigned.pop(0)

    motor_by_slot: Dict[str, Dict[str, Any]] = {}
    motor_z = -frame_z / 2.0 + arm_thickness + 8.5
    for slot, x, y in slots:
        motor = assigned.get(slot)
        if not motor:
            continue
        _apply_multirotor_visual_profile(motor, architecture)
        motor["placement_mode"] = "system_template"
        motor["confidence"] = max(_confidence(motor.get("confidence")), 0.86)
        motor.setdefault("metadata", {}).update({
            "mount_slot": slot,
            "station": slot,
            "host_part_id": str(frame.get("id")),
            "mount_face": "arm_tip_top",
            "shaft_axis": "+Z",
            "axis": {"x": 0.0, "y": 0.0, "z": 1.0},
            "frame_supported": True,
        })
        # The renderer's motor twin is authored with its shaft along +Z.
        # Reset model-authored pitch/roll so motors cannot appear sideways.
        _set_parent_local(motor, str(frame.get("id")), x, y, motor_z, {"x": 0.0, "y": 0.0, "z": 0.0})
        motor_by_slot[slot] = motor

    propellers = [part for part in parts if part.get("metadata", {}).get("visual_profile") == "fpv_tri_blade_propeller" or re.search(r"\b(?:propeller|prop(?:_|\s|$)|rotor)\b", identity(part))]
    if synthesize_missing_rotors and motors and len(propellers) < len(motors):
        base = propellers[0] if propellers else None
        if base:
            parts = [part for part in parts if part is not base]
        propellers = []
        used_ids = {str(part.get("id") or "") for part in parts}
        for index, motor in enumerate(motors):
            if base:
                clone = deepcopy(base)
                clone["id"] = _clean_id(f"{base.get('id')}_{index + 1}", f"prototype_propeller_{index + 1}")
                clone["name"] = re.sub(r"\s+\d+$", "", str(base.get("name") or "Propeller")) + f" {index + 1}"
            else:
                clone = {
                    "id": _clean_id(f"prototype_propeller_{index + 1}", f"prototype_propeller_{index + 1}"),
                    "name": f"Propeller {index + 1}",
                    "category": "actuator",
                    "primitive": "ring",
                    "parent_id": "root_assembly",
                    "transform_space": "world",
                    "source_component_ids": list(_unique_strings(motor.get("source_component_ids"))),
                    "source_node_ids": list(_unique_strings(motor.get("source_node_ids"))),
                    "source_material_ids": [],
                    "transform": {
                        "position": {"x": 0.0, "y": 0.0, "z": 0.0},
                        "rotation": {"x": 0.0, "y": 0.0, "z": 0.0},
                        "scale": {"x": 1.0, "y": 1.0, "z": 1.0},
                    },
                    "dimensions": {"x": 127.0, "y": 127.0, "z": 5.0},
                    "estimated_mass_kg": None,
                    "placement_mode": "multirotor_topology_repair",
                    "confidence": 0.78,
                    "visible": True,
                    "selectable": True,
                    "assumptions": ["Propeller geometry reconstructed from the four-motor multirotor topology."],
                    "verification_status": "unverified",
                    "metadata": {
                        "visual_profile": "fpv_tri_blade_propeller",
                        "model_key": "fpv_tri_blade_propeller",
                        "generated_for_missing_rotor": True,
                    },
                }
            while str(clone.get("id") or "") in used_ids:
                clone["id"] = _clean_id(f"{clone.get('id')}_generated", f"prototype_propeller_{index + 1}_generated")
            used_ids.add(str(clone.get("id") or ""))
            clone.setdefault("metadata", {})["instance_index"] = index
            parts.append(clone)
            propellers.append(clone)

    prop_assigned: Dict[str, Dict[str, Any]] = {}
    prop_unassigned: List[Dict[str, Any]] = []
    for prop in propellers[:4]:
        slot = _multirotor_slot(prop)
        if slot and slot not in prop_assigned:
            prop_assigned[slot] = prop
        else:
            prop_unassigned.append(prop)
    for slot, _, _ in slots:
        if slot not in prop_assigned and prop_unassigned:
            prop_assigned[slot] = prop_unassigned.pop(0)
    for index, (slot, _, _) in enumerate(slots):
        prop = prop_assigned.get(slot)
        motor = motor_by_slot.get(slot)
        if not prop or not motor:
            continue
        _apply_multirotor_visual_profile(prop, architecture)
        prop["placement_mode"] = "system_template"
        prop["confidence"] = max(_confidence(prop.get("confidence")), 0.84)
        prop.setdefault("metadata", {}).update({
            "mount_slot": slot,
            "blade_count": 3,
            "rotation_direction": "cw" if index % 2 == 0 else "ccw",
            "shaft_mounted": True,
            "host_part_id": str(motor.get("id")),
            "axis": {"x": 0.0, "y": 0.0, "z": 1.0},
            "station": slot,
        })
        prop_height = _positive(_as_mapping(prop.get("dimensions")).get("z"), 5.0)
        motor_height = _positive(_as_mapping(motor.get("dimensions")).get("z"), 17.0)
        _set_parent_local(prop, str(motor.get("id")), 0.0, 0.0, motor_height / 2.0 + prop_height / 2.0 + 1.5)

    def first(pattern: str, exclude: Sequence[Mapping[str, Any]] = ()) -> Dict[str, Any] | None:
        excluded = {id(item) for item in exclude}
        return next((part for part in parts if id(part) not in excluded and re.search(pattern, identity(part))), None)

    esc = first(r"(?:4[ -]?in[ -]?1|four[ -]?in[ -]?one).*esc|esc.*(?:4[ -]?in[ -]?1|four[ -]?in[ -]?one)|blheli.*esc")
    fc = first(r"flight controller|speedybee.*f405|\bf405\b", [esc] if esc else [])
    battery = first(r"\b(?:6s|4s|lipo).*(?:battery|pack)|(?:battery|pack).*(?:6s|4s|lipo)\b")
    capacitor = first(r"electrolytic capacitor|1000\s*u?f|input capacitor")
    camera = next((
        part for part in parts
        if _as_mapping(part.get("metadata")).get("visual_profile") == "fpv_camera"
        or re.search(r"fpv camera|runcam|foxeer.*camera|\bcamera\b", identity(part))
    ), None)
    vtx = first(r"video transmitter|analog vtx|\bvtx\b|rush tank")
    pigtail = first(r"mmcx.*sma|rf pigtail|coaxial pigtail")
    antenna = next((
        part for part in parts
        if _as_mapping(part.get("metadata")).get("visual_profile") == "fpv_lollipop_antenna"
        and not re.search(r"\b(?:ground|monitor)\b", identity(part))
    ), None)
    receiver = first(r"elrs receiver|expresslrs receiver|radiomaster rp\d")
    beeper = first(r"finder 2|recovery beeper|self-powered beeper|buzzer")

    stack_z = -frame_z / 2.0 + arm_thickness + 5.0
    if esc:
        _apply_multirotor_visual_profile(esc, architecture)
        esc["placement_mode"] = "system_template"
        esc.setdefault("metadata", {})["service_location"] = "center_stack_lower"
        _set_parent_local(esc, str(frame.get("id")), 0.0, 0.0, stack_z)
    if fc:
        _apply_multirotor_visual_profile(fc, architecture)
        fc["placement_mode"] = "system_template"
        fc.setdefault("metadata", {})["service_location"] = "center_stack_upper"
        fc_z = stack_z + (_positive(_as_mapping(esc.get("dimensions")).get("z"), 8.0) if esc else 8.0) / 2.0 + _positive(_as_mapping(fc.get("dimensions")).get("z"), 8.0) / 2.0 + 6.0
        _set_parent_local(fc, str(frame.get("id")), 0.0, 0.0, fc_z)
    if battery:
        _apply_multirotor_visual_profile(battery, architecture)
        dims = _as_mapping(battery.get("dimensions"))
        battery["dimensions"] = {
            "x": max(32.0, min(_positive(dims.get("x"), 38.0), 52.0)),
            "y": max(65.0, min(_positive(dims.get("y"), 78.0), 105.0)),
            "z": max(25.0, min(_positive(dims.get("z"), 38.0), 55.0)),
        }
        battery["placement_mode"] = "system_template"
        battery.setdefault("metadata", {}).update({"restrained": True, "retention": "two_top_straps", "cg_mount": "top_center"})
        fc_top = (fc["transform"]["position"]["z"] + battery["dimensions"]["z"] * 0.0 + _positive(_as_mapping(fc.get("dimensions")).get("z"), 8.0) / 2.0) if fc else stack_z
        _set_parent_local(battery, str(frame.get("id")), 0.0, -4.0, max(28.0, fc_top + battery["dimensions"]["z"] / 2.0 + 8.0))
    if capacitor:
        _apply_multirotor_visual_profile(capacitor, architecture)
        capacitor["placement_mode"] = "system_template"
        _set_parent_local(capacitor, str(frame.get("id")), 0.0, -42.0, stack_z - 1.0, {"x": 90.0, "y": 0.0, "z": 0.0})
    if camera:
        _apply_multirotor_visual_profile(camera, architecture)
        camera["placement_mode"] = "system_template"
        camera.setdefault("metadata", {}).update({
            "host_part_id": str(frame.get("id")),
            "mount_face": "front_camera_cage",
            "sensing_normal": "+Y",
            "field_of_regard": "+Y forward",
            "camera_tilt_deg": 25.0,
            "frame_supported": True,
            "station": "front_center",
        })
        camera_dims = _as_mapping(camera.get("dimensions"))
        camera_z = -frame_z / 2.0 + arm_thickness + max(8.0, _positive(camera_dims.get("z"), 20.0) / 2.0)
        camera_y = frame_y / 2.0 - max(4.0, _positive(camera_dims.get("y"), 19.0) / 2.0)
        _set_parent_local(camera, str(frame.get("id")), 0.0, camera_y, camera_z, {"x": -25.0, "y": 0.0, "z": 0.0})
        metadata["camera_mount_position"] = {"x": 0.0, "y": round(camera_y, 3), "z": round(camera_z, 3)}
        metadata["camera_width_mm"] = round(_positive(camera_dims.get("x"), 19.0), 3)
        metadata["camera_mount_supported"] = True
    if vtx:
        _apply_multirotor_visual_profile(vtx, architecture)
        vtx["placement_mode"] = "system_template"
        _set_parent_local(vtx, str(frame.get("id")), 12.0, -frame_y * 0.26, 2.0)
    if receiver:
        _apply_multirotor_visual_profile(receiver, architecture)
        receiver["placement_mode"] = "system_template"
        _set_parent_local(receiver, str(frame.get("id")), -22.0, -frame_y * 0.18, 4.0, {"x": 0.0, "y": 0.0, "z": 90.0})
    if beeper:
        _apply_multirotor_visual_profile(beeper, architecture)
        beeper["placement_mode"] = "system_template"
        _set_parent_local(beeper, str(frame.get("id")), 25.0, -frame_y * 0.08, 3.0)
    if pigtail:
        _apply_multirotor_visual_profile(pigtail, architecture)
        pigtail["placement_mode"] = "system_template"
        _set_parent_local(pigtail, str(frame.get("id")), 12.0, -frame_y * 0.45, 8.0)
    if antenna:
        _apply_multirotor_visual_profile(antenna, architecture)
        antenna["placement_mode"] = "system_template"
        antenna.setdefault("metadata", {}).update({"frame_supported": True, "mount": "rear_standoff", "axis": "+Z"})
        _set_parent_local(antenna, str(frame.get("id")), 12.0, -frame_y / 2.0 - 24.0, 48.0)

    radio = next((part for part in parts if _as_mapping(part.get("metadata")).get("visual_profile") == "radio_transmitter"), None)
    monitor = next((part for part in parts if _as_mapping(part.get("metadata")).get("visual_profile") == "fpv_ground_monitor"), None)
    monitor_antennas = [
        part for part in parts
        if _as_mapping(part.get("metadata")).get("visual_profile") == "ground_monitor_antenna"
    ]
    if len(monitor_antennas) == 1 and re.search(r"\b(?:pair|dual|diversity|two)\b", identity(monitor_antennas[0])):
        base = monitor_antennas[0]
        base["id"] = _clean_id(f"{base.get('id')}_left", "prototype_monitor_antenna_left")
        base["name"] = re.sub(r"\s+(?:pair|set)$", "", str(base.get("name") or "Ground monitor antenna"), flags=re.IGNORECASE) + " left"
        base.setdefault("metadata", {})["instance_index"] = 0
        clone = deepcopy(base)
        clone["id"] = _clean_id(re.sub(r"_left$", "_right", str(base.get("id"))), "prototype_monitor_antenna_right")
        clone["name"] = re.sub(r"\bleft$", "right", str(base.get("name")), flags=re.IGNORECASE)
        clone.setdefault("metadata", {})["instance_index"] = 1
        parts.append(clone)
        monitor_antennas = [base, clone]

    if radio:
        radio["parent_id"] = "root_assembly"
        radio["transform_space"] = "world"
        radio["placement_mode"] = "system_template"
        _set_position(radio, 350.0, -110.0, _positive(_as_mapping(radio.get("dimensions")).get("z"), 60.0) / 2.0)
    if monitor:
        monitor["parent_id"] = "root_assembly"
        monitor["transform_space"] = "world"
        monitor["placement_mode"] = "system_template"
        _set_position(monitor, 350.0, 130.0, _positive(_as_mapping(monitor.get("dimensions")).get("z"), 100.0) / 2.0)
    for index, part in enumerate(monitor_antennas[:2]):
        part["placement_mode"] = "system_template"
        part.setdefault("metadata", {}).update({"ground_station": True, "diversity_port": "A" if index == 0 else "B"})
        if monitor:
            _set_parent_local(part, str(monitor.get("id")), -55.0 if index == 0 else 55.0, 0.0, 65.0)
        else:
            part["parent_id"] = "root_assembly"
            part["transform_space"] = "world"
            _set_position(part, 310.0 + index * 80.0, 130.0, 120.0)

    ground_batteries = [
        part for part in parts
        if re.search(r"\b(?:monitor.*battery|ground.*battery|transmitter.*battery|radio.*battery|18650.*(?:pair|cells?))\b", identity(part))
    ]
    for index, part in enumerate(ground_batteries):
        if part is battery:
            continue
        part["placement_mode"] = "system_template"
        if radio and re.search(r"transmitter|radio|18650", identity(part)):
            part["visible"] = False
            part.setdefault("metadata", {}).update({"ground_station": True, "enclosed_by": radio.get("id")})
            _set_parent_local(part, str(radio.get("id")), 0.0, 0.0, 0.0, {"x": 0.0, "y": 90.0, "z": 0.0})
        else:
            part["parent_id"] = "root_assembly"
            part["transform_space"] = "world"
            part.setdefault("metadata", {})["ground_station"] = True
            monitor_x = _finite(_as_mapping(_as_mapping(monitor.get("transform")).get("position")).get("x"), 350.0) if monitor else 350.0
            monitor_y = _finite(_as_mapping(_as_mapping(monitor.get("transform")).get("position")).get("y"), 130.0) if monitor else 130.0
            _set_position(part, monitor_x + 120.0, monitor_y, _positive(_as_mapping(part.get("dimensions")).get("z"), 30.0) / 2.0)

    ground_parts = [part for part in parts if part.get("category") == "ground_equipment" or part in ground_batteries]

    aircraft_ids = {id(frame), *(id(item) for item in motors), *(id(item) for item in propellers)}
    for item in (esc, fc, battery, capacitor, camera, vtx, pigtail, antenna, receiver, beeper):
        if item:
            aircraft_ids.add(id(item))
    leftovers = [part for part in parts if id(part) not in aircraft_ids and part not in ground_parts and part not in ground_batteries]
    service_positions = [(-36.0, -18.0), (36.0, -18.0), (-36.0, 18.0), (36.0, 18.0)]
    for index, part in enumerate(leftovers):
        if part.get("category") in {"external", "placeholder"}:
            continue
        x, y = service_positions[index % len(service_positions)]
        part["placement_mode"] = "system_template"
        part.setdefault("metadata", {})["service_location"] = "center_frame"
        _set_parent_local(part, str(frame.get("id")), x, y, 8.0 + (index // len(service_positions)) * 10.0)

    return sorted(parts, key=lambda item: str(item.get("id") or ""))


def _looks_like_rover(
    parts: Sequence[Mapping[str, Any]],
    architecture: Mapping[str, Any] | None = None,
) -> bool:
    """Recognize a ground rover even when repeated drive parts are aggregated.

    Architecture generation often emits one ``quantity: 4`` wheel component and
    one ``quantity: 4`` motor component.  The derived occurrences are named
    ``Drive wheels 1`` through ``4`` rather than left/right/front/rear.  The old
    detector required those directional words and silently routed exactly this
    common architecture through the generic placer, producing coincident motors,
    floating wheels, and a pile of electronics instead of a rover.

    Detection is intentionally topology-based: a rover-like primary structure
    plus multiple driven wheels/motors is sufficient.  Directional names remain
    useful but are no longer mandatory.
    """
    source = _as_mapping(architecture)
    # Ground-control equipment around a multirotor can include motors, rolling
    # cases, or wheel-like antenna/propeller descriptions. Never let the rover
    # template claim a system already recognized as an aircraft.
    if _architecture_looks_like_multirotor(source) or _looks_like_multirotor(parts):
        return False
    architecture_text = _text(source.get("title"), source.get("summary"))
    part_text = " ".join(
        _text(
            part.get("name"),
            part.get("category"),
            _as_mapping(part.get("metadata")).get("role"),
            _as_mapping(part.get("metadata")).get("type"),
            *part.get("source_component_ids", []),
        )
        for part in parts
    )
    identity = _text(architecture_text, part_text)

    chassis_parts = [
        part for part in parts
        if part.get("category") in {"structure", "enclosure", "plate"}
        and re.search(r"\b(?:rover|vehicle|chassis|frame|platform|payload deck)\b", _part_identity(part))
    ]
    has_chassis = bool(chassis_parts) or bool(
        re.search(r"\b(?:rover|ground vehicle|mobile robot|delivery platform)\b", architecture_text)
        and any(part.get("category") in {"structure", "enclosure", "plate"} for part in parts)
    )

    motors = [
        part for part in parts
        if part.get("category") == "motor"
        or (
            re.search(r"\b(?:gear ?motor|drive motor|traction motor)\b", _part_identity(part))
            and not re.search(r"\bdriver\b", _part_identity(part))
        )
    ]
    wheels = [
        part for part in parts
        if part.get("category") == "wheel"
        or re.search(r"\b(?:drive wheel|traction wheel|road wheel|tire)\b", _part_identity(part))
    ]
    named_drive = bool(re.search(r"\b(?:left|right).*(?:motor|wheel)|differential drive|skid[- ]?steer|traction driver\b", identity))
    repeated_drive = len(motors) >= 2 and len(wheels) >= 2
    four_station_drive = len(motors) >= 4 or len(wheels) >= 4
    return has_chassis and (named_drive or repeated_drive or four_station_drive)


def _layout_rover_parts(parts: List[Dict[str, Any]], architecture: Mapping[str, Any] | None = None) -> List[Dict[str, Any]]:
    """Compile a ground rover into a supported, symmetric physical assembly.

    The model may suggest custom trays, rails, brackets, and mounting plates, but
    rover topology is deterministic here.  This pass preserves selected part
    dimensions while enforcing the mechanical relationships that are broadly
    true for four-wheel indoor rovers: one motor and wheel per station, a common
    ground plane, motor brackets at their stations, supported service planes,
    non-overlapping electronics packaging, and sensors mounted to the datum rail
    that establishes their orientation.
    """
    if not parts:
        return parts

    architecture = _as_mapping(architecture)
    components = {
        str(item.get("id")): item for item in _as_list(architecture.get("components"))
        if isinstance(item, Mapping) and item.get("id")
    }
    materials = _material_lookup(architecture)

    def text(part: Mapping[str, Any]) -> str:
        # Model-authored occurrence IDs commonly encode direction as
        # ``front_right`` or ``rear-left``. Python regex word boundaries do not
        # split underscores, so those names were not recognized and the station
        # allocator silently reassigned otherwise well-labeled parts. Normalize
        # separators once for every rover semantic test so IDs, labels, and
        # metadata use the same directional vocabulary.
        return re.sub(r"[_-]+", " ", _architecture_identity_for_part(part, architecture))

    def canonical_dimensions(part: Mapping[str, Any], category: str) -> Dict[str, float] | None:
        for component_id in _unique_strings(part.get("source_component_ids")):
            component = components.get(component_id)
            if not component:
                continue
            material = materials.get(str(component.get("part_id") or ""), {})
            dimensions, source, _ = _component_dimensions(component, material, category)
            if source != "estimated":
                return dimensions
        return None

    def group_key(part: Mapping[str, Any], fallback: str) -> str:
        material_ids = _unique_strings(part.get("source_material_ids"))
        if material_ids:
            return f"material:{material_ids[0]}"
        component_ids = _unique_strings(part.get("source_component_ids"))
        if component_ids:
            component = components.get(component_ids[0], {})
            material_id = str(component.get("part_id") or "")
            if material_id:
                return f"material:{material_id}"
            return f"component:{component_ids[0]}"
        return fallback

    def normalized_motor_dimensions(part: Mapping[str, Any]) -> Dict[str, float]:
        source = canonical_dimensions(part, "motor") or _as_mapping(part.get("dimensions"))
        values = sorted([
            _positive(source.get("x"), 70.0),
            _positive(source.get("y"), 42.0),
            _positive(source.get("z"), 42.0),
        ])
        diameter = max(28.0, min(values[1], 110.0))
        length = max(diameter * 1.25, min(values[2], 180.0))
        return {"x": round(length, 3), "y": round(diameter, 3), "z": round(diameter, 3)}

    def normalized_wheel_dimensions(part: Mapping[str, Any]) -> Dict[str, float]:
        source = canonical_dimensions(part, "wheel") or _as_mapping(part.get("dimensions"))
        diameter = max(_positive(source.get("x"), 90.0), _positive(source.get("z"), 90.0))
        width = _positive(source.get("y"), max(10.0, diameter * 0.22))
        return {
            "x": round(max(45.0, min(diameter, 400.0)), 3),
            "y": round(max(8.0, min(width, 120.0)), 3),
            "z": round(max(45.0, min(diameter, 400.0)), 3),
        }

    station_order = ("front_left", "rear_left", "front_right", "rear_right")

    def explicit_station(part: Mapping[str, Any]) -> str:
        identity = text(part)
        metadata_station = str(_as_mapping(part.get("metadata")).get("rover_station") or "").lower()
        if metadata_station in station_order:
            return metadata_station
        front = bool(re.search(r"\b(?:front|forward)\b", identity))
        rear = bool(re.search(r"\b(?:rear|back)\b", identity))
        left = bool(re.search(r"\bleft\b", identity))
        right = bool(re.search(r"\bright\b", identity))
        if front and left:
            return "front_left"
        if rear and left:
            return "rear_left"
        if front and right:
            return "front_right"
        if rear and right:
            return "rear_right"
        metadata = _as_mapping(part.get("metadata"))
        instance_index = int(_finite(metadata.get("instance_index"), -1))
        quantity = int(_finite(metadata.get("quantity"), 1))
        if quantity > 1 and 0 <= instance_index < len(station_order):
            return station_order[instance_index]
        match = re.search(r"(?:wheel|motor|drive)[ _-]?(\d)(?:\b|_)", identity)
        if match:
            return {"1": "front_left", "2": "rear_left", "3": "front_right", "4": "rear_right"}.get(match.group(1), "")
        return ""

    def assign_stations(items: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        ordered_items = sorted(items, key=lambda item: str(item.get("id") or ""))
        assigned: Dict[str, Dict[str, Any]] = {}
        leftovers: List[Dict[str, Any]] = []
        if len(ordered_items) == 2:
            side_only: Dict[str, Dict[str, Any]] = {}
            for part in ordered_items:
                identity = text(part)
                station = explicit_station(part)
                if station:
                    assigned.setdefault(station, part)
                elif re.search(r"\bleft\b", identity) and "left" not in side_only:
                    side_only["left"] = part
                elif re.search(r"\bright\b", identity) and "right" not in side_only:
                    side_only["right"] = part
                else:
                    leftovers.append(part)
            if side_only:
                if side_only.get("left") is not None:
                    assigned.setdefault("front_left", side_only["left"])
                if side_only.get("right") is not None:
                    assigned.setdefault("front_right", side_only["right"])
            elif not assigned:
                return {"front_left": ordered_items[0], "front_right": ordered_items[1]}
        else:
            for part in ordered_items:
                station = explicit_station(part)
                if station and station not in assigned:
                    assigned[station] = part
                else:
                    leftovers.append(part)
        for station, part in zip((slot for slot in station_order if slot not in assigned), leftovers):
            assigned[station] = part
        return assigned

    def is_service_deck(part: Mapping[str, Any]) -> bool:
        identity = text(part)
        return bool(
            re.search(r"\b(?:electronics|electrical|battery|service|equipment|controller|power)\b", identity)
            and re.search(r"\b(?:deck|mounting plate|support plate|equipment plate|base plate)\b", identity)
        )

    def is_motor_mount(part: Mapping[str, Any]) -> bool:
        identity = text(part)
        return bool(
            part.get("category") in {"mount", "plate", "structure", "placeholder"}
            and re.search(r"\b(?:motor|gearbox|wheel)\b", identity)
            and re.search(r"\b(?:bracket|mount|guard|retainer)\b", identity)
        )

    def is_sensor_mount(part: Mapping[str, Any]) -> bool:
        identity = text(part)
        return bool(
            part.get("category") in {"mount", "plate", "structure", "placeholder"}
            and re.search(r"\b(?:sensor|camera|tof|lidar)\b", identity)
            and re.search(r"\b(?:rail|datum|bracket|mount|mast)\b", identity)
        )

    def rect_overlap(a: Mapping[str, float], b: Mapping[str, float], margin: float = 6.0) -> bool:
        return (
            abs(_finite(a.get("x")) - _finite(b.get("x")))
            < (_positive(a.get("width"), 1.0) + _positive(b.get("width"), 1.0)) / 2.0 + margin
            and abs(_finite(a.get("y")) - _finite(b.get("y")))
            < (_positive(a.get("depth"), 1.0) + _positive(b.get("depth"), 1.0)) / 2.0 + margin
        )

    existing_part_ids = {str(part.get("id") or "") for part in parts}

    def add_derived_part(
        part_id: str,
        name: str,
        category: str,
        primitive: str,
        dimensions: Mapping[str, float],
        *,
        source_component_ids: Sequence[str] = (),
        assumptions: Sequence[str] = (),
        metadata: Mapping[str, Any] | None = None,
    ) -> Dict[str, Any] | None:
        """Add a stable, visibly provisional mechanical interface when needed.

        These generated parts are derived assembly aids, not silent additions to the
        canonical BOM.  They let the viewport express a support, datum, bracket, or
        hub envelope while preserving the architecture gap as a verification item.
        """
        if part_id in existing_part_ids or len(parts) >= VIRTUAL_PROTOTYPE_MAX_PARTS:
            return next((item for item in parts if str(item.get("id") or "") == part_id), None)
        part = {
            "id": part_id,
            "source_node_ids": [],
            "source_component_ids": _unique_strings(source_component_ids),
            "source_material_ids": [],
            "name": name,
            "category": category,
            "primitive": primitive,
            "parent_id": "root_assembly",
            "transform_space": "world",
            "transform": {
                "position": {"x": 0.0, "y": 0.0, "z": _positive(dimensions.get("z"), 10.0) / 2.0},
                "rotation": {"x": 0.0, "y": 0.0, "z": 0.0},
                "scale": {"x": 1.0, "y": 1.0, "z": 1.0},
            },
            "dimensions": {axis: _positive(dimensions.get(axis), 10.0) for axis in ("x", "y", "z")},
            "estimated_mass_kg": None,
            "placement_mode": "system_template",
            "dimension_source": "derived_interface_envelope",
            "confidence": 0.62,
            "selectable": True,
            "visible": True,
            "requirement_ids": [],
            "assumptions": _unique_strings(assumptions, 8),
            "verification_status": "requires_review",
            "metadata": {
                "derived_interface": True,
                "excluded_from_canonical_bom": True,
                "render_detail": "high",
                **dict(metadata or {}),
            },
        }
        parts.append(part)
        existing_part_ids.add(part_id)
        return part

    structures = [part for part in parts if part.get("category") in {"structure", "enclosure", "plate", "mount"}]
    # Preserve the primary body across derive -> normalize -> relayout cycles.
    # Derived service decks often trace to the chassis component and can inherit
    # words such as "rover chassis" from canonical identity; they must never
    # replace the actual root structure or create a parent cycle.
    chassis = next((
        part for part in structures
        if _as_mapping(part.get("metadata")).get("visual_profile") == "rover_chassis"
        and not _as_mapping(part.get("metadata")).get("derived_interface")
    ), None)
    if chassis is None:
        chassis = next((
            part for part in structures
            if part.get("category") in {"structure", "enclosure"}
            and not _as_mapping(part.get("metadata")).get("derived_interface")
            and re.search(r"\b(?:rover )?(?:chassis|frame|platform)\b", text(part))
        ), None)
    if chassis is None:
        chassis = next((
            part for part in structures
            if not _as_mapping(part.get("metadata")).get("derived_interface")
            and re.search(r"\b(?:rover )?(?:chassis|frame|platform)\b", text(part))
            and not re.search(r"rail|bracket|mount", text(part))
        ), None)
    if chassis is None:
        chassis = next((
            part for part in structures
            if not _as_mapping(part.get("metadata")).get("derived_interface")
            and not re.search(r"rail|bracket|mount", text(part))
        ), structures[0] if structures else parts[0])

    service_decks = [part for part in structures if part is not chassis and is_service_deck(part)]
    motor_mounts = [part for part in parts if part is not chassis and is_motor_mount(part)]
    sensor_mounts = [part for part in parts if part is not chassis and is_sensor_mount(part)]
    claimed_structural_ids = {id(part) for part in [*service_decks, *motor_mounts, *sensor_mounts]}
    tray = next((
        part for part in structures
        if part is not chassis
        and id(part) not in claimed_structural_ids
        and _as_mapping(part.get("metadata")).get("visual_profile") != "payload_box"
        and not _as_mapping(part.get("metadata")).get("derived_interface")
        and re.search(r"\b(?:cargo|payload|delivery|load).*(?:tray|deck|enclosure|bin|tote|trunk)|\b(?:cargo tray|payload tray|delivery tray|cargo enclosure|payload enclosure)\b", text(part))
    ), None)

    chassis_dims = _as_mapping(chassis.get("dimensions"))
    raw_x = _positive(chassis_dims.get("x"), 600.0)
    raw_y = _positive(chassis_dims.get("y"), 450.0)
    frame_x = max(raw_x, raw_y, 520.0)
    frame_y = max(min(raw_x, raw_y), 340.0)
    frame_z = max(24.0, min(_positive(chassis_dims.get("z"), 40.0), 90.0))
    chassis["dimensions"] = {"x": frame_x, "y": frame_y, "z": frame_z}
    chassis["primitive"] = "rounded_box"
    chassis["parent_id"] = "root_assembly"
    chassis["transform_space"] = "world"
    chassis["placement_mode"] = "system_template"
    chassis["confidence"] = max(_confidence(chassis.get("confidence")), 0.82)
    chassis.setdefault("metadata", {}).update({
        "visual_profile": "rover_chassis",
        "render_detail": "high",
        "coordinate_convention": "+x forward, +y left, +z up",
    })
    _set_position(chassis, 0.0, 0.0, frame_z / 2.0)

    # A useful rover twin needs one explicit mounting plane even when the
    # architecture rolls the electronics bay into a monolithic chassis item.
    # Generate a provisional deck rather than allowing every board and power
    # component to be parented directly through the chassis volume.
    if not service_decks:
        derived_deck = add_derived_part(
            "prototype_derived_electronics_deck",
            "Provisional electronics service deck",
            "plate",
            "plate",
            {"x": frame_x * 0.96, "y": frame_y * 0.96, "z": 8.0},
            source_component_ids=_unique_strings(chassis.get("source_component_ids")),
            assumptions=[
                "Derived mounting-plane envelope; confirm deck material, fasteners, standoffs, and enclosure access before fabrication.",
            ],
            metadata={"visual_profile": "service_deck", "mounting_surface": True, "supported_by": chassis.get("id")},
        )
        if derived_deck is not None:
            service_decks.append(derived_deck)

    if tray is not None:
        tray_dims = _as_mapping(tray.get("dimensions"))
        tray_x = min(frame_x * 0.82, max(280.0, _positive(tray_dims.get("x"), frame_x * 0.68)))
        tray_y = min(frame_y * 0.82, max(210.0, _positive(tray_dims.get("y"), frame_y * 0.62)))
        tray_z = max(18.0, min(_positive(tray_dims.get("z"), 55.0), 120.0))
        tray["dimensions"] = {"x": tray_x, "y": tray_y, "z": tray_z}
        tray["primitive"] = "rounded_box"
        tray["placement_mode"] = "system_template"
        tray.setdefault("metadata", {}).update({"visual_profile": "cargo_tray", "render_detail": "high", "supported_by": chassis.get("id")})
        _set_parent_local(tray, str(chassis.get("id")), frame_x * 0.30, 0.0, frame_z / 2.0 + 18.0 + tray_z / 2.0)

    primary_deck = service_decks[0] if service_decks else None
    for index, deck in enumerate(service_decks):
        dims = _as_mapping(deck.get("dimensions"))
        deck_x = min(frame_x * 0.99, max(frame_x * 0.96, _positive(dims.get("x"), frame_x * 0.80)))
        deck_y = min(frame_y * 0.99, max(frame_y * 0.96, _positive(dims.get("y"), frame_y * 0.74)))
        deck_z = max(5.0, min(_positive(dims.get("z"), 8.0), 20.0))
        deck["dimensions"] = {"x": deck_x, "y": deck_y, "z": deck_z}
        deck["primitive"] = "plate"
        deck["placement_mode"] = "system_template"
        deck.setdefault("metadata", {}).update({
            "visual_profile": "service_deck",
            "render_detail": "high",
            "mounting_surface": True,
            "supported_by": chassis.get("id"),
        })
        _set_parent_local(deck, str(chassis.get("id")), 0.0, 0.0, frame_z / 2.0 + 6.0 + deck_z / 2.0 + index * (deck_z + 10.0))

    motors = [part for part in parts if part.get("category") == "motor"]
    wheels = [part for part in parts if part.get("category") == "wheel" and "caster" not in text(part)]
    motor_stations = assign_stations(motors)
    wheel_stations = assign_stations(wheels)

    motor_dimensions_by_group: Dict[str, Dict[str, float]] = {}
    for part in motors:
        key = group_key(part, "motor")
        motor_dimensions_by_group.setdefault(key, normalized_motor_dimensions(part))
        part["dimensions"] = deepcopy(motor_dimensions_by_group[key])
        part["primitive"] = "cylinder"
        part["placement_mode"] = "system_template"
        part.setdefault("metadata", {}).update({"visual_profile": "geared_drive_motor", "render_detail": "high"})

    wheel_dimensions_by_group: Dict[str, Dict[str, float]] = {}
    wheel_adjustment_by_group: Dict[str, Tuple[float, float] | None] = {}
    provisional_wheel_max = max(
        100.0,
        min(
            220.0,
            math.floor(min(frame_y * 0.52, frame_x * 0.36) / 5.0) * 5.0,
        ),
    )
    for part in wheels:
        key = group_key(part, "wheel")
        if key not in wheel_dimensions_by_group:
            proposed = normalized_wheel_dimensions(part)
            raw_diameter = max(_positive(proposed.get("x"), 90.0), _positive(proposed.get("z"), 90.0))
            if raw_diameter > provisional_wheel_max:
                width_ratio = _positive(proposed.get("y"), raw_diameter * 0.22) / raw_diameter
                bounded_width = max(18.0, min(provisional_wheel_max * max(0.16, min(width_ratio, 0.34)), 72.0))
                proposed = {
                    "x": round(provisional_wheel_max, 3),
                    "y": round(bounded_width, 3),
                    "z": round(provisional_wheel_max, 3),
                }
                wheel_adjustment_by_group[key] = (raw_diameter, provisional_wheel_max)
            else:
                wheel_adjustment_by_group[key] = None
            wheel_dimensions_by_group[key] = proposed
        part["dimensions"] = deepcopy(wheel_dimensions_by_group[key])
        part["primitive"] = "cylinder"
        part["placement_mode"] = "system_template"
        part.setdefault("metadata", {}).update({"visual_profile": "drive_wheel", "render_detail": "high"})
        adjustment = wheel_adjustment_by_group.get(key)
        if adjustment:
            raw_diameter, bounded_diameter = adjustment
            part["dimension_source"] = "provisional_packaging_bound"
            part["confidence"] = min(_confidence(part.get("confidence")), 0.62)
            part["verification_status"] = "requires_review"
            part.setdefault("metadata", {}).update({
                "architecture_wheel_diameter_mm": round(raw_diameter, 3),
                "preview_wheel_diameter_mm": round(bounded_diameter, 3),
                "dimension_sanity_adjusted": True,
            })
            part.setdefault("assumptions", []).append(
                f"The architecture stated a {raw_diameter:.0f} mm wheel without selected-part evidence; the preview bounds it to {bounded_diameter:.0f} mm so four stations fit the provisional chassis. Confirm the selected wheel and resize the chassis together."
            )

    front_x = frame_x * 0.34
    station_x = {"front_left": front_x, "front_right": front_x, "rear_left": -front_x, "rear_right": -front_x}
    station_side = {"front_left": 1, "rear_left": 1, "front_right": -1, "rear_right": -1}
    station_geometry: Dict[str, Dict[str, float]] = {}

    for station in station_order:
        motor = motor_stations.get(station)
        wheel = wheel_stations.get(station)
        if not motor and not wheel:
            continue
        side = station_side[station]
        x = station_x[station]
        wheel_dims = _as_mapping(wheel.get("dimensions")) if wheel else {"x": 90.0, "y": 18.0, "z": 90.0}
        wheel_radius = _positive(wheel_dims.get("z"), 90.0) / 2.0
        wheel_width = _positive(wheel_dims.get("y"), 18.0)
        motor_y = side * (frame_y / 2.0 - 30.0)
        motor_length = 70.0

        if motor:
            motor_dims = _as_mapping(motor.get("dimensions"))
            motor_length = _positive(motor_dims.get("x"), 85.0)
            motor_y = side * max(0.0, frame_y / 2.0 - motor_length * 0.42)
            motor_local_z = wheel_radius - frame_z / 2.0
            _set_parent_local(motor, str(chassis.get("id")), x, motor_y, motor_local_z, {"x": 0.0, "y": 0.0, "z": 90.0 * side})
            motor.setdefault("metadata", {}).update({
                "rover_station": station,
                "shaft_axis": "outboard_y",
                "shaft_axis_aligned_to_wheel": True,
                "supported_by": f"motor_mount:{station}",
            })

        if wheel:
            wheel_world_y = side * (frame_y / 2.0 + wheel_width / 2.0 + 8.0)
            if motor:
                motor_position = _as_mapping(_as_mapping(motor.get("transform")).get("position"))
                local_outboard = max(1.0, abs(wheel_world_y) - abs(_finite(motor_position.get("y"))))
                _set_parent_local(wheel, str(motor.get("id")), local_outboard, 0.0, 0.0, {"x": 0.0, "y": 0.0, "z": -90.0 * side})
            else:
                _set_parent_local(wheel, str(chassis.get("id")), x, wheel_world_y, wheel_radius - frame_z / 2.0)
            wheel.setdefault("metadata", {}).update({
                "rover_station": station,
                "ground_contact_z_mm": 0.0,
                "driven_load": True,
            })
        station_geometry[station] = {
            "x": x,
            "side": float(side),
            "motor_y": motor_y,
            "motor_length": motor_length,
            "wheel_radius": wheel_radius,
            "wheel_width": wheel_width,
        }

        # Represent the unresolved shaft-to-wheel interface instead of hiding it
        # inside an abstract parent joint.  The envelope is intentionally
        # provisional and remains excluded from the canonical BOM until a real
        # hub/coupler and retention method are selected.
        if motor and wheel:
            motor_component_ids = _unique_strings(motor.get("source_component_ids"))
            wheel_component_ids = _unique_strings(wheel.get("source_component_ids"))
            hub_depth = max(12.0, min(28.0, wheel_width * 0.85))
            hub_diameter = max(24.0, min(55.0, wheel_radius * 0.55))
            hub = add_derived_part(
                f"prototype_derived_wheel_hub_{station}",
                f"Provisional wheel hub — {station.replace('_', ' ')}",
                "connector",
                "cylinder",
                {"x": hub_diameter, "y": hub_depth, "z": hub_diameter},
                source_component_ids=[*motor_component_ids, *wheel_component_ids],
                assumptions=[
                    "Provisional torque-transfer envelope only; select a compatible 6 mm hub/coupler and positive shaft-retention method.",
                ],
                metadata={
                    "visual_profile": "wheel_hub",
                    "rover_station": station,
                    "mechanical_interface": "motor_shaft_to_wheel",
                    "shaft_retention_status": "unresolved",
                    "supported_by": motor.get("id"),
                },
            )
            if hub is not None:
                wheel_position = _as_mapping(_as_mapping(wheel.get("transform")).get("position"))
                hub_local_x = max(2.0, _finite(wheel_position.get("x")) - wheel_width / 2.0 - hub_depth / 2.0 + 2.0)
                _set_parent_local(
                    hub,
                    str(motor.get("id")),
                    hub_local_x,
                    0.0,
                    0.0,
                    {"x": 0.0, "y": 0.0, "z": -90.0 * side},
                )
                wheel.setdefault("metadata", {}).update({
                    "hub_part_id": hub.get("id"),
                    "shaft_retention_status": "unresolved",
                    "torque_transfer_interface_represented": True,
                })

    # Create one provisional chassis-reacted bracket at every occupied motor
    # station if the architecture did not provide explicit bracket components.
    explicit_bracket_stations = assign_stations(motor_mounts)
    for station, geometry in station_geometry.items():
        if station in explicit_bracket_stations:
            continue
        motor = motor_stations.get(station)
        source_component_ids = [
            *_unique_strings(chassis.get("source_component_ids")),
            *_unique_strings(motor.get("source_component_ids") if motor else []),
        ]
        bracket = add_derived_part(
            f"prototype_derived_motor_bracket_{station}",
            f"Provisional motor bracket — {station.replace('_', ' ')}",
            "mount",
            "plate",
            {"x": 90.0, "y": 10.0, "z": max(55.0, geometry["wheel_radius"] * 1.2)},
            source_component_ids=source_component_ids,
            assumptions=[
                "Derived load-reaction envelope; confirm motor-face bolt pattern, material, fasteners, wheel-load path, and guarded shaft clearance.",
            ],
            metadata={
                "visual_profile": "motor_bracket",
                "rover_station": station,
                "supports_motor_station": station,
                "supported_by": chassis.get("id"),
            },
        )
        if bracket is not None:
            motor_mounts.append(bracket)

    bracket_stations = assign_stations(motor_mounts)
    for station, bracket in bracket_stations.items():
        geometry = station_geometry.get(station)
        if not geometry:
            continue
        side = int(geometry["side"])
        source_dims = _as_mapping(bracket.get("dimensions"))
        bracket_thickness = max(6.0, min(_positive(source_dims.get("y"), 10.0), 18.0))
        bracket_x = max(55.0, min(_positive(source_dims.get("x"), 90.0), 150.0))
        bracket_z = max(55.0, min(_positive(source_dims.get("z"), geometry["wheel_radius"] * 1.2), geometry["wheel_radius"] * 1.6))
        bracket["dimensions"] = {"x": bracket_x, "y": bracket_thickness, "z": bracket_z}
        bracket["primitive"] = "plate"
        bracket["placement_mode"] = "system_template"
        bracket_y = side * max(0.0, abs(geometry["motor_y"]) - geometry["motor_length"] / 2.0 - bracket_thickness / 2.0 + 1.0)
        _set_parent_local(bracket, str(chassis.get("id")), geometry["x"], bracket_y, geometry["wheel_radius"] - frame_z / 2.0)
        bracket.setdefault("metadata", {}).update({
            "visual_profile": "motor_bracket",
            "render_detail": "high",
            "rover_station": station,
            "supports_motor_station": station,
            "supported_by": chassis.get("id"),
        })

    casters = [part for part in parts if part.get("category") == "caster"]
    caster_offsets = [frame_y * 0.30, -frame_y * 0.30]
    for index, part in enumerate(casters):
        dims = _as_mapping(part.get("dimensions"))
        diameter = max(55.0, min(max(_positive(dims.get("x"), 72.0), _positive(dims.get("z"), 72.0)), 110.0))
        width = max(24.0, min(_positive(dims.get("y"), 32.0), 60.0))
        part["dimensions"] = {"x": diameter, "y": width, "z": diameter}
        part["primitive"] = "cylinder"
        part["placement_mode"] = "system_template"
        part.setdefault("metadata", {}).update({"visual_profile": "swivel_caster", "render_detail": "high"})
        _set_parent_local(part, str(chassis.get("id")), frame_x * 0.40, caster_offsets[index % len(caster_offsets)], diameter / 2.0 - frame_z / 2.0)

    sensor_parts_for_mounts = [
        part for part in parts
        if part.get("category") == "sensor"
        and not re.search(r"\bimu\b|inertial|orientation sensor|remote-control receiver|radio receiver|elrs receiver", text(part))
    ]

    # Architecture models frequently aggregate a repeated array as one
    # ``quantity`` component named "front and side ToF sensors". Preserve the
    # repeated physical occurrences, but deterministically assign the final two
    # units to the left and right clearance datums instead of stacking the entire
    # array across the front rail. Explicitly named directions always win.
    sensor_role_overrides: Dict[int, str] = {}
    sensor_groups: Dict[str, List[Dict[str, Any]]] = {}
    for sensor in sensor_parts_for_mounts:
        sensor_groups.setdefault(group_key(sensor, f"sensor:{sensor.get('id')}"), []).append(sensor)
    for grouped_sensors in sensor_groups.values():
        ordered = sorted(
            grouped_sensors,
            key=lambda sensor: (
                int(_finite(_as_mapping(sensor.get("metadata")).get("instance_index"), 9999)),
                str(sensor.get("id") or ""),
            ),
        )
        group_identity = " ".join(text(sensor) for sensor in ordered)
        has_explicit_occurrences = any(
            re.search(r"\b(?:left|right)\b", text(sensor))
            and not re.search(r"\bfront and side\b|\bfront side\b", text(sensor))
            for sensor in ordered
        )
        if (
            len(ordered) >= 3
            and not has_explicit_occurrences
            and re.search(r"\b(?:front|forward)\b", group_identity)
            and re.search(r"\b(?:side|clearance)\b", group_identity)
        ):
            for sensor in ordered[:-2]:
                sensor_role_overrides[id(sensor)] = "front"
            sensor_role_overrides[id(ordered[-2])] = "side_left"
            sensor_role_overrides[id(ordered[-1])] = "side_right"

    def sensor_text(part: Mapping[str, Any]) -> str:
        role = sensor_role_overrides.get(id(part), "")
        base = re.sub(r"\bfront and side\b|\bfront side\b", "", text(part))
        side_base = re.sub(r"\b(?:front|forward)\b", "", base).strip()
        if role == "side_left":
            return f"{side_base} side clearance left"
        if role == "side_right":
            return f"{side_base} side clearance right"
        if role == "front":
            return f"{base} front"
        return text(part)

    sensor_identity = " ".join(sensor_text(part) for part in sensor_parts_for_mounts)
    needs_front_datum = bool(re.search(r"\b(?:front|forward|camera|vision|fiducial|route marker)\b", sensor_identity))
    needs_left_datum = bool(re.search(r"\bleft\b.*\b(?:side|clearance)\b|\b(?:side|clearance)\b.*\bleft\b", sensor_identity))
    needs_right_datum = bool(re.search(r"\bright\b.*\b(?:side|clearance)\b|\b(?:side|clearance)\b.*\bright\b", sensor_identity))

    front_rail = next((part for part in sensor_mounts if re.search(r"\b(?:front|forward)\b", sensor_text(part))), None)
    left_rail = next((part for part in sensor_mounts if re.search(r"\bleft\b", sensor_text(part)) and part is not front_rail), None)
    right_rail = next((part for part in sensor_mounts if re.search(r"\bright\b", sensor_text(part)) and part is not front_rail), None)

    if front_rail is None and needs_front_datum:
        front_rail = add_derived_part(
            "prototype_derived_front_sensor_rail",
            "Provisional front sensor datum rail",
            "mount",
            "plate",
            {"x": 10.0, "y": frame_y * 0.72, "z": 90.0},
            source_component_ids=_unique_strings(chassis.get("source_component_ids")),
            assumptions=[
                "Derived calibration datum; confirm rail stiffness, sensor apertures, vibration isolation, bumper clearance, and fasteners.",
            ],
            metadata={"visual_profile": "sensor_rail", "sensor_datum": "front", "supported_by": chassis.get("id")},
        )
        if front_rail is not None:
            sensor_mounts.append(front_rail)
    if left_rail is None and needs_left_datum:
        left_rail = add_derived_part(
            "prototype_derived_left_sensor_rail",
            "Provisional left sensor datum rail",
            "mount",
            "plate",
            {"x": frame_x * 0.34, "y": 10.0, "z": 80.0},
            source_component_ids=_unique_strings(chassis.get("source_component_ids")),
            assumptions=[
                "Derived calibration datum; confirm outboard clearance, stiffness, service access, and fasteners.",
            ],
            metadata={"visual_profile": "sensor_rail", "sensor_datum": "left", "supported_by": chassis.get("id")},
        )
        if left_rail is not None:
            sensor_mounts.append(left_rail)
    if right_rail is None and needs_right_datum:
        right_rail = add_derived_part(
            "prototype_derived_right_sensor_rail",
            "Provisional right sensor datum rail",
            "mount",
            "plate",
            {"x": frame_x * 0.34, "y": 10.0, "z": 80.0},
            source_component_ids=_unique_strings(chassis.get("source_component_ids")),
            assumptions=[
                "Derived calibration datum; confirm outboard clearance, stiffness, service access, and fasteners.",
            ],
            metadata={"visual_profile": "sensor_rail", "sensor_datum": "right", "supported_by": chassis.get("id")},
        )
        if right_rail is not None:
            sensor_mounts.append(right_rail)
    selected_sensor_mount_ids = {id(part) for part in (front_rail, left_rail, right_rail) if part is not None}
    generic_side_rails = [part for part in sensor_mounts if id(part) not in selected_sensor_mount_ids]
    if left_rail is None and generic_side_rails:
        left_rail = generic_side_rails.pop(0)
    if right_rail is None and generic_side_rails:
        right_rail = generic_side_rails.pop(0)

    def configure_front_rail(rail: Dict[str, Any]) -> None:
        dims = _as_mapping(rail.get("dimensions"))
        thickness = max(6.0, min(_positive(dims.get("x"), 10.0), 18.0))
        span = min(frame_y * 0.86, max(frame_y * 0.55, _positive(dims.get("y"), frame_y * 0.72)))
        height = max(45.0, min(_positive(dims.get("z"), 90.0), 150.0))
        rail["dimensions"] = {"x": thickness, "y": span, "z": height}
        rail["primitive"] = "plate"
        rail["placement_mode"] = "system_template"
        rail.setdefault("metadata", {}).update({
            "visual_profile": "sensor_rail",
            "render_detail": "high",
            "sensor_datum": "front",
            "supported_by": chassis.get("id"),
        })
        _set_parent_local(rail, str(chassis.get("id")), frame_x / 2.0 - thickness / 2.0, 0.0, frame_z / 2.0 + height / 2.0)

    def configure_side_rail(rail: Dict[str, Any], side: int) -> None:
        dims = _as_mapping(rail.get("dimensions"))
        length = min(frame_x * 0.64, max(frame_x * 0.28, _positive(dims.get("x"), frame_x * 0.34)))
        thickness = max(6.0, min(_positive(dims.get("y"), 10.0), 18.0))
        height = max(40.0, min(_positive(dims.get("z"), 80.0), 130.0))
        rail["dimensions"] = {"x": length, "y": thickness, "z": height}
        rail["primitive"] = "plate"
        rail["placement_mode"] = "system_template"
        rail.setdefault("metadata", {}).update({
            "visual_profile": "sensor_rail",
            "render_detail": "high",
            "sensor_datum": "left" if side > 0 else "right",
            "supported_by": chassis.get("id"),
        })
        _set_parent_local(rail, str(chassis.get("id")), frame_x * 0.16, side * (frame_y / 2.0 - thickness / 2.0), frame_z / 2.0 + height / 2.0)

    if front_rail:
        configure_front_rail(front_rail)
    if left_rail:
        configure_side_rail(left_rail, 1)
    if right_rail:
        configure_side_rail(right_rail, -1)

    sensors = [part for part in parts if part.get("category") == "sensor"]
    externally_placed_sensor_ids = set()
    generic_front_index = 0

    # Reserve distinct lateral stations for every forward obstacle sensor.
    # This handles two-sensor left/right pairs as well as center + corner or
    # larger arrays without depending on the model to provide coordinates.
    front_obstacle_sensors: List[Dict[str, Any]] = []
    for sensor in sensors:
        identity = sensor_text(sensor)
        if re.search(r"\bimu\b|inertial|orientation sensor|remote-control receiver|radio receiver|elrs receiver", identity):
            continue
        is_side = bool(
            re.search(r"\b(?:side|clearance)\b", identity)
            and re.search(r"\b(?:left|right)\b", identity)
            and not re.search(r"\b(?:front|forward)\b", identity)
        )
        is_camera = bool(re.search(r"camera|vision|route marker|fiducial", identity))
        if not is_side and not is_camera:
            front_obstacle_sensors.append(sensor)

    def front_sensor_rank(sensor: Mapping[str, Any]) -> Tuple[int, str]:
        identity = sensor_text(sensor)
        if re.search(r"\bleft\b", identity):
            return (0, str(sensor.get("id") or ""))
        if re.search(r"\bcenter|centre|middle\b", identity):
            return (1, str(sensor.get("id") or ""))
        if re.search(r"\bright\b", identity):
            return (3, str(sensor.get("id") or ""))
        return (2, str(sensor.get("id") or ""))

    ordered_front_sensors = sorted(front_obstacle_sensors, key=front_sensor_rank)
    front_sensor_offsets: Dict[int, float] = {}
    if ordered_front_sensors:
        rail_span = _positive(_as_mapping(front_rail.get("dimensions")).get("y"), frame_y * 0.72) if front_rail else frame_y * 0.72
        max_sensor_span = max(
            max(
                _positive(_as_mapping(sensor.get("dimensions")).get("y"), 35.0),
                _positive(_as_mapping(sensor.get("dimensions")).get("z"), 28.0),
            )
            for sensor in ordered_front_sensors
        )
        usable_half_span = max(0.0, rail_span / 2.0 - max_sensor_span / 2.0 - 8.0)
        count = len(ordered_front_sensors)
        for index, sensor in enumerate(ordered_front_sensors):
            if count == 1:
                offset = 0.0
            else:
                offset = usable_half_span - (2.0 * usable_half_span * index / (count - 1))
            front_sensor_offsets[id(sensor)] = offset

    for part in sorted(sensors, key=lambda item: text(item)):
        identity = sensor_text(part)
        if re.search(r"\bimu\b|inertial|orientation sensor|remote-control receiver|radio receiver|elrs receiver", identity):
            continue
        dims = _as_mapping(part.get("dimensions"))
        part["dimensions"] = {
            "x": max(12.0, min(_positive(dims.get("x"), 45.0), 120.0)),
            "y": max(12.0, min(_positive(dims.get("y"), 35.0), 100.0)),
            "z": max(8.0, min(_positive(dims.get("z"), 28.0), 90.0)),
        }
        part["placement_mode"] = "system_template"
        part.setdefault("metadata", {}).update({"visual_profile": "forward_sensor", "render_detail": "high"})
        inferred_array_role = sensor_role_overrides.get(id(part))
        if inferred_array_role:
            part["metadata"]["inferred_array_role"] = inferred_array_role
        is_side_left = bool(re.search(r"\bleft\b", identity) and re.search(r"\b(?:side|clearance)\b", identity) and not re.search(r"\b(?:front|forward)\b", identity))
        is_side_right = bool(re.search(r"\bright\b", identity) and re.search(r"\b(?:side|clearance)\b", identity) and not re.search(r"\b(?:front|forward)\b", identity))
        is_camera = bool(re.search(r"camera|vision|route marker|fiducial", identity))
        if is_side_left and left_rail:
            rail_dims = _as_mapping(left_rail.get("dimensions"))
            _set_parent_local(part, str(left_rail.get("id")), 0.0, rail_dims["y"] / 2.0 + part["dimensions"]["x"] / 2.0 + 2.0, 0.0, {"x": 0.0, "y": 0.0, "z": 90.0})
            part["metadata"].update({"sensing_direction": "left_outboard", "supported_by": left_rail.get("id")})
        elif is_side_right and right_rail:
            rail_dims = _as_mapping(right_rail.get("dimensions"))
            _set_parent_local(part, str(right_rail.get("id")), 0.0, -rail_dims["y"] / 2.0 - part["dimensions"]["x"] / 2.0 - 2.0, 0.0, {"x": 0.0, "y": 0.0, "z": -90.0})
            part["metadata"].update({"sensing_direction": "right_outboard", "supported_by": right_rail.get("id")})
        elif front_rail:
            rail_dims = _as_mapping(front_rail.get("dimensions"))
            if is_camera:
                offset_y = 0.0
                offset_z = min(rail_dims["z"] * 0.28, rail_dims["z"] / 2.0 - part["dimensions"]["z"] / 2.0 - 4.0)
                direction = "forward_markers"
            else:
                offset_y = front_sensor_offsets.get(id(part), 0.0)
                generic_front_index += 1
                offset_z = -rail_dims["z"] * 0.18
                direction = "forward_obstacles"
            _set_parent_local(part, str(front_rail.get("id")), rail_dims["x"] / 2.0 + part["dimensions"]["x"] / 2.0 + 2.0, offset_y, offset_z)
            part["metadata"].update({"sensing_direction": direction, "supported_by": front_rail.get("id")})
        else:
            px = frame_x / 2.0 - part["dimensions"]["x"] / 2.0
            py = 0.0
            pz = frame_z / 2.0 + 45.0 + part["dimensions"]["z"] / 2.0
            rotation = {"x": 0.0, "y": 0.0, "z": 0.0}
            if is_side_left:
                px, py, rotation["z"] = frame_x * 0.16, frame_y / 2.0 + part["dimensions"]["x"] / 2.0, 90.0
                part["metadata"]["sensing_direction"] = "left_outboard"
            elif is_side_right:
                px, py, rotation["z"] = frame_x * 0.16, -frame_y / 2.0 - part["dimensions"]["x"] / 2.0, -90.0
                part["metadata"]["sensing_direction"] = "right_outboard"
            elif is_camera:
                # Reserve the centerline/high datum for fiducial vision.
                py = 0.0
                pz += max(20.0, part["dimensions"]["z"] * 0.75)
                part["metadata"]["sensing_direction"] = "forward_markers"
            else:
                py = front_sensor_offsets.get(id(part), 0.0)
                generic_front_index += 1
                part["metadata"]["sensing_direction"] = "forward_obstacles"
            _set_parent_local(part, str(chassis.get("id")), px, py, pz, rotation)
        externally_placed_sensor_ids.add(id(part))

    batteries = [part for part in parts if part.get("category") == "battery"]
    support_parent = primary_deck or chassis
    support_dims = _as_mapping(support_parent.get("dimensions"))
    support_x = _positive(support_dims.get("x"), frame_x * 0.8)
    support_y = _positive(support_dims.get("y"), frame_y * 0.75)
    support_z = _positive(support_dims.get("z"), frame_z)
    reserved_rectangles: List[Dict[str, float]] = []
    for index, part in enumerate(batteries):
        dims = canonical_dimensions(part, "battery") or _as_mapping(part.get("dimensions"))
        part["dimensions"] = {
            "x": max(80.0, min(_positive(dims.get("x"), 220.0), support_x * 0.55)),
            "y": max(60.0, min(_positive(dims.get("y"), 140.0), support_y * 0.72)),
            "z": max(40.0, min(_positive(dims.get("z"), 100.0), 260.0)),
        }
        part["placement_mode"] = "system_template"
        part.setdefault("metadata", {}).update({
            "visual_profile": "traction_battery",
            "render_detail": "high",
            "restrained_low_center_mount": True,
            "supported_by": support_parent.get("id"),
            "service_access": "removable_from_top_or_side",
        })
        battery_x = max(
            -support_x / 2.0 + 10.0 + part["dimensions"]["x"] / 2.0,
            -support_x * 0.30 + index * (part["dimensions"]["x"] * 0.22),
        )
        battery_y = 0.0
        _set_parent_local(part, str(support_parent.get("id")), battery_x, battery_y, support_z / 2.0 + 4.0 + part["dimensions"]["z"] / 2.0)
        reserved_rectangles.append({"x": battery_x, "y": battery_y, "width": part["dimensions"]["x"], "depth": part["dimensions"]["y"], "part_id": str(part.get("id"))})

    # A carried payload is a physical load, not an electronics module.  Treat it
    # as a retained item on a dedicated tray for every rover architecture,
    # regardless of whether the architecture used the words "external
    # interface", "connector", or "payload component".  This prevents a 20 lb
    # package from becoming a tiny generic block on the circuit deck.
    payload_parts = [
        part for part in parts
        if not _as_mapping(part.get("metadata")).get("derived_interface")
        and _as_mapping(part.get("metadata")).get("visual_profile") not in {"cargo_tray", "payload_tray"}
        and part.get("category") not in {"structure", "plate", "mount"}
        and (
            _as_mapping(part.get("metadata")).get("visual_profile") == "payload_box"
            or re.search(r"\b(?:payload|cargo|delivery package|carried load)\b", _part_identity(part))
        )
        and part is not chassis
    ]
    if payload_parts and tray is None:
        tray = add_derived_part(
            "prototype_derived_payload_tray",
            "Provisional retained payload tray",
            "plate",
            "plate",
            {
                "x": max(190.0, min(frame_x * 0.38, 280.0)),
                "y": max(190.0, min(frame_y * 0.72, 300.0)),
                "z": 24.0,
            },
            source_component_ids=_unique_strings(chassis.get("source_component_ids")),
            assumptions=[
                "A separate retained payload tray was derived because the architecture specified a carried load but did not provide a buildable tray envelope or retention drawing.",
            ],
            metadata={
                "visual_profile": "cargo_tray",
                "mounting_surface": True,
                "service_zone": "payload",
                "supported_by": chassis.get("id"),
                "positive_retention_required": True,
            },
        )
        if tray is not None:
            tray_dims = _as_mapping(tray.get("dimensions"))
            _set_parent_local(
                tray,
                str(chassis.get("id")),
                frame_x * 0.31,
                0.0,
                frame_z / 2.0 + 18.0 + _positive(tray_dims.get("z"), 24.0) / 2.0,
            )

    payload_support = tray or chassis
    payload_support_dims = _as_mapping(payload_support.get("dimensions"))
    for index, part in enumerate(payload_parts):
        dims = _as_mapping(part.get("dimensions"))
        support_width = _positive(payload_support_dims.get("x"), frame_x * 0.36)
        support_depth = _positive(payload_support_dims.get("y"), frame_y * 0.68)
        part["dimensions"] = {
            "x": max(90.0, min(_positive(dims.get("x"), support_width * 0.72), support_width * 0.78)),
            "y": max(90.0, min(_positive(dims.get("y"), support_depth * 0.72), support_depth * 0.78)),
            "z": max(70.0, min(_positive(dims.get("z"), 150.0), 260.0)),
        }
        part["category"] = "enclosure"
        part["primitive"] = "rounded_box"
        part["placement_mode"] = "system_template"
        part.setdefault("metadata", {}).update({
            "visual_profile": "payload_box",
            "render_detail": "high",
            "supported_by": payload_support.get("id"),
            "service_zone": "payload",
            "positive_retention_required": True,
            "reference_face": "tray_floor",
            "separated_from_power_electronics": True,
        })
        part.setdefault("assumptions", []).append(
            "Payload outline is a retained-load envelope because package dimensions and center of mass were not supplied."
        )
        offset_y = (index - (len(payload_parts) - 1) / 2.0) * min(110.0, part["dimensions"]["y"] * 0.58)
        _set_parent_local(
            part,
            str(payload_support.get("id")),
            0.0,
            offset_y,
            _positive(payload_support_dims.get("z"), 24.0) / 2.0 + 5.0 + part["dimensions"]["z"] / 2.0,
        )

    excluded_ids = {id(item) for item in (chassis, tray, primary_deck) if item is not None}
    mechanical_interface_parts = [
        part for part in parts
        if _as_mapping(part.get("metadata")).get("mechanical_interface")
        or _as_mapping(part.get("metadata")).get("visual_profile") == "wheel_hub"
    ]
    excluded_ids |= {id(item) for item in [*service_decks, *motors, *wheels, *casters, *batteries, *payload_parts, *motor_mounts, *sensor_mounts, *mechanical_interface_parts]}
    excluded_ids |= externally_placed_sensor_ids
    electronics = [part for part in parts if id(part) not in excluded_ids and part.get("category") not in {"external", "ground_equipment"}]

    def is_true_emergency_stop(part: Mapping[str, Any]) -> bool:
        identity = _canonical_identity_for_part(part, architecture)
        return bool(
            re.search(r"emergency[- ]?stop|\be[- ]?stop\b|mushroom", identity)
            and not re.search(r"contactor|relay|coil|motor power", identity)
        )

    emergency_stops = [part for part in electronics if is_true_emergency_stop(part)]
    for part in emergency_stops:
        electronics.remove(part)
        dims = _as_mapping(part.get("dimensions"))
        part["dimensions"] = {
            "x": max(34.0, min(_positive(dims.get("x"), 45.0), 75.0)),
            "y": max(34.0, min(_positive(dims.get("y"), 45.0), 75.0)),
            "z": max(38.0, min(_positive(dims.get("z"), 55.0), 100.0)),
        }
        part["placement_mode"] = "system_template"
        part.setdefault("metadata", {}).update({
            "visual_profile": "emergency_stop",
            "render_detail": "high",
            "service_access": "externally_accessible",
            "supported_by": chassis.get("id"),
        })
        # Put the actuator outside the electronics packing footprint on a
        # chassis side face.  It remains visible and reachable even when the
        # internal deck is densely populated.
        _set_parent_local(
            part,
            str(chassis.get("id")),
            0.0,
            frame_y / 2.0 + part["dimensions"]["y"] / 2.0 + 8.0,
            frame_z / 2.0 + part["dimensions"]["z"] / 2.0 + 8.0,
        )

    def electronics_priority(part: Mapping[str, Any]) -> Tuple[int, float, str]:
        identity = text(part)
        dims = _as_mapping(part.get("dimensions"))
        area = _positive(dims.get("x"), 40.0) * _positive(dims.get("y"), 30.0)
        if re.search(r"motor driver|traction driver|dual motor driver", identity):
            priority = 0
        else:
            # After the mirrored traction drivers, pack by footprint rather
            # than by electrical category.  This prevents small power modules
            # from consuming the only location that can accept a larger
            # controller or distribution block.
            priority = 1
        return priority, -area, str(part.get("id") or "")

    def is_logic_service_part(part: Mapping[str, Any]) -> bool:
        """Separate low-voltage compute from high-current power packaging.

        A single flat deck is visually simple but becomes physically implausible
        once a rover carries a battery, two motor drivers, protection hardware,
        a companion computer, and a controller.  Keeping logic on a raised
        service plane both improves serviceability and gives the packer enough
        deterministic area without silently overlapping modules.
        """
        identity = _canonical_identity_for_part(part, architecture)
        if re.search(r"motor driver|traction driver|contactor|main fuse|distribution|power regulator|\bbuck\b", identity):
            return False
        return bool(
            part.get("category") in {"board", "sensor", "communication"}
            or re.search(
                r"\b(?:controller|stm32|raspberry|companion computer|computer|imu|inertial|i2c|"
                r"multiplexer|level interface|encoder interface|start button|arm button|human input)\b",
                identity,
            )
        )

    logic_electronics = [part for part in electronics if is_logic_service_part(part)]
    power_electronics = [part for part in electronics if part not in logic_electronics]
    logic_deck: Dict[str, Any] | None = None
    if len(logic_electronics) >= 2:
        logic_deck = add_derived_part(
            "prototype_derived_logic_service_deck",
            "Provisional low-voltage logic service deck",
            "plate",
            "plate",
            {
                "x": max(220.0, min(frame_x * 0.58, 340.0)),
                "y": max(150.0, min(frame_y * 0.52, 220.0)),
                "z": 6.0,
            },
            source_component_ids=_unique_strings(chassis.get("source_component_ids")),
            assumptions=[
                "Derived raised logic plane separates low-voltage compute and sensing interfaces from the traction-power service plane; confirm standoffs, cover clearance, and payload access.",
            ],
            metadata={
                "visual_profile": "service_deck",
                "mounting_surface": True,
                "service_zone": "low_voltage_logic",
                "supported_by": chassis.get("id"),
            },
        )
        if logic_deck is not None:
            logic_dims = _as_mapping(logic_deck.get("dimensions"))
            max_power_height = max(
                [_positive(_as_mapping(part.get("dimensions")).get("z"), 28.0) for part in [*batteries, *power_electronics]]
                or [45.0]
            )
            support_local_z = _finite(
                _as_mapping(_as_mapping(support_parent.get("transform")).get("position")).get("z"),
                frame_z / 2.0 + 6.0 + support_z / 2.0,
            )
            logic_z = (
                support_local_z
                + support_z / 2.0
                + 6.0
                + max_power_height
                + 18.0
                + _positive(logic_dims.get("z"), 6.0) / 2.0
            )
            # Keep the raised logic plane over the rear/traction bay so the
            # payload tray remains unobstructed and serviceable from above.
            _set_parent_local(logic_deck, str(chassis.get("id")), -frame_x * 0.18, 0.0, logic_z)
            service_decks.append(logic_deck)

    deck_margin = 10.0
    candidate_step = 5.0
    overflow_layer = 0

    def pack_service_parts(
        items: Sequence[Dict[str, Any]],
        deck: Dict[str, Any],
        initial_rectangles: Sequence[Mapping[str, float]],
        *,
        service_zone: str,
    ) -> None:
        nonlocal overflow_layer
        deck_dims = _as_mapping(deck.get("dimensions"))
        deck_x = _positive(deck_dims.get("x"), support_x)
        deck_y = _positive(deck_dims.get("y"), support_y)
        deck_z = _positive(deck_dims.get("z"), 8.0)
        placed_rectangles: List[Dict[str, float]] = [dict(item) for item in initial_rectangles]

        for part in sorted(items, key=electronics_priority):
            dims = _as_mapping(part.get("dimensions"))
            category = str(part.get("category") or "")
            if category in {"board", "controller", "computer", "driver", "connector", "power", "sensor", "communication", "safety", "placeholder"}:
                part["dimensions"] = {
                    "x": max(24.0, min(_positive(dims.get("x"), 82.0), deck_x * 0.46)),
                    "y": max(18.0, min(_positive(dims.get("y"), 55.0), deck_y * 0.46)),
                    "z": max(6.0, min(_positive(dims.get("z"), 28.0), 90.0)),
                }
            identity = text(part)
            if re.search(r"\bimu\b|inertial|orientation", identity):
                preferred = {"x": 0.0, "y": 0.0}
            elif re.search(r"\bleft\b.*driver|driver.*\bleft\b", identity):
                preferred = {"x": deck_x * 0.34, "y": deck_y * 0.24}
            elif re.search(r"\bright\b.*driver|driver.*\bright\b", identity):
                preferred = {"x": deck_x * 0.34, "y": -deck_y * 0.24}
            elif re.search(r"contactor|fuse|distribution|buck|converter|power", identity):
                preferred = {"x": -deck_x * 0.02, "y": deck_y * (0.28 if len(placed_rectangles) % 2 else -0.28)}
            else:
                preferred = {"x": deck_x * 0.18, "y": 0.0}

            width = part["dimensions"]["x"]
            depth = part["dimensions"]["y"]
            min_x = -deck_x / 2.0 + deck_margin + width / 2.0
            max_x = deck_x / 2.0 - deck_margin - width / 2.0
            min_y = -deck_y / 2.0 + deck_margin + depth / 2.0
            max_y = deck_y / 2.0 - deck_margin - depth / 2.0
            candidates: List[Tuple[float, float, float]] = []
            x = min_x
            while x <= max_x + 0.001:
                y = min_y
                while y <= max_y + 0.001:
                    rect = {"x": x, "y": y, "width": width, "depth": depth}
                    if not any(rect_overlap(rect, placed, 3.0) for placed in placed_rectangles):
                        score = math.hypot(x - preferred["x"], y - preferred["y"])
                        candidates.append((score, x, y))
                    y += candidate_step
                x += candidate_step

            active_deck = deck
            active_deck_z = deck_z
            if candidates:
                _, px, py = min(candidates, key=lambda item: (item[0], abs(item[1]), abs(item[2])))
                part["placement_mode"] = "system_template"
                placed_rectangles.append({"x": px, "y": py, "width": width, "depth": depth, "part_id": str(part.get("id"))})
            else:
                # Never fall back to stacking two solids through one another.
                # Create a small, clearly provisional riser plane for the
                # overflow part.  This preserves traceability and renderability
                # while honestly surfacing that final packaging must be closed.
                overflow_layer += 1
                overflow_id = _clean_id(
                    f"prototype_derived_service_riser_{part.get('id')}",
                    f"prototype_derived_service_riser_{overflow_layer}",
                )
                active_deck = add_derived_part(
                    overflow_id,
                    f"Provisional service riser for {part.get('name')}",
                    "plate",
                    "plate",
                    {"x": width + 28.0, "y": depth + 28.0, "z": 6.0},
                    source_component_ids=_unique_strings(part.get("source_component_ids")),
                    assumptions=[
                        "Dedicated provisional riser was added because the current service plane had no collision-free footprint; repartition the enclosure before fabrication.",
                    ],
                    metadata={
                        "visual_profile": "service_deck",
                        "mounting_surface": True,
                        "service_zone": f"{service_zone}_overflow",
                        "supported_by": chassis.get("id"),
                    },
                ) or deck
                riser_dims = _as_mapping(active_deck.get("dimensions"))
                active_deck_z = _positive(riser_dims.get("z"), 6.0)
                support_local_z = _finite(
                    _as_mapping(_as_mapping(support_parent.get("transform")).get("position")).get("z"),
                    frame_z / 2.0 + support_z / 2.0,
                )
                occupied_height = max(
                    [_positive(_as_mapping(item.get("dimensions")).get("z"), 30.0) for item in [*batteries, *payload_parts]]
                    or [80.0]
                )
                base_top = support_local_z + support_z / 2.0 + 6.0 + occupied_height
                riser_height = base_top + 18.0 + active_deck_z / 2.0 + (overflow_layer - 1) * 110.0
                _set_parent_local(
                    active_deck,
                    str(chassis.get("id")),
                    frame_x * 0.36,
                    frame_y * (0.18 if overflow_layer % 2 else -0.18),
                    riser_height,
                )
                if active_deck not in service_decks:
                    service_decks.append(active_deck)
                px = py = 0.0
                part["placement_mode"] = "system_template"
                part.setdefault("assumptions", []).append(
                    "Placed on a provisional dedicated service riser because the base mounting plane was full."
                )

            classification_identity = _canonical_identity_for_part(part, architecture)
            profile = (
                "controller_board"
                if re.search(r"\b(?:controller|stm32|raspberry|computer|imu|watchdog)\b", classification_identity)
                else "motor_driver"
                if re.search(r"\b(?:dual|traction|left|right)?[ -]*(?:motor|drive)[ -]+driver\b|\bmotor driver\b", classification_identity)
                else "power_module"
            )
            part.setdefault("metadata", {}).update({
                "visual_profile": profile,
                "render_detail": "high",
                "service_plane": service_zone,
                "supported_by": active_deck.get("id"),
                "standoff_height_mm": 6.0,
            })
            _set_parent_local(
                part,
                str(active_deck.get("id")),
                px,
                py,
                active_deck_z / 2.0 + 6.0 + part["dimensions"]["z"] / 2.0,
            )

    pack_service_parts(power_electronics, support_parent, reserved_rectangles, service_zone="traction_power")
    if logic_electronics:
        pack_service_parts(
            logic_electronics,
            logic_deck or support_parent,
            [] if logic_deck is not None else reserved_rectangles,
            service_zone="low_voltage_logic" if logic_deck is not None else "electronics_deck",
        )

    # Any remaining custom structures should stay attached to the chassis rather
    # than being misclassified as electronics modules.
    claimed_ids = {
        id(item)
        for item in [chassis, tray, *payload_parts, *service_decks, *motor_mounts, *sensor_mounts]
        if item is not None
    }
    leftovers = [part for part in structures if id(part) not in claimed_ids]
    for index, part in enumerate(leftovers):
        dims = _as_mapping(part.get("dimensions"))
        part["dimensions"] = {
            "x": max(30.0, min(_positive(dims.get("x"), 80.0), frame_x * 0.32)),
            "y": max(8.0, min(_positive(dims.get("y"), 20.0), frame_y * 0.25)),
            "z": max(20.0, min(_positive(dims.get("z"), 50.0), 140.0)),
        }
        part["primitive"] = "plate"
        part["placement_mode"] = "system_template"
        part.setdefault("metadata", {}).update({"visual_profile": "structural_mount", "supported_by": chassis.get("id")})
        _set_parent_local(part, str(chassis.get("id")), -frame_x * 0.35 + index * 45.0, 0.0, frame_z / 2.0 + part["dimensions"]["z"] / 2.0)

    return sorted(parts, key=lambda item: str(item.get("id") or ""))

def _layout_parts(parts: List[Dict[str, Any]], architecture: Mapping[str, Any] | None = None) -> List[Dict[str, Any]]:
    """Stable generalized placement with simple collision avoidance."""
    if not parts:
        return parts
    if _looks_like_multirotor(parts):
        return _layout_multirotor_parts(parts, architecture)
    if _looks_like_rover(parts, architecture):
        return _layout_rover_parts(parts, architecture)
    priority = {"structure": 0, "enclosure": 1, "plate": 1, "battery": 2, "motor": 3, "wheel": 4, "board": 5, "power": 5, "sensor": 6, "connector": 7, "actuator": 7, "placeholder": 8}
    ordered = sorted(parts, key=lambda item: (priority.get(item.get("category"), 9), item.get("id", "")))
    body = next((item for item in ordered if item.get("category") in {"structure", "enclosure"}), None)
    if body is None:
        body = ordered[0]
    body_dims = _as_mapping(body.get("dimensions"))
    body_x = _positive(body_dims.get("x"), 240.0)
    body_y = _positive(body_dims.get("y"), 160.0)
    body_z = _positive(body_dims.get("z"), 45.0)
    _set_position(body, 0.0, 0.0, body_z / 2.0)
    body["placement_mode"] = "primary_body"
    body["confidence"] = max(_confidence(body.get("confidence")), 0.65)

    counters: Dict[str, int] = {}
    placed: List[Dict[str, Any]] = [body]
    for part in ordered:
        if part is body:
            continue
        category = str(part.get("category") or "placeholder")
        index = counters.get(category, 0)
        counters[category] = index + 1
        dims = _as_mapping(part.get("dimensions"))
        dx = _positive(dims.get("x"), 50.0)
        dy = _positive(dims.get("y"), 40.0)
        dz = _positive(dims.get("z"), 30.0)
        x = y = 0.0
        z = body_z + dz / 2.0 + 8.0
        rotation = {"x": 0.0, "y": 0.0, "z": 0.0}
        if category == "wheel":
            side = -1 if index % 2 == 0 else 1
            row = index // 2
            x = side * (body_x / 2.0 + dy / 2.0 + 5.0)
            y = (row - max(0, (counters.get(category, 1) - 1) / 4.0)) * min(body_y * 0.42, 95.0)
            z = max(dz / 2.0, body_z * 0.45)
            rotation = {"x": 90.0, "y": 0.0, "z": 0.0}
        elif category == "motor":
            side = -1 if index % 2 == 0 else 1
            row = index // 2
            x = side * max(25.0, body_x / 2.0 - dx / 2.0 - 12.0)
            y = (row - 0.5) * min(body_y * 0.35, 75.0)
            z = body_z + dz / 2.0 + 4.0
            rotation = {"x": 0.0, "y": 90.0, "z": 0.0}
        elif category == "battery":
            x = -body_x * 0.18 + (index % 2) * (dx + 12.0)
            y = body_y * 0.08
            z = body_z + dz / 2.0 + 6.0
        elif category in {"board", "power", "connector"}:
            columns = 3
            col = index % columns
            row = index // columns
            x = (col - 1) * min(90.0, body_x / 3.2)
            y = -body_y * 0.18 + row * 65.0
            z = body_z + dz / 2.0 + 12.0
        elif category == "sensor":
            col = index % 3
            row = index // 3
            x = (col - 1) * min(95.0, body_x / 3.0)
            y = body_y / 2.0 - dy / 2.0 - 8.0 - row * (dy + 10.0)
            z = body_z + dz / 2.0 + 28.0
        elif category in {"structure", "enclosure", "plate"}:
            x = 0.0
            y = 0.0
            z = body_z + dz / 2.0 + 14.0 + index * 8.0
        else:
            ring = index // 8 + 1
            angle = (index % 8) * math.pi / 4.0
            x = math.cos(angle) * (body_x / 2.0 + 45.0 * ring)
            y = math.sin(angle) * (body_y / 2.0 + 35.0 * ring)
            z = max(dz / 2.0, body_z + dz / 2.0)
        _set_position(part, x, y, z, rotation)

        # Shift deterministically along Y until obvious collisions are reduced.
        attempts = 0
        while any(_overlap_xy(part, other) for other in placed) and attempts < 8:
            y += dy + 12.0
            if y > body_y / 2.0 + 180.0:
                y = -body_y / 2.0 - 70.0
                x += dx + 16.0
            _set_position(part, x, y, z, rotation)
            attempts += 1
        if attempts >= 8 and any(_overlap_xy(part, other) for other in placed):
            part["placement_mode"] = "unresolved"
            part["assumptions"] = _unique_strings([*part.get("assumptions", []), "Automatic placement could not fully resolve overlap."], 8)
        placed.append(part)
    return sorted(ordered, key=lambda item: item.get("id", ""))


def _functional_regions(architecture: Mapping[str, Any], parts: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    system_map = _as_mapping(architecture.get("system_map"))
    body = next((part for part in parts if part.get("placement_mode") == "primary_body"), parts[0] if parts else None)
    body_dims = _as_mapping(body.get("dimensions")) if body else {"x": 240, "y": 160, "z": 60}
    regions: List[Dict[str, Any]] = []
    for node in _as_list(system_map.get("nodes")):
        if not isinstance(node, Mapping):
            continue
        text = _text(node.get("label"), node.get("summary"), node.get("kind"), node.get("specifications"))
        region_type = ""
        if any(term in text for term in ("payload", "cargo", "storage")):
            region_type = "payload_area"
        elif any(term in text for term in ("sense", "sensor", "obstacle", "scan", "camera")):
            region_type = "sensing_volume"
        elif any(term in text for term in ("working area", "working envelope", "workspace")):
            region_type = "working_envelope"
        elif any(term in text for term in ("service", "maintenance", "access")):
            region_type = "service_access"
        elif any(term in text for term in ("user interaction", "operator", "control panel")):
            region_type = "user_interaction"
        if not region_type or any(region.get("kind") == region_type for region in regions):
            continue
        bx = _positive(body_dims.get("x"), 240)
        by = _positive(body_dims.get("y"), 160)
        bz = _positive(body_dims.get("z"), 60)
        if region_type == "payload_area":
            dims = {"x": bx * 0.68, "y": by * 0.66, "z": max(60.0, bz * 1.4)}
            pos = {"x": 0.0, "y": 0.0, "z": bz + dims["z"] / 2.0 + 10.0}
        elif region_type == "sensing_volume":
            dims = {"x": bx * 1.4, "y": by * 0.9, "z": max(80.0, bz * 1.5)}
            pos = {"x": 0.0, "y": by / 2.0 + dims["y"] / 2.0, "z": bz + dims["z"] / 2.0}
        else:
            dims = {"x": bx * 0.8, "y": by * 0.45, "z": max(70.0, bz)}
            pos = {"x": 0.0, "y": -by / 2.0 - dims["y"] / 2.0, "z": bz + dims["z"] / 2.0}
        regions.append({
            "id": _clean_id(f"prototype_region_{node.get('id')}", f"prototype_region_{len(regions)+1}"),
            "label": _short(node.get("label") or region_type.replace("_", " ").title(), 90),
            "kind": region_type,
            "source_node_ids": [str(node.get("id"))],
            "source_requirement_ids": _unique_strings(node.get("requirement_ids")),
            "transform": {"position": pos, "rotation": {"x": 0.0, "y": 0.0, "z": 0.0}},
            "dimensions": {key: round(value, 3) for key, value in dims.items()},
            "visible": True,
            "confidence": 0.5,
            "metadata": {
                "specifications": deepcopy(dict(_as_mapping(node.get("specifications")))),
                "verification_status": str(node.get("verification_status") or "unverified"),
            },
            "verification_status": str(node.get("verification_status") or "unverified"),
            "assumptions": ["Functional region bounds are illustrative and require physical validation."],
        })
        if len(regions) >= VIRTUAL_PROTOTYPE_MAX_REGIONS:
            break
    return regions



def _rotate_vector(point: Mapping[str, Any], rotation: Mapping[str, Any]) -> Dict[str, float]:
    x = _finite(point.get("x"), 0.0)
    y = _finite(point.get("y"), 0.0)
    z = _finite(point.get("z"), 0.0)
    rx = math.radians(_finite(rotation.get("x"), 0.0))
    ry = math.radians(_finite(rotation.get("y"), 0.0))
    rz = math.radians(_finite(rotation.get("z"), 0.0))
    if rx:
        c, s = math.cos(rx), math.sin(rx)
        y, z = y * c - z * s, y * s + z * c
    if ry:
        c, s = math.cos(ry), math.sin(ry)
        x, z = x * c + z * s, -x * s + z * c
    if rz:
        c, s = math.cos(rz), math.sin(rz)
        x, y = x * c - y * s, x * s + y * c
    return {"x": x, "y": y, "z": z}


def _infer_transform_space(part: Mapping[str, Any], parent: Mapping[str, Any]) -> str:
    explicit = str(part.get("transform_space") or _as_mapping(part.get("metadata")).get("transform_space") or "").lower()
    if explicit in {"local", "world"}:
        return explicit
    local = _as_mapping(_as_mapping(part.get("transform")).get("position"))
    parent_position = _as_mapping(_as_mapping(parent.get("transform")).get("position"))
    parent_dimensions = _as_mapping(parent.get("dimensions"))
    child_dimensions = _as_mapping(part.get("dimensions"))
    parent_offset = math.sqrt(sum(_finite(parent_position.get(axis), 0.0) ** 2 for axis in ("x", "y", "z")))
    xy_distance = math.hypot(
        _finite(local.get("x"), 0.0) - _finite(parent_position.get("x"), 0.0),
        _finite(local.get("y"), 0.0) - _finite(parent_position.get("y"), 0.0),
    )
    z_distance = abs(_finite(local.get("z"), 0.0) - _finite(parent_position.get("z"), 0.0))
    xy_tolerance = max(14.0, max(_positive(parent_dimensions.get("x"), 1.0), _positive(parent_dimensions.get("y"), 1.0)) * 0.85)
    z_tolerance = max(14.0, _positive(parent_dimensions.get("z"), 1.0) + _positive(child_dimensions.get("z"), 1.0))
    if parent_offset > 1.0 and xy_distance <= xy_tolerance and z_distance <= z_tolerance:
        return "world"
    return "local"


def _resolve_world_parts(parts: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    source_parts = [dict(part) for part in parts if isinstance(part, Mapping)]
    by_id = {str(part.get("id") or ""): part for part in source_parts if part.get("id")}
    resolved: Dict[str, Dict[str, Any]] = {}
    resolving = set()

    def resolve(part: Mapping[str, Any]) -> Dict[str, Any]:
        part_id = str(part.get("id") or "")
        if part_id in resolved:
            return resolved[part_id]
        transform = _as_mapping(part.get("transform"))
        local_transform = {
            "position": {axis: _finite(_as_mapping(transform.get("position")).get(axis), 0.0) for axis in ("x", "y", "z")},
            "rotation": {axis: _finite(_as_mapping(transform.get("rotation")).get(axis), 0.0) for axis in ("x", "y", "z")},
            "scale": {axis: _finite(_as_mapping(transform.get("scale")).get(axis), 1.0) for axis in ("x", "y", "z")},
        }
        if not part_id or part_id in resolving:
            return {**dict(part), "transform_space": "world", "transform": local_transform}
        resolving.add(part_id)
        parent_id = str(part.get("parent_id") or "root_assembly")
        parent = by_id.get(parent_id) if parent_id != "root_assembly" else None
        world_transform = local_transform
        if parent:
            world_parent = resolve(parent)
            if _infer_transform_space(part, world_parent) == "local":
                parent_transform = _as_mapping(world_parent.get("transform"))
                parent_position = _as_mapping(parent_transform.get("position"))
                parent_rotation = _as_mapping(parent_transform.get("rotation"))
                parent_scale = _as_mapping(parent_transform.get("scale"))
                scaled = {
                    axis: local_transform["position"][axis] * _finite(parent_scale.get(axis), 1.0)
                    for axis in ("x", "y", "z")
                }
                rotated = _rotate_vector(scaled, parent_rotation)
                world_transform = {
                    "position": {axis: _finite(parent_position.get(axis), 0.0) + rotated[axis] for axis in ("x", "y", "z")},
                    "rotation": {axis: _finite(parent_rotation.get(axis), 0.0) + local_transform["rotation"][axis] for axis in ("x", "y", "z")},
                    "scale": {axis: _finite(parent_scale.get(axis), 1.0) * local_transform["scale"][axis] for axis in ("x", "y", "z")},
                }
        output = {
            **dict(part),
            "transform_space": "world",
            "local_transform": local_transform,
            "resolved_parent_id": parent_id if parent else "root_assembly",
            "transform": world_transform,
        }
        resolving.discard(part_id)
        resolved[part_id] = output
        return output

    return [resolve(part) for part in source_parts]


def _world_aabb(part: Mapping[str, Any]) -> Dict[str, Dict[str, float]]:
    """Return the axis-aligned world bounds for a resolved prototype part.

    The display schema uses constrained primitives, so an eight-corner oriented
    bounding box is a conservative and deterministic collision/support test.
    This intentionally does not claim manufacturing-grade interference results.
    """
    transform = _as_mapping(part.get("transform"))
    position = _as_mapping(transform.get("position"))
    rotation = _as_mapping(transform.get("rotation"))
    scale = _as_mapping(transform.get("scale"))
    dimensions = _as_mapping(part.get("dimensions"))
    half = {
        axis: _positive(dimensions.get(axis), 1.0) * abs(_finite(scale.get(axis), 1.0)) / 2.0
        for axis in ("x", "y", "z")
    }
    corners: List[Dict[str, float]] = []
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            for sz in (-1.0, 1.0):
                rotated = _rotate_vector(
                    {"x": sx * half["x"], "y": sy * half["y"], "z": sz * half["z"]},
                    rotation,
                )
                corners.append({
                    axis: _finite(position.get(axis), 0.0) + rotated[axis]
                    for axis in ("x", "y", "z")
                })
    minimum = {axis: min(point[axis] for point in corners) for axis in ("x", "y", "z")}
    maximum = {axis: max(point[axis] for point in corners) for axis in ("x", "y", "z")}
    return {
        "min": minimum,
        "max": maximum,
        "center": {axis: (minimum[axis] + maximum[axis]) / 2.0 for axis in ("x", "y", "z")},
        "dimensions": {axis: maximum[axis] - minimum[axis] for axis in ("x", "y", "z")},
    }


def _aabb_overlap_depth(
    first: Mapping[str, Any],
    second: Mapping[str, Any],
) -> Dict[str, float]:
    first_bounds = _world_aabb(first)
    second_bounds = _world_aabb(second)
    return {
        axis: min(first_bounds["max"][axis], second_bounds["max"][axis])
        - max(first_bounds["min"][axis], second_bounds["min"][axis])
        for axis in ("x", "y", "z")
    }


def _bounds(parts: Sequence[Mapping[str, Any]], regions: Sequence[Mapping[str, Any]] = ()) -> Dict[str, Any]:
    world_parts = _resolve_world_parts(parts)
    items = [item for item in [*world_parts, *regions] if item.get("visible", True)]
    if not items:
        return {"dimensions": {"x": 0.0, "y": 0.0, "z": 0.0}, "min": {"x": 0.0, "y": 0.0, "z": 0.0}, "max": {"x": 0.0, "y": 0.0, "z": 0.0}}
    mins = {"x": math.inf, "y": math.inf, "z": math.inf}
    maxs = {"x": -math.inf, "y": -math.inf, "z": -math.inf}
    for item in items:
        position = _as_mapping(_as_mapping(item.get("transform")).get("position"))
        dimensions = _as_mapping(item.get("dimensions"))
        for axis in ("x", "y", "z"):
            center = _finite(position.get(axis), 0.0)
            size = _positive(dimensions.get(axis), 1.0)
            mins[axis] = min(mins[axis], center - size / 2.0)
            maxs[axis] = max(maxs[axis], center + size / 2.0)
    return {
        "dimensions": {axis: round(maxs[axis] - mins[axis], 3) for axis in mins},
        "min": {axis: round(mins[axis], 3) for axis in mins},
        "max": {axis: round(maxs[axis], 3) for axis in mins},
    }


def _mass_estimate(parts: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    world_parts = _resolve_world_parts(parts)
    known = estimated = 0.0
    missing = 0
    used = 0
    weighted = {"x": 0.0, "y": 0.0, "z": 0.0}
    for part in world_parts:
        mass = part.get("estimated_mass_kg")
        if mass is None or _finite(mass, -1.0) < 0:
            missing += 1
            continue
        mass_value = _finite(mass)
        if part.get("mass_source") in {"explicit", "text", "datasheet"}:
            known += mass_value
        else:
            estimated += mass_value
        position = _as_mapping(_as_mapping(part.get("transform")).get("position"))
        for axis in weighted:
            weighted[axis] += _finite(position.get(axis)) * mass_value
        used += 1
    total = known + estimated
    cog = None
    if total > 0:
        cog = {axis: round(value / total, 3) for axis, value in weighted.items()}
    return {
        "known_mass_kg": round(known, 4),
        "estimated_mass_kg": round(estimated, 4),
        "total_mass_kg": round(total, 4) if total > 0 else None,
        "missing_mass_parts": missing,
        "parts_included": used,
        "completeness": round(used / max(1, len(world_parts)), 3),
        "center_of_gravity_mm": cog,
        "center_of_gravity_status": "partial" if missing else "estimated",
    }


def _parse_energy_wh(architecture: Mapping[str, Any]) -> Tuple[float | None, List[str]]:
    assumptions: List[str] = []
    text_values: List[str] = []
    for material in _as_list(architecture.get("materials")):
        if isinstance(material, Mapping):
            text_values.append(" ".join(str(material.get(key) or "") for key in ("name", "exact_part", "notes", "why")))
    for component in _as_list(architecture.get("components")):
        if isinstance(component, Mapping):
            text_values.append(" ".join(str(component.get(key) or "") for key in ("label", "voltage", "description")))
    text = " ".join(text_values)
    wh = re.search(r"(\d+(?:\.\d+)?)\s*wh\b", text, flags=re.IGNORECASE)
    if wh:
        return float(wh.group(1)), assumptions
    voltage = re.search(r"(\d+(?:\.\d+)?)\s*v\b", text, flags=re.IGNORECASE)
    amp_hours = re.search(r"(\d+(?:\.\d+)?)\s*ah\b", text, flags=re.IGNORECASE)
    if voltage and amp_hours:
        assumptions.append("Battery energy was estimated from nominal voltage multiplied by amp-hours.")
        return float(voltage.group(1)) * float(amp_hours.group(1)), assumptions
    return None, assumptions


def _parse_power_w(architecture: Mapping[str, Any]) -> Tuple[float | None, List[str]]:
    assumptions: List[str] = []
    values: List[float] = []
    for component in _as_list(architecture.get("components")):
        if not isinstance(component, Mapping):
            continue
        direct = component.get("estimated_power_w") or component.get("power_w")
        if direct is not None and _finite(direct, -1) >= 0:
            values.append(_finite(direct))
            continue
        text = _text(component.get("label"), component.get("role"), component.get("description"), component.get("voltage"))
        matches = re.findall(r"(\d+(?:\.\d+)?)\s*w(?:att)?s?\b", text, flags=re.IGNORECASE)
        if matches:
            values.append(max(float(value) for value in matches))
    if values:
        assumptions.append("System power is a sum of available component ratings, not measured duty-cycle consumption.")
        return sum(values), assumptions
    # Architecture assumptions often contain an explicit average-power condition.
    all_text = " ".join(str(item) for item in _as_list(architecture.get("assumptions")))
    average = re.search(r"average(?: system| electrical)? (?:draw|power).*?(\d+(?:\.\d+)?)\s*w", all_text, flags=re.IGNORECASE)
    if average:
        assumptions.append("Average power was taken from an architecture assumption and requires measurement.")
        return float(average.group(1)), assumptions
    return None, assumptions


def calculate_estimates(architecture: Mapping[str, Any], parts: Sequence[Mapping[str, Any]], regions: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    bounding = _bounds(parts, regions)
    mass = _mass_estimate(parts)
    energy, energy_assumptions = _parse_energy_wh(architecture)
    power, power_assumptions = _parse_power_w(architecture)
    runtime = None
    runtime_status = "insufficient_data"
    if energy is not None and power is not None and power > 0:
        runtime = round(energy * 0.8 / power, 3)
        runtime_status = "estimated"
    return {
        "overall_dimensions_mm": bounding["dimensions"],
        "bounds": bounding,
        "mass": mass,
        "estimated_center_of_gravity_mm": mass.get("center_of_gravity_mm"),
        "center_of_gravity_status": mass.get("center_of_gravity_status"),
        "energy": {
            "battery_energy_wh": round(energy, 3) if energy is not None else None,
            "estimated_load_w": round(power, 3) if power is not None else None,
            "estimated_runtime_hours": runtime,
            "status": runtime_status,
            "assumptions": _unique_strings([*energy_assumptions, *power_assumptions], 8),
        },
        "clearances": [],
    }


def derive_virtual_prototype(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    materials = _material_lookup(architecture)
    source_nodes = _system_node_sources(architecture)
    parts: List[Dict[str, Any]] = []
    for component in _physical_components(architecture):
        component_id = str(component.get("id"))
        material = materials.get(str(component.get("part_id")), {})
        quantity = max(1, min(8, int(_finite(component.get("quantity"), 1))))
        for instance_index in range(quantity):
            if len(parts) >= VIRTUAL_PROTOTYPE_MAX_PARTS:
                break
            part = _make_part(
                component,
                material,
                source_node_ids=source_nodes.get(component_id, []),
                instance_index=instance_index,
                quantity=quantity,
            )
            _apply_product_visual_profile(part, architecture)
            parts.append(part)
    parts = _layout_parts(parts, architecture)
    for part in parts:
        _apply_product_visual_profile(part, architecture)
    regions = _functional_regions(architecture, parts)
    estimates = calculate_estimates(architecture, parts, regions)
    assumptions: List[str] = []
    verification_items: List[Dict[str, Any]] = []
    for part in parts:
        assumptions.extend(part.get("assumptions", []))
        if part.get("placement_mode") in {"estimated", "unresolved"} or part.get("dimension_source") == "estimated":
            verification_items.append({
                "id": _clean_id(f"verify_{part.get('id')}", "verify_part"),
                "part_ids": [part.get("id")],
                "title": f"Confirm physical data for {part.get('name')}",
                "status": "requires_review",
                "reason": "Dimensions, mass, or placement are estimated from the architecture.",
            })
    title = str(architecture.get("title") or "Product assembly")
    assembly_dimensions = estimates.get("overall_dimensions_mm") or {"x": 0, "y": 0, "z": 0}
    total_mass = _as_mapping(estimates.get("mass")).get("total_mass_kg")
    output = {
        "version": VIRTUAL_PROTOTYPE_VERSION,
        "units": VIRTUAL_PROTOTYPE_UNITS,
        "assembly": {
            "id": "root_assembly",
            "name": _short(title, 110),
            "dimensions": assembly_dimensions,
            "estimated_mass_kg": total_mass,
            "source": "derived",
        },
        "parts": parts,
        "functional_regions": regions,
        "estimates": estimates,
        "assumptions": _unique_strings(assumptions, VIRTUAL_PROTOTYPE_MAX_ASSUMPTIONS),
        "verification_items": verification_items[:VIRTUAL_PROTOTYPE_MAX_VERIFICATION_ITEMS],
        "completeness": {
            "status": "estimated" if parts else "empty",
            "rendered_part_count": len(parts),
            "source_component_count": len(_physical_components(architecture)),
            "confidence": round(sum(_confidence(part.get("confidence")) for part in parts) / max(1, len(parts)), 3),
        },
    }
    output["cad_model"] = derive_cad_model(output)
    return output


def _normalize_transform(value: Any, dimensions: Mapping[str, Any]) -> Dict[str, Dict[str, float]]:
    source = _as_mapping(value)
    position = _as_mapping(source.get("position"))
    rotation = _as_mapping(source.get("rotation"))
    scale = _as_mapping(source.get("scale"))
    return {
        "position": {
            "x": _finite(position.get("x"), 0.0),
            "y": _finite(position.get("y"), 0.0),
            "z": _finite(position.get("z"), _positive(dimensions.get("z"), 10.0) / 2.0),
        },
        "rotation": {axis: _finite(rotation.get(axis), 0.0) for axis in ("x", "y", "z")},
        "scale": {axis: _positive(scale.get(axis), 1.0) for axis in ("x", "y", "z")},
    }



def _is_multirotor_motor_part(part: Mapping[str, Any]) -> bool:
    """Recognize model-authored multirotor motors without requiring one exact profile key."""
    metadata = _as_mapping(part.get("metadata"))
    profile = str(metadata.get("visual_profile") or metadata.get("model_key") or "").lower()
    identity = _part_identity(part)
    if profile == "fpv_brushless_motor":
        return True
    if str(part.get("category") or "").lower() != "motor":
        return False
    return "driver" not in identity and bool(
        re.search(r"\b(?:brushless|outrunner|2207|2306|2307|motor)\b", identity)
    )


def _is_multirotor_propeller_part(part: Mapping[str, Any]) -> bool:
    """Recognize propeller aliases emitted by geometry models and saved artifacts."""
    metadata = _as_mapping(part.get("metadata"))
    profile = str(metadata.get("visual_profile") or metadata.get("model_key") or "").lower()
    identity = _part_identity(part)
    if profile == "fpv_tri_blade_propeller":
        return True
    return str(part.get("primitive") or "").lower() == "ring" and bool(
        re.search(r"\b(?:propeller|prop|rotor|tri[ -]?blade)\b", identity)
    )


def _world_xy_to_frame_local(
    position: Mapping[str, Any],
    frame_position: Mapping[str, Any],
    frame_rotation: Mapping[str, Any],
) -> Tuple[float, float]:
    """Convert a world XY point into the frame's local XY plane.

    Multirotor frames are expected to remain level, but they may be yawed in a
    saved artifact. Undo yaw so renderer mount metadata stays attached to the
    carbon frame instead of being interpreted in world axes.
    """
    dx = _finite(position.get("x")) - _finite(frame_position.get("x"))
    dy = _finite(position.get("y")) - _finite(frame_position.get("y"))
    yaw = math.radians(_finite(frame_rotation.get("z")))
    cosine = math.cos(yaw)
    sine = math.sin(yaw)
    return dx * cosine + dy * sine, -dx * sine + dy * cosine


def _reconcile_model_authored_multirotor_render_metadata(
    parts: List[Dict[str, Any]],
    diagnostics: Dict[str, Any],
) -> None:
    """Derive renderer-only attachment metadata from model-authored geometry.

    This pass never creates or repositions canonical parts. It only makes
    already-authored physical relationships explicit for the renderer. That is
    important because visual frame arms, camera plates, and battery support must
    use the same datums as the model's motors, camera, and battery. It also tags
    model-authored LiPo straps with a dedicated non-solid visual profile.
    """
    if not parts or not _looks_like_multirotor(parts):
        return

    changed: List[str] = []
    world_parts = _resolve_world_parts(parts)
    world_by_id = {str(part.get("id") or ""): part for part in world_parts}
    original_by_id = {str(part.get("id") or ""): part for part in parts}
    frame_world = next((part for part in world_parts if part.get("primitive") == "drone_frame"), None)
    if frame_world is not None:
        frame = original_by_id.get(str(frame_world.get("id") or ""))
        motors_world = [part for part in world_parts if _is_multirotor_motor_part(part)]
        if frame is not None and len(motors_world) >= 4:
            frame_position = _as_mapping(_as_mapping(frame_world.get("transform")).get("position"))
            frame_rotation = _as_mapping(_as_mapping(frame_world.get("transform")).get("rotation"))
            station_order = {"front_right": 0, "rear_right": 1, "rear_left": 2, "front_left": 3}
            mounts: List[Dict[str, Any]] = []
            motor_points: List[Tuple[float, float]] = []
            for motor in motors_world[:4]:
                position = _as_mapping(_as_mapping(motor.get("transform")).get("position"))
                local_x, local_y = _world_xy_to_frame_local(position, frame_position, frame_rotation)
                station = str(_as_mapping(motor.get("metadata")).get("station") or _multirotor_slot(motor) or motor.get("id") or "motor")
                mounts.append({"slot": station, "x": round(local_x, 3), "y": round(local_y, 3)})
                motor_points.append((local_x, local_y))
            mounts.sort(key=lambda item: (station_order.get(str(item.get("slot")), 99), str(item.get("slot"))))
            metadata = frame.setdefault("metadata", {})
            if metadata.get("motor_mount_positions") != mounts:
                metadata["motor_mount_positions"] = mounts
                changed.append(str(frame.get("id") or "frame"))
            maximum_separation = max(
                (math.hypot(ax - bx, ay - by) for index, (ax, ay) in enumerate(motor_points) for bx, by in motor_points[index + 1:]),
                default=0.0,
            )
            if maximum_separation > 0:
                metadata.setdefault("motor_diagonal_mm", round(maximum_separation, 3))
                metadata.setdefault("wheelbase_mm", round(maximum_separation, 3))
            metadata["motor_mount_source"] = "derived_from_authored_motor_centers"

            camera_world = next((part for part in world_parts if re.search(r"\b(?:fpv camera|runcam|foxeer.*camera)\b", _part_identity(part))), None)
            if camera_world is not None:
                camera_position = _as_mapping(_as_mapping(camera_world.get("transform")).get("position"))
                camera_x, camera_y = _world_xy_to_frame_local(camera_position, frame_position, frame_rotation)
                metadata["camera_mount_position"] = {
                    "x": round(camera_x, 3),
                    "y": round(camera_y, 3),
                    "z": round(_finite(camera_position.get("z")) - _finite(frame_position.get("z")), 3),
                }

            battery_world = next((part for part in world_parts if str(part.get("category") or "").lower() == "battery"), None)
            if battery_world is not None:
                battery_position = _as_mapping(_as_mapping(battery_world.get("transform")).get("position"))
                battery_x, battery_y = _world_xy_to_frame_local(battery_position, frame_position, frame_rotation)
                metadata["battery_mount_envelope"] = {
                    "position": {
                        "x": round(battery_x, 3),
                        "y": round(battery_y, 3),
                        "z": round(_finite(battery_position.get("z")) - _finite(frame_position.get("z")), 3),
                    },
                    "dimensions": deepcopy(dict(_as_mapping(battery_world.get("dimensions")))),
                }

    for part in parts:
        identity = _part_identity(part)
        metadata = part.setdefault("metadata", {})
        if re.search(r"\b(?:battery|lipo).*strap\b|\bretention strap\b|hook[ -]?and[ -]?loop", identity):
            if not metadata.get("visual_profile"):
                metadata["visual_profile"] = "battery_strap"
                changed.append(str(part.get("id") or "battery_strap"))

    if changed:
        diagnostics["render_attachment_metadata_reconciled"] = sorted(set(changed))

def normalize_virtual_prototype(
    raw: Any,
    *,
    architecture: Mapping[str, Any],
    model_authored_only: bool = False,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Normalize model-authored geometry.

    The legacy/default path may still fill omitted components and repair known
    system layouts for architecture synchronization and old saved artifacts.
    Explicit AI generation passes ``model_authored_only=True``. Missing canonical
    parts remain missing so the model repair loop can address them honestly, but
    recognized safety-critical topologies may receive a bounded deterministic
    constraint compile. That compile may correct category/profile identity,
    parentage, orientation, and placement of parts the model already authored; it
    does not invent missing canonical components or silently fill arbitrary geometry.
    """
    source = raw if isinstance(raw, Mapping) else {}
    diagnostics: Dict[str, Any] = {
        "warnings": [],
        "dropped_parts": [],
        "derived": False,
        "model_authored_only": bool(model_authored_only),
    }
    component_lookup = {
        str(item.get("id")): item for item in _as_list(architecture.get("components"))
        if isinstance(item, Mapping) and item.get("id")
    }
    material_lookup = _material_lookup(architecture)
    valid_component_ids = set(component_lookup)
    allow_detached_ground_context = _architecture_looks_like_multirotor(architecture)
    off_product_component_ids = {
        component_id
        for component_id, component in component_lookup.items()
        if component_is_off_product_external(component, material_lookup.get(str(component.get("part_id") or ""), {}))
        and not allow_detached_ground_context
    }
    valid_node_ids = {
        str(item.get("id")) for item in _as_list(_as_mapping(architecture.get("system_map")).get("nodes"))
        if isinstance(item, Mapping) and item.get("id")
    }
    parts: List[Dict[str, Any]] = []
    authored_transforms: Dict[str, Dict[str, Dict[str, float]]] = {}
    seen_ids = set()
    covered_components = set()
    for index, item in enumerate(_as_list(source.get("parts"))[: VIRTUAL_PROTOTYPE_MAX_PARTS * 2]):
        if not isinstance(item, Mapping):
            diagnostics["dropped_parts"].append({"index": index, "reason": "not_object"})
            continue
        part_id = _clean_id(item.get("id"), f"prototype_part_{index + 1}")
        if part_id in seen_ids:
            diagnostics["dropped_parts"].append({"id": part_id, "reason": "duplicate_id"})
            continue
        dimensions, source_kind = _dimensions_from_mapping(item.get("dimensions"))
        if not dimensions:
            if model_authored_only:
                diagnostics["dropped_parts"].append({"id": part_id, "reason": "model_missing_valid_dimensions"})
                diagnostics["warnings"].append(f"Part {part_id} was dropped because the model did not provide positive finite x/y/z dimensions.")
                continue
            diagnostics["warnings"].append(f"Part {part_id} was missing valid dimensions; defaults were applied.")
            dimensions = _default_dimensions(str(item.get("category") or "placeholder"))
            source_kind = "estimated"
        raw_component_ids = [value for value in _unique_strings(item.get("source_component_ids")) if value in valid_component_ids]
        component_ids = [value for value in raw_component_ids if value not in off_product_component_ids]
        if raw_component_ids and not component_ids:
            diagnostics["dropped_parts"].append({"id": part_id, "reason": "off_product_external_component"})
            continue
        if not raw_component_ids and component_is_off_product_external({
            "label": item.get("name") or item.get("label"),
            "type": item.get("category"),
            "role": _as_mapping(item.get("metadata")).get("role"),
            "description": _as_mapping(item.get("metadata")).get("description"),
        }) and not allow_detached_ground_context:
            diagnostics["dropped_parts"].append({"id": part_id, "reason": "untraceable_off_product_external_part"})
            continue
        node_ids = [value for value in _unique_strings(item.get("source_node_ids")) if value in valid_node_ids]
        category, primitive = _normalize_authored_profile(
            item,
            component_ids,
            component_lookup,
            material_lookup,
        )
        raw_primitive = str(item.get("primitive") or "placeholder").lower()
        if raw_primitive not in VIRTUAL_PROTOTYPE_PRIMITIVES:
            if model_authored_only:
                diagnostics["dropped_parts"].append({"id": part_id, "reason": "model_used_unsupported_primitive", "primitive": raw_primitive})
                diagnostics["warnings"].append(f"Part {part_id} was dropped because the model used unsupported primitive {raw_primitive}.")
                continue
            diagnostics["warnings"].append(f"Part {part_id} used unsupported primitive {raw_primitive}; canonical placeholder substituted.")
        if model_authored_only:
            raw_transform = _as_mapping(item.get("transform"))
            invalid_transform = False
            for group in ("position", "rotation", "scale"):
                values = _as_mapping(raw_transform.get(group))
                for axis in ("x", "y", "z"):
                    try:
                        number = float(values.get(axis))
                        valid = math.isfinite(number) and (group != "scale" or number > 0)
                    except (TypeError, ValueError):
                        valid = False
                    if not valid:
                        invalid_transform = True
                        break
                if invalid_transform:
                    break
            if invalid_transform:
                diagnostics["dropped_parts"].append({"id": part_id, "reason": "model_missing_complete_transform"})
                diagnostics["warnings"].append(f"Part {part_id} was dropped because the model did not provide a complete finite transform and positive scale.")
                continue
        covered_components.update(component_ids)
        mass, mass_source = _mass_kg_from_value(item.get("estimated_mass_kg"))
        raw_transform = _as_mapping(item.get("transform"))
        raw_position = _as_mapping(raw_transform.get("position"))
        has_authored_position = all(
            axis in raw_position and isinstance(raw_position.get(axis), (int, float)) and math.isfinite(float(raw_position.get(axis)))
            for axis in ("x", "y", "z")
        )
        normalized_transform = _normalize_transform(item.get("transform"), dimensions)
        if has_authored_position:
            authored_transforms[part_id] = deepcopy(normalized_transform)
        parent_id = str(item.get("parent_id") or "root_assembly")
        raw_transform_space = str(item.get("transform_space") or _as_mapping(item.get("metadata")).get("transform_space") or "").lower()
        transform_space = raw_transform_space if raw_transform_space in {"local", "world"} else ("world" if parent_id == "root_assembly" else "auto")
        normalized = {
            "id": part_id,
            "source_node_ids": node_ids,
            "source_component_ids": component_ids,
            "source_material_ids": _unique_strings(item.get("source_material_ids")),
            "name": _short(item.get("name") or item.get("label") or part_id, 90),
            "category": category,
            "primitive": primitive,
            "parent_id": parent_id,
            "transform_space": transform_space,
            "transform": normalized_transform,
            "dimensions": dimensions,
            "dimension_source": str(item.get("dimension_source") or source_kind),
            "estimated_mass_kg": mass,
            "mass_source": str(item.get("mass_source") or mass_source or "unknown"),
            "placement_mode": str(item.get("placement_mode") or ("model_estimated" if has_authored_position else "estimated")),
            "confidence": _confidence(item.get("confidence"), 0.6),
            "selectable": item.get("selectable") is not False,
            "visible": item.get("visible") is not False,
            "metadata": deepcopy(dict(_as_mapping(item.get("metadata")))),
            "requirement_ids": _unique_strings(item.get("requirement_ids")),
            "assumptions": _unique_strings(item.get("assumptions"), 8),
            "verification_status": str(item.get("verification_status") or "unverified"),
        }
        if not model_authored_only:
            _apply_product_visual_profile(normalized, architecture)
        seen_ids.add(part_id)
        parts.append(normalized)
        if len(parts) >= VIRTUAL_PROTOTYPE_MAX_PARTS:
            break

    topology_constraint_compiled = False
    if model_authored_only:
        _reconcile_model_authored_multirotor_render_metadata(parts, diagnostics)
        if _looks_like_multirotor(parts):
            # Treat the model response as a candidate and compile only the
            # universally constrained quad-X relationships. This is a safe
            # repair of authored transforms/parentage, not a geometry fallback:
            # missing motors/rotors remain validation blockers for the model.
            parts = _layout_multirotor_parts(
                parts,
                architecture,
                synthesize_missing_rotors=False,
            )
            topology_constraint_compiled = True
            diagnostics["system_template"] = "multirotor_quad_x"
            diagnostics["deterministic_constraint_compile"] = True
            diagnostics["authored_placements_repaired"] = True

    fallback: Dict[str, Any] = {}
    multirotor_template = False
    rover_template = False
    if model_authored_only:
        if not parts:
            diagnostics["warnings"].append("The model returned no valid physical parts.")
    else:
        fallback = derive_virtual_prototype(architecture)
        if not parts:
            diagnostics["derived"] = True
            return fallback, diagnostics
        # Keep explicit geometry, but add any canonical physical component the model omitted.
        for fallback_part in fallback.get("parts", []):
            component_ids = set(_unique_strings(fallback_part.get("source_component_ids")))
            if component_ids and component_ids.issubset(covered_components):
                continue
            candidate_id = str(fallback_part.get("id"))
            if candidate_id in seen_ids:
                candidate_id = _clean_id(f"{candidate_id}_derived", f"prototype_part_{len(parts)+1}")
                fallback_part = {**fallback_part, "id": candidate_id}
            parts.append(fallback_part)
            seen_ids.add(candidate_id)
            covered_components.update(component_ids)
            if len(parts) >= VIRTUAL_PROTOTYPE_MAX_PARTS:
                break
        multirotor_template = _looks_like_multirotor(parts)
        rover_template = _looks_like_rover(parts, architecture)
        parts = _layout_parts(parts, architecture)
        for part in parts:
            _apply_product_visual_profile(part, architecture)
        if multirotor_template:
            diagnostics["system_template"] = "multirotor_quad_x"
            diagnostics["authored_placements_repaired"] = True
        elif rover_template:
            diagnostics["system_template"] = "four_wheel_rover"
            diagnostics["authored_placements_repaired"] = True
        else:
            for part in parts:
                authored = authored_transforms.get(str(part.get("id") or ""))
                if authored:
                    part["transform"] = deepcopy(authored)
                    if part.get("placement_mode") == "estimated":
                        part["placement_mode"] = "model_estimated"

    regions: List[Dict[str, Any]] = []
    seen_regions = set()
    for index, item in enumerate(_as_list(source.get("functional_regions"))[:VIRTUAL_PROTOTYPE_MAX_REGIONS]):
        if not isinstance(item, Mapping):
            continue
        region_id = _clean_id(item.get("id"), f"prototype_region_{index+1}")
        if region_id in seen_regions:
            continue
        dimensions, _ = _dimensions_from_mapping(item.get("dimensions") or item.get("bounds"))
        if not dimensions:
            continue
        seen_regions.add(region_id)
        regions.append({
            "id": region_id,
            "label": _short(item.get("label") or region_id, 90),
            "kind": _clean_id(item.get("kind"), "functional_region"),
            "source_node_ids": [value for value in _unique_strings(item.get("source_node_ids")) if value in valid_node_ids],
            "source_requirement_ids": _unique_strings(item.get("source_requirement_ids")),
            "transform": _normalize_transform(item.get("transform"), dimensions),
            "dimensions": dimensions,
            "visible": item.get("visible") is not False,
            "confidence": _confidence(item.get("confidence"), 0.5),
            "metadata": deepcopy(dict(_as_mapping(item.get("metadata")))),
            "verification_status": str(item.get("verification_status") or "unverified"),
            "assumptions": _unique_strings(item.get("assumptions"), 8),
        })
    if not regions and not model_authored_only:
        regions = fallback.get("functional_regions", [])
    estimates = calculate_estimates(architecture, parts, regions)
    assembly_source = _as_mapping(source.get("assembly"))
    output = {
        "version": VIRTUAL_PROTOTYPE_VERSION,
        "units": VIRTUAL_PROTOTYPE_UNITS,
        "assembly": {
            "id": "root_assembly",
            "name": _short(assembly_source.get("name") or architecture.get("title") or "Product assembly", 110),
            "dimensions": estimates.get("overall_dimensions_mm"),
            "estimated_mass_kg": _as_mapping(estimates.get("mass")).get("total_mass_kg"),
            "source": "model" if model_authored_only else "model_and_derived",
        },
        "parts": parts,
        "functional_regions": regions,
        "estimates": estimates,
        "assumptions": _unique_strings(
            _as_list(source.get("assumptions"))
            if model_authored_only
            else [*_as_list(source.get("assumptions")), *fallback.get("assumptions", [])],
            VIRTUAL_PROTOTYPE_MAX_ASSUMPTIONS,
        ),
        "verification_items": (
            _as_list(source.get("verification_items"))[:VIRTUAL_PROTOTYPE_MAX_VERIFICATION_ITEMS]
            if model_authored_only
            else [*_as_list(source.get("verification_items")), *fallback.get("verification_items", [])][:VIRTUAL_PROTOTYPE_MAX_VERIFICATION_ITEMS]
        ),
        "completeness": {
            "status": "mixed" if diagnostics.get("warnings") else "estimated",
            "rendered_part_count": len(parts),
            "source_component_count": len(_physical_components(architecture)),
            "confidence": round(sum(_confidence(part.get("confidence")) for part in parts) / max(1, len(parts)), 3),
        },
    }
    # A system-template repair changes authoritative parentage and placement.
    # Reusing model-authored joints after that repair can reattach detached
    # ground equipment to the airframe or keep stale motor/propeller relations.
    # Rebuild the parametric assembly program from the repaired parts instead;
    # non-template products may still preserve compatible authored CAD details.
    if model_authored_only:
        output["cad_model"] = (
            derive_cad_model(output)
            if topology_constraint_compiled
            else normalize_cad_model(
                source.get("cad_model"),
                output,
                include_derived_defaults=False,
            )
        )
    else:
        output["cad_model"] = (
            derive_cad_model(output)
            if multirotor_template or rover_template
            else normalize_cad_model(source.get("cad_model") or fallback.get("cad_model"), output)
        )
    diagnostics["cad_validation"] = validate_cad_model(output["cad_model"], output)
    return output, diagnostics



def synchronize_virtual_prototype(
    architecture: Mapping[str, Any],
    previous: Any = None,
    *,
    affected_component_ids: Sequence[str] = (),
    affected_node_ids: Sequence[str] = (),
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Refresh derived geometry while preserving stable unaffected scene state.

    Generated geometry remains a derived artifact.  A transactional architecture
    patch can therefore replace affected parts and regions without unnecessarily
    moving unrelated parts or changing their stable IDs.  User placement overrides
    live outside this schema and remain untouched by this function.
    """
    fresh = derive_virtual_prototype(architecture)
    if not isinstance(previous, Mapping) or not _as_list(previous.get("parts")):
        sync = {
            "changed_part_ids": [part.get("id") for part in _as_list(fresh.get("parts")) if part.get("id")],
            "changed_region_ids": [region.get("id") for region in _as_list(fresh.get("functional_regions")) if region.get("id")],
            "preserved_part_ids": [],
        }
        fresh["last_sync"] = deepcopy(sync)
        return fresh, {"synchronized": True, **sync}

    normalized_previous, _ = normalize_virtual_prototype(previous, architecture=architecture)
    affected_components = {str(value) for value in affected_component_ids if str(value)}
    affected_nodes = {str(value) for value in affected_node_ids if str(value)}
    previous_part_list = [
        item for item in _as_list(normalized_previous.get("parts"))
        if isinstance(item, Mapping) and item.get("id")
    ]
    previous_parts = {str(item.get("id")): item for item in previous_part_list}
    previous_by_component: Dict[str, List[Mapping[str, Any]]] = {}
    for item in previous_part_list:
        for component_id in _unique_strings(item.get("source_component_ids")):
            previous_by_component.setdefault(component_id, []).append(item)

    # One architecture component can legitimately expand into several physical
    # instances (for example, two caster wheels).  The old implementation kept
    # only the first prior part for each component, so every fresh instance could
    # inherit that same stable ID.  Track claimed prior parts and consume the
    # candidates one-by-one instead.
    claimed_previous_ids: set[str] = set()
    used_output_ids: set[str] = set()
    fresh_to_output_id: Dict[str, str] = {}

    def available_previous_part(component_ids: set[str]) -> Mapping[str, Any] | None:
        if len(component_ids) != 1:
            return None
        component_id = next(iter(component_ids))
        for candidate in previous_by_component.get(component_id, []):
            candidate_id = str(candidate.get("id") or "")
            if candidate_id and candidate_id not in claimed_previous_ids:
                return candidate
        return None

    def unique_output_id(preferred: str, fallback: str) -> str:
        base = _clean_id(preferred, _clean_id(fallback, "prototype_part"))
        candidate = base
        suffix = 2
        while candidate in used_output_ids:
            candidate = _clean_id(f"{base}_{suffix}", f"prototype_part_{suffix}")
            suffix += 1
        used_output_ids.add(candidate)
        return candidate

    merged_parts: List[Dict[str, Any]] = []
    changed_part_ids: List[str] = []
    preserved_part_ids: List[str] = []
    for fresh_part in _as_list(fresh.get("parts")):
        if not isinstance(fresh_part, Mapping):
            continue
        part = deepcopy(dict(fresh_part))
        part_id = str(part.get("id") or "")
        component_ids = set(_unique_strings(part.get("source_component_ids")))
        node_ids = set(_unique_strings(part.get("source_node_ids")))
        old = previous_parts.get(part_id)
        if old is not None and str(old.get("id") or "") in claimed_previous_ids:
            old = None
        if old is None:
            old = available_previous_part(component_ids)
        affected = bool(component_ids & affected_components or node_ids & affected_nodes)
        if old is not None and not affected:
            # Preserve unaffected generated placement and physical data, while
            # refreshing traceability and verification metadata from the source.
            old_id = str(old.get("id") or part_id)
            claimed_previous_ids.add(old_id)
            part["id"] = unique_output_id(old_id, part_id)
            part["transform"] = deepcopy(_as_mapping(old.get("transform")) or part.get("transform"))
            part["dimensions"] = deepcopy(_as_mapping(old.get("dimensions")) or part.get("dimensions"))
            part["dimension_source"] = str(old.get("dimension_source") or part.get("dimension_source") or "estimated")
            part["estimated_mass_kg"] = old.get("estimated_mass_kg", part.get("estimated_mass_kg"))
            part["mass_source"] = str(old.get("mass_source") or part.get("mass_source") or "unknown")
            part["placement_mode"] = str(old.get("placement_mode") or part.get("placement_mode") or "estimated")
            part["confidence"] = _confidence(old.get("confidence"), _confidence(part.get("confidence")))
            preserved_part_ids.append(part["id"])
        else:
            part["id"] = unique_output_id(part_id, f"prototype_part_{len(merged_parts) + 1}")
            metadata = deepcopy(dict(_as_mapping(part.get("metadata"))))
            metadata["changed_by_architecture_patch"] = True
            part["metadata"] = metadata
            changed_part_ids.append(part["id"])
        fresh_to_output_id[part_id] = part["id"]
        merged_parts.append(part)

    # If a stable parent ID was preserved, update children that still reference
    # the fresh derived ID.  This keeps the synchronized assembly graph valid.
    for part in merged_parts:
        parent_id = str(part.get("parent_id") or "root_assembly")
        if parent_id in fresh_to_output_id:
            part["parent_id"] = fresh_to_output_id[parent_id]

    previous_regions = {str(item.get("id")): item for item in _as_list(normalized_previous.get("functional_regions")) if isinstance(item, Mapping) and item.get("id")}
    merged_regions: List[Dict[str, Any]] = []
    changed_region_ids: List[str] = []
    for fresh_region in _as_list(fresh.get("functional_regions")):
        if not isinstance(fresh_region, Mapping):
            continue
        region = deepcopy(dict(fresh_region))
        region_id = str(region.get("id") or "")
        old = previous_regions.get(region_id)
        region_nodes = set(_unique_strings(region.get("source_node_ids")))
        if old is not None and not (region_nodes & affected_nodes):
            region["transform"] = deepcopy(_as_mapping(old.get("transform")) or region.get("transform"))
            region["dimensions"] = deepcopy(_as_mapping(old.get("dimensions")) or region.get("dimensions"))
            region["visible"] = old.get("visible", region.get("visible", True))
        else:
            region["changed_by_architecture_patch"] = True
            changed_region_ids.append(region_id)
        merged_regions.append(region)

    estimates = calculate_estimates(architecture, merged_parts, merged_regions)
    output = deepcopy(fresh)
    output["parts"] = merged_parts[:VIRTUAL_PROTOTYPE_MAX_PARTS]
    output["functional_regions"] = merged_regions[:VIRTUAL_PROTOTYPE_MAX_REGIONS]
    output["estimates"] = estimates
    output["assembly"] = {
        **_as_mapping(output.get("assembly")),
        "dimensions": estimates.get("overall_dimensions_mm"),
        "estimated_mass_kg": _as_mapping(estimates.get("mass")).get("total_mass_kg"),
        "source": "synchronized",
    }
    output["cad_model"] = normalize_cad_model(normalized_previous.get("cad_model"), output)
    output["last_sync"] = {
        "changed_part_ids": changed_part_ids,
        "changed_region_ids": changed_region_ids,
        "preserved_part_ids": preserved_part_ids,
    }
    return output, {"synchronized": True, **output["last_sync"]}


def _validate_multirotor_geometry(parts: Sequence[Mapping[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    if not _looks_like_multirotor(parts):
        return errors, warnings
    world_parts = _resolve_world_parts(parts)
    by_id = {str(part.get("id") or ""): part for part in world_parts}
    frame = next((part for part in world_parts if part.get("primitive") == "drone_frame"), None)
    motors = [part for part in world_parts if _is_multirotor_motor_part(part)]
    propellers = [part for part in world_parts if _is_multirotor_propeller_part(part)]
    if frame is None:
        errors.append({"code": "PROTOTYPE.DRONE_FRAME_MISSING", "message": "A multirotor prototype requires a dedicated drone_frame primary structure."})
    if len(motors) != 4:
        errors.append({"code": "PROTOTYPE.MULTIROTOR_MOTOR_COUNT", "message": f"A quadcopter prototype must render four distinct motors; found {len(motors)}."})
    if len(propellers) != 4:
        errors.append({"code": "PROTOTYPE.MULTIROTOR_PROPELLER_COUNT", "message": f"A quadcopter prototype must render four distinct propellers; found {len(propellers)}."})

    positions = []
    for motor in motors:
        position = _as_mapping(_as_mapping(motor.get("transform")).get("position"))
        positions.append((_finite(position.get("x")), _finite(position.get("y"))))
    if len({(round(x, 2), round(y, 2)) for x, y in positions}) != len(positions):
        errors.append({"code": "PROTOTYPE.MULTIROTOR_MOTORS_OVERLAP", "message": "Multirotor motors must occupy four distinct arm-tip positions."})
    if positions:
        centroid_x = sum(x for x, _ in positions) / len(positions)
        centroid_y = sum(y for _, y in positions) / len(positions)
        span = max(max(abs(x) for x, _ in positions), max(abs(y) for _, y in positions), 1.0)
        if abs(centroid_x) > span * 0.08 or abs(centroid_y) > span * 0.08:
            warnings.append({"code": "PROTOTYPE.MULTIROTOR_ASYMMETRIC_MOTOR_LAYOUT", "message": "Motor centers are not symmetric around the aircraft center."})

    for motor in motors:
        rotation = _as_mapping(_as_mapping(motor.get("transform")).get("rotation"))
        shaft_axis = _rotate_vector({"x": 0.0, "y": 0.0, "z": 1.0}, rotation)
        if shaft_axis["z"] < 0.94 or abs(shaft_axis["x"]) > 0.2 or abs(shaft_axis["y"]) > 0.2:
            errors.append({
                "code": "PROTOTYPE.MULTIROTOR_MOTOR_AXIS_MISALIGNED",
                "part_id": motor.get("id"),
                "message": f"{motor.get('name') or motor.get('id')} must keep its shaft aligned with the aircraft +Z axis.",
                "shaft_axis": {axis: round(value, 4) for axis, value in shaft_axis.items()},
            })

    if frame is not None and motors:
        frame_metadata = _as_mapping(frame.get("metadata"))
        mounts = [item for item in _as_list(frame_metadata.get("motor_mount_positions")) if isinstance(item, Mapping)]
        if len(mounts) < len(motors):
            warnings.append({
                "code": "PROTOTYPE.MULTIROTOR_FRAME_MOUNT_METADATA_MISSING",
                "message": "The frame does not expose one renderer motor-mount datum for every authored motor center.",
            })
        else:
            frame_position = _as_mapping(_as_mapping(frame.get("transform")).get("position"))
            frame_rotation = _as_mapping(_as_mapping(frame.get("transform")).get("rotation"))
            mount_points = [(_finite(item.get("x")), _finite(item.get("y"))) for item in mounts]
            maximum_mount_error = 0.0
            for motor in motors:
                motor_position = _as_mapping(_as_mapping(motor.get("transform")).get("position"))
                local_x, local_y = _world_xy_to_frame_local(motor_position, frame_position, frame_rotation)
                nearest = min((math.hypot(local_x - mount_x, local_y - mount_y) for mount_x, mount_y in mount_points), default=float("inf"))
                maximum_mount_error = max(maximum_mount_error, nearest)
            if maximum_mount_error > 2.0:
                errors.append({
                    "code": "PROTOTYPE.MULTIROTOR_FRAME_MOUNT_MISALIGNED",
                    "message": f"Frame arm-tip mount datums are offset from authored motor centers by as much as {maximum_mount_error:.1f} mm.",
                    "maximum_mount_error_mm": round(maximum_mount_error, 3),
                })

    if frame is not None:
        frame_id = str(frame.get("id") or "")
        cameras = [
            part for part in world_parts
            if _as_mapping(part.get("metadata")).get("visual_profile") == "fpv_camera"
            or re.search(r"\b(?:fpv camera|analog camera|camera)\b", _part_identity(part))
        ]
        for camera in cameras:
            metadata = _as_mapping(camera.get("metadata"))
            if str(camera.get("parent_id") or "") != frame_id or not metadata.get("frame_supported"):
                errors.append({
                    "code": "PROTOTYPE.MULTIROTOR_CAMERA_UNSUPPORTED",
                    "part_id": camera.get("id"),
                    "message": f"{camera.get('name') or camera.get('id')} must be attached to the airframe camera cage rather than floating in world space.",
                })
            sensing_normal = str(metadata.get("sensing_normal") or "").strip().upper()
            if sensing_normal not in {"+Y", "FORWARD", "+Y FORWARD"}:
                warnings.append({
                    "code": "PROTOTYPE.MULTIROTOR_CAMERA_ORIENTATION_UNRESOLVED",
                    "part_id": camera.get("id"),
                    "message": "The FPV camera must expose an explicit forward (+Y) sensing normal.",
                })

    motor_ids = {str(motor.get("id") or "") for motor in motors}
    for propeller in propellers:
        parent_id = str(propeller.get("parent_id") or "")
        parent = by_id.get(parent_id)
        if parent is None or parent_id not in motor_ids:
            errors.append({"code": "PROTOTYPE.PROPELLER_NOT_MOTOR_MOUNTED", "part_id": propeller.get("id"), "message": f"{propeller.get('name')} must be parented to its driving motor."})
            continue
        prop_position = _as_mapping(_as_mapping(propeller.get("transform")).get("position"))
        motor_position = _as_mapping(_as_mapping(parent.get("transform")).get("position"))
        xy_error = math.hypot(
            _finite(prop_position.get("x")) - _finite(motor_position.get("x")),
            _finite(prop_position.get("y")) - _finite(motor_position.get("y")),
        )
        if xy_error > 2.0:
            errors.append({"code": "PROTOTYPE.PROPELLER_SHAFT_MISALIGNED", "part_id": propeller.get("id"), "message": f"{propeller.get('name')} is not coaxial with its motor shaft."})
        if propeller.get("primitive") != "ring":
            errors.append({"code": "PROTOTYPE.PROPELLER_WRONG_PRIMITIVE", "part_id": propeller.get("id"), "message": "Propellers must use the rotor/propeller rendering primitive, not a box."})
    return errors, warnings


def _validate_rover_geometry(
    parts: Sequence[Mapping[str, Any]],
    architecture: Mapping[str, Any] | None = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    if not _looks_like_rover(parts, architecture):
        return errors, warnings

    architecture = _as_mapping(architecture)
    component_lookup = {
        str(item.get("id")): item for item in _as_list(architecture.get("components"))
        if isinstance(item, Mapping) and item.get("id")
    }
    materials = _material_lookup(architecture)
    external_component_ids = {
        component_id
        for component_id, component in component_lookup.items()
        if component_is_off_product_external(component, materials.get(str(component.get("part_id") or ""), {}))
    }
    for part in parts:
        if not isinstance(part, Mapping):
            continue
        external_sources = sorted(set(_unique_strings(part.get("source_component_ids"))) & external_component_ids)
        if external_sources:
            errors.append({
                "code": "PROTOTYPE.ROVER_EXTERNAL_EQUIPMENT_RENDERED",
                "part_id": part.get("id"),
                "message": f"{part.get('name') or part.get('id')} is off-product operator/service equipment and must not be rendered as part of the rover assembly.",
                "source_component_ids": external_sources,
            })

    world_parts = _resolve_world_parts(parts)
    original_by_id = {str(part.get("id") or ""): part for part in parts if isinstance(part, Mapping) and part.get("id")}
    world_by_id = {str(part.get("id") or ""): part for part in world_parts if part.get("id")}
    motors = [part for part in world_parts if part.get("category") == "motor"]
    wheels = [
        part for part in world_parts
        if part.get("category") == "wheel" and "caster" not in _architecture_identity_for_part(part, architecture)
    ]
    motor_ids = {str(part.get("id") or "") for part in motors}

    # Coincident sensors are not a harmless visual imperfection: they erase the
    # intended coverage separation. Validate all externally oriented sensors,
    # including candidates that lack an explicit datum rail.
    physical_sensors = [
        part for part in world_parts
        if part.get("category") == "sensor"
        and not re.search(r"\bimu\b|inertial|orientation", _architecture_identity_for_part(part, architecture))
    ]
    for first_index, first in enumerate(physical_sensors):
        for second in physical_sensors[first_index + 1:]:
            overlap = _aabb_overlap_depth(first, second)
            if all(overlap[axis] > 1.5 for axis in ("x", "y", "z")):
                errors.append({
                    "code": "PROTOTYPE.ROVER_SENSOR_VOLUME_OVERLAP",
                    "part_ids": [str(first.get("id") or ""), str(second.get("id") or "")],
                    "message": f"{first.get('name')} and {second.get('name')} occupy overlapping sensor volumes and cannot provide independent mounting or coverage.",
                })

    # A true E-stop must remain exterior-accessible and physically clear of all
    # non-structural hardware. Avoid treating a contactor whose role mentions
    # emergency power isolation as the emergency-stop actuator itself.
    def true_estop(part: Mapping[str, Any]) -> bool:
        identity = _canonical_identity_for_part(part, architecture)
        return bool(
            re.search(r"emergency[- ]?stop|\be[- ]?stop\b|mushroom", identity)
            and not re.search(r"contactor|relay|coil|motor power", identity)
        )

    estops = [part for part in world_parts if true_estop(part)]
    for estop in estops:
        estop_bounds = _world_aabb(estop)
        chassis_candidates = [part for part in world_parts if part.get("category") in {"structure", "enclosure"}]
        chassis_bounds = _world_aabb(chassis_candidates[0]) if chassis_candidates else None
        if chassis_bounds and (
            estop_bounds["center"]["y"] < chassis_bounds["max"]["y"] - estop_bounds["dimensions"]["y"] * 0.35
            and estop_bounds["center"]["x"] < chassis_bounds["max"]["x"] - estop_bounds["dimensions"]["x"] * 0.35
            and estop_bounds["center"]["x"] > chassis_bounds["min"]["x"] + estop_bounds["dimensions"]["x"] * 0.35
        ):
            warnings.append({
                "code": "PROTOTYPE.ROVER_ESTOP_ACCESS_PROVISIONAL",
                "part_id": estop.get("id"),
                "message": f"{estop.get('name')} is not clearly outside the main chassis footprint; confirm unobstructed human access.",
            })
        for other in world_parts:
            if other is estop or other.get("category") in {"structure", "enclosure", "plate", "mount"}:
                continue
            overlap = _aabb_overlap_depth(estop, other)
            if all(overlap[axis] > 1.5 for axis in ("x", "y", "z")):
                errors.append({
                    "code": "PROTOTYPE.ROVER_ESTOP_OBSTRUCTED",
                    "part_ids": [str(estop.get("id") or ""), str(other.get("id") or "")],
                    "message": f"{estop.get('name')} overlaps {other.get('name')} and lacks an unobstructed exterior operating volume.",
                })

    expected_wheels = 0
    for component in component_lookup.values():
        material = materials.get(str(component.get("part_id") or ""), {})
        if category_profile(component, material).get("category") == "wheel":
            expected_wheels += max(1, int(_finite(component.get("quantity"), 1)))
    if expected_wheels and len(wheels) != expected_wheels:
        errors.append({
            "code": "PROTOTYPE.ROVER_WHEEL_COUNT",
            "message": f"The rover architecture requires {expected_wheels} drive wheels, but the prototype renders {len(wheels)}.",
        })

    wheel_groups: Dict[str, List[Mapping[str, Any]]] = {}
    for wheel in wheels:
        material_ids = _unique_strings(wheel.get("source_material_ids"))
        component_ids = _unique_strings(wheel.get("source_component_ids"))
        key = f"material:{material_ids[0]}" if material_ids else f"component:{component_ids[0]}" if component_ids else "drive_wheels"
        wheel_groups.setdefault(key, []).append(wheel)

    for group, group_wheels in wheel_groups.items():
        if len(group_wheels) < 2:
            continue
        reference = _as_mapping(group_wheels[0].get("dimensions"))
        reference_tuple = tuple(_positive(reference.get(axis), 1.0) for axis in ("x", "y", "z"))
        mismatched = []
        for wheel in group_wheels[1:]:
            dimensions = _as_mapping(wheel.get("dimensions"))
            values = tuple(_positive(dimensions.get(axis), 1.0) for axis in ("x", "y", "z"))
            if any(abs(value - expected) > max(0.75, expected * 0.015) for value, expected in zip(values, reference_tuple)):
                mismatched.append(str(wheel.get("id") or ""))
        if mismatched:
            errors.append({
                "code": "PROTOTYPE.ROVER_WHEEL_GEOMETRY_INCONSISTENT",
                "part_ids": [str(item.get("id") or "") for item in group_wheels],
                "message": f"Repeated wheels from {group} must share one diameter and tread width; mismatched instances: {', '.join(mismatched)}.",
            })

        canonical_dimensions: Dict[str, float] | None = None
        for source_component_id in _unique_strings(group_wheels[0].get("source_component_ids")):
            component = component_lookup.get(source_component_id)
            if not component:
                continue
            candidate, source, _ = _component_dimensions(
                component,
                materials.get(str(component.get("part_id") or ""), {}),
                "wheel",
            )
            if source != "estimated":
                canonical_dimensions = candidate
                break
        if canonical_dimensions:
            for wheel in group_wheels:
                dimensions = _as_mapping(wheel.get("dimensions"))
                if any(
                    abs(_positive(dimensions.get(axis), 1.0) - _positive(canonical_dimensions.get(axis), 1.0))
                    > max(1.0, _positive(canonical_dimensions.get(axis), 1.0) * 0.03)
                    for axis in ("x", "y", "z")
                ):
                    warnings.append({
                        "code": "PROTOTYPE.ROVER_WHEEL_CATALOG_DIMENSION_DEVIATION",
                        "part_id": wheel.get("id"),
                        "message": f"{wheel.get('name')} does not match the selected wheel's parsed catalog dimensions.",
                    })

    for wheel in wheels:
        dimensions = _as_mapping(wheel.get("dimensions"))
        position = _as_mapping(_as_mapping(wheel.get("transform")).get("position"))
        ground_error = _finite(position.get("z")) - _positive(dimensions.get("z"), 1.0) / 2.0
        if abs(ground_error) > 2.0:
            errors.append({
                "code": "PROTOTYPE.ROVER_WHEEL_GROUND_PLANE",
                "part_id": wheel.get("id"),
                "message": f"{wheel.get('name')} misses the common ground plane by {round(ground_error, 2)} mm.",
            })
        original = original_by_id.get(str(wheel.get("id") or ""), {})
        parent_id = str(original.get("parent_id") or "")
        if parent_id not in motor_ids:
            errors.append({
                "code": "PROTOTYPE.ROVER_WHEEL_NOT_MOTOR_MOUNTED",
                "part_id": wheel.get("id"),
                "message": f"{wheel.get('name')} must be parented to its corresponding drive motor.",
            })
            continue
        motor = world_by_id.get(parent_id, {})
        motor_position = _as_mapping(_as_mapping(motor.get("transform")).get("position"))
        if abs(_finite(position.get("x")) - _finite(motor_position.get("x"))) > 2.0 or abs(_finite(position.get("z")) - _finite(motor_position.get("z"))) > 2.0:
            errors.append({
                "code": "PROTOTYPE.ROVER_MOTOR_WHEEL_AXIS_MISALIGNED",
                "part_id": wheel.get("id"),
                "message": f"{wheel.get('name')} is not coaxial with its drive motor.",
            })

    hub_station_map = {
        str(_as_mapping(part.get("metadata")).get("rover_station") or ""): part
        for part in world_parts
        if _as_mapping(part.get("metadata")).get("visual_profile") == "wheel_hub"
        and _as_mapping(part.get("metadata")).get("rover_station")
    }
    wheel_station_names = {
        str(_as_mapping(part.get("metadata")).get("rover_station") or "")
        for part in wheels
        if _as_mapping(part.get("metadata")).get("rover_station")
    }
    missing_hub_stations = sorted(station for station in wheel_station_names if station not in hub_station_map)
    if missing_hub_stations:
        errors.append({
            "code": "PROTOTYPE.ROVER_WHEEL_INTERFACE_NOT_REPRESENTED",
            "part_ids": [str(part.get("id") or "") for part in wheels],
            "message": "The wheel-to-motor torque-transfer envelope is missing at: " + ", ".join(missing_hub_stations) + ".",
        })

    station_map = {
        str(_as_mapping(part.get("metadata")).get("rover_station") or ""): part
        for part in wheels
        if _as_mapping(part.get("metadata")).get("rover_station")
    }
    required_stations = {"front_left", "rear_left", "front_right", "rear_right"}
    if len(wheels) == 4 and set(station_map) != required_stations:
        errors.append({
            "code": "PROTOTYPE.ROVER_WHEEL_STATIONS_INCOMPLETE",
            "message": "A four-wheel rover must identify front-left, rear-left, front-right, and rear-right wheel stations exactly once.",
        })
    elif set(station_map) == required_stations:
        positions = {
            station: _as_mapping(_as_mapping(part.get("transform")).get("position"))
            for station, part in station_map.items()
        }
        span = max(
            max(abs(_finite(position.get("x"))) for position in positions.values()),
            max(abs(_finite(position.get("y"))) for position in positions.values()),
            1.0,
        )
        tolerance = max(2.0, span * 0.025)
        symmetric_checks = (
            ("front_left", "front_right", "x", 1),
            ("rear_left", "rear_right", "x", 1),
            ("front_left", "front_right", "y", -1),
            ("rear_left", "rear_right", "y", -1),
            ("front_left", "rear_left", "y", 1),
            ("front_right", "rear_right", "y", 1),
            ("front_left", "rear_left", "x", -1),
            ("front_right", "rear_right", "x", -1),
        )
        if any(
            abs(_finite(positions[first].get(axis)) - sign * _finite(positions[second].get(axis))) > tolerance
            for first, second, axis, sign in symmetric_checks
        ):
            errors.append({
                "code": "PROTOTYPE.ROVER_WHEEL_LAYOUT_ASYMMETRIC",
                "part_ids": [str(part.get("id") or "") for part in wheels],
                "message": "The four drive-wheel centers are not symmetric about the chassis centerline and wheelbase center.",
            })

    # Brackets and motor stations form one structural relationship.  Validate
    # the relationship rather than trusting a rigid parent joint alone.
    motor_station_map = {
        str(_as_mapping(part.get("metadata")).get("rover_station") or ""): part
        for part in motors
        if _as_mapping(part.get("metadata")).get("rover_station")
    }
    brackets = [
        part for part in world_parts
        if _as_mapping(part.get("metadata")).get("visual_profile") == "motor_bracket"
    ]
    bracket_station_map = {
        str(_as_mapping(part.get("metadata")).get("supports_motor_station")
            or _as_mapping(part.get("metadata")).get("rover_station") or ""): part
        for part in brackets
        if (_as_mapping(part.get("metadata")).get("supports_motor_station")
            or _as_mapping(part.get("metadata")).get("rover_station"))
    }
    if brackets and len(bracket_station_map) != len(brackets):
        errors.append({
            "code": "PROTOTYPE.ROVER_MOTOR_BRACKET_STATION_AMBIGUOUS",
            "message": "Every motor bracket must identify exactly one rover motor station.",
        })
    if brackets and len(brackets) < len(motor_station_map):
        warnings.append({
            "code": "PROTOTYPE.ROVER_MOTOR_SUPPORT_INCOMPLETE",
            "message": f"Only {len(brackets)} motor brackets are represented for {len(motor_station_map)} drive-motor stations.",
        })
    for station, bracket in bracket_station_map.items():
        motor = motor_station_map.get(station)
        if motor is None:
            errors.append({
                "code": "PROTOTYPE.ROVER_MOTOR_BRACKET_ORPHANED",
                "part_id": bracket.get("id"),
                "message": f"{bracket.get('name')} claims station {station}, but no motor occupies that station.",
            })
            continue
        bracket_bounds = _world_aabb(bracket)
        motor_bounds = _world_aabb(motor)
        station_span = max(
            _positive(_as_mapping(bracket.get("dimensions")).get("x"), 50.0),
            _positive(_as_mapping(motor.get("dimensions")).get("x"), 50.0),
        )
        if (
            abs(bracket_bounds["center"]["x"] - motor_bounds["center"]["x"]) > max(5.0, station_span * 0.12)
            or abs(bracket_bounds["center"]["z"] - motor_bounds["center"]["z"]) > max(5.0, motor_bounds["dimensions"]["z"] * 0.18)
        ):
            errors.append({
                "code": "PROTOTYPE.ROVER_MOTOR_BRACKET_STATION_MISALIGNED",
                "part_id": bracket.get("id"),
                "related_part_id": motor.get("id"),
                "message": f"{bracket.get('name')} does not register the motor axis at {station}.",
            })
        side = 1.0 if station.endswith("left") else -1.0
        mounting_gap = (
            motor_bounds["min"]["y"] - bracket_bounds["max"]["y"]
            if side > 0
            else bracket_bounds["min"]["y"] - motor_bounds["max"]["y"]
        )
        if mounting_gap > 8.0 or mounting_gap < -6.0:
            errors.append({
                "code": "PROTOTYPE.ROVER_MOTOR_BRACKET_NOT_SUPPORTING",
                "part_id": bracket.get("id"),
                "related_part_id": motor.get("id"),
                "message": f"{bracket.get('name')} is {round(mounting_gap, 2)} mm from the motor mounting face at {station}; it does not visibly support the motor.",
            })

    # A declared service plane must actually support its child hardware.  This
    # catches the common model failure where a rigid joint exists but a battery
    # or PCB is embedded in, below, or outside the mounting deck.
    service_decks = {
        str(part.get("id") or ""): part for part in world_parts
        if _as_mapping(part.get("metadata")).get("visual_profile") == "service_deck"
    }
    supported_groups: Dict[str, List[Mapping[str, Any]]] = {}
    for world_part in world_parts:
        metadata = _as_mapping(world_part.get("metadata"))
        support_id = str(metadata.get("supported_by") or "")
        if support_id not in service_decks:
            continue
        supported_groups.setdefault(support_id, []).append(world_part)
        original = original_by_id.get(str(world_part.get("id") or ""), {})
        if str(original.get("parent_id") or "") != support_id:
            errors.append({
                "code": "PROTOTYPE.ROVER_SERVICE_PART_NOT_PARENTED_TO_SUPPORT",
                "part_id": world_part.get("id"),
                "related_part_id": support_id,
                "message": f"{world_part.get('name')} declares {service_decks[support_id].get('name')} as its support but is not parented to it.",
            })
        support_bounds = _world_aabb(service_decks[support_id])
        part_bounds = _world_aabb(world_part)
        vertical_gap = part_bounds["min"]["z"] - support_bounds["max"]["z"]
        if vertical_gap < -2.0:
            errors.append({
                "code": "PROTOTYPE.ROVER_SERVICE_PART_INTERSECTS_SUPPORT",
                "part_id": world_part.get("id"),
                "related_part_id": support_id,
                "message": f"{world_part.get('name')} penetrates its mounting surface by {round(abs(vertical_gap), 2)} mm.",
            })
        elif vertical_gap > 25.0:
            errors.append({
                "code": "PROTOTYPE.ROVER_SERVICE_PART_FLOATING",
                "part_id": world_part.get("id"),
                "related_part_id": support_id,
                "message": f"{world_part.get('name')} floats {round(vertical_gap, 2)} mm above its declared mounting surface without a defined support.",
            })
        footprint_tolerance = 4.0
        if any(
            part_bounds["min"][axis] < support_bounds["min"][axis] - footprint_tolerance
            or part_bounds["max"][axis] > support_bounds["max"][axis] + footprint_tolerance
            for axis in ("x", "y")
        ):
            errors.append({
                "code": "PROTOTYPE.ROVER_SERVICE_PART_OUTSIDE_SUPPORT",
                "part_id": world_part.get("id"),
                "related_part_id": support_id,
                "message": f"{world_part.get('name')} extends outside its declared mounting deck footprint.",
            })

    for support_id, supported_parts in supported_groups.items():
        for first_index, first in enumerate(supported_parts):
            for second in supported_parts[first_index + 1:]:
                overlap = _aabb_overlap_depth(first, second)
                if all(overlap[axis] > 1.5 for axis in ("x", "y", "z")):
                    errors.append({
                        "code": "PROTOTYPE.ROVER_SERVICE_COMPONENT_OVERLAP",
                        "part_ids": [str(first.get("id") or ""), str(second.get("id") or "")],
                        "related_part_id": support_id,
                        "message": f"{first.get('name')} and {second.get('name')} overlap on the service deck.",
                    })

    # Sensor rails are calibration datums, not decorative structures.  Require
    # side-correct rails and verify every sensor that claims one is mounted to
    # the correct face within a small bracket/standoff gap.
    sensor_rails = {
        str(_as_mapping(part.get("metadata")).get("sensor_datum") or ""): part
        for part in world_parts
        if _as_mapping(part.get("metadata")).get("visual_profile") == "sensor_rail"
        and _as_mapping(part.get("metadata")).get("sensor_datum")
    }
    for datum, rail in sensor_rails.items():
        rail_center = _world_aabb(rail)["center"]
        if datum == "front" and rail_center["x"] <= 0:
            errors.append({
                "code": "PROTOTYPE.ROVER_FRONT_SENSOR_RAIL_REVERSED",
                "part_id": rail.get("id"),
                "message": "The front sensor datum rail must be on the forward half of the chassis.",
            })
        if datum == "left" and rail_center["y"] <= 0 or datum == "right" and rail_center["y"] >= 0:
            errors.append({
                "code": "PROTOTYPE.ROVER_SIDE_SENSOR_RAIL_SWAPPED",
                "part_id": rail.get("id"),
                "message": f"The {datum} sensor datum rail is placed on the opposite side of the rover.",
            })

    sensor_rail_ids = {str(part.get("id") or "") for part in sensor_rails.values()}
    for sensor in world_parts:
        metadata = _as_mapping(sensor.get("metadata"))
        support_id = str(metadata.get("supported_by") or "")
        if support_id not in sensor_rail_ids:
            continue
        rail = world_by_id.get(support_id)
        if not rail:
            continue
        original = original_by_id.get(str(sensor.get("id") or ""), {})
        if str(original.get("parent_id") or "") != support_id:
            errors.append({
                "code": "PROTOTYPE.ROVER_SENSOR_NOT_PARENTED_TO_DATUM",
                "part_id": sensor.get("id"),
                "related_part_id": support_id,
                "message": f"{sensor.get('name')} claims a sensor datum but is not parented to that rail.",
            })
        datum = str(_as_mapping(rail.get("metadata")).get("sensor_datum") or "")
        direction = str(metadata.get("sensing_direction") or "")
        if datum == "left" and not direction.startswith("left") or datum == "right" and not direction.startswith("right"):
            errors.append({
                "code": "PROTOTYPE.ROVER_SENSOR_DIRECTION_DATUM_MISMATCH",
                "part_id": sensor.get("id"),
                "related_part_id": support_id,
                "message": f"{sensor.get('name')} sensing direction does not match the {datum} datum rail.",
            })
        rail_bounds = _world_aabb(rail)
        sensor_bounds = _world_aabb(sensor)
        if datum == "front":
            face_gap = sensor_bounds["min"]["x"] - rail_bounds["max"]["x"]
        elif datum == "left":
            face_gap = sensor_bounds["min"]["y"] - rail_bounds["max"]["y"]
        else:
            face_gap = rail_bounds["min"]["y"] - sensor_bounds["max"]["y"]
        if face_gap < -3.0 or face_gap > 15.0:
            errors.append({
                "code": "PROTOTYPE.ROVER_SENSOR_NOT_MOUNTED_TO_RAIL_FACE",
                "part_id": sensor.get("id"),
                "related_part_id": support_id,
                "message": f"{sensor.get('name')} is {round(face_gap, 2)} mm from the {datum} sensor-rail face and lacks a plausible mounting relationship.",
            })

    return errors, warnings


def validate_virtual_prototype(prototype: Any, *, architecture: Mapping[str, Any] | None = None) -> Dict[str, Any]:
    source = prototype if isinstance(prototype, Mapping) else {}
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    advisories: List[Dict[str, Any]] = []
    if int(_finite(source.get("version"), 0)) != VIRTUAL_PROTOTYPE_VERSION:
        errors.append({"code": "PROTOTYPE.UNSUPPORTED_VERSION", "message": "Unsupported virtual-prototype schema version."})
    if str(source.get("units") or "") != VIRTUAL_PROTOTYPE_UNITS:
        errors.append({"code": "PROTOTYPE.INVALID_UNITS", "message": "Virtual Prototype units must be millimeters."})
    parts = _as_list(source.get("parts"))
    ids = set()
    parents = {"root_assembly"}
    architecture_ids = {
        str(item.get("id")) for item in _as_list(_as_mapping(architecture or {}).get("components"))
        if isinstance(item, Mapping) and item.get("id")
    }
    for part in parts:
        if not isinstance(part, Mapping):
            errors.append({"code": "PROTOTYPE.INVALID_PART", "message": "Every prototype part must be an object."})
            continue
        part_id = str(part.get("id") or "")
        if not part_id:
            errors.append({"code": "PROTOTYPE.MISSING_PART_ID", "message": "A prototype part is missing its ID."})
            continue
        if part_id in ids:
            errors.append({"code": "PROTOTYPE.DUPLICATE_PART_ID", "part_id": part_id, "message": f"Duplicate prototype part ID: {part_id}."})
        ids.add(part_id)
        parents.add(part_id)
        if part.get("primitive") not in VIRTUAL_PROTOTYPE_PRIMITIVES:
            errors.append({"code": "PROTOTYPE.INVALID_PRIMITIVE", "part_id": part_id, "message": f"Unsupported primitive for {part_id}."})
        dimensions = _as_mapping(part.get("dimensions"))
        for axis in ("x", "y", "z"):
            number = _finite(dimensions.get(axis), -1.0)
            if number <= 0:
                errors.append({"code": "PROTOTYPE.INVALID_DIMENSION", "part_id": part_id, "message": f"{part_id} has an invalid {axis} dimension."})
        transform = _as_mapping(part.get("transform"))
        for group in ("position", "rotation", "scale"):
            values = _as_mapping(transform.get(group))
            for axis in ("x", "y", "z"):
                try:
                    number = float(values.get(axis))
                    valid = math.isfinite(number)
                except (TypeError, ValueError):
                    valid = False
                if not valid:
                    errors.append({"code": "PROTOTYPE.INVALID_TRANSFORM", "part_id": part_id, "message": f"{part_id} has a non-finite {group}.{axis}."})
        transform_space = str(part.get("transform_space") or "auto").lower()
        if transform_space not in {"auto", "local", "world"}:
            errors.append({"code": "PROTOTYPE.INVALID_TRANSFORM_SPACE", "part_id": part_id, "message": f"{part_id} has invalid transform_space {transform_space}."})
        mass = part.get("estimated_mass_kg")
        if mass is not None and _finite(mass, -1.0) < 0:
            errors.append({"code": "PROTOTYPE.INVALID_MASS", "part_id": part_id, "message": f"{part_id} has negative mass."})
        missing_refs = [value for value in _unique_strings(part.get("source_component_ids")) if architecture_ids and value not in architecture_ids]
        if missing_refs:
            warnings.append({"code": "PROTOTYPE.MISSING_SOURCE_REFERENCE", "part_id": part_id, "message": f"{part_id} references missing architecture components: {', '.join(missing_refs)}."})
        if part.get("placement_mode") in {"estimated", "unresolved"}:
            advisories.append({"code": "PROTOTYPE.ESTIMATED_PLACEMENT", "part_id": part_id, "message": f"{part_id} uses estimated placement."})
    for part in parts:
        if not isinstance(part, Mapping):
            continue
        parent_id = str(part.get("parent_id") or "root_assembly")
        if parent_id not in parents:
            errors.append({"code": "PROTOTYPE.MISSING_PARENT", "part_id": part.get("id"), "message": f"Prototype parent {parent_id} does not exist."})
    # Parent-cycle check.
    parent_lookup = {str(part.get("id")): str(part.get("parent_id") or "root_assembly") for part in parts if isinstance(part, Mapping) and part.get("id")}
    for part_id in parent_lookup:
        seen = set()
        current = part_id
        while current in parent_lookup:
            if current in seen:
                errors.append({"code": "PROTOTYPE.PARENT_CYCLE", "part_id": part_id, "message": f"Prototype parent cycle detected at {part_id}."})
                break
            seen.add(current)
            current = parent_lookup[current]
    multirotor_errors, multirotor_warnings = _validate_multirotor_geometry(parts)
    errors.extend(multirotor_errors)
    warnings.extend(multirotor_warnings)
    rover_errors, rover_warnings = _validate_rover_geometry(parts, architecture)
    errors.extend(rover_errors)
    warnings.extend(rover_warnings)
    for region in _as_list(source.get("functional_regions")):
        if not isinstance(region, Mapping):
            errors.append({"code": "PROTOTYPE.INVALID_REGION", "message": "Functional region must be an object."})
            continue
        dimensions = _as_mapping(region.get("dimensions"))
        if any(_finite(dimensions.get(axis), -1.0) <= 0 for axis in ("x", "y", "z")):
            errors.append({"code": "PROTOTYPE.INVALID_REGION_BOUNDS", "region_id": region.get("id"), "message": "Functional region bounds must be positive finite values."})
    if parts:
        cad_model = source.get("cad_model") or derive_cad_model(source)
        cad_validation = validate_cad_model(cad_model, source)
        errors.extend(cad_validation.get("errors", []))
        warnings.extend(cad_validation.get("warnings", []))
        advisories.extend(cad_validation.get("advisories", []))
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "advisories": advisories,
        "counts": {"errors": len(errors), "warnings": len(warnings), "advisories": len(advisories)},
    }


def normalize_or_derive_virtual_prototype(architecture: Mapping[str, Any], raw: Any = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    try:
        raw_map = _as_mapping(raw)
        if raw_map and (int(_finite(raw_map.get("version"), 1)) != VIRTUAL_PROTOTYPE_VERSION or str(raw_map.get("units") or "mm").lower() != "mm"):
            fallback = derive_virtual_prototype(architecture)
            return fallback, {
                "fallback_used": True,
                "validation": validate_virtual_prototype(raw_map, architecture=architecture),
                "notes": ["Unsupported virtual-prototype version or units were replaced with a deterministic fallback assembly."],
            }
        prototype, diagnostics = normalize_virtual_prototype(raw, architecture=architecture)
        validation = validate_virtual_prototype(prototype, architecture=architecture)
        if validation.get("valid"):
            return prototype, {**diagnostics, "validation": validation}
        fallback = derive_virtual_prototype(architecture)
        return fallback, {
            **diagnostics,
            "fallback_used": True,
            "validation": validation,
            "notes": ["Invalid model-authored prototype was replaced with a deterministic fallback assembly."],
        }
    except Exception as error:  # Display artifact failure must never erase a valid architecture.
        fallback = derive_virtual_prototype(architecture)
        return fallback, {
            "fallback_used": True,
            "error": str(error),
            "validation": validate_virtual_prototype(fallback, architecture=architecture),
        }
