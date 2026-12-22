"""System-map projection normalization, fallback derivation, and validation.

The canonical multidisciplinary system model owns requirements, components, and
relationships. This module maintains the compact four-lane map projection used by
the current frontend while keeping non-electrical nodes out of electrical-only
validators and schematic conversion.
"""

from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple

from domain.requirements import normalize_requirement, requirement_specifications

SYSTEM_MAP_VERSION = 1
SYSTEM_MAP_MAX_NODES = 24
SYSTEM_MAP_MAX_RELATIONSHIPS = 36
SYSTEM_MAP_DOMAINS = ("requirements", "mechanical", "electrical", "software")
SYSTEM_MAP_RELATIONSHIP_TYPES = (
    "constrains",
    "implements",
    "requires",
    "selects",
    "powers",
    "controls",
    "senses",
    "configures",
    "interfaces_with",
    "mounts",
    "protects",
    "monitors",
    "safety_coupling",
    "depends_on",
    "electrical_signal",
    "communication",
    "power",
    "return_path",
    "mechanical_mount",
    "thermal_interface",
    "airflow",
    "containment",
    "spatial_constraint",
    "safety_dependency",
    "software_dependency",
)

FIRST_CLASS_ENGINEERING_RELATIONSHIPS = frozenset({
    "electrical_signal", "communication", "power", "return_path",
    "mechanical_mount", "thermal_interface", "airflow", "containment",
    "spatial_constraint", "safety_dependency", "software_dependency",
})

DOMAIN_ALIASES = {
    "requirement": "requirements",
    "requirements": "requirements",
    "req": "requirements",
    "mechanic": "mechanical",
    "mechanics": "mechanical",
    "mechanical": "mechanical",
    "physical": "mechanical",
    "electronics": "electrical",
    "electronic": "electrical",
    "electrical": "electrical",
    "hardware": "electrical",
    "software": "software",
    "firmware": "software",
    "code": "software",
    "control_software": "software",
}

RELATIONSHIP_ALIASES = {
    "constraint": "constrains",
    "constrain": "constrains",
    "drives": "constrains",
    "implement": "implements",
    "implemented_by": "implements",
    "need": "requires",
    "required_by": "requires",
    "selection": "selects",
    "powered_by": "powers",
    "power": "powers",
    "control": "controls",
    "sensor": "senses",
    "sense": "senses",
    "configuration": "configures",
    "interface": "interfaces_with",
    "interfaces": "interfaces_with",
    "mounted_to": "mounts",
    "mount": "mounts",
    "protection": "protects",
    "monitor": "monitors",
    "safety": "safety_coupling",
    "depends": "depends_on",
    "dependency": "depends_on",
    "connection": "depends_on",
    # Legacy multidisciplinary projections used broad or pre-canonical names.
    # Preserve their engineering meaning during migration so thermal,
    # mechanical, return, and dependency paths do not collapse to depends_on.
    "signal": "electrical_signal",
    "electrical": "electrical_signal",
    "data": "communication",
    "communications": "communication",
    "ground": "return_path",
    "return": "return_path",
    "mechanical": "mechanical_mount",
    "thermal": "thermal_interface",
    "thermal_path": "thermal_interface",
    "heat_path": "thermal_interface",
    "air_flow": "airflow",
    "contains": "containment",
    "spatial": "spatial_constraint",
    "software": "software_dependency",
}

MECHANICAL_TERMS = (
    "chassis", "frame", "wheel", "tire", "payload platform", "deck", "gearbox",
    "mount", "bracket", "battery tray", "sensor mount", "enclosure", "housing",
    "shaft", "linkage", "belt", "pulley", "gear", "blade", "propeller",
)

SOFTWARE_RULES = (
    ("motor_control", "Motor-control module", ("motor", "drive", "actuator", "pwm"), "Commands the drive stage and enforces speed/output limits."),
    ("encoder_driver", "Encoder driver", ("encoder",), "Reads wheel or shaft encoder signals and reports motion increments."),
    ("odometry", "Odometry module", ("encoder", "wheel"), "Converts encoder counts and wheel geometry into estimated motion."),
    ("obstacle_detection", "Obstacle-detection module", ("lidar", "distance sensor", "ultrasonic", "obstacle", "range sensor"), "Converts range measurements into obstacle detections."),
    ("navigation", "Navigation logic", ("navigation", "rover", "mobile robot", "walking speed"), "Chooses local motion commands while respecting obstacle and speed constraints."),
    ("battery_monitor", "Battery-monitor module", ("battery monitor", "fuel gauge", "current sensor", "ina219", "ina226"), "Tracks battery state and raises low-energy or power-fault events."),
    ("safety_state_machine", "Safety state machine", ("emergency stop", "e-stop", "estop", "safety", "fault"), "Transitions the system to a motor-disabled safe state on faults or E-stop."),
    ("telemetry", "Telemetry and diagnostics", ("telemetry", "diagnostic", "communication", "wifi", "bluetooth", "can"), "Reports operating state, faults, and key measurements."),
)


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _clean_id(value: Any, fallback: str = "node") -> str:
    text = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower())
    text = re.sub(r"^_+|_+$", "", text)
    return text or fallback


def _text(*values: Any) -> str:
    return re.sub(r"\s+", " ", " ".join(str(value or "") for value in values)).strip().lower()


def _short(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "").strip())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _unique_strings(value: Any) -> List[str]:
    output: List[str] = []
    seen = set()
    for item in _as_list(value):
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        output.append(text)
    return output


def _normalize_domain(value: Any) -> str:
    token = _clean_id(value, "")
    return DOMAIN_ALIASES.get(token, token or "electrical")


def _normalize_relationship_type(value: Any) -> str:
    token = _clean_id(value, "depends_on")
    if token in FIRST_CLASS_ENGINEERING_RELATIONSHIPS:
        return token
    normalized = RELATIONSHIP_ALIASES.get(token, token)
    return normalized if normalized in SYSTEM_MAP_RELATIONSHIP_TYPES else "depends_on"


def _normalize_confidence(value: Any, default: float = 0.75) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return default


def _normalize_specs(value: Any) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    output: Dict[str, Any] = {}
    for key, item in value.items():
        clean_key = _clean_id(key, "")
        if not clean_key or len(output) >= 10:
            continue
        if isinstance(item, (str, int, float, bool)) or item is None:
            output[clean_key] = item
        elif isinstance(item, Mapping):
            nested = {
                _clean_id(nested_key, ""): nested_value
                for nested_key, nested_value in item.items()
                if _clean_id(nested_key, "") and isinstance(nested_value, (str, int, float, bool))
            }
            if nested:
                output[clean_key] = nested
        elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)):
            output[clean_key] = [entry for entry in item[:6] if isinstance(entry, (str, int, float, bool))]
    return output


def _extract_requirement_specs(requirement: Any) -> Dict[str, Any]:
    """Legacy compatibility wrapper around the canonical requirement parser."""
    if isinstance(requirement, Mapping):
        normalized = normalize_requirement(requirement)
    else:
        normalized = normalize_requirement({"description": str(requirement or "")})
    return requirement_specifications(normalized)


def normalize_system_map(
    raw_map: Any,
    *,
    architecture: Mapping[str, Any] | None = None,
    valid_requirement_ids: Iterable[str] | None = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Normalize a model-authored map without affecting electronic buildability."""
    source = raw_map if isinstance(raw_map, Mapping) else {}
    architecture = architecture or {}
    valid_component_ids = {
        str(item.get("id") or "")
        for item in _as_list(architecture.get("components"))
        if isinstance(item, Mapping) and item.get("id")
    }
    valid_requirements = {str(value) for value in (valid_requirement_ids or []) if str(value or "").strip()}
    diagnostics: Dict[str, Any] = {
        "valid": True,
        "notes": [],
        "dropped_nodes": [],
        "dropped_relationships": [],
        "duplicate_node_ids": [],
        "invalid_electrical_references": [],
        "invalid_requirement_references": [],
    }

    nodes: List[Dict[str, Any]] = []
    node_ids = set()
    id_aliases: Dict[str, str] = {}
    electrical_component_to_node: Dict[str, str] = {}

    for index, item in enumerate(_as_list(source.get("nodes"))[: SYSTEM_MAP_MAX_NODES * 2]):
        if not isinstance(item, Mapping):
            diagnostics["dropped_nodes"].append({"index": index, "reason": "Node is not an object."})
            continue
        requested_id = _clean_id(item.get("id"), f"system_node_{index + 1}")
        if requested_id in node_ids:
            diagnostics["duplicate_node_ids"].append(requested_id)
            continue
        domain = _normalize_domain(item.get("domain"))
        label = _short(item.get("label") or item.get("name") or item.get("summary"), 90)
        if not label:
            diagnostics["dropped_nodes"].append({"id": requested_id, "reason": "Node has no usable label."})
            continue

        requirement_ids = _unique_strings(item.get("requirement_ids"))
        if valid_requirements:
            invalid = [value for value in requirement_ids if value not in valid_requirements]
            if invalid:
                diagnostics["invalid_requirement_references"].append({"node_id": requested_id, "requirement_ids": invalid})
            requirement_ids = [value for value in requirement_ids if value in valid_requirements]

        related_component_ids = _unique_strings(item.get("related_component_ids"))
        invalid_components = [value for value in related_component_ids if value not in valid_component_ids]
        if invalid_components:
            diagnostics["invalid_electrical_references"].append({"node_id": requested_id, "component_ids": invalid_components})
        related_component_ids = [value for value in related_component_ids if value in valid_component_ids]

        if domain == "electrical" and related_component_ids:
            duplicate_component = next((value for value in related_component_ids if value in electrical_component_to_node), None)
            if duplicate_component:
                id_aliases[requested_id] = electrical_component_to_node[duplicate_component]
                diagnostics["notes"].append(
                    f"Merged duplicate electrical proxy {requested_id} into {electrical_component_to_node[duplicate_component]}."
                )
                continue

        node = {
            "id": requested_id,
            "domain": domain,
            "kind": _clean_id(item.get("kind"), f"{domain}_item"),
            "label": label,
            "summary": _short(item.get("summary") or item.get("description"), 140),
            "specifications": _normalize_specs(item.get("specifications")),
            "requirement_ids": requirement_ids,
            "related_component_ids": related_component_ids,
            "related_material_ids": _unique_strings(item.get("related_material_ids")),
            "verification_status": _clean_id(item.get("verification_status"), "unverified"),
            "unresolved_questions": [_short(value, 160) for value in _unique_strings(item.get("unresolved_questions"))[:6]],
            "source": _clean_id(item.get("source"), "model"),
            "optional": bool(item.get("optional")),
            "render_in_map": item.get("render_in_map") is not False,
        }
        for field in ("responsibilities", "inputs", "outputs", "configuration_values", "hardware_dependencies"):
            if field in item:
                node[field] = deepcopy(item[field])
        nodes.append(node)
        node_ids.add(requested_id)
        id_aliases[requested_id] = requested_id
        for component_id in related_component_ids:
            if domain == "electrical":
                electrical_component_to_node.setdefault(component_id, requested_id)
        if len(nodes) >= SYSTEM_MAP_MAX_NODES:
            break

    relationships: List[Dict[str, Any]] = []
    seen_relationships = set()
    relationship_ids = set()
    for index, item in enumerate(_as_list(source.get("relationships"))[: SYSTEM_MAP_MAX_RELATIONSHIPS * 2]):
        if not isinstance(item, Mapping):
            diagnostics["dropped_relationships"].append({"index": index, "reason": "Relationship is not an object."})
            continue
        raw_from = _clean_id(item.get("from") or item.get("source"), "")
        raw_to = _clean_id(item.get("to") or item.get("target"), "")
        from_id = id_aliases.get(raw_from, raw_from)
        to_id = id_aliases.get(raw_to, raw_to)
        if not from_id or not to_id or from_id not in node_ids or to_id not in node_ids:
            diagnostics["dropped_relationships"].append({
                "id": _clean_id(item.get("id"), f"system_relationship_{index + 1}"),
                "from": raw_from,
                "to": raw_to,
                "reason": "Missing normalized endpoint.",
            })
            continue
        relationship_type = _normalize_relationship_type(item.get("type") or item.get("kind"))
        signature = (from_id, to_id, relationship_type, _short(item.get("label"), 100).lower())
        if signature in seen_relationships:
            continue
        seen_relationships.add(signature)
        relationship_id = _clean_id(item.get("id"), f"rel_{from_id}_to_{to_id}")
        if relationship_id in relationship_ids:
            relationship_id = _clean_id(f"{relationship_id}_{index + 1}", f"system_relationship_{index + 1}")
        relationship_ids.add(relationship_id)
        requirement_ids = _unique_strings(item.get("requirement_ids"))
        if valid_requirements:
            requirement_ids = [value for value in requirement_ids if value in valid_requirements]
        relationships.append({
            "id": relationship_id,
            "from": from_id,
            "to": to_id,
            "type": relationship_type,
            "label": _short(item.get("label") or relationship_type.replace("_", " "), 110),
            "rationale": _short(item.get("rationale") or item.get("reason"), 180),
            "requirement_ids": requirement_ids,
            "confidence": _normalize_confidence(item.get("confidence")),
            "source": _clean_id(item.get("source"), "model"),
        })
        if len(relationships) >= SYSTEM_MAP_MAX_RELATIONSHIPS:
            break

    diagnostics["valid"] = not diagnostics["dropped_nodes"] and not diagnostics["dropped_relationships"]
    return {
        "version": SYSTEM_MAP_VERSION,
        "nodes": nodes,
        "relationships": relationships,
    }, diagnostics


def _component_domain(component: Mapping[str, Any]) -> str:
    layer = _clean_id(component.get("layer"), "")
    type_text = _text(component.get("type"))
    if layer in {"mechanical", "structure", "mechanics"} or "mechanical" in type_text:
        return "mechanical"
    if layer in {
        "electrical", "electronics", "power", "control", "controller", "sensor",
        "communication", "communications", "data", "signal", "actuator",
    }:
        return "electrical"
    text = _text(component.get("type"), component.get("role"), component.get("label"))
    if any(term in text for term in MECHANICAL_TERMS):
        return "mechanical"
    return "electrical"


def _component_proxy(component: Mapping[str, Any], domain: str) -> Dict[str, Any]:
    component_id = str(component.get("id") or "")
    uncertainty = _unique_strings(component.get("uncertainty"))
    status = str(component.get("verification_status") or "unverified")
    return {
        "id": _clean_id(f"{domain}_{component_id}", f"{domain}_component"),
        "domain": domain,
        "kind": _clean_id(component.get("display_kind") or component.get("type") or component.get("role"), f"{domain}_component"),
        "label": _short(component.get("label") or component.get("name") or component_id, 90),
        "summary": _short(component.get("role") or component.get("description"), 140),
        "specifications": _normalize_specs(component.get("normalized_specs") or component.get("power_requirements")),
        "requirement_ids": _unique_strings(component.get("requirement_ids")),
        "related_component_ids": [component_id] if component_id else [],
        "related_material_ids": _unique_strings([component.get("part_id")]),
        "verification_status": _clean_id(status, "unverified"),
        "unresolved_questions": [_short(item, 160) for item in uncertainty[:4]],
        "source": "derived",
        "optional": bool(component.get("optional") or component.get("required") is False),
        "render_in_map": component.get("render_in_graph") is not False,
    }


def _requirement_nodes(planning_contract: Mapping[str, Any] | None) -> List[Dict[str, Any]]:
    nodes: List[Dict[str, Any]] = []
    for index, requirement in enumerate(_as_list((planning_contract or {}).get("requirements"))):
        if not isinstance(requirement, Mapping) or requirement.get("required") is False:
            continue
        normalized = normalize_requirement(requirement, index)
        description = str(normalized.get("description") or "").strip()
        if not description:
            continue
        requirement_id = normalized["id"]
        nodes.append({
            "id": requirement_id,
            "domain": "requirements",
            "kind": "functional_requirement" if normalized["subject"] == "functional_capability" else "typed_requirement",
            "label": _short(normalized.get("label") or description, 90),
            "summary": _short(normalized.get("acceptance_evidence") or description, 140),
            "specifications": requirement_specifications(normalized),
            "requirement_ids": [requirement_id],
            "related_component_ids": [],
            "related_material_ids": [],
            "verification_status": normalized.get("status") or "specified",
            "unresolved_questions": [],
            "source": normalized.get("source") or "user",
            "optional": normalized.get("priority") == "optional",
            "render_in_map": True,
        })
    return nodes


def _software_nodes(architecture: Mapping[str, Any], requirements: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    components = [item for item in _as_list(architecture.get("components")) if isinstance(item, Mapping)]
    all_text = _text(
        architecture.get("title"), architecture.get("summary"),
        *[_text(item.get("label"), item.get("role"), item.get("type"), item.get("capabilities")) for item in components],
        *[_text(item.get("label"), item.get("summary")) for item in requirements],
    )
    has_controller = any(
        any(term in _text(item.get("type"), item.get("role"), item.get("label")) for term in ("controller", "computer", "mcu", "processor", "esp32", "arduino", "raspberry pi"))
        for item in components
    )
    if not has_controller:
        return []
    output: List[Dict[str, Any]] = []
    for node_id, label, terms, summary in SOFTWARE_RULES:
        matches = [term for term in terms if term in all_text]
        if not matches:
            continue
        related_components = [
            str(item.get("id"))
            for item in components
            if item.get("id") and any(term in _text(item.get("label"), item.get("role"), item.get("type"), item.get("capabilities")) for term in terms)
        ][:4]
        requirement_ids = [
            str(item.get("id"))
            for item in requirements
            if item.get("id") and any(term in _text(item.get("label"), item.get("summary"), item.get("specifications")) for term in terms)
        ]
        output.append({
            "id": f"sw_{node_id}",
            "domain": "software",
            "kind": "software_module",
            "label": label,
            "summary": summary,
            "specifications": {},
            "requirement_ids": requirement_ids,
            "related_component_ids": related_components,
            "related_material_ids": [],
            "verification_status": "specification_only",
            "unresolved_questions": ["Implementation and hardware-in-the-loop behavior require verification."],
            "source": "derived",
            "optional": False,
            "render_in_map": True,
            "responsibilities": [summary],
            "hardware_dependencies": related_components,
        })
    return output[:8]


def _best_node(nodes: Sequence[Mapping[str, Any]], terms: Sequence[str], domain: str | None = None) -> str:
    best_id = ""
    best_score = 0
    for node in nodes:
        if domain and node.get("domain") != domain:
            continue
        if domain is None and node.get("domain") == "requirements":
            continue
        text = _text(node.get("label"), node.get("summary"), node.get("kind"), node.get("specifications"))
        score = sum(1 for term in terms if term in text)
        if score > best_score:
            best_score = score
            best_id = str(node.get("id") or "")
    return best_id


def _relationship(
    from_id: str,
    to_id: str,
    rel_type: str,
    label: str,
    rationale: str,
    requirement_ids: Sequence[str] | None = None,
) -> Dict[str, Any] | None:
    if not from_id or not to_id or from_id == to_id:
        return None
    return {
        "id": _clean_id(f"rel_{from_id}_to_{to_id}_{rel_type}"),
        "from": from_id,
        "to": to_id,
        "type": rel_type,
        "label": label,
        "rationale": rationale,
        "requirement_ids": list(requirement_ids or []),
        "confidence": 0.78,
        "source": "derived",
    }


def _derive_relationships(nodes: Sequence[Mapping[str, Any]], architecture: Mapping[str, Any]) -> List[Dict[str, Any]]:
    output: List[Dict[str, Any]] = []
    node_by_component = {
        component_id: str(node.get("id"))
        for node in nodes
        if node.get("domain") in {"mechanical", "electrical"}
        for component_id in _as_list(node.get("related_component_ids"))
        if component_id
    }

    # Preserve projected electrical/mechanical relationships as typed system-model dependencies.
    for connection in _as_list(architecture.get("connections")):
        if not isinstance(connection, Mapping):
            continue
        from_id = node_by_component.get(str(connection.get("from") or ""), "")
        to_id = node_by_component.get(str(connection.get("to") or ""), "")
        classification = _text(connection.get("classification"), connection.get("connection_kind"), connection.get("wire_kind"), connection.get("kind"))
        rel_type = "mounts" if "mechanical" in classification else "powers" if any(term in classification for term in ("power", "ground", "resource")) else "interfaces_with"
        rel = _relationship(
            from_id,
            to_id,
            rel_type,
            _short(connection.get("short_label") or connection.get("label") or rel_type.replace("_", " "), 100),
            _short(connection.get("description") or connection.get("reason") or "System-model projection relationship.", 180),
            _unique_strings(connection.get("requirement_ids")),
        )
        if rel:
            output.append(rel)

    requirement_rules = (
        (("payload", "carry", "support"), ("chassis", "frame", "payload platform", "deck"), "mechanical", "constrains", "Payload capacity drives structure"),
        (("payload", "carry"), ("motor", "gearbox", "drive"), "electrical", "constrains", "Payload drives torque selection"),
        (("runtime", "hour"), ("battery", "energy storage"), "electrical", "selects", "Runtime drives battery capacity"),
        (("runtime", "hour"), ("battery-monitor", "battery monitor"), "software", "requires", "Runtime requires battery monitoring"),
        (("budget", "cost", "$"), ("component", "material", "battery", "controller"), None, "constrains", "Budget constrains selections"),
        (("indoor",), ("wheel", "tire"), "mechanical", "constrains", "Indoor use shapes wheel assumptions"),
        (("walking speed", "speed"), ("motor", "gearbox", "drive"), "electrical", "constrains", "Speed target drives gearing"),
        (("walking speed", "speed"), ("motor-control", "motor control"), "software", "configures", "Speed target configures control limits"),
        (("obstacle",), ("lidar", "distance", "ultrasonic", "range sensor"), "electrical", "requires", "Obstacle avoidance requires ranging"),
        (("obstacle",), ("obstacle-detection", "obstacle detection"), "software", "implements", "Software implements obstacle detection"),
        (("temperature", "thermal"), ("temperature sensor", "thermistor", "temperature"), "electrical", "requires", "Temperature control requires sensing"),
        (("temperature", "thermal", "fan speed"), ("motor-control", "motor control"), "software", "implements", "Control software implements temperature response"),
        (("volume", "attenuate", "guitar"), ("potentiometer", "audio taper"), "electrical", "selects", "Volume requirement selects attenuation element"),
        (("emergency stop", "e-stop", "estop", "safe stop"), ("fuse", "cutoff", "main switch", "emergency stop"), "electrical", "safety_coupling", "E-stop removes drive power"),
        (("emergency stop", "e-stop", "estop", "safe stop"), ("safety state machine",), "software", "safety_coupling", "E-stop forces a safe software state"),
    )
    requirements = [node for node in nodes if node.get("domain") == "requirements"]
    for req in requirements:
        req_text = _text(req.get("label"), req.get("summary"), req.get("specifications"))
        for req_terms, target_terms, target_domain, rel_type, label in requirement_rules:
            if not any(term in req_text for term in req_terms):
                continue
            target = _best_node(nodes, target_terms, target_domain)
            rel = _relationship(
                str(req.get("id")), target, rel_type, label,
                f"{req.get('label')} influences {next((node.get('label') for node in nodes if node.get('id') == target), 'this subsystem')}.",
                [str(req.get("id"))],
            )
            if rel:
                output.append(rel)

    cross_rules = (
        (("motor", "drive motor"), "electrical", ("motor driver", "h bridge", "driver"), "electrical", "requires", "Motor selection drives driver current requirement"),
        (("motor", "drive motor"), "electrical", ("battery", "power source"), "electrical", "requires", "Motor load drives battery current requirement"),
        (("battery",), "electrical", ("regulator", "buck", "converter"), "electrical", "constrains", "Battery voltage constrains regulator input"),
        (("distance sensor", "lidar", "ultrasonic", "range sensor"), "electrical", ("controller", "computer", "mcu"), "electrical", "interfaces_with", "Sensor uses a controller interface"),
        (("distance sensor", "lidar", "ultrasonic", "range sensor"), "electrical", ("obstacle-detection",), "software", "senses", "Range data feeds obstacle detection"),
        (("encoder",), "electrical", ("controller", "computer", "mcu"), "electrical", "interfaces_with", "Encoder uses a controller interface"),
        (("encoder",), "electrical", ("encoder driver",), "software", "senses", "Encoder signals feed the software driver"),
        (("wheel",), "mechanical", ("odometry",), "software", "configures", "Wheel diameter configures odometry"),
        (("battery monitor", "fuel gauge", "current sensor"), "electrical", ("telemetry",), "software", "monitors", "Battery state feeds telemetry"),
        (("motor mount", "bracket"), "mechanical", ("motor",), "electrical", "mounts", "Motor mount supports selected motor"),
        (("sensor mount",), "mechanical", ("lidar", "distance sensor", "ultrasonic", "sensor"), "electrical", "mounts", "Sensor mount supports selected sensor"),
        (("pedal", "treadle"), "mechanical", ("potentiometer", "audio taper"), "electrical", "controls", "Pedal motion adjusts potentiometer"),
        (("enclosure", "housing"), "mechanical", ("controller", "sensor", "potentiometer", "circuit"), "electrical", "protects", "Enclosure protects the selected electronics"),
    )
    for from_terms, from_domain, to_terms, to_domain, rel_type, label in cross_rules:
        from_id = _best_node(nodes, from_terms, from_domain)
        to_id = _best_node(nodes, to_terms, to_domain)
        rel = _relationship(from_id, to_id, rel_type, label, label + ".")
        if rel:
            output.append(rel)

    deduped: List[Dict[str, Any]] = []
    seen = set()
    for item in output:
        key = (item["from"], item["to"], item["type"], item["label"].lower())
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped[:SYSTEM_MAP_MAX_RELATIONSHIPS]


def derive_system_map(
    architecture: Mapping[str, Any],
    *,
    planning_contract: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Build a minimal display map from legacy projections during migration."""
    requirements = _requirement_nodes(planning_contract)
    components = [item for item in _as_list(architecture.get("components")) if isinstance(item, Mapping)]
    proxies = []
    for component in components:
        if component.get("render_in_graph") is False:
            continue
        domain = _component_domain(component)
        proxies.append(_component_proxy(component, domain))
    software = _software_nodes(architecture, requirements)
    nodes = (requirements + proxies + software)[:SYSTEM_MAP_MAX_NODES]
    relationships = _derive_relationships(nodes, architecture)
    return {"version": SYSTEM_MAP_VERSION, "nodes": nodes, "relationships": relationships}



def _synchronize_electrical_proxy_metadata(
    system_map: Dict[str, Any],
    architecture: Mapping[str, Any],
) -> Dict[str, Any]:
    """Keep single-component electrical proxies aligned with canonical parts.

    Software and mechanical nodes may reference hardware as a dependency, so
    only the electrical proxy lane is synchronized automatically.
    """
    component_by_id = {
        str(component.get("id")): component
        for component in _as_list(architecture.get("components"))
        if isinstance(component, Mapping) and component.get("id")
    }
    synchronized = deepcopy(system_map)
    for node in synchronized.get("nodes") or []:
        if not isinstance(node, MutableMapping) or node.get("domain") != "electrical":
            continue
        references = _unique_strings(node.get("related_component_ids"))
        if len(references) != 1 or references[0] not in component_by_id:
            continue
        component = component_by_id[references[0]]
        canonical_label = _short(component.get("label") or component.get("name") or references[0], 90)
        canonical_summary = _short(component.get("role") or component.get("description"), 140)
        if canonical_label:
            node["label"] = canonical_label
        if canonical_summary:
            node["summary"] = canonical_summary
        canonical_specs = _normalize_specs(component.get("normalized_specs") or component.get("power_requirements"))
        if canonical_specs:
            node["specifications"] = {**_normalize_specs(node.get("specifications")), **canonical_specs}
        node["requirement_ids"] = _unique_strings(
            [*node.get("requirement_ids", []), *component.get("requirement_ids", [])]
        )
        if component.get("verification_status"):
            node["verification_status"] = _clean_id(component.get("verification_status"), "unverified")
        uncertainty = _unique_strings(component.get("uncertainty"))
        if uncertainty:
            node["unresolved_questions"] = [_short(item, 160) for item in uncertainty[:6]]
    return synchronized

def normalize_or_derive_system_map(
    architecture: Mapping[str, Any],
    *,
    raw_map: Any = None,
    planning_contract: Mapping[str, Any] | None = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    planning_contract = planning_contract or (
        architecture.get("planning_contract") if isinstance(architecture, Mapping) else None
    )
    selected_raw_map = raw_map if raw_map is not None else architecture.get("system_map")
    if (
        not _as_list(selected_raw_map.get("nodes") if isinstance(selected_raw_map, Mapping) else None)
        and isinstance(architecture.get("system_model"), Mapping)
    ):
        from domain.system_model import project_system_map

        selected_raw_map = project_system_map(architecture["system_model"])
    requirement_ids = {
        str(item.get("id"))
        for item in _as_list((planning_contract or {}).get("requirements"))
        if isinstance(item, Mapping) and item.get("id")
    }
    normalized, diagnostics = normalize_system_map(
        selected_raw_map,
        architecture=architecture,
        valid_requirement_ids=requirement_ids,
    )
    useful_domains = {node.get("domain") for node in normalized.get("nodes") or []}
    derived = derive_system_map(architecture, planning_contract=planning_contract)
    derived_normalized, derived_diagnostics = normalize_system_map(
        derived,
        architecture=architecture,
        valid_requirement_ids=requirement_ids,
    )
    derived_domains = {node.get("domain") for node in derived_normalized.get("nodes") or []}

    if not normalized.get("nodes") or useful_domains <= {"electrical"}:
        normalized = derived_normalized
        diagnostics["fallback_used"] = True
        diagnostics["fallback_reason"] = "Missing or non-multidisciplinary model map."
        diagnostics["notes"].extend(derived_diagnostics.get("notes") or [])
    else:
        diagnostics["fallback_used"] = False
        missing_domains = derived_domains - useful_domains
        if missing_domains:
            # Keep model-authored nodes, then fill only genuinely missing lanes from
            # the deterministic canonical fallback. Relationship endpoints are
            # remapped to matching model nodes so augmentation never creates a
            # second independently editable electrical model.
            merged_nodes = [deepcopy(node) for node in normalized.get("nodes") or []]
            endpoint_alias: Dict[str, str] = {}

            def matching_existing(candidate: Mapping[str, Any]) -> str:
                candidate_id = str(candidate.get("id") or "")
                candidate_components = set(_unique_strings(candidate.get("related_component_ids")))
                candidate_requirements = set(_unique_strings(candidate.get("requirement_ids")))
                candidate_kind = _clean_id(candidate.get("kind"), "")
                candidate_label = _text(candidate.get("label"))
                for existing in merged_nodes:
                    if candidate_id and candidate_id == str(existing.get("id") or ""):
                        return str(existing.get("id"))
                    existing_components = set(_unique_strings(existing.get("related_component_ids")))
                    if candidate_components and candidate_components & existing_components:
                        return str(existing.get("id"))
                    if candidate.get("domain") == "requirements":
                        existing_requirements = set(_unique_strings(existing.get("requirement_ids")))
                        if candidate_requirements and candidate_requirements & existing_requirements:
                            return str(existing.get("id"))
                    if (
                        candidate.get("domain") == existing.get("domain")
                        and candidate_kind
                        and candidate_kind == _clean_id(existing.get("kind"), "")
                        and candidate_label == _text(existing.get("label"))
                    ):
                        return str(existing.get("id"))
                return ""

            for candidate in derived_normalized.get("nodes") or []:
                candidate_id = str(candidate.get("id") or "")
                existing_id = matching_existing(candidate)
                if existing_id:
                    endpoint_alias[candidate_id] = existing_id
                    continue
                if candidate.get("domain") not in missing_domains:
                    continue
                if len(merged_nodes) >= SYSTEM_MAP_MAX_NODES:
                    break
                merged_nodes.append(deepcopy(candidate))
                endpoint_alias[candidate_id] = candidate_id

            merged_relationships = [deepcopy(item) for item in normalized.get("relationships") or []]
            for relationship in derived_normalized.get("relationships") or []:
                from_id = endpoint_alias.get(str(relationship.get("from") or ""), str(relationship.get("from") or ""))
                to_id = endpoint_alias.get(str(relationship.get("to") or ""), str(relationship.get("to") or ""))
                merged_relationships.append({**deepcopy(relationship), "from": from_id, "to": to_id})

            normalized, augmentation_diagnostics = normalize_system_map(
                {"version": SYSTEM_MAP_VERSION, "nodes": merged_nodes, "relationships": merged_relationships},
                architecture=architecture,
                valid_requirement_ids=requirement_ids,
            )
            diagnostics["augmented_domains"] = sorted(missing_domains)
            diagnostics["notes"].append(
                "Filled missing system-map lanes from legacy electrical and planning projections: "
                + ", ".join(sorted(missing_domains))
                + "."
            )
            diagnostics["notes"].extend(augmentation_diagnostics.get("notes") or [])
    normalized = _synchronize_electrical_proxy_metadata(normalized, architecture)
    diagnostics["domain_counts"] = {
        domain: sum(1 for node in normalized.get("nodes") or [] if node.get("domain") == domain)
        for domain in SYSTEM_MAP_DOMAINS
    }
    diagnostics["node_count"] = len(normalized.get("nodes") or [])
    diagnostics["relationship_count"] = len(normalized.get("relationships") or [])
    diagnostics["legacy_fallback_required"] = not bool(normalized.get("nodes"))
    return normalized, diagnostics


def validate_system_map(
    system_map: Mapping[str, Any],
    *,
    architecture: Mapping[str, Any] | None = None,
    planning_contract: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Return map-specific advisories.  Never emits electronic blockers."""
    architecture = architecture or {}
    component_ids = {
        str(item.get("id"))
        for item in _as_list(architecture.get("components"))
        if isinstance(item, Mapping) and item.get("id")
    }
    requirement_ids = {
        str(item.get("id"))
        for item in _as_list((planning_contract or {}).get("requirements"))
        if isinstance(item, Mapping) and item.get("id")
    }
    nodes = [item for item in _as_list(system_map.get("nodes")) if isinstance(item, Mapping)]
    relationships = [item for item in _as_list(system_map.get("relationships")) if isinstance(item, Mapping)]
    ids = [str(item.get("id") or "") for item in nodes]
    id_set = {value for value in ids if value}
    issues: List[Dict[str, Any]] = []

    if len(id_set) != len(ids):
        issues.append({"code": "SYSTEM_MAP.DUPLICATE_NODE_ID", "severity": "advisory", "message": "Duplicate system-map node IDs were normalized."})
    for node in nodes:
        if node.get("domain") not in SYSTEM_MAP_DOMAINS:
            issues.append({"code": "SYSTEM_MAP.UNKNOWN_DOMAIN", "severity": "informational", "subject_id": node.get("id"), "message": "A future/unknown domain was preserved for compatibility."})
        for component_id in _as_list(node.get("related_component_ids")):
            if component_id not in component_ids:
                issues.append({"code": "SYSTEM_MAP.INVALID_COMPONENT_REFERENCE", "severity": "verification", "subject_id": node.get("id"), "message": f"System-map node references missing canonical component {component_id}."})
        for requirement_id in _as_list(node.get("requirement_ids")):
            if requirement_ids and requirement_id not in requirement_ids:
                issues.append({"code": "SYSTEM_MAP.INVALID_REQUIREMENT_REFERENCE", "severity": "informational", "subject_id": node.get("id"), "message": f"System-map node references unknown requirement {requirement_id}."})
    for relationship in relationships:
        if relationship.get("from") not in id_set or relationship.get("to") not in id_set:
            issues.append({"code": "SYSTEM_MAP.MISSING_ENDPOINT", "severity": "advisory", "subject_id": relationship.get("id"), "message": "System-map relationship endpoint is missing."})

    domains = {node.get("domain") for node in nodes}
    if "requirements" in domains and not relationships:
        issues.append({"code": "SYSTEM_MAP.TRACEABILITY_MISSING", "severity": "advisory", "message": "Requirements are present but have no downstream traceability relationships."})
    return {
        "valid": not any(issue["code"] == "SYSTEM_MAP.MISSING_ENDPOINT" for issue in issues),
        "issues": issues,
        "issue_counts": {
            "verification": sum(1 for issue in issues if issue.get("severity") == "verification"),
            "advisory": sum(1 for issue in issues if issue.get("severity") == "advisory"),
            "informational": sum(1 for issue in issues if issue.get("severity") == "informational"),
        },
    }


SYSTEM_MAP_GENERATION_CONTRACT = r"""
Multidisciplinary system-map projection contract (committed into the canonical system model):
- Include architecture.system_map with version=1, nodes, and relationships when the requested physical product spans requirements, mechanics, electronics, or software.
- Maximum 24 nodes and 36 relationships. Keep node summaries under 140 characters and relationship rationales under 180 characters.
- Node domains: requirements, mechanical, electrical, software. Do not force all four domains onto a simple passive circuit.
- Requirement nodes preserve quantitative values and units in specifications.
- Mechanical nodes describe structures, mounts, wheels, trays, enclosures, and physical dependencies honestly; use unverified/specification-only status where physical analysis was not performed.
- Electrical nodes are display proxies only and MUST reference canonical system-model component IDs in related_component_ids. Do not create a second editable electrical model.
- Software nodes are logical modules, not BOM items. Mark them specification_only unless implementation evidence exists.
- Relationships are typed dependencies: constrains, implements, requires, selects, powers, controls, senses, configures, interfaces_with, mounts, protects, monitors, safety_coupling, depends_on.
- Every relationship endpoint must reference a system_map node. Use specific labels and rationales, never vague "Connection" labels.
- Requirement/software/system-map nodes never become electrical components, BOM materials, pins, nets, or schematic parts.
"""


__all__ = [
    "SYSTEM_MAP_VERSION",
    "SYSTEM_MAP_DOMAINS",
    "SYSTEM_MAP_RELATIONSHIP_TYPES",
    "SYSTEM_MAP_GENERATION_CONTRACT",
    "normalize_system_map",
    "derive_system_map",
    "normalize_or_derive_system_map",
    "validate_system_map",
]
