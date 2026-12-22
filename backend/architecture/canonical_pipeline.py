"""Canonical architecture generation, normalization, validation, and repair.

The legacy electrical graph remains a compatibility projection.  This module
owns the final completion decision and writes the validated canonical contract
back into ``architecture.system_model``.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re
from typing import Any, Callable, Mapping, MutableMapping, Sequence

from .canonical_schema import (
    ARCHITECTURE_CLASSES,
    CANONICAL_ARCHITECTURE_SCHEMA_VERSION,
    CANONICAL_COLLECTIONS,
)
from .canonical_validators import (
    issue, run_canonical_validators, validate_schema, validation_summary,
    validate_composite_implementation_identity,
)
from .implementation_identity import normalize_architecture_identity
from hardware_knowledge.adapters import component_requirements_projection


CANONICAL_REPAIR_PATCH_SCHEMA = {
    "set": {},
    "upsert": {name: [] for name in CANONICAL_COLLECTIONS},
    "remove": {name: [] for name in CANONICAL_COLLECTIONS},
}

CANONICAL_REPAIR_PATCH_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["set", "upsert", "remove"],
    "properties": {
        "set": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "schema_version", "project_id", "revision", "status",
                "architecture_class", "storage_architecture", "projection_metadata",
            ],
            "properties": {
                "schema_version": {"type": ["string", "null"]},
                "project_id": {"type": ["string", "null"]},
                "revision": {"type": ["integer", "null"]},
                "status": {"type": ["string", "null"]},
                "architecture_class": {"type": ["object", "null"]},
                "storage_architecture": {"type": ["object", "null"]},
                "projection_metadata": {"type": ["object", "null"]},
            },
        },
        "upsert": {
            "type": "object",
            "additionalProperties": False,
            "required": list(CANONICAL_COLLECTIONS),
            "properties": {name: {"type": "array", "items": {"type": "object"}} for name in CANONICAL_COLLECTIONS},
        },
        "remove": {
            "type": "object",
            "additionalProperties": False,
            "required": list(CANONICAL_COLLECTIONS),
            "properties": {name: {"type": "array", "items": {"type": "string"}} for name in CANONICAL_COLLECTIONS},
        },
    },
}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any, fallback: str = "") -> str:
    result = re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")
    return result or fallback


def _stable_id(prefix: str, value: Any, index: int) -> str:
    token = _token(value, f"{prefix}_{index + 1}")
    if token.startswith(prefix + "_"):
        return token
    return f"{prefix}_{token}"


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() else float(value)
    match = re.search(r"[-+]?\d+(?:\.\d+)?", str(value).replace(",", ""))
    if not match:
        return None
    numeric = float(match.group(0))
    return int(numeric) if numeric.is_integer() else numeric


def _dedupe_records(records: Sequence[Mapping[str, Any]]) -> list[dict]:
    output: list[dict] = []
    by_id: dict[str, int] = {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        item = deepcopy(dict(record))
        record_id = _text(item.get("id"))
        if record_id and record_id in by_id:
            output[by_id[record_id]].update(item)
        else:
            if record_id:
                by_id[record_id] = len(output)
            output.append(item)
    return output


def classify_architecture(user_prompt: str, architecture: Mapping[str, Any], existing: Mapping[str, Any] | None = None) -> dict:
    explicit = _dict(architecture.get("architecture_class") or _dict(existing).get("architecture_class"))
    selected = _token(explicit.get("selected"))
    if selected in ARCHITECTURE_CLASSES:
        return {
            "selected": selected,
            "reason": _text(explicit.get("reason")) or "Preserved from the current canonical project decision.",
            "rejected_unnecessary_classes": _list(explicit.get("rejected_unnecessary_classes")),
            "confidence": float(explicit.get("confidence") or 0.9),
        }

    text = " ".join([
        user_prompt,
        _text(architecture.get("title")),
        _text(architecture.get("summary")),
        " ".join(_text(item.get("label") or item.get("name") or item.get("type")) for item in _list(architecture.get("components")) if isinstance(item, Mapping)),
    ]).lower()
    rejected: list[dict] = []
    fpga_positive = any(term in text for term in ("hdl", "verilog", "vhdl", "signal processing fabric")) or bool(
        re.search(r"\b(?:use|requires?|include|based on|implemented with)\s+(?:an?\s+)?fpga\b", text)
    )
    fpga_prohibited = bool(re.search(r"\b(?:do not include|without|no)\b[^.]{0,80}\bfpga\b", text))
    linux_workload = any(term in text for term in ("raspberry pi", "jetson", "high-resolution vision", "machine vision", "neural inference", "opencv", "linux edge", "linux-capable", "linux gateway")) or bool(
        re.search(r"\b(?:use|requires?|include|based on|runs?)\s+(?:an?\s+)?linux\b", text)
    ) or text.strip().startswith("linux ")
    linux_prohibited = bool(re.search(r"\b(?:do not include|without|no)\b[^.]{0,80}\blinux\b", text))
    if fpga_positive and not fpga_prohibited:
        selected = "fpga_plus_processor_soc" if any(term in text for term in ("soc", "zynq", "processor plus fpga", "arm core")) else "fpga"
        reason = "The request explicitly requires programmable logic or an HDL/timing-critical data path."
    elif linux_workload and not linux_prohibited:
        selected = "linux_capable_mpu_or_sbc"
        reason = "The workload requires a Linux-capable application processor for high-level compute or vision."
    elif any(term in text for term in ("motor controller", "foc", "field-oriented", "stepper", "servo drive", "h-bridge", "three-phase")):
        selected = "motor_control_system"
        reason = "The primary function is deterministic motor control with driver, sensing, and fault handling."
    elif any(term in text for term in ("buck converter", "boost converter", "inverter", "solar charge", "mppt", "power converter", "charger controller")):
        selected = "power_electronics_controller"
        reason = "The primary function is regulated power conversion and closed-loop power control."
    elif any(term in text for term in ("robot", "rover", "drone", "mechatronic", "autonomous vehicle")):
        selected = "robotics_or_mechatronics_system"
        reason = "The design integrates sensing, computation, actuation, power, and physical structure."
    elif (
        bool(re.search(r"\bble\b", text))
        or any(term in text for term in ("bluetooth", "wifi", "wi-fi", "lora", "wireless wearable"))
    ):
        selected = "wireless_mcu"
        reason = "Wireless communication is a user requirement and can be satisfied by an embedded wireless MCU."
    elif any(term in text for term in ("six months", "6 months", "low power", "battery logger", "environmental monitor", "sensor node", "wearable")):
        selected = "ultra_low_power_mcu"
        reason = "The duty-cycled battery requirement favors an ultra-low-power MCU without an operating system."
    elif any(term in text for term in ("data acquisition", "data logger", "sensor", "measurement instrument", "adc")):
        selected = "sensor_and_data_acquisition_system"
        reason = "The primary function is sensor acquisition, local processing, and data retention."
    elif any(term in text for term in ("can", "rs-485", "rs485", "rf telemetry", "radio", "ethernet")):
        selected = "rf_or_communication_system"
        reason = "The requested product is dominated by a wired or RF communication function."
    elif any(term in text for term in ("op amp", "analog filter", "comparator", "no microcontroller", "passive")):
        selected = "passive_analog_system"
        reason = "The function can be satisfied without programmable compute."
    else:
        selected = "general_embedded_mcu"
        reason = "A general embedded MCU is the lowest-complexity programmable architecture supported by the stated requirements."

    for candidate, why in (
        ("linux_capable_mpu_or_sbc", "No OS-class workload is required."),
        ("fpga", "No fabric-level parallelism or deterministic high-rate pipeline is required."),
        ("wireless_mcu", "Wireless connectivity was not required."),
    ):
        if candidate != selected:
            rejected.append({"class": candidate, "reason": why})
    return {
        "selected": selected,
        "reason": reason,
        "rejected_unnecessary_classes": rejected,
        "confidence": 0.82,
    }


def _requirement_from_existing(item: Mapping[str, Any], index: int) -> dict:
    rid = _text(item.get("id")) or f"REQ-{index + 1:03d}"
    raw_subject = _text(item.get("subject") or item.get("parameter") or item.get("name") or "functional_capability")
    parameter = _token(item.get("parameter") or raw_subject, "functional_capability")
    category = _token(item.get("category"), "functional")
    priority = _token(item.get("priority"), "must")
    priority = {"required": "must", "preferred": "should", "optional": "could"}.get(priority, priority)
    source = _token(item.get("source"), "user")
    description = _text(item.get("description") or item.get("requirement") or item.get("acceptance_evidence"))
    acceptance = item.get("acceptance_criteria") or item.get("acceptance_evidence") or description
    if isinstance(acceptance, Mapping):
        acceptance = _text(acceptance.get("statement") or acceptance.get("evidence") or json.dumps(acceptance, sort_keys=True))
    verification = _text(item.get("verification_method")) or "test"
    return {
        **deepcopy(dict(item)),
        "id": rid,
        "category": category,
        "subject": _text(item.get("target") or item.get("device") or "system"),
        "parameter": parameter,
        "operator": _text(item.get("operator")) or "supports",
        "value": deepcopy(item.get("value") if item.get("value") is not None else description or True),
        "unit": _text(item.get("unit")) or "none",
        "tolerance": deepcopy(item.get("tolerance")),
        "priority": priority if priority in {"must", "should", "could"} else "must",
        "source": source if source in {"user", "assumption", "existing_project", "regulation", "derived"} else "derived",
        "assumption": bool(item.get("assumption")) or source in {"assumption", "derived", "model"},
        "verification_method": verification,
        "acceptance_criteria": _text(acceptance) or f"Verify {parameter.replace('_', ' ')} satisfies the specified condition.",
        "description": description,
        "implementation_ids": [str(value) for value in _list(item.get("implementation_ids"))],
        "verification_obligation_ids": [str(value) for value in _list(item.get("verification_obligation_ids") or item.get("verification_ids"))],
    }


def _derived_prompt_requirements(user_prompt: str, start_index: int = 0) -> list[dict]:
    text = user_prompt.strip()
    lower = text.lower()
    output: list[dict] = []

    def add(parameter: str, category: str, operator: str, value: Any, unit: str, criteria: str, method: str = "test", *, assumption: bool = False) -> None:
        output.append({
            "id": f"REQ-{start_index + len(output) + 1:03d}",
            "category": category,
            "subject": "system",
            "parameter": parameter,
            "operator": operator,
            "value": value,
            "unit": unit,
            "tolerance": None,
            "priority": "must",
            "source": "assumption" if assumption else "user",
            "assumption": assumption,
            "verification_method": method,
            "acceptance_criteria": criteria,
            "description": criteria,
            "implementation_ids": [],
            "verification_obligation_ids": [],
        })

    sample = re.search(r"every\s+(\d+(?:\.\d+)?)\s*(second|seconds|minute|minutes|hour|hours)", lower)
    if sample:
        value = float(sample.group(1))
        unit = sample.group(2)
        seconds = value * (60 if unit.startswith("minute") else 3600 if unit.startswith("hour") else 1)
        add("sample_period", "performance", "=", int(seconds) if seconds.is_integer() else seconds, "s", f"Measurements are acquired every {seconds:g} seconds.", "test")
    retention = re.search(r"(?:at\s+least|minimum|min\.?|stores?)\s*(\d+(?:\.\d+)?)\s*days?", lower)
    if retention and any(term in lower for term in ("store", "retention", "log", "measurement")):
        days = float(retention.group(1))
        add("local_storage_retention", "performance", ">=", int(days) if days.is_integer() else days, "day", f"Local storage retains at least {days:g} days of records.", "analysis_and_test")
    number_words = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
        "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    }
    months = re.search(
        r"(?:at\s+least|minimum|min\.?)?\s*(\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s*months?",
        lower,
    )
    if months and any(term in lower for term in ("battery", "charge", "operate", "runtime")):
        raw_months = months.group(1)
        value = float(number_words.get(raw_months, raw_months))
        add("battery_life", "performance", ">=", int(value) if value.is_integer() else value, "month", f"Calculated and measured operating duration is at least {value:g} months on one charge.", "analysis_and_test")
    mass = re.search(r"(?:under|below|less than|maximum|max\.?)\s*(\d+(?:\.\d+)?)\s*(g|gram|grams|kg|kilograms?)", lower)
    if mass:
        add("mass", "mechanical", "<=", _number(mass.group(1)), "kg" if mass.group(2).startswith("kg") else "g", f"Production-equivalent system mass does not exceed {mass.group(1)} {mass.group(2)}.", "inspection")
    cost = re.search(r"(?:under|below|less than|maximum|max\.?)\s*\$\s*(\d+(?:\.\d+)?)", lower)
    if cost:
        add("project_cost", "cost", "<=", _number(cost.group(1)), "USD", f"Selected BOM cost does not exceed ${cost.group(1)} under the defined cost scope.", "analysis")
    if "handheld" in lower:
        add("enclosure_envelope", "mechanical", "<=", [150, 85, 35], "mm", "The preliminary enclosure fits within a 150 × 85 × 35 mm handheld envelope.", "inspection", assumption=True)
        add("target_mass", "mechanical", "<=", 250, "g", "The handheld assembly target mass is no more than 250 g.", "inspection", assumption=True)
    capabilities = []
    for term, parameter in (
        ("temperature", "measure_temperature"), ("humidity", "measure_humidity"),
        ("ambient light", "measure_ambient_light"), ("display", "display_readings"),
        ("store", "store_measurements_locally"), ("logging", "store_measurements_locally"),
    ):
        if term in lower and parameter not in capabilities:
            capabilities.append(parameter)
            add(parameter, "functional", "supports", True, "none", f"The system shall {parameter.replace('_', ' ')}.", "demonstration")
    for technology in ("linux", "fpga", "cloud connectivity"):
        if re.search(rf"(?:do not include|without|no)\s+[^.]*\b{re.escape(technology)}\b", lower):
            add(f"prohibit_{_token(technology)}", "software", "prohibits", technology, "none", f"The architecture does not include {technology} unless a documented technical necessity overrides this requirement.", "inspection")
    if not output and text:
        add("functional_capability", "functional", "supports", text[:500], "none", "The completed system demonstrates the requested primary function.", "demonstration")
    return output


def normalize_requirements(user_prompt: str, architecture: Mapping[str, Any], system_model: Mapping[str, Any]) -> list[dict]:
    raw = _list(architecture.get("canonical_requirements")) or _list(system_model.get("requirements")) or _list(_dict(architecture.get("planning_contract")).get("requirements"))
    requirements = [_requirement_from_existing(item, index) for index, item in enumerate(raw) if isinstance(item, Mapping)]
    derived = _derived_prompt_requirements(user_prompt, len(requirements))
    signatures = {(_token(item.get("parameter")), str(item.get("operator")), json.dumps(item.get("value"), sort_keys=True, default=str)) for item in requirements}
    for item in derived:
        signature = (_token(item.get("parameter")), str(item.get("operator")), json.dumps(item.get("value"), sort_keys=True, default=str))
        if signature not in signatures:
            requirements.append(item)
            signatures.add(signature)
    # Stable public REQ IDs are required. Preserve already-stable IDs.
    for index, requirement in enumerate(requirements):
        if not re.match(r"^REQ[-_]\d+", _text(requirement.get("id")), flags=re.IGNORECASE):
            requirement["legacy_id"] = _text(requirement.get("id"))
            requirement["id"] = f"REQ-{index + 1:03d}"
    return requirements


def normalize_assumptions(architecture: Mapping[str, Any], system_model: Mapping[str, Any]) -> list[dict]:
    raw = _list(architecture.get("assumption_records")) or _list(system_model.get("assumption_records"))
    if not raw:
        raw = _list(architecture.get("assumptions")) or _list(system_model.get("assumptions"))
    output = []
    for index, item in enumerate(raw):
        if isinstance(item, Mapping):
            record = deepcopy(dict(item))
            selected = record.get("selected_value")
            topic = record.get("topic") or record.get("name") or f"assumption_{index + 1}"
            reason = record.get("reason") or record.get("description") or "Conservative engineering default used to complete the architecture without a question."
        else:
            record = {}
            selected = str(item)
            topic = _token(str(item)[:80], f"assumption_{index + 1}")
            reason = "Converted from the generated architecture's explicit assumption list."
        record.update({
            "id": _text(record.get("id")) or f"ASM-{index + 1:03d}",
            "topic": _token(topic, f"assumption_{index + 1}"),
            "selected_value": deepcopy(selected),
            "reason": _text(reason),
            "confidence": float(record.get("confidence") or 0.7),
            "impact_if_changed": [str(value) for value in _list(record.get("impact_if_changed"))],
        })
        output.append(record)
    return output


def _manufacturer_mpn_from_material(material: Mapping[str, Any]) -> tuple[str, str]:
    manufacturer = _text(material.get("manufacturer"))
    mpn = _text(material.get("mpn") or material.get("manufacturer_part_number"))
    if manufacturer and mpn:
        return manufacturer, mpn
    contract = material.get("component_requirement") if isinstance(material.get("component_requirement"), Mapping) else {}
    policy = _text(contract.get("selection_policy") or material.get("selection_policy")).upper().replace("-", "_").replace(" ", "_")
    if policy in {"REQUIREMENT_ONLY", "PREFERRED_WITH_FALLBACK", "PREFERRED", "REFERENCE_PREFERRED", "OPEN"}:
        # ``exact_part`` is retained for legacy display compatibility on new
        # requirement-first records. Do not recreate a synthetic MPN from that
        # label during canonical serialization.
        return manufacturer, mpn
    exact = _text(material.get("exact_part") or material.get("name"))
    match = re.match(r"^([A-Za-z][A-Za-z0-9 .&+\-]{1,40})\s+([A-Za-z0-9][A-Za-z0-9./+\-_]{2,})$", exact)
    if match and any(char.isdigit() for char in match.group(2)):
        return manufacturer or match.group(1).strip(), mpn or match.group(2).strip()
    return manufacturer, mpn


def _canonical_material_records(architecture: Mapping[str, Any], system_model: Mapping[str, Any]) -> list[dict]:
    """Collect material compatibility projections without making them authoritative.

    Saved projects have used each of ``materials``, ``bom_items``, and
    ``selected_bom``.  They all describe material identity, while component
    records remain authoritative for the number of installed physical
    instances.
    """
    records: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for collection in (
        architecture.get("materials"),
        architecture.get("bom_items"),
        architecture.get("selected_bom"),
        system_model.get("bom_items"),
    ):
        for item in _list(collection):
            if not isinstance(item, Mapping):
                continue
            record = deepcopy(dict(item))
            identity = _text(record.get("canonical_bom_item_id") or record.get("id"))
            component_id = _text(record.get("component_id"))
            signature = (identity, component_id)
            if signature != ("", "") and signature in seen:
                continue
            if signature != ("", ""):
                seen.add(signature)
            records.append(record)
    return records


def _material_signature(record: Mapping[str, Any]) -> str:
    manufacturer = _token(record.get("manufacturer"))
    mpn = _token(record.get("mpn") or record.get("manufacturer_part_number"))
    if manufacturer and mpn:
        return f"manufacturer_mpn:{manufacturer}:{mpn}"
    exact_part = _token(record.get("exact_part"))
    if exact_part:
        return f"exact_part:{exact_part}"
    return ""


def _component_physical_representation(record: Mapping[str, Any]) -> str:
    explicit = _token(record.get("physical_representation") or record.get("bom_inclusion"))
    if explicit in {"external", "external_boundary"}:
        return "external_boundary"
    if explicit in {"virtual", "software", "software_service", "firmware"}:
        return "virtual"
    if explicit in {"physical", "canonical", "canonical_bom"}:
        return "physical"

    role_tokens = {
        _token(record.get(field))
        for field in ("canonical_role", "role", "category", "kind", "type", "layer", "domain", "ownership")
        if _token(record.get(field))
    }
    if (
        record.get("is_external") is True
        or record.get("external_boundary") is True
        or record.get("user_supplied") is True
        or record.get("excluded_from_canonical_bom") is True
        or role_tokens.intersection({"external", "external_boundary", "external_interface", "user_provided", "user_supplied"})
    ):
        return "external_boundary"
    if (
        record.get("is_virtual") is True
        or record.get("virtual") is True
        or record.get("is_physical") is False
        or record.get("physical") is False
        or role_tokens.intersection({"virtual", "software", "software_service", "firmware", "firmware_module"})
    ):
        return "virtual"
    return "physical"


def _physical_instance_representation(record: Mapping[str, Any], component_id: str) -> tuple[list[str], int, str]:
    explicit_list = False
    for field in ("physical_instance_ids", "instance_ids", "physical_instances"):
        value = record.get(field)
        if not isinstance(value, list):
            continue
        explicit_list = True
        instance_ids: list[str] = []
        for index, instance in enumerate(value):
            if isinstance(instance, Mapping):
                instance_id = _text(instance.get("id") or instance.get("physical_instance_id") or instance.get("instance_id"))
            else:
                instance_id = _text(instance)
            if not instance_id:
                instance_id = f"{component_id}:{index + 1}"
            if instance_id and instance_id not in instance_ids:
                instance_ids.append(instance_id)
        if instance_ids:
            return instance_ids, len(instance_ids), f"explicit_{field}"

    single_instance_id = _text(record.get("physical_instance_id") or record.get("instance_id"))
    if single_instance_id:
        return [single_instance_id], 1, "explicit_physical_instance_id"
    declared_count = _number(record.get("physical_instance_count"))
    if declared_count is not None and declared_count > 0:
        count = max(1, int(declared_count))
        generated = [f"{component_id}:{index + 1}" for index in range(count)]
        return generated, count, "physical_instance_count"
    quantity = _number(record.get("quantity"))
    if quantity is not None and quantity > 0:
        count = max(1, int(quantity))
        generated = [f"{component_id}:{index + 1}" for index in range(count)]
        return generated, count, "component_quantity"
    if explicit_list:
        return [component_id], 1, "empty_instance_list_default"
    return [component_id], 1, "implicit_single_component_instance"


def _material_identity(material: Mapping[str, Any]) -> tuple[str, str, bool]:
    explicit = _text(material.get("canonical_bom_item_id"))
    migrated = bool(material.get("bom_identity_migrated"))
    if explicit:
        return explicit, "explicit_material_identity", migrated
    legacy = _text(material.get("id") or material.get("bom_item_id") or material.get("part_id"))
    if legacy:
        return legacy, "legacy_material_identity", True
    return "", "", False


def normalize_components(architecture: Mapping[str, Any], system_model: Mapping[str, Any]) -> list[dict]:
    material_records = _canonical_material_records(architecture, system_model)
    materials_by_reference: dict[str, dict] = {}
    materials_by_signature: dict[str, list[dict]] = {}
    for material in material_records:
        for reference in (
            material.get("canonical_bom_item_id"), material.get("id"), material.get("bom_item_id"),
            material.get("part_id"), material.get("legacy_bom_item_id"), material.get("material_id"),
        ):
            if _text(reference):
                materials_by_reference.setdefault(_text(reference), material)
        material_manufacturer, material_mpn = _manufacturer_mpn_from_material(material)
        signature_record = {
            **material,
            "manufacturer": material_manufacturer or material.get("manufacturer"),
            "mpn": material_mpn or material.get("mpn"),
            "exact_part": material.get("exact_part") or material.get("name"),
        }
        signature = _material_signature(signature_record)
        if signature:
            materials_by_signature.setdefault(signature, []).append(material)

    raw = _list(architecture.get("canonical_components")) or _list(system_model.get("components")) or _list(architecture.get("components"))
    prepared: list[dict] = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            continue
        record = deepcopy(dict(item))
        cid = _text(record.get("id")) or f"CMP-{index + 1:03d}"
        legacy_bom_item_id = _text(
            record.get("legacy_bom_item_id") or record.get("bom_item_id") or record.get("part_id")
            or record.get("bom_part_id") or record.get("material_id") or record.get("source_material_id")
            or record.get("_source_material_id")
        )
        material = {}
        for reference in (
            record.get("canonical_bom_item_id"), record.get("bom_item_id"), record.get("part_id"),
            record.get("bom_part_id"), record.get("material_id"), record.get("source_material_id"),
            record.get("_source_material_id"), record.get("legacy_bom_item_id"),
        ):
            material = materials_by_reference.get(_text(reference), {})
            if material:
                break
        manufacturer = _text(record.get("manufacturer"))
        mpn = _text(record.get("mpn") or record.get("manufacturer_part_number"))
        if not manufacturer or not mpn:
            material_manufacturer, material_mpn = _manufacturer_mpn_from_material(material)
            manufacturer = manufacturer or material_manufacturer
            mpn = mpn or material_mpn
        part_search_query = _text(record.get("part_search_query") or material.get("part_search_query"))
        if part_search_query and not _text(record.get("exact_part") or material.get("exact_part")):
            exact_part = ""
        else:
            exact_part = _text(record.get("exact_part") or material.get("exact_part") or material.get("name"))
        category = _token(record.get("category") or record.get("kind") or record.get("type"), "component")
        representation = _component_physical_representation(record)

        canonical_bom_item_id = _text(record.get("canonical_bom_item_id"))
        identity_source = "explicit_component_identity" if canonical_bom_item_id else ""
        identity_migrated = bool(record.get("bom_identity_migrated"))
        if canonical_bom_item_id and _text(record.get("bom_identity_source")):
            identity_source = _text(record.get("bom_identity_source")) or identity_source
        if not canonical_bom_item_id and material:
            canonical_bom_item_id, identity_source, identity_migrated = _material_identity(material)
            if canonical_bom_item_id and legacy_bom_item_id:
                identity_source = f"legacy_component_reference_to_{identity_source}"
                identity_migrated = True
        if not canonical_bom_item_id and legacy_bom_item_id:
            canonical_bom_item_id = legacy_bom_item_id
            identity_source = "legacy_component_reference"
            identity_migrated = True

        signature = _material_signature({
            "manufacturer": manufacturer,
            "mpn": mpn,
            "exact_part": exact_part,
        })
        record.update({
            "id": cid,
            "name": _text(record.get("name") or record.get("label") or exact_part or cid),
            "manufacturer": manufacturer,
            "mpn": mpn,
            "manufacturer_part_number": _text(record.get("manufacturer_part_number") or mpn),
            "model": _text(record.get("model") or record.get("model_number")),
            "model_number": _text(record.get("model_number") or record.get("model")),
            "part_number": _text(record.get("part_number") or mpn),
            "product": _text(record.get("product")),
            "product_name": _text(record.get("product_name")),
            "product_family": _text(record.get("product_family") or material.get("product_family")),
            "package_variant": _text(record.get("package_variant") or material.get("package_variant")),
            "orderable_variant": _text(record.get("orderable_variant") or material.get("orderable_variant")),
            "implementation_level": _text(record.get("implementation_level") or material.get("implementation_level")),
            "user_locked_identity": bool(record.get("user_locked_identity") or material.get("user_locked_identity")),
            "display_description": _text(record.get("display_description") or record.get("description") or record.get("role")),
            "exact_part": exact_part,
            "part_search_query": part_search_query,
            "normalized_identity": normalize_architecture_identity({**material, **record, "manufacturer": manufacturer, "mpn": mpn, "exact_part": exact_part, "part_search_query": part_search_query}),
            "category": category,
            "function": _text(record.get("function") or record.get("role") or record.get("selection_rationale")),
            "architecture_status": _token(record.get("architecture_status") or record.get("selection_status"), "selected"),
            "selection_reason": _text(record.get("selection_reason") or record.get("selection_rationale") or record.get("why") or record.get("role")),
            "key_ratings": deepcopy(_dict(record.get("key_ratings") or record.get("normalized_specs") or record.get("ratings"))),
            "interfaces": [str(value) for value in _list(record.get("interfaces"))],
            "lifecycle_status": _text(record.get("lifecycle_status")) or "active_or_unverified",
            "evidence_status": _text(record.get("evidence_status") or record.get("verification_status")) or "datasheet_required",
            "confidence": float(record.get("confidence") or 0.7),
            "requirement_ids": [str(value) for value in _list(record.get("requirement_ids"))],
            "source_rail_id": _text(record.get("source_rail_id") or record.get("power_rail_id")),
            "return_path": _text(record.get("return_path") or record.get("ground_net")),
            "firmware_module_ids": [str(value) for value in _list(record.get("firmware_module_ids") or record.get("software_element_ids"))],
            "legacy_bom_item_id": legacy_bom_item_id,
            "physical_representation": representation,
            "is_physical": representation != "virtual",
            "is_virtual": representation == "virtual",
            "external_boundary": representation == "external_boundary",
            "bom_inclusion": "canonical" if representation == "physical" else representation,
            "_bom_identity_candidate": canonical_bom_item_id,
            "_bom_identity_source": identity_source,
            "_bom_identity_migrated": identity_migrated,
            "_material_signature": signature,
        })
        prepared.append(record)

    identities_by_signature: dict[str, set[str]] = {}
    component_count_by_signature: dict[str, int] = {}
    for record in prepared:
        if record["physical_representation"] != "physical":
            continue
        signature = _text(record.get("_material_signature"))
        identity = _text(record.get("_bom_identity_candidate"))
        if signature:
            component_count_by_signature[signature] = component_count_by_signature.get(signature, 0) + 1
            if identity:
                identities_by_signature.setdefault(signature, set()).add(identity)

    output: list[dict] = []
    for record in prepared:
        cid = _text(record.get("id"))
        representation = _text(record.get("physical_representation"))
        signature = _text(record.pop("_material_signature", ""))
        canonical_bom_item_id = _text(record.pop("_bom_identity_candidate", ""))
        identity_source = _text(record.pop("_bom_identity_source", ""))
        identity_migrated = bool(record.pop("_bom_identity_migrated", False))

        if representation == "physical" and not canonical_bom_item_id and signature:
            matching_materials = materials_by_signature.get(signature, [])
            material_identities = {_material_identity(material)[0] for material in matching_materials}
            material_identities.discard("")
            if len(material_identities) == 1:
                canonical_bom_item_id = next(iter(material_identities))
                matching_material = next(material for material in matching_materials if _material_identity(material)[0] == canonical_bom_item_id)
                _, material_source, material_migrated = _material_identity(matching_material)
                identity_source = f"{material_source}_by_signature"
                identity_migrated = material_migrated
            elif len(identities_by_signature.get(signature, set())) == 1:
                canonical_bom_item_id = next(iter(identities_by_signature[signature]))
                identity_source = "shared_component_material_signature"
            elif component_count_by_signature.get(signature, 0) > 1:
                canonical_bom_item_id = _stable_id("bom", signature, 0)
                identity_source = "derived_shared_material_signature"
        if representation == "physical" and not canonical_bom_item_id:
            # Compatibility fallback for old projects with one component per
            # material.  It intentionally does not merge unrelated records.
            canonical_bom_item_id = cid
            identity_source = "component_identity_fallback"

        if representation == "virtual":
            instance_ids: list[str] = []
            instance_count = 0
            quantity_source = "not_physical"
        else:
            instance_ids, instance_count, quantity_source = _physical_instance_representation(record, cid)

        if representation != "physical":
            canonical_bom_item_id = ""
            identity_source = f"not_applicable_{representation}"
            identity_migrated = False

        if identity_migrated:
            identity_evidence_state = "migrated_unverified"
            identity_confidence = min(float(_number(record.get("bom_identity_confidence")) or 0.5), 0.5)
        elif identity_source in {"explicit_component_identity", "explicit_material_identity"}:
            identity_evidence_state = _text(record.get("bom_identity_evidence_state")) or "explicit"
            identity_confidence = float(_number(record.get("bom_identity_confidence")) or 1.0)
        elif representation == "physical":
            identity_evidence_state = "inferred_unverified"
            identity_confidence = min(float(_number(record.get("bom_identity_confidence")) or 0.6), 0.6)
        else:
            identity_evidence_state = "not_applicable"
            identity_confidence = 1.0

        record.update({
            "canonical_bom_item_id": canonical_bom_item_id,
            "bom_item_id": canonical_bom_item_id,
            "part_id": canonical_bom_item_id,
            "bom_identity_source": identity_source,
            "bom_identity_migrated": identity_migrated,
            "bom_identity_evidence_state": identity_evidence_state,
            "bom_identity_confidence": identity_confidence,
            "physical_instance_ids": instance_ids,
            "physical_instance_count": instance_count,
            "physical_quantity_source": quantity_source,
            "quantity": instance_count if representation != "virtual" else int(_number(record.get("quantity")) or 1),
        })
        output.append(record)
    return _dedupe_records(output)


def build_bom_items(components: Sequence[Mapping[str, Any]]) -> list[dict]:
    """Aggregate canonical material rows from physical component instances."""
    output_by_identity: dict[str, dict] = {}
    for component in components:
        if not isinstance(component, Mapping):
            continue
        cid = _text(component.get("id"))
        representation = _component_physical_representation(component)
        if not cid or representation != "physical" or _text(component.get("bom_inclusion")) not in {"", "canonical", "canonical_bom", "physical"}:
            continue
        canonical_bom_item_id = _text(component.get("canonical_bom_item_id") or component.get("bom_item_id") or component.get("part_id") or cid)
        if not canonical_bom_item_id:
            continue
        manufacturer = _text(component.get("manufacturer"))
        mpn = _text(component.get("mpn") or component.get("manufacturer_part_number"))
        exact_part = _text(component.get("exact_part")) or _text(f"{manufacturer} {mpn}")
        instance_ids, instance_count, _ = _physical_instance_representation(component, cid)
        migrated = bool(component.get("bom_identity_migrated")) or _text(component.get("bom_identity_evidence_state")) == "migrated_unverified"
        evidence_status = "migrated_unverified" if migrated else (_text(component.get("evidence_status")) or "datasheet_required")
        row = output_by_identity.get(canonical_bom_item_id)
        if row is None:
            row = {
                "id": canonical_bom_item_id,
                "canonical_bom_item_id": canonical_bom_item_id,
                "component_id": cid,
                "component_ids": [cid],
                "name": _text(component.get("name") or component.get("label") or cid),
                "category": _text(component.get("category") or component.get("kind") or "component"),
                "quantity": instance_count,
                "quantity_source": "component_physical_instances",
                "physical_instance_ids": list(instance_ids),
                "required": component.get("required") is not False,
                "manufacturer": manufacturer,
                "mpn": mpn,
                "manufacturer_part_number": _text(component.get("manufacturer_part_number") or mpn),
                "model": _text(component.get("model") or component.get("model_number")),
                "model_number": _text(component.get("model_number") or component.get("model")),
                "part_number": _text(component.get("part_number") or mpn),
                "product": _text(component.get("product")),
                "product_name": _text(component.get("product_name")),
                "product_family": _text(component.get("product_family")),
                "package_variant": _text(component.get("package_variant")),
                "orderable_variant": _text(component.get("orderable_variant")),
                "implementation_level": _text(component.get("implementation_level")),
                "user_locked_identity": bool(component.get("user_locked_identity")),
                "display_description": _text(component.get("display_description") or component.get("function")),
                "exact_part": exact_part,
                "normalized_identity": deepcopy(component.get("normalized_identity") or normalize_architecture_identity(component)),
                "why": _text(component.get("selection_reason") or component.get("function")),
                "notes": _text(component.get("notes")),
                "evidence_status": evidence_status,
                "identity_evidence_state": "migrated_unverified" if migrated else (_text(component.get("bom_identity_evidence_state")) or "unverified"),
                "bom_identity_migrated": migrated,
                "bom_identity_sources": [_text(component.get("bom_identity_source"))] if _text(component.get("bom_identity_source")) else [],
                "requirement_ids": [str(value) for value in _list(component.get("requirement_ids"))],
                # Preserve the architecture -> selection contract on the legacy
                # BOM projection. The canonical component remains authoritative
                # for functional role; this is compatibility data only.
                "selection_policy": _text(component.get("selection_policy")),
                "preferred_candidates": deepcopy(_list(component.get("preferred_candidates"))),
                "selection_constraints": deepcopy(_dict(component.get("selection_constraints"))),
                "hard_constraints": deepcopy(component.get("hard_constraints") if isinstance(component.get("hard_constraints"), (list, Mapping)) else []),
                "soft_constraints": deepcopy(component.get("soft_constraints") if isinstance(component.get("soft_constraints"), (list, Mapping)) else []),
                "required_proof": deepcopy(_list(component.get("required_proof") or component.get("proof_requirements"))),
                "proof_requirements": deepcopy(_list(component.get("proof_requirements") or component.get("required_proof"))),
                "taxonomy": _text(component.get("taxonomy") or component.get("component_class")),
                "component_class": _text(component.get("component_class") or component.get("taxonomy")),
                "component_requirement": deepcopy(_dict(component.get("component_requirement"))),
                "canonical": True,
            }
            output_by_identity[canonical_bom_item_id] = row
            continue

        if cid not in row["component_ids"]:
            row["component_ids"].append(cid)
        for instance_id in instance_ids:
            if instance_id not in row["physical_instance_ids"]:
                row["physical_instance_ids"].append(instance_id)
        row["quantity"] = len(row["physical_instance_ids"])
        for requirement_id in _list(component.get("requirement_ids")):
            requirement_id = str(requirement_id)
            if requirement_id not in row["requirement_ids"]:
                row["requirement_ids"].append(requirement_id)
        identity_source = _text(component.get("bom_identity_source"))
        if identity_source and identity_source not in row["bom_identity_sources"]:
            row["bom_identity_sources"].append(identity_source)
        row["required"] = bool(row["required"] or component.get("required") is not False)
        for field, value in (("manufacturer", manufacturer), ("mpn", mpn), ("exact_part", exact_part)):
            if not _text(row.get(field)) and _text(value):
                row[field] = value
        if migrated:
            row["bom_identity_migrated"] = True
            row["identity_evidence_state"] = "migrated_unverified"
            row["evidence_status"] = "migrated_unverified"
    return list(output_by_identity.values())


def _normalize_collection(raw: Any, prefix: str) -> list[dict]:
    output = []
    for index, item in enumerate(_list(raw)):
        if not isinstance(item, Mapping):
            continue
        record = deepcopy(dict(item))
        record["id"] = _text(record.get("id")) or f"{prefix}-{index + 1:03d}"
        output.append(record)
    return _dedupe_records(output)


def normalize_electrical_connections(architecture: Mapping[str, Any], system_model: Mapping[str, Any]) -> list[dict]:
    raw = _list(architecture.get("electrical_connections"))
    if not raw:
        raw = _list(system_model.get("electrical_connections")) or _list(architecture.get("connections")) or _list(system_model.get("interfaces"))
    output = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            continue
        source = _text(item.get("source_component_id") or item.get("from_component_id") or item.get("from") or item.get("source"))
        target = _text(item.get("destination_component_id") or item.get("to_component_id") or item.get("to") or item.get("target"))
        record = deepcopy(dict(item))
        record.update({
            "id": _text(record.get("id")) or f"CONN-{index + 1:03d}",
            "source_component_id": source,
            "source_pin": _text(record.get("source_pin") or record.get("from_pin")),
            "destination_component_id": target,
            "destination_pin": _text(record.get("destination_pin") or record.get("to_pin")),
            "net_name": _text(record.get("net_name") or record.get("label") or record.get("wire")),
            "connection_type": _token(record.get("connection_type") or record.get("classification") or record.get("wire_kind") or record.get("kind"), "signal"),
            "protocol": _token(record.get("protocol") or record.get("interface")),
            "direction": _token(record.get("direction"), "bidirectional"),
            "logic_voltage_V": deepcopy(record.get("logic_voltage_V") or record.get("nominal_voltage")),
            "pullup_component_id": _text(record.get("pullup_component_id")),
            "return_path": _text(record.get("return_path")) or ("GND" if _token(record.get("connection_type") or record.get("wire_kind")) in {"positive_power", "power"} else ""),
            "status": _token(record.get("status"), "defined"),
            "requirement_ids": [str(value) for value in _list(record.get("requirement_ids"))],
        })
        output.append(record)
    return _dedupe_records(output)


def normalize_interfaces(architecture: Mapping[str, Any], system_model: Mapping[str, Any], connections: Sequence[Mapping[str, Any]]) -> list[dict]:
    raw = _list(architecture.get("canonical_interfaces")) or _list(architecture.get("interfaces")) or _list(system_model.get("canonical_interfaces"))
    if not raw:
        # Legacy system-model migrations sometimes projected every electrical,
        # return, and mechanical edge into ``interfaces``.  A canonical
        # interface is a logical/protocol contract, not a duplicate of every
        # conductor.  Keep only records that actually identify a communication
        # or signal protocol when the explicit architecture did not provide an
        # interface collection.
        raw = [
            item for item in _list(system_model.get("interfaces"))
            if isinstance(item, Mapping)
            and _token(item.get("protocol") or item.get("bus") or item.get("interface"))
            not in {"", "power", "positive_power", "return", "ground", "mechanical", "mount", "thermal"}
        ]
    output = []
    connection_ids = {_text(item.get("id")) for item in connections if isinstance(item, Mapping) and _text(item.get("id"))}
    used_ids: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            continue
        record = deepcopy(dict(item))
        protocol = _token(record.get("protocol") or record.get("bus") or record.get("interface"))
        raw_id = _text(record.get("id")) or f"IF-{index + 1:03d}"
        # Canonical IDs are globally unique.  A legacy projection frequently
        # reused a connection ID for the corresponding interface record, which
        # made one valid graph explode into a duplicate-ID blocker per edge.
        # Namespace only the interface projection; component and connection IDs
        # remain stable for downstream wiring and revision continuity.
        interface_id = raw_id
        if interface_id in connection_ids or interface_id in used_ids:
            interface_id = f"IF-{raw_id}"
        suffix = 2
        base_id = interface_id
        while interface_id in used_ids or interface_id in connection_ids:
            interface_id = f"{base_id}-{suffix}"
            suffix += 1
        used_ids.add(interface_id)
        if interface_id != raw_id:
            record.setdefault("legacy_id", raw_id)
        record.update({
            "id": interface_id,
            "controller_component_id": _text(record.get("controller_component_id") or record.get("source_component_id") or record.get("from_component_id") or record.get("from")),
            "peripheral_component_id": _text(record.get("peripheral_component_id") or record.get("destination_component_id") or record.get("to_component_id") or record.get("to")),
            "protocol": protocol,
            "direction": _token(record.get("direction"), "bidirectional"),
            "signals": [str(value) for value in _list(record.get("signals"))],
            "logic_voltage_V": deepcopy(record.get("logic_voltage_V") or record.get("nominal_voltage")),
            "pullups": deepcopy(record.get("pullups") or record.get("pullup_component_ids")),
            "bus_speed_Hz": deepcopy(record.get("bus_speed_Hz") or record.get("data_rate") or record.get("baud_rate")),
            "device_address": deepcopy(record.get("device_address") or record.get("address")),
            "chip_select": _text(record.get("chip_select")),
            "termination": deepcopy(record.get("termination")),
            "connector": _text(record.get("connector")),
            "firmware_owner_id": _text(record.get("firmware_owner_id") or record.get("software_owner_id")),
            "initialization_order": deepcopy(record.get("initialization_order")),
            "failure_handling": _text(record.get("failure_handling")),
            "sleep_behavior": _text(record.get("sleep_behavior")),
            "requirement_ids": [str(value) for value in _list(record.get("requirement_ids"))],
        })
        if not record["signals"]:
            related = [conn for conn in connections if _token(conn.get("protocol")) == protocol and {conn.get("source_component_id"), conn.get("destination_component_id")} == {record["controller_component_id"], record["peripheral_component_id"]}]
            record["signals"] = [str(conn.get("net_name") or conn.get("source_pin") or conn.get("destination_pin")) for conn in related if _text(conn.get("net_name") or conn.get("source_pin") or conn.get("destination_pin"))]
        output.append(record)
    return _dedupe_records(output)




def _requirement_id_map(requirements: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for requirement in requirements:
        if not isinstance(requirement, Mapping):
            continue
        current = _text(requirement.get("id"))
        if not current:
            continue
        mapping[current] = current
        legacy = _text(requirement.get("legacy_id"))
        if legacy:
            mapping[legacy] = current
    return mapping


def _remap_requirement_references(record: MutableMapping[str, Any], id_map: Mapping[str, str]) -> None:
    for field in ("requirement_ids", "requirements", "source_requirement_ids"):
        if field not in record:
            continue
        record[field] = [id_map.get(str(value), str(value)) for value in _list(record.get(field))]


def _remap_model_requirement_references(model: MutableMapping[str, Any]) -> None:
    id_map = _requirement_id_map(_list(model.get("requirements")))
    if not id_map:
        return
    for collection in (
        "subsystems", "components", "power_sources", "power_rails",
        "electrical_connections", "interfaces", "mechanical_elements",
        "firmware_modules", "software_tasks", "parameters", "calculations",
        "evidence", "verification_obligations", "risks", "change_history",
        "power_states",
    ):
        for item in _list(model.get(collection)):
            if isinstance(item, MutableMapping):
                _remap_requirement_references(item, id_map)


def build_human_readable_projection(model: Mapping[str, Any]) -> dict:
    issues = [item for item in _list(model.get("validation_issues")) if isinstance(item, Mapping)]
    blocking = [item for item in issues if item.get("severity") in {"blocker", "error"}]
    return {
        "architecture_status": "Architecture complete" if not blocking else "Architecture has unresolved blockers",
        "system_summary": _text(model.get("summary")) or "Canonical architecture generated from the normalized requirements.",
        "assumptions_used": deepcopy(_list(model.get("assumptions"))),
        "requirements": deepcopy(_list(model.get("requirements"))),
        "selected_architecture_class": deepcopy(_dict(model.get("architecture_class"))),
        "subsystems": deepcopy(_list(model.get("subsystems"))),
        "exact_component_selections": deepcopy(_list(model.get("components"))),
        "power_architecture": {
            "sources": deepcopy(_list(model.get("power_sources"))),
            "rails": deepcopy(_list(model.get("power_rails"))),
            "connections": deepcopy(_list(model.get("electrical_connections"))),
        },
        "interface_map": deepcopy(_list(model.get("interfaces"))),
        "power_state_behavior": deepcopy(_list(model.get("power_states"))),
        "firmware_architecture": {
            "modules": deepcopy(_list(model.get("firmware_modules"))),
            "tasks": deepcopy(_list(model.get("software_tasks"))),
        },
        "mechanical_strategy": deepcopy(_list(model.get("mechanical_elements"))),
        "numerical_budgets": deepcopy(_list(model.get("calculations"))),
        "validation_plan": deepcopy(_list(model.get("verification_obligations"))),
        "remaining_non_blocking_risks": deepcopy(_list(model.get("risks"))),
        "unresolved_engineering_blockers": deepcopy(blocking),
    }



def render_human_readable_projection(model: Mapping[str, Any]) -> str:
    """Render architecture chat text strictly from the canonical model."""
    issues = [item for item in _list(model.get("validation_issues")) if isinstance(item, Mapping)]
    blockers = [item for item in issues if item.get("severity") in {"blocker", "error"}]
    warnings = [item for item in issues if item.get("severity") == "warning"]
    status = "Architecture complete" if not blockers else "Architecture has unresolved blockers"
    lines = [f"## {status}", "", _text(model.get("summary")) or "The request has been normalized into the canonical system model."]

    lines.extend(["", "### Assumptions used"])
    assumptions = _list(model.get("assumptions"))
    lines.extend([f"- **{_text(item.get('topic'))}:** {_text(item.get('selected_value'))} — {_text(item.get('reason'))}" for item in assumptions if isinstance(item, Mapping)] or ["- No additional assumptions were required beyond the normalized requirements."])

    lines.extend(["", "### Requirements", "| ID | Requirement | Target | Verification |", "|---|---|---|---|"])
    for item in _list(model.get("requirements")):
        if not isinstance(item, Mapping):
            continue
        target = f"{_text(item.get('operator'))} {_text(item.get('value'))} {_text(item.get('unit'))}".strip()
        lines.append(f"| {_text(item.get('id'))} | {_text(item.get('parameter')).replace('_', ' ')} | {target} | {_text(item.get('verification_method'))} |")

    architecture_class = _dict(model.get("architecture_class"))
    lines.extend(["", "### Selected architecture class", f"**{_text(architecture_class.get('selected')).replace('_', ' ')}.** {_text(architecture_class.get('reason'))}"])

    lines.extend(["", "### Subsystems"])
    subsystems = _list(model.get("subsystems"))
    lines.extend([f"- **{_text(item.get('name') or item.get('label') or item.get('id'))}:** {_text(item.get('function') or item.get('summary') or item.get('description'))}" for item in subsystems if isinstance(item, Mapping)] or ["- Subsystem responsibilities are represented by the canonical components and firmware modules below."])

    lines.extend(["", "### Exact component selections"])
    for item in _list(model.get("components")):
        if not isinstance(item, Mapping):
            continue
        part = " ".join(value for value in (_text(item.get("manufacturer")), _text(item.get("mpn"))) if value) or _text(item.get("exact_part"))
        lines.append(f"- **{_text(item.get('id'))} — {_text(item.get('name'))}:** {part}; {_text(item.get('function'))}")

    lines.extend(["", "### Power architecture"])
    for item in _list(model.get("power_rails")):
        if not isinstance(item, Mapping):
            continue
        lines.append(f"- **{_text(item.get('id'))} / {_text(item.get('name'))}:** {_text(item.get('minimum_voltage_V'))}–{_text(item.get('maximum_voltage_V'))} V, {_text(item.get('continuous_load_A'))} A continuous, {_text(item.get('peak_load_A'))} A peak, {_text(item.get('return_path'))} return; consumers: {', '.join(map(str, _list(item.get('consumers'))))}.")

    lines.extend(["", "### Interface map"])
    interfaces = _list(model.get("interfaces"))
    lines.extend([f"- **{_text(item.get('id'))}:** {_text(item.get('controller_component_id'))} ↔ {_text(item.get('peripheral_component_id'))}, {_text(item.get('protocol')).upper()}, signals {', '.join(map(str, _list(item.get('signals'))))}, owner {_text(item.get('firmware_owner_id'))}." for item in interfaces if isinstance(item, Mapping)] or ["- No programmable communication interface is required."])

    lines.extend(["", "### Power-state behavior"])
    states = _list(model.get("power_states"))
    lines.extend([f"- **{_text(item.get('name') or item.get('id'))}:** {_text(item.get('mcu_mode'))}; active rails {', '.join(map(str, _list(item.get('active_rails'))))}; {_text(item.get('typical_current_mA'))} mA typical for {_text(item.get('expected_duration_ms'))} ms; wake {_text(item.get('wake_source'))}." for item in states if isinstance(item, Mapping)] or ["- Continuous-power architecture; no duty-cycled low-power state machine is required."])

    lines.extend(["", "### Firmware architecture"])
    modules = _list(model.get("firmware_modules"))
    lines.extend([f"- **{_text(item.get('id'))} — {_text(item.get('name'))}:** {_text(item.get('responsibilities'))}; timing: {_text(item.get('timing_constraints'))}; errors: {_text(item.get('error_behavior'))}." for item in modules if isinstance(item, Mapping)] or ["- No firmware is required for this architecture class."])

    lines.extend(["", "### Mechanical strategy"])
    mechanical = _list(model.get("mechanical_elements"))
    lines.extend([f"- **{_text(item.get('name') or item.get('id'))}:** {_text(item.get('constraints') or item.get('description'))} {_text(item.get('placement_requirements'))}" for item in mechanical if isinstance(item, Mapping)] or ["- No enclosure or mechanical integration constraint applies."])

    lines.extend(["", "### Numerical budgets"])
    calculations = _list(model.get("calculations"))
    lines.extend([f"- **{_text(item.get('id'))} — {_text(item.get('name'))}:** {_text(item.get('result'))} {_text(item.get('unit'))}; limit {_text(item.get('limit'))} {_text(item.get('limit_unit'))}; **{_text(item.get('status')).upper()}**." for item in calculations if isinstance(item, Mapping)] or ["- No numerical calculation was applicable."])

    lines.extend(["", "### Validation plan"])
    for item in _list(model.get("verification_obligations")):
        if isinstance(item, Mapping):
            lines.append(f"- **{_text(item.get('id'))} — {_text(item.get('name'))}:** {_text(item.get('method'))}; acceptance: {_text(item.get('acceptance_criteria'))}")

    lines.extend(["", "### Remaining non-blocking risks"])
    risk_lines = [f"- **{_text(item.get('name') or item.get('id'))}:** {_text(item.get('mitigation') or item.get('description'))}" for item in _list(model.get("risks")) if isinstance(item, Mapping)]
    risk_lines.extend([f"- **{_text(item.get('code'))}:** {_text(item.get('message'))}" for item in warnings])
    lines.extend(risk_lines or ["- None recorded."])

    if blockers:
        lines.extend(["", "### Unresolved engineering blockers"])
        lines.extend([f"- **{_text(item.get('code'))}:** {_text(item.get('message'))} {_text(item.get('repair_instruction'))}" for item in blockers])
    return "\n".join(lines).strip()

def _verification_from_requirements(requirements: Sequence[Mapping[str, Any]], existing: Sequence[Mapping[str, Any]]) -> list[dict]:
    output = _normalize_collection(existing, "VER")
    covered = {str(rid) for item in output for rid in _list(item.get("requirement_ids"))}
    for requirement in requirements:
        rid = _text(requirement.get("id"))
        if not rid or rid in covered:
            continue
        method = _text(requirement.get("verification_method")) or "test"
        criterion = _text(requirement.get("acceptance_criteria"))
        output.append({
            "id": f"VER-{len(output) + 1:03d}",
            "requirement_ids": [rid],
            "name": f"Verify {str(requirement.get('parameter') or rid).replace('_', ' ')}",
            "method": method,
            "setup": "Production-equivalent hardware and firmware configured for the defined operating profile.",
            "procedure": ["Configure the specified operating condition.", "Exercise or analyze the requirement using the declared method.", "Record all required measurements and evidence."],
            "measurements": [str(requirement.get("parameter") or "result"), "pass/fail margin"],
            "acceptance_criteria": criterion or "Measured or calculated result satisfies the normalized requirement.",
            "status": "planned",
            "evidence_ids": [],
        })
        covered.add(rid)
    return output


def _link_requirements(model: MutableMapping[str, Any]) -> None:
    requirements = {str(item.get("id")): item for item in _list(model.get("requirements")) if isinstance(item, MutableMapping)}
    implementation = {rid: [] for rid in requirements}
    verification = {rid: [] for rid in requirements}
    for collection in ("subsystems", "components", "interfaces", "electrical_connections", "firmware_modules", "calculations"):
        for item in _list(model.get(collection)):
            if not isinstance(item, Mapping):
                continue
            for rid in _list(item.get("requirement_ids")):
                if str(rid) in implementation:
                    implementation[str(rid)].append(str(item.get("id") or collection))
    for item in _list(model.get("verification_obligations")):
        if not isinstance(item, Mapping):
            continue
        for rid in _list(item.get("requirement_ids")):
            if str(rid) in verification:
                verification[str(rid)].append(str(item.get("id") or "verification"))
    for rid, requirement in requirements.items():
        requirement["implementation_ids"] = sorted(set(_list(requirement.get("implementation_ids")) + implementation[rid]))
        requirement["verification_obligation_ids"] = sorted(set(_list(requirement.get("verification_obligation_ids")) + verification[rid]))


def build_canonical_model(result: Mapping[str, Any], user_prompt: str = "") -> dict:
    architecture = _dict(result.get("architecture"))
    existing = _dict(architecture.get("canonical_model") or architecture.get("system_model"))
    requirements = normalize_requirements(user_prompt, architecture, existing)
    assumptions = normalize_assumptions(architecture, existing)
    components = normalize_components(architecture, existing)
    connections = normalize_electrical_connections(architecture, existing)
    interfaces = normalize_interfaces(architecture, existing, connections)
    verification = _verification_from_requirements(
        requirements,
        _list(architecture.get("verification_obligations")) or _list(existing.get("verification_obligations")) or _list(existing.get("verification_items")) or _list(architecture.get("validation_requirements")),
    )
    model = {
        **deepcopy(existing),
        "schema_version": CANONICAL_ARCHITECTURE_SCHEMA_VERSION,
        "project_id": _text(existing.get("project_id") or architecture.get("project_id") or result.get("project_id")) or "project_unassigned",
        "revision": int(_number(existing.get("revision") or architecture.get("architecture_revision") or architecture.get("revision")) or 1),
        "status": "validating",
        "title": _text(existing.get("title") or architecture.get("title")),
        "summary": _text(existing.get("summary") or architecture.get("summary")),
        "user_request": _text(user_prompt or existing.get("user_request")),
        "architecture_class": classify_architecture(user_prompt, architecture, existing),
        "requirements": requirements,
        "assumptions": assumptions,
        "subsystems": _normalize_collection(architecture.get("canonical_subsystems") or existing.get("subsystems") or architecture.get("subsystems"), "SUB"),
        "components": components,
        "bom_items": build_bom_items(components),
        "power_sources": _normalize_collection(architecture.get("power_sources") or existing.get("power_sources"), "PSRC"),
        "power_rails": _normalize_collection(architecture.get("power_rails") or existing.get("power_rails"), "RAIL"),
        "electrical_connections": connections,
        "interfaces": interfaces,
        "mechanical_elements": _normalize_collection(architecture.get("mechanical_elements") or existing.get("mechanical_elements") or architecture.get("mechanical_constraints"), "MECH"),
        "firmware_modules": _normalize_collection(architecture.get("firmware_modules") or existing.get("firmware_modules") or existing.get("software_elements"), "FW"),
        "software_tasks": _normalize_collection(architecture.get("software_tasks") or existing.get("software_tasks"), "TASK"),
        "parameters": _normalize_collection(architecture.get("canonical_parameters") or existing.get("parameters"), "PAR"),
        "calculations": _normalize_collection(architecture.get("calculations") or existing.get("calculations"), "CALC"),
        "evidence": _normalize_collection(architecture.get("evidence") or existing.get("evidence"), "EVD"),
        "verification_obligations": verification,
        "risks": _normalize_collection(architecture.get("risks") or existing.get("risks"), "RISK"),
        "validation_issues": [],
        "change_history": _normalize_collection(architecture.get("change_history") or existing.get("change_history") or existing.get("revision_history"), "CHG"),
        "power_states": _normalize_collection(architecture.get("power_states") or existing.get("power_states"), "STATE"),
        "storage_architecture": deepcopy(_dict(architecture.get("storage_architecture") or existing.get("storage_architecture"))),
        "projection_metadata": {
            **deepcopy(_dict(existing.get("projection_metadata"))),
            **deepcopy(_dict(architecture.get("projection_metadata"))),
            "source_of_truth": "canonical_system_model",
            "human_readable_projection_is_authoritative": False,
            "downstream_generation_allowed": False,
            "stale_projection_ids": [str(value) for value in _list(_dict(existing.get("projection_metadata")).get("stale_projection_ids"))],
        },
    }
    _remap_model_requirement_references(model)
    _link_requirements(model)
    return model


def deterministic_repair(model: Mapping[str, Any]) -> tuple[dict, list[dict]]:
    repaired = deepcopy(dict(model))
    repairs: list[dict] = []
    for collection in CANONICAL_COLLECTIONS:
        if not isinstance(repaired.get(collection), list):
            repaired[collection] = []
            repairs.append({"operation": "create_collection", "target": collection})
    for collection in CANONICAL_COLLECTIONS:
        normalized = []
        for index, item in enumerate(_list(repaired.get(collection))):
            if not isinstance(item, Mapping):
                continue
            record = deepcopy(dict(item))
            if not _text(record.get("id")):
                prefix = {
                    "requirements": "REQ", "assumptions": "ASM", "components": "CMP", "power_sources": "PSRC",
                    "power_rails": "RAIL", "electrical_connections": "CONN", "interfaces": "IF",
                    "mechanical_elements": "MECH", "firmware_modules": "FW", "software_tasks": "TASK",
                    "parameters": "PAR", "calculations": "CALC", "evidence": "EVD",
                    "verification_obligations": "VER", "risks": "RISK", "validation_issues": "ISSUE",
                    "change_history": "CHG", "power_states": "STATE", "subsystems": "SUB",
                }.get(collection, "OBJ")
                record["id"] = f"{prefix}-{index + 1:03d}"
                repairs.append({"operation": "assign_stable_id", "target": collection, "id": record["id"]})
            normalized.append(record)
        repaired[collection] = _dedupe_records(normalized)
    if repaired.get("status") not in {"draft", "validating", "repair_required", "complete", "infeasible"}:
        repaired["status"] = "validating"
        repairs.append({"operation": "normalize_status", "value": "validating"})
    repaired["schema_version"] = CANONICAL_ARCHITECTURE_SCHEMA_VERSION
    _remap_model_requirement_references(repaired)
    _link_requirements(repaired)
    return repaired, repairs


def apply_canonical_patch(model: Mapping[str, Any], patch: Mapping[str, Any]) -> dict:
    updated = deepcopy(dict(model))
    for key, value in _dict(patch.get("set")).items():
        if value is not None and key in {"schema_version", "project_id", "revision", "status", "architecture_class", "storage_architecture", "projection_metadata"}:
            updated[key] = deepcopy(value)
    for collection, records in _dict(patch.get("upsert")).items():
        if collection not in CANONICAL_COLLECTIONS:
            continue
        merged = _dedupe_records([*(_list(updated.get(collection))), *[item for item in _list(records) if isinstance(item, Mapping)]])
        updated[collection] = merged
    for collection, ids in _dict(patch.get("remove")).items():
        if collection not in CANONICAL_COLLECTIONS:
            continue
        remove_ids = {str(value) for value in _list(ids)}
        updated[collection] = [item for item in _list(updated.get(collection)) if not isinstance(item, Mapping) or str(item.get("id")) not in remove_ids]
    _remap_model_requirement_references(updated)
    _link_requirements(updated)
    return updated


def _compact_repair_value(value: Any, *, depth: int = 0) -> Any:
    """Bound repair-prompt payloads without hiding the affected contract.

    Production models may contain rendered projections, evidence blobs, repair
    history, and validator diagnostics nested inside otherwise small records.
    Sending those fields back to the model caused 60k-130k token repair calls.
    This serializer retains engineering fields while enforcing strict depth,
    list, mapping, and string limits.
    """
    if depth >= 4:
        if isinstance(value, Mapping):
            return {"_summary": f"{len(value)} keys omitted at depth limit"}
        if isinstance(value, list):
            return [f"{len(value)} items omitted at depth limit"]
    if isinstance(value, Mapping):
        blocked_keys = {
            "human_readable_projection", "markdown", "repair_history",
            "pipeline_stages", "validation_issues", "artifact_revision_history",
            "system_revisions", "raw_response", "source_payload", "full_prompt",
            "candidate_quality", "legacy_quality_gate_report", "evidence_blob",
        }
        output = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 36:
                output["_truncated_keys"] = max(len(value) - 36, 0)
                break
            if str(key) in blocked_keys:
                continue
            output[str(key)] = _compact_repair_value(item, depth=depth + 1)
        return output
    if isinstance(value, list):
        items = [_compact_repair_value(item, depth=depth + 1) for item in value[:12]]
        if len(value) > 12:
            items.append({"_truncated_items": len(value) - 12})
        return items
    if isinstance(value, str):
        return value if len(value) <= 700 else value[:697] + "..."
    return value


def _compact_repair_issue(item: Mapping[str, Any]) -> dict:
    return {
        "id": _text(item.get("id")),
        "code": _text(item.get("code")),
        "validator": _text(item.get("validator")),
        "severity": _text(item.get("severity")),
        "object_ids": [str(value) for value in _list(item.get("object_ids"))[:12]],
        "message": _text(item.get("message"))[:700],
        "repair_instruction": _text(item.get("repair_instruction"))[:700],
    }


def build_canonical_repair_prompt(model: Mapping[str, Any], issues: Sequence[Mapping[str, Any]], user_prompt: str) -> str:
    compact_issues = [_compact_repair_issue(item) for item in issues[:24] if isinstance(item, Mapping)]
    affected_ids = {
        str(value)
        for issue in compact_issues
        for value in _list(issue.get("object_ids"))
        if str(value)
    }
    compact: dict[str, Any] = {
        "schema_version": model.get("schema_version"),
        "project_id": model.get("project_id"),
        "revision": model.get("revision"),
        "status": model.get("status"),
        "architecture_class": _compact_repair_value(model.get("architecture_class") or {}),
        "storage_architecture": _compact_repair_value(model.get("storage_architecture") or {}),
    }
    omitted_collections = {"validation_issues", "change_history", "evidence"}
    for collection in CANONICAL_COLLECTIONS:
        if collection in omitted_collections:
            compact[collection] = []
            continue
        records = [item for item in _list(model.get(collection)) if isinstance(item, Mapping)]
        selected = []
        if affected_ids:
            for item in records:
                record_ids = {
                    str(item.get("id") or ""),
                    *[str(value) for value in _list(item.get("requirement_ids"))],
                    *[str(value) for value in _list(item.get("component_ids"))],
                }
                if record_ids & affected_ids:
                    selected.append(item)
        if not selected:
            # Keep just enough neighboring context for cross-object repairs.
            selected = records[:6]
        compact[collection] = [_compact_repair_value(item) for item in selected[:10]]

    patch_shape = {
        "set": {
            "schema_version": None,
            "project_id": None,
            "revision": None,
            "status": None,
            "architecture_class": None,
            "storage_architecture": None,
            "projection_metadata": None,
        },
        "upsert": {name: [] for name in CANONICAL_COLLECTIONS},
        "remove": {name: [] for name in CANONICAL_COLLECTIONS},
    }
    prompt = f"""
You are Maverick's canonical architecture repair engine.

Return one JSON object only with this exact typed shape. Use null for unchanged scalar fields and empty arrays for unchanged collections:
{json.dumps(patch_shape, separators=(',', ':'))}

Patch only the canonical objects needed to resolve every listed blocker/error.
Do not ask questions. Choose conservative defaults and record them as assumptions.
Do not invent verified datasheet values. Unverified ratings must be marked as such.
Do not return alternatives, ranges, 'or similar', 'or equivalent', TBD, or component families.
Use exact manufacturer and MPN for architecturally important commercial parts.
Each exact_part/mpn/model may name only one physical commercial implementation; split additional required hardware into separate unresolved components/BOM items rather than concatenating identities.
Complete numerical calculations and compare them with requirement limits.
Every powered component needs a source rail, ground/return, decoupling, and defined sleep/off behavior.
Every must requirement needs implementation and verification links.
Preserve all unrelated IDs and decisions. Never mark a test passed without evidence.

Latest user request:
{str(user_prompt or '')[:4000]}

Validation issues:
{json.dumps(compact_issues, ensure_ascii=False, separators=(',', ':'))}

Relevant canonical model:
{json.dumps(compact, ensure_ascii=False, separators=(',', ':'))}
""".strip()
    # A hard character ceiling protects the Azure context window even when one
    # malformed object contains unexpected nested data. The omitted tail is
    # always non-authoritative context; issues and the patch contract appear first.
    return prompt if len(prompt) <= 52000 else prompt[:51950] + "\n...TRUNCATED_CONTEXT"



def canonicalize_legacy_gate_issues(architecture: Mapping[str, Any]) -> list[dict]:
    """Convert authoritative legacy electrical blockers into canonical issues.

    The electronic engine runs before this pipeline.  Its unresolved structural
    blockers remain completion blockers even when every new canonical validator
    passes.  They are persisted instead of being hidden by a second status gate.
    """
    output: list[dict] = []
    raw_items = [*_list(architecture.get("structural_blockers"))]
    electronic = _dict(architecture.get("electronic_validation"))
    raw_items.extend(_list(electronic.get("structural_blockers")))
    raw_items.extend(_list(electronic.get("blockers")))
    seen: set[tuple[str, str]] = set()
    for index, item in enumerate(raw_items):
        if isinstance(item, Mapping):
            code = _text(item.get("rule_id") or item.get("code") or item.get("id")) or f"LEGACY-ELECTRICAL-{index + 1:03d}"
            message = _text(item.get("message") or item.get("description") or item.get("reason")) or "The authoritative electrical design gate reported an unresolved blocker."
            object_ids = [str(value) for value in _list(item.get("object_ids") or item.get("component_ids") or item.get("related_component_ids"))]
            repair_instruction = _text(item.get("repair_instruction") or item.get("suggested_fix") or item.get("recommendation")) or "Repair the underlying electrical graph and rerun every canonical validator."
        else:
            code = f"LEGACY-ELECTRICAL-{index + 1:03d}"
            message = _text(item)
            object_ids = []
            repair_instruction = "Repair the underlying electrical graph and rerun every canonical validator."
        if not message:
            continue
        key = (code, message)
        if key in seen:
            continue
        seen.add(key)
        output.append({
            "id": f"legacy_electrical_{_token(code, str(index + 1))}",
            "code": code,
            "validator": "validate_legacy_electrical_gate",
            "severity": "blocker",
            "object_ids": object_ids,
            "message": message,
            "repair_instruction": repair_instruction,
            "status": "open",
            "details": {"source": "authoritative_legacy_electrical_gate"},
        })
    return output


def build_pipeline_stage_records(model: Mapping[str, Any], issues: Sequence[Mapping[str, Any]], repair_history: Sequence[Mapping[str, Any]]) -> list[dict]:
    blocking = [item for item in issues if item.get("severity") in {"blocker", "error"}]
    repair_attempts = [item for item in repair_history if item.get("kind") == "canonical_patch"]
    downstream_status = "complete" if not blocking else "blocked"
    return [
        {"id": "STAGE-REQ", "name": "requirement_normalization", "status": "complete", "input_contract": "user request plus existing canonical decisions", "output_contract": "typed atomic requirements with stable IDs", "error": None},
        {"id": "STAGE-CLASS", "name": "architecture_classification", "status": "complete", "input_contract": "normalized requirements and project context", "output_contract": "one selected architecture class plus rejected unnecessary classes", "error": None},
        {"id": "STAGE-ASSUME", "name": "assumption_resolution", "status": "complete", "input_contract": "missing or ambiguous requirement details", "output_contract": "explicit conservative assumption records; no user questions", "error": None},
        {"id": "STAGE-CANDIDATE", "name": "candidate_architecture_generation", "status": "complete", "input_contract": "requirements, classification, assumptions, existing decisions", "output_contract": "one structured candidate architecture", "error": None},
        {"id": "STAGE-NORMALIZE", "name": "canonical_model_normalization", "status": "complete", "input_contract": "candidate architecture or migrated project", "output_contract": f"canonical schema {CANONICAL_ARCHITECTURE_SCHEMA_VERSION}", "error": None},
        {"id": "STAGE-VALIDATE", "name": "deterministic_validation", "status": "complete", "input_contract": "normalized canonical model", "output_contract": "structured validation issues from every applicable validator", "error": None},
        {"id": "STAGE-REPAIR", "name": "automatic_repair_loop", "status": "complete" if not blocking else "repair_required", "input_contract": "blocker/error issues and affected canonical objects", "output_contract": "bounded canonical patches followed by full revalidation", "error": None if not blocking else f"{len(blocking)} blocker/error issue(s) remain after {len(repair_attempts)} model repair pass(es)"},
        {"id": "STAGE-FINAL", "name": "final_validation", "status": "complete" if not blocking else "repair_required", "input_contract": "repaired canonical model plus authoritative electrical gate", "output_contract": "completion gate and persisted validation state", "error": None if not blocking else "Completion criteria are not satisfied"},
        {"id": "STAGE-PERSIST", "name": "canonical_persistence", "status": "complete", "input_contract": "final canonical model, issues, repairs, and change history", "output_contract": "project system_model/canonical_model revision", "error": None},
        {"id": "STAGE-HUMAN", "name": "human_readable_projection", "status": "complete", "input_contract": "canonical model only", "output_contract": "architecture chat projection", "error": None},
        {"id": "STAGE-DOWNSTREAM", "name": "downstream_projection_authority", "status": downstream_status, "input_contract": "validated canonical model only", "output_contract": "BOM, schematic, firmware, CAD, virtual prototype, and test projections", "error": None if downstream_status == "complete" else "Downstream generation disabled for invalid architecture areas"},
    ]

def finalize_canonical_model(model: Mapping[str, Any], issues: Sequence[Mapping[str, Any]], repair_history: Sequence[Mapping[str, Any]]) -> dict:
    final = deepcopy(dict(model))
    summary = validation_summary(issues)
    final["validation_issues"] = [deepcopy(dict(item)) for item in issues]
    final["status"] = "complete" if summary["complete"] else "repair_required"
    final["completion_gate"] = {
        "blocker_count": summary["blocker_count"],
        "error_count": summary["error_count"],
        "warning_count": summary["warning_count"],
        "all_must_requirements_have_implementation": not any(item.get("validator") == "validate_requirement_traceability" and item.get("severity") in {"blocker", "error"} for item in issues),
        "all_must_requirements_have_verification": not any(item.get("validator") == "validate_verification_coverage" and item.get("severity") in {"blocker", "error"} for item in issues),
        "canonical_model_schema_valid": not any(item.get("validator") == "validate_schema" and item.get("severity") in {"blocker", "error"} for item in issues),
        "complete": summary["complete"],
    }
    final["repair_history"] = [deepcopy(dict(item)) for item in repair_history]
    final["pipeline_stages"] = build_pipeline_stage_records(final, issues, repair_history)
    metadata = _dict(final.get("projection_metadata"))
    metadata["downstream_generation_allowed"] = bool(summary["complete"])
    metadata["canonical_revision"] = int(final.get("revision") or 1)
    metadata["validation_status"] = final["status"]
    final["projection_metadata"] = metadata
    final["human_readable_projection"] = build_human_readable_projection(final)
    final["human_readable_projection"]["markdown"] = render_human_readable_projection(final)
    return final


def _release_projection_reference_issues(model: Mapping[str, Any]) -> list[dict]:
    """Validate only lossless canonical projection integrity.

    The production electronic gate already owns electrical, protocol, power,
    mechanical, and safety correctness.  The downstream handoff must therefore
    prove that the canonical projection is structurally well formed and still
    references the validated graph; it must not run a second, stricter design
    policy that reinterprets the same candidate and multiplies one root cause
    into dozens of projection findings.
    """
    issues = validate_schema(model)
    component_ids = {
        _text(item.get("id"))
        for item in _list(model.get("components"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    for connection in _list(model.get("electrical_connections")):
        if not isinstance(connection, Mapping):
            continue
        cid = _text(connection.get("id"))
        source = _text(connection.get("source_component_id"))
        target = _text(connection.get("destination_component_id"))
        missing = [endpoint for endpoint in (source, target) if endpoint and endpoint not in component_ids]
        if not source or not target:
            issues.append(issue(
                "validate_projection_references",
                "error",
                f"Canonical connection {cid or '<unidentified>'} lacks a complete source/destination reference.",
                object_ids=[cid] if cid else [],
                repair_instruction="Project both endpoints from the validated architecture connection.",
            ))
        elif missing:
            issues.append(issue(
                "validate_projection_references",
                "error",
                f"Canonical connection {cid} references component IDs outside the validated graph: {', '.join(missing)}.",
                object_ids=[cid, *missing],
                repair_instruction="Preserve the validated component IDs in the canonical projection.",
            ))

    for interface in _list(model.get("interfaces")):
        if not isinstance(interface, Mapping):
            continue
        iid = _text(interface.get("id"))
        controller = _text(interface.get("controller_component_id"))
        peripheral = _text(interface.get("peripheral_component_id"))
        missing = [endpoint for endpoint in (controller, peripheral) if endpoint and endpoint not in component_ids]
        if missing:
            issues.append(issue(
                "validate_projection_references",
                "error",
                f"Canonical interface {iid or '<unidentified>'} references component IDs outside the validated graph: {', '.join(missing)}.",
                object_ids=[iid, *missing] if iid else missing,
                repair_instruction="Preserve the validated endpoint IDs in the canonical interface projection.",
            ))
    return issues


def _release_quality_issues(quality_report: Mapping[str, Any] | None) -> list[dict]:
    """Translate final candidate-completeness failures into the release gate."""
    output: list[dict] = []
    report = _dict(quality_report)
    for index, failure in enumerate(_list(report.get("failures"))):
        if not isinstance(failure, Mapping):
            continue
        code = _text(failure.get("code")) or f"QUALITY.RELEASE_{index + 1}"
        message = _text(failure.get("message")) or "The final architecture is missing a required implementation artifact."
        validator = "validate_generation_quality"
        upper = code.upper()
        if "VERIFICATION" in upper or "VALIDATION" in upper or "TEST" in upper:
            validator = "validate_verification_coverage"
        elif "REQUIREMENT" in upper or "PROMPT_" in upper:
            validator = "validate_requirement_traceability"
        output.append(issue(
            validator,
            "blocker",
            message,
            code=code,
            object_ids=[str(value) for value in _list(_dict(failure.get("evidence")).get("object_ids"))],
            repair_instruction="Regenerate or repair the final model-authored architecture until the candidate-completeness gate passes.",
            details={"quality_failure": deepcopy(dict(failure))},
        ))
    return output


def run_canonical_release_handoff(
    result: Mapping[str, Any],
    *,
    user_prompt: str = "",
    quality_report: Mapping[str, Any] | None = None,
) -> tuple[dict, dict]:
    """Create the downstream schema-v7 contract without re-authoring the graph.

    This handoff is intentionally different from the standalone canonical audit
    pipeline.  Architecture generation has already passed the authoritative
    electronic gate and the final candidate-completeness gate.  Here we create
    a lossless, content-addressable projection, validate schema/reference
    integrity, and persist release metadata.  The original model-authored graph
    remains intact so mechanical, thermal, safety, and rich typed relationships
    are not discarded by an electrical-only compatibility projection.
    """
    working_result = deepcopy(dict(result))
    architecture = _dict(working_result.get("architecture"))
    model = build_canonical_model(working_result, user_prompt=user_prompt)
    model, deterministic_repairs = deterministic_repair(model)
    repair_history = [{
        "pass": 0,
        "kind": "release_projection_normalization",
        "operations": deterministic_repairs,
    }]

    # Release projection is a lossless schema/reference handoff. Candidate
    # quality is evaluated during architecture closure, before zero blockers
    # are declared. Re-introducing quality failures here creates a second
    # blocker authority and can resurrect stale pre-repair findings after the
    # authoritative graph has already reached zero blockers.
    issues = _release_projection_reference_issues(model)
    # Defense in depth: even if a caller bypasses the authoritative electronic
    # closure loop, a composite exact physical identity cannot be promoted by
    # the schema-v7 release projection.
    issues.extend(validate_composite_implementation_identity(model))
    for legacy_issue in canonicalize_legacy_gate_issues(architecture):
        issues.append(legacy_issue)

    # De-duplicate by canonical identity rather than multiplying one source
    # problem across every derived projection collection.
    deduped: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in issues:
        key = (
            _text(item.get("validator")),
            _text(item.get("code")),
            _text(item.get("message")),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(deepcopy(dict(item)))
    issues = deduped

    model = finalize_canonical_model(model, issues, repair_history)
    metadata = _dict(model.get("projection_metadata"))
    metadata.update({
        "projection_kind": "validated_release_handoff",
        "source_graph_preserved": True,
        "electronic_gate_authoritative": True,
    })
    model["projection_metadata"] = metadata

    architecture["system_model"] = deepcopy(model)
    architecture["canonical_model"] = deepcopy(model)
    architecture["architecture_class"] = deepcopy(model.get("architecture_class") or {})
    architecture["canonical_requirements"] = deepcopy(model.get("requirements") or [])
    architecture["assumption_records"] = deepcopy(model.get("assumptions") or [])
    architecture["canonical_electrical_connections"] = deepcopy(model.get("electrical_connections") or [])
    architecture["canonical_interfaces"] = deepcopy(model.get("interfaces") or [])
    architecture["canonical_bom_items"] = deepcopy(model.get("bom_items") or [])
    architecture["canonical_validation_issues"] = deepcopy(model.get("validation_issues") or [])
    architecture["canonical_completion_gate"] = deepcopy(model.get("completion_gate") or {})
    architecture["human_readable_projection"] = deepcopy(model.get("human_readable_projection") or {})
    architecture["pipeline_stages"] = deepcopy(model.get("pipeline_stages") or [])
    architecture["canonical_release_deferred"] = False
    architecture["canonical_source_graph_preserved"] = True

    canonical_blockers = [
        deepcopy(dict(item))
        for item in _list(model.get("validation_issues"))
        if isinstance(item, Mapping) and item.get("severity") in {"blocker", "error"}
    ]
    legacy_blockers = [deepcopy(dict(item)) for item in _list(architecture.get("structural_blockers")) if isinstance(item, Mapping)]
    architecture["structural_blockers"] = [*legacy_blockers, *canonical_blockers]
    complete = bool(model.get("completion_gate", {}).get("complete") and not legacy_blockers)
    architecture["buildable"] = complete
    architecture["blocked"] = not complete
    architecture["design_status"] = "architecture_complete" if complete else "architecture_has_unresolved_blockers"
    architecture["status_label"] = "Architecture complete" if complete else "Architecture has unresolved blockers"

    working_result["architecture"] = architecture
    working_result["buildable"] = complete
    working_result["design_status"] = architecture["design_status"]
    diagnostics = {
        "status": model.get("status"),
        "completion_gate": deepcopy(model.get("completion_gate") or {}),
        "repair_history": deepcopy(model.get("repair_history") or []),
        "validator_count": len(model.get("validation_issues") or []),
        "pipeline_stages": deepcopy(model.get("pipeline_stages") or []),
        "projection_kind": "validated_release_handoff",
        "source_graph_preserved": True,
    }
    return working_result, diagnostics


def run_canonical_pipeline(
    result: Mapping[str, Any],
    *,
    user_prompt: str = "",
    repair_callback: Callable[[str], Mapping[str, Any] | str] | None = None,
    max_repair_passes: int = 5,
) -> tuple[dict, dict]:
    working_result = deepcopy(dict(result))
    model = build_canonical_model(working_result, user_prompt=user_prompt)
    model, deterministic_repairs = deterministic_repair(model)
    repair_history: list[dict] = [{"pass": 0, "kind": "deterministic_normalization", "operations": deterministic_repairs}]
    issues = run_canonical_validators(model)

    for pass_index in range(1, max(0, int(max_repair_passes)) + 1):
        blocking = [item for item in issues if item.get("severity") in {"blocker", "error"}]
        if not blocking or repair_callback is None:
            break
        prompt = build_canonical_repair_prompt(model, blocking, user_prompt)
        try:
            response = repair_callback(prompt)
            if isinstance(response, str):
                from llm import parse_json_from_llm
                patch = parse_json_from_llm(response)
            else:
                patch = response
            if not isinstance(patch, Mapping):
                raise ValueError("repair response was not a JSON object")
            before_count = len(blocking)
            candidate = apply_canonical_patch(model, patch)
            candidate, normalized_repairs = deterministic_repair(candidate)
            candidate_issues = run_canonical_validators(candidate)
            after_count = sum(1 for item in candidate_issues if item.get("severity") in {"blocker", "error"})
            repair_history.append({
                "pass": pass_index,
                "kind": "canonical_patch",
                "before_blocker_error_count": before_count,
                "after_blocker_error_count": after_count,
                "patch": deepcopy(dict(patch)),
                "deterministic_followup": normalized_repairs,
                "accepted": after_count <= before_count,
            })
            if after_count <= before_count:
                model, issues = candidate, candidate_issues
            else:
                repair_history[-1]["rejected_reason"] = "Patch increased blocker/error count."
        except Exception as error:
            repair_history.append({"pass": pass_index, "kind": "canonical_patch", "accepted": False, "error": str(error)})
            break

    architecture = _dict(working_result.get("architecture"))
    legacy_gate_issues = canonicalize_legacy_gate_issues(architecture)
    issue_keys = {(item.get("validator"), item.get("code"), item.get("message")) for item in issues}
    for legacy_issue in legacy_gate_issues:
        key = (legacy_issue.get("validator"), legacy_issue.get("code"), legacy_issue.get("message"))
        if key not in issue_keys:
            issues.append(legacy_issue)
            issue_keys.add(key)
    model = finalize_canonical_model(model, issues, repair_history)
    architecture["system_model"] = deepcopy(model)
    architecture["canonical_model"] = deepcopy(model)
    architecture["architecture_class"] = deepcopy(model["architecture_class"])
    architecture["canonical_requirements"] = deepcopy(model["requirements"])
    architecture["assumption_records"] = deepcopy(model["assumptions"])
    # Every compatibility projection is now regenerated from the canonical
    # model; downstream code must never reinterpret the original prompt.
    architecture["components"] = deepcopy(model.get("components") or [])
    architecture["connections"] = deepcopy(model.get("electrical_connections") or [])
    architecture["interfaces"] = deepcopy(model.get("interfaces") or [])
    architecture["materials"] = deepcopy(model.get("bom_items") or [])
    architecture["selected_bom"] = deepcopy(model.get("bom_items") or [])
    architecture["bom_items"] = deepcopy(model.get("bom_items") or [])
    architecture["component_requirements"] = component_requirements_projection(
        architecture.get("components") or [],
        architecture.get("materials") or [],
    )
    for collection in (
        "power_sources", "power_rails", "electrical_connections", "mechanical_elements",
        "firmware_modules", "software_tasks", "calculations", "verification_obligations",
        "risks", "power_states",
    ):
        architecture[collection] = deepcopy(model[collection])
    architecture["storage_architecture"] = deepcopy(model.get("storage_architecture") or {})
    architecture["canonical_validation_issues"] = deepcopy(model["validation_issues"])
    canonical_blockers = [item for item in model["validation_issues"] if item.get("severity") in {"blocker", "error"}]
    canonical_warnings = [item for item in model["validation_issues"] if item.get("severity") == "warning"]
    # Merge with the legacy electronic engine. Both gates must be clear.
    legacy_blockers = _list(architecture.get("structural_blockers"))
    architecture["structural_blockers"] = [*legacy_blockers, *canonical_blockers]
    architecture["verification_items"] = [*_list(architecture.get("verification_items")), *canonical_warnings]
    architecture["canonical_completion_gate"] = deepcopy(model["completion_gate"])
    architecture["human_readable_projection"] = deepcopy(model.get("human_readable_projection") or {})
    architecture["pipeline_stages"] = deepcopy(model.get("pipeline_stages") or [])
    architecture["buildable"] = bool(model["completion_gate"]["complete"] and not legacy_blockers)
    architecture["design_status"] = "architecture_complete" if architecture["buildable"] else "architecture_has_unresolved_blockers"
    architecture["status_label"] = "Architecture complete" if architecture["buildable"] else "Architecture has unresolved blockers"
    architecture["blocked"] = not architecture["buildable"]
    architecture["questions"] = []
    working_result["questions"] = []
    working_result["architecture"] = architecture
    working_result["design_status"] = architecture["design_status"]
    working_result["buildable"] = architecture["buildable"]
    working_result["message"] = _text(_dict(model.get("human_readable_projection")).get("markdown"))
    diagnostics = {
        "status": model["status"],
        "completion_gate": deepcopy(model["completion_gate"]),
        "repair_history": deepcopy(model.get("repair_history") or []),
        "validator_count": len(model["validation_issues"]),
        "pipeline_stages": deepcopy(model.get("pipeline_stages") or []),
    }
    return working_result, diagnostics
