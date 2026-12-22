from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Iterable, Mapping

from ._utils import as_dict, as_list, clean_id, text, unique_strings

# Bounded requirement vocabulary for the YC/demo path. Functional requirements
# remain supported through ``functional_capability`` so the architecture planner
# can still describe arbitrary devices without inventing untyped numeric fields.
REQUIREMENT_VOCABULARY: dict[str, dict[str, Any]] = {
    "payload_capacity": {
        "category": "performance",
        "operator": ">=",
        "unit": "lb",
        "aliases": ("payload", "payload capacity", "carry", "carrying capacity", "load capacity"),
        "legacy_fields": ("minimum_payload_lb", "payload_lb", "payload_capacity_lb", "minimum_payload_rating_lb", "payload_design_lb"),
        "verification_method": "load_test",
    },
    "operating_runtime": {
        "category": "performance",
        "operator": ">=",
        "unit": "hour",
        "aliases": ("runtime", "operating runtime", "operating time", "battery life", "operate continuously"),
        "legacy_fields": ("minimum_runtime_hours", "runtime_hours", "runtime_h", "target_runtime_hours", "minimum_operating_time_hours"),
        "verification_method": "runtime_test",
    },
    "travel_speed": {
        "category": "performance",
        "operator": "<=",
        "unit": "mph",
        "aliases": ("speed", "top speed", "maximum speed", "walking speed", "travel speed"),
        "legacy_fields": ("target_speed_mph", "maximum_speed_mph", "max_speed_mph", "top_speed_mph", "target_speed"),
        "verification_method": "speed_test",
    },
    "project_cost": {
        "category": "cost",
        "operator": "<=",
        "unit": "USD",
        "aliases": ("budget", "project cost", "cost", "price ceiling", "price"),
        "legacy_fields": ("maximum_cost_usd", "budget_usd", "max_cost_usd", "cost_limit_usd"),
        "verification_method": "costed_bom_review",
    },
    "input_voltage": {
        "category": "electrical",
        "operator": "=",
        "unit": "V",
        "aliases": ("input voltage", "supply voltage", "operating voltage", "voltage input"),
        "legacy_fields": ("input_voltage_v", "supply_voltage_v", "operating_voltage_v"),
        "verification_method": "voltage_measurement",
    },
    "power_consumption": {
        "category": "electrical",
        "operator": "<=",
        "unit": "W",
        "aliases": ("power consumption", "power draw", "power budget", "power usage"),
        "legacy_fields": ("maximum_power_w", "power_consumption_w", "power_budget_w"),
        "verification_method": "power_measurement",
    },
    "size": {
        "category": "physical",
        "operator": "<=",
        "unit": "mm",
        "aliases": ("size", "dimensions", "envelope", "footprint"),
        "legacy_fields": ("maximum_size_mm", "dimensions_mm", "envelope_mm"),
        "verification_method": "dimensional_inspection",
    },
    "mass": {
        "category": "physical",
        "operator": "<=",
        "unit": "kg",
        "aliases": ("mass", "weight", "total weight", "system mass"),
        "legacy_fields": ("maximum_mass_kg", "mass_kg", "maximum_weight_lb"),
        "verification_method": "mass_measurement",
    },
    "operating_environment": {
        "category": "environment",
        "operator": "includes",
        "unit": "none",
        "aliases": ("environment", "operating environment", "indoor", "outdoor", "dry", "wet"),
        "legacy_fields": ("environment", "operating_environment"),
        "verification_method": "environmental_test",
    },
    "sensing_range": {
        "category": "sensing",
        "operator": ">=",
        "unit": "m",
        "aliases": ("sensing range", "detection range", "measurement range", "sensor range"),
        "legacy_fields": ("minimum_sensing_range_m", "sensing_range_m", "detection_range_m"),
        "verification_method": "range_test",
    },
    "accuracy": {
        "category": "quality",
        "operator": ">=",
        "unit": "%",
        "aliases": ("accuracy", "measurement accuracy", "precision"),
        "legacy_fields": ("minimum_accuracy_percent", "accuracy_percent", "accuracy"),
        "verification_method": "accuracy_test",
    },
    "safety_behavior": {
        "category": "safety",
        "operator": "includes",
        "unit": "none",
        "aliases": ("safety behavior", "emergency stop", "e-stop", "fail safe", "safe state", "obstacle avoidance"),
        "legacy_fields": ("safety_behavior", "safety_function"),
        "verification_method": "safety_test",
    },
    "functional_capability": {
        "category": "functional",
        "operator": "supports",
        "unit": "none",
        "aliases": ("function", "capability", "feature"),
        "legacy_fields": ("function", "capability"),
        "verification_method": "functional_test",
    },
}

REQUIREMENT_SUBJECTS = tuple(REQUIREMENT_VOCABULARY)
REQUIREMENT_OPERATORS = (">=", "<=", "=", ">", "<", "includes", "supports", "prohibits")
REQUIREMENT_PRIORITIES = ("required", "preferred", "optional")
REQUIREMENT_SOURCES = ("user", "derived", "regulation", "model", "system_map", "planning_contract")

_UNIT_ALIASES = {
    "": "none",
    "none": "none",
    "unitless": "none",
    "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb",
    "kg": "kg", "kilogram": "kg", "kilograms": "kg",
    "hour": "hour", "hours": "hour", "hr": "hour", "hrs": "hour", "h": "hour",
    "minute": "minute", "minutes": "minute", "min": "minute",
    "usd": "USD", "$": "USD", "dollar": "USD", "dollars": "USD",
    "v": "V", "volt": "V", "volts": "V",
    "w": "W", "watt": "W", "watts": "W",
    "mm": "mm", "millimeter": "mm", "millimeters": "mm",
    "cm": "cm", "centimeter": "cm", "centimeters": "cm",
    "m": "m", "meter": "m", "meters": "m",
    "ft": "ft", "foot": "ft", "feet": "ft",
    "mph": "mph", "miles per hour": "mph",
    "m/s": "m/s", "meter per second": "m/s", "meters per second": "m/s",
    "km/h": "km/h", "kph": "km/h",
    "%": "%", "percent": "%", "percentage": "%",
}

_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}


def _positive_int(value: Any, default: int = 1) -> int:
    if isinstance(value, bool):
        return default
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool):
        return None
    try:
        numeric = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return int(numeric) if numeric.is_integer() else numeric


def normalize_unit(value: Any, default: str = "none") -> str:
    token = re.sub(r"\s+", " ", str(value or "").strip().lower())
    return _UNIT_ALIASES.get(token, str(value or default).strip() or default)


def normalize_operator(value: Any, default: str = "=") -> str:
    token = str(value or "").strip().lower()
    aliases = {
        "at_least": ">=", "minimum": ">=", "min": ">=", "greater_than_or_equal": ">=",
        "at_most": "<=", "maximum": "<=", "max": "<=", "less_than_or_equal": "<=",
        "equals": "=", "equal": "=", "exactly": "=",
        "contains": "includes", "include": "includes",
    }
    normalized = aliases.get(token, token or default)
    return normalized if normalized in REQUIREMENT_OPERATORS else default


def normalize_subject(value: Any, fallback_text: str = "") -> str:
    token = clean_id(value, "")
    aliases: dict[str, str] = {}
    for subject, definition in REQUIREMENT_VOCABULARY.items():
        aliases[subject] = subject
        for alias in definition["aliases"]:
            aliases[clean_id(alias, "")] = subject
        for field in definition["legacy_fields"]:
            aliases[clean_id(field, "")] = subject
    if token in aliases:
        return aliases[token]
    lowered = str(fallback_text or "").lower()
    for subject, definition in REQUIREMENT_VOCABULARY.items():
        if subject == "functional_capability":
            continue
        if any(alias in lowered for alias in definition["aliases"]):
            return subject
    return "functional_capability"


def subject_from_legacy_field(field: Any) -> str:
    token = clean_id(field, "")
    for subject, definition in REQUIREMENT_VOCABULARY.items():
        if token in {clean_id(item, "") for item in definition["legacy_fields"]}:
            return subject
    return ""


def legacy_field_for_subject(subject: Any) -> str:
    definition = REQUIREMENT_VOCABULARY.get(normalize_subject(subject), {})
    fields = tuple(definition.get("legacy_fields") or ())
    return fields[0] if fields else "value"


def legacy_fields_for_subject(subject: Any) -> tuple[str, ...]:
    definition = REQUIREMENT_VOCABULARY.get(normalize_subject(subject), {})
    return tuple(definition.get("legacy_fields") or ())


def requirement_definition(subject: Any) -> dict[str, Any]:
    return deepcopy(REQUIREMENT_VOCABULARY.get(normalize_subject(subject), REQUIREMENT_VOCABULARY["functional_capability"]))


def _extract_legacy_condition(item: Mapping[str, Any], subject: str, prose: str) -> tuple[Any, str]:
    definition = requirement_definition(subject)
    specifications = as_dict(item.get("specifications") or item.get("constraints") or item.get("values"))
    for field in definition["legacy_fields"]:
        candidate = item.get(field)
        if candidate in (None, ""):
            candidate = specifications.get(field)
        if candidate not in (None, ""):
            if isinstance(candidate, Mapping) and "value" in candidate:
                return deepcopy(candidate.get("value")), normalize_unit(candidate.get("unit"), definition["unit"])
            return deepcopy(candidate), definition["unit"]

    # One bounded compatibility parser migrates old natural-language projects.
    # Runtime patching and propagation never read values from prose after this.
    patterns = {
        "payload_capacity": r"(\d+(?:\.\d+)?)\s*(lb|lbs|pound|pounds)\b",
        "operating_runtime": r"(\d+(?:\.\d+)?)\s*(hour|hours|hr|hrs)\b",
        "travel_speed": r"(\d+(?:\.\d+)?)\s*(mph|miles per hour|m/s|km/h|kph)\b",
        "project_cost": r"(?:\$\s*|(?:usd|dollars?)\s*)([\d,]+(?:\.\d+)?)",
        "input_voltage": r"(\d+(?:\.\d+)?)\s*(v|volt|volts)\b",
        "power_consumption": r"(\d+(?:\.\d+)?)\s*(w|watt|watts)\b",
        "mass": r"(\d+(?:\.\d+)?)\s*(kg|kilograms?|lb|lbs|pounds?)\b",
        "sensing_range": r"(\d+(?:\.\d+)?)\s*(m|meters?|cm|centimeters?|ft|feet)\b",
        "accuracy": r"(\d+(?:\.\d+)?)\s*(%|percent)\b",
    }
    pattern = patterns.get(subject)
    if pattern:
        match = re.search(pattern, prose, flags=re.IGNORECASE)
        if match:
            return _number(match.group(1)), normalize_unit(match.group(2) if match.lastindex and match.lastindex >= 2 else definition["unit"], definition["unit"])
    if subject == "operating_runtime":
        lowered = prose.lower()
        for word, numeric in _NUMBER_WORDS.items():
            if re.search(rf"\b{word}[ -]?(?:hour|hours|hr|hrs)\b", lowered):
                return numeric, "hour"
    if subject == "travel_speed" and "walking speed" in prose.lower():
        return "walking_speed", definition["unit"]
    if subject == "operating_environment":
        values = [value for value in ("indoor", "outdoor", "dry", "wet", "dusty", "cleanroom") if value in prose.lower()]
        if values:
            return values, "none"
    if subject in {"safety_behavior", "functional_capability"} and prose:
        return prose.strip(), "none"
    return None, definition["unit"]


def _acceptance_criteria(value: Any, acceptance_evidence: str = "") -> dict[str, Any]:
    if isinstance(value, Mapping):
        return deepcopy(dict(value))
    values = unique_strings(value)
    if values:
        return {"evidence": values}
    if acceptance_evidence:
        return {"statement": acceptance_evidence}
    return {}


def format_requirement_description(requirement: Mapping[str, Any]) -> str:
    subject = normalize_subject(requirement.get("subject"))
    operator = normalize_operator(requirement.get("operator"), requirement_definition(subject)["operator"])
    value = requirement.get("value")
    unit = normalize_unit(requirement.get("unit"), requirement_definition(subject)["unit"])
    display = value
    if isinstance(value, list):
        display = ", ".join(str(item) for item in value)
    unit_suffix = "" if unit == "none" else f" {unit}"
    phrases = {
        "payload_capacity": f"Carry a payload of at least {display}{unit_suffix}.",
        "operating_runtime": f"Operate continuously for at least {display}{unit_suffix}.",
        "travel_speed": f"Travel with a speed condition of {operator} {display}{unit_suffix}.",
        "project_cost": f"Keep project cost {operator} {display}{unit_suffix}.",
        "input_voltage": f"Accept an input voltage of {display}{unit_suffix}.",
        "power_consumption": f"Keep power consumption {operator} {display}{unit_suffix}.",
        "size": f"Keep the system size {operator} {display}{unit_suffix}.",
        "mass": f"Keep system mass {operator} {display}{unit_suffix}.",
        "operating_environment": f"Support the following operating environment: {display}.",
        "sensing_range": f"Provide a sensing range of at least {display}{unit_suffix}.",
        "accuracy": f"Provide accuracy of at least {display}{unit_suffix}.",
        "safety_behavior": f"Provide the required safety behavior: {display}.",
    }
    return phrases.get(subject, str(requirement.get("description") or requirement.get("statement") or display or "").strip())


def requirement_specifications(requirement: Mapping[str, Any], *, include_legacy: bool = True) -> dict[str, Any]:
    normalized = normalize_requirement(requirement)
    specs = deepcopy(as_dict(normalized.get("specifications")))
    specs.update({
        "subject": normalized["subject"],
        "operator": normalized["operator"],
        "value": deepcopy(normalized.get("value")),
        "unit": normalized["unit"],
        "tolerance": deepcopy(normalized.get("tolerance")),
    })
    if include_legacy:
        legacy_field = legacy_field_for_subject(normalized["subject"])
        if legacy_field and normalized.get("value") is not None:
            specs[legacy_field] = deepcopy(normalized.get("value"))
    return specs


def normalize_requirement(item: Mapping[str, Any], index: int = 0) -> dict:
    record = deepcopy(dict(item))
    condition = as_dict(record.get("condition"))
    prose = text(record.get("description") or record.get("statement") or record.get("label") or record.get("name"))
    subject = normalize_subject(record.get("subject") or condition.get("subject"), f"{record.get('id', '')} {prose}")
    definition = requirement_definition(subject)
    value = deepcopy(record.get("value") if "value" in record else condition.get("value"))
    unit = normalize_unit(record.get("unit") or condition.get("unit"), definition["unit"])
    if value in (None, ""):
        value, unit = _extract_legacy_condition(record, subject, prose)
    numeric = _number(value)
    if numeric is not None and not isinstance(value, (list, dict)):
        value = numeric

    requirement_id = clean_id(record.get("id"), f"req_{index + 1}")
    required = record.get("required") is not False and clean_id(record.get("priority"), "required") != "optional"
    priority = clean_id(record.get("priority"), "required" if required else "optional")
    if priority not in REQUIREMENT_PRIORITIES:
        priority = "required" if required else "optional"
    source = clean_id(record.get("source"), "user")
    operator = normalize_operator(record.get("operator") or condition.get("operator"), definition["operator"])
    tolerance = deepcopy(record.get("tolerance") if "tolerance" in record else condition.get("tolerance"))
    if tolerance in (None, "") and isinstance(value, (int, float)):
        tolerance = 0
    acceptance_evidence = text(record.get("acceptance_evidence"))
    acceptance_criteria = _acceptance_criteria(record.get("acceptance_criteria") or record.get("verification"), acceptance_evidence)
    verification_method = clean_id(record.get("verification_method"), definition["verification_method"])

    record.update({
        "id": requirement_id,
        "category": clean_id(record.get("category"), definition["category"]),
        "subject": subject,
        "operator": operator,
        "value": deepcopy(value),
        "unit": unit,
        "tolerance": deepcopy(tolerance),
        "priority": priority,
        "source": source,
        "description": prose,
        "verification_method": verification_method,
        "acceptance_criteria": acceptance_criteria,
        "required": required,
        "minimum_quantity": _positive_int(record.get("minimum_quantity"), 1),
        "acceptance_evidence": acceptance_evidence or text(acceptance_criteria.get("statement")) or f"Verify with {verification_method.replace('_', ' ')}.",
        "label": text(record.get("label") or record.get("name") or prose) or requirement_id.replace("_", " ").title(),
        "statement": text(record.get("statement") or prose),
        "status": clean_id(record.get("status") or record.get("verification_status"), "unverified"),
        "parent_requirement_ids": unique_strings(record.get("parent_requirement_ids")),
        "source_artifact": clean_id(record.get("source_artifact"), "system_model"),
    })
    if not record["description"] and value is not None:
        record["description"] = format_requirement_description(record)
        record["statement"] = record["description"]
        record["label"] = record["description"]
    record["condition"] = {
        "subject": subject,
        "operator": operator,
        "value": deepcopy(value),
        "unit": unit,
        "tolerance": deepcopy(tolerance),
    }
    if value is not None:
        for legacy_field in legacy_fields_for_subject(subject):
            record[legacy_field] = deepcopy(value)
    record["specifications"] = requirement_specifications_shallow(record)
    return record


def requirement_specifications_shallow(requirement: Mapping[str, Any]) -> dict[str, Any]:
    """Project a normalized requirement without recursively normalizing it."""
    specs = deepcopy(as_dict(requirement.get("specifications")))
    subject = normalize_subject(requirement.get("subject"))
    specs.update({
        "subject": subject,
        "operator": normalize_operator(requirement.get("operator"), requirement_definition(subject)["operator"]),
        "value": deepcopy(requirement.get("value")),
        "unit": normalize_unit(requirement.get("unit"), requirement_definition(subject)["unit"]),
        "tolerance": deepcopy(requirement.get("tolerance")),
    })
    if requirement.get("value") is not None:
        for legacy_field in legacy_fields_for_subject(subject):
            specs[legacy_field] = deepcopy(requirement.get("value"))
    return specs


def requirements_from_planning_contract(planning_contract: Mapping[str, Any] | None) -> list[dict]:
    contract = as_dict(planning_contract)
    return [
        normalize_requirement({**dict(item), "source_artifact": item.get("source_artifact") or "planning_contract"}, index)
        for index, item in enumerate(as_list(contract.get("requirements")))
        if isinstance(item, Mapping)
    ]


def requirement_from_system_map_node(node: Mapping[str, Any], index: int = 0) -> dict:
    requirement_ids = unique_strings(node.get("requirement_ids"))
    requirement_id = clean_id(requirement_ids[0] if requirement_ids else node.get("id"), f"req_{index + 1}")
    specifications = deepcopy(as_dict(node.get("specifications")))
    return normalize_requirement({
        "id": requirement_id,
        "label": node.get("label"),
        "statement": node.get("summary") or node.get("label"),
        "description": node.get("summary") or node.get("label"),
        "subject": specifications.get("subject"),
        "operator": specifications.get("operator"),
        "value": specifications.get("value"),
        "unit": specifications.get("unit"),
        "tolerance": specifications.get("tolerance"),
        "source": node.get("source") or "system_map",
        "status": node.get("verification_status"),
        "specifications": specifications,
        "system_map_node": deepcopy(dict(node)),
        "source_artifact": "system_map",
    }, index)


def project_planning_contract(requirements: list[Mapping[str, Any]], base: Mapping[str, Any] | None = None) -> dict:
    contract = deepcopy(as_dict(base))
    projected: list[dict] = []
    for index, requirement in enumerate(requirements):
        item = normalize_requirement(requirement, index)
        item.pop("system_map_node", None)
        item.pop("source_artifact", None)
        # Legacy scalar aliases are generated at the projection boundary only.
        if item.get("value") is not None:
            for legacy_field in legacy_fields_for_subject(item["subject"]):
                item[legacy_field] = deepcopy(item.get("value"))
        projected.append(item)
    contract["requirements"] = projected
    contract["contract_version"] = max(2, int(contract.get("contract_version") or 0))
    return contract


def requirement_by_subject(requirements: Iterable[Mapping[str, Any]], subject: str) -> dict[str, Any] | None:
    normalized_subject = normalize_subject(subject)
    for index, item in enumerate(requirements):
        normalized = normalize_requirement(item, index)
        if normalized["subject"] == normalized_subject:
            return normalized
    return None


def requirement_condition(requirement: Mapping[str, Any]) -> dict[str, Any]:
    normalized = normalize_requirement(requirement)
    return deepcopy(normalized["condition"])


def _subject_mentions(value: str, subject: str) -> bool:
    lowered = value.lower()
    definition = requirement_definition(subject)
    return any(re.search(rf"\b{re.escape(alias)}\b", lowered) for alias in definition["aliases"])


def _extract_requested_value(value: str, subject: str, current_value: Any = None) -> tuple[Any, str]:
    definition = requirement_definition(subject)
    lowered = value.lower()
    if re.search(r"\b(?:double|twice)\b", lowered):
        numeric = _number(current_value)
        if numeric is not None:
            return numeric * 2, definition["unit"]

    unit_patterns = {
        "payload_capacity": r"(\d+(?:\.\d+)?)\s*(lb|lbs|pound|pounds|kg|kilograms?)\b",
        "operating_runtime": r"(\d+(?:\.\d+)?)\s*(hour|hours|hr|hrs|minute|minutes|min)\b",
        "travel_speed": r"(\d+(?:\.\d+)?)\s*(mph|miles per hour|m/s|km/h|kph)\b",
        "project_cost": r"(?:\$\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*(usd|dollars?))",
        "input_voltage": r"(\d+(?:\.\d+)?)\s*(v|volt|volts)\b",
        "power_consumption": r"(\d+(?:\.\d+)?)\s*(w|watt|watts)\b",
        "mass": r"(\d+(?:\.\d+)?)\s*(kg|kilograms?|lb|lbs|pounds?)\b",
        "sensing_range": r"(\d+(?:\.\d+)?)\s*(m|meters?|cm|centimeters?|ft|feet)\b",
        "accuracy": r"(\d+(?:\.\d+)?)\s*(%|percent)\b",
    }
    pattern = unit_patterns.get(subject)
    if pattern:
        matches = list(re.finditer(pattern, lowered, flags=re.IGNORECASE))
        if matches:
            match = matches[-1]
            if subject == "project_cost":
                numeric = match.group(1) or match.group(2)
                return _number(numeric), "USD"
            return _number(match.group(1)), normalize_unit(match.group(2), definition["unit"])
    if subject == "operating_runtime":
        for word, numeric in _NUMBER_WORDS.items():
            if re.search(rf"\b{word}[ -]?(?:hour|hours|hr|hrs)\b", lowered):
                return numeric, "hour"
    if subject == "operating_environment":
        environments = [item for item in ("indoor", "outdoor", "dry", "wet", "dusty", "cleanroom") if re.search(rf"\b{item}\b", lowered)]
        return environments or None, "none"
    if subject == "safety_behavior":
        behaviors = [item for item in ("emergency_stop", "fail_safe", "safe_state", "obstacle_avoidance") if item.replace("_", " ") in lowered or item in lowered]
        return behaviors or None, "none"
    return None, definition["unit"]


def parse_typed_requirement_request(user_request: str, requirements: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Parse one bounded requirement update plus explicitly preserved constraints.

    This is the only natural-language compatibility boundary for system changes.
    Downstream impact analysis and patch application consume typed conditions.
    """
    request_text = text(user_request)
    lowered = request_text.lower()
    normalized_requirements = [normalize_requirement(item, index) for index, item in enumerate(requirements)]
    by_subject = {item["subject"]: item for item in normalized_requirements}
    preserved_subjects: list[str] = []
    for subject in REQUIREMENT_SUBJECTS:
        if subject == "functional_capability" or not _subject_mentions(lowered, subject):
            continue
        aliases = requirement_definition(subject)["aliases"]
        alias_pattern = "|".join(re.escape(alias) for alias in aliases)
        preserved = bool(
            re.search(rf"\b(?:keep|keeping|preserve|preserving|maintain|maintaining)\b.{{0,45}}(?:{alias_pattern})", lowered)
            or re.search(rf"(?:{alias_pattern}).{{0,30}}\b(?:same|unchanged)\b", lowered)
            or re.search(rf"\bwithout\b.{{0,25}}\b(?:reducing|changing|losing)\b.{{0,25}}(?:{alias_pattern})", lowered)
        )
        if preserved:
            preserved_subjects.append(subject)

    action_present = bool(re.search(r"\b(?:increase|decrease|reduce|change|make|set|limit|raise|lower|extend|double|twice)\b", lowered))
    operations: list[dict[str, Any]] = []
    if action_present:
        for subject in REQUIREMENT_SUBJECTS:
            if subject in preserved_subjects or subject == "functional_capability" or not _subject_mentions(lowered, subject):
                continue
            existing = by_subject.get(subject)
            value, unit = _extract_requested_value(lowered, subject, (existing or {}).get("value"))
            if value is None:
                continue
            definition = requirement_definition(subject)
            operations.append({
                "op": "set_requirement",
                "requirement_id": text((existing or {}).get("id")) or f"req_{subject}",
                "subject": subject,
                "operator": (existing or {}).get("operator") or definition["operator"],
                "value": deepcopy(value),
                "unit": unit or (existing or {}).get("unit") or definition["unit"],
                "tolerance": deepcopy((existing or {}).get("tolerance", 0 if isinstance(value, (int, float)) else None)),
                "old_value": deepcopy((existing or {}).get("value")),
            })
            break

    preserved_constraints = []
    for subject in preserved_subjects:
        existing = by_subject.get(subject)
        if existing:
            preserved_constraints.append({
                "requirement_id": existing["id"],
                "subject": subject,
                "operator": existing["operator"],
                "value": deepcopy(existing.get("value")),
                "unit": existing["unit"],
                "tolerance": deepcopy(existing.get("tolerance")),
            })
    return {"operations": operations, "preserved_constraints": preserved_constraints}
