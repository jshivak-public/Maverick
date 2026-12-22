"""Capability inference for the typed electronic architecture graph.

Explicit structured facts always win.  The fallback rules deliberately use a
small vocabulary of electrical roles and exact identities instead of treating
arbitrary words in a label as authoritative.  This module never decides the
final design status; it only adds evidence consumed by validators.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Set

from .semantic_contracts import hard_energy_source_exclusion


CAPABILITY_NAMES = (
    "provides_power",
    "consumes_power",
    "requires_positive_supply",
    "requires_return",
    "self_powered",
    "dry_contact",
    "energy_storage",
    "power_conversion",
    "overcurrent_protection",
    "reverse_polarity_protection",
    "controller",
    "protocol_host",
    "protocol_device",
    "communication_controller",
    "physical_transceiver",
    "driver",
    "actuator",
    "sensor",
    "display",
    "storage",
    "passive",
    "connector",
    "mechanical_structure",
    "external_interface",
    "bench_tool",
    "assembly_support",
    "optional_addon",
    "battery_charger",
    "charging_only",
    "level_shifter",
    "led_current_limiting",
    "inductive_load",
    "audio_source",
    "audio_amplifier",
    "rf_transceiver",
    "antenna",
    "human_interaction",
    "switching_element",
    "safety_control",
    "power_switching",
    "isolation_device",
    "ac_load",
)


SAFETY_CONTROL_COMPONENT_RE = re.compile(
    r"\b(?:"
    r"safety\s+(?:relay|interlock|supervisor|watchdog|controller|chain|module|circuit)|"
    r"(?:independent\s+)?safety\s+(?:brake|braking|traction[ -]?brake|motor[ -]?brake)\s+"
    r"(?:assembly|module|circuit|subsystem)|"
    r"watchdog\s+(?:relay|interlock|supervisor|module|circuit)|"
    r"emergency[ -]?stop\s+(?:relay|interlock|module|circuit)|"
    r"e[ -]?stop\s+(?:relay|interlock|module|circuit)|"
    r"controlled[ -]?stop\s+(?:relay|interlock|module|circuit)|"
    r"contactor[ -]?(?:control|permission)\s+(?:relay|interlock|module|circuit)|"
    r"drive[ -]?(?:permission|enable|power)\s+(?:relay|interlock|supervisor|module|circuit)|"
    r"motor[ -]?power\s+(?:relay|interlock|supervisor|module|circuit)|"
    r"independent\s+(?:hardware\s+)?(?:safety|drive[ -]?permission|motor[ -]?power)\s+"
    r"(?:relay|interlock|supervisor|watchdog|module|circuit|subsystem)"
    r")\b",
    re.IGNORECASE,
)


def is_safety_control_component(component: Mapping[str, Any]) -> bool:
    """Return whether a block switches safety permission rather than a load.

    LLMs often label safety interlocks as ``Driver`` because they drive a
    contactor coil or switch a motor-power rail.  Treating those blocks as
    ordinary motor/load drivers creates false ``DRIVER.MISSING_OUTPUT``
    failures even when the switched rail is explicitly connected downstream.
    """
    if not isinstance(component, Mapping):
        return False
    explicit = {
        token(value)
        for value in (component.get("capabilities") or component.get("electrical_capabilities") or [])
        if not isinstance(value, Mapping)
    }
    if "safety control" in explicit or "safety_control" in explicit:
        return True
    identity = " ".join(
        str(component.get(key) or "")
        for key in (
            "id", "label", "name", "type", "category", "normalized_category",
            "role", "description", "part_id", "exact_part", "interfaces", "pins",
        )
    )
    return bool(SAFETY_CONTROL_COMPONENT_RE.search(identity))


_CATEGORY_ALIASES = {
    "mcu": "controller",
    "microcontroller": "controller",
    "processor": "controller",
    "computer": "controller",
    "can controller": "communication_can_controller",
    "can transceiver": "communication_can_transceiver",
    "communication controller": "communication_controller",
    "communication transceiver": "communication_transceiver",
    "power source": "power_source",
    "external power source": "external_power_source",
    "power supply": "power_source",
    "battery": "power_source",
    "battery pack": "power_source",
    "cell pack": "power_source",
    "rechargeable battery": "power_source",
    "rechargeable battery pack": "power_source",
    "rechargeable battery cells": "power_source",
    "rechargeable cell set": "power_source",
    "dc source": "power_source",
    "power adapter": "external_power_source",
    "ac adapter": "external_power_source",
    "wall adapter": "external_power_source",
    "power bank": "external_power_source",
    "power distribution": "power_distribution",
    "protection / power distribution": "power_distribution",
    "fuse": "power_distribution",
    "regulator": "regulator",
    "converter": "regulator",
    "buck converter": "regulator",
    "boost converter": "regulator",
    "motor driver": "driver",
    "load driver": "driver",
    "mechanical load": "mechanical_load",
    "mechanical structure": "mechanical_structure",
    "assembly support": "assembly_support",
    "external interface": "external_interface",
    "external device": "external_interface",
    "tool": "tool",
    "support": "assembly_support",
    "wiring": "assembly_support",
    "passive": "passive",
    "communication": "communication",
}

_CAPABILITIES_BY_CATEGORY = {
    "controller": {"controller", "protocol_host", "consumes_power"},
    "communication_controller": {
        "communication_controller", "protocol_host", "protocol_device", "consumes_power"
    },
    "communication_can_controller": {
        "communication_controller", "protocol_host", "protocol_device", "consumes_power"
    },
    "communication_transceiver": {"physical_transceiver", "protocol_device", "consumes_power"},
    "communication_can_transceiver": {"physical_transceiver", "protocol_device", "consumes_power"},
    "communication": {"protocol_device", "consumes_power"},
    "sensor": {"sensor", "protocol_device", "consumes_power"},
    "display": {"display", "protocol_device", "consumes_power"},
    "storage": {"storage", "protocol_device", "consumes_power"},
    "driver": {"driver", "consumes_power"},
    "actuator": {"actuator", "consumes_power"},
    "power_source": {"provides_power", "energy_storage"},
    "external_power_source": {"provides_power", "external_interface"},
    "regulator": {"power_conversion", "consumes_power", "provides_power"},
    "power_distribution": {"passive"},
    "connector": {"connector", "passive"},
    "passive": {"passive"},
    "mechanical_structure": {"mechanical_structure"},
    "mechanical_load": {"mechanical_structure"},
    "assembly_support": {"assembly_support"},
    "tool": {"bench_tool"},
    "external_interface": {"external_interface", "self_powered"},
}

_SUPPORT_CATEGORIES = {"tool", "assembly_support", "mechanical_structure", "mechanical_load"}
_ACTIVE_CAPABILITIES = {
    "controller", "protocol_host", "protocol_device", "communication_controller",
    "physical_transceiver", "driver", "actuator", "sensor", "display", "storage",
    "power_conversion", "audio_amplifier", "rf_transceiver",
    "safety_control", "power_switching",
}


def token(value: Any) -> str:
    """Return a stable lowercase token while preserving useful separators."""
    return re.sub(r"\s+", " ", str(value or "").strip().lower().replace("_", " "))


def slug(value: Any, default: str = "item") -> str:
    value = re.sub(r"[^a-z0-9]+", "_", token(value)).strip("_")
    return value or default


def component_text(component: Mapping[str, Any]) -> str:
    values = (
        component.get("id"),
        component.get("part_id"),
        component.get("label"),
        component.get("name"),
        component.get("exact_part"),
        component.get("type"),
        component.get("category"),
        component.get("normalized_category"),
        component.get("electrical_role"),
        component.get("role"),
        component.get("description"),
        component.get("notes"),
        component.get("material_evidence"),
    )
    return token(" ".join(str(value or "") for value in values))


def component_identity_text(component: Mapping[str, Any]) -> str:
    """Return identity fields only, excluding notes about neighboring parts.

    A fuse note such as ``install near the battery holder`` must not turn the
    fuse itself into a holder/support component.  Category corrections should
    therefore use the component's own identity, not free-form material notes.
    """
    values = (
        component.get("id"),
        component.get("part_id"),
        component.get("label"),
        component.get("name"),
        component.get("exact_part"),
        component.get("type"),
        component.get("category"),
        component.get("normalized_category"),
    )
    return token(" ".join(str(value or "") for value in values))


def component_identity_values(component: Mapping[str, Any]) -> List[str]:
    """Return normalized identity fields without concatenating field boundaries.

    Semantic phrase matching must not manufacture a phrase across adjacent
    fields.  For example, an id ending in ``battery`` and a part id beginning
    with ``monitor`` are not evidence that the component is a battery monitor.
    """
    return [
        token(value)
        for value in (
            component.get("id"),
            component.get("part_id"),
            component.get("label"),
            component.get("name"),
            component.get("exact_part"),
            component.get("type"),
            component.get("category"),
            component.get("normalized_category"),
            component.get("electrical_role"),
            component.get("role"),
        )
        if value not in (None, "")
    ]


def component_identity_matches(component: Mapping[str, Any], pattern: str) -> bool:
    """Match a semantic identity phrase inside one source field only."""
    return any(re.search(pattern, value) for value in component_identity_values(component))


def normalize_category(component: Mapping[str, Any]) -> str:
    """Normalize the electrical category using structured identity first."""
    explicit = token(
        component.get("normalized_category")
        or component.get("electrical_type")
        or component.get("category")
        or component.get("type")
    )
    category = _CATEGORY_ALIASES.get(explicit, slug(explicit, "unknown"))
    text = component_text(component)
    identity_text = component_identity_text(component)

    # Exact identities are sufficiently narrow to be safer than generic label
    # keyword inference and fix common controller/transceiver ambiguity.
    if re.search(r"\bmcp\s*2515\b", text):
        return "communication_can_controller"
    if re.search(r"\b(?:sn65hvd230|tja105[01]|mcp256[12]|mcp2551)\b", text):
        return "communication_can_transceiver"
    # Generic generated CAN physical-layer blocks are still transceivers even
    # when no catalog part is selected yet.  Requiring an exact vendor identity
    # here made a controller with explicit TXD/RXD -> CANH/CANL wiring look as
    # though it had no physical transceiver at all.
    if re.search(r"\bcan(?: bus)?(?: physical[ -]?layer| transceiver| phy)\b", identity_text):
        return "communication_can_transceiver"
    if re.search(r"\bmicro\s*sd\b|\bsd card\b", text):
        return "storage"

    # Optotriacs/phototriacs are isolated control-transfer elements.  A bare
    # MOC30xx-style device has an LED input and a floating triac output; it is
    # not a powered driver module with a separate VCC/GND rail.  Treating it as
    # a generic Driver multiplies one omitted gate chain into false power and
    # load-path blockers.  Powered relay/SSR modules remain ordinary drivers.
    if (
        re.search(r"\b(?:opto[ -]?triac|photo[ -]?triac|phototriac|moc30[0-9]{2})\b", identity_text)
        and not re.search(r"\b(?:powered|5\s*v|12\s*v|module|board|relay module|solid state relay module)\b", identity_text)
    ):
        return "isolation_driver"

    # Discrete passive parts must never inherit a stale Driver category from
    # prose such as "driver input capacitor" or "motor-rail capacitor".
    # Physical identity is authoritative here.
    if (
        re.search(r"\b(?:capacitor|resistor|inductor|ferrite bead|tvs diode|varistor|flyback diode|rectifier diode|fuse|polyfuse)\b", identity_text)
        and not re.search(r"\b(?:capacitor bank controller|active filter|led driver|gate driver|motor driver|power stage)\b", identity_text)
    ):
        return "passive"

    # A physical motor is the actuator/load even when its interfaces or role
    # mention the H-bridge that powers it.  In particular, compact identities
    # such as ``gearmotor``/``gearmotors`` previously escaped the spaced
    # ``gear motor`` matcher and inherited a stale Driver category from text
    # like "H-bridge outputs".  Object identity wins unless the object itself
    # is explicitly a motor-driver/power-stage module.
    if (
        re.search(
            r"\b(?:"
            r"(?:brushed|brushless|bldc|dc|ac|stepper|servo)\s+motors?|"
            r"gear[ -]?motors?|"
            r"motors?"
            r")\b",
            identity_text,
        )
        and not re.search(
            r"\b(?:motor driver|h[ -]?bridge|electronic speed controller|esc|"
            r"gate driver|power stage)\b",
            identity_text,
        )
    ):
        return "actuator"

    # These exclusions are semantic identity corrections, not broad guessing.
    if "battery holder" in identity_text or "cell holder" in identity_text:
        return "assembly_support"
    if re.search(r"\b(?:protoboard|perfboard|breadboard)\b", identity_text):
        return "assembly_support"
    if re.search(r"\b(?:multimeter|oscilloscope|smoke stopper|soldering iron|debug probe)\b", identity_text):
        return "tool"
    if (
        re.search(r"\b(?:speaker|audio)\s+(?:box|enclosure|cabinet|housing)\b", text)
        and re.search(r"\b(?:mechanical|enclosure|cabinet|housing|mount|holds?|box)\b", text)
        and not re.search(r"\b(?:powered speaker|active speaker|integrated amplifier|built[ -]?in amplifier|amplifier electronics)\b", text)
    ):
        return "mechanical_structure"
    if "speaker driver" in text and re.search(r"\b(?:raw|speaker|ohm|woofer|tweeter)\b", text):
        return "actuator"
    return category


def _explicit_capabilities(component: Mapping[str, Any]) -> Set[str]:
    result: Set[str] = set()
    for raw in (
        component.get("capabilities") or [],
        component.get("electrical_capabilities") or [],
    ):
        if isinstance(raw, Mapping):
            result.update(slug(name) for name, enabled in raw.items() if enabled is True)
            continue
        if isinstance(raw, str):
            result.add(slug(raw))
            continue
        for value in raw:
            if value in (None, ""):
                continue
            if isinstance(value, Mapping):
                name = slug(value.get("capability") or value.get("name") or "", "")
                kind = slug(value.get("kind") or "", "")
                if name in CAPABILITY_NAMES:
                    result.add(name)
                if kind == "data":
                    result.add("protocol_device")
                elif kind == "human_interaction":
                    result.add("human_interaction")
                elif kind == "resource" and "input" in name:
                    result.add("consumes_power")
                continue
            result.add(slug(value))
    for name in CAPABILITY_NAMES:
        if component.get(name) is True:
            result.add(name)
        elif component.get(name) is False:
            result.discard(name)
    return result


def infer_capabilities(component: Mapping[str, Any]) -> List[str]:
    """Infer reusable electrical capabilities with explicit fields dominant."""
    category = normalize_category(component)
    explicit = _explicit_capabilities(component)
    capabilities = set(_CAPABILITIES_BY_CATEGORY.get(category, set())) | explicit
    text = component_text(component)
    identity_text = component_identity_text(component)
    primary_identity_text = token(" ".join(str(value or "") for value in (
        component.get("id"), component.get("label"), component.get("name"),
        component.get("type"), component.get("category"), component.get("role"),
        component.get("voltage"), component.get("interfaces"), component.get("pins"),
    )))
    object_identity_text = token(" ".join(str(value or "") for value in (
        component.get("id"), component.get("label"), component.get("name"),
    )))
    role = token(component.get("electrical_role") or component.get("role"))
    selected_status = token(component.get("selected_status"))

    # TXD/RXD on one side and CANH/CANL on the other is conclusive structured
    # evidence for a CAN physical-layer transceiver.  This remains valid for
    # specification-controlled parts whose exact vendor number is intentionally
    # unresolved during architecture generation.
    terminal_tokens = {
        token(value).replace(" ", "")
        for value in (
            list(component.get("pins") or [])
            + list(component.get("interfaces") or [])
        )
        if not isinstance(value, Mapping)
    }
    if {"txd", "rxd", "canh", "canl"}.issubset(terminal_tokens):
        capabilities.update({"physical_transceiver", "protocol_device", "consumes_power"})
        capabilities.discard("communication_controller")
        capabilities.discard("protocol_host")

    # Explicit flags are authoritative even when a legacy category disagrees.
    if component.get("support_only") is True or component.get("tool") is True:
        capabilities.add("bench_tool" if component.get("tool") else "assembly_support")
    if component.get("mechanical_only") is True:
        capabilities.add("mechanical_structure")
    if component.get("optional") is True or component.get("required") is False:
        capabilities.add("optional_addon")
    if component.get("passive") is True or (
        component.get("active") is False
        and not capabilities & {"provides_power", "energy_storage"}
    ):
        capabilities.add("passive")
    if component.get("self_powered") is True:
        capabilities.add("self_powered")
    if component.get("dry_contact") is True:
        capabilities.update({"dry_contact", "passive"})

    # Bare optotriac gate couplers transfer a low-current control signal across
    # an isolation barrier.  They do not consume an independent operating rail;
    # the LED current is part of the controller-output circuit and the output is
    # a floating trigger pair.
    optotriac_identity = bool(
        re.search(r"\b(?:opto[ -]?triac|photo[ -]?triac|phototriac|moc30[0-9]{2})\b", identity_text)
        and not re.search(r"\b(?:powered|module|board|relay module|solid state relay module)\b", identity_text)
    )
    if optotriac_identity:
        capabilities.update({"passive", "switching_element", "isolation_device"})
        capabilities.difference_update({
            "driver", "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host", "communication_controller",
        })

    # A bare power triac is an AC switching element.  Its MT1/MT2 current path
    # and gate trigger are validated as an AC load chain; it does not have a
    # separate DC VCC/GND operating supply.
    power_triac_identity = bool(
        re.search(r"\b(?:power\s+)?triacs?\b", identity_text)
        and not optotriac_identity
        and not re.search(r"\b(?:controller|module with supply|powered module)\b", identity_text)
    )
    if power_triac_identity:
        capabilities.update({"driver", "switching_element", "power_switching", "passive"})
        capabilities.difference_update({
            "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host",
        })

    # Two-wire AC valves/solenoids are loads in a line/common circuit, not
    # conventional DC modules that require a separate positive and logic GND.
    ac_load_identity = bool(
        re.search(r"\b(?:valves?|solenoids?|contactor coils?|relay coils?|irrigation zones?)\b", identity_text)
        and re.search(r"\b(?:[0-9]+(?:\.[0-9]+)?\s*v\s*ac|vac|ac load)\b", primary_identity_text)
    )
    if ac_load_identity:
        capabilities.update({"actuator", "inductive_load", "passive", "ac_load"})
        capabilities.difference_update({
            "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host",
        })

    discrete_passive_identity = bool(
        re.search(r"\b(?:capacitor|resistor|inductor|ferrite bead|tvs diode|varistor|flyback diode|rectifier diode|fuse|polyfuse)\b", identity_text)
        and not re.search(r"\b(?:capacitor bank controller|active filter|led driver|gate driver|motor driver|power stage)\b", identity_text)
    )
    if discrete_passive_identity:
        capabilities.add("passive")
        capabilities.difference_update({
            "driver", "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host", "communication_controller",
            "physical_transceiver", "rf_transceiver", "audio_amplifier",
        })

    # A removable microSD/SD card is passive storage media behind a socket.
    # The breakout/controller owns the powered SPI interface; the card body
    # must not be required to expose a second independent 3V3/GND branch.
    bare_storage_media = bool(
        re.search(r"\b(?:micro\s*sd|sd)\s+(?:log\s+)?card\b|\blog card\b|\bstorage media\b", identity_text)
        and not re.search(r"\b(?:breakout|module|board|adapter|reader|controller|shield|socket)\b", identity_text)
    )
    if bare_storage_media:
        capabilities.update({"storage", "passive"})
        capabilities.difference_update({
            "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host", "communication_controller",
        })

    # Narrow role inference handles generic components without depending on
    # project names.  Word boundaries prevent "blade fuse" becoming motion.
    if re.search(r"\b(?:fuse|polyfuse|circuit breaker)\b", text):
        capabilities.update({"overcurrent_protection", "passive"})
    if re.search(r"\b(?:reverse polarity|ideal diode|polarity protection)\b", text):
        capabilities.add("reverse_polarity_protection")
    contact_pin_text = token(" ".join(str(value or "") for value in (
        component.get("pins"), component.get("interfaces"), component.get("typed_interfaces"),
    )))
    # ``token`` preserves punctuation useful elsewhere, but underscores make
    # regex word boundaries fail for common terminal names such as NC_COM.
    # Normalize separators only for contact-terminal recognition.
    contact_pin_text = re.sub(r"[_/.-]+", " ", contact_pin_text)
    contact_terminals = set(re.findall(r"\b(?:no|nc|com|common)\b", contact_pin_text))
    contact_identity = bool(re.search(
        r"\b(?:reed switch|reed contact|dry contact|limit switch|micro ?switch|"
        r"bumper switch|bumper sensor|mechanical switch|lever switch|push ?button|"
        r"emergency[ -]?stop|e[ -]?stop|estop|safety stop|"
        r"relay contact|normally[ -]?(?:open|closed))\b",
        text,
    ))
    active_contact_evidence = bool(re.search(
        r"\b(?:hall[ -]?effect|optical|inductive proximity|capacitive proximity|"
        r"powered sensor|active module|vcc|vdd|supply input)\b",
        text,
    ))
    terminal_pair_evidence = (
        "com" in contact_terminals or "common" in contact_terminals
    ) and bool(contact_terminals & {"no", "nc"})
    strong_mechanical_switch_identity = bool(re.search(
        r"\b(?:collision bumper safety switch|bumper safety switch|mechanical bumper switch|"
        r"limit switch|micro ?switch|reed switch|emergency[ -]?stop|e[ -]?stop|estop)\b",
        identity_text,
    ))
    if contact_identity and (terminal_pair_evidence or "dry contact" in text or strong_mechanical_switch_identity) and not active_contact_evidence:
        capabilities.update({"dry_contact", "passive"})
        capabilities.difference_update({
            "consumes_power", "requires_positive_supply", "requires_return", "protocol_device",
        })

    # A discrete MOSFET/BJT used as a low-side or high-side switching element is
    # part of the load-current path; it is not a powered driver module with its
    # own VCC/GND operating rail. Generated architectures often label the part
    # ``Driver`` because it switches a relay coil, which otherwise creates three
    # false blockers (missing supply, missing return, and missing load output).
    switch_terminal_text = re.sub(
        r"[_/.-]+", " ",
        token(" ".join(str(value or "") for value in (
            component.get("pins"), component.get("interfaces"), component.get("typed_interfaces"),
        ))),
    )
    discrete_switch_identity = bool(re.search(
        r"\b(?:mosfet|power fet|n channel fet|p channel fet|bjt|transistor)\b",
        identity_text,
    ))
    discrete_switch_terminals = (
        bool(re.search(r"\b(?:gate|g)\b", switch_terminal_text))
        and bool(re.search(r"\b(?:drain|d|collector|c)\b", switch_terminal_text))
        and bool(re.search(r"\b(?:source|s|emitter|e)\b", switch_terminal_text))
    )
    packaged_driver = bool(re.search(
        r"\b(?:module|board|gate driver|mosfet driver|relay driver|high side driver|low side driver ic)\b",
        identity_text,
    ))
    if discrete_switch_identity and discrete_switch_terminals and not packaged_driver:
        capabilities.update({"switching_element"})
        capabilities.difference_update({
            "driver", "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host",
        })

    # Bare NTC/RTD/thermistor probes are resistive sensing elements.  They do
    # not need independent positive/return rails; the controller module reads
    # the two probe terminals.  Active temperature-sensor modules retain their
    # ordinary sensor power requirements.
    if (
        re.search(r"\b(?:ntc|thermistor|rtd|resistive temperature probe|temperature probe)\b", identity_text)
        and not re.search(r"\b(?:module|board|controller|digital sensor|i2c|spi|onewire|1-wire|amplifier)\b", identity_text)
    ):
        capabilities.update({"sensor", "passive"})
        capabilities.difference_update({"consumes_power", "requires_positive_supply", "requires_return", "protocol_device"})

    # A finished cable/harness is a passive connector path, not a separately
    # powered protocol device.  Its conductors may still participate in USB,
    # CAN, audio, or power edges when it is represented in the live graph.
    if (
        re.search(r"\b(?:cable|pigtail|wire harness|wiring harness|patch lead|extension lead)\b", identity_text)
        and not re.search(r"\b(?:active cable|repeater|converter|adapter board|dock|hub|controller|transceiver)\b", identity_text)
    ):
        capabilities.update({"connector", "passive"})
        capabilities.difference_update({
            "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host", "communication_controller",
            "physical_transceiver", "self_powered",
        })
    # Infer operating sources from source-defining identity fields and terminals.
    # IDs and free-form role prose are intentionally excluded: an identifier such
    # as ``battery_fuse`` or a role such as ``battery overcurrent protection``
    # describes placement, not an energy source.
    source_identity_values = [
        token(value)
        for value in (
            component.get("label"), component.get("name"), component.get("exact_part"),
            component.get("type"), component.get("category"), component.get("normalized_category"),
        )
        if value not in (None, "")
    ]
    source_pattern = (
        r"\b(?:battery(?: pack)?|cell pack|rechargeable battery(?: pack| cells?)?|"
        r"rechargeable cell set|power supply|dc source|power adapter|ac adapter|"
        r"wall adapter|power bank)\b"
    )
    non_source_pattern = (
        r"\b(?:(?:battery|cell) holder|battery monitor|fuel gauge|bms|battery management|"
        r"battery charger|charge controller|fuse|circuit breaker|overcurrent protection|"
        r"power distribution|power switch|connector|pigtail|cable|harness)\b"
    )
    source_identity = any(re.search(source_pattern, value) for value in source_identity_values)
    non_source_identity = any(re.search(non_source_pattern, value) for value in source_identity_values)
    terminal_text = token(" ".join(str(value or "") for value in (
        component.get("voltage"), component.get("interfaces"), component.get("pins"),
    )))
    has_source_terminals = bool(re.search(
        r"\b(?:output|source|vbat|vbus|xt(?:30|60)|dc out|supply rail)\b|"
        r"(?:^|[\s,;/])\+(?:$|[\s,;/])|(?:^|[\s,;/])-(?:$|[\s,;/])",
        terminal_text,
    ))
    if (
        category in {"power_source", "external_power_source"}
        or (
            source_identity
            and not non_source_identity
            and (has_source_terminals or bool(re.search(r"\b\d+(?:\.\d+)?\s*v\b", terminal_text)))
        )
    ):
        capabilities.add("provides_power")
        if any(re.search(r"\b(?:battery(?: pack)?|cell pack|rechargeable battery|rechargeable cells?)\b", value) for value in source_identity_values):
            capabilities.add("energy_storage")

    if re.search(r"\b(?:level shifter|logic level converter)\b", text):
        capabilities.add("level_shifter")
    if re.search(r"\b(?:battery charger|charge controller|charger module|onboard charger|on-board charger)\b", text) and "tool" not in category:
        # An onboard charger belongs to the charging-state branch, not the
        # robot's live operating power tree.  Models frequently categorize it
        # as a generic ``Driver`` which then creates three unrelated structural
        # blockers (missing control, output, and operating supply).  Preserve
        # that it is an active converter while giving validators an explicit
        # lifecycle qualifier.
        capabilities.update({"battery_charger", "power_conversion", "consumes_power", "charging_only"})
        capabilities.difference_update({"provides_power", "driver"})

    charge_connector_identity = bool(re.search(
        r"\b(?:dock|docking|charge|charging)\s+(?:connector|contacts?|inlet|port|interface)|"
        r"(?:connector|contacts?|inlet|port|interface)\s+for\s+(?:dock|docking|charge|charging)\b",
        identity_text,
    ))
    if charge_connector_identity and not re.search(r"\b(?:active|powered|controller|converter|charger module)\b", identity_text):
        capabilities.update({"connector", "passive", "charging_only"})
        capabilities.difference_update({
            "driver", "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host", "communication_controller",
        })
    if re.search(r"\b(?:current limiting resistor|constant current led driver)\b", text):
        capabilities.add("led_current_limiting")

    # Safety/watchdog relays switch an interlock or contactor-control circuit;
    # they are not generic load drivers. Keeping the legacy ``Driver``
    # capability causes driver-output rules to demand an actuator/load path and
    # turns one incomplete relay supply into several duplicate blockers. The
    # relay still consumes operating power and remains subject to the ordinary
    # positive/return-path rules.
    if is_safety_control_component(component):
        capabilities.discard("driver")
        capabilities.add("safety_control")
        capabilities.add("power_switching")
        capabilities.add("consumes_power")
    # Infer inductive loads from the physical component identity, not from
    # surrounding role/connection prose.  Otherwise a battery on a "motor
    # rail", a motor power switch, a bulk capacitor, or a controller with
    # motor outputs can all be mislabeled as inductive loads.
    inductive_identity = token(" ".join(str(value or "") for value in (
        component.get("id"), component.get("label"), component.get("name"),
        component.get("type"), component.get("category"),
    )))
    if (
        re.search(
            r"\b(?:solenoid|relay coil|inductor|"
            r"(?:dc|brushed|brushless|bldc|stepper|servo|gear)?[ -]?motors?)\b",
            inductive_identity,
        )
        and "driver" not in role
        and category not in {"mechanical_load", "mechanical_structure", "support", "tool"}
        and not re.search(
            r"\b(?:motor driver|esc|electronic speed controller|controller board|"
            r"battery|cell|capacitor|switch|controller|arduino|fuse|regulator|power supply)\b",
            inductive_identity,
        )
        and not re.search(r"\b(?:propeller|fan blade|wheel|gear|pulley|belt|shaft load)\b", inductive_identity)
    ):
        capabilities.add("inductive_load")
    if re.search(r"\b(?:microphone|line input|audio source)\b", text):
        capabilities.add("audio_source")
    if re.search(r"\b(?:audio amplifier|class[ -]?[abd] amplifier|headphone amplifier)\b", text):
        capabilities.update({"audio_amplifier", "driver", "consumes_power"})
    if re.search(r"\b(?:rf transceiver|lora|zigbee|wireless module)\b", text):
        capabilities.update({"rf_transceiver", "protocol_device", "consumes_power"})
    if re.search(r"\bantenna\b", text):
        capabilities.add("antenna")
        # Standalone RF antennas and passive RF connectors are not powered
        # protocol devices.  Active antennas/LNAs retain their power needs.
        if (
            re.search(r"\b(?:antenna|mmcx|u\.fl|sma|rhcp|lhcp|dipole|whip|patch)\b", identity_text)
            and not re.search(r"\b(?:active antenna|powered antenna|lna|low[ -]?noise amplifier|antenna amplifier)\b", text)
        ):
            capabilities.add("passive")
            capabilities.difference_update({
                "consumes_power", "requires_positive_supply", "requires_return",
                "protocol_device", "protocol_host", "rf_transceiver",
            })

    # A chassis, enclosure, frame, bracket, propeller, or other mechanical-only
    # object cannot become an electrical protocol device merely because one of
    # its cutouts is named after the connector that passes through it (for
    # example ``USB-C opening``).  Structured mechanical identity overrides
    # interface-name keyword inference unless the model explicitly marked the
    # component active.
    explicitly_active = component.get("active") is True or component.get("mechanical_only") is False and bool(
        _explicit_capabilities(component) & _ACTIVE_CAPABILITIES
    )
    not_powered_text = bool(re.search(
        r"\b(?:not powered|not electrically powered|no electrical power|n/?a|not applicable)\b",
        token(component.get("voltage")),
    ))
    if (category in {"mechanical_structure", "mechanical_load"} or not_powered_text) and not explicitly_active:
        capabilities.difference_update(
            _ACTIVE_CAPABILITIES
            | {
                "consumes_power", "requires_positive_supply", "requires_return",
                "provides_power", "energy_storage", "power_conversion",
                "protocol_device", "protocol_host", "communication_controller",
                "physical_transceiver", "rf_transceiver", "audio_amplifier",
            }
        )
        capabilities.add("mechanical_structure")

    # External connectors/devices that explicitly expose a supply rail are
    # real energy sources for that branch (OBD-II pin 16, USB VBUS, wall
    # adapter output, bench-supply terminals).  This is evidence-based and does
    # not turn ordinary data-only external interfaces into power sources.
    external_supply_text = token(" ".join([
        identity_text, role, str(component.get("voltage") or ""),
        " ".join(str(value or "") for value in (component.get("pins") or [])),
    ]))
    if (
        re.search(r"\b(?:external|vehicle|car|host|wall|bench|usb|obd)\b", external_supply_text)
        and re.search(r"\b(?:vbat|vbus|pin 16|power source|supply|[0-9]+(?:\.[0-9]+)?\s*v)\b", external_supply_text)
        and re.search(r"\b(?:output|source|provides?|supply|vbat|vbus|pin 16)\b", external_supply_text)
    ):
        capabilities.update({"external_interface", "provides_power"})

    # A device with its own operating battery is self-powered even when the
    # model omits the explicit boolean. Charging-only ports do not create an
    # operating power dependency. Backup/retention cells do not qualify because
    # the device still depends on its primary external rail during operation.
    internal_power_text = token(" ".join(str(value or "") for value in (
        component.get("voltage"), component.get("description"), component.get("interfaces"),
        component.get("pins"), component.get("power_source"), component.get("power"),
    )))
    internal_operating_source = bool(re.search(
        r"\b(?:self[ -]?powered|battery[ -]?powered|powered by (?:its|an?|the) internal "
        r"(?:rechargeable )?(?:battery|cell)|internal (?:rechargeable )?(?:battery|cell)|"
        r"built[ -]?in (?:rechargeable )?(?:battery|cell)|own battery)\b",
        internal_power_text,
    ))
    backup_only = bool(re.search(
        r"\b(?:backup|retention|reserve|emergency) (?:battery|cell)|(?:battery|cell) backup\b",
        internal_power_text,
    )) and not bool(re.search(r"\bself[ -]?powered\b", internal_power_text))
    operating_input_text = token(" ".join(str(value or "") for value in (
        component.get("interfaces"), component.get("pins"), component.get("voltage"),
    )))
    external_operating_input = bool(re.search(
        r"\b(?:vin|vcc|vdd|dc input|power input|supply input|operating input|"
        r"[0-9]+(?:\.[0-9]+)?\s*v (?:input|supply))\b",
        operating_input_text,
    ))
    charging_only = bool(re.search(r"\b(?:usb|dc)?[ -]?(?:charge|charging)(?: port| input)?\b", operating_input_text))
    if internal_operating_source and not backup_only and (not external_operating_input or charging_only):
        capabilities.add("self_powered")
        capabilities.difference_update({"consumes_power", "requires_positive_supply", "requires_return"})

    externally_powered_by_itself = bool(
        selected_status in {"external", "external device", "external interface", "user owned", "user-owned"}
        or category in {"external_interface", "external_power_source"}
        or (
            re.search(r"\b(?:radio transmitter|radio controller|handheld controller|pilot radio|phone|iphone|tablet|laptop)\b", text)
            and re.search(
                r"\b(?:internal|own|user[ -]?managed|two[ -]?cell|2s)\b.*\b(?:battery|supply|power)\b|\bexternal\b",
                token(" ".join([text, str(component.get("voltage") or "")]))
            )
        )
        or (
            re.search(r"\b(?:external|user[ -]?provided|user[ -]?owned)\b", text)
            and re.search(
                r"\b(?:self[ -]?powered|internal battery powered|own battery|battery powered|"
                r"external device|audio source|phone|tablet|laptop|handheld|hand controller|radio transmitter)\b",
                text,
            )
        )
        or re.search(
            r"\b(?:internal battery powered|powered by (?:its|an) internal battery|"
            r"handheld radio transmitter|hand controller)\b",
            text,
        )
    )
    # External supervisory/network endpoints are operating context, not onboard
    # loads. Generators often omit selected_status="external" while still
    # declaring voltage="external" and describing a user-owned route supervisor.
    # Treat that structured combination as authoritative unless real power
    # terminals are explicitly present.
    external_voltage_declared = token(component.get("voltage")) in {
        "external", "offboard", "off board", "user supplied", "user-supplied",
    }
    external_identity_declared = bool(re.search(
        r"\b(?:external|off[ -]?board|user[ -]?owned|user[ -]?provided|facility)\b",
        token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "role", "description", "selected_status",
        ))),
    ))
    explicit_power_terminal = bool(re.search(
        r"\b(?:vcc|vdd|vin|vbat|vbus|power input|supply input|gnd|ground)\b",
        token(" ".join(str(component.get(key) or "") for key in (
            "interfaces", "pins", "typed_interfaces",
        ))),
    ))
    if external_voltage_declared and external_identity_declared and not explicit_power_terminal:
        capabilities.update({"external_interface", "self_powered"})
        capabilities.difference_update({"consumes_power", "requires_positive_supply", "requires_return"})

    external_command_infrastructure = bool(
        re.search(
            r"\b(?:operator|supervisor|facility|external)\b.{0,50}\b(?:wi[ -]?fi network|command station|"
            r"wi[ -]?fi operator station|operator station|control station|supervisory interface|"
            r"network service|route infrastructure)\b",
            text,
        )
        or re.search(
            r"\b(?:operator wi[ -]?fi network|external wi[ -]?fi operator station|"
            r"external operator station|external command station|facility network)\b",
            text,
        )
    ) and bool(re.search(
        r"\bexternal\b",
        token(" ".join([text, str(component.get("voltage") or "")]))
    ))
    if external_command_infrastructure:
        capabilities.update({"external_interface", "self_powered"})
        capabilities.difference_update({"consumes_power", "requires_positive_supply", "requires_return"})

    if externally_powered_by_itself:
        capabilities.update({"external_interface", "self_powered"})
        capabilities.difference_update({"consumes_power", "requires_positive_supply", "requires_return"})

    if (
        re.search(r"\b(?:speaker|headphone|woofer|tweeter|transducer)\b", text)
        and re.search(r"\b(?:load|ohm|full[ -]?range|matched pair|speaker set|headphone)\b", text)
        and not capabilities & {"driver", "audio_amplifier"}
    ):
        capabilities.update({"actuator", "passive"})
        capabilities.difference_update({"consumes_power", "requires_positive_supply", "requires_return"})

    # A holder, monitor, BMS, connector, or charger is not an energy source just
    # because its description contains "battery".
    if component_identity_matches(component, r"\b(?:battery|cell) holder\b"):
        capabilities.difference_update({"provides_power", "energy_storage", "consumes_power"})
        capabilities.add("assembly_support")
    if component_identity_matches(
        component, r"\b(?:battery monitor|fuel gauge|bms|battery management)\b"
    ):
        capabilities.discard("provides_power")
        capabilities.discard("energy_storage")
    if "battery_charger" in capabilities:
        capabilities.discard("provides_power")
        capabilities.discard("energy_storage")
    if "bench_tool" in capabilities or "assembly_support" in capabilities:
        capabilities.difference_update({"provides_power", "consumes_power", "requires_positive_supply", "requires_return"})

    # Final identity overrides run after category/role inference so generic
    # categories cannot turn passive probes, cables, or bias resistors into
    # powered protocol endpoints.  These parts may carry a protocol-named net,
    # but they do not independently consume power or implement the bus.
    passive_probe = bool(
        (
            re.search(r"\b(?:ntc|thermistor|rtd|resistive temperature probe|temperature probe)\b", primary_identity_text)
            or re.search(r"\bpassive sensor input\b|\b2[ -]?wire ntc\b", primary_identity_text)
        )
        and not re.search(r"\b(?:digital sensor module|i2c sensor|spi sensor|onewire module|1-wire module|sensor amplifier)\b", primary_identity_text)
    )
    passive_interconnect = bool(
        re.search(
            r"\b(?:cable|pigtail|wire harness|wiring harness|patch lead|extension lead|"
            r"terminal block|terminal strip|barrier strip|pluggable terminal|screw terminal(?: block)?|"
            r"pcb terminal(?: block)?|field wiring terminal)\b",
            primary_identity_text,
        )
        and not re.search(r"\b(?:active cable|repeater|converter|adapter board|dock|hub|controller|transceiver)\b", primary_identity_text)
    )
    passive_bias = bool(
        re.search(r"\b(?:pull[ -]?up|pull[ -]?down|bias resistor|termination resistor|series resistor|current limiting resistor)\b", object_identity_text)
        and not re.search(r"\b(?:module|board|controller|transceiver|driver|regulator)\b", object_identity_text)
    )
    if passive_probe:
        capabilities.update({"sensor", "passive"})
    if passive_interconnect:
        capabilities.update({"connector", "passive"})
    if passive_bias:
        capabilities.add("passive")
    if passive_probe or passive_interconnect or passive_bias:
        capabilities.difference_update({
            "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host", "communication_controller",
            "physical_transceiver", "rf_transceiver", "self_powered",
        })

    # Hard physical exclusions beat malformed generated source metadata. An
    # antenna, RF connector, passive/mechanical part, ordinary sensor/load,
    # transceiver, actuator, motor, or heatsink cannot become an energy source
    # merely because the model emitted ``provides_power=true`` or a misleading
    # category. This is intentionally applied after all generic inference.
    if hard_energy_source_exclusion(component):
        capabilities.difference_update({"provides_power", "energy_storage"})

    # Source and load requirements are derived last, after exclusions.
    active = bool(capabilities & _ACTIVE_CAPABILITIES)
    self_powered = "self_powered" in capabilities or "external_interface" in capabilities
    passive = "passive" in capabilities or "dry_contact" in capabilities
    if active and not self_powered and not passive and "provides_power" not in capabilities:
        capabilities.update({"consumes_power", "requires_positive_supply", "requires_return"})
    if "consumes_power" in capabilities and not (self_powered or passive):
        capabilities.update({"requires_positive_supply", "requires_return"})
    if "dry_contact" in capabilities:
        capabilities.difference_update({"consumes_power", "requires_positive_supply", "requires_return"})
    if "provides_power" in capabilities and category == "power_source":
        capabilities.discard("consumes_power")
        capabilities.discard("requires_positive_supply")

    return sorted(capabilities)


def is_support_component(component: Mapping[str, Any]) -> bool:
    caps = set(component.get("capabilities") or infer_capabilities(component))
    category = component.get("normalized_category") or normalize_category(component)
    return bool(caps & {"bench_tool", "assembly_support"}) or category in _SUPPORT_CATEGORIES


def is_live_component(component: Mapping[str, Any]) -> bool:
    if component.get("live") is not None:
        return bool(component.get("live"))
    if is_support_component(component):
        return False
    return not bool(component.get("mechanical_only"))


def enrich_component_capabilities(component: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """Add normalized role/capability fields without dropping legacy fields."""
    raw_capabilities = component.get("capabilities")
    if isinstance(raw_capabilities, list) and any(isinstance(value, Mapping) for value in raw_capabilities):
        component.setdefault(
            "capability_details",
            [dict(value) for value in raw_capabilities if isinstance(value, Mapping)],
        )
    category = normalize_category(component)
    capabilities = infer_capabilities(component)
    cap_set = set(capabilities)
    component["normalized_category"] = category
    component["capabilities"] = capabilities
    component["optional"] = bool(
        component.get("optional")
        or component.get("required") is False
        or token(component.get("selected_status")) in {"optional", "addon", "add on"}
    )
    component["support_only"] = bool(cap_set & {"bench_tool", "assembly_support"})
    component["tool"] = "bench_tool" in cap_set
    component["mechanical_only"] = bool(
        cap_set & {"mechanical_structure"}
        and not cap_set & _ACTIVE_CAPABILITIES
    )
    component["active"] = bool(cap_set & _ACTIVE_CAPABILITIES) and "passive" not in cap_set
    component["passive"] = "passive" in cap_set
    component["self_powered"] = bool(
        component.get("self_powered") is True
        or "self_powered" in cap_set
        or "external_interface" in cap_set
    )
    component["live"] = not (component["support_only"] or component["mechanical_only"])
    component.setdefault("electrical_role", component.get("role") or category.replace("_", " "))
    component.setdefault("subsystem", component.get("layer") or "system")
    requirements = dict(component.get("power_requirements") or {})
    if component["support_only"] or component["mechanical_only"] or component["passive"]:
        requirements["requires_positive_supply"] = False
        requirements["requires_return"] = False
        requirements["self_powered"] = False
    else:
        requirements.setdefault("requires_positive_supply", "requires_positive_supply" in cap_set)
        requirements.setdefault("requires_return", "requires_return" in cap_set)
        requirements.setdefault("self_powered", component["self_powered"])
    component["power_requirements"] = requirements
    component.setdefault("uncertainties", list(component.get("uncertainty") or []))
    component.setdefault("constraints", [])
    return component
