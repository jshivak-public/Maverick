"""Normalization into Maverick's typed electronic graph model."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Optional, Sequence, Set, Tuple

from .capabilities import component_text, enrich_component_capabilities, slug, token
from .interface_semantics import normalize_architecture_interface_semantics
from .domain_semantics import normalize_architecture_domain_semantics


PROTOCOL_ALIASES = {
    "spi": "spi",
    "serial peripheral interface": "spi",
    "i2c": "i2c",
    "i²c": "i2c",
    "twi": "i2c",
    "uart": "uart",
    "serial": "uart",
    "ttl serial": "uart",
    "crsf": "uart",
    "crossfire serial": "uart",
    "crossfire shot": "uart",
    "can": "can",
    "can bus": "can",
    "rs485": "rs485",
    "rs-485": "rs485",
    "rs 485": "rs485",
    "modbus rtu": "rs485",
    "usb": "usb",
    "usb2": "usb",
    "usb 2": "usb",
    "usb 2 0": "usb",
    "usb3": "usb",
    "usb 3": "usb",
    "usb 3 0": "usb",
    "usb 3 1": "usb",
    "usb 3 2": "usb",
    "superspeed usb": "usb",
    "usb superspeed": "usb",
    "usb c": "usb",
    "csi": "csi",
    "mipi csi": "csi",
    "camera serial interface": "csi",
    "serial camera interface": "csi",
    "pwm": "pwm",
    "dshot": "pwm",
    "analog": "analog",
    "adc": "analog",
    "audio": "audio",
    "rf": "rf",
    "wireless": "rf",
    "air link": "rf",
    "elrs": "rf",
    "expresslrs": "rf",
    "mechanical": "mechanical",
}


def _repair_entry(
    rule: str,
    subject_type: str,
    subject_id: str,
    field: str,
    original: Any,
    repaired: Any,
    confidence: float = 1.0,
    changed_buildability: bool = False,
) -> Dict[str, Any]:
    return {
        "id": f"repair_{slug(rule)}_{slug(subject_id)}_{slug(field)}",
        "rule": rule,
        "subject_type": subject_type,
        "subject_id": subject_id,
        "field": field,
        "original_value": original,
        "repaired_value": repaired,
        "confidence": confidence,
        "changed_buildability": changed_buildability,
    }


def _unique_id(candidate: Any, used: Set[str], prefix: str) -> str:
    base = slug(candidate, prefix)
    value = base
    index = 2
    while value in used:
        value = f"{base}_{index}"
        index += 1
    used.add(value)
    return value


def _explicit_composite_usb_text(*values: Any) -> bool:
    """Return whether text declares a standard USB host/device cable bundle.

    This is stronger than seeing the word ``serial``. A USB serial device is
    still connected over USB on the wire, and a declared host/device cable
    necessarily carries the standard VBUS, GND, D+, and D- conductors unless
    the architecture explicitly marks it data-only or self-powered.
    """
    text = token(" ".join(str(value or "") for value in values))
    if not re.search(r"\busb\b", text):
        return False
    if re.search(r"\b(?:data[ -]?only|no[ -]?vbus|self[ -]?powered usb)\b", text):
        return False
    return bool(re.search(
        r"\b(?:usb host|usb device|host[ -]?device|composite usb|usb composite|"
        r"usb[ -]?[ac]|micro[ -]?usb|micro[ -]?b|usb cable|serial and power|"
        r"data and power|power and data|supplies .{0,40} carries)\b",
        text,
    ))


def _explicit_host_powered_camera_link(*values: Any) -> bool:
    """Return whether one camera-host link explicitly carries data and power.

    Raspberry Pi CSI/MIPI camera modules receive their operating supply and
    return through the same ribbon connection as image data. Treating that
    cable as data-only creates false missing-positive/return blockers even when
    the generated architecture states that the camera is powered through CSI.
    The repair is intentionally evidence-bound: both a camera-link token and an
    explicit power-through-host statement must be present.
    """
    text = token(" ".join(str(value or "") for value in values))
    if re.search(r"\b(?:data[ -]?only|no power|self[ -]?powered)\b", text):
        return False
    camera_link = bool(re.search(
        r"\b(?:mipi[ -]?csi|csi(?:[- _]?2)?|camera serial interface|camera ribbon|csi ffc)\b",
        text,
    ))
    host_power = bool(re.search(
        r"\b(?:powered through|power(?:ed)? via|power and data|data and power|"
        r"interface and camera power|supplies (?:the )?camera|carries (?:camera )?power|"
        r"supplied power through|supplies power through|provides power through|"
        r"camera data and (?:supplied )?power|power through (?:the )?(?:pi )?csi|"
        r"host[ -]supplied (?:camera )?power|host[ -]powered (?:camera )?link|"
        r"host[ -]provided (?:camera )?power|host provides (?:the )?camera power|"
        r"csi host[ -]supplied|csi host power|host supplies (?:the )?camera over csi|"
        r"csi(?: ribbon| link| cable)? with host power|with host power)\b",
        text,
    ))
    return camera_link and host_power


def infer_protocol(*values: Any) -> str:
    text = token(" ".join(str(value or "") for value in values))
    compact = re.sub(r"[^a-z0-9+]+", " ", text)
    # Prefer the physical USB transport over the generic word ``serial`` in
    # descriptions such as "USB serial and power". Without this precedence a
    # normal RPLIDAR USB cable is misclassified as UART.
    if _explicit_composite_usb_text(*values):
        return "usb"
    if _explicit_host_powered_camera_link(*values):
        return "csi"
    # Match the most specific transport name before generic aliases.  In
    # particular, ``Camera Serial Interface`` is CSI, not UART, and ``Serial
    # Peripheral Interface`` is SPI, not generic serial.  Dict insertion order
    # is too fragile for this because new aliases can otherwise accidentally
    # make the word ``serial`` win first.
    for alias, protocol in sorted(
        PROTOCOL_ALIASES.items(),
        key=lambda item: (-len(item[0]), item[0]),
    ):
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", compact):
            return protocol
    if re.search(r"\b(?:sda|scl)\b", compact):
        return "i2c"
    if re.search(r"\b(?:sck|sclk|mosi|miso|chip select)\b|\bcs\d*\b", compact):
        return "spi"
    if re.search(r"\b(?:canh|canl|txcan|rxcan|twai(?: tx| rx)?)\b", compact):
        return "can"
    if re.search(r"\b(?:d\+|d\-|vbus)\b", text):
        return "usb"
    # Composite/CVBS video is an analog signal even when the generated edge is
    # called simply ``CAM_VIDEO`` or ``OSD_VIDEO``.  Without this inference the
    # quality gate can see an analog camera/VTX participant but miss the actual
    # camera -> OSD -> VTX conductors and reject an otherwise complete design.
    if re.search(
        r"\b(?:cvbs|composite video|analog video|analog camera input|"
        r"analog camera output|analog vtx video input|analog vtx video output)\b",
        text,
    ):
        return "analog"
    return ""


def infer_link_mode(
    raw: Mapping[str, Any],
    protocol: str,
    roles: Sequence[str],
    classification: str,
) -> str:
    """Infer link topology from structured edge evidence.

    This separates conventional full-duplex UART from legitimate simplex,
    half-duplex, and one-conductor control links without naming any particular
    device or product.
    """
    explicit = token(
        raw.get("link_mode")
        or raw.get("duplex")
        or raw.get("topology")
        or raw.get("communication_mode")
        or raw.get("bus_mode")
    )
    aliases = {
        "full duplex": "full_duplex",
        "full-duplex": "full_duplex",
        "bidirectional": "full_duplex",
        "two way": "full_duplex",
        "two-way": "full_duplex",
        "half duplex": "half_duplex",
        "half-duplex": "half_duplex",
        "simplex": "simplex",
        "simplex tx": "simplex_tx",
        "simplex rx": "simplex_rx",
        "tx only": "simplex_tx",
        "transmit only": "simplex_tx",
        "rx only": "simplex_rx",
        "receive only": "simplex_rx",
        "one wire": "single_wire",
        "one-wire": "single_wire",
        "single wire": "single_wire",
        "single-wire": "single_wire",
    }
    if explicit in aliases:
        return aliases[explicit]
    role_set = set(roles or [])
    text = token(" ".join(str(raw.get(key) or "") for key in (
        "label", "interface", "description", "reason", "source_pin", "target_pin",
        "from_pin", "to_pin", "member_wires", "direction",
    )))
    if re.search(r"\b(?:one|single)[ -]?wire\b", text):
        return "single_wire"
    if re.search(r"\b(?:simplex|one[ -]?way|unidirectional)\b", text):
        if "TX" in role_set and "RX" not in role_set:
            return "simplex_tx"
        if "RX" in role_set and "TX" not in role_set:
            return "simplex_rx"
        return "simplex"
    if re.search(r"\b(?:tx|transmit)[ -]?only\b", text):
        return "simplex_tx"
    if re.search(r"\b(?:rx|receive)[ -]?only\b", text):
        return "simplex_rx"
    if protocol == "uart":
        if classification == "control" and not role_set & {"TX", "RX"}:
            return "single_wire"
        return "full_duplex"
    return ""


def extract_signal_roles(*values: Any, protocol: str = "") -> List[str]:
    """Extract electrical signal roles from labels, pins, and member wires."""
    flattened: List[str] = []
    for value in values:
        if isinstance(value, Mapping):
            flattened.extend(str(entry or "") for entry in value.values())
        elif isinstance(value, (list, tuple, set)):
            for entry in value:
                if isinstance(entry, Mapping):
                    flattened.extend(str(item or "") for item in entry.values())
                else:
                    flattened.append(str(entry or ""))
        else:
            flattened.append(str(value or ""))
    # Underscore-delimited schema values such as ``ground_return`` and
    # ``pullup_sda`` are semantic separators, not part of the signal token.
    # Treating underscores as word characters made otherwise explicit roles
    # disappear at the normalization boundary.
    text = " ".join(flattened).upper().replace("_", " ")
    text = re.sub(r"TX\s*CAN", "TXCAN", text)
    text = re.sub(r"RX\s*CAN", "RXCAN", text)
    roles: Set[str] = set()
    patterns = (
        ("SCK", r"\b(?:SCK|SCLK|SPI[_ -]?CLK|CLOCK)\b"),
        ("MOSI", r"\b(?:MOSI|COPI|SDI|DIN)\b"),
        ("MISO", r"\b(?:MISO|CIPO|SDO|DOUT)\b"),
        ("CS", r"\b(?:CS\d*|SS\d*|NSS|CHIP[_ -]?SELECT)\b"),
        ("SDA", r"\bSDA\b"),
        ("SCL", r"\bSCL\b"),
        # TXD/RXD are ambiguous names shared by UART devices and CAN
        # transceivers.  Keep the generic patterns CAN-specific and resolve
        # bare TXD/RXD using the protocol context below.
        ("TXCAN", r"\b(?:TXCAN|CAN[_ -]?TX)\b"),
        ("RXCAN", r"\b(?:RXCAN|CAN[_ -]?RX)\b"),
        ("CANH", r"\bCAN[_ -]?H\b|\bCANH\b"),
        ("CANL", r"\bCAN[_ -]?L\b|\bCANL\b"),
        ("D+", r"(?:^|[^A-Z0-9])D\+(?:$|[^A-Z0-9])|\b(?:DPLUS|USB DP)\b"),
        ("D-", r"(?:^|[^A-Z0-9])D-(?:$|[^A-Z0-9])|\b(?:DMINUS|USB DM)\b"),
        ("VBUS", r"\bVBUS\b"),
        ("CC", r"\bCC[12]?\b"),
        ("GROUND", r"\b(?:GND|GROUND|0V|RETURN|VSS)\b"),
        ("POSITIVE", r"\b(?:VCC|VDD|VIN|VBAT|V\+|POWER|SUPPLY|RAIL|3V3|5V|12V|24V)\b"),
        ("PWM", r"\b(?:PWM|DSHOT|SERVO[_ -]?SIGNAL)\b"),
        ("ANALOG", r"\b(?:ANALOG|ADC|AIN|AOUT)\b"),
        ("AUDIO", r"\b(?:AUDIO|MIC|LINE[_ -]?(?:IN|OUT)|SPEAKER)\b"),
        ("CONTROL", r"\b(?:CONTROL|CTRL|ENABLE|EN|GATE|STEP|DIR|RESET|INTERRUPT|IRQ)\b"),
        ("MOTOR_OUTPUT", r"\b(?:MOTOR[_ -]?(?:OUT|PHASE)|PHASE[_ -]?[ABC]|U/V/W|LOAD[_ -]?OUTPUT)\b"),
    )
    for role, pattern in patterns:
        if re.search(pattern, text):
            roles.add(role)
    if protocol == "analog" and re.search(
        r"\b(?:CVBS|COMPOSITE(?: VIDEO)?|VIDEO(?: IN| OUT| INPUT| OUTPUT)?|"
        r"CAM(?:ERA)?(?: IN| OUT| INPUT| OUTPUT)?)\b",
        text,
    ):
        # Analog-video hardware normally labels its conductor VIDEO/CVBS rather
        # than ANALOG or AOUT.  Protocol context makes those names unambiguous.
        roles.add("ANALOG")
    if protocol == "uart":
        # UART module pin labels commonly use TXD/RXD.  Treat those as UART
        # roles rather than CAN-transceiver roles when the connection is UART.
        if re.search(r"\b(?:TX|TXD)\d*\b", text):
            roles.add("TX")
        if re.search(r"\b(?:RX|RXD)\d*\b", text):
            roles.add("RX")
    elif protocol == "can":
        # On a CAN transceiver, TXD/RXD are the controller-side CAN roles.
        if re.search(r"\bTXD\b", text):
            roles.add("TXCAN")
        if re.search(r"\bRXD\b", text):
            roles.add("RXCAN")
    if protocol == "rs485":
        if re.search(r"\b(?:A|D\+)\b", text):
            roles.add("A")
        if re.search(r"\b(?:B|D-)\b", text):
            roles.add("B")
        if re.search(r"\b(?:DE|DRIVER ENABLE)\b", text):
            roles.add("DE")
        if re.search(r"\b(?:RE|RECEIVER ENABLE)\b", text):
            roles.add("RE")
    return sorted(roles)


def _terminal_power_kind(
    name: str,
    raw: Mapping[str, Any],
    component: Mapping[str, Any],
) -> str:
    """Classify ordinary signed/rail terminals using component ownership.

    Generated architectures frequently expose concrete terminals such as
    ``BAT+``, ``VIN-``, ``VOUT+``, ``5V`` and ``GND1-5`` while leaving their
    typed kind blank.  Treating those names as ``unknown`` prevents the power
    compiler and Auditor from seeing an otherwise explicit source, input, or
    return path.  This helper is deliberately limited to terminal-shaped names
    and never reclassifies data/control/mechanical interfaces.
    """
    explicit = token(raw.get("interface_kind") or raw.get("kind"))
    if explicit in {"control", "signal", "data", "mechanical", "rf", "wireless"}:
        return ""

    terminal = str(raw.get("pin") or name or "").strip()
    compact = re.sub(r"\s+", "", terminal.upper().replace("_", ""))
    if not compact:
        return ""

    # A combined connector declaration such as CHARGE+/CHARGE- is not one
    # typed conductor.  Leave it for connection-level pair splitting.
    if "/" in compact and "+" in compact and "-" in compact:
        return ""

    if (
        compact.startswith(("GND", "GROUND", "VSS", "0V", "NEG", "RETURN"))
        or compact in {"-", "B-", "BAT-", "CELL-", "VIN-", "VOUT-", "OUT-", "LOAD-", "DC-", "PWR-", "POWER-"}
        or re.fullmatch(r"(?:B|BAT|CELL|VIN|VOUT|OUT|LOAD|DC|PWR|POWER)-\d*", compact)
    ):
        return "ground"

    output_positive = bool(
        re.fullmatch(r"(?:VOUT|OUT|LOAD|OUTPUT|PWR(?:OUT)?|POWEROUT|SOURCE)\+?\d*", compact)
        or re.search(r"(?:^|[^A-Z0-9])(?:VOUT|OUT|LOAD|OUTPUT)\+(?:$|[^A-Z0-9])", terminal.upper())
    )
    input_positive = bool(
        re.fullmatch(r"(?:VIN|DCIN|INPUT|PWRIN|POWERIN|VCC|VDD|VBUS|VBAT|BAT|B|CELL)\+?\d*", compact)
        or compact in {"3V3", "3.3V", "4V5", "5V", "9V", "12V", "19V", "24V", "28V", "48V"}
        or re.fullmatch(r"(?:3V3|4V5|5V|9V|12V|19V|24V|28V|48V)(?:IN)?\d*", compact)
    )

    caps = set(component.get("capabilities") or [])
    normalized_category = token(component.get("normalized_category") or component.get("type"))
    component_identity = token(" ".join(str(component.get(key) or "") for key in (
        "id", "label", "name", "type", "category", "role", "description",
    )))
    source_only = (
        "provides_power" in caps
        and "consumes_power" not in caps
        and "power_conversion" not in caps
    ) or normalized_category in {"power source", "power_source", "external power source", "external_power_source"}
    real_source_identity = bool(re.search(
        r"\b(?:battery|cell pack|power supply|wall adapter|mains adapter|usb[ -]?c source|power bank)\b",
        component_identity,
    ))
    regulated_provider = bool(
        "power_conversion" in caps
        or normalized_category in {"regulator", "power distribution", "power_distribution"}
        or re.search(r"\b(?:regulator|converter|buck|boost|bec|power distribution|fused distribution)\b", component_identity)
    )

    if output_positive:
        return "power_source"
    if input_positive:
        # BAT+/CELL+ belongs to a source when the owning component is plainly a
        # battery/source.  Bare logic rails such as 5V/VCC/VDD on controllers,
        # sensors, computers, and radios are inputs even when a legacy adapter
        # incorrectly stamped them with direction=output/current_role=source.
        if compact in {"BAT", "BAT+", "B", "B+", "CELL", "CELL+", "VBAT"} and (source_only or real_source_identity):
            return "power_source"
        explicit_output = (
            token(raw.get("direction")) == "output"
            or token(raw.get("current_role")) in {"source", "positive output", "power output"}
        )
        if explicit_output and (source_only or real_source_identity or regulated_provider):
            return "power_source"
        return "power_input"
    return ""


def _interface_kind(name: str, raw: Mapping[str, Any], component: Mapping[str, Any]) -> str:
    explicit = token(raw.get("interface_kind") or raw.get("kind"))
    current_role = token(raw.get("current_role"))
    direction = token(raw.get("direction"))
    # Deterministic repair may create a pin-backed control interface for a
    # contactor/relay coil after the LLM attached that conductor to a broad
    # power interface.  Preserve that explicit typed decision instead of
    # re-inferring the interface from voltage-bearing words such as "24 V
    # coil" and silently turning it back into a power input.
    if explicit in {"control", "signal", "data", "mechanical", "rf", "wireless"}:
        return {
            "wireless": "rf",
        }.get(explicit, explicit)
    terminal_kind = _terminal_power_kind(name, raw, component)
    if terminal_kind:
        return terminal_kind
    if current_role in {"return", "ground", "ground return", "reference"}:
        return "ground"
    if current_role in {"positive output", "power output", "source", "load output"}:
        return "power_source"
    if current_role in {"positive input", "power input", "sink"}:
        return "power_input"
    if explicit in {"resource", "power", "supply"} and direction == "output":
        return "power_source"
    aliases = {
        "resource": "power_input",
        "power": "power_input",
        "supply": "power_input",
        "power input": "power_input",
        "positive input": "power_input",
        "power source": "power_source",
        "power output": "power_source",
        "positive output": "power_source",
        "data": "data",
        "signal": "signal",
        "control": "control",
        "mechanical": "mechanical",
        "rf": "rf",
        "wireless": "rf",
        "ground": "ground",
        "return": "ground",
    }
    if explicit in aliases:
        return aliases[explicit]
    text = token(name)
    if re.search(r"\b(?:ground|gnd|return|vss|0v)\b", text):
        return "ground"
    if re.search(r"\b(?:output|out|source)\b", text) and re.search(r"\b(?:power|rail|supply|vcc|vdd|vbus|\d+(?:\.\d+)?v)\b", text):
        return "power_source"
    if re.search(r"\b(?:power|rail|supply|vin|vcc|vdd|vbus|\d+(?:\.\d+)?v)\b", text):
        return "power_input"
    if "mechanical" in text or "shaft" in text or "mount" in text:
        return "mechanical"
    if "rf" in text or "antenna" in text or "wireless" in text:
        return "rf"
    if "control" in text or "pwm" in text or "gpio" in text:
        return "control"
    if infer_protocol(text):
        return "data"
    return aliases.get(explicit, explicit or "unknown")


def _direction(name: str, raw: Mapping[str, Any], kind: str) -> str:
    if kind == "ground":
        return "passive"
    explicit = token(raw.get("direction"))
    if explicit in {"input", "output", "bidirectional", "passive", "none"}:
        return explicit
    text = token(name)
    if re.search(r"\b(?:input| in|receive|rx|sink)\b", f" {text}"):
        return "input"
    if re.search(r"\b(?:output| out|transmit|tx|source)\b", f" {text}"):
        return "output"
    if kind in {"mechanical", "ground"}:
        return "passive"
    return "bidirectional"


def _positive_int(value: Any, default: int = 1) -> int:
    """Normalize permissive schema multiplicities without rejecting good graphs."""
    if isinstance(value, str):
        word = token(value)
        named = {
            "one": 1,
            "single": 1,
            "two": 2,
            "pair": 2,
            "three": 3,
            "four": 4,
        }
        if word in named:
            return named[word]
    try:
        return max(int(value), 1)
    except (TypeError, ValueError):
        return max(int(default), 1)


def _first_present(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value not in (None, ""):
            return value
    return None


def _interface_property(raw: Mapping[str, Any], *keys: str) -> Any:
    value = _first_present(raw, *keys)
    if value not in (None, ""):
        return value
    for container_name in ("provided_properties", "required_properties", "properties"):
        container = raw.get(container_name)
        if not isinstance(container, Mapping):
            continue
        value = _first_present(container, *keys)
        if value not in (None, ""):
            return value
    return None


def _voltage_values(value: Any) -> List[float]:
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, Mapping):
        values = []
        for key in ("nominal_v", "voltage_v", "min_v", "max_v", "minimum_v", "maximum_v"):
            parsed = value.get(key)
            if isinstance(parsed, (int, float)):
                values.append(float(parsed))
        if values:
            return values
    text = str(value or "")
    values: List[float] = []
    for match in re.finditer(
        r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*v\b",
        text, flags=re.IGNORECASE,
    ):
        values.extend((float(match.group(1)), float(match.group(2))))
    values.extend(
        float(match.group(1))
        for match in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s*v\b", text, flags=re.IGNORECASE)
    )
    return list(dict.fromkeys(values))


def _contextual_voltage_domain(component_voltage: Any, interface_text: str) -> Any:
    """Select a terminal-specific voltage clause from a multi-domain component.

    Components such as charger/power-path boards legitimately expose several
    voltage domains at once (for example USB 5 V input plus BAT/LOAD 3.0-4.2 V).
    A BAT+ connection must use the battery clause rather than the unrelated USB
    input voltage.  This helper uses explicit terminal vocabulary only; it does
    not guess a domain when the text is ambiguous.
    """
    voltage_text = str(component_voltage or "").strip()
    hint = token(interface_text)
    if not voltage_text or not hint:
        return None

    def parse_clause(clause: str) -> Any:
        # LiPo cell-count ranges such as 3-6S.
        cell_match = re.search(
            r"(?<![a-z0-9])(\d+)\s*s?\s*(?:-|–|to)\s*(\d+)\s*s(?![a-z0-9])",
            clause,
            flags=re.IGNORECASE,
        )
        if cell_match:
            low = int(cell_match.group(1))
            high = int(cell_match.group(2))
            return {"min_v": 3.0 * low, "nominal_v": None, "max_v": 4.2 * high, "rail": "raw"}

        # Explicit voltage ranges such as 3.0-4.2 V.
        range_match = re.search(
            r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*v\b",
            clause,
            flags=re.IGNORECASE,
        )
        if range_match:
            low = float(range_match.group(1))
            high = float(range_match.group(2))
            return {"min_v": min(low, high), "nominal_v": None, "max_v": max(low, high), "rail": "raw"}

        # Rail-style names such as 24V_FUSED or 5V_LOGIC are common in the
        # architecture contract.  The generic parser intentionally avoids
        # alphanumeric suffixes, so recognize the explicit numeric rail prefix
        # here when selecting a terminal-specific clause.
        rail_match = re.search(
            r"(?<![\d.])(\d+(?:\.\d+)?)\s*v(?=[_\-\s]|$)",
            clause,
            flags=re.IGNORECASE,
        )
        if rail_match:
            return float(rail_match.group(1))

        values = _voltage_values(clause)
        if len(values) == 1:
            return values[0]
        return None

    clauses = [part.strip() for part in re.split(r"[;,\n]", voltage_text) if part.strip()]

    # An ESC motor-phase output is a switched form of the raw battery rail,
    # not the board's unrelated 5 V BEC output. Prefer an explicit battery,
    # VBAT, LiPo-series, or raw-input clause for phase/motor terminals.
    if re.search(
        r"\b(?:three[ -]?phase|motor phases?|motor outputs?|phase outputs?|h[ -]?bridge|"
        r"m[1-8][ _-]?(?:a|b|c)|(?:a|b)o[12]|out[12ab])\b",
        hint,
    ):
        for clause in clauses:
            if re.search(
                r"\b(?:vbat|battery|lipo|raw|input|motor supply|motor rail|\d+\s*s|\d+(?:\.\d+)?\s*v)\b",
                clause,
                flags=re.IGNORECASE,
            ) and not re.search(
                r"\b(?:bec|regulated|logic)\b", clause, flags=re.IGNORECASE
            ):
                parsed = parse_clause(clause)
                if parsed is not None:
                    return parsed

    terminal_groups = []
    if re.search(r"\b(?:bat|battery|cell|jst)\b|bat[+-]", hint):
        terminal_groups.append(r"\b(?:bat|battery|cell)\b|bat[+-]")
    if re.search(r"\b(?:load|sys|system)\b|load[+-]", hint):
        terminal_groups.append(r"\b(?:load|sys|system)\b|load[+-]")
    if re.search(r"\b(?:usb|vbus)\b", hint):
        terminal_groups.append(r"\b(?:usb|vbus)\b")
    if re.search(r"\b(?:vin|input)\b", hint):
        terminal_groups.append(r"\b(?:vin|input)\b")
    if re.search(r"\b(?:vout|output)\b", hint):
        terminal_groups.append(r"\b(?:vout|output)\b")

    for group in terminal_groups:
        for clause in clauses:
            if re.search(group, clause, flags=re.IGNORECASE):
                parsed = parse_clause(clause)
                if parsed is not None:
                    return parsed

    # A component withstand/rating value is not its operating rail.  Passives
    # such as a 35 V capacitor may operate on a lower-voltage net and must be
    # checked as a maximum rating by the dedicated component rules instead.
    if re.search(r"\b(?:rated|rating|withstand|working voltage|up to|maximum|max|standoff|stand[ -]?off|reverse voltage|repetitive peak|peak inverse|piv|blocking voltage|fuse application)\b", voltage_text, flags=re.IGNORECASE):
        return None

    # A single-domain component can safely use its sole declared range.
    parsed_clauses = [parse_clause(clause) for clause in clauses]
    parsed_clauses = [item for item in parsed_clauses if item is not None]
    if len(parsed_clauses) == 1:
        return parsed_clauses[0]
    return None


def _component_interface_voltage(
    component: Mapping[str, Any],
    kind: str,
    direction: str,
    interface_name: str = "",
    interface_role: str = "",
) -> Any:
    if kind == "ground":
        return 0.0

    component_voltage_text = str(component.get("voltage") or "")
    caps = set(component.get("capabilities") or [])
    output = kind == "power_source" or direction == "output"
    converter_input_without_declared_range = bool(
        "power_conversion" in caps
        and not output
        and not re.search(r"\b(?:input|vin|accepts?|range)\b", component_voltage_text, flags=re.IGNORECASE)
    )
    protection_rating_only = bool(
        "passive" in caps
        and (
            caps & {"overcurrent_protection", "reverse_polarity_protection"}
            or re.search(
                r"\b(?:tvs|transient suppress|surge suppress|protection diode|flyback diode|fuse|breaker)\b",
                component_text(component),
                flags=re.IGNORECASE,
            )
        )
        and _voltage_values(component_voltage_text)
    )
    passive_rating_only = bool(
        "passive" in caps
        and (
            protection_rating_only
            or re.search(
                r"\b(?:rated|rating|maximum|max|withstand|working voltage|up to|standoff|stand[ -]?off|reverse voltage|repetitive peak|peak inverse|piv|blocking voltage|fuse application)\b",
                component_voltage_text,
                flags=re.IGNORECASE,
            )
        )
    )

    # A passive's withstand value is a ceiling, not the voltage that must
    # appear on the connected rail.  Let the rating-aware branch below convert
    # it to a 0..max domain before compatibility checks.
    if not passive_rating_only and not converter_input_without_declared_range:
        contextual_domain = _contextual_voltage_domain(
            component.get("voltage"),
            " ".join(str(value or "") for value in (interface_name, interface_role)),
        )
        if contextual_domain is not None:
            return contextual_domain

    prefix = "output" if output else "input"
    requirements = component.get("power_requirements") or {}
    metadata = component.get("fixture_metadata") or {}
    for container in (component, requirements, metadata):
        if not isinstance(container, Mapping):
            continue
        value = _first_present(
            container,
            f"{prefix}_voltage_v",
            f"{prefix}_voltage",
            f"{prefix}_voltage_domain",
        )
        if value not in (None, ""):
            return value
    normalized_power = ((component.get("normalized_specs") or {}).get("power") or {})
    if isinstance(normalized_power, Mapping):
        input_voltage = normalized_power.get("input_voltage")
        if (
            "passive" in caps
            and input_voltage not in (None, "")
            and (
                protection_rating_only
                or re.search(
                    r"\b(?:rated|rating|maximum|max|up to|standoff|stand[ -]?off|reverse voltage|repetitive peak|peak inverse|piv|blocking voltage|fuse application)\b",
                    component_voltage_text, flags=re.IGNORECASE,
                )
            )
        ):
            rated_values = _voltage_values(input_voltage) or _voltage_values(component_voltage_text)
            if rated_values:
                input_voltage = {
                    "min_v": 0.0,
                    "nominal_v": None,
                    "max_v": max(rated_values),
                    "rating_only": True,
                }
        output_voltages = normalized_power.get("output_voltage") or []
        if isinstance(output_voltages, Mapping):
            output_voltages = [output_voltages]

        name_text = token(interface_name)
        role_text = token(interface_role)

        # Raw/pass-through rails on ESCs, distribution boards, and controller
        # harnesses remain in the source input voltage domain.  Do not use an
        # unrelated regulated output merely because the component has one.
        raw_or_passthrough = bool(re.search(
            r"\b(?:vbat|vin|battery|raw|harness|phase|motor output|load output)\b",
            name_text,
        )) or role_text in {"source input", "load output", "source_input", "load_output"}
        if raw_or_passthrough and input_voltage not in (None, ""):
            return input_voltage

        explicit_values = _voltage_values(interface_name)
        if explicit_values and output_voltages:
            wanted = explicit_values[0]
            for candidate in output_voltages:
                candidate_values = _voltage_values(candidate)
                if candidate_values and min(abs(value - wanted) for value in candidate_values) <= 0.15:
                    return candidate
        if explicit_values and re.search(r"\b(?:rail|vout|output|vin|input|vcc|vdd|vbus|3v3|5v|12v|24v)\b", name_text):
            wanted = explicit_values[0]
            return {"min_v": wanted, "nominal_v": wanted, "max_v": wanted, "rail": "explicit"}

        if output and "provides_power" in caps and "power_conversion" not in caps:
            # Batteries and other true sources expose their declared operating
            # range at the output; an inferred component input is not relevant.
            component_voltage = component.get("voltage")
            if component_voltage not in (None, ""):
                return component_voltage

        if output and output_voltages:
            regulated = [
                candidate for candidate in output_voltages
                if isinstance(candidate, Mapping)
                and token(candidate.get("rail")) == "regulated"
            ]
            if role_text in {"regulated output", "regulated_output"} and regulated:
                return regulated[0]
            if "driver" in caps and input_voltage not in (None, ""):
                return input_voltage
            return output_voltages[0]

        if not output and input_voltage not in (None, ""):
            return input_voltage
    for domain in component.get("voltage_domains") or []:
        if not isinstance(domain, Mapping):
            continue
        domain_kind = token(domain.get("kind") or domain.get("role") or domain.get("direction"))
        if prefix in domain_kind:
            return domain
    component_voltage = component.get("voltage")
    values = _voltage_values(component_voltage)
    if "power_conversion" in set(component.get("capabilities") or []):
        if len(values) > 1:
            return values[-1] if output else values[0]
        if not output:
            # A lone value on a converter is its advertised regulated rail,
            # not evidence of VIN acceptance. Keep VIN unknown until a
            # datasheet or explicit input field provides the accepted range.
            return ""
    return component_voltage or ""


def _inherited_traceability_paths(
    entity_id: str,
    owner_id: str,
    *owners: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """Extend an accepted owner path through deterministic support topology."""
    for owner in owners:
        paths = [
            path for path in owner.get("traceability_paths") or []
            if isinstance(path, Mapping)
        ]
        if not paths:
            continue
        inherited: List[Dict[str, Any]] = []
        for path in paths:
            nodes = [str(value) for value in path.get("path") or [] if str(value or "").strip()]
            tail = nodes[1:] if nodes and nodes[0] == owner_id else nodes
            inherited.append({
                **copy.deepcopy(dict(path)),
                "path": [entity_id, owner_id, *tail],
            })
        return inherited
    return []


def _normalize_interface(
    raw_value: Any,
    component: Mapping[str, Any],
    index: int,
    used: Set[str],
) -> Dict[str, Any]:
    raw = dict(raw_value) if isinstance(raw_value, Mapping) else {"name": str(raw_value or "")}
    name = str(raw.get("name") or raw.get("label") or raw.get("interface") or f"interface {index + 1}").strip()
    component_id = str(component["id"])
    interface_id = _unique_id(raw.get("id") or f"{component_id}_{slug(name, 'interface')}", used, f"{component_id}_interface")
    explicit_protocol = token(raw.get("protocol"))
    inferred_protocol = infer_protocol(name, raw.get("signal_role"), raw.get("pin"))
    # A generic/stale UART tag must not override a more specific physical
    # transport proven by the interface name.  This repairs persisted and LLM-
    # generated camera interfaces such as ``Camera Serial Interface`` that
    # previously enrolled a CSI camera in the full-duplex UART validator.
    if (
        explicit_protocol in {"uart", "serial", "ttl serial"}
        and inferred_protocol in {"csi", "usb", "spi"}
    ):
        protocol = inferred_protocol
    else:
        protocol = explicit_protocol or inferred_protocol
    protocol = PROTOCOL_ALIASES.get(protocol, slug(protocol, "") if protocol else "")
    kind = _interface_kind(name, raw, component)
    terminal_kind = _terminal_power_kind(name, raw, component)
    direction = _direction(name, raw, kind)
    if terminal_kind == "power_source":
        direction = "output"
    elif terminal_kind == "power_input":
        direction = "input"
    elif terminal_kind == "ground":
        direction = "passive"

    # Logic-level translator channel terminals are signal conductors, not
    # supply inputs.  Generic names such as A1/B1 and LV1/HV1 previously hit
    # broad power-domain inference (especially ``LV``/``HV``) and made a
    # complete crossed UART path invisible to the authoritative validator.
    # Keep actual rail pins (VCCA/VCCB/LV/HV/GND/OE) as power/control pins.
    identity = component_text(component)
    interface_token = token(" ".join([name, str(raw.get("pin") or "")]))
    translator_identity = bool(
        "level_shifter" in set(component.get("capabilities") or [])
        or re.search(
            r"\b(?:uart|serial|logic|voltage)\s+(?:level\s+)?(?:shifter|translator|converter)\b|"
            r"\b(?:txb|txs)\s*0*10\d{2}\b",
            identity,
        )
    )
    translator_channel = bool(re.fullmatch(r"(?:a|b|lv|hv)\s*\d+", interface_token))
    if translator_identity and translator_channel:
        kind = "data"
        direction = "bidirectional"
        if not explicit_protocol and re.search(r"\b(?:uart|serial)\b", identity):
            protocol = "uart"
    if kind == "mechanical":
        # A connector-shaped hole or cutout is still a mechanical interface.
        # Do not create USB/audio protocol obligations from names such as
        # ``USB-C opening`` or ``speaker cutout``.
        protocol = ""
        roles = []
    else:
        if not explicit_protocol and kind in {"power_source", "power_input", "ground"}:
            protocol = ""
        # Structured endpoint roles are authoritative over lexical pin/name
        # inference. This matters for conventional owner-prefixed labels such
        # as RX_TX and RX_RX, where the first token names the receiver and the
        # second token names the actual conductor direction. A declared TX role
        # must not be expanded to {TX, RX} merely because both words occur in
        # the label. Fall back to lexical inference only when no structured
        # signal role was supplied.
        declared_roles = extract_signal_roles(
            raw.get("signal_role"), raw.get("signal_roles"), protocol=protocol
        )
        roles = declared_roles or extract_signal_roles(
            name, raw.get("pin"), protocol=protocol
        )
    # Ground labels may contain a rail qualifier (for example GND_5V or
    # GND_9V). The numeric rail name describes the associated return domain;
    # it must not add a POSITIVE conductor role to the ground interface.
    if kind == "ground":
        roles = ["GROUND"]
    companion_map = {
        "spi": ["SCK", "MOSI", "MISO", "CS"],
        "i2c": ["SDA", "SCL"],
        "uart": ["TX", "RX"],
        "can": ["CANH", "CANL"],
        "rs485": ["A", "B"],
        "usb": ["VBUS", "GROUND", "D+", "D-"],
    }
    companions = raw.get("required_companion_interfaces") or raw.get("required_companions") or []
    if isinstance(companions, str):
        companions = [companions]
    if not companions and protocol in companion_map:
        companions = companion_map[protocol]
    interface_role = str(raw.get("interface_role") or raw.get("power_role") or "")
    voltage_domain = _interface_property(
        raw, "operating_voltage_domain", "voltage_domain", "voltage", "voltage_v", "nominal_voltage_v"
    )
    voltage_rating_domain = _interface_property(
        raw,
        "voltage_rating_domain",
        "rated_voltage_domain",
        "voltage_rating_v",
        "rated_voltage_v",
        "maximum_voltage_v",
        "max_voltage_rating_v",
    )
    passive_component = "passive" in set(component.get("capabilities") or [])
    component_voltage_text = str(component.get("voltage") or "")
    raw_voltage_text = " ".join(str(raw.get(key) or "") for key in (
        "voltage_domain", "voltage", "voltage_v", "nominal_voltage_v",
        "voltage_rating_domain", "rated_voltage_domain", "voltage_rating_v", "rated_voltage_v",
    ))
    explicit_operating_domain = raw.get("operating_voltage_domain") not in (None, "")
    rating_marked = bool(
        isinstance(voltage_domain, Mapping) and voltage_domain.get("rating_only") is True
    ) or bool(voltage_rating_domain not in (None, "")) or bool(re.search(
        r"\b(?:rated|rating|withstand|working voltage|maximum|max|up to|standoff|stand[ -]?off|"
        r"reverse voltage|repetitive peak|peak inverse|piv|blocking voltage)\b",
        " ".join([component_voltage_text, raw_voltage_text]),
        flags=re.IGNORECASE,
    ))
    explicit_operating_text = bool(re.search(
        r"\b(?:operating|nominal|rail|supply domain|input domain|output domain|connected to|across)\b",
        raw_voltage_text,
        flags=re.IGNORECASE,
    ))
    declared_current_role = str(raw.get("current_role") or "").strip().lower()
    power_terminal_operating_hint = bool(
        declared_current_role in {"positive_input", "positive_output", "source", "sink", "supply", "rail"}
        or str(raw.get("signal_role") or "").strip().upper() in {"POSITIVE", "VBUS", "VCC", "VDD", "VIN", "VOUT"}
        or re.search(
            r"\b(?:rail|supply|power input|power output|pull[- ]?up rail|vpu|vcc|vdd|vin|vout|vbus)\b",
            " ".join([name, str(raw.get("pin") or ""), str(raw.get("interface_role") or "")]),
            flags=re.IGNORECASE,
        )
    )
    # Passive parts do not demand a rail equal to their withstand rating.  A
    # model will often put a capacitor's ``50 V`` or a MOV's ``60 V`` rating in
    # ``voltage_domain``.  Preserve that value as a rating ceiling and let the
    # connected net establish the operating domain.  Without this separation,
    # a perfectly valid 24 VAC source feeding a 50 V-rated passive becomes a
    # false POWER.VOLTAGE_INCOMPATIBLE blocker.
    if (
        passive_component
        and kind in {"power_source", "power_input", "ground"}
        and voltage_domain not in (None, "")
        and not explicit_operating_domain
        and not power_terminal_operating_hint
        and (rating_marked or not explicit_operating_text)
    ):
        if voltage_rating_domain in (None, ""):
            voltage_rating_domain = voltage_domain
        voltage_domain = ""
    if voltage_domain in (None, "") and kind in {"power_source", "power_input", "ground"}:
        voltage_domain = _component_interface_voltage(
            component,
            kind,
            direction,
            interface_name=" ".join([name, str(raw.get("pin") or "")]).strip(),
            interface_role=interface_role,
        )
    if voltage_domain is None:
        voltage_domain = ""
    if voltage_rating_domain is None:
        voltage_rating_domain = ""
    logic_level = _interface_property(raw, "logic_level", "logic_voltage", "logic_voltage_v")
    if logic_level is None:
        logic_level = ""
    configuration_only = bool(re.search(
        r"\b(?:configuration|programming|debug|maintenance|bootloader|firmware update|setup port)\b",
        token(" ".join([name, str(raw.get("source") or "")])),
    ))
    required = bool(raw.get("required", True)) and not configuration_only
    optional = bool(raw.get("optional", False) or raw.get("required") is False or configuration_only)
    traceability_paths = [
        copy.deepcopy(dict(path))
        for path in raw.get("traceability_paths") or []
        if isinstance(path, Mapping)
    ] or _inherited_traceability_paths(interface_id, component_id, component)
    return {
        **raw,
        "id": interface_id,
        "component_id": component_id,
        "name": name,
        "interface_kind": kind,
        "kind": raw.get("kind") or kind,
        "protocol": protocol,
        "direction": direction,
        "required": required,
        "optional": optional,
        "required_for_operation": bool(raw.get("required_for_operation", not configuration_only)) and not configuration_only,
        "bus_id": raw.get("bus_id") or raw.get("net_id") or "",
        "net_id": raw.get("net_id") or raw.get("bus_id") or "",
        "voltage_domain": voltage_domain,
        "operating_voltage_domain": voltage_domain,
        "voltage_rating_domain": voltage_rating_domain,
        "logic_level": logic_level,
        "current_role": (
            "source" if terminal_kind == "power_source"
            else "sink" if terminal_kind == "power_input"
            else "return" if terminal_kind == "ground"
            else raw.get("current_role") or ("source" if kind == "power_source" else "sink" if kind == "power_input" else "none")
        ),
        "signal_role": "GROUND" if kind == "ground" else (raw.get("signal_role") or (roles[0] if len(roles) == 1 else "")),
        "signal_roles": roles,
        "multiplicity": _positive_int(raw.get("multiplicity"), 1),
        "required_companion_interfaces": list(dict.fromkeys(str(value) for value in companions)),
        "confidence": float(raw.get("confidence") or (1.0 if isinstance(raw_value, Mapping) else 0.65)),
        "source_of_truth": raw.get("source_of_truth") or ("explicit" if isinstance(raw_value, Mapping) else "legacy_interface"),
        "verification_status": raw.get("verification_status") or "unverified",
        "traceability_paths": traceability_paths,
    }


def _normalize_component(
    raw_component: Mapping[str, Any],
    index: int,
    used_component_ids: Set[str],
    repair_log: List[Dict[str, Any]],
) -> Dict[str, Any]:
    component = copy.deepcopy(dict(raw_component or {}))
    original_id = component.get("id")
    candidate = original_id or component.get("part_id") or component.get("label") or component.get("name")
    component_id = _unique_id(candidate, used_component_ids, f"component_{index + 1}")
    if str(original_id or "") != component_id:
        repair_log.append(_repair_entry(
            "NORMALIZE.COMPONENT_ID", "component", component_id, "id", original_id, component_id,
        ))
    component["id"] = component_id
    component["part_id"] = str(component.get("part_id") or original_id or component_id)
    component["label"] = str(component.get("label") or component.get("name") or component_id)
    component.setdefault("name", component["label"])
    component.setdefault("layer", component.get("subsystem") or "system")
    enrich_component_capabilities(component)

    raw_interfaces = component.get("typed_interfaces")
    if not isinstance(raw_interfaces, list) or not raw_interfaces:
        raw_interfaces = component.get("interfaces") or []
    if isinstance(raw_interfaces, str):
        raw_interfaces = [raw_interfaces]
    used_interface_ids: Set[str] = set()
    typed = [
        _normalize_interface(value, component, interface_index, used_interface_ids)
        for interface_index, value in enumerate(raw_interfaces)
        if value not in (None, "")
    ]

    # Preserve explicit power-terminal identity even when the model supplied
    # only a broad interface such as "USB-C input" or "BAT JST".  Endpoint
    # resolution must be able to distinguish USB VBUS from BAT+/LOAD+ on a
    # multi-domain charger board.
    raw_pins = component.get("pins") or []
    raw_pins = [raw_pins] if isinstance(raw_pins, str) else list(raw_pins)
    existing_aliases = set().union(*(
        _interface_aliases(component, interface) for interface in typed
    )) if typed else set()
    for pin in raw_pins:
        pin_text = str(pin or "").strip()
        pin_alias = slug(pin_text, "")
        if not pin_alias or pin_alias in existing_aliases:
            continue
        lowered = token(pin_text)
        is_ground = bool(re.search(r"\b(?:gnd|ground|vss|0v)\b|(?:^|\s)(?:bat|cell|load|out|usb)[ -](?:$|\s)", lowered))
        is_power = is_ground or bool(re.search(
            r"\b(?:vbus|vbat|vin|vout|vcc|vdd|3v3|5v|12v|24v)\b|(?:^|\s)(?:bat|cell|load|out)[+](?:$|\s)",
            lowered,
        ))
        if not is_power:
            continue
        if is_ground:
            kind, direction = "ground", "passive"
        elif re.search(r"\b(?:vout|output)\b|(?:^|\s)(?:load|out)[+](?:$|\s)", lowered):
            kind, direction = "power_source", "output"
        elif re.search(r"\b(?:vin|vbus|input)\b", lowered):
            kind, direction = "power_input", "input"
        else:
            kind, direction = "power_input", "bidirectional"
        typed.append(_normalize_interface(
            {
                "name": pin_text,
                "pin": pin_text,
                "kind": kind,
                "direction": direction,
                "source_of_truth": "explicit_pin",
                "confidence": 0.9,
            },
            component, len(typed), used_interface_ids,
        ))
        existing_aliases.add(pin_alias)

    component["typed_interfaces"] = typed
    legacy_interfaces = component.get("interfaces")
    if not isinstance(legacy_interfaces, list):
        legacy_interfaces = []
    component["interfaces"] = [
        str(value.get("name") if isinstance(value, Mapping) else value)
        for value in legacy_interfaces
        if value not in (None, "")
    ] or [interface["name"] for interface in typed]
    pins = component.get("pins") or []
    component["pins"] = [pins] if isinstance(pins, str) else list(pins)
    explicit_domains = component.get("voltage_domains") or []
    if isinstance(explicit_domains, (str, int, float)):
        explicit_domains = [explicit_domains]
    component["voltage_domains"] = list(explicit_domains) or ([component.get("voltage")] if component.get("voltage") else [])
    current = component.get("current_requirements") or {}
    component["current_requirements"] = dict(current) if isinstance(current, Mapping) else {"description": current}
    component.setdefault("verification_status", "unverified")
    return component


def _connection_endpoint(raw: Mapping[str, Any], source: bool) -> Any:
    keys = (
        ("source_component_id", "from_component_id", "source", "from")
        if source
        else ("target_component_id", "to_component_id", "target", "to")
    )
    for key in keys:
        if raw.get(key) not in (None, ""):
            return raw.get(key)
    return ""


def _connection_classification(raw: Mapping[str, Any], protocol: str, roles: Sequence[str]) -> str:
    explicit = token(raw.get("classification") or raw.get("connection_kind") or raw.get("wire_class"))
    explicit_aliases = {
        "ground": "ground",
        "ground return": "ground",
        "return": "ground",
        "positive power": "positive_power",
        "power": "positive_power",
        "ac power": "ac_power",
        "ac line": "ac_power",
        "ac hot": "ac_power",
        "switched ac": "ac_power",
        "switched ac power": "ac_power",
        "ac return": "ac_return",
        "ac common": "ac_return",
        "ac neutral": "ac_return",
        "power transfer": "power_transfer",
        "motor output": "power_transfer",
        "floating motor output": "power_transfer",
        "mechanical": "mechanical",
        "fluid": "fluid",
        "rf": "rf",
        "rf wireless": "rf",
        "wireless": "rf",
        "pwm": "control",
        "control": "control",
        "data": "data",
        "signal": "signal",
        "digital control": "control",
        "usb configuration": "control",
        "analog signal": "signal",
        "audio signal": "signal",
        "spi": "data",
        "i2c": "data",
        "uart serial": "data",
        "can logic": "data",
        "differential data": "data",
        "usb data": "data",
        "bus bias": "data",
    }
    if explicit in explicit_aliases:
        return explicit_aliases[explicit]
    combined = token(" ".join(str(raw.get(key) or "") for key in (
        "kind", "wire_kind", "label", "interface", "wire", "description", "from_pin", "to_pin"
    )))
    text = f"{explicit} {combined}"
    endpoint_text = token(" ".join(str(raw.get(key) or "") for key in (
        "label", "interface", "from_pin", "to_pin", "source_pin", "target_pin", "wire_role"
    )))
    # Preserve alternating-current conductor identity instead of collapsing it
    # into the DC positive/ground vocabulary.  This matters for isolated field
    # wiring, transformer secondaries, triac outputs, neutral/common branches,
    # and other systems where an AC line and its return are a separate power
    # domain rather than a logic rail.
    if re.search(
        r"\b(?:ac common|ac return|ac neutral|neutral|secondary common|sec common|vac common)\b",
        text,
    ):
        return "ac_return"
    if re.search(
        r"\b(?:ac line|ac hot|switched ac|vac line|vac hot|secondary hot|sec hot)\b",
        text,
    ):
        return "ac_power"
    ground_only = bool(re.search(r"\b(?:gnd|ground|return|negative|0v|vss)\b|(?:^|\s)-(?:\s|$)", endpoint_text))
    positive_terminal_explicit = bool(re.search(
        r"\+|(?:\b(?:vbat|vcc|vdd|vin|vbus|positive|bat|xt(?:30|60))\s*\+)",
        endpoint_text,
    ))
    combined_power_pair = bool(re.search(
        r"(?:\b(?:vbat|vcc|vdd|vin|vbus|[0-9]+(?:\.[0-9]+)?v)\b|\+)"
        r"\s*(?:/|,|&|\band\b)\s*(?:gnd|ground|return|negative|0v|vss|-)\b",
        endpoint_text,
    ))
    # A voltage-domain label such as ``12V_RETURN`` still names a return
    # conductor. Ground/negative endpoint evidence outranks a bare voltage
    # mention, while a real combined pair such as ``5V/GND`` remains eligible
    # for deterministic splitting into positive and return edges.
    if ground_only and not positive_terminal_explicit and not combined_power_pair:
        return "ground"
    if "mechanical" in text or re.search(r"\b(?:shaft|mount|belt|gear|linkage|thermal interface)\b", text):
        return "mechanical"
    if re.search(r"\b(?:fluid|air line|pneumatic|hydraulic)\b", text):
        return "fluid"
    if protocol == "rf" or re.search(r"\b(?:wireless|air link|rf link)\b", text):
        return "rf"
    # Explicit legacy kind is structured evidence and must win over words such
    # as "serial" or "UART" in descriptive prose. A one-conductor control
    # edge is not automatically a full UART bus.
    legacy_kind = token(raw.get("kind"))
    if legacy_kind == "control":
        return "control"
    if legacy_kind in {"data", "signal"}:
        return "data" if protocol else legacy_kind

    # A signal/data cable may include a reference conductor (for example
    # analog audio L/R/GND). That companion ground must not turn the whole
    # relationship into a power/return edge. Explicit ground classifications
    # above still win over generic power wording.
    legacy_wire_kind = token(raw.get("wire_kind"))
    if legacy_wire_kind in {"data", "signal", "control"}:
        if legacy_wire_kind == "control":
            return "control"
        return "data" if protocol else legacy_wire_kind
    if "GROUND" in roles and "POSITIVE" not in roles and not positive_terminal_explicit:
        return "ground"
    if re.search(r"\b(?:power|supply|rail|vcc|vdd|vin|vbat|vbus|load output|motor phase)\b", text):
        return "positive_power"
    if protocol or re.search(r"\b(?:data|bus|communication|serial)\b", text):
        return "data"
    if re.search(r"\b(?:control|pwm|gpio|enable|gate|step|dir)\b", text):
        return "control"
    if re.search(r"\b(?:signal|analog|audio)\b", text):
        return "signal"
    return "unknown"


def infer_power_conductors(
    raw: Mapping[str, Any],
    classification: str,
    roles: Sequence[str],
) -> List[str]:
    """Return the physical power conductors represented by an edge.

    A connector or harness may carry positive supply and return in one typed
    relationship. Classification remains a single display category, while this
    field preserves conductor-level semantics for reachability validation.
    """
    composite_usb = _explicit_composite_usb_text(
        raw.get("protocol"), raw.get("label"), raw.get("interface"),
        raw.get("description"), raw.get("from_pin"), raw.get("to_pin"),
        raw.get("source_pin"), raw.get("target_pin"), raw.get("member_wires"),
        raw.get("wire"),
    )
    host_powered_camera = bool(raw.get("_host_powered_camera_link")) or _explicit_host_powered_camera_link(
        raw.get("protocol"), raw.get("label"), raw.get("interface"),
        raw.get("description"), raw.get("from_pin"), raw.get("to_pin"),
        raw.get("source_pin"), raw.get("target_pin"), raw.get("member_wires"),
        raw.get("wire"),
    )
    explicit = raw.get("power_conductors")
    if isinstance(explicit, (list, tuple, set)):
        declared = {token(value) for value in explicit}
        normalized = []
        if declared & {"positive", "positive supply", "supply"}:
            normalized.append("positive")
        if declared & {"return", "ground", "negative", "gnd"}:
            normalized.append("return")
        if declared & {"ac line", "ac hot", "line", "hot", "switched ac", "switched ac line"}:
            normalized.append("ac_line")
        if declared & {"ac return", "ac common", "ac neutral", "neutral"}:
            normalized.append("ac_return")
        # A generic COMMON token is only safely an AC return when the edge is
        # already explicitly classified as one.  Do not reinterpret arbitrary
        # digital/common-mode signals as a power conductor.
        if classification == "ac_return" and "common" in declared:
            normalized.append("ac_return")
        # Older persisted revisions may already contain the incorrect
        # positive-only normalization. The explicit composite USB declaration
        # is enough to recover its companion return conductor deterministically.
        if composite_usb or host_powered_camera:
            normalized.extend(["positive", "return"])
        if normalized:
            return sorted(set(normalized))
        if classification == "power_transfer":
            return []
    terminal_text = " ".join(str(raw.get(key) or "") for key in (
        "label", "interface", "from_pin", "to_pin", "source_pin", "target_pin",
        "member_wires", "wire_role", "wire",
    )).lower().replace("_", " ")
    conductors: Set[str] = set()
    if composite_usb or host_powered_camera:
        conductors.update({"positive", "return"})
    if classification == "positive_power":
        conductors.add("positive")
    if classification == "ground":
        conductors.add("return")
    if classification == "ac_power":
        conductors.add("ac_line")
    if classification == "ac_return":
        conductors.add("ac_return")
    if re.search(
        r"\b(?:gnd|ground|return|negative|0v|vss)\b|"
        r"(?:^|[\s,;/])-(?:$|[\s,;/])",
        terminal_text,
    ):
        conductors.add("return")
    if re.search(
        r"\b(?:vbat|vcc|vdd|vin|vbus|positive|bat\s*\+|xt(?:30|60)\s*\+)\b|"
        r"(?:^|[\s,;/])\+(?:$|[\s,;/])",
        terminal_text,
    ):
        conductors.add("positive")
    if re.search(r"\b(?:ac line|ac hot|switched ac|vac line|vac hot|sec hot|secondary hot)\b", terminal_text):
        conductors.add("ac_line")
    if re.search(r"\b(?:ac return|ac common|ac neutral|neutral|vac common|sec common|secondary common)\b", terminal_text):
        conductors.add("ac_return")
    # Signal roles are fallback evidence for already-typed inputs. Raw endpoint
    # text above remains authoritative when interface role merging is broader.
    if not conductors and classification not in {
        "data", "control", "signal", "rf", "mechanical", "optical", "fluid", "support",
        "power_transfer",
    }:
        role_set = set(roles or [])
        if "POSITIVE" in role_set:
            conductors.add("positive")
        if "GROUND" in role_set:
            conductors.add("return")
    return sorted(conductors)


def _interface_aliases(component: Mapping[str, Any], interface: Mapping[str, Any]) -> Set[str]:
    component_id = str(component.get("id") or "")
    aliases: Set[str] = set()
    for value in (
        interface.get("id"),
        interface.get("name"),
        interface.get("label"),
        interface.get("interface_role"),
        interface.get("signal_role"),
        interface.get("pin"),
    ):
        if value in (None, ""):
            continue
        aliases.add(slug(value, ""))
        aliases.add(token(value).replace(" ", "_"))
    for value in interface.get("pins") or []:
        aliases.add(slug(value, ""))
    for value in interface.get("signal_roles") or []:
        aliases.add(slug(value, ""))
    interface_id = slug(interface.get("id"), "")
    component_prefix = slug(component_id, "") + "_"
    if interface_id.startswith(component_prefix):
        aliases.add(interface_id[len(component_prefix):])
    aliases.discard("")
    return aliases


def _resolve_interface_reference(
    component: Mapping[str, Any],
    reference: Any,
    pin: Any,
    *,
    protocol: str,
    roles: Sequence[str],
    classification: str,
    source: bool,
) -> str:
    interfaces = [
        interface for interface in component.get("typed_interfaces") or []
        if isinstance(interface, Mapping) and interface.get("id")
    ]
    if not interfaces:
        return ""

    current = str(reference or "")
    valid_ids = {str(interface.get("id")) for interface in interfaces}
    if current in valid_ids:
        return current

    ref_alias = slug(current, "")
    pin_alias = slug(pin, "")
    if ref_alias:
        exact = [
            interface for interface in interfaces
            if ref_alias in _interface_aliases(component, interface)
        ]
        if len(exact) == 1:
            return str(exact[0].get("id"))

    role_set = set(roles or [])
    scored: List[Tuple[int, Mapping[str, Any]]] = []
    for interface in interfaces:
        aliases = _interface_aliases(component, interface)
        score = 0
        if ref_alias:
            ref_tokens = set(ref_alias.split("_"))
            alias_tokens = set().union(*(set(alias.split("_")) for alias in aliases)) if aliases else set()
            overlap = len(ref_tokens & alias_tokens)
            score += overlap * 4
            if ref_tokens and ref_tokens.issubset(alias_tokens):
                score += 5
        if pin_alias and any(pin_alias in alias or alias in pin_alias for alias in aliases):
            score += 6
        if protocol and interface.get("protocol") == protocol:
            score += 5
        interface_roles = set(interface.get("signal_roles") or [])
        if role_set and role_set & interface_roles:
            score += 6
        kind = str(interface.get("interface_kind") or "")
        direction = str(interface.get("direction") or "")
        if classification in {"ground", "ac_return"} and kind == "ground":
            score += 10
        elif classification in {"positive_power", "ac_power"} and kind in {"power_source", "power_input"}:
            score += 4
        elif classification in {"control", "data", "signal"} and kind in {"control", "data", "signal"}:
            score += 3
        if source and direction in {"output", "bidirectional", "passive"}:
            score += 1
        if not source and direction in {"input", "bidirectional", "passive"}:
            score += 1
        scored.append((score, interface))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    if scored and scored[0][0] >= 6 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return str(scored[0][1].get("id"))
    return current


def _is_floating_motor_output_connection(
    raw: Mapping[str, Any],
    source_component: Mapping[str, Any],
    target_component: Mapping[str, Any],
) -> bool:
    """Recognize an explicit paired H-bridge output without inventing a rail."""
    source_caps = {token(value) for value in source_component.get("capabilities") or []}
    target_caps = {token(value) for value in target_component.get("capabilities") or []}
    source_identity = component_text(source_component)
    target_identity = component_text(target_component)
    source_is_driver = bool(
        source_caps & {"driver", "motor driver", "power switching"}
        or re.search(r"\b(?:motor driver|h[ -]?bridge|dual bridge|esc)\b", source_identity)
    )
    target_is_motor = bool(
        target_caps & {"actuator", "inductive load", "motor"}
        or re.search(r"\b(?:dc |brushless |brushed )?motor\b", target_identity)
    )
    if not (source_is_driver and target_is_motor):
        return False
    source_pins = token(" ".join(str(raw.get(key) or "") for key in (
        "source_pin", "from_pin", "label", "interface",
    )))
    target_pins = token(" ".join(str(raw.get(key) or "") for key in (
        "target_pin", "to_pin", "label", "interface",
    )))
    source_pair = bool(
        re.search(r"\bm\d+\s*a\b.*\bm\d+\s*b\b|\bout\s*[12a]\b.*\bout\s*[2b]\b|\bao1\b.*\bao2\b|\bbo1\b.*\bbo2\b", source_pins)
    )
    target_pair = bool(
        re.search(r"\bm\s*(?:positive|plus)\b.*\bm\s*(?:negative|minus)\b|\bm\+.*\bm-", target_pins)
    )
    return source_pair and target_pair


def _normalize_connection(
    raw_connection: Mapping[str, Any],
    index: int,
    components: Mapping[str, Mapping[str, Any]],
    used_connection_ids: Set[str],
    repair_log: List[Dict[str, Any]],
) -> Dict[str, Any]:
    raw = copy.deepcopy(dict(raw_connection or {}))
    source = str(_connection_endpoint(raw, True) or "")
    target = str(_connection_endpoint(raw, False) or "")
    explicit_protocol = token(raw.get("protocol"))
    protocol_values = (
        raw.get("interface"), raw.get("label"), raw.get("wire"), raw.get("description"),
        raw.get("from_pin"), raw.get("to_pin"), raw.get("member_wires"),
    )
    inferred_protocol = infer_protocol(*protocol_values)

    # Endpoint conductor names are stronger evidence than a stale/broad
    # protocol label. Generated multi-protocol peripherals occasionally emit an
    # edge declared as UART while both endpoint pins are SDA/SCL (or the
    # reverse). Letting the declared label win enrolls the same device in two
    # validators and creates contradictory missing-conductor blockers. Resolve
    # the transport from unambiguous conductor roles before interface lookup.
    i2c_probe_roles = set(extract_signal_roles(*protocol_values, protocol="i2c"))
    uart_probe_roles = set(extract_signal_roles(*protocol_values, protocol="uart"))
    spi_probe_roles = set(extract_signal_roles(*protocol_values, protocol="spi"))
    # Bare TX/RX terminal names are not sufficient to prove UART. RF, video,
    # CAN-transceiver, and other links commonly expose names such as RF_RX or
    # VIDEO_TX. Only use TX/RX as correcting evidence when the non-terminal
    # connection context explicitly says UART/serial (or was already tagged
    # UART). SDA/SCL and SPI conductor names are protocol-specific enough to
    # correct a stale broad tag directly.
    protocol_context_values = (
        raw.get("protocol"), raw.get("interface"), raw.get("label"), raw.get("description"),
    )
    protocol_context_text = token(" ".join(str(value or "") for value in protocol_context_values))
    normalized_explicit_protocol = PROTOCOL_ALIASES.get(
        explicit_protocol,
        slug(explicit_protocol, "") if explicit_protocol else "",
    )
    uart_context = bool(
        normalized_explicit_protocol == "uart"
        or infer_protocol(*protocol_context_values) == "uart"
        or re.search(r"\b(?:uart|serial|usart)\b", protocol_context_text)
    )
    non_uart_context = bool(
        normalized_explicit_protocol in {"rf", "analog", "can", "rs485", "usb"}
        or re.search(r"\b(?:rf|radio|wireless|cvbs|video|can|rs485|usb)\b", protocol_context_text)
    )
    strong_protocol = ""
    if i2c_probe_roles & {"SDA", "SCL"}:
        strong_protocol = "i2c"
    elif uart_context and not non_uart_context and uart_probe_roles & {"TX", "RX"}:
        strong_protocol = "uart"
    elif spi_probe_roles & {"SCK", "MOSI", "MISO", "CS"} and not i2c_probe_roles & {"SDA", "SCL"}:
        strong_protocol = "spi"
    if strong_protocol:
        normalized_explicit = PROTOCOL_ALIASES.get(
            explicit_protocol,
            slug(explicit_protocol, "") if explicit_protocol else "",
        )
        if normalized_explicit and normalized_explicit != strong_protocol:
            repair_log.append(_repair_entry(
                "NORMALIZE.CONDUCTOR_PROTOCOL",
                "connection",
                str(raw.get("id") or f"connection_{index + 1}"),
                "protocol",
                normalized_explicit,
                strong_protocol,
                1.0,
                True,
            ))
        explicit_protocol = strong_protocol
        inferred_protocol = strong_protocol

    composite_usb = _explicit_composite_usb_text(*protocol_values)
    host_powered_camera = _explicit_host_powered_camera_link(
        *protocol_values,
        component_text(components.get(source, {})),
        component_text(components.get(target, {})),
    )
    if host_powered_camera:
        # Preserve the fact at connection level so conductor inference still
        # sees it after endpoint/interface normalization.  This is not a claim
        # that the exact rail/current has been verified; it only represents the
        # physical positive and return conductors carried by the stated CSI
        # host link.  Voltage/current remain ordinary verification items.
        raw["_host_powered_camera_link"] = True
    # Repair older persisted canonical edges that were incorrectly tagged UART
    # only because their description said "USB serial". The physical link is
    # still USB when the edge explicitly declares a host/device cable bundle.
    if composite_usb and explicit_protocol in {"", "uart", "serial", "ttl serial"}:
        protocol = "usb"
        if explicit_protocol and explicit_protocol != "usb":
            repair_log.append(_repair_entry(
                "CONNECTION.COMPOSITE_USB_PROTOCOL", "connection",
                str(raw.get("id") or f"connection_{index + 1}"), "protocol",
                explicit_protocol, "usb", 1.0, True,
            ))
        explicit_protocol = "usb"
    elif (
        explicit_protocol in {"uart", "serial", "ttl serial"}
        and inferred_protocol in {"csi", "spi"}
    ):
        # The exact physical transport wins over a stale generic serial tag.
        # This is deliberately narrow: real UART links still require crossed
        # TX/RX and remain subject to the UART validator.
        protocol = inferred_protocol
        repair_log.append(_repair_entry(
            "CONNECTION.SPECIFIC_SERIAL_TRANSPORT", "connection",
            str(raw.get("id") or f"connection_{index + 1}"), "protocol",
            explicit_protocol, inferred_protocol, 1.0, True,
        ))
        explicit_protocol = inferred_protocol
    else:
        protocol = explicit_protocol or inferred_protocol
    protocol = PROTOCOL_ALIASES.get(protocol, slug(protocol, "") if protocol else "")
    roles = extract_signal_roles(
        raw.get("signal_role"), raw.get("signal_roles"),
        raw.get("label"), raw.get("interface"),
        raw.get("from_pin"), raw.get("to_pin"), raw.get("member_wires"), protocol=protocol,
    )
    # Needed for deterministic ID generation on sparse legacy edges.  The
    # classification is refined below after interface-owned roles are merged.
    classification = _connection_classification(raw, protocol, roles)
    # Free-text protocol inference must not promote a control-only conductor
    # into a complete bus. Explicit protocol declarations remain intact and
    # are evaluated using their link mode.
    if (
        not explicit_protocol
        and protocol == "uart"
        and classification == "control"
        and not set(roles) & {"TX", "RX"}
    ):
        protocol = ""
    link_mode = infer_link_mode(raw, protocol, roles, classification)
    if not explicit_protocol and (
        classification in {"positive_power", "ground"}
        or token(raw.get("kind")) == "resource"
        or token(raw.get("wire_kind")) == "power"
    ):
        protocol = ""
    connection_id = _unique_id(
        raw.get("id") or f"{source or 'missing'}_to_{target or 'missing'}_{protocol or classification}",
        used_connection_ids,
        f"connection_{index + 1}",
    )
    if raw.get("id") not in (None, "") and str(raw.get("id")) != connection_id:
        repair_log.append(_repair_entry(
            "NORMALIZE.CONNECTION_ID", "connection", connection_id, "id", raw.get("id"), connection_id,
        ))
    # The service adapter resolves model hints into component-owned canonical
    # ``from_interface_id``/``to_interface_id`` values.  Prefer those values
    # over the original ``source_interface_id``/``target_interface_id`` hints.
    # Otherwise a stale hint such as ``GND`` can overwrite the resolved
    # ``fc_ground`` interface and create a false GRAPH.INVALID_INTERFACE_ENDPOINT.
    raw_source_interface = str(raw.get("from_interface_id") or raw.get("source_interface_id") or "")
    raw_target_interface = str(raw.get("to_interface_id") or raw.get("target_interface_id") or "")
    source_interface_explicit = (
        bool(raw.get("source_interface_explicit"))
        if "source_interface_explicit" in raw
        else bool(raw_source_interface)
    )
    target_interface_explicit = (
        bool(raw.get("target_interface_explicit"))
        if "target_interface_explicit" in raw
        else bool(raw_target_interface)
    )
    source_interface = raw_source_interface
    target_interface = raw_target_interface
    source_pin = str(raw.get("source_pin") or raw.get("from_pin") or "")
    target_pin = str(raw.get("target_pin") or raw.get("to_pin") or "")
    source_interface = _resolve_interface_reference(
        components.get(source, {}),
        source_interface,
        source_pin,
        protocol=protocol,
        roles=roles,
        classification=classification,
        source=True,
    )
    target_interface = _resolve_interface_reference(
        components.get(target, {}),
        target_interface,
        target_pin,
        protocol=protocol,
        roles=roles,
        classification=classification,
        source=False,
    )
    source_interface_value = next((
        interface
        for interface in components.get(source, {}).get("typed_interfaces") or []
        if str(interface.get("id") or "") == source_interface
    ), {})
    target_interface_value = next((
        interface
        for interface in components.get(target, {}).get("typed_interfaces") or []
        if str(interface.get("id") or "") == target_interface
    ), {})
    roles = sorted(set(roles)
        | set(source_interface_value.get("signal_roles") or [])
        | set(target_interface_value.get("signal_roles") or []))
    source_pin = source_pin or str(source_interface_value.get("pin") or "")
    target_pin = target_pin or str(target_interface_value.get("pin") or "")
    classification = _connection_classification(raw, protocol, roles)
    if _is_floating_motor_output_connection(
        raw,
        components.get(source, {}),
        components.get(target, {}),
    ):
        if classification != "power_transfer":
            repair_log.append(_repair_entry(
                "NORMALIZE.FLOATING_MOTOR_OUTPUT",
                "connection",
                connection_id,
                "classification",
                classification,
                "power_transfer",
                1.0,
                True,
            ))
        classification = "power_transfer"
    if not explicit_protocol and classification in {"positive_power", "ground", "ac_power", "ac_return"}:
        protocol = ""
    if (
        not explicit_protocol
        and protocol == "uart"
        and classification == "control"
        and not set(roles) & {"TX", "RX"}
    ):
        protocol = ""
    link_mode = infer_link_mode(raw, protocol, roles, classification)
    if classification == "power_transfer":
        roles = sorted((set(roles) - {"POSITIVE", "GROUND"}) | {"MOTOR_OUTPUT"})
    power_conductors = infer_power_conductors(raw, classification, roles)
    raw.pop("_host_powered_camera_link", None)
    component_optional = bool(
        components.get(source, {}).get("optional") or components.get(target, {}).get("optional")
    )
    net_id = str(raw.get("net_id") or "")
    bus_id = str(raw.get("bus_id") or "")
    if not bus_id and protocol:
        host = source if "protocol_host" in set(components.get(source, {}).get("capabilities") or []) else target
        bus_id = f"{protocol}_{slug(host or source or target, 'bus')}"
    if not net_id:
        if classification == "ground":
            net_id = "gnd"
        elif classification == "ac_return":
            net_id = f"ac_common_{slug(source or target, 'source')}"
        elif bus_id:
            net_id = bus_id
        elif classification in {"positive_power", "ac_power"}:
            voltage = _first_voltage(raw.get("voltage_domain"), raw.get("label"), raw.get("wire"))
            prefix = "ac_rail" if classification == "ac_power" else "rail"
            net_id = f"{prefix}_{str(voltage).replace('.', 'v')}" if voltage is not None else f"{prefix}_{slug(source, 'source')}"
        else:
            net_id = f"net_{slug(connection_id)}"
    kind = raw.get("kind") or ("resource" if classification in {"positive_power", "ground", "ac_power", "ac_return"} else classification)
    traceability_paths = [
        copy.deepcopy(dict(path))
        for path in raw.get("traceability_paths") or []
        if isinstance(path, Mapping)
    ] or _inherited_traceability_paths(
        connection_id,
        source or target,
        components.get(source, {}),
        components.get(target, {}),
    )
    connection = {
        **raw,
        "id": connection_id,
        "from": source,
        "to": target,
        "source_component_id": source,
        "target_component_id": target,
        "from_interface_id": source_interface,
        "to_interface_id": target_interface,
        "source_interface_id": source_interface,
        "target_interface_id": target_interface,
        "source_interface_explicit": source_interface_explicit,
        "target_interface_explicit": target_interface_explicit,
        "from_pin": source_pin,
        "to_pin": target_pin,
        "source_pin": source_pin,
        "target_pin": target_pin,
        "net_id": net_id,
        "bus_id": bus_id,
        "connection_kind": classification,
        "classification": classification,
        "kind": kind,
        "protocol": protocol,
        "protocol_explicit": bool(explicit_protocol),
        "link_mode": link_mode,
        "direction": raw.get("direction") or "source_to_target",
        "wire_class": raw.get("wire_class") or raw.get("wire_kind") or classification,
        "wire_kind": raw.get("wire_kind") or ("power" if classification in {"positive_power", "ground", "ac_power", "ac_return"} else "mechanical" if classification == "mechanical" else "data"),
        "signal_role": raw.get("signal_role") or (roles[0] if len(roles) == 1 else ""),
        "signal_roles": roles,
        "power_conductors": power_conductors,
        "composite_power_transport": "csi_host_power" if host_powered_camera else raw.get("composite_power_transport") or "",
        "optional": bool(raw.get("optional") or raw.get("required") is False or component_optional),
        "confidence": float(raw.get("confidence") or 0.75),
        "compatibility_status": raw.get("compatibility_status") or "unknown",
        "assumptions": list(raw.get("assumptions") or []),
        "repair_provenance": list(raw.get("repair_provenance") or []),
        "traceability_paths": traceability_paths,
    }
    return connection


def _first_voltage(*values: Any) -> Optional[float]:
    text = " ".join(str(value or "") for value in values)
    match = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*v\b", text, flags=re.IGNORECASE)
    return float(match.group(1)) if match else None


def build_nets(connections: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for connection in connections:
        # Nets are galvanic/conductive objects. Preserve over-air RF links in
        # the architecture relationship graph, but never merge them into an
        # electrical net consumed by schematic generation or validation.
        if (
            connection.get("conductive") is False
            or connection.get("wirelessLink")
            or connection.get("nonConductiveRelationship")
            or token(connection.get("signal_role")) == "air link"
        ):
            continue
        net_id = str(connection.get("net_id") or connection.get("bus_id") or f"net_{connection.get('id')}")
        net = grouped.setdefault(net_id, {
            "id": net_id,
            "name": net_id.replace("_", " "),
            "kind": connection.get("classification") or "unknown",
            "protocol": connection.get("protocol") or "",
            "bus_id": connection.get("bus_id") or "",
            "voltage_domain": connection.get("voltage_domain") or "",
            "connection_ids": [],
            "component_ids": [],
            "interface_ids": [],
            "signal_roles": [],
            "optional": True,
        })
        net["connection_ids"].append(connection.get("id"))
        net["component_ids"].extend((connection.get("source_component_id"), connection.get("target_component_id")))
        net["interface_ids"].extend((connection.get("source_interface_id"), connection.get("target_interface_id")))
        net["signal_roles"].extend(connection.get("signal_roles") or [])
        net["optional"] = net["optional"] and bool(connection.get("optional"))
        if not net.get("protocol") and connection.get("protocol"):
            net["protocol"] = connection["protocol"]
    for net in grouped.values():
        for key in ("connection_ids", "component_ids", "interface_ids", "signal_roles"):
            net[key] = list(dict.fromkeys(value for value in net[key] if value not in (None, "")))
    return list(grouped.values())


def normalize_electronic_architecture(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    """Return a compatibility-preserving, deeply copied typed architecture."""
    source = architecture or {}
    if isinstance(source.get("architecture"), Mapping) and not source.get("components"):
        source = source["architecture"]
    result: Dict[str, Any] = copy.deepcopy(dict(source))
    repair_log = list(result.get("repair_log") or [])
    used_component_ids: Set[str] = set()
    components = [
        _normalize_component(component, index, used_component_ids, repair_log)
        for index, component in enumerate(result.get("components") or [])
        if isinstance(component, Mapping)
    ]
    component_map = {component["id"]: component for component in components}
    used_connection_ids: Set[str] = set()
    connections = [
        _normalize_connection(connection, index, component_map, used_connection_ids, repair_log)
        for index, connection in enumerate(result.get("connections") or [])
        if isinstance(connection, Mapping)
    ]
    result["components"] = components
    result["connections"] = connections
    result["nets"] = build_nets(connections)
    result["repair_log"] = repair_log
    result["electronic_graph_version"] = "1.0"
    # Canonical roles and endpoint-local signal characteristics are part of
    # the authoritative normalized graph. Role normalization runs first, then
    # domain specialization/interface-mode normalization and hardened energy-
    # source classification run before any validator sees the graph.
    result = normalize_architecture_interface_semantics(result)
    return normalize_architecture_domain_semantics(result)


_FINGERPRINT_TRANSIENT_KEYS = {
    "x", "y", "position", "layout", "layout_hint", "layout_role",
    "anchor_priority", "power_stage_order", "render_in_graph",
    "edge_color_token", "edge_style", "visual_role", "show_inline_label",
    "short_label", "detailed_label", "validation_report",
    "structural_blockers", "verification_items", "build_time_tests",
    "advisories", "informational", "review_warnings", "validation_warnings",
    "compatibility_warnings", "repair_log", "generation_repair_history",
    "repair_guard_history", "recovery_context", "resolution_ledger",
    "graph_fingerprint", "validation_elapsed_seconds", "display_graph",
    "render_connections", "connection_review", "render_connection_review",
    "candidate_quality", "canonical_pipeline_diagnostics",
    "automatic_auditor_recovery", "auditor_runs",
}


def _fingerprint_value(value: Any) -> Any:
    """Return a deterministic semantic projection for graph hashing.

    Fixed-point detection used to hash only component/connection IDs.  A repair
    that changed TX->TX into TX->RX while preserving the connection ID therefore
    looked unchanged and could be rolled back or retried indefinitely.  Hash the
    actual graph semantics while ignoring render/history metadata instead.
    """
    if isinstance(value, Mapping):
        output = {}
        for key in sorted(str(k) for k in value.keys()):
            if key in _FINGERPRINT_TRANSIENT_KEYS or key.startswith("render_"):
                continue
            raw = value.get(key)
            if callable(raw):
                continue
            output[key] = _fingerprint_value(raw)
        return output
    if isinstance(value, (list, tuple, set)):
        normalized = [_fingerprint_value(item) for item in value]
        # Lists of graph records are identity sets for fingerprint purposes.
        # Sorting prevents layout/compiler ordering from creating false changes.
        try:
            return sorted(normalized, key=lambda item: json.dumps(item, sort_keys=True, default=str))
        except Exception:
            return normalized
    if isinstance(value, float):
        return round(value, 12)
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


def graph_fingerprint(architecture: Mapping[str, Any]) -> str:
    """Stable semantic topology fingerprint for repair/cache provenance.

    Includes component attributes, interface/pin facts, connection endpoints,
    protocols and material requirements, but excludes render coordinates and
    recovery/validation history.  Consequently a real wiring repair changes the
    fingerprint even when object IDs are preserved.
    """
    source = architecture or {}
    projection = {
        # Some internal/test candidate producers provide an explicit semantic
        # graph_hash. Production architectures do not rely on it, but honoring
        # it preserves compatibility with those isolated candidate fixtures.
        "explicit_graph_hash": str(source.get("graph_hash") or ""),
        "components": _fingerprint_value(source.get("components") or []),
        "connections": _fingerprint_value(source.get("connections") or []),
        "materials": _fingerprint_value(source.get("materials") or []),
        "power_domains": _fingerprint_value(source.get("power_domains") or []),
        "interfaces": _fingerprint_value(source.get("interfaces") or []),
        "safety_model": _fingerprint_value(source.get("safety_model") or {}),
        "implementation_contracts": _fingerprint_value(source.get("implementation_contracts") or []),
    }
    payload = json.dumps(projection, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]
