"""Product-independent canonical spatial planning and validation.

This module deliberately does not generate geometry.  It turns the canonical
architecture into a stable instance/support contract, then audits a model-authored
primitive assembly against that contract using deterministic world-space math.
The same rules apply to robots, appliances, instruments, vehicles, fixtures,
wearables, machines, and novel hardware.
"""
from __future__ import annotations

from copy import deepcopy
import math
import re
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

from architecture.virtual_prototype import (
    _physical_components,
    _resolve_world_parts,
    _world_aabb,
    component_is_off_product_external,
)


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _finite(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _positive(value: Any, default: float = 1.0) -> float:
    number = _finite(value, default)
    return number if number > 0 else default


def _slug(value: Any, fallback: str = "instance") -> str:
    text = re.sub(r"[^a-zA-Z0-9_]+", "_", str(value or "").strip()).strip("_").lower()
    return text or fallback


def _identity(value: Mapping[str, Any]) -> str:
    metadata = _dict(value.get("metadata"))
    contract = _dict(metadata.get("constraint_contract"))
    return " ".join(
        str(item or "")
        for item in (
            value.get("id"), value.get("name"), value.get("label"), value.get("type"),
            value.get("category"), value.get("role"), value.get("description"),
            metadata.get("visual_profile"), metadata.get("model_key"), metadata.get("semantic_role"),
            contract.get("semantic_role"), contract.get("mobility_class"),
        )
    ).lower()


def _quantity(component: Mapping[str, Any]) -> int:
    raw = component.get("quantity", 1)
    if isinstance(raw, Mapping):
        raw = raw.get("value", 1)
    try:
        return max(1, min(16, int(float(raw))))
    except (TypeError, ValueError):
        return 1


def _role_for(component: Mapping[str, Any]) -> str:
    text = _identity(component)
    if re.search(r"\b(chassis|frame|baseplate|base plate|housing|enclosure|cabinet|shell|body|structure|backplane)\b", text):
        return "primary_structure"
    if re.search(r"\b(wheel|tire|tyre|caster|track|skid|foot|feet|leg|roller|contact pad|landing gear)\b", text):
        return "contact_element"
    if re.search(r"\b(propeller|rotor|impeller|fan|pulley|gear|shaft|lead screw|belt|end effector|gripper)\b", text):
        return "moving_load"
    if re.search(r"\b(motor|actuator|servo|solenoid|linear actuator|pump|compressor)\b", text):
        return "actuator"
    if re.search(r"\b(camera|lidar|radar|ultrasonic|sonar|sensor|imu|encoder|gps|gnss|antenna|microphone|photodiode)\b", text):
        return "sensor"
    if re.search(r"\b(payload|cargo|tray|bay|bed|platform|work surface|fixture|sample holder)\b", text):
        return "payload_interface"
    if re.search(r"\b(emergency stop|e-stop|button|switch|display|indicator|connector|port|service panel|fuse|disconnect)\b", text):
        return "service_interface"
    if re.search(r"\b(battery|cell|power supply|converter|regulator|contactor|relay|distribution|driver|controller|computer|processor|pcb|board|hub)\b", text):
        return "internal_hardware"
    return "physical_component"


def _mobility_for(role: str) -> str:
    if role == "contact_element":
        return "contact"
    if role in {"moving_load", "actuator"}:
        return "moving"
    if role == "payload_interface":
        return "payload"
    if role == "service_interface":
        return "service"
    return "fixed"


def _stations(quantity: int, role: str) -> List[str]:
    if quantity == 1:
        return ["center"]
    if quantity == 2 and role in {"contact_element", "actuator", "sensor", "moving_load"}:
        return ["left", "right"]
    if quantity == 4 and role in {"contact_element", "actuator", "sensor", "moving_load"}:
        return ["front_left", "front_right", "rear_left", "rear_right"]
    return [f"station_{index + 1}" for index in range(quantity)]


def _component_stations(component: Mapping[str, Any], quantity: int, role: str) -> List[str]:
    explicit = str(
        component.get("mechanical_station")
        or component.get("station")
        or _dict(component.get("metadata")).get("mechanical_station")
        or _dict(component.get("metadata")).get("station")
        or ""
    ).strip().lower().replace("-", "_").replace(" ", "_")
    if explicit:
        if quantity == 1:
            return [explicit]
        if explicit in {"left_right", "right_left"} and quantity == 2:
            return ["left", "right"]
        if explicit in {"front_rear", "rear_front"} and quantity == 2:
            return ["front", "rear"]
        if explicit in {"four_corners", "corner_set"} and quantity == 4:
            return ["front_left", "front_right", "rear_left", "rear_right"]
        return [explicit if index == 0 else f"{explicit}_{index + 1}" for index in range(quantity)]
    return _stations(quantity, role)


def _component_station_source(component: Mapping[str, Any]) -> str:
    metadata = _dict(component.get("metadata"))
    explicit = str(
        component.get("mechanical_station")
        or component.get("station")
        or metadata.get("mechanical_station")
        or metadata.get("station")
        or ""
    ).strip()
    if explicit or bool(component.get("derived_interface")):
        return "explicit"
    return "quantity_inferred"


def _component_dimensions(component: Mapping[str, Any]) -> Dict[str, float]:
    source = _dict(component.get("dimensions") or component.get("prototype_dimensions"))
    output = {}
    for axis in ("x", "y", "z"):
        if axis in source:
            output[axis] = round(_positive(source.get(axis), 1.0), 3)
    return output


def _component_mass(component: Mapping[str, Any]) -> float:
    return max(0.0, _finite(component.get("mass_kg", component.get("estimated_mass_kg", 0.0)), 0.0))


def _connection_pairs(architecture: Mapping[str, Any]) -> List[Tuple[str, str, str]]:
    pairs: List[Tuple[str, str, str]] = []
    for item in _list(architecture.get("connections")):
        if not isinstance(item, Mapping):
            continue
        source = str(item.get("from") or item.get("from_component_id") or "").strip()
        target = str(item.get("to") or item.get("to_component_id") or "").strip()
        if source and target:
            pairs.append((source, target, str(item.get("kind") or item.get("label") or "connected")))
    return pairs


def build_deterministic_assembly_contract(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    """Create a complete canonical instance/support contract without inventing geometry."""
    components = [
        dict(item) for item in _physical_components(architecture)
        if isinstance(item, Mapping) and item.get("id") and not component_is_off_product_external(item)
    ]
    if not components:
        return {
            "coordinate_contract": {
                "units": "mm", "up_axis": "z", "forward_axis": "x", "right_axis": "y",
                "origin_definition": "unresolved product datum", "primary_support_datum": "z=0",
                "secondary_datums": [], "symmetry_planes": [],
                "product_envelope": {"x": None, "y": None, "z": None, "basis": "unresolved"},
            },
            "instance_ledger": [], "subassemblies": [], "attachment_graph": [],
            "mechanical_obligations": [],
            "functional_chains": [], "critical_datums": [], "product_identity_map": [],
            "packaging_zones": [], "constraint_equations": [], "required_clearances": [],
            "canonical_invariants": [], "risk_register": [], "unresolved_dimensions": [],
            "generation_checks": [], "contract_provenance": "deterministic_canonical_fallback",
        }

    roles = {str(component.get("id")): _role_for(component) for component in components}
    structure_candidates = [c for c in components if roles[str(c.get("id"))] == "primary_structure"]
    primary_component = max(
        structure_candidates or components,
        key=lambda item: (
            1 if roles[str(item.get("id"))] == "primary_structure" else 0,
            _component_mass(item),
            math.prod(_component_dimensions(item).values()) if len(_component_dimensions(item)) == 3 else 0.0,
        ),
    )
    primary_id = str(primary_component.get("id"))
    connections = _connection_pairs(architecture)

    component_instances: Dict[str, List[str]] = {}
    ledger: List[Dict[str, Any]] = []
    unresolved_dimensions: List[Dict[str, Any]] = []
    for component in components:
        component_id = str(component.get("id"))
        role = roles[component_id]
        count = _quantity(component)
        stations = _component_stations(component, count, role)
        ids = []
        for ordinal in range(1, count + 1):
            instance_id = _slug(component_id) if count == 1 else f"{_slug(component_id)}__{ordinal:02d}"
            ids.append(instance_id)
            dimensions = _component_dimensions(component)
            if len(dimensions) != 3:
                unresolved_dimensions.append({
                    "instance_id": instance_id,
                    "source_component_id": component_id,
                    "missing": [axis for axis in ("x", "y", "z") if axis not in dimensions],
                    "resolution": "Use datasheet dimensions or bounded provisional envelope before release.",
                })
            ledger.append({
                "instance_id": instance_id,
                "source_component_id": component_id,
                "ordinal": ordinal,
                "semantic_role": role,
                "station": stations[ordinal - 1],
                "station_source": _component_station_source(component),
                "required": True,
                "identity_basis": "exact_part" if component.get("part_id") or component.get("exact_part") else "family",
                "visual_profile": str(component.get("visual_profile") or component.get("prototype_visual_profile") or ""),
                "dimension_basis": "datasheet" if len(dimensions) == 3 else "unresolved",
                "expected_dimensions": dimensions,
                "derived_interface": bool(component.get("derived_interface")),
                "obligation_kind": str(component.get("obligation_kind") or component.get("contact_geometry") or ""),
                "derived_from_component_ids": [
                    str(value) for value in _list(component.get("derived_from_component_ids")) if str(value)
                ] or ([str(component.get("mechanical_host_component_id"))] if component.get("mechanical_host_component_id") else []),
                "architecture_change_required_before_release": bool(component.get("requires_part_selection") or component.get("excluded_from_committed_bom")),
                "host_instance_id": "",
                "support_chain": [],
                "functional_chain": [],
                "containment_zone": "",
                "mobility_class": _mobility_for(role),
                "required_metadata": {
                    "instance_id": instance_id,
                    "station": stations[ordinal - 1],
                    "station_source": _component_station_source(component),
                    "semantic_role": role,
                    "mobility_class": _mobility_for(role),
                    "derived_interface": bool(component.get("derived_interface")),
                },
                "requirement_ids": [],
            })
        component_instances[component_id] = ids

    by_instance = {item["instance_id"]: item for item in ledger}
    primary_instances = component_instances.get(primary_id, [])
    primary_instance = primary_instances[0] if primary_instances else ledger[0]["instance_id"]

    connected_by_component: Dict[str, List[str]] = {}
    for source, target, _ in connections:
        connected_by_component.setdefault(source, []).append(target)
        connected_by_component.setdefault(target, []).append(source)

    def choose_host(item: Mapping[str, Any]) -> str:
        if item["instance_id"] == primary_instance:
            return ""
        component_id = str(item["source_component_id"])
        station = str(item.get("station") or "")
        role = str(item.get("semantic_role") or "")
        component = next((candidate for candidate in components if str(candidate.get("id")) == component_id), {})
        explicit_host_component_id = str(
            _dict(component).get("mechanical_host_component_id")
            or _dict(component).get("host_component_id")
            or ""
        )
        if explicit_host_component_id:
            candidates = component_instances.get(explicit_host_component_id, [])
            if candidates:
                exact_station = next((cid for cid in candidates if str(by_instance[cid].get("station")) == station), None)
                return exact_station or candidates[min(int(item.get("ordinal", 1)) - 1, len(candidates) - 1)]
        connected = connected_by_component.get(component_id, [])
        preferred_roles = {
            "contact_element": {"actuator", "primary_structure"},
            "moving_load": {"actuator", "primary_structure"},
            "actuator": {"primary_structure"},
            "sensor": {"primary_structure", "service_interface"},
            "payload_interface": {"primary_structure"},
            "service_interface": {"primary_structure"},
            "internal_hardware": {"primary_structure"},
        }.get(role, {"primary_structure"})
        for connected_id in connected:
            if roles.get(connected_id) not in preferred_roles:
                continue
            candidates = component_instances.get(connected_id, [])
            if not candidates:
                continue
            exact_station = next((cid for cid in candidates if str(by_instance[cid].get("station")) == station), None)
            return exact_station or candidates[min(int(item.get("ordinal", 1)) - 1, len(candidates) - 1)]
        return primary_instance

    attachment_graph: List[Dict[str, Any]] = []
    functional_chains: List[Dict[str, Any]] = []
    for item in ledger:
        host = choose_host(item)
        item["host_instance_id"] = host
        if host:
            component = next((candidate for candidate in components if str(candidate.get("id")) == str(item.get("source_component_id"))), {})
            declared_relationship = str(_dict(component).get("mechanical_relationship") or "").lower()
            relation = declared_relationship or (
                "shaft" if item["semantic_role"] in {"contact_element", "moving_load"} and by_instance.get(host, {}).get("semantic_role") == "actuator" else "supported"
            )
            item["support_chain"] = [item["instance_id"], host, primary_instance] if host != primary_instance else [item["instance_id"], primary_instance]
            item["required_metadata"].update({
                "host_part_id": host,
                "relationship": relation,
                "max_attachment_gap_mm": 15,
            })
            if item["mobility_class"] == "contact":
                item["required_metadata"].update({
                    "contact_axis": "z", "contact_side": "min", "contact_value": 0,
                    "must_remain_exposed": True,
                    "contact_geometry": str(_dict(component).get("contact_geometry") or "rolling"),
                })
                if relation == "shaft":
                    item["required_metadata"].update({
                        "coaxial_with_part_id": host,
                        "shaft_axis": str(_dict(component).get("shaft_axis_hint") or "y"),
                        "coaxial_tolerance_mm": 6,
                    })
            if item["semantic_role"] == "sensor":
                item["required_metadata"].update({
                    "must_remain_exposed": True,
                    "mount_face": "unresolved",
                    "sensing_normal": {"x": 1, "y": 0, "z": 0},
                })
            attachment_graph.append({
                "from": item["instance_id"], "to": host, "kind": relation,
                "datum": f"{item['station']}_mount", "axis": {},
                "rationale": f"Canonical {item['semantic_role']} requires a physical path to the primary structure.",
            })
        chain_kind = {
            "sensor": "sensing", "actuator": "actuation", "moving_load": "actuation",
            "contact_element": "actuation", "payload_interface": "payload",
            "service_interface": "service", "internal_hardware": "power_access",
        }.get(item["semantic_role"])
        if chain_kind:
            functional_chains.append({
                "id": f"chain_{item['instance_id']}", "kind": chain_kind,
                "instance_ids": [item["instance_id"]],
                "operating_region": "outside_product" if item["semantic_role"] in {"sensor", "contact_element", "service_interface"} else "inside_product",
                "must_remain_exposed": [item["instance_id"]] if item["semantic_role"] in {"sensor", "contact_element", "service_interface"} else [],
            })
            item["functional_chain"] = [f"chain_{item['instance_id']}"]

    mechanical_obligations = [
        dict(item) for item in _list(architecture.get("mechanical_obligations"))
        if isinstance(item, Mapping)
    ]
    required_contact_instances = [
        item["instance_id"] for item in ledger if item.get("mobility_class") == "contact"
    ]

    return {
        "coordinate_contract": {
            "units": "mm", "up_axis": "z", "forward_axis": "x", "right_axis": "y",
            "origin_definition": "Primary structure centered in x/y with the support datum at z=0; +x is forward, +y is right, and +z is up.",
            "axis_sign_convention": {"forward": "+x", "right": "+y", "up": "+z"},
            "primary_support_datum": "z=0", "secondary_datums": [],
            "symmetry_planes": ["y=0 for left/right repeated stations"],
            "product_envelope": {"x": None, "y": None, "z": None, "basis": "derived"},
        },
        "instance_ledger": ledger,
        "mechanical_obligations": mechanical_obligations,
        "subassemblies": [{
            "id": "primary_product_assembly", "purpose": "Canonical on-product hardware",
            "instance_ids": [item["instance_id"] for item in ledger], "primary_host": primary_instance,
        }],
        "attachment_graph": attachment_graph,
        "functional_chains": functional_chains,
        "critical_datums": [
            {"id": "primary_support", "axis": "z", "value": 0, "purpose": "Common support/contact datum"},
        ],
        "product_identity_map": [
            {"instance_id": item["instance_id"], "source_component_id": item["source_component_id"], "semantic_role": item["semantic_role"]}
            for item in ledger
        ],
        "packaging_zones": [],
        "constraint_equations": [
            {"id": f"host_path_{item['instance_id']}", "expression": f"{item['instance_id']} has a continuous attachment path to {primary_instance}", "instance_ids": [item["instance_id"], primary_instance], "severity": "blocking"}
            for item in ledger if item["instance_id"] != primary_instance
        ] + [
            {"id": f"contact_datum_{item['instance_id']}", "expression": f"min_z({item['instance_id']}) = 0 mm", "instance_ids": [item["instance_id"]], "severity": "blocking"}
            for item in ledger if item["mobility_class"] == "contact"
        ] + ([{
            "id": "required_contact_set_present",
            "expression": f"all required contact instances are present: {', '.join(required_contact_instances)}",
            "instance_ids": required_contact_instances,
            "severity": "blocking",
        }] if required_contact_instances else []),
        "required_clearances": [],
        "canonical_invariants": [
            "Every required instance appears exactly once.",
            "Every non-primary part has a continuous host/support path to the primary structure.",
            "Contact, sensing, control, connector, thermal, and RF faces remain functionally exposed.",
            "Unrelated solid parts do not occupy the same volume.",
            "Repeated purchased instances preserve identical dimensions and unique station identities.",
            "An actuator envelope never substitutes for its mechanically distinct output/load or environment-contact member.",
        ],
        "risk_register": [
            {"id": "floating_islands", "risk": "Parts can be visually disconnected despite valid JSON.", "affected_instances": [item["instance_id"] for item in ledger], "detection_check": "Host graph plus AABB attachment gap", "repair_boundary": "geometry"},
            {"id": "buried_functional_parts", "risk": "Contact or sensing parts can be embedded inside structure.", "affected_instances": [item["instance_id"] for item in ledger if item["mobility_class"] == "contact" or item["semantic_role"] == "sensor"], "detection_check": "Exposure and overlap-volume audit", "repair_boundary": "geometry"},
        ],
        "unresolved_dimensions": unresolved_dimensions,
        "generation_checks": [
            "Match every part to exactly one canonical instance ID.",
            "Verify every host relation with world-space AABB distance or containment math.",
            "Verify every contact face against the common support datum.",
            "Verify exposed functional parts are not buried in structure or enclosure volume.",
            "Verify unrelated parts do not overlap beyond the allowed mounting interface.",
            "Verify every part belongs to the connected primary assembly graph.",
        ],
        "contract_provenance": "deterministic_canonical_fallback",
    }


def merge_assembly_contract(model_plan: Mapping[str, Any], deterministic_plan: Mapping[str, Any]) -> Dict[str, Any]:
    """Preserve useful Sol planning while guaranteeing complete canonical coverage."""
    merged = deepcopy(dict(deterministic_plan))
    if not isinstance(model_plan, Mapping) or not _list(model_plan.get("instance_ledger")):
        return merged

    for key in (
        "coordinate_contract", "subassemblies", "attachment_graph", "functional_chains",
        "critical_datums", "product_identity_map", "packaging_zones", "constraint_equations",
        "required_clearances", "canonical_invariants", "risk_register", "unresolved_dimensions",
        "generation_checks", "mechanical_obligations",
    ):
        value = model_plan.get(key)
        if value not in (None, [], {}):
            merged[key] = deepcopy(value)

    model_by_key: Dict[Tuple[str, int], Mapping[str, Any]] = {}
    model_by_id: Dict[str, Mapping[str, Any]] = {}
    for raw in _list(model_plan.get("instance_ledger")):
        if not isinstance(raw, Mapping):
            continue
        source_id = str(raw.get("source_component_id") or "")
        ordinal = int(_finite(raw.get("ordinal"), 1))
        model_by_key[(source_id, ordinal)] = raw
        if raw.get("instance_id"):
            model_by_id[str(raw.get("instance_id"))] = raw

    alias_to_stable: Dict[str, str] = {}
    for fallback in _list(deterministic_plan.get("instance_ledger")):
        if not isinstance(fallback, Mapping):
            continue
        key = (str(fallback.get("source_component_id") or ""), int(_finite(fallback.get("ordinal"), 1)))
        stable_id = str(fallback.get("instance_id") or "")
        selected = model_by_id.get(stable_id) or model_by_key.get(key)
        if selected and selected.get("instance_id"):
            alias_to_stable[str(selected.get("instance_id"))] = str(fallback.get("instance_id"))

    ledger = []
    for fallback in _list(deterministic_plan.get("instance_ledger")):
        if not isinstance(fallback, Mapping):
            continue
        key = (str(fallback.get("source_component_id") or ""), int(_finite(fallback.get("ordinal"), 1)))
        stable_id = str(fallback.get("instance_id") or "")
        selected = model_by_id.get(stable_id) or model_by_key.get(key)
        item = deepcopy(dict(fallback))
        if selected:
            for field, value in dict(selected).items():
                if value not in (None, "", [], {}):
                    item[field] = deepcopy(value)
            # Stable IDs from the deterministic ledger are the cross-pass contract.
            item["instance_id"] = fallback.get("instance_id")
            item["source_component_id"] = fallback.get("source_component_id")
            item["ordinal"] = fallback.get("ordinal")
            item["station_source"] = fallback.get("station_source")
            required_metadata = {**_dict(fallback.get("required_metadata")), **_dict(selected.get("required_metadata"))}
            required_metadata["station_source"] = _dict(fallback.get("required_metadata")).get("station_source")
            item["required_metadata"] = required_metadata
        host = str(item.get("host_instance_id") or "")
        if host in alias_to_stable:
            item["host_instance_id"] = alias_to_stable[host]
        item["support_chain"] = [alias_to_stable.get(str(value), str(value)) for value in _list(item.get("support_chain"))]
        item["functional_chain"] = [str(value) for value in _list(item.get("functional_chain"))]
        required_metadata = _dict(item.get("required_metadata"))
        metadata_host = str(required_metadata.get("host_part_id") or "")
        if metadata_host in alias_to_stable:
            required_metadata["host_part_id"] = alias_to_stable[metadata_host]
        item["required_metadata"] = required_metadata
        ledger.append(item)
    merged["instance_ledger"] = ledger

    for edge in _list(merged.get("attachment_graph")):
        if not isinstance(edge, Mapping):
            continue
        for field in ("from", "to"):
            value = str(edge.get(field) or "")
            if value in alias_to_stable:
                edge[field] = alias_to_stable[value]
    merged["contract_provenance"] = "sol_enriched_deterministic_canonical"
    return merged


def complete_required_interface_envelopes(
    prototype: Mapping[str, Any],
    architecture: Mapping[str, Any],
    assembly_plan: Mapping[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Add only missing requirement-derived physical interface envelopes.

    Purchased canonical components remain model-authored. This compiler is
    intentionally narrower: it may materialize a visible provisional envelope
    only when the canonical architecture already contains an explicit derived
    interface component/obligation and the model omitted that ledger instance.
    That gives the user a physically legible preview while preserving a release
    blocker until an actual part is selected.
    """
    output = deepcopy(dict(prototype or {}))
    parts = [deepcopy(dict(item)) for item in _list(output.get("parts")) if isinstance(item, Mapping)]
    ledger = [dict(item) for item in _list(assembly_plan.get("instance_ledger")) if isinstance(item, Mapping)]
    ledger_by_id = {str(item.get("instance_id") or ""): item for item in ledger if item.get("instance_id")}

    existing_instance_ids = set()
    source_counts: Dict[str, int] = {}
    for part in parts:
        metadata = _dict(part.get("metadata"))
        contract = _dict(metadata.get("constraint_contract"))
        instance_id = str(contract.get("instance_id") or metadata.get("instance_id") or part.get("id") or "")
        if instance_id in ledger_by_id:
            existing_instance_ids.add(instance_id)
        for source_id in _list(part.get("source_component_ids")):
            source_key = str(source_id or "")
            if source_key:
                source_counts[source_key] = source_counts.get(source_key, 0) + 1

    world_parts = [dict(item) for item in _resolve_world_parts(parts) if isinstance(item, Mapping)]
    world_by_id = {str(item.get("id") or ""): item for item in world_parts if item.get("id")}
    bounds = {part_id: _world_aabb(part) for part_id, part in world_by_id.items()}

    instance_to_part_id: Dict[str, str] = {}
    for part in world_parts:
        part_id = str(part.get("id") or "")
        metadata = _dict(part.get("metadata"))
        contract = _dict(metadata.get("constraint_contract"))
        instance_id = str(contract.get("instance_id") or metadata.get("instance_id") or "")
        if instance_id in ledger_by_id:
            instance_to_part_id.setdefault(instance_id, part_id)
        elif part_id in ledger_by_id:
            instance_to_part_id.setdefault(part_id, part_id)
    for item in ledger:
        instance_id = str(item.get("instance_id") or "")
        source_id = str(item.get("source_component_id") or "")
        if not instance_id or instance_id in instance_to_part_id or not source_id:
            continue
        matches = [
            part for part in world_parts
            if source_id in [str(value) for value in _list(part.get("source_component_ids"))]
        ]
        ordinal = max(1, int(_finite(item.get("ordinal"), 1)))
        if len(matches) >= ordinal:
            instance_to_part_id[instance_id] = str(matches[ordinal - 1].get("id") or "")

    primary_instance_ids = [
        str(item.get("instance_id") or "")
        for item in ledger
        if str(item.get("semantic_role") or "") == "primary_structure"
    ]
    primary_part_id = next((instance_to_part_id.get(value) for value in primary_instance_ids if instance_to_part_id.get(value)), "")
    if not primary_part_id and world_parts:
        primary_part_id = str(max(world_parts, key=lambda part: _aabb_volume(_world_aabb(part))).get("id") or "")
    primary_bounds = bounds.get(primary_part_id) if primary_part_id else None

    added: List[str] = []
    skipped: List[Dict[str, Any]] = []
    for item in ledger:
        instance_id = str(item.get("instance_id") or "")
        if not instance_id or instance_id in existing_instance_ids or instance_id in instance_to_part_id:
            continue
        if not bool(item.get("derived_interface")):
            continue
        if str(item.get("mobility_class") or "") != "contact":
            continue

        metadata_contract = _dict(item.get("required_metadata"))
        station = str(item.get("station") or metadata_contract.get("station") or "unresolved").lower()
        relationship = str(metadata_contract.get("relationship") or "supported").lower()
        host_instance_id = str(item.get("host_instance_id") or metadata_contract.get("host_part_id") or "")
        host_part_id = instance_to_part_id.get(host_instance_id, host_instance_id if host_instance_id in world_by_id else "")
        host_bounds = bounds.get(host_part_id)
        if primary_bounds is None:
            skipped.append({"instance_id": instance_id, "reason": "primary_structure_missing"})
            continue

        expected = _dict(item.get("expected_dimensions"))
        passive = str(item.get("obligation_kind") or "").lower() in {"auxiliary_support_contact", "support_contact"} or relationship != "shaft"
        diameter = max(
            20.0,
            _positive(expected.get("x"), 60.0 if passive else 120.0),
            _positive(expected.get("z"), 60.0 if passive else 120.0),
        )

        # For a shaft-driven rolling contact, the actuator shaft height and the
        # floor datum jointly constrain the minimum wheel/roller diameter.  A
        # provisional contact that is tangent to the floor but not coaxial with
        # its actuator is worse than no preview because it visually certifies an
        # impossible drivetrain.  Expand only the provisional envelope; the
        # actual part remains an unresolved architecture selection.
        if relationship == "shaft" and host_bounds:
            support_value = _finite(metadata_contract.get("contact_value"), 0.0)
            required_diameter = 2.0 * abs(host_bounds["center"]["z"] - support_value)
            if 20.0 <= required_diameter <= max(primary_bounds["dimensions"]["x"], primary_bounds["dimensions"]["y"]) * 1.5:
                diameter = max(diameter, required_diameter)

        width = max(12.0, min(_positive(expected.get("y"), diameter * (0.26 if passive else 0.22)), diameter * 0.6))
        dimensions = {"x": round(diameter, 3), "y": round(width, 3), "z": round(diameter, 3)}

        x = primary_bounds["center"]["x"]
        y = primary_bounds["center"]["y"]
        z = diameter / 2.0
        if host_bounds:
            x = host_bounds["center"]["x"]
            y = host_bounds["center"]["y"]
            if relationship == "shaft":
                z = host_bounds["center"]["z"]

        clearance = 4.0
        if "left" in station:
            y = min(
                primary_bounds["min"]["y"] - width / 2.0 - clearance,
                (host_bounds["min"]["y"] - width / 2.0) if host_bounds else math.inf,
            )
        elif "right" in station:
            y = max(
                primary_bounds["max"]["y"] + width / 2.0 + clearance,
                (host_bounds["max"]["y"] + width / 2.0) if host_bounds else -math.inf,
            )
        # The canonical coordinate frame is +x forward.  Auxiliary front/rear
        # contacts must visibly extend past the corresponding product boundary,
        # while remaining tangent to the primary structure so they do not form
        # a floating island.
        if "front" in station:
            x = primary_bounds["max"]["x"] + diameter / 2.0
        elif "rear" in station:
            x = primary_bounds["min"]["x"] - diameter / 2.0

        source_component_id = str(item.get("source_component_id") or "")
        contract = {
            **metadata_contract,
            "instance_id": instance_id,
            "semantic_role": "contact_element",
            "mobility_class": "contact",
            "host_part_id": host_part_id or primary_part_id,
            "relationship": relationship,
            "station": station,
            "station_source": str(item.get("station_source") or metadata_contract.get("station_source") or "explicit"),
            "contact_axis": "z",
            "contact_side": "min",
            "contact_value": 0.0,
            "contact_geometry": "rolling",
            "must_remain_exposed": True,
            "max_attachment_gap_mm": max(15.0, _finite(metadata_contract.get("max_attachment_gap_mm"), 15.0)),
        }
        if relationship == "shaft" and host_part_id:
            contract.update({
                "coaxial_with_part_id": host_part_id,
                "shaft_axis": str(metadata_contract.get("shaft_axis") or "y"),
                "coaxial_tolerance_mm": max(6.0, _finite(metadata_contract.get("coaxial_tolerance_mm"), 6.0)),
            })

        parts.append({
            "id": instance_id,
            "source_component_ids": [source_component_id] if source_component_id else [],
            "source_material_ids": [],
            "name": (
                f"Provisional auxiliary support wheel/contact — {station.replace('_', ' ')}"
                if passive else f"Provisional drive wheel/contact — {station.replace('_', ' ')}"
            ),
            "category": "wheel",
            "primitive": "cylinder",
            "parent_id": "root_assembly",
            "transform_space": "world",
            "transform": {
                "position": {"x": round(x, 3), "y": round(y, 3), "z": round(z, 3)},
                "rotation": {"x": 0.0, "y": 0.0, "z": 0.0},
                "scale": {"x": 1.0, "y": 1.0, "z": 1.0},
            },
            "dimensions": dimensions,
            "placement_mode": "canonical_interface_compiler",
            "confidence": 0.46,
            "visible": True,
            "selectable": True,
            "metadata": {
                "visual_profile": "drive_wheel",
                "model_key": "drive_wheel",
                "derived_interface": True,
                "excluded_from_canonical_bom": True,
                "requires_part_selection": True,
                "generation_source": "canonical_interface_compiler",
                "constraint_contract": contract,
            },
            "assumptions": [
                "This visible contact envelope is generated from an explicit canonical mechanical obligation; it is not an approved purchased part.",
            ],
            "verification_status": "requires_review",
        })
        instance_to_part_id[instance_id] = instance_id
        existing_instance_ids.add(instance_id)
        world_by_id[instance_id] = parts[-1]
        bounds[instance_id] = _world_aabb(parts[-1])
        added.append(instance_id)

    output["parts"] = parts
    output.setdefault("assumptions", [])
    if added:
        output["assumptions"] = [
            *[str(value) for value in _list(output.get("assumptions"))],
            "Maverick rendered missing requirement-derived contact interfaces as provisional envelopes so the preview shows the complete support topology. Select real parts before release.",
        ]
    return output, {
        "added_interface_instance_ids": added,
        "added_count": len(added),
        "skipped": skipped,
        "backend_geometry_generation": bool(added),
        "generation_scope": "requirement_derived_interfaces_only",
    }


def _aabb_distance(first: Mapping[str, Any], second: Mapping[str, Any]) -> float:
    gaps = []
    for axis in ("x", "y", "z"):
        gaps.append(max(0.0, first["min"][axis] - second["max"][axis], second["min"][axis] - first["max"][axis]))
    return math.sqrt(sum(gap * gap for gap in gaps))


def _aabb_volume(bounds: Mapping[str, Any]) -> float:
    dims = bounds.get("dimensions", {})
    return _positive(dims.get("x")) * _positive(dims.get("y")) * _positive(dims.get("z"))


def _overlap_volume(first: Mapping[str, Any], second: Mapping[str, Any]) -> float:
    depth = {
        axis: min(first["max"][axis], second["max"][axis])
        - max(first["min"][axis], second["min"][axis])
        for axis in ("x", "y", "z")
    }
    if any(depth[axis] <= 0 for axis in ("x", "y", "z")):
        return 0.0
    return depth["x"] * depth["y"] * depth["z"]


def _contains(outer: Mapping[str, Any], inner: Mapping[str, Any], margin: float = 0.0) -> bool:
    return all(
        inner["min"][axis] >= outer["min"][axis] + margin
        and inner["max"][axis] <= outer["max"][axis] - margin
        for axis in ("x", "y", "z")
    )


def _issue(code: str, message: str, *, part_ids: Sequence[str] = (), severity: str = "blocker", cls: str = "support", **extra: Any) -> Dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "class": cls,
        "part_ids": [str(value) for value in part_ids if str(value)],
        "message": message,
        "repair_instruction": extra.pop("repair_instruction", "Repair the exact world-space constraint and preserve unrelated valid geometry."),
        "verification_check": extra.pop("verification_check", "Re-run the canonical deterministic spatial audit."),
        **extra,
    }


def audit_canonical_spatial_integrity(
    prototype: Mapping[str, Any],
    architecture: Mapping[str, Any],
    assembly_plan: Mapping[str, Any],
) -> Dict[str, Any]:
    """Audit support, contact, containment, exposure, overlap, and assembly connectivity."""
    world_parts = [dict(item) for item in _resolve_world_parts(_list(prototype.get("parts"))) if isinstance(item, Mapping)]
    by_id = {str(part.get("id") or ""): part for part in world_parts if part.get("id")}
    bounds = {part_id: _world_aabb(part) for part_id, part in by_id.items()}
    component_lookup = {
        str(item.get("id")): dict(item)
        for item in _physical_components(architecture)
        if isinstance(item, Mapping) and item.get("id")
    }
    ledger = [dict(item) for item in _list(assembly_plan.get("instance_ledger")) if isinstance(item, Mapping)]
    ledger_by_id = {str(item.get("instance_id") or ""): item for item in ledger if item.get("instance_id")}

    # Match parts to canonical instances using explicit metadata first, then stable IDs,
    # then source-component/ordinal ordering. This makes the audit robust to older model output.
    part_instance: Dict[str, str] = {}
    instance_part: Dict[str, str] = {}
    grouped_parts: Dict[str, List[Mapping[str, Any]]] = {}
    for part in world_parts:
        part_id = str(part.get("id") or "")
        metadata = _dict(part.get("metadata"))
        contract = _dict(metadata.get("constraint_contract"))
        explicit = str(contract.get("instance_id") or metadata.get("instance_id") or "")
        if explicit in ledger_by_id:
            part_instance[part_id] = explicit
            instance_part.setdefault(explicit, part_id)
            continue
        if part_id in ledger_by_id:
            part_instance[part_id] = part_id
            instance_part.setdefault(part_id, part_id)
            continue
        source_ids = [str(value) for value in _list(part.get("source_component_ids")) if str(value)]
        if len(source_ids) == 1:
            grouped_parts.setdefault(source_ids[0], []).append(part)

    for component_id, parts_for_component in grouped_parts.items():
        expected = [item for item in ledger if str(item.get("source_component_id") or "") == component_id]
        expected.sort(key=lambda item: int(_finite(item.get("ordinal"), 1)))
        for index, part in enumerate(sorted(parts_for_component, key=lambda item: str(item.get("id") or ""))):
            if index >= len(expected):
                continue
            part_id = str(part.get("id") or "")
            instance_id = str(expected[index].get("instance_id") or "")
            if part_id not in part_instance and instance_id:
                part_instance[part_id] = instance_id
                instance_part.setdefault(instance_id, part_id)

    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    advisories: List[Dict[str, Any]] = []

    for instance in ledger:
        instance_id = str(instance.get("instance_id") or "")
        if instance.get("required", True) and instance_id and instance_id not in instance_part:
            errors.append(_issue(
                "VP.CANONICAL_INSTANCE_MISSING",
                f"Required canonical instance {instance_id} has no visible physical part.",
                part_ids=(), cls="coverage",
                source_component_ids=[str(instance.get("source_component_id") or "")],
                canonical_evidence=f"instance_ledger requires {instance_id}",
                repair_instruction=f"Create exactly one visible part for {instance_id} using the same stable instance ID and canonical source component.",
                verification_check=f"The instance ledger maps {instance_id} to exactly one visible part.",
            ))

    reverse_instances: Dict[str, List[str]] = {}
    for part_id, instance_id in part_instance.items():
        reverse_instances.setdefault(instance_id, []).append(part_id)
    for instance_id, part_ids in reverse_instances.items():
        if len(part_ids) > 1:
            errors.append(_issue(
                "VP.CANONICAL_INSTANCE_DUPLICATED",
                f"Canonical instance {instance_id} is represented by multiple visible parts: {', '.join(part_ids)}.",
                part_ids=part_ids, cls="coverage",
                repair_instruction="Keep one physical instance and convert any legitimate subgeometry into derived child parts without reusing the canonical instance ID.",
                verification_check=f"Exactly one visible part owns canonical instance {instance_id}.",
            ))

    coordinate = _dict(assembly_plan.get("coordinate_contract"))
    up_axis = str(coordinate.get("up_axis") or "z").lower()
    if up_axis not in {"x", "y", "z"}:
        up_axis = "z"

    # Resolve host relationships from the part contract, the canonical ledger, or parentage.
    host_for: Dict[str, str] = {}
    relation_for: Dict[str, str] = {}
    semantic_role: Dict[str, str] = {}
    mobility: Dict[str, str] = {}
    station_for: Dict[str, str] = {}
    station_source_for: Dict[str, str] = {}
    primary_ids: set[str] = set()
    for part in world_parts:
        part_id = str(part.get("id") or "")
        metadata = _dict(part.get("metadata"))
        contract = _dict(metadata.get("constraint_contract"))
        instance = ledger_by_id.get(part_instance.get(part_id, ""), {})
        role = str(contract.get("semantic_role") or metadata.get("semantic_role") or instance.get("semantic_role") or _role_for({**part, **component_lookup.get(next(iter(_list(part.get("source_component_ids"))), ""), {})}))
        move = str(contract.get("mobility_class") or metadata.get("mobility_class") or instance.get("mobility_class") or _mobility_for(role))
        semantic_role[part_id] = role
        mobility[part_id] = move
        station_for[part_id] = str(
            contract.get("station")
            or metadata.get("station")
            or instance.get("station")
            or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        station_source_for[part_id] = str(
            contract.get("station_source")
            or metadata.get("station_source")
            or instance.get("station_source")
            or "quantity_inferred"
        ).strip().lower()
        host_instance = str(instance.get("host_instance_id") or "")
        host = str(
            contract.get("host_part_id")
            or metadata.get("host_part_id")
            or metadata.get("supported_by")
            or instance_part.get(host_instance, "")
            or (part.get("parent_id") if str(part.get("parent_id") or "") != "root_assembly" else "")
            or ""
        )
        relation = str(contract.get("relationship") or contract.get("kind") or metadata.get("relationship") or "supported").lower()
        host_for[part_id] = host
        relation_for[part_id] = relation
        if role == "primary_structure" or (not host and move == "fixed" and not metadata.get("derived_interface")):
            primary_ids.add(part_id)

    if not primary_ids and world_parts:
        primary_ids.add(max(world_parts, key=lambda item: _aabb_volume(bounds[str(item.get("id"))]))["id"])

    # Validate graph connectivity and attachment geometry.
    for part in world_parts:
        part_id = str(part.get("id") or "")
        if part_id in primary_ids:
            continue
        host = host_for.get(part_id, "")
        if not host:
            errors.append(_issue(
                "VP.UNSUPPORTED_FLOATING_PART",
                f"{part.get('name') or part_id} has no canonical host/support relationship and forms a floating assembly island.",
                part_ids=[part_id], cls="support",
                repair_instruction="Attach the part to an explicit host or minimum derived mount, then record metadata.constraint_contract.host_part_id and relationship.",
                verification_check="The part has a continuous host path to a primary structure and its AABB is within the allowed attachment gap.",
            ))
            continue
        if host not in by_id:
            errors.append(_issue(
                "VP.HOST_PART_MISSING",
                f"{part.get('name') or part_id} declares host {host}, but that host is absent from the visible assembly.",
                part_ids=[part_id, host], cls="attachment",
                repair_instruction="Restore the declared host or update the canonical host relation to an existing physical support.",
            ))
            continue
        relation = relation_for.get(part_id, "supported")
        part_bounds = bounds[part_id]
        host_bounds = bounds[host]
        metadata = _dict(part.get("metadata"))
        contract = _dict(metadata.get("constraint_contract"))
        max_gap = max(1.0, _finite(contract.get("max_attachment_gap_mm", metadata.get("max_attachment_gap_mm", 15.0)), 15.0))
        if relation in {"contained", "inside", "packaged"}:
            if not _contains(host_bounds, part_bounds, margin=-2.0):
                errors.append(_issue(
                    "VP.CONTAINMENT_BROKEN",
                    f"{part.get('name') or part_id} is declared contained by {by_id[host].get('name') or host} but extends outside that boundary.",
                    part_ids=[part_id, host], cls="containment",
                    repair_instruction="Move or resize the contained part and/or evidence-based enclosure so the complete part AABB lies within the host boundary with service clearance.",
                    verification_check="All contained-part AABB bounds lie inside the host AABB.",
                ))
        else:
            gap = _aabb_distance(part_bounds, host_bounds)
            if gap > max_gap:
                errors.append(_issue(
                    "VP.FLOATING_FROM_DECLARED_HOST",
                    f"{part.get('name') or part_id} is {gap:.1f} mm from declared host {by_id[host].get('name') or host}; the allowed attachment gap is {max_gap:.1f} mm.",
                    part_ids=[part_id, host], cls="support",
                    measured_gap_mm=round(gap, 3), allowed_gap_mm=round(max_gap, 3),
                    repair_instruction="Reposition the part onto the declared mounting face or add the minimum explicit derived bracket/standoff that closes the support path.",
                    verification_check=f"World-space AABB distance between {part_id} and {host} is <= {max_gap:.1f} mm or a traceable intermediate mount closes the gap.",
                ))

    for part_id in by_id:
        seen: set[str] = set()
        current = part_id
        reaches_primary = current in primary_ids
        while current and current not in seen and current in by_id:
            seen.add(current)
            current = host_for.get(current, "")
            if current in primary_ids:
                reaches_primary = True
                break
        if not reaches_primary and part_id not in primary_ids:
            errors.append(_issue(
                "VP.DISCONNECTED_ASSEMBLY_ISLAND",
                f"{by_id[part_id].get('name') or part_id} does not have a continuous canonical attachment path to a primary structure.",
                part_ids=[part_id, *list(seen)[:8]], cls="attachment",
                repair_instruction="Repair the host graph so every part reaches a primary structure through fixed, supported, contained, or shaft relationships.",
                verification_check="Following host_part_id links from the part terminates at a primary structure without missing nodes or cycles.",
            ))

    primary_envelope = None
    for primary_id in primary_ids:
        candidate = bounds.get(primary_id)
        if not candidate:
            continue
        if primary_envelope is None:
            primary_envelope = deepcopy(candidate)
            continue
        for axis_name in ("x", "y", "z"):
            primary_envelope["min"][axis_name] = min(primary_envelope["min"][axis_name], candidate["min"][axis_name])
            primary_envelope["max"][axis_name] = max(primary_envelope["max"][axis_name], candidate["max"][axis_name])
        primary_envelope["center"] = {
            axis_name: (primary_envelope["min"][axis_name] + primary_envelope["max"][axis_name]) / 2.0
            for axis_name in ("x", "y", "z")
        }
        primary_envelope["dimensions"] = {
            axis_name: primary_envelope["max"][axis_name] - primary_envelope["min"][axis_name]
            for axis_name in ("x", "y", "z")
        }
    right_axis = str(coordinate.get("right_axis") or "y").lower()
    forward_axis = str(coordinate.get("forward_axis") or "x").lower()
    if right_axis not in {"x", "y", "z"}:
        right_axis = "y"
    if forward_axis not in {"x", "y", "z"}:
        forward_axis = "x"

    # Contact members must share the declared support datum and remain exposed.
    contact_faces: List[Tuple[str, float]] = []
    structural_ids = {
        part_id for part_id, role in semantic_role.items()
        if role == "primary_structure" or re.search(r"\b(enclosure|housing|frame|chassis|body|cabinet|shell|base)\b", _identity(by_id[part_id]))
    }
    for part_id, part in by_id.items():
        metadata = _dict(part.get("metadata"))
        contract = _dict(metadata.get("constraint_contract"))
        is_contact = mobility.get(part_id) == "contact" or semantic_role.get(part_id) == "contact_element"
        is_sensor = semantic_role.get(part_id) == "sensor"
        must_expose = bool(contract.get("must_remain_exposed") or metadata.get("must_remain_exposed") or is_contact or is_sensor)
        if is_contact:
            axis = str(contract.get("contact_axis") or up_axis).lower()
            if axis not in {"x", "y", "z"}:
                axis = up_axis
            side = str(contract.get("contact_side") or "min").lower()
            target = _finite(contract.get("contact_value", 0.0), 0.0)
            face = bounds[part_id]["max" if side == "max" else "min"][axis]
            contact_faces.append((part_id, face))
            if abs(face - target) > 3.0:
                errors.append(_issue(
                    "VP.CONTACT_DATUM_MISALIGNED",
                    f"{part.get('name') or part_id} contact face is at {face:.1f} mm on {axis}, not the declared {target:.1f} mm support datum.",
                    part_ids=[part_id], cls="support",
                    repair_instruction=f"Move the contact element so its {side} {axis} face equals {target:.1f} mm while preserving its host/axis relationship.",
                    verification_check=f"{side}_{axis}({part_id}) = {target:.1f} +/- 3.0 mm.",
                ))
            station = station_for.get(part_id, "")
            if primary_envelope and station and station_source_for.get(part_id) == "explicit":
                center = bounds[part_id]["center"]
                expected_axis = None
                expected_sign = 0
                if "left" in station:
                    expected_axis, expected_sign = right_axis, -1
                elif "right" in station:
                    expected_axis, expected_sign = right_axis, 1
                elif "front" in station:
                    expected_axis, expected_sign = forward_axis, 1
                elif "rear" in station:
                    expected_axis, expected_sign = forward_axis, -1
                if expected_axis:
                    signed_offset = (center[expected_axis] - primary_envelope["center"][expected_axis]) * expected_sign
                    outside_boundary = (
                        bounds[part_id]["max"][expected_axis] > primary_envelope["max"][expected_axis] + 1.0
                        if expected_sign > 0
                        else bounds[part_id]["min"][expected_axis] < primary_envelope["min"][expected_axis] - 1.0
                    )
                    if signed_offset <= 0 or not outside_boundary:
                        errors.append(_issue(
                            "VP.CONTACT_STATION_WRONG_SIDE",
                            f"{part.get('name') or part_id} is not exposed on its declared {station.replace('_', ' ')} station relative to the primary structure.",
                            part_ids=[part_id, *list(primary_ids)[:2]], cls="support",
                            repair_instruction=f"Place the contact member on the {station.replace('_', ' ')} product boundary while preserving the common support datum and host relationship.",
                            verification_check=f"The contact center is on the declared {station.replace('_', ' ')} side and its envelope extends outside the primary structure on {expected_axis}.",
                        ))

            contact_geometry = str(contract.get("contact_geometry") or metadata.get("contact_geometry") or "").lower()
            if contact_geometry in {"rolling", "wheel", "roller", "caster"}:
                shaft_axis = str(contract.get("shaft_axis") or metadata.get("shaft_axis") or right_axis).lower().replace("+", "").replace("-", "")
                if shaft_axis not in {"x", "y", "z"}:
                    shaft_axis = right_axis
                dimensions = bounds[part_id]["dimensions"]
                radial_axes = [candidate for candidate in ("x", "y", "z") if candidate != shaft_axis]
                axial = _positive(dimensions.get(shaft_axis), 1.0)
                radial_values = [_positive(dimensions.get(candidate), 1.0) for candidate in radial_axes]
                radial_min = min(radial_values)
                radial_max = max(radial_values)
                if axial > radial_min * 0.72 or radial_max / max(radial_min, 1e-6) > 1.55:
                    errors.append(_issue(
                        "VP.ROLLING_CONTACT_GEOMETRY_INVALID",
                        f"{part.get('name') or part_id} does not form a wheel/roller envelope around the declared {shaft_axis}-axis; axial thickness is {axial:.1f} mm and radial extents are {radial_values[0]:.1f}/{radial_values[1]:.1f} mm.",
                        part_ids=[part_id], cls="orientation",
                        repair_instruction="Orient and size the rolling contact as a disc/roller: thin along the shaft axis, approximately equal diameter on the two radial axes, and tangent to the support datum.",
                        verification_check="Axial thickness is <=72% of the smaller radial diameter and radial diameters agree within 55%.",
                    ))
        if must_expose:
            for structure_id in structural_ids:
                if structure_id == part_id:
                    continue
                overlap = _overlap_volume(bounds[part_id], bounds[structure_id])
                ratio = overlap / max(_aabb_volume(bounds[part_id]), 1e-6)
                fully_buried = _contains(bounds[structure_id], bounds[part_id], margin=1.0)
                if fully_buried or ratio > (0.55 if is_contact else 0.8):
                    errors.append(_issue(
                        "VP.FUNCTIONAL_PART_BURIED",
                        f"{part.get('name') or part_id} is {'fully enclosed' if fully_buried else f'{ratio:.0%} obstructed'} by {by_id[structure_id].get('name') or structure_id}, so its functional surface is not exposed.",
                        part_ids=[part_id, structure_id], cls="orientation",
                        repair_instruction="Move the functional part to the appropriate product boundary, cut/resize the obstructing envelope, or add a traceable opening/mount while preserving required protection.",
                        verification_check="The contact/sensing/control surface lies outside the obstructing structure and remains reachable in its operating direction.",
                    ))
                    break

    if len(contact_faces) >= 2:
        values = [value for _, value in contact_faces]
        if max(values) - min(values) > 4.0:
            errors.append(_issue(
                "VP.CONTACT_SET_NOT_COPLANAR",
                f"Contact members span {max(values) - min(values):.1f} mm on the support axis instead of sharing one datum.",
                part_ids=[part_id for part_id, _ in contact_faces], cls="support",
                repair_instruction="Align all intended simultaneous contact members to the same primary support plane.",
                verification_check="Maximum contact-face deviation across the contact set is <= 4 mm.",
            ))

    required_contact_instances = [
        str(item.get("instance_id") or "")
        for item in ledger
        if item.get("required", True) and str(item.get("mobility_class") or "") == "contact"
    ]
    visible_contact_ids = [part_id for part_id in by_id if mobility.get(part_id) == "contact" or semantic_role.get(part_id) == "contact_element"]
    if required_contact_instances and len(visible_contact_ids) < len(required_contact_instances):
        errors.append(_issue(
            "VP.REQUIRED_CONTACT_SET_INCOMPLETE",
            f"The canonical mechanical contract requires {len(required_contact_instances)} support/contact instance(s), but only {len(visible_contact_ids)} visible contact member(s) are present.",
            part_ids=visible_contact_ids, cls="coverage",
            required_instance_ids=required_contact_instances,
            repair_instruction="Create one separate visible contact/load part for every required contact instance; do not merge a motor/actuator and its wheel, roller, track, skid, or foot into one envelope.",
            verification_check="Visible contact-member count and stable instance IDs exactly match the canonical contact ledger.",
        ))

    # Repeated purchased instances must retain the same dimensions and unique stations.
    by_component: Dict[str, List[str]] = {}
    for part_id, part in by_id.items():
        for source_id in _list(part.get("source_component_ids")):
            if str(source_id):
                by_component.setdefault(str(source_id), []).append(part_id)
    for source_id, part_ids in by_component.items():
        if len(part_ids) < 2:
            continue
        reference = _dict(by_id[part_ids[0]].get("dimensions"))
        for part_id in part_ids[1:]:
            dimensions = _dict(by_id[part_id].get("dimensions"))
            if any(abs(_positive(dimensions.get(axis)) - _positive(reference.get(axis))) > max(1.0, _positive(reference.get(axis)) * 0.03) for axis in ("x", "y", "z")):
                errors.append(_issue(
                    "VP.REPEATED_INSTANCE_DIMENSION_MISMATCH",
                    f"Repeated canonical component {source_id} uses inconsistent physical dimensions across instances.",
                    part_ids=part_ids, cls="dimension",
                    repair_instruction="Restore identical dimensions for identical purchased instances unless the canonical architecture explicitly defines variants.",
                    verification_check="All repeated instances for the same canonical component match within 3% on x/y/z.",
                ))
                break

    # Coaxial contracts are explicit and product independent.
    for part_id, part in by_id.items():
        metadata = _dict(part.get("metadata"))
        contract = _dict(metadata.get("constraint_contract"))
        mate = str(contract.get("coaxial_with_part_id") or metadata.get("coaxial_with_part_id") or "")
        if not mate or mate not in by_id:
            continue
        declared_host = host_for.get(part_id, "")
        same_role_peer = semantic_role.get(part_id) == semantic_role.get(mate)
        different_station = bool(station_for.get(part_id) and station_for.get(mate) and station_for.get(part_id) != station_for.get(mate))
        if (declared_host and mate != declared_host and relation_for.get(part_id) == "shaft") or (same_role_peer and different_station):
            errors.append(_issue(
                "VP.INVALID_COAXIAL_REFERENCE",
                f"{part.get('name') or part_id} declares {by_id[mate].get('name') or mate} as its coaxial mate even though they are separate station peers rather than one actuator/load shaft pair.",
                part_ids=[part_id, mate], cls="axis",
                repair_instruction="Reference the actual local actuator, hub, shaft, or driven load as the coaxial mate. Never compare left/right or front/rear peer stations as one shaft centerline.",
                verification_check="coaxial_with_part_id points to the declared shaft host/load at the same station.",
            ))
            continue
        axis = str(contract.get("shaft_axis") or metadata.get("shaft_axis") or "z").lower().replace("+", "").replace("-", "")
        if axis not in {"x", "y", "z"}:
            axis = "z"
        contact_geometry = str(contract.get("contact_geometry") or metadata.get("contact_geometry") or "").lower()
        if contact_geometry in {"rolling", "wheel", "roller"} and axis == up_axis:
            errors.append(_issue(
                "VP.ROLLING_CONTACT_SHAFT_AXIS_VERTICAL",
                f"{part.get('name') or part_id} declares its rolling-contact shaft on the {up_axis} up axis, which would make the wheel/roller rotate like a turntable instead of rolling on the support plane.",
                part_ids=[part_id, mate], cls="axis",
                repair_instruction=f"Use a shaft axis orthogonal to the {up_axis} up axis and align it with the local actuator/load pair.",
                verification_check="Rolling-contact shaft axis is horizontal relative to the primary support datum.",
            ))
            continue
        orthogonal = [candidate for candidate in ("x", "y", "z") if candidate != axis]
        error = math.sqrt(sum((bounds[part_id]["center"][candidate] - bounds[mate]["center"][candidate]) ** 2 for candidate in orthogonal))
        tolerance = max(2.0, _finite(contract.get("coaxial_tolerance_mm", 4.0), 4.0))
        if error > tolerance:
            errors.append(_issue(
                "VP.COAXIAL_CENTERLINE_MISMATCH",
                f"{part.get('name') or part_id} is {error:.1f} mm off the declared {axis}-axis centerline of {by_id[mate].get('name') or mate}.",
                part_ids=[part_id, mate], cls="axis",
                repair_instruction="Align both parts on the same shaft centerline and preserve the required axial separation/retention envelope.",
                verification_check=f"Orthogonal centerline error is <= {tolerance:.1f} mm.",
            ))

    # Detect impossible overlap between unrelated solids. Parent/host/containment pairs and
    # explicit derived mounts are exempt because their interfaces can legitimately intersect.
    part_ids = list(by_id)
    overlap_issue_count = 0
    for index, first_id in enumerate(part_ids):
        for second_id in part_ids[index + 1:]:
            if overlap_issue_count >= 30:
                break
            if host_for.get(first_id) == second_id or host_for.get(second_id) == first_id:
                continue
            first_meta = _dict(by_id[first_id].get("metadata"))
            second_meta = _dict(by_id[second_id].get("metadata"))
            if first_meta.get("derived_interface") or second_meta.get("derived_interface"):
                continue
            if second_id in _list(_dict(first_meta.get("constraint_contract")).get("allowed_overlap_part_ids")):
                continue
            if first_id in _list(_dict(second_meta.get("constraint_contract")).get("allowed_overlap_part_ids")):
                continue
            overlap = _overlap_volume(bounds[first_id], bounds[second_id])
            if overlap <= 0:
                continue
            ratio = overlap / max(min(_aabb_volume(bounds[first_id]), _aabb_volume(bounds[second_id])), 1e-6)
            if ratio > 0.45:
                errors.append(_issue(
                    "VP.UNRELATED_SOLID_OVERLAP",
                    f"{by_id[first_id].get('name') or first_id} and {by_id[second_id].get('name') or second_id} occupy {ratio:.0%} of the smaller part's volume without a declared attachment or containment relationship.",
                    part_ids=[first_id, second_id], cls="overlap",
                    repair_instruction="Separate the unrelated solids or declare and satisfy the correct host/containment/interface relationship.",
                    verification_check="Overlap ratio is <= 45% or the pair has an explicit allowed mechanical relationship.",
                ))
                overlap_issue_count += 1

    # A part far from the primary envelope is almost always the visually floating failure
    # seen in the viewport, even if it accidentally retained a root parent.
    if primary_ids:
        root_bounds = None
        for part_id in primary_ids:
            candidate = bounds.get(part_id)
            if not candidate:
                continue
            if root_bounds is None:
                root_bounds = deepcopy(candidate)
            else:
                for axis in ("x", "y", "z"):
                    root_bounds["min"][axis] = min(root_bounds["min"][axis], candidate["min"][axis])
                    root_bounds["max"][axis] = max(root_bounds["max"][axis], candidate["max"][axis])
                root_bounds["center"] = {axis: (root_bounds["min"][axis] + root_bounds["max"][axis]) / 2 for axis in ("x", "y", "z")}
                root_bounds["dimensions"] = {axis: root_bounds["max"][axis] - root_bounds["min"][axis] for axis in ("x", "y", "z")}
        if root_bounds:
            root_diagonal = math.sqrt(sum(root_bounds["dimensions"][axis] ** 2 for axis in ("x", "y", "z")))
            outlier_threshold = max(50.0, root_diagonal * 0.35)
            floating_part_ids = {
                str(value)
                for item in errors
                if str(item.get("code") or "") in {"VP.UNSUPPORTED_FLOATING_PART", "VP.FLOATING_FROM_DECLARED_HOST"}
                for value in _list(item.get("part_ids"))[:1]
            }
            for part_id in part_ids:
                if part_id in primary_ids or part_id in floating_part_ids:
                    continue
                distance = _aabb_distance(bounds[part_id], root_bounds)
                if distance > outlier_threshold:
                    errors.append(_issue(
                        "VP.SPATIAL_OUTLIER_FLOATING",
                        f"{by_id[part_id].get('name') or part_id} is {distance:.1f} mm outside the primary assembly envelope and reads as a floating component.",
                        part_ids=[part_id, *list(primary_ids)[:3]], cls="support",
                        repair_instruction="Move the part onto its declared host/mount or remove it if it is off-product equipment; do not leave isolated world-space geometry.",
                        verification_check=f"AABB distance to the primary assembly envelope is <= {outlier_threshold:.1f} mm and the host path is continuous.",
                    ))

    # Deduplicate exact repeated findings while preserving the first precise measurement.
    deduped: List[Dict[str, Any]] = []
    seen_keys = set()
    for item in errors:
        key = (str(item.get("code")), tuple(sorted(str(value) for value in _list(item.get("part_ids")))))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(item)
    errors = deduped[:80]

    scene_digest = {
        "coordinate_contract": coordinate,
        "primary_part_ids": sorted(primary_ids),
        "parts": [
            {
                "id": part_id,
                "instance_id": part_instance.get(part_id, ""),
                "source_component_ids": _list(part.get("source_component_ids")),
                "name": part.get("name"),
                "category": part.get("category"),
                "semantic_role": semantic_role.get(part_id),
                "mobility_class": mobility.get(part_id),
                "host_part_id": host_for.get(part_id, ""),
                "relationship": relation_for.get(part_id, ""),
                "position": _dict(_dict(part.get("transform")).get("position")),
                "rotation": _dict(_dict(part.get("transform")).get("rotation")),
                "dimensions": _dict(part.get("dimensions")),
                "aabb": {
                    "min": {axis: round(bounds[part_id]["min"][axis], 3) for axis in ("x", "y", "z")},
                    "max": {axis: round(bounds[part_id]["max"][axis], 3) for axis in ("x", "y", "z")},
                    "center": {axis: round(bounds[part_id]["center"][axis], 3) for axis in ("x", "y", "z")},
                },
                "constraint_contract": _dict(_dict(part.get("metadata")).get("constraint_contract")),
            }
            for part_id, part in by_id.items()
        ],
        "deterministic_findings": errors[:40],
    }
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "advisories": advisories,
        "counts": {"errors": len(errors), "warnings": len(warnings), "advisories": len(advisories)},
        "scene_digest": scene_digest,
    }
