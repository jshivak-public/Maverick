"""Component-class-specific deterministic hardware proof contracts.

A ProofContract describes the *kind* of authoritative identity/facts required
for one physical implementation class.  It does not discover parts, fetch
sources, extract facts, or invoke a model.  Evaluation lives in
``electrical_design.implementation_proof`` and consumes already-bound
``PartIdentity`` + provenance-backed ``FactClaim`` objects.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Any, Mapping

from .models import FactPredicate, IdentityMode


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).casefold()).strip("_")


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


class ComponentProofClass(str, Enum):
    MCU = "MCU"
    IC = "IC"
    REGULATOR = "REGULATOR"
    SENSOR = "SENSOR"
    BATTERY = "BATTERY"
    MOTOR = "MOTOR"
    ESC = "ESC"
    PREBUILT_MODULE = "PREBUILT_MODULE"
    RADIO_MODULE = "RADIO_MODULE"
    CONNECTOR = "CONNECTOR"
    PASSIVE = "PASSIVE"
    PROTECTION_DEVICE = "PROTECTION_DEVICE"
    DISPLAY = "DISPLAY"
    CAMERA = "CAMERA"
    OTHER_EXTERNAL_DEVICE = "OTHER_EXTERNAL_DEVICE"


class ProofGate(str, Enum):
    IDENTITY_READY = "identity_ready"
    SCHEMATIC_CONTRACT_READY = "schematic_contract_ready"
    PHYSICAL_TERMINALS_READY = "physical_terminals_ready"
    BOM_VERIFICATION_READY = "bom_verification_ready"
    CANONICAL_RELEASE_READY = "canonical_release_ready"


@dataclass(frozen=True, slots=True)
class FactRequirement:
    """One required engineering fact, optionally satisfiable by alternatives."""

    requirement_id: str
    predicates: tuple[str, ...]
    description: str = ""
    any_of: bool = True

    def __post_init__(self) -> None:
        predicates = tuple(dict.fromkeys(_text(item) for item in self.predicates if _text(item)))
        if not _text(self.requirement_id) or not predicates:
            raise ValueError("FactRequirement requires an ID and at least one predicate.")
        object.__setattr__(self, "predicates", predicates)


@dataclass(frozen=True, slots=True)
class ProofGateContract:
    gate: ProofGate
    identity_claims: tuple[str, ...] = ()
    fact_requirement_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProofContract:
    component_class: ComponentProofClass
    accepted_identity_modes: tuple[IdentityMode, ...]
    required_identity_claims: tuple[str, ...]
    required_engineering_facts: tuple[FactRequirement, ...] = ()
    required_interface_facts: tuple[FactRequirement, ...] = ()
    required_terminal_facts: tuple[FactRequirement, ...] = ()
    required_bom_facts: tuple[FactRequirement, ...] = ()
    gates: tuple[ProofGateContract, ...] = ()

    @property
    def fact_requirements(self) -> tuple[FactRequirement, ...]:
        output: list[FactRequirement] = []
        seen: set[str] = set()
        for item in (
            *self.required_engineering_facts,
            *self.required_interface_facts,
            *self.required_terminal_facts,
            *self.required_bom_facts,
        ):
            if item.requirement_id not in seen:
                seen.add(item.requirement_id)
                output.append(item)
        return tuple(output)

    def gate(self, gate: ProofGate | str) -> ProofGateContract:
        value = gate if isinstance(gate, ProofGate) else ProofGate(str(gate))
        for item in self.gates:
            if item.gate is value:
                return item
        raise KeyError(value.value)


_MANUFACTURER_EXACT = (
    IdentityMode.EXACT_MPN,
    IdentityMode.MANUFACTURER_PRODUCT_NUMBER,
    IdentityMode.ORDERING_TABLE,
)
_MANUFACTURER_COMMERCIAL = (
    *_MANUFACTURER_EXACT,
    IdentityMode.CATALOG_SKU,
)
_EXTERNAL_EXACT = (
    *_MANUFACTURER_COMMERCIAL,
    IdentityMode.FAMILY_VARIANT,
    IdentityMode.MANUFACTURER_PRODUCT_NAME,
)


def _fact(req_id: str, *predicates: FactPredicate | str, description: str = "", any_of: bool = True) -> FactRequirement:
    return FactRequirement(
        req_id,
        tuple(item.value if isinstance(item, FactPredicate) else str(item) for item in predicates),
        description,
        any_of,
    )


def _contract(
    component_class: ComponentProofClass,
    *,
    identities: tuple[IdentityMode, ...],
    engineering: tuple[FactRequirement, ...] = (),
    interfaces: tuple[FactRequirement, ...] = (),
    terminals: tuple[FactRequirement, ...] = (),
    bom: tuple[FactRequirement, ...] = (),
    schematic_fact_ids: tuple[str, ...] | None = None,
    physical_fact_ids: tuple[str, ...] | None = None,
    bom_fact_ids: tuple[str, ...] | None = None,
) -> ProofContract:
    identity_claims = ("manufacturer", "exact_identity", "authoritative_identity_binding")
    engineering_ids = tuple(item.requirement_id for item in engineering)
    interface_ids = tuple(item.requirement_id for item in interfaces)
    terminal_ids = tuple(item.requirement_id for item in terminals)
    bom_ids = tuple(item.requirement_id for item in bom)
    schematic_ids = schematic_fact_ids if schematic_fact_ids is not None else (*engineering_ids, *interface_ids)
    physical_ids = physical_fact_ids if physical_fact_ids is not None else (*schematic_ids, *terminal_ids)
    bom_gate_ids = bom_fact_ids if bom_fact_ids is not None else (*engineering_ids, *interface_ids, *bom_ids)
    canonical_ids = tuple(dict.fromkeys((*physical_ids, *bom_gate_ids)))
    return ProofContract(
        component_class=component_class,
        accepted_identity_modes=identities,
        required_identity_claims=identity_claims,
        required_engineering_facts=engineering,
        required_interface_facts=interfaces,
        required_terminal_facts=terminals,
        required_bom_facts=bom,
        gates=(
            ProofGateContract(ProofGate.IDENTITY_READY, identity_claims, ()),
            ProofGateContract(ProofGate.SCHEMATIC_CONTRACT_READY, identity_claims, tuple(schematic_ids)),
            ProofGateContract(ProofGate.PHYSICAL_TERMINALS_READY, identity_claims, tuple(physical_ids)),
            ProofGateContract(ProofGate.BOM_VERIFICATION_READY, identity_claims, tuple(bom_gate_ids)),
            ProofGateContract(ProofGate.CANONICAL_RELEASE_READY, identity_claims, canonical_ids),
        ),
    )


# The registry is intentionally generic and contains no product/vendor names.
PROOF_CONTRACTS: dict[ComponentProofClass, ProofContract] = {
    ComponentProofClass.MCU: _contract(
        ComponentProofClass.MCU,
        identities=_MANUFACTURER_EXACT,
        engineering=(
            _fact("supply_voltage_min", FactPredicate.SUPPLY_VOLTAGE_MIN_V),
            _fact("supply_voltage_max", FactPredicate.SUPPLY_VOLTAGE_MAX_V),
        ),
        terminals=(
            _fact("package", FactPredicate.PACKAGE),
            _fact("pinout", FactPredicate.PIN_FUNCTION),
        ),
        bom=(_fact("bom_package", FactPredicate.PACKAGE),),
    ),
    ComponentProofClass.IC: _contract(
        ComponentProofClass.IC,
        identities=_MANUFACTURER_EXACT,
        engineering=(
            _fact("supply_voltage_min", FactPredicate.SUPPLY_VOLTAGE_MIN_V),
            _fact("supply_voltage_max", FactPredicate.SUPPLY_VOLTAGE_MAX_V),
        ),
        terminals=(
            _fact("package", FactPredicate.PACKAGE),
            _fact("pinout", FactPredicate.PIN_FUNCTION),
        ),
        # Generic ICs are not all bare programmable MCUs.  Package/pinout are
        # physical-realization obligations, while BOM promotion remains driven
        # by exact orderable identity + engineering facts unless the architecture
        # explicitly constrains package.
        bom=(),
    ),
    ComponentProofClass.REGULATOR: _contract(
        ComponentProofClass.REGULATOR,
        identities=_MANUFACTURER_COMMERCIAL,
        engineering=(
            _fact("input_voltage_min", FactPredicate.SUPPLY_VOLTAGE_MIN_V),
            _fact("input_voltage_max", FactPredicate.SUPPLY_VOLTAGE_MAX_V),
            _fact("output_current", FactPredicate.CONTINUOUS_CURRENT_A),
        ),
        terminals=(_fact("regulator_terminals", FactPredicate.PIN_FUNCTION, FactPredicate.TERMINAL_TYPE, FactPredicate.CONNECTOR_TYPE),),
    ),
    ComponentProofClass.SENSOR: _contract(
        ComponentProofClass.SENSOR,
        identities=_MANUFACTURER_COMMERCIAL,
        engineering=(
            _fact("supply_voltage_min", FactPredicate.SUPPLY_VOLTAGE_MIN_V),
            _fact("supply_voltage_max", FactPredicate.SUPPLY_VOLTAGE_MAX_V),
        ),
        terminals=(_fact("sensor_terminals", FactPredicate.PIN_FUNCTION, FactPredicate.TERMINAL_TYPE, FactPredicate.CONNECTOR_TYPE),),
    ),
    ComponentProofClass.BATTERY: _contract(
        ComponentProofClass.BATTERY,
        identities=_MANUFACTURER_COMMERCIAL,
        engineering=(
            _fact("battery_chemistry", FactPredicate.BATTERY_CHEMISTRY),
            _fact("series_cells", FactPredicate.RATED_SERIES_CELLS),
            _fact("capacity", FactPredicate.CAPACITY_MAH),
            _fact("discharge_capability", FactPredicate.DISCHARGE_C),
        ),
        terminals=(_fact("battery_connection", FactPredicate.CONNECTOR_TYPE, FactPredicate.TERMINAL_TYPE),),
        # Connector proof is required for physical release, but not BOM identity.
        physical_fact_ids=("battery_chemistry", "series_cells", "battery_connection"),
    ),
    ComponentProofClass.MOTOR: _contract(
        ComponentProofClass.MOTOR,
        identities=(*_MANUFACTURER_COMMERCIAL, IdentityMode.FAMILY_VARIANT),
        engineering=(
            _fact("motor_kv", FactPredicate.MOTOR_KV),
            _fact("rated_cells", FactPredicate.RATED_SERIES_CELLS),
            _fact("motor_current", FactPredicate.PEAK_CURRENT_A, FactPredicate.CONTINUOUS_CURRENT_A),
        ),
        terminals=(_fact("motor_connection", FactPredicate.TERMINAL_TYPE, FactPredicate.CONNECTOR_TYPE, FactPredicate.PIN_FUNCTION),),
        # KV/current characterize selection/BOM; rated cells + connection are what
        # the wiring contract needs before physical realization.
        schematic_fact_ids=("rated_cells",),
        physical_fact_ids=("rated_cells", "motor_connection"),
    ),
    ComponentProofClass.ESC: _contract(
        ComponentProofClass.ESC,
        identities=_MANUFACTURER_COMMERCIAL,
        engineering=(
            _fact("esc_battery_range", FactPredicate.RATED_SERIES_CELLS),
            _fact("esc_continuous_current", FactPredicate.CONTINUOUS_CURRENT_A),
            _fact("esc_channel_count", FactPredicate.CHANNEL_COUNT),
        ),
        interfaces=(_fact("esc_control_protocol", FactPredicate.PROTOCOL_COMPATIBILITY),),
        terminals=(_fact("esc_external_terminals", FactPredicate.TERMINAL_TYPE, FactPredicate.CONNECTOR_TYPE, FactPredicate.PIN_FUNCTION),),
    ),
    ComponentProofClass.PREBUILT_MODULE: _contract(
        ComponentProofClass.PREBUILT_MODULE,
        identities=_EXTERNAL_EXACT,
        engineering=(),
        terminals=(_fact("module_external_terminals", FactPredicate.PIN_FUNCTION, FactPredicate.TERMINAL_TYPE, FactPredicate.CONNECTOR_TYPE),),
        schematic_fact_ids=(),
        bom_fact_ids=(),
    ),
    ComponentProofClass.RADIO_MODULE: _contract(
        ComponentProofClass.RADIO_MODULE,
        identities=_EXTERNAL_EXACT,
        engineering=(
            _fact("radio_supply_min", FactPredicate.SUPPLY_VOLTAGE_MIN_V),
            _fact("radio_supply_max", FactPredicate.SUPPLY_VOLTAGE_MAX_V),
        ),
        interfaces=(_fact("radio_protocol", FactPredicate.PROTOCOL_COMPATIBILITY, FactPredicate.UART_SUPPORTED, FactPredicate.SPI_SUPPORTED),),
        terminals=(_fact("radio_terminals", FactPredicate.PIN_FUNCTION, FactPredicate.TERMINAL_TYPE, FactPredicate.CONNECTOR_TYPE),),
    ),
    ComponentProofClass.CONNECTOR: _contract(
        ComponentProofClass.CONNECTOR,
        identities=_MANUFACTURER_COMMERCIAL,
        engineering=(),
        terminals=(
            _fact("connector_type", FactPredicate.CONNECTOR_TYPE, FactPredicate.TERMINAL_TYPE),
            _fact("connector_pinout", FactPredicate.PIN_FUNCTION, FactPredicate.PIN_COUNT),
        ),
        schematic_fact_ids=(),
        bom_fact_ids=(),
    ),
    ComponentProofClass.PASSIVE: _contract(
        ComponentProofClass.PASSIVE,
        identities=_MANUFACTURER_COMMERCIAL,
        engineering=(),
        terminals=(_fact("passive_package", FactPredicate.PACKAGE),),
        schematic_fact_ids=(),
        bom_fact_ids=("passive_package",),
    ),
    ComponentProofClass.PROTECTION_DEVICE: _contract(
        ComponentProofClass.PROTECTION_DEVICE,
        identities=_MANUFACTURER_COMMERCIAL,
        engineering=(),
        terminals=(_fact("protection_package", FactPredicate.PACKAGE, FactPredicate.PIN_FUNCTION),),
        schematic_fact_ids=(),
        bom_fact_ids=("protection_package",),
    ),
    ComponentProofClass.DISPLAY: _contract(
        ComponentProofClass.DISPLAY,
        identities=_EXTERNAL_EXACT,
        engineering=(
            _fact("display_supply_min", FactPredicate.SUPPLY_VOLTAGE_MIN_V),
            _fact("display_supply_max", FactPredicate.SUPPLY_VOLTAGE_MAX_V),
        ),
        terminals=(_fact("display_terminals", FactPredicate.PIN_FUNCTION, FactPredicate.CONNECTOR_TYPE, FactPredicate.TERMINAL_TYPE),),
    ),
    ComponentProofClass.CAMERA: _contract(
        ComponentProofClass.CAMERA,
        identities=_EXTERNAL_EXACT,
        engineering=(
            _fact("camera_supply_min", FactPredicate.SUPPLY_VOLTAGE_MIN_V),
            _fact("camera_supply_max", FactPredicate.SUPPLY_VOLTAGE_MAX_V),
        ),
        terminals=(_fact("camera_terminals", FactPredicate.PIN_FUNCTION, FactPredicate.CONNECTOR_TYPE, FactPredicate.TERMINAL_TYPE),),
    ),
    ComponentProofClass.OTHER_EXTERNAL_DEVICE: _contract(
        ComponentProofClass.OTHER_EXTERNAL_DEVICE,
        identities=_EXTERNAL_EXACT,
        engineering=(),
        terminals=(_fact("external_terminals", FactPredicate.PIN_FUNCTION, FactPredicate.CONNECTOR_TYPE, FactPredicate.TERMINAL_TYPE),),
        schematic_fact_ids=(),
        bom_fact_ids=(),
    ),
}


_SPECIFIC_ALIASES: tuple[tuple[ComponentProofClass, tuple[str, ...]], ...] = (
    (ComponentProofClass.ESC, ("electronic_speed_controller", "speed_controller", "esc")),
    (ComponentProofClass.MOTOR, ("brushless_dc_motor", "bldc_motor", "brushless_motor", "propulsion_motor", "motor")),
    (ComponentProofClass.BATTERY, ("battery_pack", "lipo_battery", "lithium_battery", "battery")),
    (ComponentProofClass.CAMERA, ("camera", "video_camera", "fpv_camera")),
    (ComponentProofClass.DISPLAY, ("display", "screen", "lcd", "oled")),
    (ComponentProofClass.RADIO_MODULE, ("radio_module", "transceiver", "radio_receiver", "radio_transmitter", "wireless_module")),
    (ComponentProofClass.REGULATOR, ("voltage_regulator", "regulator", "buck_converter", "boost_converter", "ldo", "dc_dc")),
    (ComponentProofClass.SENSOR, ("sensor", "imu", "accelerometer", "gyroscope", "magnetometer", "pressure_sensor", "temperature_sensor")),
    (ComponentProofClass.CONNECTOR, ("connector", "receptacle", "header", "socket")),
    (ComponentProofClass.PROTECTION_DEVICE, ("protection_device", "surge_protection", "tvs", "fuse", "efuse")),
    (ComponentProofClass.PASSIVE, ("passive", "resistor", "capacitor", "inductor", "crystal")),
    (ComponentProofClass.MCU, ("microcontroller", "mcu", "controller")),
    (ComponentProofClass.IC, ("supervisor", "watchdog", "integrated_circuit", "logic_ic", "driver_ic", "op_amp", "amplifier_ic", "adc", "dac", "ic")),
)


def classify_component(record: Mapping[str, Any]) -> ComponentProofClass:
    """Resolve a generic engineering class from architecture/selection metadata.

    Classification is semantic and vendor-independent.  Coarse implementation
    form is used only as a fallback after role/taxonomy/type descriptors.
    """
    requirement = _mapping(record.get("component_requirement") or record.get("selection_requirement_contract"))
    implementation_requirement = _mapping(record.get("implementation_requirement"))
    level = _token(record.get("implementation_level") or record.get("implementation_class") or record.get("component_form"))
    descriptors = [
        requirement.get("taxonomy"), requirement.get("component_class"), requirement.get("role"),
        record.get("taxonomy"), record.get("proof_component_class"), record.get("part_type"),
        record.get("type"), record.get("kind"), record.get("role"), record.get("component_type"),
        implementation_requirement.get("physical_role"), implementation_requirement.get("description"),
    ]
    haystack = "_".join(_token(item) for item in descriptors if _token(item))

    for component_class, aliases in _SPECIFIC_ALIASES:
        # A development/prebuilt board containing an MCU is a module, not bare MCU.
        if component_class is ComponentProofClass.MCU and level in {"prebuilt_module", "board_module"}:
            continue
        for alias in aliases:
            token = _token(alias)
            if token and re.search(rf"(?:^|_){re.escape(token)}(?:_|$)", haystack):
                return component_class

    if level == "connector":
        return ComponentProofClass.CONNECTOR
    if level == "bare_ic":
        return ComponentProofClass.IC
    if level == "discrete_component":
        return ComponentProofClass.PASSIVE
    if level in {"prebuilt_module", "board_module"}:
        return ComponentProofClass.PREBUILT_MODULE
    return ComponentProofClass.OTHER_EXTERNAL_DEVICE


def proof_contract_for(record_or_class: Mapping[str, Any] | ComponentProofClass | str) -> ProofContract:
    if isinstance(record_or_class, Mapping):
        component_class = classify_component(record_or_class)
    elif isinstance(record_or_class, ComponentProofClass):
        component_class = record_or_class
    else:
        token = _text(record_or_class).upper()
        try:
            component_class = ComponentProofClass(token)
        except ValueError:
            component_class = ComponentProofClass.OTHER_EXTERNAL_DEVICE
    return PROOF_CONTRACTS[component_class]


__all__ = [
    "ComponentProofClass",
    "FactRequirement",
    "PROOF_CONTRACTS",
    "ProofContract",
    "ProofGate",
    "ProofGateContract",
    "classify_component",
    "proof_contract_for",
]
