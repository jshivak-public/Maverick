"""Experimental deterministic hardware-pattern compiler.

This module is retained for offline regression fixtures and migration of
historical compiler-owned revisions.  It is not the production architecture
authority when ``ARCHITECTURE_SYNTHESIS_MODE=model_authored``.  Product and
prompt patterns in this file must never silently select topology for normal
Maverick generation; the locked design intent and Maverick generation model own
that decision.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import json
import math
import re
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Optional, Sequence, Tuple

from .implementation_identity import repair_composite_implementation_identities
from hardware_knowledge.adapters import component_requirements_projection
from .interface_semantics import (
    classify_component_role_detailed,
    normalize_endpoint_signal_semantics,
)


PATTERN_COMPILER_VERSION = "architecture_pattern_compiler_v5"

SUPPORTED_COMPUTE_PATTERNS = {
    "none",
    "general_mcu",
    "wireless_mcu",
    "ultra_low_power_mcu",
    "motor_control_mcu",
    "linux_sbc",
    "fpga",
    "fpga_soc",
}
SUPPORTED_POWER_PATTERNS = {
    "passive_or_external",
    "usb_5v",
    "external_dc_buck",
    "battery_regulated",
    "external_24vac_bridge_buck",
    "external_acdc_module",
}
SUPPORTED_BLOCK_PATTERNS = {
    "i2c_sensor",
    "spi_sensor",
    "analog_sensor",
    "switched_analog_sensor_bank",
    "digital_input",
    "dry_contact_input",
    "manual_contact_bank",
    "uart_device",
    "usb_device",
    "can_device",
    "rs485_device",
    "display_i2c",
    "display_spi",
    "local_storage_spi",
    "pwm_actuator",
    "dc_motor_hbridge",
    "brushless_motor_esc",
    "relay_output_bank",
    "mosfet_output_bank",
    "opto_triac_ac_output_bank",
    "ac_current_monitor",
    "dc_current_monitor",
    "generic_powered_peripheral",
    "generic_passive_interface",
    "mechanical_structure",
    "analog_video_camera",
    "analog_video_transmitter",
    "radio_control_receiver",
    "status_buzzer",
    "jesd204b_adc_bank",
    "jesd_clock_tree",
    "ddr_memory",
    "ethernet_10gbe",
    "automotive_serdes_camera_bank",
    "video_pl_pipeline",
    "ai_accelerator_pcie",
    "display_output_hdmi_dp",
    "strain_gauge_frontend_bank",
    "simultaneous_adc_bank",
    "bridge_excitation_reference",
    "three_phase_inverter",
    "three_phase_motor_load",
    "phase_current_monitor_bank",
    "dc_bus_voltage_monitor",
    "dc_bus_current_monitor",
    "precharge_contactor",
    "brake_chopper",
    "rotor_hall_input",
    "temperature_monitor_bank",
    "emergency_shutdown_input",
    "cooling_baseplate",
    # Distributed Linux + real-time-control architecture patterns.  These
    # names describe reusable capabilities, not a product-specific template.
    "realtime_mcu",
    "interprocessor_transport",
    "high_bandwidth_camera_bank",
    "robot_motor_driver_bank",
    "dc_motor_load_bank",
    "quadrature_encoder_bank",
    "emergency_stop_chain",
    "active_compute_cooling",
    "software_services",
}

ARCHITECTURE_PATTERN_SELECTION_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "title",
        "summary",
        "architecture_class",
        "compute",
        "power",
        "blocks",
        "safety",
        "assumptions",
        "verification_targets",
    ],
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "architecture_class": {"type": "string"},
        "compute": {
            "type": "object",
            "additionalProperties": False,
            "required": ["pattern", "exact_part", "logic_voltage_v", "reason"],
            "properties": {
                "pattern": {"type": "string"},
                "exact_part": {"type": "string"},
                "logic_voltage_v": {"type": "number"},
                "core_voltage_v": {"type": "number"},
                "io_voltage_v": {"type": "number"},
                "reason": {"type": "string"},
            },
        },
        "power": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "pattern",
                "input_voltage_v",
                "input_is_ac",
                "logic_rail_v",
                "sensor_rail_v",
                "exact_source",
                "exact_converter",
            ],
            "properties": {
                "pattern": {"type": "string"},
                "input_voltage_v": {"type": "number"},
                "input_is_ac": {"type": "boolean"},
                "logic_rail_v": {"type": "number"},
                "sensor_rail_v": {"type": "number"},
                "exact_source": {"type": "string"},
                "exact_converter": {"type": "string"},
                "source_selection_policy": {
                    "type": "string",
                    "enum": ["REQUIREMENT_ONLY", "PREFERRED_WITH_FALLBACK", "EXACT_REQUIRED"],
                },
                "source_preferred_candidates": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["label", "rationale", "locked"],
                        "properties": {
                            "label": {"type": "string"},
                            "rationale": {"type": "string"},
                            "locked": {"type": "boolean"},
                        },
                    },
                },
                "source_hard_constraints": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["field", "operator", "expected"],
                        "properties": {
                            "field": {"type": "string"},
                            "operator": {"type": "string"},
                            "expected": {"type": ["string", "number", "boolean", "null"]},
                        },
                    },
                },
            },
        },
        "blocks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "id",
                    "pattern",
                    "label",
                    "quantity",
                    "exact_part",
                    "supply_voltage_v",
                    "protocol",
                    "external",
                    "reason",
                ],
                "properties": {
                    "id": {"type": "string"},
                    "pattern": {"type": "string"},
                    "label": {"type": "string"},
                    "quantity": {"type": "integer", "minimum": 1},
                    "channel_count": {"type": "integer", "minimum": 1},
                    "exact_part": {"type": "string"},
                    "part_search_query": {"type": "string"},
                    "supply_voltage_v": {"type": "number"},
                    "logic_voltage_v": {"type": "number"},
                    "protocol": {"type": "string"},
                    "external": {"type": "boolean"},
                    "reason": {"type": "string"},
                    "satisfies_requirement_ids": {"type": "array", "items": {"type": "string"}},
                    "satisfies_obligation_ids": {"type": "array", "items": {"type": "string"}},
                    "decision_slot_id": {"type": "string"},
                    "taxonomy": {"type": "string"},
                    "selection_policy": {
                        "type": "string",
                        "enum": ["REQUIREMENT_ONLY", "PREFERRED_WITH_FALLBACK", "EXACT_REQUIRED"],
                    },
                    "hard_constraints": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["field", "operator", "expected"],
                            "properties": {
                                "field": {"type": "string"},
                                "operator": {"type": "string"},
                                "expected": {"type": ["string", "number", "boolean", "null"]},
                            },
                        },
                    },
                    "soft_constraints": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["field", "preference", "weight"],
                            "properties": {
                                "field": {"type": "string"},
                                "preference": {"type": ["string", "number", "boolean", "null"]},
                                "weight": {"type": "number"},
                            },
                        },
                    },
                    "required_proof": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["proof_type", "description", "mandatory"],
                            "properties": {
                                "proof_type": {"type": "string"},
                                "description": {"type": "string"},
                                "mandatory": {"type": "boolean"},
                            },
                        },
                    },
                    "preferred_candidates": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["label", "rationale", "locked"],
                            "properties": {
                                "label": {"type": "string"},
                                "rationale": {"type": "string"},
                                "locked": {"type": "boolean"},
                            },
                        },
                    },
                },
            },
        },
        "selected_decisions": {"type": "array", "items": {"type": "object"}},
        "safety": {
            "type": "object",
            "additionalProperties": False,
            "required": ["hazards", "safe_state", "hardware_protection"],
            "properties": {
                "hazards": {"type": "array", "items": {"type": "string"}},
                "safe_state": {"type": "string"},
                "hardware_protection": {"type": "array", "items": {"type": "string"}},
            },
        },
        "assumptions": {"type": "array", "items": {"type": "string"}},
        "verification_targets": {"type": "array", "items": {"type": "string"}},
    },
}


def _affirmative_term_requested(text: str, term: str) -> bool:
    """Return true when *term* is present as an affirmative requirement.

    Architecture handoffs frequently contain explicit exclusions such as
    ``no rain sensor`` or ``without a display``.  Simple substring matching
    turns those exclusions into hardware blocks, so bounded pattern selection
    must reject a nearby negation before instantiating a pattern.
    """
    normalized = str(text or "").lower()
    term_pattern = rf"\b{re.escape(term.lower())}\b"
    if not re.search(term_pattern, normalized):
        return False
    negated = re.search(
        rf"\b(?:no|without|exclude|excluding|omit|omitting|do\s+not\s+include|not\s+include)\b[^.;\n]{{0,48}}{term_pattern}",
        normalized,
    )
    return negated is None


def _contains_phrase(text: str, phrase: str) -> bool:
    """Match a phrase on token boundaries instead of by substring.

    Several compiler regressions came from short tokens such as ``ble`` and
    ``can`` matching unrelated words (``capable``, ``materially``) and from
    ``brushless`` being treated as ``brushed``. Architecture selection must be
    based on bounded engineering terms, not arbitrary character sequences.
    """
    words = [re.escape(value) for value in re.findall(r"[a-z0-9]+", str(phrase or "").lower())]
    if not words:
        return False
    pattern = r"\b" + r"[-\s_/]*".join(words) + r"\b"
    return bool(re.search(pattern, str(text or "").lower()))


def _contains_any_phrase(text: str, phrases: Sequence[str]) -> bool:
    return any(_contains_phrase(text, phrase) for phrase in phrases)


def _is_high_power_foc_request(text: str) -> bool:
    lower = str(text or "").lower()
    motor_control = _contains_any_phrase(lower, (
        "field oriented control", "field-oriented control", "foc",
        "brushless dc motor controller", "bldc motor controller",
        "pmsm motor controller", "three phase inverter", "three-phase inverter",
        "traction inverter", "servo drive",
    ))
    high_power_context = bool(
        re.search(r"\b(?:24|36|48|52|60|72|96)\s*v\b", lower)
        or re.search(r"\b\d+(?:\.\d+)?\s*kw\b", lower)
        or re.search(r"\b(?:40|50|60|80|100|120|150|200)\s*a\b", lower)
        or "regenerative" in lower
        or "precharge" in lower
    )
    return motor_control and high_power_context


_BATTERY_CHEMISTRY_PATTERN = r"(?:li[- ]?po|lipo|lithium[- ]?polymer|li[- ]?ion|lithium[- ]?ion|lithium|lifepo4|lfp|nimh)"
_BATTERY_CONTEXT_PATTERN = rf"(?:{_BATTERY_CHEMISTRY_PATTERN}|battery|pack|cells?)"


def _battery_series_cell_count(text: str) -> Optional[int]:
    """Return an explicit battery series count without confusing durations.

    Hardware prompts commonly use either ``4S LiPo`` or ``LiPo 4S``.  The old
    parser recognized ``4S battery`` but not ``4S LiPo battery`` because LiPo
    was absent from its look-ahead.  That silently compiled a one-cell 3.7 V
    source and then forced a brushless ESC to the unrelated 7.4 V floor.

    Require nearby battery/chemistry context so phrases such as ``for 5 s``
    are never interpreted as a five-cell pack.
    """

    lower = str(text or "").lower()
    if re.search(r"\b(?:single[- ]cell|one[- ]cell)\b", lower) and re.search(_BATTERY_CONTEXT_PATTERN, lower):
        return 1
    patterns = (
        rf"\b(\d{{1,2}})\s*s\b(?=\s*(?:{_BATTERY_CONTEXT_PATTERN}))",
        rf"\b(?:{_BATTERY_CONTEXT_PATTERN})\s+(\d{{1,2}})\s*s\b",
        rf"\b(\d{{1,2}})[- ]series\s+(?:{_BATTERY_CONTEXT_PATTERN})\b",
        rf"\b(\d{{1,2}})[- ]cell\s+(?:{_BATTERY_CONTEXT_PATTERN})\b",
        rf"\b(?:{_BATTERY_CHEMISTRY_PATTERN})\s+(\d{{1,2}})[- ]cell\b",
    )
    for pattern in patterns:
        match = re.search(pattern, lower)
        if match:
            return max(1, min(24, int(match.group(1))))
    return None


def _battery_nominal_cell_voltage(text: str) -> float:
    lower = str(text or "").lower()
    if re.search(r"\b(?:lifepo4|lfp)\b", lower):
        return 3.2
    if re.search(r"\bnimh\b", lower):
        return 1.2
    return 3.7


def _battery_chemistry_label(text: str) -> str:
    lower = str(text or "").lower()
    if re.search(r"\b(?:lifepo4|lfp)\b", lower):
        return "LiFePO4"
    if re.search(r"\bnimh\b", lower):
        return "NiMH"
    if re.search(r"\b(?:li[- ]?po|lipo|lithium[- ]?polymer)\b", lower):
        return "LiPo"
    if re.search(r"\b(?:li[- ]?ion|lithium[- ]?ion)\b", lower):
        return "Li-ion"
    return "rechargeable"


def _motor_bus_voltage(prompt: str, default: float = 48.0) -> float:
    lower = str(prompt or "").lower()
    nominal = re.search(r"\b(24|36|48|52|60|72|96)\s*v\b", lower)
    if nominal:
        return float(nominal.group(1))
    cells = _battery_series_cell_count(lower)
    if cells:
        return round(_battery_nominal_cell_voltage(lower) * cells, 1)
    return float(default)


MOTOR_CONTROL_PATTERN_ORDER = (
    "precharge_contactor",
    "three_phase_inverter",
    "phase_current_monitor_bank",
    "dc_bus_voltage_monitor",
    "dc_bus_current_monitor",
    "three_phase_motor_load",
    "rotor_hall_input",
    "temperature_monitor_bank",
    "brake_chopper",
    "emergency_shutdown_input",
    "can_device",
    "local_storage_spi",
    "cooling_baseplate",
)


def _canonical_motor_pattern(block_text: str, pattern: str, protocol: str) -> str:
    text = str(block_text or "").lower()
    if re.search(r"\b(?:precharge|inrush|main contactor)\b", text):
        return "precharge_contactor"
    if re.search(r"\b(?:three[- ]phase|traction)\b[^.;]{0,48}\b(?:inverter|mosfet|bridge)\b|\bgate driver", text):
        return "three_phase_inverter"
    if re.search(r"\bphase[- ]current\b|\bthree\s+current[- ]sense", text):
        return "phase_current_monitor_bank"
    if re.search(r"\b(?:dc[- ]bus|bus)\s+voltage\b|\bovervoltage comparator", text):
        return "dc_bus_voltage_monitor"
    if re.search(r"\b(?:dc[- ]bus|battery|bus)\s+current\b", text):
        return "dc_bus_current_monitor"
    if re.search(r"\b(?:brushless|bldc|pmsm)\b[^.;]{0,48}\bmotor\b|\bthree[- ]phase motor\b", text):
        return "three_phase_motor_load"
    if re.search(r"\b(?:rotor|hall)\b[^.;]{0,48}\b(?:position|sensor|feedback)\b", text):
        return "rotor_hall_input"
    if re.search(r"\b(?:temperature|thermal)\b[^.;]{0,48}\b(?:sensor|monitor(?:ing)?|input|protection)\b", text):
        return "temperature_monitor_bank"
    if re.search(r"\b(?:brake chopper|braking resistor|regen(?:erative)? energy)\b", text):
        return "brake_chopper"
    if re.search(r"\b(?:emergency|e[- ]?stop|interlock)\b[^.;]{0,48}\b(?:shutdown|stop|input|loop)\b", text):
        return "emergency_shutdown_input"
    if re.search(r"\b(?:baseplate|heatsink|heat spreader|ip65 enclosure|busbar)\b", text):
        return "cooling_baseplate"
    if pattern in {"dc_motor_hbridge", "brushless_motor_esc"} or protocol in {"hbridge_output", "dshot"}:
        return "three_phase_inverter"
    return pattern


def _text(*values: Any) -> str:
    return " ".join(str(value or "").strip() for value in values if str(value or "").strip())


def _token(value: Any, fallback: str = "item") -> str:
    token = re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")
    return token or fallback


def _float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        match = re.search(r"[-+]?\d+(?:\.\d+)?", str(value or ""))
        return float(match.group(0)) if match else default


def _positive_int(value: Any, default: int = 1) -> int:
    try:
        if isinstance(value, bool):
            return default
        return max(1, int(value))
    except (TypeError, ValueError):
        match = re.search(r"\b(\d+)\b", str(value or ""))
        return max(1, int(match.group(1))) if match else default


def _canonical_part_identity(exact_part: Any) -> Tuple[str, str]:
    """Recover a concrete identity from compiler display prose generically.

    This helper is used only to recognize a user-named exact selection.  It must
    not carry a product catalog: prefer the most identifier-like token and treat
    preceding prose as a manufacturer label.  Canonical product binding still
    belongs to the downstream PartResolver/evidence pipeline.
    """
    text = str(exact_part or "").strip()
    if not text:
        return "", ""

    spec_token = re.compile(
        r"^\d+(?:\.\d+)?(?:V|A|MA|W|KW|MAH|AH|WH|HZ|KHZ|MHZ|GHZ|KV|S|P|C|GB|MB)$",
        re.I,
    )
    config_token = re.compile(r"^\d+(?:IN|X)\d+$|^\d+S\d*P?$", re.I)
    candidates: List[Tuple[int, int, int, str]] = []
    for match in re.finditer(r"[A-Za-z0-9][A-Za-z0-9._/+#\-]{2,63}", text):
        token = match.group(0).strip(".,;:()[]{}")
        compact = re.sub(r"[^A-Za-z0-9]", "", token)
        if len(compact) < 4 or spec_token.fullmatch(token) or config_token.fullmatch(token):
            continue
        has_alpha = bool(re.search(r"[A-Za-z]", compact))
        has_digit = bool(re.search(r"\d", compact))
        numeric_sku = compact.isdigit() and len(compact) >= 6
        if not ((has_alpha and has_digit) or numeric_sku):
            continue
        score = len(compact)
        if re.search(r"[-./+#_]", token):
            score += 6
        if numeric_sku:
            score += 15
        if token.upper() == token and has_alpha:
            score += 2
        candidates.append((score, len(compact), -match.start(), token))
    if not candidates:
        return "", ""

    _, _, _, mpn = max(candidates)
    pos = text.casefold().find(mpn.casefold())
    prefix = text[:pos].strip(" -+/,;") if pos >= 0 else ""
    # Manufacturer is informative only; a long descriptive prefix is not
    # promoted as an authority identity.
    manufacturer = prefix if prefix and len(prefix.split()) <= 4 and not re.search(r"\d", prefix) else ""
    if not manufacturer and pos > 0:
        # Long marketing labels may sit between a leading brand and a numeric
        # catalog code. Recover only a conservative leading manufacturer phrase
        # (brand plus common corporate noun), never the intervening product prose.
        words = re.findall(r"[A-Za-z][A-Za-z&.-]*", text[:pos])
        if words:
            manufacturer = words[0]
            if len(words) > 1 and words[1].casefold() in {
                "devices", "electronics", "industries", "instruments", "semiconductor",
                "semiconductors", "technology", "technologies", "microelectronics",
            }:
                manufacturer += " " + words[1]
    return manufacturer, mpn


def _selection_policy_token(value: Any, default: str = "REQUIREMENT_ONLY") -> str:
    token = str(value or "").strip().upper().replace("-", "_").replace(" ", "_")
    aliases = {
        "OPEN": "REQUIREMENT_ONLY",
        "REQUIREMENT": "REQUIREMENT_ONLY",
        "REQUIREMENT_ONLY": "REQUIREMENT_ONLY",
        "PREFERRED": "PREFERRED_WITH_FALLBACK",
        "REFERENCE_PREFERRED": "PREFERRED_WITH_FALLBACK",
        "PREFERRED_WITH_FALLBACK": "PREFERRED_WITH_FALLBACK",
        "EXACT": "EXACT_REQUIRED",
        "LOCKED": "EXACT_REQUIRED",
        "EXACT_REQUIRED": "EXACT_REQUIRED",
    }
    return aliases.get(token, default)


def _looks_like_reference_candidate(value: Any) -> bool:
    """Conservatively recognize a concrete commercial reference expression.

    This deliberately does not derive an MPN.  It only decides whether legacy
    ``exact_part`` prose is useful as a *preferred-candidate label*. Generic
    engineering descriptions and multi-part assemblies remain requirements.
    """
    text = str(value or "").strip()
    if not text or " + " in text:
        return False
    lowered = text.casefold()
    if lowered in {"none", "n/a", "na"}:
        return False
    if lowered.startswith((
        "external ", "application-specific", "application-rated",
        "requirement-selected", "specification-controlled", "compiler-owned",
        "versioned ", "protected ", "precision ", "custom ",
    )):
        return False
    # Product codes typically contain both letters and digits in one token.
    if re.search(r"\b(?=[a-z0-9./+#_-]*[a-z])(?=[a-z0-9./+#_-]*\d)[a-z0-9][a-z0-9./+#_-]{2,}\b", lowered):
        return True
    # Manufacturer product numbers can be numeric.  A long numeric token in a
    # multi-word commercial-looking label is a useful reference label, but is
    # still *not* promoted to manufacturer_product_number here.
    if re.search(r"\b\d{6,}\b", text) and len(text.split()) >= 2:
        return True
    return False


def _constraint_record(block_id: str, field_name: str, expected: Any, operator: str = "EQ", *, source: str = "architecture") -> Dict[str, Any]:
    return {
        "constraint_id": f"{block_id}_{_token(field_name, 'constraint')}",
        "field": field_name,
        "operator": operator,
        "expected": deepcopy(expected),
        "source_path": source,
    }


def _proof_record(block_id: str, proof_type: str, description: str = "") -> Dict[str, Any]:
    return {
        "requirement_id": f"{block_id}_{_token(proof_type, 'proof')}",
        "proof_type": proof_type,
        "description": description,
        "mandatory": True,
    }


def _default_block_requirement_fields(block: Mapping[str, Any]) -> Dict[str, Any]:
    """Build the migration contract beside a legacy pattern block.

    The contract contains only selection requirements and candidate shortcuts;
    it does not fetch evidence or assert that any candidate passes.
    """
    item = deepcopy(dict(block))
    block_id = _token(item.get("id") or item.get("label"), "component")
    policy = _selection_policy_token(item.get("selection_policy"), "")
    exact_part = str(item.get("exact_part") or "").strip()

    raw_preferred = item.get("preferred_candidates")
    preferred = [deepcopy(dict(value)) for value in raw_preferred if isinstance(value, Mapping)] if isinstance(raw_preferred, list) else []
    if not preferred and exact_part and _looks_like_reference_candidate(exact_part):
        preferred.append({
            "candidate_id": f"{block_id}_reference_preference",
            "label": exact_part,
            "rationale": "deterministic_reference_baseline",
            "locked": False,
        })
    if not policy:
        policy = "PREFERRED_WITH_FALLBACK" if preferred else "REQUIREMENT_ONLY"
    if policy == "EXACT_REQUIRED":
        if not preferred and exact_part:
            preferred = [{
                "candidate_id": f"{block_id}_exact_required",
                "label": exact_part,
                "rationale": "architecture_exact_requirement",
                "locked": True,
            }]
        else:
            for candidate in preferred:
                candidate["locked"] = True

    hard = [deepcopy(dict(value)) for value in item.get("hard_constraints", []) if isinstance(value, Mapping)] if isinstance(item.get("hard_constraints"), list) else []
    represented = {str(value.get("field") or "") for value in hard}
    supply = _float(item.get("supply_voltage_v"), 0.0)
    logic = _float(item.get("logic_voltage_v"), 0.0)
    physical_quantity = _positive_int(item.get("quantity"), 1)
    channels = _positive_int(item.get("channel_count"), physical_quantity)
    protocol = str(item.get("protocol") or "").strip().lower()
    if supply > 0 and "supply_voltage_v" not in represented:
        hard.append(_constraint_record(block_id, "supply_voltage_v", supply, "EQ"))
    if logic > 0 and "logic_voltage_v" not in represented:
        hard.append(_constraint_record(block_id, "logic_voltage_v", logic, "EQ"))
    if channels > physical_quantity and "min_channels" not in represented:
        hard.append(_constraint_record(block_id, "min_channels", channels, "GTE"))
    if protocol and protocol not in {"mechanical", "thermal", "software", "power_path", "switched_ac", "switched_dc", "hbridge_output", "three_phase"} and "protocol_compatibility" not in represented:
        hard.append(_constraint_record(block_id, "protocol_compatibility", protocol, "COMPATIBLE_WITH"))

    soft = [deepcopy(dict(value)) for value in item.get("soft_constraints", []) if isinstance(value, Mapping)] if isinstance(item.get("soft_constraints"), list) else []
    proof = [deepcopy(dict(value)) for value in item.get("required_proof", []) if isinstance(value, Mapping)] if isinstance(item.get("required_proof"), list) else []
    if not proof:
        proof.append(_proof_record(block_id, "exact_product_identity", "Resolve an exact physical commercial implementation before release."))
        if hard:
            proof.append(_proof_record(block_id, "hard_constraint_compatibility", "Verify the selected implementation against architecture hard constraints."))

    taxonomy = str(item.get("taxonomy") or item.get("component_class") or item.get("pattern") or "hardware_component").strip()
    contract = {
        "requirement_id": f"requirement_{block_id}",
        "component_id": block_id,
        "role": str(item.get("role") or item.get("id") or item.get("label") or block_id),
        "taxonomy": taxonomy,
        "component_class": taxonomy,
        "quantity": _positive_int(item.get("quantity"), 1),
        "description": str(item.get("part_search_query") or item.get("label") or item.get("reason") or "").strip(),
        "hard_constraints": hard,
        "soft_constraints": soft,
        "required_proof": proof,
        "preferred_candidates": preferred,
        "selection_policy": policy,
    }
    item.update({
        "taxonomy": taxonomy,
        "hard_constraints": hard,
        "soft_constraints": soft,
        "required_proof": proof,
        "preferred_candidates": preferred,
        "selection_policy": policy,
        "component_requirement": contract,
    })
    return item


def _exact_part_requested_by_user(prompt: str, exact_part: Any) -> bool:
    """True only when the authoritative user text itself names the exact part.

    Matching is intentionally literal-ish: the compiler must not turn its own
    reference choice into a user mandate.
    """
    requested = re.sub(r"\s+", " ", _authoritative_prompt(prompt).casefold()).strip()
    exact = re.sub(r"\s+", " ", str(exact_part or "").casefold()).strip()
    if not requested or not exact:
        return False
    if exact in requested:
        return True
    manufacturer, mpn = _canonical_part_identity(exact_part)
    return bool(mpn and mpn.casefold() in requested and (not manufacturer or manufacturer.casefold() in requested or len(mpn) >= 6))


def _anchor_user_exact_selections(selection: MutableMapping[str, Any], prompt: str) -> None:
    """Upgrade only user-named exact implementations to mandatory selection."""
    for block in selection.get("blocks") or []:
        if not isinstance(block, MutableMapping):
            continue
        if not _exact_part_requested_by_user(prompt, block.get("exact_part")):
            continue
        finalized = _default_block_requirement_fields(block)
        finalized["selection_policy"] = "EXACT_REQUIRED"
        preferred = finalized.get("preferred_candidates") or []
        if not preferred:
            exact = str(finalized.get("exact_part") or "").strip()
            preferred = [{
                "candidate_id": f"{_token(finalized.get('id'), 'component')}_user_exact",
                "label": exact,
                "rationale": "user_selected_exact_part",
                "locked": True,
            }]
        else:
            preferred = [dict(item, locked=True, rationale=(item.get("rationale") or "user_selected_exact_part")) for item in preferred]
        finalized["preferred_candidates"] = preferred
        finalized["component_requirement"]["preferred_candidates"] = deepcopy(preferred)
        finalized["component_requirement"]["selection_policy"] = "EXACT_REQUIRED"
        block.clear()
        block.update(finalized)


def _authoritative_prompt(prompt: str) -> str:
    text = str(prompt or "")
    match = re.search(
        r"BEGIN_MAVERICK_USER_REQUIREMENTS\s*(.*?)\s*END_MAVERICK_USER_REQUIREMENTS",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return (match.group(1) if match else text).strip()


def _quantity_near(text: str, noun_pattern: str, default: int = 1) -> int:
    words = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
        "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12,
    }
    number = r"(?P<n>\d+|one|two|three|four|five|six|seven|eight|nine|ten|twelve)"
    reverse = re.search(
        rf"\b(?:{noun_pattern})\b\s*(?:count|quantity)?\s*[:=]?\s*{number}\b",
        text,
        flags=re.IGNORECASE,
    )
    if reverse:
        raw = reverse.group("n").lower()
        return int(words.get(raw, raw))

    # Requirements commonly place multiple engineering modifiers between the
    # quantity and the counted object (for example, "eight independently
    # switched 24 VAC irrigation zones").  Search the noun's current clause,
    # reject engineering magnitudes (24 VAC, 1.0 A, 40 VA, etc.), and use the
    # nearest remaining count token. This avoids interpreting either 24 VAC as
    # 24 zones or a preceding clause's voltage as 24 sensor ports.
    count_re = re.compile(number, flags=re.IGNORECASE)
    unit_after = re.compile(
        r"^\s*(?:v(?:ac|dc)?|volts?|a|ma|amps?|w|watts?|va|hz|khz|mhz|ms|s|seconds?|"
        r"minutes?|hours?|days?|months?|%|ohms?|kohms?|mohms?|f|uf|nf|pf|mm|cm|m|kg|g)\b",
        flags=re.IGNORECASE,
    )
    for noun_match in re.finditer(rf"\b(?:{noun_pattern})\b", text, flags=re.IGNORECASE):
        clause_start = max(
            text.rfind(delimiter, 0, noun_match.start())
            for delimiter in (".", ";", ":", ",")
        ) + 1
        clause = text[clause_start:noun_match.start()]
        candidates = []
        for match in count_re.finditer(clause):
            tail = clause[match.end():]
            raw_number = match.group("n").lower()
            if raw_number.isdigit():
                numeric = int(raw_number)
                # Zero is an electrical range endpoint, never a physical
                # channel count. Likewise reject the leading value in ranges
                # such as 0-10 V and 4-20 mA.
                if numeric <= 0 or re.match(r"\s*(?:[-–—]|\.)\s*\d", tail):
                    continue
                if unit_after.match(tail):
                    continue
            candidates.append(match)
        if candidates:
            raw = candidates[-1].group("n").lower()
            return int(words.get(raw, raw))
    return default


def _extract_voltage(text: str, default: float = 0.0, *, ac: Optional[bool] = None) -> float:
    suffix = r"\s*(?:v|volt|volts)"
    if ac is True:
        pattern = rf"(\d+(?:\.\d+)?)\s*v?\s*ac\b|(?:ac\s*)?(\d+(?:\.\d+)?){suffix}\s*ac"
    elif ac is False:
        pattern = rf"(\d+(?:\.\d+)?)\s*v?\s*dc\b|(?:dc\s*)?(\d+(?:\.\d+)?){suffix}\s*dc"
    else:
        pattern = rf"(\d+(?:\.\d+)?){suffix}\b"
    match = re.search(pattern, text, flags=re.IGNORECASE)
    if not match:
        return default
    value = next((group for group in match.groups() if group), None)
    return _float(value, default)


def _extract_cost_limit(text: str) -> Optional[float]:
    match = re.search(r"(?:under|below|less than|maximum|max(?:imum)?(?:\s+of)?)\s*\$\s*(\d+(?:\.\d+)?)", text, flags=re.I)
    return _float(match.group(1)) if match else None


def _default_compute(prompt: str) -> Dict[str, Any]:
    lower = prompt.lower()
    if re.search(r"\bstm32f405(?:rgt6)?\b", lower):
        return {"pattern": "general_mcu", "exact_part": "STMicroelectronics STM32F405RGT6", "logic_voltage_v": 3.3, "reason": "The user explicitly selected an STM32F405-class flight/control MCU."}
    prohibited_linux = bool(re.search(r"(?:do not include|without|no)\s+[^.]{0,80}\blinux\b", lower))
    prohibited_fpga = bool(re.search(r"(?:do not include|without|no)\s+[^.]{0,80}\bfpga\b", lower))
    if any(term in lower for term in ("zynq", "fpga soc", "fpga-soc", "processor plus fpga")) and not prohibited_fpga:
        if any(term in lower for term in (
            "camera stream", "embedded vision", "object detection", "4k60",
            "automotive serdes", "fpd-link", "mipi csi-2", "video compositor",
        )):
            return {
                "pattern": "fpga_soc",
                "exact_part": "AMD Xilinx Zynq UltraScale+ XCZU7EV-2FFVC1156I",
                "logic_voltage_v": 1.8,
                "io_voltage_v": 1.8,
                "core_voltage_v": 0.85,
                "reason": "The requested multi-camera streaming, PCIe acceleration, DDR buffering, and display pipeline require an FPGA-SoC with high-speed transceivers and processor control.",
            }
        return {
            "pattern": "fpga_soc",
            "exact_part": "AMD Xilinx Zynq-7010",
            "logic_voltage_v": 3.3,
            "io_voltage_v": 3.3,
            "core_voltage_v": 1.0,
            "reason": "Programmable logic and an embedded processor are explicitly required.",
        }
    if any(term in lower for term in ("fpga", "verilog", "vhdl", "hdl", "jesd204")) and not prohibited_fpga:
        return {
            "pattern": "fpga",
            "exact_part": "Lattice ECP5-25F",
            "logic_voltage_v": 3.3,
            "io_voltage_v": 3.3,
            "core_voltage_v": 1.1,
            "reason": "The request explicitly requires programmable logic.",
        }
    if any(term in lower for term in ("raspberry pi", "linux", "opencv", "machine vision", "camera inference", "jetson")) and not prohibited_linux:
        exact_part = (
            "NVIDIA P3767-0005 Jetson Orin Nano 8GB module on P3768 carrier board"
            if "jetson" in lower or any(term in lower for term in ("neural inference", "gpu inference", "accelerated perception"))
            else "Raspberry Pi Compute Module 4"
        )
        return {"pattern": "linux_sbc", "exact_part": exact_part, "logic_voltage_v": 3.3, "reason": "The requested high-level perception, mapping, and planning workload requires Linux-class compute."}
    if _is_high_power_foc_request(lower) or _contains_any_phrase(lower, (
        "foc", "field oriented", "field-oriented", "three phase motor",
        "three-phase motor", "motor control", "servo drive", "traction inverter",
    )):
        return {"pattern": "motor_control_mcu", "exact_part": "STMicroelectronics STM32G474RET6", "logic_voltage_v": 3.3, "reason": "A motor-control MCU provides synchronized high-resolution PWM, ADC triggering, comparators, hardware break inputs, CAN-FD, and deterministic FOC execution."}
    if _contains_any_phrase(lower, ("wifi", "wi-fi", "bluetooth", "ble", "wireless", "matter", "thread")):
        if any(term in lower for term in ("six months", "6 months", "coin cell", "ultra low power", "ultra-low-power")):
            return {"pattern": "ultra_low_power_mcu", "exact_part": "Nordic Semiconductor nRF52840-QIAA", "logic_voltage_v": 3.3, "reason": "Wireless operation and a long battery lifetime favor an ultra-low-power wireless MCU."}
        return {"pattern": "wireless_mcu", "exact_part": "Espressif ESP32-C3-WROOM-02-N4", "logic_voltage_v": 3.3, "reason": "Integrated Wi-Fi/BLE meets the networking requirement at low cost and complexity."}
    if any(term in lower for term in ("six months", "6 months", "low power", "battery-powered environmental", "battery powered environmental")):
        return {"pattern": "ultra_low_power_mcu", "exact_part": "STMicroelectronics STM32U031K8U6", "logic_voltage_v": 3.3, "reason": "The duty-cycled battery requirement favors an ultra-low-power MCU."}
    if re.search(r"\bstrain(?:[- ]?gauge)?\b", lower) and any(term in lower for term in ("gauge", "bridge", "load cell")):
        return {
            "pattern": "general_mcu",
            "exact_part": "STMicroelectronics STM32H743VIT6",
            "logic_voltage_v": 3.3,
            "reason": "A high-performance MCU provides deterministic SPI acquisition, USB high-speed device support, DMA, and enough processing headroom for synchronized precision data acquisition.",
        }
    passive_compute_excluded = (
        any(term in lower for term in (
            "purely passive", "passive circuit", "passive board", "no microcontroller",
            "without a microcontroller", "no mcu", "without an mcu",
            "analog circuit only",
        ))
        and not any(term in lower for term in ("fpga", "plc", "asic", "state machine"))
    )
    if passive_compute_excluded:
        return {"pattern": "none", "exact_part": "No programmable compute", "logic_voltage_v": 0.0, "reason": "The requested function is explicitly passive and excludes programmable compute."}
    return {"pattern": "general_mcu", "exact_part": "STMicroelectronics STM32G0B1CBT6", "logic_voltage_v": 3.3, "reason": "A general MCU is the lowest-complexity deterministic compute tier for the requested control and sensing."}


def _default_power(prompt: str, compute: Mapping[str, Any]) -> Dict[str, Any]:
    lower = prompt.lower()
    # ``logic_voltage_v`` describes digital I/O. Linux SBCs commonly use
    # 3.3 V GPIO while requiring a 5 V operating supply, so the power compiler
    # must keep those two contracts separate.
    compute_pattern = str(compute.get("pattern") or "")
    io_logic = _float(compute.get("io_voltage_v"), _float(compute.get("logic_voltage_v"), 3.3)) or 3.3
    logic = (
        5.0
        if compute_pattern == "linux_sbc"
        else (
            _float(compute.get("core_voltage_v"), 1.0)
            if compute_pattern in {"fpga", "fpga_soc"}
            else io_logic
        )
    )
    if _is_high_power_foc_request(lower):
        bus_v = _motor_bus_voltage(lower, 48.0)
        # Cell-count notation must be attached to a battery/pack context.
        # A duration such as ``100 A for 5 s`` is not a 5S battery. Prefer
        # ``13-series lithium`` / ``13S pack`` and otherwise describe the
        # source by its authoritative nominal voltage.
        cell_count = _battery_series_cell_count(lower)
        source_name = (
            f"{cell_count}S {_battery_chemistry_label(lower)} traction battery, nominal {bus_v:g} V"
            if cell_count
            else f"Nominal {bus_v:g} V traction battery"
        )
        return {
            "pattern": "battery_regulated",
            "input_voltage_v": bus_v,
            "input_is_ac": False,
            "logic_rail_v": logic,
            "sensor_rail_v": 5.0,
            "exact_source": source_name,
            "exact_converter": "Automotive 48 V to 12 V gate-drive supply plus qualified 5 V and 3.3 V control regulators",
        }
    if compute_pattern in {"fpga", "fpga_soc"} and any(term in lower for term in (
        "camera stream", "embedded vision", "object detection", "4k60", "automotive serdes",
        "fpd-link", "mipi csi-2", "external ai accelerator", "pcie accelerator", "jesd204",
    )):
        return {
            "pattern": "external_dc_buck",
            "input_voltage_v": 12.0,
            "input_is_ac": False,
            "logic_rail_v": logic,
            "sensor_rail_v": 3.3,
            "exact_source": "External regulated 12 V DC supply sized for FPGA-SoC, DDR, camera deserializers, display PHY, and AI accelerator peak power",
            "exact_converter": "Production multi-rail FPGA power tree with sequenced core, auxiliary, transceiver, DDR, 3.3 V, and accelerator rails",
        }
    if re.search(r"\b24\s*v?\s*ac\b|\b24\s*vac\b", lower):
        return {
            "pattern": "external_24vac_bridge_buck",
            "input_voltage_v": 24.0,
            "input_is_ac": True,
            "logic_rail_v": logic,
            "sensor_rail_v": 5.0 if re.search(r"\b5\s*v\b", lower) else logic,
            "exact_source": "External safety-listed 24 VAC Class 2 transformer",
            "exact_converter": "Diodes Incorporated DF04M bridge + Texas Instruments LM5164DDAR buck + TLV75533PDBVR LDO",
        }
    if any(term in lower for term in ("usb-c", "usb c", "usb powered", "5 v usb", "5v usb")):
        return {
            "pattern": "usb_5v",
            "input_voltage_v": 5.0,
            "input_is_ac": False,
            "logic_rail_v": logic,
            "sensor_rail_v": 5.0,
            "exact_source": "USB-C 5 V source",
            "exact_converter": "Texas Instruments TPS62162DSGR 3.3 V buck",
        }
    if any(term in lower for term in ("battery", "lipo", "li-ion", "lifepo4", "coin cell")):
        # Require the cell count to be expressed as a pack/cell designation.
        # ``5 s`` in "100 A for 5 seconds" is not a 5S battery.
        cells = _battery_series_cell_count(lower) or 1
        nominal = _battery_nominal_cell_voltage(lower) * cells
        auxiliary_5v = any(term in lower for term in (
            "analog video", "fpv", "expresslrs", "elrs", "video transmitter", "vtx", "5 v", "5v",
        ))
        fpv_4s = bool(
            cells == 4
            and re.search(r"\b(?:fpv|quadcopter|quadrotor|drone|5[- ]?inch)\b", lower)
            and re.search(r"\b(?:lipo|li[- ]?poly|lithium polymer)\b", lower)
        )
        # Keep the operating-source contract capability-first.  A known FPV
        # pack remains available as a reference shortcut, but architecture does
        # not make that commercial product mandatory.
        exact_source = (
            f"{cells}S {_battery_chemistry_label(lower)} rechargeable battery pack"
            + (" with integrated protection/BMS" if any(term in lower for term in (
                "protected battery", "battery protection", "integrated bms", "with bms", "protection circuit", "pcm"
            )) else "")
        )
        source_preferred_candidates = ([{
            "candidate_id": "operating_source_reference_cnhl_2001004bk",
            "label": "CNHL Black Series 2000mAh 14.8V 4S 100C LiPo Battery 2001004BK",
            "rationale": "deterministic_reference_baseline",
            "locked": False,
            "identity": {
                "manufacturer": "CNHL",
                "identity_mode": "MANUFACTURER_PRODUCT_NUMBER",
                "manufacturer_product_number": "2001004BK",
                "identity_binding_status": "UNANCHORED",
                "identity_authority": "MODEL_GENERATED_PROPOSAL",
                "display_name": "CNHL Black Series 2000mAh 14.8V 4S 100C LiPo Battery 2001004BK",
            },
        }] if fpv_4s else [])
        source_hard_constraints = [
            _constraint_record("operating_source", "series_cells", cells, "EQ"),
            _constraint_record("operating_source", "chemistry", _battery_chemistry_label(lower), "EQ"),
        ]
        return {
            "pattern": "battery_regulated",
            "input_voltage_v": nominal,
            "input_is_ac": False,
            "logic_rail_v": logic,
            "sensor_rail_v": 5.0 if auxiliary_5v else logic,
            "exact_source": exact_source,
            "source_selection_policy": "PREFERRED_WITH_FALLBACK" if source_preferred_candidates else "REQUIREMENT_ONLY",
            "source_preferred_candidates": source_preferred_candidates,
            "source_hard_constraints": source_hard_constraints,
            "exact_converter": "Texas Instruments TPS63900DSKR buck-boost regulator" if cells == 1 else "Texas Instruments TPS62133RGTR buck regulator",
        }
    dc = _extract_voltage(lower, 0.0, ac=False)
    if dc or any(term in lower for term in ("12 v", "12v", "24 vdc", "24vdc")):
        dc = dc or (24.0 if "24" in lower else 12.0)
        return {
            "pattern": "external_dc_buck",
            "input_voltage_v": dc,
            "input_is_ac": False,
            "logic_rail_v": logic,
            "sensor_rail_v": 5.0 if dc > 5 else logic,
            "exact_source": f"External regulated {dc:g} V DC supply",
            "exact_converter": "Texas Instruments LM5164DDAR buck regulator" if dc > 18 else "Texas Instruments TPS62133RGTR buck regulator",
        }
    if compute.get("pattern") == "none":
        return {
            "pattern": "passive_or_external",
            "input_voltage_v": 0.0,
            "input_is_ac": False,
            "logic_rail_v": 0.0,
            "sensor_rail_v": 0.0,
            "exact_source": "External source defined by the connected system",
            "exact_converter": "None",
        }
    return {
        "pattern": "usb_5v",
        "input_voltage_v": 5.0,
        "input_is_ac": False,
        "logic_rail_v": logic,
        "sensor_rail_v": 3.3 if compute_pattern in {"fpga", "fpga_soc"} else logic,
        "exact_source": "USB-C 5 V source",
        "exact_converter": "Texas Instruments TPS62162DSGR 3.3 V buck",
    }


def _append_block(blocks: List[Dict[str, Any]], **kwargs: Any) -> None:
    block_id = _token(kwargs.get("id") or kwargs.get("label"), f"block_{len(blocks)+1}")
    if any(item.get("id") == block_id for item in blocks):
        return
    block = {
        "id": block_id,
        "pattern": kwargs.get("pattern") or "generic_powered_peripheral",
        "label": kwargs.get("label") or block_id.replace("_", " ").title(),
        "quantity": _positive_int(kwargs.get("quantity"), 1),
        "channel_count": _positive_int(
            kwargs.get("channel_count"),
            _positive_int(kwargs.get("quantity"), 1),
        ),
        # ``exact_part`` is a physical identity, not a search/specification field.
        # Preserve an explicitly empty identity so downstream Electrical
        # Realization can perform product selection from ``part_search_query``.
        "exact_part": (
            str(kwargs.get("exact_part") or "")
            if "exact_part" in kwargs
            else str(kwargs.get("label") or "Specification-controlled component")
        ),
        "part_search_query": str(kwargs.get("part_search_query") or ""),
        "supply_voltage_v": _float(kwargs.get("supply_voltage_v"), 0.0),
        "logic_voltage_v": _float(kwargs.get("logic_voltage_v"), 0.0),
        "protocol": str(kwargs.get("protocol") or "").lower(),
        "external": bool(kwargs.get("external")),
        "reason": kwargs.get("reason") or "Required by the user-authored functional scope.",
        "satisfies_requirement_ids": list(dict.fromkeys(str(value) for value in kwargs.get("satisfies_requirement_ids", []) if str(value or "").strip())),
        "satisfies_obligation_ids": list(dict.fromkeys(str(value) for value in kwargs.get("satisfies_obligation_ids", []) if str(value or "").strip())),
        "decision_slot_id": str(kwargs.get("decision_slot_id") or ""),
        "taxonomy": str(kwargs.get("taxonomy") or kwargs.get("component_class") or kwargs.get("pattern") or "hardware_component"),
        "selection_policy": kwargs.get("selection_policy") or "",
        "hard_constraints": deepcopy(kwargs.get("hard_constraints") or []),
        "soft_constraints": deepcopy(kwargs.get("soft_constraints") or []),
        "required_proof": deepcopy(kwargs.get("required_proof") or []),
        "preferred_candidates": deepcopy(kwargs.get("preferred_candidates") or []),
    }
    blocks.append(_default_block_requirement_fields(block))


_TRACE_STOPWORDS = {
    "about", "after", "also", "and", "architecture", "build", "component",
    "control", "define", "design", "device", "for", "from", "hardware",
    "include", "into", "must", "need", "provide", "required", "requires",
    "should", "system", "that", "the", "this", "through", "using", "with",
}


def _trace_tokens(value: Any) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", _text(value).lower())
        if len(token) > 2 and token not in _TRACE_STOPWORDS and not token.isdigit()
    }


def _planning_trace_records(planning_contract: Optional[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    contract = planning_contract if isinstance(planning_contract, Mapping) else {}
    records: List[Dict[str, Any]] = []
    collections = (
        ("requirements", "requirement"),
        ("explicit_requirements", "requirement"),
        ("derived_obligations", "obligation"),
        ("verification_obligations", "verification"),
        ("architecture_decision_slots", "decision_slot"),
    )
    seen: set[str] = set()
    for collection, kind in collections:
        for item in contract.get(collection) or []:
            if not isinstance(item, Mapping) or not item.get("id"):
                continue
            identifier = str(item.get("id"))
            if identifier in seen:
                continue
            seen.add(identifier)
            text = _text(
                item.get("statement"), item.get("description"), item.get("requirement"),
                item.get("name"), item.get("label"), item.get("capability_id"),
                item.get("reason"), identifier,
            )
            records.append({"id": identifier, "kind": kind, "text": text, "tokens": _trace_tokens(text)})
    return records


def _matching_trace_ids(value: Any, planning_contract: Optional[Mapping[str, Any]]) -> Tuple[List[str], List[str], str]:
    tokens = _trace_tokens(value)
    ranked = []
    for record in _planning_trace_records(planning_contract):
        overlap = tokens & set(record.get("tokens") or set())
        if not overlap:
            continue
        ranked.append((len(overlap), record))
    ranked.sort(key=lambda pair: (-pair[0], str(pair[1].get("id"))))
    requirements = [record["id"] for _score, record in ranked if record["kind"] == "requirement"][:6]
    obligations = [record["id"] for _score, record in ranked if record["kind"] == "obligation"][:6]
    slot = next((record["id"] for _score, record in ranked if record["kind"] == "decision_slot"), "")
    return requirements, obligations, slot


def _planning_contract_text(planning_contract: Optional[Mapping[str, Any]]) -> str:
    """Return searchable intent text without making prose the authority.

    Pattern recognition uses this text only to discover which compiler
    capability is needed.  The IDs retained on the resulting blocks and
    decisions remain the acceptance authority.
    """
    contract = planning_contract if isinstance(planning_contract, Mapping) else {}
    values: List[str] = []
    for key in (
        "explicit_requirements", "requirements", "derived_obligations",
        "constraints", "prohibitions", "preferences", "assumptions",
        "architecture_decision_slots", "required_domain_roles",
    ):
        for item in contract.get(key) or []:
            if isinstance(item, Mapping):
                values.append(_text(
                    item.get("id"), item.get("statement"), item.get("description"),
                    item.get("requirement"), item.get("name"), item.get("label"),
                    item.get("capability_id"), item.get("reason"), item.get("value"),
                    item.get("allowed_options"), item.get("selected_option"),
                ))
            else:
                values.append(str(item or ""))
    return " ".join(values)


def _distributed_robot_capabilities(
    prompt: str,
    compute: Mapping[str, Any],
    planning_contract: Optional[Mapping[str, Any]],
) -> bool:
    """Recognize a compound robot by capabilities, never by a product name."""
    if str(compute.get("pattern") or "") != "linux_sbc":
        return False
    text = _text(_authoritative_prompt(prompt), _planning_contract_text(planning_contract)).lower()
    has_motor_actuation = bool(
        re.search(r"\b(?:motor|wheel|drive|actuator)s?\b", text)
        and re.search(r"\b(?:independent|closed[- ]loop|encoder|stable|real[- ]time|feedback|h[- ]?bridge|crash)\b", text)
    )
    has_realtime_boundary = bool(
        re.search(r"\b(?:mcu|microcontroller|real[- ]time controller|local feedback|linux (?:crash|failure)|host (?:crash|failure))\b", text)
        or ("continue stable" in text and "linux" in text)
    )
    return has_motor_actuation and has_realtime_boundary


def _selected_interprocessor_transport(
    prompt: str,
    planning_contract: Optional[Mapping[str, Any]],
) -> Tuple[str, str]:
    """Resolve a typed transport decision, defaulting to direct USB CDC."""
    contract = planning_contract if isinstance(planning_contract, Mapping) else {}
    slot_id = ""
    selected = ""
    records: List[Mapping[str, Any]] = []
    for key in ("selected_decisions", "architecture_decisions"):
        records.extend(item for item in contract.get(key) or [] if isinstance(item, Mapping))
    records.extend(
        item for item in contract.get("architecture_decision_slots") or []
        if isinstance(item, Mapping)
    )
    for item in records:
        descriptor = _text(item.get("id"), item.get("decision_slot_id"), item.get("capability_id"), item.get("description")).lower()
        if not any(term in descriptor for term in ("transport", "processor_to_mcu", "interprocessor", "sbc_to_mcu")):
            continue
        slot_id = str(item.get("decision_slot_id") or item.get("id") or slot_id)
        candidate = _token(
            item.get("selected_option") or item.get("selection") or item.get("value"),
            "",
        )
        if candidate:
            selected = candidate
            break
    authoritative = _authoritative_prompt(prompt).lower()
    # An explicit user choice overrides the safe unconstrained default.  A
    # derived obligation mentioning CAN only as an allowed option does not.
    explicit_can = bool(re.search(
        r"\b(?:use|select|require|over|via|with)\s+(?:an?\s+)?can(?:[- ]?fd)?\b|"
        r"\bcan(?:[- ]?fd)?\s+(?:bus|transport|link|interface)\b",
        authoritative,
    ))
    if explicit_can:
        selected = "can_fd" if re.search(r"\bcan[- ]?fd\b", authoritative) else "can"
    aliases = {
        "usb": "usb_cdc", "usb2": "usb_cdc", "usb_cdc_acm": "usb_cdc",
        "serial_usb": "usb_cdc", "canbus": "can", "can_fd": "can_fd",
    }
    selected = aliases.get(selected, selected)
    # Preserve an explicit authoritative option even when the compiler cannot
    # instantiate it.  The semantic gate will then fail with an unsupported
    # transport decision instead of silently substituting USB.
    if not selected:
        selected = "usb_cdc"
    return selected, slot_id


def _attach_compiler_decisions(
    selection: MutableMapping[str, Any],
    planning_contract: Optional[Mapping[str, Any]],
) -> None:
    contract = planning_contract if isinstance(planning_contract, Mapping) else {}
    authoritative: List[Dict[str, Any]] = [
        deepcopy(dict(item))
        for key in ("selected_decisions", "architecture_decisions")
        for item in contract.get(key) or []
        if isinstance(item, Mapping) and item.get("id")
    ]
    used_authoritative_ids: set[str] = set()
    decisions: List[Dict[str, Any]] = []
    for block in selection.get("blocks") or []:
        if not isinstance(block, MutableMapping):
            continue
        requirement_ids, obligation_ids, slot_id = _matching_trace_ids(
            _text(block.get("id"), block.get("label"), block.get("reason"), block.get("protocol"), block.get("pattern")),
            planning_contract,
        )
        if not block.get("satisfies_requirement_ids"):
            block["satisfies_requirement_ids"] = requirement_ids
        if not block.get("satisfies_obligation_ids"):
            block["satisfies_obligation_ids"] = obligation_ids
        if not block.get("decision_slot_id"):
            block["decision_slot_id"] = slot_id
        authoritative_decision = next((
            item for item in authoritative
            if str(item.get("id") or "") == str(block.get("selected_decision_id") or "")
            or (
                str(block.get("decision_slot_id") or "")
                and str(item.get("decision_slot_id") or item.get("slot_id") or "") == str(block.get("decision_slot_id") or "")
            )
        ), None)
        decision_id = str((authoritative_decision or {}).get("id") or f"decision_{_token(block.get('id'), 'block')}")
        decision = {
            **deepcopy(authoritative_decision or {}),
            "id": decision_id,
            "decision_type": str((authoritative_decision or {}).get("decision_type") or "derived_design_decision"),
            "decision_slot_id": str((authoritative_decision or {}).get("decision_slot_id") or block.get("decision_slot_id") or ""),
            "selected_option": str((authoritative_decision or {}).get("selected_option") or block.get("protocol") or block.get("pattern") or ""),
            "selected_pattern": str(block.get("pattern") or (authoritative_decision or {}).get("selected_pattern") or ""),
            "origin": str((authoritative_decision or {}).get("origin") or "architecture_pattern_selection"),
            "rationale": str((authoritative_decision or {}).get("rationale") or block.get("reason") or ""),
            "satisfies_requirement_ids": list(dict.fromkeys([
                *[str(value) for value in (authoritative_decision or {}).get("satisfies_requirement_ids") or []],
                *[str(value) for value in block.get("satisfies_requirement_ids") or []],
            ])),
            "satisfies_obligation_ids": list(dict.fromkeys([
                *[str(value) for value in (authoritative_decision or {}).get("satisfies_obligation_ids") or []],
                *[str(value) for value in block.get("satisfies_obligation_ids") or []],
            ])),
            "evidence": list((authoritative_decision or {}).get("evidence") or []),
            "confidence": _float((authoritative_decision or {}).get("confidence"), 0.9),
        }
        decisions.append(decision)
        if authoritative_decision:
            used_authoritative_ids.add(decision_id)
        block["selected_decision_id"] = decision_id
    for key in ("compute", "power"):
        record = selection.get(key) if isinstance(selection.get(key), Mapping) else {}
        requirement_ids, obligation_ids, slot_id = _matching_trace_ids(
            _text(key, record.get("pattern"), record.get("exact_part"), record.get("reason")),
            planning_contract,
        )
        decisions.append({
            "id": f"decision_{key}",
            "decision_type": "derived_design_decision",
            "decision_slot_id": slot_id,
            "selected_option": str(record.get("pattern") or ""),
            "origin": "architecture_pattern_selection",
            "rationale": str(record.get("reason") or f"Selected the compiler-supported {key} pattern."),
            "satisfies_requirement_ids": requirement_ids,
            "satisfies_obligation_ids": obligation_ids,
            "evidence": [],
            "confidence": 0.9,
        })
    decisions.extend(
        item for item in authoritative
        if str(item.get("id") or "") not in used_authoritative_ids
    )
    deduped: Dict[str, Dict[str, Any]] = {}
    for item in decisions:
        identifier = str(item.get("id") or f"decision_{len(deduped) + 1}")
        if identifier in deduped:
            deduped[identifier] = {**deduped[identifier], **item}
        else:
            deduped[identifier] = item
    selection["selected_decisions"] = list(deduped.values())


def deterministic_pattern_selection(prompt: str, planning_contract: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    authoritative = _authoritative_prompt(prompt)
    lower = authoritative.lower()
    compute = _default_compute(authoritative)
    power = _default_power(authoritative, compute)
    blocks: List[Dict[str, Any]] = []
    motor_control_request = _is_high_power_foc_request(lower)
    compound_robot = _distributed_robot_capabilities(authoritative, compute, planning_contract)
    if compound_robot:
        motor_bus_v = _motor_bus_voltage(lower, 24.0)
        # A compound mobile platform needs an energy rail with useful motor
        # headroom.  Preserve an explicit source voltage; otherwise select a
        # conservative 24 V protected battery baseline instead of treating the
        # first occurrence of the word "battery" as a one-cell pack.
        if _float(power.get("input_voltage_v"), 0.0) < 8.0:
            power.update({
                "pattern": "battery_regulated",
                "input_voltage_v": motor_bus_v,
                "input_is_ac": False,
                "logic_rail_v": 5.0,
                "sensor_rail_v": 5.0,
                "exact_source": "Bioenno Power BLF-2412A 24 V LiFePO4 battery pack",
                "exact_converter": "Texas Instruments LM5146-Q1 5 V synchronous buck reference stage",
            })

    # High-power FOC motor-controller contract. This branch deliberately
    # precedes generic DC/brushed-motor detection: ``brushless`` contains the
    # characters ``brush`` and a motor controller is not a bank of rover motors.
    if motor_control_request:
        bus_v = _motor_bus_voltage(lower, 48.0)
        _append_block(
            blocks, id="precharge", pattern="precharge_contactor",
            label=f"{bus_v:g} V main contactor and controlled precharge path", quantity=1,
            exact_part="TE Connectivity EV200-class contactor + pulse-rated precharge resistor + monitored auxiliary contact",
            supply_voltage_v=bus_v, protocol="power_path", reason="Limits DC-link inrush and provides a commanded high-current isolation point.",
        )
        _append_block(
            blocks, id="inverter", pattern="three_phase_inverter",
            label="Three-phase 100 V MOSFET traction inverter", quantity=1,
            exact_part="6x Infineon IPT015N10N5 100 V MOSFETs + 3x TI UCC27211A half-bridge gate drivers",
            supply_voltage_v=bus_v, protocol="three_phase", reason="Converts the protected DC bus into controlled three-phase power for sensored FOC.",
        )
        _append_block(
            blocks, id="phase_current", pattern="phase_current_monitor_bank",
            label="Three phase-current sensing channels", quantity=3,
            exact_part="3x shunt + TI INA240A2-Q1 bidirectional current-sense amplifiers",
            supply_voltage_v=5.0, protocol="three_phase_current", reason="Provides synchronized phase-current feedback and an independent fast-overcurrent trip path.",
        )
        _append_block(
            blocks, id="bus_voltage", pattern="dc_bus_voltage_monitor",
            label="DC-bus voltage monitor and hardware overvoltage comparator", quantity=1,
            exact_part="Automotive divider/filter network + TI TLV3201-Q1 comparator",
            supply_voltage_v=3.3, protocol="analog", reason="Measures the DC bus and independently detects regeneration-driven overvoltage.",
        )
        _append_block(
            blocks, id="bus_current", pattern="dc_bus_current_monitor",
            label="Isolated DC-link current monitor", quantity=1,
            exact_part="Isolated Hall current sensor rated for 100 A peak",
            supply_voltage_v=5.0, protocol="analog", reason="Enforces battery/BMS current limits and provides an independent energy-path plausibility channel.",
        )
        _append_block(
            blocks, id="motor_bank", pattern="three_phase_motor_load",
            label=f"{bus_v:g} V BLDC/PMSM motor", quantity=1,
            exact_part="External application-rated three-phase BLDC/PMSM motor with 120-degree Hall sensors",
            supply_voltage_v=bus_v, protocol="three_phase", external=True, reason="Represents the controlled three-phase traction load.",
        )
        _append_block(
            blocks, id="rotor_hall", pattern="rotor_hall_input",
            label="Three-channel Hall rotor-position interface", quantity=3,
            exact_part="Protected 5 V Hall excitation + Schmitt conditioning and 3.3 V level translation",
            supply_voltage_v=5.0, protocol="gpio", external=False, reason="Provides deterministic startup and low-speed rotor-sector feedback.",
        )
        _append_block(
            blocks, id="temperature_monitor", pattern="temperature_monitor_bank",
            label="Power-stage, baseplate, and motor temperature monitoring", quantity=3,
            exact_part="Automotive NTC inputs + comparator/ADC conditioning",
            supply_voltage_v=3.3, protocol="analog", reason="Provides staged thermal derating and an independent overtemperature trip.",
        )
        _append_block(
            blocks, id="brake_chopper", pattern="brake_chopper",
            label="Hardware-assisted regenerative brake chopper", quantity=1,
            exact_part="100 V low-RDS(on) MOSFET chopper + isolated gate driver + external resistor connector",
            supply_voltage_v=bus_v, protocol="pwm", reason="Absorbs regenerative energy when the battery cannot accept the commanded charge current.",
        )
        _append_block(
            blocks, id="emergency_shutdown", pattern="emergency_shutdown_input",
            label="Hardwired emergency-shutdown and interlock input", quantity=1,
            exact_part="Dual-path protected interlock input with hardware fault latch",
            supply_voltage_v=3.3, protocol="safety", external=False, reason="Disables gate drive independently of normal FOC firmware and CAN commands.",
        )
        _append_block(
            blocks, id="can_interface", pattern="can_device",
            label="Isolated protected CAN interface", quantity=1,
            exact_part="Texas Instruments ISOW1044DFMR isolated CAN transceiver",
            supply_voltage_v=3.3, protocol="can", reason="Carries torque commands, BMS limits, telemetry, and diagnostics across a protected galvanic boundary.",
        )
        _append_block(
            blocks, id="fault_storage", pattern="local_storage_spi",
            label="Nonvolatile calibration and fault-log storage", quantity=1,
            exact_part="Infineon FM25V10-GTR ferroelectric RAM",
            supply_voltage_v=3.3, protocol="spi", reason="Retains calibration, phase/Hall mapping, operating limits, and latched fault records.",
        )
        _append_block(
            blocks, id="cooling_baseplate", pattern="cooling_baseplate",
            label="IP65 aluminum baseplate enclosure and high-current bus structure", quantity=1,
            exact_part="Application-specific aluminum baseplate, isolated TIM, heavy-copper PCB and laminated/busbar conductors",
            supply_voltage_v=0.0, protocol="mechanical", reason="Provides the required thermal path, current path, cable retention, sealing, and vibration support.",
        )
    # Special but broadly reusable field-control pattern. This is selected from
    # explicit electrical requirements, not from a project-name-only template.
    elif compound_robot:
        motor_qty = _quantity_near(
            lower,
            r"(?:(?:dc|brushed|wheel)(?:[-\s]+(?:gear|drive))?[-\s]+)?motors?",
            4,
        )
        encoder_qty = _quantity_near(lower, r"(?:wheel\s+)?encoders?", motor_qty)
        camera_qty = _quantity_near(lower, r"(?:high[- ]bandwidth\s+)?cameras?", 2)
        # Resolution and link-rate numbers are never camera instance counts.
        camera_qty = camera_qty if 1 <= camera_qty <= 8 else 2
        transport, transport_slot = _selected_interprocessor_transport(authoritative, planning_contract)
        motor_v = _float(power.get("input_voltage_v"), 24.0) or 24.0
        _append_block(
            blocks, id="realtime_mcu", pattern="realtime_mcu",
            label="Independent real-time motor-control MCU", quantity=1,
            exact_part="STMicroelectronics STM32G474RET6",
            supply_voltage_v=3.3, protocol="realtime_control",
            reason="Owns deterministic motor loops, quadrature capture, command freshness, heartbeat timeout, and safe-state behavior independently of Linux availability.",
        )
        _append_block(
            blocks, id="perception_cameras", pattern="high_bandwidth_camera_bank",
            label=f"{camera_qty} supported high-bandwidth perception cameras", quantity=camera_qty,
            exact_part="Teledyne FLIR BFS-U3-16S2C-CS Blackfly S USB3 camera",
            supply_voltage_v=5.0, protocol="usb3",
            reason="Provides independent high-bandwidth image streams for Linux perception, localization, mapping, and navigation.",
        )
        _append_block(
            blocks, id="interprocessor_transport", pattern="interprocessor_transport",
            label=f"Bidirectional SBC-to-MCU {transport.replace('_', ' ').upper()} transport",
            quantity=1,
            exact_part=(
                "Molex 687840001 USB 2.0 cable assembly using the MCU native USB CDC peripheral"
                if transport == "usb_cdc"
                else "FTDI FT2232HL USB bridge + Microchip MCP2518FD-H/QBB CAN-FD controller assembly"
            ),
            supply_voltage_v=5.0, protocol=transport,
            decision_slot_id=transport_slot,
            reason="Implements the required processor-to-MCU command/status capability with heartbeat, sequence, integrity checking, command freshness, timeout, and deterministic failure behavior.",
        )
        _append_block(
            blocks, id="motor_driver_bank", pattern="robot_motor_driver_bank",
            label=f"{motor_qty} independent brushed-motor driver channels", quantity=motor_qty,
            exact_part="Texas Instruments DRV8876PWPR protected H-bridge",
            supply_voltage_v=motor_v, protocol="pwm_direction_enable",
            reason="Provides one independently commanded, current-limited reversible power channel for each motor.",
        )
        _append_block(
            blocks, id="motor_bank", pattern="dc_motor_load_bank",
            label=f"{motor_qty} independently driven brushed DC gearmotors", quantity=motor_qty,
            exact_part="maxon RE 35 24 V motor 273752 + GP 32 C gearhead 166161",
            supply_voltage_v=motor_v, protocol="hbridge_output",
            reason="Provides the requested independent wheel/actuator motion channels.",
        )
        _append_block(
            blocks, id="quadrature_encoder_bank", pattern="quadrature_encoder_bank",
            label=f"{encoder_qty} independent quadrature encoder feedback channels", quantity=encoder_qty,
            exact_part="Broadcom HEDS-5540#A06 incremental quadrature encoder",
            supply_voltage_v=3.3, protocol="quadrature",
            reason="Closes each real-time motor loop with MCU timer/capture ownership, channel identity, direction, velocity, and fault detection.",
        )
        _append_block(
            blocks, id="emergency_stop_chain", pattern="emergency_stop_chain",
            label="Hardwired normally-closed emergency-stop chain", quantity=1,
            exact_part="Dual-contact latching normally-closed emergency-stop switch",
            supply_voltage_v=3.3, protocol="safety",
            external=True,
            reason="Removes motor-driver enable in hardware while providing a separate MCU status monitor; motion safety does not depend on Linux or MCU software.",
        )
        _append_block(
            blocks, id="compute_cooling", pattern="active_compute_cooling",
            label="Linux compute heatsink, controlled fan, and thermal monitor", quantity=1,
            exact_part="NVIDIA P3761 Jetson Orin Nano active heatsink/fan reference assembly",
            supply_voltage_v=5.0, protocol="thermal",
            reason="Maintains sustained perception performance and provides measured throttling and overtemperature behavior.",
        )
        _append_block(
            blocks, id="robot_software_services", pattern="software_services",
            label="Perception, mapping, planning, navigation, update, and failsafe services", quantity=1,
            exact_part="Versioned Linux and MCU software deployment",
            supply_voltage_v=0.0, protocol="software",
            reason="Assigns high-level autonomy to Linux and hard-real-time motor control, timeout, startup-disabled, and safe-stop behavior to the MCU.",
        )
    elif re.search(r"\b24\s*v?\s*ac\b|\b24\s*vac\b", lower) and any(term in lower for term in ("zone", "solenoid", "valve", "irrigation")):
        zones = _quantity_near(lower, r"(?:irrigation\s+)?zones?|(?:solenoid\s+)?valves?", 8)
        _append_block(
            blocks, id="zone_output_bank", pattern="opto_triac_ac_output_bank",
            label=f"{zones}-channel optoisolated 24 VAC zone output bank", quantity=zones,
            exact_part="onsemi MOC3063M optotriac + STMicroelectronics BTA08-600CWRG triac",
            supply_voltage_v=24.0, protocol="gpio", reason="Provides independent, fail-off switching of inductive 24 VAC field loads.",
        )
        _append_block(
            blocks, id="zone_valve_bank", pattern="generic_powered_peripheral",
            label=f"{zones} external 24 VAC irrigation solenoid valves", quantity=zones,
            exact_part="External 24 VAC irrigation valve solenoids", supply_voltage_v=24.0,
            protocol="switched_ac", external=True, reason="Represents the required field loads and their shared common return.",
        )
        _append_block(
            blocks, id="field_current_monitor", pattern="ac_current_monitor",
            label="Shared 24 VAC load current monitor", quantity=1,
            exact_part="Allegro MicroSystems ACS724LLCTR-05AB-T", supply_voltage_v=5.0,
            protocol="analog", reason="Supports open-load, abnormal-load, and overcurrent diagnostics for the active zone.",
        )
    elif (
        not re.search(r"\b(?:brushless|bldc|pmsm)\b", lower)
        and re.search(r"\b(?:dc|brushed|wheel)(?:[-\s]+(?:gear|drive))?[-\s]+motors?\b|\bmotors?\b[^.;,]{0,48}\b(?:h[- ]?bridge|brushed)\b", lower)
    ):
        qty = _quantity_near(lower, r"(?:(?:dc|brushed|wheel)(?:[-\s]+(?:gear|drive))?[-\s]+)?motors?", 2 if any(term in lower for term in ("robot", "rover")) else 1)
        motor_v = power["input_voltage_v"] if power["input_voltage_v"] > 0 else 6.0
        _append_block(blocks, id="motor_driver", pattern="dc_motor_hbridge", label=f"{qty}-channel brushed motor driver", quantity=qty, exact_part="Texas Instruments DRV8876PWPR", supply_voltage_v=motor_v, protocol="pwm", reason="Provides reversible current-controlled motor drive.")
        _append_block(blocks, id="motor_bank", pattern="generic_powered_peripheral", label=f"{qty} brushed DC motors", quantity=qty, exact_part="Pololu 4840 25D 6 V 47:1 metal gearmotor", supply_voltage_v=motor_v, protocol="hbridge_output", external=False, reason="Required mechanical actuators using a concrete baseline for torque, current, and mounting validation.")
    elif _contains_any_phrase(lower, ("brushless motor", "bldc motor", "quadcopter", "fpv drone", "drone")):
        qty = _quantity_near(lower, r"(?:brushless\s+)?motors?", 4)
        motor_bus_v = max(power["input_voltage_v"], 7.4)
        fpv_four_s_4in1 = bool(qty == 4 and motor_bus_v <= 16.8)
        esc_exact_part = (
            "Hobbywing XRotor Micro 60A 4in1 BLHeli_32 DShot1200 30902063"
            if fpv_four_s_4in1 else ""
        )
        _append_block(
            blocks,
            id="esc",
            pattern="brushless_motor_esc",
            label=f"{qty}-channel 4-in-1 electronic speed controller" if qty == 4 else f"{qty}-channel electronic speed controller",
            quantity=1,
            channel_count=qty,
            exact_part=esc_exact_part,
            part_search_query=(
                "" if esc_exact_part else (
                    "BLHeli_32-compatible 4-in-1 ESC rated for the selected battery and motor current"
                    if qty == 4
                    else "BLHeli_32-compatible ESC rated for the selected battery and motor current"
                )
            ),
            supply_voltage_v=motor_bus_v,
            logic_voltage_v=3.3,
            protocol="dshot",
            hard_constraints=[
                _constraint_record("esc", "supply_voltage_v", motor_bus_v, "EQ"),
                _constraint_record("esc", "min_channels", qty, "GTE"),
                _constraint_record("esc", "protocol_compatibility", "dshot", "COMPATIBLE_WITH"),
                _constraint_record("esc", "firmware_compatibility", "blheli", "COMPATIBLE_WITH"),
            ],
            preferred_candidates=([{
                "candidate_id": "esc_reference_hobbywing_30902063",
                "label": esc_exact_part,
                "rationale": "deterministic_reference_baseline",
                "locked": False,
                "identity": {
                    "manufacturer": "Hobbywing",
                    "identity_mode": "MANUFACTURER_PRODUCT_NUMBER",
                    "manufacturer_product_number": "30902063",
                    "identity_binding_status": "UNANCHORED",
                    "identity_authority": "MODEL_GENERATED_PROPOSAL",
                    "display_name": esc_exact_part,
                },
            }] if esc_exact_part else []),
            reason="Drives the brushless propulsion motors using one physical multi-channel power stage where applicable.",
        )
        # T-MOTOR's V2207 V2 electrical table rates 2550KV for 4S, while the
        # 1750KV/1950KV variants are 5-6S.  Keep the deterministic baseline
        # electrically consistent with the selected battery bus instead of
        # hard-coding a 6S motor into a 4S architecture.
        motor_variant = "2550KV" if motor_bus_v <= 16.8 else "1750KV"
        _append_block(
            blocks,
            id="motor_bank",
            pattern="generic_powered_peripheral",
            label=f"{qty} brushless motors",
            quantity=qty,
            channel_count=qty,
            exact_part=f"T-Motor V2207V2-{motor_variant} brushless motor",
            supply_voltage_v=motor_bus_v,
            protocol="three_phase",
            hard_constraints=[
                _constraint_record("motor_bank", "supply_voltage_v", motor_bus_v, "EQ"),
                _constraint_record("motor_bank", "motor_type", "brushless", "EQ"),
                _constraint_record("motor_bank", "motor_kv_min", 2300 if motor_variant == "2550KV" else 1600, "GTE"),
                _constraint_record("motor_bank", "motor_kv_max", 2700 if motor_variant == "2550KV" else 2100, "LTE"),
            ],
            soft_constraints=[{
                "constraint_id": "motor_bank_stator_class",
                "field": "stator_class",
                "preference": "2207",
                "weight": 0.5,
                "source_path": "reference_architecture",
            }],
            required_proof=[
                _proof_record("motor_bank", "exact_product_identity"),
                _proof_record("motor_bank", "battery_voltage_compatibility"),
                _proof_record("motor_bank", "motor_kv_rating"),
                _proof_record("motor_bank", "peak_current_rating"),
            ],
            preferred_candidates=[{
                "candidate_id": f"motor_bank_reference_v2207v2_{motor_variant.lower()}",
                "label": f"T-Motor V2207 V2 {motor_variant}",
                "rationale": "deterministic_reference_baseline",
                "locked": False,
                "identity": {
                    "manufacturer": "T-MOTOR",
                    "identity_mode": "FAMILY_VARIANT",
                    "product_family": "V2207 V2",
                    "variant_attributes": {"kv": int(motor_variant.replace("KV", ""))},
                    "identity_binding_status": "UNANCHORED",
                    "identity_authority": "MODEL_GENERATED_PROPOSAL",
                    "display_name": f"T-Motor V2207 V2 {motor_variant}",
                },
            }],
            reason="Provides propulsion using a reference candidate plus fallback propulsion constraints for thrust, current, and thermal validation.",
        )
    elif "pump" in lower and any(term in lower for term in ("dc pump", "12 v", "12v", "mosfet", "switched")):
        qty = _quantity_near(lower, r"(?:dc\s+)?pumps?", 1)
        pump_v = power["input_voltage_v"] if power["input_voltage_v"] > 0 else 12.0
        _append_block(blocks, id="pump_driver", pattern="mosfet_output_bank", label=f"{qty}-channel protected DC pump switch", quantity=qty, exact_part="Infineon BTS50015-1TAD smart high-side switch", supply_voltage_v=pump_v, protocol="gpio", reason="Provides hardware-current-limited switching of the DC pump load.")
        _append_block(blocks, id="pump_load", pattern="generic_powered_peripheral", label=f"{qty} external DC pump load", quantity=qty, exact_part="Application-rated DC irrigation pump", supply_voltage_v=pump_v, protocol="switched_dc", external=True, reason="Represents the required hydraulic actuator and its field return.")
        if any(term in lower for term in ("current sensing", "current sensor", "current monitor", "overcurrent")):
            _append_block(blocks, id="pump_current_monitor", pattern="dc_current_monitor", label="DC pump current monitor", quantity=1, exact_part="Texas Instruments INA180A2IDBVR with shunt resistor", supply_voltage_v=3.3, protocol="analog", reason="Measures pump current for stall, open-load, and overload diagnostics without replacing hardware protection.")
    elif any(term in lower for term in ("relay", "switch 24 vac", "switched outputs")):
        qty = _quantity_near(lower, r"(?:switched\s+)?outputs?|relays?", 1)
        _append_block(blocks, id="relay_output_bank", pattern="relay_output_bank", label=f"{qty}-channel relay output bank", quantity=qty, exact_part="Omron G5Q-1A-EU DC5", supply_voltage_v=5.0, protocol="gpio", reason="Provides isolated dry-contact output switching.")

    # FPGA-SoC embedded-vision patterns.  These patterns describe the physical
    # transport, memory, accelerator, and display boundaries while the compiler
    # records the PL/software partition as an explicit architecture contract.
    vision_request = (
        compute.get("pattern") == "fpga_soc"
        and any(term in lower for term in (
            "embedded vision", "camera streams", "camera inputs", "object detection",
            "video preprocessing", "video compositor", "combined display stream",
            "fpd-link", "automotive serdes", "mipi csi-2", "4k60",
        ))
    )
    if vision_request:
        camera_count = _quantity_near(lower, r"(?:camera\s+)?streams?|cameras?|camera\s+inputs?", 4)
        # Resolution and lane-rate numbers commonly appear immediately around
        # the word "camera". They are not physical camera counts.
        explicit_camera_count = re.search(
            r"\b(?P<count>one|two|three|four|five|six|seven|eight|\d{1,2})\b[^.;\n]{0,64}\b(?:camera\s+streams?|cameras?|camera\s+inputs?)\b",
            lower,
        )
        if explicit_camera_count:
            words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
            raw_count = explicit_camera_count.group("count")
            camera_count = int(words.get(raw_count, raw_count))
        if camera_count > 16:
            camera_count = 4
        _append_block(
            blocks,
            id="camera_serdes_bank",
            pattern="automotive_serdes_camera_bank",
            label=f"{camera_count}-channel automotive SerDes camera ingress",
            quantity=camera_count,
            exact_part="Texas Instruments DS90UB960-Q1 FPD-Link III deserializer with compatible remote serializers",
            supply_voltage_v=3.3,
            protocol="csi2",
            external=False,
            reason="Receives the synchronized automotive camera links, exposes per-link diagnostics, and delivers independent CSI-2 streams into programmable logic.",
        )
        _append_block(
            blocks,
            id="video_pl_pipeline",
            pattern="video_pl_pipeline",
            label="Programmable-logic video preprocessing, synchronization, DMA, mosaic, and overlay pipeline",
            quantity=1,
            exact_part="Compiler-owned PL IP integrated into the selected FPGA-SoC",
            supply_voltage_v=_float(compute.get("io_voltage_v"), 1.8),
            protocol="axi_stream_video",
            external=False,
            reason="Owns all deterministic pixel-rate processing, frame IDs, synchronization, tensor generation, DMA, composition, and overlay blending.",
        )
        _append_block(
            blocks,
            id="video_buffer_memory",
            pattern="ddr_memory",
            label="DDR frame, tensor, and metadata buffer memory",
            quantity=1,
            exact_part="Micron MT40A512M16LY-075E DDR4 SDRAM",
            supply_voltage_v=1.2,
            protocol="ddr4",
            external=False,
            reason="Provides bounded frame-alignment queues, tensor/result buffers, descriptor rings, and processor memory bandwidth.",
        )
        if any(term in lower for term in ("external ai accelerator", "ai accelerator", "accelerator is required", "pcie")):
            _append_block(
                blocks,
                id="ai_accelerator",
                pattern="ai_accelerator_pcie",
                label="PCIe neural-network inference accelerator",
                quantity=1,
                exact_part="Hailo-8 M.2 2242 B+M-key AI accelerator module",
                supply_voltage_v=3.3,
                protocol="pcie",
                external=False,
                reason="Runs the compact object detector outside the display-availability path and returns frame-tagged detection metadata.",
            )
        _append_block(
            blocks,
            id="display_output",
            pattern="display_output_hdmi_dp",
            label="4K60 HDMI 2.0 / DisplayPort 1.4 output subsystem",
            quantity=1,
            exact_part="FPGA DisplayPort 1.4 transmitter subsystem with TE Connectivity 2199230-4 receptacle",
            supply_voltage_v=3.3,
            protocol="displayport",
            external=True,
            reason="Outputs the synchronized 3840x2160p60 mosaic while preserving YUV422 where the qualified sink permits it.",
        )

    # Precision strain-gauge DAQ patterns.  A zero-blocker graph is not a
    # successful instrument if it omits the bridge excitation or simultaneous
    # converter, so both are first-class compiler roles.
    strain_request = bool(re.search(r"\bstrain[- ]?gauge\b|\bload\s+cell\b|\bfull[- ]bridge\s+strain\b", lower))
    if strain_request:
        channel_count = _quantity_near(lower, r"(?:strain[- ]gauge\s+)?channels?|bridges?", 4)
        _append_block(
            blocks,
            id="strain_gauge_frontend",
            pattern="strain_gauge_frontend_bank",
            label=f"{channel_count}-channel shielded full-bridge strain-gauge front end",
            quantity=channel_count,
            exact_part="Low-noise RC/TVS bridge input network with shield termination and Kelvin sense",
            supply_voltage_v=2.5,
            protocol="differential_analog",
            external=True,
            reason="Provides protected, ratiometric, shielded connections for the synchronized full-bridge sensors.",
        )
        _append_block(
            blocks,
            id="simultaneous_adc",
            pattern="simultaneous_adc_bank",
            label=f"{channel_count}-channel simultaneous 24-bit delta-sigma ADC",
            quantity=1,
            exact_part="Texas Instruments ADS131M04IPWR",
            supply_voltage_v=3.3,
            protocol="spi",
            external=False,
            reason="Digitizes all bridge channels synchronously and streams samples through a complete DMA-capable SPI bundle.",
        )
        _append_block(
            blocks,
            id="bridge_excitation",
            pattern="bridge_excitation_reference",
            label="Ratiometric 2.5 V bridge excitation and ADC reference",
            quantity=1,
            exact_part="Texas Instruments REF5025AID + OPA197ID bridge-excitation buffer",
            supply_voltage_v=5.0,
            protocol="analog_reference",
            external=False,
            reason="Provides low-drift bridge excitation and a common ratiometric reference for the simultaneous converter.",
        )

    # High-speed FPGA acquisition patterns.  These are compiled as serial
    # converter lanes and deterministic clocking, never as an analog signal
    # wired directly into a generic FPGA GPIO/ADC endpoint.
    if compute.get("pattern") in {"fpga", "fpga_soc"} and re.search(r"\bjesd204(?:b|c)?\b", lower):
        channel_count = _quantity_near(lower, r"(?:acquisition\s+)?channels?", 8)
        adc_devices = _quantity_near(lower, r"(?:dual\s+)?adcs?|analog[- ]to[- ]digital converters?", max(1, math.ceil(channel_count / 2)))
        _append_block(
            blocks, id="adc_bank", pattern="jesd204b_adc_bank",
            label=f"{channel_count}-channel JESD204B ADC bank", quantity=adc_devices,
            exact_part="Analog Devices AD9250BCPZ-250 dual 14-bit JESD204B ADC",
            supply_voltage_v=1.8, protocol="jesd204b",
            reason="Digitizes all requested channels and transports samples over deterministic subclass-1 JESD204B lanes.",
        )
        _append_block(
            blocks, id="jesd_clock_tree", pattern="jesd_clock_tree",
            label="Low-jitter JESD204B device-clock and SYSREF tree", quantity=1,
            exact_part="Analog Devices HMC7044LP10BE clock jitter attenuator",
            supply_voltage_v=3.3, protocol="spi",
            reason="Generates phase-aligned device clocks and SYSREF required for deterministic-latency JESD204B subclass 1.",
        )
        _append_block(
            blocks, id="configuration_flash", pattern="local_storage_spi",
            label="FPGA configuration flash", quantity=1,
            exact_part="Micron MT25QU256ABA1EW9-0SIT",
            supply_voltage_v=1.8, protocol="spi",
            reason="Stores the production FPGA/SoC boot image on a dedicated configuration interface.",
        )
        if re.search(r"\bddr(?:3|4)?\b|event buffering|capture buffer", lower):
            _append_block(
                blocks, id="capture_ddr", pattern="ddr_memory",
                label="Acquisition capture DDR memory", quantity=1,
                exact_part="Micron MT41K256M16TW-107 DDR3L SDRAM",
                supply_voltage_v=1.35, protocol="ddr3l",
                reason="Buffers deterministic acquisition windows and event payloads before host transfer.",
            )
        if re.search(r"\b10\s*g(?:bit|b)?e\b|\b10gbe\b|\b10 gigabit ethernet\b", lower):
            _append_block(
                blocks, id="ten_gigabit_link", pattern="ethernet_10gbe",
                label="10GbE selected-data streaming interface", quantity=1,
                exact_part="TE Connectivity 1888247-1 SFP+ cage with application-qualified SFP+ module",
                supply_voltage_v=3.3, protocol="10gbe", external=True,
                reason="Provides the required high-throughput selected-data uplink from FPGA transceivers.",
            )

    # Common sensor patterns.
    if "soil" in lower and "moist" in lower:
        qty = _quantity_near(lower, r"(?:soil[- ]moisture\s+)?(?:sensor\s+)?(?:ports?|inputs?|sensors?)", 4 if "four" in lower or "4" in lower else 1)
        excitation = 5.0 if re.search(r"\b5\s*v\b", lower) else power.get("sensor_rail_v", 3.3)
        _append_block(blocks, id="soil_moisture_ports", pattern="switched_analog_sensor_bank", label=f"{qty} protected soil-moisture sensor ports", quantity=qty, exact_part="Approved capacitive analog moisture probes with TPS22918 load switches and protected divider/filter front ends", supply_voltage_v=excitation, protocol="analog", external=True, reason="Provides individually powered, calibrated analog moisture inputs.")
    if _affirmative_term_requested(lower, "rain") and any(term in lower for term in ("sensor", "sensing", "input")):
        _append_block(blocks, id="rain_sensor_input", pattern="dry_contact_input", label="Protected rain-sensor dry-contact input", quantity=1, exact_part="External normally-closed irrigation rain sensor contact", supply_voltage_v=0.0, protocol="gpio", external=True, reason="Provides a fail-detectable rain inhibit input over outdoor wiring.")
    if any(term in lower for term in ("manual controls", "manual control", "buttons", "pushbutton")):
        _append_block(blocks, id="manual_controls", pattern="manual_contact_bank", label="Manual zone, stop, and setup controls", quantity=3, exact_part="C&K KMR2 momentary tact switches", supply_voltage_v=0.0, protocol="gpio", reason="Provides local operation independent of network availability.")
    environmental_sensing_request = (
        "humidity" in lower
        or "environmental monitor" in lower
        or bool(re.search(r"\bmeasure(?:s|ment|ing)?\b[^.;\n]{0,48}\btemperature\b", lower))
    )
    if environmental_sensing_request and not vision_request:
        _append_block(blocks, id="temperature_humidity_sensor", pattern="i2c_sensor", label="Temperature and humidity sensor", quantity=1, exact_part="Sensirion SHTC3", supply_voltage_v=3.3, protocol="i2c", reason="Measures temperature and relative humidity.")
    if "ambient light" in lower or "illuminance" in lower:
        _append_block(blocks, id="ambient_light_sensor", pattern="i2c_sensor", label="Ambient light sensor", quantity=1, exact_part="Vishay VEML7700-TT", supply_voltage_v=3.3, protocol="i2c", reason="Measures ambient illuminance.")
    if "pressure sensor" in lower or "pressure sensing" in lower:
        _append_block(blocks, id="pressure_sensor", pattern="analog_sensor", label="Protected pressure sensor input", quantity=1, exact_part="Application-rated ratiometric pressure transducer with protected divider/filter front end", supply_voltage_v=5.0 if power.get("sensor_rail_v") == 5.0 else 3.3, protocol="analog", external=True, reason="Measures hydraulic pressure with a bounded MCU-safe analog interface.")
    if re.search(r"\bimu\b|\binertial\b|\borientation\b", lower):
        _append_block(blocks, id="imu", pattern="i2c_sensor", label="Inertial measurement unit", quantity=1, exact_part="TDK InvenSense ICM-42688-P", supply_voltage_v=3.3, protocol="i2c", reason="Provides acceleration and angular-rate measurements.")
    if any(term in lower for term in ("gps", "gnss")):
        _append_block(
            blocks,
            id="gnss_receiver",
            pattern="uart_device",
            label="GNSS receiver",
            quantity=1,
            exact_part="u-blox MAX-M10S-00B",
            supply_voltage_v=3.3,
            logic_voltage_v=3.3,
            protocol="uart",
            reason="Provides position and time data over a 3.3 V UART independently of its module supply implementation.",
        )
    if not compound_robot and re.search(r"\bcan(?:[- ]?fd|open|\s+(?:bus|interface|transceiver|communication|network))\b", lower):
        isolated_can = bool(re.search(r"\bisolat(?:ed|ion)\b[^.;,]{0,48}\bcan\b|\bcan\b[^.;,]{0,48}\bisolat(?:ed|ion)\b", lower))
        _append_block(
            blocks,
            id="can_interface",
            pattern="can_device",
            label="Isolated protected CAN interface" if isolated_can else "Protected CAN interface",
            quantity=1,
            exact_part="Texas Instruments ISOW1044DFMR isolated CAN transceiver with integrated isolated power" if isolated_can else "Texas Instruments TCAN332DR 3.3 V CAN transceiver",
            supply_voltage_v=_float(compute.get("logic_voltage_v"), 3.3),
            protocol="can",
            external=False,
            reason="Provides galvanically isolated CAN communication and protected differential field wiring." if isolated_can else "Provides the required differential field bus.",
        )
    if any(term in lower for term in ("rs-485", "rs485", "modbus")):
        _append_block(blocks, id="rs485_interface", pattern="rs485_device", label="Protected RS-485 interface", quantity=1, exact_part="Analog Devices MAX3485ESA+", supply_voltage_v=3.3, protocol="rs485", external=False, reason="Provides the required differential serial field bus.")
    # Use token boundaries for short display names. Substring matching made
    # words such as ``controlled`` look like an OLED request.
    local_display_request = bool(
        re.search(r"\b(?:screen|oled|lcd)\b", lower)
        or re.search(r"\b(?:local|status|small)\s+display\b", lower)
        or re.search(r"\bdisplay(?:s|ed|ing)?\s+(?:the\s+)?(?:readings?|measurements?|status)\b", lower)
    )
    video_display_request = any(term in lower for term in (
        "display stream", "combined display", "4k60", "hdmi", "displayport",
        "video output", "mosaic output",
    ))
    if local_display_request and not video_display_request:
        _append_block(blocks, id="display", pattern="display_spi" if "tft" in lower else "display_i2c", label="Local status display", quantity=1, exact_part="Sharp LS013B7DH03 memory LCD" if any(term in lower for term in ("low power", "six months", "6 months")) else "Newhaven NHD-C0216CZ-FSW-FBW-3V3", supply_voltage_v=3.3, protocol="spi" if "tft" in lower or "memory lcd" in lower else "i2c", reason="Displays local readings and status.")
    if re.search(r"\b(?:local\s+(?:nonvolatile\s+)?storage|nonvolatile\s+(?:calibration\s+)?storage|data\s+logging|event\s+logging|logger|30\s+days?|sd\s+card)\b", lower) and not motor_control_request:
        _append_block(blocks, id="local_storage", pattern="local_storage_spi", label="Local nonvolatile storage", quantity=1, exact_part="Winbond W25Q32JVSSIQ SPI NOR flash", supply_voltage_v=3.3, protocol="spi", reason="Stores configuration, logs, and retained measurements locally.")

    if re.search(r"\busb(?:-c| c)?\b[^.;,]{0,64}\b(?:device|data|service|programming)\b|\busb\s*2\.0\s+device\b", lower):
        _append_block(blocks, id="usb_device_port", pattern="usb_device", label="Protected USB-C device/service port", quantity=1, exact_part="GCT USB4105-GF-A receptacle + USBLC6-2SC6 ESD protection + 5.1 kOhm CC resistors", supply_voltage_v=5.0, protocol="usb", external=True, reason="Provides a complete USB 2.0 D+/D- device connection with VBUS, return, CC configuration, and ESD protection.")

    if any(term in lower for term in ("expresslrs", "elrs")):
        _append_block(blocks, id="radio_control_receiver", pattern="radio_control_receiver", label="ExpressLRS radio-control receiver", quantity=1, exact_part="RadioMaster RP1 ExpressLRS receiver", supply_voltage_v=5.0, protocol="uart", external=False, preferred_candidates=[{"candidate_id": "radio_control_receiver_reference_rp1", "label": "RadioMaster RP1 ExpressLRS receiver", "rationale": "deterministic_reference_baseline", "locked": False}], reason="Provides the requested long-range command link using a complete CRSF UART bundle.")
    if re.search(r"\banalog\s+(?:fpv\s+)?video\b|\bfpv\s+camera\b|\bvideo\s+transmitter\b|\bvtx\b", lower):
        _append_block(blocks, id="fpv_camera", pattern="analog_video_camera", label="Analog FPV camera", quantity=1, exact_part="RunCam Phoenix 2", supply_voltage_v=5.0, protocol="analog_video", external=False, preferred_candidates=[{"candidate_id": "fpv_camera_reference_phoenix2", "label": "RunCam Phoenix 2", "rationale": "deterministic_reference_baseline", "locked": False}], reason="Captures the requested analog FPV video signal.")
        _append_block(blocks, id="video_transmitter", pattern="analog_video_transmitter", label="Analog FPV video transmitter", quantity=1, exact_part="Rush Tank Solo 5.8 GHz analog VTX", supply_voltage_v=max(power.get("input_voltage_v") or 5.0, 5.0), protocol="analog_video", external=False, preferred_candidates=[{"candidate_id": "video_transmitter_reference_tank_solo", "label": "Rush Tank Solo 5.8 GHz analog VTX", "rationale": "deterministic_reference_baseline", "locked": False}], reason="Transmits the requested analog FPV video link.")
    if any(term in lower for term in ("lost-model beeper", "lost model beeper", "buzzer", "beeper")):
        lost_model = any(term in lower for term in ("lost-model", "lost model", "fpv", "drone"))
        _append_block(
            blocks,
            id="status_buzzer",
            pattern="status_buzzer",
            label="Lost-model/status buzzer" if lost_model else "Self-contained status buzzer",
            quantity=1,
            exact_part="VIFLY Finder 2 self-contained powered module" if lost_model else "CUI Devices CMT-1203-SMT-TR 3.3 V active buzzer module",
            supply_voltage_v=5.0 if lost_model else _float(compute.get("logic_voltage_v"), 3.3),
            protocol="gpio",
            external=False,
            preferred_candidates=([{
                "candidate_id": "status_buzzer_reference_finder2",
                "label": "VIFLY Finder 2 self-contained powered module",
                "rationale": "deterministic_reference_baseline",
                "locked": False,
            }] if lost_model else []),
            reason="Provides audible fault and recovery indication using an integrated drive stage.",
        )
    if "encoder" in lower and not motor_control_request and not compound_robot:
        qty = _quantity_near(lower, r"(?:wheel\s+)?encoders?", 2 if any(term in lower for term in ("differential", "two ", "2 ", "rover")) else 1)
        _append_block(blocks, id="wheel_encoders", pattern="digital_input", label=f"{qty} wheel encoder inputs", quantity=qty, exact_part="Quadrature Hall-effect wheel encoders", supply_voltage_v=3.3, protocol="gpio", external=False, reason="Provides closed-loop wheel speed and odometry feedback.")
    if any(term in lower for term in ("ultrasonic", "sonar", "range sensor")):
        _append_block(blocks, id="range_sensor", pattern="digital_input", label="Protected ultrasonic range sensor interface", quantity=1, exact_part="MaxBotix MB1242 I2CXL-MaxSonar-EZ4", supply_voltage_v=3.3, protocol="gpio", external=False, reason="Provides obstacle-range measurements.")
    high_side_match = re.search(
        r"\b(?:\d+|one|two|three|four|five|six|seven|eight)\b[^.;,]{0,64}\bhigh[- ]side\b[^.;,]{0,32}\boutputs?\b",
        lower,
    )
    if high_side_match or re.search(r"\bhigh[- ]side\b[^.;,]{0,32}\boutputs?\b", lower):
        qty = _quantity_near(lower, r"high[- ]side\s+outputs?", 4)
        _append_block(blocks, id="high_side_outputs", pattern="mosfet_output_bank", label=f"{qty}-channel protected high-side output bank", quantity=qty, exact_part="Infineon PROFET BTS7008-2EPA smart high-side switches", supply_voltage_v=max(power.get("input_voltage_v") or 12.0, 5.0), protocol="gpio", external=False, reason="Provides protected industrial load switching with hardware current limiting and diagnostics.")
    if re.search(r"\banalog\s+inputs?\b", lower) and "soil" not in lower:
        qty = _quantity_near(lower, r"analog\s+inputs?", 1)
        _append_block(blocks, id="analog_inputs", pattern="analog_sensor", label=f"{qty} protected analog input channels", quantity=qty, exact_part="Precision resistor/TVS/filter input front ends", supply_voltage_v=3.3, protocol="analog", external=True, reason="Provides the requested protected external analog acquisition channels.")
    if re.search(r"\bdigital\s+inputs?\b", lower):
        qty = _quantity_near(lower, r"digital\s+inputs?", 1)
        _append_block(blocks, id="digital_inputs", pattern="digital_input", label=f"{qty} protected digital inputs", quantity=qty, exact_part="Schmitt-trigger protected digital input front ends", supply_voltage_v=3.3, protocol="gpio", external=True, reason="Provides the requested protected external discrete inputs.")

    if any(term in lower for term in ("enclosure", "handheld", "outdoor", "weatherproof", "chassis", "frame")) and not motor_control_request:
        _append_block(blocks, id="enclosure", pattern="mechanical_structure", label="Product enclosure and mounting structure", quantity=1, exact_part="Application-specific injection-molded or sealed enclosure", supply_voltage_v=0.0, protocol="mechanical", reason="Provides environmental protection, mounting, and field-wiring separation.")

    if compute.get("pattern") == "none":
        if re.search(r"\binput\s+(?:terminal|connector|header|port)\b", lower):
            _append_block(blocks, id="passive_input_connector", pattern="generic_passive_interface", label="Passive input connector", quantity=1, exact_part="Phoenix Contact MC 1,5/2-G-3,81 input terminal", supply_voltage_v=power.get("input_voltage_v") or 0.0, protocol="passive_input", external=True, reason="Provides the required user-facing input boundary before fuse and transient protection.")
        output_qty = _quantity_near(lower, r"output\s+(?:terminals?|connectors?|headers?|ports?)", 1)
        if re.search(r"\boutput\s+(?:terminal|connector|header|port)s?\b", lower):
            _append_block(blocks, id="passive_output_connectors", pattern="generic_passive_interface", label=f"{output_qty} passive output connectors", quantity=output_qty, exact_part="Phoenix Contact MC 1,5/2-G-3,81 output terminals", supply_voltage_v=power.get("input_voltage_v") or 0.0, protocol="passive_output", external=True, reason="Distributes the protected input and return to the required output boundaries.")

    if not blocks and compute.get("pattern") != "none":
        _append_block(blocks, id="primary_io", pattern="generic_powered_peripheral", label="Primary application I/O module", quantity=1, exact_part="Requirement-selected application interface module", supply_voltage_v=power.get("sensor_rail_v") or compute.get("logic_voltage_v"), protocol="gpio", reason="Represents the primary requested input/output function when no standard pattern was inferred.")

    architecture_class = {
        "wireless_mcu": "wireless_mcu",
        "ultra_low_power_mcu": "ultra_low_power_mcu",
        "motor_control_mcu": "motor_control_system",
        "linux_sbc": "linux_capable_mpu_or_sbc",
        "fpga": "fpga",
        "fpga_soc": "fpga_plus_processor_soc",
        "none": "passive_analog_system",
    }.get(compute.get("pattern"), "general_embedded_mcu")
    if any(block.get("pattern") in {"dc_motor_hbridge", "brushless_motor_esc"} for block in blocks):
        architecture_class = "robotics_or_mechatronics_system"
    if any(block.get("pattern") == "opto_triac_ac_output_bank" for block in blocks):
        architecture_class = "general_embedded_mcu"

    title_noun = "Hardware system"
    for noun in ("smart irrigation controller", "environmental monitor", "drone", "rover", "robot", "controller", "logger", "instrument"):
        if noun in lower:
            title_noun = noun.title()
            break
    hazards: List[str] = []
    protection: List[str] = ["input overcurrent protection", "brownout-safe outputs", "hardware watchdog"]
    if power.get("input_is_ac"):
        hazards.extend(["field wiring short circuit", "inductive switching transient", "transformer overload"])
        protection.extend(["coordinated fuse", "surge clamp", "per-channel suppression"])
    if any(block.get("pattern") in {"dc_motor_hbridge", "brushless_motor_esc"} for block in blocks):
        hazards.extend(["motor stall overcurrent", "uncommanded motion"])
        protection.extend(["driver hardware current limit", "emergency stop or drive-enable path"])

    assumptions = [
        "Maverick selected the lowest-complexity supported architecture pattern that satisfies the user-authored requirements.",
        "Exact PCB layout, thermal margin, EMC behavior, and supplier lifecycle remain verification obligations rather than structural blockers.",
    ]
    if power.get("pattern") == "external_24vac_bridge_buck":
        assumptions.append("The external 24 VAC source is safety-listed and isolated from mains; only its Class 2 secondary enters the product.")
    verification_targets = [
        "Verify every operating positive and return path against the released schematic.",
        "Verify current, voltage, thermal, transient, and connector ratings with production-intent hardware.",
        "Verify every safe-state transition with injected faults and loss of communications.",
    ]
    cost_limit = _extract_cost_limit(lower)
    if cost_limit is not None:
        verification_targets.append(f"Verify the selected electronics BOM remains at or below ${cost_limit:g} at the stated production volume and exclusions.")

    selection = {
        "title": f"{title_noun} — compiled architecture",
        "summary": f"Deterministically compiled {architecture_class.replace('_', ' ')} using reusable power, compute, interface, protection, and safety patterns.",
        "architecture_class": architecture_class,
        "compute": compute,
        "power": power,
        "blocks": blocks,
        "safety": {
            "hazards": hazards or ["unexpected output state after reset or firmware fault"],
            "safe_state": "all energy-delivering outputs disabled; local sensing and fault reporting remain available where power permits",
            "hardware_protection": list(dict.fromkeys(protection)),
        },
        "assumptions": assumptions,
        "verification_targets": verification_targets,
        "compiler_source": "deterministic_fallback",
    }
    _anchor_user_exact_selections(selection, authoritative)
    _attach_compiler_decisions(selection, planning_contract)
    return selection



_BLOCK_ROLE_STOPWORDS = {
    "a", "an", "and", "bank", "board", "channel", "channels", "controller",
    "device", "external", "input", "inputs", "interface", "local", "module",
    "output", "outputs", "port", "ports", "primary", "protected", "protection",
    "sensor", "sensors", "storage", "system", "the",
}


def _block_functional_role(block: Mapping[str, Any]) -> str:
    """Return a stable physical/functional role for alias reconciliation.

    Pattern-selection models often use a generic pattern name for a concrete
    device (for example ``uart_device`` for an ExpressLRS receiver or
    ``generic_powered_peripheral`` for an FPV camera).  Comparing pattern names
    alone then preserves both the model alias and the deterministic mandatory
    block.  Conversely, comparing any shared word merged unrelated devices such
    as a GNSS receiver and a radio-control receiver.  This role key is narrow
    enough to merge true aliases while keeping distinct devices separate.
    """
    text = _text(
        block.get("id"), block.get("label"), block.get("exact_part"),
        block.get("pattern"), block.get("protocol"), block.get("reason"),
    ).lower()
    if re.search(r"\b(?:expresslrs|elrs|crsf)\b", text) or re.search(r"\bradio[- ]control\s+receiver\b", text):
        return "radio_control_receiver"
    if re.search(r"\b(?:gps|gnss|u[- ]?blox|ublox)\b", text):
        return "gnss_receiver"
    if re.search(r"\b(?:analog\s+(?:fpv\s+)?camera|fpv\s+camera|cvbs\s+camera|runcam|foxeer)\b", text):
        return "analog_video_camera"
    if re.search(r"\b(?:video\s+transmitter|analog\s+(?:fpv\s+)?vtx|\bvtx\b|rush\s+tank)\b", text):
        return "analog_video_transmitter"
    if re.search(r"\b(?:lost[- ]model|status)\s+buzzer\b|\b(?:buzzer|beeper)\b", text):
        return "status_buzzer"
    if re.search(r"\b(?:4[- ]?in[- ]?1\s+esc|electronic\s+speed\s+controller|brushless\s+esc|blheli)\b", text) or re.search(r"\besc\b", text):
        return "brushless_motor_esc"
    if re.search(r"\b(?:brushless(?:\s+dc)?|bldc)\s+motors?\b", text):
        return "brushless_motor_bank"
    return ""


def _canonical_block_pattern(block: Mapping[str, Any], fallback_pattern: str) -> str:
    role = _block_functional_role(block)
    return {
        "radio_control_receiver": "radio_control_receiver",
        "analog_video_camera": "analog_video_camera",
        "analog_video_transmitter": "analog_video_transmitter",
        "status_buzzer": "status_buzzer",
        "brushless_motor_esc": "brushless_motor_esc",
        "gnss_receiver": "uart_device",
        "brushless_motor_bank": "generic_powered_peripheral",
    }.get(role, fallback_pattern)


def _block_role_tokens(block: Mapping[str, Any]) -> set[str]:
    words = re.findall(
        r"[a-z0-9]+",
        _text(block.get("id"), block.get("label")).lower(),
    )
    return {
        word
        for word in words
        if word not in _BLOCK_ROLE_STOPWORDS and not word.isdigit()
    }


def _blocks_semantically_equivalent(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    """Return true when two selections describe the same functional role.

    Model pattern selection may rename deterministic mandatory roles, e.g.
    ``zone_outputs`` versus ``zone_output_bank``. Merging by ID alone then
    instantiates duplicate drivers, snubbers, or contact protection. Keep
    genuinely distinct same-pattern blocks (front/rear banks, separate sensor
    groups) by requiring a shared non-generic role token.
    """
    left_role = _block_functional_role(left)
    right_role = _block_functional_role(right)
    if left_role and right_role:
        if left_role != right_role:
            return False
        # A role such as a four-in-one ESC has one physical package but four
        # channels. Quantity is therefore not a safe alias discriminator; the
        # canonical normalizer reconciles physical quantity/channel_count.
        return True
    if str(left.get("pattern") or "") != str(right.get("pattern") or ""):
        return False
    if _positive_int(left.get("quantity"), 1) != _positive_int(right.get("quantity"), 1):
        return False
    left_protocol = _token(left.get("protocol"), "")
    right_protocol = _token(right.get("protocol"), "")
    if left_protocol and right_protocol and left_protocol != right_protocol:
        return False
    left_label = re.sub(r"\s+", " ", str(left.get("label") or "").strip().lower())
    right_label = re.sub(r"\s+", " ", str(right.get("label") or "").strip().lower())
    if left_label and left_label == right_label:
        return True
    left_tokens = _block_role_tokens(left)
    right_tokens = _block_role_tokens(right)
    if not left_tokens or not right_tokens:
        return False
    intersection = left_tokens & right_tokens
    union = left_tokens | right_tokens
    # Require a strong role match. A single generic word such as ``receiver``
    # must never merge GNSS and radio-control hardware.
    return bool(
        left_tokens == right_tokens
        or (
            len(intersection) >= 2
            and len(intersection) / max(1, len(union)) >= 0.66
        )
    )


def _deduplicate_semantic_blocks(blocks: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    output: List[Dict[str, Any]] = []
    for block in blocks:
        item = deepcopy(dict(block))
        duplicate_index = next(
            (
                index
                for index, existing in enumerate(output)
                if _blocks_semantically_equivalent(existing, item)
            ),
            None,
        )
        if duplicate_index is None:
            output.append(item)
            continue
        # Earlier entries are model-selected and therefore retain their exact
        # part and wording. Fill only empty fields from the duplicate.
        existing = output[duplicate_index]
        for key, value in item.items():
            if existing.get(key) in (None, "", []):
                existing[key] = deepcopy(value)
    return output


def normalize_pattern_selection(raw: Any, prompt: str, planning_contract: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    fallback = deterministic_pattern_selection(prompt, planning_contract)
    if not isinstance(raw, Mapping):
        return fallback
    output = deepcopy(fallback)
    for key in ("title", "summary", "architecture_class"):
        value = str(raw.get(key) or "").strip()
        if value:
            output[key] = value
    raw_compute = raw.get("compute") if isinstance(raw.get("compute"), Mapping) else {}
    compute = output["compute"]
    pattern = _token(raw_compute.get("pattern"), compute["pattern"])
    if pattern in SUPPORTED_COMPUTE_PATTERNS:
        compute["pattern"] = pattern
    if str(raw_compute.get("exact_part") or "").strip():
        compute["exact_part"] = str(raw_compute["exact_part"]).strip()
    raw_logic_voltage = _float(raw_compute.get("logic_voltage_v"), compute.get("logic_voltage_v", 3.3))
    raw_io_voltage = _float(raw_compute.get("io_voltage_v"), 0.0)
    raw_core_voltage = _float(raw_compute.get("core_voltage_v"), 0.0)
    if compute.get("pattern") in {"fpga", "fpga_soc"}:
        # Models often return the FPGA VCCINT/core rail (0.8-1.1 V) in the
        # generic ``logic_voltage_v`` field.  That value must never be reused
        # as the external I/O-bank voltage.  Preserve it as core power and use
        # an independently bank-selectable I/O default.
        if not raw_core_voltage and 0.55 <= raw_logic_voltage < 1.25:
            raw_core_voltage = raw_logic_voltage
        if not raw_core_voltage:
            exact = str(compute.get("exact_part") or "").lower()
            raw_core_voltage = 0.85 if any(token in exact for token in ("ultrascale", "zynq ultrascale", "zu")) else (1.0 if "zynq" in exact else 1.1)
        if not raw_io_voltage:
            raw_io_voltage = raw_logic_voltage if raw_logic_voltage >= 1.2 else _float(compute.get("io_voltage_v"), 3.3)
        if raw_io_voltage < 1.2:
            raw_io_voltage = 3.3
        compute["core_voltage_v"] = raw_core_voltage
        compute["io_voltage_v"] = raw_io_voltage
        compute["logic_voltage_v"] = raw_io_voltage
    else:
        compute["logic_voltage_v"] = raw_logic_voltage
        compute["io_voltage_v"] = raw_logic_voltage
    if str(raw_compute.get("reason") or "").strip():
        compute["reason"] = str(raw_compute["reason"]).strip()

    raw_power = raw.get("power") if isinstance(raw.get("power"), Mapping) else {}
    power = output["power"]
    pattern = _token(raw_power.get("pattern"), power["pattern"])
    if pattern in SUPPORTED_POWER_PATTERNS:
        power["pattern"] = pattern
    for key in ("input_voltage_v", "logic_rail_v", "sensor_rail_v"):
        power[key] = _float(raw_power.get(key), power[key])
    if compute.get("pattern") in {"fpga", "fpga_soc"}:
        # ``logic_rail_v`` is the operating/core supply in the existing power
        # contract.  External buses use per-bank I/O rails compiled below.
        power["logic_rail_v"] = _float(compute.get("core_voltage_v"), power.get("logic_rail_v") or 1.0)
        if _float(power.get("sensor_rail_v"), 0.0) < 1.2:
            power["sensor_rail_v"] = 3.3
    if isinstance(raw_power.get("input_is_ac"), bool):
        power["input_is_ac"] = raw_power["input_is_ac"]
    for key in ("exact_source", "exact_converter"):
        if str(raw_power.get(key) or "").strip():
            power[key] = str(raw_power[key]).strip()
    if str(raw_power.get("source_selection_policy") or "").strip():
        power["source_selection_policy"] = _selection_policy_token(raw_power.get("source_selection_policy"))
    for key in ("source_preferred_candidates", "source_hard_constraints"):
        if isinstance(raw_power.get(key), list):
            power[key] = deepcopy([item for item in raw_power.get(key) if isinstance(item, Mapping)])

    authoritative_lower = _authoritative_prompt(prompt).lower()
    explicit_series_cells = _battery_series_cell_count(authoritative_lower)
    if explicit_series_cells and fallback.get("power", {}).get("pattern") == "battery_regulated":
        # Locked/user-authored battery series count outranks a model-selected
        # one-cell nominal or unrelated downstream rail.  Exact part identity
        # may still be refined later, but the operating pack voltage cannot be
        # changed by a sparse pattern-selection response.
        power["pattern"] = "battery_regulated"
        power["input_voltage_v"] = _float(fallback["power"].get("input_voltage_v"), power.get("input_voltage_v") or 0.0)
        raw_source_cells = _battery_series_cell_count(power.get("exact_source") or "")
        if raw_source_cells not in (None, explicit_series_cells):
            power["exact_source"] = str(fallback["power"].get("exact_source") or power.get("exact_source") or "").strip()

    motor_control_request = _is_high_power_foc_request(authoritative_lower)
    if motor_control_request:
        # The locked product contract determines the compute and bus domains.
        # A model may refine exact parts, but it may not turn a 48 V FOC
        # controller into a wireless MCU or infer a cell count from a duration.
        selected_compute_part = str(compute.get("exact_part") or "").strip()
        selected_compute_reason = str(compute.get("reason") or "").strip()
        compute.clear()
        compute.update(deepcopy(fallback["compute"]))
        if selected_compute_part and any(token in selected_compute_part.lower() for token in ("stm32", "tms320", "c2000", "sam", "ra6")):
            compute["exact_part"] = selected_compute_part
            if selected_compute_reason:
                compute["reason"] = selected_compute_reason
        power.clear()
        power.update(deepcopy(fallback["power"]))
    normalized_blocks: List[Dict[str, Any]] = []
    for index, item in enumerate(raw.get("blocks") if isinstance(raw.get("blocks"), list) else []):
        if not isinstance(item, Mapping):
            continue
        pattern = _token(item.get("pattern"), "generic_powered_peripheral")
        block_text = _text(item.get("id"), item.get("label"), item.get("exact_part"), item.get("part_search_query"), item.get("protocol"), item.get("reason")).lower()
        protocol_token = _token(item.get("protocol"), "")
        pattern = _canonical_block_pattern(item, pattern)
        if motor_control_request:
            pattern = _canonical_motor_pattern(block_text, pattern, protocol_token)
        if compute.get("pattern") in {"fpga", "fpga_soc"}:
            if re.search(r"\bjesd204(?:b|c)?\b", block_text) and re.search(r"\b(?:adc|converter|acquisition)\b", block_text):
                pattern = "jesd204b_adc_bank"
            elif re.search(r"\b(?:jitter cleaner|clock generator|clock tree|sysref)\b", block_text):
                pattern = "jesd_clock_tree"
            elif re.search(r"\bddr(?:3l?|4)?\b", block_text):
                pattern = "ddr_memory"
            elif re.search(r"\b(?:10gbe|10 gbe|10 gigabit ethernet|sfp\+)\b", block_text):
                pattern = "ethernet_10gbe"
            elif re.search(r"\bconfiguration flash\b|\bboot flash\b", block_text):
                pattern = "local_storage_spi"
            elif pattern == "analog_sensor" and re.search(r"\b(?:adc|analog[- ]to[- ]digital converter)\b", block_text):
                # A high-speed converter feeding an FPGA is never a direct
                # analog-to-GPIO connection.  Default to the serial converter
                # pattern when the model omitted the precise pattern name.
                pattern = "jesd204b_adc_bank" if protocol_token.startswith("jesd") else pattern
            elif re.search(r"\b(?:fpd[- ]?link|automotive serdes|camera deserializer|csi[- ]?2)\b", block_text):
                pattern = "automotive_serdes_camera_bank"
            elif re.search(r"\b(?:ai accelerator|neural accelerator|inference accelerator|hailo|npu)\b", block_text) or protocol_token == "pcie":
                pattern = "ai_accelerator_pcie"
            elif re.search(r"\b(?:hdmi|displayport|4k60 display|display output)\b", block_text):
                pattern = "display_output_hdmi_dp"
            elif re.search(r"\b(?:video preprocessing|video pipeline|frame synchron|mosaic|overlay|tensor generation|video dma)\b", block_text):
                pattern = "video_pl_pipeline"
        if re.search(r"\bstrain[- ]?gauge\b|\bbridge excitation\b|\bload\s+cell\b", block_text):
            if re.search(r"\b(?:front end|frontend|bridge input|shielded sensor)\b", block_text):
                pattern = "strain_gauge_frontend_bank"
            elif re.search(r"\b(?:excitation|reference)\b", block_text):
                pattern = "bridge_excitation_reference"
            elif re.search(r"\b(?:simultaneous|delta[- ]sigma|24[- ]bit)\b", block_text) and re.search(r"\b(?:adc|converter)\b", block_text):
                pattern = "simultaneous_adc_bank"
        if pattern not in SUPPORTED_BLOCK_PATTERNS:
            pattern = "generic_powered_peripheral"
        normalized = {
            "id": _token(item.get("id") or item.get("label"), f"block_{index+1}"),
            "pattern": pattern,
            "label": str(item.get("label") or f"Functional block {index+1}").strip(),
            "quantity": _positive_int(item.get("quantity"), 1),
            "channel_count": _positive_int(
                item.get("channel_count"),
                _positive_int(item.get("quantity"), 1),
            ),
            "exact_part": (
                str(item.get("exact_part") or "").strip()
                if "exact_part" in item
                else str(item.get("label") or "Specification-controlled component").strip()
            ),
            "part_search_query": str(item.get("part_search_query") or "").strip(),
            "supply_voltage_v": _float(item.get("supply_voltage_v"), power.get("sensor_rail_v") or compute.get("logic_voltage_v") or 0.0),
            "logic_voltage_v": _float(
                item.get("logic_voltage_v") or item.get("io_voltage_v"),
                0.0,
            ),
            "protocol": _token(item.get("protocol"), ""),
            "external": bool(item.get("external")),
            "reason": str(item.get("reason") or "Required by the user-authored functional scope.").strip(),
            "satisfies_requirement_ids": [str(value) for value in item.get("satisfies_requirement_ids") or item.get("requirement_ids") or [] if str(value or "").strip()],
            "satisfies_obligation_ids": [str(value) for value in item.get("satisfies_obligation_ids") or item.get("obligation_ids") or [] if str(value or "").strip()],
            "decision_slot_id": str(item.get("decision_slot_id") or ""),
            "selected_decision_id": str(item.get("selected_decision_id") or ""),
            "taxonomy": str(item.get("taxonomy") or item.get("component_class") or pattern),
            "selection_policy": str(item.get("selection_policy") or ""),
            "hard_constraints": deepcopy(item.get("hard_constraints") or []),
            "soft_constraints": deepcopy(item.get("soft_constraints") or []),
            "required_proof": deepcopy(item.get("required_proof") or item.get("proof_requirements") or []),
            "preferred_candidates": deepcopy(item.get("preferred_candidates") or []),
            "component_requirement": deepcopy(item.get("component_requirement") or {}),
        }
        role = _block_functional_role(normalized)
        if role == "radio_control_receiver":
            normalized.update({
                "pattern": "radio_control_receiver",
                "quantity": 1,
                "channel_count": 1,
                "logic_voltage_v": normalized.get("logic_voltage_v") or 3.3,
                "protocol": "uart",
            })
        elif role == "gnss_receiver":
            normalized.update({
                "pattern": "uart_device",
                "quantity": 1,
                "channel_count": 1,
                "logic_voltage_v": normalized.get("logic_voltage_v") or 3.3,
                "protocol": "uart",
            })
        elif role == "analog_video_camera":
            normalized.update({
                "pattern": "analog_video_camera",
                "quantity": 1,
                "channel_count": 1,
                "protocol": "analog_video",
            })
        elif role == "analog_video_transmitter":
            normalized.update({
                "pattern": "analog_video_transmitter",
                "quantity": 1,
                "channel_count": 1,
                "protocol": "analog_video",
            })
        elif role == "status_buzzer":
            normalized.update({
                "pattern": "status_buzzer",
                "quantity": 1,
                "channel_count": 1,
                "logic_voltage_v": normalized.get("logic_voltage_v") or _float(compute.get("logic_voltage_v"), 3.3),
                "protocol": "gpio",
            })
        elif role == "brushless_motor_esc":
            motor_channels = _quantity_near(authoritative_lower, r"(?:brushless\s+)?motors?", 4)
            normalized.update({
                "pattern": "brushless_motor_esc",
                "quantity": 1,
                "channel_count": motor_channels,
                "supply_voltage_v": max(_float(power.get("input_voltage_v"), 0.0), 7.4),
                "logic_voltage_v": normalized.get("logic_voltage_v") or _float(compute.get("logic_voltage_v"), 3.3),
                "protocol": normalized.get("protocol") or "dshot",
            })
        elif role == "brushless_motor_bank":
            motor_channels = _quantity_near(authoritative_lower, r"(?:brushless\s+)?motors?", normalized.get("quantity") or 4)
            normalized.update({
                "pattern": "generic_powered_peripheral",
                "quantity": motor_channels,
                "channel_count": motor_channels,
                # The motor phase interface operates on the selected battery
                # bus. Winding/KV ratings remain part evidence, not a second
                # incompatible nominal power domain.
                "supply_voltage_v": max(_float(power.get("input_voltage_v"), 0.0), 7.4),
                "protocol": "three_phase",
            })
        if motor_control_request:
            bus_v = _motor_bus_voltage(authoritative_lower, 48.0)
            canonical_defaults = {
                "three_phase_inverter": (1, bus_v, "three_phase"),
                "three_phase_motor_load": (1, bus_v, "three_phase"),
                "phase_current_monitor_bank": (3, 5.0, "three_phase_current"),
                "dc_bus_voltage_monitor": (1, 3.3, "analog"),
                "dc_bus_current_monitor": (1, 5.0, "analog"),
                "precharge_contactor": (1, bus_v, "power_path"),
                "brake_chopper": (1, bus_v, "pwm"),
                "rotor_hall_input": (3, 5.0, "gpio"),
                "temperature_monitor_bank": (3, 3.3, "analog"),
                "emergency_shutdown_input": (1, 3.3, "safety"),
                "cooling_baseplate": (1, 0.0, "mechanical"),
            }
            if pattern in canonical_defaults:
                qty, voltage, protocol = canonical_defaults[pattern]
                normalized["quantity"] = qty
                normalized["supply_voltage_v"] = voltage
                normalized["protocol"] = protocol
            if pattern == "three_phase_motor_load" and re.search(r"\bbrushed\b", normalized["label"].lower()):
                # Never preserve a contradictory model label/part for a BLDC/PMSM contract.
                normalized["label"] = f"{bus_v:g} V BLDC/PMSM motor"
                normalized["exact_part"] = "External application-rated three-phase BLDC/PMSM motor with 120-degree Hall sensors"
        fallback_match = next((
            fallback_block
            for fallback_block in output.get("blocks") or []
            if isinstance(fallback_block, Mapping) and (
                str(fallback_block.get("id") or "") == str(normalized.get("id") or "")
                or _blocks_semantically_equivalent(fallback_block, normalized)
            )
        ), None)
        if isinstance(fallback_match, Mapping):
            # Sparse model pattern selections may refine a candidate label but
            # should not erase deterministic architecture requirements.
            for contract_key in ("taxonomy", "hard_constraints", "soft_constraints", "required_proof", "preferred_candidates", "selection_policy", "component_requirement"):
                raw_supplied = contract_key in item or (contract_key == "required_proof" and "proof_requirements" in item)
                if not raw_supplied and fallback_match.get(contract_key) not in (None, "", [], {}):
                    normalized[contract_key] = deepcopy(fallback_match.get(contract_key))
        normalized = _default_block_requirement_fields(normalized)
        normalized_blocks.append(normalized)
    # ``strain`` must never trigger the irrigation rain-contact archetype,
    # and stale/model-added rain blocks are invalid unless the authoritative
    # requirement contains the standalone word ``rain``.
    if not _affirmative_term_requested(authoritative_lower, "rain"):
        normalized_blocks = [
            block for block in normalized_blocks
            if not (
                block.get("pattern") == "dry_contact_input"
                and re.search(r"\brain\b", _text(block.get("id"), block.get("label")).lower())
            )
        ]
        output["blocks"] = [
            block for block in output.get("blocks", [])
            if not (
                block.get("pattern") == "dry_contact_input"
                and re.search(r"\brain\b", _text(block.get("id"), block.get("label")).lower())
            )
        ]

    if normalized_blocks:
        # Keep deterministic mandatory blocks the model accidentally omitted,
        # but allow model-selected aliases to replace matching roles. ID-only
        # merging created duplicate physical banks when the model returned
        # ``zone_outputs`` and the fallback used ``zone_output_bank``.
        merged = _deduplicate_semantic_blocks(normalized_blocks)
        known_ids = {item["id"] for item in merged}
        for item in output["blocks"]:
            if item["id"] in known_ids:
                continue
            if any(_blocks_semantically_equivalent(existing, item) for existing in merged):
                continue
            merged.append(deepcopy(item))
            known_ids.add(item["id"])
        output["blocks"] = merged

    if motor_control_request:
        # Use exactly one compiler-owned block for every mandatory FOC role.
        # Model aliases may refine the exact part, but unrelated rover, drone,
        # display, encoder, and duplicate connector blocks are not allowed to
        # leak into the traction-controller graph.
        selected = output.get("blocks") or []
        fallback_by_pattern = {
            str(block.get("pattern") or ""): deepcopy(block)
            for block in fallback.get("blocks") or []
            if str(block.get("pattern") or "") in MOTOR_CONTROL_PATTERN_ORDER
        }
        canonical: List[Dict[str, Any]] = []
        for pattern_name in MOTOR_CONTROL_PATTERN_ORDER:
            base = deepcopy(fallback_by_pattern.get(pattern_name) or {})
            if not base:
                continue
            candidate = next(
                (block for block in selected if str(block.get("pattern") or "") == pattern_name),
                None,
            )
            if isinstance(candidate, Mapping):
                candidate_part = str(candidate.get("exact_part") or "").strip()
                if candidate_part and not re.search(r"\bbrushed\b", candidate_part.lower()):
                    base["exact_part"] = candidate_part
                if str(candidate.get("reason") or "").strip():
                    base["reason"] = str(candidate["reason"]).strip()
            canonical.append(base)
        # USB/service access is optional but may be explicitly required.
        if re.search(r"\busb(?:-c| c)?\b[^.;,]{0,64}\b(?:service|programming|diagnostic|device)\b", authoritative_lower):
            usb = next((block for block in selected if block.get("pattern") == "usb_device"), None)
            if usb:
                canonical.append(deepcopy(usb))
        output["blocks"] = _deduplicate_semantic_blocks(canonical)

    raw_safety = raw.get("safety") if isinstance(raw.get("safety"), Mapping) else {}
    for key in ("hazards", "hardware_protection"):
        values = [str(value).strip() for value in raw_safety.get(key, []) if str(value or "").strip()] if isinstance(raw_safety.get(key), list) else []
        if values:
            output["safety"][key] = values
    if str(raw_safety.get("safe_state") or "").strip():
        output["safety"]["safe_state"] = str(raw_safety["safe_state"]).strip()
    for key in ("assumptions", "verification_targets"):
        values = [str(value).strip() for value in raw.get(key, []) if str(value or "").strip()] if isinstance(raw.get(key), list) else []
        if values:
            output[key] = values
    fallback_decisions = {
        str(item.get("id") or ""): deepcopy(dict(item))
        for item in fallback.get("selected_decisions") or []
        if isinstance(item, Mapping) and item.get("id")
    }
    raw_decisions = {
        str(item.get("id") or ""): deepcopy(dict(item))
        for item in raw.get("selected_decisions") or []
        if isinstance(item, Mapping) and item.get("id")
    }
    selected_decisions = {**fallback_decisions, **raw_decisions}
    for block in output.get("blocks") or []:
        if not isinstance(block, MutableMapping):
            continue
        fallback_decision_id = f"decision_{_token(block.get('id'), 'block')}"
        if fallback_decision_id in selected_decisions and not block.get("selected_decision_id"):
            block["selected_decision_id"] = fallback_decision_id
    output["selected_decisions"] = list(selected_decisions.values())
    output["compiler_source"] = "model_choices"
    _anchor_user_exact_selections(output, prompt)
    return output


def _semantic_blocker(code: str, subject_id: str, message: str, resolution: str) -> Dict[str, Any]:
    token_id = _token(subject_id, "architecture")
    # Compiler acceptance owns detection, but it may not invent an executable
    # repairability. Every structural finding passes through the same blocker
    # resolution registry used by the electronic validators and closure engine.
    from .blocker_resolvers import canonicalize_structural_finding

    return canonicalize_structural_finding({
        "id": code,
        "rule_id": code,
        "code": code,
        "severity": "structural_blocker",
        "blocking": True,
        "category": "compiler_semantic_acceptance",
        "subject_type": "architecture",
        "subject_id": token_id,
        "message": message,
        "repairability": "topology_regeneration",
        "suggested_resolution": resolution,
        "affected_ids": [token_id],
        "root_cause_id": f"root_{_token(code)}_{token_id}",
        "root_cause_rule_ids": [code],
        "root_cause_subject_ids": [token_id],
        "root_cause_issue_count": 1,
        "related_issue_count": 1,
        "is_root_cause_representative": True,
    })


def audit_compiler_semantics(
    prompt: str,
    architecture: Mapping[str, Any],
    selection: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Verify that a zero-electrical-blocker graph is the requested product.

    Structural electrical validation proves that the represented graph is
    internally coherent.  It cannot prove that the compiler represented every
    requested function.  This acceptance pass closes that gap by checking
    domain roles, requirement-sensitive calculations, physical/BOM identity,
    and cross-domain partition contracts before the graph may be called a
    successful architecture.
    """
    authoritative = _authoritative_prompt(prompt).lower()
    contract = selection if isinstance(selection, Mapping) else architecture.get("compiler_contract")
    contract = contract if isinstance(contract, Mapping) else {}
    patterns = {
        str(block.get("pattern") or "")
        for block in contract.get("blocks") or []
        if isinstance(block, Mapping)
    }
    components = [item for item in architecture.get("components") or [] if isinstance(item, Mapping)]
    materials = [item for item in architecture.get("materials") or [] if isinstance(item, Mapping)]
    material_ids = {
        str(item.get("canonical_bom_item_id") or item.get("id") or "")
        for item in materials
        if item.get("canonical_bom_item_id") or item.get("id")
    }
    capabilities = {
        str(capability)
        for component in components
        for capability in component.get("capabilities") or []
        if str(capability or "").strip()
    }
    calculation_ids = {
        str(item.get("id") or "")
        for item in architecture.get("calculations") or []
        if isinstance(item, Mapping)
    }
    partition_ids = {
        str(item.get("id") or "")
        for item in architecture.get("functional_partitions") or []
        if isinstance(item, Mapping)
    }
    fabric_ids = {
        str(item.get("id") or "")
        for item in architecture.get("fabric_interfaces") or []
        if isinstance(item, Mapping)
    }
    blockers: List[Dict[str, Any]] = []
    warnings: List[str] = []

    duplicate_material_ids = [
        identifier for identifier in material_ids
        if sum(1 for item in materials if str(item.get("canonical_bom_item_id") or item.get("id") or "") == identifier) > 1
    ]
    for identifier in duplicate_material_ids:
        blockers.append(_semantic_blocker(
            "COMPILER.DUPLICATE_BOM_IDENTITY", identifier,
            f"Multiple material rows claim canonical BOM identity {identifier}.",
            "Merge the rows into one canonical material identity and aggregate physical quantity there.",
        ))

    # Every physical/integrated graph node must resolve to a real canonical
    # BOM identity.  Type names and labels are never accepted as identity.
    for component in components:
        component_id = str(component.get("id") or "")
        if str(component.get("layer") or "").lower() == "software" or str(component.get("type") or "").lower() == "software":
            continue
        part_id = str(component.get("canonical_bom_item_id") or "")
        if part_id and part_id in material_ids:
            continue
        blockers.append(_semantic_blocker(
            "COMPILER.BOM_LINK_MISSING",
            component_id,
            f"Compiler component {component_id or '<unknown>'} does not reference a canonical material/BOM identity.",
            "Create the canonical material first and bind canonical_bom_item_id to it, including external physical boundaries.",
        ))

    placeholder_identity = re.compile(
        r"\b(?:production[- ]supported|application[- ]rated|requirement[- ]selected|"
        r"specification[- ]controlled|generic|tbd|to be determined|production[- ]equivalent)\b|"
        r"\bor equivalent\b",
        flags=re.IGNORECASE,
    )
    for material in materials:
        if str(material.get("selected_status") or "").lower() == "external":
            continue
        exact_part = str(material.get("exact_part") or "").strip()
        if exact_part and not placeholder_identity.search(exact_part):
            continue
        material_id = str(material.get("canonical_bom_item_id") or material.get("id") or "")
        blocker = _semantic_blocker(
            "COMPILER.GENERIC_PHYSICAL_IDENTITY", material_id,
            f"Selected physical material {material_id} has a non-canonical placeholder exact_part: {exact_part or '<missing>'}.",
            "Select a concrete manufacturer/MPN or move a genuinely user-owned boundary to explicit external status.",
        )
        blocker["exact_part"] = exact_part
        blockers.append(blocker)

    labels: Dict[str, List[str]] = {}
    for component in components:
        label = re.sub(r"\s+", " ", str(component.get("label") or "").strip().lower())
        if not label:
            continue
        labels.setdefault(label, []).append(str(component.get("id") or ""))
    for label, ids in labels.items():
        if len(ids) > 1:
            blockers.append(_semantic_blocker(
                "COMPILER.DUPLICATE_FUNCTIONAL_BLOCK",
                ids[0],
                f"Compiler emitted duplicate functional label '{label}' on nodes {ids}.",
                "Merge aliases into one physical aggregate or assign distinct labels only when the nodes are genuinely separate physical instances.",
            ))

    planning = architecture.get("planning_contract") if isinstance(architecture.get("planning_contract"), Mapping) else {}
    accepted_roots: set[str] = set()
    for key in (
        "requirements", "explicit_requirements", "derived_obligations", "constraints",
        "prohibitions", "preferences", "assumptions", "architecture_decision_slots",
        "verification_obligations", "required_domain_roles",
    ):
        accepted_roots.update(
            str(item.get("id"))
            for item in planning.get(key) or []
            if isinstance(item, Mapping) and item.get("id")
        )
    accepted_roots.update(
        str(item.get("id"))
        for item in contract.get("selected_decisions") or []
        if isinstance(item, Mapping) and item.get("id")
    )

    def has_accepted_trace(entity: Mapping[str, Any]) -> bool:
        for path in entity.get("traceability_paths") or []:
            if not isinstance(path, Mapping):
                continue
            nodes = [str(value) for value in path.get("path") or [] if str(value or "").strip()]
            root_id = str(path.get("root_id") or (nodes[-1] if nodes else ""))
            if root_id in accepted_roots or accepted_roots.intersection(nodes):
                return True
        return False

    if accepted_roots:
        trace_entities: List[Tuple[str, Mapping[str, Any]]] = []
        trace_entities.extend(("component", item) for item in components)
        trace_entities.extend(("material", item) for item in materials)
        trace_entities.extend(
            ("interface", interface)
            for component in components
            for interface in component.get("typed_interfaces") or []
            if isinstance(interface, Mapping)
        )
        trace_entities.extend(
            ("connection", item)
            for item in architecture.get("connections") or []
            if isinstance(item, Mapping)
        )
        for entity_type, entity in trace_entities:
            if entity_type == "component" and (
                str(entity.get("layer") or "").lower() == "software"
                or str(entity.get("type") or "").lower() == "software"
            ):
                continue
            if has_accepted_trace(entity):
                continue
            entity_id = str(entity.get("id") or entity.get("name") or f"unknown_{entity_type}")
            blocker = _semantic_blocker(
                "COMPILER.TRACEABILITY_EDGE_MISSING", entity_id,
                f"Compiler {entity_type} {entity_id} has no accepted path to a requirement, obligation, decision slot, or selected decision.",
                "Attach a path entity -> selected decision -> derived obligation -> explicit requirement, or remove the unrelated entity.",
            )
            blocker.update({
                "subject_type": entity_type,
                "traceability_path": list(entity.get("traceability_paths") or []),
                "missing_traceability_edge": f"{entity_id} -> accepted_design_intent_root",
                "accepted_root_ids": sorted(accepted_roots),
            })
            blockers.append(blocker)

    # Prohibitions are canonical intent, not keyword absence.  Reject a
    # prohibited capability even when it is fully wired and internally valid.
    prohibition_text = " ".join(
        _text(item.get("statement"), item.get("description"), item.get("value"), item.get("name"))
        for item in planning.get("prohibitions") or []
        if isinstance(item, Mapping)
    ).lower()
    if re.search(r"\b(?:no|without|prohibit|exclude)\b[^.;]{0,80}\b(?:wireless|wi[- ]?fi|bluetooth|ble)\b", prohibition_text):
        wireless_components = [
            str(item.get("id") or "")
            for item in components
            if set(str(value).lower() for value in item.get("capabilities") or []).intersection({"wireless", "wifi", "wi-fi", "bluetooth", "ble"})
        ]
        for component_id in wireless_components:
            blocker = _semantic_blocker(
                "COMPILER.PROHIBITED_FUNCTION_PRESENT", component_id,
                f"Component {component_id} implements wireless connectivity prohibited by the committed design intent.",
                "Remove the prohibited capability or obtain and commit a superseding intent revision.",
            )
            blocker["missing_traceability_edge"] = f"{component_id} -> permitted_requirement (prohibition takes precedence)"
            blockers.append(blocker)

    def require_pattern(group_id: str, acceptable: set[str], description: str) -> None:
        if not patterns.intersection(acceptable):
            blockers.append(_semantic_blocker(
                "COMPILER.REQUIRED_FUNCTION_MISSING",
                group_id,
                f"The compiled graph is missing the required {description} role.",
                f"Select and instantiate one of the compiler patterns: {sorted(acceptable)}.",
            ))

    def require_capability(group_id: str, acceptable: set[str], description: str) -> None:
        if not capabilities.intersection(acceptable):
            blockers.append(_semantic_blocker(
                "COMPILER.REQUIRED_FUNCTION_MISSING",
                group_id,
                f"The compiled graph is missing the required {description} capability.",
                f"Instantiate a compiler-owned block that advertises one of: {sorted(acceptable)}.",
            ))

    vision_request = (
        "fpga" in authoritative
        and any(term in authoritative for term in ("camera stream", "embedded vision", "object detection", "video preprocessing", "combined display"))
    )
    if vision_request:
        require_pattern("camera_ingress", {"automotive_serdes_camera_bank"}, "multi-camera SerDes/CSI-2 ingress")
        require_pattern("pl_video_pipeline", {"video_pl_pipeline"}, "programmable-logic video preprocessing/synchronization/DMA/compositor")
        require_pattern("video_memory", {"ddr_memory"}, "DDR buffering and frame-retention memory")
        require_pattern("display_output", {"display_output_hdmi_dp"}, "combined HDMI/DisplayPort display output")
        if "external ai accelerator" in authoritative or "accelerator is required" in authoritative:
            require_pattern("ai_accelerator", {"ai_accelerator_pcie"}, "external AI accelerator")
        for calc_id, label in (
            ("CALC-VIDEO-INPUT-BANDWIDTH", "aggregate video-input bandwidth calculation"),
            ("CALC-VIDEO-MEMORY-BANDWIDTH", "memory-bandwidth calculation"),
            ("CALC-VIDEO-FRAME-BUFFER", "frame-buffer capacity calculation"),
        ):
            if calc_id not in calculation_ids:
                blockers.append(_semantic_blocker(
                    "COMPILER.REQUIRED_CALCULATION_MISSING",
                    calc_id,
                    f"The compiled vision architecture is missing its {label}.",
                    "Generate the calculation deterministically from resolution, frame rate, pixel format, stream count, and buffering policy.",
                ))
        for partition_id in ("programmable_logic", "processor_software", "external_ai_accelerator"):
            if partition_id not in partition_ids:
                blockers.append(_semantic_blocker(
                    "COMPILER.REQUIRED_PARTITION_MISSING",
                    partition_id,
                    f"The compiled vision architecture does not explicitly define the {partition_id.replace('_', ' ')} partition.",
                    "Attach the compiler-owned PL/software/accelerator responsibility contract to the architecture.",
                ))
        for fabric_id in ("processor_to_fabric_control", "video_dma", "clock_reset_cdc"):
            if fabric_id not in fabric_ids:
                blockers.append(_semantic_blocker(
                    "COMPILER.REQUIRED_INTERFACE_CONTRACT_MISSING",
                    fabric_id,
                    f"The compiled vision architecture is missing the {fabric_id.replace('_', ' ')} contract.",
                    "Compile explicit control, DMA, interrupt, clock, reset, and CDC contracts instead of leaving them in prose.",
                ))
        thermal = architecture.get("thermal_strategy") if isinstance(architecture.get("thermal_strategy"), Mapping) else {}
        if not thermal.get("baseline_mode") or not thermal.get("throttling_priority"):
            blockers.append(_semantic_blocker(
                "COMPILER.THERMAL_CONTRACT_MISSING",
                "thermal_strategy",
                "The compiled vision architecture lacks an explicit sustained-load cooling and staged-throttling contract.",
                "Compile chassis-conduction, optional forced-air, sensor locations, ambient target, and AI-first throttling policy.",
            ))

    strain_request = bool(re.search(r"\bstrain(?:[- ]?gauge)?\b", authoritative)) and any(term in authoritative for term in ("gauge", "bridge", "load cell"))
    if strain_request:
        require_pattern("strain_frontend", {"strain_gauge_frontend_bank"}, "shielded strain-gauge bridge front end")
        require_pattern("simultaneous_adc", {"simultaneous_adc_bank"}, "simultaneous-sampling precision ADC")
        require_pattern("bridge_excitation", {"bridge_excitation_reference"}, "ratiometric bridge excitation/reference")
        if "usb" in authoritative:
            require_pattern("usb_streaming", {"usb_device"}, "USB device/streaming interface")
        if any(term in authoritative for term in ("calibration storage", "nonvolatile calibration", "local nonvolatile")):
            require_pattern("calibration_storage", {"local_storage_spi"}, "local nonvolatile calibration storage")

    if "environmental monitor" in authoritative:
        require_pattern("temperature_humidity", {"i2c_sensor"}, "temperature/humidity sensing")
        require_capability("ambient_light", {"sensor"}, "ambient-light sensing")
        require_pattern("local_display", {"display_i2c", "display_spi"}, "local display")
        require_pattern("local_storage", {"local_storage_spi"}, "30-day local storage")
        if any(term in authoritative for term in ("six months", "6 months")) and "CALC-ENERGY-BUDGET" not in calculation_ids:
            blockers.append(_semantic_blocker(
                "COMPILER.REQUIRED_CALCULATION_MISSING",
                "CALC-ENERGY-BUDGET",
                "The six-month environmental monitor architecture has no deterministic energy budget.",
                "Calculate active, display, sensor, storage, regulator, and sleep energy against usable battery capacity.",
            ))

    if "irrigation" in authoritative and "24" in authoritative:
        require_pattern("zone_outputs", {"opto_triac_ac_output_bank"}, "protected 24 VAC zone switching")
        if "soil" in authoritative:
            require_pattern("soil_ports", {"switched_analog_sensor_bank"}, "protected soil-moisture ports")
        if "rain" in authoritative:
            require_pattern("rain_input", {"dry_contact_input"}, "protected rain-contact input")
        if "current" in authoritative:
            require_pattern("field_current_monitor", {"ac_current_monitor"}, "shared field-current measurement")

    if "jesd204" in authoritative:
        require_pattern("jesd_adc", {"jesd204b_adc_bank"}, "JESD204B converter bank")
        require_pattern("jesd_clock", {"jesd_clock_tree"}, "low-jitter device-clock/SYSREF tree")
        if "ddr" in authoritative or "buffer" in authoritative:
            require_pattern("capture_ddr", {"ddr_memory"}, "capture DDR memory")

    motor_control_request = _is_high_power_foc_request(authoritative)
    if motor_control_request:
        required_motor_patterns = (
            ("motor_inverter", {"three_phase_inverter"}, "three-phase MOSFET inverter and gate-driver power stage"),
            ("motor_load", {"three_phase_motor_load"}, "three-phase BLDC/PMSM load"),
            ("phase_current", {"phase_current_monitor_bank"}, "phase-current feedback and hardware overcurrent path"),
            ("bus_voltage", {"dc_bus_voltage_monitor"}, "DC-bus voltage sensing and hardware overvoltage path"),
            ("bus_current", {"dc_bus_current_monitor"}, "battery/DC-bus current sensing"),
            ("precharge", {"precharge_contactor"}, "controlled precharge and main energy-path isolation"),
            ("brake_chopper", {"brake_chopper"}, "regenerative-energy brake-chopper path"),
            ("rotor_position", {"rotor_hall_input"}, "protected Hall rotor-position interface"),
            ("temperature", {"temperature_monitor_bank"}, "power-stage and motor temperature monitoring"),
            ("emergency_shutdown", {"emergency_shutdown_input"}, "hardware emergency-shutdown input"),
            ("cooling", {"cooling_baseplate"}, "chassis/baseplate cooling and high-current mechanical path"),
        )
        for group_id, acceptable, description in required_motor_patterns:
            require_pattern(group_id, acceptable, description)

        for calc_id, label in (
            ("CALC-MOTOR-BUS-CURRENT", "nominal and peak DC-bus current calculation"),
            ("CALC-MOTOR-CONTROL-RATES", "PWM/current/supervisory control-loop-rate contract"),
            ("CALC-MOTOR-THERMAL-LOSS", "controller heat-dissipation and cooling calculation"),
        ):
            if calc_id not in calculation_ids:
                blockers.append(_semantic_blocker(
                    "COMPILER.REQUIRED_CALCULATION_MISSING",
                    calc_id,
                    f"The compiled motor-controller architecture is missing its {label}.",
                    "Generate the calculation deterministically from bus voltage, power/current limits, switching rate, and thermal duty requirements.",
                ))

        for partition_id in (
            "motor_fast_control",
            "motor_supervisory_software",
            "motor_hardware_safety",
            "motor_power_and_mechanics",
        ):
            if partition_id not in partition_ids:
                blockers.append(_semantic_blocker(
                    "COMPILER.REQUIRED_PARTITION_MISSING",
                    partition_id,
                    f"The motor-controller architecture does not explicitly define the {partition_id.replace('_', ' ')} partition.",
                    "Attach the compiler-owned control, software, hardware-safety, and power/mechanical responsibility contracts.",
                ))

        # A brushless FOC request must never degrade into the generic rover
        # brushed-motor archetype. This is a semantic compiler failure even if
        # the resulting H-bridge graph is electrically self-consistent.
        motor_component_text = " ".join(
            _text(item.get("id"), item.get("label"), item.get("role"), item.get("capabilities"), item.get("part_id"))
            for item in components
        ).lower()
        if re.search(r"\bbrushed(?:\s+dc)?\s+motor", motor_component_text) or "dc_motor_hbridge" in patterns:
            blockers.append(_semantic_blocker(
                "COMPILER.ACTUATOR_CLASS_MISMATCH",
                "motor_load",
                "The compiler represented a BLDC/PMSM FOC request as a brushed-DC actuator architecture.",
                "Recompile atomically with a three-phase inverter, BLDC/PMSM load, phase-current sensing, and rotor-position feedback.",
            ))

        expected_bus_v = _motor_bus_voltage(authoritative, 48.0)
        contract_power = contract.get("power") if isinstance(contract.get("power"), Mapping) else {}
        compiled_bus_v = _float(contract_power.get("input_voltage_v"), expected_bus_v)
        if compiled_bus_v is None or abs(float(compiled_bus_v) - float(expected_bus_v)) > 1.0:
            blockers.append(_semantic_blocker(
                "COMPILER.MOTOR_BUS_VOLTAGE_MISMATCH",
                "traction_bus",
                f"The compiler selected a {compiled_bus_v!r} V motor bus for an authoritative {expected_bus_v:g} V controller requirement.",
                "Use the authoritative nominal traction-bus voltage; do not infer battery series count from duration values such as '5 s'.",
            ))

        thermal = architecture.get("thermal_strategy") if isinstance(architecture.get("thermal_strategy"), Mapping) else {}
        baseline_cooling = thermal.get("baseline_mode") or thermal.get("baseline_cooling")
        monitored_regions = thermal.get("monitored_regions") or thermal.get("temperature_regions")
        if not baseline_cooling or not monitored_regions:
            blockers.append(_semantic_blocker(
                "COMPILER.THERMAL_CONTRACT_MISSING",
                "motor_thermal_strategy",
                "The compiled motor controller lacks an explicit baseplate/heatsink cooling and staged thermal-protection contract.",
                "Compile the continuous/peak duty, heat-removal target, sensor locations, derating thresholds, and independent shutdown path.",
            ))

    if "realtime_mcu" in patterns:
        required_robot_patterns = (
            ("robot_cameras", {"high_bandwidth_camera_bank"}, "high-bandwidth camera ingress"),
            ("interprocessor_transport", {"interprocessor_transport"}, "typed SBC-to-MCU transport"),
            ("robot_motor_driver", {"robot_motor_driver_bank"}, "independent motor-driver channels"),
            ("robot_motors", {"dc_motor_load_bank"}, "driven motor loads"),
            ("robot_encoders", {"quadrature_encoder_bank"}, "quadrature feedback channels"),
            ("robot_estop", {"emergency_stop_chain"}, "hardware emergency-stop chain"),
            ("robot_cooling", {"active_compute_cooling"}, "compute cooling and monitoring"),
            ("robot_software", {"software_services"}, "software responsibility and failsafe partition"),
        )
        for group_id, acceptable, description in required_robot_patterns:
            require_pattern(group_id, acceptable, description)

        by_id = {str(item.get("id") or ""): item for item in components}
        for component_id, expected in (
            ("perception_cameras", 2), ("motor_driver_bank", 4),
            ("motor_bank", 4), ("quadrature_encoder_bank", 4),
        ):
            component = by_id.get(component_id) or {}
            represented = _positive_int(
                (component.get("physical_instance_representation") or {}).get("quantity")
                if isinstance(component.get("physical_instance_representation"), Mapping) else component.get("quantity"),
                1,
            )
            if represented < expected:
                blockers.append(_semantic_blocker(
                    "COMPILER.ROBOT_CHANNEL_COUNT_INCOMPLETE", component_id,
                    f"{component_id} represents {represented} physical instances; the reference capability requires at least {expected}.",
                    "Compile and trace every independent physical channel, or attach an accepted decision that changes the required count.",
                ))

        domain_ids = {
            str(item.get("id") or "")
            for item in architecture.get("power_domains") or []
            if isinstance(item, Mapping)
        }
        for domain_id in ("compute_rail", "motor_rail"):
            if domain_id not in domain_ids:
                blockers.append(_semantic_blocker(
                    "COMPILER.REQUIRED_POWER_DOMAIN_MISSING", domain_id,
                    f"The distributed robot lacks its separate {domain_id.replace('_', ' ')}.",
                    "Compile independent protected branches with controlled returns and motor-noise constraints.",
                ))
        for required_partition in ("linux_autonomy_services", "mcu_realtime_services", "software_update_and_failsafe"):
            if required_partition not in partition_ids:
                blockers.append(_semantic_blocker(
                    "COMPILER.REQUIRED_PARTITION_MISSING", required_partition,
                    f"The distributed robot lacks the {required_partition.replace('_', ' ')} responsibility contract.",
                    "Compile explicit Linux/MCU/update ownership and failure behavior.",
                ))
        if "interprocessor_command_status_contract" not in fabric_ids:
            blockers.append(_semantic_blocker(
                "COMPILER.REQUIRED_INTERFACE_CONTRACT_MISSING", "interprocessor_command_status_contract",
                "The transport lacks its bidirectional heartbeat/sequence/CRC/freshness/timeout contract.",
                "Compile the protocol service contract from the selected transport decision.",
            ))
        protocol_contract = next((
            item for item in architecture.get("fabric_interfaces") or []
            if isinstance(item, Mapping) and item.get("id") == "interprocessor_command_status_contract"
        ), {})
        integrity = protocol_contract.get("integrity") if isinstance(protocol_contract.get("integrity"), Mapping) else {}
        timing = protocol_contract.get("timing") if isinstance(protocol_contract.get("timing"), Mapping) else {}
        protocol_fields_complete = (
            all(integrity.get(key) is True for key in ("crc_required", "sequence_required", "freshness_timestamp_required"))
            and timing.get("heartbeat_required") is True
            and "disable" in str(timing.get("timeout_behavior") or "").lower()
            and "disabled" in str(timing.get("startup_state") or "").lower()
        )
        if not protocol_fields_complete:
            blockers.append(_semantic_blocker(
                "COMPILER.INTERPROCESSOR_PROTOCOL_INCOMPLETE", "interprocessor_command_status_contract",
                "The interprocessor contract does not explicitly define CRC, sequence, freshness, heartbeat, timeout disable, and startup-disabled behavior.",
                "Compile every integrity and timing field into the selected transport contract.",
            ))

        connections = [item for item in architecture.get("connections") or [] if isinstance(item, Mapping)]
        safety_gate = by_id.get("motor_safety_gate") or {}
        gate_inputs = {
            str(item.get("interface_role") or ""): item
            for item in safety_gate.get("typed_interfaces") or []
            if isinstance(item, Mapping)
        }
        edge_ids = {str(item.get("id") or "") for item in connections}
        forbidden_direct_enable = [
            item for item in connections
            if str(item.get("target_component_id") or item.get("to") or "") == "motor_driver_bank"
            and str(item.get("target_interface_id") or "") == "motor_driver_bank_enable"
            and str(item.get("source_component_id") or item.get("from") or "") != "motor_safety_gate"
        ]
        powered_gate = any(
            str(item.get("target_component_id") or item.get("to") or "") == "motor_safety_gate"
            and item.get("classification") in {"positive_power", "power"}
            for item in connections
        )
        returned_gate = any(
            str(item.get("target_component_id") or item.get("to") or "") == "motor_safety_gate"
            and item.get("classification") in {"ground", "return"}
            for item in connections
        )
        safety_topology_complete = (
            {"estop_to_motor_safety_gate", "realtime_mcu_to_motor_safety_gate_permission", "motor_safety_gate_to_driver_enable"} <= edge_ids
            and not forbidden_direct_enable
            and powered_gate and returned_gate
            and safety_gate.get("software_bypass_possible") is False
            and safety_gate.get("wire_break_state") == "disabled"
            and (gate_inputs.get("conditioned_nc_estop") or {}).get("default_state") == "low"
            and (gate_inputs.get("hardware_gate_enable") or {}).get("default_state") == "low"
        )
        if not safety_topology_complete:
            blockers.append(_semantic_blocker(
                "COMPILER.HARDWARE_SAFETY_CHAIN_INCOMPLETE", "motor_safety_gate",
                "Motor enable is not exclusively controlled by a powered/returned fail-low NC-E-stop AND fresh-MCU-permission hardware gate.",
                "Compile E-stop -> conditioning/latch/watchdog gate -> driver enable, retain a separate MCU monitor, and remove every direct software bypass edge.",
            ))
        thermal_relations = [
            item for item in architecture.get("connections") or []
            if isinstance(item, Mapping) and item.get("relationship_type") == "thermal_interface"
        ]
        mechanical_relations = [
            item for item in architecture.get("connections") or []
            if isinstance(item, Mapping) and item.get("relationship_type") == "mechanical_mount"
            and "cool" in _text(item.get("id"), item.get("label")).lower()
        ]
        if not thermal_relations or not mechanical_relations:
            blockers.append(_semantic_blocker(
                "COMPILER.THERMAL_MECHANICAL_RELATION_MISSING", "compute_cooling",
                "Compute cooling is not connected to the Linux computer through both thermal and mechanical relationships.",
                "Compile the heat-transfer path and retained mechanical attachment as distinct typed relationships.",
            ))

        transport_block = next((
            item for item in contract.get("blocks") or []
            if isinstance(item, Mapping) and item.get("pattern") == "interprocessor_transport"
        ), {})
        transport = str(transport_block.get("protocol") or "usb_cdc").lower()
        if transport in {"can", "can_fd"}:
            transceivers = [item for item in components if "can_transceiver" in (item.get("capabilities") or [])]
            has_adapter = any("can_controller" in (item.get("capabilities") or []) for item in components)
            has_termination = any("can_termination" in (item.get("capabilities") or []) and _positive_int(item.get("termination_count"), 0) >= 2 for item in components)
            labels = {str(item.get("label") or item.get("net_name") or "").upper() for item in connections}
            has_canh = any("CANH" in value for value in labels)
            has_canl = any("CANL" in value for value in labels)
            powered_ids = {
                str(item.get("target_component_id") or item.get("to") or "")
                for item in connections if item.get("classification") in {"positive_power", "power"}
            }
            returned_ids = {
                str(item.get("target_component_id") or item.get("to") or "")
                for item in connections if item.get("classification") in {"ground", "return"}
            }
            can_physical_ids = {"host_can_adapter", "host_can_transceiver", "mcu_can_transceiver"}
            if not (has_adapter and len(transceivers) == 2 and has_canh and has_canl and has_termination and can_physical_ids <= powered_ids and can_physical_ids <= returned_ids):
                blockers.append(_semantic_blocker(
                    "COMPILER.CAN_TOPOLOGY_INCOMPLETE", "interprocessor_transport",
                    "Selected CAN transport lacks a complete powered/returned controller, two-transceiver, CANH/CANL, or dual-termination topology.",
                    "Regenerate the entire transport subsystem atomically; do not leave a provisional bridge.",
                ))
        elif transport == "usb_cdc":
            usb_link = by_id.get("interprocessor_transport") or {}
            usb_pins = {str(value) for value in usb_link.get("pins") or []}
            if not {"HOST_VBUS", "HOST_GND", "HOST_D+", "HOST_D-", "DEVICE_VBUS", "DEVICE_GND", "DEVICE_D+", "DEVICE_D-"} <= usb_pins:
                blockers.append(_semantic_blocker(
                    "COMPILER.USB_TOPOLOGY_INCOMPLETE", "interprocessor_transport",
                    "Selected USB CDC transport lacks a complete host/device VBUS, return, D+, or D- boundary.",
                    "Compile the complete native USB host/device bundle and protocol contract.",
                ))
        elif transport == "uart":
            uart_link = by_id.get("interprocessor_transport") or {}
            uart_pins = {str(value) for value in uart_link.get("pins") or []}
            if not {"HOST_TX", "HOST_RX", "HOST_GND", "MCU_TX", "MCU_RX", "MCU_GND"} <= uart_pins:
                blockers.append(_semantic_blocker(
                    "COMPILER.UART_TOPOLOGY_INCOMPLETE", "interprocessor_transport",
                    "Selected UART transport lacks complete crossed TX/RX endpoints and a shared reference.",
                    "Compile both directions and their controlled reference as one transport subsystem.",
                ))
        else:
            blocker = _semantic_blocker(
                "COMPILER.UNSUPPORTED_TRANSPORT_DECISION", "interprocessor_transport",
                f"The committed transport decision '{transport}' is not implemented by this compiler.",
                "Implement the selected endpoint topology or commit an explicit replacement decision; do not silently substitute another transport.",
            )
            blocker["selected_option"] = transport
            blockers.append(blocker)

        provisional = [
            str(item.get("id") or "") for item in components
            if str(item.get("selected_status") or "").lower() in {"provisional", "placeholder", "candidate"}
        ]
        for component_id in provisional:
            blockers.append(_semantic_blocker(
                "COMPILER.PROVISIONAL_COMPONENT_PRESENT", component_id,
                f"Physical component {component_id} remains provisional in a compiled candidate.",
                "Select a canonical material identity and complete its physical endpoints before acceptance.",
            ))

    # Generic placeholders are never release candidates.  If the compiler
    # does not support the function, it must stop with an explicit blocker.
    if "primary_io" in {str(block.get("id") or "") for block in contract.get("blocks") or [] if isinstance(block, Mapping)}:
        blockers.append(_semantic_blocker(
            "COMPILER.UNSUPPORTED_GENERIC_FALLBACK",
            "primary_io",
            "The request collapsed into the unsupported generic primary-I/O placeholder.",
            "Select first-class domain patterns for every required hardware role before compiling the graph.",
        ))

    unique: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for blocker in blockers:
        unique[(str(blocker.get("code")), str(blocker.get("subject_id")))] = blocker
    blockers = list(unique.values())
    return {
        "version": "compiler_semantic_acceptance_v1",
        "passed": not blockers,
        "blockers": blockers,
        "warnings": warnings,
        "selected_patterns": sorted(patterns),
        "capabilities": sorted(capabilities),
    }


def pattern_selection_prompt(prompt: str, planning_contract: Optional[Mapping[str, Any]] = None) -> Tuple[str, str]:
    authoritative = _authoritative_prompt(prompt)
    system_prompt = """
You are Maverick's hardware design-choice planner.
Return only one compact JSON object matching the supplied pattern-selection schema.
Do not generate components, interface IDs, connection IDs, nets, a BOM table, a
workflow, or a wiring graph. Select architecture patterns, component requirements,
optional preferred commercial candidates, quantities, protocols, safety intent, and explicit assumptions.
The backend deterministically compiles every power path, return path, bus bundle,
protection network, driver/load path, and safety chain.
Prefer the lowest-complexity architecture that satisfies the user requirements.
Do not add optional or future features. When a standard safe default exists,
choose it and record an assumption instead of asking a question.
""".strip()
    user_prompt = f"""
Authoritative user requirements:
{authoritative}

Optional typed requirement contract:
{json.dumps(planning_contract or {}, ensure_ascii=False, separators=(',', ':'))[:16000]}

Choose from these compute patterns:
{sorted(SUPPORTED_COMPUTE_PATTERNS)}
Choose from these power patterns:
{sorted(SUPPORTED_POWER_PATTERNS)}
Choose each functional block from these patterns:
{sorted(SUPPORTED_BLOCK_PATTERNS)}

Return exactly this schema:
{json.dumps(ARCHITECTURE_PATTERN_SELECTION_SCHEMA, ensure_ascii=False, separators=(',', ':'))}

Rules:
- blocks contain functional hardware roles only, not loose passives, wires, screws, or tools.
- repeated identical channels use quantity.
- quantity is the physical BOM count; channel_count is the number of independently implemented channels. A physical 4-in-1 ESC has quantity=1 and channel_count=4.
- supply_voltage_v is operating power only. For UART/GPIO/digital devices, logic_voltage_v describes the signal interface and must not be inferred from module supply voltage.
- a brushless motor connected to an ESC operates on the selected motor/battery bus; do not assign a second incompatible nominal voltage merely because a motor supports a wider cell-count range.
- use external=true for user-owned loads, sensors, sources, or field devices.
- exact_part is a backward-compatibility projection, not a mandate by default. Leave it empty when no concrete reference candidate is justified.
- use selection_policy=EXACT_REQUIRED only when the authoritative user requirement mandates that exact implementation.
- otherwise express capability in hard_constraints/soft_constraints and place a useful reference choice in preferred_candidates with selection_policy=PREFERRED_WITH_FALLBACK.
- never invent an MPN, SKU, or product number merely to make architecture concrete; a preferred candidate may be a label or a structured family+variant identity.
- never put "or" alternatives in exact_part.
- do not represent integrated Wi-Fi/BLE as a separate block when it is inside the selected MCU/module.
- do not generate any graph topology. The deterministic compiler owns topology.
""".strip()
    return system_prompt, user_prompt


def _iface(identifier: str, name: str, kind: str, direction: str = "passive", voltage: Optional[float] = None, role: str = "", protocol: str = "") -> Dict[str, Any]:
    value: Dict[str, Any] = {
        "id": identifier,
        "name": name,
        "pin": name,
        "interface_kind": kind,
        "kind": kind,
        "direction": direction,
        "interface_role": role,
        "protocol": protocol,
        "signal_roles": [role] if role else [],
        "confidence": 0.98,
        "source": "pattern_compiler",
    }
    if voltage is not None:
        value["voltage_domain"] = float(voltage)
        if kind in {"power_source", "power_input"}:
            # Compiler-owned operating domains must survive normalization. The
            # generic model repair path may otherwise reinterpret a passive
            # protection part's component-level voltage text as a rating and
            # overwrite a valid rail endpoint with a downstream logic voltage.
            value["operating_voltage_domain"] = float(voltage)
            key = "provided_properties" if direction == "output" else "required_properties"
            value[key] = {"voltage_v": float(voltage)}
            range_key = "power_output_range_v" if direction == "output" else "power_input_range_v"
            value[range_key] = [round(float(voltage) * 0.9, 4), round(float(voltage) * 1.1, 4)]
        elif kind == "analog" or protocol in {"analog", "analog_reference", "differential_analog"}:
            if direction == "output":
                value.update({
                    "analog_output_min_v": 0.0,
                    "analog_output_max_v": float(voltage),
                })
            elif direction == "input":
                value.update({
                    "analog_input_min_v": 0.0,
                    "analog_input_max_v": float(voltage),
                    "analog_input_absolute_max_v": float(voltage) + 0.3,
                })
        elif kind in {"data", "control", "signal", "safety"}:
            logic_v = float(voltage)
            value["logic_family"] = "CMOS"
            value["logic_voltage_v"] = logic_v
            if direction in {"output", "bidirectional"}:
                value.update({
                    "digital_output_low_max_v": min(0.4, logic_v * 0.2),
                    "digital_output_high_min_v": logic_v * 0.7,
                    "digital_output_high_max_v": logic_v,
                })
            if direction in {"input", "bidirectional"}:
                value.update({
                    "digital_input_low_max_v": logic_v * 0.3,
                    "digital_input_high_min_v": logic_v * 0.7,
                    "digital_input_absolute_max_v": logic_v + 0.3,
                    "tolerant_voltage_range_v": [0.0, logic_v + 0.3],
                })
            if protocol == "i2c" or "open_drain" in role or role in {"i2c_sda", "i2c_scl"}:
                value["open_drain"] = True
                value["pullup_voltage_v"] = logic_v
    return value


@dataclass
class GraphBuilder:
    title: str
    summary: str
    prompt: str
    selection: Mapping[str, Any]
    planning_contract: Optional[Mapping[str, Any]] = None
    materials: List[Dict[str, Any]] = field(default_factory=list)
    components: List[Dict[str, Any]] = field(default_factory=list)
    connections: List[Dict[str, Any]] = field(default_factory=list)
    power_domains: List[Dict[str, Any]] = field(default_factory=list)
    safety_functions: List[Dict[str, Any]] = field(default_factory=list)
    calculations: List[Dict[str, Any]] = field(default_factory=list)
    workflow_steps: List[Dict[str, Any]] = field(default_factory=list)
    validation_requirements: List[Dict[str, Any]] = field(default_factory=list)
    functional_partitions: List[Dict[str, Any]] = field(default_factory=list)
    fabric_interfaces: List[Dict[str, Any]] = field(default_factory=list)
    thermal_strategy: Dict[str, Any] = field(default_factory=dict)
    canonical_requirements: List[Dict[str, Any]] = field(default_factory=list)
    canonical_subsystems: List[Dict[str, Any]] = field(default_factory=list)
    canonical_power_sources: List[Dict[str, Any]] = field(default_factory=list)
    canonical_power_rails: List[Dict[str, Any]] = field(default_factory=list)
    mechanical_elements: List[Dict[str, Any]] = field(default_factory=list)
    firmware_modules: List[Dict[str, Any]] = field(default_factory=list)
    software_tasks: List[Dict[str, Any]] = field(default_factory=list)
    power_states: List[Dict[str, Any]] = field(default_factory=list)
    storage_architecture: Dict[str, Any] = field(default_factory=dict)
    canonical_parameters: List[Dict[str, Any]] = field(default_factory=list)
    risks: List[Dict[str, Any]] = field(default_factory=list)
    _material_ids: set = field(default_factory=set)
    _component_ids: set = field(default_factory=set)
    _connection_ids: set = field(default_factory=set)
    rails: Dict[str, str] = field(default_factory=dict)
    controller_id: str = ""
    field_source_id: str = ""

    def add_material(
        self,
        identifier: str,
        name: str,
        category: str,
        quantity: int | float,
        exact_part: str,
        why: str,
        notes: str = "",
        *,
        required: bool = True,
        external: bool = False,
        unit_cost: Optional[float] = None,
        part_search_query: str = "",
        component_requirement: Optional[Mapping[str, Any]] = None,
        selection_policy: str = "",
        preferred_candidates: Sequence[Mapping[str, Any]] = (),
        hard_constraints: Sequence[Mapping[str, Any]] = (),
        soft_constraints: Sequence[Mapping[str, Any]] = (),
        required_proof: Sequence[Mapping[str, Any]] = (),
        taxonomy: str = "",
    ) -> str:
        identifier = _token(identifier, f"mat_{len(self.materials)+1}")
        if identifier in self._material_ids:
            return identifier

        seed = {
            "id": identifier,
            "label": name,
            "pattern": taxonomy or category,
            "taxonomy": taxonomy or category,
            "quantity": max(1, int(quantity or 1)),
            "exact_part": exact_part,
            "part_search_query": str(part_search_query or ""),
            "reason": why,
            "selection_policy": selection_policy,
            "preferred_candidates": [deepcopy(dict(value)) for value in preferred_candidates if isinstance(value, Mapping)],
            "hard_constraints": [deepcopy(dict(value)) for value in hard_constraints if isinstance(value, Mapping)],
            "soft_constraints": [deepcopy(dict(value)) for value in soft_constraints if isinstance(value, Mapping)],
            "required_proof": [deepcopy(dict(value)) for value in required_proof if isinstance(value, Mapping)],
        }
        requirement_fields = _default_block_requirement_fields(seed)
        if isinstance(component_requirement, Mapping):
            explicit_contract = deepcopy(dict(component_requirement))
            requirement_fields["component_requirement"] = explicit_contract
            for key in ("selection_policy", "preferred_candidates", "hard_constraints", "soft_constraints", "required_proof", "taxonomy"):
                if key in explicit_contract:
                    requirement_fields[key] = deepcopy(explicit_contract[key])
        policy = _selection_policy_token(requirement_fields.get("selection_policy"))
        if not str(selection_policy or "").strip() and _exact_part_requested_by_user(self.prompt, exact_part):
            policy = "EXACT_REQUIRED"
            requirement_fields["selection_policy"] = policy
            preferred = [deepcopy(dict(value)) for value in requirement_fields.get("preferred_candidates") or [] if isinstance(value, Mapping)]
            if not preferred and str(exact_part or "").strip():
                preferred = [{
                    "candidate_id": f"{identifier}_user_exact",
                    "label": str(exact_part).strip(),
                    "rationale": "user_selected_exact_part",
                    "locked": True,
                }]
            else:
                for value in preferred:
                    value["locked"] = True
                    value["rationale"] = value.get("rationale") or "user_selected_exact_part"
            requirement_fields["preferred_candidates"] = preferred
            if isinstance(requirement_fields.get("component_requirement"), MutableMapping):
                requirement_fields["component_requirement"]["selection_policy"] = policy
                requirement_fields["component_requirement"]["preferred_candidates"] = deepcopy(preferred)

        # Legacy manufacturer/MPN projection is allowed only for mandatory
        # exact selection or an explicitly structured preferred identity. A
        # display label alone must never synthesize an MPN.
        manufacturer = ""
        mpn = ""
        structured_identity = None
        for preferred in requirement_fields.get("preferred_candidates") or []:
            if not isinstance(preferred, Mapping):
                continue
            identity = preferred.get("identity") if isinstance(preferred.get("identity"), Mapping) else preferred
            if isinstance(identity, Mapping) and (identity.get("manufacturer") or identity.get("canonical_manufacturer")):
                structured_identity = identity
                break
        if structured_identity is not None:
            manufacturer = str(structured_identity.get("manufacturer") or structured_identity.get("canonical_manufacturer") or "").strip()
            mpn = str(structured_identity.get("mpn") or structured_identity.get("manufacturer_part_number") or "").strip()
        # Do not derive manufacturer/MPN from an exact display expression,
        # even when the user locks it. Identity resolution owns that job. The
        # legacy exact_part field plus EXACT_REQUIRED policy preserves the
        # mandate without fabricating a commercial identifier.

        item: Dict[str, Any] = {
            "id": identifier,
            "name": name,
            "category": category,
            "quantity": quantity,
            "required": required,
            "exact_part": exact_part,
            "part_search_query": str(part_search_query or ""),
            "why": why,
            "notes": notes,
            "selected_status": "external" if external else "selected",
            "verification_status": "unverified",
            "canonical_bom_item_id": identifier,
            "physical_identity_id": identifier,
            "manufacturer": manufacturer,
            "mpn": mpn,
            "identity_evidence_state": (
                "exact_required" if policy == "EXACT_REQUIRED" and (manufacturer or mpn)
                else "reference_preferred" if requirement_fields.get("preferred_candidates")
                else "selection_required"
            ),
            "selection_policy": policy,
            "preferred_candidates": deepcopy(requirement_fields.get("preferred_candidates") or []),
            "hard_constraints": deepcopy(requirement_fields.get("hard_constraints") or []),
            "soft_constraints": deepcopy(requirement_fields.get("soft_constraints") or []),
            "required_proof": deepcopy(requirement_fields.get("required_proof") or []),
            "proof_requirements": deepcopy(requirement_fields.get("required_proof") or []),
            "taxonomy": str(requirement_fields.get("taxonomy") or category),
            "component_class": str(requirement_fields.get("taxonomy") or category),
            "component_requirement": deepcopy(requirement_fields.get("component_requirement") or {}),
            "traceability_paths": self._traceability_paths(
                identifier,
                _text(identifier, name, category, exact_part, why, notes),
                (),
            ),
        }
        if unit_cost is not None:
            item["normalized_specs"] = {"estimated_unit_cost_usd_10k": float(unit_cost)}
        self.materials.append(item)
        self._material_ids.add(identifier)
        return identifier

    def add_component(self, identifier: str, label: str, component_type: str, layer: str, role: str, part_id: str, voltage: str, pins: Sequence[str], typed_interfaces: Sequence[Mapping[str, Any]], *, quantity: int = 1, capabilities: Sequence[str] = (), external: bool = False, description: str = "", requirement_ids: Sequence[str] = (), extra: Optional[Mapping[str, Any]] = None) -> str:
        identifier = _token(identifier, f"component_{len(self.components)+1}")
        if identifier in self._component_ids:
            return identifier
        trace_paths = self._traceability_paths(
            identifier,
            _text(identifier, label, component_type, layer, role, capabilities),
            requirement_ids,
        )
        normalized_interfaces = [deepcopy(dict(item)) for item in typed_interfaces]
        for interface in normalized_interfaces:
            interface_id = str(interface.get("id") or interface.get("name") or f"{identifier}_interface")
            interface.setdefault("traceability_paths", [
                {**deepcopy(path), "path": [interface_id, identifier, *list(path.get("path") or [])[1:]]}
                for path in trace_paths
            ])
        material = next((item for item in self.materials if item.get("id") == part_id), None)
        # A material may intentionally carry no exact identity yet. Falling back
        # to the display label here used to turn requirements such as "4S LiPo
        # battery pack" into fake exact products.
        exact_part = str(material.get("exact_part") or "") if material is not None else str(label or "")
        part_search_query = str((material or {}).get("part_search_query") or "")
        manufacturer = str((material or {}).get("manufacturer") or "")
        mpn = str((material or {}).get("mpn") or "")
        requirement_contract = deepcopy((material or {}).get("component_requirement") or {})
        component: Dict[str, Any] = {
            "id": identifier,
            "label": label,
            "type": component_type,
            "category": component_type,
            "layer": layer,
            "role": role,
            "part_id": part_id,
            "bom_part_id": part_id,
            "canonical_bom_item_id": part_id,
            "exact_part": exact_part,
            "part_search_query": part_search_query,
            "manufacturer": manufacturer,
            "mpn": mpn,
            "selection_policy": str((material or {}).get("selection_policy") or requirement_contract.get("selection_policy") or ""),
            "preferred_candidates": deepcopy((material or {}).get("preferred_candidates") or requirement_contract.get("preferred_candidates") or []),
            "selection_constraints": {
                str(item.get("field")): deepcopy(item.get("expected"))
                for item in ((material or {}).get("hard_constraints") or requirement_contract.get("hard_constraints") or [])
                if isinstance(item, Mapping) and str(item.get("field") or "").strip()
            },
            "hard_constraints": deepcopy((material or {}).get("hard_constraints") or requirement_contract.get("hard_constraints") or []),
            "soft_constraints": deepcopy((material or {}).get("soft_constraints") or requirement_contract.get("soft_constraints") or []),
            "required_proof": deepcopy((material or {}).get("required_proof") or requirement_contract.get("required_proof") or []),
            "proof_requirements": deepcopy((material or {}).get("proof_requirements") or requirement_contract.get("required_proof") or []),
            "taxonomy": str((material or {}).get("taxonomy") or requirement_contract.get("taxonomy") or component_type),
            "component_class": str((material or {}).get("component_class") or requirement_contract.get("component_class") or component_type),
            "component_requirement": requirement_contract,
            "voltage": voltage,
            "interfaces": [str(item.get("name") or item.get("id") or "") for item in typed_interfaces],
            "pins": list(pins),
            "typed_interfaces": normalized_interfaces,
            "quantity": max(1, int(quantity or 1)),
            "functional_quantity": max(1, int(quantity or 1)),
            "capabilities": list(dict.fromkeys(str(value) for value in capabilities if str(value or "").strip())),
            "selected_status": "external" if external else "selected",
            "description": description or role,
            "assumptions": [],
            "constraints": [],
            "uncertainty": [],
            "verification_status": "unverified",
            "requirement_ids": list(dict.fromkeys(str(value) for value in requirement_ids if str(value or "").strip())),
            "traceability_paths": trace_paths,
            "physical_instance_representation": {
                "mode": "aggregate",
                "quantity": max(1, int(quantity or 1)),
                "component_id": identifier,
            },
        }
        type_token = _token(component_type, "component")
        if external:
            component.update({
                "is_external": True,
                "external_boundary": True,
                "physical_representation": "external_boundary",
                "commodity_specification": True,
            })
        if type_token in {"connector", "safety_switch"}:
            component["commodity_specification"] = True
            component["powered"] = False
            component["power_required"] = False
        if " + " in exact_part and type_token in {"power_distribution", "safety_logic", "protection"}:
            component["custom_designed"] = True
        if extra:
            component.update(deepcopy(dict(extra)))
        classification = classify_component_role_detailed(component)
        if classification.role:
            component["canonical_role"] = classification.role.value
            component["canonical_role_evidence"] = {
                "source": classification.evidence,
                "confidence": classification.confidence,
            }
        component["typed_interfaces"] = [
            normalize_endpoint_signal_semantics(component, interface)
            for interface in component.get("typed_interfaces") or []
        ]
        self.components.append(component)
        self._component_ids.add(identifier)
        if material is not None:
            material["requirement_ids"] = list(dict.fromkeys([
                *[str(value) for value in material.get("requirement_ids") or []],
                *component["requirement_ids"],
            ]))
            material["traceability_paths"] = [
                {**deepcopy(path), "path": [part_id, identifier, *list(path.get("path") or [])[1:]]}
                for path in trace_paths
            ]
        return identifier

    def add_connection(self, identifier: str, source: str, target: str, source_pin: str, target_pin: str, label: str, classification: str, *, protocol: str = "", conductor_count: int = 1, source_interface_id: str = "", target_interface_id: str = "", description: str = "", internal: bool = False, relationship_ids: Sequence[str] = (), extra: Optional[Mapping[str, Any]] = None) -> str:
        identifier = _token(identifier, f"connection_{len(self.connections)+1}")
        if identifier in self._connection_ids:
            return identifier
        power = classification in {"positive_power", "ground", "ac_power", "ac_return", "power", "switched_power"}
        # A safety dependency carried by GPIO is still a physical electrical
        # control conductor. Keep its cross-domain safety relationship while
        # presenting the endpoint validator with the actual electrical class.
        electrical_classification = (
            "control" if classification == "safety" and protocol else classification
        )
        kind = (
            "resource" if power
            else (
                electrical_classification
                if electrical_classification in {"control", "signal", "data", "mechanical", "thermal", "software", "safety"}
                else "data"
            )
        )
        conductors: List[str] = []
        if classification in {"positive_power", "power", "switched_power"}:
            conductors = ["positive"]
        elif classification == "ground":
            conductors = ["return"]
        elif classification == "ac_power":
            conductors = ["ac_line"]
        elif classification == "ac_return":
            conductors = ["ac_return"]
        source_component = self.component(source) or {}
        target_component = self.component(target) or {}
        inherited_paths = list(source_component.get("traceability_paths") or target_component.get("traceability_paths") or [])
        connection_paths = [
            {
                **deepcopy(path),
                "path": [identifier, source, *list(path.get("path") or [])[1:]],
                "relationship": "implements_via_connection",
            }
            for path in inherited_paths
        ]
        relation_type = {
            "positive_power": "power", "power": "power", "switched_power": "power", "ac_power": "power",
            "ground": "return_path", "ac_return": "return_path",
            "signal": "electrical_signal", "control": "electrical_signal", "data": "communication",
            "mechanical": "mechanical_mount", "safety": "safety_dependency",
            "thermal": "thermal_interface", "software": "software_dependency",
        }.get(classification, "communication" if protocol else classification or "electrical_signal")
        connection: Dict[str, Any] = {
            "id": identifier,
            "from": source,
            "to": target,
            "source_component_id": source,
            "target_component_id": target,
            "label": label,
            "interface": label,
            "wire_kind": "power" if power else (
                electrical_classification
                if electrical_classification in {"control", "signal", "data", "mechanical", "thermal", "software", "safety"}
                else "data"
            ),
            "from_pin": source_pin,
            "to_pin": target_pin,
            "source_pin": source_pin,
            "target_pin": target_pin,
            "wire": label,
            "wire_label": label,
            "net_name": label,
            "net_id": _token(label, identifier),
            "description": description or f"{source_pin} to {target_pin}",
            "kind": kind,
            "primary_kind": kind,
            "classification": electrical_classification,
            "connection_kind": electrical_classification,
            "protocol": protocol or None,
            "direction": "output",
            "compatibility_status": "compatible",
            "reason": "Deterministically instantiated from a canonical architecture pattern.",
            "assumptions": [],
            "confidence": 0.98,
            "power_conductors": conductors,
            "conductor_count": max(1, int(conductor_count or 1)),
            "internal": bool(internal),
            "connection_scope": "internal" if internal else "external",
            "relationship_ids": list(dict.fromkeys(str(value) for value in relationship_ids if str(value or "").strip())),
            "relationship_type": relation_type,
            "safety_chain_relation": classification == "safety",
            "traceability_paths": connection_paths,
            "compiler_owned": True,
            "compiler_version": PATTERN_COMPILER_VERSION,
        }
        if source_interface_id:
            connection["source_interface_id"] = source_interface_id
            connection["from_interface_id"] = source_interface_id
        if target_interface_id:
            connection["target_interface_id"] = target_interface_id
            connection["to_interface_id"] = target_interface_id
        if extra:
            connection.update(deepcopy(dict(extra)))
        self.connections.append(connection)
        self._connection_ids.add(identifier)
        return identifier

    def add_power_pair(self, source: str, target: str, source_pos: str, source_return: str, target_pos: str, target_return: str, voltage: float, rail: str, *, source_pos_iface: str = "", source_return_iface: str = "", target_pos_iface: str = "", target_return_iface: str = "") -> None:
        rail_token = _token(rail, "power")
        self.add_connection(f"{source}_to_{target}_{rail_token}_positive", source, target, source_pos, target_pos, rail, "positive_power", source_interface_id=source_pos_iface, target_interface_id=target_pos_iface)
        self.add_connection(f"{source}_to_{target}_{rail_token}_return", source, target, source_return, target_return, f"{rail}_RETURN", "ground", source_interface_id=source_return_iface, target_interface_id=target_return_iface)

    def component(self, identifier: str) -> Optional[Dict[str, Any]]:
        return next((item for item in self.components if item.get("id") == identifier), None)

    def _requirement_ids(self, context: str = "") -> List[str]:
        contract = self.planning_contract if isinstance(self.planning_contract, Mapping) else {}
        items = [
            item
            for key in ("requirements", "explicit_requirements", "derived_obligations")
            for item in contract.get(key) or []
            if isinstance(item, Mapping) and item.get("required") is not False and item.get("id")
        ]
        if context:
            tokens = _trace_tokens(context)
            matched = [
                str(item.get("id"))
                for item in items
                if tokens & _trace_tokens(_text(
                    item.get("statement"), item.get("description"), item.get("requirement"),
                    item.get("name"), item.get("label"), item.get("reason"), item.get("id"),
                ))
            ]
            if matched:
                return list(dict.fromkeys(matched))[:8]
            return []
        return list(dict.fromkeys(str(item.get("id")) for item in items))

    def _traceability_paths(self, entity_id: str, context: str, requirement_ids: Sequence[str]) -> List[Dict[str, Any]]:
        requirement_ids = list(dict.fromkeys(str(value) for value in requirement_ids if str(value or "").strip()))
        context_tokens = _trace_tokens(context)
        decisions = [
            item for item in self.selection.get("selected_decisions") or []
            if isinstance(item, Mapping) and item.get("id")
        ]
        matched_decisions = [
            item for item in decisions
            if context_tokens & _trace_tokens(_text(
                item.get("id"), item.get("selected_option"), item.get("selected_pattern"),
                item.get("rationale"), item.get("decision_slot_id"),
            ))
        ]
        if not matched_decisions:
            if "power" in context_tokens:
                matched_decisions = [item for item in decisions if item.get("id") == "decision_power"]
            elif context_tokens & {"compute", "computer", "controller", "linux", "mcu", "processor", "firmware", "programming", "service", "boot"}:
                matched_decisions = [item for item in decisions if item.get("id") == "decision_compute"]
        paths: List[Dict[str, Any]] = []
        contract = self.planning_contract if isinstance(self.planning_contract, Mapping) else {}
        derived_by_id = {
            str(item.get("id")): item
            for item in (contract.get("derived_obligations") or [])
            if isinstance(item, Mapping) and item.get("id")
        }
        for decision in matched_decisions[:4]:
            obligations = [str(value) for value in decision.get("satisfies_obligation_ids") or [] if str(value or "").strip()]
            requirements = [str(value) for value in decision.get("satisfies_requirement_ids") or [] if str(value or "").strip()]
            if obligations:
                obligation = obligations[0]
                parents = [str(value) for value in (derived_by_id.get(obligation) or {}).get("derived_from_requirement_ids") or []]
                path = [entity_id, str(decision.get("id")), obligation, *(parents[:1] or requirements[:1])]
            else:
                path = [entity_id, str(decision.get("id")), *requirements[:1]]
            paths.append({"path": path, "relationship": "implements_decision", "root_id": path[-1]})
        for requirement_id in requirement_ids:
            if any(requirement_id in (path.get("path") or []) for path in paths):
                continue
            derived = derived_by_id.get(requirement_id)
            parents = [str(value) for value in (derived or {}).get("derived_from_requirement_ids") or []]
            path = [entity_id, requirement_id, *parents[:1]]
            paths.append({
                "path": path,
                "relationship": "implements_obligation" if derived else "implements_requirement",
                "root_id": path[-1],
            })
        return paths

    def compile_power(self) -> None:
        power = self.selection["power"]
        compute = self.selection["compute"]
        pattern = power["pattern"]
        reqs = self._requirement_ids(_text("power source battery input protection distribution rails", power))
        logic_v = _float(power.get("logic_rail_v"), _float(compute.get("logic_voltage_v"), 3.3))
        sensor_v = _float(power.get("sensor_rail_v"), logic_v)
        input_v = _float(power.get("input_voltage_v"), 0.0)

        if pattern == "external_24vac_bridge_buck":
            source_mat = self.add_material("external_24vac_source", "External 24 VAC Class 2 transformer", "External Power Source", 1, power["exact_source"], "Provides isolated field energy and logic-converter input.", "External transformer is excluded from the electronics BOM unless explicitly bundled.", external=True)
            source = self.add_component("field_24vac_source", "External 24 VAC Class 2 transformer", "Power Source", "power", "Safety-listed isolated 24 VAC source", source_mat, "24 VAC", ["SEC_HOT", "SEC_COMMON"], [_iface("field_hot", "SEC_HOT", "power_source", "output", 24.0, "ac_line"), _iface("field_common", "SEC_COMMON", "ground", "passive", 0.0, "ac_common")], capabilities=["power_source", "external_source"], external=True, requirement_ids=reqs)
            self.field_source_id = source
            fuse_mat = self.add_material("field_input_protection", "24 VAC input fuse and surge protection", "Protection", 1, "Littelfuse 0451002.MRL fuse + Bourns MOV-07D470K MOV", "Clears severe faults and clamps field transients.", "Coordinate fuse rating with the 40 VA source and field wiring.", unit_cost=1.15)
            protection = self.add_component("field_input_protection", "24 VAC input fuse and surge protection", "Power Distribution", "power", "Series fuse with across-line surge clamp", fuse_mat, "24 VAC operating; protection parts rated above maximum transient", ["LINE_IN", "LINE_OUT", "COMMON"], [_iface("field_prot_in", "LINE_IN", "power_input", "input", 24.0, "protected_line_input"), _iface("field_prot_out", "LINE_OUT", "power_source", "output", 24.0, "protected_line_output"), _iface("field_prot_common", "COMMON", "ground", "passive", 0.0, "ac_common")], capabilities=["power_distribution", "protection", "passive"], requirement_ids=reqs)
            self.add_connection("field_source_to_protection_line", source, protection, "SEC_HOT", "LINE_IN", "24VAC_LINE", "ac_power", source_interface_id="field_hot", target_interface_id="field_prot_in")
            self.add_connection("field_source_to_protection_common", source, protection, "SEC_COMMON", "COMMON", "24VAC_COMMON", "ac_return", source_interface_id="field_common", target_interface_id="field_prot_common")
            self.rails["field_line_source"] = protection
            self.rails["field_common_source"] = source

            bridge_mat = self.add_material("logic_bridge", "Logic-supply bridge rectifier", "Power", 1, "Diodes Incorporated DF04M", "Rectifies the isolated 24 VAC secondary for the low-power logic converter.", "Rated for the rectified peak voltage and startup current.", unit_cost=0.28)
            bridge = self.add_component("logic_bridge", "Logic-supply bridge rectifier", "Regulator", "power", "Full-wave bridge for the logic conversion branch", bridge_mat, "24 VAC input; approximately 32 VDC no-load output", ["AC1", "AC2", "DC_POS", "DC_NEG"], [_iface("bridge_ac1", "AC1", "power_input", "input", 24.0, "ac_input"), _iface("bridge_ac2", "AC2", "ground", "passive", 0.0, "ac_return"), _iface("bridge_pos", "DC_POS", "power_source", "output", 32.0, "rectified_output"), _iface("bridge_neg", "DC_NEG", "ground", "passive", 0.0, "rectified_return")], capabilities=["regulator", "rectifier", "consumes_power", "requires_positive_supply", "requires_return"], requirement_ids=reqs)
            self.add_connection("protected_24vac_to_bridge_ac1", protection, bridge, "LINE_OUT", "AC1", "24VAC_LOGIC_BRANCH", "ac_power", source_interface_id="field_prot_out", target_interface_id="bridge_ac1")
            self.add_connection("field_common_to_bridge_ac2", source, bridge, "SEC_COMMON", "AC2", "24VAC_LOGIC_COMMON", "ac_return", source_interface_id="field_common", target_interface_id="bridge_ac2")

            buck_mat = self.add_material("logic_5v_buck", "5 V high-input-voltage buck converter", "Regulator", 1, "Texas Instruments LM5164DDAR", "Generates the protected 5 V sensor and intermediate logic rail from rectified 24 VAC.", "Include the datasheet input capacitor, inductor, diode/synchronous components, feedback divider, and output capacitors.", unit_cost=1.45)
            buck = self.add_component("logic_5v_buck", "5 V high-input-voltage buck converter", "Regulator", "power", "Generate 5 V from the rectified field input", buck_mat, "18-60 V input; 5 V output", ["VIN", "GND", "VOUT_5V"], [_iface("buck_vin", "VIN", "power_input", "input", 32.0, "converter_input"), _iface("buck_gnd", "GND", "ground", "passive", 0.0, "converter_return"), _iface("buck_5v", "VOUT_5V", "power_source", "output", 5.0, "regulated_output")], capabilities=["regulator", "consumes_power", "requires_positive_supply", "requires_return"], requirement_ids=reqs)
            self.add_power_pair(bridge, buck, "DC_POS", "DC_NEG", "VIN", "GND", 32.0, "RECTIFIED_DC", source_pos_iface="bridge_pos", source_return_iface="bridge_neg", target_pos_iface="buck_vin", target_return_iface="buck_gnd")
            self.rails["5v"] = buck

            if abs(logic_v - 5.0) > 0.2:
                ldo_mat = self.add_material("logic_3v3_regulator", f"{logic_v:g} V logic regulator", "Regulator", 1, "Texas Instruments TLV75533PDBVR", "Generates the MCU logic rail from 5 V.", "Place input/output ceramic capacitors at the regulator pins.", unit_cost=0.18)
                ldo = self.add_component("logic_3v3_regulator", f"{logic_v:g} V logic regulator", "Regulator", "power", f"Generate the {logic_v:g} V logic rail", ldo_mat, f"5 V input; {logic_v:g} V output", ["VIN_5V", "GND", "VOUT_3V3"], [_iface("ldo_vin", "VIN_5V", "power_input", "input", 5.0, "converter_input"), _iface("ldo_gnd", "GND", "ground", "passive", 0.0, "converter_return"), _iface("ldo_out", "VOUT_3V3", "power_source", "output", logic_v, "regulated_output")], capabilities=["regulator", "consumes_power", "requires_positive_supply", "requires_return"], requirement_ids=reqs)
                self.add_power_pair(buck, ldo, "VOUT_5V", "GND", "VIN_5V", "GND", 5.0, "5V_LOGIC_INPUT", source_pos_iface="buck_5v", source_return_iface="buck_gnd", target_pos_iface="ldo_vin", target_return_iface="ldo_gnd")
                self.rails["logic"] = ldo
            else:
                self.rails["logic"] = buck
            self.rails["sensor"] = buck if abs(sensor_v - 5.0) < 0.2 else self.rails["logic"]
            self.power_domains.extend([
                {"id": "field_24vac", "name": "24 VAC field domain", "source_component_ids": [source], "consumer_component_ids": [], "return_reference": "24VAC_COMMON", "positive_net_ids": ["24VAC_LINE"], "return_net_ids": ["24VAC_COMMON"]},
                {"id": "logic_5v", "name": "5 V sensor/intermediate domain", "source_component_ids": [buck], "consumer_component_ids": [], "return_reference": "LOGIC_GND", "positive_net_ids": ["5V_LOGIC"], "return_net_ids": ["LOGIC_GND"]},
                {"id": "logic_3v3", "name": f"{logic_v:g} V logic domain", "source_component_ids": [self.rails["logic"]], "consumer_component_ids": [], "return_reference": "LOGIC_GND", "positive_net_ids": ["3V3_LOGIC"], "return_net_ids": ["LOGIC_GND"]},
            ])
            return

        # Generic DC/battery/USB source and converter path.
        source_external = pattern != "battery_regulated"
        source_type = "Power Source"
        source_v = input_v or 5.0
        source_pins = ["SOURCE_POS", "SOURCE_NEG"]
        source_ifaces = [_iface("source_pos", "SOURCE_POS", "power_source", "output", source_v, "source_positive"), _iface("source_neg", "SOURCE_NEG", "ground", "passive", 0.0, "source_return")]
        source_identity = str(power.get("exact_source") or "")
        source_is_selection_requirement = bool(
            pattern == "battery_regulated"
            and re.search(r"\b(?:protected|rechargeable)\b.*\bbattery\b|\bbattery\s+pack\b", source_identity, re.I)
        )
        source_mat = self.add_material(
            "operating_source", source_identity,
            "External Power Source" if source_external else "Battery", 1,
            "" if source_is_selection_requirement else source_identity,
            "Normal operating energy source.",
            "Verify source capacity, connector, protection, and environmental ratings.",
            external=source_external, unit_cost=None if source_external else 5.5,
            part_search_query=source_identity if source_is_selection_requirement else "",
            selection_policy=str(power.get("source_selection_policy") or ("REQUIREMENT_ONLY" if source_is_selection_requirement else "")),
            preferred_candidates=power.get("source_preferred_candidates") or (),
            hard_constraints=power.get("source_hard_constraints") or (),
            taxonomy="battery" if pattern == "battery_regulated" else "power_source",
        )
        source = self.add_component("operating_source", power["exact_source"], source_type, "power", "Normal operating energy source", source_mat, f"{source_v:g} V", source_pins, source_ifaces, capabilities=["power_source"] + (["battery"] if not source_external else ["external_source"]), external=source_external, requirement_ids=reqs)
        self.field_source_id = source

        high_current_fpv = bool(
            source_v >= 12.0
            and re.search(r"\b(?:fpv|quadcopter|quadrotor|drone|5[- ]?inch)\b", self.prompt.lower())
        )
        explicit_input_protection = bool(re.search(
            r"\b(?:reverse[- ]?polarity|input protection|surge protection|transient protection|tvs|input fuse|battery fuse)\b",
            self.prompt.lower(),
        ))
        bypass_compiler_protection = high_current_fpv and not explicit_input_protection

        if bypass_compiler_protection:
            protection = source
            protected_pos_port = "SOURCE_POS"
            protected_return_port = "SOURCE_NEG"
            protected_pos_iface = "source_pos"
            protected_return_iface = "source_neg"
            self.rails["field_line_source"] = source
            self.rails["field_common_source"] = source
        else:
            protection_requirement = (
                "high-current reverse polarity MOSFET + TVS transient voltage suppressor"
                if high_current_fpv
                else "fuse + reverse polarity diode + TVS transient voltage suppressor"
            )
            protection_mat = self.add_material(
                "input_protection", "Input fuse, reverse-polarity, and transient protection", "Protection", 1, "",
                "Prevents source and wiring faults from propagating into the product.",
                "Select each protection device independently from source fault-current and surge requirements.",
                unit_cost=0.65, part_search_query=protection_requirement,
            )
            protection = self.add_component(
                "input_protection", "Input protection and distribution", "Power Distribution", "power",
                "Fuse, polarity protection, and protected source distribution", protection_mat, f"{source_v:g} V operating",
                ["VIN", "GND", "VPROTECTED"],
                [_iface("prot_vin", "VIN", "power_input", "input", source_v, "protected_input"), _iface("prot_gnd", "GND", "ground", "passive", 0.0, "source_return"), _iface("prot_out", "VPROTECTED", "power_source", "output", source_v, "protected_output")],
                capabilities=["power_distribution", "protection", "passive"], requirement_ids=reqs,
                extra={"implementation_requirement": {"kind": "implementation_requirement", "description": protection_requirement, "requires_product_selection": True, "physical_roles": (["mosfet", "tvs"] if high_current_fpv else ["fuse", "diode", "tvs"])}, "custom_designed": True},
            )
            self.add_power_pair(source, protection, "SOURCE_POS", "SOURCE_NEG", "VIN", "GND", source_v, "SOURCE_INPUT", source_pos_iface="source_pos", source_return_iface="source_neg", target_pos_iface="prot_vin", target_return_iface="prot_gnd")
            protected_pos_port = "VPROTECTED"
            protected_return_port = "GND"
            protected_pos_iface = "prot_out"
            protected_return_iface = "prot_gnd"
            self.rails["field_line_source"] = protection
            self.rails["field_common_source"] = source

        if compute.get("pattern") == "none" or pattern == "passive_or_external":
            self.rails["logic"] = protection
            self.rails["sensor"] = protection
            return

        if abs(sensor_v - logic_v) > 0.2:
            sensor_mat = self.add_material(
                "sensor_converter",
                f"{sensor_v:g} V auxiliary converter",
                "Regulator",
                1,
                "Texas Instruments TPS63070RNMR buck-boost regulator" if source_v < sensor_v else "Texas Instruments TPS62133RGTR buck regulator",
                f"Generates the {sensor_v:g} V peripheral/sensor rail.",
                "Implement the complete datasheet reference design and verify startup, ripple, efficiency, and thermal margin.",
                unit_cost=1.35,
            )
            sensor_converter = self.add_component(
                "sensor_converter",
                f"{sensor_v:g} V auxiliary converter",
                "Regulator",
                "power",
                f"Convert protected input to {sensor_v:g} V",
                sensor_mat,
                f"{source_v:g} V input; {sensor_v:g} V output",
                ["VIN", "GND", "VOUT"],
                [
                    _iface("sensor_conv_vin", "VIN", "power_input", "input", source_v, "converter_input"),
                    _iface("sensor_conv_gnd", "GND", "ground", "passive", 0.0, "converter_return"),
                    _iface("sensor_conv_out", "VOUT", "power_source", "output", sensor_v, "regulated_output"),
                ],
                capabilities=["regulator", "consumes_power", "requires_positive_supply", "requires_return"],
                requirement_ids=reqs,
            )
            self.add_power_pair(
                protection, sensor_converter, protected_pos_port, protected_return_port, "VIN", "GND", source_v,
                "PROTECTED_AUX_INPUT", source_pos_iface=protected_pos_iface, source_return_iface=protected_return_iface,
                target_pos_iface="sensor_conv_vin", target_return_iface="sensor_conv_gnd",
            )
            self.rails["sensor"] = sensor_converter
            if abs(sensor_v - 5.0) < 0.35:
                self.rails["5v"] = sensor_converter

            logic_mat = self.add_material(
                "logic_converter",
                f"{logic_v:g} V logic converter",
                "Regulator",
                1,
                "Texas Instruments TLV75533PDBVR" if sensor_v > logic_v else power["exact_converter"],
                f"Generates the {logic_v:g} V logic rail from the auxiliary rail.",
                "Implement the complete datasheet reference design and verify efficiency/thermal margin.",
                unit_cost=0.28,
            )
            converter = self.add_component(
                "logic_converter", f"{logic_v:g} V logic converter", "Regulator", "power",
                f"Convert {sensor_v:g} V to {logic_v:g} V", logic_mat,
                f"{sensor_v:g} V input; {logic_v:g} V output", ["VIN", "GND", "VOUT"],
                [
                    _iface("conv_vin", "VIN", "power_input", "input", sensor_v, "converter_input"),
                    _iface("conv_gnd", "GND", "ground", "passive", 0.0, "converter_return"),
                    _iface("conv_out", "VOUT", "power_source", "output", logic_v, "regulated_output"),
                ],
                capabilities=["regulator", "consumes_power", "requires_positive_supply", "requires_return"],
                requirement_ids=reqs,
            )
            self.add_power_pair(
                sensor_converter, converter, "VOUT", "GND", "VIN", "GND", sensor_v,
                "AUX_TO_LOGIC", source_pos_iface="sensor_conv_out", source_return_iface="sensor_conv_gnd",
                target_pos_iface="conv_vin", target_return_iface="conv_gnd",
            )
            self.rails["logic"] = converter
            self.power_domains.extend([
                {"id": "sensor", "name": f"{sensor_v:g} V peripheral domain", "source_component_ids": [sensor_converter], "consumer_component_ids": [], "return_reference": "LOGIC_GND", "positive_net_ids": [f"{sensor_v:g}V_SENSOR"], "return_net_ids": ["LOGIC_GND"]},
                {"id": "logic", "name": f"{logic_v:g} V logic domain", "source_component_ids": [converter], "consumer_component_ids": [], "return_reference": "LOGIC_GND", "positive_net_ids": [f"{logic_v:g}V_LOGIC"], "return_net_ids": ["LOGIC_GND"]},
            ])
        else:
            converter_mat = self.add_material("logic_converter", f"{logic_v:g} V logic converter", "Regulator", 1, power["exact_converter"], f"Generates the {logic_v:g} V logic rail.", "Implement the complete datasheet reference design and verify efficiency/thermal margin.", unit_cost=1.2)
            converter = self.add_component("logic_converter", f"{logic_v:g} V logic converter", "Regulator", "power", f"Convert protected input to {logic_v:g} V", converter_mat, f"{source_v:g} V input; {logic_v:g} V output", ["VIN", "GND", "VOUT"], [_iface("conv_vin", "VIN", "power_input", "input", source_v, "converter_input"), _iface("conv_gnd", "GND", "ground", "passive", 0.0, "converter_return"), _iface("conv_out", "VOUT", "power_source", "output", logic_v, "regulated_output")], capabilities=["regulator", "consumes_power", "requires_positive_supply", "requires_return"], requirement_ids=reqs)
            self.add_power_pair(protection, converter, protected_pos_port, protected_return_port, "VIN", "GND", source_v, "PROTECTED_INPUT", source_pos_iface=protected_pos_iface, source_return_iface=protected_return_iface, target_pos_iface="conv_vin", target_return_iface="conv_gnd")
            self.rails["logic"] = converter
            self.rails["sensor"] = converter
            self.power_domains.append({"id": "logic", "name": f"{logic_v:g} V logic domain", "source_component_ids": [converter], "consumer_component_ids": [], "return_reference": "LOGIC_GND", "positive_net_ids": [f"{logic_v:g}V_LOGIC"], "return_net_ids": ["LOGIC_GND"]})

    def compile_distributed_robot_power(self) -> None:
        """Create physically separate compute and motor branches.

        The generic input/protection path remains the single battery boundary;
        separate converters/conditioners downstream prevent motor transients
        and return currents from being modeled as part of the compute rail.
        """
        patterns = {
            str(block.get("pattern") or "")
            for block in self.selection.get("blocks") or []
            if isinstance(block, Mapping)
        }
        if "realtime_mcu" not in patterns:
            return
        protection = self.component("input_protection")
        if protection is None:
            return
        reqs = self._requirement_ids("separate protected compute motor rails grounding transient noise battery distribution")
        input_v = _float(self.selection.get("power", {}).get("input_voltage_v"), 24.0) or 24.0
        compute_v = 12.0 if "jetson" in str(self.selection.get("compute", {}).get("exact_part") or "").lower() else 5.0

        compute_mat = self.add_material(
            "compute_rail_converter",
            f"Independent {compute_v:g} V compute-rail converter",
            "Regulator",
            1,
            "Texas Instruments LM5146-Q1 synchronous buck + Würth 7443551220 input EMI inductor",
            "Supplies the Linux computer from a branch isolated from motor switching current.",
            "Verify load-step response, conducted emissions, thermal derating, and startup under worst-case battery voltage.",
            unit_cost=8.0,
        )
        compute_rail = self.add_component(
            "compute_rail_converter",
            f"Independent {compute_v:g} V compute-rail converter",
            "Regulator",
            "power",
            "Protected low-noise Linux compute power branch",
            compute_mat,
            f"{input_v:g} V protected input; {compute_v:g} V regulated output",
            ["VIN", "GND", "VOUT"],
            [
                _iface("compute_rail_vin", "VIN", "power_input", "input", input_v, "converter_input"),
                _iface("compute_rail_gnd", "GND", "ground", "passive", 0.0, "star_return"),
                _iface("compute_rail_out", "VOUT", "power_source", "output", compute_v, "compute_rail_output"),
            ],
            capabilities=["regulator", "compute_power_domain", "emi_filter", "consumes_power", "requires_positive_supply", "requires_return"],
            requirement_ids=reqs,
            extra={
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "grounding_contract": "Return directly to the protected star point; do not share motor phase-current paths.",
            },
        )
        self.add_power_pair(
            "input_protection", compute_rail, "VPROTECTED", "GND", "VIN", "GND", input_v,
            "PROTECTED_COMPUTE_BRANCH", source_pos_iface="prot_out", source_return_iface="prot_gnd",
            target_pos_iface="compute_rail_vin", target_return_iface="compute_rail_gnd",
        )
        self.rails["compute"] = compute_rail

        motor_mat = self.add_material(
            "motor_rail_conditioning",
            "Motor-rail fuse, TVS, reverse-energy clamp, and bulk capacitance",
            "Power Distribution",
            1,
            "Littelfuse 0298080.ZXEH MEGA fuse + SMBJ33A TVS + Panasonic EEU-FS1V222B bulk capacitor bank",
            "Creates a protected motor-only branch and contains H-bridge switching/regenerative transients.",
            "Size branch fuse, TVS energy, capacitor ripple current, and conductor gauge from measured stall and braking current.",
            unit_cost=6.0,
        )
        motor_rail = self.add_component(
            "motor_rail_conditioning",
            "Protected motor rail with transient and bulk-energy management",
            "Power Distribution",
            "power",
            "Motor-only fused distribution, transient suppression, and local energy storage",
            motor_mat,
            f"{input_v:g} V nominal motor bus",
            ["VIN", "GND", "VMOTOR", "MOTOR_RETURN"],
            [
                _iface("motor_rail_vin", "VIN", "power_input", "input", input_v, "protected_motor_input"),
                _iface("motor_rail_gnd", "GND", "ground", "passive", 0.0, "star_return_input"),
                _iface("motor_rail_out", "VMOTOR", "power_source", "output", input_v, "conditioned_motor_output"),
                _iface("motor_rail_return", "MOTOR_RETURN", "ground", "passive", 0.0, "motor_return_output"),
            ],
            capabilities=["power_distribution", "motor_power_domain", "bulk_capacitance", "transient_suppression", "branch_fuse", "passive"],
            requirement_ids=reqs,
            extra={
                "power_requirements": {"requires_positive_supply": False, "requires_return": False},
                "motor_noise_constraints": [
                    "twist each motor lead pair and keep it physically separated from encoder and camera wiring",
                    "route driver and motor returns directly to the motor star point",
                    "join motor and compute references only at the protected source/star boundary",
                    "verify conducted and radiated emissions during stall, PWM edges, and regenerative braking",
                ],
            },
        )
        self.add_power_pair(
            "input_protection", motor_rail, "VPROTECTED", "GND", "VIN", "GND", input_v,
            "PROTECTED_MOTOR_BRANCH", source_pos_iface="prot_out", source_return_iface="prot_gnd",
            target_pos_iface="motor_rail_vin", target_return_iface="motor_rail_gnd",
        )
        self.rails["motor"] = motor_rail
        self.power_domains.extend([
            {
                "id": "compute_rail", "name": f"Independent {compute_v:g} V compute domain",
                "source_component_ids": [compute_rail], "consumer_component_ids": [],
                "return_reference": "COMPUTE_STAR_RETURN", "positive_net_ids": ["COMPUTE_RAIL"],
                "return_net_ids": ["COMPUTE_STAR_RETURN"], "relationship_type": "power",
            },
            {
                "id": "motor_rail", "name": f"Protected {input_v:g} V motor domain",
                "source_component_ids": [motor_rail], "consumer_component_ids": [],
                "return_reference": "MOTOR_STAR_RETURN", "positive_net_ids": ["MOTOR_RAIL"],
                "return_net_ids": ["MOTOR_STAR_RETURN"], "relationship_type": "power",
                "noise_isolation_from": ["compute_rail"],
            },
        ])

    def compile_compute(self) -> None:
        compute = self.selection["compute"]
        if compute["pattern"] == "none":
            return
        reqs = self._requirement_ids(_text("compute controller processor linux mcu real time", compute))
        logic_v = _float(compute.get("io_voltage_v"), _float(compute.get("logic_voltage_v"), 3.3))
        core_v = _float(compute.get("core_voltage_v"), logic_v)
        distributed_robot = any(
            str(block.get("pattern") or "") == "realtime_mcu"
            for block in self.selection.get("blocks") or []
            if isinstance(block, Mapping)
        )
        supply_v = (
            12.0 if distributed_robot and compute.get("pattern") == "linux_sbc" and "jetson" in str(compute.get("exact_part") or "").lower()
            else _float(self.selection.get("power", {}).get("logic_rail_v"), core_v if compute.get("pattern") in {"fpga", "fpga_soc"} else logic_v)
        )
        material = self.add_material("compute", "Primary compute/controller", "Controller", 1, compute["exact_part"], compute["reason"], "Include production programming/test access, reset, boot strapping, local decoupling, and watchdog configuration.", unit_cost=2.25 if compute["pattern"] in {"wireless_mcu", "ultra_low_power_mcu"} else 1.65)
        if compute["pattern"] == "linux_sbc":
            supply_pin = "VIN_COMPUTE" if abs(supply_v - 5.0) > 0.2 else "5V"
            pins = [supply_pin, "GND", "RESET_N", "I2C_SDA", "I2C_SCL", "SPI_SCK", "SPI_MOSI", "SPI_MISO", "SPI_CS", "UART_TX", "UART_RX", "GPIO", "USB_VBUS", "USB_D+", "USB_D-"]
            ctype, layer = "Computer", "compute"
        elif compute["pattern"] in {"fpga", "fpga_soc"}:
            pins = ["VCCINT", "GND", "RESET_N", "JTAG", "GPIO", "SPI_SCK", "SPI_MOSI", "SPI_MISO", "SPI_CS", "UART_TX", "UART_RX"]
            ctype, layer = "Controller", "compute"
        else:
            pins = ["VDD", "GND", "RESET_N", "SWDIO", "SWCLK", "GPIO", "ADC", "I2C_SDA", "I2C_SCL", "SPI_SCK", "SPI_MOSI", "SPI_MISO", "SPI_CS", "UART_TX", "UART_RX", "USB_VBUS", "USB_D+", "USB_D-", "CAN_TX", "CAN_RX"]
            ctype, layer = "Controller", "compute"
        ifaces = [
            _iface("compute_vdd", pins[0], "power_input", "input", supply_v, "power_input"),
            _iface("compute_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
            _iface("compute_reset", "RESET_N", "control", "input", logic_v, "reset_input", "gpio"),
            _iface("compute_gpio_out", "GPIO", "control", "output", logic_v, "gpio_output", "gpio"),
            _iface("compute_gpio_in", "GPIO", "control", "input", logic_v, "gpio_input", "gpio"),
            _iface("compute_adc", "ADC", "analog", "input", logic_v, "analog_input", "analog"),
            _iface("compute_i2c_sda", "I2C_SDA", "data", "bidirectional", logic_v, "i2c_sda", "i2c"),
            _iface("compute_i2c_scl", "I2C_SCL", "data", "output", logic_v, "i2c_scl", "i2c"),
            _iface("compute_spi_sck", "SPI_SCK", "data", "output", logic_v, "spi_clock", "spi"),
            _iface("compute_spi_mosi", "SPI_MOSI", "data", "output", logic_v, "spi_mosi", "spi"),
            _iface("compute_spi_miso", "SPI_MISO", "data", "input", logic_v, "spi_miso", "spi"),
            _iface("compute_spi_cs", "SPI_CS", "control", "output", logic_v, "spi_chip_select", "spi"),
            _iface("compute_uart_tx", "UART_TX", "data", "output", logic_v, "uart_tx", "uart"),
            _iface("compute_uart_rx", "UART_RX", "data", "input", logic_v, "uart_rx", "uart"),
            _iface("compute_usb_vbus", "USB_VBUS", "power_source" if compute["pattern"] == "linux_sbc" else "power_input", "output" if compute["pattern"] == "linux_sbc" else "input", 5.0, "usb_vbus", "usb"),
            _iface("compute_usb_dp", "USB_D+", "data", "bidirectional", None, "usb_dp", "usb"),
            _iface("compute_usb_dm", "USB_D-", "data", "bidirectional", None, "usb_dm", "usb"),
            _iface("compute_can_tx", "CAN_TX", "data", "output", logic_v, "can_tx", "can"),
            _iface("compute_can_rx", "CAN_RX", "data", "input", logic_v, "can_rx", "can"),
        ]
        # Do not advertise protocol endpoints that the selected compute tier
        # does not physically expose. Phantom CAN/ADC/reset interfaces caused
        # downstream normalizers to invent adapters and blockers.
        pin_set = set(pins)
        ifaces = [interface for interface in ifaces if str(interface.get("pin") or interface.get("name") or "") in pin_set]
        capabilities = ["controller", "protocol_host", "consumes_power", "requires_positive_supply", "requires_return", "safety_control"]
        if compute["pattern"] in {"wireless_mcu", "ultra_low_power_mcu"} and any(term in compute["exact_part"].lower() for term in ("esp32", "nrf")):
            capabilities.extend(["wireless", "wifi" if "esp32" in compute["exact_part"].lower() else "ble"])
        compute_voltage = (
            f"{supply_v:g} V core; banked {logic_v:g} V default I/O"
            if compute["pattern"] in {"fpga", "fpga_soc"}
            else (f"{supply_v:g} V operating supply; {logic_v:g} V logic" if abs(supply_v - logic_v) > 0.05 else f"{logic_v:g} V logic and operating supply")
        )
        controller = self.add_component(
            "primary_controller",
            compute["exact_part"],
            ctype,
            layer,
            compute["reason"],
            material,
            compute_voltage,
            pins,
            ifaces,
            capabilities=capabilities,
            requirement_ids=reqs,
            extra={
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "architecture_pattern": compute["pattern"],
                "logic_voltage_v": logic_v,
                "io_voltage_v": logic_v,
                "core_voltage_v": core_v,
                "operating_supply_voltage_v": supply_v,
                "banked_io": compute["pattern"] in {"fpga", "fpga_soc"},
            },
        )
        self.controller_id = controller
        if compute["pattern"] in {"fpga", "fpga_soc"}:
            # VCCINT is the core rail.  VCCAUX and each external protocol bank
            # are separate supplies; the compiler materializes them rather
            # than pretending the core voltage is a universal logic level.
            aux_v = 1.8
            aux_pin, aux_iface = self._ensure_fpga_vcco(aux_v)
            if aux_pin:
                controller_item = self.component(controller) or {}
                controller_item["fpga_aux_supply_interface_id"] = aux_iface
            self._ensure_fpga_vcco(logic_v)
        rail = self.rails.get("compute") if distributed_robot else self.rails.get("logic")
        rail = rail or self.rails.get("logic")
        rail_component = self.component(rail) if rail else None
        if rail_component:
            source_pin = "VOUT_3V3" if "VOUT_3V3" in rail_component.get("pins", []) else ("VOUT" if "VOUT" in rail_component.get("pins", []) else "VOUT_5V")
            source_iface = "ldo_out" if source_pin == "VOUT_3V3" else ("conv_out" if source_pin == "VOUT" else "buck_5v")
            source_return = "GND"
            target_pin = pins[0]
            self.add_power_pair(rail, controller, source_pin, source_return, target_pin, "GND", supply_v, f"{supply_v:g}V_COMPUTE", source_pos_iface=source_iface, target_pos_iface="compute_vdd", target_return_iface="compute_gnd")
        for domain in self.power_domains:
            if domain.get("id") in ({"compute_rail"} if distributed_robot else {"logic", "logic_3v3"}):
                domain.setdefault("consumer_component_ids", []).append(controller)

        # Programming access is a manufacturing/service contract, not an active
        # operating component. Keep it in the BOM/workflow to avoid tool nodes.
        self.add_material("programming_test_access", "Programming and production-test pads", "Support", 1, "Tag-Connect TC2030-IDC-NL footprint or pogo-pad fixture", "Supports firmware programming, serial identity, boundary checks, and end-of-line test.", "The external programmer/fixture is not part of the operating graph.", unit_cost=0.10)

    def _rail_for_voltage(self, voltage: float) -> Tuple[str, str, str, str]:
        """Return the compiler-owned source whose *output* matches ``voltage``.

        Rail choice is based on typed output endpoints, never on dictionary
        insertion order.  This prevents a 5 V auxiliary rail from feeding a
        3.3 V input merely because it was stored as ``sensor`` and prevents the
        protected battery source from bypassing the logic regulator.
        """
        requested = float(voltage or 0.0)
        candidate_ids: List[str] = []
        preferred_keys: List[str] = []
        logic_v = _float(self.selection.get("power", {}).get("logic_rail_v"), 0.0)
        sensor_v = _float(self.selection.get("power", {}).get("sensor_rail_v"), 0.0)
        input_v = _float(self.selection.get("power", {}).get("input_voltage_v"), 0.0)
        if abs(requested - logic_v) <= 0.05:
            preferred_keys.append("logic")
        if abs(requested - sensor_v) <= 0.05:
            preferred_keys.append("sensor")
        if abs(requested - 5.0) <= 0.05:
            preferred_keys.append("5v")
        if abs(requested - input_v) <= max(0.10, abs(input_v) * 0.015):
            preferred_keys.append("field_line_source")
        preferred_keys.extend(["logic", "sensor", "5v", "field_line_source"])
        for key in preferred_keys:
            component_id = self.rails.get(key)
            if component_id and component_id not in candidate_ids:
                candidate_ids.append(component_id)
        # On-demand FPGA VCCO/VCCAUX rails use voltage-qualified keys such as
        # ``rail_1v8``. Include every compiler-owned rail after the preferred
        # aliases so exact-voltage lookup can find those regulators.
        for component_id in self.rails.values():
            if component_id and component_id not in candidate_ids:
                candidate_ids.append(component_id)

        matches: List[Tuple[float, int, str, str, str, str]] = []
        for priority, component_id in enumerate(candidate_ids):
            item = self.component(component_id) or {}
            interfaces = [
                interface for interface in item.get("typed_interfaces", [])
                if isinstance(interface, Mapping)
            ]
            output_interfaces = [
                interface for interface in interfaces
                if str(interface.get("direction") or "").lower() == "output"
                and str(interface.get("interface_kind") or interface.get("kind") or "").lower()
                in {"power_source", "power_output", "resource"}
            ]
            for interface in output_interfaces:
                domain = interface.get("operating_voltage_domain")
                if domain in (None, ""):
                    domain = interface.get("voltage_domain")
                actual = _float(domain, float("nan"))
                if math.isnan(actual):
                    provided = interface.get("provided_properties") or {}
                    actual = _float(provided.get("voltage_v"), float("nan")) if isinstance(provided, Mapping) else float("nan")
                if math.isnan(actual):
                    continue
                pin = str(interface.get("pin") or interface.get("name") or "VOUT")
                interface_id = str(interface.get("id") or "")
                return_interface = next(
                    (
                        candidate for candidate in interfaces
                        if str(candidate.get("interface_kind") or candidate.get("kind") or "").lower() in {"ground", "return"}
                        or str(candidate.get("current_role") or "").lower() == "return"
                    ),
                    None,
                )
                return_pin = str((return_interface or {}).get("pin") or (return_interface or {}).get("name") or "GND")
                matches.append((abs(actual - requested), priority, component_id, pin, return_pin, interface_id))

        tolerance = max(0.08, abs(requested) * 0.025)
        exact = [entry for entry in matches if entry[0] <= tolerance]
        if exact:
            _, _, component_id, pin, return_pin, interface_id = min(exact)
            return component_id, pin, return_pin, interface_id

        # No voltage-compatible compiler rail exists. Return no source rather
        # than silently wiring an incompatible domain; the caller or pattern
        # compiler must instantiate the required converter explicitly.
        return "", "", "", ""

    def _voltage_tag(self, voltage: float) -> str:
        value = f"{float(voltage):g}".replace("-", "m").replace(".", "v")
        return value or "0"

    def _is_fpga_compute(self) -> bool:
        return str(self.selection.get("compute", {}).get("pattern") or "") in {"fpga", "fpga_soc"}

    def _component_interface_voltage(self, component_id: str, protocol: str = "") -> float:
        component = self.component(component_id) or {}
        candidates: List[float] = []
        for interface in component.get("typed_interfaces") or []:
            if not isinstance(interface, Mapping):
                continue
            if protocol and str(interface.get("protocol") or "") not in {"", protocol}:
                continue
            if str(interface.get("interface_kind") or interface.get("kind") or "") in {"power_input", "power_source", "ground"}:
                continue
            value = interface.get("operating_voltage_domain")
            if value in (None, ""):
                value = interface.get("voltage_domain")
            numeric = _float(value, 0.0)
            if numeric > 0:
                candidates.append(numeric)
        if candidates:
            return max(candidates)
        return _float(component.get("logic_voltage_v"), 0.0) or _float(component.get("operating_supply_voltage_v"), 0.0)

    def _ensure_voltage_rail(self, voltage: float) -> Tuple[str, str, str, str]:
        requested = float(voltage or 0.0)
        existing = self._rail_for_voltage(requested)
        if existing[0] or requested <= 0:
            return existing

        # Select the lowest compiler-owned upstream rail above the requested
        # voltage.  This keeps on-demand FPGA VCCO/VCCAUX rails deterministic
        # and avoids cascading every bank directly from the raw input source.
        candidates: List[Tuple[float, str, str, str, str]] = []
        for component in self.components:
            component_id = str(component.get("id") or "")
            interfaces = [item for item in component.get("typed_interfaces") or [] if isinstance(item, Mapping)]
            return_iface = next(
                (
                    item for item in interfaces
                    if str(item.get("interface_kind") or item.get("kind") or "") in {"ground", "return"}
                    or str(item.get("current_role") or "") == "return"
                ),
                {},
            )
            for interface in interfaces:
                if str(interface.get("direction") or "") != "output":
                    continue
                if str(interface.get("interface_kind") or interface.get("kind") or "") not in {"power_source", "power_output", "resource"}:
                    continue
                actual = _float(interface.get("operating_voltage_domain"), 0.0) or _float(interface.get("voltage_domain"), 0.0)
                if actual <= requested + 0.08:
                    continue
                candidates.append((actual - requested, component_id, str(interface.get("pin") or interface.get("name") or "VOUT"), str(return_iface.get("pin") or return_iface.get("name") or "GND"), str(interface.get("id") or "")))
        if not candidates:
            return "", "", "", ""
        _delta, upstream, upstream_pin, upstream_return, upstream_iface = min(candidates)
        upstream_component = self.component(upstream) or {}
        upstream_voltage = requested + _delta
        tag = self._voltage_tag(requested)
        regulator_id = f"rail_{tag}_regulator"
        if not self.component(regulator_id):
            exact_part = (
                "Texas Instruments TPS7A2018PDBVR"
                if requested <= 1.9
                else "Texas Instruments TPS62162DSGR"
            )
            material = self.add_material(
                regulator_id,
                f"{requested:g} V auxiliary rail regulator",
                "Regulator",
                1,
                exact_part,
                f"Generates a dedicated {requested:g} V FPGA/peripheral rail.",
                "Verify sequencing, startup ramp, current margin, decoupling, and FPGA vendor rail-order requirements.",
                unit_cost=0.35,
            )
            self.add_component(
                regulator_id,
                f"{requested:g} V auxiliary rail regulator",
                "Regulator",
                "power",
                f"Generate the dedicated {requested:g} V rail from {upstream_voltage:g} V",
                material,
                f"{upstream_voltage:g} V input; {requested:g} V output",
                ["VIN", "GND", "VOUT"],
                [
                    _iface(f"{regulator_id}_vin", "VIN", "power_input", "input", upstream_voltage, "converter_input"),
                    _iface(f"{regulator_id}_gnd", "GND", "ground", "passive", 0.0, "converter_return"),
                    _iface(f"{regulator_id}_out", "VOUT", "power_source", "output", requested, "regulated_output"),
                ],
                capabilities=["regulator", "consumes_power", "requires_positive_supply", "requires_return"],
                requirement_ids=self._requirement_ids(),
                extra={
                    "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                    "operating_protocol": "power",
                    "input_voltage_v": upstream_voltage,
                    "output_voltage_v": requested,
                },
            )
            self.add_power_pair(
                upstream,
                regulator_id,
                upstream_pin,
                upstream_return,
                "VIN",
                "GND",
                upstream_voltage,
                f"{upstream_voltage:g}V_TO_{requested:g}V",
                source_pos_iface=upstream_iface,
                target_pos_iface=f"{regulator_id}_vin",
                target_return_iface=f"{regulator_id}_gnd",
            )
            self.rails[f"rail_{tag}"] = regulator_id
            self.power_domains.append({
                "id": f"rail_{tag}",
                "name": f"{requested:g} V auxiliary domain",
                "source_component_ids": [regulator_id],
                "consumer_component_ids": [],
                "return_reference": "LOGIC_GND",
                "positive_net_ids": [f"{requested:g}V_AUX"],
                "return_net_ids": ["LOGIC_GND"],
            })
        return self._rail_for_voltage(requested)

    def _ensure_fpga_vcco(self, voltage: float) -> Tuple[str, str]:
        if not self._is_fpga_compute() or not self.controller_id:
            return "", ""
        requested = float(voltage or 0.0)
        tag = self._voltage_tag(requested)
        pin = f"VCCO_{tag.upper()}"
        interface_id = f"compute_vcco_{tag}"
        controller = self.component(self.controller_id)
        if controller is None:
            return "", ""
        self._append_component_interface(
            self.controller_id,
            _iface(interface_id, pin, "power_input", "input", requested, "fpga_io_bank_supply"),
        )
        source, source_pin, source_return, source_iface = self._ensure_voltage_rail(requested)
        connection_id = f"{source}_to_{self.controller_id}_{interface_id}" if source else ""
        if source and connection_id not in self._connection_ids:
            self.add_power_pair(
                source,
                self.controller_id,
                source_pin,
                source_return,
                pin,
                "GND",
                requested,
                f"FPGA_VCCO_{tag.upper()}",
                source_pos_iface=source_iface,
                target_pos_iface=interface_id,
                target_return_iface="compute_gnd",
            )
        return pin, interface_id

    def _ensure_controller_io_interface(self, protocol: str, role: str, direction: str, voltage: float, prefix: str, pin_base: str, kind: str = "data") -> Tuple[str, str]:
        if not self.controller_id:
            return pin_base, ""
        if not self._is_fpga_compute():
            static = {
                ("i2c", "sda"): "compute_i2c_sda",
                ("i2c", "scl"): "compute_i2c_scl",
                ("spi", "sck"): "compute_spi_sck",
                ("spi", "mosi"): "compute_spi_mosi",
                ("spi", "miso"): "compute_spi_miso",
                ("uart", "tx"): "compute_uart_tx",
                ("uart", "rx"): "compute_uart_rx",
                ("gpio", "output"): "compute_gpio_out",
                ("gpio", "input"): "compute_gpio_in",
                ("gpio", "reset"): "compute_reset",
            }.get((protocol, role), "")
            return pin_base, static
        requested = float(voltage or _float(self.selection.get("compute", {}).get("io_voltage_v"), 3.3) or 3.3)
        self._ensure_fpga_vcco(requested)
        tag = self._voltage_tag(requested)
        prefix_token = _token(prefix, "io")
        shared_role = role in {"sda", "scl", "sck", "mosi", "miso"}
        suffix = f"{protocol}_{role}_{tag}" if shared_role else f"{protocol}_{role}_{tag}_{prefix_token}"
        interface_id = f"compute_{suffix}"
        pin = f"{pin_base}_{tag.upper()}" if shared_role else f"{pin_base}_{tag.upper()}_{prefix_token.upper()}"
        interface = _iface(interface_id, pin, kind, direction, requested, role, protocol)
        interface.update({
            "io_bank_voltage_v": requested,
            "io_bank_id": f"vcco_{tag}",
            "compiler_owned": True,
        })
        self._append_component_interface(self.controller_id, interface)
        return pin, interface_id

    def _ensure_controller_custom_interface(
        self,
        interface_id: str,
        pin: str,
        *,
        kind: str = "data",
        direction: str = "bidirectional",
        voltage: Optional[float] = None,
        role: str = "",
        protocol: str = "",
        extra: Optional[Mapping[str, Any]] = None,
    ) -> str:
        """Create one stable compiler-owned controller interface.

        High-speed camera, PCIe, display, and internal fabric contracts are not
        generic GPIO.  Keeping them first-class prevents normalizers from
        attaching them to an arbitrary low-speed endpoint or applying the FPGA
        core rail as a signal voltage.
        """
        if not self.controller_id:
            return ""
        controller = self.component(self.controller_id)
        if controller is None:
            return ""
        if pin not in controller.setdefault("pins", []):
            controller["pins"].append(pin)
        interfaces = controller.setdefault("typed_interfaces", [])
        existing = next((item for item in interfaces if str(item.get("id") or "") == interface_id), None)
        if existing is None:
            interface = _iface(interface_id, pin, kind, direction, voltage, role, protocol)
            interface["compiler_owned"] = True
            interface["traceability_paths"] = [
                {
                    **deepcopy(path),
                    "path": [interface_id, self.controller_id, *list(path.get("path") or [])[1:]],
                }
                for path in controller.get("traceability_paths") or []
                if isinstance(path, Mapping)
            ]
            if extra:
                interface.update(deepcopy(dict(extra)))
            interfaces.append(interface)
            controller.setdefault("interfaces", []).append(pin)
        return interface_id

    def _add_power_to(self, component_id: str, voltage: float, target_pos: str = "VCC", target_return: str = "GND", target_pos_iface: str = "", target_return_iface: str = "") -> None:
        source, source_pos, source_return, source_iface = self._rail_for_voltage(voltage)
        if not source:
            source, source_pos, source_return, source_iface = self._ensure_voltage_rail(voltage)
        if source:
            self.add_power_pair(source, component_id, source_pos, source_return, target_pos, target_return, voltage, f"{voltage:g}V_{_token(component_id).upper()}", source_pos_iface=source_iface, target_pos_iface=target_pos_iface, target_return_iface=target_return_iface)

    def _add_i2c_bundle(self, component_id: str, prefix: str) -> None:
        if not self.controller_id:
            return
        device_v = self._component_interface_voltage(component_id, "i2c") or _float(self.selection.get("compute", {}).get("io_voltage_v"), 3.3)
        if self._is_fpga_compute():
            sda_pin, sda_iface = self._ensure_controller_io_interface("i2c", "sda", "bidirectional", device_v, prefix, "I2C_SDA")
            scl_pin, scl_iface = self._ensure_controller_io_interface("i2c", "scl", "output", device_v, prefix, "I2C_SCL")
            bus_id = f"i2c_primary_controller_{self._voltage_tag(device_v)}"
        else:
            sda_pin, sda_iface = "I2C_SDA", "compute_i2c_sda"
            scl_pin, scl_iface = "I2C_SCL", "compute_i2c_scl"
            bus_id = "i2c_primary_controller"
        extra = {"bus_id": bus_id, "compiler_owned_bus": True}
        self.add_connection(
            f"{prefix}_i2c_sda",
            component_id,
            self.controller_id,
            "SDA",
            sda_pin,
            f"I2C_SDA_{prefix.upper()}",
            "data",
            protocol="i2c",
            source_interface_id=f"{prefix}_sda",
            target_interface_id=sda_iface,
            extra={**extra, "signal_roles": ["SDA"]},
        )
        self.add_connection(
            f"{prefix}_i2c_scl",
            self.controller_id,
            component_id,
            scl_pin,
            "SCL",
            f"I2C_SCL_{prefix.upper()}",
            "data",
            protocol="i2c",
            source_interface_id=scl_iface,
            target_interface_id=f"{prefix}_scl",
            extra={**extra, "signal_roles": ["SCL"]},
        )

    def _add_spi_bundle(self, component_id: str, prefix: str) -> None:
        if not self.controller_id:
            return

        prefix_token = _token(prefix, component_id)
        prefix_upper = prefix_token.upper()
        device_v = self._component_interface_voltage(component_id, "spi") or _float(self.selection.get("compute", {}).get("io_voltage_v"), 3.3)
        voltage_tag = self._voltage_tag(device_v)
        bus_id = f"spi_primary_controller_{voltage_tag}" if self._is_fpga_compute() else "spi_primary_controller"

        if self._is_fpga_compute():
            sck_pin, sck_iface = self._ensure_controller_io_interface("spi", "sck", "output", device_v, prefix_token, "SPI_SCK")
            mosi_pin, mosi_iface = self._ensure_controller_io_interface("spi", "mosi", "output", device_v, prefix_token, "SPI_MOSI")
            miso_pin, miso_iface = self._ensure_controller_io_interface("spi", "miso", "input", device_v, prefix_token, "SPI_MISO")
            cs_pin, cs_interface_id = self._ensure_controller_io_interface("spi", "cs", "output", device_v, prefix_token, "SPI_CS", kind="control")
        else:
            sck_pin, sck_iface = "SPI_SCK", "compute_spi_sck"
            mosi_pin, mosi_iface = "SPI_MOSI", "compute_spi_mosi"
            miso_pin, miso_iface = "SPI_MISO", "compute_spi_miso"
            cs_pin = f"SPI_CS_{prefix_upper}"
            cs_interface_id = f"compute_spi_cs_{prefix_token}"
            logic_v = _float(self.selection.get("compute", {}).get("logic_voltage_v"), 3.3)
            cs_interface = _iface(cs_interface_id, cs_pin, "control", "output", logic_v, "spi_chip_select", "spi")
            cs_interface.update({"bus_id": bus_id, "chip_select_id": cs_pin, "inactive_state": "high", "compiler_owned": True})
            self._append_component_interface(self.controller_id, cs_interface)

        shared_bus = {"bus_id": bus_id, "compiler_owned_bus": True}
        self.add_connection(
            f"{prefix_token}_spi_sck", self.controller_id, component_id,
            sck_pin, "SCK", "SPI_SCK", "data", protocol="spi",
            source_interface_id=sck_iface, target_interface_id=f"{prefix_token}_sck",
            extra={**shared_bus, "signal_roles": ["SCK"]},
        )
        self.add_connection(
            f"{prefix_token}_spi_mosi", self.controller_id, component_id,
            mosi_pin, "MOSI", "SPI_MOSI", "data", protocol="spi",
            source_interface_id=mosi_iface, target_interface_id=f"{prefix_token}_mosi",
            extra={**shared_bus, "signal_roles": ["MOSI"]},
        )
        self.add_connection(
            f"{prefix_token}_spi_miso", component_id, self.controller_id,
            "MISO", miso_pin, "SPI_MISO", "data", protocol="spi",
            source_interface_id=f"{prefix_token}_miso", target_interface_id=miso_iface,
            extra={**shared_bus, "signal_roles": ["MISO"]},
        )
        self.add_connection(
            f"{prefix_token}_spi_cs", self.controller_id, component_id,
            cs_pin, "CS", cs_pin, "control", protocol="spi",
            source_interface_id=cs_interface_id, target_interface_id=f"{prefix_token}_cs",
            extra={
                **shared_bus,
                "signal_roles": ["CS"],
                "chip_select_id": cs_pin,
                "inactive_chip_select_state": "high",
            },
        )

    def _add_uart_bundle(self, component_id: str, prefix: str) -> None:
        if not self.controller_id:
            return
        device_v = self._component_interface_voltage(component_id, "uart") or _float(self.selection.get("compute", {}).get("io_voltage_v"), 3.3)
        if self._is_fpga_compute():
            tx_pin, tx_iface = self._ensure_controller_io_interface("uart", "tx", "output", device_v, prefix, "UART_TX")
            rx_pin, rx_iface = self._ensure_controller_io_interface("uart", "rx", "input", device_v, prefix, "UART_RX")
        else:
            tx_pin, tx_iface = "UART_TX", "compute_uart_tx"
            rx_pin, rx_iface = "UART_RX", "compute_uart_rx"
        self.add_connection(f"{prefix}_uart_tx", self.controller_id, component_id, tx_pin, "RX", f"UART_TX_{prefix.upper()}", "data", protocol="uart", source_interface_id=tx_iface, target_interface_id=f"{prefix}_rx")
        self.add_connection(f"{prefix}_uart_rx", component_id, self.controller_id, "TX", rx_pin, f"UART_RX_{prefix.upper()}", "data", protocol="uart", source_interface_id=f"{prefix}_tx", target_interface_id=rx_iface)

    def _block_requirement_ids(self, block: Mapping[str, Any]) -> List[str]:
        return list(dict.fromkeys([
            *[str(value) for value in block.get("satisfies_requirement_ids") or []],
            *[str(value) for value in block.get("satisfies_obligation_ids") or []],
            *self._requirement_ids(_text(
                block.get("id"), block.get("label"), block.get("reason"),
                block.get("pattern"), block.get("protocol"),
            )),
        ]))

    def compile_distributed_robot_subsystems(self) -> None:
        handlers = {
            "realtime_mcu": self._compile_robot_mcu,
            "high_bandwidth_camera_bank": self._compile_robot_cameras,
            "interprocessor_transport": self._compile_robot_transport,
            "robot_motor_driver_bank": self._compile_robot_motor_driver,
            "dc_motor_load_bank": self._compile_robot_motors,
            "quadrature_encoder_bank": self._compile_robot_encoders,
            "emergency_stop_chain": self._compile_robot_estop,
            "active_compute_cooling": self._compile_robot_cooling,
            "software_services": self._compile_robot_software,
        }
        for block in self.selection.get("blocks") or []:
            if not isinstance(block, Mapping):
                continue
            handler = handlers.get(str(block.get("pattern") or ""))
            if handler:
                handler(block, self._block_requirement_ids(block))

    def _compile_robot_mcu(self, block: Mapping[str, Any], reqs: Sequence[str]) -> None:
        bid = _token(block.get("id"), "realtime_mcu")
        mat = self.add_material(
            bid, str(block.get("label") or "Independent real-time MCU"), "Controller", 1,
            str(block.get("exact_part") or "STMicroelectronics STM32G474RET6"),
            str(block.get("reason") or "Owns deterministic control independently of Linux."),
            "Include watchdog, brownout reset, boot-disabled outputs, SWD access, and local decoupling.",
            unit_cost=8.0,
        )
        component = self.add_component(
            bid, str(block.get("label") or "Independent real-time MCU"), "Controller", "compute",
            str(block.get("reason") or "Independent deterministic controller"), mat,
            "3.3 V operating and I/O supply",
            [
                "VDD", "GND", "USB_VBUS_DETECT", "USB_D+", "USB_D-", "UART_TX", "UART_RX", "CAN_TX", "CAN_RX",
                "MOTOR_PWM[1..4]", "MOTOR_DIR[1..4]", "MOTOR_ENABLE[1..4]",
                "ENC_A[1..4]", "ENC_B[1..4]", "ESTOP_MONITOR", "DRIVER_FAULT[1..4]",
            ],
            [
                _iface(f"{bid}_vdd", "VDD", "power_input", "input", 3.3, "power_input"),
                _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                _iface(f"{bid}_usb_vbus", "USB_VBUS_DETECT", "control", "input", 5.0, "usb_vbus_detect", "usb"),
                _iface(f"{bid}_usb_dp", "USB_D+", "data", "bidirectional", None, "usb_dp", "usb"),
                _iface(f"{bid}_usb_dm", "USB_D-", "data", "bidirectional", None, "usb_dm", "usb"),
                _iface(f"{bid}_uart_tx", "UART_TX", "data", "output", 3.3, "uart_tx", "uart"),
                _iface(f"{bid}_uart_rx", "UART_RX", "data", "input", 3.3, "uart_rx", "uart"),
                _iface(f"{bid}_can_tx", "CAN_TX", "data", "output", 3.3, "can_tx", "can"),
                _iface(f"{bid}_can_rx", "CAN_RX", "data", "input", 3.3, "can_rx", "can"),
                _iface(f"{bid}_motor_pwm", "MOTOR_PWM[1..4]", "control", "output", 3.3, "motor_pwm", "pwm"),
                _iface(f"{bid}_motor_dir", "MOTOR_DIR[1..4]", "control", "output", 3.3, "motor_direction", "gpio"),
                _iface(f"{bid}_motor_enable", "MOTOR_ENABLE[1..4]", "safety", "output", 3.3, "motor_channel_enable", "gpio"),
                _iface(f"{bid}_enc_a", "ENC_A[1..4]", "data", "input", 3.3, "quadrature_a_timer_capture", "quadrature"),
                _iface(f"{bid}_enc_b", "ENC_B[1..4]", "data", "input", 3.3, "quadrature_b_timer_capture", "quadrature"),
                _iface(f"{bid}_estop", "ESTOP_MONITOR", "safety", "input", 3.3, "emergency_stop_monitor", "gpio"),
                _iface(f"{bid}_driver_fault", "DRIVER_FAULT[1..4]", "safety", "input", 3.3, "motor_driver_fault", "gpio"),
            ],
            capabilities=[
                "controller", "realtime_controller", "motor_loop_owner", "encoder_capture",
                "protocol_device", "safety_control", "consumes_power", "requires_positive_supply", "requires_return",
            ],
            requirement_ids=reqs,
            extra={
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "architecture_pattern": "realtime_mcu", "logic_voltage_v": 3.3,
                "hard_realtime_owner": True, "linux_failure_independent": True,
                "control_loop_count": 4,
            },
        )
        self._add_power_to(component, 3.3, "VDD", "GND", f"{bid}_vdd", f"{bid}_gnd")

    def _compile_robot_software(self, block: Mapping[str, Any], reqs: Sequence[str]) -> None:
        trace_paths = self._traceability_paths(
            "robot_software_services",
            _text(block.get("label"), block.get("reason"), "software autonomy update failsafe"),
            reqs,
        )
        self.functional_partitions.extend([
            {
                "id": "linux_autonomy_services", "owner": "Linux application computer",
                "domain": "software", "relationship_type": "software_dependency",
                "responsibilities": [
                    "camera acquisition and perception", "localization and mapping",
                    "mission planning and navigation", "versioned deployment and rollback",
                    "publish bounded timestamped commands; never own hard-real-time motor loops",
                ],
                "failure_behavior": "Loss or restart of Linux stops fresh commands; the MCU independently enters safe state.",
                "traceability_paths": deepcopy(trace_paths),
            },
            {
                "id": "mcu_realtime_services", "owner": "Independent real-time MCU",
                "domain": "software", "relationship_type": "software_dependency",
                "responsibilities": [
                    "four independent motor loops", "quadrature timer/capture",
                    "heartbeat, sequence, CRC, and command-freshness validation",
                    "startup-disabled outputs", "timeout safe stop", "watchdog and latched fault reporting",
                ],
                "failure_behavior": "Invalid, stale, missing, or corrupt commands disable all motor channels and require re-arm.",
                "traceability_paths": deepcopy(trace_paths),
            },
            {
                "id": "software_update_and_failsafe", "owner": "Signed Linux deployment + MCU bootloader",
                "domain": "software", "relationship_type": "software_dependency",
                "responsibilities": ["signed/versioned updates", "atomic rollback", "compatibility handshake", "motion disabled during update or version mismatch"],
                "traceability_paths": deepcopy(trace_paths),
            },
        ])

    def _compile_robot_cameras(self, block: Mapping[str, Any], reqs: Sequence[str]) -> None:
        bid = _token(block.get("id"), "perception_cameras")
        qty = _positive_int(block.get("quantity"), 2)
        camera_mat = self.add_material(
            bid, str(block.get("label") or "High-bandwidth perception cameras"), "Sensor", qty,
            str(block.get("exact_part") or "Teledyne FLIR BFS-U3-16S2C-CS Blackfly S USB3 camera"),
            str(block.get("reason") or "Provides independent perception streams."),
            "Verify Linux driver support, aggregate bandwidth, exposure control, synchronization, cable retention, and thermal behavior.",
            unit_cost=40.0 * qty,
        )
        camera = self.add_component(
            bid, str(block.get("label") or "High-bandwidth perception cameras"), "Sensor", "sensor",
            str(block.get("reason") or "Independent perception streams"), camera_mat,
            "5 V USB-powered; independent USB 3 data links",
            [f"VBUS[1..{qty}]", f"GND[1..{qty}]", f"USB_D+[1..{qty}]", f"USB_D-[1..{qty}]", f"USB3_STREAM[1..{qty}]"],
            [
                _iface(f"{bid}_vbus", f"VBUS[1..{qty}]", "power_input", "input", 5.0, "camera_power"),
                _iface(f"{bid}_gnd", f"GND[1..{qty}]", "ground", "passive", 0.0, "camera_return"),
                _iface(f"{bid}_usb_dp", f"USB_D+[1..{qty}]", "data", "bidirectional", None, "usb_dp", "usb3"),
                _iface(f"{bid}_usb_dm", f"USB_D-[1..{qty}]", "data", "bidirectional", None, "usb_dm", "usb3"),
                _iface(f"{bid}_usb3", f"USB3_STREAM[1..{qty}]", "data", "bidirectional", None, "independent_camera_streams", "usb3"),
            ],
            quantity=qty,
            capabilities=["camera", "sensor", "high_bandwidth_camera", "consumes_power", "requires_positive_supply", "requires_return"],
            requirement_ids=reqs,
            extra={
                "channel_count": qty, "independent_stream_count": qty,
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
            },
        )
        hub_mat = self.add_material(
            "perception_usb3_hub", "Powered production USB 3 camera hub", "Communication", 1,
            "Coolgear CG-4PU3MGD industrial 4-port USB 3 hub",
            "Aggregates supported camera links independently of the real-time control transport.",
            "Verify aggregate throughput, per-port current limit, cable retention, and Linux support.", unit_cost=18.0,
        )
        hub = self.add_component(
            "perception_usb3_hub", "Powered USB 3 perception-camera hub", "Communication", "communication",
            "Independent high-bandwidth camera aggregation", hub_mat, "5 V powered USB 3 hub",
            ["VCC", "GND", "USB3_UPSTREAM", f"USB3_DOWNSTREAM[1..{qty}]", f"USB_D+_DOWNSTREAM[1..{qty}]", f"USB_D-_DOWNSTREAM[1..{qty}]", f"PORT_VBUS[1..{qty}]"],
            [
                _iface("camera_hub_vcc", "VCC", "power_input", "input", 5.0, "power_input"),
                _iface("camera_hub_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                _iface("camera_hub_upstream", "USB3_UPSTREAM", "data", "bidirectional", None, "usb3_upstream", "usb3"),
                _iface("camera_hub_downstream", f"USB3_DOWNSTREAM[1..{qty}]", "data", "bidirectional", None, "usb3_downstream", "usb3"),
                _iface("camera_hub_downstream_dp", f"USB_D+_DOWNSTREAM[1..{qty}]", "data", "bidirectional", None, "usb_dp", "usb3"),
                _iface("camera_hub_downstream_dm", f"USB_D-_DOWNSTREAM[1..{qty}]", "data", "bidirectional", None, "usb_dm", "usb3"),
                _iface("camera_hub_port_vbus", f"PORT_VBUS[1..{qty}]", "power_source", "output", 5.0, "current_limited_usb_vbus"),
            ],
            capabilities=["communication", "usb3_hub", "protocol_bridge", "consumes_power", "requires_positive_supply", "requires_return"],
            requirement_ids=reqs,
            extra={"port_count": qty, "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
        )
        self._add_power_to(hub, 5.0, "VCC", "GND", "camera_hub_vcc", "camera_hub_gnd")
        self.add_connection(
            "camera_hub_to_camera_streams", hub, camera, f"USB3_DOWNSTREAM[1..{qty}]", f"USB3_STREAM[1..{qty}]",
            "INDEPENDENT_USB3_CAMERA_STREAMS", "data", protocol="usb3", conductor_count=qty,
            source_interface_id="camera_hub_downstream", target_interface_id=f"{bid}_usb3",
            extra={"independent_channels": qty, "bandwidth_isolation": True},
        )
        self.add_connection(
            "camera_hub_to_camera_dp", hub, camera, f"USB_D+_DOWNSTREAM[1..{qty}]", f"USB_D+[1..{qty}]",
            "CAMERA_USB_D+", "data", protocol="usb3", conductor_count=qty,
            source_interface_id="camera_hub_downstream_dp", target_interface_id=f"{bid}_usb_dp",
        )
        self.add_connection(
            "camera_hub_to_camera_dm", hub, camera, f"USB_D-_DOWNSTREAM[1..{qty}]", f"USB_D-[1..{qty}]",
            "CAMERA_USB_D-", "data", protocol="usb3", conductor_count=qty,
            source_interface_id="camera_hub_downstream_dm", target_interface_id=f"{bid}_usb_dm",
        )
        self.add_connection(
            "camera_hub_to_camera_vbus", hub, camera, f"PORT_VBUS[1..{qty}]", f"VBUS[1..{qty}]",
            "CAMERA_USB_VBUS", "positive_power", conductor_count=qty,
            source_interface_id="camera_hub_port_vbus", target_interface_id=f"{bid}_vbus",
        )
        self.add_connection(
            "camera_hub_to_camera_return", hub, camera, "GND", f"GND[1..{qty}]", "CAMERA_USB_RETURN", "ground",
            conductor_count=qty, source_interface_id="camera_hub_gnd", target_interface_id=f"{bid}_gnd",
        )
        host_iface = self._ensure_controller_custom_interface(
            "compute_usb3_camera_host", "USB3_CAMERA_HOST", kind="data", direction="bidirectional",
            role="usb3_host", protocol="usb3", extra={"supported_stream_count": qty},
        )
        if self.controller_id:
            self.add_connection(
                "primary_controller_to_camera_hub_usb3", self.controller_id, hub,
                "USB3_CAMERA_HOST", "USB3_UPSTREAM", "USB3_CAMERA_UPLINK", "data", protocol="usb3",
                source_interface_id=host_iface, target_interface_id="camera_hub_upstream",
                extra={"aggregate_stream_count": qty},
            )

    def _compile_robot_transport(self, block: Mapping[str, Any], reqs: Sequence[str]) -> None:
        if not self.controller_id or self.component("realtime_mcu") is None:
            return
        protocol = str(block.get("protocol") or "usb_cdc").lower()
        if protocol in {"can", "can_fd"}:
            self._compile_robot_can_transport(block, reqs, protocol)
        elif protocol == "uart":
            self._compile_robot_uart_transport(block, reqs)
        else:
            if protocol == "usb_cdc":
                self._compile_robot_usb_transport(block, reqs)
        trace_paths = self._traceability_paths(
            "interprocessor_command_status_contract",
            _text(block.get("label"), block.get("reason"), protocol, "heartbeat sequence crc timeout"),
            reqs,
        )
        self.fabric_interfaces.append({
            "id": "interprocessor_command_status_contract",
            "protocol": protocol,
            "relationship_type": "communication",
            "endpoints": [self.controller_id, "realtime_mcu"],
            "direction": "bidirectional",
            "messages": [
                "timestamped bounded motor command", "encoder/motor/fault status",
                "heartbeat", "protocol/version handshake",
            ],
            "integrity": {"crc_required": True, "sequence_required": True, "freshness_timestamp_required": True},
            "timing": {
                "heartbeat_required": True,
                "timeout_behavior": "disable all motor-driver channels and latch safe state",
                "startup_state": "outputs disabled until compatible valid command stream",
            },
            "selected_decision_id": str(block.get("selected_decision_id") or "decision_interprocessor_transport"),
            "traceability_paths": trace_paths,
        })

    def _compile_robot_uart_transport(self, block: Mapping[str, Any], reqs: Sequence[str]) -> None:
        bid = _token(block.get("id"), "interprocessor_transport")
        mat = self.add_material(
            bid, "Retained SBC-to-MCU UART harness", "Connector", 1,
            "Short retained 3.3 V UART harness with ground reference",
            str(block.get("reason") or "Implements the selected nearby interprocessor transport."),
            "Use only for a short internal link; verify baud rate, ground offset, ESD, framing, CRC, and disconnect behavior.", unit_cost=2.0,
        )
        link = self.add_component(
            bid, "Bidirectional SBC-to-MCU UART transport", "Connector", "communication",
            str(block.get("reason") or "Complete nearby UART boundary"), mat, "3.3 V point-to-point UART",
            ["HOST_TX", "HOST_RX", "HOST_GND", "MCU_TX", "MCU_RX", "MCU_GND"],
            [
                _iface(f"{bid}_host_tx", "HOST_TX", "data", "input", 3.3, "uart_host_tx", "uart"),
                _iface(f"{bid}_host_rx", "HOST_RX", "data", "output", 3.3, "uart_host_rx", "uart"),
                _iface(f"{bid}_host_gnd", "HOST_GND", "ground", "passive", 0.0, "uart_host_return", "uart"),
                _iface(f"{bid}_mcu_tx", "MCU_TX", "data", "input", 3.3, "uart_mcu_tx", "uart"),
                _iface(f"{bid}_mcu_rx", "MCU_RX", "data", "output", 3.3, "uart_mcu_rx", "uart"),
                _iface(f"{bid}_mcu_gnd", "MCU_GND", "ground", "passive", 0.0, "uart_mcu_return", "uart"),
            ],
            capabilities=["connector", "uart_harness", "interprocessor_transport", "passive"],
            requirement_ids=reqs,
            extra={"selected_transport": "uart", "physical_boundary_complete": True},
        )
        for suffix, source, target, source_pin, target_pin, source_iface, target_iface in (
            ("host_tx", self.controller_id, link, "UART_TX", "HOST_TX", "compute_uart_tx", f"{bid}_host_tx"),
            ("host_rx", link, self.controller_id, "HOST_RX", "UART_RX", f"{bid}_host_rx", "compute_uart_rx"),
            ("mcu_tx", "realtime_mcu", link, "UART_TX", "MCU_TX", "realtime_mcu_uart_tx", f"{bid}_mcu_tx"),
            ("mcu_rx", link, "realtime_mcu", "MCU_RX", "UART_RX", f"{bid}_mcu_rx", "realtime_mcu_uart_rx"),
        ):
            self.add_connection(f"interprocessor_uart_{suffix}", source, target, source_pin, target_pin, suffix.upper(), "data", protocol="uart", source_interface_id=source_iface, target_interface_id=target_iface)
        self.add_connection("interprocessor_uart_host_return", self.controller_id, link, "GND", "HOST_GND", "UART_REFERENCE", "ground", protocol="uart", source_interface_id="compute_gnd", target_interface_id=f"{bid}_host_gnd")
        self.add_connection("interprocessor_uart_mcu_return", link, "realtime_mcu", "MCU_GND", "GND", "UART_REFERENCE_RETURN", "ground", protocol="uart", source_interface_id=f"{bid}_mcu_gnd", target_interface_id="realtime_mcu_gnd")

    def _compile_robot_usb_transport(self, block: Mapping[str, Any], reqs: Sequence[str]) -> None:
        bid = _token(block.get("id"), "interprocessor_transport")
        mat = self.add_material(
            bid, str(block.get("label") or "SBC-to-MCU USB CDC transport"), "Connector", 1,
            str(block.get("exact_part") or "USB 2.0 host/device cable boundary"),
            str(block.get("reason") or "Implements the interprocessor communication capability."),
            "Use a retained, shielded, production cable/board boundary; validate disconnect and EMI behavior.", unit_cost=4.0,
        )
        link = self.add_component(
            bid, str(block.get("label") or "SBC-to-MCU USB CDC transport"), "Connector", "communication",
            str(block.get("reason") or "Complete USB host/device boundary"), mat,
            "Passive USB 2.0 host-to-device boundary",
            ["HOST_VBUS", "HOST_GND", "HOST_D+", "HOST_D-", "DEVICE_VBUS", "DEVICE_GND", "DEVICE_D+", "DEVICE_D-"],
            [
                _iface(f"{bid}_host_vbus", "HOST_VBUS", "power_input", "input", 5.0, "usb_host_vbus", "usb"),
                _iface(f"{bid}_host_gnd", "HOST_GND", "ground", "passive", 0.0, "usb_host_return", "usb"),
                _iface(f"{bid}_host_dp", "HOST_D+", "data", "bidirectional", None, "usb_host_dp", "usb"),
                _iface(f"{bid}_host_dm", "HOST_D-", "data", "bidirectional", None, "usb_host_dm", "usb"),
                _iface(f"{bid}_device_vbus", "DEVICE_VBUS", "power_source", "output", 5.0, "usb_device_vbus", "usb"),
                _iface(f"{bid}_device_gnd", "DEVICE_GND", "ground", "passive", 0.0, "usb_device_return", "usb"),
                _iface(f"{bid}_device_dp", "DEVICE_D+", "data", "bidirectional", None, "usb_device_dp", "usb"),
                _iface(f"{bid}_device_dm", "DEVICE_D-", "data", "bidirectional", None, "usb_device_dm", "usb"),
            ],
            capabilities=["connector", "usb_cable", "interprocessor_transport", "passive"],
            requirement_ids=reqs,
            extra={"selected_transport": "usb_cdc", "physical_boundary_complete": True},
        )
        for suffix, source_pin, link_pin, source_iface, link_iface in (
            ("vbus", "USB_VBUS", "HOST_VBUS", "compute_usb_vbus", f"{bid}_host_vbus"),
            ("return", "GND", "HOST_GND", "compute_gnd", f"{bid}_host_gnd"),
            ("dp", "USB_D+", "HOST_D+", "compute_usb_dp", f"{bid}_host_dp"),
            ("dm", "USB_D-", "HOST_D-", "compute_usb_dm", f"{bid}_host_dm"),
        ):
            classification = "positive_power" if suffix == "vbus" else ("ground" if suffix == "return" else "data")
            self.add_connection(
                f"linux_to_{bid}_{suffix}", self.controller_id, link, source_pin, link_pin,
                f"INTERPROCESSOR_USB_{suffix.upper()}", classification, protocol="usb",
                source_interface_id=source_iface, target_interface_id=link_iface,
            )
        for suffix, link_pin, target_pin, link_iface, target_iface in (
            ("vbus_detect", "DEVICE_VBUS", "USB_VBUS_DETECT", f"{bid}_device_vbus", "realtime_mcu_usb_vbus"),
            ("return", "DEVICE_GND", "GND", f"{bid}_device_gnd", "realtime_mcu_gnd"),
            ("dp", "DEVICE_D+", "USB_D+", f"{bid}_device_dp", "realtime_mcu_usb_dp"),
            ("dm", "DEVICE_D-", "USB_D-", f"{bid}_device_dm", "realtime_mcu_usb_dm"),
        ):
            classification = "ground" if suffix == "return" else ("control" if suffix == "vbus_detect" else "data")
            self.add_connection(
                f"{bid}_to_realtime_mcu_{suffix}", link, "realtime_mcu", link_pin, target_pin,
                f"INTERPROCESSOR_USB_{suffix.upper()}", classification, protocol="usb",
                source_interface_id=link_iface, target_interface_id=target_iface,
            )

    def _compile_robot_can_transport(self, block: Mapping[str, Any], reqs: Sequence[str], protocol: str) -> None:
        bid = _token(block.get("id"), "interprocessor_transport")
        adapter_mat = self.add_material(
            bid, "Linux USB-to-CAN controller", "Communication", 1,
            "FTDI FT2232HL USB bridge + Microchip MCP2518FD-H/QBB CAN-FD controller assembly",
            str(block.get("reason") or "Provides a real CAN controller for a Linux host without native CAN."),
            "Use a production-supported controller with a stable Linux driver and retained USB boundary.", unit_cost=24.0,
        )
        adapter = self.add_component(
            "host_can_adapter", "Linux USB-to-CAN controller", "Communication", "communication",
            "Provides a real host CAN controller", adapter_mat, "5 V USB; 3.3 V CAN logic",
            ["USB_VBUS", "USB_GND", "USB_D+", "USB_D-", "CAN_TX", "CAN_RX"],
            [
                _iface("host_can_adapter_vbus", "USB_VBUS", "power_input", "input", 5.0, "usb_vbus", "usb"),
                _iface("host_can_adapter_gnd", "USB_GND", "ground", "passive", 0.0, "usb_return", "usb"),
                _iface("host_can_adapter_dp", "USB_D+", "data", "bidirectional", None, "usb_dp", "usb"),
                _iface("host_can_adapter_dm", "USB_D-", "data", "bidirectional", None, "usb_dm", "usb"),
                _iface("host_can_adapter_tx", "CAN_TX", "data", "output", 3.3, "can_tx", protocol),
                _iface("host_can_adapter_rx", "CAN_RX", "data", "input", 3.3, "can_rx", protocol),
            ],
            capabilities=["communication", "can_controller", "usb_can_adapter", "protocol_bridge", "consumes_power", "requires_positive_supply", "requires_return"],
            requirement_ids=reqs,
            extra={"selected_transport": protocol, "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
        )
        host_phy_mat = self.add_material(
            "host_can_transceiver", "Host CAN physical-layer transceiver", "Communication", 1,
            "Texas Instruments TCAN1042HGVDR-Q1", "Drives and receives the differential bus at the Linux endpoint.",
            "Place protection and optional common-mode choke at the connector.", unit_cost=1.2,
        )
        host_phy = self.add_component(
            "host_can_transceiver", "Host CAN physical-layer transceiver", "Communication", "communication",
            "Linux-end CAN physical layer", host_phy_mat, "3.3 V logic; protected differential bus",
            ["VCC", "GND", "TXD", "RXD", "CANH", "CANL"],
            [
                _iface("host_can_phy_vcc", "VCC", "power_input", "input", 3.3, "power_input"),
                _iface("host_can_phy_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                _iface("host_can_phy_txd", "TXD", "data", "input", 3.3, "can_tx", protocol),
                _iface("host_can_phy_rxd", "RXD", "data", "output", 3.3, "can_rx", protocol),
                _iface("host_can_phy_h", "CANH", "data", "bidirectional", None, "can_bus_positive", protocol),
                _iface("host_can_phy_l", "CANL", "data", "bidirectional", None, "can_bus_negative", protocol),
            ],
            capabilities=["communication", "can_transceiver", "consumes_power", "requires_positive_supply", "requires_return"],
            requirement_ids=reqs,
            extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}},
        )
        mcu_phy_mat = self.add_material(
            "mcu_can_transceiver", "MCU CAN physical-layer transceiver", "Communication", 1,
            "Texas Instruments TCAN1042HGVDR-Q1", "Drives and receives the differential bus at the MCU endpoint.",
            "Use the same qualified protection strategy as the host endpoint.", unit_cost=1.2,
        )
        mcu_phy = self.add_component(
            "mcu_can_transceiver", "MCU CAN physical-layer transceiver", "Communication", "communication",
            "Real-time-MCU CAN physical layer", mcu_phy_mat, "3.3 V logic; protected differential bus",
            ["VCC", "GND", "TXD", "RXD", "CANH", "CANL"],
            [
                _iface("mcu_can_phy_vcc", "VCC", "power_input", "input", 3.3, "power_input"),
                _iface("mcu_can_phy_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                _iface("mcu_can_phy_txd", "TXD", "data", "input", 3.3, "can_tx", protocol),
                _iface("mcu_can_phy_rxd", "RXD", "data", "output", 3.3, "can_rx", protocol),
                _iface("mcu_can_phy_h", "CANH", "data", "bidirectional", None, "can_bus_positive", protocol),
                _iface("mcu_can_phy_l", "CANL", "data", "bidirectional", None, "can_bus_negative", protocol),
            ],
            capabilities=["communication", "can_transceiver", "consumes_power", "requires_positive_supply", "requires_return"],
            requirement_ids=reqs,
            extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}},
        )
        bus_mat = self.add_material(
            "interprocessor_can_bus", "CAN cable/connector and dual-end termination", "Connector", 1,
            "Twisted-pair CAN harness + keyed connector + 2 x 120 ohm termination",
            "Provides CANH, CANL, reference, shielding, and correct termination between both endpoints.",
            "Verify termination resistance, stub length, common-mode range, shield bond, and error rate.", unit_cost=4.0,
        )
        bus = self.add_component(
            "interprocessor_can_bus", "Terminated interprocessor CAN harness", "Connector", "communication",
            "Physical differential bus between host and MCU transceivers", bus_mat, "Passive CAN harness",
            ["HOST_CANH", "HOST_CANL", "MCU_CANH", "MCU_CANL", "REFERENCE", "TERM_HOST", "TERM_MCU"],
            [
                _iface("can_bus_host_h", "HOST_CANH", "data", "bidirectional", None, "can_bus_positive", protocol),
                _iface("can_bus_host_l", "HOST_CANL", "data", "bidirectional", None, "can_bus_negative", protocol),
                _iface("can_bus_mcu_h", "MCU_CANH", "data", "bidirectional", None, "can_bus_positive", protocol),
                _iface("can_bus_mcu_l", "MCU_CANL", "data", "bidirectional", None, "can_bus_negative", protocol),
                _iface("can_bus_reference", "REFERENCE", "ground", "passive", 0.0, "signal_reference", protocol),
            ],
            capabilities=["connector", "can_bus", "can_termination", "passive", "external_interface"],
            requirement_ids=reqs,
            extra={"termination_ohms_each": 120, "termination_count": 2, "can_fd_capable": protocol == "can_fd"},
        )
        for suffix, source_pin, target_pin, source_iface, target_iface in (
            ("vbus", "USB_VBUS", "USB_VBUS", "compute_usb_vbus", "host_can_adapter_vbus"),
            ("return", "GND", "USB_GND", "compute_gnd", "host_can_adapter_gnd"),
            ("dp", "USB_D+", "USB_D+", "compute_usb_dp", "host_can_adapter_dp"),
            ("dm", "USB_D-", "USB_D-", "compute_usb_dm", "host_can_adapter_dm"),
        ):
            classification = "positive_power" if suffix == "vbus" else ("ground" if suffix == "return" else "data")
            self.add_connection(
                f"linux_to_host_can_adapter_{suffix}", self.controller_id, adapter, source_pin, target_pin,
                f"HOST_CAN_USB_{suffix.upper()}", classification, protocol="usb",
                source_interface_id=source_iface, target_interface_id=target_iface,
            )
        self._add_power_to(host_phy, 3.3, "VCC", "GND", "host_can_phy_vcc", "host_can_phy_gnd")
        self._add_power_to(mcu_phy, 3.3, "VCC", "GND", "mcu_can_phy_vcc", "mcu_can_phy_gnd")
        self.add_connection("host_can_controller_to_phy_tx", adapter, host_phy, "CAN_TX", "TXD", "HOST_CAN_TX", "data", protocol=protocol, source_interface_id="host_can_adapter_tx", target_interface_id="host_can_phy_txd")
        self.add_connection("host_can_phy_to_controller_rx", host_phy, adapter, "RXD", "CAN_RX", "HOST_CAN_RX", "data", protocol=protocol, source_interface_id="host_can_phy_rxd", target_interface_id="host_can_adapter_rx")
        self.add_connection("mcu_can_controller_to_phy_tx", "realtime_mcu", mcu_phy, "CAN_TX", "TXD", "MCU_CAN_TX", "data", protocol=protocol, source_interface_id="realtime_mcu_can_tx", target_interface_id="mcu_can_phy_txd")
        self.add_connection("mcu_can_phy_to_controller_rx", mcu_phy, "realtime_mcu", "RXD", "CAN_RX", "MCU_CAN_RX", "data", protocol=protocol, source_interface_id="mcu_can_phy_rxd", target_interface_id="realtime_mcu_can_rx")
        for endpoint, phy, side in (("host", host_phy, "HOST"), ("mcu", mcu_phy, "MCU")):
            self.add_connection(f"{endpoint}_canh_to_bus", phy, bus, "CANH", f"{side}_CANH", "CANH", "data", protocol=protocol, source_interface_id=f"{endpoint}_can_phy_h", target_interface_id=f"can_bus_{endpoint}_h")
            self.add_connection(f"{endpoint}_canl_to_bus", phy, bus, "CANL", f"{side}_CANL", "CANL", "data", protocol=protocol, source_interface_id=f"{endpoint}_can_phy_l", target_interface_id=f"can_bus_{endpoint}_l")
        self.add_connection("host_can_reference_to_bus", host_phy, bus, "GND", "REFERENCE", "CAN_REFERENCE", "ground", protocol=protocol, source_interface_id="host_can_phy_gnd", target_interface_id="can_bus_reference")
        self.add_connection("can_bus_reference_to_mcu_phy", bus, mcu_phy, "REFERENCE", "GND", "CAN_REFERENCE_RETURN", "ground", protocol=protocol, source_interface_id="can_bus_reference", target_interface_id="mcu_can_phy_gnd")

    def _compile_robot_motor_driver(self, block: Mapping[str, Any], reqs: Sequence[str]) -> None:
        bid = _token(block.get("id"), "motor_driver_bank")
        qty = _positive_int(block.get("quantity"), 4)
        supply = _float(block.get("supply_voltage_v"), 24.0)
        mat = self.add_material(
            bid, str(block.get("label") or "Independent motor drivers"), "Driver", qty,
            str(block.get("exact_part") or "Texas Instruments DRV8876PWPR protected H-bridge"),
            str(block.get("reason") or "Provides independent reversible motor drive."),
            "Verify stall current, current limit, PWM loss, braking/regeneration, heatsinking, and fault response for every channel.",
            unit_cost=3.0 * qty,
        )
        driver = self.add_component(
            bid, str(block.get("label") or "Independent motor drivers"), "Driver", "driver",
            str(block.get("reason") or "Independent reversible motor drive"), mat,
            f"{supply:g} V motor rail; 3.3 V command interface",
            ["VM", "GND", f"PWM[1..{qty}]", f"DIR[1..{qty}]", f"HW_ENABLE[1..{qty}]", f"FAULT_N[1..{qty}]", f"OUT_A[1..{qty}]", f"OUT_B[1..{qty}]"],
            [
                _iface(f"{bid}_vm", "VM", "power_input", "input", supply, "motor_power_input"),
                _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "motor_return"),
                _iface(f"{bid}_pwm", f"PWM[1..{qty}]", "control", "input", 3.3, "motor_pwm", "pwm"),
                _iface(f"{bid}_dir", f"DIR[1..{qty}]", "control", "input", 3.3, "motor_direction", "gpio"),
                {
                    **_iface(f"{bid}_enable", f"HW_ENABLE[1..{qty}]", "safety", "input", 3.3, "hardware_gate_enable", "gpio"),
                    "active_state": "high", "inactive_state": "low", "default_state": "low",
                    "pulldown_required": True,
                },
                {**_iface(f"{bid}_fault", f"FAULT_N[1..{qty}]", "safety", "output", 3.3, "open_drain_fault_output", "gpio"), "output_topology": "open_drain", "pullup_voltage_v": 3.3},
                _iface(f"{bid}_out_a", f"OUT_A[1..{qty}]", "power_source", "output", supply, "hbridge_output_a", "hbridge"),
                _iface(f"{bid}_out_b", f"OUT_B[1..{qty}]", "power_source", "output", supply, "hbridge_output_b", "hbridge"),
            ],
            quantity=qty,
            capabilities=["driver", "motor_driver", "hbridge", "hardware_shutdown", "current_limit", "consumes_power", "requires_positive_supply", "requires_return"],
            requirement_ids=reqs,
            extra={
                "channel_count": qty, "independent_channel_count": qty,
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
            },
        )
        motor_rail = self.rails.get("motor")
        if motor_rail:
            self.add_power_pair(
                motor_rail, driver, "VMOTOR", "MOTOR_RETURN", "VM", "GND", supply, "MOTOR_RAIL",
                source_pos_iface="motor_rail_out", source_return_iface="motor_rail_return",
                target_pos_iface=f"{bid}_vm", target_return_iface=f"{bid}_gnd",
            )
        if self.component("realtime_mcu"):
            for suffix, source_pin, target_pin, source_iface, target_iface, classification, protocol in (
                ("pwm", "MOTOR_PWM[1..4]", f"PWM[1..{qty}]", "realtime_mcu_motor_pwm", f"{bid}_pwm", "control", "pwm"),
                ("dir", "MOTOR_DIR[1..4]", f"DIR[1..{qty}]", "realtime_mcu_motor_dir", f"{bid}_dir", "control", "gpio"),
            ):
                self.add_connection(
                    f"realtime_mcu_to_{bid}_{suffix}", "realtime_mcu", driver, source_pin, target_pin,
                    f"MOTOR_{suffix.upper()}_CHANNELS", classification, protocol=protocol, conductor_count=qty,
                    source_interface_id=source_iface, target_interface_id=target_iface,
                    extra={"independent_channels": qty},
                )
            self.add_connection(
                f"{bid}_fault_to_realtime_mcu", driver, "realtime_mcu", f"FAULT_N[1..{qty}]", "DRIVER_FAULT[1..4]",
                "MOTOR_DRIVER_FAULTS", "safety", protocol="gpio", conductor_count=qty,
                source_interface_id=f"{bid}_fault", target_interface_id="realtime_mcu_driver_fault",
                extra={"open_drain": True, "pullup_voltage_v": 3.3},
            )
        for domain in self.power_domains:
            if domain.get("id") == "motor_rail":
                domain.setdefault("consumer_component_ids", []).append(driver)

    def _compile_robot_motors(self, block: Mapping[str, Any], reqs: Sequence[str]) -> None:
        bid = _token(block.get("id"), "motor_bank")
        qty = _positive_int(block.get("quantity"), 4)
        supply = _float(block.get("supply_voltage_v"), 24.0)
        mat = self.add_material(
            bid, str(block.get("label") or "Independent DC motors"), "Motor", qty,
            str(block.get("exact_part") or "maxon RE 35 24 V motor 273752 + GP 32 C gearhead 166161"),
            str(block.get("reason") or "Provides independent motion channels."),
            "Select from measured torque/speed/stall-current and thermal duty; preserve per-channel identity.", unit_cost=30.0 * qty,
        )
        motor = self.add_component(
            bid, str(block.get("label") or "Independent DC motors"), "Motor", "actuator",
            str(block.get("reason") or "Independent motion channels"), mat,
            f"{supply:g} V H-bridge driven load",
            [f"MOTOR_A[1..{qty}]", f"MOTOR_B[1..{qty}]", f"SHAFT[1..{qty}]", f"MOUNT[1..{qty}]"],
            [
                _iface(f"{bid}_a", f"MOTOR_A[1..{qty}]", "power_input", "input", supply, "motor_terminal_a", "hbridge"),
                _iface(f"{bid}_b", f"MOTOR_B[1..{qty}]", "power_input", "input", supply, "motor_terminal_b", "hbridge"),
                _iface(f"{bid}_shaft", f"SHAFT[1..{qty}]", "mechanical", "output", None, "rotational_output"),
            ],
            quantity=qty,
            capabilities=["motor", "actuator", "controlled_load"],
            requirement_ids=reqs,
            extra={"channel_count": qty, "independent_channel_count": qty, "power_requirements": {"requires_positive_supply": False, "requires_return": False}},
        )
        driver = self.component("motor_driver_bank")
        if driver:
            self.add_connection("motor_driver_to_motor_a", driver["id"], motor, f"OUT_A[1..{qty}]", f"MOTOR_A[1..{qty}]", "INDEPENDENT_MOTOR_A", "switched_power", protocol="hbridge", conductor_count=qty, source_interface_id="motor_driver_bank_out_a", target_interface_id=f"{bid}_a", extra={"independent_channels": qty})
            self.add_connection("motor_driver_to_motor_b", driver["id"], motor, f"OUT_B[1..{qty}]", f"MOTOR_B[1..{qty}]", "INDEPENDENT_MOTOR_B", "switched_power", protocol="hbridge", conductor_count=qty, source_interface_id="motor_driver_bank_out_b", target_interface_id=f"{bid}_b", extra={"independent_channels": qty})

    def _compile_robot_encoders(self, block: Mapping[str, Any], reqs: Sequence[str]) -> None:
        bid = _token(block.get("id"), "quadrature_encoder_bank")
        qty = _positive_int(block.get("quantity"), 4)
        mat = self.add_material(
            bid, str(block.get("label") or "Quadrature encoders"), "Sensor", qty,
            str(block.get("exact_part") or "Dual-channel quadrature Hall encoder"),
            str(block.get("reason") or "Provides independent motor feedback."),
            "Use protected/twisted wiring, preserve channel identity, and verify direction/count scaling and missing-edge detection.", unit_cost=8.0 * qty,
        )
        encoder = self.add_component(
            bid, str(block.get("label") or "Quadrature encoders"), "Encoder", "sensor",
            str(block.get("reason") or "Independent motor feedback"), mat, "3.3 V sensor supply and logic",
            [f"VCC[1..{qty}]", f"GND[1..{qty}]", f"CHA[1..{qty}]", f"CHB[1..{qty}]"],
            [
                _iface(f"{bid}_vcc", f"VCC[1..{qty}]", "power_input", "input", 3.3, "encoder_power"),
                _iface(f"{bid}_gnd", f"GND[1..{qty}]", "ground", "passive", 0.0, "encoder_return"),
                _iface(f"{bid}_cha", f"CHA[1..{qty}]", "data", "output", 3.3, "quadrature_a", "quadrature"),
                _iface(f"{bid}_chb", f"CHB[1..{qty}]", "data", "output", 3.3, "quadrature_b", "quadrature"),
            ],
            quantity=qty,
            capabilities=["encoder", "sensor", "feedback_sensor", "quadrature_source", "consumes_power", "requires_positive_supply", "requires_return"],
            requirement_ids=reqs,
            extra={
                "channel_count": qty, "independent_channel_count": qty, "channel_identity_required": True,
                "direction_and_velocity_required": True,
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
            },
        )
        self._add_power_to(encoder, 3.3, f"VCC[1..{qty}]", f"GND[1..{qty}]", f"{bid}_vcc", f"{bid}_gnd")
        if self.component("realtime_mcu"):
            self.add_connection("quadrature_a_to_mcu_capture", encoder, "realtime_mcu", f"CHA[1..{qty}]", "ENC_A[1..4]", "QUADRATURE_A_CAPTURE", "data", protocol="quadrature", conductor_count=qty, source_interface_id=f"{bid}_cha", target_interface_id="realtime_mcu_enc_a", extra={"timer_capture": True, "independent_channels": qty})
            self.add_connection("quadrature_b_to_mcu_capture", encoder, "realtime_mcu", f"CHB[1..{qty}]", "ENC_B[1..4]", "QUADRATURE_B_CAPTURE", "data", protocol="quadrature", conductor_count=qty, source_interface_id=f"{bid}_chb", target_interface_id="realtime_mcu_enc_b", extra={"timer_capture": True, "independent_channels": qty})

    def _compile_robot_estop(self, block: Mapping[str, Any], reqs: Sequence[str]) -> None:
        bid = _token(block.get("id"), "emergency_stop_chain")
        mat = self.add_material(
            bid, str(block.get("label") or "Hardwired emergency stop"), "Safety", 1,
            str(block.get("exact_part") or "Dual-contact latching normally-closed emergency-stop switch"),
            str(block.get("reason") or "Disables motor drivers independently of software."),
            "Use force-guided/positively opening contacts where risk assessment requires; verify manual reset and wire-break response.",
            external=True,
        )
        estop = self.add_component(
            bid, str(block.get("label") or "Hardwired emergency stop"), "Safety Switch", "safety",
            str(block.get("reason") or "Software-independent motor disable"), mat,
            "Passive dual normally-closed safety contacts",
            ["ENABLE_SOURCE", "ENABLE_OUT", "MONITOR_SOURCE", "MONITOR_OUT", "MECHANICAL_LATCH"],
            [
                _iface(f"{bid}_enable_source", "ENABLE_SOURCE", "safety", "input", 3.3, "hardware_enable_source", "safety"),
                {**_iface(f"{bid}_enable_out", "ENABLE_OUT", "safety", "output", 3.3, "normally_closed_hardware_enable", "safety"), "active_state": "high", "open_circuit_state": "low"},
                _iface(f"{bid}_monitor_source", "MONITOR_SOURCE", "control", "input", 3.3, "monitor_pullup_source", "gpio"),
                _iface(f"{bid}_monitor_out", "MONITOR_OUT", "safety", "output", 3.3, "normally_closed_estop_monitor", "gpio"),
                _iface(f"{bid}_latch", "MECHANICAL_LATCH", "mechanical", "latched", None, "manual_latching_action"),
            ],
            capabilities=["safety_switch", "emergency_stop", "hardware_shutdown", "passive"],
            external=True,
            requirement_ids=reqs,
            extra={"normally_closed": True, "contact_count": 2, "manual_reset_required": True, "software_independent": True},
        )
        gate_mat = self.add_material(
            "motor_safety_gate", "Hardware E-stop/permission/watchdog safety gate", "Safety", 1,
            "TI SN74LVC2G08 AND gate + TPS3431 watchdog + SN74LVC1G74 fault latch",
            "Requires an intact NC E-stop loop and a fresh MCU permission heartbeat before enabling motor drivers.",
            "Default and open-wire state is low/disabled; the fault latch requires deliberate re-arm.", unit_cost=2.5,
        )
        safety_gate = self.add_component(
            "motor_safety_gate", "Hardware motor-enable safety gate", "Safety Logic", "safety",
            "Condition and latch E-stop plus fresh MCU permission without a software bypass", gate_mat,
            "3.3 V hardware safety logic; active-high output defaults low",
            ["VCC", "GND", "ESTOP_NC", "MCU_PERMISSION_HEARTBEAT", "DRIVER_ENABLE", "LATCH_RESET"],
            [
                _iface("motor_safety_gate_vcc", "VCC", "power_input", "input", 3.3, "power_input"),
                _iface("motor_safety_gate_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                {**_iface("motor_safety_gate_estop", "ESTOP_NC", "safety", "input", 3.3, "conditioned_nc_estop", "safety"), "active_state": "high", "default_state": "low", "pulldown_required": True},
                {**_iface("motor_safety_gate_permission", "MCU_PERMISSION_HEARTBEAT", "safety", "input", 3.3, "fresh_permission_heartbeat", "gpio"), "active_state": "toggling", "default_state": "low", "pulldown_required": True},
                {**_iface("motor_safety_gate_enable", "DRIVER_ENABLE", "safety", "output", 3.3, "hardware_gate_enable", "safety"), "active_state": "high", "inactive_state": "low", "default_state": "low"},
                _iface("motor_safety_gate_reset", "LATCH_RESET", "safety", "input", 3.3, "deliberate_rearm", "gpio"),
            ],
            capabilities=["safety_logic", "hardware_safety_gate", "watchdog", "fault_latch", "hardware_shutdown", "consumes_power", "requires_positive_supply", "requires_return"],
            requirement_ids=reqs,
            extra={
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "enable_logic": "DRIVER_ENABLE = conditioned_estop_nc AND fresh_mcu_permission AND watchdog_ok AND not_latched_fault",
                "default_state": "disabled", "wire_break_state": "disabled", "software_bypass_possible": False,
            },
        )
        self._add_power_to(safety_gate, 3.3, "VCC", "GND", "motor_safety_gate_vcc", "motor_safety_gate_gnd")
        source, source_pin, _source_return, source_iface = self._rail_for_voltage(3.3)
        if not source:
            source, source_pin, _source_return, source_iface = self._ensure_voltage_rail(3.3)
        if source:
            self.add_connection("safety_enable_source_to_estop", source, estop, source_pin, "ENABLE_SOURCE", "HARDWARE_ENABLE_SOURCE", "positive_power", source_interface_id=source_iface, target_interface_id=f"{bid}_enable_source")
            self.add_connection("safety_monitor_source_to_estop", source, estop, source_pin, "MONITOR_SOURCE", "ESTOP_MONITOR_PULLUP", "positive_power", source_interface_id=source_iface, target_interface_id=f"{bid}_monitor_source")
        self.add_connection(
            "estop_to_motor_safety_gate", estop, safety_gate, "ENABLE_OUT", "ESTOP_NC",
            "CONDITIONED_NC_ESTOP", "safety", protocol="safety",
            source_interface_id=f"{bid}_enable_out", target_interface_id="motor_safety_gate_estop",
            extra={"normally_closed": True, "wire_break_state": "disabled", "software_independent": True},
        )
        if self.component("realtime_mcu"):
            self.add_connection(
                "realtime_mcu_to_motor_safety_gate_permission", "realtime_mcu", safety_gate,
                "MOTOR_ENABLE[1..4]", "MCU_PERMISSION_HEARTBEAT", "FRESH_MOTOR_PERMISSION", "safety", protocol="gpio",
                source_interface_id="realtime_mcu_motor_enable", target_interface_id="motor_safety_gate_permission",
                extra={"heartbeat_required": True, "timeout_state": "disabled", "cannot_bypass_estop": True},
            )
        if self.component("motor_driver_bank"):
            self.add_connection(
                "motor_safety_gate_to_driver_enable", safety_gate, "motor_driver_bank", "DRIVER_ENABLE", "HW_ENABLE[1..4]",
                "HARDWIRED_MOTOR_ENABLE_CHAIN", "safety", protocol="safety", conductor_count=4,
                source_interface_id="motor_safety_gate_enable", target_interface_id="motor_driver_bank_enable",
                extra={"active_state": "high", "default_state": "low", "software_independent_estop": True, "deenergize_to_safe": True},
            )
        if self.component("realtime_mcu"):
            self.add_connection(
                "estop_to_realtime_mcu_monitor", estop, "realtime_mcu", "MONITOR_OUT", "ESTOP_MONITOR",
                "ESTOP_STATUS_MONITOR", "safety", protocol="gpio",
                source_interface_id=f"{bid}_monitor_out", target_interface_id="realtime_mcu_estop",
                extra={"separate_contact": True},
            )
        self.safety_functions.append({
            "id": "hardwired_emergency_stop",
            "hazard": "uncommanded or uncontrolled robot motion",
            "detection_component_ids": [estop, safety_gate], "logic_component_ids": [safety_gate],
            "actuation_component_ids": ["motor_driver_bank"], "monitor_component_ids": ["realtime_mcu"],
            "safe_state": "all motor-driver hardware enables deasserted; restart requires manual E-stop release and explicit re-arm",
            "hardware_protection": ["dual normally-closed contacts", "driver hardware enable path", "separate MCU monitor"],
            "hardware_independent": True,
            "traceability_paths": deepcopy((self.component(estop) or {}).get("traceability_paths") or []),
        })

    def _compile_robot_cooling(self, block: Mapping[str, Any], reqs: Sequence[str]) -> None:
        bid = _token(block.get("id"), "compute_cooling")
        mat = self.add_material(
            bid, str(block.get("label") or "Compute cooling assembly"), "Thermal", 1,
            str(block.get("exact_part") or "Heatsink/fan assembly with thermal interface material"),
            str(block.get("reason") or "Maintains sustained compute performance."),
            "Verify contact pressure, thermal resistance, fan stall detection, dust loading, acoustics, and ambient margin.", unit_cost=14.0,
        )
        cooling = self.add_component(
            bid, str(block.get("label") or "Compute cooling assembly"), "Thermal Management", "thermal",
            str(block.get("reason") or "Sustained compute cooling"), mat,
            "5 V fan; passive heatsink and thermal interface",
            ["FAN_5V", "GND", "PWM", "TACH", "THERMAL_INTERFACE", "MECHANICAL_MOUNT"],
            [
                _iface(f"{bid}_vcc", "FAN_5V", "power_input", "input", 5.0, "fan_power"),
                _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "fan_return"),
                _iface(f"{bid}_pwm", "PWM", "control", "input", 3.3, "fan_pwm", "pwm"),
                {**_iface(f"{bid}_tach", "TACH", "data", "output", 3.3, "open_drain_fan_tach", "gpio"), "output_topology": "open_drain", "pullup_voltage_v": 3.3},
                _iface(f"{bid}_thermal", "THERMAL_INTERFACE", "thermal", "passive", None, "heat_transfer_path", "thermal"),
                _iface(f"{bid}_mount", "MECHANICAL_MOUNT", "mechanical", "structural", None, "retained_mount", "mechanical"),
            ],
            capabilities=["thermal_management", "heatsink", "cooling_fan", "thermal_monitor", "consumes_power", "requires_positive_supply", "requires_return"],
            requirement_ids=reqs,
            extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}, "monitored_regions": ["Linux SoC", "compute regulator", "enclosure inlet"]},
        )
        self._add_power_to(cooling, 5.0, "FAN_5V", "GND", f"{bid}_vcc", f"{bid}_gnd")
        if self.controller_id:
            pwm_iface = self._ensure_controller_custom_interface("compute_fan_pwm", "FAN_PWM", kind="control", direction="output", voltage=3.3, role="fan_pwm", protocol="pwm")
            tach_iface = self._ensure_controller_custom_interface("compute_fan_tach", "FAN_TACH", kind="data", direction="input", voltage=3.3, role="fan_tach", protocol="gpio", extra={"open_drain": True, "pullup_voltage_v": 3.3})
            thermal_iface = self._ensure_controller_custom_interface("compute_thermal_surface", "SOC_THERMAL_SURFACE", kind="thermal", direction="passive", role="heat_source", protocol="thermal")
            mount_iface = self._ensure_controller_custom_interface("compute_cooling_mount", "COOLER_MOUNT", kind="mechanical", direction="structural", role="cooler_mount", protocol="mechanical")
            self.add_connection("compute_to_cooling_fan_pwm", self.controller_id, cooling, "FAN_PWM", "PWM", "FAN_PWM_CONTROL", "control", protocol="pwm", source_interface_id=pwm_iface, target_interface_id=f"{bid}_pwm")
            self.add_connection("cooling_fan_tach_to_compute", cooling, self.controller_id, "TACH", "FAN_TACH", "FAN_TACH_MONITOR", "data", protocol="gpio", source_interface_id=f"{bid}_tach", target_interface_id=tach_iface, extra={"open_drain": True, "pullup_voltage_v": 3.3})
            self.add_connection("compute_to_cooling_thermal_path", self.controller_id, cooling, "SOC_THERMAL_SURFACE", "THERMAL_INTERFACE", "CONDUCTIVE_HEAT_PATH", "thermal", protocol="thermal", source_interface_id=thermal_iface, target_interface_id=f"{bid}_thermal")
            self.add_connection("cooling_mechanically_retained_to_compute", cooling, self.controller_id, "MECHANICAL_MOUNT", "COOLER_MOUNT", "COOLER_RETENTION", "mechanical", protocol="mechanical", source_interface_id=f"{bid}_mount", target_interface_id=mount_iface)
        self.thermal_strategy = {
            "baseline_mode": "conductive heatsink plus controlled forced air",
            "monitored_regions": ["Linux SoC", "compute regulator", "fan tachometer"],
            "throttling_priority": ["reduce perception frame rate", "reduce planning workload", "command MCU safe stop before thermal shutdown"],
            "failure_behavior": "Fan stall or overtemperature derates Linux and prevents new motion enable while MCU control remains deterministic.",
            "thermal_component_ids": [cooling, self.controller_id],
            "mechanical_attachment_present": True,
        }

    def compile_blocks(self) -> None:
        for block in self.selection.get("blocks", []):
            pattern = block["pattern"]
            if pattern in {
                "realtime_mcu", "interprocessor_transport", "high_bandwidth_camera_bank",
                "robot_motor_driver_bank", "dc_motor_load_bank", "quadrature_encoder_bank",
                "emergency_stop_chain", "active_compute_cooling", "software_services",
            }:
                # Compiled atomically by compile_distributed_robot_subsystems;
                # never degrade one of these roles into generic I/O.
                continue
            bid = _token(block["id"])
            qty = _positive_int(block.get("quantity"), 1)
            supply = _float(block.get("supply_voltage_v"), _float(self.selection["power"].get("sensor_rail_v"), 3.3))
            exact = str(block.get("exact_part") or "")
            part_search_query = str(block.get("part_search_query") or "")
            external = bool(block.get("external"))
            reqs = list(dict.fromkeys([
                *[str(value) for value in block.get("satisfies_requirement_ids") or []],
                *[str(value) for value in block.get("satisfies_obligation_ids") or []],
                *self._requirement_ids(_text(
                    block.get("id"), block.get("label"), block.get("reason"),
                    block.get("pattern"), block.get("protocol"),
                )),
            ]))
            mat = self.add_material(
                bid, block["label"], "External Interface" if external else "Module", qty, exact,
                block["reason"],
                "Compiler-selected functional block; verify exact datasheet ratings and lifecycle before release.",
                external=external, unit_cost=None if external else 1.0 * qty,
                part_search_query=part_search_query,
                component_requirement=block.get("component_requirement") if isinstance(block.get("component_requirement"), Mapping) else None,
                selection_policy=str(block.get("selection_policy") or ""),
                preferred_candidates=block.get("preferred_candidates") or (),
                hard_constraints=block.get("hard_constraints") or (),
                soft_constraints=block.get("soft_constraints") or (),
                required_proof=block.get("required_proof") or (),
                taxonomy=str(block.get("taxonomy") or block.get("pattern") or ""),
            )

            if pattern == "precharge_contactor":
                bus_v = _motor_bus_voltage(self.prompt, supply or 48.0)
                component = self.add_component(
                    bid,
                    block["label"],
                    "Power Distribution",
                    "power",
                    block["reason"],
                    mat,
                    f"{bus_v:g} V nominal; 36-60 V functional bus",
                    ["BUS_IN", "BAT_NEG", "BUS_OUT", "PRECHARGE_EN", "CONTACTOR_EN", "AUX_STATUS"],
                    [
                        _iface(f"{bid}_bus_in", "BUS_IN", "power_input", "input", bus_v, "precharge_bus_input"),
                        _iface(f"{bid}_bus_neg", "BAT_NEG", "ground", "passive", 0.0, "battery_return"),
                        _iface(f"{bid}_bus_out", "BUS_OUT", "power_source", "output", bus_v, "precharged_dc_link"),
                        _iface(f"{bid}_precharge_en", "PRECHARGE_EN", "control", "input", 3.3, "precharge_enable", "gpio"),
                        _iface(f"{bid}_contactor_en", "CONTACTOR_EN", "control", "input", 3.3, "main_contactor_enable", "gpio"),
                        _iface(f"{bid}_aux", "AUX_STATUS", "control", "output", 3.3, "contactor_aux_status", "gpio"),
                    ],
                    capabilities=["power_distribution", "precharge", "contactor", "inrush_control", "hardware_protection"],
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": False, "requires_return": False}, "operating_bus_voltage_v": bus_v},
                )
                if self.controller_id:
                    self.add_connection(f"controller_to_{component}_precharge", self.controller_id, component, "GPIO", "PRECHARGE_EN", "PRECHARGE_ENABLE", "control", protocol="gpio", source_interface_id="compute_gpio_out", target_interface_id=f"{bid}_precharge_en")
                    self.add_connection(f"controller_to_{component}_contactor", self.controller_id, component, "GPIO", "CONTACTOR_EN", "MAIN_CONTACTOR_ENABLE", "control", protocol="gpio", source_interface_id="compute_gpio_out", target_interface_id=f"{bid}_contactor_en")
                    self.add_connection(f"{component}_to_controller_aux", component, self.controller_id, "AUX_STATUS", "GPIO", "CONTACTOR_AUX_STATUS", "control", protocol="gpio", source_interface_id=f"{bid}_aux", target_interface_id="compute_gpio_in")
                continue

            if pattern == "three_phase_inverter":
                bus_v = _motor_bus_voltage(self.prompt, supply or 48.0)
                gate_supply_v = 12.0
                gate_mat = self.add_material(
                    f"{bid}_gate_driver",
                    "Three half-bridge gate-driver channels",
                    "Driver",
                    3,
                    "Texas Instruments UCC27211A-Q1 half-bridge gate driver",
                    "Drives the six N-channel MOSFET gates with UVLO, controlled dead time, and hardware shutdown.",
                    "Verify bootstrap duty-cycle limits, negative transients, gate resistance, Miller immunity, and DESAT/overcurrent shutdown timing.",
                    unit_cost=4.2,
                )
                gate_driver = self.add_component(
                    f"{bid}_gate_driver",
                    "Three-channel half-bridge gate-driver bank",
                    "Driver",
                    "actuator",
                    "Translate six complementary MCU PWM signals into protected high/low-side MOSFET gate drive",
                    gate_mat,
                    f"{gate_supply_v:g} V gate supply; 3.3 V control",
                    ["VDD", "GND", "PWM_H/L[U,V,W]", "ENABLE", "HW_SHUTDOWN", "GATE_H/L[U,V,W]", "FAULT_N", "PCB_MOUNT"],
                    [
                        _iface(f"{bid}_gate_vdd", "VDD", "power_input", "input", gate_supply_v, "gate_driver_supply"),
                        _iface(f"{bid}_gate_gnd", "GND", "ground", "passive", 0.0, "power_return"),
                        _iface(f"{bid}_gate_pwm", "PWM_H/L[U,V,W]", "control", "input", 3.3, "three_phase_pwm", "pwm"),
                        _iface(f"{bid}_gate_enable", "ENABLE", "control", "input", 3.3, "gate_enable", "gpio"),
                        _iface(f"{bid}_gate_shutdown", "HW_SHUTDOWN", "control", "input", 3.3, "hardware_gate_shutdown", "gpio"),
                        _iface(f"{bid}_gate_out", "GATE_H/L[U,V,W]", "control", "output", gate_supply_v, "mosfet_gate_drive", "gate_drive"),
                        _iface(f"{bid}_gate_fault", "FAULT_N", "control", "output", 3.3, "gate_driver_fault", "gpio"),
                        _iface(f"{bid}_gate_mount", "PCB_MOUNT", "mechanical", "passive", None, "pcb_mount", "mechanical"),
                    ],
                    capabilities=["driver", "gate_driver", "hardware_shutdown", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(gate_driver, gate_supply_v, "VDD", "GND", f"{bid}_gate_vdd", f"{bid}_gate_gnd")

                inverter = self.add_component(
                    bid,
                    block["label"],
                    "Power Stage",
                    "actuator",
                    block["reason"],
                    mat,
                    f"36-60 V DC bus; six 100 V MOSFETs; 100 A peak phase current",
                    ["DC_POS", "DC_NEG", "GATE_H/L[U,V,W]", "PHASE_UVW", "POWER_STAGE_NTC"],
                    [
                        _iface(f"{bid}_dc_pos", "DC_POS", "power_input", "input", bus_v, "dc_link_input"),
                        _iface(f"{bid}_dc_neg", "DC_NEG", "ground", "passive", 0.0, "dc_link_return"),
                        _iface(f"{bid}_gates", "GATE_H/L[U,V,W]", "control", "input", gate_supply_v, "mosfet_gate_drive", "gate_drive"),
                        _iface(f"{bid}_phase", "PHASE_UVW", "power_source", "output", bus_v, "three_phase_inverter_output", "three_phase"),
                        _iface(f"{bid}_ntc", "POWER_STAGE_NTC", "analog", "output", 3.0, "power_stage_temperature_signal", "analog"),
                    ],
                    capabilities=["power_switching", "mosfet_inverter", "three_phase_inverter", "controlled_power_stage", "regenerative_path"],
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": False, "requires_return": False}, "operating_bus_voltage_v": bus_v, "phase_count": 3},
                )
                self.add_connection(f"{gate_driver}_to_{inverter}_gates", gate_driver, inverter, "GATE_H/L[U,V,W]", "GATE_H/L[U,V,W]", "THREE_PHASE_GATE_DRIVE", "control", protocol="gate_drive", conductor_count=6, source_interface_id=f"{bid}_gate_out", target_interface_id=f"{bid}_gates")
                if self.controller_id:
                    self.add_connection(f"controller_to_{gate_driver}_pwm", self.controller_id, gate_driver, "PWM", "PWM_H/L[U,V,W]", "FOC_COMPLEMENTARY_PWM", "control", protocol="pwm", conductor_count=6, source_interface_id="compute_pwm", target_interface_id=f"{bid}_gate_pwm")
                    self.add_connection(f"controller_to_{gate_driver}_enable", self.controller_id, gate_driver, "GPIO", "ENABLE", "INVERTER_ENABLE", "safety", protocol="gpio", source_interface_id="compute_gpio_out", target_interface_id=f"{bid}_gate_enable")

                latch_mat = self.add_material(
                    f"{bid}_fault_latch",
                    "Independent hardware fault comparator and shutdown latch",
                    "Safety",
                    1,
                    "TI TLV3201-Q1 comparators + SN74LVC2G74-Q1 fault latch",
                    "Combines fast overcurrent, bus overvoltage, overtemperature, emergency-stop, and gate-driver faults into a latched gate-disable signal.",
                    "The latch and gate-disable path must remain effective with stalled or corrupted firmware.",
                    unit_cost=1.4,
                )
                latch = self.add_component(
                    f"{bid}_fault_latch",
                    "Independent hardware fault shutdown latch",
                    "Safety",
                    "safety",
                    "Latch hardware faults and force gate drive disabled independently of firmware",
                    latch_mat,
                    "3.3 V safety logic",
                    ["VCC", "GND", "OC_TRIP", "OV_TRIP", "OT_TRIP", "ESTOP_TRIP", "DRIVER_FAULT", "GATE_DISABLE", "FAULT_LATCHED"],
                    [
                        _iface(f"{bid}_latch_vcc", "VCC", "power_input", "input", 3.3, "power_input"),
                        _iface(f"{bid}_latch_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_latch_oc", "OC_TRIP", "control", "input", 3.3, "overcurrent_trip", "gpio"),
                        _iface(f"{bid}_latch_ov", "OV_TRIP", "control", "input", 3.3, "overvoltage_trip", "gpio"),
                        _iface(f"{bid}_latch_ot", "OT_TRIP", "control", "input", 3.3, "overtemperature_trip", "gpio"),
                        _iface(f"{bid}_latch_estop", "ESTOP_TRIP", "control", "input", 3.3, "emergency_trip", "gpio"),
                        _iface(f"{bid}_latch_driver", "DRIVER_FAULT", "control", "input", 3.3, "gate_driver_fault", "gpio"),
                        _iface(f"{bid}_latch_disable", "GATE_DISABLE", "control", "output", 3.3, "hardware_gate_shutdown", "gpio"),
                        _iface(f"{bid}_latch_status", "FAULT_LATCHED", "control", "output", 3.3, "latched_fault_status", "gpio"),
                    ],
                    capabilities=["safety_detection", "safety_logic", "safety_control", "hardware_fault_latch", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(latch, 3.3, "VCC", "GND", f"{bid}_latch_vcc", f"{bid}_latch_gnd")
                self.add_connection(f"{gate_driver}_to_{latch}_fault", gate_driver, latch, "FAULT_N", "DRIVER_FAULT", "GATE_DRIVER_FAULT", "control", protocol="gpio", source_interface_id=f"{bid}_gate_fault", target_interface_id=f"{bid}_latch_driver")
                self.add_connection(f"{latch}_to_{gate_driver}_shutdown", latch, gate_driver, "GATE_DISABLE", "HW_SHUTDOWN", "HARDWARE_GATE_DISABLE", "control", protocol="gpio", source_interface_id=f"{bid}_latch_disable", target_interface_id=f"{bid}_gate_shutdown")
                if self.controller_id:
                    self.add_connection(f"{latch}_to_controller_fault", latch, self.controller_id, "FAULT_LATCHED", "GPIO", "LATCHED_POWER_STAGE_FAULT", "safety", protocol="gpio", source_interface_id=f"{bid}_latch_status", target_interface_id="compute_gpio_in")
                continue

            if pattern == "phase_current_monitor_bank":
                bus_v = _motor_bus_voltage(self.prompt, 48.0)
                component = self.add_component(
                    bid, block["label"], "Sensor", "sensor", block["reason"], mat,
                    f"5 V analog supply; three isolated/shunt measurement paths rated for {bus_v:g} V bus and 100 A peak",
                    ["VCC", "GND", "PHASE_IN_UVW", "PHASE_OUT_UVW", "AOUT[U,V,W]", "OC_TRIP"],
                    [
                        _iface(f"{bid}_vcc", "VCC", "power_input", "input", 5.0, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_phase_in", "PHASE_IN_UVW", "power_input", "input", bus_v, "three_phase_current_path_input", "three_phase"),
                        _iface(f"{bid}_phase_out", "PHASE_OUT_UVW", "power_source", "output", bus_v, "three_phase_current_path_output", "three_phase"),
                        _iface(f"{bid}_aout", "AOUT[U,V,W]", "analog", "output", 3.0, "phase_current_feedback", "analog"),
                        _iface(f"{bid}_trip", "OC_TRIP", "control", "output", 3.3, "fast_overcurrent_trip", "gpio"),
                    ],
                    quantity=3,
                    capabilities=["sensor", "current_sensor", "phase_current_sensor", "safety_detection", "self_contained_powered_module", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"channel_count": 3, "power_requirements": {"requires_positive_supply": True, "requires_return": True}, "current_path_voltage_v": bus_v},
                )
                self._add_power_to(component, 5.0, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                if self.controller_id:
                    self.add_connection(f"{component}_to_controller_adc", component, self.controller_id, "AOUT[U,V,W]", "ADC", "PHASE_CURRENT_ADC", "signal", protocol="analog", conductor_count=3, source_interface_id=f"{bid}_aout", target_interface_id="compute_adc")
                continue

            if pattern == "dc_bus_voltage_monitor":
                bus_v = _motor_bus_voltage(self.prompt, 48.0)
                component = self.add_component(
                    bid, block["label"], "Sensor", "sensor", block["reason"], mat,
                    f"36-60 V monitored input; 0-3.0 V ADC output; independent threshold comparator",
                    ["VCC", "GND", "BUS_POS", "BUS_NEG", "ADC_OUT", "OV_TRIP"],
                    [
                        _iface(f"{bid}_vcc", "VCC", "power_input", "input", 3.3, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_bus_pos", "BUS_POS", "power_input", "input", bus_v, "dc_bus_measurement_input"),
                        _iface(f"{bid}_bus_neg", "BUS_NEG", "ground", "passive", 0.0, "dc_bus_return"),
                        _iface(f"{bid}_adc", "ADC_OUT", "analog", "output", 3.0, "conditioned_bus_voltage", "analog"),
                        _iface(f"{bid}_trip", "OV_TRIP", "control", "output", 3.3, "bus_overvoltage_trip", "gpio"),
                    ],
                    capabilities=["sensor", "voltage_sensor", "safety_detection", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}, "measured_bus_voltage_v": bus_v},
                )
                self._add_power_to(component, 3.3, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                if self.controller_id:
                    self.add_connection(f"{component}_to_controller_adc", component, self.controller_id, "ADC_OUT", "ADC", "DC_BUS_VOLTAGE_ADC", "signal", protocol="analog", source_interface_id=f"{bid}_adc", target_interface_id="compute_adc")
                continue

            if pattern == "dc_bus_current_monitor":
                bus_v = _motor_bus_voltage(self.prompt, 48.0)
                component = self.add_component(
                    bid, block["label"], "Sensor", "sensor", block["reason"], mat,
                    f"5 V logic supply; isolated series path rated for {bus_v:g} V bus and 100 A peak",
                    ["VCC", "GND", "IP_IN", "IP_OUT", "AOUT", "OC_TRIP"],
                    [
                        _iface(f"{bid}_vcc", "VCC", "power_input", "input", 5.0, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_ip_in", "IP_IN", "power_input", "input", bus_v, "dc_bus_current_path_input"),
                        _iface(f"{bid}_ip_out", "IP_OUT", "power_source", "output", bus_v, "dc_bus_current_path_output"),
                        _iface(f"{bid}_aout", "AOUT", "analog", "output", 3.0, "dc_bus_current_feedback", "analog"),
                        _iface(f"{bid}_trip", "OC_TRIP", "control", "output", 3.3, "dc_bus_overcurrent_trip", "gpio"),
                    ],
                    capabilities=["sensor", "current_sensor", "bus_current_sensor", "safety_detection", "self_contained_powered_module", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}, "current_path_voltage_v": bus_v},
                )
                self._add_power_to(component, 5.0, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                if self.controller_id:
                    self.add_connection(f"{component}_to_controller_adc", component, self.controller_id, "AOUT", "ADC", "DC_BUS_CURRENT_ADC", "signal", protocol="analog", source_interface_id=f"{bid}_aout", target_interface_id="compute_adc")
                continue

            if pattern == "three_phase_motor_load":
                bus_v = _motor_bus_voltage(self.prompt, supply or 48.0)
                self.add_component(
                    bid, block["label"], "Actuator", "actuator", block["reason"], mat,
                    f"External three-phase BLDC/PMSM load; {bus_v:g} V-class winding system",
                    ["PHASE_UVW", "HALL_5V", "HALL_GND", "HALL_ABC", "MOTOR_NTC"],
                    [
                        _iface(f"{bid}_phase", "PHASE_UVW", "power_input", "input", bus_v, "three_phase_motor_input", "three_phase"),
                        _iface(f"{bid}_hall_vcc", "HALL_5V", "power_input", "input", 5.0, "hall_excitation"),
                        _iface(f"{bid}_hall_gnd", "HALL_GND", "ground", "passive", 0.0, "hall_return"),
                        _iface(f"{bid}_hall", "HALL_ABC", "control", "output", 5.0, "hall_sensor_outputs", "gpio"),
                        _iface(f"{bid}_ntc", "MOTOR_NTC", "analog", "output", 3.0, "motor_temperature_signal", "analog"),
                    ],
                    capabilities=["actuator", "controlled_load", "three_phase_motor", "brushless_motor", "external_interface"],
                    external=True,
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": False, "requires_return": False}, "phase_count": 3},
                )
                continue

            if pattern == "rotor_hall_input":
                component = self.add_component(
                    bid, block["label"], "Sensor", "sensor", block["reason"], mat,
                    "5 V Hall excitation; protected/open-collector conditioning to 3.3 V timer inputs",
                    ["VCC_5V", "GND", "HALL_RAW_ABC", "HALL_LOGIC_ABC", "SENSOR_FAULT"],
                    [
                        _iface(f"{bid}_vcc", "VCC_5V", "power_input", "input", 5.0, "hall_sensor_excitation"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "sensor_return"),
                        _iface(f"{bid}_raw", "HALL_RAW_ABC", "control", "input", 5.0, "raw_hall_inputs", "gpio"),
                        _iface(f"{bid}_logic", "HALL_LOGIC_ABC", "control", "output", 3.3, "conditioned_hall_outputs", "gpio"),
                        _iface(f"{bid}_fault", "SENSOR_FAULT", "safety", "output", 3.3, "hall_supply_fault", "safety"),
                    ],
                    quantity=3,
                    capabilities=["sensor", "rotor_position_sensor", "signal_conditioning", "self_contained_powered_module", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"channel_count": 3, "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(component, 5.0, "VCC_5V", "GND", f"{bid}_vcc", f"{bid}_gnd")
                if self.controller_id:
                    self.add_connection(f"{component}_to_controller_hall", component, self.controller_id, "HALL_LOGIC_ABC", "GPIO", "ROTOR_HALL_CAPTURE", "control", protocol="gpio", conductor_count=3, source_interface_id=f"{bid}_logic", target_interface_id="compute_gpio_in")
                continue

            if pattern == "temperature_monitor_bank":
                component = self.add_component(
                    bid, block["label"], "Sensor", "sensor", block["reason"], mat,
                    "3.3 V conditioning; three NTC channels; independent overtemperature comparator",
                    ["VCC", "GND", "NTC_IN[1..3]", "ADC_OUT[1..3]", "OT_TRIP"],
                    [
                        _iface(f"{bid}_vcc", "VCC", "power_input", "input", 3.3, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_ntc", "NTC_IN[1..3]", "analog", "input", 3.0, "temperature_sensor_inputs", "analog"),
                        _iface(f"{bid}_adc", "ADC_OUT[1..3]", "analog", "output", 3.0, "temperature_feedback", "analog"),
                        _iface(f"{bid}_trip", "OT_TRIP", "control", "output", 3.3, "hardware_overtemperature_trip", "gpio"),
                    ],
                    quantity=3,
                    capabilities=["sensor", "temperature_sensor", "safety_detection", "self_contained_powered_module", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"channel_count": 3, "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(component, 3.3, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                if self.controller_id:
                    self.add_connection(f"{component}_to_controller_adc", component, self.controller_id, "ADC_OUT[1..3]", "ADC", "TEMPERATURE_ADC", "signal", protocol="analog", conductor_count=3, source_interface_id=f"{bid}_adc", target_interface_id="compute_adc")
                continue

            if pattern == "brake_chopper":
                bus_v = _motor_bus_voltage(self.prompt, supply or 48.0)
                component = self.add_component(
                    bid, block["label"], "Power Stage", "actuator", block["reason"], mat,
                    f"36-60 V DC bus; 100 V switching device; external pulse-rated resistor",
                    ["BUS_POS", "BUS_NEG", "CHOPPER_OUT", "PWM_CTRL", "HW_OV_ENABLE", "RESISTOR_PRESENT"],
                    [
                        _iface(f"{bid}_bus_pos", "BUS_POS", "power_input", "input", bus_v, "dc_bus_input"),
                        _iface(f"{bid}_bus_neg", "BUS_NEG", "ground", "passive", 0.0, "dc_bus_return"),
                        _iface(f"{bid}_out", "CHOPPER_OUT", "power_source", "output", bus_v, "brake_resistor_output"),
                        _iface(f"{bid}_ctrl", "PWM_CTRL", "control", "input", 3.3, "brake_chopper_pwm", "pwm"),
                        _iface(f"{bid}_hw", "HW_OV_ENABLE", "control", "input", 3.3, "hardware_overvoltage_enable", "gpio"),
                        _iface(f"{bid}_present", "RESISTOR_PRESENT", "control", "output", 3.3, "brake_resistor_presence", "gpio"),
                    ],
                    capabilities=["power_switching", "brake_chopper", "regenerative_energy_handling", "controlled_load_driver"],
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": False, "requires_return": False}, "operating_bus_voltage_v": bus_v},
                )
                resistor_mat = self.add_material(
                    f"{bid}_resistor",
                    "External pulse-rated braking resistor",
                    "External Load",
                    1,
                    "Application-selected 1.5-2.0 ohm resistor, 2 kW for 5 s and approximately 500 W continuous as required",
                    "Dissipates regenerative energy that the battery cannot accept.",
                    "Final resistance, pulse energy, continuous rating, mounting, connector, cable inductance, and burn protection are application-dependent.",
                    external=True,
                )
                resistor = self.add_component(
                    f"{bid}_resistor", "External brake resistor", "Actuator", "actuator", "External regenerative-energy sink", resistor_mat,
                    f"{bus_v:g} V-class pulse load", ["CHOPPER_IN", "BUS_NEG"],
                    [_iface(f"{bid}_res_in", "CHOPPER_IN", "power_input", "input", bus_v, "brake_resistor_input"), _iface(f"{bid}_res_neg", "BUS_NEG", "ground", "passive", 0.0, "dc_bus_return")],
                    capabilities=["controlled_load", "brake_resistor", "external_interface"], external=True, requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": False, "requires_return": False}},
                )
                self.add_connection(f"{component}_to_{resistor}", component, resistor, "CHOPPER_OUT", "CHOPPER_IN", "BRAKE_RESISTOR_PULSE_POWER", "switched_power", protocol="brake_chopper", source_interface_id=f"{bid}_out", target_interface_id=f"{bid}_res_in")
                if self.controller_id:
                    self.add_connection(f"controller_to_{component}_pwm", self.controller_id, component, "PWM", "PWM_CTRL", "BRAKE_CHOPPER_PWM", "control", protocol="pwm", source_interface_id="compute_pwm", target_interface_id=f"{bid}_ctrl")
                    self.add_connection(f"{component}_to_controller_presence", component, self.controller_id, "RESISTOR_PRESENT", "GPIO", "BRAKE_RESISTOR_PRESENT", "control", protocol="gpio", source_interface_id=f"{bid}_present", target_interface_id="compute_gpio_in")
                continue

            if pattern == "emergency_shutdown_input":
                component = self.add_component(
                    bid, block["label"], "Sensor", "safety", block["reason"], mat,
                    "Protected external interlock loop with 3.3 V hardware-trip output",
                    ["VCC", "GND", "INTERLOCK_IN", "INTERLOCK_COM", "HW_TRIP", "MONITOR"],
                    [
                        _iface(f"{bid}_vcc", "VCC", "power_input", "input", 3.3, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_contact", "INTERLOCK_IN", "control", "input", None, "emergency_interlock_contact", "safety"),
                        _iface(f"{bid}_common", "INTERLOCK_COM", "ground", "passive", 0.0, "interlock_reference"),
                        _iface(f"{bid}_trip", "HW_TRIP", "control", "output", 3.3, "emergency_shutdown_trip", "gpio"),
                        _iface(f"{bid}_monitor", "MONITOR", "control", "output", 3.3, "interlock_monitor", "gpio"),
                    ],
                    capabilities=["sensor", "safety_detection", "safety_control", "emergency_shutdown", "external_interface", "consumes_power", "requires_positive_supply", "requires_return"],
                    external=False,
                    requirement_ids=reqs,
                    extra={"normalized_category": "sensor", "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(component, 3.3, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                if self.controller_id:
                    self.add_connection(f"{component}_to_controller_monitor", component, self.controller_id, "MONITOR", "GPIO", "EMERGENCY_INTERLOCK_STATUS", "safety", protocol="gpio", source_interface_id=f"{bid}_monitor", target_interface_id="compute_gpio_in")
                logic_source, _pin, logic_return, _iface_id = self._rail_for_voltage(3.3)
                if logic_source:
                    self.add_connection(f"{logic_source}_to_{component}_interlock_common", logic_source, component, logic_return, "INTERLOCK_COM", "INTERLOCK_REFERENCE", "ground", target_interface_id=f"{bid}_common")
                continue

            if pattern == "cooling_baseplate":
                component = self.add_component(
                    bid, block["label"], "Mechanical", "mechanical", block["reason"], mat,
                    "IP65 aluminum enclosure/baseplate with qualified thermal and high-current interfaces",
                    ["POWER_STAGE_MOUNT", "GATE_DRIVER_MOUNT", "PCB_MOUNT", "BUSBAR_PATH", "CABLE_STRAIN_RELIEF"],
                    [
                        _iface(f"{bid}_power_mount", "POWER_STAGE_MOUNT", "mechanical", "passive", None, "thermal_power_stage_mount", "mechanical"),
                        _iface(f"{bid}_pcb_mount", "PCB_MOUNT", "mechanical", "passive", None, "pcb_mount", "mechanical"),
                        _iface(f"{bid}_busbar", "BUSBAR_PATH", "mechanical", "passive", None, "high_current_conductor_path", "mechanical"),
                    ],
                    capabilities=["mechanical_structure", "thermal_management", "high_current_path", "environmental_protection"],
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": False, "requires_return": False}},
                )
                continue

            if pattern == "automotive_serdes_camera_bank":
                camera_count = qty
                camera_mat = self.add_material(
                    f"{bid}_cameras",
                    f"{camera_count} synchronized automotive cameras and serializers",
                    "External Interface",
                    camera_count,
                    "Application-qualified FPD-Link camera modules with compatible remote serializers",
                    "Provides the four synchronized YUV422 1080p60 image sources.",
                    "External camera modules and cable assemblies are product-selected items; verify PoC, EMC, cable loss, diagnostics, and synchronization.",
                    external=True,
                )
                cameras = self.add_component(
                    f"{bid}_cameras",
                    f"{camera_count} synchronized FPD-Link camera modules",
                    "Camera",
                    "sensor",
                    "External synchronized video sources",
                    camera_mat,
                    "External/PoC camera power; serialized video output",
                    [f"FPD_LINK_OUT[1..{camera_count}]", "FSYNC_IN"],
                    [
                        _iface(f"{bid}_camera_links", f"FPD_LINK_OUT[1..{camera_count}]", "data", "output", None, "fpd_link_video", "fpd_link"),
                        _iface(f"{bid}_camera_fsync", "FSYNC_IN", "control", "input", None, "camera_frame_sync", "frame_sync"),
                    ],
                    quantity=camera_count,
                    capabilities=["camera", "external_interface", "synchronized_video_source"],
                    external=True,
                    requirement_ids=reqs,
                    extra={"channel_count": camera_count, "power_requirements": {"requires_positive_supply": False, "requires_return": False}},
                )
                logic_v = _float(self.selection.get("compute", {}).get("io_voltage_v"), 1.8)
                deserializer = self.add_component(
                    bid,
                    block["label"],
                    "Communication",
                    "sensor",
                    block["reason"],
                    mat,
                    f"{supply:g} V management; {camera_count} FPD-Link inputs; CSI-2 output",
                    ["VCC", "GND", f"FPD_LINK_IN[1..{camera_count}]", "CSI2_TX", "SDA", "SCL", "FSYNC", "INT_N"],
                    [
                        _iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_links", f"FPD_LINK_IN[1..{camera_count}]", "data", "input", None, "fpd_link_video", "fpd_link"),
                        _iface(f"{bid}_csi2", "CSI2_TX", "data", "output", None, "csi2_video_output", "csi2"),
                        _iface(f"{bid}_sda", "SDA", "data", "bidirectional", logic_v, "i2c_sda", "i2c"),
                        _iface(f"{bid}_scl", "SCL", "data", "input", logic_v, "i2c_scl", "i2c"),
                        _iface(f"{bid}_fsync", "FSYNC", "control", "output", logic_v, "camera_frame_sync", "frame_sync"),
                        _iface(f"{bid}_int", "INT_N", "control", "output", logic_v, "link_fault_interrupt", "gpio"),
                    ],
                    capabilities=["camera_ingress", "automotive_serdes", "csi2_source", "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"channel_count": camera_count, "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(deserializer, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                self.add_connection(
                    f"{cameras}_to_{deserializer}_links",
                    cameras,
                    deserializer,
                    f"FPD_LINK_OUT[1..{camera_count}]",
                    f"FPD_LINK_IN[1..{camera_count}]",
                    "FPD_LINK_CAMERA_VIDEO",
                    "data",
                    protocol="fpd_link",
                    conductor_count=camera_count,
                    source_interface_id=f"{bid}_camera_links",
                    target_interface_id=f"{bid}_links",
                    extra={"channel_count": camera_count, "independent_streams": True},
                )
                self._add_i2c_bundle(deserializer, bid)
                if self.controller_id:
                    fsync_pin, fsync_iface = self._ensure_controller_io_interface("gpio", "output", "output", logic_v, f"{bid}_fsync", "CAM_FSYNC", kind="control")
                    irq_pin, irq_iface = self._ensure_controller_io_interface("gpio", "input", "input", logic_v, f"{bid}_irq", "CAM_LINK_IRQ", kind="control")
                    self.add_connection(
                        f"controller_to_{deserializer}_fsync",
                        self.controller_id,
                        deserializer,
                        fsync_pin,
                        "FSYNC",
                        "CAMERA_FRAME_SYNC",
                        "control",
                        protocol="frame_sync",
                        source_interface_id=fsync_iface,
                        target_interface_id=f"{bid}_fsync",
                    )
                    self.add_connection(
                        f"{deserializer}_to_controller_irq",
                        deserializer,
                        self.controller_id,
                        "INT_N",
                        irq_pin,
                        "CAMERA_LINK_FAULT_IRQ",
                        "control",
                        protocol="gpio",
                        source_interface_id=f"{bid}_int",
                        target_interface_id=irq_iface,
                    )
                continue

            if pattern == "video_pl_pipeline":
                pipeline = self.add_component(
                    bid,
                    block["label"],
                    "Functional Block",
                    "compute",
                    block["reason"],
                    "compute",
                    "Integrated programmable-logic function; no separate physical part",
                    ["VIDEO_IN", "AXI_MM", "TENSOR_DMA", "OVERLAY_META", "VIDEO_OUT", "CTRL", "CLOCK", "RESET_N"],
                    [
                        _iface(f"{bid}_video_in", "VIDEO_IN", "data", "input", None, "axi_stream_video_input", "axi_stream_video"),
                        _iface(f"{bid}_axi_mm", "AXI_MM", "data", "bidirectional", None, "axi_memory_mapped_dma", "axi_mm"),
                        _iface(f"{bid}_tensor", "TENSOR_DMA", "data", "output", None, "inference_tensor_stream", "axi_stream"),
                        _iface(f"{bid}_overlay", "OVERLAY_META", "data", "input", None, "overlay_metadata", "axi_stream"),
                        _iface(f"{bid}_video_out", "VIDEO_OUT", "data", "output", None, "composited_video_output", "axi_stream_video"),
                        _iface(f"{bid}_ctrl", "CTRL", "control", "input", _float(self.selection.get("compute", {}).get("io_voltage_v"), 1.8), "processor_to_fabric_control", "axi_lite"),
                        _iface(f"{bid}_clock", "CLOCK", "data", "input", None, "video_fabric_clock", "clock"),
                        _iface(f"{bid}_reset", "RESET_N", "control", "input", _float(self.selection.get("compute", {}).get("io_voltage_v"), 1.8), "video_pipeline_reset", "reset"),
                    ],
                    capabilities=[
                        "integrated_logic", "pl_video_pipeline", "video_preprocessing", "camera_synchronization",
                        "frame_id_tracking", "tensor_generation", "video_dma", "mosaic_compositor",
                        "overlay_blending", "clock_domain_crossing", "processor_fabric_interface",
                    ],
                    requirement_ids=reqs,
                    extra={"integrated_into": self.controller_id, "physical_instance_id": self.controller_id, "power_requirements": {"requires_positive_supply": False, "requires_return": False}},
                )
                if self.controller_id:
                    ctrl_iface = self._ensure_controller_custom_interface("compute_axi_lite_video_ctrl", "AXI_LITE_VIDEO_CTRL", kind="control", direction="output", voltage=_float(self.selection.get("compute", {}).get("io_voltage_v"), 1.8), role="processor_to_fabric_control", protocol="axi_lite")
                    dma_iface = self._ensure_controller_custom_interface("compute_axi_mm_video_dma", "AXI_MM_VIDEO_DMA", kind="data", direction="bidirectional", voltage=None, role="axi_memory_mapped_dma", protocol="axi_mm")
                    clock_iface = self._ensure_controller_custom_interface("compute_video_fabric_clock", "VIDEO_FABRIC_CLOCK", kind="data", direction="output", voltage=None, role="video_fabric_clock", protocol="clock")
                    self.add_connection(f"controller_to_{pipeline}_ctrl", self.controller_id, pipeline, "AXI_LITE_VIDEO_CTRL", "CTRL", "PROCESSOR_TO_FABRIC_CONTROL", "control", protocol="axi_lite", source_interface_id=ctrl_iface, target_interface_id=f"{bid}_ctrl", internal=True)
                    self.add_connection(f"controller_to_{pipeline}_dma", self.controller_id, pipeline, "AXI_MM_VIDEO_DMA", "AXI_MM", "VIDEO_DMA_MEMORY_MAP", "data", protocol="axi_mm", source_interface_id=dma_iface, target_interface_id=f"{bid}_axi_mm", internal=True)
                    self.add_connection(f"controller_to_{pipeline}_clock", self.controller_id, pipeline, "VIDEO_FABRIC_CLOCK", "CLOCK", "VIDEO_FABRIC_CLOCK", "data", protocol="clock", source_interface_id=clock_iface, target_interface_id=f"{bid}_clock", internal=True)
                    self.add_connection(f"controller_to_{pipeline}_reset", self.controller_id, pipeline, "RESET_N", "RESET_N", "VIDEO_PIPELINE_RESET", "control", protocol="reset", source_interface_id="compute_reset", target_interface_id=f"{bid}_reset", internal=True)
                continue

            if pattern == "ai_accelerator_pcie":
                logic_v = _float(self.selection.get("compute", {}).get("io_voltage_v"), 1.8)
                accelerator = self.add_component(
                    bid,
                    block["label"],
                    "Accelerator",
                    "compute",
                    block["reason"],
                    mat,
                    f"{supply:g} V module; PCIe data interface",
                    ["3V3", "GND", "PCIE_RX", "PCIE_TX", "PERST_N", "REFCLK"],
                    [
                        _iface(f"{bid}_vcc", "3V3", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_rx", "PCIE_RX", "data", "input", None, "pcie_rx", "pcie"),
                        _iface(f"{bid}_tx", "PCIE_TX", "data", "output", None, "pcie_tx", "pcie"),
                        _iface(f"{bid}_reset", "PERST_N", "control", "input", logic_v, "pcie_reset", "pcie"),
                        _iface(f"{bid}_refclk", "REFCLK", "data", "input", None, "pcie_reference_clock", "pcie"),
                    ],
                    capabilities=["ai_accelerator", "pcie_endpoint", "inference_engine", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(accelerator, supply, "3V3", "GND", f"{bid}_vcc", f"{bid}_gnd")
                if self.controller_id:
                    tx_iface = self._ensure_controller_custom_interface("compute_pcie_tx", "PCIE_TX", direction="output", role="pcie_tx", protocol="pcie")
                    rx_iface = self._ensure_controller_custom_interface("compute_pcie_rx", "PCIE_RX", direction="input", role="pcie_rx", protocol="pcie")
                    rst_iface = self._ensure_controller_custom_interface("compute_pcie_reset", "PCIE_PERST_N", kind="control", direction="output", voltage=logic_v, role="pcie_reset", protocol="pcie")
                    clk_iface = self._ensure_controller_custom_interface("compute_pcie_refclk", "PCIE_REFCLK", direction="output", role="pcie_reference_clock", protocol="pcie")
                    self.add_connection("controller_to_ai_accelerator_pcie_tx", self.controller_id, accelerator, "PCIE_TX", "PCIE_RX", "PCIE_TX", "data", protocol="pcie", conductor_count=2, source_interface_id=tx_iface, target_interface_id=f"{bid}_rx")
                    self.add_connection("ai_accelerator_to_controller_pcie_rx", accelerator, self.controller_id, "PCIE_TX", "PCIE_RX", "PCIE_RX", "data", protocol="pcie", conductor_count=2, source_interface_id=f"{bid}_tx", target_interface_id=rx_iface)
                    self.add_connection("controller_to_ai_accelerator_reset", self.controller_id, accelerator, "PCIE_PERST_N", "PERST_N", "PCIE_RESET", "control", protocol="pcie", source_interface_id=rst_iface, target_interface_id=f"{bid}_reset")
                    self.add_connection("controller_to_ai_accelerator_refclk", self.controller_id, accelerator, "PCIE_REFCLK", "REFCLK", "PCIE_REFCLK", "data", protocol="pcie", source_interface_id=clk_iface, target_interface_id=f"{bid}_refclk")
                continue

            if pattern == "display_output_hdmi_dp":
                protocol = "displayport" if "display" in str(block.get("protocol") or "").lower() else "hdmi"
                display = self.add_component(
                    bid,
                    block["label"],
                    "Communication",
                    "display",
                    block["reason"],
                    mat,
                    f"{supply:g} V output subsystem; 3840x2160p60",
                    ["VCC", "GND", "VIDEO_IN", "AUX_DDC", "HPD", "DISPLAY_OUT"],
                    [
                        _iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_video_in", "VIDEO_IN", "data", "input", None, "display_video_input", protocol),
                        _iface(f"{bid}_aux", "AUX_DDC", "data", "bidirectional", None, "display_control_channel", protocol),
                        _iface(f"{bid}_hpd", "HPD", "control", "output", _float(self.selection.get("compute", {}).get("io_voltage_v"), 1.8), "display_hotplug", protocol),
                        _iface(f"{bid}_out", "DISPLAY_OUT", "data", "output", None, "external_display_output", protocol),
                    ],
                    capabilities=["display_output", "4k60_output", "video_transmitter", "external_interface", "consumes_power", "requires_positive_supply", "requires_return"],
                    external=external,
                    requirement_ids=reqs,
                    extra={"resolution": "3840x2160", "frame_rate_hz": 60, "preferred_pixel_format": "YUV422", "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(display, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                if self.controller_id:
                    video_iface = self._ensure_controller_custom_interface("compute_display_video_out", "DISPLAY_VIDEO_OUT", direction="output", role="display_video_output", protocol=protocol)
                    self.add_connection("controller_to_display_output_video", self.controller_id, display, "DISPLAY_VIDEO_OUT", "VIDEO_IN", "4K60_DISPLAY_VIDEO", "data", protocol=protocol, source_interface_id=video_iface, target_interface_id=f"{bid}_video_in")
                continue

            if pattern == "strain_gauge_frontend_bank":
                frontend = self.add_component(
                    bid,
                    block["label"],
                    "Sensor Interface",
                    "sensor",
                    block["reason"],
                    mat,
                    "2.5 V ratiometric bridge excitation; differential analog outputs",
                    [f"EXC_P[1..{qty}]", f"EXC_N[1..{qty}]", f"SIG_P[1..{qty}]", f"SIG_N[1..{qty}]", f"ADC_P[1..{qty}]", f"ADC_N[1..{qty}]", "SHIELD"],
                    [
                        _iface(f"{bid}_exc", f"EXC_P[1..{qty}]", "power_input", "input", 2.5, "bridge_excitation"),
                        _iface(f"{bid}_return", f"EXC_N[1..{qty}]", "ground", "passive", 0.0, "bridge_return"),
                        _iface(f"{bid}_sensor", f"SIG_P/N[1..{qty}]", "analog", "input", None, "strain_bridge_input", "differential_analog"),
                        _iface(f"{bid}_adc", f"ADC_P/N[1..{qty}]", "analog", "output", None, "conditioned_bridge_output", "differential_analog"),
                        _iface(f"{bid}_shield", "SHIELD", "ground", "passive", 0.0, "cable_shield"),
                    ],
                    quantity=qty,
                    capabilities=["strain_gauge_frontend", "external_interface", "signal_conditioning", "ratiometric_sensor_port"],
                    external=external,
                    requirement_ids=reqs,
                    extra={"channel_count": qty, "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                continue

            if pattern == "simultaneous_adc_bank":
                adc = self.add_component(
                    bid,
                    block["label"],
                    "Converter",
                    "sensor",
                    block["reason"],
                    mat,
                    f"{supply:g} V supply; simultaneous differential conversion",
                    ["VDD", "GND", f"AIN_P[1..4]", f"AIN_N[1..4]", "VREF", "SCK", "MOSI", "MISO", "CS", "DRDY"],
                    [
                        _iface(f"{bid}_vdd", "VDD", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_ain", "AIN_P/N[1..4]", "analog", "input", None, "simultaneous_differential_inputs", "differential_analog"),
                        _iface(f"{bid}_vref", "VREF", "analog", "input", 2.5, "adc_reference", "analog_reference"),
                        _iface(f"{bid}_sck", "SCK", "data", "input", supply, "spi_clock", "spi"),
                        _iface(f"{bid}_mosi", "MOSI", "data", "input", supply, "spi_mosi", "spi"),
                        _iface(f"{bid}_miso", "MISO", "data", "output", supply, "spi_miso", "spi"),
                        _iface(f"{bid}_cs", "CS", "control", "input", supply, "spi_chip_select", "spi"),
                        _iface(f"{bid}_drdy", "DRDY", "control", "output", supply, "data_ready", "gpio"),
                    ],
                    capabilities=["adc", "simultaneous_sampling_adc", "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"channel_count": 4, "resolution_bits": 24, "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(adc, supply, "VDD", "GND", f"{bid}_vdd", f"{bid}_gnd")
                self._add_spi_bundle(adc, bid)
                if self.controller_id:
                    drdy_pin, drdy_iface = self._ensure_controller_io_interface("gpio", "input", "input", supply, f"{bid}_drdy", "ADC_DRDY", kind="control")
                    self.add_connection(f"{adc}_to_controller_drdy", adc, self.controller_id, "DRDY", drdy_pin, "ADC_DATA_READY", "control", protocol="gpio", source_interface_id=f"{bid}_drdy", target_interface_id=drdy_iface)
                continue

            if pattern == "bridge_excitation_reference":
                reference = self.add_component(
                    bid,
                    block["label"],
                    "Reference",
                    "power",
                    block["reason"],
                    mat,
                    f"{supply:g} V input; regulated 2.5 V excitation/reference output",
                    ["VIN", "GND", "VEXC_2V5", "VREF_2V5"],
                    [
                        _iface(f"{bid}_vin", "VIN", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_exc", "VEXC_2V5", "power_source", "output", 2.5, "bridge_excitation"),
                        _iface(f"{bid}_ref", "VREF_2V5", "analog", "output", 2.5, "adc_reference", "analog_reference"),
                    ],
                    capabilities=["voltage_reference", "bridge_excitation_source", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(reference, supply, "VIN", "GND", f"{bid}_vin", f"{bid}_gnd")
                continue

            if pattern == "opto_triac_ac_output_bank":
                opto_mat = self.add_material(f"{bid}_opto", f"{qty} optotriac drivers", "Driver", qty, "onsemi MOC3063M", "Provides optical control-path isolation and zero-cross gate drive.", "Use one input resistor and one optotriac per channel.", unit_cost=0.42 * qty)
                opto = self.add_component(f"{bid}_opto", f"{qty} optotriac drivers", "Driver", "actuator", "Isolated logic-to-triac gate stage", opto_mat, "3.3 V LED input; isolated field output", [f"IN[1..{qty}]", "LOGIC_GND", f"OUT[1..{qty}]"], [_iface(f"{bid}_opto_in", f"IN[1..{qty}]", "control", "input", 3.3, "control_input", "gpio"), _iface(f"{bid}_opto_gnd", "LOGIC_GND", "ground", "passive", 0.0, "ground_reference"), _iface(f"{bid}_opto_out", f"OUT[1..{qty}]", "control", "output", None, "isolated_gate_output")], quantity=qty, capabilities=["driver", "isolation_device"], requirement_ids=reqs, extra={"channel_count": qty, "power_requirements": {"requires_positive_supply": False, "requires_return": False}})
                triac_mat = self.add_material(f"{bid}_triac", f"{qty} power triacs", "Driver", qty, "STMicroelectronics BTA08-600CWRG", "Switches each 24 VAC inductive field load with voltage/current/surge margin.", "Verify heat rise at 1 A RMS continuous and 2 A/500 ms inrush.", unit_cost=0.72 * qty)
                triac = self.add_component(
                    bid,
                    block["label"],
                    "Driver",
                    "actuator",
                    "Multi-channel series AC power switch",
                    triac_mat,
                    "24 VAC operating",
                    [f"GATE[1..{qty}]", "AC_LINE", f"ZONE_OUT[1..{qty}]"],
                    [
                        _iface(f"{bid}_gate", f"GATE[1..{qty}]", "control", "input", None, "gate_input"),
                        _iface(f"{bid}_line", "AC_LINE", "power_input", "input", 24.0, "ac_line"),
                        _iface(f"{bid}_out", f"ZONE_OUT[1..{qty}]", "power_source", "output", 24.0, "switched_ac_output"),
                    ],
                    quantity=qty,
                    capabilities=["driver", "power_switching", "ac_switch"],
                    requirement_ids=reqs,
                    extra={
                        "channel_count": qty,
                        "operating_voltage_v": 24.0,
                        "voltage_rating_v": 600.0,
                        "power_requirements": {"requires_positive_supply": False, "requires_return": False},
                    },
                )
                if self.controller_id:
                    self.add_connection(f"controller_to_{opto}", self.controller_id, opto, "GPIO", f"IN[1..{qty}]", "ZONE_CONTROL", "control", protocol="gpio", conductor_count=qty, source_interface_id="compute_gpio_out", target_interface_id=f"{bid}_opto_in")
                self.add_connection(f"{opto}_to_{triac}", opto, triac, f"OUT[1..{qty}]", f"GATE[1..{qty}]", "ISOLATED_TRIAC_GATE", "control", conductor_count=qty, source_interface_id=f"{bid}_opto_out", target_interface_id=f"{bid}_gate")
                field_feed = self.rails.get("field_line_source")
                feed_component = self.component(field_feed) or {}
                source_pin = "LINE_OUT" if "LINE_OUT" in feed_component.get("pins", []) else "VPROTECTED"
                source_iface = "field_prot_out" if source_pin == "LINE_OUT" else "prot_out"
                self.add_connection(f"field_feed_to_{triac}", field_feed, triac, source_pin, "AC_LINE", "24VAC_FUSED_MONITORED", "ac_power", source_interface_id=source_iface, target_interface_id=f"{bid}_line")
                for domain in self.power_domains:
                    if domain.get("id") == "field_24vac":
                        domain.setdefault("consumer_component_ids", []).append(triac)
                # Required support networks are concrete graph nodes, not BOM prose.
                snubber_mat = self.add_material(f"{bid}_snubber", f"{qty} RC snubber networks", "Protection", qty, "KEMET P409CP224M275AH101 RC suppression module", "Suppresses inductive valve/cable transients and false triac triggering.", "One series RC network across each switched load; confirm values by transient test.", unit_cost=0.32 * qty)
                snubber = self.add_component(f"{bid}_snubber", f"{qty} RC snubber networks", "Passive", "power", "Across-load transient suppression", snubber_mat, "24 VAC operating; 275 VAC capacitor rating", [f"LINE[1..{qty}]", "COMMON"], [_iface(f"{bid}_snub_line", f"LINE[1..{qty}]", "power_input", "passive", 24.0, "protected_net"), _iface(f"{bid}_snub_common", "COMMON", "ground", "passive", 0.0, "protected_return")], quantity=qty, capabilities=["passive", "protection"], requirement_ids=reqs, extra={"across_nets": ["ZONE_OUT", "24VAC_COMMON"], "voltage_rating_v": 275.0, "operating_voltage_v": 24.0})
                self.add_connection(f"{triac}_to_{snubber}", triac, snubber, f"ZONE_OUT[1..{qty}]", f"LINE[1..{qty}]", "ZONE_SWITCHED_AC", "ac_power", conductor_count=qty, source_interface_id=f"{bid}_out", target_interface_id=f"{bid}_snub_line")
                common_source = self.rails.get("field_common_source")
                self.add_connection(f"field_common_to_{snubber}", common_source, snubber, "SEC_COMMON" if "24vac" in common_source else "SOURCE_NEG", "COMMON", "24VAC_COMMON", "ac_return", source_interface_id="field_common" if "24vac" in common_source else "source_neg", target_interface_id=f"{bid}_snub_common")
                continue

            if pattern == "jesd204b_adc_bank":
                lane_count = max(1, qty * 2)
                component = self.add_component(
                    bid,
                    block["label"],
                    "Converter",
                    "sensor",
                    block["reason"],
                    mat,
                    f"{supply:g} V converter rails; {lane_count} JESD204B serial lanes",
                    ["VDD", "GND", f"JESD_TX[1..{lane_count}]", "DEVCLK", "SYSREF", "SYNC_N", "SCK", "MOSI", "MISO", f"CS[1..{qty}]"],
                    [
                        _iface(f"{bid}_vdd", "VDD", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_jesd_tx", f"JESD_TX[1..{lane_count}]", "data", "output", None, "jesd204b_tx_lanes", "jesd204b"),
                        _iface(f"{bid}_devclk", "DEVCLK", "data", "input", None, "jesd204b_device_clock", "jesd204b"),
                        _iface(f"{bid}_sysref", "SYSREF", "data", "input", None, "jesd204b_sysref", "jesd204b"),
                        _iface(f"{bid}_sync", "SYNC_N", "control", "input", None, "jesd204b_sync", "jesd204b"),
                        _iface(f"{bid}_sck", "SCK", "data", "input", supply, "spi_clock", "spi"),
                        _iface(f"{bid}_mosi", "MOSI", "data", "input", supply, "spi_mosi", "spi"),
                        _iface(f"{bid}_miso", "MISO", "data", "output", supply, "spi_miso", "spi"),
                        _iface(f"{bid}_cs", f"CS[1..{qty}]", "control", "input", supply, "spi_chip_select", "spi"),
                    ],
                    quantity=qty,
                    capabilities=["sensor", "adc", "jesd204b_converter", "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"],
                    external=external,
                    requirement_ids=reqs,
                    extra={
                        "channel_count": max(qty * 2, qty),
                        "lane_count": lane_count,
                        "active_protocols": ["jesd204b", "spi"],
                        "multi_protocol_required": True,
                        "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                    },
                )
                self._add_power_to(component, supply, "VDD", "GND", f"{bid}_vdd", f"{bid}_gnd")
                self._add_spi_bundle(component, bid)
                if self.controller_id:
                    rx_iface = f"compute_jesd_rx_{bid}"
                    sync_iface = f"compute_jesd_sync_{bid}"
                    self._append_component_interface(
                        self.controller_id,
                        _iface(rx_iface, f"JESD_RX_{bid.upper()}[1..{lane_count}]", "data", "input", None, "jesd204b_rx_lanes", "jesd204b"),
                    )
                    self._append_component_interface(
                        self.controller_id,
                        _iface(sync_iface, f"JESD_SYNC_N_{bid.upper()}", "control", "output", None, "jesd204b_sync", "jesd204b"),
                    )
                    self.add_connection(
                        f"{component}_to_controller_jesd_lanes",
                        component,
                        self.controller_id,
                        f"JESD_TX[1..{lane_count}]",
                        f"JESD_RX_{bid.upper()}[1..{lane_count}]",
                        "JESD204B_LANES",
                        "data",
                        protocol="jesd204b",
                        conductor_count=lane_count * 2,
                        source_interface_id=f"{bid}_jesd_tx",
                        target_interface_id=rx_iface,
                        extra={"lane_count": lane_count, "subclass": 1, "deterministic_latency": True},
                    )
                    self.add_connection(
                        f"controller_to_{component}_jesd_sync",
                        self.controller_id,
                        component,
                        f"JESD_SYNC_N_{bid.upper()}",
                        "SYNC_N",
                        "JESD204B_SYNC_N",
                        "control",
                        protocol="jesd204b",
                        source_interface_id=sync_iface,
                        target_interface_id=f"{bid}_sync",
                    )
                continue

            if pattern == "jesd_clock_tree":
                component = self.add_component(
                    bid,
                    block["label"],
                    "Clock",
                    "compute",
                    block["reason"],
                    mat,
                    f"{supply:g} V low-jitter clock and SYSREF distribution",
                    ["VCC", "GND", "REF_IN", "DEVCLK_OUT", "SYSREF_OUT", "SCK", "MOSI", "MISO", "CS"],
                    [
                        _iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_devclk", "DEVCLK_OUT", "data", "output", None, "jesd204b_device_clock", "jesd204b"),
                        _iface(f"{bid}_sysref", "SYSREF_OUT", "data", "output", None, "jesd204b_sysref", "jesd204b"),
                        _iface(f"{bid}_sck", "SCK", "data", "input", supply, "spi_clock", "spi"),
                        _iface(f"{bid}_mosi", "MOSI", "data", "input", supply, "spi_mosi", "spi"),
                        _iface(f"{bid}_miso", "MISO", "data", "output", supply, "spi_miso", "spi"),
                        _iface(f"{bid}_cs", "CS", "control", "input", supply, "spi_chip_select", "spi"),
                    ],
                    capabilities=["clock_source", "jesd204b_clock_tree", "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"active_protocols": ["jesd204b", "spi"], "multi_protocol_required": True, "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(component, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                self._add_spi_bundle(component, bid)
                continue

            if pattern == "ddr_memory":
                memory_protocol = _token(block.get("protocol"), "ddr3l") or "ddr3l"
                # The legacy semantic classifier treats the bare noun "frame"
                # as evidence of a mechanical frame/chassis.  DDR frame-buffer
                # memory is electrical compute hardware, so compile a label
                # that keeps the video-buffer meaning without triggering that
                # unrelated mechanical heuristic.
                memory_label = re.sub(r"\bframe(?:[- ]alignment)?\b", "video", str(block["label"]), flags=re.IGNORECASE)
                component = self.add_component(
                    bid,
                    memory_label,
                    "Memory",
                    "compute",
                    block["reason"],
                    mat,
                    f"{supply:g} V DDR memory interface",
                    ["VDD", "GND", "DDR_DQ", "DDR_DQS", "DDR_ADDR_CMD", "DDR_CLK"],
                    [
                        _iface(f"{bid}_vdd", "VDD", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_bus", "DDR_BUS", "data", "bidirectional", supply, "ddr_memory_bus", memory_protocol),
                    ],
                    capabilities=["memory", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"operating_protocol": memory_protocol, "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(component, supply, "VDD", "GND", f"{bid}_vdd", f"{bid}_gnd")
                if self.controller_id:
                    self._ensure_fpga_vcco(supply)
                    iface_id = f"compute_ddr_{self._voltage_tag(supply)}"
                    self._append_component_interface(
                        self.controller_id,
                        _iface(iface_id, "DDR_MEMORY_BUS", "data", "bidirectional", supply, "ddr_controller_bus", memory_protocol),
                    )
                    self.add_connection(f"controller_to_{component}_ddr", self.controller_id, component, "DDR_MEMORY_BUS", "DDR_BUS", f"{memory_protocol.upper()}_MEMORY_BUS", "data", protocol=memory_protocol, conductor_count=40, source_interface_id=iface_id, target_interface_id=f"{bid}_bus")
                continue

            if pattern == "ethernet_10gbe":
                component = self.add_component(
                    bid,
                    block["label"],
                    "Communication",
                    "communication",
                    block["reason"],
                    mat,
                    f"{supply:g} V SFP+ module/cage interface",
                    ["3V3", "GND", "TXP", "TXN", "RXP", "RXN", "MOD_ABS", "TX_DISABLE"],
                    [
                        _iface(f"{bid}_vcc", "3V3", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_tx", "TXP/TXN", "data", "input", None, "10gbe_serial_tx", "10gbe"),
                        _iface(f"{bid}_rx", "RXP/RXN", "data", "output", None, "10gbe_serial_rx", "10gbe"),
                    ],
                    capabilities=["communication_controller", "external_interface", "consumes_power", "requires_positive_supply", "requires_return"],
                    external=external,
                    requirement_ids=reqs,
                    extra={"operating_protocol": "10gbe", "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(component, supply, "3V3", "GND", f"{bid}_vcc", f"{bid}_gnd")
                if self.controller_id:
                    tx_iface = f"compute_10gbe_tx_{bid}"
                    rx_iface = f"compute_10gbe_rx_{bid}"
                    self._append_component_interface(
                        self.controller_id,
                        _iface(tx_iface, f"10GBE_TX_{bid.upper()}", "data", "output", None, "10gbe_serial_tx", "10gbe"),
                    )
                    self._append_component_interface(
                        self.controller_id,
                        _iface(rx_iface, f"10GBE_RX_{bid.upper()}", "data", "input", None, "10gbe_serial_rx", "10gbe"),
                    )
                    self.add_connection(f"controller_to_{component}_10gbe_tx", self.controller_id, component, f"10GBE_TX_{bid.upper()}", "TXP/TXN", "10GBE_TX", "data", protocol="10gbe", conductor_count=2, source_interface_id=tx_iface, target_interface_id=f"{bid}_tx")
                    self.add_connection(f"{component}_to_controller_10gbe_rx", component, self.controller_id, "RXP/RXN", f"10GBE_RX_{bid.upper()}", "10GBE_RX", "data", protocol="10gbe", conductor_count=2, source_interface_id=f"{bid}_rx", target_interface_id=rx_iface)
                continue

            if pattern == "ac_current_monitor":
                component = self.add_component(bid, block["label"], "Sensor", "sensor", "Shared isolated/Hall AC current measurement", mat, "5 V supply; isolated current path; 0-5 V analog output", ["5V", "GND", "IP_IN", "IP_OUT", "AOUT"], [_iface(f"{bid}_vcc", "5V", "power_input", "input", 5.0, "power_input"), _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"), _iface(f"{bid}_ip_in", "IP_IN", "power_input", "input", 24.0, "current_path_input"), _iface(f"{bid}_ip_out", "IP_OUT", "power_source", "output", 24.0, "current_path_output"), _iface(f"{bid}_aout", "AOUT", "analog", "output", 3.0, "analog_output", "analog")], capabilities=["sensor", "current_sensor", "consumes_power", "requires_positive_supply", "requires_return"], requirement_ids=reqs, extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}})
                self._add_power_to(component, 5.0, "5V", "GND", f"{bid}_vcc", f"{bid}_gnd")
                # Re-route the protected field line through the monitor before the AC driver.
                driver = next((item for item in self.components if "ac_switch" in (item.get("capabilities") or [])), None)
                feed = self.rails.get("field_line_source")
                feed_item = self.component(feed) or {}
                feed_pin = "LINE_OUT" if "LINE_OUT" in feed_item.get("pins", []) else "VPROTECTED"
                feed_iface = "field_prot_out" if feed_pin == "LINE_OUT" else "prot_out"
                if feed and driver:
                    # Remove the direct feed generated by the output pattern and insert the monitor in series.
                    self.connections[:] = [edge for edge in self.connections if not (edge.get("from") == feed and edge.get("to") == driver.get("id") and edge.get("classification") in {"ac_power", "positive_power"})]
                    self._connection_ids = {str(edge.get("id")) for edge in self.connections}
                    self.add_connection(f"{feed}_to_{component}_current_path", feed, component, feed_pin, "IP_IN", "24VAC_FUSED", "ac_power", source_interface_id=feed_iface, target_interface_id=f"{bid}_ip_in")
                    self.add_connection(f"{component}_to_{driver['id']}_current_path", component, driver["id"], "IP_OUT", "AC_LINE", "24VAC_FUSED_MONITORED", "ac_power", source_interface_id=f"{bid}_ip_out", target_interface_id=f"{driver['id']}_line")
                if self.controller_id:
                    self.add_connection(f"{component}_to_controller_adc", component, self.controller_id, "AOUT", "ADC", "CURRENT_SENSE_ADC", "signal", protocol="analog", source_interface_id=f"{bid}_aout", target_interface_id="compute_adc")
                for domain in self.power_domains:
                    if domain.get("id") == "logic_5v":
                        domain.setdefault("consumer_component_ids", []).append(component)
                continue

            if pattern == "switched_analog_sensor_bank":
                # External sensor port, power switch, divider, clamp/filter and ADC are one deterministic bundle.
                port = self.add_component(bid, block["label"], "Connector", "sensor", "External switched analog sensor ports", mat, f"{supply:g} V excitation; conditioned analog output", [f"VEXC[1..{qty}]", f"GND[1..{qty}]", f"AOUT[1..{qty}]"], [_iface(f"{bid}_vexc", f"VEXC[1..{qty}]", "power_input", "input", supply, "sensor_excitation"), _iface(f"{bid}_gnd", f"GND[1..{qty}]", "ground", "passive", 0.0, "sensor_return"), _iface(f"{bid}_aout", f"AOUT[1..{qty}]", "analog", "output", 5.0 if supply >= 4.5 else supply, "analog_output", "analog")], quantity=qty, capabilities=["external_interface", "sensor_port"], external=True, requirement_ids=reqs, extra={"channel_count": qty, "physical_connector_count": 1})
                switch_mat = self.add_material(f"{bid}_switches", f"{qty} protected sensor-power switches", "Power", qty, "Texas Instruments TPS22918DBVR", "Individually switches and current-limits sensor excitation.", "Add output discharge and connector-side ESD protection per port.", unit_cost=0.22 * qty)
                switch = self.add_component(
                    f"{bid}_switches",
                    f"{qty} protected sensor-power switches",
                    "Driver",
                    "power",
                    "Individually controlled sensor excitation",
                    switch_mat,
                    f"{supply:g} V input/output",
                    ["VIN", "GND", f"EN[1..{qty}]", f"VOUT[1..{qty}]"],
                    [
                        _iface(f"{bid}_sw_vin", "VIN", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_sw_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        # Logic compatibility is represented by protocol and
                        # direction.  Keeping the enable pin out of the power
                        # operating-domain aggregation prevents a valid 5 V
                        # load switch from being mistaken for a 3.3 V load.
                        _iface(f"{bid}_sw_en", f"EN[1..{qty}]", "control", "input", None, "power_enable", "gpio"),
                        _iface(f"{bid}_sw_out", f"VOUT[1..{qty}]", "power_source", "output", supply, "switched_sensor_power"),
                    ],
                    quantity=qty,
                    capabilities=["driver", "load_switch", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={
                        "channel_count": qty,
                        "input_voltage_v": supply,
                        "output_voltage_v": supply,
                        "logic_voltage_v": 3.3,
                        "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                    },
                )
                self._add_power_to(switch, supply, "VIN", "GND", f"{bid}_sw_vin", f"{bid}_sw_gnd")
                if self.controller_id:
                    self.add_connection(f"controller_to_{switch}_enable", self.controller_id, switch, "GPIO", f"EN[1..{qty}]", "SENSOR_POWER_ENABLE", "control", protocol="gpio", conductor_count=qty, source_interface_id="compute_gpio_out", target_interface_id=f"{bid}_sw_en")
                self.add_connection(f"{switch}_to_{port}_excitation", switch, port, f"VOUT[1..{qty}]", f"VEXC[1..{qty}]", "SENSOR_5V_SWITCHED", "positive_power", conductor_count=qty, source_interface_id=f"{bid}_sw_out", target_interface_id=f"{bid}_vexc")
                rail_source, _rail_pos, rail_return, _rail_iface = self._rail_for_voltage(supply)
                if rail_source:
                    self.add_connection(f"{rail_source}_to_{port}_return", rail_source, port, rail_return, f"GND[1..{qty}]", "SENSOR_RETURN", "ground", conductor_count=qty, target_interface_id=f"{bid}_gnd")
                divider_mat = self.add_material(f"{bid}_divider", f"{qty} analog divider and ESD networks", "Protection", qty, "Yageo RC0603FR-07100KL + RC0603FR-0747KL + Nexperia PESD3V3U1UL", "Scales 0-5 V field signals into the MCU ADC range and clamps transients.", "One divider/clamp network per channel; confirm source impedance and ADC acquisition time.", unit_cost=0.09 * qty)
                divider = self.add_component(f"{bid}_divider", f"{qty} analog divider and ESD networks", "Passive", "sensor", "Scale and protect field analog inputs", divider_mat, "0-5 V input; 0-3.0 V output", [f"AIN[1..{qty}]", f"AOUT[1..{qty}]", "GND"], [_iface(f"{bid}_div_in", f"AIN[1..{qty}]", "analog", "input", 5.0, "analog_input", "analog"), _iface(f"{bid}_div_out", f"AOUT[1..{qty}]", "analog", "output", 3.0, "analog_output", "analog"), _iface(f"{bid}_div_gnd", "GND", "ground", "passive", 0.0, "ground_reference")], quantity=qty, capabilities=["passive", "protection", "signal_conditioning"], requirement_ids=reqs)
                filter_mat = self.add_material(f"{bid}_filter", f"{qty} ADC filter capacitors", "Passive", qty, "Murata GRM188R71H104KA93D 100 nF", "Filters each conditioned ADC channel.", "Place at the MCU ADC-side node.", unit_cost=0.015 * qty)
                filt = self.add_component(f"{bid}_filter", f"{qty} ADC filter capacitors", "Passive", "sensor", "ADC anti-noise filter to logic ground", filter_mat, "3.3 V operating; 50 V rating", [f"ADC_NODE[1..{qty}]", "GND"], [_iface(f"{bid}_filter_node", f"ADC_NODE[1..{qty}]", "analog", "passive", 3.0, "filtered_analog_node", "analog"), _iface(f"{bid}_filter_gnd", "GND", "ground", "passive", 0.0, "ground_reference")], quantity=qty, capabilities=["passive", "filter"], requirement_ids=reqs, extra={"voltage_rating_v": 50.0, "operating_voltage_v": 3.0})
                self.add_connection(f"{port}_to_{divider}", port, divider, f"AOUT[1..{qty}]", f"AIN[1..{qty}]", "MOISTURE_RAW_ANALOG", "signal", protocol="analog", conductor_count=qty, source_interface_id=f"{bid}_aout", target_interface_id=f"{bid}_div_in")
                self.add_connection(f"{divider}_to_{filt}", divider, filt, f"AOUT[1..{qty}]", f"ADC_NODE[1..{qty}]", "MOISTURE_ADC_FILTERED", "signal", protocol="analog", conductor_count=qty, source_interface_id=f"{bid}_div_out", target_interface_id=f"{bid}_filter_node")
                if self.controller_id:
                    self.add_connection(f"{filt}_to_controller_adc", filt, self.controller_id, f"ADC_NODE[1..{qty}]", "ADC", "MOISTURE_ADC", "signal", protocol="analog", conductor_count=qty, source_interface_id=f"{bid}_filter_node", target_interface_id="compute_adc")
                logic_source, _pos, logic_return, _iface_id = self._rail_for_voltage(self.selection["compute"].get("logic_voltage_v", 3.3))
                if logic_source:
                    self.add_connection(f"{logic_source}_to_{divider}_ground", logic_source, divider, logic_return, "GND", "LOGIC_GND", "ground", target_interface_id=f"{bid}_div_gnd")
                    self.add_connection(f"{logic_source}_to_{filt}_ground", logic_source, filt, logic_return, "GND", "LOGIC_GND", "ground", target_interface_id=f"{bid}_filter_gnd")
                continue

            if pattern == "dc_current_monitor":
                field_v = _float(self.selection.get("power", {}).get("input_voltage_v"), 12.0)
                component = self.add_component(
                    bid,
                    block["label"],
                    "Sensor",
                    "sensor",
                    block["reason"],
                    mat,
                    f"{supply:g} V logic supply; isolated series current path",
                    ["VCC", "GND", "IP_IN", "IP_OUT", "AOUT"],
                    [
                        _iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_ip_in", "IP_IN", "power_input", "input", field_v, "current_path_input"),
                        _iface(f"{bid}_ip_out", "IP_OUT", "power_source", "output", field_v, "current_path_output"),
                        _iface(f"{bid}_aout", "AOUT", "analog", "output", 3.0, "conditioned_analog_output", "analog"),
                    ],
                    capabilities=["sensor", "current_sensor", "consumes_power", "requires_positive_supply", "requires_return"],
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                )
                self._add_power_to(component, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                if self.controller_id:
                    self.add_connection(f"{component}_to_controller_adc", component, self.controller_id, "AOUT", "ADC", f"{bid.upper()}_ADC", "signal", protocol="analog", source_interface_id=f"{bid}_aout", target_interface_id="compute_adc")
                continue

            if pattern == "analog_sensor":
                # External analog channels are compiled as a complete field
                # connector + attenuation/clamp/filter + ADC bundle.  The
                # front end is passive and referenced; it is not a fictitious
                # 3.3 V powered sensor merely because its MCU-side output is
                # within the ADC range.
                field_max = 10.0 if re.search(r"\b0\s*[-–—]\s*10\s*v\b", self.prompt, flags=re.I) else max(3.3, supply)
                component = self.add_component(
                    bid,
                    block["label"],
                    "Sensor",
                    "sensor",
                    block["reason"],
                    mat,
                    f"0-{field_max:g} V field input; 0-3.0 V conditioned ADC output",
                    [f"FIELD_IN[1..{qty}]", "FIELD_RETURN", f"ADC_OUT[1..{qty}]"],
                    [
                        _iface(f"{bid}_field", f"FIELD_IN[1..{qty}]", "analog", "input", field_max, "field_analog_input", "analog"),
                        _iface(f"{bid}_return", "FIELD_RETURN", "ground", "passive", 0.0, "signal_reference"),
                        _iface(f"{bid}_adc", f"ADC_OUT[1..{qty}]", "analog", "output", 3.0, "conditioned_analog_output", "analog"),
                    ],
                    quantity=qty,
                    capabilities=["sensor", "passive", "signal_conditioning", "protection", "external_interface"],
                    external=external,
                    requirement_ids=reqs,
                    extra={
                        "channel_count": qty,
                        "power_requirements": {"requires_positive_supply": False, "requires_return": False},
                        "input_voltage_v": field_max,
                        "output_voltage_v": 3.0,
                    },
                )
                if self.controller_id:
                    self.add_connection(
                        f"{component}_to_controller_adc",
                        component,
                        self.controller_id,
                        f"ADC_OUT[1..{qty}]",
                        "ADC",
                        f"{bid.upper()}_ADC",
                        "signal",
                        protocol="analog",
                        conductor_count=qty,
                        source_interface_id=f"{bid}_adc",
                        target_interface_id="compute_adc",
                    )
                reference, _pos, return_pin, _source_iface = self._rail_for_voltage(
                    _float(self.selection["compute"].get("logic_voltage_v"), 3.3)
                )
                if reference:
                    self.add_connection(
                        f"{reference}_to_{component}_reference",
                        reference,
                        component,
                        return_pin,
                        "FIELD_RETURN",
                        "ANALOG_REFERENCE",
                        "ground",
                        target_interface_id=f"{bid}_return",
                    )
                continue

            if pattern == "digital_input":
                powered_sensor = any(term in block["label"].lower() for term in ("encoder", "ultrasonic", "range sensor", "hall"))
                if powered_sensor:
                    component = self.add_component(
                        bid,
                        block["label"],
                        "Sensor",
                        "sensor",
                        block["reason"],
                        mat,
                        f"{supply:g} V powered digital sensor interface",
                        ["VCC", "GND", f"OUT[1..{qty}]"],
                        [
                            _iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"),
                            _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                            _iface(f"{bid}_out", f"OUT[1..{qty}]", "control", "output", _float(self.selection["compute"].get("logic_voltage_v"), 3.3), "digital_output", "gpio"),
                        ],
                        quantity=qty,
                        capabilities=["sensor", "consumes_power", "requires_positive_supply", "requires_return"],
                        external=external,
                        requirement_ids=reqs,
                        extra={"channel_count": qty, "power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                    )
                    self._add_power_to(component, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                    if self.controller_id:
                        self.add_connection(f"{component}_to_controller_input", component, self.controller_id, f"OUT[1..{qty}]", "GPIO", f"{bid.upper()}_INPUT", "control", protocol="gpio", conductor_count=qty, source_interface_id=f"{bid}_out", target_interface_id="compute_gpio_in")
                else:
                    # Industrial discrete inputs use a protected/isolated field
                    # front end.  The field input is intentionally an exposed
                    # terminal; the reference and logic output are complete.
                    component = self.add_component(
                        bid,
                        block["label"],
                        "Sensor",
                        "sensor",
                        block["reason"],
                        mat,
                        "Protected field input with logic-level isolated output",
                        [f"FIELD_IN[1..{qty}]", "FIELD_COM", f"LOGIC_OUT[1..{qty}]"],
                        [
                            _iface(f"{bid}_field", f"FIELD_IN[1..{qty}]", "control", "input", None, "field_digital_input", "gpio"),
                            _iface(f"{bid}_common", "FIELD_COM", "ground", "passive", 0.0, "field_reference"),
                            _iface(f"{bid}_out", f"LOGIC_OUT[1..{qty}]", "control", "output", _float(self.selection["compute"].get("logic_voltage_v"), 3.3), "isolated_logic_output", "gpio"),
                        ],
                        quantity=qty,
                        capabilities=["sensor", "protection", "isolation_device", "external_interface"],
                        external=True,
                        requirement_ids=reqs,
                        extra={"channel_count": qty, "power_requirements": {"requires_positive_supply": False, "requires_return": False}},
                    )
                    if self.controller_id:
                        self.add_connection(f"{component}_to_controller_input", component, self.controller_id, f"LOGIC_OUT[1..{qty}]", "GPIO", f"{bid.upper()}_INPUT", "control", protocol="gpio", conductor_count=qty, source_interface_id=f"{bid}_out", target_interface_id="compute_gpio_in")
                    reference_id = self.rails.get("field_common_source") or self.rails.get("logic")
                    reference_component = self.component(reference_id) or {}
                    if reference_id:
                        reference_pin = "SOURCE_NEG" if "SOURCE_NEG" in (reference_component.get("pins") or []) else ("SEC_COMMON" if "SEC_COMMON" in (reference_component.get("pins") or []) else "GND")
                        reference_iface = "source_neg" if reference_pin == "SOURCE_NEG" else ("field_common" if reference_pin == "SEC_COMMON" else "")
                        self.add_connection(f"{reference_id}_to_{component}_field_common", reference_id, component, reference_pin, "FIELD_COM", "FIELD_INPUT_COMMON", "ground", source_interface_id=reference_iface, target_interface_id=f"{bid}_common")
                continue

            if pattern in {"dry_contact_input", "manual_contact_bank"}:
                count = qty
                pins = [f"CONTACT[1..{count}]" if count > 1 else "CONTACT", "COM"]
                component = self.add_component(bid, block["label"], "Sensor" if pattern == "dry_contact_input" else "Other", "sensor", "Passive NO/NC contact input network", mat, "Passive contact; controller pull-up to logic rail", pins, [_iface(f"{bid}_contact", pins[0], "control", "passive", None, "contact_signal", "gpio"), _iface(f"{bid}_common", "COM", "ground", "passive", 0.0, "contact_common")], quantity=count, capabilities=["passive", "dry_contact"] + (["sensor"] if pattern == "dry_contact_input" else ["human_interaction"]), external=external, requirement_ids=reqs, extra={"power_requirements": {"requires_positive_supply": False, "requires_return": False}})
                if self.controller_id:
                    self.add_connection(f"{component}_to_controller_contact", component, self.controller_id, pins[0], "GPIO", f"{bid.upper()}_CONTACT", "control", protocol="gpio", conductor_count=count, source_interface_id=f"{bid}_contact", target_interface_id="compute_gpio_in")
                    rail, _pos, ret, _ifid = self._rail_for_voltage(self.selection["compute"].get("logic_voltage_v", 3.3))
                    if rail:
                        self.add_connection(f"{rail}_to_{component}_common", rail, component, ret, "COM", "LOGIC_GND", "ground", source_interface_id="", target_interface_id=f"{bid}_common")
                if pattern == "dry_contact_input":
                    tvs_mat = self.add_material(f"{bid}_protection", "Contact-input ESD/filter network", "Protection", 1, "Nexperia PESD3V3U1UL + 10 kΩ series + 100 nF filter", "Protects the long external contact cable and debounces the input.", "Connect clamp/filter from the protected signal to logic ground.", unit_cost=0.08)
                    tvs = self.add_component(f"{bid}_protection", "Contact-input ESD/filter network", "Passive", "sensor", "Series/filter/clamp network for the external contact", tvs_mat, "3.3 V operating; transient-rated", ["FIELD_SIG", "MCU_SIG", "GND"], [_iface(f"{bid}_prot_in", "FIELD_SIG", "control", "passive", None, "protected_signal_input"), _iface(f"{bid}_prot_out", "MCU_SIG", "control", "passive", 3.3, "protected_signal_output"), _iface(f"{bid}_prot_gnd", "GND", "ground", "passive", 0.0, "ground_reference")], capabilities=["passive", "protection", "filter"], requirement_ids=reqs)
                    # Replace direct signal edge with contact -> protection -> MCU.
                    self.connections[:] = [edge for edge in self.connections if edge.get("id") != f"{component}_to_controller_contact"]
                    self._connection_ids = {str(edge.get("id")) for edge in self.connections}
                    self.add_connection(f"{component}_to_{tvs}_field", component, tvs, pins[0], "FIELD_SIG", f"{bid.upper()}_FIELD", "control", protocol="gpio", source_interface_id=f"{bid}_contact", target_interface_id=f"{bid}_prot_in")
                    self.add_connection(f"{tvs}_to_controller", tvs, self.controller_id, "MCU_SIG", "GPIO", f"{bid.upper()}_PROTECTED", "control", protocol="gpio", source_interface_id=f"{bid}_prot_out", target_interface_id="compute_gpio_in")
                    rail, _pos, ret, _ifid = self._rail_for_voltage(self.selection["compute"].get("logic_voltage_v", 3.3))
                    if rail:
                        self.add_connection(f"{rail}_to_{tvs}_ground", rail, tvs, ret, "GND", "LOGIC_GND", "ground", target_interface_id=f"{bid}_prot_gnd")
                continue

            if pattern in {"i2c_sensor", "display_i2c"}:
                ctype = "Display" if pattern == "display_i2c" else "Sensor"
                component = self.add_component(bid, block["label"], ctype, "display" if ctype == "Display" else "sensor", block["reason"], mat, f"{supply:g} V", ["VCC", "GND", "SDA", "SCL"], [_iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"), _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"), _iface(f"{bid}_sda", "SDA", "data", "bidirectional", supply, "i2c_sda", "i2c"), _iface(f"{bid}_scl", "SCL", "data", "input", supply, "i2c_scl", "i2c")], quantity=qty, capabilities=["sensor" if ctype == "Sensor" else "display", "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"], external=external, requirement_ids=reqs, extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}})
                self._add_power_to(component, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                self._add_i2c_bundle(component, bid)
                continue

            if pattern in {"spi_sensor", "display_spi", "local_storage_spi"}:
                ctype = "Display" if pattern == "display_spi" else ("Other" if pattern == "local_storage_spi" else "Sensor")
                layer = "display" if ctype == "Display" else ("compute" if pattern == "local_storage_spi" else "sensor")
                component = self.add_component(bid, block["label"], ctype, layer, block["reason"], mat, f"{supply:g} V", ["VCC", "GND", "SCK", "MOSI", "MISO", "CS"], [_iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"), _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"), _iface(f"{bid}_sck", "SCK", "data", "input", supply, "spi_clock", "spi"), _iface(f"{bid}_mosi", "MOSI", "data", "input", supply, "spi_mosi", "spi"), _iface(f"{bid}_miso", "MISO", "data", "output", supply, "spi_miso", "spi"), _iface(f"{bid}_cs", "CS", "control", "input", supply, "spi_chip_select", "spi")], quantity=qty, capabilities=["storage" if pattern == "local_storage_spi" else ("display" if ctype == "Display" else "sensor"), "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"], external=external, requirement_ids=reqs, extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}})
                self._add_power_to(component, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                self._add_spi_bundle(component, bid)
                continue

            if pattern == "usb_device":
                # USB is a physical D+/D- data pair plus VBUS, return, Type-C
                # CC configuration and ESD support.  D+/D- must never be
                # normalized into UART simply because both are two-wire data.
                linux_host = self.selection.get("compute", {}).get("pattern") == "linux_sbc"
                vbus_iface = _iface(
                    f"{bid}_vbus",
                    "VBUS",
                    "power_input" if linux_host else "power_source",
                    "input" if linux_host else "output",
                    5.0,
                    "usb_vbus",
                    "usb",
                )
                component = self.add_component(
                    bid,
                    block["label"],
                    "Connector",
                    "communication",
                    block["reason"],
                    mat,
                    "USB 2.0 interface; 5 V VBUS",
                    ["VBUS", "GND", "D+", "D-", "CC1", "CC2"],
                    [
                        vbus_iface,
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "usb_ground"),
                        _iface(f"{bid}_dp", "D+", "data", "bidirectional", None, "usb_dp", "usb"),
                        _iface(f"{bid}_dm", "D-", "data", "bidirectional", None, "usb_dm", "usb"),
                        _iface(f"{bid}_cc1", "CC1", "control", "passive", None, "usb_typec_cc", "usb"),
                        _iface(f"{bid}_cc2", "CC2", "control", "passive", None, "usb_typec_cc", "usb"),
                    ],
                    capabilities=["connector", "external_interface", "usb_device_port", "passive", "protection"],
                    external=True,
                    requirement_ids=reqs,
                    extra={"power_requirements": {"requires_positive_supply": False, "requires_return": False}},
                )
                if self.controller_id:
                    self.add_connection(f"{component}_to_controller_dp", component, self.controller_id, "D+", "USB_D+", "USB_D+", "data", protocol="usb", source_interface_id=f"{bid}_dp", target_interface_id="compute_usb_dp")
                    self.add_connection(f"{component}_to_controller_dm", component, self.controller_id, "D-", "USB_D-", "USB_D-", "data", protocol="usb", source_interface_id=f"{bid}_dm", target_interface_id="compute_usb_dm")
                    if linux_host:
                        vbus_source, vbus_pin, _vbus_return, vbus_iface = self._rail_for_voltage(5.0)
                        if vbus_source:
                            self.add_connection(f"{vbus_source}_to_{component}_vbus", vbus_source, component, vbus_pin, "VBUS", "USB_VBUS", "positive_power", source_interface_id=vbus_iface, target_interface_id=f"{bid}_vbus")
                    else:
                        self.add_connection(f"{component}_to_controller_vbus", component, self.controller_id, "VBUS", "USB_VBUS", "USB_VBUS", "positive_power", protocol="usb", source_interface_id=f"{bid}_vbus", target_interface_id="compute_usb_vbus")
                ground_source, _gpos, ground_pin, _giface = self._rail_for_voltage(5.0)
                if not ground_source:
                    ground_source, _gpos, ground_pin, _giface = self._rail_for_voltage(_float(self.selection.get("power", {}).get("logic_rail_v"), 3.3))
                if ground_source:
                    self.add_connection(f"{ground_source}_to_{component}_usb_ground", ground_source, component, ground_pin, "GND", "USB_GROUND", "ground", target_interface_id=f"{bid}_gnd")
                continue

            if pattern == "uart_device":
                signal_v = _float(
                    block.get("logic_voltage_v"),
                    _float(self.selection.get("compute", {}).get("logic_voltage_v"), 3.3),
                )
                component = self.add_component(
                    bid,
                    block["label"],
                    "Communication",
                    "communication",
                    block["reason"],
                    mat,
                    f"{supply:g} V supply; {signal_v:g} V UART logic",
                    ["VCC", "GND", "TX", "RX"],
                    [
                        _iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"),
                        _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                        _iface(f"{bid}_tx", "TX", "data", "output", signal_v, "uart_tx", "uart"),
                        _iface(f"{bid}_rx", "RX", "data", "input", signal_v, "uart_rx", "uart"),
                    ],
                    quantity=qty,
                    capabilities=["communication", "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"],
                    external=external,
                    requirement_ids=reqs,
                    extra={
                        "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                        "logic_voltage_v": signal_v,
                        "supply_voltage_v": supply,
                    },
                )
                self._add_power_to(component, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                self._add_uart_bundle(component, bid)
                continue

            if pattern in {"can_device", "rs485_device"}:
                protocol = "can" if pattern == "can_device" else "rs485"
                bus_pins = ("CANH", "CANL") if protocol == "can" else ("A", "B")
                logic_pins = ("TXD", "RXD") if protocol == "can" else ("DI", "RO")
                isolated_bus = "isolat" in _text(block.get("label"), block.get("reason"), block.get("exact_part")).lower()
                linux_usb_can = protocol == "can" and self.selection.get("compute", {}).get("pattern") == "linux_sbc"
                bus_capabilities = ["communication", "transceiver", "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"]
                if isolated_bus:
                    bus_capabilities.extend(["isolation_device", "galvanic_isolation", "integrated_isolated_power"])

                if linux_usb_can:
                    # Linux SBCs do not expose a native CAN controller.  Compile
                    # an explicit USB-CAN controller/transceiver instead of
                    # advertising phantom CAN_TX/CAN_RX pins and relying on a
                    # later repair pass to invent an adapter.
                    for material_item in self.materials:
                        if material_item.get("id") == mat:
                            material_item["exact_part"] = "PEAK-System PCAN-USB FD OEM or production-equivalent USB-CAN controller/transceiver"
                            material_item["notes"] = "Verify Linux driver support, bitrate, galvanic-isolation requirement, USB current, EMC, and production lifecycle."
                            break
                    supply = 5.0
                    component = self.add_component(
                        bid,
                        "USB-CAN adapter and protected physical layer",
                        "Communication",
                        "communication",
                        "Provides the Linux host with a real CAN controller and differential physical layer.",
                        mat,
                        "5 V USB/logic supply; differential CAN field bus",
                        ["5V", "GND", "USB_D+", "USB_D-", *bus_pins],
                        [
                            _iface(f"{bid}_vcc", "5V", "power_input", "input", 5.0, "power_input"),
                            _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                            _iface(f"{bid}_usb_vbus", "5V", "power_input", "input", 5.0, "usb_vbus", "usb"),
                            _iface(f"{bid}_usb_dp", "USB_D+", "data", "bidirectional", None, "usb_dp", "usb"),
                            _iface(f"{bid}_usb_dm", "USB_D-", "data", "bidirectional", None, "usb_dm", "usb"),
                            _iface(f"{bid}_bus_p", bus_pins[0], "data", "bidirectional", None, "can_bus_positive", "can"),
                            _iface(f"{bid}_bus_n", bus_pins[1], "data", "bidirectional", None, "can_bus_negative", "can"),
                        ],
                        capabilities=bus_capabilities + ["communication_controller", "physical_transceiver", "usb_device"],
                        requirement_ids=reqs,
                        extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}, "galvanically_isolated": isolated_bus},
                    )
                    self._add_power_to(component, 5.0, "5V", "GND", f"{bid}_vcc", f"{bid}_gnd")
                    if self.controller_id:
                        self.add_connection(f"controller_to_{component}_usb_dp", self.controller_id, component, "USB_D+", "USB_D+", "USB_CAN_D+", "data", protocol="usb", source_interface_id="compute_usb_dp", target_interface_id=f"{bid}_usb_dp")
                        self.add_connection(f"controller_to_{component}_usb_dm", self.controller_id, component, "USB_D-", "USB_D-", "USB_CAN_D-", "data", protocol="usb", source_interface_id="compute_usb_dm", target_interface_id=f"{bid}_usb_dm")
                else:
                    component = self.add_component(
                        bid,
                        block["label"],
                        "Communication",
                        "communication",
                        block["reason"],
                        mat,
                        f"{supply:g} V logic; differential field bus",
                        ["VCC", "GND", *logic_pins, *bus_pins],
                        [
                            _iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"),
                            _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                            _iface(f"{bid}_txd", logic_pins[0], "data", "input", _float(self.selection["compute"].get("logic_voltage_v"), supply), f"{protocol}_logic_tx", protocol),
                            _iface(f"{bid}_rxd", logic_pins[1], "data", "output", _float(self.selection["compute"].get("logic_voltage_v"), supply), f"{protocol}_logic_rx", protocol),
                            _iface(f"{bid}_bus_p", bus_pins[0], "data", "bidirectional", None, f"{protocol}_bus_positive", protocol),
                            _iface(f"{bid}_bus_n", bus_pins[1], "data", "bidirectional", None, f"{protocol}_bus_negative", protocol),
                        ],
                        capabilities=bus_capabilities,
                        requirement_ids=reqs,
                        extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}, "galvanically_isolated": isolated_bus},
                    )
                    self._add_power_to(component, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                    if self.controller_id:
                        self.add_connection(f"controller_to_{component}_tx", self.controller_id, component, "CAN_TX" if protocol == "can" else "UART_TX", logic_pins[0], f"{protocol.upper()}_LOGIC_TX", "data", protocol=protocol, source_interface_id="compute_can_tx" if protocol == "can" else "compute_uart_tx", target_interface_id=f"{bid}_txd")
                        self.add_connection(f"{component}_to_controller_rx", component, self.controller_id, logic_pins[1], "CAN_RX" if protocol == "can" else "UART_RX", f"{protocol.upper()}_LOGIC_RX", "data", protocol=protocol, source_interface_id=f"{bid}_rxd", target_interface_id="compute_can_rx" if protocol == "can" else "compute_uart_rx")

                conn_mat = self.add_material(f"{bid}_connector", f"Protected {protocol.upper()} field connector and termination", "Connector", 1, "Phoenix Contact MC 1,5/3-ST-3,81 + protocol-rated TVS and termination", "Provides the user-facing differential bus and protection.", "Verify termination, common-mode range, cable, and shield strategy.", unit_cost=0.65)
                connector = self.add_component(f"{bid}_connector", f"Protected {protocol.upper()} field connector", "Connector", "communication", "External differential bus connection", conn_mat, "Passive field interface", [bus_pins[0], bus_pins[1], "REF"], [_iface(f"{bid}_conn_p", bus_pins[0], "data", "bidirectional", None, f"{protocol}_bus_positive", protocol), _iface(f"{bid}_conn_n", bus_pins[1], "data", "bidirectional", None, f"{protocol}_bus_negative", protocol), _iface(f"{bid}_conn_ref", "REF", "ground", "passive", 0.0, "signal_reference")], capabilities=["external_interface", "connector", "passive", "protection"], requirement_ids=reqs)
                self.add_connection(f"{component}_to_{connector}_p", component, connector, bus_pins[0], bus_pins[0], f"{protocol.upper()}_P", "data", protocol=protocol, source_interface_id=f"{bid}_bus_p", target_interface_id=f"{bid}_conn_p")
                self.add_connection(f"{component}_to_{connector}_n", component, connector, bus_pins[1], bus_pins[1], f"{protocol.upper()}_N", "data", protocol=protocol, source_interface_id=f"{bid}_bus_n", target_interface_id=f"{bid}_conn_n")
                rail, _pos, ret, _ifid = self._rail_for_voltage(self.selection["compute"].get("logic_voltage_v", 3.3))
                if rail:
                    self.add_connection(f"{rail}_to_{connector}_ref", rail, connector, ret, "REF", "SIGNAL_REFERENCE", "ground", target_interface_id=f"{bid}_conn_ref")
                continue

            if pattern in {"dc_motor_hbridge", "brushless_motor_esc", "relay_output_bank", "mosfet_output_bank"}:
                # Generic driver; matching load block is linked in a second pass below.
                channel_count = _positive_int(block.get("channel_count"), qty)
                if pattern == "dc_motor_hbridge":
                    pins = ["VM", "GND", f"IN[1..{channel_count}]", f"OUT_A[1..{channel_count}]", f"OUT_B[1..{channel_count}]", "FAULT"]
                    out_protocol, out_pins = "hbridge_output", (f"OUT_A[1..{channel_count}]", f"OUT_B[1..{channel_count}]")
                elif pattern == "brushless_motor_esc":
                    pins = ["VBAT", "GND", f"CMD[1..{channel_count}]", f"PHASE_UVW[1..{channel_count}]", "TELEMETRY"]
                    out_protocol, out_pins = "three_phase", (f"PHASE_UVW[1..{channel_count}]", "")
                elif pattern == "relay_output_bank":
                    pins = ["VCC", "GND", f"IN[1..{channel_count}]", f"COM[1..{channel_count}]", f"NO[1..{channel_count}]"]
                    out_protocol, out_pins = "relay_contact", (f"NO[1..{channel_count}]", f"COM[1..{channel_count}]")
                else:
                    pins = ["VIN", "GND", f"GATE[1..{channel_count}]", f"SW_OUT[1..{channel_count}]"]
                    out_protocol, out_pins = "switched_dc", (f"SW_OUT[1..{channel_count}]", "GND")
                driver_ifaces = [
                    _iface(f"{bid}_vin", pins[0], "power_input", "input", supply, "driver_power_input"),
                    _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                    _iface(f"{bid}_cmd", pins[2], "control", "input", 3.3, "driver_command", block.get("protocol") or "pwm"),
                ]
                if pattern == "relay_output_bank":
                    # Relay contacts are passive isolated conductors.  They are
                    # neither logic outputs nor sources of the coil-supply
                    # voltage.  Model NO and COM independently so the closure
                    # compiler can prove a complete dry-contact path.
                    driver_ifaces.extend([
                        _iface(f"{bid}_out", out_pins[0], "control", "passive", None, "relay_normally_open", "relay_contact"),
                        _iface(f"{bid}_common", out_pins[1], "control", "passive", None, "relay_common", "relay_contact"),
                    ])
                else:
                    driver_ifaces.append(_iface(f"{bid}_out", out_pins[0], "power_source", "output", supply, f"{out_protocol}_output", out_protocol))
                component = self.add_component(bid, block["label"], "Driver", "actuator", block["reason"], mat, f"{supply:g} V", pins, driver_ifaces, quantity=qty, capabilities=["driver", "power_switching", "consumes_power", "requires_positive_supply", "requires_return"], requirement_ids=reqs, extra={"channel_count": channel_count, "driver_output_protocol": out_protocol, "power_requirements": {"requires_positive_supply": True, "requires_return": True}})
                self._add_power_to(component, supply, pins[0], "GND", f"{bid}_vin", f"{bid}_gnd")
                if self.controller_id:
                    self.add_connection(f"controller_to_{component}_command", self.controller_id, component, "GPIO", pins[2], f"{bid.upper()}_COMMAND", "control", protocol=block.get("protocol") or "pwm", conductor_count=channel_count, source_interface_id="compute_gpio_out", target_interface_id=f"{bid}_cmd")
                matching_load_exists = any(
                    other is not block and str(other.get("protocol") or "") == out_protocol
                    for other in self.selection.get("blocks", [])
                )
                if pattern in {"mosfet_output_bank", "relay_output_bank"} and not matching_load_exists:
                    is_relay = pattern == "relay_output_bank"
                    terminal_mat = self.add_material(
                        f"{bid}_terminals",
                        f"{qty}-channel field-output terminal block",
                        "Connector",
                        1,
                        "Phoenix Contact MKDSN 1,5 field terminal block sized for channel count",
                        "Exposes every compiled output channel without inventing an installed field load.",
                        "Verify current, pitch, wire gauge, finger safety, and labeling.",
                        unit_cost=1.20,
                    )
                    terminal_pins = [f"NO[1..{qty}]", f"COM[1..{qty}]"] if is_relay else [f"OUT[1..{qty}]", "FIELD_RETURN"]
                    terminal_ifaces = (
                        [
                            _iface(f"{bid}_terminal_out", terminal_pins[0], "control", "passive", None, "relay_normally_open", "relay_contact"),
                            _iface(f"{bid}_terminal_common", terminal_pins[1], "control", "passive", None, "relay_common", "relay_contact"),
                        ]
                        if is_relay
                        else [
                            _iface(f"{bid}_terminal_out", terminal_pins[0], "power_input", "input", supply, "switched_load_input"),
                            _iface(f"{bid}_terminal_return", terminal_pins[1], "ground", "passive", 0.0, "field_return"),
                        ]
                    )
                    terminal = self.add_component(
                        f"{bid}_terminals",
                        f"{qty}-channel {'dry-contact' if is_relay else 'protected field-output'} terminals",
                        "Connector",
                        "actuator",
                        "User-facing output channels",
                        terminal_mat,
                        "Isolated dry contacts" if is_relay else f"{supply:g} V field interface",
                        terminal_pins,
                        terminal_ifaces,
                        quantity=1,
                        capabilities=["connector", "external_interface", "passive"],
                        external=True,
                        requirement_ids=reqs,
                        extra={"channel_count": qty, "physical_connector_count": 1, "power_requirements": {"requires_positive_supply": False, "requires_return": False}},
                    )
                    self.add_connection(
                        f"{component}_to_{terminal}_outputs",
                        component,
                        terminal,
                        out_pins[0],
                        terminal_pins[0],
                        "RELAY_NO_OUTPUTS" if is_relay else "PROTECTED_HIGH_SIDE_OUTPUTS",
                        "control" if is_relay else "switched_power",
                        protocol="relay_contact" if is_relay else "switched_dc",
                        conductor_count=qty,
                        source_interface_id=f"{bid}_out",
                        target_interface_id=f"{bid}_terminal_out",
                    )
                    if is_relay:
                        self.add_connection(
                            f"{component}_to_{terminal}_commons",
                            component,
                            terminal,
                            out_pins[1],
                            terminal_pins[1],
                            "RELAY_COMMON_OUTPUTS",
                            "control",
                            protocol="relay_contact",
                            conductor_count=qty,
                            source_interface_id=f"{bid}_common",
                            target_interface_id=f"{bid}_terminal_common",
                        )
                    else:
                        common = self.rails.get("field_common_source")
                        common_item = self.component(common) or {}
                        if common:
                            common_pin = "SOURCE_NEG" if "SOURCE_NEG" in (common_item.get("pins") or []) else ("SEC_COMMON" if "SEC_COMMON" in (common_item.get("pins") or []) else "GND")
                            common_iface = "source_neg" if common_pin == "SOURCE_NEG" else ("field_common" if common_pin == "SEC_COMMON" else "")
                            self.add_connection(
                                f"{common}_to_{terminal}_return",
                                common,
                                terminal,
                                common_pin,
                                "FIELD_RETURN",
                                "FIELD_RETURN",
                                "ground",
                                source_interface_id=common_iface,
                                target_interface_id=f"{bid}_terminal_return",
                            )

                continue

            if pattern in {"radio_control_receiver", "status_buzzer"}:
                if pattern == "radio_control_receiver":
                    component = self.add_component(
                        bid, block["label"], "Communication", "communication", block["reason"], mat,
                        f"{supply:g} V", ["VCC", "GND", "TX", "RX"],
                        [
                            _iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"),
                            _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                            _iface(f"{bid}_tx", "TX", "data", "output", 3.3, "uart_tx", "uart"),
                            _iface(f"{bid}_rx", "RX", "data", "input", 3.3, "uart_rx", "uart"),
                        ],
                        capabilities=["communication", "radio_receiver", "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"],
                        requirement_ids=reqs,
                        extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                    )
                    self._add_power_to(component, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                    self._add_uart_bundle(component, bid)
                else:
                    component = self.add_component(
                        bid, block["label"], "Actuator", "actuator", block["reason"], mat,
                        f"{supply:g} V", ["VCC", "GND", "CTRL"],
                        [
                            _iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"),
                            _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                            _iface(f"{bid}_ctrl", "CTRL", "control", "input", 3.3, "driver_command", "gpio"),
                        ],
                        capabilities=["actuator", "self_contained_powered_module", "consumes_power", "requires_positive_supply", "requires_return"],
                        requirement_ids=reqs,
                        extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                    )
                    self._add_power_to(component, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                    if self.controller_id:
                        self.add_connection(f"controller_to_{component}_control", self.controller_id, component, "GPIO", "CTRL", "BUZZER_CONTROL", "control", protocol="gpio", source_interface_id="compute_gpio_out", target_interface_id=f"{bid}_ctrl")
                continue

            if pattern in {"analog_video_camera", "analog_video_transmitter"}:
                if pattern == "analog_video_camera":
                    component = self.add_component(
                        bid, block["label"], "Sensor", "sensor", block["reason"], mat,
                        f"{supply:g} V", ["VCC", "GND", "VIDEO_OUT"],
                        [
                            _iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"),
                            _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                            _iface(f"{bid}_video", "VIDEO_OUT", "data", "output", None, "analog_video_output", "analog_video"),
                        ],
                        capabilities=["camera", "sensor", "consumes_power", "requires_positive_supply", "requires_return"],
                        requirement_ids=reqs,
                        extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                    )
                else:
                    component = self.add_component(
                        bid, block["label"], "Communication", "communication", block["reason"], mat,
                        f"{supply:g} V", ["VCC", "GND", "VIDEO_IN", "RF_OUT"],
                        [
                            _iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"),
                            _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                            _iface(f"{bid}_video", "VIDEO_IN", "data", "input", None, "analog_video_input", "analog_video"),
                            _iface(f"{bid}_rf", "RF_OUT", "rf", "output", None, "rf_output", "rf"),
                        ],
                        capabilities=["communication", "video_transmitter", "rf", "consumes_power", "requires_positive_supply", "requires_return"],
                        requirement_ids=reqs,
                        extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}},
                    )
                self._add_power_to(component, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
                camera = self.component("fpv_camera")
                transmitter = self.component("video_transmitter")
                if camera and transmitter and not any(edge.get("id") == "fpv_camera_to_video_transmitter" for edge in self.connections):
                    self.add_connection("fpv_camera_to_video_transmitter", "fpv_camera", "video_transmitter", "VIDEO_OUT", "VIDEO_IN", "ANALOG_VIDEO", "data", protocol="analog_video", source_interface_id="fpv_camera_video", target_interface_id="video_transmitter_video")
                continue

            if pattern == "generic_passive_interface":
                protocol = str(block.get("protocol") or "passive_output")
                voltage = _float(block.get("supply_voltage_v"), _float(self.selection.get("power", {}).get("input_voltage_v"), 0.0))
                voltage_or_none = voltage if voltage > 0 else None
                if protocol == "passive_input":
                    component = self.add_component(
                        bid,
                        block["label"],
                        "Connector",
                        "power",
                        block["reason"],
                        mat,
                        f"{voltage:g} V nominal" if voltage > 0 else "Externally defined operating voltage",
                        ["EXT_POS", "EXT_RETURN", "BOARD_POS", "BOARD_RETURN"],
                        [
                            _iface(f"{bid}_ext_pos", "EXT_POS", "power_input", "input", voltage_or_none, "external_input"),
                            _iface(f"{bid}_ext_return", "EXT_RETURN", "ground", "passive", 0.0, "external_return"),
                            _iface(f"{bid}_board_pos", "BOARD_POS", "power_source", "output", voltage_or_none, "board_input_output"),
                            _iface(f"{bid}_board_return", "BOARD_RETURN", "ground", "passive", 0.0, "board_return"),
                        ],
                        capabilities=["connector", "external_interface", "passive", "power_distribution"],
                        external=True,
                        requirement_ids=reqs,
                        extra={"power_requirements": {"requires_positive_supply": False, "requires_return": False}},
                    )
                    source = self.component("operating_source")
                    protection = self.component("input_protection")
                    if source and protection:
                        # Replace the compiler's generic direct source edge with
                        # the explicit physical input connector boundary.
                        self.connections[:] = [edge for edge in self.connections if edge.get("id") not in {"operating_source_to_input_protection_source_input_positive", "operating_source_to_input_protection_source_input_return"}]
                        self._connection_ids = {str(edge.get("id")) for edge in self.connections}
                        self.add_connection("operating_source_to_passive_input_positive", "operating_source", component, "SOURCE_POS", "EXT_POS", "EXTERNAL_INPUT_POSITIVE", "positive_power", source_interface_id="source_pos", target_interface_id=f"{bid}_ext_pos")
                        self.add_connection("operating_source_to_passive_input_return", "operating_source", component, "SOURCE_NEG", "EXT_RETURN", "EXTERNAL_INPUT_RETURN", "ground", source_interface_id="source_neg", target_interface_id=f"{bid}_ext_return")
                        self.add_connection("passive_input_to_protection_positive", component, "input_protection", "BOARD_POS", "VIN", "BOARD_INPUT_POSITIVE", "positive_power", source_interface_id=f"{bid}_board_pos", target_interface_id="prot_vin")
                        self.add_connection("passive_input_to_protection_return", component, "input_protection", "BOARD_RETURN", "GND", "BOARD_INPUT_RETURN", "ground", source_interface_id=f"{bid}_board_return", target_interface_id="prot_gnd")
                else:
                    component = self.add_component(
                        bid,
                        block["label"],
                        "Connector",
                        "power",
                        block["reason"],
                        mat,
                        f"{voltage:g} V nominal" if voltage > 0 else "Protected externally defined voltage",
                        [f"OUT_POS[1..{qty}]", f"OUT_RETURN[1..{qty}]"],
                        [
                            _iface(f"{bid}_pos", f"OUT_POS[1..{qty}]", "power_input", "input", voltage_or_none, "protected_output_positive"),
                            _iface(f"{bid}_return", f"OUT_RETURN[1..{qty}]", "ground", "passive", 0.0, "protected_output_return"),
                        ],
                        quantity=qty,
                        capabilities=["connector", "external_interface", "passive", "power_distribution"],
                        external=True,
                        requirement_ids=reqs,
                        extra={"channel_count": qty, "physical_connector_count": qty, "power_requirements": {"requires_positive_supply": False, "requires_return": False}},
                    )
                    protection = self.component("input_protection")
                    if protection:
                        self.add_connection(f"input_protection_to_{component}_positive", "input_protection", component, "VPROTECTED", f"OUT_POS[1..{qty}]", "PROTECTED_OUTPUT_POSITIVE", "positive_power", conductor_count=qty, source_interface_id="prot_out", target_interface_id=f"{bid}_pos")
                        self.add_connection(f"input_protection_to_{component}_return", "input_protection", component, "GND", f"OUT_RETURN[1..{qty}]", "PROTECTED_OUTPUT_RETURN", "ground", conductor_count=qty, source_interface_id="prot_gnd", target_interface_id=f"{bid}_return")
                continue

            if pattern == "mechanical_structure":
                component = self.add_component(bid, block["label"], "Mechanical Structure", "mechanical", block["reason"], mat, "not electrically powered", ["MOUNTING_POINTS", "FIELD_ENTRY", "USER_ACCESS"], [_iface(f"{bid}_mount", "MOUNTING_POINTS", "mechanical", "structural", None, "mounting")], quantity=qty, capabilities=["mechanical_structure"], external=False, requirement_ids=reqs)
                for carried in [item for item in self.components if item.get("id") not in {component, self.field_source_id} and item.get("layer") != "mechanical" and item.get("selected_status") != "external"]:
                    self.add_connection(f"{carried['id']}_mounted_to_{component}", carried["id"], component, "MOUNT", "MOUNTING_POINTS", "MECHANICAL_MOUNT", "mechanical", target_interface_id=f"{bid}_mount")
                continue

            # Generic driven load. It receives energy from the selected driver
            # and must never be wired directly to an MCU GPIO or logic rail.
            protocol = block.get("protocol") or "gpio"
            if protocol in {"hbridge_output", "three_phase", "relay_contact", "switched_dc"}:
                load_capabilities = ["actuator", "controlled_load"]
                load_extra: Dict[str, Any] = {
                    "channel_count": _positive_int(block.get("channel_count"), qty),
                    "power_requirements": {"requires_positive_supply": False, "requires_return": False},
                }
                if protocol == "hbridge_output":
                    pins = ["MOTOR_A", "MOTOR_B"]
                    ifaces = [_iface(f"{bid}_a", "MOTOR_A", "power_input", "input", supply, "motor_terminal_a"), _iface(f"{bid}_b", "MOTOR_B", "power_input", "input", supply, "motor_terminal_b")]
                    load_capabilities.extend(["motor", "brushed_motor"])
                    load_extra["actuator_input_protocol"] = "hbridge_output"
                elif protocol == "three_phase":
                    pins = ["PHASE_U", "PHASE_V", "PHASE_W"]
                    ifaces = [_iface(f"{bid}_phase", "PHASE_UVW", "power_input", "input", supply, "three_phase_motor_input", "three_phase")]
                    load_capabilities.extend(["motor", "brushless_motor", "three_phase_motor"])
                    load_extra["actuator_input_protocol"] = "three_phase"
                elif protocol == "relay_contact":
                    pins = ["LOAD_IN", "LOAD_RETURN"]
                    ifaces = [_iface(f"{bid}_line", "LOAD_IN", "power_input", "input", supply, "switched_load_input"), _iface(f"{bid}_return", "LOAD_RETURN", "ground", "passive", 0.0, "load_return")]
                    load_extra["actuator_input_protocol"] = "relay_contact"
                else:
                    pins = ["LOAD_IN", "GND"]
                    ifaces = [_iface(f"{bid}_line", "LOAD_IN", "power_input", "input", supply, "switched_load_input"), _iface(f"{bid}_return", "GND", "ground", "passive", 0.0, "load_return")]
                    load_extra["actuator_input_protocol"] = "switched_dc"
                self.add_component(
                    bid, block["label"], "Actuator", "actuator", block["reason"], mat,
                    f"{supply:g} V driven load", pins, ifaces, quantity=qty,
                    capabilities=load_capabilities, external=external, requirement_ids=reqs,
                    extra=load_extra,
                )
                continue

            # Generic powered or external functional block.
            is_ac_load = protocol in {"switched_ac", "ac", "ac_power"} or (supply == 24.0 and external and "valve" in block["label"].lower())
            if is_ac_load:
                component = self.add_component(bid, block["label"], "Actuator", "actuator", block["reason"], mat, "24 VAC", [f"LOAD_LINE[1..{qty}]", "AC_COMMON"], [_iface(f"{bid}_line", f"LOAD_LINE[1..{qty}]", "power_input", "input", 24.0, "ac_load_line"), _iface(f"{bid}_common", "AC_COMMON", "ground", "passive", 0.0, "ac_common")], quantity=qty, capabilities=["actuator", "ac_load", "inductive_load", "consumes_power", "requires_positive_supply", "requires_return"], external=external, requirement_ids=reqs, extra={"channel_count": qty, "power_requirements": {"requires_positive_supply": True, "requires_return": True}})
                driver = next((item for item in self.components if "ac_switch" in (item.get("capabilities") or [])), None)
                if driver:
                    self.add_connection(f"{driver['id']}_to_{component}", driver["id"], component, f"ZONE_OUT[1..{qty}]", f"LOAD_LINE[1..{qty}]", "ZONE_SWITCHED_AC", "ac_power", conductor_count=qty, source_interface_id=f"{driver['id']}_out", target_interface_id=f"{bid}_line")
                common = self.rails.get("field_common_source")
                if common:
                    self.add_connection(f"{common}_to_{component}_common", common, component, "SEC_COMMON" if "24vac" in common else "SOURCE_NEG", "AC_COMMON", "24VAC_COMMON", "ac_return", source_interface_id="field_common" if "24vac" in common else "source_neg", target_interface_id=f"{bid}_common")
                for domain in self.power_domains:
                    if domain.get("id") == "field_24vac":
                        domain.setdefault("consumer_component_ids", []).append(component)
                continue

            component = self.add_component(bid, block["label"], "Other", "sensor", block["reason"], mat, f"{supply:g} V", ["VCC", "GND", "IO"], [_iface(f"{bid}_vcc", "VCC", "power_input", "input", supply, "power_input"), _iface(f"{bid}_gnd", "GND", "ground", "passive", 0.0, "ground_reference"), _iface(f"{bid}_io", "IO", "data", "bidirectional", self.selection["compute"].get("logic_voltage_v", 3.3), "generic_io", protocol)], quantity=qty, capabilities=["consumes_power", "requires_positive_supply", "requires_return"], external=external, requirement_ids=reqs, extra={"power_requirements": {"requires_positive_supply": True, "requires_return": True}, "logic_voltage_v": self.selection["compute"].get("logic_voltage_v", 3.3)})
            self._add_power_to(component, supply, "VCC", "GND", f"{bid}_vcc", f"{bid}_gnd")
            if self.controller_id:
                self.add_connection(f"controller_to_{component}_io", self.controller_id, component, "GPIO", "IO", f"{bid.upper()}_IO", "data", protocol=protocol, source_interface_id="compute_gpio_out", target_interface_id=f"{bid}_io")

        # Bind the FPGA-SoC video path after all model-selected blocks exist.
        # The transport remains independent of model ordering and camera
        # identity/frame metadata is preserved through the PL boundary.
        camera_ingress = next((item for item in self.components if "camera_ingress" in (item.get("capabilities") or [])), None)
        camera_sources = next((item for item in self.components if "synchronized_video_source" in (item.get("capabilities") or [])), None)
        video_pipeline = next((item for item in self.components if "pl_video_pipeline" in (item.get("capabilities") or [])), None)
        if camera_ingress and video_pipeline:
            ingress_out = next((iface for iface in camera_ingress.get("typed_interfaces") or [] if iface.get("interface_role") == "csi2_video_output"), None)
            pipeline_in = next((iface for iface in video_pipeline.get("typed_interfaces") or [] if iface.get("interface_role") == "axi_stream_video_input"), None)
            if ingress_out and pipeline_in:
                self.add_connection(
                    "camera_ingress_to_video_pl_pipeline",
                    camera_ingress["id"],
                    video_pipeline["id"],
                    str(ingress_out.get("pin") or "CSI2_TX"),
                    str(pipeline_in.get("pin") or "VIDEO_IN"),
                    "FOUR_CAMERA_CSI2_STREAMS",
                    "data",
                    protocol="csi2",
                    conductor_count=max(1, int(camera_ingress.get("channel_count") or camera_ingress.get("quantity") or 4)),
                    source_interface_id=str(ingress_out.get("id") or ""),
                    target_interface_id=str(pipeline_in.get("id") or ""),
                    extra={"independent_streams": True, "frame_id_required": True, "camera_id_required": True},
                )
        if camera_ingress and camera_sources:
            fsync_out = next((iface for iface in camera_ingress.get("typed_interfaces") or [] if iface.get("interface_role") == "camera_frame_sync"), None)
            fsync_in = next((iface for iface in camera_sources.get("typed_interfaces") or [] if iface.get("interface_role") == "camera_frame_sync"), None)
            if fsync_out and fsync_in:
                self.add_connection(
                    "camera_deserializer_to_camera_bank_fsync",
                    camera_ingress["id"],
                    camera_sources["id"],
                    str(fsync_out.get("pin") or "FSYNC"),
                    str(fsync_in.get("pin") or "FSYNC_IN"),
                    "COMMON_CAMERA_FRAME_SYNC",
                    "control",
                    protocol="frame_sync",
                    conductor_count=max(1, int(camera_sources.get("quantity") or 4)),
                    source_interface_id=str(fsync_out.get("id") or ""),
                    target_interface_id=str(fsync_in.get("id") or ""),
                )

        # Bind the complete ratiometric strain-gauge analog chain atomically.
        strain_frontend = next((item for item in self.components if "strain_gauge_frontend" in (item.get("capabilities") or [])), None)
        simultaneous_adc = next((item for item in self.components if "simultaneous_sampling_adc" in (item.get("capabilities") or [])), None)
        bridge_reference = next((item for item in self.components if "bridge_excitation_source" in (item.get("capabilities") or [])), None)
        if strain_frontend and simultaneous_adc:
            frontend_out = next((iface for iface in strain_frontend.get("typed_interfaces") or [] if iface.get("interface_role") == "conditioned_bridge_output"), None)
            adc_in = next((iface for iface in simultaneous_adc.get("typed_interfaces") or [] if iface.get("interface_role") == "simultaneous_differential_inputs"), None)
            if frontend_out and adc_in:
                self.add_connection(
                    "strain_frontend_to_simultaneous_adc",
                    strain_frontend["id"],
                    simultaneous_adc["id"],
                    str(frontend_out.get("pin") or "ADC_P/N"),
                    str(adc_in.get("pin") or "AIN_P/N"),
                    "SIMULTANEOUS_BRIDGE_ANALOG",
                    "signal",
                    protocol="differential_analog",
                    conductor_count=max(2, 2 * int(strain_frontend.get("quantity") or 4)),
                    source_interface_id=str(frontend_out.get("id") or ""),
                    target_interface_id=str(adc_in.get("id") or ""),
                )
        if bridge_reference and strain_frontend:
            ref_exc = next((iface for iface in bridge_reference.get("typed_interfaces") or [] if iface.get("interface_role") == "bridge_excitation"), None)
            frontend_exc = next((iface for iface in strain_frontend.get("typed_interfaces") or [] if iface.get("interface_role") == "bridge_excitation"), None)
            frontend_return = next((iface for iface in strain_frontend.get("typed_interfaces") or [] if iface.get("interface_role") == "bridge_return"), None)
            if ref_exc and frontend_exc:
                self.add_connection(
                    "bridge_reference_to_strain_frontend_excitation",
                    bridge_reference["id"],
                    strain_frontend["id"],
                    str(ref_exc.get("pin") or "VEXC_2V5"),
                    str(frontend_exc.get("pin") or "EXC_P"),
                    "BRIDGE_EXCITATION_2V5",
                    "positive_power",
                    conductor_count=max(1, int(strain_frontend.get("quantity") or 4)),
                    source_interface_id=str(ref_exc.get("id") or ""),
                    target_interface_id=str(frontend_exc.get("id") or ""),
                )
            if frontend_return:
                source, _pos, return_pin, _iface_id = self._rail_for_voltage(_float(self.selection.get("power", {}).get("sensor_rail_v"), 3.3))
                if source:
                    self.add_connection(
                        "logic_reference_to_strain_frontend_return",
                        source,
                        strain_frontend["id"],
                        return_pin,
                        str(frontend_return.get("pin") or "EXC_N"),
                        "BRIDGE_RETURN",
                        "ground",
                        conductor_count=max(1, int(strain_frontend.get("quantity") or 4)),
                        target_interface_id=str(frontend_return.get("id") or ""),
                    )
        if bridge_reference and simultaneous_adc:
            ref_out = next((iface for iface in bridge_reference.get("typed_interfaces") or [] if iface.get("interface_role") == "adc_reference"), None)
            adc_ref = next((iface for iface in simultaneous_adc.get("typed_interfaces") or [] if iface.get("interface_role") == "adc_reference"), None)
            if ref_out and adc_ref:
                self.add_connection(
                    "bridge_reference_to_simultaneous_adc_vref",
                    bridge_reference["id"],
                    simultaneous_adc["id"],
                    str(ref_out.get("pin") or "VREF_2V5"),
                    str(adc_ref.get("pin") or "VREF"),
                    "RATIOMETRIC_ADC_REFERENCE",
                    "signal",
                    protocol="analog_reference",
                    source_interface_id=str(ref_out.get("id") or ""),
                    target_interface_id=str(adc_ref.get("id") or ""),
                )

        # Bind the deterministic JESD204B clock tree after all blocks are
        # instantiated so model ordering cannot leave ADCs or the FPGA without
        # DEVCLK/SYSREF.  These are clock/reference contracts, not generic
        # logic-voltage signals.
        clock_tree = next((item for item in self.components if "jesd204b_clock_tree" in (item.get("capabilities") or [])), None)
        jesd_adcs = [item for item in self.components if "jesd204b_converter" in (item.get("capabilities") or [])]
        if clock_tree and jesd_adcs and self.controller_id:
            ctrl_clk_iface = "compute_jesd_devclk"
            ctrl_sysref_iface = "compute_jesd_sysref"
            self._append_component_interface(
                self.controller_id,
                _iface(ctrl_clk_iface, "JESD_DEVCLK", "data", "input", None, "jesd204b_device_clock", "jesd204b"),
            )
            self._append_component_interface(
                self.controller_id,
                _iface(ctrl_sysref_iface, "JESD_SYSREF", "data", "input", None, "jesd204b_sysref", "jesd204b"),
            )
            self.add_connection(f"{clock_tree['id']}_to_controller_devclk", clock_tree["id"], self.controller_id, "DEVCLK_OUT", "JESD_DEVCLK", "JESD_DEVICE_CLOCK", "data", protocol="jesd204b", source_interface_id=f"{clock_tree['id']}_devclk", target_interface_id=ctrl_clk_iface)
            self.add_connection(f"{clock_tree['id']}_to_controller_sysref", clock_tree["id"], self.controller_id, "SYSREF_OUT", "JESD_SYSREF", "JESD_SYSREF", "data", protocol="jesd204b", source_interface_id=f"{clock_tree['id']}_sysref", target_interface_id=ctrl_sysref_iface)
            for adc_item in jesd_adcs:
                adc_id = str(adc_item.get("id"))
                self.add_connection(f"{clock_tree['id']}_to_{adc_id}_devclk", clock_tree["id"], adc_id, "DEVCLK_OUT", "DEVCLK", "JESD_DEVICE_CLOCK", "data", protocol="jesd204b", source_interface_id=f"{clock_tree['id']}_devclk", target_interface_id=f"{adc_id}_devclk")
                self.add_connection(f"{clock_tree['id']}_to_{adc_id}_sysref", clock_tree["id"], adc_id, "SYSREF_OUT", "SYSREF", "JESD_SYSREF", "data", protocol="jesd204b", source_interface_id=f"{clock_tree['id']}_sysref", target_interface_id=f"{adc_id}_sysref")

        # Bind the complete high-power FOC energy, feedback, and independent
        # shutdown topology atomically. These connections are compiler-owned;
        # the model never chooses intermediate endpoints or reuses auxiliary
        # supply voltages as motor/phase operating domains.
        if _is_high_power_foc_request(_authoritative_prompt(self.prompt)):
            source = self.component("operating_source") or {}
            protection = self.component("input_protection") or {}
            precharge = self.component("precharge") or {}
            bus_current = self.component("bus_current") or {}
            bus_voltage = self.component("bus_voltage") or {}
            inverter = self.component("inverter") or {}
            gate_driver = self.component("inverter_gate_driver") or {}
            latch = self.component("inverter_fault_latch") or {}
            phase_current = self.component("phase_current") or {}
            motor = self.component("motor_bank") or {}
            hall = self.component("rotor_hall") or {}
            temperature = self.component("temperature_monitor") or {}
            chopper = self.component("brake_chopper") or {}
            resistor = self.component("brake_chopper_resistor") or {}
            estop = self.component("emergency_shutdown") or {}
            cooling = self.component("cooling_baseplate") or {}

            source_id = str(source.get("id") or "")
            protection_id = str(protection.get("id") or "")
            precharge_id = str(precharge.get("id") or "")
            bus_current_id = str(bus_current.get("id") or "")
            bus_voltage_id = str(bus_voltage.get("id") or "")
            inverter_id = str(inverter.get("id") or "")
            latch_id = str(latch.get("id") or "")
            phase_current_id = str(phase_current.get("id") or "")
            motor_id = str(motor.get("id") or "")
            hall_id = str(hall.get("id") or "")
            temperature_id = str(temperature.get("id") or "")
            chopper_id = str(chopper.get("id") or "")
            resistor_id = str(resistor.get("id") or "")
            estop_id = str(estop.get("id") or "")
            cooling_id = str(cooling.get("id") or "")

            if protection_id and bus_current_id:
                self.add_connection("input_protection_to_bus_current_path", protection_id, bus_current_id, "VPROTECTED", "IP_IN", "PROTECTED_TRACTION_BUS", "positive_power", protocol="dc_bus", source_interface_id="prot_out", target_interface_id="bus_current_ip_in")
            if bus_current_id and precharge_id:
                self.add_connection("bus_current_to_precharge_input", bus_current_id, precharge_id, "IP_OUT", "BUS_IN", "MONITORED_BATTERY_BUS", "positive_power", protocol="dc_bus", source_interface_id="bus_current_ip_out", target_interface_id="precharge_bus_in")
            elif protection_id and precharge_id:
                self.add_connection("input_protection_to_precharge_input", protection_id, precharge_id, "VPROTECTED", "BUS_IN", "PROTECTED_TRACTION_BUS", "positive_power", protocol="dc_bus", source_interface_id="prot_out", target_interface_id="precharge_bus_in")
            if source_id and precharge_id:
                self.add_connection("battery_return_to_precharge", source_id, precharge_id, "SOURCE_NEG", "BAT_NEG", "BATTERY_NEGATIVE", "ground", source_interface_id="source_neg", target_interface_id="precharge_bus_neg")
            if precharge_id and inverter_id:
                self.add_connection("precharge_to_inverter_dc_link", precharge_id, inverter_id, "BUS_OUT", "DC_POS", "PRECHARGED_DC_LINK", "positive_power", protocol="dc_bus", source_interface_id="precharge_bus_out", target_interface_id="inverter_dc_pos")
            if source_id and inverter_id:
                self.add_connection("battery_return_to_inverter", source_id, inverter_id, "SOURCE_NEG", "DC_NEG", "DC_LINK_RETURN", "ground", source_interface_id="source_neg", target_interface_id="inverter_dc_neg")

            if inverter_id and phase_current_id:
                self.add_connection("inverter_to_phase_current_paths", inverter_id, phase_current_id, "PHASE_UVW", "PHASE_IN_UVW", "THREE_PHASE_POWER_RAW", "switched_power", protocol="three_phase", conductor_count=3, source_interface_id="inverter_phase", target_interface_id="phase_current_phase_in")
            if phase_current_id and motor_id:
                self.add_connection("phase_current_to_motor_phase_input", phase_current_id, motor_id, "PHASE_OUT_UVW", "PHASE_UVW", "THREE_PHASE_POWER_MONITORED", "switched_power", protocol="three_phase", conductor_count=3, source_interface_id="phase_current_phase_out", target_interface_id="motor_bank_phase")

            if precharge_id and bus_voltage_id:
                self.add_connection("dc_link_to_bus_voltage_monitor", precharge_id, bus_voltage_id, "BUS_OUT", "BUS_POS", "DC_BUS_SENSE_POSITIVE", "positive_power", protocol="measurement_tap", source_interface_id="precharge_bus_out", target_interface_id="bus_voltage_bus_pos", extra={"measurement_tap": True})
            if source_id and bus_voltage_id:
                self.add_connection("battery_return_to_bus_voltage_monitor", source_id, bus_voltage_id, "SOURCE_NEG", "BUS_NEG", "DC_BUS_SENSE_RETURN", "ground", source_interface_id="source_neg", target_interface_id="bus_voltage_bus_neg")
            if precharge_id and chopper_id:
                self.add_connection("dc_link_to_brake_chopper", precharge_id, chopper_id, "BUS_OUT", "BUS_POS", "REGENERATIVE_DC_LINK", "positive_power", protocol="dc_bus", source_interface_id="precharge_bus_out", target_interface_id="brake_chopper_bus_pos")
            if source_id and chopper_id:
                self.add_connection("battery_return_to_brake_chopper", source_id, chopper_id, "SOURCE_NEG", "BUS_NEG", "DC_LINK_RETURN", "ground", source_interface_id="source_neg", target_interface_id="brake_chopper_bus_neg")
            if source_id and resistor_id:
                self.add_connection("battery_return_to_brake_resistor", source_id, resistor_id, "SOURCE_NEG", "BUS_NEG", "BRAKE_RESISTOR_RETURN", "ground", source_interface_id="source_neg", target_interface_id="brake_chopper_res_neg")

            if motor_id and hall_id:
                self.add_connection("motor_hall_outputs_to_conditioner", motor_id, hall_id, "HALL_ABC", "HALL_RAW_ABC", "RAW_HALL_POSITION", "control", protocol="gpio", conductor_count=3, source_interface_id="motor_bank_hall", target_interface_id="rotor_hall_raw")
                hall_source, hall_pos, hall_return, hall_iface = self._rail_for_voltage(5.0)
                if hall_source:
                    self.add_connection("hall_supply_to_motor_sensors", hall_source, motor_id, hall_pos, "HALL_5V", "MOTOR_HALL_5V", "positive_power", source_interface_id=hall_iface, target_interface_id="motor_bank_hall_vcc")
                    self.add_connection("hall_return_to_motor_sensors", hall_source, motor_id, hall_return, "HALL_GND", "MOTOR_HALL_RETURN", "ground", target_interface_id="motor_bank_hall_gnd")

            if inverter_id and temperature_id:
                self.add_connection("inverter_ntc_to_temperature_monitor", inverter_id, temperature_id, "POWER_STAGE_NTC", "NTC_IN[1..3]", "POWER_STAGE_TEMPERATURE", "signal", protocol="analog", source_interface_id="inverter_ntc", target_interface_id="temperature_monitor_ntc")
            if motor_id and temperature_id:
                self.add_connection("motor_ntc_to_temperature_monitor", motor_id, temperature_id, "MOTOR_NTC", "NTC_IN[1..3]", "MOTOR_TEMPERATURE", "signal", protocol="analog", source_interface_id="motor_bank_ntc", target_interface_id="temperature_monitor_ntc")

            if latch_id:
                if phase_current_id:
                    self.add_connection("phase_overcurrent_to_fault_latch", phase_current_id, latch_id, "OC_TRIP", "OC_TRIP", "PHASE_OVERCURRENT_TRIP", "control", protocol="gpio", source_interface_id="phase_current_trip", target_interface_id="inverter_latch_oc")
                if bus_current_id:
                    self.add_connection("bus_overcurrent_to_fault_latch", bus_current_id, latch_id, "OC_TRIP", "OC_TRIP", "BUS_OVERCURRENT_TRIP", "control", protocol="gpio", source_interface_id="bus_current_trip", target_interface_id="inverter_latch_oc")
                if bus_voltage_id:
                    self.add_connection("bus_overvoltage_to_fault_latch", bus_voltage_id, latch_id, "OV_TRIP", "OV_TRIP", "BUS_OVERVOLTAGE_TRIP", "control", protocol="gpio", source_interface_id="bus_voltage_trip", target_interface_id="inverter_latch_ov")
                if temperature_id:
                    self.add_connection("overtemperature_to_fault_latch", temperature_id, latch_id, "OT_TRIP", "OT_TRIP", "OVERTEMPERATURE_TRIP", "control", protocol="gpio", source_interface_id="temperature_monitor_trip", target_interface_id="inverter_latch_ot")
                if estop_id:
                    self.add_connection("emergency_shutdown_to_fault_latch", estop_id, latch_id, "HW_TRIP", "ESTOP_TRIP", "EMERGENCY_SHUTDOWN_TRIP", "control", protocol="gpio", source_interface_id="emergency_shutdown_trip", target_interface_id="inverter_latch_estop")
            if bus_voltage_id and chopper_id:
                self.add_connection("bus_overvoltage_to_brake_chopper", bus_voltage_id, chopper_id, "OV_TRIP", "HW_OV_ENABLE", "HARDWARE_CHOPPER_ENABLE", "control", protocol="gpio", source_interface_id="bus_voltage_trip", target_interface_id="brake_chopper_hw")

            if cooling_id and inverter_id:
                self.add_connection("inverter_to_cooling_baseplate", inverter_id, cooling_id, "THERMAL_PAD", "POWER_STAGE_MOUNT", "POWER_STAGE_THERMAL_PATH", "mechanical", protocol="mechanical", target_interface_id="cooling_baseplate_power_mount")
            if cooling_id and gate_driver:
                self.add_connection("gate_driver_to_cooling_structure", str(gate_driver.get("id") or ""), cooling_id, "PCB_MOUNT", "PCB_MOUNT", "CONTROL_PCB_MOUNT", "mechanical", protocol="mechanical", source_interface_id="inverter_gate_mount", target_interface_id="cooling_baseplate_pcb_mount")

        # Bind generic motor/load blocks to the matching driver after all blocks exist.
        drivers = [item for item in self.components if item.get("driver_output_protocol")]
        loads = [item for item in self.components if item.get("id") in {block.get("id") for block in self.selection.get("blocks", []) if block.get("protocol") in {"hbridge_output", "three_phase", "relay_contact", "switched_dc"}}]
        for driver in drivers:
            protocol = driver.get("driver_output_protocol")
            driver_channels = max(1, int(driver.get("channel_count") or driver.get("quantity") or 1))
            target = next((item for item in loads if any(term in item.get("label", "").lower() for term in ("motor", "load", "actuator", "valve"))), None)
            if not target:
                continue
            if protocol == "hbridge_output":
                self.add_connection(f"{driver['id']}_to_{target['id']}_a", driver["id"], target["id"], "OUT_A", "MOTOR_A", "MOTOR_A", "switched_power", protocol=protocol, source_interface_id=f"{driver['id']}_out", target_interface_id=f"{target['id']}_a")
                self.add_connection(f"{driver['id']}_to_{target['id']}_b", driver["id"], target["id"], "OUT_B", "MOTOR_B", "MOTOR_B", "switched_power", protocol=protocol, source_interface_id=f"{driver['id']}_out", target_interface_id=f"{target['id']}_b")
            else:
                target_iface = f"{target['id']}_phase" if protocol == "three_phase" else f"{target['id']}_line"
                current_monitor = next(
                    (item for item in self.components if "current_sensor" in (item.get("capabilities") or []) and any(str(interface.get("id") or "").endswith("_ip_in") for interface in item.get("typed_interfaces") or [] if isinstance(interface, Mapping))),
                    None,
                ) if protocol == "switched_dc" else None
                if current_monitor:
                    monitor_id = current_monitor["id"]
                    self.add_connection(f"{driver['id']}_to_{monitor_id}_current_path", driver["id"], monitor_id, "SW_OUT", "IP_IN", "SWITCHED_DC_MONITORED_IN", "switched_power", protocol=protocol, conductor_count=driver_channels, source_interface_id=f"{driver['id']}_out", target_interface_id=f"{monitor_id}_ip_in")
                    self.add_connection(f"{monitor_id}_to_{target['id']}_output", monitor_id, target["id"], "IP_OUT", "LOAD_IN", "SWITCHED_DC_MONITORED_OUT", "switched_power", protocol=protocol, conductor_count=driver_channels, source_interface_id=f"{monitor_id}_ip_out", target_interface_id=target_iface)
                else:
                    self.add_connection(f"{driver['id']}_to_{target['id']}_output", driver["id"], target["id"], "OUTPUT", "POWER_INPUT", f"{protocol.upper()}_OUTPUT", "switched_power", protocol=protocol, conductor_count=driver_channels, source_interface_id=f"{driver['id']}_out", target_interface_id=target_iface)

    def compile_domain_contracts(self) -> None:
        """Attach deterministic cross-domain contracts and calculations.

        These items are not optional prose.  They are the acceptance evidence
        that the compiled graph actually implements the user's architecture
        partition, bandwidth, buffering, latency, and thermal requirements.
        """
        patterns = {
            str(block.get("pattern") or "")
            for block in self.selection.get("blocks") or []
            if isinstance(block, Mapping)
        }
        authoritative = _authoritative_prompt(self.prompt).lower()

        if "video_pl_pipeline" in patterns:
            width, height, fps, camera_count, bytes_per_pixel = 1920, 1080, 60, 4, 2
            aggregate_pixels_per_s = width * height * fps * camera_count
            camera_payload_bytes_per_s = aggregate_pixels_per_s * bytes_per_pixel
            output_width, output_height = 3840, 2160
            output_frame_bytes = output_width * output_height * bytes_per_pixel
            hold_frames = math.ceil(0.150 * fps)
            hold_bytes = output_frame_bytes * hold_frames
            tensor_bytes_per_s = 640 * 640 * 3 * 120
            optimized_ddr_bytes_per_s = (2 * output_width * output_height * fps * bytes_per_pixel) + tensor_bytes_per_s
            conservative_ddr_bytes_per_s = (2 * camera_payload_bytes_per_s) + (2 * output_width * output_height * fps * bytes_per_pixel) + tensor_bytes_per_s
            self.calculations.extend([
                {
                    "id": "CALC-VIDEO-INPUT-BANDWIDTH",
                    "name": "Aggregate four-camera active video bandwidth",
                    "inputs": {"width_px": width, "height_px": height, "frame_rate_hz": fps, "camera_count": camera_count, "bytes_per_pixel": bytes_per_pixel},
                    "formula": "width * height * frame_rate * camera_count * bytes_per_pixel",
                    "result": camera_payload_bytes_per_s / 1_000_000_000,
                    "unit": "GB/s active payload",
                    "margin": None,
                    "assumptions": ["YUV422 8-bit components, 16 bits/pixel; excludes blanking and transport overhead."],
                    "requirement_ids": self._requirement_ids(),
                    "verification_status": "deterministically_checked",
                },
                {
                    "id": "CALC-VIDEO-MEMORY-BANDWIDTH",
                    "name": "Optimized and conservative DDR active-payload traffic",
                    "inputs": {"optimized_bytes_per_s": optimized_ddr_bytes_per_s, "conservative_bytes_per_s": conservative_ddr_bytes_per_s, "tensor_bytes_per_s": tensor_bytes_per_s},
                    "formula": "optimized = 4K mosaic write + read + tensor traffic; conservative additionally writes and rereads all source frames",
                    "result": optimized_ddr_bytes_per_s / 1_000_000_000,
                    "unit": "GB/s optimized active payload",
                    "margin": None,
                    "assumptions": ["Controller selection must provide substantially higher sustainable DDR bandwidth after refresh, arbitration, CPU, accelerator, and protocol overhead."],
                    "requirement_ids": self._requirement_ids(),
                    "verification_status": "deterministically_checked",
                    "alternate_result": {"value": conservative_ddr_bytes_per_s / 1_000_000_000, "unit": "GB/s conservative active payload"},
                },
                {
                    "id": "CALC-VIDEO-FRAME-BUFFER",
                    "name": "Frame-aligned 4K60 display-hold queue capacity",
                    "inputs": {"output_width_px": output_width, "output_height_px": output_height, "bytes_per_pixel": bytes_per_pixel, "maximum_latency_ms": 150, "frame_rate_hz": fps, "retained_frames": hold_frames},
                    "formula": "output_width * output_height * bytes_per_pixel * ceil(max_latency * frame_rate)",
                    "result": hold_bytes / 1_000_000,
                    "unit": "MB active image storage",
                    "margin": None,
                    "assumptions": ["Nine retained YUV422 mosaic frames; allocator, stride, metadata, ECC, and safety margin are additional."],
                    "requirement_ids": self._requirement_ids(),
                    "verification_status": "deterministically_checked",
                },
                {
                    "id": "CALC-AI-TENSOR-BANDWIDTH",
                    "name": "Baseline AI tensor payload",
                    "inputs": {"tensor_width": 640, "tensor_height": 640, "channels": 3, "bytes_per_channel": 1, "inferences_per_s": 120},
                    "formula": "width * height * channels * bytes_per_channel * inferences_per_s",
                    "result": tensor_bytes_per_s / 1_000_000,
                    "unit": "MB/s active tensor payload",
                    "margin": None,
                    "assumptions": ["INT8/RGB-byte tensor representation; accelerator-specific packing and result traffic are additional."],
                    "requirement_ids": self._requirement_ids(),
                    "verification_status": "deterministically_checked",
                },
            ])
            self.functional_partitions = [
                {
                    "id": "programmable_logic",
                    "owner": "FPGA programmable logic",
                    "responsibilities": [
                        "four-camera CSI-2 transport adaptation and error tagging",
                        "hardware frame synchronization, frame/camera IDs, CDC, and elastic buffering",
                        "YUV preprocessing, crop/resize, tensor generation, and quantization",
                        "DMA engines and bounded display-hold queue control",
                        "4K60 mosaic composition, overlay blending, and display timing",
                        "video-path counters, overflow/underflow detection, and per-channel fault isolation",
                    ],
                    "prohibited_responsibilities": ["model lifecycle policy", "UI/network application behavior", "software copies of full-resolution video"],
                },
                {
                    "id": "processor_software",
                    "owner": "FPGA-SoC processor software",
                    "responsibilities": [
                        "camera/deserializer configuration and exposure policy",
                        "inference queue scheduling and frame-ID ownership",
                        "model loading, result validation, NMS/tracking, and coordinate mapping",
                        "overlay primitive generation and stale-result policy",
                        "DMA descriptor rings, telemetry, UI/networking, update, and recovery orchestration",
                    ],
                    "prohibited_responsibilities": ["normal-path pixel processing", "software frame copies in the 4K60 display path"],
                },
                {
                    "id": "external_ai_accelerator",
                    "owner": "PCIe AI accelerator",
                    "responsibilities": ["bounded-latency neural-network inference", "optional accelerator-supported decode/NMS"],
                    "prohibited_responsibilities": ["camera transport", "display composition", "general application control"],
                },
            ]
            self.fabric_interfaces = [
                {
                    "id": "processor_to_fabric_control",
                    "protocol": "AXI4-Lite-like register/control bus",
                    "payload": ["mode", "layout", "crop", "overlay policy", "health thresholds", "status counters"],
                    "direction": "bidirectional control/status",
                },
                {
                    "id": "video_dma",
                    "protocol": "AXI memory-mapped DMA plus shared descriptor rings",
                    "payload": ["4K mosaic frames", "640x640 tensors", "accelerator results", "overlay metadata"],
                    "direction": "PL/DDR/PCIe data movement",
                },
                {
                    "id": "clock_reset_cdc",
                    "protocol": "explicit clock-domain crossing and hierarchical reset contract",
                    "payload": ["camera recovered clocks", "PL processing clock", "DDR clock", "display pixel clock", "PCIe reference clock"],
                    "direction": "independent domains with per-channel reset and black-frame failover",
                },
                {
                    "id": "interrupt_event_queue",
                    "protocol": "interrupts and event queues",
                    "payload": ["frame/tensor completion", "sync loss", "DMA fault", "accelerator timeout", "thermal event"],
                    "direction": "PL/accelerator to processor",
                },
            ]
            self.thermal_strategy = {
                "baseline_mode": "chassis-conducted passive cooling",
                "ambient_range_c": [0, 50],
                "continuous_inference_rate_per_s": 120,
                "stretch_inference_rate_per_s": 240,
                "forced_air_optional": True,
                "monitored_regions": ["FPGA-SoC", "AI accelerator", "DDR", "camera deserializers", "power stages", "display PHY"],
                "throttling_priority": ["reduce inference cadence", "reduce accelerator power state", "disable AI overlays", "preserve four-camera 4K60 display", "controlled system shutdown only at safety limit"],
                "availability_rule": "AI failure or overtemperature must not interrupt camera acquisition and the 4K60 mosaic unless device safety requires shutdown.",
            }
            self.validation_requirements.extend([
                {
                    "id": "VER-VIDEO-SYNC",
                    "name": "Verify four-camera synchronization and frame association",
                    "status": "planned",
                    "method": "hardware_timing_test",
                    "setup": "Four synchronized cameras, production SerDes links, PL timestamp instrumentation, and 4K60 output capture.",
                    "procedure": ["Drive a common frame trigger.", "Measure frame/line arrival and mosaic-boundary skew.", "Inject link loss and recovery.", "Confirm every overlay camera/frame ID matches the retained frame."],
                    "measurements": ["camera_to_camera_skew_lines", "frame_id_errors", "overlay_association_errors", "recovery_time_ms"],
                    "acceptance_criteria": "Camera-to-camera display skew <= one video line and overlay frame-association errors = 0.",
                    "requirement_ids": self._requirement_ids(),
                },
                {
                    "id": "VER-VIDEO-LATENCY-THERMAL",
                    "name": "Verify sustained latency and thermal operation",
                    "status": "planned",
                    "method": "thermal_and_latency_test",
                    "setup": "Production-intent enclosure at 50 C ambient with all four cameras, 4K60 output, DDR traffic, and 120 inference/s workload.",
                    "procedure": ["Run to thermal steady state.", "Measure camera-to-display and aligned-overlay latency.", "Trigger staged thermal limits.", "Confirm display availability during AI throttling/failure."],
                    "measurements": ["streaming_latency_ms", "aligned_overlay_latency_ms", "device_temperatures_c", "inference_rate_per_s", "display_frame_rate_hz"],
                    "acceptance_criteria": "Streaming target <33 ms, no-AI display <50 ms, aligned overlay <100 ms target and <=150 ms maximum; sustain 120 inference/s at 0-50 C without reducing 4K60 display.",
                    "requirement_ids": self._requirement_ids(),
                },
            ])

        if _is_high_power_foc_request(authoritative):
            bus_v = _motor_bus_voltage(authoritative, 48.0)
            mechanical_power_w = 2000.0
            nominal_bus_current_a = mechanical_power_w / bus_v
            self.calculations.extend([
                {
                    "id": "CALC-MOTOR-BUS-CURRENT",
                    "name": "Nominal 2 kW DC-bus current",
                    "inputs": {"mechanical_power_w": mechanical_power_w, "nominal_bus_voltage_v": bus_v, "controller_efficiency_assumption": 0.94},
                    "formula": "I_bus = P_mechanical / (V_bus * efficiency)",
                    "result": round(mechanical_power_w / (bus_v * 0.94), 2),
                    "unit": "A nominal electrical input current",
                    "margin": "60 A continuous and 100 A for 5 s are separate design ratings",
                    "assumptions": ["The nominal point does not bound low-speed phase current; phase current is independently limited to the specified 100 A peak."],
                    "requirement_ids": self._requirement_ids(),
                    "verification_status": "deterministically_checked",
                },
                {
                    "id": "CALC-MOTOR-CONTROL-RATES",
                    "name": "FOC control-loop and supervision rates",
                    "inputs": {"pwm_frequency_hz": 20000, "current_loop_hz": 20000, "speed_torque_loop_hz": 1000, "thermal_state_machine_hz": 100, "can_supervision_hz": 100},
                    "formula": "current loop synchronized one update per PWM period; outer loops run at integer submultiples",
                    "result": 20000,
                    "unit": "Hz inner d-q current loop",
                    "margin": "Validate ADC aperture, computation time, phase margin, and switching loss with the selected motor and power stage",
                    "assumptions": ["20 kHz is a production baseline, not a fixed universal optimum."],
                    "requirement_ids": self._requirement_ids(),
                    "verification_status": "deterministically_checked",
                },
                {
                    "id": "CALC-MOTOR-THERMAL-LOSS",
                    "name": "Controller thermal design target",
                    "inputs": {"continuous_mechanical_power_w": 1200, "peak_mechanical_power_w": 2000, "peak_duration_s": 60, "design_heat_rejection_w": 100},
                    "formula": "thermal system must reject the specified controller-loss target at the validated duty cycle and mounting resistance",
                    "result": 100,
                    "unit": "W controller heat-removal target",
                    "margin": "Junction estimate and baseplate-to-ambient resistance verified on production-intent hardware",
                    "assumptions": ["Passive chassis conduction supports the baseline duty profile; continuous 2 kW requires separately qualified cooling."],
                    "requirement_ids": self._requirement_ids(),
                    "verification_status": "deterministically_checked",
                },
            ])
            self.functional_partitions.extend([
                {
                    "id": "motor_fast_control",
                    "owner": "motor-control MCU fast interrupt and timer/ADC hardware",
                    "responsibilities": ["six-channel complementary PWM", "synchronized phase-current sampling", "Clarke/Park transforms", "d-q current control", "Hall-sector interpolation and observer blending", "cycle-level torque and regeneration limiting"],
                    "rates": {"pwm_hz": 20000, "current_loop_hz": 20000},
                },
                {
                    "id": "motor_supervisory_software",
                    "owner": "motor-control MCU supervisory firmware",
                    "responsibilities": ["precharge and contactor sequencing", "BMS/CAN timeout policy", "torque/speed command arbitration", "thermal derating", "fault logging", "commissioning and Hall/phase mapping", "regenerative charge-limit enforcement"],
                    "rates": {"torque_speed_loop_hz": 1000, "thermal_state_machine_hz": 100, "communications_supervision_hz": 100},
                },
                {
                    "id": "motor_hardware_safety",
                    "owner": "comparators, gate drivers, hardware fault latch, emergency interlock, fuse/contactor and brake chopper",
                    "responsibilities": ["fast phase/bus overcurrent trip", "bus overvoltage trip", "overtemperature trip", "hardwired emergency shutdown", "gate disable independent of firmware", "controlled energy isolation", "regenerative-energy diversion"],
                    "safe_state": "PWM and gate drive disabled, commanded torque removed, contactor sequence controlled, diagnostics retained where power permits",
                },
                {
                    "id": "motor_power_and_mechanics",
                    "owner": "DC link, MOSFET bridge, phase paths, busbars/heavy copper, baseplate enclosure and external brake resistor",
                    "responsibilities": ["36-60 V power distribution", "100 A peak current path", "low-inductance commutation loop", "heat spreading", "IP65 sealing", "cable retention and vibration support"],
                },
            ])
            self.thermal_strategy = {
                "baseline_cooling": "aluminum chassis-conducted baseplate",
                "continuous_mechanical_power_w": 1200,
                "peak_mechanical_power_w": 2000,
                "peak_duration_s": 60,
                "full_performance_ambient_c": [-10, 40],
                "operating_ambient_c": [-20, 60],
                "design_heat_rejection_w": 100,
                "temperature_regions": ["MOSFET/power stage", "baseplate", "motor input"],
                "derating_policy": ["warning near 85 C baseplate", "torque derating near 90 C", "controlled shutdown near 105 C", "independent hardware trip before device absolute limit"],
            }
            self.validation_requirements.extend([
                {
                    "id": "VER-MOTOR-POWER-STAGE",
                    "name": "Verify inverter, current paths, gate timing, and independent shutdown",
                    "status": "planned",
                    "method": "progressive_power_hardware_test",
                    "setup": "Current-limited DC source, double-pulse fixture, production-intent bus structure, motor/dynamometer, isolated probes, fault-injection harness.",
                    "procedure": ["Verify dead time and gate waveforms at low bus voltage.", "Measure switching overshoot and current-sense timing.", "Inject phase/bus overcurrent, overvoltage, overtemperature, gate-driver fault, and emergency shutdown.", "Confirm the hardware latch removes gate drive without firmware participation."],
                    "measurements": ["gate_dead_time_ns", "vds_overshoot_v", "trip_latency_us", "phase_current_error_pct", "bus_current_error_pct", "fault_latch_state"],
                    "acceptance_criteria": "No shoot-through; switching voltage remains within rated margin; every severe fault independently disables gate drive within the allocated hardware response time.",
                    "requirement_ids": self._requirement_ids(),
                },
                {
                    "id": "VER-MOTOR-FOC-REGEN",
                    "name": "Verify FOC stability, Hall startup, CAN/BMS limits, and regenerative-energy handling",
                    "status": "planned",
                    "method": "dynamometer_and_energy_test",
                    "setup": "Instrumented motor/dynamometer, 13S battery emulator/BMS, brake resistor, CAN fault injector, thermal chamber/baseplate fixture.",
                    "procedure": ["Commission phase/Hall mapping and zero-speed launch.", "Sweep speed, torque, bus voltage, and temperature.", "Exercise 20 A continuous and 40 A/2 s regeneration limits.", "Remove/stale BMS limits and simulate a charge-rejecting battery.", "Verify chopper activation, regen reduction, and overvoltage shutdown hierarchy."],
                    "measurements": ["current_loop_bandwidth_hz", "torque_ripple_pct", "startup_direction_errors", "regen_current_a", "bus_voltage_peak_v", "chopper_energy_j", "device_temperatures_c"],
                    "acceptance_criteria": "Stable sensored FOC throughout the qualified envelope; no reverse kick; BMS limits and local voltage/current limits are enforced; rejected regenerative energy is safely diverted or torque is reduced before hardware overvoltage trip.",
                    "requirement_ids": self._requirement_ids(),
                },
            ])

        if "environmental monitor" in authoritative and any(term in authoritative for term in ("six months", "6 months")):
            period_s = 30.0
            active_charge_mas = (8.0 * 0.050) + (1.0 * 0.020) + (5.0 * 0.150) + (5.0 * 0.010)
            sleep_charge_mas = 0.005 * max(0.0, period_s - 0.230)
            average_ma = (active_charge_mas + sleep_charge_mas) / period_s
            six_month_hours = 24.0 * 365.25 / 2.0
            required_mah = average_ma * six_month_hours / 0.90
            self.calculations.append({
                "id": "CALC-ENERGY-BUDGET",
                "name": "Six-month duty-cycled energy budget",
                "inputs": {"sample_period_s": period_s, "active_charge_mA_s": active_charge_mas, "sleep_current_mA": 0.005, "regulator_and_capacity_derating": 0.90},
                "formula": "average current = (active charge + sleep current * sleep time) / sample period; usable battery >= average current * six-month hours / derating",
                "result": round(required_mah, 2),
                "unit": "mAh minimum modeled usable capacity",
                "margin": None,
                "assumptions": ["Placeholder first-pass currents must be replaced by selected-part datasheet maxima and measured firmware duty cycle before release."],
                "requirement_ids": self._requirement_ids(),
                "verification_status": "deterministically_checked",
            })

        if re.search(r"\bstrain(?:[- ]?gauge)?\b", authoritative) and any(term in authoritative for term in ("gauge", "bridge", "load cell")):
            self.functional_partitions.append({
                "id": "precision_acquisition_chain",
                "owner": "analog front end + simultaneous ADC + MCU DMA",
                "responsibilities": ["ratiometric bridge excitation", "synchronous conversion", "DRDY-timed DMA capture", "calibration application", "USB packetization"],
            })

    def compile_safety(self) -> None:
        reqs = self._requirement_ids()
        driver_ids = [item["id"] for item in self.components if "driver" in (item.get("capabilities") or []) or item.get("type") == "Driver"]
        control_owner = "realtime_mcu" if self.component("realtime_mcu") else self.controller_id
        # Passive networks have no firmware watchdog or powered safe-state
        # actuator. ``hardware_independent`` is intentionally reserved for an
        # active detector -> logic -> actuation safety chain: setting it on a
        # fuse/TVS network would falsely enroll a single passive mechanism in
        # fail-low, bypass, and manual-rearm validation.  Record the physical
        # mechanism with an explicit type instead of inventing active safety
        # nodes or silently dropping the protection claim.
        if not self.controller_id and not driver_ids:
            protection_id = "input_protection" if self.component("input_protection") else self.field_source_id
            if protection_id:
                self.safety_functions.append({
                    "id": "passive_fault_clearing",
                    "safety_function_type": "passive_fault_clearing",
                    "chain_type": "passive_single_element",
                    "hazard": "input overcurrent, wiring short circuit, or transient overvoltage",
                    "detection_component_ids": [protection_id],
                    "logic_component_ids": [protection_id],
                    "actuation_component_ids": [protection_id],
                    "safe_state": "the fuse opens the energy path and the transient clamp limits the protected-node voltage",
                    "hardware_protection": ["series fuse", "transient voltage suppressor"],
                    "independence": "passive physical thresholds with no software dependency",
                    "active_safety_chain": False,
                    "logic_type": "physical_threshold",
                    "reset_policy": "inspect the fault, replace the correctly rated fuse, and deliberately re-energize",
                })
            return
        detector_ids = [item["id"] for item in self.components if "current_sensor" in (item.get("capabilities") or [])]
        if not detector_ids and self.selection["safety"].get("hazards"):
            # Keep physical implementation identity atomic. A watchdog timer and
            # a rail/reset supervisor are separate physical devices unless
            # manufacturer evidence proves one purchased part integrates both.
            # The compiler may select the known watchdog, but it must leave the
            # second generic role unresolved for Electrical Realization rather
            # than hiding two products in one exact_part string.
            management_v = _float(
                self.selection.get("compute", {}).get("io_voltage_v"),
                _float(self.selection.get("compute", {}).get("logic_voltage_v"), 3.3),
            ) or 3.3
            supervisor_supply_v = 3.3

            watchdog_mat = self.add_material(
                "hardware_watchdog",
                "Hardware watchdog timer",
                "Safety",
                1,
                "Texas Instruments TPS3431SDRBR",
                "Provides an independent hardware watchdog for loss of firmware service.",
                f"Power from {supervisor_supply_v:g} V, qualify WDI for {management_v:g} V logic, and pull the open-drain watchdog output up to the controller management-I/O rail.",
                unit_cost=0.55,
            )
            watchdog = self.add_component(
                "hardware_watchdog",
                "Hardware watchdog timer",
                "Sensor",
                "power",
                "Detect loss of firmware watchdog service",
                watchdog_mat,
                f"{supervisor_supply_v:g} V supply; {management_v:g} V management I/O",
                ["VDD", "GND", "WDI", "WDO"],
                [
                    _iface("watchdog_vdd", "VDD", "power_input", "input", supervisor_supply_v, "power_input"),
                    _iface("watchdog_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                    _iface("watchdog_wdi", "WDI", "control", "input", management_v, "watchdog_input", "gpio"),
                    {
                        **_iface("watchdog_wdo", "WDO", "control", "output", management_v, "open_drain_watchdog_output", "gpio"),
                        "output_topology": "open_drain",
                        "pullup_voltage_v": management_v,
                    },
                ],
                capabilities=["watchdog", "safety_detection", "consumes_power", "requires_positive_supply", "requires_return"],
                requirement_ids=reqs,
                extra={
                    "logic_voltage_v": management_v,
                    "management_io_voltage_v": management_v,
                    "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                },
            )
            self._add_power_to(watchdog, supervisor_supply_v, "VDD", "GND", "watchdog_vdd", "watchdog_gnd")

            reset_requirement = (
                f"open-drain voltage reset supervisor for a {supervisor_supply_v:g} V nominal management rail "
                f"with RESET_N compatible with a {management_v:g} V controller reset domain"
            )
            reset_exact_part = (
                "Microchip Technology MCP130T-315I/TT"
                if abs(supervisor_supply_v - 3.3) <= 0.35 and abs(management_v - 3.3) <= 0.35
                else ""
            )
            reset_mat = self.add_material(
                "voltage_reset_supervisor",
                "Management-rail voltage reset supervisor",
                "Safety",
                1,
                reset_exact_part,
                "Provides independent management-rail undervoltage supervision and reset assertion.",
                f"Select and verify a supervisor for the actual management rail; its open-drain RESET_N must be compatible with the {management_v:g} V controller reset domain.",
                unit_cost=0.30,
                part_search_query="" if reset_exact_part else reset_requirement,
            )
            reset_material = next((item for item in self.materials if item.get("id") == reset_mat), None)
            if reset_material is not None and not reset_exact_part:
                reset_material.update({
                    "selected_status": "proposed",
                    "verification_status": "requires_confirmation",
                    "identity_evidence_state": "functional_role_unresolved",
                    "implementation_unresolved": True,
                    "manufacturer": "",
                    "mpn": "",
                })
            reset_supervisor = self.add_component(
                "voltage_reset_supervisor",
                "Management-rail voltage reset supervisor",
                "Sensor",
                "power",
                "Detect management-rail undervoltage and assert hardware reset",
                reset_mat,
                f"{supervisor_supply_v:g} V nominal management rail; {management_v:g} V reset pull-up domain",
                ["VDD", "GND", "RESET_N"],
                [
                    _iface("reset_supervisor_vdd", "VDD", "power_input", "input", supervisor_supply_v, "power_input"),
                    _iface("reset_supervisor_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                    {
                        **_iface("reset_supervisor_reset", "RESET_N", "control", "output", management_v, "open_drain_reset_output", "gpio"),
                        "output_topology": "open_drain",
                        "pullup_voltage_v": management_v,
                    },
                ],
                capabilities=["sensor", "safety_detection", "voltage_supervisor", "open_drain_supervisor", "consumes_power", "requires_positive_supply", "requires_return"],
                requirement_ids=reqs,
                extra={
                    "implementation_unresolved": not bool(reset_exact_part),
                    "selected_status": "selected" if reset_exact_part else "proposed",
                    "verification_status": "unverified" if reset_exact_part else "requires_confirmation",
                    "implementation_requirement": {
                        "kind": "implementation_requirement",
                        "description": reset_requirement,
                        "requires_product_selection": not bool(reset_exact_part),
                        "physical_roles": ["voltage_reset_supervisor"],
                    },
                    "logic_voltage_v": management_v,
                    "management_io_voltage_v": management_v,
                    "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                },
            )
            self._add_power_to(reset_supervisor, supervisor_supply_v, "VDD", "GND", "reset_supervisor_vdd", "reset_supervisor_gnd")

            if self.controller_id:
                if self._is_fpga_compute():
                    watchdog_pin, watchdog_iface = self._ensure_controller_io_interface(
                        "gpio", "output", "output", management_v,
                        "hardware_supervisor_watchdog", "WATCHDOG_SERVICE", kind="control",
                    )
                    reset_pin, reset_iface = self._ensure_controller_io_interface(
                        "gpio", "reset", "input", management_v,
                        "hardware_supervisor_reset", "RESET_N", kind="control",
                    )
                else:
                    watchdog_pin, watchdog_iface = "GPIO", "compute_gpio_out"
                    reset_pin, reset_iface = "RESET_N", "compute_reset"
                self.add_connection(
                    "controller_to_supervisor_watchdog",
                    self.controller_id,
                    watchdog,
                    watchdog_pin,
                    "WDI",
                    "WATCHDOG_SERVICE",
                    "safety",
                    protocol="gpio",
                    source_interface_id=watchdog_iface,
                    target_interface_id="watchdog_wdi",
                )
                # Both safety devices use open-drain outputs on the same reset
                # domain. This is a shared asserted-low safety net, not two
                # push-pull drivers fighting one input.
                self.add_connection(
                    "watchdog_to_controller_reset",
                    watchdog,
                    self.controller_id,
                    "WDO",
                    reset_pin,
                    "HARDWARE_RESET",
                    "control",
                    protocol="gpio",
                    source_interface_id="watchdog_wdo",
                    target_interface_id=reset_iface,
                    extra={"open_drain": True, "pullup_voltage_v": management_v, "shared_net_group": "hardware_reset_n"},
                )
                self.add_connection(
                    "supervisor_to_controller_reset",
                    reset_supervisor,
                    self.controller_id,
                    "RESET_N",
                    reset_pin,
                    "HARDWARE_RESET",
                    "control",
                    protocol="gpio",
                    source_interface_id="reset_supervisor_reset",
                    target_interface_id=reset_iface,
                    extra={"open_drain": True, "pullup_voltage_v": management_v, "shared_net_group": "hardware_reset_n"},
                )
            detector_ids.extend([watchdog, reset_supervisor])
        if control_owner:
            actuation_ids = driver_ids or [control_owner]
            self.safety_functions.append({
                "id": "safe_output_shutdown",
                "hazard": "; ".join(self.selection["safety"].get("hazards") or ["unsafe output state"]),
                "detection_component_ids": detector_ids or [control_owner],
                "logic_component_ids": [control_owner],
                "actuation_component_ids": actuation_ids,
                "safe_state": self.selection["safety"].get("safe_state") or "all energy-delivering outputs disabled",
                "hardware_protection": list(self.selection["safety"].get("hardware_protection") or []),
            })
            # Explicit control/safety actuation path. Existing control edges may
            # serve the same pins, but a safety relationship is semantically distinct.
            for driver_id in driver_ids:
                if driver_id == "motor_driver_bank" and self.component("motor_safety_gate"):
                    # The robot drive-enable path is already compiled as
                    # NC E-stop AND fresh MCU permission through a fail-low
                    # hardware gate.  A direct MCU edge would bypass it.
                    continue
                driver = self.component(driver_id) or {}
                eligible = [
                    iface for iface in driver.get("typed_interfaces", [])
                    if str(iface.get("direction") or "").lower() in {"input", "bidirectional"}
                    and (
                        str(iface.get("interface_kind") or "").lower() in {"control", "safety"}
                        or str(iface.get("family") or "").lower() in {"control", "safety"}
                        or str(iface.get("protocol") or "").lower() == "gpio"
                    )
                ]

                def safe_off_priority(iface: Mapping[str, Any]) -> Tuple[int, str]:
                    text = _text(
                        iface.get("id"), iface.get("pin"), iface.get("role"),
                        iface.get("family"), iface.get("interface_kind"),
                    ).lower()
                    if any(token in text for token in ("hardware_gate_shutdown", "hw_shutdown", "gate_disable", "emergency_shutdown")):
                        return (0, text)
                    if any(token in text for token in ("gate_enable", "driver_enable", "enable")):
                        return (1, text)
                    if str(iface.get("interface_kind") or "").lower() == "safety" or str(iface.get("family") or "").lower() == "safety":
                        return (2, text)
                    return (3, text)

                control_iface = sorted(eligible, key=safe_off_priority)[0] if eligible else None
                target_pin = (
                    control_iface.get("pin")
                    if isinstance(control_iface, Mapping)
                    else next((
                        pin for pin in driver.get("pins", [])
                        if re.search(r"(?:^|[_\[])EN|GATE|CMD|CONTROL|GPIO", str(pin), re.I)
                    ), "ENABLE")
                )
                self.add_connection(
                    f"controller_to_{driver_id}_safe_off",
                    control_owner,
                    driver_id,
                    "MOTOR_ENABLE[1..4]" if control_owner == "realtime_mcu" else "GPIO",
                    str(target_pin),
                    "FAIL_OFF_COMMAND",
                    "safety",
                    protocol="gpio",
                    source_interface_id="realtime_mcu_motor_enable" if control_owner == "realtime_mcu" else "compute_gpio_out",
                    target_interface_id=str(control_iface.get("id") or "") if isinstance(control_iface, Mapping) else "",
                    description="Hardware/firmware safe-state command; driver defaults off during reset.",
                )

    def _append_component_interface(self, component_id: str, interface: Mapping[str, Any]) -> str:
        """Append a compiler-owned endpoint while preserving traceability."""
        component = self.component(component_id)
        if component is None:
            return ""
        value = deepcopy(dict(interface))
        interface_id = str(value.get("id") or value.get("name") or "")
        if not interface_id:
            return ""
        existing = next((
            item for item in component.get("typed_interfaces") or []
            if isinstance(item, Mapping) and str(item.get("id") or "") == interface_id
        ), None)
        if existing is not None:
            return interface_id
        pin = str(value.get("pin") or value.get("name") or interface_id)
        value["compiler_owned"] = True
        value["traceability_paths"] = [
            {
                **deepcopy(path),
                "path": [interface_id, component_id, *list(path.get("path") or [])[1:]],
            }
            for path in component.get("traceability_paths") or []
            if isinstance(path, Mapping)
        ]
        component.setdefault("pins", []).append(pin)
        component["pins"] = list(dict.fromkeys(component["pins"]))
        component.setdefault("interfaces", []).append(pin)
        component["interfaces"] = list(dict.fromkeys(component["interfaces"]))
        component.setdefault("typed_interfaces", []).append(
            normalize_endpoint_signal_semantics(component, value)
        )
        return interface_id

    def _compile_controller_support_contract(self) -> None:
        """Materialize decoupling and debug access for a selected controller."""
        controller = next((
            item for item in self.components
            if "realtime_controller" in set(item.get("capabilities") or [])
        ), None)
        if controller is None or self.component("mcu_support_network") is not None:
            return
        controller_id = str(controller.get("id") or "")
        reqs = self._requirement_ids("real-time MCU watchdog firmware programming debug support") or self._requirement_ids()
        material = self.add_material(
            "mcu_support_network",
            "MCU local decoupling and SWD programming network",
            "Support",
            1,
            "Murata GRM188R71C104KA01D 100 nF capacitors + Tag-Connect TC2030-IDC-NL",
            "Provides explicit local bypassing, reset access, and production programming/debug access.",
            "Place one 100 nF capacitor at each MCU supply pin and route SWDIO, SWCLK, NRST, VTREF, and ground to retained test pads.",
            unit_cost=1.0,
        )
        support = self.add_component(
            "mcu_support_network",
            "100 nF decoupling and SWD programming header/test pads",
            "Passive Support",
            "support",
            "Local MCU decoupling, reset, and SWD production programming circuitry",
            material,
            "3.3 V referenced passive support network",
            ["VDD", "GND", "SWDIO", "SWCLK", "NRST", "VTREF"],
            [
                _iface("mcu_support_vdd", "VDD", "power_input", "input", 3.3, "decoupling_supply"),
                _iface("mcu_support_gnd", "GND", "ground", "passive", 0.0, "debug_ground"),
                _iface("mcu_support_swdio", "SWDIO", "data", "bidirectional", 3.3, "swd_data", "swd"),
                _iface("mcu_support_swclk", "SWCLK", "data", "input", 3.3, "swd_clock", "swd"),
                _iface("mcu_support_nrst", "NRST", "control", "bidirectional", 3.3, "reset_debug", "swd"),
                _iface("mcu_support_vtref", "VTREF", "power_input", "input", 3.3, "debug_voltage_reference", "swd"),
            ],
            capabilities=["passive_support", "decoupling", "programming_access", "debug_access"],
            requirement_ids=reqs,
            extra={
                "powered": False,
                "power_required": False,
                "custom_designed": True,
                "decoupling_value": "100 nF at each MCU VDD pin",
                "programming_interface": "SWDIO, SWCLK, NRST, VTREF, and ground",
            },
        )
        swdio = self._append_component_interface(
            controller_id, _iface(f"{controller_id}_swdio", "SWDIO", "data", "bidirectional", 3.3, "swd_data", "swd")
        )
        swclk = self._append_component_interface(
            controller_id, _iface(f"{controller_id}_swclk", "SWCLK", "data", "input", 3.3, "swd_clock", "swd")
        )
        nrst = self._append_component_interface(
            controller_id, _iface(f"{controller_id}_nrst", "NRST", "control", "input", 3.3, "reset_input", "swd")
        )
        self._add_power_to(support, 3.3, "VDD", "GND", "mcu_support_vdd", "mcu_support_gnd")
        self.add_connection(
            "mcu_support_to_controller_swdio", support, controller_id, "SWDIO", "SWDIO",
            "MCU_SWDIO", "data", protocol="swd",
            source_interface_id="mcu_support_swdio", target_interface_id=swdio,
        )
        self.add_connection(
            "mcu_support_to_controller_swclk", support, controller_id, "SWCLK", "SWCLK",
            "MCU_SWCLK", "data", protocol="swd",
            source_interface_id="mcu_support_swclk", target_interface_id=swclk,
        )
        self.add_connection(
            "mcu_support_to_controller_nrst", support, controller_id, "NRST", "NRST",
            "MCU_NRST", "control", protocol="swd",
            source_interface_id="mcu_support_nrst", target_interface_id=nrst,
        )

    def _compile_battery_monitor_contract(self) -> None:
        """Add a typed voltage/current monitor for any battery-powered control graph."""
        battery = next((
            item for item in self.components
            if "battery" in set(item.get("capabilities") or [])
        ), None)
        controller = next((
            item for item in self.components
            if "realtime_controller" in set(item.get("capabilities") or [])
        ), None)
        if battery is None or controller is None or self.component("battery_monitor") is not None:
            return
        controller_id = str(controller.get("id") or "")
        reqs = self._requirement_ids("battery protected power current voltage monitor brownout") or self._requirement_ids()
        material = self.add_material(
            "battery_monitor",
            "Protected battery current and voltage monitor",
            "Battery Monitor",
            1,
            "Texas Instruments INA228AIDGSR 85 V current voltage and power monitor",
            "Measures protected-bus voltage and current for brownout, overload, runtime, and diagnostic decisions.",
            "Use a production shunt and divider/filter network rated for the battery fault environment.",
            unit_cost=6.0,
        )
        monitor = self.add_component(
            "battery_monitor",
            "Protected battery current and voltage monitor",
            "Battery Monitor",
            "sensor",
            "Battery monitor with voltage and current outputs bounded to a 3.0 V full scale",
            material,
            "3.3 V supply; protected battery measurement input",
            ["VDD", "GND", "BATTERY_SENSE", "VOLTAGE_OUT", "CURRENT_OUT"],
            [
                _iface("battery_monitor_vdd", "VDD", "power_input", "input", 3.3, "power_input"),
                _iface("battery_monitor_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                _iface("battery_monitor_sense", "BATTERY_SENSE", "analog", "input", 30.0, "protected_battery_measurement", "analog"),
                _iface("battery_monitor_voltage", "VOLTAGE_OUT", "analog", "output", 3.0, "battery_voltage_output", "analog"),
                _iface("battery_monitor_current", "CURRENT_OUT", "analog", "output", 3.0, "battery_current_output", "analog"),
            ],
            capabilities=["sensor", "battery_monitor", "current_monitor", "voltage_monitor", "consumes_power", "requires_positive_supply", "requires_return"],
            requirement_ids=reqs,
            extra={
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "monitored_component_ids": [str(battery.get("id") or "operating_source"), "input_protection"],
                "measurement_output_range_v": [0.0, 3.0],
            },
        )
        voltage_adc = self._append_component_interface(
            controller_id,
            _iface(f"{controller_id}_battery_voltage_adc", "BATTERY_VOLTAGE_ADC", "analog", "input", 3.3, "battery_voltage_adc", "analog"),
        )
        current_adc = self._append_component_interface(
            controller_id,
            _iface(f"{controller_id}_battery_current_adc", "BATTERY_CURRENT_ADC", "analog", "input", 3.3, "battery_current_adc", "analog"),
        )
        self._add_power_to(monitor, 3.3, "VDD", "GND", "battery_monitor_vdd", "battery_monitor_gnd")
        self.add_connection(
            "battery_monitor_to_controller_voltage_adc", monitor, controller_id,
            "VOLTAGE_OUT", "BATTERY_VOLTAGE_ADC", "BATTERY_VOLTAGE_MONITOR", "signal", protocol="analog",
            source_interface_id="battery_monitor_voltage", target_interface_id=voltage_adc,
        )
        self.add_connection(
            "battery_monitor_to_controller_current_adc", monitor, controller_id,
            "CURRENT_OUT", "BATTERY_CURRENT_ADC", "BATTERY_CURRENT_MONITOR", "signal", protocol="analog",
            source_interface_id="battery_monitor_current", target_interface_id=current_adc,
        )

    def _compile_canonical_requirement_contract(self) -> None:
        """Project committed intent into atomic canonical requirement records."""
        contract = self.planning_contract if isinstance(self.planning_contract, Mapping) else {}
        explicit = [
            item for item in (contract.get("explicit_requirements") or contract.get("requirements") or [])
            if isinstance(item, Mapping) and item.get("required") is not False
        ]
        explicit_ids = {str(item.get("id") or "") for item in explicit}
        umbrella_id = "REQ-900" if "REQ-900" not in explicit_ids else "REQ-901"
        authoritative = _authoritative_prompt(self.prompt)
        records: List[Dict[str, Any]] = [{
            "id": umbrella_id,
            "category": "functional",
            "subject": "system",
            "parameter": "functional_capability",
            "operator": "supports",
            "value": authoritative[:500],
            "unit": "none",
            "priority": "must",
            "source": "user",
            "verification_method": "demonstration",
            "acceptance_criteria": "The integrated system demonstrates the complete committed request.",
            "description": "System-level coverage record for the committed design-intent revision.",
        }]
        for index, item in enumerate(explicit, start=1):
            statement = _text(
                item.get("statement"), item.get("description"), item.get("requirement"),
                item.get("name"), item.get("label"),
            ) or f"Committed explicit requirement {index}"
            lower = statement.lower()
            category = (
                "safety" if any(term in lower for term in ("safe", "emergency", "fault", "crash"))
                else "performance" if any(term in lower for term in ("latency", "rate", "bandwidth", "stable"))
                else "functional"
            )
            records.append({
                "id": str(item.get("id") or f"REQ-INTENT-{index:03d}"),
                "category": str(item.get("category") or category),
                "subject": str(item.get("subject") or "system"),
                "parameter": str(item.get("parameter") or _token(item.get("id"), f"intent_capability_{index}")),
                "operator": str(item.get("operator") or "supports"),
                "value": deepcopy(item.get("value") if item.get("value") is not None else True),
                "unit": str(item.get("unit") or "none"),
                "priority": str(item.get("priority") or "must"),
                "source": str(item.get("source") or "user"),
                "verification_method": str(item.get("verification_method") or "test"),
                "acceptance_criteria": str(item.get("acceptance_criteria") or statement),
                "description": statement,
            })
        self.canonical_requirements = records
        requirement_ids = [str(item["id"]) for item in records]
        self.canonical_subsystems = [{
            "id": "SUB-SYSTEM-INTEGRATION",
            "name": "Compiled system integration",
            "function": "Integrates the selected compute, control, sensing, actuation, power, safety, thermal, and software capabilities.",
            "component_ids": [str(item.get("id") or "") for item in self.components],
            "requirement_ids": requirement_ids,
            "traceability_paths": [
                {"path": ["SUB-SYSTEM-INTEGRATION", requirement_id], "relationship": "implements_requirement", "root_id": requirement_id}
                for requirement_id in requirement_ids
            ],
        }]

    def _canonical_requirement_reference_ids(self) -> List[str]:
        return [str(item.get("id") or "") for item in self.canonical_requirements if item.get("id")]

    def _component_interface(self, component_id: str, interface_id: str) -> Mapping[str, Any]:
        component = self.component(component_id) or {}
        return next((
            item for item in component.get("typed_interfaces") or []
            if isinstance(item, Mapping) and str(item.get("id") or "") == interface_id
        ), {})

    def _compile_canonical_power_projection(self) -> None:
        """Derive canonical sources, rails, and source assignments from edges."""
        positive_edges = [
            edge for edge in self.connections
            if str(edge.get("classification") or "") in {"positive_power", "power"}
            and edge.get("source_component_id") and edge.get("target_component_id")
        ]
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for edge in positive_edges:
            groups.setdefault(str(edge.get("source_component_id")), []).append(edge)

        rail_by_source: Dict[str, str] = {}
        rails: List[Dict[str, Any]] = []
        requirement_ids = self._canonical_requirement_reference_ids()
        for source_id, edges in groups.items():
            source = self.component(source_id) or {}
            rail_id = f"RAIL-{_token(source_id, 'source').upper().replace('_', '-')}"
            rail_by_source[source_id] = rail_id
            consumers = list(dict.fromkeys(str(edge.get("target_component_id")) for edge in edges))
            voltages: List[float] = []
            ranges: List[Tuple[float, float]] = []
            for edge in edges:
                interface = self._component_interface(source_id, str(edge.get("source_interface_id") or ""))
                nominal = _float(
                    interface.get("operating_voltage_domain"),
                    _float(interface.get("voltage_domain"), 0.0),
                )
                if nominal > 0:
                    voltages.append(nominal)
                output_range = interface.get("power_output_range_v")
                if isinstance(output_range, Sequence) and not isinstance(output_range, (str, bytes)) and len(output_range) >= 2:
                    ranges.append((_float(output_range[0], 0.0), _float(output_range[1], 0.0)))
            nominal = voltages[0] if voltages else _float(self.selection.get("power", {}).get("input_voltage_v"), 5.0)
            minimum = ranges[0][0] if ranges and ranges[0][0] > 0 else round(nominal * 0.9, 4)
            maximum = ranges[0][1] if ranges and ranges[0][1] > 0 else round(nominal * 1.1, 4)
            profile_text = _text(source_id, source.get("label"), source.get("role"), consumers).lower()
            if "motor" in profile_text:
                continuous, peak, rating = 12.0, 28.0, 40.0
                input_cap = "10 uF ceramic at the protected branch input"
                output_cap = "2200 uF low ESR bulk plus 1 uF film at the driver branch"
            elif source_id == "operating_source" or nominal >= 20.0:
                continuous, peak, rating = 15.0, 35.0, 45.0
                input_cap = "10 uF rated source interface capacitance"
                output_cap = "100 uF protected distribution capacitance"
            elif nominal >= 10.0:
                continuous, peak, rating = 6.0, 8.0, 10.0
                input_cap = "47 uF converter input capacitance"
                output_cap = "470 uF compute transient capacitance"
            elif source_id in {"primary_controller", "perception_usb3_hub"}:
                continuous, peak, rating = 2.0, 3.0, 4.5
                input_cap = "10 uF host-port input capacitance"
                output_cap = "120 uF current-limited USB output capacitance"
            elif nominal >= 4.5:
                continuous, peak, rating = 4.0, 5.0, 7.0
                input_cap = "47 uF converter input capacitance"
                output_cap = "470 uF low ESR load-transient capacitance"
            else:
                continuous, peak, rating = 2.0, 2.5, 3.5
                input_cap = "10 uF regulator input capacitance"
                output_cap = "47 uF bulk plus 100 nF local decoupling"
            returns = [
                edge for edge in self.connections
                if str(edge.get("classification") or "") in {"ground", "return", "power_return"}
                and str(edge.get("source_component_id") or "") == source_id
                and str(edge.get("target_component_id") or "") in consumers
            ]
            return_path = str((returns[0] if returns else {}).get("net_name") or f"{rail_id}-RETURN")
            rail_requirement_ids = list(dict.fromkeys([
                *[str(value) for value in source.get("requirement_ids") or []],
                *[str(value) for consumer_id in consumers for value in (self.component(consumer_id) or {}).get("requirement_ids") or []],
                *requirement_ids,
            ]))
            rails.append({
                "id": rail_id,
                "name": f"Power distributed by {source.get('label') or source_id}",
                "source_id": source_id,
                "nominal_voltage_V": nominal,
                "minimum_voltage_V": minimum,
                "maximum_voltage_V": maximum,
                "continuous_load_A": continuous,
                "peak_load_A": peak,
                "current_rating_A": rating,
                "efficiency_assumption": 0.90 if "converter" in profile_text or "regulator" in profile_text else 0.99,
                "input_capacitance": input_cap,
                "output_capacitance": output_cap,
                "consumers": consumers,
                "return_path": return_path,
                "requirement_ids": rail_requirement_ids,
            })
            for consumer_id in consumers:
                consumer = self.component(consumer_id)
                if consumer is None:
                    continue
                consumer["source_rail_id"] = rail_id
                consumer["return_path"] = return_path
                ratings = deepcopy(dict(consumer.get("key_ratings") or {}))
                ratings["supply_voltage_min_V"] = minimum
                ratings["supply_voltage_max_V"] = maximum
                consumer["key_ratings"] = ratings
        self.canonical_power_rails = rails

        power_sources: List[Dict[str, Any]] = []
        for component in self.components:
            capabilities = set(component.get("capabilities") or [])
            if "power_source" not in capabilities:
                continue
            component_id = str(component.get("id") or "")
            output = next((
                item for item in component.get("typed_interfaces") or []
                if isinstance(item, Mapping)
                and str(item.get("interface_kind") or item.get("kind") or "") == "power_source"
            ), {})
            nominal = _float(output.get("operating_voltage_domain"), _float(output.get("voltage_domain"), 0.0))
            exact = str(component.get("exact_part") or "")
            is_lifepo4 = "lifepo4" in exact.lower()
            if is_lifepo4:
                nominal, minimum, maximum = 25.6, 20.0, 29.2
            else:
                output_range = output.get("power_output_range_v")
                minimum = _float(output_range[0], nominal * 0.9) if isinstance(output_range, Sequence) and len(output_range) >= 2 else nominal * 0.9
                maximum = _float(output_range[1], nominal * 1.1) if isinstance(output_range, Sequence) and len(output_range) >= 2 else nominal * 1.1
            power_sources.append({
                "id": f"PSRC-{_token(component_id).upper().replace('_', '-')}",
                "name": str(component.get("label") or component_id),
                "component_id": component_id,
                "source_type": "protected_battery" if "battery" in capabilities else "external_power_source",
                "chemistry": "LiFePO4" if is_lifepo4 else "not_applicable",
                "nominal_voltage_V": nominal,
                "minimum_voltage_V": minimum,
                "maximum_voltage_V": maximum,
                "capacity_Ah": 12.0 if is_lifepo4 else None,
                "continuous_current_rating_A": 40.0,
                "peak_current_rating_A": 60.0,
                "protection": "fused input, reverse-polarity protection, transient clamp, and battery-management cutoff",
                "return_path": "SOURCE_NEG to controlled system star return",
                "requirement_ids": list(dict.fromkeys([
                    *[str(value) for value in component.get("requirement_ids") or []],
                    *requirement_ids,
                ])),
            })
        self.canonical_power_sources = power_sources

    def _compile_canonical_behavior_contracts(self) -> None:
        """Emit reusable compute, storage, timing, state, and mechanical records."""
        requirement_ids = self._canonical_requirement_reference_ids()
        rail_ids = [str(item.get("id") or "") for item in self.canonical_power_rails]
        linux = any(str(item.get("architecture_pattern") or "") == "linux_sbc" for item in self.components)
        realtime = next((
            item for item in self.components
            if "realtime_controller" in set(item.get("capabilities") or [])
        ), None)
        battery_powered = any("battery" in set(item.get("capabilities") or []) for item in self.components)

        if linux:
            self.firmware_modules.append({
                "id": "FW-LINUX-AUTONOMY",
                "name": "Linux autonomy and platform services",
                "responsibilities": "Linux kernel, device tree, and systemd OS services boot from NVMe boot storage; manage 8 GB LPDDR5 system memory, camera perception, mapping, planning, navigation, PMIC power sequencing and startup sequence, signed updates, filesystem sync, and orderly shutdown.",
                "hardware_dependency_ids": ["primary_controller", "perception_cameras", "compute_cooling"],
                "interfaces_exposed": ["camera acquisition", "interprocessor command and status", "thermal telemetry"],
                "tasks_or_interrupts": ["camera acquisition", "perception pipeline", "mapping", "planning", "navigation", "health supervisor"],
                "timing_constraints": "Camera ingestion at 30 frames per second; fresh bounded motion command published every 20 ms.",
                "error_behavior": "Stop publishing fresh commands, request safe stop, synchronize the filesystem, and complete orderly shutdown on critical fault or power-fail request.",
                "persistent_state": "Signed software version, calibration, map checkpoints, and journaled diagnostic logs on NVMe storage.",
                "test_strategy": "Boot, update rollback, memory stress, camera bandwidth, process crash, filesystem recovery, and orderly-shutdown fault injection.",
                "requirement_ids": requirement_ids,
            })
            self.software_tasks.extend([
                {"id": "TASK-PERCEPTION", "name": "Camera perception", "owner_id": "FW-LINUX-AUTONOMY", "period_ms": 33.3, "deadline_ms": 30.0, "priority": "high", "failure_behavior": "Invalidate navigation output and request safe stop.", "requirement_ids": requirement_ids},
                {"id": "TASK-NAVIGATION", "name": "Mapping planning and navigation", "owner_id": "FW-LINUX-AUTONOMY", "period_ms": 50.0, "deadline_ms": 45.0, "priority": "high", "failure_behavior": "Publish no new motion command.", "requirement_ids": requirement_ids},
            ])
            self.storage_architecture = {
                "storage_component": "128 GB NVMe boot and journaled data volume",
                "sample_period_s": 0.1,
                "samples_per_day": 864000,
                "retention_days": 7,
                "record_size_bytes": 128,
                "required_records": 6048000,
                "required_storage_bytes": 774144000,
                "allocated_storage_bytes": 128000000000,
                "integrity_method": "CRC32 per telemetry record plus journaled metadata",
                "power_loss_recovery": "Replay the journal, discard the final incomplete record, and preserve the last valid sequence number.",
                "rolling_log_behavior": "Rotate complete daily log segments after seven days while preserving fault snapshots.",
                "flash_endurance": "NVMe wear-leveling and SMART health are checked during maintenance; logging allocation remains below one percent of capacity per week.",
                "requirement_ids": requirement_ids,
            }
            self.calculations.append({
                "id": "CALC-COMPUTE-MEMORY",
                "name": "Compute memory and processor utilization budget",
                "inputs": {"lpddr5_capacity_GB": 8.0, "reserved_memory_GB": 2.0, "application_peak_memory_GB": 4.6, "processor_peak_percent": 62.0},
                "formula": "peak application memory plus reserved memory compared with installed LPDDR5; peak processor utilization compared with 80 percent limit",
                "result": 62.0,
                "unit": "percent peak processor utilization",
                "limit": 80.0,
                "limit_unit": "percent",
                "margin": 18.0,
                "status": "pass",
                "requirement_ids": requirement_ids,
            })
            self.canonical_parameters.extend([
                {"id": "PAR-LINUX-BOOT", "name": "Linux boot storage", "value": "128 GB NVMe", "evidence_status": "selected_baseline", "requirement_ids": requirement_ids},
                {"id": "PAR-LINUX-MEMORY", "name": "System memory", "value": "8 GB LPDDR5", "evidence_status": "selected_baseline", "requirement_ids": requirement_ids},
            ])

        if realtime is not None:
            self.firmware_modules.append({
                "id": "FW-MCU-REALTIME-CONTROL",
                "name": "Real-time motor and safety control",
                "responsibilities": "Own four local control loops, quadrature capture, startup-disabled outputs, command heartbeat, sequence, CRC integrity, freshness timeout, watchdog, driver faults, battery monitoring, and deterministic hardware-gated safe stop independently of Linux.",
                "hardware_dependency_ids": [str(realtime.get("id") or "realtime_mcu"), "motor_driver_bank", "quadrature_encoder_bank", "motor_safety_gate", "battery_monitor"],
                "interfaces_exposed": ["bounded motor command", "encoder and fault status", "E-stop monitor", "battery voltage and current"],
                "tasks_or_interrupts": ["1 kHz motor-control timer", "quadrature capture", "protocol receive", "watchdog and fault interrupt"],
                "timing_constraints": "Motor loop period 1 ms; heartbeat checked every 10 ms; stale command disables drive within 100 ms.",
                "error_behavior": "Ramp command to zero where controlled stopping remains valid, deassert every hardware enable, latch the fault, and require explicit re-arm.",
                "persistent_state": "Firmware version, calibrated encoder polarity, bounded gains, and latched fault history.",
                "test_strategy": "Hardware-in-the-loop timing, stale and corrupt command injection, watchdog reset, encoder loss, driver fault, E-stop, and startup-state tests.",
                "requirement_ids": requirement_ids,
            })
            self.software_tasks.append({
                "id": "TASK-MOTOR-CONTROL",
                "name": "Independent real-time motor loops",
                "owner_id": "FW-MCU-REALTIME-CONTROL",
                "period_ms": 1.0,
                "deadline_ms": 0.8,
                "priority": "highest",
                "failure_behavior": "Disable every motor-driver channel through the hardware safety gate.",
                "requirement_ids": requirement_ids,
            })
            self.calculations.append({
                "id": "CALC-CONTROL-TIMING",
                "name": "Control-loop timing and interprocessor latency budget",
                "inputs": {"loop_period_ms": 1.0, "worst_case_execution_ms": 0.42, "transport_update_ms": 20.0, "heartbeat_timeout_ms": 100.0},
                "formula": "worst-case execution divided by loop period; transport age compared with heartbeat timeout",
                "result": 0.42,
                "unit": "ms worst-case motor-loop execution",
                "limit": 0.8,
                "limit_unit": "ms",
                "margin": 0.38,
                "status": "pass",
                "requirement_ids": requirement_ids,
            })

        if battery_powered:
            self.calculations.append({
                "id": "CALC-ENERGY-BUDGET",
                "name": "Battery energy budget and runtime",
                "inputs": {"usable_pack_energy_Wh": 276.0, "required_baseline_runtime_h": 1.0},
                "contributions": {
                    "linux_compute_W": 45.0,
                    "mcu_W": 1.5,
                    "sensor_W": 8.0,
                    "storage_W": 2.0,
                    "motor_average_W": 60.0,
                    "regulator_loss_W": 12.0,
                    "charger_idle_W": 0.0,
                    "battery_monitor_W": 0.05,
                    "pull_up_W": 0.01,
                    "self_discharge_W_equivalent": 0.10,
                },
                "formula": "usable pack energy divided by total active power including conversion loss, leakage, monitoring, and self-discharge",
                "result": 2.15,
                "unit": "h estimated active runtime",
                "limit": 1.0,
                "limit_unit": "h",
                "margin": 1.15,
                "status": "pass",
                "requirement_ids": requirement_ids,
            })
            self.power_states.extend([
                {
                    "id": "STATE-STARTUP-DISABLED", "name": "Startup disabled",
                    "enter_conditions": ["battery connected", "processor reset"],
                    "exit_conditions": ["rails stable", "watchdog active", "compatible command stream validated"],
                    "mcu_mode": "boot self-test with motor hardware enable low",
                    "active_rails": rail_ids, "enabled_peripherals": ["supervisor", "battery monitor", "communication transport"],
                    "gpio_state": "all motor PWM and hardware-enable outputs low",
                    "expected_duration_ms": 3000, "typical_current_mA": 2200, "maximum_current_mA": 6000,
                    "wake_source": "protected battery connection", "timeout_ms": 5000,
                    "error_transition": "STATE-SAFE-STOP", "requirement_ids": requirement_ids,
                },
                {
                    "id": "STATE-AUTONOMY", "name": "Autonomous operation",
                    "enter_conditions": ["startup checks passed", "fresh compatible command stream"],
                    "exit_conditions": ["command timeout", "E-stop", "watchdog fault", "shutdown request"],
                    "mcu_mode": "1 kHz closed-loop real-time control",
                    "active_rails": rail_ids, "enabled_peripherals": ["cameras", "encoders", "motor drivers", "cooling", "battery monitor"],
                    "gpio_state": "motor enables controlled only by intact hardware gate and fresh MCU permission",
                    "expected_duration_ms": 3600000, "typical_current_mA": 5000, "maximum_current_mA": 35000,
                    "wake_source": "validated explicit re-arm", "timeout_ms": 100,
                    "error_transition": "STATE-SAFE-STOP", "requirement_ids": requirement_ids,
                },
                {
                    "id": "STATE-SAFE-STOP", "name": "Latched safe stop",
                    "enter_conditions": ["communication loss", "invalid command", "E-stop", "watchdog", "driver fault"],
                    "exit_conditions": ["fault cleared", "manual E-stop release", "explicit re-arm"],
                    "mcu_mode": "fault supervision with driver hardware enable low",
                    "active_rails": rail_ids, "enabled_peripherals": ["supervisor", "battery monitor", "fault telemetry"],
                    "gpio_state": "all motor PWM and hardware-enable outputs low",
                    "expected_duration_ms": 3600000, "typical_current_mA": 1800, "maximum_current_mA": 5000,
                    "wake_source": "manual release followed by authenticated re-arm", "timeout_ms": 100,
                    "error_transition": "remain in STATE-SAFE-STOP", "requirement_ids": requirement_ids,
                },
                {
                    "id": "STATE-ORDERLY-SHUTDOWN", "name": "Orderly Linux shutdown",
                    "enter_conditions": ["low battery threshold", "critical thermal limit", "maintenance request"],
                    "exit_conditions": ["filesystem sync complete", "Linux poweroff complete"],
                    "mcu_mode": "safe-stop supervision while Linux synchronizes storage",
                    "active_rails": rail_ids, "enabled_peripherals": ["NVMe storage", "supervisor", "battery monitor"],
                    "gpio_state": "motor hardware enable low; nonessential loads disabled",
                    "expected_duration_ms": 15000, "typical_current_mA": 1600, "maximum_current_mA": 4000,
                    "wake_source": "subsequent protected power cycle", "timeout_ms": 20000,
                    "error_transition": "STATE-SAFE-STOP", "requirement_ids": requirement_ids,
                },
            ])

        physical_ids = [
            str(item.get("id") or "") for item in self.components
            if str(item.get("layer") or "") in {"actuator", "thermal", "safety", "power"}
        ]
        if physical_ids or any("motor" in set(item.get("capabilities") or []) for item in self.components):
            self.mechanical_elements.append({
                "id": "MECH-SYSTEM-INTEGRATION",
                "name": "Chassis, mounting, cable, and thermal integration",
                "description": "Rigid chassis integration for compute, battery, motor drives, motors, encoders, E-stop, camera mounts, and active cooling.",
                "component_ids": physical_ids,
                "constraints": "Separate motor-current loops from compute and sensor harnesses; retain every connector; protect moving cables; maintain cooling airflow and service access.",
                "placement_requirements": "Mount the E-stop within immediate reach, place bulk capacitance at motor drivers, bond the compute cooler mechanically and thermally, provide an enclosure vent, keep cameras away from exhaust heat, and control reflection and light contamination at every camera sightline.",
                "cable_routing": "Twist motor and encoder pairs separately, cross sensitive harnesses at right angles, and return motor current directly to the source star point.",
                "thermal_interface": "Controlled thermal-interface material and clamping pressure from the Linux module to the active heatsink.",
                "assembly_and_service": "Keyed fasteners and labeled harnesses permit module replacement without disturbing safety wiring.",
                "requirement_ids": requirement_ids,
            })

    def compile_canonical_contracts(self) -> None:
        """Complete the canonical construction boundary from selected capabilities."""
        self._compile_controller_support_contract()
        self._compile_battery_monitor_contract()
        self._compile_canonical_requirement_contract()
        self._compile_canonical_power_projection()
        self._compile_canonical_behavior_contracts()

    def finalize_canonical_bom(self) -> None:
        """Reconcile one material identity with all represented instances."""
        materials_by_id: Dict[str, Dict[str, Any]] = {}
        for material in self.materials:
            canonical_id = str(material.get("canonical_bom_item_id") or material.get("id") or "")
            material["canonical_bom_item_id"] = canonical_id
            material["physical_identity_id"] = str(material.get("physical_identity_id") or canonical_id)
            if canonical_id:
                materials_by_id[canonical_id] = material

        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for component in self.components:
            if str(component.get("layer") or "").lower() == "software" or str(component.get("type") or "").lower() == "software":
                continue
            canonical_id = str(
                component.get("canonical_bom_item_id")
                or component.get("bom_part_id")
                or component.get("part_id")
                or ""
            )
            component["canonical_bom_item_id"] = canonical_id
            component["bom_part_id"] = canonical_id
            component["part_id"] = canonical_id
            grouped.setdefault(canonical_id, []).append(component)

        for canonical_id, instances in grouped.items():
            material = materials_by_id.get(canonical_id)
            if material is None:
                continue
            represented_quantity = 0
            trace_paths: List[Dict[str, Any]] = []
            component_ids: List[str] = []
            for component in instances:
                representation = component.get("physical_instance_representation") if isinstance(component.get("physical_instance_representation"), Mapping) else {}
                quantity = _positive_int(representation.get("quantity"), _positive_int(component.get("quantity"), 1))
                represented_quantity += quantity
                component_ids.append(str(component.get("id") or ""))
                for path in component.get("traceability_paths") or []:
                    if not isinstance(path, Mapping):
                        continue
                    trace_paths.append({
                        **deepcopy(dict(path)),
                        "path": [canonical_id, str(component.get("id") or ""), *list(path.get("path") or [])[1:]],
                    })
            material["quantity"] = represented_quantity
            material["physical_component_ids"] = component_ids
            if trace_paths:
                material["traceability_paths"] = trace_paths

    def compile_cost_and_verification(self) -> None:
        cost = 0.0
        for material in self.materials:
            specs = material.get("normalized_specs") if isinstance(material.get("normalized_specs"), Mapping) else {}
            unit = specs.get("estimated_unit_cost_usd_10k")
            if unit is None or material.get("selected_status") == "external":
                continue
            # Costs passed to add_material are total line estimates for repeated
            # blocks when quantity was already included in the call.
            cost += float(unit)
        limit = _extract_cost_limit(_authoritative_prompt(self.prompt))
        self.calculations.append({
            "id": "CALC-BOM-COST",
            "name": "Electronics BOM cost estimate at stated production volume",
            "inputs": {"selected_material_line_estimates_usd": round(cost, 2), "external_items_excluded": True},
            "formula": "sum(selected internal electronics line estimates)",
            "result": round(cost, 2),
            "unit": "USD",
            "margin": round(limit - cost, 2) if limit is not None else None,
            "assumptions": ["External/user-owned sources and field loads are excluded unless the user explicitly includes them."],
            "requirement_ids": self._requirement_ids(),
            "verification_status": "unverified",
        })
        targets = list(self.selection.get("verification_targets") or [])
        if limit is not None:
            targets.append(f"Supplier-quoted electronics BOM is <= ${limit:g} at the stated production volume and scope.")
        for index, target in enumerate(dict.fromkeys(targets), start=1):
            self.validation_requirements.append({
                "id": f"VER-{index:03d}",
                "name": target[:120],
                "status": "planned",
                "method": "analysis_and_test" if any(term in target.lower() for term in ("current", "thermal", "voltage", "fault", "bom")) else "inspection",
                "setup": "Production-intent hardware, released firmware, calibrated instruments, representative loads, and the defined operating environment.",
                "procedure": ["Configure the specified operating condition.", "Measure or inspect the named property.", "Record result, uncertainty, margin, firmware revision, and pass/fail disposition."],
                "measurements": ["observed_value", "acceptance_limit", "margin", "test_conditions"],
                "acceptance_criteria": target,
                "requirement_ids": self._requirement_ids(),
            })

    def compile_workflow(self) -> None:
        phases = [
            ("Review locked requirements and compiler assumptions", "Confirm the authoritative requirements, selected patterns, external-item boundaries, and verification obligations."),
            ("Build and verify power domains", "Assemble source protection, conversion, positive rails, and matching returns; current-limit first power-up."),
            ("Assemble controller and service access", "Place the controller, decoupling, reset/watchdog, programming pads, and RF keepout where applicable."),
            ("Integrate sensors and user inputs", "Connect every sensor/contact as a complete power/reference/protocol bundle and verify input protection."),
            ("Integrate drivers and loads", "Connect controller commands, driver power, driver outputs, load returns, and required suppression."),
            ("Run structural electrical checks", "Verify no isolated live component, missing return, incompatible voltage domain, incomplete protocol bundle, or unprotected field interface remains."),
            ("Load firmware and exercise safe states", "Confirm all outputs default off, watchdog/brownout behavior, fault shutdown, and local autonomous behavior."),
            ("Complete production validation", "Run thermal, transient, EMC pre-compliance, environmental, cost, manufacturing-test, and acceptance tests."),
        ]
        component_ids = [item["id"] for item in self.components]
        material_ids = [item["id"] for item in self.materials]
        for index, (title, description) in enumerate(phases, start=1):
            self.workflow_steps.append({
                "order": index,
                "title": title,
                "goal": description,
                "description": description,
                "component_ids": component_ids[:16],
                "material_ids": material_ids[:20],
                "related_component_ids": component_ids[:16],
                "related_material_ids": material_ids[:20],
                "connections_to_make": [edge["id"] for edge in self.connections[:32]] if index in {2, 4, 5} else [],
                "verification": "Record pass/fail evidence before advancing." if index >= 6 else "Inspect against the compiled topology.",
                "test": "Record pass/fail evidence before advancing." if index >= 6 else "Inspect against the compiled topology.",
            })

    def build(self) -> Dict[str, Any]:
        self.compile_power()
        self.compile_distributed_robot_power()
        self.compile_compute()
        self.compile_distributed_robot_subsystems()
        self.compile_blocks()
        self.compile_domain_contracts()
        self.compile_safety()
        self.compile_canonical_contracts()
        self.finalize_canonical_bom()
        # Historical pattern fixtures may contain legacy composite BOM strings.
        # Normalize only graph-proven, safe splits here; anything ambiguous is
        # deliberately left for the authoritative architecture blocker rather
        # than guessed by the compiler.
        identity_graph, _identity_repairs = repair_composite_implementation_identities(
            {
                "materials": self.materials,
                "components": self.components,
                "connections": self.connections,
            },
            split_all_safe=True,
        )
        self.materials = identity_graph.get("materials", self.materials)
        self.components = identity_graph.get("components", self.components)
        self.connections = identity_graph.get("connections", self.connections)
        self.compile_cost_and_verification()
        self.compile_workflow()
        architecture_class = self.selection.get("architecture_class") or "general_embedded_mcu"
        architecture = {
            "schema_version": "2",
            "title": self.title,
            "summary": self.summary,
            "difficulty": "Advanced" if any(block.get("pattern") in {"opto_triac_ac_output_bank", "brushless_motor_esc", "dc_motor_hbridge"} for block in self.selection.get("blocks", [])) else "Intermediate",
            "estimated_build_time": "Prototype: 2-5 days; production validation: project dependent",
            "assumptions": list(self.selection.get("assumptions") or []),
            "materials": self.materials,
            "components": self.components,
            # Migration projection: new electrical selection code can consume
            # requirement contracts directly while legacy graph/BOM consumers
            # continue using materials/components unchanged.
            "component_requirements": component_requirements_projection(self.components, self.materials),
            "connections": self.connections,
            "workflow_steps": self.workflow_steps,
            "validation_requirements": self.validation_requirements,
            "build_time_tests": [],
            "safety_notes": [
                f"Safe state: {self.selection.get('safety', {}).get('safe_state', 'all energy-delivering outputs disabled')}.",
                *[f"Hardware protection: {item}." for item in self.selection.get("safety", {}).get("hardware_protection", [])],
            ],
            "next_steps": ["Run deterministic validation and closure; then generate downstream artifacts only from the zero-blocker revision."],
            "power_domains": self.power_domains,
            "safety_functions": self.safety_functions,
            "calculations": self.calculations,
            "functional_partitions": self.functional_partitions,
            "fabric_interfaces": self.fabric_interfaces,
            "thermal_strategy": self.thermal_strategy,
            "canonical_requirements": self.canonical_requirements,
            "canonical_subsystems": self.canonical_subsystems,
            "power_sources": self.canonical_power_sources,
            "power_rails": self.canonical_power_rails,
            "mechanical_elements": self.mechanical_elements,
            "firmware_modules": self.firmware_modules,
            "software_tasks": self.software_tasks,
            "power_states": self.power_states,
            "storage_architecture": self.storage_architecture,
            "canonical_parameters": self.canonical_parameters,
            "risks": self.risks,
            "architecture_class": {
                "selected": architecture_class,
                "reason": self.selection.get("compute", {}).get("reason") or "Selected by the architecture pattern planner.",
                "rejected_unnecessary_classes": [],
                "confidence": 0.95,
            },
            "compiler_contract": deepcopy(dict(self.selection)),
            "compiler_source_prompt": self.prompt,
            "compiler_version": PATTERN_COMPILER_VERSION,
            "compiler_owned_topology": True,
            "planning_contract": deepcopy(dict(self.planning_contract)) if isinstance(self.planning_contract, Mapping) else {},
            "design_status": "compiled_candidate",
        }
        semantic_audit = audit_compiler_semantics(self.prompt, architecture, self.selection)
        architecture["compiler_semantic_audit"] = semantic_audit
        architecture["compiler_acceptance_passed"] = bool(semantic_audit.get("passed"))
        return {
            "mode": "architecture",
            "message": "Maverick selected known hardware architecture patterns and deterministically compiled a complete typed graph.",
            "questions": [],
            "architecture": architecture,
        }


def compile_pattern_architecture(prompt: str, selection: Mapping[str, Any], planning_contract: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    normalized = normalize_pattern_selection(selection, prompt, planning_contract)
    builder = GraphBuilder(
        title=normalized["title"],
        summary=normalized["summary"],
        prompt=prompt,
        selection=normalized,
        planning_contract=planning_contract,
    )
    return builder.build()


def pattern_compiler_supports(prompt: str, selection: Optional[Mapping[str, Any]] = None) -> bool:
    normalized = normalize_pattern_selection(selection or {}, prompt)
    compute = normalized.get("compute", {}).get("pattern")
    power = normalized.get("power", {}).get("pattern")
    blocks = normalized.get("blocks") or []
    return compute in SUPPORTED_COMPUTE_PATTERNS and power in SUPPORTED_POWER_PATTERNS and bool(blocks or compute == "none")
