"""Canonical multidisciplinary system model and compatibility projections.

The system model is the authoritative project state. Existing architecture,
BoM, system-map, schematic, firmware, prototype, test-plan, and build-plan
payloads remain supported as projections so current frontend and validators can
migrate incrementally instead of being rewritten at once.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Mapping, MutableMapping

from ._utils import as_dict, as_list, clean_id, merge_records, text, unique_strings
from .components import components_from_architecture, normalize_component, project_electrical_components
from .decisions import decisions_from_architecture
from .evidence import (
    EVIDENCE_AUTHORITY_STATES,
    claims_from_materials,
    evidence_summary,
    normalize_evidence_collection,
)
from .interfaces import interfaces_from_architecture, normalize_interface, project_electrical_interfaces
from .parameters import parameters_from_sources
from .requirements import (
    REQUIREMENT_OPERATORS,
    REQUIREMENT_SUBJECTS,
    normalize_requirement,
    project_planning_contract,
    requirement_from_system_map_node,
    requirement_specifications,
    requirements_from_planning_contract,
)
from .revisions import (
    ARTIFACT_DEFINITIONS,
    build_artifact_dependency_graph,
    build_artifact_registry,
    build_revision_history,
    build_system_revisions,
    resolve_project_id,
    resolve_revision,
    utc_now,
)
from .verification import verification_from_architecture
from .architecture_extensions import (
    EXTENSION_COLLECTIONS,
    derive_architecture_extensions,
    extension_summary,
)
from electrical_design.realization import build_electrical_design_revision

SYSTEM_MODEL_VERSION = 6

# The multidisciplinary relationship vocabulary is duplicated here rather
# than imported from ``architecture.system_map`` so the canonical domain model
# does not acquire a projection-layer dependency.  ``relationship_type`` is
# the newer spelling; ``type`` remains populated for older readers.
FIRST_CLASS_RELATIONSHIP_TYPES = frozenset({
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
})

LEGACY_RELATIONSHIP_TYPE_ALIASES = {
    "thermal_path": "thermal_interface",
    "mechanical": "mechanical_mount",
    "ground": "return_path",
}

RELATIONSHIP_ALIAS_MIGRATION_PROVENANCE = "legacy_relationship_alias_migration"
RELATIONSHIP_ALIAS_MIGRATION_CONFIDENCE = 0.5

CANONICAL_ARCHITECTURE_FIELDS = (
    "architecture_class",
    "assumption_records",
    "power_sources",
    "power_rails",
    "electrical_connections",
    "canonical_interfaces",
    "mechanical_elements",
    "firmware_modules",
    "software_tasks",
    "calculations",
    "storage_architecture",
    "power_states",
    "verification_obligations",
    "risks",
    "validation_issues",
    "change_history",
    "projection_metadata",
    "completion_gate",
    "repair_history",
    "pipeline_stages",
    "bom_items",
    "human_readable_projection",
)

SYSTEM_MODEL_COLLECTIONS = (
    "requirements",
    "functions",
    "subsystems",
    "components",
    "software_elements",
    "interfaces",
    "parameters",
    "relationships",
    "decisions",
    "evidence",
    "verification_items",
    *EXTENSION_COLLECTIONS,
)


def _confidence(value: Any, default: float = 0.65) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return default


def _normalize_map_node(node: Mapping[str, Any], index: int) -> dict:
    record = deepcopy(dict(node))
    record.update({
        "id": clean_id(record.get("id"), f"subsystem_{index + 1}"),
        "domain": clean_id(record.get("domain"), "system"),
        "kind": clean_id(record.get("kind"), "subsystem"),
        "label": text(record.get("label") or record.get("name") or record.get("id")),
        "requirement_ids": unique_strings(record.get("requirement_ids")),
        "component_ids": unique_strings(record.get("related_component_ids") or record.get("component_ids")),
        "function_ids": unique_strings(record.get("function_ids")),
        "purpose": text(record.get("purpose") or record.get("summary") or record.get("description")),
        "domain_ownership": unique_strings(record.get("domain_ownership") or [record.get("domain")]),
        "critical_parameters": deepcopy(as_dict(record.get("critical_parameters") or record.get("specifications"))),
        "status": clean_id(record.get("status") or record.get("verification_status"), "unconfirmed"),
        "confidence": _confidence(record.get("confidence")),
        "provenance": clean_id(record.get("provenance") or record.get("source"), "model_inferred"),
        "issue_ids": unique_strings(record.get("issue_ids")),
        "artifact_ids": unique_strings(record.get("artifact_ids") or record.get("linked_artifacts")),
        "source_artifact": "system_map",
        "system_map_node": deepcopy(dict(node)),
    })
    return record


def _normalize_relationship(item: Mapping[str, Any], index: int) -> dict:
    record = deepcopy(dict(item))
    raw_relationship_type = clean_id(
        record.get("relationship_type")
        or record.get("type")
        or record.get("kind"),
        "depends_on",
    )
    relationship_type = LEGACY_RELATIONSHIP_TYPE_ALIASES.get(
        raw_relationship_type,
        raw_relationship_type,
    )
    migrated_alias = relationship_type != raw_relationship_type
    record.update({
        "id": clean_id(record.get("id"), f"relationship_{index + 1}"),
        "from": text(record.get("from") or record.get("source")),
        "to": text(record.get("to") or record.get("target")),
        "type": relationship_type,
        "relationship_type": relationship_type,
        "label": text(record.get("label") or relationship_type.replace("_", " ").title()),
        "requirement_ids": unique_strings(record.get("requirement_ids")),
        "source_artifact": clean_id(record.get("source_artifact"), "system_map"),
    })
    if not migrated_alias:
        return record

    # An alias conversion preserves engineering meaning, but it is not new
    # verification evidence.  In particular, a legacy record marked
    # ``verified`` must not make the newly typed relationship appear verified.
    # Keep its prior claims in the audit evidence while putting the migrated
    # record back into an explicitly reviewable state.
    confidence = min(
        _confidence(record.get("confidence"), default=0.25),
        RELATIONSHIP_ALIAS_MIGRATION_CONFIDENCE,
    )
    prior_status = text(record.get("verification_status") or record.get("status"))
    prior_provenance = text(record.get("provenance") or record.get("source"))
    migration_evidence = {
        "kind": "migration",
        "status": "migrated_unverified",
        "source": f"legacy_relationship.{raw_relationship_type}",
        "target": f"relationship.relationship_type.{relationship_type}",
        "legacy_relationship_type": raw_relationship_type,
        "relationship_type": relationship_type,
        "legacy_status": prior_status,
        "legacy_provenance": prior_provenance,
        "confidence": confidence,
        "verified": False,
    }
    evidence = [deepcopy(value) for value in as_list(record.get("evidence"))]
    if not any(
        isinstance(value, Mapping)
        and clean_id(value.get("kind"), "") == "migration"
        and clean_id(value.get("legacy_relationship_type"), "") == raw_relationship_type
        and clean_id(value.get("relationship_type"), "") == relationship_type
        for value in evidence
    ):
        evidence.append(migration_evidence)
    record.update({
        "status": "migrated_unverified",
        "verification_status": "unverified",
        "evidence_status": "migrated_unverified",
        "verified": False,
        "confidence": confidence,
        "provenance": RELATIONSHIP_ALIAS_MIGRATION_PROVENANCE,
        "evidence": evidence,
        "migrated_from_relationship_type": raw_relationship_type,
        "migration": {
            "status": "migrated_unverified",
            "provenance": RELATIONSHIP_ALIAS_MIGRATION_PROVENANCE,
            "confidence": confidence,
        },
    })
    return record


def _normalize_function(item: Mapping[str, Any], index: int = 0) -> dict:
    record = deepcopy(dict(item))
    function_id = clean_id(record.get("id"), f"function_{index + 1}")
    record.update({
        "id": function_id,
        "name": text(record.get("name") or record.get("label") or function_id.replace("_", " ").title()),
        "label": text(record.get("label") or record.get("name") or function_id.replace("_", " ").title()),
        "description": text(record.get("description") or record.get("purpose")),
        "inputs": unique_strings(record.get("inputs")),
        "outputs": unique_strings(record.get("outputs")),
        "performance_constraints": deepcopy(as_dict(record.get("performance_constraints") or record.get("constraints"))),
        "requirement_ids": unique_strings(record.get("requirement_ids")),
        "subsystem_ids": unique_strings(record.get("subsystem_ids") or record.get("allocated_subsystems")),
        "verification_obligation_ids": unique_strings(record.get("verification_obligation_ids") or record.get("verification_ids")),
        "status": clean_id(record.get("status"), "unconfirmed"),
        "confidence": _confidence(record.get("confidence")),
        "provenance": clean_id(record.get("provenance") or record.get("source"), "model_inferred"),
        "source": clean_id(record.get("source"), "system_model"),
    })
    return record


def _functions_from_subsystems(subsystems: list[Mapping[str, Any]], existing: list[Mapping[str, Any]]) -> list[dict]:
    derived: list[dict] = []
    for subsystem in subsystems:
        domain = clean_id(subsystem.get("domain"), "system")
        responsibilities = unique_strings(subsystem.get("responsibilities"))
        purpose = text(subsystem.get("purpose") or subsystem.get("summary") or subsystem.get("label"))
        function_names = responsibilities or ([purpose] if purpose else [])
        if not function_names:
            continue
        for responsibility_index, responsibility in enumerate(function_names[:6]):
            suffix = "" if len(function_names) == 1 else f"_{responsibility_index + 1}"
            function_id = clean_id(f"fn_{subsystem.get('id')}{suffix}", f"function_{len(derived) + 1}")
            derived.append(_normalize_function({
                "id": function_id,
                "label": responsibility if responsibilities else text(subsystem.get("label")) or function_id,
                "description": responsibility if responsibilities else purpose,
                "domain": domain,
                "subsystem_ids": [text(subsystem.get("id"))],
                "requirement_ids": unique_strings(subsystem.get("requirement_ids")),
                "verification_obligation_ids": unique_strings(subsystem.get("verification_obligation_ids")),
                "status": clean_id(subsystem.get("status") or subsystem.get("verification_status"), "unconfirmed"),
                "confidence": subsystem.get("confidence") or 0.65,
                "source": "system_map",
                "provenance": subsystem.get("provenance") or subsystem.get("source") or "model_inferred",
            }, len(derived)))
    normalized_existing = [_normalize_function(item, index) for index, item in enumerate(existing)]
    return merge_records(normalized_existing, derived)


_PROGRAMMABLE_COMPONENT_TERMS = (
    "controller", "microcontroller", "mcu", "processor", "computer", "flight controller",
    "esp32", "stm32", "arduino", "raspberry", "fpga", "soc", "plc",
)

_SUBSYSTEM_RULES = (
    ("power", "Power system", "Store, protect, distribute, and regulate electrical energy.", ("battery", "power", "regulator", "converter", "buck", "boost", "fuse", "pdb", "distribution", "charger")),
    ("propulsion", "Propulsion and actuation", "Convert commanded energy into controlled physical output.", ("motor", "actuator", "servo", "esc", "driver", "pump", "valve", "solenoid", "propeller", "wheel")),
    ("compute_control", "Compute and control", "Execute control logic, coordinate interfaces, and manage operating state.", ("controller", "microcontroller", "mcu", "processor", "computer", "flight controller", "esp32", "stm32", "arduino", "fpga", "soc")),
    ("sensing", "Sensing", "Measure the system and operating environment for control and verification.", ("sensor", "imu", "encoder", "camera", "lidar", "radar", "therm", "current monitor", "voltage monitor", "gps")),
    ("communications", "Communications", "Exchange commands, telemetry, video, or data with external systems.", ("radio", "receiver", "transmitter", "communication", "wifi", "bluetooth", "can", "ethernet", "vtx", "telemetry", "modem")),
    ("mechanical_structure", "Mechanical structure", "Support, locate, protect, and physically integrate system elements.", ("frame", "chassis", "enclosure", "housing", "mount", "bracket", "structure", "airframe", "body", "plate")),
    ("safety", "Safety system", "Detect hazards and place the product into a controlled safe state.", ("emergency stop", "e-stop", "estop", "interlock", "safety", "protection", "watchdog")),
    ("user_interface", "User interface", "Present system state and accept direct human input.", ("display", "monitor", "button", "switch", "joystick", "indicator", "buzzer", "speaker")),
)


def _component_subsystem_key(component: Mapping[str, Any]) -> tuple[str, str, str]:
    haystack = " ".join(text(component.get(key)).lower() for key in ("label", "kind", "type", "role", "exact_part"))
    for subsystem_id, label, purpose, terms in _SUBSYSTEM_RULES:
        if any(term in haystack for term in terms):
            return subsystem_id, label, purpose
    domain = clean_id(component.get("domain"), "system")
    if domain == "mechanical":
        return "mechanical_structure", "Mechanical structure", "Support, locate, protect, and physically integrate system elements."
    if domain == "software":
        return "software", "Firmware and software", "Implement programmable behavior, configuration, communication, and fault handling."
    return "integration", "System integration", "Integrate remaining cross-domain components and interfaces."


def _derive_logical_subsystems(
    raw_map: Mapping[str, Any],
    components: list[Mapping[str, Any]],
    preserved: list[Mapping[str, Any]],
) -> tuple[list[dict], list[dict]]:
    proxy_by_component: dict[str, list[Mapping[str, Any]]] = {}
    for node in as_list(raw_map.get("nodes")):
        if not isinstance(node, Mapping):
            continue
        for component_id in unique_strings(node.get("related_component_ids")):
            proxy_by_component.setdefault(component_id, []).append(node)

    groups: dict[str, dict] = {}
    enriched_components: list[dict] = []
    for component in components:
        normalized = deepcopy(dict(component))
        subsystem_id, label, purpose = _component_subsystem_key(normalized)
        proxies = proxy_by_component.get(text(normalized.get("id")), [])
        component_requirement_ids = unique_strings(normalized.get("requirement_ids"))
        allocated_requirement_ids = unique_strings([
            *component_requirement_ids,
            *(requirement_id for proxy in proxies for requirement_id in unique_strings(proxy.get("requirement_ids"))),
        ])
        normalized["subsystem_ids"] = unique_strings(normalized.get("subsystem_ids") or [subsystem_id])
        # Keep the electrical compatibility projection byte-for-byte stable.
        # Broader map allocations belong to the subsystem/function trace, not the
        # legacy component payload.
        normalized["requirement_ids"] = component_requirement_ids
        group = groups.setdefault(subsystem_id, {
            "id": subsystem_id,
            "label": label,
            "purpose": purpose,
            "summary": purpose,
            "domain": clean_id(normalized.get("domain"), "cross_domain"),
            "domain_ownership": [],
            "component_ids": [],
            "requirement_ids": [],
            "function_ids": [],
            "external_interface_ids": [],
            "critical_parameters": {},
            "status": "unconfirmed",
            "confidence": 0.7,
            "provenance": "derived_deterministically",
            "source_artifact": "system_model",
        })
        group["component_ids"] = unique_strings([*group["component_ids"], normalized.get("id")])
        group["requirement_ids"] = unique_strings([*group["requirement_ids"], *allocated_requirement_ids])
        group["domain_ownership"] = unique_strings([*group["domain_ownership"], normalized.get("domain")])
        enriched_components.append(normalized)

    explicit_subsystems = []
    subsystem_candidates = [item for item in preserved if isinstance(item, Mapping)]
    subsystem_candidates.extend(
        item for item in as_list(raw_map.get("nodes"))
        if isinstance(item, Mapping)
        and clean_id(item.get("kind"), "") == "subsystem"
    )
    for index, item in enumerate(subsystem_candidates):
        normalized = _normalize_map_node(item, index)
        if normalized.get("component_ids") or normalized.get("purpose") or normalized.get("critical_parameters"):
            explicit_subsystems.append(normalized)
    subsystems = merge_records(explicit_subsystems, list(groups.values()))
    if any(_is_programmable_component(component) for component in enriched_components) and not any(item.get("id") == "software" for item in subsystems):
        controller_ids = [item.get("id") for item in enriched_components if _is_programmable_component(item)]
        subsystems.append({
            "id": "software",
            "label": "Firmware and software",
            "purpose": "Implement programmable behavior, configuration, communication, and fault handling.",
            "summary": "Implement programmable behavior, configuration, communication, and fault handling.",
            "domain": "software",
            "domain_ownership": ["software"],
            "component_ids": controller_ids,
            "requirement_ids": unique_strings(requirement_id for item in enriched_components if item.get("id") in controller_ids for requirement_id in unique_strings(item.get("requirement_ids"))),
            "function_ids": [],
            "external_interface_ids": [],
            "critical_parameters": {},
            "status": "unconfirmed",
            "confidence": 0.65,
            "provenance": "derived_deterministically",
            "source_artifact": "system_model",
        })
    return subsystems, enriched_components


def _record_text(item: Mapping[str, Any], *keys: str) -> str:
    return " ".join(text(item.get(key)).lower() for key in keys if item.get(key) not in (None, ""))


def _matching_component_ids(components: list[Mapping[str, Any]], pattern: str) -> list[str]:
    regex = re.compile(pattern, re.I)
    return unique_strings(
        component.get("id")
        for component in components
        if regex.search(_record_text(component, "id", "label", "kind", "type", "role", "description", "exact_part", "layer", "domain"))
    )


def _matching_requirement_ids(requirements: list[Mapping[str, Any]], pattern: str) -> list[str]:
    regex = re.compile(pattern, re.I)
    return unique_strings(
        requirement.get("id")
        for requirement in requirements
        if regex.search(_record_text(requirement, "id", "title", "statement", "description", "subject", "value", "unit"))
    )


def _architecture_semantic_text(architecture: Mapping[str, Any], requirements: list[Mapping[str, Any]]) -> str:
    values = [
        text(architecture.get("title")), text(architecture.get("summary")),
        " ".join(text(value) for value in as_list(architecture.get("assumptions"))),
        " ".join(text(value) for value in as_list(architecture.get("safety_notes"))),
        " ".join(text(value) for value in as_list(architecture.get("next_steps"))),
    ]
    for collection, keys in (
        ("components", ("id", "label", "type", "layer", "role", "description", "interfaces", "pins")),
        ("materials", ("id", "name", "category", "exact_part", "why", "notes")),
        ("connections", ("label", "interface", "wire_kind", "from_pin", "to_pin", "description")),
    ):
        for item in as_list(architecture.get(collection)):
            if isinstance(item, Mapping):
                values.extend(text(item.get(key)) for key in keys)
    for requirement in requirements:
        values.append(_record_text(requirement, "title", "statement", "description", "subject", "value", "unit"))
    return " ".join(values).lower()


def _detail_subsystem(
    subsystem_id: str,
    label: str,
    purpose: str,
    domain: str,
    *,
    component_ids: list[str],
    requirement_ids: list[str],
    responsibilities: list[str],
    parameters: Mapping[str, Any] | None = None,
) -> dict:
    return {
        "id": subsystem_id,
        "label": label,
        "purpose": purpose,
        "summary": purpose,
        "domain": domain,
        "domain_ownership": [domain],
        "component_ids": unique_strings(component_ids),
        "requirement_ids": unique_strings(requirement_ids),
        "function_ids": [],
        "external_interface_ids": [],
        "critical_parameters": deepcopy(dict(parameters or {})),
        "responsibilities": unique_strings(responsibilities),
        "status": "unconfirmed",
        "confidence": 0.78,
        "provenance": "derived_deterministically",
        "source_artifact": "derived_domain_detail",
    }


def _augment_domain_subsystems(
    architecture: Mapping[str, Any],
    subsystems: list[Mapping[str, Any]],
    components: list[Mapping[str, Any]],
    requirements: list[Mapping[str, Any]],
) -> list[dict]:
    """Add useful mechanical and software responsibility cards.

    The LLM-authored compact system map is allowed to stay concise. This
    deterministic projection expands broad ``mechanics`` or ``software`` nodes
    into reviewable responsibilities using only evidence already present in the
    architecture and requirement set. It never changes the electrical graph.
    """
    evidence = _architecture_semantic_text(architecture, requirements)
    additions: list[dict] = []

    mechanical_ids = _matching_component_ids(components, r"chassis|frame|deck|enclosure|housing|mount|bracket|wheel|motor|battery|camera|lidar|tof|sensor")
    has_mechanics = bool(mechanical_ids) or bool(re.search(r"\b(?:chassis|frame|payload|wheel|threshold|ramp|mount|retention|center of gravity|cg)\b", evidence))
    if has_mechanics:
        chassis_components = _matching_component_ids(components, r"chassis|frame|deck|structure|enclosure")
        payload_requirements = _matching_requirement_ids(requirements, r"payload|mass|weight|size|aisle|door|stability|center of gravity|cg")
        additions.append(_detail_subsystem(
            "mechanical_chassis_payload",
            "Chassis, payload deck, and stability",
            "Carry the specified payload inside the vehicle envelope while keeping the battery and payload center of gravity low enough for braking, ramps, turns, and threshold crossings.",
            "mechanical",
            component_ids=chassis_components,
            requirement_ids=payload_requirements,
            responsibilities=[
                "Define the structural load path from payload deck to wheel contact patches.",
                "Maintain the required aisle, doorway, ground-clearance, and loaded-stability envelope.",
                "Provide protected lifting, recovery, and service points without using sensor mounts as handles.",
            ],
        ))

        if re.search(r"\b(?:motor|wheel|drivetrain|gearbox|encoder gearmotor|threshold|traction)\b", evidence):
            additions.append(_detail_subsystem(
                "mechanical_drivetrain_mounting",
                "Drivetrain mounting and wheel geometry",
                "Mount the drive motors and wheels in a symmetric, aligned four-station layout that transfers traction and braking loads into the chassis without changing wheel diameter or ground plane between corners.",
                "mechanical",
                component_ids=_matching_component_ids(components, r"motor|wheel|driver|chassis"),
                requirement_ids=_matching_requirement_ids(requirements, r"speed|ramp|threshold|stopping|braking|terrain|floor"),
                responsibilities=[
                    "Keep left/right and front/rear wheel stations dimensionally consistent.",
                    "Define motor brackets, hubs or couplers, shaft retention, and guarded clearances.",
                    "Preserve traction, axle alignment, and service access under loaded operation.",
                ],
            ))

        if re.search(r"\b(?:payload secure|payload retention|tie[ -]?down|strap|containment|spill|load shift|center of gravity)\b", evidence):
            additions.append(_detail_subsystem(
                "mechanical_payload_retention",
                "Payload retention and load control",
                "Restrain the payload against acceleration, braking, turns, ramps, and threshold impacts while keeping the allowed footprint and center of gravity inside the wheel support polygon.",
                "mechanical",
                component_ids=_matching_component_ids(components, r"payload|cargo|deck|chassis|enclosure"),
                requirement_ids=_matching_requirement_ids(requirements, r"payload|secure|retention|footprint|height|center of gravity|stability"),
                responsibilities=[
                    "Provide positive retention, non-slip support, and a repeatable loading reference.",
                    "Prevent load shift from invalidating stopping or tip-margin assumptions.",
                    "Separate payload or spill regions from battery and electronics compartments.",
                ],
            ))

        if re.search(r"\b(?:removable battery|battery swap|battery tray|service access|charge port|external charger)\b", evidence):
            additions.append(_detail_subsystem(
                "mechanical_battery_service",
                "Battery retention and service access",
                "Secure the removable battery low in the chassis, protect its connector and fuse path, and allow deliberate tool-minimized replacement without dismantling the rover.",
                "mechanical",
                component_ids=_matching_component_ids(components, r"battery|fuse|distribution|chassis"),
                requirement_ids=_matching_requirement_ids(requirements, r"battery|swap|recharge|runtime|service"),
                responsibilities=[
                    "Use positive hold-down and keyed, strain-relieved electrical connection.",
                    "Keep the pack accessible only while propulsion is disabled and the rover is stable.",
                    "Maintain ventilation, insulation, and clearance from cargo and moving parts.",
                ],
            ))

        if re.search(r"\b(?:camera|lidar|tof|distance sensor|imu|fiducial)\b", evidence):
            additions.append(_detail_subsystem(
                "mechanical_sensor_mounting",
                "Sensor mounting, protection, and field of view",
                "Rigidly locate the camera, IMU, and obstacle sensors so their measured axes and fields of view match the control assumptions while remaining protected from payload, wheels, and impacts.",
                "mechanical",
                component_ids=_matching_component_ids(components, r"camera|lidar|tof|distance|imu|sensor|chassis"),
                requirement_ids=_matching_requirement_ids(requirements, r"obstacle|sensing|accuracy|localization|fiducial|route"),
                responsibilities=[
                    "Define sensor height, orientation, blind-zone coverage, and calibration datums.",
                    "Prevent vibration or bracket movement from corrupting localization and stopping behavior.",
                    "Preserve cleaning, replacement, cable routing, and protective-bezel access.",
                ],
            ))

    programmable_ids = [text(component.get("id")) for component in components if _is_programmable_component(component)]
    has_software = bool(programmable_ids) or bool(re.search(r"\b(?:firmware|software|controller|processor|computer|navigation|telemetry)\b", evidence))
    if has_software:
        realtime_targets = _matching_component_ids(components, r"stm32|microcontroller|mcu|real[ -]?time controller|flight controller") or programmable_ids[:1]
        companion_targets = _matching_component_ids(components, r"raspberry|companion|computer|processor") or programmable_ids[1:2]

        if re.search(r"\b(?:motor|encoder|odometry|speed control|differential drive|actuator)\b", evidence):
            additions.append(_detail_subsystem(
                "software_motion_control",
                "Real-time motion control and odometry",
                "Run deterministic wheel-speed control, encoder acquisition, differential-drive odometry, acceleration limits, and commanded braking on the real-time controller.",
                "software",
                component_ids=unique_strings([*realtime_targets, *_matching_component_ids(components, r"motor|encoder|driver|imu")]),
                requirement_ids=_matching_requirement_ids(requirements, r"speed|stopping|braking|reverse|route accuracy|odometry"),
                responsibilities=[
                    "Close the control loop for each driven wheel and detect command-versus-motion disagreement.",
                    "Apply forward, reverse, ramp, threshold, and high-center-of-gravity speed profiles.",
                    "Publish bounded odometry and motion-health state to higher-level navigation.",
                ],
            ))

        if re.search(r"\b(?:fiducial|april ?tag|marker|waypoint|route|localization|odometry|docking)\b", evidence):
            additions.append(_detail_subsystem(
                "software_route_localization",
                "Marker localization and route tracking",
                "Fuse wheel odometry and IMU motion estimates with validated fiducial observations, follow the versioned predefined route, and stop when localization confidence or marker consistency is insufficient.",
                "software",
                component_ids=unique_strings([*companion_targets, *_matching_component_ids(components, r"camera|imu|encoder|controller")]),
                requirement_ids=_matching_requirement_ids(requirements, r"route|waypoint|fiducial|localization|accuracy|docking|slam"),
                responsibilities=[
                    "Validate expected marker ID, pose quality, route direction, and map version before correction.",
                    "Bound travel distance and uncertainty between successful marker observations.",
                    "Slow for intersections and docks; latch a route fault on missing or unexpected markers.",
                ],
            ))

        if re.search(r"\b(?:obstacle|stop|braking|watchdog|e[ -]?stop|fault|heartbeat|no automatic restart|safe state)\b", evidence):
            additions.append(_detail_subsystem(
                "software_safety_supervision",
                "Obstacle response and safety state machine",
                "Own the stop-first operating states for obstacle intrusion, stale sensing, communications loss, controller-health loss, E-stop, motor faults, and deliberate re-arm after a latched stop.",
                "software",
                component_ids=unique_strings([*realtime_targets, *_matching_component_ids(components, r"watchdog|emergency stop|sensor|lidar|tof|driver")]),
                requirement_ids=_matching_requirement_ids(requirements, r"safety|stop|braking|obstacle|communications loss|controller failure|restart|heartbeat"),
                responsibilities=[
                    "Use speed-dependent braking zones and reject stale or invalid safety inputs.",
                    "Confirm wheel speed is decaying as expected and escalate to the independent hardware path when it is not.",
                    "Require explicit fault acknowledgment and re-enable; never resume automatically.",
                ],
            ))

        if re.search(r"\b(?:wi[ -]?fi|telemetry|command station|usb|configuration|firmware update|heartbeat)\b", evidence):
            additions.append(_detail_subsystem(
                "software_communications_service",
                "Command, telemetry, and service interfaces",
                "Authenticate and validate supervisory commands, publish bounded telemetry and fault context, enforce moving heartbeat timeouts, and provide a controlled USB configuration and firmware-update path.",
                "software",
                component_ids=unique_strings([*companion_targets, *realtime_targets, *_matching_component_ids(components, r"wifi|communication|usb|operator|configuration")]),
                requirement_ids=_matching_requirement_ids(requirements, r"wifi|telemetry|command|heartbeat|timeout|usb|configuration|firmware update"),
                responsibilities=[
                    "Reject stale, malformed, out-of-sequence, or unauthorized motion commands.",
                    "Separate high-rate safety heartbeat handling from noncritical status traffic.",
                    "Log the last valid command, stop reason, controller state, and recovery action.",
                ],
            ))

    has_detailed_mechanical = any(item["domain"] == "mechanical" for item in additions)
    has_detailed_software = any(item["domain"] == "software" for item in additions)
    filtered: list[dict] = []
    for raw in subsystems:
        item = deepcopy(dict(raw))
        item_id = clean_id(item.get("id"), "")
        purpose = text(item.get("purpose") or item.get("summary")).lower()
        generic_software = item_id == "software" and purpose.startswith("implement programmable behavior")
        generic_mechanical = item_id == "mechanical_structure" and purpose.startswith("support, locate, protect")
        if (generic_software and has_detailed_software) or (generic_mechanical and has_detailed_mechanical):
            continue
        filtered.append(item)
    return merge_records(filtered, additions)


def _is_programmable_component(component: Mapping[str, Any]) -> bool:
    haystack = " ".join(text(component.get(key)).lower() for key in ("label", "kind", "type", "role", "exact_part"))
    return any(term in haystack for term in _PROGRAMMABLE_COMPONENT_TERMS)


def _normalize_software_element(item: Mapping[str, Any], index: int = 0) -> dict:
    record = deepcopy(dict(item))
    element_id = clean_id(record.get("id"), f"software_element_{index + 1}")
    record.update({
        "id": element_id,
        "name": text(record.get("name") or record.get("label") or element_id.replace("_", " ").title()),
        "label": text(record.get("label") or record.get("name") or element_id.replace("_", " ").title()),
        "responsibility": text(record.get("responsibility") or record.get("description") or record.get("purpose")),
        "execution_target": text(record.get("execution_target") or record.get("execution_target_id") or record.get("component_id")),
        "inputs": unique_strings(record.get("inputs")),
        "outputs": unique_strings(record.get("outputs")),
        "hardware_dependency_ids": unique_strings(record.get("hardware_dependency_ids") or record.get("hardware_dependencies")),
        "interface_ids": unique_strings(record.get("interface_ids")),
        "timing_constraints": deepcopy(as_dict(record.get("timing_constraints") or record.get("timing"))),
        "state": clean_id(record.get("state") or record.get("status"), "unconfirmed"),
        "source_artifact_id": text(record.get("source_artifact_id") or record.get("linked_source_artifact")),
        "requirement_ids": unique_strings(record.get("requirement_ids")),
        "function_ids": unique_strings(record.get("function_ids")),
        "subsystem_ids": unique_strings(record.get("subsystem_ids")),
        "verification_obligation_ids": unique_strings(record.get("verification_obligation_ids") or record.get("verification_ids")),
        "confidence": _confidence(record.get("confidence")),
        "provenance": clean_id(record.get("provenance") or record.get("source"), "model_inferred"),
    })
    return record


def _software_elements_from_model(
    existing: list[Mapping[str, Any]],
    subsystems: list[Mapping[str, Any]],
    components: list[Mapping[str, Any]],
    functions: list[Mapping[str, Any]],
) -> list[dict]:
    normalized = [_normalize_software_element(item, index) for index, item in enumerate(existing)]
    if normalized:
        return normalized

    programmable = [component for component in components if _is_programmable_component(component)]
    software_subsystems = [
        subsystem for subsystem in subsystems
        if clean_id(subsystem.get("domain"), "") == "software"
    ]
    if not programmable and not software_subsystems:
        return []

    component_by_id = {text(component.get("id")): component for component in components}
    realtime_targets = [
        component for component in programmable
        if re.search(r"\b(?:stm32|mcu|microcontroller|real[ -]?time|flight controller)\b", _record_text(component, "id", "label", "kind", "type", "role", "exact_part"), re.I)
    ]
    companion_targets = [
        component for component in programmable
        if re.search(r"\b(?:raspberry|companion|computer|processor|linux|vision)\b", _record_text(component, "id", "label", "kind", "type", "role", "exact_part"), re.I)
    ]

    def target_for(subsystem: Mapping[str, Any]) -> Mapping[str, Any]:
        allocated = [component_by_id[item] for item in unique_strings(subsystem.get("component_ids")) if item in component_by_id and _is_programmable_component(component_by_id[item])]
        semantic = _record_text(subsystem, "id", "label", "purpose", "summary", "responsibilities")
        prefers_companion = bool(re.search(r"\b(?:route|localization|fiducial|vision|camera|telemetry|wi[ -]?fi|service|configuration)\b", semantic, re.I))
        preferred = companion_targets if prefers_companion else realtime_targets
        for candidate in [*allocated, *preferred, *programmable]:
            if candidate:
                return candidate
        return {}

    elements: list[dict] = []
    for index, subsystem in enumerate(software_subsystems):
        subsystem_id = text(subsystem.get("id"))
        linked_functions = [
            function for function in functions
            if subsystem_id in unique_strings(function.get("subsystem_ids"))
            or (not unique_strings(function.get("subsystem_ids")) and clean_id(function.get("domain"), "") == "software")
        ]
        responsibilities = unique_strings(subsystem.get("responsibilities"))
        purpose = text(subsystem.get("purpose") or subsystem.get("summary"))
        responsibility = purpose
        if responsibilities:
            responsibility = f"{purpose} " + " ".join(responsibilities[:3])
        target = target_for(subsystem)
        dependencies = unique_strings([
            *unique_strings(subsystem.get("component_ids")),
            target.get("id"),
        ])
        elements.append(_normalize_software_element({
            "id": f"sw_{clean_id(subsystem_id, f'responsibility_{index + 1}')}",
            "name": text(subsystem.get("label") or subsystem.get("name") or subsystem_id.replace("_", " ").title()),
            "responsibility": responsibility or "Execute the allocated software responsibility and expose verifiable state and fault behavior.",
            "execution_target": target.get("id"),
            "hardware_dependency_ids": dependencies,
            "requirement_ids": unique_strings(subsystem.get("requirement_ids")),
            "function_ids": [item.get("id") for item in linked_functions],
            "subsystem_ids": [subsystem_id] if subsystem_id else [],
            "state": "unconfirmed",
            "confidence": max(0.55, _confidence(subsystem.get("confidence"))),
            "provenance": "derived_deterministically",
        }, index))

    if elements:
        return elements

    target = programmable[0] if programmable else {}
    return [_normalize_software_element({
        "id": "software_application",
        "name": "Firmware application",
        "responsibility": "Execute the allocated control, device-interface, configuration, and fault-handling behavior with explicit states and verifiable outputs.",
        "execution_target": target.get("id"),
        "hardware_dependency_ids": [target.get("id")] if target.get("id") else [],
        "state": "unconfirmed",
        "confidence": 0.55,
        "provenance": "derived_deterministically",
    })]


def derive_architecture_health(system_model: Mapping[str, Any]) -> dict:
    """Return actionable multidisciplinary architecture findings.

    Findings are intentionally separate from electronic build blockers. They
    describe definition, allocation, traceability, and evidence quality.
    """
    findings: list[dict] = []
    requirements = [item for item in as_list(system_model.get("requirements")) if isinstance(item, Mapping)]
    functions = [item for item in as_list(system_model.get("functions")) if isinstance(item, Mapping)]
    subsystems = [item for item in as_list(system_model.get("subsystems")) if isinstance(item, Mapping)]
    components = [item for item in as_list(system_model.get("components")) if isinstance(item, Mapping)]
    software_elements = [item for item in as_list(system_model.get("software_elements")) if isinstance(item, Mapping)]
    interfaces = [item for item in as_list(system_model.get("interfaces")) if isinstance(item, Mapping)]
    verification = [item for item in as_list(system_model.get("verification_items")) if isinstance(item, Mapping)]
    evidence = [item for item in as_list(system_model.get("evidence")) if isinstance(item, Mapping)]
    manifests = as_dict(system_model.get("artifact_manifests"))

    def add(code: str, severity: str, entity_type: str, entity_id: Any, message: str) -> None:
        findings.append({
            "id": clean_id(f"{code}_{entity_id}", code.lower()),
            "code": code,
            "severity": severity,
            "entity_type": entity_type,
            "entity_id": text(entity_id),
            "message": message,
        })

    function_by_requirement: dict[str, list[Mapping[str, Any]]] = {}
    for function in functions:
        for requirement_id in unique_strings(function.get("requirement_ids")):
            function_by_requirement.setdefault(requirement_id, []).append(function)
    for requirement in requirements:
        requirement_id = requirement.get("id")
        if not function_by_requirement.get(text(requirement_id)):
            add("ARCH.REQUIREMENT_WITHOUT_FUNCTION", "needs_definition", "requirement", requirement_id, "Requirement has no allocated system function.")
        if not text(requirement.get("verification_method")):
            add("ARCH.REQUIREMENT_WITHOUT_VERIFICATION", "needs_definition", "requirement", requirement_id, "Requirement has no verification method.")

    subsystem_ids = {text(item.get("id")) for item in subsystems}
    for function in functions:
        allocated = [item for item in unique_strings(function.get("subsystem_ids")) if item in subsystem_ids]
        if not allocated:
            add("ARCH.FUNCTION_UNALLOCATED", "needs_review", "function", function.get("id"), "Function is not allocated to a subsystem.")
    for subsystem in subsystems:
        if not text(subsystem.get("purpose") or subsystem.get("summary")):
            add("ARCH.SUBSYSTEM_PURPOSE_MISSING", "needs_definition", "subsystem", subsystem.get("id"), "Subsystem has no clear purpose.")
    for component in components:
        component_id = component.get("id")
        if not unique_strings(component.get("subsystem_ids")):
            add("ARCH.COMPONENT_WITHOUT_SUBSYSTEM", "needs_review", "component", component_id, "Component is not allocated to a subsystem.")
        if not text(component.get("selection_rationale") or component.get("rationale") or component.get("role")):
            add("ARCH.COMPONENT_WITHOUT_RATIONALE", "needs_definition", "component", component_id, "Component has no recorded selection rationale.")
        if _is_programmable_component(component) and not any(text(item.get("execution_target")) == text(component_id) or text(component_id) in unique_strings(item.get("hardware_dependency_ids")) for item in software_elements):
            add("ARCH.PROGRAMMABLE_COMPONENT_WITHOUT_SOFTWARE", "needs_review", "component", component_id, "Programmable component has no software responsibility.")

    for interface in interfaces:
        interface_id = interface.get("id")
        source = text(interface.get("from_component_id") or interface.get("from") or interface.get("source"))
        target = text(interface.get("to_component_id") or interface.get("to") or interface.get("target"))
        kind = clean_id(interface.get("interface_type") or interface.get("kind"), "unknown")
        if not source or not target:
            add("ARCH.INTERFACE_ENDPOINT_MISSING", "blocking", "interface", interface_id, "Interface is missing a source or destination.")
        power_like = any(token in kind for token in ("power", "electrical_power", "rail")) or bool(text(interface.get("rail_name")))
        if power_like and interface.get("nominal_voltage") in (None, "") and not interface.get("voltage_range"):
            add("ARCH.POWER_INTERFACE_VOLTAGE_MISSING", "needs_definition", "interface", interface_id, "Power interface has no voltage constraint.")
        high_current = bool(interface.get("peak_current") or interface.get("current")) or any(token in text(interface.get("label")).lower() for token in ("battery", "motor", "esc", "high current"))
        if high_current and not text(interface.get("connector")):
            add("ARCH.HIGH_CURRENT_CONNECTOR_MISSING", "needs_review", "interface", interface_id, "High-current interface has no connector rating or selection.")
        digital_like = any(token in kind for token in ("digital", "bus", "data", "software_api"))
        if digital_like and not text(interface.get("protocol")):
            add("ARCH.DIGITAL_INTERFACE_PROTOCOL_MISSING", "needs_definition", "interface", interface_id, "Digital interface has no protocol.")
        mechanical_like = "mechanical" in kind or kind in {"mount", "mounting", "load"}
        if mechanical_like and not text(interface.get("mechanical_constraint")) and interface.get("load") in (None, ""):
            add("ARCH.MECHANICAL_INTERFACE_CONSTRAINT_MISSING", "needs_definition", "interface", interface_id, "Mechanical interface has no mounting or load constraint.")

    evidence_ids = {text(item.get("id")) for item in evidence}
    for obligation in verification:
        if not any(item in evidence_ids for item in unique_strings(obligation.get("evidence_ids"))):
            add("ARCH.VERIFICATION_WITHOUT_EVIDENCE", "information", "verification", obligation.get("id"), "Verification obligation has no current evidence.")
    for claim in evidence:
        authority_state = clean_id(claim.get("authority_state"), "proposed")
        if authority_state == "conflicting_evidence":
            add("ARCH.EVIDENCE_CONFLICT", "blocking", "evidence", claim.get("id"), "Claim has conflicting evidence and must not be treated as verified.")
        elif authority_state == "requires_confirmation":
            add("ARCH.EVIDENCE_CONFIRMATION_REQUIRED", "needs_review", "evidence", claim.get("id"), "Claim requires explicit confirmation before it can support a design decision.")
        elif authority_state == "proposed":
            add("ARCH.EVIDENCE_PROPOSAL_ONLY", "information", "evidence", claim.get("id"), "Claim is model-proposed and has no supporting document, analysis, simulation, or test result.")

    current_revision = int(system_model.get("revision") or 1)
    for artifact_id, manifest in manifests.items():
        if not isinstance(manifest, Mapping):
            continue
        source_revision = int(manifest.get("source_revision") or 0)
        if source_revision and source_revision < current_revision:
            add("ARCH.ARTIFACT_STALE", "needs_review", "artifact", artifact_id, f"Artifact is based on Revision {source_revision}, not Revision {current_revision}.")

    order = {"blocking": 0, "needs_review": 1, "needs_definition": 2, "information": 3}
    try:
        from architecture.multidisciplinary_rules import validate_multidisciplinary_architecture
        multidisciplinary = validate_multidisciplinary_architecture(system_model)
    except Exception:
        multidisciplinary = []
    for issue in multidisciplinary:
        severity_map = {
            "blocker": "blocking",
            "critical": "blocking",
            "major": "needs_review",
            "minor": "needs_definition",
            "informational": "information",
        }
        findings.append({
            "id": issue.get("id"),
            "code": issue.get("code"),
            "severity": severity_map.get(issue.get("severity"), "needs_review"),
            "entity_type": issue.get("affected_subsystem") or "architecture",
            "entity_id": issue.get("affected_component_or_interface") or "architecture",
            "message": issue.get("description"),
            "expected_behavior": issue.get("expected_behavior"),
            "recommended_correction": issue.get("recommended_correction"),
            "score_category": issue.get("score_category"),
        })
    findings.sort(key=lambda item: (order.get(item["severity"], 9), item["code"], item["entity_id"]))
    return {
        "findings": findings,
        "counts": {
            severity: sum(1 for item in findings if item["severity"] == severity)
            for severity in ("blocking", "needs_review", "needs_definition", "information")
        },
    }


def migrate_architecture_to_system_model(
    architecture: Mapping[str, Any],
    *,
    existing_model: Mapping[str, Any] | None = None,
    revision: int | None = None,
) -> tuple[dict, dict]:
    """Commit the current compatibility projections into one canonical model."""
    architecture = as_dict(architecture)
    existing = as_dict(existing_model or architecture.get("system_model"))
    planning_contract = as_dict(architecture.get("planning_contract"))
    raw_map = as_dict(architecture.get("system_map"))
    map_derivation_diagnostics: dict = {}
    if not as_list(raw_map.get("nodes")):
        # Legacy projects may have only an electrical graph and planning contract.
        # Derive the temporary map projection once, then commit those domains into
        # the canonical model rather than leaving electronics authoritative.
        from architecture.system_map import normalize_or_derive_system_map

        raw_map, map_derivation_diagnostics = normalize_or_derive_system_map(
            architecture,
            raw_map=raw_map,
            planning_contract=planning_contract,
        )

    requirements = requirements_from_planning_contract(planning_contract)
    planning_requirements_present = bool(requirements)
    requirement_ids = {text(item.get("id")) for item in requirements}
    for index, node in enumerate(as_list(raw_map.get("nodes"))):
        if not isinstance(node, Mapping) or clean_id(node.get("domain"), "") not in {"requirement", "requirements", "req"}:
            continue
        candidate = requirement_from_system_map_node(node, index)
        linked_requirement_ids = unique_strings(node.get("requirement_ids"))
        if candidate["id"] not in requirement_ids:
            # Once a planning contract exists, unlinked requirement cards are
            # projections or legacy annotations, not new canonical constraints.
            # A system-map-only project still migrates every requirement card.
            if planning_requirements_present and not linked_requirement_ids:
                continue
            requirements.append(candidate)
            requirement_ids.add(candidate["id"])
        else:
            for requirement in requirements:
                if requirement["id"] == candidate["id"]:
                    requirement.setdefault("system_map_node", deepcopy(dict(node)))
                    if not requirement.get("specifications"):
                        requirement["specifications"] = deepcopy(candidate.get("specifications") or {})
                    break
    preserved_requirements = [
        dict(item) for item in as_list(existing.get("requirements"))
        if isinstance(item, Mapping) and clean_id(item.get("source_artifact"), "system_model") not in {"planning_contract", "system_map"}
    ]
    requirements = merge_records(preserved_requirements, requirements)

    preserved_subsystems = [
        dict(item) for item in as_list(existing.get("subsystems"))
        if isinstance(item, Mapping) and clean_id(item.get("source_artifact"), "system_model") != "system_map"
    ]

    existing_components = [
        normalize_component(item, index) for index, item in enumerate(as_list(existing.get("components")))
        if isinstance(item, Mapping)
    ]
    architecture_components = components_from_architecture(architecture)
    components = (
        merge_records(
            [item for item in existing_components if clean_id(item.get("domain"), "electrical") != "electrical"],
            architecture_components,
        )
        if architecture_components
        else existing_components
    )
    components = [
        {
            **item,
            "selection_status": clean_id(item.get("selection_status") or item.get("status"), "unconfirmed"),
            "selection_rationale": text(item.get("selection_rationale") or item.get("rationale") or item.get("why") or item.get("role")),
            "key_ratings": deepcopy(as_dict(item.get("key_ratings") or item.get("ratings") or item.get("specifications"))),
            "confidence": _confidence(item.get("confidence")),
            "provenance": clean_id(item.get("provenance") or item.get("source"), "model_inferred"),
            "bom_item_id": text(item.get("bom_item_id") or item.get("part_id")),
            "schematic_element_id": text(item.get("schematic_element_id") or item.get("schematic_id")),
            "firmware_module_ids": unique_strings(item.get("firmware_module_ids") or item.get("software_element_ids")),
            "physical_item_id": text(item.get("physical_item_id") or item.get("prototype_part_id")),
            "revision_state": clean_id(item.get("revision_state"), "unchanged"),
        }
        for item in components
    ]
    subsystems, components = _derive_logical_subsystems(raw_map, components, preserved_subsystems)
    subsystems = _augment_domain_subsystems(architecture, subsystems, components, requirements)
    existing_interfaces = [
        normalize_interface(item, index) for index, item in enumerate(as_list(existing.get("interfaces")))
        if isinstance(item, Mapping)
    ]
    architecture_interfaces = interfaces_from_architecture(architecture)
    interfaces = (
        merge_records(
            [item for item in existing_interfaces if clean_id(item.get("domain"), "electrical") != "electrical"],
            architecture_interfaces,
        )
        if architecture_interfaces
        else existing_interfaces
    )
    interfaces = [
        {
            **item,
            "interface_type": clean_id(item.get("interface_type") or item.get("kind") or item.get("type"), "unknown"),
            "direction": clean_id(item.get("direction"), "bidirectional"),
            "protocol": text(item.get("protocol") or item.get("bus") or item.get("interface")),
            "rail_name": text(item.get("rail_name") or item.get("net_name") or item.get("wire_label") or item.get("label")),
            "nominal_voltage": deepcopy(item.get("nominal_voltage") if "nominal_voltage" in item else item.get("voltage")),
            "voltage_range": deepcopy(item.get("voltage_range") or item.get("input_range")),
            "current": deepcopy(item.get("current") or item.get("current_a")),
            "peak_current": deepcopy(item.get("peak_current") or item.get("peak_current_a")),
            "data_rate": deepcopy(item.get("data_rate") or item.get("baud_rate")),
            "update_rate": deepcopy(item.get("update_rate") or item.get("frequency")),
            "connector": text(item.get("connector") or item.get("connector_type")),
            "pin_mapping": deepcopy(as_dict(item.get("pin_mapping") or {
                "source_pin": item.get("from_pin"),
                "destination_pin": item.get("to_pin"),
            })),
            "mechanical_constraint": text(item.get("mechanical_constraint") or item.get("mounting_constraint")),
            "load": deepcopy(item.get("load") or item.get("force") or item.get("torque")),
            "thermal_limit": deepcopy(item.get("thermal_limit") or item.get("temperature_limit")),
            "status": clean_id(item.get("status") or item.get("verification_status"), "unconfirmed"),
            "confidence": _confidence(item.get("confidence")),
            "provenance": clean_id(item.get("provenance") or item.get("source"), "model_inferred"),
            "verification_obligation_ids": unique_strings(item.get("verification_obligation_ids") or item.get("verification_ids")),
            "evidence_ids": unique_strings(item.get("evidence_ids")),
            "source_endpoint": deepcopy(as_dict(item.get("source_endpoint"))),
            "target_endpoint": deepcopy(as_dict(item.get("target_endpoint"))),
        }
        for item in interfaces
    ]
    preserved_relationships = [
        _normalize_relationship(item, index) for index, item in enumerate(as_list(existing.get("relationships")))
        if isinstance(item, Mapping) and clean_id(item.get("source_artifact"), "system_model") != "system_map"
    ]
    relationships = merge_records(
        preserved_relationships,
        [_normalize_relationship(item, index) for index, item in enumerate(as_list(raw_map.get("relationships"))) if isinstance(item, Mapping)],
    )
    existing_functions = [
        dict(item) for item in as_list(existing.get("functions"))
        if isinstance(item, Mapping) and clean_id(item.get("source"), "system_model") != "system_map"
    ]
    functions = _functions_from_subsystems(subsystems, existing_functions)
    software_elements = _software_elements_from_model(
        [item for item in as_list(existing.get("software_elements")) if isinstance(item, Mapping)],
        subsystems,
        components,
        functions,
    )
    parameters = parameters_from_sources(requirements, raw_map, architecture)
    parameters = merge_records(as_list(existing.get("parameters")), parameters)
    decisions = decisions_from_architecture(architecture, [dict(item) for item in as_list(existing.get("decisions")) if isinstance(item, Mapping)])
    verification_items = verification_from_architecture(architecture, [dict(item) for item in as_list(existing.get("verification_items")) if isinstance(item, Mapping)])
    evidence = normalize_evidence_collection([
        *[dict(item) for item in as_list(existing.get("evidence")) if isinstance(item, Mapping)],
        *[dict(item) for item in as_list(architecture.get("evidence")) if isinstance(item, Mapping)],
        *claims_from_materials(as_list(architecture.get("materials"))),
    ])

    model_revision = resolve_revision(architecture, existing, revision)
    project_id = resolve_project_id(architecture, existing)
    architecture_extensions = derive_architecture_extensions(
        architecture,
        components=components,
        interfaces=interfaces,
        software_elements=software_elements,
        subsystems=subsystems,
        requirements=requirements,
        existing_model=existing,
    )
    canonical_state = {
        "requirements": requirements,
        "functions": functions,
        "subsystems": subsystems,
        "components": components,
        "software_elements": software_elements,
        "interfaces": interfaces,
        "parameters": parameters,
        "relationships": relationships,
        "decisions": decisions,
        "evidence": evidence,
        "verification_items": verification_items,
        **architecture_extensions,
    }
    system_revisions, current_system_revision = build_system_revisions(
        project_id,
        model_revision,
        canonical_state,
        schema_version=SYSTEM_MODEL_VERSION,
        existing=[item for item in as_list(existing.get("system_revisions")) if isinstance(item, Mapping)],
    )
    system_revision_id = text(current_system_revision.get("system_revision_id"))
    artifact_manifests, artifact_revision_history = build_artifact_registry(
        architecture,
        model_revision,
        project_id=project_id,
        system_revision_id=system_revision_id,
        system_revisions=system_revisions,
        existing_manifests=as_dict(existing.get("artifact_manifests")),
        existing_history=[item for item in as_list(existing.get("artifact_revision_history")) if isinstance(item, Mapping)],
    )
    artifact_dependency_graph = build_artifact_dependency_graph(
        project_id,
        system_revision_id,
        model_revision,
        artifact_manifests,
    )
    electrical_design = build_electrical_design_revision(
        {
            "project_id": project_id,
            "revision": model_revision,
            "system_revision_id": system_revision_id,
            "components": components,
            "interfaces": interfaces,
            "requirements": requirements,
            "evidence": evidence,
            "materials": deepcopy(as_list(architecture.get("materials"))),
            "bom_items": deepcopy(as_list(architecture.get("bom_items"))),
        },
        existing_revision=as_dict(architecture.get("electrical_design") or existing.get("electrical_design")),
    )
    artifact_dispositions = deepcopy(
        as_list(architecture.get("artifact_dispositions"))
        or as_list(existing.get("artifact_dispositions"))
    )
    change_propagation_graph = deepcopy(
        as_dict(architecture.get("change_propagation_graph"))
        or as_dict(existing.get("change_propagation_graph"))
    )
    canonical_architecture_state = {
        field: deepcopy(architecture.get(field) if architecture.get(field) not in (None, [], {}) else existing.get(field))
        for field in CANONICAL_ARCHITECTURE_FIELDS
        if (architecture.get(field) not in (None, [], {}) or existing.get(field) not in (None, [], {}))
    }
    preserved_schema_version = existing.get("schema_version")
    model_schema_version = (
        preserved_schema_version
        if str(preserved_schema_version) == "7.0" and canonical_architecture_state
        else SYSTEM_MODEL_VERSION
    )
    model = {
        "schema_version": model_schema_version,
        "project_id": project_id,
        "revision": model_revision,
        "system_revision_id": system_revision_id,
        "title": text(architecture.get("title") or existing.get("title")),
        "summary": text(architecture.get("summary") or existing.get("summary")),
        "system_category": text(architecture.get("system_category") or existing.get("system_category")),
        "complexity_level": architecture.get("complexity_level") if architecture.get("complexity_level") is not None else existing.get("complexity_level"),
        "assumptions": [text(value) for value in as_list(architecture.get("assumptions") or existing.get("assumptions")) if text(value)],
        "unresolved_questions": [text(value) for value in as_list(architecture.get("unresolved_questions") or existing.get("unresolved_questions")) if text(value)],
        **canonical_state,
        **canonical_architecture_state,
        "evidence_summary": evidence_summary(evidence),
        "system_revisions": system_revisions,
        "artifact_manifests": artifact_manifests,
        "artifact_revision_history": artifact_revision_history,
        "artifact_dependency_graph": artifact_dependency_graph,
        "artifact_jobs": deepcopy(as_list(artifact_dependency_graph.get("jobs"))),
        "electrical_design": electrical_design,
        "electrical_readiness_report": deepcopy(as_dict(electrical_design.get("readiness_report"))),
        "artifact_dispositions": artifact_dispositions[-250:],
        "change_propagation_graph": change_propagation_graph,
        "revision_history": build_revision_history(
            architecture,
            model_revision,
            [item for item in as_list(existing.get("revision_history")) if isinstance(item, Mapping)],
            system_revision=current_system_revision,
        ),
        "created_at": text(existing.get("created_at")) or utc_now(),
        "updated_at": utc_now(),
        "architecture_extensions": {
            "schema_version": 1,
            **{name: deepcopy(canonical_state.get(name, [])) for name in EXTENSION_COLLECTIONS},
            "summary": extension_summary(canonical_state),
        },
        "migration": {
            "source": "legacy_architecture_projection",
            "electrical_architecture_preserved": True,
            "system_map_preserved": True,
            "canonical_revision_authoritative": True,
            "electrical_realization_separate_from_architecture_blockers": True,
        },
    }
    model["architecture_health"] = derive_architecture_health(model)
    validation = validate_system_model(model)
    diagnostics = {
        "canonical": True,
        "project_id": project_id,
        "revision": model_revision,
        "counts": {key: len(as_list(model.get(key))) for key in SYSTEM_MODEL_COLLECTIONS},
        "validation": validation,
        "system_map_derivation": map_derivation_diagnostics,
    }
    return model, diagnostics


def project_system_map(system_model: Mapping[str, Any]) -> dict:
    """Project the canonical model into the richer multidisciplinary System Map.

    The compatibility ``nodes`` and ``relationships`` keys remain available, but
    each node now represents its real canonical entity rather than a broad
    discipline card. The frontend may also consume the typed collections directly.
    """
    requirements = [normalize_requirement(item, index) for index, item in enumerate(as_list(system_model.get("requirements"))) if isinstance(item, Mapping)]
    functions = [_normalize_function(item, index) for index, item in enumerate(as_list(system_model.get("functions"))) if isinstance(item, Mapping)]
    subsystems = [_normalize_map_node(item, index) for index, item in enumerate(as_list(system_model.get("subsystems"))) if isinstance(item, Mapping)]
    components = [normalize_component(item, index) for index, item in enumerate(as_list(system_model.get("components"))) if isinstance(item, Mapping)]
    software_elements = [_normalize_software_element(item, index) for index, item in enumerate(as_list(system_model.get("software_elements"))) if isinstance(item, Mapping)]
    interfaces = [normalize_interface(item, index) for index, item in enumerate(as_list(system_model.get("interfaces"))) if isinstance(item, Mapping)]

    nodes: list[dict] = []
    relationships: list[dict] = []
    seen_nodes: set[str] = set()
    seen_relationships: set[str] = set()

    def append_node(node: Mapping[str, Any]) -> None:
        node_id = clean_id(node.get("id"), f"node_{len(nodes) + 1}")
        if node_id in seen_nodes:
            return
        seen_nodes.add(node_id)
        nodes.append({**deepcopy(dict(node)), "id": node_id})

    def append_relationship(source_value: Any, target_value: Any, kind: str, label: str, **extra: Any) -> None:
        source_id = clean_id(source_value, "")
        target_id = clean_id(target_value, "")
        if not source_id or not target_id or source_id == target_id:
            return
        relationship_type = clean_id(kind, "depends_on")
        relationship_id = clean_id(extra.pop("id", ""), f"rel_{source_id}_{kind}_{target_id}")
        signature = f"{source_id}|{target_id}|{relationship_type}|{label}"
        if signature in seen_relationships:
            return
        seen_relationships.add(signature)
        relationships.append({
            "id": relationship_id,
            "from": source_id,
            "to": target_id,
            "type": relationship_type,
            "relationship_type": relationship_type,
            "label": text(label) or kind.replace("_", " ").title(),
            **deepcopy(extra),
        })

    for requirement in requirements:
        append_node({
            "id": requirement.get("id"),
            "entity_type": "requirement",
            "domain": "requirements",
            "kind": "typed_requirement",
            "label": requirement.get("label"),
            "summary": requirement.get("description") or requirement.get("statement"),
            "purpose": requirement.get("statement"),
            "status": requirement.get("status"),
            "confidence": requirement.get("confidence", 1.0 if requirement.get("source") == "user" else 0.65),
            "provenance": requirement.get("provenance") or requirement.get("source"),
            "source": requirement.get("source"),
            "priority": requirement.get("priority"),
            "verification_method": requirement.get("verification_method"),
            "acceptance_criteria": deepcopy(requirement.get("acceptance_criteria")),
            "specifications": requirement_specifications(requirement),
            "requirement_ids": [requirement.get("id")],
            "function_ids": unique_strings(requirement.get("linked_function_ids") or requirement.get("function_ids")),
            "verification_obligation_ids": unique_strings(requirement.get("linked_verification_obligations") or requirement.get("verification_obligation_ids")),
            "revision_introduced": requirement.get("revision_introduced"),
        })

    for function in functions:
        function_domain = clean_id(function.get("domain"), "electrical")
        if function_domain not in {"mechanical", "electrical", "software"}:
            function_domain = "software" if "software" in f"{function.get('label', '')} {function.get('description', '')}".lower() else "electrical"
        append_node({
            **deepcopy(function),
            "entity_type": "function",
            "domain": function_domain,
            "kind": "function",
            "label": function.get("label") or function.get("name"),
            "summary": function.get("description"),
            "purpose": function.get("description"),
        })
        for requirement_id in unique_strings(function.get("requirement_ids")):
            append_relationship(requirement_id, function.get("id"), "satisfied_by", "Satisfied by function", requirement_ids=[requirement_id], confidence=function.get("confidence", 0.65), source=function.get("provenance") or function.get("source"))
        for subsystem_id in unique_strings(function.get("subsystem_ids")):
            append_relationship(function.get("id"), subsystem_id, "allocated_to", "Allocated to subsystem", requirement_ids=unique_strings(function.get("requirement_ids")), confidence=function.get("confidence", 0.65), source=function.get("provenance") or function.get("source"))

    for subsystem in subsystems:
        append_node({
            **deepcopy(subsystem),
            "entity_type": "subsystem",
            "domain": clean_id(subsystem.get("domain"), "cross_domain"),
            "kind": "subsystem",
            "label": subsystem.get("label"),
            "summary": subsystem.get("purpose") or subsystem.get("summary"),
            "purpose": subsystem.get("purpose") or subsystem.get("summary"),
            "child_count": len(unique_strings(subsystem.get("component_ids"))),
        })
        for function_id in unique_strings(subsystem.get("function_ids")):
            append_relationship(function_id, subsystem.get("id"), "allocated_to", "Allocated to subsystem", confidence=subsystem.get("confidence", 0.65), source=subsystem.get("provenance"))

    subsystem_ids = {text(item.get("id")) for item in subsystems}
    for component in components:
        component_subsystems = unique_strings(component.get("subsystem_ids"))
        append_node({
            **deepcopy(component),
            "entity_type": "component",
            "domain": clean_id(component.get("domain"), "electrical"),
            "kind": "component",
            "label": component.get("label"),
            "summary": component.get("role") or component.get("selection_rationale"),
            "purpose": component.get("role"),
            "status": component.get("selection_status") or component.get("status"),
            "artifact_ids": unique_strings([component.get("bom_item_id"), component.get("schematic_element_id"), component.get("physical_item_id"), *unique_strings(component.get("firmware_module_ids"))]),
        })
        for subsystem_id in component_subsystems:
            if subsystem_id in subsystem_ids:
                append_relationship(subsystem_id, component.get("id"), "contains", "Contains component", confidence=component.get("confidence", 0.65), source=component.get("provenance"))
        for function_id in unique_strings(component.get("function_ids")):
            append_relationship(function_id, component.get("id"), "implemented_by", "Implemented by component", confidence=component.get("confidence", 0.65), source=component.get("provenance"))

    for element in software_elements:
        append_node({
            **deepcopy(element),
            "entity_type": "software",
            "domain": "software",
            "kind": "software_element",
            "label": element.get("label") or element.get("name"),
            "summary": element.get("responsibility"),
            "purpose": element.get("responsibility"),
            "status": element.get("state"),
        })
        for subsystem_id in unique_strings(element.get("subsystem_ids")):
            append_relationship(subsystem_id, element.get("id"), "contains", "Contains software responsibility", confidence=element.get("confidence", 0.65), source=element.get("provenance"))
        for function_id in unique_strings(element.get("function_ids")):
            append_relationship(function_id, element.get("id"), "implemented_by", "Implemented by software", confidence=element.get("confidence", 0.65), source=element.get("provenance"))
        target = text(element.get("execution_target"))
        if target:
            append_relationship(element.get("id"), target, "executes_on", "Executes on", confidence=element.get("confidence", 0.65), source=element.get("provenance"))

    for relationship in as_list(system_model.get("relationships")):
        if not isinstance(relationship, Mapping):
            continue
        append_relationship(
            relationship.get("from") or relationship.get("source"),
            relationship.get("to") or relationship.get("target"),
            relationship.get("relationship_type") or relationship.get("type") or relationship.get("kind") or "depends_on",
            relationship.get("label") or relationship.get("relationship_type") or relationship.get("type") or "Dependency",
            id=relationship.get("id"),
            rationale=relationship.get("rationale"),
            requirement_ids=unique_strings(relationship.get("requirement_ids")),
            confidence=relationship.get("confidence", 0.65),
            source=relationship.get("source") or relationship.get("source_artifact"),
            status=relationship.get("status"),
            verification_status=relationship.get("verification_status"),
            evidence_status=relationship.get("evidence_status"),
            verified=relationship.get("verified"),
            provenance=relationship.get("provenance"),
            evidence=deepcopy(as_list(relationship.get("evidence"))),
            migrated_from_relationship_type=relationship.get("migrated_from_relationship_type"),
            migration=deepcopy(as_dict(relationship.get("migration"))),
        )

    for interface in interfaces:
        source = interface.get("from_component_id") or interface.get("from") or interface.get("source")
        target = interface.get("to_component_id") or interface.get("to") or interface.get("target")
        append_relationship(
            source,
            target,
            "interface",
            interface.get("label") or interface.get("interface_type") or interface.get("kind") or "Interface",
            id=interface.get("id"),
            interface_id=interface.get("id"),
            interface_type=interface.get("interface_type") or interface.get("kind"),
            protocol=interface.get("protocol"),
            rail_name=interface.get("rail_name"),
            status=interface.get("status"),
            confidence=interface.get("confidence", 0.65),
            source=interface.get("provenance") or interface.get("source_artifact"),
            requirement_ids=unique_strings(interface.get("requirement_ids")),
        )

    return {
        "version": 2,
        "system_revision": int(system_model.get("revision") or 1),
        "requirements": deepcopy(requirements),
        "functions": deepcopy(functions),
        "subsystems": deepcopy(subsystems),
        "components": deepcopy(components),
        "software_elements": deepcopy(software_elements),
        "interfaces": deepcopy(interfaces),
        "verification_items": deepcopy([dict(item) for item in as_list(system_model.get("verification_items")) if isinstance(item, Mapping)]),
        "evidence": deepcopy([dict(item) for item in as_list(system_model.get("evidence")) if isinstance(item, Mapping)]),
        "evidence_summary": deepcopy(as_dict(system_model.get("evidence_summary")) or evidence_summary(as_list(system_model.get("evidence")))),
        "artifact_manifests": deepcopy(as_dict(system_model.get("artifact_manifests"))),
        "artifact_revision_history": deepcopy(as_list(system_model.get("artifact_revision_history"))),
        "artifact_dependency_graph": deepcopy(as_dict(system_model.get("artifact_dependency_graph"))),
        "artifact_jobs": deepcopy(as_list(system_model.get("artifact_jobs"))),
        "artifact_dispositions": deepcopy(as_list(system_model.get("artifact_dispositions"))),
        "change_propagation_graph": deepcopy(as_dict(system_model.get("change_propagation_graph"))),
        "revision_history": deepcopy(as_list(system_model.get("revision_history"))),
        "system_revision_id": text(system_model.get("system_revision_id")),
        "architecture_health": deepcopy(as_dict(system_model.get("architecture_health")) or derive_architecture_health(system_model)),
        "architecture_extensions": {
            "schema_version": 1,
            **{name: deepcopy(as_list(system_model.get(name))) for name in EXTENSION_COLLECTIONS},
            "summary": extension_summary(system_model),
        },
        **{name: deepcopy(as_list(system_model.get(name))) for name in EXTENSION_COLLECTIONS},
        "nodes": nodes,
        "relationships": relationships,
    }


def project_electrical_architecture(system_model: Mapping[str, Any], base_architecture: Mapping[str, Any] | None = None) -> dict:
    architecture = deepcopy(as_dict(base_architecture))
    components = project_electrical_components([item for item in as_list(system_model.get("components")) if isinstance(item, Mapping)])
    component_ids = {text(item.get("id")) for item in components}
    connections = project_electrical_interfaces(
        [item for item in as_list(system_model.get("interfaces")) if isinstance(item, Mapping)],
        component_ids,
    )
    architecture["project_id"] = text(system_model.get("project_id"))
    architecture["architecture_revision"] = int(system_model.get("revision") or 1)
    architecture["system_revision"] = int(system_model.get("revision") or 1)
    architecture["system_revision_id"] = text(system_model.get("system_revision_id"))
    architecture["components"] = components
    architecture["connections"] = connections
    architecture["planning_contract"] = project_planning_contract(
        [item for item in as_list(system_model.get("requirements")) if isinstance(item, Mapping)],
        architecture.get("planning_contract"),
    )
    architecture["system_map"] = project_system_map(system_model)
    architecture["verification_items"] = [
        deepcopy(dict(item)) for item in as_list(system_model.get("verification_items"))
        if isinstance(item, Mapping) and clean_id(item.get("kind"), "verification") == "verification"
    ]
    for extension_name in EXTENSION_COLLECTIONS:
        architecture[extension_name] = deepcopy(as_list(system_model.get(extension_name)))
    architecture["architecture_extensions"] = {
        "schema_version": 1,
        **{name: deepcopy(as_list(system_model.get(name))) for name in EXTENSION_COLLECTIONS},
        "summary": extension_summary(system_model),
    }
    architecture["electrical_design"] = deepcopy(as_dict(system_model.get("electrical_design")))
    architecture["electrical_readiness_report"] = deepcopy(as_dict(system_model.get("electrical_readiness_report")))
    architecture["system_model"] = deepcopy(dict(system_model))
    architecture["change_propagation_graph"] = deepcopy(as_dict(system_model.get("change_propagation_graph")))
    architecture["artifact_dispositions"] = deepcopy(as_list(system_model.get("artifact_dispositions")))
    for field in CANONICAL_ARCHITECTURE_FIELDS:
        if field in system_model:
            architecture[field] = deepcopy(system_model.get(field))
    return architecture


def commit_system_model(
    architecture: MutableMapping[str, Any],
    *,
    revision: int | None = None,
) -> tuple[dict, dict]:
    """Commit legacy projection edits and immediately regenerate every projection."""
    model, diagnostics = migrate_architecture_to_system_model(
        architecture,
        existing_model=architecture.get("system_model"),
        revision=revision,
    )
    projected = project_electrical_architecture(model, architecture)
    architecture.clear()
    architecture.update(projected)
    architecture["system_model_diagnostics"] = diagnostics
    return model, diagnostics


def validate_system_model(system_model: Mapping[str, Any]) -> dict:
    issues: list[dict] = []
    for collection in SYSTEM_MODEL_COLLECTIONS:
        ids: list[str] = []
        for item in as_list(system_model.get(collection)):
            if not isinstance(item, Mapping):
                issues.append({"code": "SYSTEM_MODEL.INVALID_RECORD", "severity": "advisory", "collection": collection})
                continue
            item_id = text(item.get("id"))
            if item_id:
                ids.append(item_id)
        duplicates = sorted({item_id for item_id in ids if ids.count(item_id) > 1})
        if duplicates:
            issues.append({"code": "SYSTEM_MODEL.DUPLICATE_ID", "severity": "advisory", "collection": collection, "ids": duplicates})
    for index, requirement in enumerate(as_list(system_model.get("requirements"))):
        if not isinstance(requirement, Mapping):
            continue
        normalized = normalize_requirement(requirement, index)
        if normalized.get("subject") not in REQUIREMENT_SUBJECTS:
            issues.append({"code": "SYSTEM_MODEL.REQUIREMENT_SUBJECT_INVALID", "severity": "structural_blocker", "subject_id": normalized.get("id")})
        if normalized.get("operator") not in REQUIREMENT_OPERATORS:
            issues.append({"code": "SYSTEM_MODEL.REQUIREMENT_OPERATOR_INVALID", "severity": "structural_blocker", "subject_id": normalized.get("id")})
        if normalized.get("value") is None:
            issues.append({"code": "SYSTEM_MODEL.REQUIREMENT_VALUE_MISSING", "severity": "structural_blocker", "subject_id": normalized.get("id")})
        if not text(normalized.get("unit")):
            issues.append({"code": "SYSTEM_MODEL.REQUIREMENT_UNIT_MISSING", "severity": "structural_blocker", "subject_id": normalized.get("id")})

    component_ids = {text(item.get("id")) for item in as_list(system_model.get("components")) if isinstance(item, Mapping)}
    for interface in as_list(system_model.get("interfaces")):
        if not isinstance(interface, Mapping):
            continue
        source = text(interface.get("from_component_id") or interface.get("from"))
        target = text(interface.get("to_component_id") or interface.get("to"))
        missing = [item_id for item_id in (source, target) if item_id and item_id not in component_ids]
        if missing:
            issues.append({
                "code": "SYSTEM_MODEL.INTERFACE_COMPONENT_MISSING",
                "severity": "verification",
                "subject_id": interface.get("id"),
                "missing_component_ids": missing,
            })
    for claim in as_list(system_model.get("evidence")):
        if not isinstance(claim, Mapping):
            continue
        claim_id = text(claim.get("id") or claim.get("evidence_id"))
        authority_state = clean_id(claim.get("authority_state"), "")
        if authority_state not in EVIDENCE_AUTHORITY_STATES:
            issues.append({
                "code": "SYSTEM_MODEL.EVIDENCE_AUTHORITY_INVALID",
                "severity": "structural_blocker",
                "subject_id": claim_id,
                "authority_state": authority_state,
            })
        if not text(claim.get("claim")):
            issues.append({
                "code": "SYSTEM_MODEL.EVIDENCE_CLAIM_MISSING",
                "severity": "structural_blocker",
                "subject_id": claim_id,
            })
        source = as_dict(claim.get("source"))
        verification = as_dict(claim.get("verification"))
        if authority_state in {"document_supported", "deterministically_checked", "simulation_verified", "test_verified"} and not any(
            text(source.get(key)) for key in ("document_hash", "attachment_id", "url", "title")
        ):
            issues.append({
                "code": "SYSTEM_MODEL.EVIDENCE_SOURCE_MISSING",
                "severity": "structural_blocker",
                "subject_id": claim_id,
            })
        if authority_state in {"deterministically_checked", "simulation_verified", "test_verified"} and clean_id(verification.get("status"), "") not in {"passed", "verified", "complete", "confirmed", "valid"}:
            issues.append({
                "code": "SYSTEM_MODEL.EVIDENCE_VERIFICATION_MISSING",
                "severity": "structural_blocker",
                "subject_id": claim_id,
                "authority_state": authority_state,
            })
        if authority_state == "conflicting_evidence" and not as_list(claim.get("conflicts")):
            issues.append({
                "code": "SYSTEM_MODEL.EVIDENCE_CONFLICT_DETAILS_MISSING",
                "severity": "advisory",
                "subject_id": claim_id,
            })

    electrical_design = as_dict(system_model.get("electrical_design"))
    if electrical_design:
        realization_source_revision_id = text(electrical_design.get("architecture_revision_id"))
        current_revision_id = text(system_model.get("system_revision_id"))
        if realization_source_revision_id and current_revision_id and realization_source_revision_id != current_revision_id:
            issues.append({
                "code": "SYSTEM_MODEL.ELECTRICAL_REALIZATION_STALE",
                "severity": "verification",
                "subject_id": text(electrical_design.get("electrical_design_revision_id")),
                "architecture_revision_id": realization_source_revision_id,
                "current_system_revision_id": current_revision_id,
            })
        readiness = as_dict(electrical_design.get("readiness_report"))
        try:
            readiness_percent = int(readiness.get("readiness_percent") or 0)
        except (TypeError, ValueError):
            readiness_percent = -1
        if readiness and not (0 <= readiness_percent <= 100):
            issues.append({
                "code": "SYSTEM_MODEL.ELECTRICAL_READINESS_INVALID",
                "severity": "advisory",
                "subject_id": text(electrical_design.get("electrical_design_revision_id")),
            })

    required_keys = {
        "project_id", "revision", "system_revision_id", *SYSTEM_MODEL_COLLECTIONS,
        "system_revisions", "artifact_manifests", "artifact_revision_history",
        "artifact_dependency_graph", "artifact_dispositions", "change_propagation_graph", "revision_history", "evidence_summary",
    }
    missing_keys = sorted(key for key in required_keys if key not in system_model)
    if missing_keys:
        issues.append({"code": "SYSTEM_MODEL.MISSING_COLLECTION", "severity": "advisory", "keys": missing_keys})

    current_revision = int(system_model.get("revision") or 1)
    current_revision_id = text(system_model.get("system_revision_id"))
    system_revision_ids = {
        text(item.get("system_revision_id"))
        for item in as_list(system_model.get("system_revisions"))
        if isinstance(item, Mapping) and text(item.get("system_revision_id"))
    }
    if current_revision_id and current_revision_id not in system_revision_ids:
        issues.append({
            "code": "SYSTEM_MODEL.CURRENT_REVISION_SNAPSHOT_MISSING",
            "severity": "structural_blocker",
            "subject_id": current_revision_id,
        })

    required_manifest_fields = {
        "project_id", "system_revision_id", "artifact_revision_id", "artifact_type",
        "generator_version", "model_provider", "model_deployment", "prompt_version",
        "input_hash", "generation_status", "validation_status", "evidence_dependencies",
        "created_at", "superseded_by", "human_approval_status",
    }
    artifact_history = [
        item for item in as_list(system_model.get("artifact_revision_history"))
        if isinstance(item, Mapping)
    ]
    artifact_history_ids = [text(item.get("artifact_revision_id")) for item in artifact_history if text(item.get("artifact_revision_id"))]
    duplicate_artifact_ids = sorted({item_id for item_id in artifact_history_ids if artifact_history_ids.count(item_id) > 1})
    if duplicate_artifact_ids:
        issues.append({
            "code": "SYSTEM_MODEL.DUPLICATE_ARTIFACT_REVISION_ID",
            "severity": "structural_blocker",
            "artifact_revision_ids": duplicate_artifact_ids,
        })
    artifact_history_id_set = set(artifact_history_ids)
    for history_manifest in artifact_history:
        history_id = text(history_manifest.get("artifact_revision_id"))
        missing_history_fields = sorted(field for field in required_manifest_fields if field not in history_manifest)
        if missing_history_fields:
            issues.append({
                "code": "SYSTEM_MODEL.ARTIFACT_HISTORY_FIELD_MISSING",
                "severity": "advisory",
                "subject_id": history_id or history_manifest.get("artifact_type"),
                "fields": missing_history_fields,
            })
        superseded_by = text(history_manifest.get("superseded_by"))
        if superseded_by and superseded_by not in artifact_history_id_set:
            issues.append({
                "code": "SYSTEM_MODEL.ARTIFACT_SUPERSESSION_TARGET_MISSING",
                "severity": "structural_blocker",
                "subject_id": history_id,
                "superseded_by": superseded_by,
            })

    for artifact_type, raw_manifest in as_dict(system_model.get("artifact_manifests")).items():
        if not isinstance(raw_manifest, Mapping):
            issues.append({
                "code": "SYSTEM_MODEL.ARTIFACT_MANIFEST_INVALID",
                "severity": "advisory",
                "subject_id": artifact_type,
            })
            continue
        missing_manifest_fields = sorted(field for field in required_manifest_fields if field not in raw_manifest)
        if missing_manifest_fields:
            issues.append({
                "code": "SYSTEM_MODEL.ARTIFACT_MANIFEST_FIELD_MISSING",
                "severity": "advisory",
                "subject_id": artifact_type,
                "fields": missing_manifest_fields,
            })
        try:
            source_revision = int(raw_manifest.get("source_revision") or 0)
        except (TypeError, ValueError):
            source_revision = 0
        if source_revision > current_revision:
            issues.append({
                "code": "SYSTEM_MODEL.ARTIFACT_FROM_FUTURE_REVISION",
                "severity": "structural_blocker",
                "subject_id": artifact_type,
                "source_revision": source_revision,
                "current_revision": current_revision,
            })
        if raw_manifest.get("status") == "current" and source_revision and source_revision != current_revision:
            issues.append({
                "code": "SYSTEM_MODEL.STALE_ARTIFACT_MARKED_CURRENT",
                "severity": "structural_blocker",
                "subject_id": artifact_type,
                "source_revision": source_revision,
                "current_revision": current_revision,
            })
        manifest_system_revision_id = text(raw_manifest.get("system_revision_id"))
        if raw_manifest.get("status") == "current" and current_revision_id and manifest_system_revision_id != current_revision_id:
            issues.append({
                "code": "SYSTEM_MODEL.ARTIFACT_EXACT_REVISION_MISMATCH",
                "severity": "structural_blocker",
                "subject_id": artifact_type,
                "system_revision_id": manifest_system_revision_id,
                "current_system_revision_id": current_revision_id,
            })
        manifest_artifact_revision_id = text(raw_manifest.get("artifact_revision_id"))
        if manifest_artifact_revision_id and manifest_artifact_revision_id not in artifact_history_id_set:
            issues.append({
                "code": "SYSTEM_MODEL.LATEST_ARTIFACT_NOT_IN_HISTORY",
                "severity": "structural_blocker",
                "subject_id": artifact_type,
                "artifact_revision_id": manifest_artifact_revision_id,
            })
    return {
        "valid": not any(issue.get("severity") == "structural_blocker" for issue in issues),
        "issues": issues,
        "issue_counts": {
            "verification": sum(1 for issue in issues if issue.get("severity") == "verification"),
            "advisory": sum(1 for issue in issues if issue.get("severity") == "advisory"),
        },
    }


__all__ = [
    "SYSTEM_MODEL_VERSION",
    "SYSTEM_MODEL_COLLECTIONS",
    "CANONICAL_ARCHITECTURE_FIELDS",
    "migrate_architecture_to_system_model",
    "project_system_map",
    "project_electrical_architecture",
    "commit_system_model",
    "validate_system_model",
    "derive_architecture_health",
]
