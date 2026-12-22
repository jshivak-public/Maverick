"""Small deterministic unit system for Maverick electrical analysis.

The electrical analysis layer deliberately avoids LLM arithmetic and avoids a
runtime dependency on a large unit package.  Only dimensions needed by the ERC
engine are accepted; incompatible dimensions raise UnitError instead of being
silently coerced.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any, Mapping


class UnitError(ValueError):
    pass


@dataclass(frozen=True)
class Quantity:
    value: float
    dimension: str
    unit: str
    source_value: Any
    source_unit: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "value": self.source_value,
            "unit": self.source_unit or self.unit,
            "normalized_value": self.value,
            "normalized_unit": self.unit,
            "dimension": self.dimension,
        }


# canonical-unit, dimension, factor-to-canonical
_UNITS: dict[str, tuple[str, str, float]] = {}


def _add(canonical: str, dimension: str, entries: Mapping[str, float]) -> None:
    for alias, factor in entries.items():
        _UNITS[alias] = (canonical, dimension, factor)


_add("V", "voltage", {"v": 1.0, "volt": 1.0, "volts": 1.0, "mv": 1e-3, "uv": 1e-6, "µv": 1e-6, "kv": 1e3})
_add("A", "current", {"a": 1.0, "amp": 1.0, "amps": 1.0, "ampere": 1.0, "amperes": 1.0, "ma": 1e-3, "ua": 1e-6, "µa": 1e-6, "na": 1e-9, "ka": 1e3})
_add("ohm", "resistance", {"ohm": 1.0, "ohms": 1.0, "ω": 1.0, "Ω": 1.0, "kohm": 1e3, "kohms": 1e3, "kω": 1e3, "kΩ": 1e3, "mohm_milli": 1e-3, "uohm": 1e-6, "µohm": 1e-6, "megohm": 1e6, "mω_mega": 1e6})
_add("W", "power", {"w": 1.0, "watt": 1.0, "watts": 1.0, "mw": 1e-3, "uw": 1e-6, "µw": 1e-6, "kw": 1e3})
_add("F", "capacitance", {"f": 1.0, "farad": 1.0, "farads": 1.0, "mf": 1e-3, "uf": 1e-6, "µf": 1e-6, "nf": 1e-9, "pf": 1e-12})
_add("H", "inductance", {"h": 1.0, "henry": 1.0, "mh": 1e-3, "uh": 1e-6, "µh": 1e-6, "nh": 1e-9})
_add("Hz", "frequency", {"hz": 1.0, "khz": 1e3, "mhz": 1e6, "ghz": 1e9})
_add("s", "time", {"s": 1.0, "sec": 1.0, "second": 1.0, "seconds": 1.0, "ms": 1e-3, "us": 1e-6, "µs": 1e-6, "ns": 1e-9})
_add("C/W", "thermal_resistance", {"c/w": 1.0, "°c/w": 1.0, "degc/w": 1.0, "k/w": 1.0})
_add("C", "temperature", {"c": 1.0, "°c": 1.0, "degc": 1.0})
_add("C", "temperature_delta", {"delta_c": 1.0, "°c_delta": 1.0})
_add("ratio", "ratio", {"ratio": 1.0, "": 1.0, "1": 1.0})
_add("%", "ratio_percent", {"%": 1.0})
_add("C", "charge", {"coulomb": 1.0, "coulombs": 1.0})

_NUMBER_RE = re.compile(r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*([^\d\s].*)?\s*$")


def _normalize_unit(raw: Any) -> str:
    text = str(raw or "").strip().replace("μ", "µ")
    if text == "MOhm" or text == "MΩ" or text == "Mohm":
        return "mω_mega"
    if text == "mOhm" or text == "mΩ":
        return "mohm_milli"
    text = text.replace(" ", "")
    return text.lower().replace("Ω", "ω")


def parse_quantity(value: Any, unit: Any = "", *, expected_dimension: str | None = None) -> Quantity:
    if isinstance(value, Quantity):
        if expected_dimension and value.dimension != expected_dimension:
            raise UnitError(f"expected {expected_dimension}, got {value.dimension}")
        return value
    raw_value = value
    raw_unit = str(unit or "").strip()
    if isinstance(value, Mapping):
        raw_unit = str(value.get("unit") or raw_unit)
        value = value.get("value")
        raw_value = value
    if isinstance(value, bool) or value is None:
        raise UnitError("quantity requires a numeric value")
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        match = _NUMBER_RE.match(str(value))
        if not match:
            raise UnitError(f"cannot parse quantity: {value!r}")
        number = float(match.group(1))
        if not raw_unit and match.group(2):
            raw_unit = match.group(2).strip()
    if not math.isfinite(number):
        raise UnitError("quantity must be finite")
    token = _normalize_unit(raw_unit)
    if not token and expected_dimension and expected_dimension != "ratio":
        raise UnitError(f"missing unit for {expected_dimension}")
    if token not in _UNITS:
        raise UnitError(f"unsupported unit: {raw_unit!r}")
    canonical, dimension, factor = _UNITS[token]
    if dimension == "ratio_percent":
        canonical, dimension, factor = "ratio", "ratio", 0.01
    if expected_dimension and dimension != expected_dimension:
        raise UnitError(f"expected {expected_dimension}, got {dimension}")
    return Quantity(number * factor, dimension, canonical, raw_value, raw_unit or canonical)


def try_quantity(value: Any, unit: Any = "", *, expected_dimension: str | None = None) -> Quantity | None:
    try:
        return parse_quantity(value, unit, expected_dimension=expected_dimension)
    except (UnitError, TypeError, ValueError):
        return None


def quantity_from_domain(value: Any) -> Quantity | None:
    """Extract a single nominal voltage from strings such as ``3.3V``.

    Ranges intentionally return None: choosing a point inside a range would be a
    design assumption, not a deterministic fact.
    """
    text = str(value or "").strip()
    if not text or re.search(r"\d\s*[-–]\s*\d", text):
        return None
    match = re.search(r"([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*(mV|uV|µV|V|kV)\b", text, re.I)
    if not match:
        return None
    return try_quantity(match.group(1), match.group(2), expected_dimension="voltage")


def typed(value: Any, unit: Any, dimension: str) -> dict[str, Any]:
    return parse_quantity(value, unit, expected_dimension=dimension).as_dict()


def compatible(a: Quantity, b: Quantity) -> bool:
    return a.dimension == b.dimension


__all__ = ["Quantity", "UnitError", "compatible", "parse_quantity", "quantity_from_domain", "try_quantity", "typed"]
