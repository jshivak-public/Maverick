"""Model-authored functional contract for architecture generation.

This module intentionally contains no product-class profiles, prompt keyword
checklists, or prebuilt architectures. The planning model decides the scope,
required functions, quantities, and relationships for each request. The
backend only validates referential integrity and whether the generated graph
covers the model-authored contract.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from typing import Any, Dict, List, Mapping, Sequence, Set, Tuple

from domain.requirements import (
    REQUIREMENT_OPERATORS,
    REQUIREMENT_PRIORITIES,
    REQUIREMENT_SOURCES,
    REQUIREMENT_SUBJECTS,
    normalize_requirement,
)


MODEL_CONTRACT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "contract_id",
        "scope_summary",
        "assumptions",
        "requirements",
        "relationships",
        "constraints",
        "verification_targets",
        "open_questions",
    ],
    "properties": {
        "contract_id": {"type": "string"},
        "scope_summary": {"type": "string"},
        "assumptions": {"type": "array", "items": {"type": "string"}},
        "requirements": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "id",
                    "category",
                    "subject",
                    "operator",
                    "value",
                    "unit",
                    "tolerance",
                    "priority",
                    "source",
                    "description",
                    "verification_method",
                    "acceptance_criteria",
                    "required",
                    "minimum_quantity",
                ],
                "properties": {
                    "id": {"type": "string"},
                    "category": {"type": "string"},
                    "subject": {"type": "string", "enum": list(REQUIREMENT_SUBJECTS)},
                    "operator": {"type": "string", "enum": list(REQUIREMENT_OPERATORS)},
                    "value": {
                        "anyOf": [
                            {"type": "number"},
                            {"type": "string"},
                            {"type": "boolean"},
                            {"type": "array", "items": {"anyOf": [{"type": "string"}, {"type": "number"}, {"type": "boolean"}]}},
                            {"type": "object"},
                            {"type": "null"},
                        ]
                    },
                    "unit": {"type": "string"},
                    "tolerance": {"anyOf": [{"type": "number"}, {"type": "object"}, {"type": "null"}]},
                    "priority": {"type": "string", "enum": list(REQUIREMENT_PRIORITIES)},
                    "source": {"type": "string", "enum": list(REQUIREMENT_SOURCES)},
                    "description": {"type": "string"},
                    "verification_method": {"type": "string"},
                    "acceptance_criteria": {"type": "object"},
                    "required": {"type": "boolean"},
                    "minimum_quantity": {"type": "integer", "minimum": 1},
                    # Deprecated compatibility field. New planning passes should
                    # express evidence structurally through verification_method
                    # and acceptance_criteria.
                    "acceptance_evidence": {"type": "string"},
                },
            },
        },
        "relationships": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "id",
                    "description",
                    "required",
                    "from_requirement_ids",
                    "to_requirement_ids",
                    "minimum_count",
                    "directional",
                    "allow_colocated",
                    "acceptance_evidence",
                ],
                "properties": {
                    "id": {"type": "string"},
                    "description": {"type": "string"},
                    "required": {"type": "boolean"},
                    "from_requirement_ids": {"type": "array", "items": {"type": "string"}},
                    "to_requirement_ids": {"type": "array", "items": {"type": "string"}},
                    "minimum_count": {"type": "integer", "minimum": 1},
                    "directional": {"type": "boolean"},
                    "allow_colocated": {"type": "boolean"},
                    "acceptance_evidence": {"type": "string"},
                },
            },
        },
        "constraints": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "description", "required"],
                "properties": {
                    "id": {"type": "string"},
                    "description": {"type": "string"},
                    "required": {"type": "boolean"},
                },
            },
        },
        "verification_targets": {"type": "array", "items": {"type": "string"}},
        "open_questions": {"type": "array", "items": {"type": "string"}},
    },
}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _clean_id(value: Any, fallback: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower())
    text = re.sub(r"^_+|_+$", "", text)
    return text or fallback


def _positive_int(value: Any, default: int = 1) -> int:
    if isinstance(value, bool):
        return default
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        match = re.search(r"\b(\d+)\b", str(value or ""))
        return max(1, int(match.group(1))) if match else default


def _string_list(value: Any) -> List[str]:
    return [str(item).strip() for item in _as_list(value) if str(item or "").strip()]


def _unwrap_model_contract_payload(raw: Any) -> Any:
    """Accept the contract directly and defensively recover known wrappers.

    Planning should return the contract at the root. Some JSON-mode models can
    still follow a stale/global final-architecture instruction and place the
    contract under ``architecture``. Unwrapping here prevents a fully usable
    contract from being discarded as an empty planning response.
    """
    if not isinstance(raw, Mapping):
        return raw

    for key in ("architecture", "contract", "model_contract"):
        candidate = raw.get(key)
        if not isinstance(candidate, Mapping):
            continue
        if "requirements" in candidate or "scope_summary" in candidate:
            return candidate

    return raw


def normalize_model_contract(raw: Any, user_prompt: str = "") -> Tuple[Dict[str, Any], List[str]]:
    """Normalize a model-authored plan and return semantic validation errors."""
    errors: List[str] = []
    raw = _unwrap_model_contract_payload(raw)
    if not isinstance(raw, Mapping):
        return {}, ["Planning response must be a JSON object."]

    requirements: List[Dict[str, Any]] = []
    requirement_ids: Set[str] = set()
    for index, item in enumerate(_as_list(raw.get("requirements"))):
        if not isinstance(item, Mapping):
            errors.append(f"requirements[{index}] must be an object.")
            continue
        normalized = normalize_requirement(item, index)
        requirement_id = normalized["id"]
        if requirement_id in requirement_ids:
            errors.append(f"Duplicate requirement id: {requirement_id}.")
            continue
        requirement_ids.add(requirement_id)
        if not normalized.get("description"):
            errors.append(f"Requirement {requirement_id} has no description.")
        if normalized.get("subject") not in REQUIREMENT_SUBJECTS:
            errors.append(f"Requirement {requirement_id} has unsupported subject {normalized.get('subject')}.")
        if normalized.get("operator") not in REQUIREMENT_OPERATORS:
            errors.append(f"Requirement {requirement_id} has unsupported operator {normalized.get('operator')}.")
        if normalized.get("value") is None:
            errors.append(f"Requirement {requirement_id} has no machine-readable value.")
        requirements.append(normalized)

    if not requirements:
        errors.append("Planning response must contain at least one functional requirement.")

    relationships: List[Dict[str, Any]] = []
    relationship_ids: Set[str] = set()
    for index, item in enumerate(_as_list(raw.get("relationships"))):
        if not isinstance(item, Mapping):
            errors.append(f"relationships[{index}] must be an object.")
            continue
        relationship_id = _clean_id(item.get("id"), f"relationship_{index + 1}")
        if relationship_id in relationship_ids:
            errors.append(f"Duplicate relationship id: {relationship_id}.")
            continue
        relationship_ids.add(relationship_id)
        from_ids = [_clean_id(value, "") for value in _string_list(item.get("from_requirement_ids"))]
        to_ids = [_clean_id(value, "") for value in _string_list(item.get("to_requirement_ids"))]
        from_ids = [value for value in dict.fromkeys(from_ids) if value]
        to_ids = [value for value in dict.fromkeys(to_ids) if value]
        unknown = sorted((set(from_ids) | set(to_ids)) - requirement_ids)
        if unknown:
            errors.append(
                f"Relationship {relationship_id} references unknown requirement ids: {', '.join(unknown)}."
            )
        if not from_ids or not to_ids:
            errors.append(
                f"Relationship {relationship_id} must name at least one source and one target requirement id."
            )
        description = str(item.get("description") or "").strip()
        acceptance = str(item.get("acceptance_evidence") or "").strip()
        if not description:
            errors.append(f"Relationship {relationship_id} has no description.")
        if not acceptance:
            errors.append(f"Relationship {relationship_id} has no acceptance_evidence.")
        relationships.append({
            "id": relationship_id,
            "description": description,
            "required": item.get("required") is not False,
            "from_requirement_ids": from_ids,
            "to_requirement_ids": to_ids,
            "minimum_count": _positive_int(item.get("minimum_count"), 1),
            "directional": item.get("directional") is not False,
            "allow_colocated": item.get("allow_colocated") is True,
            "acceptance_evidence": acceptance,
        })

    constraints: List[Dict[str, Any]] = []
    constraint_ids: Set[str] = set()
    for index, item in enumerate(_as_list(raw.get("constraints"))):
        if isinstance(item, str):
            item = {"description": item}
        if not isinstance(item, Mapping):
            errors.append(f"constraints[{index}] must be an object or string.")
            continue
        constraint_id = _clean_id(item.get("id"), f"constraint_{index + 1}")
        if constraint_id in constraint_ids:
            errors.append(f"Duplicate constraint id: {constraint_id}.")
            continue
        constraint_ids.add(constraint_id)
        description = str(item.get("description") or "").strip()
        if not description:
            errors.append(f"Constraint {constraint_id} has no description.")
        constraints.append({
            "id": constraint_id,
            "description": description,
            "required": item.get("required") is not False,
        })

    contract = {
        "contract_id": _clean_id(raw.get("contract_id"), "model_authored_contract"),
        "scope_summary": str(raw.get("scope_summary") or "").strip(),
        "assumptions": _string_list(raw.get("assumptions")),
        "requirements": requirements,
        "relationships": relationships,
        "constraints": constraints,
        "verification_targets": _string_list(raw.get("verification_targets")),
        "open_questions": _string_list(raw.get("open_questions")),
        "source_prompt": str(user_prompt or "").strip(),
        "contract_source": "llm_planning_pass",
        "contract_version": 2,
    }
    if not contract["scope_summary"]:
        errors.append("Planning response must include scope_summary.")
    return contract, list(dict.fromkeys(errors))


def contract_prompt_text(contract: Mapping[str, Any]) -> str:
    requirements = [item for item in _as_list(contract.get("requirements")) if isinstance(item, Mapping)]
    relationships = [item for item in _as_list(contract.get("relationships")) if isinstance(item, Mapping)]
    lines = [
        f"Scope selected by Maverick's planning model: {contract.get('scope_summary') or 'unspecified'}",
        "Every generated live component must include requirement_ids that map it to the plan.",
        "Every generated connection must include relationship_ids that map it to the plan.",
        "Required plan ids may not be omitted or silently replaced.",
    ]
    for item in requirements:
        value = item.get("value")
        unit = item.get("unit") or "none"
        lines.append(
            f"- requirement {item.get('id')}: {item.get('subject')} "
            f"{item.get('operator')} {value} {unit}; {item.get('description')} "
            f"(priority={item.get('priority', 'required')}, minimum quantity {item.get('minimum_quantity', 1)})"
        )
    for item in relationships:
        lines.append(
            f"- relationship {item.get('id')}: {item.get('description')} "
            f"(from={item.get('from_requirement_ids')}, to={item.get('to_requirement_ids')}, "
            f"minimum count {item.get('minimum_count', 1)}, required={item.get('required', True)}, "
            f"allow_colocated={item.get('allow_colocated', False)})"
        )
    return "\n".join(lines)



def model_contract_cache_key(
    user_prompt: str,
    request_context: Mapping[str, Any] | None = None,
    *,
    planner_version: str = "model_contract_v5_typed_requirements",
) -> str:
    payload = {
        "planner_version": planner_version,
        "model": os.getenv("AZURE_OPENAI_MODEL", ""),
        "user_prompt": str(user_prompt or "").strip(),
        "request_context": request_context or {},
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_cached_model_contract(
    cache_dir: str,
    cache_key: str,
    user_prompt: str,
) -> Dict[str, Any] | None:
    if not cache_dir or not cache_key:
        return None
    path = os.path.join(cache_dir, f"{cache_key}.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError, TypeError):
        return None
    contract, errors = normalize_model_contract(raw, user_prompt)
    return contract if not errors else None


def save_cached_model_contract(cache_dir: str, cache_key: str, contract: Mapping[str, Any]) -> None:
    if not cache_dir or not cache_key or not isinstance(contract, Mapping):
        return
    os.makedirs(cache_dir, exist_ok=True)
    target = os.path.join(cache_dir, f"{cache_key}.json")
    fd, temporary = tempfile.mkstemp(prefix="contract_", suffix=".json", dir=cache_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(dict(contract), handle, ensure_ascii=False, sort_keys=True, indent=2)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass

def _quantity(value: Any) -> int:
    return _positive_int(value, 1)


def _ids(value: Any) -> Set[str]:
    return {
        _clean_id(item, "")
        for item in _string_list(value)
        if _clean_id(item, "")
    }


_NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "twelve": 12,
    "sixteen": 16,
}


def _component_contract_text(component: Mapping[str, Any]) -> str:
    values: List[str] = []
    for key in (
        "id", "label", "name", "type", "category", "role", "description",
        "part_id", "functional_role", "electrical_role",
    ):
        values.append(str(component.get(key) or ""))
    for key in ("capabilities", "electrical_capabilities", "interfaces", "pins"):
        for item in _as_list(component.get(key)):
            if isinstance(item, Mapping):
                values.extend(str(item.get(field) or "") for field in (
                    "id", "name", "role", "signal_role", "protocol", "multiplicity",
                ))
            else:
                values.append(str(item or ""))
    return re.sub(r"[_\-]+", " ", " ".join(values).lower())


def _explicit_requirement_quantity(component: Mapping[str, Any], requirement_id: str) -> int:
    mapping = component.get("requirement_quantities")
    if isinstance(mapping, Mapping):
        return _positive_int(mapping.get(requirement_id), 0)
    return 0


def _functional_quantity_for_requirement(
    component: Mapping[str, Any],
    requirement_id: str,
    requirement: Mapping[str, Any],
) -> int:
    """Return represented functional instances, not just physical packages.

    A single physical module may implement multiple planned functions, such as
    a multi-channel driver.  Prefer explicit structured multiplicity, then use
    narrowly scoped channel/function wording already authored by the model.
    """
    base = _quantity(
        component.get("active_quantity")
        or component.get("graph_quantity")
        or component.get("quantity")
        or 1
    )
    candidates = [base]

    explicit = _explicit_requirement_quantity(component, requirement_id)
    if explicit > 0:
        candidates.append(explicit)

    for key in ("functional_quantity", "function_count", "channel_count"):
        value = component.get(key)
        if value not in (None, ""):
            candidates.append(_positive_int(value, 1))

    for interface in _as_list(component.get("typed_interfaces") or component.get("interfaces")):
        if isinstance(interface, Mapping) and interface.get("multiplicity") not in (None, ""):
            candidates.append(_positive_int(interface.get("multiplicity"), 1))

    text = _component_contract_text(component)
    requirement_text = " ".join(str(requirement.get(key) or "") for key in (
        "id", "description", "acceptance_evidence",
    )).lower()
    multiplicity_terms = (
        "channel", "output", "input", "port", "lane", "drive", "unit",
        "function", "branch", "path", "stage", "station",
    )
    # Only infer a textual multiplicity when both the requirement and the
    # component describe a repeated functional concept.
    if any(term in requirement_text for term in multiplicity_terms):
        number_pattern = r"(?:\d+|" + "|".join(_NUMBER_WORDS) + r")"
        repeated_pattern = re.compile(
            rf"\b({number_pattern})\s+(?:independent\s+|separate\s+|distinct\s+|"
            rf"controllable\s+|brushless\s+|motor\s+|propulsion\s+|power\s+)*"
            rf"(?:channels?|outputs?|inputs?|ports?|lanes?|drives?|units?|functions?|"
            rf"branches?|paths?|stages?|stations?)\b",
            flags=re.IGNORECASE,
        )
        for match in repeated_pattern.finditer(text):
            raw = match.group(1).lower()
            candidates.append(int(raw) if raw.isdigit() else _NUMBER_WORDS.get(raw, 1))

    return max(1, min(max(candidates), 128))


def _nonempty(value: Any) -> bool:
    if isinstance(value, Mapping):
        return bool(value)
    if isinstance(value, (list, tuple, set)):
        return bool(value)
    return value not in (None, "", False)


def _architecture_section(architecture: Mapping[str, Any], *paths: str) -> Any:
    """Return the first non-empty architecture-level artifact at ``paths``.

    Paths use dot notation so the evaluator remains compatible with both the
    current top-level sections and the forward-compatible ``budgets`` /
    ``analysis_artifacts`` containers accepted by model-authored candidates.
    """
    for path in paths:
        cursor: Any = architecture
        for token_name in path.split("."):
            if not isinstance(cursor, Mapping):
                cursor = None
                break
            cursor = cursor.get(token_name)
        if _nonempty(cursor):
            return cursor
    return None


def _entity_text(value: Any) -> str:
    if isinstance(value, Mapping):
        parts: List[str] = []
        for key, item in value.items():
            if key in {"evidence", "traceability_paths"}:
                continue
            parts.append(str(key))
            parts.append(_entity_text(item))
        return " ".join(parts)
    if isinstance(value, (list, tuple, set)):
        return " ".join(_entity_text(item) for item in value)
    return str(value or "")


def _has_workflow_test(architecture: Mapping[str, Any]) -> bool:
    if _nonempty(architecture.get("validation_requirements")) or _nonempty(architecture.get("build_time_tests")):
        return True
    return any(
        isinstance(step, Mapping) and _nonempty(step.get("test"))
        for step in _as_list(architecture.get("workflow_steps"))
    )


def _has_protocol_mapping(architecture: Mapping[str, Any]) -> bool:
    if _architecture_section(
        architecture,
        "communication_mapping", "data_flows", "networks",
        "analysis_artifacts.communication_mapping",
    ) is not None:
        return True
    for edge in _as_list(architecture.get("connections")):
        if not isinstance(edge, Mapping):
            continue
        text = _entity_text(edge).lower()
        if re.search(r"\b(?:uart|crsf|expresslrs|elrs|spi|i2c|can|usb|ethernet|analog video|cvbs|rf)\b", text):
            return True
    return False


def _has_mechanical_plan(architecture: Mapping[str, Any]) -> bool:
    if _architecture_section(
        architecture,
        "mechanical_integration_plan", "mechanical_constraints",
        "analysis_artifacts.mechanical_integration_plan",
    ) is not None:
        return True
    mechanical_nodes = any(
        isinstance(component, Mapping)
        and re.search(r"\b(?:mechanical|frame|chassis|mount|enclosure|propeller|wheel)\b", _component_contract_text(component))
        for component in _as_list(architecture.get("components"))
    )
    mechanical_edges = any(
        isinstance(edge, Mapping)
        and re.search(r"\b(?:mechanical|mount|attach|spatial|containment)\b", _entity_text(edge).lower())
        for edge in _as_list(architecture.get("connections"))
    )
    assembly_steps = any(
        isinstance(step, Mapping)
        and re.search(r"\b(?:mount|install|assemble|route|secure|strain relief|balance)\b", _entity_text(step).lower())
        for step in _as_list(architecture.get("workflow_steps"))
    )
    return mechanical_nodes and (mechanical_edges or assembly_steps)


def _has_firmware_configuration(architecture: Mapping[str, Any]) -> bool:
    if _architecture_section(
        architecture,
        "firmware_configuration", "software_configuration", "software_elements",
        "analysis_artifacts.firmware_configuration",
    ) is not None:
        return True
    for step in _as_list(architecture.get("workflow_steps")):
        if not isinstance(step, Mapping):
            continue
        text = _entity_text(step).lower()
        if re.search(r"\b(?:flash|firmware|betaflight|configure|configuration|resource mapping|uart mapping|receiver protocol)\b", text):
            return True
    return False


def _material_numeric_coverage(
    architecture: Mapping[str, Any],
    field_patterns: Sequence[str],
) -> Tuple[int, int]:
    required = [
        material for material in _as_list(architecture.get("materials"))
        if isinstance(material, Mapping)
        and material.get("required") is not False
        and str(material.get("selected_status") or "selected").lower() not in {"optional", "rejected", "external"}
    ]
    covered = 0
    for material in required:
        if any(material.get(field) not in (None, "") for field in field_patterns):
            covered += 1
            continue
        text = _entity_text(material)
        if any(re.search(pattern, text, re.I) for pattern in field_patterns if any(char in pattern for char in r"\b[]()?+*")):
            covered += 1
    return covered, len(required)


def _architecture_level_requirement_covered(
    architecture: Mapping[str, Any],
    requirement: Mapping[str, Any],
) -> bool:
    """Evaluate requirements whose implementation is an artifact or aggregate.

    Component ``requirement_ids`` remain authoritative for physical functions.
    This path exists because a BOM, budget, configuration, integration plan, or
    verification plan is not a component and therefore cannot honestly be
    represented by a component quantity.
    """
    text = " ".join(str(requirement.get(key) or "") for key in (
        "id", "category", "subject", "description", "verification_method",
        "acceptance_evidence",
    )).lower()
    subject = str(requirement.get("subject") or "").lower()

    if re.search(r"\b(?:complete )?system architecture\b|\barchitecture graph\b", text):
        return bool(_as_list(architecture.get("components"))) and bool(_as_list(architecture.get("connections")))
    if re.search(r"\b(?:bom|bill of materials)\b", text):
        return bool(_as_list(architecture.get("materials")))
    if re.search(r"\b(?:validation|verification) (?:tests?|test plan)\b|\bvalidation tests?\b", text):
        return _has_workflow_test(architecture)
    if re.search(r"\bfirmware (?:configuration|settings?|mapping)\b", text):
        return _has_firmware_configuration(architecture)
    if re.search(r"\bcommunication (?:mapping|map|interfaces?)\b", text):
        return _has_protocol_mapping(architecture)
    if re.search(r"\bmechanical (?:integration|layout|mounting) (?:plan|strategy)?\b", text):
        return _has_mechanical_plan(architecture)
    if re.search(r"\bpower budget\b|\benergy budget\b", text):
        return _architecture_section(
            architecture,
            "power_budget", "energy_budget", "budgets.power",
            "analysis_artifacts.power_budget",
        ) is not None
    if re.search(r"\bmass budget\b|\bweight budget\b", text):
        return _architecture_section(
            architecture,
            "mass_budget", "weight_budget", "budgets.mass",
            "analysis_artifacts.mass_budget",
        ) is not None

    if subject == "mass" or re.search(r"\b(?:weigh|mass|weight)\b.{0,40}\b(?:under|less than|maximum|max)\b", text):
        if _architecture_section(architecture, "mass_budget", "weight_budget", "budgets.mass") is not None:
            return True
        covered, total = _material_numeric_coverage(
            architecture,
            ("unit_mass_g", "mass_g", "weight_g", "total_mass_g", r"\b\d+(?:\.\d+)?\s*g\b"),
        )
        return total > 0 and covered >= max(1, int(total * 0.75))

    if subject == "project_cost" or re.search(r"\b(?:cost|budget)\b.{0,40}\b(?:under|less than|maximum|max|usd|\$)\b", text):
        if _architecture_section(architecture, "cost_budget", "bom_cost", "budgets.cost") is not None:
            return True
        covered, total = _material_numeric_coverage(
            architecture,
            ("unit_cost_usd", "cost_usd", "extended_cost_usd", r"(?:\$|usd\s*)\d+(?:\.\d+)?"),
        )
        return total > 0 and covered >= max(1, int(total * 0.75))

    # Runtime acceptance requires an energy/power calculation or an explicit
    # test obligation; merely selecting a battery is not enough.
    if subject == "operating_runtime":
        return bool(
            _architecture_section(architecture, "power_budget", "energy_budget", "budgets.power")
            and _has_workflow_test(architecture)
        )

    return False


def _iter_requirement_claim_entities(architecture: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    entities: List[Mapping[str, Any]] = []
    for key in (
        "materials", "connections", "workflow_steps", "validation_requirements",
        "build_time_tests", "decisions", "verification_obligations",
        "mechanical_constraints", "data_flows", "networks", "software_elements",
    ):
        entities.extend(item for item in _as_list(architecture.get(key)) if isinstance(item, Mapping))
    system_map = architecture.get("system_map")
    if isinstance(system_map, Mapping):
        entities.extend(item for item in _as_list(system_map.get("nodes")) if isinstance(item, Mapping))
        entities.extend(item for item in _as_list(system_map.get("relationships")) if isinstance(item, Mapping))
    return entities


def evaluate_model_contract(
    architecture: Mapping[str, Any],
    contract: Mapping[str, Any] | None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Evaluate graph coverage of the model-authored contract.

    The backend does not infer what the architecture should contain. It only
    checks whether the architecture explicitly maps back to the plan that the
    planning model authored for this request.
    """
    failures: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    if not isinstance(contract, Mapping) or not contract.get("requirements"):
        # Production service fails closed before generation when planning is
        # unavailable. Keeping direct quality-gate callers neutral preserves
        # compatibility for offline fixture tests and legacy replay tools.
        return failures, {
            "contract_present": False,
            "warnings": warnings,
            "covered_requirement_ids": [],
            "covered_relationship_ids": [],
        }

    requirements = {
        str(item.get("id")): item
        for item in _as_list(contract.get("requirements"))
        if isinstance(item, Mapping) and item.get("id")
    }
    relationships = {
        str(item.get("id")): item
        for item in _as_list(contract.get("relationships"))
        if isinstance(item, Mapping) and item.get("id")
    }
    components = [item for item in _as_list(architecture.get("components")) if isinstance(item, Mapping)]
    connections = [item for item in _as_list(architecture.get("connections")) if isinstance(item, Mapping)]
    component_map = {str(item.get("id") or ""): item for item in components if item.get("id")}

    component_claims: Dict[str, Set[str]] = {}
    requirement_quantities: Dict[str, int] = {requirement_id: 0 for requirement_id in requirements}
    unknown_requirement_claims: Dict[str, List[str]] = {}
    for component in components:
        component_id = str(component.get("id") or "")
        claims = _ids(component.get("requirement_ids"))
        component_claims[component_id] = claims
        for claim in claims:
            if claim not in requirements:
                unknown_requirement_claims.setdefault(claim, []).append(component_id)
                continue
            requirement_quantities[claim] += _functional_quantity_for_requirement(
                component,
                claim,
                requirements[claim],
            )

    # Requirements may be implemented by architecture-level artifacts rather
    # than physical components. Preserve explicit traceability on BOM rows,
    # connections, decisions, workflows, tests, software, and system-map nodes.
    # These entities represent one covered obligation; repeated functional
    # quantity remains a component-only concept.
    unknown_noncomponent_claims: Dict[str, List[str]] = {}
    for entity in _iter_requirement_claim_entities(architecture):
        entity_id = str(entity.get("id") or entity.get("order") or entity.get("title") or "architecture_entity")
        claims = set()
        for key in ("requirement_ids", "related_requirement_ids", "satisfies_requirement_ids"):
            claims.update(_ids(entity.get(key)))
        for claim in claims:
            if claim not in requirements:
                unknown_noncomponent_claims.setdefault(claim, []).append(entity_id)
                continue
            requirement_quantities[claim] = max(requirement_quantities.get(claim, 0), 1)

    for requirement_id, requirement in requirements.items():
        if requirement.get("required") is False:
            continue
        represented = requirement_quantities.get(requirement_id, 0)
        required_quantity = _positive_int(requirement.get("minimum_quantity"), 1)
        if represented < required_quantity and _architecture_level_requirement_covered(architecture, requirement):
            represented = required_quantity
            requirement_quantities[requirement_id] = represented
        if represented < required_quantity:
            failures.append({
                "code": f"QUALITY.MODEL_REQUIREMENT_{requirement_id.upper()}_MISSING",
                "message": (
                    f"The generated graph does not satisfy model-planned requirement {requirement_id}: "
                    f"{requirement.get('description')}. Represented quantity {represented}; required {required_quantity}."
                ),
                "evidence": {
                    "requirement_id": requirement_id,
                    "represented_quantity": represented,
                    "required_quantity": required_quantity,
                    "acceptance_evidence": requirement.get("acceptance_evidence"),
                },
            })

    relationship_counts: Dict[str, int] = {relationship_id: 0 for relationship_id in relationships}
    for relationship_id, relationship in relationships.items():
        if relationship.get("allow_colocated") is not True:
            continue
        from_ids = set(_string_list(relationship.get("from_requirement_ids")))
        to_ids = set(_string_list(relationship.get("to_requirement_ids")))
        colocated = 0
        for component_id, claims in component_claims.items():
            if claims & from_ids and claims & to_ids:
                component = component_map.get(component_id, {})
                from_quantity = max(
                    _functional_quantity_for_requirement(component, requirement_id, requirements[requirement_id])
                    for requirement_id in (claims & from_ids)
                )
                to_quantity = max(
                    _functional_quantity_for_requirement(component, requirement_id, requirements[requirement_id])
                    for requirement_id in (claims & to_ids)
                )
                # A colocated one-to-many implementation (one controller or
                # distributor serving N integrated channels) represents N
                # required relationships, not one physical package.
                colocated += max(from_quantity, to_quantity)
        relationship_counts[relationship_id] = colocated
    invalid_relationship_claims: List[Dict[str, Any]] = []
    unknown_relationship_claims: Dict[str, List[str]] = {}
    valid_relationship_pairs: Dict[str, Set[frozenset[str]]] = {}
    pending_invalid_relationship_claims: List[Dict[str, Any]] = []
    for connection in connections:
        connection_id = str(connection.get("id") or "")
        source_id = str(connection.get("from") or connection.get("source_component_id") or "")
        target_id = str(connection.get("to") or connection.get("target_component_id") or "")
        source_claims = component_claims.get(source_id, set())
        target_claims = component_claims.get(target_id, set())
        for claim in _ids(connection.get("relationship_ids")):
            relationship = relationships.get(claim)
            if relationship is None:
                unknown_relationship_claims.setdefault(claim, []).append(connection_id)
                continue
            from_ids = set(_string_list(relationship.get("from_requirement_ids")))
            to_ids = set(_string_list(relationship.get("to_requirement_ids")))
            forward = bool(source_claims & from_ids and target_claims & to_ids)
            reverse = bool(source_claims & to_ids and target_claims & from_ids)
            valid = forward or (relationship.get("directional") is False and reverse)
            if valid:
                relationship_counts[claim] += 1
                valid_relationship_pairs.setdefault(claim, set()).add(
                    frozenset((source_id, target_id))
                )
            else:
                pending_invalid_relationship_claims.append({
                    "relationship_id": claim,
                    "connection_id": connection_id,
                    "source_component_id": source_id,
                    "target_component_id": target_id,
                    "source_requirement_ids": sorted(source_claims),
                    "target_requirement_ids": sorted(target_claims),
                })

    # Multi-conductor and bidirectional interfaces often attach the same
    # relationship id to both the semantic forward edge and its reverse or
    # power/reference companion.  Once the same component pair contains a
    # valid edge for that relationship, the extra companion must not invalidate
    # the whole architecture; it simply does not increment relationship count.
    for item in pending_invalid_relationship_claims:
        relationship_id = str(item.get("relationship_id") or "")
        pair = frozenset((
            str(item.get("source_component_id") or ""),
            str(item.get("target_component_id") or ""),
        ))
        if pair in valid_relationship_pairs.get(relationship_id, set()):
            continue
        relationship = relationships.get(relationship_id) or {}
        required_count = _positive_int(relationship.get("minimum_count"), 1)
        # Integrated hardware frequently satisfies a relationship internally
        # and the model then repeats that relationship id on a downstream edge
        # (for example an integrated PDB/4-in-1 ESC tagging its motor output as
        # both distribution->drive and drive->motor). Once colocation already
        # satisfies the planned relationship, that extra semantic tag is not an
        # endpoint mismatch and must not reject the candidate.
        if (
            relationship.get("allow_colocated") is True
            and relationship_counts.get(relationship_id, 0) >= required_count
        ):
            continue
        invalid_relationship_claims.append(item)

    for relationship_id, relationship in relationships.items():
        if relationship.get("required") is False:
            continue
        represented = relationship_counts.get(relationship_id, 0)
        required_count = _positive_int(relationship.get("minimum_count"), 1)
        if represented < required_count:
            failures.append({
                "code": f"QUALITY.MODEL_RELATIONSHIP_{relationship_id.upper()}_MISSING",
                "message": (
                    f"The generated graph does not satisfy model-planned relationship {relationship_id}: "
                    f"{relationship.get('description')}. Represented count {represented}; required {required_count}."
                ),
                "evidence": {
                    "relationship_id": relationship_id,
                    "represented_count": represented,
                    "required_count": required_count,
                    "from_requirement_ids": relationship.get("from_requirement_ids"),
                    "to_requirement_ids": relationship.get("to_requirement_ids"),
                    "acceptance_evidence": relationship.get("acceptance_evidence"),
                },
            })

    if unknown_requirement_claims:
        failures.append({
            "code": "QUALITY.UNKNOWN_MODEL_REQUIREMENT_IDS",
            "message": "One or more components claim requirement ids that are not present in the model-authored contract.",
            "evidence": {"claims": unknown_requirement_claims},
        })
    if unknown_noncomponent_claims:
        failures.append({
            "code": "QUALITY.UNKNOWN_ARCHITECTURE_REQUIREMENT_IDS",
            "message": "One or more architecture artifacts claim requirement ids that are not present in the model-authored contract.",
            "evidence": {"claims": unknown_noncomponent_claims},
        })
    if unknown_relationship_claims:
        failures.append({
            "code": "QUALITY.UNKNOWN_MODEL_RELATIONSHIP_IDS",
            "message": "One or more connections claim relationship ids that are not present in the model-authored contract.",
            "evidence": {"claims": unknown_relationship_claims},
        })
    if invalid_relationship_claims:
        failures.append({
            "code": "QUALITY.MODEL_RELATIONSHIP_ENDPOINT_MISMATCH",
            "message": "A connection claims a model-planned relationship but its endpoints do not map to that relationship's planned source and target functions.",
            "evidence": {"connections": invalid_relationship_claims[:16]},
        })

    covered_requirements = sorted(
        requirement_id for requirement_id, quantity in requirement_quantities.items() if quantity > 0
    )
    covered_relationships = sorted(
        relationship_id for relationship_id, count in relationship_counts.items() if count > 0
    )
    return failures, {
        "contract_present": True,
        "contract_id": contract.get("contract_id"),
        "required_requirement_count": sum(1 for item in requirements.values() if item.get("required") is not False),
        "covered_requirement_ids": covered_requirements,
        "required_relationship_count": sum(1 for item in relationships.values() if item.get("required") is not False),
        "covered_relationship_ids": covered_relationships,
        "requirement_quantities": requirement_quantities,
        "relationship_counts": relationship_counts,
        "warnings": warnings,
    }
