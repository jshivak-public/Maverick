"""Canonical roles and endpoint-level electrical signal semantics.

Supply voltage is deliberately separate from signal evidence. Fields such as
voltage, supply_voltage_v, and operating_voltage_domain are never used to
infer logic thresholds in this module.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import math
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from .validate import make_issue


class CanonicalComponentRole(str, Enum):
    COMPUTE = "compute"
    CONTROLLER = "controller"
    SENSOR = "sensor"
    ACTUATOR = "actuator"
    MOTOR = "motor"
    LOAD = "load"
    MOTOR_DRIVER = "motor_driver"
    POWER_SWITCH = "power_switch"
    POWER_CONVERTER = "power_converter"
    COMMUNICATION_BRIDGE = "communication_bridge"
    SAFETY_DEVICE = "safety_device"
    PASSIVE_SUPPORT = "passive_support"
    MECHANICAL_SUPPORT = "mechanical_support"
    THERMAL_SUPPORT = "thermal_support"
    EXTERNAL_BOUNDARY = "external_boundary"
    SOFTWARE_SERVICE = "software_service"


CanonicalRole = CanonicalComponentRole
CANONICAL_COMPONENT_ROLES = tuple(role.value for role in CanonicalComponentRole)
DRIVER_PATH_REQUIRED_ROLES = frozenset({
    CanonicalComponentRole.ACTUATOR,
    CanonicalComponentRole.MOTOR,
    CanonicalComponentRole.LOAD,
})


@dataclass(frozen=True)
class RoleClassification:
    role: Optional[CanonicalComponentRole]
    evidence: str
    confidence: float

    def as_dict(self) -> Dict[str, Any]:
        return {
            "role": self.role.value if self.role else None,
            "evidence": self.evidence,
            "confidence": self.confidence,
        }


def _token(value: Any) -> str:
    return re.sub(
        r"\s+", " ",
        str(value or "").strip().lower().replace("_", " ").replace("-", " "),
    )


def _identity_text(component: Mapping[str, Any]) -> str:
    return _token(" ".join(
        str(component.get(key) or "")
        for key in ("id", "label", "name", "part_id", "exact_part", "model")
    ))


def _category_text(component: Mapping[str, Any]) -> str:
    return _token(" ".join(
        str(component.get(key) or "")
        for key in (
            "normalized_category", "category", "type", "kind",
            "component_kind", "electrical_role",
        )
    ))


def _coerce_role(value: Any) -> Optional[CanonicalComponentRole]:
    if isinstance(value, CanonicalComponentRole):
        return value
    candidate = _token(value).replace(" ", "_")
    candidate = {
        "linux_compute": "compute",
        "computer": "compute",
        "processor": "compute",
        "mcu": "controller",
        "microcontroller": "controller",
        "encoder": "sensor",
        "driver": "motor_driver",
        "motor_controller": "motor_driver",
        "regulator": "power_converter",
        "converter": "power_converter",
        "communication": "communication_bridge",
        "external_interface": "external_boundary",
        "mechanical_structure": "mechanical_support",
        "thermal_management": "thermal_support",
        "passive": "passive_support",
        "software": "software_service",
    }.get(candidate, candidate)
    try:
        return CanonicalComponentRole(candidate)
    except ValueError:
        return None


_INVARIANT_ROLE_PATTERNS: Sequence[
    Tuple[CanonicalComponentRole, str, str]
] = (
    (
        CanonicalComponentRole.SENSOR,
        r"\b(?:quadrature|incremental|absolute|rotary|wheel|shaft|motor)?"
        r"\s*encoder\b",
        "encoder_identity",
    ),
    (
        CanonicalComponentRole.SENSOR,
        r"\b(?:adc(?:\s+input|\s+channel)?|analog\s+to\s+digital|"
        r"temperature sensor|thermal sensor|current sensor|voltage sensor|"
        r"current monitor|voltage monitor|power monitor|monitoring interface|"
        r"logic input)\b",
        "measurement_or_input_identity",
    ),
    (
        CanonicalComponentRole.COMPUTE,
        r"\b(?:linux\s+(?:sbc|computer|host)|single\s+board\s+computer|sbc|"
        r"raspberry\s+pi|jetson|beaglebone|companion computer)\b",
        "linux_compute_identity",
    ),
    (
        CanonicalComponentRole.CONTROLLER,
        r"\b(?:mcu|microcontroller|real\s+time\s+controller|esp(?:32|8266)|"
        r"stm32|rp2040|teensy|arduino)\b",
        "microcontroller_identity",
    ),
    (
        CanonicalComponentRole.COMMUNICATION_BRIDGE,
        r"\b(?:communication|communications|protocol|usb|uart|serial|can|"
        r"rs\s*485|ethernet|wifi|wi\s*fi|bluetooth)\s+"
        r"(?:bridge|adapter|gateway|transceiver|interface)\b",
        "communication_bridge_identity",
    ),
)

_EXACT_CATEGORY_ROLES = {
    "compute": CanonicalComponentRole.COMPUTE,
    "computer": CanonicalComponentRole.COMPUTE,
    "processor": CanonicalComponentRole.COMPUTE,
    "controller": CanonicalComponentRole.CONTROLLER,
    "mcu": CanonicalComponentRole.CONTROLLER,
    "microcontroller": CanonicalComponentRole.CONTROLLER,
    "sensor": CanonicalComponentRole.SENSOR,
    "encoder": CanonicalComponentRole.SENSOR,
    "actuator": CanonicalComponentRole.ACTUATOR,
    "motor": CanonicalComponentRole.MOTOR,
    "load": CanonicalComponentRole.LOAD,
    "motor_driver": CanonicalComponentRole.MOTOR_DRIVER,
    "motor_controller": CanonicalComponentRole.MOTOR_DRIVER,
    "power_switch": CanonicalComponentRole.POWER_SWITCH,
    "switch": CanonicalComponentRole.POWER_SWITCH,
    "power_converter": CanonicalComponentRole.POWER_CONVERTER,
    "regulator": CanonicalComponentRole.POWER_CONVERTER,
    "converter": CanonicalComponentRole.POWER_CONVERTER,
    "communication_bridge": CanonicalComponentRole.COMMUNICATION_BRIDGE,
    "communication_transceiver": CanonicalComponentRole.COMMUNICATION_BRIDGE,
    "communication_controller": CanonicalComponentRole.COMMUNICATION_BRIDGE,
    "safety_device": CanonicalComponentRole.SAFETY_DEVICE,
    "passive": CanonicalComponentRole.PASSIVE_SUPPORT,
    "passive_support": CanonicalComponentRole.PASSIVE_SUPPORT,
    "mechanical_structure": CanonicalComponentRole.MECHANICAL_SUPPORT,
    "mechanical_support": CanonicalComponentRole.MECHANICAL_SUPPORT,
    "thermal_support": CanonicalComponentRole.THERMAL_SUPPORT,
    "external_interface": CanonicalComponentRole.EXTERNAL_BOUNDARY,
    "external_boundary": CanonicalComponentRole.EXTERNAL_BOUNDARY,
    "software": CanonicalComponentRole.SOFTWARE_SERVICE,
    "software_service": CanonicalComponentRole.SOFTWARE_SERVICE,
}

_IDENTITY_ROLE_PATTERNS: Sequence[
    Tuple[CanonicalComponentRole, str, str]
] = (
    (
        CanonicalComponentRole.SOFTWARE_SERVICE,
        r"\b(?:software service|daemon|firmware service|middleware|ros\s*node|"
        r"control service|monitoring service)\b",
        "software_identity",
    ),
    (
        CanonicalComponentRole.THERMAL_SUPPORT,
        r"\b(?:heat\s*sink|heatsink|heat\s*spreader|thermal\s*pad|"
        r"cooling\s+fan|blower|cooling assembly|thermal management)\b",
        "thermal_identity",
    ),
    (
        CanonicalComponentRole.MECHANICAL_SUPPORT,
        r"\b(?:chassis|frame|bracket|mount|enclosure|housing|standoff|"
        r"mechanical support|bearing|shaft support)\b",
        "mechanical_identity",
    ),
    (
        CanonicalComponentRole.SAFETY_DEVICE,
        r"\b(?:emergency\s*stop|e\s*stop|safety\s+(?:relay|interlock|device)|"
        r"watchdog|circuit breaker|fuse|overcurrent protection|"
        r"reverse polarity protection)\b",
        "safety_identity",
    ),
    (
        CanonicalComponentRole.MOTOR_DRIVER,
        r"\b(?:motor\s+(?:driver|controller)|h\s*bridge|half\s+bridge(?:\s+gate)?\s+driver|"
        r"gate\s+driver|electronic speed controller|\besc\b|"
        r"three\s+phase\b[^.;,]{0,80}\binverter|three\s+phase\s+driver|"
        r"servo\s+driver)\b",
        "motor_driver_identity",
    ),
    (
        CanonicalComponentRole.POWER_CONVERTER,
        r"\b(?:(?:buck|boost|buck\s*boost|dc\s*dc|ac\s*dc|voltage)\s+"
        r"(?:converter|regulator)|ldo|power converter|power regulator)\b",
        "power_converter_identity",
    ),
    (
        CanonicalComponentRole.POWER_SWITCH,
        r"\b(?:power\s+switch|load\s+switch|mosfet\s+switch|solid\s+state "
        r"relay|contactor|relay\s+driver|solenoid\s+driver|load\s+driver)\b",
        "power_switch_identity",
    ),
    (
        CanonicalComponentRole.COMMUNICATION_BRIDGE,
        r"\b(?:bridge|gateway|transceiver|network adapter|bus adapter)\b",
        "communication_bridge_identity",
    ),
    (
        CanonicalComponentRole.SENSOR,
        r"\b(?:sensor|detector|transducer|imu|inertial measurement|"
        r"thermistor|limit switch|reed switch|photodiode)\b",
        "sensor_identity",
    ),
    (
        CanonicalComponentRole.COMPUTE,
        r"\b(?:computer|compute module|application processor|host processor)\b",
        "compute_identity",
    ),
    (
        CanonicalComponentRole.CONTROLLER,
        r"\b(?:controller|control processor|real time processor)\b",
        "controller_identity",
    ),
    (
        CanonicalComponentRole.MOTOR,
        r"\b(?:(?:brushed|brushless|bldc|dc|ac|stepper|servo|traction|"
        r"wheel|gear)\s+motor|gearmotor)\b",
        "motor_identity",
    ),
    (
        CanonicalComponentRole.ACTUATOR,
        r"\b(?:actuator|solenoid|valve|pump|linear drive|servo mechanism)\b",
        "actuator_identity",
    ),
    (
        CanonicalComponentRole.LOAD,
        r"\b(?:heater|heating element|lamp|load bank|speaker|physical load)\b",
        "load_identity",
    ),
    (
        CanonicalComponentRole.PASSIVE_SUPPORT,
        r"\b(?:resistor|capacitor|inductor|diode|tvs|varistor|filter|"
        r"termination|pull\s*up|pull\s*down|passive support)\b",
        "passive_identity",
    ),
    (
        CanonicalComponentRole.EXTERNAL_BOUNDARY,
        r"\b(?:external boundary|external interface|user supplied|"
        r"field connector|external connector|environment)\b",
        "external_boundary_identity",
    ),
)


def classify_component_role_detailed(
    component: Mapping[str, Any],
) -> RoleClassification:
    """Classify a component while protecting known non-load identities."""

    if not isinstance(component, Mapping):
        return RoleClassification(None, "not_a_component_mapping", 0.0)
    identity = _identity_text(component)
    category = _category_text(component)
    combined = f"{identity} {category}".strip()

    for field in ("canonical_role", "normalized_role"):
        role = _coerce_role(component.get(field))
        if role:
            return RoleClassification(role, f"explicit_{field}", 1.0)

    # A traction motor may include an integrated quadrature encoder.  The
    # feedback feature does not turn the power-producing component into a
    # sensor.  Require both an actuator/motor category and a motor identity in
    # the stable component/BOM identifiers; a standalone ``wheel_encoder`` or
    # ``motor_shaft_encoder`` still follows the invariant sensor rule below.
    exact_category = _token(
        component.get("normalized_category")
        or component.get("category")
        or component.get("type")
        or component.get("kind")
    ).replace(" ", "_")
    stable_identity = _token(" ".join(
        str(component.get(key) or "") for key in ("id", "part_id")
    ))
    if (
        exact_category in {"actuator", "motor"}
        and re.search(r"\b(?:motor|motors|gearmotor|gearmotors)\b", stable_identity)
        and not re.search(r"\bencoder\b", stable_identity)
    ):
        return RoleClassification(
            CanonicalComponentRole.MOTOR,
            "motor_with_integrated_feedback_identity",
            0.99,
        )

    for role, pattern, evidence in _INVARIANT_ROLE_PATTERNS:
        if re.search(pattern, combined):
            return RoleClassification(role, evidence, 0.99)

    exact = exact_category
    if exact in _EXACT_CATEGORY_ROLES:
        return RoleClassification(
            _EXACT_CATEGORY_ROLES[exact],
            f"structured_category:{exact}",
            0.96,
        )

    for role, pattern, evidence in _IDENTITY_ROLE_PATTERNS:
        if re.search(pattern, identity):
            return RoleClassification(role, evidence, 0.88)

    role = _coerce_role(component.get("role"))
    if role:
        return RoleClassification(role, "exact_legacy_role", 0.8)
    return RoleClassification(None, "insufficient_role_evidence", 0.0)


def classify_component_role(
    component: Mapping[str, Any],
) -> Optional[CanonicalComponentRole]:
    return classify_component_role_detailed(component).role


def normalize_component_role(
    component_or_role: Union[Mapping[str, Any], CanonicalComponentRole, str, None],
) -> Optional[CanonicalComponentRole]:
    if isinstance(component_or_role, Mapping):
        return classify_component_role(component_or_role)
    return _coerce_role(component_or_role)


def _is_passive_mechanical_load_identity(component: Mapping[str, Any]) -> bool:
    """Recognize passive moving hardware that is mechanically, not electrically, driven.

    Generated models occasionally assign ``canonical_role=actuator`` to a
    propeller or wheel because it contributes to motion.  The physical actuator
    is the motor/servo; the propeller, wheel, belt, gear, or linkage is a passive
    mechanical load.  Stable object identity is authoritative over that stale
    role, while motor/driver identities are explicitly excluded.
    """
    identity = _token(" ".join(
        str(component.get(key) or "")
        for key in (
            "id", "label", "name", "part_id", "exact_part", "model",
            "normalized_category", "category", "type", "kind",
        )
    ))
    if re.search(r"\b(?:motor|servo|actuator|driver|esc|electronic speed controller)\b", identity):
        # A category such as "Actuator" is not object identity.  Remove that
        # generic token and re-evaluate the concrete name/ID below.
        concrete = _token(" ".join(
            str(component.get(key) or "")
            for key in ("id", "label", "name", "part_id", "exact_part", "model")
        ))
        if re.search(r"\b(?:motor|servo|driver|esc|electronic speed controller)\b", concrete):
            return False
        identity = concrete
    return bool(re.search(
        r"\b(?:propeller(?:s)?|props?|rotor blade(?:s)?|fan blade(?:s)?|"
        r"wheel(?:s)?|tire(?:s)?|pulley|pulleys|gear(?:s)?|belt(?:s)?|"
        r"chain(?:s)?|linkage(?:s)?|mechanical load)\b",
        identity,
    ))


def component_requires_driver_path(
    component_or_role: Union[Mapping[str, Any], CanonicalComponentRole, str, None],
) -> bool:
    """Only actual electrical actuators, motors, and loads need driver paths."""

    if isinstance(component_or_role, Mapping) and _is_passive_mechanical_load_identity(component_or_role):
        return False
    return normalize_component_role(component_or_role) in DRIVER_PATH_REQUIRED_ROLES


requires_driver_path = component_requires_driver_path
is_driver_path_required = component_requires_driver_path


def components_requiring_driver_paths(
    architecture_or_components: Union[Mapping[str, Any], Iterable[Mapping[str, Any]]],
) -> List[str]:
    if isinstance(architecture_or_components, Mapping):
        components = architecture_or_components.get("components") or []
    else:
        components = architecture_or_components
    return [
        str(component.get("id"))
        for component in components
        if isinstance(component, Mapping)
        and component.get("id") not in (None, "")
        and component_requires_driver_path(component)
    ]


LEGACY_LOGIC_EVIDENCE_CONFIDENCE = 0.35
SIGNAL_SEMANTICS_VERSION = "1.0"

INTERFACE_SIGNAL_FIELDS: Tuple[str, ...] = (
    "power_input_range_v",
    "power_output_range_v",
    "digital_output_low_max_v",
    "digital_output_high_min_v",
    "digital_output_high_max_v",
    "digital_input_low_max_v",
    "digital_input_high_min_v",
    "digital_input_absolute_max_v",
    "logic_family",
    "open_drain",
    "pullup_voltage_v",
    "analog_output_min_v",
    "analog_output_max_v",
    "analog_input_min_v",
    "analog_input_max_v",
    "analog_input_absolute_max_v",
    "tolerant_voltage_range_v",
    "evidence",
    "confidence",
)

_RANGE_FIELDS = {
    "power_input_range_v", "power_output_range_v", "tolerant_voltage_range_v",
}
_SCALAR_FIELDS = {
    "digital_output_low_max_v",
    "digital_output_high_min_v",
    "digital_output_high_max_v",
    "digital_input_low_max_v",
    "digital_input_high_min_v",
    "digital_input_absolute_max_v",
    "pullup_voltage_v",
    "analog_output_min_v",
    "analog_output_max_v",
    "analog_input_min_v",
    "analog_input_max_v",
    "analog_input_absolute_max_v",
    "digital_output_absolute_max_v",
    "analog_input_absolute_min_v",
}
_SIGNAL_ONLY_FIELDS = _SCALAR_FIELDS | {
    "logic_family", "open_drain", "tolerant_voltage_range_v", "logic_voltage_v",
}
_FIELD_ALIASES: Dict[str, Tuple[str, ...]] = {
    "power_input_range_v": ("power_input_range_v", "input_power_range_v"),
    "power_output_range_v": ("power_output_range_v", "output_power_range_v"),
    "digital_output_low_max_v": (
        "digital_output_low_max_v", "output_low_max_v", "vol_max_v",
    ),
    "digital_output_high_min_v": (
        "digital_output_high_min_v", "output_high_min_v", "voh_min_v",
    ),
    "digital_output_high_max_v": (
        "digital_output_high_max_v", "output_high_max_v", "voh_max_v",
    ),
    "digital_input_low_max_v": (
        "digital_input_low_max_v", "input_low_max_v", "vil_max_v",
    ),
    "digital_input_high_min_v": (
        "digital_input_high_min_v", "input_high_min_v", "vih_min_v",
    ),
    "digital_input_absolute_max_v": (
        "digital_input_absolute_max_v", "input_absolute_max_v", "input_abs_max_v",
    ),
    "digital_output_absolute_max_v": (
        "digital_output_absolute_max_v", "output_absolute_max_v", "output_abs_max_v",
    ),
    "logic_family": ("logic_family",),
    "open_drain": ("open_drain", "open_collector"),
    "pullup_voltage_v": ("pullup_voltage_v", "pull_up_voltage_v", "pullup_v"),
    "analog_output_min_v": ("analog_output_min_v", "output_range_min_v"),
    "analog_output_max_v": ("analog_output_max_v", "output_range_max_v"),
    "analog_input_min_v": ("analog_input_min_v", "input_range_min_v"),
    "analog_input_max_v": ("analog_input_max_v", "input_range_max_v"),
    "analog_input_absolute_min_v": (
        "analog_input_absolute_min_v", "analog_input_abs_min_v",
    ),
    "analog_input_absolute_max_v": (
        "analog_input_absolute_max_v", "analog_input_abs_max_v",
    ),
    "tolerant_voltage_range_v": (
        "tolerant_voltage_range_v", "voltage_tolerance_range_v",
    ),
    "confidence": ("confidence",),
}


def _voltage_numbers(value: Any) -> List[float]:
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        number = float(value)
        return [number] if math.isfinite(number) else []
    if isinstance(value, Mapping):
        result: List[float] = []
        for key in (
            "min_v", "minimum_v", "min", "lower_v", "lower", "nominal_v",
            "value_v", "value", "max_v", "maximum_v", "max", "upper_v", "upper",
        ):
            if key in value:
                result.extend(_voltage_numbers(value.get(key)))
        return result
    if isinstance(value, (list, tuple, set)):
        result = []
        for item in value:
            result.extend(_voltage_numbers(item))
        return result
    text = str(value).replace("\u2013", "-").replace("\u2014", "-")
    text = re.sub(r"(?<=\d)\s*-\s*(?=\d)", " to ", text)
    result = []
    for raw in re.findall(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)", text):
        try:
            number = float(raw)
        except ValueError:
            continue
        if math.isfinite(number):
            result.append(number)
    return result


def _voltage_range(
    value: Any,
    *,
    scalar_is_ceiling: bool = False,
) -> Optional[Tuple[float, float]]:
    if isinstance(value, Mapping):
        lows: List[float] = []
        highs: List[float] = []
        for key in ("min_v", "minimum_v", "min", "lower_v", "lower"):
            lows.extend(_voltage_numbers(value.get(key)))
        for key in ("max_v", "maximum_v", "max", "upper_v", "upper"):
            highs.extend(_voltage_numbers(value.get(key)))
        if lows and highs:
            return (min(lows[0], highs[-1]), max(lows[0], highs[-1]))
    values = _voltage_numbers(value)
    if not values:
        return None
    if len(values) == 1:
        return (0.0, values[0]) if scalar_is_ceiling else (values[0], values[0])
    return (min(values), max(values))


def _voltage_scalar(value: Any, field: str) -> Optional[float]:
    values = _voltage_numbers(value)
    if not values:
        return None
    if field.endswith("_min_v") and "low_max" not in field:
        return min(values)
    return max(values)


def _coerce_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    text = _token(value)
    if text in {"true", "yes", "1", "open drain", "open collector"}:
        return True
    if text in {"false", "no", "0", "push pull", "totem pole"}:
        return False
    return None


def _mapping_sources(endpoint: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    sources: List[Mapping[str, Any]] = [endpoint]
    for key in (
        "signal_semantics", "electrical_signal", "electrical_characteristics",
        "provided_properties", "required_properties",
    ):
        value = endpoint.get(key)
        if isinstance(value, Mapping):
            sources.append(value)
    return sources


def _lookup_field(endpoint: Mapping[str, Any], field: str) -> Any:
    for source in _mapping_sources(endpoint):
        for alias in _FIELD_ALIASES.get(field, (field,)):
            if source.get(alias) not in (None, "", [], {}):
                return source.get(alias)
    return None


def _is_explicit_signal_endpoint(endpoint: Mapping[str, Any]) -> bool:
    kind = _token(
        endpoint.get("interface_kind")
        or endpoint.get("kind")
        or endpoint.get("classification")
        or endpoint.get("signal_type")
    ).replace(" ", "_")
    if kind in {"data", "control", "signal", "digital", "analog", "logic", "communication"}:
        return True
    if kind in {
        "resource", "power", "power_input", "power_output", "power_source",
        "ground", "return", "mechanical", "thermal",
    }:
        return False
    if endpoint.get("protocol") not in (None, ""):
        return True
    return (
        any(_lookup_field(endpoint, field) not in (None, "") for field in _SIGNAL_ONLY_FIELDS)
        or any(
            source.get("logic_level") not in (None, "")
            for source in _mapping_sources(endpoint)
        )
    )


def _legacy_logic_voltage(component: Mapping[str, Any]) -> Any:
    if component.get("logic_voltage_v") not in (None, ""):
        return component.get("logic_voltage_v")
    metadata = component.get("protocol_metadata")
    if isinstance(metadata, Mapping):
        return metadata.get("logic_voltage_v")
    return None


def _as_evidence_list(value: Any) -> List[Any]:
    if value in (None, "", [], {}):
        return []
    if isinstance(value, (list, tuple)):
        return [deepcopy(item) for item in value]
    return [deepcopy(value)]


def normalize_endpoint_signal_semantics(
    component: Mapping[str, Any],
    endpoint: Mapping[str, Any],
) -> Dict[str, Any]:
    """Return an endpoint copy with canonical, endpoint-local signal fields."""

    normalized = deepcopy(dict(endpoint))
    evidence = _as_evidence_list(endpoint.get("evidence"))
    explicit_semantics = False

    for field in INTERFACE_SIGNAL_FIELDS:
        if field in {"evidence", "confidence"}:
            continue
        raw = _lookup_field(endpoint, field)
        if raw in (None, ""):
            continue
        if field in _RANGE_FIELDS:
            value = _voltage_range(
                raw, scalar_is_ceiling=field == "tolerant_voltage_range_v",
            )
            if value:
                normalized[field] = [value[0], value[1]]
                explicit_semantics = True
        elif field in _SCALAR_FIELDS:
            value = _voltage_scalar(raw, field)
            if value is not None:
                normalized[field] = value
                explicit_semantics = True
        elif field == "open_drain":
            value = _coerce_bool(raw)
            if value is not None:
                normalized[field] = value
                explicit_semantics = True
        elif field == "logic_family":
            normalized[field] = str(raw).strip()
            explicit_semantics = True

    for field in ("digital_output_absolute_max_v", "analog_input_absolute_min_v"):
        value = _voltage_scalar(_lookup_field(endpoint, field), field)
        if value is not None:
            normalized[field] = value
            explicit_semantics = True

    confidence = _voltage_numbers(_lookup_field(endpoint, "confidence"))
    if confidence:
        normalized["confidence"] = min(1.0, max(0.0, confidence[0]))

    endpoint_logic = _lookup_field(endpoint, "logic_voltage_v")
    # Endpoint-local I/O-bank evidence is stronger than a component-wide logic
    # default.  Pattern-compiled FPGA buses deliberately mix 1.2/1.35/1.8/3.3 V
    # banks on one controller; after a service projection the endpoint's
    # explicit logic_voltage_v may be absent while its voltage domain and
    # thresholds remain intact. Recover that local value before considering a
    # legacy component-level migration.
    strong_digital_fields = (
        "digital_output_low_max_v", "digital_output_high_min_v",
        "digital_output_high_max_v", "digital_output_absolute_max_v",
        "digital_input_low_max_v", "digital_input_high_min_v",
        "digital_input_absolute_max_v",
    )
    local_logic_range: Optional[Tuple[float, float]] = None
    if any(_lookup_field(endpoint, field) not in (None, "") for field in strong_digital_fields):
        for field in ("operating_voltage_domain", "voltage_domain"):
            local_logic_range = _voltage_range(endpoint.get(field))
            if local_logic_range:
                break
    if endpoint_logic in (None, "") and local_logic_range:
        endpoint_logic = (
            local_logic_range[0]
            if local_logic_range[0] == local_logic_range[1]
            else [local_logic_range[0], local_logic_range[1]]
        )
        normalized["logic_voltage_source"] = "endpoint_voltage_domain"
        if not any(
            isinstance(item, Mapping)
            and item.get("source") == "endpoint.voltage_domain"
            for item in evidence
        ):
            evidence.append({
                "kind": "derivation",
                "status": "endpoint_local",
                "source": "endpoint.voltage_domain",
                "target": "endpoint.logic_voltage_v",
                "value": deepcopy(endpoint_logic),
                "verified": True,
            })
    if endpoint_logic in (None, ""):
        for source in _mapping_sources(endpoint):
            if source.get("logic_level") not in (None, ""):
                endpoint_logic = source.get("logic_level")
                break
    endpoint_logic_range = _voltage_range(endpoint_logic)
    if endpoint_logic_range:
        normalized["logic_voltage_v"] = (
            endpoint_logic_range[0]
            if endpoint_logic_range[0] == endpoint_logic_range[1]
            else [endpoint_logic_range[0], endpoint_logic_range[1]]
        )
        explicit_semantics = True

    migrated = False
    if "logic_voltage_v" not in normalized and _is_explicit_signal_endpoint(endpoint):
        legacy_range = _voltage_range(_legacy_logic_voltage(component))
        if legacy_range:
            normalized["logic_voltage_v"] = (
                legacy_range[0]
                if legacy_range[0] == legacy_range[1]
                else [legacy_range[0], legacy_range[1]]
            )
            evidence.append({
                "kind": "migration",
                "status": "migrated_unverified",
                "source": "legacy_component.logic_voltage_v",
                "target": "endpoint.logic_voltage_v",
                "value": deepcopy(normalized["logic_voltage_v"]),
                "confidence": LEGACY_LOGIC_EVIDENCE_CONFIDENCE,
                "verified": False,
            })
            normalized["logic_voltage_migrated"] = True
            migrated = True
            if not explicit_semantics:
                normalized["confidence"] = min(
                    float(normalized.get("confidence", 1.0)),
                    LEGACY_LOGIC_EVIDENCE_CONFIDENCE,
                )

    if evidence:
        normalized["evidence"] = evidence
    if explicit_semantics or migrated:
        normalized["signal_semantics_version"] = SIGNAL_SEMANTICS_VERSION
    return normalized


extract_endpoint_signal_semantics = normalize_endpoint_signal_semantics


def normalize_component_signal_interfaces(
    component: Mapping[str, Any],
) -> Dict[str, Any]:
    normalized = deepcopy(dict(component))
    normalized["typed_interfaces"] = [
        normalize_endpoint_signal_semantics(component, interface)
        if isinstance(interface, Mapping) else deepcopy(interface)
        for interface in component.get("typed_interfaces") or []
    ]
    return normalized


def normalize_architecture_interface_semantics(
    architecture: Mapping[str, Any],
) -> Dict[str, Any]:
    normalized = deepcopy(dict(architecture))
    components: List[Any] = []
    for component in architecture.get("components") or []:
        if not isinstance(component, Mapping):
            components.append(deepcopy(component))
            continue
        item = normalize_component_signal_interfaces(component)
        classification = classify_component_role_detailed(component)
        if classification.role:
            item["canonical_role"] = classification.role.value
            item["canonical_role_evidence"] = {
                "source": classification.evidence,
                "confidence": classification.confidence,
            }
        components.append(item)
    normalized["components"] = components
    return normalized


IssueList = List[Dict[str, Any]]


def _issue(
    rule_id: str,
    severity: str,
    subject_id: str,
    message: str,
    *,
    required_fields: Sequence[str] = (),
    evidence: Sequence[Any] = (),
    source_component_id: str = "",
    target_component_id: str = "",
    source_interface_id: str = "",
    target_interface_id: str = "",
    connection_id: str = "",
    suggested_resolution: str = "",
) -> Dict[str, Any]:
    common = {
        "rule_id": rule_id,
        "code": rule_id,
        "repairability": (
            "needs_lookup" if severity == "verification" else "not_repairable"
        ),
        "affected_ids": [
            value for value in (source_component_id, target_component_id) if value
        ],
        "interface_ids": [
            value for value in (source_interface_id, target_interface_id) if value
        ],
        "connection_ids": [connection_id] if connection_id else [],
        "suggested_resolution": suggested_resolution,
    }
    item = make_issue(
        rule_id,
        severity,
        "interface_semantics",
        "connection" if connection_id else "interface_pair",
        subject_id,
        message,
        required_fields=list(required_fields),
        evidence=list(evidence),
        **common,
    )
    item.update({"id": rule_id, "rule_id": rule_id, "code": rule_id})
    return item


def _endpoint_mode(endpoint: Mapping[str, Any]) -> str:
    analog_fields = {
        "analog_output_min_v", "analog_output_max_v", "analog_input_min_v",
        "analog_input_max_v", "analog_input_absolute_min_v",
        "analog_input_absolute_max_v",
    }
    digital_fields = {
        "digital_output_low_max_v", "digital_output_high_min_v",
        "digital_output_high_max_v", "digital_output_absolute_max_v",
        "digital_input_low_max_v", "digital_input_high_min_v",
        "digital_input_absolute_max_v", "logic_family", "logic_voltage_v",
        "open_drain", "pullup_voltage_v",
    }
    if any(endpoint.get(field) not in (None, "") for field in analog_fields):
        return "analog"
    if any(endpoint.get(field) not in (None, "") for field in digital_fields):
        return "digital"
    marker_text = _token(" ".join(
        str(value or "")
        for value in (
            endpoint.get("signal_type"), endpoint.get("interface_kind"),
            endpoint.get("kind"), endpoint.get("protocol"),
            endpoint.get("interface_role"), endpoint.get("signal_role"),
            " ".join(str(item) for item in endpoint.get("signal_roles") or []),
            endpoint.get("name"), endpoint.get("pin"),
        )
    ))
    # Protocol and conductor roles are more specific than a normalized generic
    # ``data`` interface kind.  This prevents an explicit ADC/AOUT endpoint
    # from becoming digital merely because a legacy adapter grouped all
    # information-domain endpoints under ``data``.
    if re.search(
        r"\b(?:digital|logic|gpio|pwm|i2c|spi|uart|usart|can tx|can rx|"
        r"open drain|open collector)\b",
        marker_text,
    ):
        return "digital"
    if re.search(r"\b(?:analog|adc|dac|aout|ain)\b", marker_text):
        return "analog"
    return ""


def _number(endpoint: Mapping[str, Any], field: str) -> Optional[float]:
    return _voltage_scalar(endpoint.get(field), field)


def _range(
    endpoint: Mapping[str, Any],
    field: str,
    *,
    scalar_is_ceiling: bool = False,
) -> Optional[Tuple[float, float]]:
    return _voltage_range(
        endpoint.get(field), scalar_is_ceiling=scalar_is_ceiling,
    )


def _confidence(endpoint: Mapping[str, Any]) -> float:
    values = _voltage_numbers(endpoint.get("confidence"))
    return min(1.0, max(0.0, values[0])) if values else 1.0


def _severity(
    source: Mapping[str, Any],
    target: Mapping[str, Any],
) -> str:
    return (
        "structural_blocker"
        if min(_confidence(source), _confidence(target)) >= 0.9
        else "verification"
    )


def _subject(
    connection_id: str,
    source_interface_id: str,
    target_interface_id: str,
) -> str:
    return (
        connection_id
        or f"{source_interface_id or 'source'}->{target_interface_id or 'target'}"
    )


def _validate_push_pull(
    source: Mapping[str, Any],
    target: Mapping[str, Any],
    *,
    include_unknown: bool,
    common: Mapping[str, str],
) -> IssueList:
    issues: IssueList = []
    subject = _subject(
        common["connection_id"],
        common["source_interface_id"],
        common["target_interface_id"],
    )
    severity = _severity(source, target)
    values = {
        "digital_output_low_max_v": _number(source, "digital_output_low_max_v"),
        "digital_input_low_max_v": _number(target, "digital_input_low_max_v"),
        "digital_output_high_min_v": _number(source, "digital_output_high_min_v"),
        "digital_input_high_min_v": _number(target, "digital_input_high_min_v"),
        "digital_output_high_max_v": _number(source, "digital_output_high_max_v"),
        "digital_input_absolute_max_v": _number(
            target, "digital_input_absolute_max_v",
        ),
    }
    vol = values["digital_output_low_max_v"]
    vil = values["digital_input_low_max_v"]
    voh_min = values["digital_output_high_min_v"]
    vih = values["digital_input_high_min_v"]
    voh_max = values["digital_output_high_max_v"]
    abs_max = values["digital_input_absolute_max_v"]

    if vol is not None and vil is not None and vol > vil:
        issues.append(_issue(
            "SIGNAL.DIGITAL_LOW_THRESHOLD_INCOMPATIBLE",
            severity,
            subject,
            f"Source low output can reach {vol:g} V, above the receiver's "
            f"{vil:g} V maximum low threshold.",
            required_fields=[
                "digital_output_low_max_v", "digital_input_low_max_v",
            ],
            evidence=[{"source_low_max_v": vol, "receiver_low_max_v": vil}],
            suggested_resolution=(
                "Select compatible thresholds or add signal conditioning."
            ),
            **common,
        ))
    if voh_min is not None and vih is not None and voh_min < vih:
        issues.append(_issue(
            "SIGNAL.DIGITAL_HIGH_THRESHOLD_INCOMPATIBLE",
            severity,
            subject,
            f"Source high output is guaranteed only to {voh_min:g} V, below "
            f"the receiver's {vih:g} V minimum high threshold.",
            required_fields=[
                "digital_output_high_min_v", "digital_input_high_min_v",
            ],
            evidence=[{"source_high_min_v": voh_min, "receiver_high_min_v": vih}],
            suggested_resolution=(
                "Select compatible thresholds or add a qualified level translator."
            ),
            **common,
        ))
    if voh_max is not None and abs_max is not None and voh_max > abs_max:
        issues.append(_issue(
            "SIGNAL.DIGITAL_ABSOLUTE_MAX_EXCEEDED",
            severity,
            subject,
            f"Source high output can reach {voh_max:g} V, above the receiver's "
            f"{abs_max:g} V absolute maximum.",
            required_fields=[
                "digital_output_high_max_v", "digital_input_absolute_max_v",
            ],
            evidence=[{"source_high_max_v": voh_max, "receiver_abs_max_v": abs_max}],
            suggested_resolution=(
                "Add level conditioning or select a tolerant receiver."
            ),
            **common,
        ))
    missing = [field for field, value in values.items() if value is None]
    if include_unknown and missing:
        issues.append(_issue(
            "SIGNAL.DIGITAL_CHARACTERISTICS_UNKNOWN",
            "verification",
            subject,
            "Digital push-pull compatibility cannot be fully proven until "
            "threshold and absolute-maximum fields are known.",
            required_fields=missing,
            evidence=[{"known_fields": {
                field: value for field, value in values.items() if value is not None
            }}],
            **common,
        ))
    return issues


def _validate_open_drain(
    source: Mapping[str, Any],
    target: Mapping[str, Any],
    *,
    include_unknown: bool,
    common: Mapping[str, str],
) -> IssueList:
    issues: IssueList = []
    subject = _subject(
        common["connection_id"],
        common["source_interface_id"],
        common["target_interface_id"],
    )
    severity = _severity(source, target)
    source_pullup = _number(source, "pullup_voltage_v")
    target_pullup = _number(target, "pullup_voltage_v")
    if (
        source_pullup is not None
        and target_pullup is not None
        and not math.isclose(source_pullup, target_pullup, abs_tol=0.05)
    ):
        issues.append(_issue(
            "SIGNAL.OPEN_DRAIN_PULLUP_CONFLICT",
            severity,
            subject,
            f"Open-drain endpoints declare conflicting pull-ups "
            f"({source_pullup:g} V and {target_pullup:g} V).",
            required_fields=["pullup_voltage_v"],
            evidence=[{
                "source_pullup_voltage_v": source_pullup,
                "target_pullup_voltage_v": target_pullup,
            }],
            **common,
        ))
    pullup = source_pullup if source_pullup is not None else target_pullup
    if pullup is None:
        issues.append(_issue(
            "SIGNAL.OPEN_DRAIN_PULLUP_MISSING",
            severity,
            subject,
            "The open-drain signal has no represented pull-up voltage, so its "
            "high state is undefined.",
            required_fields=["pullup_voltage_v"],
            suggested_resolution=(
                "Represent the pull-up component and rail on the endpoint contract."
            ),
            **common,
        ))
        return issues

    vol = _number(source, "digital_output_low_max_v")
    vil = _number(target, "digital_input_low_max_v")
    vih = _number(target, "digital_input_high_min_v")
    abs_max = _number(target, "digital_input_absolute_max_v")
    if vol is not None and vil is not None and vol > vil:
        issues.append(_issue(
            "SIGNAL.DIGITAL_LOW_THRESHOLD_INCOMPATIBLE",
            severity,
            subject,
            f"Open-drain low output can reach {vol:g} V, above the receiver's "
            f"{vil:g} V maximum low threshold.",
            required_fields=[
                "digital_output_low_max_v", "digital_input_low_max_v",
            ],
            evidence=[{"source_low_max_v": vol, "receiver_low_max_v": vil}],
            **common,
        ))
    if vih is not None and pullup < vih:
        issues.append(_issue(
            "SIGNAL.OPEN_DRAIN_HIGH_THRESHOLD_INCOMPATIBLE",
            severity,
            subject,
            f"The {pullup:g} V pull-up cannot meet the receiver's {vih:g} V "
            "minimum high threshold.",
            required_fields=["pullup_voltage_v", "digital_input_high_min_v"],
            evidence=[{"pullup_voltage_v": pullup, "receiver_high_min_v": vih}],
            **common,
        ))
    if abs_max is not None and pullup > abs_max:
        issues.append(_issue(
            "SIGNAL.DIGITAL_ABSOLUTE_MAX_EXCEEDED",
            severity,
            subject,
            f"The {pullup:g} V pull-up exceeds the receiver's {abs_max:g} V "
            "absolute maximum.",
            required_fields=[
                "pullup_voltage_v", "digital_input_absolute_max_v",
            ],
            evidence=[{"pullup_voltage_v": pullup, "receiver_abs_max_v": abs_max}],
            **common,
        ))

    missing_tolerance: List[str] = []
    for endpoint_name, endpoint in (("source", source), ("target", target)):
        tolerance = _range(
            endpoint, "tolerant_voltage_range_v", scalar_is_ceiling=True,
        )
        if tolerance is None:
            missing_tolerance.append(
                f"{endpoint_name}.tolerant_voltage_range_v",
            )
        elif not tolerance[0] <= pullup <= tolerance[1]:
            issues.append(_issue(
                "SIGNAL.OPEN_DRAIN_TOLERANCE_EXCEEDED",
                severity,
                subject,
                f"The {pullup:g} V pull-up is outside the {endpoint_name} "
                f"endpoint's tolerated range {tolerance} V.",
                required_fields=[
                    "pullup_voltage_v", "tolerant_voltage_range_v",
                ],
                evidence=[{
                    "endpoint": endpoint_name,
                    "pullup_voltage_v": pullup,
                    "tolerant_voltage_range_v": tolerance,
                }],
                **common,
            ))
    missing = list(missing_tolerance)
    for field, value in (
        ("source.digital_output_low_max_v", vol),
        ("target.digital_input_low_max_v", vil),
        ("target.digital_input_high_min_v", vih),
        ("target.digital_input_absolute_max_v", abs_max),
    ):
        if value is None:
            missing.append(field)
    if include_unknown and missing:
        issues.append(_issue(
            "SIGNAL.OPEN_DRAIN_CHARACTERISTICS_UNKNOWN",
            "verification",
            subject,
            "Open-drain compatibility cannot be fully proven until pull-up "
            "tolerance and threshold evidence is complete.",
            required_fields=missing,
            evidence=[{"pullup_voltage_v": pullup}],
            **common,
        ))
    return issues


def _validate_analog(
    source: Mapping[str, Any],
    target: Mapping[str, Any],
    *,
    include_unknown: bool,
    common: Mapping[str, str],
) -> IssueList:
    issues: IssueList = []
    subject = _subject(
        common["connection_id"],
        common["source_interface_id"],
        common["target_interface_id"],
    )
    severity = _severity(source, target)
    source_min = _number(source, "analog_output_min_v")
    source_max = _number(source, "analog_output_max_v")
    input_min = _number(target, "analog_input_min_v")
    input_max = _number(target, "analog_input_max_v")
    abs_min = _number(target, "analog_input_absolute_min_v")
    abs_max = _number(target, "analog_input_absolute_max_v")
    source_range = (
        (min(source_min, source_max), max(source_min, source_max))
        if source_min is not None and source_max is not None else None
    )
    input_range = (
        (min(input_min, input_max), max(input_min, input_max))
        if input_min is not None and input_max is not None else None
    )

    if source_range and input_range and not (
        input_range[0] <= source_range[0]
        and source_range[1] <= input_range[1]
    ):
        issues.append(_issue(
            "SIGNAL.ANALOG_INPUT_RANGE_INCOMPATIBLE",
            severity,
            subject,
            f"Analog source range {source_range} V is not fully contained in "
            f"the receiver's valid input range {input_range} V.",
            required_fields=[
                "analog_output_min_v", "analog_output_max_v",
                "analog_input_min_v", "analog_input_max_v",
            ],
            evidence=[{
                "analog_output_range_v": source_range,
                "analog_input_valid_range_v": input_range,
            }],
            suggested_resolution=(
                "Select a compatible input or add attenuation, offset, or clamping."
            ),
            **common,
        ))
    if source_range and (
        (abs_min is not None and source_range[0] < abs_min)
        or (abs_max is not None and source_range[1] > abs_max)
    ):
        issues.append(_issue(
            "SIGNAL.ANALOG_ABSOLUTE_MAX_EXCEEDED",
            severity,
            subject,
            f"Analog source range {source_range} V exceeds the receiver's "
            "absolute-maximum limits.",
            required_fields=[
                "analog_output_min_v", "analog_output_max_v",
                "analog_input_absolute_max_v",
            ],
            evidence=[{
                "analog_output_range_v": source_range,
                "analog_input_absolute_min_v": abs_min,
                "analog_input_absolute_max_v": abs_max,
            }],
            **common,
        ))
    required = {
        "source.analog_output_min_v": source_min,
        "source.analog_output_max_v": source_max,
        "target.analog_input_min_v": input_min,
        "target.analog_input_max_v": input_max,
        "target.analog_input_absolute_max_v": abs_max,
    }
    missing = [field for field, value in required.items() if value is None]
    if include_unknown and missing:
        issues.append(_issue(
            "SIGNAL.ANALOG_CHARACTERISTICS_UNKNOWN",
            "verification",
            subject,
            "Analog compatibility cannot be fully proven until source output, "
            "valid input, and absolute-maximum ranges are known.",
            required_fields=missing,
            evidence=[{
                "analog_output_range_v": source_range,
                "analog_input_valid_range_v": input_range,
                "analog_input_absolute_max_v": abs_max,
            }],
            **common,
        ))
    return issues


def validate_endpoint_signal_compatibility(
    source_endpoint: Mapping[str, Any],
    target_endpoint: Mapping[str, Any],
    *,
    source_component: Optional[Mapping[str, Any]] = None,
    target_component: Optional[Mapping[str, Any]] = None,
    source_component_id: str = "",
    target_component_id: str = "",
    source_interface_id: str = "",
    target_interface_id: str = "",
    connection_id: str = "",
    include_unknown: bool = False,
) -> IssueList:
    """Validate one directed electrical signal endpoint pair."""

    source_component = source_component or {}
    target_component = target_component or {}
    source = normalize_endpoint_signal_semantics(source_component, source_endpoint)
    target = normalize_endpoint_signal_semantics(target_component, target_endpoint)
    source_interface_id = str(source_interface_id or source.get("id") or "")
    target_interface_id = str(target_interface_id or target.get("id") or "")
    source_component_id = str(
        source_component_id or source_component.get("id") or "",
    )
    target_component_id = str(
        target_component_id or target_component.get("id") or "",
    )
    common = {
        "source_component_id": source_component_id,
        "target_component_id": target_component_id,
        "source_interface_id": source_interface_id,
        "target_interface_id": target_interface_id,
        "connection_id": str(connection_id or ""),
    }
    subject = _subject(
        common["connection_id"], source_interface_id, target_interface_id,
    )
    source_mode = _endpoint_mode(source)
    target_mode = _endpoint_mode(target)
    if not source_mode or not target_mode:
        if not include_unknown:
            return []
        missing = []
        if not source_mode:
            missing.append("source.signal_type")
        if not target_mode:
            missing.append("target.signal_type")
        return [_issue(
            "SIGNAL.MODE_UNVERIFIED",
            "verification",
            subject,
            "The endpoint signal mode cannot be proven from the available "
            "typed interface evidence.",
            required_fields=missing,
            evidence=[{
                "source_signal_type": source_mode or "unresolved",
                "target_signal_type": target_mode or "unresolved",
            }],
            **common,
        )]
    if source_mode and target_mode and source_mode != target_mode:
        return [_issue(
            "SIGNAL.TYPE_INCOMPATIBLE",
            _severity(source, target),
            subject,
            f"A {source_mode} source is connected directly to a {target_mode} "
            "receiver.",
            required_fields=["signal_type"],
            evidence=[{
                "source_signal_type": source_mode,
                "target_signal_type": target_mode,
            }],
            **common,
        )]
    mode = source_mode or target_mode
    if mode == "analog":
        return _validate_analog(
            source, target, include_unknown=include_unknown, common=common,
        )
    if mode == "digital":
        if source.get("open_drain") is True or target.get("open_drain") is True:
            return _validate_open_drain(
                source, target, include_unknown=include_unknown, common=common,
            )
        return _validate_push_pull(
            source, target, include_unknown=include_unknown, common=common,
        )
    return []


validate_signal_compatibility = validate_endpoint_signal_compatibility
validate_interface_compatibility = validate_endpoint_signal_compatibility


def _connection_component_id(
    connection: Mapping[str, Any],
    source: bool,
) -> str:
    keys = (
        ("source_component_id", "from_component_id", "source", "from")
        if source else
        ("target_component_id", "to_component_id", "target", "to")
    )
    for key in keys:
        value = connection.get(key)
        if isinstance(value, Mapping):
            value = value.get("component_id") or value.get("id")
        if value not in (None, ""):
            return str(value)
    return ""


def _connection_interface_id(
    connection: Mapping[str, Any],
    source: bool,
) -> str:
    keys = (
        ("source_interface_id", "from_interface_id")
        if source else ("target_interface_id", "to_interface_id")
    )
    for key in keys:
        if connection.get(key) not in (None, ""):
            return str(connection.get(key))
    endpoint = connection.get("source" if source else "target")
    if isinstance(endpoint, Mapping) and endpoint.get("interface_id") not in (None, ""):
        return str(endpoint.get("interface_id"))
    return ""


def _find_interface(
    component: Mapping[str, Any],
    interface_id: str,
) -> Optional[Mapping[str, Any]]:
    interfaces = [
        item
        for item in (
            list(component.get("typed_interfaces") or [])
            + list(component.get("interfaces") or [])
        )
        if isinstance(item, Mapping)
    ]
    if interface_id:
        return next((
            item for item in interfaces
            if str(item.get("id") or "") == interface_id
        ), None)
    signal_interfaces = [
        item for item in interfaces if _is_explicit_signal_endpoint(item)
    ]
    return signal_interfaces[0] if len(signal_interfaces) == 1 else None


def validate_architecture_interface_semantics(
    architecture: Mapping[str, Any],
    *,
    include_unknown: bool = False,
) -> IssueList:
    """Validate every resolvable directed signal connection."""

    components = {
        str(item.get("id")): item
        for item in architecture.get("components") or []
        if isinstance(item, Mapping) and item.get("id") not in (None, "")
    }
    issues: IssueList = []
    for connection in architecture.get("connections") or []:
        if not isinstance(connection, Mapping):
            continue
        source_id = _connection_component_id(connection, True)
        target_id = _connection_component_id(connection, False)
        source_component = components.get(source_id)
        target_component = components.get(target_id)
        if not source_component or not target_component:
            continue
        source_interface_id = _connection_interface_id(connection, True)
        target_interface_id = _connection_interface_id(connection, False)
        source_endpoint = _find_interface(source_component, source_interface_id)
        target_endpoint = _find_interface(target_component, target_interface_id)
        connection_id = str(connection.get("id") or "")
        if source_endpoint is None or target_endpoint is None:
            if include_unknown and (
                source_interface_id
                or target_interface_id
                or _token(connection.get("classification"))
                in {"data", "control", "signal", "analog", "digital"}
            ):
                common = {
                    "source_component_id": source_id,
                    "target_component_id": target_id,
                    "source_interface_id": source_interface_id,
                    "target_interface_id": target_interface_id,
                    "connection_id": connection_id,
                }
                issues.append(_issue(
                    "SIGNAL.ENDPOINT_EVIDENCE_MISSING",
                    "verification",
                    _subject(
                        connection_id, source_interface_id, target_interface_id,
                    ),
                    "One or both exact typed endpoint records are missing.",
                    required_fields=[
                        "source_interface_id", "target_interface_id",
                    ],
                    **common,
                ))
            continue
        issues.extend(validate_endpoint_signal_compatibility(
            source_endpoint,
            target_endpoint,
            source_component=source_component,
            target_component=target_component,
            source_component_id=source_id,
            target_component_id=target_id,
            source_interface_id=source_interface_id,
            target_interface_id=target_interface_id,
            connection_id=connection_id,
            include_unknown=include_unknown,
        ))
    return issues


validate_architecture_signal_compatibility = validate_architecture_interface_semantics
validate_interface_semantics = validate_architecture_interface_semantics


__all__ = [
    "CANONICAL_COMPONENT_ROLES",
    "DRIVER_PATH_REQUIRED_ROLES",
    "INTERFACE_SIGNAL_FIELDS",
    "LEGACY_LOGIC_EVIDENCE_CONFIDENCE",
    "SIGNAL_SEMANTICS_VERSION",
    "CanonicalComponentRole",
    "CanonicalRole",
    "RoleClassification",
    "classify_component_role",
    "classify_component_role_detailed",
    "component_requires_driver_path",
    "components_requiring_driver_paths",
    "extract_endpoint_signal_semantics",
    "is_driver_path_required",
    "normalize_architecture_interface_semantics",
    "normalize_component_role",
    "normalize_component_signal_interfaces",
    "normalize_endpoint_signal_semantics",
    "requires_driver_path",
    "validate_architecture_interface_semantics",
    "validate_architecture_signal_compatibility",
    "validate_endpoint_signal_compatibility",
    "validate_interface_compatibility",
    "validate_interface_semantics",
    "validate_signal_compatibility",
]
